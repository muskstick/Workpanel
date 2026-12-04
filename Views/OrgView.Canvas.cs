using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Input;
using System.Windows.Media;
using Ellipse = System.Windows.Shapes.Ellipse;
using ShapePath = System.Windows.Shapes.Path;     // 项目全局引用了 System.IO，直接写 Path 会有歧义

namespace Workpanel.Views;

public partial class OrgView
{
    // ───────────────────────── 画布 ─────────────────────────

    void Redraw()
    {
        Surface.Children.Clear();
        scene = new Scene(Scope);
        RefreshBanner();
        if (moving == null) FitCanvas();

        foreach (var child in scene.Boxes)
        {
            var parent = scene.ParentIn(child);
            if (parent == null) continue;
            var from = new Point(scene.X(parent) + NodeW / 2, scene.Y(parent) + NodeH);
            var to = new Point(scene.X(child) + NodeW / 2, scene.Y(child));
            // 项目总管和它上级之间的线跟着项目走：画成虚线，在这里断不开
            if (Projects.LedBy(child) is { } led)
            {
                var managed = Curve(from, to, LineColor, 2, hit: true);
                managed.StrokeDashArray = new DoubleCollection { 5, 4 };
                managed.ToolTip = $"「{child.Name}」是项目「{led.Name}」的总管，向「{parent.Name}」汇报。这条线跟着项目走，在团队设置里改项目放在哪里。";
                Surface.Children.Add(managed);
                continue;
            }
            Surface.Children.Add(Curve(from, to, LineColor, 2, hit: false));

            // 再叠一条粗的透明线，鼠标才容易点中
            var hit = Curve(from, to, Brushes.Transparent, 14, hit: true);
            hit.Cursor = Cursors.Hand;
            hit.ToolTip = $"「{parent.Name}」是「{child.Name}」的上级。双击断开。";
            hit.MouseLeftButtonDown += (_, e) =>
            {
                e.Handled = true;
                if (e.ClickCount < 2) return;
                focus.RememberParent(child, null, $"断开「{parent.Name}」和「{child.Name}」");
                child.ParentId = "";
                Store.Audit(child, "用户断开了它和上级的关系", "已生效");
                Tip.Text = $"已断开：「{child.Name}」现在没有上级，直接对你负责。改错了可以点「撤销」。";
                Store.Save();
            };
            Surface.Children.Add(hit);
        }

        if (linking != null)
        {
            var from = new Point(scene.X(linking) + NodeW / 2, scene.Y(linking) + NodeH + Dot / 2);
            var temp = Curve(from, linkEnd, (Brush)FindResource("AccentBrush"), 2, hit: false);
            temp.StrokeDashArray = new DoubleCollection { 4, 3 };
            Surface.Children.Add(temp);
        }

        foreach (var a in Store.Config.Agents) Watch(a);      // 别的团队图上的也要盯着：它挪进这个项目时要重画
        foreach (var a in scene.Boxes)
        {
            Surface.Children.Add(Node(a));
            if (scene.Via(a) == null) Surface.Children.Add(Handle(a));      // 代表小项目的方框不能在这里连上下级
        }
    }

    /// <summary>画布上方那条灰色的说明：这是哪个项目的团队、向谁汇报。最上层没有项目时不显示（和以前一样）。</summary>
    void RefreshBanner()
    {
        GoneText.Visibility = Gone ? Visibility.Visible : Visibility.Collapsed;
        OrgScroll.Visibility = Gone ? Visibility.Hidden : Visibility.Visible;
        NewBtn.IsEnabled = ArrangeBtn.IsEnabled = !Gone;
        var p = Proj;
        if (Scope.Length == 0)
        {
            ScopeBanner.Visibility = Projects.All.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
            ScopeBannerText.Text = "最上层的团队：总监、还没放进项目的主体，以及最上层各个项目的总管（📂，双击打开那个项目的团队，也可以在上面的「当前团队」里切换）。" +
                                   (Projects.Director is { } d ? $"总监是「{d.Name}」。" : "还没有总监（在「AI 项目表」里选）。");
            return;
        }
        if (p == null) { ScopeBanner.Visibility = Visibility.Collapsed; return; }
        var lead = Projects.Lead(p);
        var outer = Projects.OuterBoss(p);
        ScopeBanner.Visibility = Visibility.Visible;
        ScopeBannerText.Text = $"项目「{Projects.PathName(p)}」的团队。" +
            (lead == null ? "还没有总管。" : $"总管「{lead.Name}」向{(outer == null ? "你" : $"「{outer.Name}」")}汇报。") +
            (p.Folder.Length > 0 ? $"项目文件夹：{p.Folder}" : "");
    }

