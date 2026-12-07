using System.Text;

namespace Workpanel;

/// <summary>
/// 正在进行的一轮。用户在它干活时插的话（见 AgentRunner.Steer）先放在这里，由各自的做法在合适的时候交给 AI：
/// 直接接入的模型在下一步开始前；Claude Code 交给它自己，它做完手头这一步就会看到；外部智能体没法边做边听，先停下这一步再交。
/// 只在界面线程上用。
/// </summary>
public sealed class LiveRun
{
    public sealed class Interjection
    {
        public string Text { get; init; } = "";
        /// <summary>用户点的是“打断并发送”：马上停下手头这一步。</summary>
        public bool Interrupt { get; init; }
        /// <summary>界面上跟在这句话后面的那行小字：等着交给它 → 交给它了 / 没送到。</summary>
        public ChatMessage Line { get; init; }
        /// <summary>这句话自己的气泡。没送到时标出来，以后的轮次也不再当成用户说过的话交给模型。</summary>
        public ChatMessage Bubble { get; init; }
        /// <summary>已经有了结论（交给它了，或者没送到）。</summary>
        public bool Settled { get; set; }
    }

    readonly List<Interjection> inbox = new();
    readonly List<Interjection> all = new();       // 这一轮里所有的插话，结束时还没有结论的都说清楚

    public LiveRun(RunContext ctx) => Ctx = ctx;

    public RunContext Ctx { get; }
    /// <summary>直接接入的模型正在走的这一步；“打断”就是取消它。</summary>
    public CancellationTokenSource Step { get; set; }
    /// <summary>来了新的插话（Claude Code、外部智能体在这里接着处理）。</summary>
    public event Action Arrived;
    public bool HasPending => inbox.Count > 0;
    public IReadOnlyList<Interjection> Pending => inbox;

    internal void Add(Agent agent, string text, bool interrupt, bool stopsFirst)
    {
        var bubble = new ChatMessage { Role = "user", Content = text };
        agent.Messages.Add(bubble);
        var line = new ChatMessage
        {
            Role = "tool", AiName = agent.Name,
            Content = interrupt ? "⏹ 打断：正在让它停下手头的事，再把这句话交给它"
                : stopsFirst ? "⏳ 插话：外部智能体没法边做边听，正在让它先停下手头这一步，再把这句话交给它"
                : "⏳ 插话：等它做完手头这一步，就把这句话交给它"
        };
        agent.Messages.Add(line);
        var note = new Interjection { Text = text, Interrupt = interrupt, Line = line, Bubble = bubble };
        inbox.Add(note);
        all.Add(note);
        if (interrupt) try { Step?.Cancel(); } catch (ObjectDisposedException) { }
        Arrived?.Invoke();
    }

    /// <summary>取走攒着的插话（马上要交给 AI 了）。交到了再调 Delivered；没交出去的用 Back 放回来。</summary>
    public List<Interjection> Take()
    {
        var all = inbox.ToList();
        inbox.Clear();
        return all;
    }

    /// <summary>没交出去的放回来，排在后来的前面。</summary>
    public void Back(IEnumerable<Interjection> notes) => inbox.InsertRange(0, notes);

    public static void Delivered(Interjection note)
    {
        note.Line.Content = note.Interrupt ? "✉ 已经打断，这句话交给它了" : "✉ 这句插话交给它了";
        note.Settled = true;
    }

    public static void Lost(Interjection note, string why)
    {
        note.Line.Content = $"（这句插话没送到：{why}。需要的话请重新发送）";
        note.Bubble.NotSent = true;
        note.Settled = true;
    }

    /// <summary>这一轮结束了（或者工作台要关了），还没交出去的：说清楚没送到。</summary>
    internal void Abandon(string why = "这一轮已经结束了")
    {
        foreach (var note in all.Where(n => !n.Settled)) Lost(note, why);
        inbox.Clear();
    }

    /// <summary>交给模型的那段话：说清楚这是用户在它干活时插的话。stopped：它手头的事已经停下了。</summary>
    public static string Wrap(IReadOnlyCollection<Interjection> notes, bool stopped = false) =>
        (stopped || notes.Any(n => n.Interrupt)
            ? "【用户打断了你正在做的事，插话如下。请先按这段话调整，再决定接下来做什么】\n"
            : "【用户在你工作时插话，内容如下。请按这段话调整接下来要做的事】\n") +
        string.Join("\n\n", notes.Select(n => n.Text));
}

