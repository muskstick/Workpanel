using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Ellipse = System.Windows.Shapes.Ellipse;
using ShapePath = System.Windows.Shapes.Path;     // 项目全局引用了 System.IO，直接写 Path 会有歧义

namespace Workpanel.Views;

public partial class OrgView
{
    // ───────────────────────── 团队设置（没有选中方框时，右边显示的） ─────────────────────────

    /// <summary>画布上面的“当前团队”：最上层的团队，加上每个项目（小项目缩进）。选一个就转到那个团队的栏目。</summary>
    void RefreshTeams()
    {
        var was = loading;
        loading = true;     // 代码里换选中项，不能当成用户选的
        var list = new List<TeamChoice>();
        if (Scope.Length == 0 || TopTeam() != null) list.Add(new("", "👥 最上层的团队"));
        foreach (var p in Projects.TreeOrder())
            list.Add(new(p.Id, new string('　', Projects.Depth(p) * 2) + "📂 " + p.Name));
        if (Gone) list.Insert(0, new(Scope, "（这个项目已经删掉了）"));
        TeamBox.ItemsSource = list;
        TeamBox.SelectedItem = list.FirstOrDefault(c => c.Id == Scope);
        loading = was;

        // 在项目的团队里，新建的项目默认放进这个项目（新建时“放在哪里”还能改）
        AddProjectBtn.Content = Proj != null ? "＋ 新建小项目…" : "＋ 新建项目…";
        AddProjectBtn.ToolTip = Proj is { } here
            ? $"在项目「{here.Name}」里面建一个小项目：它有自己的团队，总管" +
              (Projects.Lead(here) is { } boss ? $"向「{here.Name}」的总管「{boss.Name}」汇报" : "直接对你负责（这个项目还没有总管）") +
              "。建的时候可以改放在哪里。"
            : "新建一个项目：它有自己的团队和总管，在左边栏有自己的栏目。";
    }

    /// <summary>显示最上层团队的栏目：优先回到刚才看过的那个，没有了就用左边栏第一个放着团队图的普通栏目。</summary>
    Section TopTeam() =>
        Scope.Length == 0 ? section
        : lastTop is { } t && Store.Config.Sections.Contains(t) && t.ProjectId.Length == 0 && t.Widgets?.Any(w => w?.Type == WidgetType.Org) == true ? t
        : Projects.TopTeamSection();

