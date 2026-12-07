using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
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
        Store.Config.Sections.Add(dialog.Result);
        Nav.SelectedItem = dialog.Result;
        if (dialog.Result.Widgets.Count == 0) SetEditing(true);
        Store.Save();
    }

    void Delete_Click(object sender, RoutedEventArgs e) => DeleteSection(current);

    /// <summary>删除栏目：只删这个栏目和它的方框。项目不跟栏目走（项目在「AI 团队」的项目表里管），删栏目不会删掉项目。</summary>
    void DeleteSection(Section s)
    {
        if (s == null) return;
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

    /// <summary>
    /// 在栏目上点右键（或选中后按菜单键）：给这个栏目现做一份菜单，每一项点下去作用在哪个栏目在做的时候就定好了。
    /// （以前所有栏目共用一份菜单，只有第一次打开时对。）
    /// </summary>
    void NavItem_ContextMenuOpening(object sender, ContextMenuEventArgs e)
    {
        if (sender is not ListBoxItem item || item.DataContext is not Section s) return;
        e.Handled = true;
        var menu = SectionMenu(s);
        menu.PlacementTarget = item;
        // 用鼠标打开的跟着鼠标；用键盘打开的（坐标是 -1）放在这一项下面
        menu.Placement = e.CursorLeft < 0 ? PlacementMode.Bottom : PlacementMode.MousePoint;
        menu.IsOpen = true;
    }

    ContextMenu SectionMenu(Section s)
    {
        var menu = new ContextMenu();
        AutomationProperties.SetAutomationId(menu, "SectionMenu");
        // 点了哪一项都把整个菜单关掉（不是用鼠标点的时候菜单不会自己关）
        menu.AddHandler(MenuItem.ClickEvent, new RoutedEventHandler((_, e) =>
        {
            if (e.OriginalSource is MenuItem { HasItems: false }) menu.IsOpen = false;
        }), handledEventsToo: true);
        menu.Items.Add(MenuEntry("重命名", "SectionMenuRename", () => Rename(s)));
        menu.Items.Add(MenuEntry("上移", "SectionMenuUp", () => MoveSection(s, -1)));
        menu.Items.Add(MenuEntry("下移", "SectionMenuDown", () => MoveSection(s, 1)));
        menu.Items.Add(new Separator());
        menu.Items.Add(MenuEntry("删除栏目", "SectionMenuDelete", () => DeleteSection(s)));
        return menu;
    }

    MenuItem MenuEntry(string header, string id, Action click)
    {
        var item = new MenuItem { Header = header.Replace("_", "__") };       // 名字里的下划线照原样显示
        AutomationProperties.SetName(item, header);
        AutomationProperties.SetAutomationId(item, id);
        // 等菜单关掉再做：确认框、换栏目都不在菜单自己的事件里弹
        if (click != null) item.Click += (_, _) => Dispatcher.BeginInvoke(click);
        return item;
    }

    /// <summary>选中左边栏的某个栏目时按 Delete：和右键里的删除一样，先问清楚再删。</summary>
    void Nav_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Delete || Nav.SelectedItem is not Section s) return;
        e.Handled = true;
        DeleteSection(s);
    }

    void Rename(Section s)
    {
        if (!Store.Config.Sections.Contains(s)) return;
        Nav.SelectedItem = s;
        // 名称就在右上方的标题里直接改：把光标放过去并全选
        Dispatcher.BeginInvoke(() => { TitleBox.Focus(); TitleBox.SelectAll(); });
    }

    /// <summary>上移 / 下移一格。</summary>
    void MoveSection(Section s, int offset)
    {
        var sections = Store.Config.Sections;
        var i = s == null ? -1 : sections.IndexOf(s);
        var j = i + offset;
        if (i < 0 || j < 0 || j >= sections.Count) return;
        sections.Move(i, j);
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
