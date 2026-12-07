using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>界面上连接服务器的统一入口：负责“第一次连接要用户确认服务器身份指纹”这一步。</summary>
public static class ServerUi
{
    /// <summary>
    /// 连接一台服务器。指纹没确认过就拿给用户看，用户确认后记下来再连；指纹变了要用户明确同意才换。
    /// 用户不同意时抛 ServerException。只能从界面调用（会弹确认框）——AI 的工具不走这里，它们遇到没确认过的服务器直接报错。
    /// </summary>
    public static async Task ConnectAsync(ServerProfile server, Window owner)
    {
        var link = ServerLink.For(server);
        for (var attempt = 0; ; attempt++)
        {
            try
            {
                await link.ConnectAsync();
                return;
            }
            catch (UnknownHostKey key) when (attempt < 2)
            {
                var where = $"{server.Host.Trim()}:{server.Port}";
                var shown = $"SHA256:{key.Fingerprint}（{key.KeyType}）";
                var ok = key.Changed
                    ? MessageBox.Show(owner,
                        $"警告：「{server.Name}」（{where}）出示的身份指纹和上次确认的不一样了。\n\n" +
                        $"上次确认的：SHA256:{server.HostKey}\n这次出示的：{shown}\n\n" +
                        "如果你刚重装过这台服务器的系统，这是正常的。\n如果没有，可能是连到了别的机器上（有人在冒充它），这时登录会把密码交给对方。\n\n" +
                        "确定这是你的服务器、要改用新的指纹吗？",
                        "服务器的身份变了", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) == MessageBoxResult.OK
                    : MessageBox.Show(owner,
                        $"第一次连接「{server.Name}」（{where}）。它出示的身份指纹是：\n\n    {shown}\n\n" +
                        "如果能在服务商的后台或服务器上看到它的指纹，请核对一致再点“确定”。\n" +
                        "确定后工作台会记住这个指纹，以后每次连接都核对，对不上就不连。",
                        "确认服务器的身份", MessageBoxButton.OKCancel, MessageBoxImage.Question) == MessageBoxResult.OK;
                if (!ok) throw new ServerException("没有连接：你没有确认这台服务器的身份指纹。");
                server.HostKey = key.Fingerprint;
                Store.Save();
            }
        }
    }
}

public partial class ServersView : UserControl
{
    bool loading;
    bool testing;

    ServerProfile Selected => SrvList.SelectedItem as ServerProfile;

    public ServersView()
    {
        InitializeComponent();
        Store.Config.Servers.CollectionChanged += (_, _) => UpdateEmpty();
        Unloaded += (_, _) => Store.Save();
        UpdateEmpty();
        if (Store.Config.Servers.Count > 0) SrvList.SelectedIndex = 0;
    }

    void UpdateEmpty() =>
        EmptyHint.Visibility = Store.Config.Servers.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

    void List_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        var server = Selected;
        Form.Visibility = server == null ? Visibility.Collapsed : Visibility.Visible;
        NoSelection.Visibility = server == null ? Visibility.Visible : Visibility.Collapsed;

