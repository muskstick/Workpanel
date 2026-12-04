using System.Collections.Specialized;
using System.Runtime.CompilerServices;
using System.Windows;

namespace Workpanel.Views;

/// <summary>
/// 同一个栏目里「AI 项目表」「AI 团队层级」「AI 明细」三个方框共用的东西：
/// 现在选中的是哪个主体（在层级里点一下，明细里就显示它）、上一步改动（层级下面的「撤销」）。每个栏目一份。
/// 改上下级、删除主体这些几个方框都会用到的操作也放在这里，说明文字一致。
/// </summary>
public sealed class OrgFocus
{
    static readonly ConditionalWeakTable<Section, OrgFocus> all = new();

    public static OrgFocus Of(Section s) => s == null ? new OrgFocus(null) : all.GetValue(s, x => new OrgFocus(x));

    OrgFocus(Section s)
    {
        Section = s;
        // 有主体被删掉、项目的结构变了：上一步撤销作废（看不见的栏目也一样），免得撤销时拉回一个不存在的上级或连成圈
        Store.Config.Agents.CollectionChanged += (_, e) =>
        {
            if (e.Action is NotifyCollectionChangedAction.Remove or NotifyCollectionChangedAction.Reset or NotifyCollectionChangedAction.Replace) Forget();
        };
        Projects.Changed += Forget;
        Projects.Changed += ScopeCheck;
    }

    public Section Section { get; }

    /// <summary>
    /// 这几个方框现在显示哪个团队：最上层（""）或者某个项目的编号。在「AI 项目表」里点一个项目、
    /// 或者在层级上面的“当前团队”里选，就地换过去，不换栏目。工作台开着时每个栏目各记各的。
    /// </summary>
    public string Scope { get; private set; } = "";

    /// <summary>换了显示的团队。</summary>
    public event Action ScopeChanged;

    public void ShowTeam(string projectId)
    {
        projectId ??= "";
        if (projectId.Length > 0 && Projects.Find(projectId) == null) projectId = "";
        if (Scope == projectId) return;
        Scope = projectId;
        upper = Projects.Find(projectId)?.ParentProjectId ?? "";
        Forget();       // 上一步撤销是在原来那个团队里做的
        Check();        // 选中的主体不在这个团队里了就不再选中
        ScopeChanged?.Invoke();
    }

    string upper = "";      // 显示的项目在哪一层里（它被删掉时退回那里）

    /// <summary>项目结构变了：显示的项目被删掉了就退到它原来所在的那一层（那一层也没了就是最上层）。</summary>
    void ScopeCheck()
    {
        if (Scope.Length == 0) return;
        if (Projects.Find(Scope) is { } p) upper = p.ParentProjectId;
        else ShowTeam(upper);
    }

    // ───────────────────────── 选中的主体 ─────────────────────────

    public Agent Selected { get; private set; }

    /// <summary>换了选中的主体：(原来的, 现在的)。</summary>
    public event Action<Agent, Agent> SelectedChanged;

    public void Select(Agent a)
    {
        if (Selected == a) return;
        var old = Selected;
        Selected = a;
        SelectedChanged?.Invoke(old, a);
    }

    /// <summary>选中的主体被删掉了，或者挪出了这个团队：不再选中它。</summary>
    public void Check()
    {
        if (Selected != null && (!Store.Config.Agents.Contains(Selected) || !new Scene(Scope).Has(Selected))) Select(null);
    }

    /// <summary>栏目里有没有「AI 明细」方框（没有的话，在层级里选中主体也看不到它的设置）。</summary>
    public bool HasDetail => Section?.Widgets.Any(w => w?.Type == WidgetType.OrgDetail) == true;

    /// <summary>新建了主体：让「AI 明细」把光标放进名称框，方便马上改名。</summary>
    public event Action<Agent> RenameRequested;
    public void RequestRename(Agent a) => RenameRequested?.Invoke(a);

    /// <summary>
    /// 主体对服务器的权限变了（存在普通列表里，没有改动通知）：每张层级画布重画方框上的“完全放开”标记，别处的明细也刷新。
    /// </summary>
    public static event Action<object, Agent> GrantsChanged;
    public static void RaiseGrantsChanged(object from, Agent a) => GrantsChanged?.Invoke(from, a);

