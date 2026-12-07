using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;
using Workpanel.Views;

namespace Workpanel;

/// <summary>
/// 外部智能体接入，走 ACP（Agent Client Protocol）v1：工作台在本机启动对方的程序（比如 dsh --profile acp），
/// 通过它的标准输入输出收发消息。和普通 AI 的区别是：
///   普通 AI   —— 工作台自己跑“想 → 用工具 → 再想”的循环，工具由工作台执行，权限由工作台强制。
///   外部智能体 —— 整个循环和所有工具都在对方那边。工作台只负责递话、显示进展，
///                以及在对方“请求许可”时按主体的权限设置把关。对方不来问的操作，工作台拦不住。
/// </summary>
public static class Acp
{
    static readonly Dictionary<string, AcpConnection> live = new();
    static readonly Dictionary<string, Task<AcpConnection>> opening = new();

    static Task<AcpConnection> EnsureAsync(AiProfile ai)
    {
        if (live.TryGetValue(ai.Id, out var existing))
        {
            // 用户改过启动命令、参数或环境变量（比如刚填了密钥）：空闲时换成按新设置启动的程序
            if (existing.Signature == AcpConnection.SignatureOf(ai) || !existing.Turns.IsEmpty)
                return Task.FromResult(existing);
            Disconnect(ai);
        }
        if (opening.TryGetValue(ai.Id, out var running)) return running;

        async Task<AcpConnection> Open()
        {
            var conn = new AcpConnection(ai);
            try
            {
                await conn.OpenAsync();
                conn.Closed += () => { if (live.TryGetValue(ai.Id, out var c) && c == conn) live.Remove(ai.Id); };
                live[ai.Id] = conn;
                return conn;
            }
            catch
            {
                conn.Dispose();
                throw;
            }
            finally
            {
                opening.Remove(ai.Id);
            }
        }

        var task = Open();
        if (!task.IsCompleted) opening[ai.Id] = task;
        return task;
    }

    /// <summary>设置页的“测试连接”：重新启动对方的程序并握手，不发任何任务（不花钱）。</summary>
    public static async Task<string> TestAsync(AiProfile ai)
    {
        Disconnect(ai);
        var conn = await EnsureAsync(ai);
        var summary = $"已连上「{conn.AgentName}」。" + (conn.CanResume ? "它支持重启后接着之前的会话。" : "它不支持恢复会话，工作台重启后它会忘记之前聊过的内容。");

        // 握手不会检查模型的密钥，要等真正发任务时才知道。对 DSH 先帮用户看一眼，免得聊天时才报错。
        if (IsDsh(ai, conn) && !DshKeyLikelyConfigured(ai))
            summary += "\n注意：还没有发现 DeepSeek 的 API 密钥，发任务时会失败。请在上面的“环境变量”里写一行 DEEPSEEK_API_KEY=你的密钥，再点一次「测试连接」。（如果你已经在 DSH 自己的界面里配过密钥，可以忽略这条。）";
        return summary;
    }

    static bool IsDsh(AiProfile ai, AcpConnection conn) =>
        conn.AgentName.Contains("deepseek", StringComparison.OrdinalIgnoreCase) ||
        Path.GetFileNameWithoutExtension(ai.Command ?? "").Equals("dsh", StringComparison.OrdinalIgnoreCase);

