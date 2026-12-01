using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;

namespace Workpanel;

/// <summary>
/// 程序入口。平时就是打开工作台；带 --tool-relay 启动时不开任何窗口，只当一根“传话筒”（见 ToolRelay）。
/// </summary>
public static class Program
{
    [STAThread]
    public static int Main(string[] args)
    {
        if (args.Contains(ToolRelay.Switch)) return ToolRelay.RunClient();
        if (args.Length > 0 && args[0] == Updater.Switch) return Updater.Run(args);     // 换上新编译的程序（见 SourceCode）
        var app = new App();
        app.InitializeComponent();
        return app.Run();
    }
}

/// <summary>
/// 让 Claude Code 这类“自己带工具”的外部智能体，也能用上工作台自己的工具（服务器工具、面板工具）。
///
/// 外部智能体只会通过 MCP 找工具，而且是自己启动一个程序、用标准输入输出和它说话。所以：
///  - 工作台在这一轮对话开始时，告诉它“工具在这个程序里”：就是工作台自己，带上 --tool-relay；
///  - 那个被启动的小进程什么都不懂、也不读任何设置，只把话原样传给正开着的工作台（一条只有本机当前用户能连的管道）；
///  - 真正干活的是正开着的工作台：每一次调用都走和别的 AI 完全一样的闸门（AgentTools）——权限、确认框、备份、记录一样不少。
///
/// 不走网络，所以不经过任何代理；这一轮结束，口令立刻作废。口令只对应“这个主体本来就有的权限”，拿到它也多不出任何权限。
/// </summary>
public static class ToolRelay
{
    public const string Switch = "--tool-relay";
    public const string ServerName = "workpanel";
    public const string ToolPrefix = "mcp__" + ServerName + "__";
    const string PipeVar = "WORKPANEL_RELAY_PIPE", TokenVar = "WORKPANEL_RELAY_TOKEN";

    static readonly JsonSerializerOptions Json = new() { Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping };
    static readonly string[] Versions = { "2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05" };

    // ───────────────────────── 传话筒那一头（被外部智能体启动的小进程） ─────────────────────────

