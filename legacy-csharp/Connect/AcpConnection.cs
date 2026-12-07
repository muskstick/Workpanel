using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows.Threading;
using Workpanel.Views;

namespace Workpanel;

sealed class AcpConnection : IDisposable
{
    static readonly TimeSpan OpenTimeout = TimeSpan.FromSeconds(120);

    readonly AiProfile ai;
    readonly Dispatcher ui = System.Windows.Application.Current.Dispatcher;
    readonly ConcurrentDictionary<long, TaskCompletionSource<JsonObject>> pending = new();
    StdioPipe pipe;
    long nextId;
    volatile bool disposed;
    JsonObject capabilities = new();

    /// <summary>sessionId → 正在进行的那一轮。</summary>
    public ConcurrentDictionary<string, AcpTurn> Turns { get; } = new();
    public string AgentName { get; private set; } = "";
    public bool CanResume => (capabilities["sessionCapabilities"] as JsonObject)?["resume"] != null;
    bool CanHttpMcp => (capabilities["mcpCapabilities"] as JsonObject)?["http"] is JsonValue v && v.TryGetValue<bool>(out var b) && b;
    public event Action Closed;

    /// <summary>启动时用的命令、参数、环境变量。之后设置变了，就知道该重新启动了。</summary>
    public string Signature { get; }
    public static string SignatureOf(AiProfile ai) => ai.Command + "\n" + string.Join("\n", ai.Args) + "\n\n" + ai.Env;

    public AcpConnection(AiProfile ai)
    {
        this.ai = ai;
        Signature = SignatureOf(ai);
    }

    // ───────────────────────── 启动与握手 ─────────────────────────

    public async Task OpenAsync()
    {
        var workDir = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var file = Proc.Resolve(ai.Command, workDir)
            ?? throw new InvalidOperationException(
                $"找不到命令「{ai.Command}」。请确认对应的程序已经安装（DSH 的安装方法：npm install -g @deepseek-ai/dsh），或者填写完整路径。");

        await Net.ReadyAsync(ai);       // 用的是代理 API 时，先把代理取好，再交给外部程序

        pipe = StdioPipe.Start(file, ai.Args, workDir, ai.Command, env =>
        {
            Net.ApplyProxyEnv(ai, env);         // 这个 AI 单独设了代理的话，交给外部程序
            foreach (var (key, value) in Mcp.ParsePairs(ai.Env, '=')) env[key] = value;
        });
        pipe.Listen(
            // 所有消息都排队到界面线程按到达顺序处理，这样“最后一段文字”一定先于“这一轮结束”。
            message => ui.BeginInvoke(() => Handle(message)),
            detail => ui.BeginInvoke(() =>
            {
                foreach (var id in pending.Keys.ToList())
                    if (pending.TryRemove(id, out var tcs)) tcs.TrySetException(new InvalidOperationException("和外部智能体的连接断了：" + detail));
                if (!disposed) Closed?.Invoke();
            }));

        // 握手：报上协议版本和我们支持什么。文件读写、终端这些“让对方借用工作台的手”的能力暂不提供，
        // 对方会用它自己的工具。
        var init = RequestAsync("initialize", new JsonObject
        {
            ["protocolVersion"] = 1,
            ["clientCapabilities"] = new JsonObject(),
            ["clientInfo"] = new JsonObject { ["name"] = "workpanel", ["title"] = "Workpanel 工作台", ["version"] = "1.0.0" }
        });
        if (await Task.WhenAny(init, Task.Delay(OpenTimeout)) != init)
            throw new TimeoutException("等了两分钟，对方的程序没有响应。" + pipe.Tail());
        var result = await init;

        var version = result["protocolVersion"] is JsonValue pv && pv.TryGetValue<int>(out var n) ? n : 0;
        if (version != 1)
            throw new InvalidOperationException($"对方使用的是 ACP 协议第 {version} 版，工作台目前只支持第 1 版。");
        capabilities = result["agentCapabilities"]?.DeepClone() as JsonObject ?? new JsonObject();
        var info = result["agentInfo"] as JsonObject;
        AgentName = (info?["title"]?.GetValue<string>() ?? info?["name"]?.GetValue<string>() ?? ai.Name) +
                    (info?["version"] != null ? " " + info["version"] : "");

        // 对方要求登录时，这里无法代办（需要它自己的登录流程）
        if (result["authMethods"] is JsonArray { Count: > 0 } methods)
        {
            try { await RequestAsync("authenticate", new JsonObject { ["methodId"] = methods[0]?["id"]?.DeepClone() }); }
            catch (Exception ex)
            {
                throw new InvalidOperationException("对方要求先登录，工作台代办不了：" + ex.Message +
                                                    " 请先在命令行里单独运行一次这个程序完成登录，或在“环境变量”里提供它需要的密钥。");
            }
        }
    }

