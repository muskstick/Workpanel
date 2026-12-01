using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>
/// 把官方的 Claude Code 程序放一份到工作台自己的文件夹里，以及之后的更新。
///
/// 做的事情和 Anthropic 官方安装脚本的前半段一样：向官方下载站问最新版本号，取那个版本的清单，
/// 清单里有每个平台的文件校验值（SHA256）；拿到的文件校验值对得上才用。区别只是放的位置：
/// 官方脚本接着会把它装到用户文件夹里，这里是放进工作台的文件夹，由工作台来启动和更新。
/// 程序本身一个字节都不改。
///
/// 这台电脑上别处已经有同一版本（单独安装的，或 VS Code 扩展里自带的）时，核对无误后直接复制，
/// 省掉几百兆的下载。
/// </summary>
public static class ClaudeInstaller
{
    const string Official = "https://downloads.claude.ai/claude-code-releases";

    /// <summary>
    /// 下载站的地址。自动测试可以用环境变量把它指到本机的模拟服务；为了不让这个开关被用来
    /// 把下载引到别的网站，只认本机地址。
    /// </summary>
    static string Base
    {
        get
        {
            var test = Environment.GetEnvironmentVariable("WORKPANEL_CLAUDE_RELEASES");
            return !string.IsNullOrEmpty(test) && Uri.TryCreate(test, UriKind.Absolute, out var uri) && uri.IsLoopback
                ? test.TrimEnd('/')
                : Official;
        }
    }

    public record Result(bool Changed, string Path, string Summary);

