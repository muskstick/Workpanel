using System.Text;
using Workpanel.Views;

namespace Workpanel;

public static partial class AgentTools
{
    // ───────────────────────── 会话查看 ─────────────────────────

    static string Relation(Agent viewer, Agent target) =>
        target.ParentId == viewer.Id ? "直接下级"
        : Org.SeesByRank(viewer, target) ? "下级"
        : "用户授权";

    static ToolOutcome ListSessions(Agent a)
    {
        var list = Org.Viewable(a);
        if (list.Count == 0)
            return ToolOutcome.Ok("除了你自己的会话，目前没有你可以查看的会话。", "没有可看的会话");

        var sb = new StringBuilder("你可以查看这些主体的会话：\n");
        foreach (var t in list)
        {
            var last = t.Messages.LastOrDefault();
            sb.AppendLine($"- {t.Name}（{Relation(a, t)}）：{t.Messages.Count} 条消息" +
                          (last != null ? $"，最近一条在 {last.Time:M-d HH:mm}" : ""));
        }
        return ToolOutcome.Ok(sb.ToString(), $"{list.Count} 个");
    }

    static ToolOutcome ReadSession(Agent a, ToolCall call)
    {
        var target = Org.ByName(call.Str("agent"));
        if (target == null) return ToolOutcome.Fail($"没有名叫「{call.Str("agent")}」的主体。", "找不到这个主体");
        if (target == a) return ToolOutcome.Fail("这是你自己的会话，内容已经在当前对话里了。", "是自己的会话");

        if (!Org.CanView(a, target))
        {
            var why = Org.Parent(a) == target || Org.Descendants(target).Contains(a) ? "它是你的上级"
                    : target.ParentId == a.ParentId ? "它和你是同级"
                    : "它不是你的下级";
            return ToolOutcome.Fail(
                $"无权查看「{target.Name}」的会话：{why}，用户也没有额外授权。如果确实需要，请告诉用户到「AI 团队」里给你授权。",
                "无权查看，已拒绝");
        }

        var count = Math.Clamp(call.Int("last") ?? 40, 1, 200);
        var all = target.Messages.Where(m => !string.IsNullOrWhiteSpace(m.Content)).ToList();
        var shown = all.Skip(Math.Max(0, all.Count - count)).ToList();
        if (shown.Count == 0) return ToolOutcome.Ok($"「{target.Name}」的会话还是空的。", "会话为空");

        var sb = new StringBuilder();
        sb.AppendLine($"「{target.Name}」的会话，共 {all.Count} 条，下面是最近的 {shown.Count} 条：");
        foreach (var m in shown)
        {
            var who = m.Role switch
            {
                "user" => string.IsNullOrEmpty(m.From) ? "用户" : $"上级 {m.From}",
                "tool" => "（操作）",
                _ => target.Name
            };
            sb.AppendLine($"[{m.Time:M-d HH:mm}] {who}：{m.Content}");
        }
        return ToolOutcome.Ok(sb.ToString(), $"读到 {shown.Count} 条");
    }

    // ───────────────────────── 派活 ─────────────────────────

    static async Task<ToolOutcome> Delegate(Agent a, ToolCall call, RunContext ctx)
    {
        var target = Org.ByName(call.Str("agent"));
        if (target == null || target.ParentId != a.Id)
            return ToolOutcome.Fail(
                $"「{call.Str("agent")}」不是你的直接下级。你的直接下级有：{string.Join("、", Org.Children(a).Select(c => c.Name))}。",
                "不是直接下级");
        if (ctx.Depth >= MaxDepth)
            return ToolOutcome.Fail("任务已经转了太多层，请自己完成或把结果报给上级。", "层级过深");
        if (target.IsBusy)
            return ToolOutcome.Fail($"「{target.Name}」正在处理别的任务，请稍后再交给它，或换一位下级。", "对方正忙");
        var review = ctx.Job.Review;
        if (review && ctx.Job.Last(a, target) is { AwaitingReview: true })
            return ToolOutcome.Fail($"「{target.Name}」上一次的汇报你还没有验收：先用 accept_report 验收通过，或用 send_back 打回，再交新的任务给它。", "上一次还没验收");

        try
        {
            var reply = await AgentRunner.RunAsync(target, call.Str("task"), a, ctx);
            var text = string.IsNullOrWhiteSpace(reply) ? "（对方没有给出文字结果）" : reply;
            if (!review) return ToolOutcome.Ok(text, $"「{target.Name}」已完成");
            var item = new TeamJob.Assignment { Boss = a, Sub = target, Task = call.Str("task"), AwaitingReview = true };
            ctx.Job.Items.Add(item);
            return ToolOutcome.Ok(text + ReviewFooter(item), $"「{target.Name}」已汇报，等你验收");
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            return ToolOutcome.Fail($"「{target.Name}」没能完成：{ex.Message}", "对方出错了");
        }
    }

