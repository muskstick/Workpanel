using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using Workpanel.Views;

namespace Workpanel;

public partial class MainWindow : Window
{
    // 每个栏目的面板只创建一次，切换栏目时正在运行的任务不会丢。
    readonly Dictionary<string, BoardView> boards = new();
    Section current;

    public MainWindow()
    {
        InitializeComponent();
        RestoreWindow();
        Nav.ItemsSource = Store.Config.Sections;
        // 栏目列表自己不滚动，滚轮交给外层（栏目很多时整列一起滚）。
        NavScroll.PreviewMouseWheel += (_, e) =>
        {
            NavScroll.ScrollToVerticalOffset(NavScroll.VerticalOffset - e.Delta);
            e.Handled = true;
        };
        Closing += (_, _) => { RememberWindow(); AgentRunner.AbandonAll(); Store.Save(); };
        AppEvents.ChatWith += ChatWith;
        AppEvents.ManageServers += ShowServerSettings;
        AppEvents.ShowSection += s => { if (Store.Config.Sections.Contains(s)) Nav.SelectedItem = s; };
        Store.Config.Sections.CollectionChanged += Sections_Changed;
        Scheduler.Start();          // 定时任务：到点交给对应的主体

        if (Store.Ais.Count == 0) ShowSettings();          // 第一次打开，先引导去绑定 AI
        else if (Store.Config.Sections.Count > 0) Nav.SelectedIndex = 0;
        else ShowSettings();
    }

    // ───────────────────────── 窗口大小与位置 ─────────────────────────

    void RestoreWindow()
    {
        var w = Store.Config.Window;
        if (w.Sidebar >= SideColumn.MinWidth && w.Sidebar <= SideColumn.MaxWidth)
            SideColumn.Width = new GridLength(w.Sidebar);
        if (w.Width < MinWidth || w.Height < MinHeight) return;

        // 上次的位置如果已经不在任何屏幕范围内（比如拔掉了外接显示器），就用默认的居中位置。
        var screen = new Rect(SystemParameters.VirtualScreenLeft, SystemParameters.VirtualScreenTop,
            SystemParameters.VirtualScreenWidth, SystemParameters.VirtualScreenHeight);
        Width = Math.Min(w.Width, screen.Width);
        Height = Math.Min(w.Height, screen.Height);
        if (screen.Contains(new Rect(w.Left, w.Top, Math.Min(Width, 200), 60)))
        {
            WindowStartupLocation = WindowStartupLocation.Manual;
            Left = w.Left;
            Top = w.Top;
        }
        if (w.Maximized) WindowState = System.Windows.WindowState.Maximized;
    }

    void RememberWindow()
    {
        var w = Store.Config.Window;
        var bounds = RestoreBounds;
        if (!bounds.IsEmpty && bounds.Width > 0)
        {
            w.Width = bounds.Width; w.Height = bounds.Height; w.Left = bounds.Left; w.Top = bounds.Top;
        }
        w.Maximized = WindowState == System.Windows.WindowState.Maximized;
        w.Sidebar = SideColumn.ActualWidth;
    }

    // ───────────────────────── 栏目切换 ─────────────────────────

