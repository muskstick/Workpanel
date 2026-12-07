using System.Text;
using Workpanel.Views;

namespace Workpanel;

public static partial class PanelTools
{
    // ───────────────────────── 定时任务 ─────────────────────────

    static string Schedules(bool withPrompts = false)
    {
        var all = Store.Config.Schedules;
        if (all.Count == 0) return "还没有定时任务。\n";
        var sb = new StringBuilder($"定时任务（{all.Count} 个）：\n");
        foreach (var t in all)
        {
            sb.AppendLine($"- 「{t.Name}」{(t.Enabled ? "" : "（已关闭）")}：{t.Summary}；{t.NextText}" + (t.LastText.Length > 0 ? $"；{t.LastText}" : ""));
            if (withPrompts) sb.AppendLine("  到点时发给它的话：" + Clip(t.Prompt, 600));
        }
        return sb.ToString();
    }

    static readonly string[] DayNames = { "日", "一", "二", "三", "四", "五", "六" };

    /// <summary>
    /// 定时任务交给的主体被用户“完全放开”了，或者它能把活派给完全放开的下级：到点后没人在电脑前，
    /// 那些地方改文件、运行命令也不会再问。确认框里要把这一点说出来。都没有就返回 null。
    /// </summary>
    static string UnaskedWarning(Agent target)
    {
        if (target == null) return null;
        var lines = new List<string>();
        var places = AgentTools.FullyOpen(target);
        if (places.Count > 0)
            lines.Add($"⚠ 你对「{target.Name}」完全放开了{string.Join("、", places)}：到点后它在那里改文件、运行命令都不会再问你，直接执行。");

        // 派活不用问用户，最多往下 MaxDepth 层；外部智能体没有派活的工具，到它那里就停
        var open = new List<string>();
        var seen = new HashSet<Agent> { target };
        var level = new List<Agent> { target };
        for (var depth = 0; depth < AgentTools.MaxDepth && level.Count > 0; depth++)
        {
            level = level.Where(x => Store.FindAi(x.AiId) is not { IsAgent: true, IsClaudeCode: false })
                         .SelectMany(Org.Children).Where(seen.Add).ToList();
            open.AddRange(level.Select(d => (d, places: AgentTools.FullyOpen(d))).Where(x => x.places.Count > 0)
                               .Select(x => $"「{x.d.Name}」（{string.Join("、", x.places)}）"));
        }
        if (open.Count > 0)
            lines.Add($"⚠ 它可能把活派给下级{string.Join("、", open)}，你对它们完全放开了括号里的地方：派下去的活，它们在那里改文件、运行命令也不会再问你。");
        return lines.Count == 0 ? null : string.Join("\n", lines);
    }