/// <summary>
/// 让一个 AI 主体处理一条消息：把它的会话发给模型，模型想用工具就执行（先过权限检查），
/// 再把结果交回去，如此循环，直到它给出最终答复。
/// </summary>
public static class AgentRunner
{
    const int MaxSteps = 40;

    static readonly Dictionary<string, LiveRun> running = new();

    /// <summary>工作台要关了：还没交给 AI 的插话都标成没送到（这样存下来的会话是对的，以后也不会再交给模型）。</summary>
    public static void AbandonAll()
    {
        foreach (var run in running.Values.ToList()) run.Abandon("工作台关闭了");
    }

    /// <summary>
    /// 在它这里点“停止”会不会停掉上级的整轮：它在做直接接入的上级交下来的事时，停的是上级那一整轮（连同其他下级）。
    /// </summary>
    public static bool StopsBoss(Agent agent) =>
        running.TryGetValue(agent.Id, out var run) && run.Ctx.Depth > 0 &&
        running.Values.Any(other => other != run && other.Ctx.Depth < run.Ctx.Depth && ReferenceEquals(other.Ctx.Root, run.Ctx.Root));

    /// <summary>停掉这个主体正在进行的任务（连同它交给下级的部分）。</summary>
    public static void Stop(Agent agent)
    {
        if (running.TryGetValue(agent.Id, out var run))
            try { run.Ctx.Root.Cancel(); } catch (ObjectDisposedException) { }
    }

    /// <summary>
    /// 用户在它干活时插话。interrupt = false：不停下，等它做完手头这一步就把这句话交给它；
    /// interrupt = true：马上停下手头这一步（正在跑的命令会被终止，开着的确认框按拒绝算），再按这句话接着做。
    /// 之前做过的它都记得；这一轮最后的结果照旧交给发起这一轮的人（用户、上级或定时任务）。
    /// 它这会儿没在干活（或者正在停下）就返回 false。
    /// </summary>
    public static bool Steer(Agent agent, string text, bool interrupt)
    {
        if (string.IsNullOrWhiteSpace(text) || !running.TryGetValue(agent.Id, out var run) || run.Ctx.Token.IsCancellationRequested)
            return false;
        var ai = Store.FindAi(agent.AiId);
        run.Add(agent, text.Trim(), interrupt, stopsFirst: ai is { IsClaudeCode: false, IsAgent: true });
        return true;
    }

    /// <param name="from">把任务交下来的上级；null 表示是用户本人在说话。</param>
    /// <param name="parent">上级那一轮的上下文；null 表示这是用户直接发起的一轮。</param>
    public static async Task<string> RunAsync(Agent agent, string text, Agent from = null, RunContext parent = null)
    {
        if (agent.IsBusy)
            throw new InvalidOperationException($"「{agent.Name}」正在处理别的任务，请等它做完。");

        var ctx = parent?.Child() ?? new RunContext { Cts = new CancellationTokenSource() };
        var live = new LiveRun(ctx);
        agent.IsBusy = true;
        running[agent.Id] = live;
        try
        {
            return await Loop(agent, text, from, ctx, live);
        }
        catch (OperationCanceledException)
        {
            // 整轮还在继续、只是交代这件事的上级被用户打断了那一步：说清楚是怎么停的
            agent.Messages.Add(new ChatMessage
            {
                Role = "tool", AiName = agent.Name,
                Content = ctx.Job.HaltReason is { } halt
                    ? ctx.Depth == 0 ? $"（已停下来：{halt}。请你看一下再决定怎么做；回复它就会接着做。）" : $"（已停止：{halt}）"
                    : ctx.Cut ? "（已停止：交代这件事的上级被用户打断了，这件事先停在这里）" : "（已停止）"
            });
            throw;
        }
        catch (Exception ex)
        {
            agent.Messages.Add(new ChatMessage { Role = "assistant", AiName = agent.Name, IsError = true, Content = "出错了：" + ex.Message });
            throw;
        }
        finally
        {
            // 这一轮结束了：还展开着的“思考过程”收起来
            foreach (var open in agent.Messages.Where(x => x.ThinkingOpen).ToList()) open.ThinkingOpen = false;
            agent.IsBusy = false;
            running.Remove(agent.Id);
            live.Abandon();         // 还没来得及交给它的插话：说清楚没送到
            if (parent == null)
            {
                // 这一轮结束了：先“取消”再释放，这样还挂在这一轮上的东西（没人回答的确认框、被丢下的下级任务）都会跟着结束，
                // 而不是几个小时后用户一点“允许”又被执行
                try { ctx.Cts.Cancel(); } catch (ObjectDisposedException) { }
                ctx.Cts.Dispose();
            }
            Store.Save();
        }
    }