    /// <summary>所有团队共用的规则变了（上级能看几层下级）：「AI 明细」里“会话查看权限”的说明跟着变。</summary>
    public static event Action RulesChanged;
    public static void RaiseRulesChanged() => RulesChanged?.Invoke();

    // ───────────────────────── 撤销（只记上一步） ─────────────────────────

    /// <summary>
    /// 上一步改动，只记这一步自己改了什么：
    /// 改上下级只记那几个主体原来的上级，撤销时不动任何方框的位置；
    /// 自动排列记下排之前和排之后的位置，撤销时只把还停在排好位置上的方框挪回去，之后你手动拖过的不动。
    /// </summary>
    public sealed class UndoStep
    {
        public string What = "";
        public List<(string Sub, string OldParent, string NewParent)> Links;     // 改上下级：谁，原来的上级，改成了谁
        public Dictionary<string, (double X, double Y)> Before, After;           // 自动排列
    }

    public UndoStep Undo { get; private set; }
    public event Action UndoChanged;

    public void Remember(UndoStep step)
    {
        Undo = step;
        UndoChanged?.Invoke();
    }

    public void Forget()
    {
        if (Undo == null) return;
        Undo = null;
        UndoChanged?.Invoke();
    }

    public void RememberParent(Agent sub, Agent newBoss, string what) =>
        Remember(new UndoStep { What = what, Links = new() { (sub.Id, sub.ParentId ?? "", newBoss?.Id ?? "") } });

    public Dictionary<string, (double X, double Y)> Positions() => new Scene(Scope).Positions();

    /// <summary>撤销上一步，返回给用户看的一句话。</summary>
    public string UndoLast()
    {
        var step = Undo;
        if (step == null) return "";
        Forget();
        var text = step.Links != null ? UndoLinks(step) : UndoArrange(step);
        Store.Save();
        return text;
    }

    string UndoLinks(UndoStep step)
    {
        if (step.Links.Count == 1) return UndoLink(step, step.Links[0], out _);
        var failed = new List<string>();
        foreach (var link in step.Links)
        {
            var text = UndoLink(step, link, out var ok);
            if (!ok) failed.Add(text);
        }
        return failed.Count == 0 ? $"已撤销：{step.What}。"
            : failed.Count == step.Links.Count ? string.Join(" ", failed)
            : $"已撤销：{step.What}，但有 {failed.Count} 个没改回去：" + string.Join(" ", failed);
    }

    string UndoLink(UndoStep step, (string Sub, string OldParent, string NewParent) link, out bool ok)
    {
        ok = false;
        var sub = Org.Find(link.Sub);
        var oldBoss = Org.Find(link.OldParent);
        if (sub == null) return $"没有撤销「{step.What}」：那个主体已经删掉了。";
        if ((sub.ParentId ?? "") == link.OldParent) { ok = true; return $"不用撤销「{step.What}」：「{sub.Name}」的上级已经是原来的样子。"; }
        // 之后又在别处（比如另一个栏目的团队图）改过它的上级：不拿旧的一步盖掉新的改动
        if ((sub.ParentId ?? "") != link.NewParent) return $"没有撤销「{step.What}」：「{sub.Name}」的上级之后又改过了。可以在「AI 明细」的「上级」里重新选。";
        if (link.OldParent.Length > 0 && oldBoss == null) return $"没有撤销「{step.What}」：原来的上级已经删掉了。可以在「AI 明细」的「上级」里重新选。";
        if (oldBoss != null && (oldBoss == sub || Org.Descendants(sub).Contains(oldBoss)))
            return $"没有撤销「{step.What}」：「{oldBoss.Name}」现在在「{sub.Name}」下面，改回去会连成一个圈。可以在「AI 明细」的「上级」里重新选。";
        if (oldBoss != null && Projects.LinkProblem(oldBoss, sub) is { } why) return $"没有撤销「{step.What}」：{why}。";
        Org.SetParent(sub, oldBoss);
        Store.Audit(sub, "用户撤销了刚才的修改，" + (oldBoss == null ? "它现在没有上级" : $"上级改回「{oldBoss.Name}」"), "已生效");
        ok = true;
        return $"已撤销：{step.What}。";
    }

