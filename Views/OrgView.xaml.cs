using System.Collections.Specialized;
using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>
/// AI 团队层级：每个主体是一个方框，连线表示上下级。
/// 拖方框 = 移动位置；从方框下方的圆点拖到另一个方框 = 把它设为下级；双击连线 = 断开；右键方框 = 归类、转移、添加、删除等。
/// 点一个方框就选中它，同一个栏目里的「AI 明细」方框显示它的设置（见 OrgFocus）。
/// </summary>
public partial class OrgView : UserControl
{
    const double NodeW = Org.NodeW, NodeH = Org.NodeH, Dot = 16;

    record TeamChoice(string Id, string Name) { public override string ToString() => Name; }     // 读屏软件读到的是名字

    static readonly Brush LineColor = new SolidColorBrush(Color.FromRgb(0x94, 0xA3, 0xC4));

    bool loading;

    // 这个方框在哪个栏目里；显示哪个团队由同一个栏目的几个方框共用（OrgFocus.Scope），在项目表或“当前团队”里就地切换
    readonly Section section;
    readonly OrgFocus focus;
    string Scope => focus.Scope;
    Project Proj => Projects.Find(Scope);
    bool Gone => Scope.Length > 0 && Proj == null;      // 显示的项目已经删掉了
    Agent selected => focus.Selected;
    Scene scene = new("");      // 现在画着的这张图（每次重画时重新算）

    // 拖动状态：要么在移动一个方框，要么在从圆点拉一条线
    Agent moving, linking;
    Vector grabOffset;
    Point linkEnd, downAt;
    bool dragStarted;           // 按下之后真的拖动了（超过系统的拖动距离），不是手抖

    public OrgView(Widget w, Section section = null)
    {
        this.section = section;
        focus = OrgFocus.Of(section);
        InitializeComponent();
        // 拖动中途鼠标被抢走（弹出确认框、切换窗口）：当作拖动结束，免得方框一直粘在鼠标上
        Surface.LostMouseCapture += (_, e) => { if (e.OriginalSource == Surface) EndDrag(null); };
        Loaded += (_, _) =>
        {
            Attach(true);
            focus.Check();
            RefreshTeams();
            Redraw();
            RefreshUndo();
        };
        Unloaded += (_, _) => Attach(false);
    }

    /// <summary>看得见时才盯着主体、项目和选中项的变化；换到别的栏目时松开，免得画布一直留在内存里。</summary>
    void Attach(bool on)
    {
        Store.Config.Agents.CollectionChanged -= Agents_Changed;
        Projects.Changed -= Projects_Changed;
        focus.SelectedChanged -= Focus_Changed;
        focus.ScopeChanged -= Scope_Changed;
        focus.UndoChanged -= RefreshUndo;
        OrgFocus.GrantsChanged -= Grants_Changed;
        foreach (var a in Store.Config.Agents) a.PropertyChanged -= Agent_Changed;
        if (!on) return;
        Store.Config.Agents.CollectionChanged += Agents_Changed;
        Projects.Changed += Projects_Changed;
        focus.SelectedChanged += Focus_Changed;
        focus.ScopeChanged += Scope_Changed;
        focus.UndoChanged += RefreshUndo;
        OrgFocus.GrantsChanged += Grants_Changed;
        foreach (var a in Store.Config.Agents) Watch(a);
    }

    // 主体多了或少了（包括 AI 经你同意后新建的下级）：画布跟着变
    void Agents_Changed(object sender, NotifyCollectionChangedEventArgs e)
    {
        if (Projects.Applying) return;
        focus.Check();
        Redraw();
    }

    // 项目的结构变了（新建、挪动、删除项目，换总管、总监，成员进出）：团队列表和画布都重来
    void Projects_Changed()
    {
        focus.Check();
        RefreshTeams();
        Redraw();
    }

