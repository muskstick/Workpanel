using System.Collections.Specialized;
using System.ComponentModel;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>
/// AI 项目表：最上层的团队加上所有项目（小项目缩进在大项目下面），每行写着总管和人数。
/// 点一行，同一个栏目里的「AI 团队层级」「AI 明细」就换成那个团队（就地换，不跳栏目）；下面是它的设置：
/// 最上层选总监；项目改名字、文件夹、放在哪里、总管，或者删除。项目只在这里管，左边栏不会因为项目多出栏目。
/// 最下面是所有团队共用的规则（上级能看几层下级、上级验收、最多打回几次）。
/// 项目结构的每个改动都先弹框说清楚后果，点了“确定”才改；放进项目、当总管都不会多给任何权限。
/// </summary>
public partial class OrgProjectsView : UserControl
{
    record Choice(string Id, string Name) { public override string ToString() => Name; }     // 读屏软件读到的是名字

    readonly OrgFocus focus;
    bool loading;

    /// <summary>表里选中的那一行就是正在显示的团队："" = 最上层的团队，否则是项目的编号。</summary>
    string pick => focus.Scope;

    /// <summary>选中的那一行是哪个项目（null = 最上层的团队）。</summary>
    Project Picked => Projects.Find(pick);

    public OrgProjectsView(Section section)
    {
        focus = OrgFocus.Of(section);
        InitializeComponent();
        Loaded += (_, _) =>
        {
            Attach(true);
            Refresh();
        };
        Unloaded += (_, _) => Attach(false);
    }

    void Attach(bool on)
    {
        Store.Config.Agents.CollectionChanged -= Agents_Changed;
        Projects.Changed -= Refresh;
        focus.ScopeChanged -= Refresh;
        foreach (var a in Store.Config.Agents) a.PropertyChanged -= Agent_Changed;
        if (!on) return;
        Store.Config.Agents.CollectionChanged += Agents_Changed;
        Projects.Changed += Refresh;
        focus.ScopeChanged += Refresh;
        foreach (var a in Store.Config.Agents) Watch(a);
    }

    void Watch(Agent a)
    {
        a.PropertyChanged -= Agent_Changed;
        a.PropertyChanged += Agent_Changed;
    }

    void Agents_Changed(object sender, NotifyCollectionChangedEventArgs e)
    {
        if (e.NewItems != null) foreach (Agent a in e.NewItems) Watch(a);
        if (!Projects.Applying) Refresh();
    }

    // 表里写着总管的名字和人数；总监、总管的候选也跟着上下级和所在的项目变
    void Agent_Changed(object sender, PropertyChangedEventArgs e)
    {
        if (Projects.Applying) return;
        if (e.PropertyName is nameof(Agent.Name) or nameof(Agent.ProjectId) or nameof(Agent.ParentId)) Refresh();
    }

    void Say(string text)
    {
        ProjectsTip.Text = text ?? "";
        ProjectsTip.Visibility = string.IsNullOrEmpty(text) ? Visibility.Collapsed : Visibility.Visible;
    }

    // ───────────────────────── 项目表 ─────────────────────────

    void Refresh()
    {
        if (!IsLoaded) return;
        // 改名框正在输入：只刷新别的部分，免得把正在打的字冲掉
        var was = loading;
        loading = true;
        ProjectTable.Items.Clear();
        ProjectTable.Items.Add(Row("", "👥 最上层的团队", RowNote(null), 0));
        foreach (var p in Projects.TreeOrder())
            ProjectTable.Items.Add(Row(p.Id, "📂 " + p.Name, RowNote(p), Projects.Depth(p) + 1));
        ProjectTable.SelectedItem = ProjectTable.Items.Cast<ListBoxItem>().FirstOrDefault(i => (string)i.Tag == pick);
        loading = was;
        RefreshSettings();
    }

