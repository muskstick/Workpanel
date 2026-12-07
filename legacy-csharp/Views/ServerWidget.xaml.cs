using System.Collections.ObjectModel;
using System.Collections.Specialized;
using System.ComponentModel;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace Workpanel.Views;

/// <summary>
/// 「服务器」方框：选一台服务器，看它的 CPU、负载、内存、硬盘，翻它的文件，点一个文件就在旁边显示内容。
/// 只读为主；用户自己点“编辑”改文件时，保存前先把原文件备份到本机。
/// </summary>
public partial class ServerWidget : UserControl
{
    const int TextLimit = 1024 * 1024;             // 文字文件最多显示开头这么多
    const int ImageLimit = 20 * 1024 * 1024;       // 图片超过这个大小就不显示
    const int FolderLimit = 2000;                  // 一个文件夹最多列这么多项

    static readonly string[] ImageTypes = { ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".tif", ".tiff" };
    static readonly Brush Fine = Frozen(0x2F, 0xA3, 0x6B), Busy = Frozen(0xE0, 0x8A, 0x1E), Full = Frozen(0xC8, 0x37, 0x2D);

    static Brush Frozen(byte r, byte g, byte b)
    {
        var brush = new SolidColorBrush(Color.FromRgb(r, g, b));
        brush.Freeze();
        return brush;
    }

    public static bool IsImage(string name) =>
        ImageTypes.Contains(System.IO.Path.GetExtension(name ?? "").ToLowerInvariant());