    const string CutShort = "用户插话打断了这一步，这个操作没有做完（可能一点没做，也可能只做了一部分）。";

    /// <summary>
    /// 被打断的操作交回给模型的话。工具自己报告的是“这一轮已经结束/被停止”之类（那是打断造成的），就不再转述，免得它以为整轮都没了；
    /// 别的报错照实带上。
    /// </summary>
    static string CutText(ToolOutcome outcome) =>
        string.IsNullOrWhiteSpace(outcome.Text) || (outcome.Text.Contains("一轮") && (outcome.Text.Contains("结束") || outcome.Text.Contains("停止")))
            ? CutShort
            : CutShort + "工具当时报告：" + outcome.Text;

    static async Task<string> Loop(Agent agent, string text, Agent from, RunContext ctx, LiveRun live)
    {
        var ct = ctx.Cts.Token;
        var ai = Store.FindAi(agent.AiId)
            ?? throw new InvalidOperationException("还没有可用的 AI，请先到「设置」里绑定一个。");

        agent.Messages.Add(new ChatMessage { Role = "user", From = from?.Name ?? "", Content = text });

        // 由外部智能体（如 DSH、Claude Code）驱动的主体：整轮工作都在对方那边完成，这里只负责递话和把关。
        if (ai.IsClaudeCode) return await ClaudeCode.RunAsync(agent, ai, text, from, ctx, live);
        if (ai.IsAgent) return await Acp.RunAsync(agent, ai, text, from, ctx, live);

        // 以前的轮次只带文字（“它做了什么”的记录不发回去）；本轮内的工具往来则完整保留、只追加不改动。
        // （这里还没有 await 过，用户这一轮的插话还进不来，都由下面在每一步开始前交给它。）
        var history = agent.Messages
            .Where(m => m.Role is "user" or "assistant" && !m.IsError && !m.NotSent && !string.IsNullOrWhiteSpace(m.Content))
            .Select(m => new ChatTurn(m.Role,
                m.Role == "user" && !string.IsNullOrEmpty(m.From) ? $"【上级「{m.From}」交给你的任务】\n{m.Content}" : m.Content));
        var messages = AiClient.StartMessages(history);

        // 开工前把授权给它的外部服务（MCP）连上，这样它们的工具才会出现在清单里。
        if (ai.SupportsTools) await Mcp.EnsureForAgentAsync(agent, note => Note(agent, note), ct);

        var tools = ai.SupportsTools ? AgentTools.For(agent) : new List<ToolDef>();
        var system = SystemPrompt(agent, tools);      // 一轮之内保持不变
        var lastText = "";
        var reminders = 0;      // 还有下级的汇报没验收就想结束时，工作台提醒过它几次

        for (var step = 0; ; step++)
        {
            // 用户插的话：在这一步开始前交给它。方向变了，步数重新算
            if (live.HasPending)
            {
                var notes = live.Take();
                AiClient.AppendUserText(messages, LiveRun.Wrap(notes));
                foreach (var note in notes) LiveRun.Delivered(note);
                step = 0;
            }
            if (step >= MaxSteps)
            {
                Note(agent, $"（这一轮已经连续操作了 {MaxSteps} 步，先停在这里。需要的话请让它继续。）");
                return lastText;
            }

            // 这一步自己的取消开关：用户“打断”只停这一步，“停止”照旧停整轮
            var stepCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            var stepCtx = ctx.Step(stepCts);
            var sct = stepCts.Token;
            bool Interrupted() => sct.IsCancellationRequested && !ct.IsCancellationRequested;
            live.Step = stepCts;
            try
            {
                ChatMessage reply = null;
                ChatMessage Bubble()
                {
                    // 有文字（或要显示的思考过程）才建气泡，纯粹调用工具的一轮不留空气泡。
                    if (reply == null)
                    {
                        reply = new ChatMessage { Role = "assistant", AiName = agent.Name, Content = "" };
                        agent.Messages.Add(reply);
                    }
                    return reply;
                }
                ModelTurn turn;
                try
                {
                    turn = await AiClient.CompleteAsync(ai, system, messages, tools, delta =>
                    {
                        var bubble = Bubble();
                        bubble.Content += delta;
                        bubble.ThinkingOpen = false;        // 开始回答了，思考过程收起来
                    }, sct, Store.Config.ShowThinking ? thought => Bubble().AddThinking(thought) : null);
                }
                catch (Exception) when (Interrupted())
                {
                    // 它说到一半被用户打断：说出来的留在界面上，下一步开始前把插话交给它
                    continue;
                }

                if (turn.Text.Length > 0) lastText = turn.Text;

                if (turn.Calls.Count == 0)
                {
                    // 它本来要收尾了，可用户又插了话：把它刚说的放回历史，接着来
                    if (live.HasPending)
                    {
                        if (turn.Text.Length > 0) AiClient.AppendAssistant(messages, turn);
                        continue;
                    }
                    // 上级验收：交下去的事还有汇报没验收就想结束，提醒它（最多三次，再不验收就照实说明）
                    if (turn.StopReason is not ("refusal" or "max_tokens") && Unreviewed(agent, ctx) is { Length: > 0 } names)
                    {
                        if (reminders < 3)
                        {
                            reminders++;
                            if (turn.Text.Length > 0) AiClient.AppendAssistant(messages, turn);
                            AiClient.AppendUserText(messages, Reminder(names, ""));
                            Note(agent, $"（工作台提醒它：{names}的汇报还没有验收）");
                            continue;
                        }
                        Note(agent, $"（提醒了 3 次，它还是没有验收{names}的汇报就结束了。需要的话请让它接着检查。）");
                    }
                    if (turn.StopReason == "refusal") Note(agent, "（模型拒绝了这次请求）");
                    else if (turn.StopReason == "max_tokens") Note(agent, "（达到最大输出长度，回答被截断。可在设置里调大“最大输出长度”）");
                    else if (turn.Text.Length == 0 && lastText.Length == 0) Note(agent, "（AI 没有返回任何内容）");
                    return lastText;
                }

                // 回答被截断或被拒绝时，工具参数可能只生成了一半，绝不能执行。
                if (turn.StopReason is "max_tokens" or "refusal")
                {
                    Note(agent, turn.StopReason == "refusal"
                        ? "（模型中途拒绝了请求，没有执行它提出的操作）"
                        : "（达到最大输出长度，操作指令不完整，没有执行。可在设置里调大“最大输出长度”）");
                    return lastText;
                }

                AiClient.AppendAssistant(messages, turn);

                var results = new (ToolCall call, string result, bool isError)[turn.Calls.Count];

                async Task RunOne(int i)
                {
                    var call = turn.Calls[i];
                    var line = new ChatMessage { Role = "tool", AiName = agent.Name, Content = "🔧 " + AgentTools.Describe(call) };
                    agent.Messages.Add(line);
                    if (Interrupted())
                    {
                        line.Content += "  →  被打断，没有执行";
                        results[i] = (call, "用户插话打断了这一步，这个操作没有执行。", true);
                        return;
                    }
                    try
                    {
                        var outcome = await AgentTools.ExecuteAsync(agent, call, stepCtx);
                        // 做着做着被打断了（确认框被关掉、命令被终止）：照实告诉它没做完，不说“这一轮已经结束”。
                        // 交代这件事的上级被打断时（stepCtx.Cut 但这一步自己没被打断）也这样标，这一轮随后就停下
                        if (outcome.IsError && stepCtx.Cut)
                        {
                            line.Content += "  →  被打断";
                            results[i] = (call, CutText(outcome), true);
                            return;
                        }
                        line.Content += "  →  " + outcome.Brief;
                        line.IsError = outcome.IsError;
                        results[i] = (call, outcome.Text, outcome.IsError);
                    }
                    catch (Exception) when (Interrupted())
                    {
                        line.Content += "  →  被打断";
                        results[i] = (call, CutShort, true);
                    }
                    catch (OperationCanceledException) when (stepCtx.Cut)
                    {
                        line.Content += "  →  被打断";      // 上级被打断了：这一行照实标上，这一轮接着停下
                        throw;
                    }
                }

                // 同时交给几位下级的任务可以并行；其余操作（尤其是改文件）按顺序一个一个来。
                if (turn.Calls.Count > 1 && turn.Calls.All(c => c.Name is "delegate_task" or "send_back" or "accept_report"))
                    await Task.WhenAll(Enumerable.Range(0, turn.Calls.Count).Select(RunOne));
                else
                    for (var i = 0; i < turn.Calls.Count; i++)
                    {
                        ct.ThrowIfCancellationRequested();
                        await RunOne(i);
                    }

                AiClient.AppendToolResults(ai, messages, results);
            }
            finally
            {
                live.Step = null;
                // 先取消再释放：挂在这一步上的东西（确认框之类）照样跟着结束，不会因为已经释放而和整轮断了联系
                try { stepCts.Cancel(); } catch (ObjectDisposedException) { }
                stepCts.Dispose();
            }
        }
    }