    /// <summary>
    /// 让工作台自己的文件夹里有一份最新的官方程序。已经是最新就什么都不做。
    /// report 用来显示进度（在调用者的线程上被调用）。proxy 是发起这次操作的那个 AI 条目的代理设置：
    /// 那个 AI 要走代理才能联网的话，下载也从同一个代理走。
    /// </summary>
    public static async Task<Result> InstallAsync(Action<string> report, CancellationToken ct, string proxy = "")
    {
        var http = await Net.ClientAsync(proxy, ct);
        var platform = RuntimeInformation.ProcessArchitecture == Architecture.Arm64 ? "win32-arm64" : "win32-x64";
        var folder = ClaudeCode.OwnTarget();
        var exe = Path.Combine(folder, "claude.exe");
        var had = File.Exists(exe);
        var elsewhere = ClaudeCode.Elsewhere();

        // 1. 向官方问：最新是哪个版本，它的文件校验值是多少
        string version, checksum;
        report("正在向 Anthropic 官方查询最新版本…");
        try
        {
            version = (await Fetch(http, $"{Base}/latest", ct)).Trim();
            // 连不上时拿到的可能是一个报错网页，不能把它当版本号拼进下一个地址
            if (!Regex.IsMatch(version, @"^\d+\.\d+\.\d+[\w.\-]*$"))
                throw new InvalidOperationException("官方下载站返回的不是版本号（可能是网络被拦截，或所在地区不在服务范围内）。");
            var manifest = JsonNode.Parse(await Fetch(http, $"{Base}/{version}/manifest.json", ct));
            checksum = (manifest?["platforms"]?[platform]?["checksum"] as JsonValue)?.GetValue<string>()?.Trim().ToLowerInvariant();
            if (string.IsNullOrEmpty(checksum))
                throw new InvalidOperationException($"官方清单里没有适合这台电脑的版本（{platform}）。");
        }
        catch (Exception ex) when (ex is HttpRequestException || (ex is OperationCanceledException && !ct.IsCancellationRequested))
        {
            // 连不上官方：已有的那一份不受影响；一份都没有、但电脑上别处有官方程序时，先复制过来用
            var why = ex is HttpRequestException failed ? Net.ExplainFailure(proxy, failed) : "半分钟内没有回应";
            if (had)
                return new Result(false, exe, $"连不上 Anthropic 的下载站（{why}），没法检查更新。工作台里现有的这一份不受影响，可以照常用。");
            if (elsewhere.Count == 0)
                throw new InvalidOperationException($"连不上 Anthropic 的下载站（{why}）。请检查网络后再试。");
            report("连不上官方下载站，先把这台电脑上已有的那一份复制过来…");
            await Place(exe, part => Task.Run(() => File.Copy(elsewhere[0], part, true), ct));
            return new Result(true, exe,
                $"已把这台电脑上已有的 Claude Code 复制进工作台：\n{exe}\n（来自 {elsewhere[0]}。当时连不上官方下载站，没能核对它是不是最新版，之后可以再点一次检查更新。）");
        }

        // 2. 已经是这个版本了
        if (had && await Hash(exe, ct) == checksum)
            return new Result(false, exe, $"工作台里的 Claude Code 已经是最新版（{version}），不用更新。\n{exe}");

        // 3. 这台电脑上别处有一模一样的文件：复制，不用下载
        foreach (var other in elsewhere)
        {
            report("正在核对这台电脑上已有的 Claude Code 是不是最新版…");
            if (await Hash(other, ct) != checksum) continue;
            report($"这台电脑上已有 {version}，正在复制进工作台…");
            await Place(exe, part => Task.Run(() => File.Copy(other, part, true), ct));
            return new Result(true, exe,
                $"已把 Claude Code {version} 放进工作台：\n{exe}\n（这台电脑上已有同一版本，和官方清单核对一致后直接复制，没有重新下载。）");
        }

        // 4. 从官方下载，边下边算校验值
        await Place(exe, async part =>
        {
            using var resp = await http.GetAsync($"{Base}/{version}/{platform}/claude.exe", HttpCompletionOption.ResponseHeadersRead, ct);
            if (!resp.IsSuccessStatusCode)
                throw new InvalidOperationException($"官方下载站没有给出文件（HTTP {(int)resp.StatusCode}）。");
            var total = resp.Content.Headers.ContentLength ?? 0;
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            long done = 0;
            var last = Environment.TickCount64;
            await using (var input = await resp.Content.ReadAsStreamAsync(ct))
            await using (var output = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20, useAsync: true))
            {
                var buffer = new byte[1 << 20];
                int read;
                while ((read = await input.ReadAsync(buffer, ct)) > 0)
                {
                    hash.AppendData(buffer, 0, read);
                    await output.WriteAsync(buffer.AsMemory(0, read), ct);
                    done += read;
                    if (Environment.TickCount64 - last < 400) continue;
                    last = Environment.TickCount64;
                    report($"正在从 Anthropic 官方下载 Claude Code {version}：{Mb(done)}" + (total > 0 ? $" / {Mb(total)}" : "") + " MB…");
                }
            }
            if (Convert.ToHexString(hash.GetHashAndReset()).ToLowerInvariant() != checksum)
                throw new InvalidOperationException("下载下来的文件和官方清单里的校验值对不上，已经丢弃，没有使用。请再试一次；反复出现的话，可能是网络中途改动了文件。");
        });
        return new Result(true, exe,
            $"已从 Anthropic 官方下载 Claude Code {version}，校验一致，放在工作台里：\n{exe}");

        static string Mb(long bytes) => (bytes / 1048576.0).ToString("0");
    }

    /// <summary>先写到旁边的临时文件，写完整了再换上去；中途失败或取消不会留下半个文件，也不会弄坏原来那一份。</summary>
    static async Task Place(string exe, Func<string, Task> write)
    {
        var part = exe + ".part";
        try
        {
            await write(part);
            try
            {
                File.Move(part, exe, overwrite: true);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                throw new InvalidOperationException("新文件已经准备好，但旧的那一份正在被使用（有主体正在用 Claude Code 干活）。等它结束后再点一次。");
            }
        }
        finally
        {
            try { if (File.Exists(part)) File.Delete(part); } catch { }
        }
    }

    static async Task<string> Fetch(HttpClient http, string url, CancellationToken ct)
    {
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(ct);
        limit.CancelAfter(TimeSpan.FromSeconds(30));
        using var resp = await http.GetAsync(url, limit.Token);
        if (!resp.IsSuccessStatusCode)
            throw new HttpRequestException($"HTTP {(int)resp.StatusCode}");
        return await resp.Content.ReadAsStringAsync(limit.Token);
    }

    static Task<string> Hash(string file, CancellationToken ct) => Task.Run(async () =>
    {
        await using var stream = new FileStream(file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete, 1 << 20, useAsync: true);
        return Convert.ToHexString(await SHA256.HashDataAsync(stream, ct)).ToLowerInvariant();
    }, ct);
}