    // ───────────────────────── 会话 ─────────────────────────

    /// <summary>主体在对方那边对应一个会话。能接着旧的就接着，否则新开一个。</summary>
    public async Task<(string sessionId, bool isNew)> EnsureSessionAsync(Agent agent)
    {
        var cwd = Acp.WorkspaceOf(agent);
        // 外部智能体自己读写文件、不来逐个请求许可，工作台没法在工作目录里划出禁区：
        // 工作目录（或给它的专属文件夹）和工作台自己的文件夹（数据、程序、各主体的专属文件夹）重叠时，只能整个拒绝
        if (AgentTools.FenceClash(agent, cwd) is { } fence)
            throw new InvalidOperationException(
                AgentTools.ExternalWorkDir(agent) == null
                    ? $"工作台给这个主体准备的专属文件夹（{cwd}）落在了工作台自己的数据或程序文件夹里。它由外部智能体驱动，工作台没法替它挡住那里的文件，" +
                      "请到「AI 团队」里给它选一个不包含这些文件夹的工作目录。"
                    : AgentTools.IsPrivateFence(fence)
                        ? $"这个主体的工作目录和工作台给各个主体准备的专属文件夹（{fence.path}）重叠。它由外部智能体驱动，工作台没法替它挡住别的主体放在那里的文件，" +
                          "请到「AI 团队」里给它换一个工作目录。"
                        : "这个主体的工作目录把工作台自己的数据或程序文件夹也包了进去。它由外部智能体驱动，工作台没法替它挡住里面的文件，" +
                          "请到「AI 团队」里给它换一个不包含这些文件夹的工作目录。（由 Claude Code 驱动的主体可以用这样的工作目录。）");
        var servers = McpServersFor(agent);

        if (agent.AcpSessionAi == ai.Id && agent.AcpSessionId.Length > 0)
        {
            if (sessionsOpenHere.Contains(agent.AcpSessionId)) return (agent.AcpSessionId, false);
            if (CanResume)
            {
                try
                {
                    await RequestAsync("session/resume", new JsonObject
                    {
                        ["sessionId"] = agent.AcpSessionId, ["cwd"] = cwd, ["mcpServers"] = servers.DeepClone()
                    });
                    sessionsOpenHere.Add(agent.AcpSessionId);
                    return (agent.AcpSessionId, false);
                }
                catch (AcpError)
                {
                    // 旧会话在对方那边已经不存在了（比如被清理），那就新开
                }
            }
        }

        var created = await RequestAsync("session/new", new JsonObject { ["cwd"] = cwd, ["mcpServers"] = servers });
        var id = created["sessionId"]?.GetValue<string>()
            ?? throw new InvalidOperationException("对方没有返回会话编号。");
        agent.AcpSessionId = id;
        agent.AcpSessionAi = ai.Id;
        sessionsOpenHere.Add(id);
        Store.Save();
        return (id, true);
    }

    readonly HashSet<string> sessionsOpenHere = new();