    string UndoArrange(UndoStep step)
    {
        var restored = new HashSet<Agent>();
        var kept = 0;
        var sc = new Scene(Scope);
        foreach (var a in sc.Boxes)
        {
            if (!step.Before.TryGetValue(a.Id, out var was) || !step.After.TryGetValue(a.Id, out var put)) continue;   // 之后才新建的
            if (sc.X(a) != put.X || sc.Y(a) != put.Y) { kept++; continue; }       // 排好之后你又拖过它：留在你拖到的地方
            sc.Move(a, was.X, was.Y);
            restored.Add(a);
        }
        // 挪回去的方框彼此不会压在一起（排之前就是这样摆的）；别的方框（新建的、你拖过的）要是被压住了，挪到旁边空地
        var shifted = new List<string>();
        foreach (var a in sc.Boxes.Where(a => !restored.Contains(a)).ToList())
            if (!Org.IsFree(sc, sc.X(a), sc.Y(a), a))
            {
                var (x, y) = Org.FreeSpot(sc, sc.X(a), sc.Y(a), a);
                sc.Move(a, x, y);
                shifted.Add(a.Name);
            }
        return $"已撤销：{step.What}。" +
               (kept > 0 ? $"排好之后你又拖过的 {kept} 个方框留在原地。" : "") +
               (shifted.Count > 0 ? $"「{string.Join("」「", shifted.Take(3))}」{(shifted.Count > 3 ? "等" : "")}挪到了旁边的空位，免得压在一起。" : "");
    }

    // ───────────────────────── 改上下级 ─────────────────────────

    /// <summary>让 boss 当 sub 的上级（boss 为 null = 断开）。改之前记下来，可以撤销。返回给用户看的一句话。</summary>
    public string ChangeParent(Agent sub, Agent boss)
    {
        if (boss != null && Projects.LinkProblem(boss, sub) is { } problem) return "没有改：" + problem + "。";
        if (boss == null && Projects.LedBy(sub) is { } led)
            return $"没有改：「{sub.Name}」是项目「{led.Name}」的总管，它的上级跟着项目走（在「AI 项目表」里改项目放在哪里）。";
        var old = Org.Parent(sub);
        var moved = Org.Descendants(sub).Count;
        RememberParent(sub, boss, boss == null ? $"断开「{sub.Name}」的上级" : $"让「{boss.Name}」当「{sub.Name}」的上级");
        Org.SetParent(sub, boss);
        Store.Audit(sub, boss == null ? "用户取消了它的上级" : $"用户把它的上级设为「{boss.Name}」", "已生效");
        Store.Save();
        return (boss == null ? $"「{sub.Name}」现在没有上级，直接对你负责。" : $"已让「{boss.Name}」当「{sub.Name}」的上级。") +
               (old != null && old != boss ? $"原来的上级「{old.Name}」不再管它。" : "") +
               (moved > 0 ? $"它下面的 {moved} 个主体跟着一起挪过去了。" : "") + "改错了可以点「撤销」。";
    }

