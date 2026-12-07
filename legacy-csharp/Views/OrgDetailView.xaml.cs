using System.Collections.Specialized;
using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

/// <summary>
/// AI 明细：同一个栏目的「AI 团队层级」里选中的主体（见 OrgFocus），它的名称、职责、驱动它的 AI、所属项目、上级和各项权限。
/// 上面的下拉框也能直接选这个团队里的主体，所以没有层级方框时也能用。
/// 权限默认都是关的；打开“完全放开”之类的危险项之前都会先弹框把后果说清楚。
/// </summary>
public partial class OrgDetailView : UserControl
{
    record ParentChoice(string Id, string Name) { public override string ToString() => Name; }     // 读屏软件读到的是名字

    readonly OrgFocus focus;
    Agent shown;                // 现在显示的主体（跟着 focus.Selected）
    bool loading;
    string nameBefore = "";     // 显示的主体改名之前的名字：改成重名的话退回去
    Agent nameFor;              // nameBefore 是哪个主体的

    string Scope => focus.Scope;

    public OrgDetailView(Section section)
    {
        focus = OrgFocus.Of(section);
        InitializeComponent();
        Loaded += (_, _) =>
        {
            Attach(true);
            focus.Check();
            shown = focus.Selected;
            Say("");
            RefreshDetail();
        };
        Unloaded += (_, _) =>
        {
            CommitName();
            Attach(false);
        };
    }

    /// <summary>看得见时才盯着主体、项目和选中项的变化；换到别的栏目时松开。</summary>
    void Attach(bool on)
    {
        Store.Config.Agents.CollectionChanged -= Agents_Changed;
        Projects.Changed -= Projects_Changed;
        focus.SelectedChanged -= Focus_Changed;
        focus.ScopeChanged -= RefreshDetail;
        focus.RenameRequested -= Rename_Requested;
        OrgFocus.GrantsChanged -= Grants_Changed;
        OrgFocus.RulesChanged -= RefreshDetail;
        foreach (var a in Store.Config.Agents) a.PropertyChanged -= Agent_Changed;
        if (!on) return;
        Store.Config.Agents.CollectionChanged += Agents_Changed;
        Projects.Changed += Projects_Changed;
        focus.SelectedChanged += Focus_Changed;
        focus.ScopeChanged += RefreshDetail;      // 换了显示的团队：下拉框里换成那个团队的主体
        focus.RenameRequested += Rename_Requested;
        OrgFocus.GrantsChanged += Grants_Changed;
        OrgFocus.RulesChanged += RefreshDetail;
        foreach (var a in Store.Config.Agents) Watch(a);
    }

    void Watch(Agent a)
    {
        a.PropertyChanged -= Agent_Changed;
        a.PropertyChanged += Agent_Changed;
    }

    // 主体多了或少了：下拉框、上级的候选、“额外允许查看”的名单都要跟着变
    void Agents_Changed(object sender, NotifyCollectionChangedEventArgs e)
    {
        if (e.NewItems != null) foreach (Agent a in e.NewItems) Watch(a);
        if (Projects.Applying) return;
        focus.Check();
        RefreshDetail();
    }

    // 项目的结构变了（新建、挪动、删除项目，换总管、总监，成员进出）
    void Projects_Changed()
    {
        focus.Check();
        RefreshDetail();
    }

    void Focus_Changed(Agent old, Agent now)
    {
        CommitName();       // 换选之前先把正在改的名字定下来（重名就退回）
        shown = now;
        Say("");
        RefreshDetail();
    }

    // 刚新建的主体：光标放进名称框，马上就能改名
    void Rename_Requested(Agent a)
    {
        if (a != shown || !IsVisible) return;
        Dispatcher.BeginInvoke(() =>
        {
            if (a != shown) return;
            NameBox.Focus();
            NameBox.SelectAll();
        }, System.Windows.Threading.DispatcherPriority.Input);
    }

    void Grants_Changed(object from, Agent a)
    {
        if (from != this && a == shown) RefreshDetail();
    }

