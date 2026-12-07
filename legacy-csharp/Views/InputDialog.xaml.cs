using System.Windows;
using System.Windows.Input;

namespace Workpanel.Views;

/// <summary>问用户要一行文字的小窗口（改名、新建文件夹时用）。点取消或关掉窗口返回 null。</summary>
public partial class InputDialog : Window
{
    Func<string, string> check;
    string result;

    InputDialog() => InitializeComponent();

    /// <param name="check">检查输入是否可用：可用返回 null，不可用返回给用户看的原因（窗口不关，让他改）。</param>
    /// <param name="selectLength">打开时先选中开头这么多个字（改名时只选中扩展名前面的部分）；负数表示全选。</param>
    public static string Ask(Window owner, string title, string prompt, string initial = "", Func<string, string> check = null, int selectLength = -1)
    {
        var dialog = new InputDialog { Title = title, check = check };
        if (owner is { IsLoaded: true }) dialog.Owner = owner;
        dialog.Prompt.Text = prompt;
        dialog.InputBox.Text = initial ?? "";
        dialog.Loaded += (_, _) =>
        {
            dialog.InputBox.Focus();
            if (selectLength < 0 || selectLength > dialog.InputBox.Text.Length) dialog.InputBox.SelectAll();
            else dialog.InputBox.Select(0, selectLength);
        };
        dialog.ShowDialog();
        return dialog.result;
    }

    void Input_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        e.Handled = true;
        Accept();
    }

    void Ok_Click(object sender, RoutedEventArgs e) => Accept();

    void Accept()
    {
        var text = InputBox.Text.Trim();
        var problem = check?.Invoke(text);
        if (problem != null)
        {
            Problem.Text = problem;
            Problem.Visibility = Visibility.Visible;
            InputBox.Focus();
            return;
        }
        result = text;
        Close();
    }
}
