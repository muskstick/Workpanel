using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;

namespace Workpanel.Views;

/// <summary>一个方框的外壳：标题栏 + 内容，以及编辑布局时用来拖动、改大小、改标题、删除的那一层。</summary>
public partial class WidgetFrame : UserControl
{
    Point start;
    bool dragging, resizing;

    public Widget Widget { get; }

    public event Action MoveStarted, ResizeStarted, DragEnded, RemoveRequested;
    /// <summary>参数是鼠标相对按下位置的总位移（像素）。</summary>
    public event Action<Vector> MovedBy, ResizedBy;

    public WidgetFrame(Widget widget, FrameworkElement content)
    {
        InitializeComponent();
        Widget = widget;
        DataContext = widget;
        Body.Content = content;
        AutomationProperties.SetAutomationId(this, "Box-" + widget.Type);
        // 大小变了（拖右下角）：提示跟着变
        widget.PropertyChanged += (_, e) => { if (e.PropertyName is nameof(Widget.W) or nameof(Widget.H)) ShowHint(); };
    }

    public void SetEditing(bool on)
    {
        EditLayer.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        ShowHint();
    }

    /// <summary>
    /// 编辑布局时盖在方框上的提示。方框占满整个栏目时它根本挪不动，而且里面的东西（比如 AI 团队里的方框）这时也点不到：说清楚。
    /// </summary>
    void ShowHint()
    {
        var full = Widget.W >= BoardView.Cols && Widget.H >= BoardView.Rows;
        MoveHint.Text = !full ? "拖动移动 · 拖右下角改大小"
            : "这个方框占满了整个栏目，挪不动；拖右下角可以把它缩小。" +
              (Widget.Type == WidgetType.Org ? "\n要拖动 AI 团队里的方框，请先点右上角「完成编辑」。" : "\n要使用里面的内容，请先点右上角「完成编辑」。");
    }

    Point Position(MouseEventArgs e) => e.GetPosition(Window.GetWindow(this));

    void Move_Down(object sender, MouseButtonEventArgs e) => Begin(sender, e, resize: false);
    void Resize_Down(object sender, MouseButtonEventArgs e) => Begin(sender, e, resize: true);

    void Begin(object sender, MouseButtonEventArgs e, bool resize)
    {
        start = Position(e);
        dragging = true;
        resizing = resize;
        ((UIElement)sender).CaptureMouse();
        (resize ? ResizeStarted : MoveStarted)?.Invoke();
        e.Handled = true;
    }

    void Drag_Move(object sender, MouseEventArgs e)
    {
        if (!dragging) return;
        var delta = Position(e) - start;
        (resizing ? ResizedBy : MovedBy)?.Invoke(delta);
    }

    void Drag_Up(object sender, MouseButtonEventArgs e)
    {
        if (!dragging) return;
        dragging = false;
        ((UIElement)sender).ReleaseMouseCapture();
        DragEnded?.Invoke();
    }

    void Remove_Click(object sender, RoutedEventArgs e) => RemoveRequested?.Invoke();
}