    /// <summary>表里的一行：名字（缩进表示小项目），下面一行灰字写总管和人数。正在显示的那个团队加粗。</summary>
    ListBoxItem Row(string id, string name, string note, int depth)
    {
        var here = id == pick;
        var panel = new StackPanel { Margin = new Thickness(depth > 1 ? (depth - 1) * 14 : 0, 3, 4, 3) };
        panel.Children.Add(new TextBlock
        {
            Text = name, TextTrimming = TextTrimming.CharacterEllipsis,
            FontWeight = here ? FontWeights.SemiBold : FontWeights.Normal
        });
        panel.Children.Add(new TextBlock
        {
            Text = note, FontSize = 11, TextTrimming = TextTrimming.CharacterEllipsis, Foreground = (Brush)FindResource("SubBrush")
        });
        var item = new ListBoxItem { Content = panel, Tag = id, ToolTip = name + "\n" + note + "\n点一下，旁边的层级和明细就换成这个团队" };
        AutomationProperties.SetAutomationId(item, "ProjRow_" + (id.Length == 0 ? "top" : id));
        AutomationProperties.SetName(item, name);
        return item;
    }

    static string RowNote(Project p)
    {
        if (p == null)
        {
            var count = Store.Config.Agents.Count(a => a.ProjectId.Length == 0);
            return (Projects.Director is { } d ? $"总监：{d.Name}" : "没有总监") + $" · {count} 个主体";
        }
        return $"总管：{Projects.Lead(p)?.Name ?? "还没有"} · {Store.Config.Agents.Count(m => m.ProjectId == p.Id)} 个主体" +
               (Projects.Children(p).Count is > 0 and var n ? $" · {n} 个小项目" : "");
    }