    static ToolOutcome ScheduleTask(Agent a, ToolCall call)
    {
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var all = Store.Config.Schedules;

        // 只能交给自己或自己的下级：不能借定时任务去指挥上级、同级或别人
        Agent Target(out string error)
        {
            error = null;
            var wanted = (call.Str("agent") ?? "").Trim();
            if (wanted.Length == 0) return a;
            var found = Org.ByName(wanted);
            if (found == null) { error = $"没有名叫「{wanted}」的主体。"; return null; }
            if (found != a && !Org.Descendants(a).Contains(found))
            {
                error = $"「{found.Name}」不是你的下级，不能替它安排定时任务。只能交给你自己或你的下级；要安排给别人，请用户自己在「定时任务」方框里建。";
                return null;
            }
            return found;
        }

        if (action == "add")
        {
            var name = (call.Str("name") ?? "").Trim();
            var prompt = (call.Str("prompt") ?? "").Trim();
            if (name.Length == 0 || prompt.Length == 0) return ToolOutcome.Fail("add 需要 name（名称）和 prompt（到点时发给它的话）。", "参数不完整");
            if (all.Any(t => string.Equals(t.Name.Trim(), name, StringComparison.OrdinalIgnoreCase)))
                return ToolOutcome.Fail($"已经有一个叫「{name}」的定时任务了，请换个名称，或者用 edit 修改它。", "定时任务重名");
            var target = Target(out var error);
            if (target == null) return ToolOutcome.Fail(error, "不能交给它");
            var task = new ScheduledTask { Name = name, AgentId = target.Id, Prompt = prompt, CreatedBy = a.Name };
            if (Timing(task, call, required: true) is { } problem) return ToolOutcome.Fail(problem, "时间没说清");
            task.Since = DateTime.Now;
            return Change(a, $"想新建定时任务「{name}」",
                $"名称：{name}\n什么时候：{Schedule.Describe(task)}（{task.NextText}）\n交给：「{target.Name}」\n\n──── 到点时发给它的话 ────\n{prompt}\n\n" +
                (UnaskedWarning(target) is { } warn
                    ? "到点后就像你在聊天框里发给它一样，按它自己的权限做。\n" + warn + "\n"
                    :"到点后就像你在聊天框里发给它一样：它能做什么仍按它自己的权限，要确认的照样先问你。") +
                "只在工作台开着时运行。",
                () => all.Add(task), $"已新建定时任务「{name}」：{Schedule.Describe(task)}，交给「{target.Name}」，{task.NextText}。", "已新建定时任务");
        }

        var wantedTask = (call.Str("task") ?? "").Trim();
        var existing = all.FirstOrDefault(t => string.Equals(t.Name.Trim(), wantedTask, StringComparison.OrdinalIgnoreCase));
        if (existing == null)
            return ToolOutcome.Fail(wantedTask.Length == 0 ? "请用 task 参数说明是哪个定时任务。"
                : $"没有名叫「{wantedTask}」的定时任务。{(all.Count == 0 ? "现在还没有定时任务。" : "现有的：" + string.Join("、", all.Select(t => "「" + t.Name + "」")) + "。")}", "没找到定时任务");
        // 改、删别人的定时任务也一样：只能动交给自己或自己下级的那些
        var owner = Org.Find(existing.AgentId);
        if (owner != null && owner != a && !Org.Descendants(a).Contains(owner))
            return ToolOutcome.Fail($"定时任务「{existing.Name}」是交给「{owner.Name}」的，它不是你的下级，你不能改动它。", "不能改动它");

        switch (action)
        {
            case "remove":
                return Change(a, $"想删除定时任务「{existing.Name}」", $"删除定时任务「{existing.Name}」：{existing.Summary}",
                    () => all.Remove(existing), $"定时任务「{existing.Name}」已删除。", "已删除定时任务");
            case "enable":
            case "disable":
                var on = action == "enable";
                if (existing.Enabled == on) return ToolOutcome.Fail($"定时任务「{existing.Name}」本来就是{(on ? "打开" : "关闭")}的。", "没有变化");
                return Change(a, $"想{(on ? "打开" : "关闭")}定时任务「{existing.Name}」",
                    $"{(on ? "打开" : "关闭")}定时任务「{existing.Name}」：{existing.Summary}" +
                    (on && UnaskedWarning(owner) is { } enableWarn ? "\n\n" + enableWarn : ""),
                    () => { existing.Enabled = on; existing.Since = DateTime.Now; },
                    $"定时任务「{existing.Name}」已{(on ? "打开，" + existing.NextText : "关闭")}。", on ? "已打开" : "已关闭");
            case "edit":
                var copy = new ScheduledTask
                {
                    Name = existing.Name, AgentId = existing.AgentId, Prompt = existing.Prompt, Repeat = existing.Repeat,
                    At = existing.At, Days = existing.Days.ToList(), EveryMinutes = existing.EveryMinutes, Enabled = existing.Enabled
                };
                var newName = (call.Str("name") ?? "").Trim();
                if (newName.Length > 0)
                {
                    if (all.Any(t => t != existing && string.Equals(t.Name.Trim(), newName, StringComparison.OrdinalIgnoreCase)))
                        return ToolOutcome.Fail($"已经有一个叫「{newName}」的定时任务了，请换个名称。", "定时任务重名");
                    copy.Name = newName;
                }
                if (!string.IsNullOrWhiteSpace(call.Str("agent")))
                {
                    var target = Target(out var error);
                    if (target == null) return ToolOutcome.Fail(error, "不能交给它");
                    copy.AgentId = target.Id;
                }
                if (!string.IsNullOrWhiteSpace(call.Str("prompt"))) copy.Prompt = call.Str("prompt").Trim();
                if (Timing(copy, call, required: false) is { } timingProblem) return ToolOutcome.Fail(timingProblem, "时间没说清");
                copy.Since = DateTime.Now;

                var lines = new List<string>();
                void Compare(string label, string before, string after) { if (before != after) lines.Add($"{label}：{before}  →  {after}"); }
                Compare("名称", existing.Name, copy.Name);
                Compare("什么时候", Schedule.Describe(existing), Schedule.Describe(copy));
                Compare("交给", Org.Find(existing.AgentId)?.Name ?? "（已删除）", Org.Find(copy.AgentId)?.Name ?? "（已删除）");
                if (existing.Prompt != copy.Prompt) lines.Add($"到点时发给它的话改成：\n{copy.Prompt}");
                if (lines.Count == 0) return ToolOutcome.Fail("给的内容和现在的一样，没有要改的。", "没有变化");
                var editWarn = UnaskedWarning(Org.Find(copy.AgentId));
                return Change(a, $"想修改定时任务「{existing.Name}」", string.Join("\n", lines) + (editWarn != null ? "\n\n" + editWarn : ""),
                    () =>
                    {
                        existing.Name = copy.Name;
                        existing.AgentId = copy.AgentId;
                        existing.Prompt = copy.Prompt;
                        existing.Repeat = copy.Repeat;
                        existing.At = copy.At;
                        existing.Days = copy.Days;
                        existing.EveryMinutes = copy.EveryMinutes;
                        existing.Since = DateTime.Now;
                    }, $"定时任务已修改：{string.Join("；", lines.Select(l => l.Split('\n')[0]))}。{copy.NextText}。", "已修改定时任务");
            default:
                return ToolOutcome.Fail("action 只能是 add、edit、remove、enable、disable。", "参数不对");
        }
    }

