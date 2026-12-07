using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;

namespace Workpanel;

/// <summary>
/// 在本机启动一个程序，按“一行一条 JSON”跟它收发消息：本机的 MCP 服务、ACP 外部智能体都是这样。
/// 输出在后台一直读，每读到一条就交给调用方；读的循环从不等写（等写的话，对方正卡在往外写时两边会互相卡住）。
/// </summary>
sealed class StdioPipe
{
    readonly SemaphoreSlim writeLock = new(1, 1);
    readonly StringBuilder stderrTail = new();
    readonly Process process;
    readonly StreamWriter stdin;

    StdioPipe(Process process)
    {
        this.process = process;
        stdin = process.StandardInput;
        stdin.NewLine = "\n";
        stdin.AutoFlush = true;
        // 程序往错误输出写的最后一段留着：它退出时拿来说明原因
        process.ErrorDataReceived += (_, e) =>
        {
            if (e.Data == null) return;
            lock (stderrTail)
            {
                stderrTail.AppendLine(e.Data);
                if (stderrTail.Length > 4000) stderrTail.Remove(0, stderrTail.Length - 4000);
            }
        };
        process.BeginErrorReadLine();
    }

    /// <summary>
    /// 启动 file。configure 再往环境变量里加东西（代理、用户填的变量）。启动不了时抛出说明，name 是给人看的命令。
    /// </summary>
    public static StdioPipe Start(string file, IEnumerable<string> args, string workDir, string name, Action<IDictionary<string, string>> configure)
    {
        var psi = new ProcessStartInfo(file)
        {
            WorkingDirectory = workDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var arg in args) psi.ArgumentList.Add(arg);
        // 让 Python 写的程序用 UTF-8 输出，否则中文会乱码
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        configure?.Invoke(psi.Environment);

        Process process;
        try { process = Process.Start(psi); }
        catch (Win32Exception ex) { throw new InvalidOperationException($"启动「{name}」失败：{ex.Message}"); }
        return new StdioPipe(process);
    }

    /// <summary>
    /// 开始在后台读。每条消息交给 onMessage（在读的线程上调用，里面不能等写）；
    /// 读到头（程序退出）或读出错时调用一次 onClosed，参数是原因加上程序最后的输出。
    /// </summary>
    public void Listen(Action<JsonObject> onMessage, Action<string> onClosed) => _ = Task.Run(async () =>
    {
        var reason = "程序已退出。";
        try
        {
            string line;
            while ((line = await process.StandardOutput.ReadLineAsync()) != null)
            {
                if (line.Length == 0) continue;
                JsonObject message;
                try { message = JsonNode.Parse(line) as JsonObject; } catch { continue; }
                if (message != null) onMessage(message);
            }
        }
        catch (Exception ex) { reason = ex.Message; }
        onClosed(reason + Tail());
    });

    /// <summary>写一条消息（一条一行，不能含换行）。几处同时写时排队。</summary>
    public async Task WriteAsync(JsonObject message)
    {
        await writeLock.WaitAsync();
        try { await stdin.WriteLineAsync(message.ToJsonString()); }
        finally { writeLock.Release(); }
    }

    /// <summary>不等的写：出错（对方已经退出）也不管，免得成了没人看的异常。</summary>
    public void Send(JsonObject message) =>
        WriteAsync(message).ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);

    /// <summary>程序最后写到错误输出的内容（加在出错说明后面）；没有时是空的。</summary>
    public string Tail()
    {
        lock (stderrTail)
        {
            var text = stderrTail.ToString().Trim();
            return text.Length == 0 ? "" : " 程序的输出：" + (text.Length > 600 ? "…" + text.Substring(text.Length - 600) : text);
        }
    }

    /// <summary>关掉输入（这是让对方自行收尾退出的标准信号），最多等 waitMs 毫秒，还不退出就连同它启动的程序一起结束。</summary>
    public void Close(int waitMs)
    {
        try { stdin.Close(); } catch { }
        try
        {
            if (!process.WaitForExit(waitMs)) process.Kill(entireProcessTree: true);
        }
        catch { }
        try { process.Dispose(); } catch { }
    }
}