    /// <summary>点了一行：这个栏目里的几个团队方框一起换成那个团队（等这次选择处理完再换，换的时候会重做这张表）。</summary>
    void Table_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || ProjectTable.SelectedItem is not ListBoxItem item) return;
        var id = (string)item.Tag;
        Say("");
        Dispatcher.BeginInvoke(() => focus.ShowTeam(id));
    }

    // ───────────────────────── 选中那一行的设置 ─────────────────────────

    void RefreshSettings()
    {
        var was = loading;
        loading = true;
        var p = Picked;
        var top = p == null;
        NewSubProjectBtn.IsEnabled = p != null;
        NewSubProjectBtn.ToolTip = p is { } here
            ? $"在项目「{here.Name}」里面建一个小项目：它有自己的团队，总管" +
              (Projects.Lead(here) is { } boss ? $"向「{here.Name}」的总管「{boss.Name}」汇报" : "直接对你负责（这个项目还没有总管）") + "。建的时候可以改放在哪里。"
            : "先在上面的表里选一个项目，再在它里面建小项目";
        ScopeTitle.Text = top ? "最上层的团队" : $"项目「{Projects.PathName(p)}」";
        TopPanel.Visibility = top ? Visibility.Visible : Visibility.Collapsed;
        ProjectPanel.Visibility = top ? Visibility.Collapsed : Visibility.Visible;

        if (top)
        {
            var choices = new List<Choice> { new("", "（不要总监）") };
            choices.AddRange(Store.Config.Agents.Where(x => x.ProjectId.Length == 0 && Projects.LedBy(x) == null)
                .Select(x => new Choice(x.Id, x.Name)));
            DirectorBox.ItemsSource = choices;
            DirectorBox.SelectedItem = choices.FirstOrDefault(c => c.Id == Store.Config.DirectorId) ?? choices[0];
            var tops = Projects.Children(null);
            DirectorNote.Text = Projects.Director is { } d
                ? $"「{d.Name}」是总监：最上层的 {tops.Count} 个项目的总管都向它汇报，它可以把任务派给这些总管。"
                : "还没有总监：最上层项目的总管直接对你负责。选一位以后，它就能把任务派给各个项目的总管。" +
                  (Projects.All.Count == 0 ? "\n\n还没有项目。点上面的「＋ 新建项目…」，或者在「AI 团队层级」里右键一个主体选「归纳 → 以它为总管新建项目」。" : "");
        }
        else
        {
            if (!ProjNameBox.IsKeyboardFocusWithin) ProjNameBox.Text = p.Name;
            if (!ProjFolderBox.IsKeyboardFocusWithin) ProjFolderBox.Text = p.Folder;
            var below = Projects.Descendants(p);
            var places = new List<Choice> { new("", "最上层（由总监管）") };
            places.AddRange(Projects.TreeOrder().Where(x => x != p && !below.Contains(x))
                .Select(x => new Choice(x.Id, "放进「" + Projects.PathName(x) + "」")));
            ParentProjectBox.ItemsSource = places;
            ParentProjectBox.SelectedItem = places.FirstOrDefault(c => c.Id == p.ParentProjectId) ?? places[0];

            var members = Store.Config.Agents.Where(x => x.ProjectId == p.Id).ToList();
            var leads = members.Select(x => new Choice(x.Id, x.Name)).ToList();
            if (p.LeadId.Length == 0) leads.Insert(0, new Choice("", "（还没有总管）"));
            LeadBox.ItemsSource = leads;
            LeadBox.SelectedItem = leads.FirstOrDefault(c => c.Id == p.LeadId) ?? leads.FirstOrDefault();

            var outer = Projects.OuterBoss(p);
            var depth = Projects.Depth(p) + (Projects.Director != null ? 1 : 0);
            ProjectSummary.Text =
                (Projects.Lead(p) is { } lead ? $"总管「{lead.Name}」向{(outer == null ? "你" : $"「{outer.Name}」")}汇报。" : "") +
                $"项目里有 {members.Count} 个主体，{Projects.Children(p).Count} 个小项目。" +
                "放进项目、当总管都不会多给任何权限。" +
                (depth + 2 > AgentTools.MaxDepth
                    ? $"⚠ 项目套得比较深：任务从最上面往下派，最多转 {AgentTools.MaxDepth} 层，这一层的成员可能接不到最上面派下来的活。"
                    : "");
        }

        var problems = Projects.Problems();
        ProblemText.Text = problems.Count == 0 ? "" : "要你看一下：\n· " + string.Join("\n· ", problems);
        ProblemText.Visibility = problems.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        LoadRules();
        loading = was;
    }

    /// <summary>项目的结构要变：先把框退回原来的样子，等这次选择处理完再问用户；用户点了“确定”才真的改。</summary>
    void AskThen(string title, string question, Func<string> apply)
    {
        Dispatcher.BeginInvoke(() =>
        {
            Refresh();
            if (MessageBox.Show(Window.GetWindow(this), question, title, MessageBoxButton.OKCancel, MessageBoxImage.Question,
                    MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
            try { Say(apply()); }
            catch (InvalidOperationException ex) { Say("没有改：" + ex.Message); }
            Refresh();
        });
    }

    void Director_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || DirectorBox.SelectedItem is not Choice c || c.Id == Store.Config.DirectorId) return;
        var d = Org.Find(c.Id);
        AskThen("选总监", OrgFocus.DirectorQuestion(d), () => Projects.SetDirector(d));
    }

    void NewProject_Click(object sender, RoutedEventArgs e) => NewProject("");

    void NewSubProject_Click(object sender, RoutedEventArgs e)
    {
        if (Picked is { } p) NewProject(p.Id);
    }

    void NewProject(string parentId)
    {
        var dialog = new ProjectDialog(parentId) { Owner = Window.GetWindow(this) };
        if (dialog.ShowDialog() == true && dialog.Result != null) focus.ShowTeam(dialog.Result.Id);      // 建好就看它的团队
    }

    void DeleteProject_Click(object sender, RoutedEventArgs e)
    {
        if (Picked is not { } p) return;
        if (MessageBox.Show(Window.GetWindow(this), Projects.DeleteQuestion(p), "删除项目",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
        try { Say(Projects.Delete(p)); }
        catch (InvalidOperationException ex) { Say("没有删：" + ex.Message); }
    }

    void ParentProject_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Picked is not { } p || ParentProjectBox.SelectedItem is not Choice c || c.Id == p.ParentProjectId) return;
        AskThen("挪动项目", OrgFocus.MoveProjectQuestion(p, c.Id), () => Projects.MoveProject(p, c.Id));
    }

    void Lead_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Picked is not { } p || LeadBox.SelectedItem is not Choice c || c.Id == p.LeadId || Org.Find(c.Id) is not { } next) return;
        AskThen("换总管", OrgFocus.LeadQuestion(p, next), () => Projects.SetLead(p, next));
    }

    void ProjName_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) CommitProjectName();
    }

    void ProjName_LostFocus(object sender, RoutedEventArgs e) => CommitProjectName();

    /// <summary>项目改名。空的、太长的退回原来的名字。</summary>
    void CommitProjectName()
    {
        if (loading || Picked is not { } p) return;
        var name = ProjNameBox.Text.Trim();
        if (name == p.Name) return;
        if (name.Length == 0 || name.Length > 40)
        {
            ProjNameBox.Text = p.Name;
            Say(name.Length == 0 ? "项目名称不能为空。" : "项目名称太长了，请控制在 40 个字以内。");
            return;
        }
        var old = p.Name;
        Projects.Rename(p, name);       // 会刷新这张表和“当前团队”
        Say($"项目「{old}」改名为「{name}」。");
    }

    void ProjFolder_LostFocus(object sender, RoutedEventArgs e)
    {
        if (loading || Picked is not { } p) return;
        Projects.SetFolder(p, ProjFolderBox.Text);
    }

    void ProjFolderPick_Click(object sender, RoutedEventArgs e)
    {
        if (Picked is not { } p) return;
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = $"选择项目「{p.Name}」的文件夹" };
        if (dialog.ShowDialog(Window.GetWindow(this)) != true) return;
        ProjFolderBox.Text = dialog.FolderName;
        Projects.SetFolder(p, dialog.FolderName);
    }

    // ───────────────────────── 团队规则（所有团队共用） ─────────────────────────

    static readonly int[] Limits = { 0, 1, 2, 3, 5, 10, 20, 50 };

    void LoadRules()
    {
        var was = loading;
        loading = true;
        DeepBox.IsChecked = Store.Config.ViewAllDescendants;
        ReviewBox.IsChecked = Store.Config.RequireReview;
        if (SendBackBox.Items.Count == 0)
        {
            foreach (var n in Limits) SendBackBox.Items.Add(n == 0 ? "0 次（汇报不合格就停下来问我）" : $"{n} 次");
            SendBackBox.Items.Add("不限（只有我按「停止」才停，可能花很多钱）");
        }
        var index = Array.IndexOf(Limits, Store.Config.SendBackLimit);
        SendBackBox.SelectedIndex = Store.Config.SendBackUnlimited ? Limits.Length : index >= 0 ? index : Array.IndexOf(Limits, 10);
        SendBackBox.IsEnabled = Store.Config.RequireReview;
        ReviewNote.Text = Store.Config.RequireReview
            ? "派过活的上级，要把每个下级的汇报验收通过或打回重做，都验收了才算做完；它不验收就想结束时，工作台会提醒它。" +
              (Store.Config.SendBackUnlimited ? "打回不限次数：只有你按「停止」才会停。" : $"同一件事打回 {Store.Config.SendBackLimit} 次还不合格，就停下来问你。")
            : "关着：下级做完就把结果交给上级，上级自己决定接着做什么（和以前一样）。";
        loading = was;
    }

    void Deep_Click(object sender, RoutedEventArgs e)
    {
        Store.Config.ViewAllDescendants = DeepBox.IsChecked == true;
        Store.Audit(null, Store.Config.ViewAllDescendants ? "用户让上级可以看所有层级的下级的会话" : "用户让上级只能看直接下级的会话", "已生效");
        Store.Save();
        OrgFocus.RaiseRulesChanged();       // 「AI 明细」里“会话查看权限”的说明跟着变
    }

    void Review_Changed(object sender, RoutedEventArgs e)
    {
        if (loading) return;
        Store.Config.RequireReview = ReviewBox.IsChecked == true;
        Store.Audit(null, $"用户{(Store.Config.RequireReview ? "打开" : "关掉")}了上级验收", "已生效");
        Store.Save();
        LoadRules();
    }

    void SendBack_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || SendBackBox.SelectedIndex < 0) return;
        var i = SendBackBox.SelectedIndex;
        Store.Config.SendBackUnlimited = i >= Limits.Length;
        if (i < Limits.Length) Store.Config.SendBackLimit = Limits[i];
        Store.Audit(null, "用户把同一件事最多打回的次数设为" + (Store.Config.SendBackUnlimited ? "不限" : $" {Store.Config.SendBackLimit} 次"), "已生效");
        Store.Save();
        LoadRules();
    }
}