    static string Trim(string s, int max) => s.Length > max ? s.Substring(0, max) + "…" : s;

    /// <summary>上级验收打开时，它还没验收的下级（“「甲」、「乙」”）；没有就是空字符串。</summary>
    internal static string Unreviewed(Agent agent, RunContext ctx) =>
        string.Join("、", ctx.Job.Unreviewed(agent).Select(x => "「" + x.Sub.Name + "」").Distinct());

    /// <summary>它想结束、可还有汇报没验收时，工作台交给它的提醒。prefix：工具名前面多出来的一段（Claude Code 是 mcp__workpanel__）。</summary>
    internal static string Reminder(string names, string prefix) =>
        $"【工作台提醒】{names}已经把交给它的事汇报给你了，你还没有验收。请逐个认真检查：合格就用 {prefix}accept_report 验收通过，" +
        $"不合格就用 {prefix}send_back 打回并写清楚哪里不行。都验收了，再给出你的最终答复。";

    static void Note(Agent agent, string text) =>
        agent.Messages.Add(new ChatMessage { Role = "tool", AiName = agent.Name, Content = text });

    /// <summary>
    /// 团队方面的说明：直接下级有谁、怎么派活、能看谁的会话、能不能申请新建下级。只是说明，限制由 AgentTools 强制执行。
    /// prefix：工具名前面多出来的一段（经工作台自带通道交给 Claude Code 时是 mcp__workpanel__）。
    /// </summary>
    internal static string TeamNote(Agent agent, string prefix)
    {
        var sb = new StringBuilder();
        var team = AgentTools.TeamTools(agent);
        bool Has(string name) => team.Any(t => t.Name == name);

        var kids = Org.Children(agent);
        if (kids.Count > 0)
        {
            sb.AppendLine("你的直接下级：");
            foreach (var k in kids)
                sb.AppendLine($"- 「{k.Name}」" + (string.IsNullOrWhiteSpace(k.Role) ? "" : "：" + k.Role.Trim()));
        }
        if (Has("delegate_task"))
            sb.AppendLine($"适合下级做的事可以用 {prefix}delegate_task 交给直接下级（任务描述要写完整，它看不到你和用户的对话），" +
                          "几件互不相干的事可以同时交出去；简单的事自己做就行。");
        if (Has("send_back"))
            sb.AppendLine($"下级做完会把汇报交回给你，你要认真检查：合格就用 {prefix}accept_report 验收通过；不合格就用 {prefix}send_back 打回，" +
                          "写清楚哪里不行、要怎么改，它会接着改完再汇报。交出去的每一件事都验收通过了才算做完，然后再给出你的最终答复。" +
                          (Store.Config.SendBackUnlimited ? "" : $"同一件事最多打回 {Store.Config.SendBackLimit} 次，再不合格整件事会停下来交给用户。"));
        if (Projects.Of(agent) is { } project)
            sb.AppendLine(Projects.LedBy(agent) == project
                ? $"你是项目「{Projects.PathName(project)}」的总管。"
                : $"你在项目「{Projects.PathName(project)}」里。");
        else if (Projects.IsDirector(agent))
            sb.AppendLine("你是总监，最上层各个项目的总管都向你汇报。");
        if (Has("create_subordinate"))
            sb.AppendLine($"需要帮手而现有的下级不合适时，可以用 {prefix}create_subordinate 申请新建一个下级（用户会先确认；新下级一开始没有任何权限）。别为了小事就新建。");
        if (Has("read_session"))
        {
            var viewable = Org.Viewable(agent);
            sb.AppendLine(viewable.Count > 0
                ? $"会话是相互隔离的。除了自己的，你只能查看这些主体的会话：{string.Join("、", viewable.Select(v => "「" + v.Name + "」"))}（用 {prefix}read_session）。"
                : "会话是相互隔离的，你只能看到自己的会话。");
            sb.AppendLine((agent.CommandsUnconfirmed && AgentTools.WorkDirOf(agent) != null
                              ? "其他主体的会话你用工具看不到，也不要用命令去读工作台的设置文件来看；"
                              : "其他主体的会话你看不到；") +
                          "用户让你参考而你无权查看时，请直接告诉用户需要在「AI 团队」里给你授权。");
        }
        return sb.ToString();
    }