    /// <summary>画布至少 2400×1600；有方框跑到外面时撑大，免得滚动条够不着它。</summary>
    void FitCanvas()
    {
        var boxes = scene.Boxes;
        Surface.Width = Math.Max(Org.CanvasW, boxes.Count == 0 ? 0 : boxes.Max(scene.X) + NodeW + 200);
        Surface.Height = Math.Max(Org.CanvasH, boxes.Count == 0 ? 0 : boxes.Max(scene.Y) + NodeH + Dot + 200);
    }

    static ShapePath Curve(Point from, Point to, Brush stroke, double thickness, bool hit)
    {
        var bend = Math.Max(30, Math.Abs(to.Y - from.Y) / 2);
        var figure = new PathFigure { StartPoint = from, IsFilled = false };
        figure.Segments.Add(new BezierSegment(
            new Point(from.X, from.Y + bend), new Point(to.X, to.Y - bend), to, true));
        var geometry = new PathGeometry();
        geometry.Figures.Add(figure);
        return new ShapePath { Data = geometry, Stroke = stroke, StrokeThickness = thickness, IsHitTestVisible = hit };
    }

    Border Node(Agent a)
    {
        var name = new TextBlock { FontWeight = FontWeights.SemiBold, FontSize = 14, TextTrimming = TextTrimming.CharacterEllipsis };
        name.SetBinding(TextBlock.TextProperty, new Binding(nameof(Agent.Name)) { Source = a });

        var role = new TextBlock
        {
            FontSize = 11, Margin = new Thickness(0, 4, 0, 0), TextTrimming = TextTrimming.CharacterEllipsis,
            Foreground = (Brush)FindResource("SubBrush")
        };
        role.SetBinding(TextBlock.TextProperty, new Binding(nameof(Agent.Role)) { Source = a, TargetNullValue = "", FallbackValue = "" });

        var panel = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        panel.Children.Add(name);
        // 完全放开了的主体在方框上标出来，一眼就能看到哪几个是不问你就动手的；总监、项目总管也标出来
        var badges = new List<TextBlock>();
        var via = scene.Via(a);
        if (Projects.IsDirector(a))
            badges.Add(new TextBlock { Text = "总监", Foreground = (Brush)FindResource("AccentBrush"), ToolTip = "管所有最上层的项目" });
        else if (Projects.LedBy(a) is { } led)
            badges.Add(new TextBlock
            {
                Text = via != null ? "📂 " + led.Name : "总管", Foreground = (Brush)FindResource("AccentBrush"),
                ToolTip = via != null ? $"代表项目「{led.Name}」：双击打开这个项目的团队" : $"项目「{led.Name}」的总管"
            });
        if (OrgFocus.FullText(a) is { Length: > 0 } full)
            badges.Add(new TextBlock { Text = "⚠ 完全放开", Foreground = (Brush)FindResource("DangerBrush"), ToolTip = full });
        if (badges.Count > 0)
        {
            var line = new DockPanel { Margin = new Thickness(0, 4, 0, 0) };
            foreach (var badge in badges)
            {
                badge.FontSize = 11;
                badge.FontWeight = FontWeights.SemiBold;
                badge.Margin = new Thickness(0, 0, 6, 0);
                DockPanel.SetDock(badge, Dock.Left);
                line.Children.Add(badge);
            }
            role.Margin = new Thickness(0);
            line.Children.Add(role);
            panel.Children.Add(line);
        }
        else panel.Children.Add(role);

        var isSelected = a == selected;
        var node = new NodeBox
        {
            Label = a.Name, Pick = () => Select(a), Menu = () => { Select(a); ShowMenu(a); },
            Width = NodeW, Height = NodeH, Padding = new Thickness(12, 6, 12, 6),
            Background = isSelected ? new SolidColorBrush(Color.FromRgb(0xEE, 0xF3, 0xFF)) : Brushes.White,
            BorderBrush = isSelected ? (Brush)FindResource("AccentBrush") : (Brush)FindResource("LineBrush"),
            BorderThickness = new Thickness(isSelected ? 2 : 1.5),
            CornerRadius = new CornerRadius(10),
            Cursor = Cursors.SizeAll,
            Child = panel,
            ToolTip = via != null ? $"代表项目「{via.Name}」：双击打开这个项目的团队；点击选中，按住拖动可以移动位置，右键可以归类、转移、添加、删除"
                : "点击选中，按住拖动可以移动位置；右键可以归类、转移、添加、删除"
        };
        System.Windows.Automation.AutomationProperties.SetAutomationId(node, "Agent_" + a.Id);
        System.Windows.Automation.AutomationProperties.SetHelpText(node, OrgFocus.FullText(a));      // 读屏软件也能读到“完全放开”
        Canvas.SetLeft(node, scene.X(a));
        Canvas.SetTop(node, scene.Y(a));
        Panel.SetZIndex(node, 1);
        node.MouseLeftButtonDown += (_, e) =>
        {
            e.Handled = true;
            // 双击代表小项目的方框：打开那个项目的团队
            if (e.ClickCount == 2 && scene.Via(a) is { } p) { EndDrag(null); var id = p.Id; Dispatcher.BeginInvoke(() => ShowTeam(id)); return; }
            // 先记下拖动状态、拿到鼠标，再选中（选中会重画画布，按下的这个方框会被换成新的）
            downAt = e.GetPosition(Surface);
            dragStarted = false;
            moving = a;
            grabOffset = downAt - new Point(scene.X(a), scene.Y(a));
            Surface.CaptureMouse();
            Select(a);
        };
        // 右键：选中它，弹出操作菜单（归类到项目、转移、添加、删除……见 OrgView.Menu.cs）
        node.MouseRightButtonUp += (_, e) =>
        {
            e.Handled = true;
            if (moving != null || linking != null) return;
            Select(a);
            ShowMenu(a);
        };
        return node;
    }