    /// <summary>
    /// 几个主体一起改归 boss 管（null = 都没有上级，直接对你负责）。连不了的（会连成圈、不在同一个项目、项目总管）跳过并说明。
    /// 记成一步，可以一起撤销。返回给用户看的一句话。
    /// </summary>
    public string Reparent(IEnumerable<Agent> subs, Agent boss, string what)
    {
        var links = new List<(string, string, string)>();
        var done = new List<string>();
        var skipped = new List<string>();
        foreach (var sub in subs.Distinct().ToList())
        {
            if ((sub.ParentId ?? "") == (boss?.Id ?? "")) continue;
            var why = boss != null ? Projects.LinkProblem(boss, sub)
                : Projects.LedBy(sub) is { } led ? $"它是项目「{led.Name}」的总管，上级跟着项目走" : null;
            if (why != null) { skipped.Add($"「{sub.Name}」（{why}）"); continue; }
            var oldId = sub.ParentId ?? "";
            if (!Org.SetParent(sub, boss)) { skipped.Add($"「{sub.Name}」（会连成一个圈）"); continue; }
            links.Add((sub.Id, oldId, boss?.Id ?? ""));
            done.Add(sub.Name);
            Store.Audit(sub, boss == null ? "用户取消了它的上级" : $"用户把它的上级设为「{boss.Name}」", "已生效");
        }
        if (links.Count > 0)
        {
            Remember(new UndoStep { What = what, Links = links });
            Store.Save();
        }
        var head = boss == null ? "直接对你负责" : $"归「{boss.Name}」管";
        return (done.Count == 0 ? "没有改：" : $"已把「{string.Join("」「", done.Take(6))}」{(done.Count > 6 ? $"等 {done.Count} 个" : "")}改成{head}。") +
               (skipped.Count > 0 ? $"{(done.Count == 0 ? "" : "这几个没改：")}{string.Join("；", skipped.Take(4))}{(skipped.Count > 4 ? "……" : "")}。" : "") +
               (done.Count > 0 ? "改错了可以点「撤销」。" : "");
    }

    // ───────────────────────── 项目结构：改之前问用户的话（几个方框共用） ─────────────────────────

    /// <summary>把 a 挪到 targetScope 这个项目（"" = 最上层）之前问的话。withSubs：它下面的人一起挪。</summary>
    public static string MoveQuestion(Agent a, string targetScope, bool withSubs)
    {
        var target = Projects.Find(targetScope);
        var boss = target == null ? null : Projects.Lead(target);
        var count = Org.Descendants(a).Count;
        var kids = Org.Children(a);
        var oldBoss = Org.Parent(a);
        return $"确定把「{a.Name}」{(withSubs && count > 0 ? $"和它下面的 {count} 个主体" : "")}挪到{(target == null ? "最上层" : $"项目「{target.Name}」")}吗？\n\n" +
               (!withSubs && kids.Count > 0
                   ? $"只挪它自己：它的直接下级（{string.Join("、", kids.Select(k => k.Name))}）留在原地，改归{(oldBoss == null ? "你直接管" : $"「{oldBoss.Name}」管")}。\n\n"
                   : "") +
               (boss != null ? $"挪过去以后它的上级是总管「{boss.Name}」：总管可以把任务派给它、看它的会话。" : "挪过去以后它没有上级，直接对你负责。") +
               "\n\n它的权限、工作目录和会话都不变。";
    }

    /// <summary>把项目 p（连同它的团队和小项目）放进 newParentId（"" = 最上层）之前问的话。</summary>
    public static string MoveProjectQuestion(Project p, string newParentId)
    {
        var target = Projects.Find(newParentId);
        var newBoss = target == null ? Projects.Director : Projects.Lead(target);
        var lead = Projects.Lead(p);
        return $"确定把项目「{p.Name}」（连同它的团队和小项目）挪到{(target == null ? "最上层" : $"「{target.Name}」里面")}吗？\n\n" +
               (lead == null ? "" : newBoss != null
                   ? $"挪过去以后，总管「{lead.Name}」向「{newBoss.Name}」汇报：「{newBoss.Name}」可以把任务派给它、看它（和它下面的人）的会话。"
                   : $"挪过去以后，总管「{lead.Name}」直接对你负责。") +
               "\n\n权限都不变。";
    }

    /// <summary>让 next 当项目 p 的总管之前问的话。</summary>
    public static string LeadQuestion(Project p, Agent next)
    {
        var old = Projects.Lead(p);
        return $"确定让「{next.Name}」当项目「{p.Name}」的总管吗？\n\n" +
               (old != null ? $"「{old.Name}」留在项目里，改归「{next.Name}」管；" : "") +
               $"「{next.Name}」向{(Projects.OuterBoss(p) is { } o ? $"「{o.Name}」" : "你")}汇报，小项目的总管改向它汇报。权限都不变。";
    }

