using System.Windows;

namespace Workpanel;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        Store.Load();
        DispatcherUnhandledException += (_, args) =>
        {
            MessageBox.Show(args.Exception.Message, "Workpanel 出了点问题", MessageBoxButton.OK, MessageBoxImage.Warning);
            args.Handled = true;
        };
        // 下拉框没展开时，滚轮不改它的选项，而是继续滚动页面。
        // 否则在设置页里滚动时，鼠标恰好停在下拉框上就会不知不觉把选项改掉。
        EventManager.RegisterClassHandler(typeof(System.Windows.Controls.ComboBox), UIElement.PreviewMouseWheelEvent,
            new System.Windows.Input.MouseWheelEventHandler((sender, args) =>
            {
                if (sender is not System.Windows.Controls.ComboBox { IsDropDownOpen: false } box) return;
                args.Handled = true;
                if (System.Windows.Media.VisualTreeHelper.GetParent(box) is UIElement parent)
                    parent.RaiseEvent(new System.Windows.Input.MouseWheelEventArgs(args.MouseDevice, args.Timestamp, args.Delta)
                    {
                        RoutedEvent = UIElement.MouseWheelEvent, Source = box
                    });
            }));

        base.OnStartup(e);
    }

    protected override void OnExit(ExitEventArgs e)
    {
        Store.Save();
        ClaudeCode.KillAll();   // 还在跑的 Claude Code 程序一并结束，不留在后台接着干活
        Mcp.DisposeAll();       // 关掉由工作台启动的外部服务程序，不留后台进程
        Acp.DisposeAll();
        ToolRelay.Stop();
        ServerLink.DisposeAll();    // 断开所有服务器
        base.OnExit(e);
    }
}