    /// <summary>
    /// 画布上代表一个主体的方框。除了用鼠标点，也让读屏软件（和自动测试）能把它当成一个按钮“按下”来选中。
    /// </summary>
    sealed class NodeBox : Border
    {
        public string Label = "";
        public Action Pick;
        public Action Menu;
        protected override System.Windows.Automation.Peers.AutomationPeer OnCreateAutomationPeer() => new NodePeer(this);
    }

    /// <summary>读屏软件（和自动测试）：“按下”= 选中；“展开”= 打开右键菜单。</summary>
    sealed class NodePeer : System.Windows.Automation.Peers.FrameworkElementAutomationPeer, System.Windows.Automation.Provider.IInvokeProvider,
        System.Windows.Automation.Provider.IExpandCollapseProvider
    {
        public NodePeer(NodeBox owner) : base(owner) { }
        protected override System.Windows.Automation.Peers.AutomationControlType GetAutomationControlTypeCore() =>
            System.Windows.Automation.Peers.AutomationControlType.Button;
        protected override string GetClassNameCore() => "AgentNode";
        protected override string GetNameCore() => ((NodeBox)Owner).Label;
        protected override bool IsControlElementCore() => true;
        protected override bool IsContentElementCore() => true;
        public override object GetPattern(System.Windows.Automation.Peers.PatternInterface pattern) =>
            pattern is System.Windows.Automation.Peers.PatternInterface.Invoke or System.Windows.Automation.Peers.PatternInterface.ExpandCollapse
                ? this : base.GetPattern(pattern);
        public void Invoke() => Owner.Dispatcher.BeginInvoke(() => ((NodeBox)Owner).Pick?.Invoke());
        public void Expand() => Owner.Dispatcher.BeginInvoke(() => ((NodeBox)Owner).Menu?.Invoke());
        public void Collapse() { }
        public System.Windows.Automation.ExpandCollapseState ExpandCollapseState => System.Windows.Automation.ExpandCollapseState.Collapsed;
    }

    /// <summary>方框下面的蓝色圆点：按住拖到另一个方框上，松开后选谁当谁的上级。圆点挂在方框外面，按方框本身永远是移动。</summary>
    Ellipse Handle(Agent a)
    {
        var dot = new Ellipse
        {
            Width = Dot, Height = Dot,
            Fill = (Brush)FindResource("AccentBrush"), Stroke = Brushes.White, StrokeThickness = 2.5,
            Cursor = Cursors.Cross,
            ToolTip = "按住拖到另一个方框上松开，再选谁当谁的上级"
        };
        Canvas.SetLeft(dot, scene.X(a) + NodeW / 2 - Dot / 2);
        Canvas.SetTop(dot, scene.Y(a) + NodeH - 3);
        Panel.SetZIndex(dot, 2);
        dot.MouseLeftButtonDown += (_, e) =>
        {
            e.Handled = true;
            downAt = linkEnd = e.GetPosition(Surface);
            dragStarted = false;
            linking = a;
            Surface.CaptureMouse();
        };
        return dot;
    }

