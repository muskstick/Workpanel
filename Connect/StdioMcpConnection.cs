using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

// ───────────────────────── 方式一：在本机启动一个程序 ─────────────────────────

sealed class StdioMcpConnection : McpConnection
{
    readonly ConcurrentDictionary<long, TaskCompletionSource<JsonObject>> pending = new();
    StdioPipe pipe;
    volatile bool disposed;

    public StdioMcpConnection(McpServer server) : base(server) { }

    public override async Task OpenAsync(CancellationToken ct)
    {
        Start();

        // 先用新版的 server/discover 探测。旧版服务会报错或不理会，那就改用 initialize 握手。
        var probe = Post("server/discover", new JsonObject { ["_meta"] = ModernMeta(Mcp.ModernVersion) }, out _);
        var first = await Task.WhenAny(probe, Task.Delay(ProbeTimeout, ct));
        ct.ThrowIfCancellationRequested();

        if (first == probe)
        {
            try { AcceptDiscover(ReadResponse(await probe)); return; }
            catch (McpError e) when (e.IsModernError) { throw UnsupportedVersion(e); }
            catch (McpError) { /* 其他错误 = 旧版服务，往下走握手 */ }
        }

        var init = Post("initialize", InitializeParams(), out _);
        var winner = await Task.WhenAny(init, probe, Task.Delay(OpenTimeout, ct));
        ct.ThrowIfCancellationRequested();

        // 程序启动得慢（比如 npx 第一次要下载），新版服务对探测的答复可能这时才到。
        if (winner == probe && probe.Status == TaskStatus.RanToCompletion)
        {
            try { AcceptDiscover(ReadResponse(probe.Result)); return; }
            catch (McpError e) when (e.IsModernError) { throw UnsupportedVersion(e); }
            catch (McpError) { winner = await Task.WhenAny(init, Task.Delay(OpenTimeout, ct)); }
        }
        if (winner != init)
        {
            if (probe.IsFaulted) await probe;       // 进程已经退出：把真正的原因抛出来
            throw new TimeoutException("等了很久服务也没有响应。" + pipe.Tail());
        }

        AcceptInitialize(ReadResponse(await init));
        await pipe.WriteAsync(new JsonObject { ["jsonrpc"] = "2.0", ["method"] = "notifications/initialized" });
    }

    static Exception UnsupportedVersion(McpError e) =>
        new InvalidOperationException($"这个服务不支持协议版本 {Mcp.ModernVersion}（它支持：{e.Details?["supported"]?.ToJsonString()}）。");

    void Start()
    {
        var command = (Server.Command ?? "").Trim();
        if (command.Length == 0) throw new InvalidOperationException("还没有填写启动命令。");

        var workDir = string.IsNullOrWhiteSpace(Server.WorkDir) ? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) : Server.WorkDir.Trim();
        if (!Directory.Exists(workDir)) throw new InvalidOperationException($"工作目录不存在：{workDir}");

        var file = Proc.Resolve(command, workDir)
            ?? throw new InvalidOperationException(
                $"找不到命令「{command}」。请确认对应的程序已经安装（例如 npx 需要先装 Node.js，uvx 需要先装 uv），或者填写完整路径。");

        pipe = StdioPipe.Start(file, Server.Args, workDir, command, env =>
        {
            foreach (var (key, value) in Mcp.ParsePairs(Server.Env, '=')) env[key] = value;
        });
        pipe.Listen(OnMessage, detail =>
        {
            foreach (var id in pending.Keys.ToList())
                if (pending.TryRemove(id, out var tcs)) tcs.TrySetException(new InvalidOperationException(detail));
            if (!disposed) System.Windows.Application.Current?.Dispatcher.BeginInvoke(() => RaiseClosed(detail));
        });
    }

    /// <summary>读到的一条消息（在读的线程上）。</summary>
    void OnMessage(JsonObject message)
    {
        var hasId = message["id"] is JsonValue;
        var isRequestOrNotice = message["method"] != null;

        if (hasId && !isRequestOrNotice)
        {
            if (message["id"] is JsonValue v && v.TryGetValue<long>(out var id) && pending.TryRemove(id, out var tcs))
                tcs.TrySetResult(message);
        }
        else if (hasId && !Modern)
        {
            // 旧版服务可能反过来向客户端发请求（ping、要目录列表等）。ping 要答，其余一律说“不支持”。
            var reply = new JsonObject { ["jsonrpc"] = "2.0", ["id"] = message["id"].DeepClone() };
            if (message["method"]?.GetValue<string>() == "ping") reply["result"] = new JsonObject();
            else reply["error"] = new JsonObject { ["code"] = -32601, ["message"] = "Method not supported by this client" };
            // 不等写完就接着读：写的锁可能正被一条很长的请求占着、而对方正卡在往外写，等的话两边就互相卡住。
            // 写不进去说明它已经退出了，读到头自然会发现
            pipe.Send(reply);
        }
        // 其余是通知（进度、日志等），目前不需要处理
    }

    /// <summary>发出请求，返回“等答复”的任务（不带超时，超时由调用方决定）。</summary>
    Task<JsonObject> Post(string method, JsonObject parameters, out long id)
    {
        id = NewId();
        var tcs = new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
        pending[id] = tcs;
        var message = new JsonObject { ["jsonrpc"] = "2.0", ["id"] = id, ["method"] = method, ["params"] = parameters };
        var requestId = id;
        _ = pipe.WriteAsync(message).ContinueWith(t =>
        {
            if (t.IsFaulted && pending.TryRemove(requestId, out var failed))
                failed.TrySetException(new InvalidOperationException("无法把请求发给程序：" + t.Exception?.GetBaseException().Message + pipe.Tail()));
        });
        return tcs.Task;
    }

    protected override async Task<JsonObject> RequestAsync(
        string method, JsonObject parameters, TimeSpan timeout, CancellationToken ct, McpToolInfo tool = null)
    {
        var task = Post(method, parameters, out var id);
        var finished = await Task.WhenAny(task, Task.Delay(timeout, ct));
        if (finished != task)
        {
            pending.TryRemove(id, out _);
            // 这条线上所有请求共用一个通道，所以要明确告诉对方“这个请求不要了”。
            // 不等它写完：对方要是不读输入了（卡住了），等下去“停止”和超时就永远不会生效
            pipe.Send(new JsonObject
            {
                ["jsonrpc"] = "2.0",
                ["method"] = "notifications/cancelled",
                ["params"] = new JsonObject { ["requestId"] = id, ["reason"] = ct.IsCancellationRequested ? "cancelled by user" : "timeout" }
            });
            ct.ThrowIfCancellationRequested();
            throw new TimeoutException($"等了 {timeout.TotalSeconds:0} 秒，服务没有答复。");
        }
        return ReadResponse(await task);
    }

    public override void Dispose()
    {
        if (disposed) return;
        disposed = true;
        pipe?.Close(1500);
    }
}