    void Team_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || TeamBox.SelectedItem is not TeamChoice c || c.Id == Scope) return;
        // 等这次选择处理完再换栏目（换栏目会把这张图换下去）；这张图自己的选中项退回它显示的团队。
        // 转去哪个栏目到这时候再找：列表做好以后，栏目可能被删了、团队图可能挪走了
        Dispatcher.BeginInvoke(() =>
        {
            var target = c.Id.Length == 0 ? TopTeam() : Projects.SectionOf(Projects.Find(c.Id));
            RefreshTeams();
            if (target != null && Store.Config.Sections.Contains(target)) AppEvents.RaiseShowSection(target);
            else Tip.Text = "没有转过去：那个团队的栏目已经不在了。";
        });
    }

    /// <summary>关着的下拉框按方向键会直接换选中项，等于马上换栏目：改成先把列表打开，用方向键挑好、按回车才转过去。</summary>
    void Team_Keys(object sender, KeyEventArgs e)
    {
        if (!TeamBox.IsDropDownOpen && Keyboard.Modifiers == ModifierKeys.None
            && e.Key is Key.Up or Key.Down or Key.Home or Key.End or Key.PageUp or Key.PageDown)
        {
            TeamBox.IsDropDownOpen = true;
            e.Handled = true;
        }
    }

    void AddProject_Click(object sender, RoutedEventArgs e) => NewProject(Proj?.Id ?? "");

    void Scope_Click(object sender, RoutedEventArgs e)
    {
        if (selected != null) Select(null);
        else RefreshDetail();
    }

    void RefreshScope()
    {
        loading = true;
        var p = Proj;
        var top = Scope.Length == 0;
        ScopeTitle.Text = top ? "最上层的团队" : p == null ? "这个项目已经删掉了" : $"项目「{Projects.PathName(p)}」";
        TopPanel.Visibility = top ? Visibility.Visible : Visibility.Collapsed;
        ProjectPanel.Visibility = !top && p != null ? Visibility.Visible : Visibility.Collapsed;

        if (top)
        {
            var choices = new List<ParentChoice> { new("", "（不要总监）") };
            choices.AddRange(Store.Config.Agents.Where(x => x.ProjectId.Length == 0 && Projects.LedBy(x) == null)
                .Select(x => new ParentChoice(x.Id, x.Name)));
            DirectorBox.ItemsSource = choices;
            DirectorBox.SelectedItem = choices.FirstOrDefault(c => c.Id == Store.Config.DirectorId) ?? choices[0];
            var tops = Projects.Children(null);
            DirectorNote.Text = Projects.Director is { } d
                ? $"「{d.Name}」是总监：最上层的 {tops.Count} 个项目的总管都向它汇报，它可以把任务派给这些总管。"
                : "还没有总监：最上层项目的总管直接对你负责。选一位以后，它就能把任务派给各个项目的总管。";
            ProjectList.Text = Projects.All.Count == 0
                ? "还没有项目。点上面的按钮，或者在左边栏点「＋ 添加栏目」选「项目团队」。"
                : "项目：\n" + string.Join("\n", Projects.TreeOrder().Select(x =>
                    new string(' ', Projects.Depth(x) * 3) + $"📂 {x.Name}（总管：{Projects.Lead(x)?.Name ?? "还没有"}，" +
                    $"成员 {Store.Config.Agents.Count(m => m.ProjectId == x.Id)} 个）"));
        }
        else if (p != null)
        {
            ProjFolderBox.Text = p.Folder;
            var below = Projects.Descendants(p);
            var places = new List<ParentChoice> { new("", "最上层（由总监管）") };
            places.AddRange(Projects.TreeOrder().Where(x => x != p && !below.Contains(x))
                .Select(x => new ParentChoice(x.Id, "放进「" + Projects.PathName(x) + "」")));
            ParentProjectBox.ItemsSource = places;
            ParentProjectBox.SelectedItem = places.FirstOrDefault(c => c.Id == p.ParentProjectId) ?? places[0];

            var members = Store.Config.Agents.Where(x => x.ProjectId == p.Id).ToList();
            var leads = members.Select(x => new ParentChoice(x.Id, x.Name)).ToList();
            if (p.LeadId.Length == 0) leads.Insert(0, new ParentChoice("", "（还没有总管）"));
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
        loading = false;
    }

    /// <summary>项目的结构要变：先把框退回原来的样子，等这次选择处理完再问用户；用户点了“确定”才真的改。</summary>
    void AskThen(string title, string question, Func<string> apply)
    {
        Dispatcher.BeginInvoke(() =>
        {
            RefreshDetail();
            if (MessageBox.Show(Window.GetWindow(this), question, title, MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
            try { Tip.Text = apply(); }
            catch (InvalidOperationException ex) { Tip.Text = "没有改：" + ex.Message; }
            RefreshDetail();
        });
    }

    void Director_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || DirectorBox.SelectedItem is not ParentChoice c || c.Id == Store.Config.DirectorId) return;
        var d = Org.Find(c.Id);
        var tops = Projects.Children(null).Select(Projects.Lead).Where(l => l != null).ToList();
        AskThen("选总监", d == null
                ? "确定不要总监吗？最上层项目的总管会改成直接对你负责。"
                : $"确定让「{d.Name}」当总监吗？\n\n" +
                  (tops.Count > 0 ? $"最上层项目的总管（{string.Join("、", tops.Select(l => l.Name))}）都会向它汇报：它可以把任务派给这些总管，" +
                                    (Store.Config.ViewAllDescendants ? "也能看各个项目里每个主体的会话。" : "也能看这些总管的会话。") + "\n\n"
                                  : "以后建的最上层项目，总管都向它汇报。\n\n") +
                  "它自己的权限不变。",
            () => Projects.SetDirector(d));
    }

    void NewProject_Click(object sender, RoutedEventArgs e) => NewProject("");

    void NewSubProject_Click(object sender, RoutedEventArgs e)
    {
        if (Proj is { } p) NewProject(p.Id);
    }

    void NewProject(string parentId)
    {
        var dialog = new ProjectDialog(parentId) { Owner = Window.GetWindow(this) };
        if (dialog.ShowDialog() == true) AppEvents.RaiseShowSection(dialog.Result);
    }

    void DeleteProject_Click(object sender, RoutedEventArgs e)
    {
        if (Proj is not { } p) return;
        if (MessageBox.Show(Window.GetWindow(this), Projects.DeleteQuestion(p), "删除项目",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;
        try { Projects.Delete(p); }
        catch (InvalidOperationException ex) { Tip.Text = "没有删：" + ex.Message; }
    }

    void ParentProject_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Proj is not { } p || ParentProjectBox.SelectedItem is not ParentChoice c || c.Id == p.ParentProjectId) return;
        var target = Projects.Find(c.Id);
        var newBoss = target == null ? Projects.Director : Projects.Lead(target);
        var lead = Projects.Lead(p);
        AskThen("挪动项目",
            $"确定把项目「{p.Name}」（连同它的团队和小项目）挪到{(target == null ? "最上层" : $"「{target.Name}」里面")}吗？\n\n" +
            (lead == null ? "" : newBoss != null
                ? $"挪过去以后，总管「{lead.Name}」向「{newBoss.Name}」汇报：「{newBoss.Name}」可以把任务派给它、看它（和它下面的人）的会话。"
                : $"挪过去以后，总管「{lead.Name}」直接对你负责。") +
            "\n\n权限都不变。",
            () => Projects.MoveProject(p, c.Id));
    }

    void Lead_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Proj is not { } p || LeadBox.SelectedItem is not ParentChoice c || c.Id == p.LeadId || Org.Find(c.Id) is not { } next) return;
        var old = Projects.Lead(p);
        AskThen("换总管",
            $"确定让「{next.Name}」当项目「{p.Name}」的总管吗？\n\n" +
            (old != null ? $"「{old.Name}」留在项目里，改归「{next.Name}」管；" : "") +
            $"「{next.Name}」向{(Projects.OuterBoss(p) is { } o ? $"「{o.Name}」" : "你")}汇报，小项目的总管改向它汇报。权限都不变。",
            () => Projects.SetLead(p, next));
    }

    void ProjFolder_LostFocus(object sender, RoutedEventArgs e)
    {
        if (loading || Proj is not { } p) return;
        Projects.SetFolder(p, ProjFolderBox.Text);
        RefreshBanner();
    }

    void ProjFolderPick_Click(object sender, RoutedEventArgs e)
    {
        if (Proj is not { } p) return;
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = $"选择项目「{p.Name}」的文件夹" };
        if (dialog.ShowDialog(Window.GetWindow(this)) != true) return;
        ProjFolderBox.Text = dialog.FolderName;
        Projects.SetFolder(p, dialog.FolderName);
        RefreshBanner();
    }

    /// <summary>选中的主体挪到别的项目（连同它下面的人）。</summary>
    void Project_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || selected == null || ProjectBox.SelectedItem is not ParentChoice c || c.Id == selected.ProjectId) return;
        var a = selected;
        var target = Projects.Find(c.Id);
        var boss = target == null ? null : Projects.Lead(target);
        var count = Org.Descendants(a).Count;
        AskThen("挪到别的项目",
            $"确定把「{a.Name}」{(count > 0 ? $"和它下面的 {count} 个主体" : "")}挪到{(target == null ? "最上层" : $"项目「{target.Name}」")}吗？\n\n" +
            (boss != null ? $"挪过去以后它的上级是总管「{boss.Name}」：总管可以把任务派给它、看它的会话。" : "挪过去以后它没有上级，直接对你负责。") +
            "\n\n它的权限、工作目录和会话都不变。",
            () => Projects.MoveAgent(a, c.Id));
    }

    void Name_LostFocus(object sender, RoutedEventArgs e) => CommitName();

    /// <summary>
    /// 改名改完了（离开名称框，或者换选别的方框、点空白处之前）：和别的主体重名（派活、看会话都按名字找人）就退回原来的名字。
    /// </summary>
    void CommitName()
    {
        if (selected == null || selected.Name == nameBefore) return;
        if (Projects.NameProblem(selected, selected.Name) is { } why)
        {
            selected.Name = nameBefore;
            Tip.Text = "名称没有改：" + why + "。";
            return;
        }
        nameBefore = selected.Name;
    }

    // 用户自己改了工作目录：不再算“按项目文件夹自动填的”（外部智能体从此按它干活）
    string dirBefore = "";
    void Dir_GotFocus(object sender, RoutedEventArgs e) => dirBefore = selected?.WorkDir ?? "";
    void Dir_LostFocus(object sender, RoutedEventArgs e)
    {
        if (selected != null && selected.WorkDir != dirBefore && selected.WorkDirFromProject)
        {
            selected.WorkDirFromProject = false;
            Store.Save();
            RefreshCodeSummary();
        }
    }

    // ───────────────────────── 上级验收（所有团队共用） ─────────────────────────

    static readonly int[] Limits = { 0, 1, 2, 3, 5, 10, 20, 50 };

    void LoadRules()
    {
        var was = loading;
        loading = true;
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

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        var a = selected;
        if (a == null) return;
        if (a.IsBusy) { Tip.Text = $"「{a.Name}」正在处理任务，等它做完再删除。"; return; }
        if (Projects.LedBy(a) is { } led)
        {
            Tip.Text = $"「{a.Name}」是项目「{led.Name}」的总管，不能直接删除：先在这个项目的「团队设置」里换一位总管，或者删除整个项目。";
            return;
        }

        var kids = Org.Children(a);
        var message = $"确定删除主体「{a.Name}」吗？它的会话会一起删除，无法恢复。";
        if (kids.Count > 0)
            message += $"\n\n它的下级（{string.Join("、", kids.Select(k => k.Name))}）会改由它的上级接管。";
        if (MessageBox.Show(Window.GetWindow(this), message, "删除主体",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;

        var wasDirector = Projects.IsDirector(a);
        Org.Remove(a);
        if (wasDirector) Store.Config.DirectorId = "";      // 最上层项目的总管跟着改由总监原来的上级（通常是你）管
        Forget();                       // 删掉之后，之前那一步就不撤了（每个画布都会在主体被删时清掉，这里只是写明）
        Select(null);
        Redraw();
        Store.Save();
    }
}