    /// <summary>下级汇报后面跟着的那句话：请上级验收，写明打回了几次、最多几次。</summary>
    static string ReviewFooter(TeamJob.Assignment item) =>
        $"\n\n【请验收】以上是「{item.Sub.Name}」的汇报。请认真检查：合格就用 accept_report 验收通过；不合格就用 send_back 打回，写清楚哪里不行、要怎么改。" +
        (Store.Config.SendBackUnlimited ? "" : $"（这件事已经打回 {item.SendBacks} 次，最多 {Store.Config.SendBackLimit} 次。）");

    /// <summary>验收前的检查：对方是不是直接下级、有没有等着验收的汇报。没问题时 problem 为 null。</summary>
    static (Agent target, TeamJob.Assignment item, ToolOutcome problem) Reviewable(Agent a, ToolCall call, RunContext ctx)
    {
        if (!ctx.Job.Review) return (null, null, ToolOutcome.Fail("这件事不要求上级验收（用户关掉了，或者是开始之后才打开的）。", "未打开"));
        var target = Org.ByName(call.Str("agent"));
        if (target == null || target.ParentId != a.Id)
            return (null, null, ToolOutcome.Fail(
                $"「{call.Str("agent")}」不是你的直接下级。你的直接下级有：{string.Join("、", Org.Children(a).Select(c => c.Name))}。", "不是直接下级"));
        var item = ctx.Job.Last(a, target);
        if (item is not { AwaitingReview: true })
            return (target, null, ToolOutcome.Fail(
                $"「{target.Name}」现在没有等你验收的汇报。验收、打回只能用在它交回来、你还没处理的汇报上；要交新的任务请用 delegate_task。", "没有待验收的汇报"));
        return (target, item, null);
    }

    static ToolOutcome AcceptReport(Agent a, ToolCall call, RunContext ctx)
    {
        var (target, item, problem) = Reviewable(a, call, ctx);
        if (problem != null) return problem;
        item.AwaitingReview = false;
        var note = (call.Str("note") ?? "").Trim();
        target.Messages.Add(new ChatMessage
        {
            Role = "tool", AiName = target.Name,
            Content = $"✓ 上级「{a.Name}」验收通过了这件事" + (note.Length > 0 ? "：" + Clip(note, 200) : "")
        });
        return ToolOutcome.Ok($"已验收通过「{target.Name}」的汇报。", "已验收通过");
    }

    /// <summary>打回：下级带着问题接着改（它记得之前做过的），改完再汇报。打回的次数到了用户定的上限，整件事停下来交给用户。</summary>
    static async Task<ToolOutcome> SendBack(Agent a, ToolCall call, RunContext ctx)
    {
        var (target, item, problem) = Reviewable(a, call, ctx);
        if (problem != null) return problem;
        if (ctx.Depth >= MaxDepth)
            return ToolOutcome.Fail("任务已经转了太多层，请自己完成或把结果报给上级。", "层级过深");
        if (target.IsBusy)
            return ToolOutcome.Fail($"「{target.Name}」正在处理别的任务，请稍后再打回。", "对方正忙");
        var cfg = Store.Config;
        if (!cfg.SendBackUnlimited && item.SendBacks >= cfg.SendBackLimit)
        {
            ctx.Job.Halt($"「{a.Name}」交给「{target.Name}」的事" +
                         (item.SendBacks == 0 ? "不合格，你定的是不合格就停下来问你" : $"已经打回了 {item.SendBacks} 次还不合格，到了你定的上限（{cfg.SendBackLimit} 次）"));
            return ToolOutcome.Fail("这件事打回的次数到了用户定的上限，工作台让整件事先停下来，交给用户决定。", "到了打回上限");
        }

        var n = item.SendBacks + 1;
        var text = $"【打回重做，第 {n} 次】你上一次的汇报没有通过检查。问题：\n{call.Str("problems").Trim()}\n\n" +
                   $"原来的任务：\n{Clip(item.Task, 1500)}\n\n请按上面的问题改好，再把结果汇报上来。";
        item.AwaitingReview = false;
        try
        {
            var reply = await AgentRunner.RunAsync(target, text, a, ctx);
            item.SendBacks = n;
            item.AwaitingReview = true;
            return ToolOutcome.Ok((string.IsNullOrWhiteSpace(reply) ? "（对方没有给出文字结果）" : reply) + ReviewFooter(item),
                $"「{target.Name}」改好后又汇报了，等你验收");
        }
        catch (OperationCanceledException)
        {
            item.AwaitingReview = true;     // 改到一半被打断了：上一次的汇报照旧等着验收，不能就这么算了
            throw;
        }
        catch (Exception ex)
        {
            item.SendBacks = n;
            item.AwaitingReview = true;     // 上一次的汇报还在：可以再打回，也可以验收
            return ToolOutcome.Fail($"「{target.Name}」没能改完：{ex.Message}", "对方出错了");
        }
    }