    void Agent_Changed(object sender, PropertyChangedEventArgs e)
    {
        if (Projects.Applying) return;      // 一次改好几处的中途：等改完一起刷新
        if (e.PropertyName is nameof(Agent.ParentId) or nameof(Agent.ProjectId))
        {
            focus.Check();      // 挪到别的项目去了
            RefreshDetail();    // 上级的候选、“会话查看权限”的说明都跟着变
        }
        else if (sender != shown) return;
        else if (e.PropertyName == nameof(Agent.FullLocal)) RefreshDetail();
        else if (e.PropertyName is nameof(Agent.CodeAccess) or nameof(Agent.WorkDir) or nameof(Agent.AllowCommands) or nameof(Agent.AiId))
        {
            RefreshCodeSummary();
            if (e.PropertyName == nameof(Agent.AiId)) { RefreshServerSummary(); RefreshPanelSummary(); RefreshTeamSummary(); RefreshViewSummary(); }
            else if (e.PropertyName == nameof(Agent.WorkDir)) { RefreshServerSummary(); RefreshPanelSummary(); RefreshViewSummary(); }    // “完全放开此刻起不起作用”取决于工作目录
            // 这两个框没有绑定（完全放开时显示的是生效值）：在别处改了，这里也要跟着变
            if (e.PropertyName is nameof(Agent.AllowCommands) or nameof(Agent.CodeAccess))
            {
                var was = loading;
                loading = true;             // 代码里改框的状态，不能当成用户点的
                CmdBox.IsChecked = shown.Commands;
                CodeBox.SelectedIndex = (int)shown.Files;
                loading = was;
            }
        }
    }

    /// <summary>上面的一行说明：刚才的操作结果。空字符串 = 不显示。</summary>
    void Say(string text)
    {
        DetailTip.Text = text ?? "";
        DetailTip.Visibility = string.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
    }

    // ───────────────────────── 选哪个主体 ─────────────────────────

    /// <summary>最上面的下拉框：这个团队（画布上画着的）所有主体。</summary>
    void RefreshPick()
    {
        var was = loading;
        loading = true;
        var list = new Scene(Scope).Boxes;
        AgentPick.ItemsSource = list;
        AgentPick.SelectedItem = shown != null && list.Contains(shown) ? shown : null;
        AgentPick.IsEnabled = list.Count > 0;
        loading = was;
    }

    void Pick_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || AgentPick.SelectedItem is not Agent a || a == shown) return;
        focus.Select(a);
    }

    // ───────────────────────── 名称、工作目录 ─────────────────────────

    void Name_LostFocus(object sender, RoutedEventArgs e) => CommitName();

    /// <summary>
    /// 改名改完了（离开名称框，或者换选别的主体之前）：和别的主体重名（派活、看会话都按名字找人）就退回原来的名字。
    /// </summary>
    void CommitName()
    {
        if (shown == null || shown.Name == nameBefore) return;
        if (Projects.NameProblem(shown, shown.Name) is { } why)
        {
            shown.Name = nameBefore;
            Say("名称没有改：" + why + "。");
            return;
        }
        nameBefore = shown.Name;
        Store.Save();
    }

    // 用户自己改了工作目录：不再算“按项目文件夹自动填的”（外部智能体从此按它干活）
    string dirBefore = "";
    void Dir_GotFocus(object sender, RoutedEventArgs e) => dirBefore = shown?.WorkDir ?? "";
    void Dir_LostFocus(object sender, RoutedEventArgs e)
    {
        if (shown != null && shown.WorkDir != dirBefore && shown.WorkDirFromProject)
        {
            shown.WorkDirFromProject = false;
            Store.Save();
            RefreshCodeSummary();
        }
    }

    // ───────────────────────── 所属项目 ─────────────────────────

    /// <summary>显示的主体挪到别的项目（连同它下面的人）。先把框退回原来的样子，等这次选择处理完再问；点了“确定”才挪。</summary>
    void Project_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || shown == null || ProjectBox.SelectedItem is not ParentChoice c || c.Id == shown.ProjectId) return;
        var a = shown;
        Dispatcher.BeginInvoke(() =>
        {
            RefreshDetail();
            if (!Store.Config.Agents.Contains(a)) return;
            if (MessageBox.Show(Window.GetWindow(this), OrgFocus.MoveQuestion(a, c.Id, true), "挪到别的项目",
                    MessageBoxButton.OKCancel, MessageBoxImage.Question, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
            try { Say(Projects.MoveAgent(a, c.Id)); }
            catch (InvalidOperationException ex) { Say("没有改：" + ex.Message); }
            RefreshDetail();
        });
    }

    // ───────────────────────── 删除 ─────────────────────────

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        if (shown == null) return;
        CommitName();
        if (focus.Delete(this, shown, withSubs: false) is { } said) Say(said);
    }
}