    void Nav_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (Nav.SelectedItem is Section s) ShowSection(s);
    }

    BoardView BoardOf(Section s)
    {
        if (!boards.TryGetValue(s.Id, out var board)) boards[s.Id] = board = new BoardView(s);
        return board;
    }

    void ShowSection(Section s)
    {
        if (current != null && current != s) SetEditing(false);
        current = s;
        TitleBox.DataContext = s;
        IconBox.DataContext = s;
        TitleBox.Visibility = IconBox.Visibility = BoardTools.Visibility = Visibility.Visible;
        TitleText.Visibility = Visibility.Collapsed;
        SettingsBtn.Background = Brushes.Transparent;

        DeleteBtn.Content = s.IsProject ? "删除项目…" : "删除栏目";
        var board = BoardOf(s);
        SetEditing(board.Editing);
        Host.Content = board;
        Store.Save();
    }

    void ShowSettings()
    {
        SetEditing(false);
        current = null;
        Nav.SelectedItem = null;
        TitleBox.Visibility = IconBox.Visibility = BoardTools.Visibility = EditHint.Visibility = Visibility.Collapsed;
        TitleText.Visibility = Visibility.Visible;
        SettingsBtn.Background = new SolidColorBrush(Color.FromRgb(0x31, 0x40, 0x6A));
        Host.Content = new SettingsPage();
    }

    /// <summary>从「服务器」栏目里点“管理服务器”过来：打开设置，直接到“服务器”那一页。</summary>
    void ShowServerSettings()
    {
        ShowSettings();
        (Host.Content as SettingsPage)?.ShowServers();
    }

    void Settings_Click(object sender, RoutedEventArgs e) => ShowSettings();

    // ───────────────────────── 布局编辑 ─────────────────────────

    void SetEditing(bool on)
    {
        if (current == null) return;
        var board = BoardOf(current);
        if (board.Editing != on) board.Editing = on;
        if (EditBtn.IsChecked != on) EditBtn.IsChecked = on;
        EditBtn.Content = on ? "完成编辑" : "编辑布局";
        EditHint.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (!on) Store.Save();
    }

    void Edit_Changed(object sender, RoutedEventArgs e) => SetEditing(EditBtn.IsChecked == true);

    void AddBox_Click(object sender, RoutedEventArgs e)
    {
        if (current == null) return;
        var section = current;
        var menu = new ContextMenu
        {
            PlacementTarget = AddBoxBtn,
            Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom
        };
        foreach (var type in WidgetKinds.All)
        {
            var item = new MenuItem { Header = $"{WidgetKinds.Label(type)}　—　{WidgetKinds.Describe(type)}" };
            item.Click += (_, _) =>
            {
                BoardOf(section).Add(type);
                SetEditing(true);       // 加完直接进入编辑状态，方便马上拖到想要的位置
            };
            menu.Items.Add(item);
        }
        menu.IsOpen = true;
    }

    // ───────────────────────── 栏目增删 ─────────────────────────

    void Add_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new NewSectionDialog { Owner = this };
        if (dialog.ShowDialog() != true) return;
        if (dialog.WantsProject) { NewProject("", dialog.ProjectName); return; }
        Store.Config.Sections.Add(dialog.Result);
        Nav.SelectedItem = dialog.Result;
        if (dialog.Result.Widgets.Count == 0) SetEditing(true);
        Store.Save();
    }

    void Delete_Click(object sender, RoutedEventArgs e) => DeleteSection(current);

    /// <summary>新建一个项目（parentId = 放进哪个大项目，"" = 最上层），建好后切到它的栏目。</summary>
    void NewProject(string parentId, string name = "")
    {
        var dialog = new ProjectDialog(parentId, name) { Owner = this };
        if (dialog.ShowDialog() == true && dialog.Result != null) Nav.SelectedItem = dialog.Result;
    }

    /// <summary>删除项目：成员回到上一层（会话、权限都留着），小项目挪到上一层，栏目删掉。</summary>
    void DeleteProject(Section s)
    {
        if (Projects.Find(s?.ProjectId) is not { } p) return;
        if (MessageBox.Show(this, Projects.DeleteQuestion(p), "删除项目",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;
        try { Projects.Delete(p); }
        catch (InvalidOperationException ex)
        {
            MessageBox.Show(this, "没有删：" + ex.Message, "删除项目", MessageBoxButton.OK, MessageBoxImage.Information);
        }
    }

    void DeleteSection(Section s)
    {
        if (s == null) return;
        if (s.IsProject) { DeleteProject(s); return; }      // 项目的栏目跟着项目走：删栏目就是删项目（会先问清楚）
        var answer = MessageBox.Show(this,
            $"确定删除栏目「{s.Name}」吗？里面所有方框的内容会一起删除，无法恢复。\n\n（AI 主体和它们的会话不受影响。）",
            "删除栏目", MessageBoxButton.OKCancel, MessageBoxImage.Warning);
        if (answer != MessageBoxResult.OK) return;

        var wasCurrent = s == current;
        if (wasCurrent) current = null;
        boards.Remove(s.Id);
        Store.Config.Sections.Remove(s);
        Store.Save();

        if (!wasCurrent) return;
        if (Store.Config.Sections.Count > 0) Nav.SelectedIndex = 0;
        else ShowSettings();
    }

    /// <summary>
    /// 栏目在别处被删掉了（比如 AI 经用户同意后删的）：把它的面板丢掉；正显示着它的话，换到第一个栏目。
    /// 用户自己点“删除栏目”时上面已经处理过，这里再走一遍也无妨。
    /// </summary>
    void Sections_Changed(object sender, System.Collections.Specialized.NotifyCollectionChangedEventArgs e)
    {
        if (e.Action != System.Collections.Specialized.NotifyCollectionChangedAction.Remove || e.OldItems == null) return;
        foreach (Section removed in e.OldItems)
        {
            boards.Remove(removed.Id);
            if (removed != current) continue;
            current = null;
            // 等列表自己处理完这次变动，再换选中的栏目
            Dispatcher.BeginInvoke(() =>
            {
                if (current != null) return;
                if (Store.Config.Sections.Count > 0) Nav.SelectedIndex = 0;
                else ShowSettings();
            });
        }
    }

    // ───────────────────────── 左侧栏的右键菜单 ─────────────────────────

    /// <summary>右键菜单是在哪个栏目上弹出来的（子菜单里的项也一样往上找）。</summary>
    static Section SectionOf(object sender)
    {
        var x = sender as DependencyObject;
        while (x is MenuItem m) x = m.Parent;
        return (x as ContextMenu)?.PlacementTarget is FrameworkElement item ? item.DataContext as Section : null;
    }

    /// <summary>右键菜单打开时：项目的栏目多几项（新建小项目、挪到…、删除项目），普通栏目照旧。</summary>
    void SectionMenu_Opened(object sender, RoutedEventArgs e)
    {
        if (sender is not ContextMenu menu || (menu.PlacementTarget as FrameworkElement)?.DataContext is not Section s) return;
        var p = Projects.Find(s.ProjectId);
        foreach (var item in menu.Items.OfType<FrameworkElement>())
        {
            var tag = item.Tag as string;
            if (tag == null) continue;
            item.Visibility = (tag.StartsWith("project") ? p != null : p == null) ? Visibility.Visible : Visibility.Collapsed;
            if (tag != "project-move" || item is not MenuItem move || p == null) continue;

            // “挪到…”：最上层，或者别的项目里面（不能挪进它自己和它下面的小项目）
            move.Items.Clear();
            var below = Projects.Descendants(p);
            var places = new List<(string Id, string Name)> { ("", "最上层（由总监管）") };
            places.AddRange(Projects.TreeOrder().Where(x => x != p && !below.Contains(x)).Select(x => (x.Id, "「" + Projects.PathName(x) + "」里面")));
            foreach (var (id, name) in places)
            {
                var choice = new MenuItem { Header = name, IsEnabled = id != p.ParentProjectId };
                choice.Click += (_, _) => MoveProject(p, id);
                move.Items.Add(choice);
            }
        }
    }

    void MoveProject(Project p, string parentId)
    {
        var target = Projects.Find(parentId);
        var newBoss = target == null ? Projects.Director : Projects.Lead(target);
        var lead = Projects.Lead(p);
        if (MessageBox.Show(this,
                $"确定把项目「{p.Name}」（连同它的团队和小项目）挪到{(target == null ? "最上层" : $"「{target.Name}」里面")}吗？\n\n" +
                (lead == null ? "" : newBoss != null
                    ? $"挪过去以后，总管「{lead.Name}」向「{newBoss.Name}」汇报：「{newBoss.Name}」可以把任务派给它、看它（和它下面的人）的会话。"
                    : $"挪过去以后，总管「{lead.Name}」直接对你负责。") + "\n\n权限都不变。",
                "挪动项目", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        try { Projects.MoveProject(p, parentId); }
        catch (InvalidOperationException ex)
        {
            MessageBox.Show(this, "没有挪：" + ex.Message, "挪动项目", MessageBoxButton.OK, MessageBoxImage.Information);
        }
    }

    void MenuNewSub_Click(object sender, RoutedEventArgs e)
    {
        if (SectionOf(sender) is { IsProject: true } s) NewProject(s.ProjectId);
    }

    void MenuDeleteProject_Click(object sender, RoutedEventArgs e) => DeleteProject(SectionOf(sender));

    void MenuRename_Click(object sender, RoutedEventArgs e)
    {
        if (SectionOf(sender) is not { } s) return;
        Nav.SelectedItem = s;
        // 名称就在右上方的标题里直接改：把光标放过去并全选
        Dispatcher.BeginInvoke(() => { TitleBox.Focus(); TitleBox.SelectAll(); });
    }

    void MenuUp_Click(object sender, RoutedEventArgs e) => MoveSection(SectionOf(sender), -1);
    void MenuDown_Click(object sender, RoutedEventArgs e) => MoveSection(SectionOf(sender), 1);
    void MenuDelete_Click(object sender, RoutedEventArgs e) => DeleteSection(SectionOf(sender));

    /// <summary>上移 / 下移：项目连同它的小项目整块挪，小项目只在同一个大项目里面挪（没有项目时和以前一样一格一格挪）。</summary>
    void MoveSection(Section s, int offset)
    {
        if (s == null || !Store.Config.Sections.Contains(s)) return;
        Projects.MoveBlock(s, offset);
        Store.Save();
    }

    /// <summary>从「AI 团队」点“和它聊天”：切到第一个带聊天方框的栏目，并选中这个主体。</summary>
    void ChatWith(Agent agent)
    {
        var section = Store.Config.Sections.FirstOrDefault(s => s.Widgets.Any(w => w.Type == WidgetType.Chat));
        if (section == null)
        {
            MessageBox.Show(this, "还没有哪个栏目放了「AI 聊天」方框。请先在某个栏目里点「＋ 添加方框」加一个。",
                "找不到聊天方框", MessageBoxButton.OK, MessageBoxImage.Information);
            return;
        }
        section.Widgets.First(w => w.Type == WidgetType.Chat).AgentId = agent.Id;
        Nav.SelectedItem = section;
    }
}