    /// <summary>把用户授权给这个主体的 MCP 服务转交给对方，由对方自己去连接和使用。</summary>
    JsonArray McpServersFor(Agent agent)
    {
        static JsonArray Pairs(Dictionary<string, string> pairs)
        {
            var array = new JsonArray();
            foreach (var (k, v) in pairs) array.Add(new JsonObject { ["name"] = k, ["value"] = v });
            return array;
        }

        var list = new JsonArray();
        foreach (var s in Mcp.ServersFor(agent))
        {
            if (s.Transport == "http")
            {
                if (!CanHttpMcp) continue;       // 对方没声明支持网址型的 MCP 服务
                list.Add(new JsonObject
                {
                    ["type"] = "http", ["name"] = s.Name, ["url"] = s.Url,
                    ["headers"] = Pairs(Mcp.ParsePairs(s.Headers, ':'))
                });
            }
            else
            {
                var dir = string.IsNullOrWhiteSpace(s.WorkDir) ? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile) : s.WorkDir;
                var file = Proc.Resolve(s.Command, dir);
                if (file == null) continue;      // 规范要求给绝对路径，找不到就不转交
                var args = new JsonArray();
                foreach (var a in s.Args) args.Add(a);
                list.Add(new JsonObject
                {
                    ["name"] = s.Name, ["command"] = file, ["args"] = args,
                    ["env"] = Pairs(Mcp.ParsePairs(s.Env, '='))
                });
            }
        }
        return list;
    }

    // ───────────────────────── 对方发来的进展 ─────────────────────────

    void OnUpdate(JsonObject p)
    {
        var sessionId = p["sessionId"]?.GetValue<string>();
        if (sessionId == null || !Turns.TryGetValue(sessionId, out var turn)) return;
        if (p["update"] is not JsonObject update) return;
        var agent = turn.Agent;

        switch (update["sessionUpdate"]?.GetValue<string>())
        {
            case "agent_thought_chunk":
            {
                // 对方的思考过程：显示在接下来那条回答的气泡里（用户关掉了显示时不建气泡、不收集）
                var thought = TextOf(update["content"]);
                if (thought.Length == 0 || !Store.Config.ShowThinking) break;
                if (turn.Reply == null)
                {
                    turn.Reply = new ChatMessage { Role = "assistant", AiName = agent.Name, Content = "" };
                    turn.ReplyId = null;
                    agent.Messages.Add(turn.Reply);
                }
                turn.Reply.AddThinking(thought);
                break;
            }

            case "agent_message_chunk":
            {
                var text = TextOf(update["content"]);
                if (text.Length == 0) break;
                var messageId = update["messageId"]?.ToString();
                // 换了一条消息（或中间插了操作）就另起一个气泡。
                // 只有思考、还没有正文的气泡不算“上一条消息”：正文接着放进去。
                if (turn.Reply == null || (messageId != null && messageId != turn.ReplyId && turn.Reply.HasContent))
                {
                    turn.Reply = new ChatMessage { Role = "assistant", AiName = agent.Name, Content = "" };
                    agent.Messages.Add(turn.Reply);
                }
                if (messageId != null) turn.ReplyId = messageId;
                turn.Reply.Content += text;
                turn.Reply.ThinkingOpen = false;
                turn.LastText = turn.Reply.Content;
                break;
            }

            case "tool_call":
            {
                var id = update["toolCallId"]?.ToString() ?? "";
                var title = update["title"]?.GetValue<string>() ?? update["name"]?.GetValue<string>() ?? "执行操作";
                var kind = update["kind"]?.GetValue<string>() ?? "other";
                var line = new ChatMessage { Role = "tool", AiName = agent.Name, Content = "🔧 " + title };
                agent.Messages.Add(line);
                turn.Tools[id] = (line, kind, title);
                turn.Reply = null;
                ApplyStatus(line, update["status"]?.GetValue<string>());
                break;
            }

            case "tool_call_update":
            {
                var id = update["toolCallId"]?.ToString() ?? "";
                if (!turn.Tools.TryGetValue(id, out var entry)) break;
                if (update["kind"] is JsonValue k && k.TryGetValue<string>(out var kind)) entry.kind = kind;
                if (update["title"] is JsonValue t && t.TryGetValue<string>(out var title) && title != entry.title)
                {
                    entry.line.Content = entry.line.Content.Replace(entry.title, title);
                    entry.title = title;
                }
                turn.Tools[id] = entry;
                ApplyStatus(entry.line, update["status"]?.GetValue<string>());
                break;
            }
            // 思考过程、计划、用量等其余更新目前不显示
        }
    }

    static void ApplyStatus(ChatMessage line, string status)
    {
        if (line.Content.Contains("  →  ")) return;        // 已经有结论了
        if (status == "completed") line.Content += "  →  完成";
        else if (status == "failed") { line.Content += "  →  失败"; line.IsError = true; }
    }

    static string TextOf(JsonNode content) =>
        content is JsonObject o && o["type"]?.GetValue<string>() == "text" ? o["text"]?.GetValue<string>() ?? "" : "";

    // ───────────────────────── 对方请求许可 ─────────────────────────

    /// <summary>允许时写进 audit.log 的说明：用户完全放开了，所以没有弹框问。</summary>
    const string Unasked = "完全放开，没有询问";

    /// <summary>
    /// 对方在动手前来问“可以吗”。按主体的权限设置回答：
    ///   看文件 → 至少要有“只能查看”；改文件 → 要有修改权限（“每次先问我”时弹窗）；
    ///   运行命令 → 要开了“允许运行命令”，且每次都弹窗；其他说不清的操作 → 一律弹窗问用户。
    /// 用户对这个主体打开了“本机完全放开”时，改文件、运行命令和其他说不清的操作都直接允许，不弹窗。
    /// </summary>
    Task<JsonObject> OnRequest(string method, JsonObject p)
    {
        if (method != "session/request_permission")
            throw new AcpError(-32601, "Method not found");

        var sessionId = p["sessionId"]?.GetValue<string>() ?? "";
        var toolCall = p["toolCall"] as JsonObject ?? new JsonObject();
        var options = (p["options"] as JsonArray)?.OfType<JsonObject>().ToList() ?? new();
        if (!Turns.TryGetValue(sessionId, out var turn))
            return Task.FromResult(Outcome(null));      // 没有进行中的任务：按“已取消”回答

        var agent = turn.Agent;
        var id = toolCall["toolCallId"]?.ToString() ?? "";
        turn.Tools.TryGetValue(id, out var known);
        var kind = toolCall["kind"]?.GetValue<string>() ?? known.kind ?? "other";
        var title = toolCall["title"]?.GetValue<string>() ?? known.title ?? "执行一个操作";
        // 这一轮结束或被停止时，开着的确认框自己关掉；之后再点“允许”也不算数
        var cancel = turn.Ctx.Token;

        bool allow;
        string reason;
        switch (kind)
        {
            case "think":
                allow = true; reason = "";
                break;
            case "read":
            case "search":
                allow = agent.Files >= CodeAccess.ReadOnly;
                reason = "这个主体没有查看文件的权限";
                break;
            case "edit":
            case "delete":
            case "move":
                if (agent.Files < CodeAccess.WriteConfirm) { allow = false; reason = "这个主体没有修改文件的权限"; }
                else if (agent.Files == CodeAccess.WriteAuto || turn.Ctx.ApproveAllWrites) { allow = true; reason = agent.FullLocal ? Unasked : ""; }
                else
                {
                    var answer = ConfirmDialog.Ask(agent.Name, "想" + KindText(kind), Detail(title, kind, toolCall), offerAll: true, cancel: cancel);
                    if (answer == ConfirmResult.AllowAll) turn.Ctx.ApproveAllWrites = true;
                    allow = answer != ConfirmResult.Deny;
                    reason = "用户拒绝了";
                }
                break;
            case "execute":
                if (!agent.Commands) { allow = false; reason = "这个主体没有运行命令的权限"; }
                else if (agent.CommandsUnconfirmed) { allow = true; reason = Unasked; }      // 用户对它完全放开了
                else
                {
                    allow = ConfirmDialog.Ask(agent.Name, "想运行一条命令", Detail(title, kind, toolCall), offerAll: false, cancel: cancel) != ConfirmResult.Deny;
                    reason = "用户拒绝了";
                }
                break;
            default:
                // 联网、切换模式，以及对方没说清类别的操作：不猜，直接问用户（完全放开了就不问）
                if (agent.FullLocal) { allow = true; reason = Unasked; break; }
                allow = ConfirmDialog.Ask(agent.Name, "想执行一个操作", Detail(title, kind, toolCall), offerAll: false, cancel: cancel) != ConfirmResult.Deny;
                reason = "用户拒绝了";
                break;
        }

        // 确认框开着的时候这一轮已经结束（或被停止、换成了新的一轮）：按“已取消”回答，不把迟到的“允许”交出去
        if (cancel.IsCancellationRequested || !Turns.TryGetValue(sessionId, out var still) || still != turn)
        {
            Store.Audit(agent, $"外部智能体请求许可：{KindText(kind)} · {title}", "作废：这一轮已经结束");
            return Task.FromResult(Outcome(null));
        }

        if (known.line != null && !allow) { known.line.Content += $"  →  已拒绝（{reason}）"; known.line.IsError = true; }
        Store.Audit(agent, $"外部智能体请求许可：{KindText(kind)} · {title}", allow ? (reason == Unasked ? "允许（" + Unasked + "）" : "允许") : "拒绝：" + reason);

        // 只选“这一次”的选项。“以后都允许”由对方记住且范围由对方决定，工作台不替用户做这种承诺。
        var wanted = allow ? "allow_once" : "reject_once";
        var fallback = allow ? "allow_always" : "reject_always";
        var option = options.FirstOrDefault(o => o["kind"]?.GetValue<string>() == wanted)
                     ?? (allow ? null : options.FirstOrDefault(o => o["kind"]?.GetValue<string>() == fallback));
        return Task.FromResult(Outcome(option?["optionId"]?.GetValue<string>()));
    }

    static JsonObject Outcome(string optionId) => new()
    {
        ["outcome"] = optionId == null
            ? new JsonObject { ["outcome"] = "cancelled" }
            : new JsonObject { ["outcome"] = "selected", ["optionId"] = optionId }
    };

    static string KindText(string kind) => kind switch
    {
        "read" => "查看文件", "search" => "搜索文件", "edit" => "修改文件", "delete" => "删除文件",
        "move" => "移动或重命名文件", "execute" => "运行命令", "fetch" => "访问网络", "think" => "思考",
        "switch_mode" => "切换工作模式", _ => "执行一个操作"
    };

    /// <summary>确认框里显示的内容：对方自己的说法只作参考，涉及的路径和原始参数原样完整列出。</summary>
    static string Detail(string title, string kind, JsonObject toolCall)
    {
        var sb = new StringBuilder();
        sb.AppendLine("类别：" + KindText(kind));
        sb.AppendLine("对方的描述：" + title);
        if (toolCall["locations"] is JsonArray locations && locations.Count > 0)
        {
            sb.AppendLine().AppendLine("──── 涉及的位置 ────");
            foreach (var l in locations.OfType<JsonObject>()) sb.AppendLine(l["path"]?.ToString());
        }
        if (toolCall["rawInput"] is { } raw)
        {
            sb.AppendLine().AppendLine("──── 它要执行的具体内容 ────");
            sb.AppendLine(raw.ToJsonString(new JsonSerializerOptions
            {
                WriteIndented = true,
                Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
            }));
        }
        sb.AppendLine().Append("这个操作由外部智能体自己执行，工作台无法限制它的实际范围。");
        return sb.ToString();
    }

    // ───────────────────────── 收发消息 ─────────────────────────

    async void Handle(JsonObject message)
    {
        var method = message["method"]?.GetValue<string>();
        var idNode = message["id"];

        if (method == null)
        {
            // 对我们之前请求的答复
            if (idNode is JsonValue v && v.TryGetValue<long>(out var id) && pending.TryRemove(id, out var tcs))
            {
                if (message["error"] is JsonObject error)
                    tcs.TrySetException(new AcpError(
                        error["code"] is JsonValue c && c.TryGetValue<int>(out var code) ? code : 0,
                        error["message"]?.GetValue<string>() ?? "对方返回了错误"));
                else
                    tcs.TrySetResult(message["result"] as JsonObject ?? new JsonObject());
            }
            return;
        }

        var parameters = message["params"] as JsonObject ?? new JsonObject();
        if (idNode == null)
        {
            if (method == "session/update")
                try { OnUpdate(parameters); } catch { }
            return;
        }

        // 对方向我们发起的请求，必须答复
        var reply = new JsonObject { ["jsonrpc"] = "2.0", ["id"] = idNode.DeepClone() };
        try
        {
            reply["result"] = await OnRequest(method, parameters);
        }
        catch (AcpError e)
        {
            reply["error"] = new JsonObject { ["code"] = e.Code, ["message"] = e.Message };
        }
        catch (Exception e)
        {
            reply["error"] = new JsonObject { ["code"] = -32603, ["message"] = e.Message };
        }
        try { await pipe.WriteAsync(reply); } catch { }
    }

    public Task<JsonObject> RequestAsync(string method, JsonObject parameters)
    {
        var id = Interlocked.Increment(ref nextId);
        var tcs = new TaskCompletionSource<JsonObject>();
        pending[id] = tcs;
        _ = pipe.WriteAsync(new JsonObject { ["jsonrpc"] = "2.0", ["id"] = id, ["method"] = method, ["params"] = parameters })
            .ContinueWith(t =>
            {
                if (t.IsFaulted && pending.TryRemove(id, out var failed))
                    failed.TrySetException(new InvalidOperationException("无法把消息发给外部智能体：" + t.Exception?.GetBaseException().Message + pipe.Tail()));
            });
        return tcs.Task;
    }

    public Task NotifyAsync(string method, JsonObject parameters) =>
        pipe.WriteAsync(new JsonObject { ["jsonrpc"] = "2.0", ["method"] = method, ["params"] = parameters });

    public void Dispose()
    {
        if (disposed) return;
        disposed = true;
        pipe?.Close(2000);
    }
}
