using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;

namespace Workpanel.Views;

public partial class SettingsPage : UserControl
{
    readonly SettingsView aiView = new();
    McpView mcpView;
    ServersView serversView;
    ProgramView programView;
    bool switching;

    ToggleButton[] Tabs => new[] { AiTabBtn, McpTabBtn, ServersTabBtn, ProgramTabBtn };

    public SettingsPage()
    {
        InitializeComponent();
        Host.Content = aiView;
        // 几个按钮当单选用：点已选中的那个不会取消选中
        foreach (var tab in Tabs) tab.Unchecked += Keep;
    }

    /// <summary>直接打开“服务器”那一页（从「服务器」栏目里点“管理服务器”过来）。</summary>
    public void ShowServers() => ServersTabBtn.IsChecked = true;

    void Keep(object sender, RoutedEventArgs e)
    {
        if (!switching) ((ToggleButton)sender).IsChecked = true;
    }

    void Tab_Checked(object sender, RoutedEventArgs e)
    {
        if (Host == null || switching) return;
        switching = true;
        foreach (var tab in Tabs) tab.IsChecked = tab == sender;
        Host.Content = sender == McpTabBtn ? mcpView ??= new McpView()
            : sender == ServersTabBtn ? serversView ??= new ServersView()
            : sender == ProgramTabBtn ? programView ??= new ProgramView()
            : aiView;
        switching = false;
    }
}