    // 换了显示的团队（项目表里点了别的项目、双击了代表小项目的方框……）：换一张图，从左上角看起
    void Scope_Changed()
    {
        EndDrag(null);
        Tip.Text = "";
        RefreshTeams();
        Redraw();
        RefreshUndo();
        OrgScroll.ScrollToHorizontalOffset(0);
        OrgScroll.ScrollToVerticalOffset(0);
    }

    void Focus_Changed(Agent old, Agent now)
    {
        // 拖动中途选中项被别处换掉：先结束拖动
        if (moving != null && moving != now) EndDrag(null);
        Redraw();
    }

    void Grants_Changed(object from, Agent a) => Redraw();      // 方框上的“完全放开”标记跟着变

    void Watch(Agent a)
    {
        a.PropertyChanged -= Agent_Changed;
        a.PropertyChanged += Agent_Changed;
    }

    void Agent_Changed(object sender, PropertyChangedEventArgs e)
    {
        if (Projects.Applying) return;      // 一次改好几处的中途：等改完一起刷新
        if (e.PropertyName is nameof(Agent.ParentId) or nameof(Agent.ProjectId))
        {
            focus.Check();          // 挪到别的项目去了
            Redraw();
        }
        else if (e.PropertyName == nameof(Agent.FullLocal)) Redraw();      // “完全放开”的标记
    }

    void RefreshUndo()
    {
        var step = focus.Undo;
        if (step == null) { UndoBtn.Visibility = Visibility.Collapsed; return; }
        var what = step.What;
        UndoBtn.Content = "撤销：" + (what.Length > 24 ? what.Substring(0, 24) + "…" : what);
        UndoBtn.ToolTip = "撤销：" + what;
        UndoBtn.Visibility = Visibility.Visible;
    }

    void Undo_Click(object sender, RoutedEventArgs e)
    {
        Tip.Text = focus.UndoLast();
        Redraw();
    }

    void Select(Agent a)
    {
        focus.Select(a);
        if (a != null && !focus.HasDetail)
            Tip.Text = $"已选中「{a.Name}」。这个栏目里没有「AI 明细」方框，看不到它的设置：右键它选「查看明细」，或者从「＋ 添加方框」里加一个「AI 明细」。";
    }

    // ───────────────────────── 工具栏 ─────────────────────────

    void New_Click(object sender, RoutedEventArgs e)
    {
        // 先在看得见的区域里找一块空地，不压住别的方框；看得见的地方满了才往外放（放完会滚过去让你看到）
        var view = (OrgScroll.HorizontalOffset, OrgScroll.VerticalOffset, OrgScroll.ViewportWidth, OrgScroll.ViewportHeight);
        var (x, y) = Org.FreeSpot(new Scene(Scope), OrgScroll.HorizontalOffset + Org.Margin, OrgScroll.VerticalOffset + Org.Margin, within: view);
        var agent = AddAgent(x, y, Scope, Projects.Lead(Proj));
        // 在原来看得见的区域里找到的就不滚动（画布变大、多出滚动条时看得见的区域会小一点，但方框还在原地）
        var found = x >= view.Item1 && x + NodeW <= view.Item1 + view.Item3 && y >= view.Item2 && y + NodeH + Dot <= view.Item2 + view.Item4;
        if (!found) ScrollIntoView(agent);
    }

    /// <summary>
    /// 新建一个主体放在 (x, y)：属于 scope 这个项目，上级是 boss，工作目录默认是项目文件夹。权限照旧一个都没开。
    /// 新建完选中它，「AI 明细」把光标放进名称框。
    /// </summary>
    Agent AddAgent(double x, double y, string scope, Agent boss)
    {
        var n = Store.Config.Agents.Count;
        var name = "新主体 " + (n + 1);
        for (var i = n + 2; Org.ByName(name) != null; i++) name = "新主体 " + i;
        var p = Projects.Find(scope);
        var agent = new Agent { Name = name, X = x, Y = y, ProjectId = scope ?? "", ParentId = boss?.Id ?? "", WorkDir = Projects.DefaultWorkDir(p, "") };
        agent.WorkDirFromProject = agent.WorkDir.Length > 0;
        Store.Config.Agents.Add(agent);
        Store.Audit(agent, boss == null ? "用户新建了这个主体" : $"用户新建了这个主体，上级是「{boss.Name}」", "已生效");
        Tip.Text = $"新建了「{name}」" + (p != null ? $"，在项目「{p.Name}」里" : "") + (boss != null ? $"，上级是「{boss.Name}」" : "") +
                   (agent.WorkDir.Length > 0 ? "，工作目录先填了项目文件夹" : "") + "。它的权限一个都没开，要用什么到「AI 明细」里打开。";
        if (new Scene(Scope).Has(agent))
        {
            Select(agent);
            focus.RequestRename(agent);
        }
        Store.Save();
        return agent;
    }

