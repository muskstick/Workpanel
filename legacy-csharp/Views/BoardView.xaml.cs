using System.Collections.Specialized;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>
/// 一个栏目的内容区：一张 24 列 × 16 行的网格，上面摆着若干方框。
/// 方框的位置和大小存的是格子数，所以窗口缩放时所有方框跟着等比变化。
/// </summary>
public partial class BoardView : UserControl
{
    public const int Cols = 24, Rows = 16;
    const double Gap = 10;

    readonly Section section;
    readonly Dictionary<Widget, WidgetFrame> frames = new();
    bool editing;
    int topZ;
    double cellW = 1, cellH = 1;

    public BoardView(Section s)
    {
        InitializeComponent();
        section = s;
        foreach (var w in section.Widgets) AddFrame(w);
        section.Widgets.CollectionChanged += Widgets_Changed;
        Board.SizeChanged += (_, _) => Arrange();
        UpdateEmpty();
    }

    public bool Editing
    {
        get => editing;
        set
        {
            editing = value;
            foreach (var f in frames.Values) f.SetEditing(value);
            Arrange();
        }
    }

    /// <summary>新增一个方框，放到第一块空位上。</summary>
    public void Add(WidgetType type)
    {
        var (w, h) = WidgetKinds.DefaultSize(type);
        var widget = new Widget { Type = type, Title = WidgetKinds.Label(type), W = w, H = h };
        if (type == WidgetType.Workflow)
            widget.Steps.Add(new WorkflowStep { Name = "第 1 步", Prompt = "请处理下面的内容：\n\n{{input}}" });
        Templates.PlaceNew(section, widget, Cols, Rows);
        section.Widgets.Add(widget);
        Store.Save();
    }

    void Widgets_Changed(object sender, NotifyCollectionChangedEventArgs e)
    {
        if (e.NewItems != null) foreach (Widget w in e.NewItems) AddFrame(w);
        if (e.OldItems != null)
            foreach (Widget w in e.OldItems)
            {
                w.PropertyChanged -= Widget_Moved;
                if (frames.Remove(w, out var f)) Board.Children.Remove(f);
            }
        Arrange();
        UpdateEmpty();
    }

    /// <summary>方框的位置或大小在别处被改了（比如 AI 经用户同意后调整了布局）：把它摆到新位置。</summary>
    void Widget_Moved(object sender, System.ComponentModel.PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(Widget.Col) or nameof(Widget.Row) or nameof(Widget.W) or nameof(Widget.H) &&
            sender is Widget w && frames.TryGetValue(w, out var frame))
            Place(frame);
    }

    void UpdateEmpty() =>
        Empty.Visibility = section.Widgets.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

    static FrameworkElement CreateContent(Widget w, Section s) => w.Type switch
    {
        WidgetType.Sticky => new StickyView(w),
        WidgetType.Note => new NoteView(w),
        WidgetType.Chat => new ChatWidget(w),
        WidgetType.Todo => new TodoView(w),
        WidgetType.Workflow => new WorkflowView(w),
        WidgetType.Org => new OrgView(w, s),
        WidgetType.OrgProjects => new OrgProjectsView(s),
        WidgetType.OrgDetail => new OrgDetailView(s),
        WidgetType.Server => new ServerWidget(w),
        WidgetType.Schedule => new ScheduleView(w),
        _ => new TextBlock { Text = "未知的方框类型" }
    };

    void AddFrame(Widget w)
    {
        var frame = new WidgetFrame(w, CreateContent(w, section));
        frames[w] = frame;
        w.PropertyChanged -= Widget_Moved;
        w.PropertyChanged += Widget_Moved;
        frame.SetEditing(editing);
        Panel.SetZIndex(frame, ++topZ);
        Board.Children.Add(frame);

        var (minW, minH) = WidgetKinds.MinSize(w.Type);
        int startCol = 0, startRow = 0, startW = 0, startH = 0;

        frame.MoveStarted += () =>
        {
            startCol = w.Col; startRow = w.Row;
            Panel.SetZIndex(frame, ++topZ);     // 正在拖的方框浮到最上面
        };
        frame.MovedBy += d =>
        {
            w.Col = Math.Clamp(startCol + (int)Math.Round(d.X / cellW), 0, Cols - w.W);
            w.Row = Math.Clamp(startRow + (int)Math.Round(d.Y / cellH), 0, Rows - w.H);
            Place(frame);
        };
        frame.ResizeStarted += () =>
        {
            startW = w.W; startH = w.H;
            Panel.SetZIndex(frame, ++topZ);
        };
        frame.ResizedBy += d =>
        {
            w.W = Math.Clamp(startW + (int)Math.Round(d.X / cellW), Math.Min(minW, Cols - w.Col), Cols - w.Col);
            w.H = Math.Clamp(startH + (int)Math.Round(d.Y / cellH), Math.Min(minH, Rows - w.Row), Rows - w.Row);
            Place(frame);
        };
        frame.DragEnded += Store.Save;
        frame.RemoveRequested += () =>
        {
            var answer = MessageBox.Show(Window.GetWindow(this),
                $"删除方框「{w.Title}」吗？方框里的内容会一起删除。" +
                (w.Type is WidgetType.Chat || WidgetKinds.IsTeam(w.Type) ? "\n\n（AI 主体和它们的会话不受影响，只是不在这里显示。）" : ""),
                "删除方框", MessageBoxButton.OKCancel, MessageBoxImage.Warning);
            if (answer != MessageBoxResult.OK) return;
            section.Widgets.Remove(w);
            Store.Save();
        };
    }

    void Arrange()
    {
        if (Board.ActualWidth <= 0 || Board.ActualHeight <= 0) return;
        cellW = Board.ActualWidth / Cols;
        cellH = Board.ActualHeight / Rows;
        foreach (var f in frames.Values) Place(f);
        Board.Background = editing ? GridBrush() : Brushes.Transparent;
    }

    void Place(WidgetFrame f)
    {
        var w = f.Widget;
        // 旧数据或手改的配置可能越界，摆放时兜一下。
        var col = Math.Clamp(w.Col, 0, Cols - 1);
        var row = Math.Clamp(w.Row, 0, Rows - 1);
        var spanW = Math.Clamp(w.W, 1, Cols - col);
        var spanH = Math.Clamp(w.H, 1, Rows - row);

        Canvas.SetLeft(f, col * cellW + Gap / 2);
        Canvas.SetTop(f, row * cellH + Gap / 2);
        f.Width = Math.Max(20, spanW * cellW - Gap);
        f.Height = Math.Max(20, spanH * cellH - Gap);
    }

    /// <summary>编辑布局时在背景上画出网格线，方便对齐。</summary>
    Brush GridBrush()
    {
        var pen = new Pen(new SolidColorBrush(Color.FromArgb(40, 61, 107, 242)), 1);
        var group = new GeometryGroup();
        group.Children.Add(new LineGeometry(new Point(0, 0), new Point(cellW, 0)));
        group.Children.Add(new LineGeometry(new Point(0, 0), new Point(0, cellH)));
        return new DrawingBrush(new GeometryDrawing(null, pen, group))
        {
            TileMode = TileMode.Tile,
            Viewport = new Rect(0, 0, cellW, cellH),
            ViewportUnits = BrushMappingMode.Absolute,
            Viewbox = new Rect(0, 0, cellW, cellH),
            ViewboxUnits = BrushMappingMode.Absolute
        };
    }
}
