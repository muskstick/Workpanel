using System.Text.Json;
using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

/// <summary>设置里的「MCP 服务」页：添加、连接、查看每个服务提供了哪些工具。</summary>
public partial class McpView : UserControl
{
    McpServer Selected => ServerList.SelectedItem as McpServer;

    public McpView()
    {
        InitializeComponent();
        ServerList.ItemsSource = Store.Config.McpServers;
        Store.Config.McpServers.CollectionChanged += (_, _) => UpdateEmpty();
        Unloaded += (_, _) => Store.Save();
        UpdateEmpty();
        if (Store.Config.McpServers.Count > 0) ServerList.SelectedIndex = 0;
    }

    void UpdateEmpty() =>
        EmptyHint.Visibility = Store.Config.McpServers.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

    void ServerList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        var s = Selected;
        Form.Visibility = s == null ? Visibility.Collapsed : Visibility.Visible;
        NoSelection.Visibility = s == null ? Visibility.Visible : Visibility.Collapsed;
        Form.DataContext = s;
        ShowPanels();
    }

    void Transport_Changed(object sender, SelectionChangedEventArgs e) => ShowPanels();

    void ShowPanels()
    {
        if (StdioPanel == null || HttpPanel == null) return;
        var http = Selected?.Transport == "http";
        StdioPanel.Visibility = http ? Visibility.Collapsed : Visibility.Visible;
        HttpPanel.Visibility = http ? Visibility.Visible : Visibility.Collapsed;
    }

    void Add_Click(object sender, RoutedEventArgs e)
    {
        var s = new McpServer();
        Store.Config.McpServers.Add(s);
        ServerList.SelectedItem = s;
        Store.Save();
        McpNameBox.Focus();
        McpNameBox.SelectAll();
    }

    async void Connect_Click(object sender, RoutedEventArgs e)
    {
        var s = Selected;
        if (s == null) return;
        // 让正在编辑的输入框先把内容写回去（参数、环境变量是失去焦点时才保存的）
        ConnectBtn.Focus();
        Mcp.Disconnect(s);          // 改过配置后重新连接，以新配置为准
        ConnectBtn.IsEnabled = false;
        try
        {
            await Mcp.EnsureAsync(s);
            Store.Save();
        }
        finally
        {
            ConnectBtn.IsEnabled = true;
        }
    }

    void Disconnect_Click(object sender, RoutedEventArgs e)
    {
        if (Selected != null) Mcp.Disconnect(Selected);
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        var s = Selected;
        if (s == null) return;
        if (MessageBox.Show(Window.GetWindow(this), $"确定删除 MCP 服务「{s.Name}」吗？已授权给各主体的使用权限会一并取消。", "删除服务",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;

        Mcp.Disconnect(s);
        foreach (var a in Store.Config.Agents) a.McpServerIds.Remove(s.Id);
        Store.Config.McpServers.Remove(s);
        Store.Save();
        if (Store.Config.McpServers.Count > 0) ServerList.SelectedIndex = 0;
    }

    void Import_Click(object sender, RoutedEventArgs e)
    {
        var json = TextInputDialog.Ask(Window.GetWindow(this), "从 JSON 配置导入",
            "把 MCP 服务说明里给的那段配置粘贴到下面（通常以 \"mcpServers\" 开头）。导入后默认“每次调用都问你”，且不会自动授权给任何主体。",
            "{\n  \"mcpServers\": {\n    \"名称\": {\n      \"command\": \"npx\",\n      \"args\": [\"-y\", \"某个-mcp-包\"]\n    }\n  }\n}");
        if (string.IsNullOrWhiteSpace(json)) return;

        try
        {
            var added = Import(json);
            if (added.Count == 0)
            {
                MessageBox.Show(Window.GetWindow(this), "没有在这段内容里找到服务配置。", "导入", MessageBoxButton.OK, MessageBoxImage.Information);
                return;
            }
            ServerList.SelectedItem = added[0];
            Store.Save();
        }
        catch (JsonException ex)
        {
            MessageBox.Show(Window.GetWindow(this), "这段内容不是合法的 JSON：\n" + ex.Message, "导入失败", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    /// <summary>
    /// 识别常见的三种写法：{"mcpServers": {...}}、{"servers": {...}}（VS Code 的 mcp.json），
    /// 或直接就是 {名称: 配置}。
    /// </summary>
    static List<McpServer> Import(string json)
    {
        var added = new List<McpServer>();
        using var doc = JsonDocument.Parse(json, new JsonDocumentOptions { AllowTrailingCommas = true, CommentHandling = JsonCommentHandling.Skip });
        var root = doc.RootElement;
        if (root.ValueKind != JsonValueKind.Object) return added;
        if (root.TryGetProperty("mcpServers", out var a) && a.ValueKind == JsonValueKind.Object) root = a;
        else if (root.TryGetProperty("servers", out var b) && b.ValueKind == JsonValueKind.Object) root = b;

        foreach (var entry in root.EnumerateObject())
        {
            var c = entry.Value;
            if (c.ValueKind != JsonValueKind.Object) continue;
            string Str(string key) => c.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : "";
            string Pairs(string key, string separator) =>
                c.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Object
                    ? string.Join("\n", v.EnumerateObject().Select(p => p.Name + separator + p.Value.ToString()))
                    : "";

            var server = new McpServer { Name = entry.Name };
            if (Str("url").Length > 0)
            {
                server.Transport = "http";
                server.Url = Str("url");
                server.Headers = Pairs("headers", ": ");
            }
            else if (Str("command").Length > 0)
            {
                server.Transport = "stdio";
                server.Command = Str("command");
                if (c.TryGetProperty("args", out var args) && args.ValueKind == JsonValueKind.Array)
                    server.Args = args.EnumerateArray().Select(x => x.ToString()).ToList();
                server.Env = Pairs("env", "=");
                server.WorkDir = Str("cwd");
            }
            else continue;

            Store.Config.McpServers.Add(server);
            added.Add(server);
        }
        return added;
    }
}
