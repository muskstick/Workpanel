using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace Workpanel.Views;

public partial class OrgView
{
    // ───────────────────────── 右键菜单 ─────────────────────────
    //
    // 对着一个方框点右键：添加（下级、同级、复制）、归类到项目（连同下级 / 只挪它自己）、归纳（以它为总管建项目、把同级或散着的收到它下面）、
    // 转移（换上级、把下级转给别人、挪整个项目）、设为总管 / 总监、删除（只删它 / 连同全部下级）。
    // 改项目结构、一次改好几个人的上级、删除，都先弹框说清楚后果，点了“确定”才改；改上下级可以「撤销」。

    /// <summary>菜单项。标题里的下划线要写两遍，不然会被当成快捷键的记号吃掉（名字里可能有下划线）。</summary>
    static MenuItem Item(string header, Action click, string id, bool enabled = true, string tip = null)
    {
        var item = new MenuItem { Header = header.Replace("_", "__"), IsEnabled = enabled };
        AutomationProperties.SetName(item, header);
        AutomationProperties.SetAutomationId(item, id);
        if (tip != null)
        {
            item.ToolTip = tip;
            ToolTipService.SetShowOnDisabled(item, true);
        }
        if (click != null) item.Click += (_, _) => click();
        return item;
    }

    static MenuItem Sub(string header, string id, bool enabled = true, string tip = null) => Item(header, null, id, enabled, tip);

    /// <summary>点了任何一项，整个菜单（连同打开着的子菜单）都关掉。</summary>
    ContextMenu NewMenu()
    {
        var menu = new ContextMenu { Placement = PlacementMode.MousePoint, PlacementTarget = Surface };
        menu.AddHandler(MenuItem.ClickEvent, new RoutedEventHandler((_, e) =>
        {
            if (e.OriginalSource is MenuItem { HasItems: false }) menu.IsOpen = false;
        }), handledEventsToo: true);
        return menu;
    }

    /// <summary>等菜单关掉再做（弹确认框、换栏目都不在菜单自己的事件里做）。</summary>
    void Later(Action act) => Dispatcher.BeginInvoke(act);

