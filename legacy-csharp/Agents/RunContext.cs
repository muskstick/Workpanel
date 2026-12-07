using System.Text;
using System.Text.Json.Nodes;
using Workpanel.Views;

namespace Workpanel;

public class ToolOutcome
{
    public string Text { get; init; } = "";
    public bool IsError { get; init; }
    /// <summary>显示在对话里的一句话结果。</summary>
    public string Brief { get; init; } = "";

    public static ToolOutcome Ok(string text, string brief = "完成") => new() { Text = text, Brief = brief };
    public static ToolOutcome Fail(string text, string brief = null) => new() { Text = text, IsError = true, Brief = brief ?? text };
}

/// <summary>一次“用户发话 → AI 干完”的过程中共享的状态。</summary>
public class RunContext
{
    // 用户在确认框里点过的“本轮都允许”：同一轮里的每一步共用（见 Step）
    sealed class Grants
    {
        public bool AllWrites;
        public readonly HashSet<string> Mcp = new();
    }
    Grants grants = new();
    CancellationTokenSource root;
    TeamJob job;

    public CancellationTokenSource Cts { get; init; }
    /// <summary>用户点“停止”时取消的那一个：整轮，连同交给下级的部分。没有单独设就是 Cts。</summary>
    public CancellationTokenSource Root { get => root ?? Cts; init => root = value; }
    public int Depth { get; init; }
    /// <summary>用户在确认框里点了“本轮都允许”：这个主体本轮剩下的文件修改不再逐个询问。</summary>
    public bool ApproveAllWrites { get => grants.AllWrites; set => grants.AllWrites = value; }
    /// <summary>用户在确认框里点了“本轮这个服务都允许”的 MCP 服务。</summary>
    public HashSet<string> ApprovedMcp => grants.Mcp;

    /// <summary>这一件事里上级派给下级的活（汇报、验收、打回）：整轮共用，交给下级的那几层也是同一份。</summary>
    public TeamJob Job { get => job ??= new TeamJob { Root = Root }; init => job = value; }

    public RunContext Child() => new() { Cts = Cts, Root = Root, Depth = Depth + 1, Job = Job };

    /// <summary>
    /// 同一轮里的一步：有自己的取消开关（用户插话打断时只停这一步，开着的确认框跟着关掉），
    /// “本轮都允许”的选择照旧共用，“停止”照旧停整轮。
    /// </summary>
    public RunContext Step(CancellationTokenSource step) => new() { Cts = step, Root = Root, Depth = Depth, grants = grants, Job = Job };

    /// <summary>这一步（或交代这件事的上级那一步）被用户插话打断了，整轮还在继续。</summary>
    public bool Cut => Cts != null && !ReferenceEquals(Cts, Root) && Cts.IsCancellationRequested && !Root.IsCancellationRequested;

    /// <summary>
    /// 这一轮还要不要结果。这一轮结束、被停止，或者它的 Cts 已经释放了，都算“不要了”（不会因为已经释放而抛异常）。
    /// 确认框用它：这一轮不要了，确认框就自己关掉、按拒绝算。
    /// </summary>
    public CancellationToken Token
    {
        get
        {
            try { return Cts?.Token ?? default; }
            catch (ObjectDisposedException) { return new CancellationToken(true); }
        }
    }
}

/// <summary>
/// 一件事（用户交代下来的那一轮）里，各位上级派给直接下级的活：汇报了没有、验收了没有、打回了几次。
/// 只在内存里，这一轮结束就没了；用户回复让它接着做，就是新的一件事，次数重新算。
/// </summary>
public sealed class TeamJob
{
    public sealed class Assignment
    {
        public Agent Boss, Sub;
        public string Task = "";
        public int SendBacks;
        /// <summary>下级汇报了，上级还没验收（验收通过或打回）。</summary>
        public bool AwaitingReview;
    }

    public readonly List<Assignment> Items = new();
    /// <summary>整件事的“停止”开关（用户点停止时取消的那一个）。</summary>
    public CancellationTokenSource Root;
    /// <summary>打回到了上限：整件事停下来交给用户。不为 null 时，各层停下来时都照这句话说明。</summary>
    public string HaltReason { get; private set; }

    /// <summary>
    /// 这件事要不要上级验收：开始时的设置为准（工具清单在开始时就定了），中途用户关掉了也就不再要求。
    /// 中途才打开的，这件事照旧不要求（它手里没有验收的工具）。
    /// </summary>
    public bool Review => review && Store.Config.RequireReview;
    readonly bool review = Store.Config.RequireReview;

    public Assignment Last(Agent boss, Agent sub) => Items.LastOrDefault(x => x.Boss == boss && x.Sub == sub);

    /// <summary>boss 还没验收的汇报（下级已经删掉了、或者用户把它改到别人手下了的不算）。</summary>
    public List<Assignment> Unreviewed(Agent boss) =>
        !Review ? new() : Items.Where(x => x.Boss == boss && x.AwaitingReview && Store.Config.Agents.Contains(x.Sub) && x.Sub.ParentId == boss.Id).ToList();

    public void Halt(string reason)
    {
        if (HaltReason != null) return;
        HaltReason = reason;
        // 不在这里直接取消：取消时挂着的东西（确认框、Claude Code 的“停下”）会跟着同步执行。等这次调用返回再做
        System.Windows.Application.Current?.Dispatcher.BeginInvoke(() =>
        {
            try { Root?.Cancel(); } catch (ObjectDisposedException) { }
        });
    }
}