    /// <summary>把标准输入原样送进管道，把管道里来的原样写到标准输出。任何一头断了就退出。</summary>
    public static int RunClient()
    {
        var name = Environment.GetEnvironmentVariable(PipeVar);
        var token = Environment.GetEnvironmentVariable(TokenVar);
        if (string.IsNullOrEmpty(name) || string.IsNullOrEmpty(token)) return 2;
        try
        {
            using var pipe = new NamedPipeClientStream(".", name, PipeDirection.InOut, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
            pipe.Connect(8000);
            var hello = Encoding.UTF8.GetBytes(token + "\n");
            pipe.Write(hello, 0, hello.Length);
            pipe.Flush();

            using var input = Console.OpenStandardInput();
            using var output = Console.OpenStandardOutput();
            static void Pump(Stream from, Stream to)
            {
                var buffer = new byte[16384];
                try
                {
                    int n;
                    while ((n = from.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        to.Write(buffer, 0, n);
                        to.Flush();
                    }
                }
                catch { }
            }
            var up = Task.Run(() => Pump(input, pipe));
            var down = Task.Run(() => Pump(pipe, output));
            Task.WaitAny(up, down);
            return 0;
        }
        catch
        {
            return 1;
        }
    }

    // ───────────────────────── 工作台这一头 ─────────────────────────

    /// <summary>一轮对话期间开着的口子：哪个主体、哪一轮。</summary>
    public sealed class Session : IDisposable
    {
        internal Agent Agent { get; init; }
        internal RunContext Ctx { get; init; }
        internal string Token { get; init; }
        internal SemaphoreSlim OneAtATime { get; } = new(1, 1);
        // 每次调用的一句话结果，按“工具 + 参数”排队，等对话里那一行来取。
        // 对方放弃了的调用（被用户打断、等不及了）：它的结果到时候没人取，标成“孤儿”，结果到了就丢掉，免得安到下一次同样的调用头上。
        // 每次调用单独记一张“票”：同样的调用同时有好几次在执行时（几位下级同时接活），也分得清是哪一次被放弃了
        sealed class Call { public bool Orphan; }
        readonly object gate = new();
        readonly Dictionary<string, Queue<(string brief, bool failed)>> briefs = new();
        readonly Dictionary<string, List<Call>> calling = new();      // 正在执行的，按开始的先后

        /// <summary>写进给外部智能体的 MCP 配置里的那一项：启动谁、带什么参数。</summary>
        public JsonObject Entry { get; init; }

        static string Key(string tool, JsonObject args) => tool + "\n" + (args ?? new JsonObject()).ToJsonString(Json);

        /// <summary>开始执行一次调用，返回它的票。之后一定要拿这张票调一次 Remember。</summary>
        internal object Begin(string tool, JsonObject args)
        {
            var call = new Call();
            var key = Key(tool, args);
            lock (gate)
            {
                if (!calling.TryGetValue(key, out var list)) calling[key] = list = new();
                list.Add(call);
            }
            return call;
        }

        internal void Remember(object ticket, string tool, JsonObject args, ToolOutcome outcome)
        {
            var key = Key(tool, args);
            var call = (Call)ticket;
            lock (gate)
            {
                if (calling.TryGetValue(key, out var list) && list.Remove(call) && list.Count == 0) calling.Remove(key);
                if (call.Orphan) return;
                if (!briefs.TryGetValue(key, out var queue)) briefs[key] = queue = new();
                queue.Enqueue((outcome.Brief, outcome.IsError));
            }
        }

        /// <summary>
        /// 某次调用的一句话结果（给对话里那一行用）；没有就返回 null。
        /// 没有、而同样的调用还在执行：那是对方已经放弃了的这一次（它按调用的先后交回结果，所以是还没标过的最早那一次），
        /// 它执行完的结果到时候丢掉。
        /// </summary>
        public (string brief, bool failed)? Take(string tool, JsonObject args)
        {
            var key = Key(tool, args);
            lock (gate)
            {
                if (briefs.TryGetValue(key, out var queue) && queue.TryDequeue(out var found)) return found;
                if (calling.TryGetValue(key, out var list) && list.FirstOrDefault(c => !c.Orphan) is { } oldest) oldest.Orphan = true;
                return null;
            }
        }

        /// <summary>这一轮不再要结果了：这一轮结束（Dispose）、被停止，或者启动它的那个 Claude Code 退出了。确认框靠它自动关掉。</summary>
        internal CancellationTokenSource Gone { get; init; }

        public void Dispose()
        {
            sessions.TryRemove(Token, out _);
            try { Gone.Cancel(); } catch (ObjectDisposedException) { }
        }
    }

    static readonly ConcurrentDictionary<string, Session> sessions = new();
    static readonly object gate = new();
    static string pipeName;
    static CancellationTokenSource cts;

    /// <summary>
    /// 这个主体有哪些工具要通过这条通道交给外部智能体：团队里的（看下级会话、派活给下级、申请新建下级）、
    /// 分配给它的服务器，和（用户允许时）面板内容。碰用户文件的工具不走这里——那些由 Claude Code 自己的工具在工作目录里做。
    /// </summary>
    public static List<ToolDef> ToolsFor(Agent agent) =>
        AgentTools.TeamTools(agent).Concat(ServerTools.For(agent)).Concat(PanelTools.For(agent)).ToList();

    /// <summary>为这一轮对话开一个口子。用完（这一轮结束）一定要 Dispose，口令随之作废。</summary>
    /// <param name="gone">另一个“这一轮不要结果了”的信号（比如 Claude Code 进程退出），和这一轮被停止合在一起。</param>
    public static Session Open(Agent agent, RunContext ctx, CancellationToken gone = default)
    {
        Listen();
        var token = Convert.ToHexString(RandomNumberGenerator.GetBytes(24));
        var session = new Session
        {
            Agent = agent, Ctx = ctx, Token = token, Gone = CancellationTokenSource.CreateLinkedTokenSource(ctx.Token, gone),
            Entry = new JsonObject
            {
                ["command"] = Environment.ProcessPath,
                ["args"] = new JsonArray(Switch),
                ["env"] = new JsonObject { [PipeVar] = pipeName, [TokenVar] = token }
            }
        };
        sessions[token] = session;
        return session;
    }

    public static void Stop()
    {
        lock (gate)
        {
            sessions.Clear();
            try { cts?.Cancel(); } catch { }
            cts = null;
        }
    }

    static NamedPipeServerStream NewPipe() => new(pipeName, PipeDirection.InOut,
        NamedPipeServerStream.MaxAllowedServerInstances, PipeTransmissionMode.Byte,
        PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);

    static void Listen()
    {
        lock (gate)
        {
            if (cts != null) return;
            pipeName = $"workpanel-tools-{Environment.ProcessId}-{Convert.ToHexString(RandomNumberGenerator.GetBytes(8)).ToLowerInvariant()}";
            var first = NewPipe();
            cts = new CancellationTokenSource();
            _ = AcceptLoop(first, cts.Token);
        }
    }

    static async Task AcceptLoop(NamedPipeServerStream pipe, CancellationToken ct)
    {
        try
        {
            while (true)
            {
                await pipe.WaitForConnectionAsync(ct);
                _ = Serve(pipe, ct);
                pipe = null;
                pipe = NewPipe();
            }
        }
        catch (OperationCanceledException) { }
        catch { }
        finally
        {
            try { pipe?.Dispose(); } catch { }
        }
    }

    static async Task Serve(NamedPipeServerStream pipe, CancellationToken ct)
    {
        using (pipe)
        {
            try
            {
                var utf8 = new UTF8Encoding(false);
                using var reader = new StreamReader(pipe, utf8, false, 16384, leaveOpen: true);
                using var writer = new StreamWriter(pipe, utf8, 16384, leaveOpen: true) { NewLine = "\n" };
                var writing = new SemaphoreSlim(1, 1);

                // 第一行是口令：对不上（或者十秒内不说）就挂断
                string hello;
                using (var patience = CancellationTokenSource.CreateLinkedTokenSource(ct))
                {
                    patience.CancelAfter(TimeSpan.FromSeconds(10));
                    hello = await reader.ReadLineAsync(patience.Token);
                }
                if (hello == null || !sessions.TryGetValue(hello.Trim(), out var session)) return;

                // 这根管道断了（Claude Code 退出、或者不再等这些结果），正在等的调用一律作废：确认框自动关掉
                using var connection = CancellationTokenSource.CreateLinkedTokenSource(session.Gone.Token);
                var calls = new ConcurrentDictionary<string, CancellationTokenSource>();

                async Task Answer(JsonObject message)
                {
                    var reply = await Handle(session, message, connection.Token, calls);
                    if (reply == null) return;
                    await writing.WaitAsync();
                    try
                    {
                        await writer.WriteLineAsync(reply.ToJsonString(Json));
                        await writer.FlushAsync();
                    }
                    catch { }
                    finally { writing.Release(); }
                }

                try
                {
                    while (true)
                    {
                        var line = await reader.ReadLineAsync(ct);
                        if (line == null) break;
                        if (line.Length == 0) continue;
                        JsonObject message;
                        try { message = JsonNode.Parse(line) as JsonObject; }
                        catch { continue; }
                        if (message != null) _ = Answer(message);       // 各问各答，一个耗时的调用不挡住别的
                    }
                }
                finally
                {
                    try { connection.Cancel(); } catch (ObjectDisposedException) { }
                }
            }
            catch { }
        }
    }

    static string Str(JsonNode node) => node is JsonValue value && value.TryGetValue<string>(out var s) ? s ?? "" : "";

    static async Task<JsonObject> Handle(Session session, JsonObject message, CancellationToken connection,
        ConcurrentDictionary<string, CancellationTokenSource> calls)
    {
        var id = message["id"];
        if (id == null)
        {
            // 通知，不用回。对方说某次调用不要了（比如等太久放弃了）：那次调用作废，它的确认框自动关掉
            if (Str(message["method"]) == "notifications/cancelled" && message["params"]?["requestId"] is JsonNode requestId &&
                calls.TryRemove(requestId.ToJsonString(), out var abandoned))
                try { abandoned.Cancel(); } catch (ObjectDisposedException) { }
            return null;
        }
        JsonObject Result(JsonNode result) => new() { ["jsonrpc"] = "2.0", ["id"] = id.DeepClone(), ["result"] = result };
        JsonObject Error(int code, string text) => new()
        {
            ["jsonrpc"] = "2.0", ["id"] = id.DeepClone(), ["error"] = new JsonObject { ["code"] = code, ["message"] = text }
        };

        try
        {
            switch (Str(message["method"]))
            {
                case "initialize":
                    var wanted = Str(message["params"]?["protocolVersion"]);
                    return Result(new JsonObject
                    {
                        ["protocolVersion"] = Versions.Contains(wanted) ? wanted : Versions[0],
                        ["capabilities"] = new JsonObject { ["tools"] = new JsonObject() },
                        ["serverInfo"] = new JsonObject { ["name"] = ServerName, ["title"] = "Workpanel", ["version"] = "1.0.0" }
                    });

                case "ping":
                    return Result(new JsonObject());

                case "tools/list":
                    var tools = new JsonArray();
                    foreach (var tool in await OnUi(() => Task.FromResult(Alive(session) ? ToolsFor(session.Agent) : new List<ToolDef>())))
                        tools.Add(new JsonObject
                        {
                            ["name"] = tool.Name, ["description"] = tool.Description, ["inputSchema"] = tool.Parameters.DeepClone()
                        });
                    return Result(new JsonObject { ["tools"] = tools });

                case "tools/call":
                {
                    var name = Str(message["params"]?["name"]);
                    var args = (message["params"]?["arguments"] as JsonObject)?.DeepClone() as JsonObject ?? new JsonObject();
                    ToolOutcome outcome;
                    var key = id.ToJsonString();
                    using var call = CancellationTokenSource.CreateLinkedTokenSource(connection);
                    calls[key] = call;
                    var ticket = session.Begin(name, args);
                    // 一次只做一件，确认框不会叠在一起弹。派活给下级除外：几件互不相干的事交给几位下级，可以同时进行
                    var alone = name is not ("delegate_task" or "send_back");
                    try
                    {
                        if (alone) await session.OneAtATime.WaitAsync(call.Token);
                        try
                        {
                            outcome = await OnUi(() => Execute(session, name, args, call.Token));
                        }
                        finally
                        {
                            if (alone) session.OneAtATime.Release();
                        }
                    }
                    catch (OperationCanceledException)
                    {
                        outcome = AgentTools.Abandoned;
                    }
                    catch (Exception ex)
                    {
                        session.Remember(ticket, name, args, ToolOutcome.Fail("工作台执行时出错：" + ex.Message, "出错"));    // 和 Begin 配对
                        throw;
                    }
                    finally
                    {
                        calls.TryRemove(key, out _);
                    }
                    session.Remember(ticket, name, args, outcome);
                    return Result(new JsonObject
                    {
                        ["content"] = new JsonArray(new JsonObject { ["type"] = "text", ["text"] = outcome.Text }),
                        ["isError"] = outcome.IsError
                    });
                }

                default:
                    return Error(-32601, "Method not found");
            }
        }
        catch (Exception ex)
        {
            return Error(-32603, ex.Message);
        }
    }

    static bool Alive(Session session) => sessions.ContainsKey(session.Token) && !session.Gone.IsCancellationRequested;

    /// <summary>真正执行：在界面线程上，走和别的 AI 完全一样的闸门（权限、确认框、备份、记录）。</summary>
    /// <param name="call">这次调用还要不要结果：对方放弃了、管道断了、这一轮结束了，都会让它取消。</param>
    static async Task<ToolOutcome> Execute(Session session, string name, JsonObject args, CancellationToken call)
    {
        if (!Alive(session) || call.IsCancellationRequested) return ToolOutcome.Fail("这一轮对话已经结束或被停止了，没有执行。", "这一轮已经结束");
        // 这条通道只交出去 ToolsFor 里的工具；别的名字一律不认
        if (ToolsFor(session.Agent).All(t => t.Name != name))
            return ToolOutcome.Fail($"没有授权使用 {name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "未授权");
        // 这次调用自己的“还要不要结果”：这一轮没了或者对方放弃了，它就取消——确认框自动关掉，交下去的下级任务也跟着停
        var cts = CancellationTokenSource.CreateLinkedTokenSource(session.Gone.Token, call);
        var ctx = new RunContext { Cts = cts, Depth = session.Ctx.Depth, Job = session.Ctx.Job };     // 验收、打回：和这一轮共用同一份
        try
        {
            return await AgentTools.ExecuteAsync(session.Agent, new ToolCall { Id = "", Name = name, Args = args, RawArgs = args.ToJsonString(Json) }, ctx);
        }
        catch (OperationCanceledException)
        {
            return ToolOutcome.Fail("用户停止了这一轮，操作没有完成。", "已停止");
        }
        finally
        {
            try { cts.Cancel(); } catch (ObjectDisposedException) { }
            cts.Dispose();
        }
    }

    static Task<T> OnUi<T>(Func<Task<T>> work)
    {
        var dispatcher = Application.Current?.Dispatcher ?? throw new InvalidOperationException("工作台正在关闭。");
        return dispatcher.InvokeAsync(work).Task.Unwrap();
    }
}