    /// <summary>选 d 当总监（null = 不要总监）之前问的话。</summary>
    public static string DirectorQuestion(Agent d)
    {
        var tops = Projects.Children(null).Select(Projects.Lead).Where(l => l != null).ToList();
        return d == null
            ? "确定不要总监吗？最上层项目的总管会改成直接对你负责。"
            : $"确定让「{d.Name}」当总监吗？\n\n" +
              (tops.Count > 0 ? $"最上层项目的总管（{string.Join("、", tops.Select(l => l.Name))}）都会向它汇报：它可以把任务派给这些总管，" +
                                (Store.Config.ViewAllDescendants ? "也能看各个项目里每个主体的会话。" : "也能看这些总管的会话。") + "\n\n"
                              : "以后建的最上层项目，总管都向它汇报。\n\n") +
              "它自己的权限不变。";
    }

    /// <summary>这个主体哪些地方完全放开了，一句话；都没有就是空字符串。</summary>
    public static string FullText(Agent a)
    {
        var places = AgentTools.FullyOpen(a);
        return places.Count == 0 ? "" : $"对{string.Join("、", places)}完全放开：改文件、运行命令都不会再问你。";
    }

    // ───────────────────────── 删除主体 ─────────────────────────

    /// <summary>
    /// 删除一个主体（withSubs：连同它下面所有的主体）。先弹框问用户。
    /// 只删它自己时，它的下级改由它的上级接管（和以前一样）。
    /// 返回给用户看的一句话（删了，或者为什么删不了）；用户点了取消返回 null。
    /// </summary>
    public string Delete(DependencyObject owner, Agent a, bool withSubs)
    {
        if (a == null || !Store.Config.Agents.Contains(a)) return null;
        var group = withSubs ? Org.Descendants(a) : new List<Agent>();
        if (group.Prepend(a).FirstOrDefault(x => x.IsBusy) is { } busy) return $"「{busy.Name}」正在处理任务，等它做完再删除。";
        if (Projects.LedBy(a) is { } led)
            return $"「{a.Name}」是项目「{led.Name}」的总管，不能直接删除：先在「AI 项目表」里给这个项目换一位总管，或者删除整个项目。";
        if (group.FirstOrDefault(x => Projects.LedBy(x) != null) is { } lead)
            return $"「{a.Name}」下面的「{lead.Name}」是项目「{Projects.LedBy(lead).Name}」的总管，不能一起删：先在「AI 项目表」里处理那个项目。";

        var kids = Org.Children(a);
        string message;
        if (withSubs && group.Count > 0)
            message = $"确定删除主体「{a.Name}」和它下面的 {group.Count} 个主体吗？\n\n" +
                      $"会一起删除：{string.Join("、", group.Take(12).Select(x => x.Name))}{(group.Count > 12 ? " 等" : "")}。\n\n" +
                      "它们的会话会一起删除，无法恢复。";
        else
        {
            message = $"确定删除主体「{a.Name}」吗？它的会话会一起删除，无法恢复。";
            if (kids.Count > 0)
                message += $"\n\n它的下级（{string.Join("、", kids.Select(k => k.Name))}）会改由它的上级接管。";
        }
        if (MessageBox.Show(Window.GetWindow(owner), message, withSubs && group.Count > 0 ? "删除主体和它的下级" : "删除主体",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) != MessageBoxResult.OK) return null;
        if (group.Prepend(a).FirstOrDefault(x => x.IsBusy) is { } nowBusy) return $"没有删：「{nowBusy.Name}」刚开始处理任务，等它做完再删除。";

        var wasDirector = Projects.IsDirector(a);
        // 从最下面一层往上删：每删一个，它的下级都已经不在了，不会被临时挂到别人下面
        foreach (var x in group.OrderByDescending(Depth)) Org.Remove(x);
        Org.Remove(a);
        if (wasDirector) Store.Config.DirectorId = "";      // 最上层项目的总管跟着改由总监原来的上级（通常是你）管
        Forget();
        if (Selected == a || group.Contains(Selected)) Select(null);
        Store.Save();
        return withSubs && group.Count > 0 ? $"已删除「{a.Name}」和它下面的 {group.Count} 个主体。" : $"已删除「{a.Name}」。";

        static int Depth(Agent x)
        {
            var n = 0;
            for (var up = Org.Parent(x); up != null && n < 1000; up = Org.Parent(up)) n++;
            return n;
        }
    }
}