    static bool DshKeyLikelyConfigured(AiProfile ai)
    {
        var env = Mcp.ParsePairs(ai.Env, '=');
        if (env.TryGetValue("DEEPSEEK_API_KEY", out var key) && key.Length > 0) return true;
        if (!string.IsNullOrEmpty(Environment.GetEnvironmentVariable("DEEPSEEK_API_KEY"))) return true;
        try
        {
            var home = env.TryGetValue("DSH_HOME", out var h) && h.Length > 0 ? h
                : Environment.GetEnvironmentVariable("DSH_HOME") is { Length: > 0 } e ? e
                : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".dsh");
            // DSH 自己保存密钥的地方（由它的界面写入）
            return Directory.Exists(home) && Directory.EnumerateFiles(home, "*credential*", SearchOption.TopDirectoryOnly).Any();
        }
        catch { return false; }
    }

    /// <summary>把对方的报错翻成用户能照着做的话；认不出来的原样带上。</summary>
    static string Friendly(AiProfile ai, string message)
    {
        if (message.Contains("no API key", StringComparison.OrdinalIgnoreCase) || message.Contains("DEEPSEEK_API_KEY"))
            return $"「{ai.Name}」还没有配置模型的 API 密钥。请点左下角「设置」→ 选中它 → 在“环境变量”里写一行 DEEPSEEK_API_KEY=你的密钥，再回来重试。（对方的原话：{message}）";
        return "外部智能体报告出错：" + message;
    }

    public static void Disconnect(AiProfile ai)
    {
        if (live.Remove(ai.Id, out var conn)) conn.Dispose();
    }

    public static void DisposeAll()
    {
        foreach (var conn in live.Values.ToList()) conn.Dispose();
        live.Clear();
    }

    /// <summary>把一条消息交给由外部智能体驱动的主体，等它干完，返回它最后说的话。</summary>
    /// <summary>
    /// 请对方停下这一段（session/cancel）。不等它写完：前面一条很长的请求还卡在管道里（对方不读输入了）的话，
    /// 这里也会一直卡着，“停止”和“十秒还没停下”就永远轮不到。返回写的任务，好看出是不是一直没写进去。
    /// </summary>
    static Task SendCancel(AcpConnection conn, string sessionId)
    {
        var sent = conn.NotifyAsync("session/cancel", new JsonObject { ["sessionId"] = sessionId });
        sent.ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
        return sent;
    }

    /// <summary>十秒了连“请停下”都没写进去：对方已经不读输入了。结束这个程序，下次重新启动，不再用这条卡死的连接。</summary>
    static void DropIfStuck(AiProfile ai, AcpConnection conn, Task cancelSent)
    {
        if (!cancelSent.IsCompleted && live.TryGetValue(ai.Id, out var current) && current == conn) Disconnect(ai);
    }

    public static async Task<string> RunAsync(Agent agent, AiProfile ai, string text, Agent from, RunContext ctx, LiveRun live)
    {
        var ct = ctx.Cts.Token;
        var conn = await EnsureAsync(ai);
        ct.ThrowIfCancellationRequested();

        var (sessionId, isNew) = await conn.EnsureSessionAsync(agent);
        var prompt = new StringBuilder();
        // 对方有自己的记忆，所以只在新会话的第一句话里交代一次“你是谁”
        if (isNew) prompt.AppendLine(Preface(agent)).AppendLine();
        if (from != null) prompt.AppendLine($"【上级「{from.Name}」交给你的任务】");
        prompt.Append(text);
        var lastText = "";

        while (true)
        {
            // 开工之前用户就插了话：一起交过去
            if (live.HasPending)
            {
                var early = live.Take();
                prompt.AppendLine().AppendLine().Append(LiveRun.Wrap(early));
                foreach (var note in early) LiveRun.Delivered(note);
            }

            // 每一段有自己的取消开关：用户插话时只停这一段，开着的确认框跟着关掉
            using var stepCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            var turn = new AcpTurn(agent, ctx.Step(stepCts));
            conn.Turns[sessionId] = turn;
            // 接着往下走的代码不在用户点按钮的那一刻、在按钮的处理过程里直接跑
            var steered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
            void OnArrived() => steered.TrySetResult();
            live.Arrived += OnArrived;
            try
            {
                var request = conn.RequestAsync("session/prompt", new JsonObject
                {
                    ["sessionId"] = sessionId,
                    ["prompt"] = new JsonArray(new JsonObject { ["type"] = "text", ["text"] = prompt.ToString() })
                });

                var cancelled = new TaskCompletionSource();
                using var registration = ct.Register(() => cancelled.TrySetResult());
                var first = await Task.WhenAny(request, cancelled.Task, steered.Task);
                if (first == cancelled.Task)
                {
                    // 用户点了停止：通知对方，再等它收尾（它会把这一轮以“已取消”结束）
                    var cancelSent = SendCancel(conn, sessionId);
                    await Task.WhenAny(request, Task.Delay(TimeSpan.FromSeconds(10)));
                    DropIfStuck(ai, conn, cancelSent);
                    throw new OperationCanceledException(ct);
                }
                if (first == steered.Task)
                {
                    // 用户插话：对方没法边做边听，先请它停下这一段，再把话交过去。之前做过的它都记得
                    try { stepCts.Cancel(); } catch (ObjectDisposedException) { }
                    // 手头还没做完的操作：是用户叫停的，不是失败（先写上，对方随后报来的“失败”就不再盖上去）
                    foreach (var (line, _, _) in turn.Tools.Values)
                        if (!line.Content.Contains("  →  ")) line.Content += "  →  被打断";
                    var cancelSent = SendCancel(conn, sessionId);
                    var stopped = await Task.WhenAny(request, cancelled.Task, Task.Delay(TimeSpan.FromSeconds(10)));
                    if (stopped == cancelled.Task) throw new OperationCanceledException(ct);
                    if (stopped != request)
                    {
                        DropIfStuck(ai, conn, cancelSent);
                        throw new InvalidOperationException("请外部智能体停下来接着听你插的话，它等了十秒也没停下。这句插话没能交给它。");
                    }
                    try { await request; } catch (AcpError) { }       // 停下时报个错也不要紧
                    if (turn.LastText.Length > 0) lastText = turn.LastText;
                    var notes = live.Take();
                    prompt = new StringBuilder(LiveRun.Wrap(notes, stopped: true));
                    foreach (var note in notes) LiveRun.Delivered(note);
                    continue;
                }

                JsonObject result;
                try { result = await request; }
                catch (AcpError e) { throw new InvalidOperationException(Friendly(ai, e.Message)); }
                if (turn.LastText.Length > 0) lastText = turn.LastText;
                // 它刚做完，用户正好插了话：接着交过去
                if (live.HasPending)
                {
                    var notes = live.Take();
                    prompt = new StringBuilder(LiveRun.Wrap(notes));
                    foreach (var note in notes) LiveRun.Delivered(note);
                    continue;
                }

                var stop = result["stopReason"]?.GetValue<string>() ?? "";
                var stopNote = stop switch
                {
                    "refusal" => "（对方拒绝了这次请求）",
                    "max_tokens" => "（达到对方的输出长度上限，回答可能不完整）",
                    "max_turn_requests" => "（对方这一轮已经连续操作了太多步，先停下了）",
                    "cancelled" => "（已停止）",
                    _ => null
                };
                if (stopNote != null) agent.Messages.Add(new ChatMessage { Role = "tool", AiName = agent.Name, Content = stopNote });
                else if (lastText.Length == 0)
                    agent.Messages.Add(new ChatMessage { Role = "tool", AiName = agent.Name, Content = "（对方没有返回文字）" });
                return lastText;
            }
            finally
            {
                live.Arrived -= OnArrived;
                conn.Turns.TryRemove(sessionId, out _);
                // 先取消再释放：这一段因为出错、停止或者插话结束时，还开着的确认框照样自己关掉
                // （只释放不取消的话，它和整轮的联系就断了，整轮结束时也关不掉它）
                try { stepCts.Cancel(); } catch (ObjectDisposedException) { }
            }
        }
    }

    static string Preface(Agent agent)
    {
        var sb = new StringBuilder($"（背景：你现在接入了用户的个人 AI 工作台，在这里的名字是「{agent.Name}」。");
        if (!string.IsNullOrWhiteSpace(agent.Role)) sb.Append($"用户给你的职责是：{agent.Role.Trim()}。");
        var boss = Org.Parent(agent);
        if (boss != null) sb.Append($"你的上级是「{boss.Name}」，它或用户都可能给你布置任务。");
        return sb.Append("）").ToString();
    }

    /// <summary>
    /// 外部智能体的工作目录：主体设置了就用它的；没设置就给一个专属的空文件夹，避免它在用户的文件里乱逛。
    /// 专属文件夹不在工作台的数据和程序文件夹里（见 AgentTools.PrivateRoot）。
    /// </summary>
    public static string WorkspaceOf(Agent agent) => AgentTools.ExternalWorkDir(agent) ?? AgentTools.PrivateFolder(agent);
}

/// <summary>一轮对话进行中的状态：正在写的那条回复、各个操作在界面上的那一行。</summary>
sealed class AcpTurn
{
    public Agent Agent { get; }
    public RunContext Ctx { get; }
    public ChatMessage Reply { get; set; }
    public string ReplyId { get; set; }
    public string LastText { get; set; } = "";
    public Dictionary<string, (ChatMessage line, string kind, string title)> Tools { get; } = new();

    public AcpTurn(Agent agent, RunContext ctx)
    {
        Agent = agent;
        Ctx = ctx;
    }
}

class AcpError : Exception
{
    public int Code { get; }
    public AcpError(int code, string message) : base(message) => Code = code;
}