    /// <summary>把 repeat、time、days、every_minutes 填进 task。没问题返回 null，否则返回原因。required：新建时这几项必须给全。</summary>
    static string Timing(ScheduledTask task, ToolCall call, bool required)
    {
        var repeatText = (call.Str("repeat") ?? "").Trim().ToLowerInvariant();
        var timeText = (call.Str("time") ?? "").Trim();
        var daysText = (call.Str("days") ?? "").Trim();
        var every = call.Int("every_minutes");
        if (!required && repeatText.Length == 0 && timeText.Length == 0 && daysText.Length == 0 && every == null) return null;

        var repeat = repeatText.Length > 0 ? repeatText : task.Repeat;
        if (repeat is not ("once" or "daily" or "weekly" or "interval")) return "repeat 只能是 once、daily、weekly、interval。";
        if (required && repeatText.Length == 0) return "新建定时任务要说明 repeat：once、daily、weekly 或 interval。";

        if (repeat != "interval")
        {
            if (timeText.Length == 0 && (required || repeat != task.Repeat)) return "要说明 time：几点（once 还要写哪天）。";
            if (timeText.Length > 0)
            {
                var parsed = StickyView.ParseTime(timeText);
                if (parsed == null) return $"时间「{timeText}」没看懂。可以写：9:00、明天 9:00、11-28 14:30。";
                if (repeat == "once" && parsed <= DateTime.Now) return $"{parsed:yyyy-M-d HH:mm} 已经过去了，请给一个以后的时间。";
                task.At = parsed.Value;
            }
            else if (repeat == "once" && task.At <= DateTime.Now) return "原来定的时间已经过去了，请用 time 给一个以后的时间。";
        }
        if (repeat == "weekly")
        {
            if (daysText.Length > 0)
            {
                var days = new List<int>();
                foreach (var part in daysText.Split(new[] { ',', '，', '、', ' ' }, StringSplitOptions.RemoveEmptyEntries))
                {
                    var p = part.Trim().Replace("星期", "").Replace("周", "");
                    int day;
                    if (int.TryParse(p, out var n) && n is >= 1 and <= 7) day = n % 7;
                    else if (Array.IndexOf(DayNames, p) is var i && i >= 0) day = i;
                    else if (p == "天") day = 0;
                    else return $"days 里的「{part}」没看懂。请写 1 到 7（1 = 星期一，7 = 星期日），比如 1,3,5。";
                    if (!days.Contains(day)) days.Add(day);
                }
                task.Days = days;
            }
            if (task.Days.Count == 0) return "每周的任务要用 days 说明哪几天，比如 1,3,5。";
        }
        if (repeat == "interval")
        {
            if (every == null && (required || repeat != task.Repeat)) return "每隔一段时间的任务要用 every_minutes 说明隔多少分钟。";
            if (every != null)
            {
                if (every < 5) return "最短每隔 5 分钟。";
                if (every > 60 * 24 * 31) return "间隔太长了，最长 31 天。";
                task.EveryMinutes = every.Value;
            }
        }
        task.Repeat = repeat;
        return null;
    }
}
