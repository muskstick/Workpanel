using System.Windows.Controls;

namespace Workpanel.Views;

/// <summary>随手记：一块想写什么就写什么的文本区，内容随时自动保存。</summary>
public partial class NoteView : UserControl
{
    public NoteView(Widget w)
    {
        InitializeComponent();
        DataContext = w;
        NoteBox.LostFocus += (_, _) => Store.Save();
    }
}