    /// <summary>方框不在看得见的区域里时，把画布滚过去。</summary>
    void ScrollIntoView(Agent a)
    {
        OrgScroll.UpdateLayout();
        var (x, y) = (scene.X(a), scene.Y(a));
        if (x < OrgScroll.HorizontalOffset || x + NodeW > OrgScroll.HorizontalOffset + OrgScroll.ViewportWidth)
            OrgScroll.ScrollToHorizontalOffset(Math.Max(0, x - Org.Margin));
        if (y < OrgScroll.VerticalOffset || y + NodeH + Dot > OrgScroll.VerticalOffset + OrgScroll.ViewportHeight)
            OrgScroll.ScrollToVerticalOffset(Math.Max(0, y - Org.Margin));
    }

    void Arrange_Click(object sender, RoutedEventArgs e)
    {
        var before = focus.Positions();
        Org.AutoArrange(new Scene(Scope), OrgScroll.ViewportWidth, OrgScroll.ViewportHeight);
        focus.Remember(new OrgFocus.UndoStep { What = "自动排列", Before = before, After = focus.Positions() });
        Redraw();
        OrgScroll.ScrollToHorizontalOffset(0);
        OrgScroll.ScrollToVerticalOffset(0);
        Tip.Text = "已按上下级排好：上级在上，下级在下，左右顺序按你原来摆的位置；没有上下级的方框排在下面。不满意可以点「撤销」。";
        Store.Save();
    }

    // ───────────────────────── 当前团队 ─────────────────────────

    /// <summary>画布上面的“当前团队”：最上层的团队，加上每个项目（小项目缩进）。选一个就在这里换成那个团队。</summary>
    void RefreshTeams()
    {
        var was = loading;
        loading = true;     // 代码里换选中项，不能当成用户选的
        var list = new List<TeamChoice> { new("", "👥 最上层的团队") };
        foreach (var p in Projects.TreeOrder())
            list.Add(new(p.Id, new string('　', Projects.Depth(p) * 2) + "📂 " + p.Name));
        if (Gone) list.Insert(0, new(Scope, "（这个项目已经删掉了）"));
        TeamBox.ItemsSource = list;
        TeamBox.SelectedItem = list.FirstOrDefault(c => c.Id == Scope);
        loading = was;
    }

    /// <summary>项目表、“当前团队”、双击代表小项目的方框都走这里：同一个栏目里的几个方框一起换成那个团队。</summary>
    internal void ShowTeam(string projectId) => focus.ShowTeam(projectId);

    void Team_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || TeamBox.SelectedItem is not TeamChoice c || c.Id == Scope) return;
        // 等这次选择处理完再换（换的时候会重做这个列表）
        Dispatcher.BeginInvoke(() => focus.ShowTeam(c.Id));
    }

    /// <summary>关着的下拉框按方向键会直接换选中项，等于马上换团队：改成先把列表打开，用方向键挑好、按回车才换过去。</summary>
    void Team_Keys(object sender, KeyEventArgs e)
    {
        if (!TeamBox.IsDropDownOpen && Keyboard.Modifiers == ModifierKeys.None
            && e.Key is Key.Up or Key.Down or Key.Home or Key.End or Key.PageUp or Key.PageDown)
        {
            TeamBox.IsDropDownOpen = true;
            e.Handled = true;
        }
    }
}