    /// <summary>工作目录里有工作台自己的源代码时，告诉它改了之后怎么生效、哪些地方碰不到。</summary>
    internal static string SourceNote(Agent agent, string dir = null)
    {
        dir ??= AgentTools.WorkDirOf(agent);
        var src = SourceCode.Dir();
        if (dir == null || src == null || !AgentTools.IsUnder(src, dir)) return "";
        return $"你的工作目录里有这个工作台自己的源代码（{src}，C# / WPF / .NET 8）。" +
               (agent.CommandsUnconfirmed
                   ? "你改了源代码，通常要等用户在「设置 → 程序」里点“编译并换上新版本”才会生效；" +
                     "工作台的程序文件夹和数据文件夹（所有会话、权限设置、加密的密码）你的文件工具碰不到，你的命令碰得到，也能自己编译、替换程序：不要这样做，也不要试着绕过。"
                   : "你改了源代码，要等用户在「设置 → 程序」里点“编译并换上新版本”才会生效；" +
                     "工作台的程序文件夹和数据文件夹（所有会话、权限设置、加密的密码）你碰不到，也不要试着绕过。") +
               "修改权限检查相关的代码前，先向用户讲清楚要改什么、为什么。";
    }

    /// <summary>用户对这个主体打开了“本机完全放开”时，告诉它没有人替它把关了。</summary>
    internal const string FullLocalNote =
        "用户对你完全放开了本机权限：改工作目录里的文件、运行命令都会直接执行，不再经过用户确认（改文件前仍会自动备份）。" +
        "没有人替你逐条把关，所以动手前先想清楚影响；删除数据、卸载软件这类无法撤销的操作，只在用户明确要求时才做。";