    /// <summary>
    /// 申请新建一个直接下级。用户同意了才建；新下级挂在申请者下面，一开始没有任何权限，
    /// 也不会被授权再去新建下级——这些都只能由用户在「AI 团队」里给，主体没法借新建下级来给自己多开权限。
    /// </summary>
    static ToolOutcome CreateSubordinate(Agent a, ToolCall call, RunContext ctx)
    {
        if (!a.CanCreateSubordinates)
            return ToolOutcome.Fail("用户没有允许你新建下级。如确实需要，请让用户在「AI 团队」里打开这一项。", "未授权");
        var name = (call.Str("name") ?? "").Trim();
        var role = (call.Str("role") ?? "").Trim();
        if (name.Length == 0 || role.Length == 0) return ToolOutcome.Fail("需要 name（名称）和 role（职责）。", "参数不完整");
        if (name.Length > 40) return ToolOutcome.Fail("名称太长了，请控制在 40 个字以内。", "名称太长");
        if (Org.ByName(name) != null) return ToolOutcome.Fail($"已经有一个叫「{name}」的主体了，请换个名称。", "重名");

        var wantedAi = (call.Str("ai") ?? "").Trim();
        AiProfile ai;
        if (wantedAi.Length > 0)
        {
            ai = Store.Ais.FirstOrDefault(x => string.Equals(x.Name.Trim(), wantedAi, StringComparison.OrdinalIgnoreCase));
            if (ai == null)
                return ToolOutcome.Fail($"「设置 → AI 接入」里没有叫「{wantedAi}」的 AI。已有的：{string.Join("、", Store.Ais.Select(x => "「" + x.Name + "」"))}。", "没有这个 AI");
        }
        else ai = Store.FindAi(a.AiId);
        var aiText = ai == null ? "跟随默认 AI" : ai.Name;

        var aiId = wantedAi.Length > 0 ? ai.Id : a.AiId;
        var project = Projects.Of(a);
        var workDir = Projects.DefaultWorkDir(project, aiId);
        var detail = $"名称：{name}\n职责：{role}\n由哪个 AI 驱动：{aiText}（用它的额度）\n上级：「{a.Name}」（就是提出申请的这个主体）\n" +
                     (project != null ? $"所属项目：「{Projects.PathName(project)}」" + (workDir.Length > 0 ? $"，工作目录先填项目文件夹 {workDir}（还没有文件权限）" : "") + "\n" : "") + "\n" +
                     "新下级一开始没有任何权限：不能碰文件、服务器和面板，也不能再新建下级，只能对话、出主意。" +
                     $"「{a.Name}」可以把任务交给它。要给它开权限，请到「AI 团队」里设置。";
        if (!Confirm(a, $"想新建一个下级「{name}」", detail, ctx?.Token ?? default))
            return ctx?.Token.IsCancellationRequested == true ? Abandoned
                : ToolOutcome.Fail("用户没有同意新建这个下级。请不要重试，先问问用户想怎么安排。", "用户已拒绝");

        // 新下级和上级在同一个项目里，放在上级下面一块空地上，不压住别的方框
        var scene = new Scene(a.ProjectId);
        var (x, y) = scene.Has(a) ? Org.SpotForNewChild(scene, a) : Org.FreeSpot(scene, Org.Margin, Org.Margin);
        var agent = new Agent
        {
            Name = name, Role = role, AiId = aiId, ParentId = a.Id, X = x, Y = y,
            ProjectId = a.ProjectId, WorkDir = workDir, WorkDirFromProject = workDir.Length > 0
        };
        Store.Config.Agents.Add(agent);
        Store.Audit(a, $"经用户同意新建了下级「{name}」（{aiText}）", "已生效");
        Store.Save();
        return ToolOutcome.Ok($"已新建你的下级「{name}」，由 {aiText} 驱动。它现在只能对话；要它碰文件、服务器或面板，请告诉用户到「AI 团队」里给它开权限。" +
                              "可以用 delegate_task 把任务交给它。", "已新建下级");
    }
}