    readonly Widget widget;
    readonly ObservableCollection<ServerNode> roots = new();
    readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(5) };
    readonly ContextMenu menu = new();      // 文件树的右键菜单

    ServerProfile server;
    string root = "/";
    bool shown, picking, connecting, polling, rootOk;
    bool working;               // 正在做一件整理文件的事（复制大文件夹可能要一会儿），这期间不接新的
    bool quietSelect;           // 右键点中某一项：只选中它，不把文件打开
    // 文件树上“复制 / 剪切”的是哪一项。只在工作台里记着，不占用 Windows 的剪贴板
    (ServerProfile server, string path, bool isDir, bool cut)? clip;
    bool stayOff;               // 用户自己点了“断开”：回到这个栏目时不要又自动连上

    // 查看区里现在打开的文件
    ServerFile opened;
    Encoding encoding;          // 这份文字是按什么编码读出来的；null = 只能看不能改（编码拿不准）
    bool hasBom, crlf, editing;
    bool choosingLanguage;      // 程序自己在设“语言”下拉框（打开文件时），不是用户换的
    bool saving;                // 正在保存到服务器：这期间不让换文件、换服务器
    string pickedPath;          // 用户在“语言”里给这个文件手动选过一种（保存、重新读取之后还用它）
    CodeLanguage pickedLanguage;
    string original = "";
    string savingPath;
    string viewing = "";        // 查看区现在显示（或正在读）的是哪个路径；空 = 没开着文件
    int viewToken;

    public ServerWidget(Widget w)
    {
        InitializeComponent();
        widget = w;
        SrvPicker.ItemsSource = Store.ServerList;
        SrvTree.ItemsSource = roots;
        ViewLangBox.ItemsSource = CodeLanguages.All;
        // 正在编辑时 Ctrl+S 就是“保存到服务器”
        ViewCode.PreviewKeyDown += (_, e) =>
        {
            if (e.Key != Key.S || Keyboard.Modifiers != ModifierKeys.Control || !editing || !ViewSaveBtn.IsEnabled) return;
            e.Handled = true;
            Save_Click(ViewSaveBtn, new RoutedEventArgs());
        };
        timer.Tick += async (_, _) => await PollAsync();

        Loaded += (_, _) =>
        {
            shown = true;
            ServerLink.FileChanged -= File_Changed;
            ServerLink.FileChanged += File_Changed;
            Store.ServerList.CollectionChanged -= Servers_Changed;
            Store.ServerList.CollectionChanged += Servers_Changed;
            Choose();
        };
        Unloaded += (_, _) =>
        {
            shown = false;
            timer.Stop();
            ServerLink.FileChanged -= File_Changed;
            Store.ServerList.CollectionChanged -= Servers_Changed;
            // 用户离开了这个栏目：AI 不该再以为“用户正在看这个文件”
            if (server != null && ServerView.ServerId == server.Id) Watching(null, null, null);
        };
    }

    // ───────────────────────── 选哪台服务器 ─────────────────────────

    /// <summary>回到这个栏目时：上次选的服务器还在就接着用，不在了（或者从没选过）就选第一台。</summary>
    void Choose()
    {
        var want = Store.FindServer(widget.ServerId) ?? Store.ServerList.FirstOrDefault();
        if (want == server && (want == null || SrvPicker.SelectedItem == want))
        {
            Resume();
            return;
        }
        picking = true;
        SrvPicker.SelectedItem = want;
        picking = false;
        Use(want);
    }

    void Servers_Changed(object sender, NotifyCollectionChangedEventArgs e)
    {
        if (server == null || !Store.ServerList.Contains(server)) Choose();
    }

    void Picker_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (picking) return;
        if (saving)
        {
            // 正在保存：先不换（换了会关掉正在保存的文件）
            picking = true;
            SrvPicker.SelectedItem = server;
            picking = false;
            Info("正在保存到服务器，保存完再换服务器");
            return;
        }
        Use(SrvPicker.SelectedItem as ServerProfile);
        Store.Save();
    }

    void Use(ServerProfile s)
    {
        if (server != null) server.PropertyChanged -= Server_PropertyChanged;
        server = s;
        if (s != null) s.PropertyChanged += Server_PropertyChanged;

        widget.ServerId = s?.Id ?? "";
        stayOff = false;
        timer.Stop();
        root = ServerPath.Normalize(s?.StartDir ?? "/");
        SrvPathBox.Text = s == null ? "" : root;
        roots.Clear();
        ClearGauges();
        CloseFile("在左边的文件树里点一个文件，这里会显示它的内容。");
        Status("", false);
        Watching(s, s == null ? null : root, null);
        Resume();
    }

    /// <summary>已经连着就接着显示；以前连成功过就自动连上；否则等用户点“连接”。</summary>
    void Resume()
    {
        ShowState();
        if (server == null || !shown) return;
        if (ServerLink.For(server).IsConnected) _ = LoadAllAsync();
        else if (!stayOff && !connecting && server.HostKey.Length > 0 && server.Problem.Length == 0) _ = ConnectAsync(auto: true);
    }

    void Server_PropertyChanged(object sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName != nameof(ServerProfile.Connected)) return;
        // 别处把它连上了或断开了（比如在设置里点了“测试连接”，或者 AI 用它的时候连上的）
        Dispatcher.BeginInvoke(() =>
        {
            if (sender != server || connecting) return;
            ShowState();
            if (server.Connected && shown && !timer.IsEnabled) _ = LoadAllAsync();
        });
    }

    bool Connected => server != null && ServerLink.For(server).IsConnected;

    void ShowState()
    {
        var on = Connected;
        SrvConnectBtn.Content = connecting ? "正在连接…" : on ? "断开" : "连接";
        SrvConnectBtn.IsEnabled = server != null && !connecting;
        SrvPathBox.IsEnabled = SrvGoBtn.IsEnabled = SrvUpBtn.IsEnabled = SrvRefreshBtn.IsEnabled = server != null && !connecting;
        SrvActionsBtn.IsEnabled = on && !connecting;
        if (server == null)
        {
            Status("", false);
            TreeHint.Text = "还没有添加服务器。\n点右上角的“管理服务器”添加一台。";
        }
        else if (!on)
        {
            timer.Stop();
            if (roots.Count == 0) TreeHint.Text = connecting ? "正在连接…" : "点上面的“连接”后，这里显示服务器上的文件。";
        }
    }

    void Status(string text, bool bad)
    {
        SrvStatus.Text = text;
        SrvStatus.ToolTip = text.Length > 0 ? text : null;
        SrvStatus.Foreground = (Brush)FindResource(bad ? "DangerBrush" : "SubBrush");
    }

    /// <summary>记下用户此刻在看什么，AI 干活时会被告知（只是提示，不是权限）。</summary>
    void Watching(ServerProfile s, string folder, string file)
    {
        if (!shown && s != null) return;
        ServerView.ServerId = s?.Id ?? "";
        ServerView.Folder = folder ?? "";
        ServerView.File = file ?? "";
    }

    void Manage_Click(object sender, RoutedEventArgs e) => AppEvents.RaiseManageServers();

    // ───────────────────────── 连接 ─────────────────────────

    async void Connect_Click(object sender, RoutedEventArgs e)
    {
        if (server == null || connecting) return;
        if (Connected)
        {
            stayOff = true;
            timer.Stop();
            ServerLink.For(server).Disconnect();
            roots.Clear();
            ClearGauges();
            ShowState();
            Status("已断开", false);
            return;
        }
        await ConnectAsync(auto: false);
    }

    /// <summary>
    /// 连接。auto = 回到栏目时自动连：不弹任何窗口，服务器身份对不上就停下来等用户点“连接”。
    /// 用户自己点“连接”时，第一次会把服务器的身份指纹给他看，由他确认。
    /// </summary>
    async Task ConnectAsync(bool auto)
    {
        if (server == null || connecting) return;
        var target = server;
        connecting = true;
        ShowState();
        Status("正在连接…", false);
        try
        {
            if (auto) await ServerLink.For(target).ConnectAsync();
            else await ServerUi.ConnectAsync(target, Window.GetWindow(this));
            stayOff = false;
        }
        catch (Exception ex)
        {
            connecting = false;
            if (server != target) return;
            ShowState();
            Status(auto && ex is UnknownHostKey ? ex.Message + "点“连接”查看。" : ex.Message, true);
            return;
        }
        connecting = false;
        if (server == target) await LoadAllAsync();
    }

    async Task LoadAllAsync()
    {
        ShowState();
        if (!shown) return;
        timer.Start();
        var stats = PollAsync();
        if (roots.Count == 0) await LoadRootAsync();
        await stats;
    }

    // ───────────────────────── 四个用量 ─────────────────────────

    async Task PollAsync()
    {
        if (server == null || polling || !shown) return;
        var target = server;
        var link = ServerLink.For(target);
        if (!link.IsConnected)
        {
            // 连接在别处断开了：停下来，不要每 5 秒自己重连一次
            timer.Stop();
            ClearGauges();
            ShowState();
            return;
        }
        polling = true;
        try
        {
            var stats = await link.StatsAsync();
            if (server == target) ShowStats(stats);
        }
        catch (Exception ex)
        {
            if (server == target)
            {
                timer.Stop();
                ClearGauges();
                ShowState();
                Status(ex.Message + (Connected ? "" : " 点“连接”重试。"), true);
            }
        }
        finally
        {
            polling = false;
        }
    }

    void ShowStats(ServerStats s)
    {
        Gauge(CpuRing, CpuText, s.Cpu, s.Cpu == null ? "—" : $"{s.Cpu:0}%");
        CpuDetail.Text = $"{s.Cores} 核";
        Gauge(LoadRing, LoadText, s.LoadPercent, s.Load1.ToString("0.00"));
        LoadDetail.Text = $"{s.Load5:0.00} / {s.Load15:0.00}";
        Gauge(MemRing, MemText, s.MemPercent, $"{s.MemPercent:0}%");
        MemDetail.Text = $"{ByteSize.Gb(s.MemUsed)} / {ByteSize.Gb(s.MemTotal)} GB";
        Gauge(DiskRing, DiskText, s.DiskPercent, $"{s.DiskPercent:0}%");
        DiskDetail.Text = $"{ByteSize.Gb(s.DiskUsed)} / {ByteSize.Gb(s.DiskTotal)} GB";
        Status($"已连接 · {s.HostName} · {s.System}", false);
    }

    void ClearGauges()
    {
        Gauge(CpuRing, CpuText, null, "—");
        Gauge(LoadRing, LoadText, null, "—");
        Gauge(MemRing, MemText, null, "—");
        Gauge(DiskRing, DiskText, null, "—");
        CpuDetail.Text = LoadDetail.Text = MemDetail.Text = DiskDetail.Text = "";
    }

    /// <summary>画一圈进度：用虚线的“实线段长度”表示百分比；用得越满颜色越警示。</summary>
    static void Gauge(System.Windows.Shapes.Ellipse ring, TextBlock text, double? percent, string shown)
    {
        text.Text = shown;
        var p = Math.Clamp(percent ?? 0, 0, 100);
        var around = Math.PI * (ring.Width - ring.StrokeThickness) / ring.StrokeThickness;      // 一整圈有多少个“线宽”
        ring.StrokeDashArray = new DoubleCollection { around * p / 100, 1000 };
        ring.Stroke = p >= 90 ? Full : p >= 70 ? Busy : Fine;
    }
}