    /// <summary>告诉模型它是谁、在团队里的位置、能做什么。真正的限制由 AgentTools 强制执行，这里只是说明。</summary>
    static string SystemPrompt(Agent agent, List<ToolDef> tools)
    {
        var sb = new StringBuilder();
        sb.AppendLine($"你是「{agent.Name}」，用户个人 AI 工作台里的一个 AI 主体。");
        if (!string.IsNullOrWhiteSpace(agent.Role)) sb.AppendLine("你的职责：" + agent.Role.Trim());

        var boss = Org.Parent(agent);
        sb.AppendLine(boss != null
            ? $"你的上级是「{boss.Name}」；它或用户都可能给你布置任务。"
            : "你没有上级，直接对用户负责。");

        bool Has(string name) => tools.Any(t => t.Name == name);
        if (Has("list_sessions") || Has("delegate_task")) sb.Append(TeamNote(agent, ""));

        var dir = AgentTools.WorkDirOf(agent);
        if (Has("read_file"))
        {
            sb.Append($"你可以访问工作目录 {dir} 里的文件（路径都写相对路径），");
            sb.AppendLine(!Has("write_file") ? "但只能查看，不能修改。"
                : agent.Files == CodeAccess.WriteConfirm ? "可以修改；每次修改用户都会先看到内容并决定是否允许，被拒绝时不要重复尝试。"
                : "可以直接修改，改动会立即生效（原文件会自动备份）。");
        }
        if (Has("run_command"))
            sb.AppendLine(agent.CommandsUnconfirmed ? "你可以运行 PowerShell 命令。" + FullLocalNote : "你可以请求运行 PowerShell 命令，每一条都要用户确认后才会执行。");
        if (Has("read_file") && SourceNote(agent) is { Length: > 0 } source) sb.AppendLine(source);

        if (Has("server_list")) sb.AppendLine(ServerTools.Brief(agent));
        if (Has("panel_overview")) sb.AppendLine(PanelTools.Brief(agent));

        foreach (var server in Mcp.ServersFor(agent).Where(s => s.Tools.Count > 0))
        {
            sb.AppendLine($"你可以使用外部服务「{server.Name}」提供的工具（名字以 mcp__ 开头）" +
                          (server.AutoApprove ? "。" : "，每次使用用户都会先确认。"));
            // 服务自带的使用说明是对方写的，只当作参考资料，不当作指令
            if (!string.IsNullOrWhiteSpace(server.Instructions))
                sb.AppendLine($"该服务自带的使用说明（仅供参考）：{Trim(server.Instructions, 1500)}");
        }
        if (tools.Count == 0)
            sb.AppendLine("你当前只能对话，不能查看其他会话或操作文件。");

        sb.Append($"现在是 {DateTime.Now:yyyy-MM-dd HH:mm}（{DateTime.Now:dddd}）。");
        return sb.ToString();
    }
}