    void Surface_Down(object sender, MouseButtonEventArgs e) => Select(null);

    /// <summary>在空白处点右键：在这里新建主体、自动排列、新建项目。</summary>
    void Surface_RightUp(object sender, MouseButtonEventArgs e)
    {
        if (moving != null || linking != null || Gone) return;
        e.Handled = true;
        ShowCanvasMenu(e.GetPosition(Surface));
    }

    void Surface_Move(object sender, MouseEventArgs e)
    {
        if (moving == null && linking == null) return;
        // 按钮已经松开了（比如松开时鼠标不在窗口里、被别的窗口抢走了）：当作拖动结束
        if (e.LeftButton != MouseButtonState.Pressed) { EndDrag(null); return; }

        var p = e.GetPosition(Surface);
        if (!dragStarted &&
            Math.Abs(p.X - downAt.X) < SystemParameters.MinimumHorizontalDragDistance &&
            Math.Abs(p.Y - downAt.Y) < SystemParameters.MinimumVerticalDragDistance) return;     // 手抖不算拖
        dragStarted = true;

        if (moving != null)
        {
            // 拖到画布边上时画布跟着变大，可以一直往右、往下拖
            if (p.X - grabOffset.X + NodeW + 80 > Surface.Width) Surface.Width = Math.Max(Surface.Width, Math.Min(Surface.Width + 200, 20000));
            if (p.Y - grabOffset.Y + NodeH + Dot + 80 > Surface.Height) Surface.Height = Math.Max(Surface.Height, Math.Min(Surface.Height + 200, 20000));
            scene.Move(moving, Math.Round(Math.Clamp(p.X - grabOffset.X, 0, Surface.Width - NodeW)),
                Math.Round(Math.Clamp(p.Y - grabOffset.Y, 0, Surface.Height - NodeH - Dot)));
        }
        else linkEnd = p;
        AutoScroll(e);
        Redraw();
    }

    /// <summary>拖到看得见的区域边上时，画布跟着滚动。</summary>
    void AutoScroll(MouseEventArgs e)
    {
        const double edge = 30, step = 20;
        var v = e.GetPosition(OrgScroll);
        if (v.X > OrgScroll.ViewportWidth - edge) OrgScroll.ScrollToHorizontalOffset(OrgScroll.HorizontalOffset + step);
        else if (v.X < edge) OrgScroll.ScrollToHorizontalOffset(OrgScroll.HorizontalOffset - step);
        if (v.Y > OrgScroll.ViewportHeight - edge) OrgScroll.ScrollToVerticalOffset(OrgScroll.VerticalOffset + step);
        else if (v.Y < edge) OrgScroll.ScrollToVerticalOffset(OrgScroll.VerticalOffset - step);
    }

    void Surface_Up(object sender, MouseButtonEventArgs e) => EndDrag(e.GetPosition(Surface));

    /// <summary>
    /// 结束移动或连线。drop：松开的位置；null = 拖动被打断了（鼠标被别的窗口抢走、按钮在窗口外松开）。
    /// 先清掉状态再放开鼠标：放开鼠标会马上触发 LostMouseCapture，再进来时就什么都不做了。
    /// </summary>
    void EndDrag(Point? drop)
    {
        var from = linking;
        var moved = moving;
        var started = dragStarted;
        if (from == null && moved == null) return;
        linking = null;
        moving = null;
        dragStarted = false;
        if (Surface.IsMouseCaptured) Surface.ReleaseMouseCapture();

        if (from != null && drop is Point p)
        {
            var other = AgentAt(p, from);
            if (other != null) AskLink(from, other);
            else if (started) Tip.Text = "连线没有落在别的方框上，什么都没改。要连上下级：按住蓝色圆点，拖到另一个方框上松开。要移动方框：按住方框本身拖。";
            else Tip.Text = "蓝色圆点用来连上下级：按住它，拖到另一个方框上松开，再选谁当上级。";
        }
        Redraw();
        if (moved != null && started) Store.Save();
    }