    /// <summary>问一句，用户点了“确定”才改；改完把结果写在画布下面。</summary>
    void AskThen(string title, string question, Func<string> apply) => Later(() =>
    {
        if (MessageBox.Show(Window.GetWindow(this), question, title, MessageBoxButton.OKCancel, MessageBoxImage.Question,
                MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
        try { Tip.Text = apply(); }
        catch (InvalidOperationException ex) { Tip.Text = "没有改：" + ex.Message; }
    });

    void ShowMenu(Agent a)
    {
        if (!Store.Config.Agents.Contains(a)) return;
        var menu = NewMenu();
        var led = Projects.LedBy(a);
        var director = Projects.IsDirector(a);
        var via = scene.Via(a);
        var kids = Org.Children(a);
        var all = Org.Descendants(a);
        var label = Projects.Label(a);
        menu.Items.Add(Item($"「{a.Name}」" + (label.Length > 0 ? "　" + label : ""), null, "MenuTitle", enabled: false));

        if (via != null)
            menu.Items.Add(Item($"打开项目「{via.Name}」的团队", () => Later(() => OpenTeam(via)), "MenuOpenProject"));
        menu.Items.Add(Item("和它聊天", () => AppEvents.RaiseChatWith(a), "MenuChat"));
        if (!focus.HasDetail)
            menu.Items.Add(Item("查看明细（职责、上级、权限）", () => Later(() => ShowDetailElsewhere(a)), "MenuDetail"));
        menu.Items.Add(new Separator());

        // 添加
        var add = Sub("添加", "MenuAdd");
        add.Items.Add(Item("添加下级", () => AddSub(a), "MenuAddSub",
            tip: via != null ? $"新下级放进项目「{via.Name}」里，在那个项目的团队里能看到" : null));
        var siblingProblem = director ? "总监在最上面，没有同级" : led != null ? "项目总管的上级跟着项目走，在这里加不了同级" : null;
        menu.Items.Add(add);
        add.Items.Add(Item("添加同级（同一个上级）", () => AddSibling(a), "MenuAddSibling", siblingProblem == null, siblingProblem));
        add.Items.Add(Item("复制一个（只复制名称、职责和驱动它的 AI；权限不复制）", () => Copy(a), "MenuCopy"));

        // 归类到项目
        if (director || led != null)
            menu.Items.Add(Sub("归类到项目", "MenuClassify", false,
                director ? "总监在最上层，不属于任何项目" : $"它是项目「{led.Name}」的总管，要挪就挪整个项目（见「转移」）"));
        else if (all.Count == 0)
            menu.Items.Add(ProjectsMenu("归类到项目", "MenuClassify", a, true));
        else
        {
            menu.Items.Add(ProjectsMenu($"归类到项目（连同下面的 {all.Count} 个主体）", "MenuClassify", a, true));
            menu.Items.Add(ProjectsMenu("归类到项目（只挪它自己，下级留在原地）", "MenuClassifyAlone", a, false));
        }

        // 归纳
        var gather = Sub("归纳", "MenuGather");
        var canLead = Projects.LeadCandidates(a.ProjectId).Contains(a);
        gather.Items.Add(Item(all.Count > 0 ? $"以它为总管新建项目（带上它下面的 {all.Count} 个主体）…" : "以它为总管新建项目…",
            () => Later(() => NewProject(a.ProjectId, a)), "MenuGatherProject", canLead,
            canLead ? null : director ? "总监不能当项目的总管" : "它已经是一个项目的总管了"));
        var siblings = Gatherable(a, scene.Boxes.Where(x => x != a && (x.ParentId ?? "") == (a.ParentId ?? "")));
        gather.Items.Add(Item($"把它的同级都归到它下面（{siblings.Count} 个）", () => GatherUnder(a, siblings, "同级"), "MenuGatherSiblings",
            siblings.Count > 0, siblings.Count > 0 ? null : "没有可以归到它下面的同级"));
        var loose = Gatherable(a, scene.Boxes.Where(x => x != a && Org.Parent(x) == null));
        gather.Items.Add(Item($"把没有上级的都归到它下面（{loose.Count} 个）", () => GatherUnder(a, loose, "没有上级的主体"), "MenuGatherLoose",
            loose.Count > 0, loose.Count > 0 ? null : "这个团队里没有可以归到它下面、又没有上级的主体"));
        menu.Items.Add(gather);

        // 转移（只套一层子菜单：层数多了用鼠标和读屏软件都不好点）
        if (led != null) menu.Items.Add(MoveProjectMenu(led));
        var bossProblem = director ? "总监在最上面，没有上级" : led != null ? "项目总管的上级跟着项目走：挪整个项目才会换" : null;
        menu.Items.Add(bossProblem != null ? Sub("转移：换上级", "MenuBoss", false, bossProblem) : BossMenu(a));
        if (kids.Count > 0) menu.Items.Add(HandOverMenu(a, kids));

        // 设为总管 / 总监
        if (Projects.Of(a) is { } own && led == null)
            menu.Items.Add(Item($"设为项目「{own.Name}」的总管", () => AskThen("换总管", OrgFocus.LeadQuestion(own, a), () => Projects.SetLead(own, a)),
                "MenuMakeLead"));
        else if (a.ProjectId.Length == 0 && led == null)
            menu.Items.Add(director
                ? Item("取消它的总监", () => AskThen("选总监", OrgFocus.DirectorQuestion(null), () => Projects.SetDirector(null)), "MenuMakeDirector")
                : Item("设为总监（管所有最上层的项目）", () => AskThen("选总监", OrgFocus.DirectorQuestion(a), () => Projects.SetDirector(a)), "MenuMakeDirector"));
        menu.Items.Add(new Separator());

        // 删除
        menu.Items.Add(Item(kids.Count > 0 ? "删除它（下级交给它的上级）…" : "删除…", () => Later(() => Delete(a, false)), "MenuDelete"));
        if (all.Count > 0)
            menu.Items.Add(Item($"删除它和下面的 {all.Count} 个主体…", () => Later(() => Delete(a, true)), "MenuDeleteAll"));

        menu.IsOpen = true;
    }

    /// <summary>空白处的右键菜单：在点的地方新建主体、自动排列、新建项目。</summary>
    void ShowCanvasMenu(Point at)
    {
        var menu = NewMenu();
        menu.Items.Add(Item("在这里新建主体", () =>
        {
            var sc = new Scene(Scope);
            var (x, y) = Org.FreeSpot(sc, Math.Max(10, at.X - NodeW / 2), Math.Max(10, at.Y - NodeH / 2));
            AddAgent(x, y, Scope, Projects.Lead(Proj));
        }, "CanvasNewAgent"));
        menu.Items.Add(Item("自动排列", () => Arrange_Click(this, new RoutedEventArgs()), "CanvasArrange"));
        menu.Items.Add(Item(Proj != null ? "新建小项目…" : "新建项目…", () => Later(() => NewProject(Scope, null)), "CanvasNewProject"));
        menu.IsOpen = true;
    }

    // ───────────────────────── 添加 ─────────────────────────

    void AddSub(Agent a)
    {
        var sc = new Scene(a.ProjectId);        // 代表小项目的方框：新下级放进那个项目
        var (x, y) = sc.Has(a) ? Org.SpotForNewChild(sc, a) : Org.FreeSpot(sc, Org.Margin, Org.Margin);
        var kid = AddAgent(x, y, a.ProjectId, a);
        if (!new Scene(Scope).Has(kid) && Projects.Of(kid) is { } p)
            Tip.Text += $"它在项目「{p.Name}」的团队里（双击「{a.Name}」打开）。";
    }

    void AddSibling(Agent a)
    {
        var sc = new Scene(a.ProjectId);
        var (x, y) = Org.FreeSpot(sc, sc.X(a) + NodeW + 30, sc.Y(a), a);
        AddAgent(x, y, a.ProjectId, Org.Parent(a));
    }

    /// <summary>复制一个：名称、职责、驱动它的 AI、工作目录照抄；权限、会话、服务器、MCP 一个都不带（新主体一律从没有权限开始）。</summary>
    void Copy(Agent a)
    {
        var stem = (a.Name.Length > 34 ? a.Name.Substring(0, 34) : a.Name) + " 副本";
        var name = stem;
        for (var i = 2; Org.ByName(name) != null; i++) name = stem + " " + i;
        // 总管的复制品是它项目里的成员，归它管；别的和原来的上级一样
        var boss = Projects.LedBy(a) != null ? a : Org.Parent(a);
        if (boss != null && boss != a && boss.ProjectId != a.ProjectId) boss = null;
        var sc = new Scene(a.ProjectId);
        var (x, y) = sc.Has(a) ? Org.FreeSpot(sc, sc.X(a) + NodeW + 30, sc.Y(a), a) : Org.FreeSpot(sc, Org.Margin, Org.Margin);
        var copy = new Agent
        {
            Name = name, Role = a.Role, AiId = a.AiId, ProjectId = a.ProjectId, ParentId = boss?.Id ?? "",
            WorkDir = a.WorkDir, WorkDirFromProject = a.WorkDirFromProject, X = x, Y = y
        };
        Store.Config.Agents.Add(copy);
        Store.Audit(copy, $"用户复制了「{a.Name}」（只复制名称、职责和驱动它的 AI，权限没有复制）", "已生效");
        Tip.Text = $"复制了「{a.Name}」，新的叫「{name}」" + (boss != null ? $"，上级是「{boss.Name}」" : "") +
                   "。只复制了职责、驱动它的 AI 和工作目录；权限一个都没开，会话也是空的。";
        if (new Scene(Scope).Has(copy)) { Select(copy); focus.RequestRename(copy); }
        Store.Save();
    }

    // ───────────────────────── 归类到项目 ─────────────────────────

    /// <summary>“最上层”加上每个项目（小项目缩进），点一个就问清楚再挪。withSubs：连同它下面的人。</summary>
    MenuItem ProjectsMenu(string header, string id, Agent a, bool withSubs)
    {
        var sub = Sub(header, id);
        void Option(string scope, string text, string optionId)
        {
            var here = a.ProjectId == scope;
            var item = Item(text, () => AskThen("挪到别的项目", OrgFocus.MoveQuestion(a, scope, withSubs), () => Projects.MoveAgent(a, scope, withSubs)),
                optionId, !here, here ? "它现在就在这里" : null);
            item.IsChecked = here;
            sub.Items.Add(item);
        }
        Option("", "最上层（不属于任何项目）", id + "_top");
        foreach (var p in Projects.TreeOrder())
            Option(p.Id, new string('　', Projects.Depth(p) * 2) + "📂 " + p.Name, id + "_" + p.Id);
        if (Projects.All.Count == 0)
            sub.Items.Add(Item("还没有项目：先「归纳」里以它为总管新建一个，或在「AI 项目表」里新建", null, id + "_none", false));
        return sub;
    }

    // ───────────────────────── 归纳 ─────────────────────────

    /// <summary>可以归到 a 下面的主体：和它在同一个项目，不是总监、不是项目总管，也不是它的上级（不然会连成圈）。</summary>
    static List<Agent> Gatherable(Agent a, IEnumerable<Agent> candidates) =>
        candidates.Where(x => Projects.LinkProblem(a, x) == null).ToList();

    void GatherUnder(Agent a, List<Agent> subs, string what) => Later(() =>
    {
        var names = string.Join("、", subs.Take(12).Select(x => x.Name)) + (subs.Count > 12 ? " 等" : "");
        if (MessageBox.Show(Window.GetWindow(this),
                $"确定把{what}（{names}，共 {subs.Count} 个）都归到「{a.Name}」下面吗？\n\n" +
                $"归过去以后「{a.Name}」可以把任务派给它们、看它们的会话；它们下面的人跟着一起过去。权限都不变。\n\n改错了可以点「撤销」一次改回来。",
                "归纳", MessageBoxButton.OKCancel, MessageBoxImage.Question, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
        Tip.Text = focus.Reparent(subs, a, $"把{subs.Count} 个{what}归到「{a.Name}」下面");
    });

    // ───────────────────────── 转移 ─────────────────────────

    /// <summary>换上级：这张画布上能当它上级的每一位，加上“没有上级”。</summary>
    MenuItem BossMenu(Agent a)
    {
        var sub = Sub("转移：换上级", "MenuBoss");
        if ((a.ParentId ?? "").Length > 0)
            sub.Items.Add(Item("没有上级（直接对我负责）", () => ChangeParent(a, null), "MenuBoss_none"));
        var any = false;
        foreach (var b in scene.Boxes.Where(b => Projects.LinkProblem(b, a) == null))
        {
            sub.Items.Add(Item($"让「{b.Name}」当它的上级", () => ChangeParent(a, b), "MenuBoss_" + b.Id));
            any = true;
        }
        if (!any && sub.Items.Count == 0) sub.Items.Add(Item("这个团队里没有能当它上级的主体", null, "MenuBoss_empty", false));
        return sub;
    }

    /// <summary>把它的直接下级（连同它们下面的人）都转给另一位，或者都改成没有上级。</summary>
    MenuItem HandOverMenu(Agent a, List<Agent> kids)
    {
        var sub = Sub($"转移：把它的 {kids.Count} 个直接下级转给", "MenuHandOver");
        void Option(Agent to, string text, string id) => sub.Items.Add(Item(text, () => Later(() =>
        {
            var movable = kids.Where(k => to == null ? Projects.LedBy(k) == null : Projects.LinkProblem(to, k) == null).ToList();
            if (MessageBox.Show(Window.GetWindow(this),
                    $"确定把「{a.Name}」的直接下级（{string.Join("、", kids.Select(k => k.Name))}）都" +
                    (to == null ? "改成没有上级、直接对你负责吗？" : $"转给「{to.Name}」吗？\n\n转过去以后「{to.Name}」可以把任务派给它们、看它们的会话。") +
                    (movable.Count < kids.Count ? $"\n\n其中 {kids.Count - movable.Count} 个转不了，会留在原地（原因见改完后的说明）。" : "") +
                    "\n\n它们下面的人跟着一起过去，权限都不变。改错了可以点「撤销」一次改回来。",
                    "转移下级", MessageBoxButton.OKCancel, MessageBoxImage.Question, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
            Tip.Text = focus.Reparent(kids, to, to == null ? $"「{a.Name}」的下级改成没有上级" : $"把「{a.Name}」的下级转给「{to.Name}」");
        }), id));
        Option(null, "没有上级（直接对我负责）", "MenuHandOver_none");
        var under = Org.Descendants(a);
        foreach (var b in scene.Boxes.Where(b => b != a && !under.Contains(b) && b.ProjectId == a.ProjectId && Projects.LedBy(b) == null))
            Option(b, $"「{b.Name}」", "MenuHandOver_" + b.Id);
        return sub;
    }

    /// <summary>项目总管：把整个项目（连同团队和小项目）放进别的大项目，或者放到最上层。</summary>
    MenuItem MoveProjectMenu(Project p)
    {
        var sub = Sub($"转移：把整个项目「{p.Name}」放进", "MenuMoveProject");
        var below = Projects.Descendants(p);
        void Option(string id, string text, string itemId)
        {
            var here = p.ParentProjectId == id;
            var item = Item(text, () => AskThen("挪动项目", OrgFocus.MoveProjectQuestion(p, id), () => Projects.MoveProject(p, id)),
                itemId, !here, here ? "它现在就在这里" : null);
            item.IsChecked = here;
            sub.Items.Add(item);
        }
        Option("", "最上层（由总监管）", "MenuMoveProject_top");
        foreach (var x in Projects.TreeOrder().Where(x => x != p && !below.Contains(x)))
            Option(x.Id, new string('　', Projects.Depth(x) * 2) + "📂 " + x.Name, "MenuMoveProject_" + x.Id);
        return sub;
    }

    // ───────────────────────── 删除、打开别的栏目 ─────────────────────────

    void Delete(Agent a, bool withSubs)
    {
        if (focus.Delete(this, a, withSubs) is { } said) Tip.Text = said;
    }

    /// <summary>新建项目（以 lead 为总管时就是“归纳”）：建好以后这几个方框换成新项目的团队。</summary>
    void NewProject(string parentId, Agent lead)
    {
        var dialog = new ProjectDialog(parentId, lead == null ? "" : lead.Name + "的项目", lead) { Owner = Window.GetWindow(this) };
        if (dialog.ShowDialog() == true && dialog.Result != null) ShowTeam(dialog.Result.Id);
    }

    void OpenTeam(Project p) => ShowTeam(p.Id);

    /// <summary>这个栏目里没有「AI 明细」：转到另一个放着「AI 明细」的栏目，换成这个团队，在那里选中它。</summary>
    void ShowDetailElsewhere(Agent a)
    {
        var target = Store.Config.Sections.FirstOrDefault(s => s != section && s.Widgets.Any(w => w?.Type == WidgetType.OrgDetail));
        if (target == null)
        {
            Tip.Text = "没有放着「AI 明细」方框的栏目。点右上角「＋ 添加方框」，加一个「AI 明细」，就能在这里改它的设置。";
            return;
        }
        var there = OrgFocus.Of(target);
        there.ShowTeam(new Scene(Scope).Has(a) ? Scope : a.ProjectId);
        AppEvents.RaiseShowSection(target);
        there.Select(new Scene(there.Scope).Has(a) ? a : null);
    }
}
