using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace Workpanel.Views;

public enum ConfirmResult { Deny, Allow, AllowAll }

/// <summary>AI 想修改文件或运行命令时弹出的确认框。关掉窗口等同于拒绝。</summary>
public partial class ConfirmDialog : Window
{
    ConfirmResult result = ConfirmResult.Deny;
    bool voided;            // 发起它的那一轮已经结束，等压在上面的对话框关掉后再关
    Action abandon;

    /// <summary>正开着的确认框，后弹出来的在最后。作废的确认框只有在最上面时才关，保证一层层按顺序关。</summary>
    static readonly List<ConfirmDialog> open = new();

    ConfirmDialog() => InitializeComponent();

    /// <param name="cancel">
    /// 发起这次请求的那一轮对话。它结束或被停止时（比如 Claude Code 等不及放弃了），确认框自己关掉、按“拒绝”算；
    /// 之后用户再点“允许”也不算数——免得几个小时后一点，早就没人要的操作还是被执行了。
    /// </param>
    /// <param name="hint">按钮上面的一句补充说明（比如为什么会问、去哪里改成不问）；空的话不显示。</param>
    public static ConfirmResult Ask(string agentName, string what, string detail, bool offerAll,
        string allText = "本轮的文件修改都允许", CancellationToken cancel = default, string hint = null)
    {
        if (cancel.IsCancellationRequested) return ConfirmResult.Deny;
        var dialog = new ConfirmDialog();
        dialog.AllBtn.Content = allText;
        dialog.Hint.Text = hint ?? "";
        dialog.Hint.Visibility = string.IsNullOrEmpty(hint) ? Visibility.Collapsed : Visibility.Visible;
        var owner = Application.Current?.MainWindow;
        if (owner is { IsLoaded: true }) dialog.Owner = owner;
        dialog.Heading.Text = $"「{agentName}」{what}";
        dialog.Detail.Text = detail;
        dialog.AllBtn.Visibility = offerAll ? Visibility.Visible : Visibility.Collapsed;

        // 作废时自己关掉。看的是窗口真正的状态，不看 IsVisible：主窗口最小化时确认框会被藏起来，但它还开着、还在等
        var closing = false;
        dialog.Closing += (_, _) => closing = true;
        void Abandon()
        {
            if (closing || !dialog.IsLoaded) return;          // 还没显示出来：下面的 Loaded 会再来一次
            dialog.result = ConfirmResult.Deny;
            var hwnd = new WindowInteropHelper(dialog).Handle;
            if ((hwnd != IntPtr.Zero && !IsWindowEnabled(hwnd)) || (open.Count > 0 && open[^1] != dialog))
            {
                // 上面还压着一个后弹出来的对话框（比如另一个 AI 的确认框；主窗口最小化时弹出来的也算）。
                // 这时关掉它会把主窗口提前解禁，所以先标成作废、不能再点允许，等上面那个关掉了再关
                if (!dialog.voided)
                {
                    dialog.voided = true;
                    dialog.Heading.Text = "（已作废：发起它的那一轮对话已经结束）" + dialog.Heading.Text;
                    dialog.ApproveBtn.IsEnabled = dialog.AllBtn.IsEnabled = false;
                }
                return;
            }
            dialog.Close();
        }
        var registration = default(CancellationTokenRegistration);
        if (cancel.CanBeCanceled)
        {
            try { registration = cancel.Register(() => dialog.Dispatcher.BeginInvoke(Abandon)); }   // 可能在别的线程上触发
            catch (ObjectDisposedException) { return ConfirmResult.Deny; }
            dialog.Loaded += (_, _) => { if (cancel.IsCancellationRequested) Abandon(); };
            dialog.SourceInitialized += (_, _) =>
                HwndSource.FromHwnd(new WindowInteropHelper(dialog).Handle)?.AddHook((IntPtr h, int msg, IntPtr w, IntPtr l, ref bool handled) =>
                {
                    const int WM_ENABLE = 0x000A;
                    if (msg == WM_ENABLE && w != IntPtr.Zero && dialog.voided) dialog.Dispatcher.BeginInvoke(Abandon);
                    return IntPtr.Zero;
                });
        }
        dialog.abandon = Abandon;
        open.Add(dialog);
        try { dialog.ShowDialog(); }
        finally
        {
            open.Remove(dialog);
            registration.Dispose();
            // 下面那个确认框要是在等着作废，现在轮到它了
            if (open.Count > 0 && open[^1] is { voided: true } below) below.Dispatcher.BeginInvoke(below.abandon);
        }
        return cancel.IsCancellationRequested ? ConfirmResult.Deny : dialog.result;
    }

    [DllImport("user32.dll")]
    static extern bool IsWindowEnabled(IntPtr hWnd);

    void Deny_Click(object sender, RoutedEventArgs e) { result = ConfirmResult.Deny; Close(); }
    void Allow_Click(object sender, RoutedEventArgs e) { result = ConfirmResult.Allow; Close(); }
    void All_Click(object sender, RoutedEventArgs e) { result = ConfirmResult.AllowAll; Close(); }
}
