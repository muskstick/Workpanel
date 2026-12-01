using System.Windows;

namespace Workpanel.Views;

/// <summary>让用户粘贴一大段文字的小窗口。取消时返回 null。</summary>
public partial class TextInputDialog : Window
{
    TextInputDialog() => InitializeComponent();

    public static string Ask(Window owner, string title, string prompt, string example)
    {
        var dialog = new TextInputDialog { Owner = owner, Title = title };
        dialog.Prompt.Text = prompt;
        dialog.InputBox.Text = example;
        dialog.Loaded += (_, _) => { dialog.InputBox.Focus(); dialog.InputBox.SelectAll(); };
        return dialog.ShowDialog() == true ? dialog.InputBox.Text : null;
    }

    void Ok_Click(object sender, RoutedEventArgs e) => DialogResult = true;
}