        loading = true;
        Form.DataContext = server;
        SrvPasswordBox.Password = server?.Password ?? "";
        SrvPassphraseBox.Password = server?.KeyPassphrase ?? "";
        SrvAuthKey.IsChecked = server?.UsesKey == true;
        SrvAuthPassword.IsChecked = server?.UsesKey != true;
        SrvResult.Text = "";
        loading = false;
        ShowAuth();
        ShowFingerprint();
    }

    void ShowAuth()
    {
        var key = Selected?.UsesKey == true;
        PasswordPanel.Visibility = key ? Visibility.Collapsed : Visibility.Visible;
        KeyPanel.Visibility = key ? Visibility.Visible : Visibility.Collapsed;
    }

    void ShowFingerprint()
    {
        var server = Selected;
        var known = server != null && server.HostKey.Length > 0;
        SrvFingerprint.Text = known ? "SHA256:" + server.HostKey : "（还没连接过，第一次连接时确认）";
        SrvForgetBtn.Visibility = known ? Visibility.Visible : Visibility.Collapsed;
    }

    void Auth_Changed(object sender, RoutedEventArgs e)
    {
        if (loading || Selected == null) return;
        Selected.Auth = SrvAuthKey.IsChecked == true ? "key" : "password";
        ShowAuth();
    }

    void Password_Changed(object sender, RoutedEventArgs e)
    {
        if (!loading && Selected != null) Selected.Password = SrvPasswordBox.Password;
    }

    void Passphrase_Changed(object sender, RoutedEventArgs e)
    {
        if (!loading && Selected != null) Selected.KeyPassphrase = SrvPassphraseBox.Password;
    }

    void BrowseKey_Click(object sender, RoutedEventArgs e)
    {
        if (Selected == null) return;
        var ssh = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".ssh");
        var dialog = new Microsoft.Win32.OpenFileDialog
        {
            Title = "选择私钥文件",
            Filter = "所有文件|*.*",
            InitialDirectory = Directory.Exists(ssh) ? ssh : ""
        };
        if (dialog.ShowDialog(Window.GetWindow(this)) == true) Selected.KeyPath = dialog.FileName;
    }

    void Forget_Click(object sender, RoutedEventArgs e)
    {
        var server = Selected;
        if (server == null) return;
        if (MessageBox.Show(Window.GetWindow(this),
                $"忘记「{server.Name}」的身份指纹吗？\n\n下次连接时会重新给你看它出示的指纹，由你确认。只有在你自己重装过这台服务器时才需要这样做。",
                "忘记指纹", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        ServerLink.Drop(server);
        server.HostKey = "";
        ShowFingerprint();
        Store.Save();
    }

    void Add_Click(object sender, RoutedEventArgs e)
    {
        var server = new ServerProfile();
        Store.Config.Servers.Add(server);
        SrvList.SelectedItem = server;
        Store.Save();
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        var server = Selected;
        if (server == null) return;
        if (MessageBox.Show(Window.GetWindow(this),
                $"确定删除「{server.Name}」吗？它的地址、账号和保存的密码会从这台电脑上删除，分配给 AI 主体的权限也一并取消。服务器本身不受影响。",
                "删除服务器", MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;
        ServerLink.Drop(server);
        foreach (var agent in Store.Config.Agents) agent.Servers.RemoveAll(g => g.ServerId == server.Id);
        Store.Config.Servers.Remove(server);
        Store.Save();
        if (Store.Config.Servers.Count > 0) SrvList.SelectedIndex = 0;
    }

    async void Test_Click(object sender, RoutedEventArgs e)
    {
        var server = Selected;
        if (server == null || testing) return;
        SrvTestBtn.Focus();         // 让正在编辑的输入框把内容写回去
        testing = true;
        SrvTestBtn.IsEnabled = false;
        Show("正在连接…", null);
        try
        {
            ServerLink.Drop(server);                // 按现在填的内容重新连，不沿用旧连接
            await ServerUi.ConnectAsync(server, Window.GetWindow(this));
            var stats = await ServerLink.For(server).StatsAsync();
            if (Selected == server) ShowFingerprint();
            Show($"连接成功：{stats.HostName}（{stats.System}，{stats.Cores} 核）。\n" +
                 $"内存已用 {stats.MemPercent:0}%，硬盘已用 {stats.DiskPercent:0}%，负载 {stats.Load1:0.00}。\n" +
                 "接下来可以到「服务器」栏目里查看它（左边栏没有这个栏目的话，点“＋ 添加栏目”选“服务器”）。", true);
            Store.Save();
        }
        catch (Exception ex)
        {
            if (Selected == server) ShowFingerprint();
            Show("连接失败：" + ex.Message, false);
        }
        finally
        {
            testing = false;
            SrvTestBtn.IsEnabled = true;
        }
    }

    void Show(string text, bool? ok)
    {
        SrvResult.Foreground = ok == true ? new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E))
            : ok == false ? (Brush)FindResource("DangerBrush")
            : (Brush)FindResource("SubBrush");
        SrvResult.Text = text;
    }
}
