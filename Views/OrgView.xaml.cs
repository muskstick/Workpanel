using System.Collections.Specialized;
using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using ShapePath = System.Windows.Shapes.Path;     // 项目全局引用了 System.IO，直接写 Path 会有歧义

namespace Workpanel.Views;

/// <summary>
/// AI 团队层级：每个主体是一个方框，连线表示上下级。
/// 拖方框 = 移动位置；从方框下方的圆点拖到另一个方框 = 把它设为下级；双击连线 = 断开。
/// 右侧面板设置选中主体的职责、上级和各项权限。
/// </summary>
public partial class OrgView : UserControl
{
    const double NodeW = Org.NodeW, NodeH = Org.NodeH, Dot = 16;

    record ParentChoice(string Id, string Name) { public override string ToString() => Name; }     // 读屏软件读到的是名字
    record TeamChoice(string Id, string Name) { public override string ToString() => Name; }

    static Section lastTop;     // 最近看过的最上层团队栏目：从项目里“回到最上层的团队”时回到这里

    static readonly Brush LineColor = new SolidColorBrush(Color.FromRgb(0x94, 0xA3, 0xC4));

    Agent selected;
    bool loading;
    string nameBefore = "";     // 选中的主体改名之前的名字：改成重名的话退回去

    // 这个方框在哪个栏目里：项目栏目里只显示那个项目的团队，别的栏目显示最上层的团队
    readonly Section section;
    string Scope => section?.ProjectId ?? "";
    Project Proj => Projects.Find(Scope);
    bool Gone => Scope.Length > 0 && Proj == null;      // 显示的项目已经删掉了
    Scene scene = new("");      // 现在画着的这张图（每次重画时重新算）

    // 拖动状态：要么在移动一个方框，要么在从圆点拉一条线
    Agent moving, linking;
    Vector grabOffset;
    Point linkEnd, downAt;
    bool dragStarted;           // 按下之后真的拖动了（超过系统的拖动距离），不是手抖