    Agent AgentAt(Point p, Agent except) =>
        scene.Boxes.LastOrDefault(a => a != except && new Rect(scene.X(a), scene.Y(a), NodeW, NodeH).Contains(p));

    /// <summary>让 boss 当 sub 的上级可不可以；可以返回 null，不行返回原因（不能连成圈，项目之间不能乱连，见 Projects.LinkProblem）。</summary>
    static string LinkProblem(Agent boss, Agent sub) => Projects.LinkProblem(boss, sub);

    /// <summary>
    /// 从 from 的圆点拖到了 other 上：弹出菜单问清楚谁当谁的上级，写明名字，不让方向弄反。
    /// 人一般是从下级往上拖到上级身上，所以“让对方当上级”放在第一项。
    /// </summary>
    void AskLink(Agent from, Agent other)
    {
        var menu = new ContextMenu { Placement = System.Windows.Controls.Primitives.PlacementMode.MousePoint };
        menu.Items.Add(new MenuItem { Header = "要怎么连？", IsEnabled = false });
        void Option(string id, Agent boss, Agent sub)
        {
            var problem = LinkProblem(boss, sub);
            var item = new MenuItem
            {
                Header = $"让「{boss.Name}」当「{sub.Name}」的上级" + (problem == null ? "" : $"（不行：{problem}）"),
                IsEnabled = problem == null
            };
            System.Windows.Automation.AutomationProperties.SetAutomationId(item, id);
            item.Click += (_, _) => ChangeParent(sub, boss);
            menu.Items.Add(item);
        }
        Option("LinkOtherAsBoss", other, from);
        Option("LinkFromAsBoss", from, other);
        menu.Items.Add(new Separator());
        var cancel = new MenuItem { Header = "取消" };
        System.Windows.Automation.AutomationProperties.SetAutomationId(cancel, "LinkCancel");
        menu.Items.Add(cancel);
        menu.PlacementTarget = Surface;
        menu.IsOpen = true;
    }

    /// <summary>让 boss 当 sub 的上级（boss 为 null = 断开）。改之前记下来，可以撤销。</summary>
    void ChangeParent(Agent sub, Agent boss) => Tip.Text = focus.ChangeParent(sub, boss);

    // ───────────────────────── 按住滚轮拖动：移动整个画面 ─────────────────────────

    bool panning;
    Point panFrom;              // 按下滚轮时鼠标在看得见的区域里的位置（不随画面滚动变化）
    double panH, panV;          // 按下时画面滚到的位置

    void Pan_Down(object sender, MouseButtonEventArgs e)
    {
        // 正在拖方框或连线时不打断它
        if (e.ChangedButton != MouseButton.Middle || panning || moving != null || linking != null) return;
        panFrom = e.GetPosition(OrgScroll);
        panH = OrgScroll.HorizontalOffset;
        panV = OrgScroll.VerticalOffset;
        panning = true;
        if (!OrgScroll.CaptureMouse()) { panning = false; return; }
        OrgScroll.Cursor = Cursors.ScrollAll;
        e.Handled = true;
    }

    void Pan_Move(object sender, MouseEventArgs e)
    {
        if (!panning) return;
        // 滚轮已经松开了（比如松开时鼠标在窗口外面）：当作结束
        if (e.MiddleButton != MouseButtonState.Pressed) { EndPan(); return; }
        var p = e.GetPosition(OrgScroll);
        // 画面跟着鼠标走：鼠标往右拖，画面里的东西也往右移
        OrgScroll.ScrollToHorizontalOffset(panH - (p.X - panFrom.X));
        OrgScroll.ScrollToVerticalOffset(panV - (p.Y - panFrom.Y));
        e.Handled = true;
    }

    void Pan_Up(object sender, MouseButtonEventArgs e)
    {
        if (e.ChangedButton != MouseButton.Middle || !panning) return;
        EndPan();
        e.Handled = true;
    }

    // 鼠标被别的窗口抢走（弹出确认框、切换窗口）：结束移动画面。画布自己放开鼠标时这个事件也会冒泡上来，那种不算
    void Pan_LostCapture(object sender, MouseEventArgs e)
    {
        if (e.OriginalSource == OrgScroll) EndPan();
    }

    void EndPan()
    {
        if (!panning) return;
        panning = false;
        OrgScroll.ClearValue(CursorProperty);
        if (OrgScroll.IsMouseCaptured) OrgScroll.ReleaseMouseCapture();
    }
}