    public OrgView(Widget w, Section section = null)
    {
        this.section = section;
        InitializeComponent();
        DeepBox.IsChecked = Store.Config.ViewAllDescendants;
        // 拖动中途鼠标被抢走（弹出确认框、切换窗口）：当作拖动结束，免得方框一直粘在鼠标上
        Surface.LostMouseCapture += (_, e) => { if (e.OriginalSource == Surface) EndDrag(null); };
        // 主体多了或少了（包括 AI 经你同意后新建的下级）：画布和右边的说明都要跟着变。
        // 有主体被删掉时，每个画布记着的那一步撤销都作废（看不见的画布也一样），免得撤销时拉回一个不存在的上级或连成圈
        Store.Config.Agents.CollectionChanged += (_, e) =>
        {
            if (e.Action is NotifyCollectionChangedAction.Remove or NotifyCollectionChangedAction.Reset or NotifyCollectionChangedAction.Replace) Forget();
            if (IsLoaded && !Projects.Applying) { Redraw(); RefreshDetail(); }
        };
        // 项目的结构变了（新建、挪动、删除项目，换总管、总监，成员进出）：之前那一步撤销作废，画布和右边都重来
        Projects.Changed += () =>
        {
            Forget();
            if (!IsLoaded) return;
            if (selected != null && !new Scene(Scope).Has(selected)) { CommitName(); selected = null; }
            RefreshTeams();
            Redraw();
            RefreshDetail();
        };
        Loaded += (_, _) =>
        {
            ServerGrantsChanged -= OnServerGrantsChanged;
            ServerGrantsChanged += OnServerGrantsChanged;
            foreach (var a in Store.Config.Agents) Watch(a);
            if (selected != null && (!Store.Config.Agents.Contains(selected) || !new Scene(Scope).Has(selected))) selected = null;
            if (Scope.Length == 0 && section != null) lastTop = section;
            RefreshTeams();
            Redraw();
            RefreshDetail();
        };
        Unloaded += (_, _) =>
        {
            ServerGrantsChanged -= OnServerGrantsChanged;
            foreach (var a in Store.Config.Agents) a.PropertyChanged -= Agent_Changed;
        };
    }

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
            if (selected != null && !new Scene(Scope).Has(selected)) { CommitName(); selected = null; }      // 挪到别的项目去了
            Redraw();
            RefreshDetail();
        }
        else if (e.PropertyName == nameof(Agent.FullLocal)) { Redraw(); if (sender == selected) RefreshDetail(); }
        else if (sender == selected && e.PropertyName is nameof(Agent.CodeAccess) or nameof(Agent.WorkDir) or nameof(Agent.AllowCommands)
                     or nameof(Agent.AiId))
        {
            RefreshCodeSummary();
            if (e.PropertyName == nameof(Agent.AiId)) { RefreshServerSummary(); RefreshPanelSummary(); RefreshTeamSummary(); RefreshViewSummary(); }
            else if (e.PropertyName == nameof(Agent.WorkDir)) { RefreshServerSummary(); RefreshPanelSummary(); RefreshViewSummary(); }    // “完全放开此刻起不起作用”取决于工作目录
            // 这两个框没有绑定（完全放开时显示的是生效值）：在别的画布上改了，这里也要跟着变
            if (e.PropertyName is nameof(Agent.AllowCommands) or nameof(Agent.CodeAccess))
            {
                var was = loading;
                loading = true;             // 代码里改框的状态，不能当成用户点的
                CmdBox.IsChecked = selected.Commands;
                CodeBox.SelectedIndex = (int)selected.Files;
                loading = was;
            }
        }
    }

    /// <summary>某个画布改了主体对服务器的权限（存在普通列表里，没有改动通知）：别的画布也要重画方框、刷新右边。</summary>
    static event Action<OrgView, Agent> ServerGrantsChanged;

    void OnServerGrantsChanged(OrgView from, Agent a)
    {
        if (from == this) return;
        Redraw();
        if (a == selected) RefreshDetail();
    }

    // ───────────────────────── 工具栏 ─────────────────────────

    void New_Click(object sender, RoutedEventArgs e)
    {
        var n = Store.Config.Agents.Count;
        // 先在看得见的区域里找一块空地，不压住别的方框；看得见的地方满了才往外放（放完会滚过去让你看到）
        var view = (OrgScroll.HorizontalOffset, OrgScroll.VerticalOffset, OrgScroll.ViewportWidth, OrgScroll.ViewportHeight);
        var (x, y) = Org.FreeSpot(new Scene(Scope), OrgScroll.HorizontalOffset + Org.Margin, OrgScroll.VerticalOffset + Org.Margin, within: view);
        var name = "新主体 " + (n + 1);
        for (var i = n + 2; Org.ByName(name) != null; i++) name = "新主体 " + i;
        // 在项目的团队图上新建：它属于这个项目，上级是项目的总管，工作目录默认是项目文件夹。权限照旧一个都没开
        var p = Proj;
        var lead = p == null ? null : Projects.Lead(p);
        var agent = new Agent { Name = name, X = x, Y = y, ProjectId = Scope, ParentId = lead?.Id ?? "", WorkDir = Projects.DefaultWorkDir(p, "") };
        agent.WorkDirFromProject = agent.WorkDir.Length > 0;
        Store.Config.Agents.Add(agent);
        if (p != null)
            Tip.Text = $"「{name}」在项目「{p.Name}」里" + (lead != null ? $"，上级是总管「{lead.Name}」" : "") +
                       (agent.WorkDir.Length > 0 ? "，工作目录先填了项目文件夹" : "") + "。它的权限一个都没开，要用什么到右边打开。";
        Select(agent);
        // 在原来看得见的区域里找到的就不滚动（画布变大、多出滚动条时看得见的区域会小一点，但方框还在原地）
        var found = x >= view.Item1 && x + NodeW <= view.Item1 + view.Item3 && y >= view.Item2 && y + NodeH + Dot <= view.Item2 + view.Item4;
        if (!found) ScrollIntoView(agent);
        Store.Save();
        NameBox.Focus();
        NameBox.SelectAll();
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
        var before = Positions();
        Org.AutoArrange(new Scene(Scope), OrgScroll.ViewportWidth, OrgScroll.ViewportHeight);
        Remember(new UndoStep { What = "自动排列", Before = before, After = Positions() });
        Redraw();
        OrgScroll.ScrollToHorizontalOffset(0);
        OrgScroll.ScrollToVerticalOffset(0);
        Tip.Text = "已按上下级排好：上级在上，下级在下，左右顺序按你原来摆的位置；没有上下级的方框排在下面。不满意可以点「撤销」。";
        Store.Save();
    }

    void Deep_Click(object sender, RoutedEventArgs e)
    {
        Store.Config.ViewAllDescendants = DeepBox.IsChecked == true;
        Store.Save();
        RefreshDetail();
    }
}
