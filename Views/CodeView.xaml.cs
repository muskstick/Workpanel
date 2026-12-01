using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using ICSharpCode.AvalonEdit.Document;
using ICSharpCode.AvalonEdit.Rendering;
using ICSharpCode.AvalonEdit.Search;

namespace Workpanel.Views;

/// <summary>
/// 看代码、改代码的框：按语言上色、显示行号、边看边查语法错误（错的地方画红色波浪线，底下列出来，点一下跳过去）、Ctrl+F 查找、Ctrl+滚轮调字号。
/// 颜色和这些开关来自 Store.Config.CodeEditor，在「代码显示设置」里改，所有打开着的框一起跟着变。
/// </summary>
public partial class CodeView : UserControl
{
    /// <summary>代码显示设置改了（每个打开着的代码框都要重新上色）。</summary>
    public static event Action SettingsChanged;

    public static void RaiseSettingsChanged() => SettingsChanged?.Invoke();

    readonly DispatcherTimer checkTimer = new() { Interval = TimeSpan.FromMilliseconds(450) };
    readonly IssueRenderer renderer = new();
    CodeLanguage language = CodeLanguages.Text;
    CodeEditorSettings own;                 // 预览用：用这一份设置，不跟着全局走
    IReadOnlyDictionary<string, Color> colors = CodeTheme.Resolve(CodeTheme.DefaultPreset, null);
    CancellationTokenSource running;
    int version;                            // 文字或语言每变一次加一：查完时已经变了的结果不要
    CodeCheckResult lastResult = CodeCheckResult.Clean;
    int lastResultVersion = -1;
    bool settingText, lastCheckSetting;
    bool partial;                           // 文字只是文件的开头：不检查
    bool interrupted;                       // 离开界面时还有一次检查没做完（回来要重新查）
    ToolTip hover;

    public CodeView()
    {
        InitializeComponent();
        var options = Editor.Options;
        options.EnableHyperlinks = false;           // 不让 Ctrl+点击 打开网址
        options.EnableEmailHyperlinks = false;
        options.ConvertTabsToSpaces = false;        // 文件里原来是什么就是什么
        options.IndentationSize = 4;
        options.AllowScrollBelowDocument = false;
        options.CutCopyWholeLine = true;
        options.EnableRectangularSelection = true;
        Editor.TextArea.TextView.BackgroundRenderers.Add(renderer);
        var search = SearchPanel.Install(Editor);
        search.Localization = new ChineseSearch();
        Editor.ContextMenu = Menu();

        Editor.TextChanged += (_, _) =>
        {
            if (!settingText) Changed(immediate: false);
            TextChanged?.Invoke(this, EventArgs.Empty);
        };
        // 粘贴、打字让某一行超过了 LongLine：从这时起也不上色（不然每改一下那一行都要卡一阵）
        Editor.Document.Changed += (_, e) =>
        {
            if (settingText || tooLong || e.InsertionLength == 0) return;
            var document = Editor.Document;
            var end = Math.Min(e.Offset + e.InsertionLength, document.TextLength);
            for (var line = document.GetLineByOffset(Math.Min(e.Offset, document.TextLength)); line != null && line.Offset <= end; line = line.NextLine)
            {
                if (line.Length <= LongLine) continue;
                tooLong = true;
                Highlight();
                Show(lastResultVersion == version ? lastResult : null);
                break;
            }
        };
        Editor.TextArea.Caret.PositionChanged += (_, _) => ShowCaret();
        Editor.MouseHover += Hover;
        Editor.MouseHoverStopped += (_, _) => CloseHover();
        Editor.PreviewMouseWheel += Wheel;
        checkTimer.Tick += async (_, _) =>
        {
            checkTimer.Stop();
            await CheckAsync();
        };

        Loaded += (_, _) =>
        {
            SettingsChanged -= Apply;
            SettingsChanged += Apply;
            Apply();
            // 离开的时候检查被打断了：回来重新查，免得一直显示“正在检查”或者旧的结果
            if (interrupted)
            {
                interrupted = false;
                Changed(immediate: true);
            }
        };
        Unloaded += (_, _) =>
        {
            SettingsChanged -= Apply;
            interrupted = checkTimer.IsEnabled || lastResultVersion != version;
            running?.Cancel();
            checkTimer.Stop();
            CloseHover();
        };
        ShowCaret();
    }

    /// <summary>文字改了（用户打字，或者换了一个文件）。</summary>
    public event EventHandler TextChanged;

    /// <summary>Ctrl + 滚轮在预览里改了字号（「配色和显示」里的字号滑块要跟着变）。</summary>
    public event Action FontSizeChanged;

    /// <summary>编辑框本身在界面自动化里的名字（测试用）。</summary>
    public string EditorId
    {
        get => AutomationProperties.GetAutomationId(Editor);
        set => AutomationProperties.SetAutomationId(Editor, value ?? "");
    }

    public string Text
    {
        get => Editor.Text;
        set
        {
            var text = value ?? "";
            var wasLong = tooLong;
            tooLong = LongestLine(text) > LongLine;
            settingText = true;
            try { Editor.Text = text; }      // 换一份文字：撤销记录清空、光标回到开头
            finally { settingText = false; }
            if (tooLong != wasLong) Highlight();
            Editor.ScrollToHome();
            Changed(immediate: true);
        }
    }

    /// <summary>有一行超过这么长（压缩过的 js、css、json 常见）就不上色：上色要把整行过一遍，太长会卡住界面。</summary>
    const int LongLine = 20_000;
    bool tooLong;

    static int LongestLine(string text)
    {
        int longest = 0, start = 0;
        while (start <= text.Length)
        {
            var end = text.IndexOfAny(LineBreaks, start);      // 单独的 \r 编辑器里也算换行
            if (end < 0) end = text.Length;
            longest = Math.Max(longest, end - start);
            start = end + 1;
        }
        return longest;
    }

    static readonly char[] LineBreaks = { '\n', '\r' };

    /// <summary>
    /// 文字只是文件的开头（文件太大，没有全读出来）：不检查语法。查了会在截断的地方报假错（比如 JSON 的括号没关上）。
    /// 要在放文字进去之前设。
    /// </summary>
    public bool Partial
    {
        get => partial;
        set
        {
            if (partial == value) return;
            partial = value;
            Changed(immediate: true);
        }
    }

    public bool IsReadOnly
    {
        get => Editor.IsReadOnly;
        set => Editor.IsReadOnly = value;
    }

    public CodeLanguage Syntax
    {
        get => language;
        set
        {
            var next = value ?? CodeLanguages.Text;
            if (next == language) return;
            language = next;
            Highlight();
            Changed(immediate: true);
        }
    }

    /// <summary>设了这一份，就按它显示（「代码显示设置」里的预览）；null = 跟着全局设置。</summary>
    public CodeEditorSettings PreviewSettings
    {
        get => own;
        set
        {
            own = value;
            Apply();
        }
    }

    CodeEditorSettings Settings => own ?? Store.Config.CodeEditor ?? new CodeEditorSettings();

    public void ScrollToHome() => Editor.ScrollToHome();

    public void FocusText() => Editor.TextArea.Focus();

    /// <summary>
    /// 查 text（null = 现在的文字）的结果：保存之前用，查的就是要存的那一份。
    /// 现在的文字已经查过就直接用那个结果；否则马上查一遍，不会被打字、切换栏目打断（最多等 CodeCheck.Budget）。
    /// 没打开检查、只显示了开头时返回空结果。
    /// </summary>
    public async Task<CodeCheckResult> CheckNowAsync(string text = null)
    {
        text ??= Editor.Text;
        var lang = language;
        if (!Settings.CheckSyntax || lang.Checker == CodeChecker.None || partial) return CodeCheckResult.Clean;
        if (lastResultVersion == version && text == Editor.Text) return lastResult;
        checkTimer.Stop();
        var v = version;
        CheckText.Text = "正在检查语法…";
        CheckText.Foreground = (Brush)FindResource("SubBrush");
        var result = await Task.Run(() => CodeCheck.Run(lang, text));
        // 查的正好是现在显示的文字：顺便画出来
        if (v == version && lang == language && text == Editor.Text)
        {
            running?.Cancel();
            lastResult = result;
            lastResultVersion = v;
            Show(result);
        }
        return result;
    }

    // ───────────────────────── 外观 ─────────────────────────

    static SolidColorBrush Brush(Color c)
    {
        var b = new SolidColorBrush(c);
        b.Freeze();
        return b;
    }

    /// <summary>按设置重新上色、调字号和开关。</summary>
    void Apply()
    {
        var s = Settings;
        colors = CodeTheme.Resolve(s.Theme, s.Colors);
        Editor.FontSize = s.FontSize;
        Editor.ShowLineNumbers = s.LineNumbers;
        Editor.WordWrap = s.WordWrap;
        Editor.Options.HighlightCurrentLine = s.HighlightLine;
        Editor.Background = Brush(colors["Background"]);
        Editor.Foreground = Brush(colors["Text"]);
        Editor.LineNumbersForeground = Brush(colors["LineNumber"]);
        var selection = colors["Selection"];
        Editor.TextArea.SelectionBrush = Brush(Color.FromArgb(0xD0, selection.R, selection.G, selection.B));
        Editor.TextArea.SelectionForeground = null;         // 选中的文字照样保留它的颜色
        Editor.TextArea.SelectionBorder = null;
        Editor.TextArea.SelectionCornerRadius = 0;
        var current = Brush(colors["CurrentLine"]);
        Editor.TextArea.TextView.CurrentLineBackground = current;
        var border = new Pen(current, 1);
        border.Freeze();
        Editor.TextArea.TextView.CurrentLineBorder = border;
        Editor.TextArea.Caret.CaretBrush = Brush(colors["Text"]);
        renderer.ErrorColor = colors["Error"];
        Highlight();
        Status();
        if (s.CheckSyntax != lastCheckSetting)
        {
            lastCheckSetting = s.CheckSyntax;
            Changed(immediate: true);
        }
        else Editor.TextArea.TextView.InvalidateLayer(KnownLayer.Selection);
    }

    void Highlight()
    {
        try { Editor.SyntaxHighlighting = language.Highlight.Length == 0 || tooLong ? null : CodeHighlighting.For(language.Highlight, colors); }
        catch { Editor.SyntaxHighlighting = null; }        // 上色规则坏了也不能让程序出错：不上色就是了
        Status();
    }

    /// <summary>给界面自动化看的：现在是什么语言、哪一套配色（测试用来确认设置生效了）。</summary>
    void Status() =>
        AutomationProperties.SetItemStatus(Editor, $"lang={language.Id};theme={Settings.Theme};bg={CodeTheme.Hex(colors["Background"])};" +
                                                   $"keyword={CodeTheme.Hex(colors["Keyword"])};size={Settings.FontSize};wrap={Settings.WordWrap}");

    void ShowCaret()
    {
        var caret = Editor.TextArea.Caret;
        CaretText.Text = $"第 {caret.Line} 行，第 {caret.Column} 列";
    }

    /// <summary>Ctrl + 滚轮：调字号（记下来，下次打开还是这个大小）。</summary>
    void Wheel(object sender, MouseWheelEventArgs e)
    {
        if ((Keyboard.Modifiers & ModifierKeys.Control) == 0) return;
        e.Handled = true;
        var s = Settings;
        var size = Math.Clamp(s.FontSize + (e.Delta > 0 ? 1 : -1), 8, 40);
        if (size == s.FontSize) return;
        s.FontSize = size;
        if (own != null)
        {
            Apply();
            FontSizeChanged?.Invoke();
            return;
        }
        Store.Save();
        RaiseSettingsChanged();
    }

    ContextMenu Menu()
    {
        var menu = new ContextMenu();
        void Add(string header, ICommand command, string keys)
        {
            menu.Items.Add(new MenuItem { Header = header, Command = command, CommandTarget = Editor.TextArea, InputGestureText = keys });
        }
        Add("撤销", ApplicationCommands.Undo, "Ctrl+Z");
        Add("重做", ApplicationCommands.Redo, "Ctrl+Y");
        menu.Items.Add(new Separator());
        Add("剪切", ApplicationCommands.Cut, "Ctrl+X");
        Add("复制", ApplicationCommands.Copy, "Ctrl+C");
        Add("粘贴", ApplicationCommands.Paste, "Ctrl+V");
        menu.Items.Add(new Separator());
        Add("全选", ApplicationCommands.SelectAll, "Ctrl+A");
        Add("查找", ApplicationCommands.Find, "Ctrl+F");
        return menu;
    }

    // ───────────────────────── 语法检查 ─────────────────────────

    void Changed(bool immediate)
    {
        version++;
        checkTimer.Stop();
        if (!Settings.CheckSyntax || language.Checker == CodeChecker.None || partial)
        {
            running?.Cancel();
            Show(null);
            return;
        }
        if (immediate) _ = CheckAsync();
        else checkTimer.Start();
    }

    async Task CheckAsync()
    {
        var v = version;
        var text = Editor.Text;
        var lang = language;
        if (!Settings.CheckSyntax || lang.Checker == CodeChecker.None || partial) { Show(null); return; }
        running?.Cancel();
        var cancel = new CancellationTokenSource();
        running = cancel;
        if (text.Length > 300_000) { CheckText.Text = "正在检查语法…"; CheckText.Foreground = (Brush)FindResource("SubBrush"); }
        CodeCheckResult result;
        try { result = await Task.Run(() => CodeCheck.Run(lang, text, cancel.Token)); }
        catch { return; }
        if (v != version || cancel.IsCancellationRequested) return;
        lastResult = result;
        lastResultVersion = v;
        Show(result);
    }

    /// <summary>把结果画出来、列出来。result 为 null：没有检查。</summary>
    void Show(CodeCheckResult result)
    {
        var issues = result?.Issues ?? Array.Empty<CodeIssue>();
        renderer.Issues = issues;
        Editor.TextArea.TextView.InvalidateLayer(KnownLayer.Selection);
        IssueList.ItemsSource = issues.Count > 0 ? issues : null;
        IssueList.Visibility = issues.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        CheckText.Foreground = (Brush)FindResource(issues.Count > 0 ? "DangerBrush" : "SubBrush");
        CheckText.Text = Summary(result, issues) + (tooLong && language.Highlight.Length > 0 ? "（有特别长的行，没有上色）" : "");
        CheckText.ToolTip = language.Checker == CodeChecker.None || language.ExactCheck ? null
            : "这种语言没有完整的语法解析，只查括号、引号、缩进、配对的关键字这些最常见的错，查到的是第一处。";
    }

    string Summary(CodeCheckResult result, IReadOnlyList<CodeIssue> issues)
    {
        var name = language.Name;
        if (language.Checker == CodeChecker.None) return language == CodeLanguages.Text ? "纯文字：不检查语法" : $"{name}：这种文件不检查语法";
        if (partial) return $"{name}：文件太大，只显示了开头，没有检查语法";
        if (!Settings.CheckSyntax) return $"{name}：没有检查语法（在「配色和显示」里可以打开）";
        if (result == null) return $"{name}";
        if (issues.Count == 0)
        {
            if (result.Note.Length > 0) return $"{name}：{result.Note}";
            return language.ExactCheck ? $"✔ {name}：没有发现语法错误" : $"✔ {name}：没有发现常见的语法错误（括号、引号、缩进这类）";
        }
        var count = issues.Count > 1 ? $" {issues.Count} 处" : "";
        // 真正的解析器查出来的（Sure）才说“有错”；按括号、缩进推断的只说“可能有错”
        return issues.Any(x => x.Sure) ? $"✖ {name}：有语法错误{count}" : $"⚠ {name}：可能有语法错误{count}";
    }

    void Issue_Selected(object sender, SelectionChangedEventArgs e)
    {
        if (IssueList.SelectedItem is not CodeIssue issue) return;
        var offset = Math.Clamp(issue.Offset, 0, Editor.Document.TextLength);
        Editor.TextArea.Caret.Offset = offset;
        var length = Math.Clamp(issue.Length, 0, Editor.Document.TextLength - offset);
        Editor.Select(offset, length);
        var location = Editor.Document.GetLocation(offset);
        Editor.ScrollTo(location.Line, location.Column);
        Editor.TextArea.Focus();
        // 同一处再点一次也要能跳
        Dispatcher.BeginInvoke(() => IssueList.SelectedItem = null, DispatcherPriority.Background);
    }

    void Hover(object sender, MouseEventArgs e)
    {
        var position = Editor.GetPositionFromPoint(e.GetPosition(Editor));
        if (position == null) return;
        var issue = renderer.Issues.FirstOrDefault(x => x.Line == position.Value.Line);
        if (issue == null) return;
        hover ??= new ToolTip { Placement = System.Windows.Controls.Primitives.PlacementMode.Mouse };
        hover.PlacementTarget = Editor;
        hover.Content = (issue.Sure ? "语法错误：" : "可能有错：") + issue.Message;
        hover.IsOpen = true;
        e.Handled = true;
    }

    void CloseHover()
    {
        if (hover != null) hover.IsOpen = false;
    }

    /// <summary>查找框里的字换成中文。</summary>
    sealed class ChineseSearch : ICSharpCode.AvalonEdit.Search.Localization
    {
        public override string MatchCaseText => "区分大小写";
        public override string MatchWholeWordsText => "全字匹配";
        public override string UseRegexText => "正则表达式";
        public override string FindNextText => "下一个（F3）";
        public override string FindPreviousText => "上一个（Shift+F3）";
        public override string ErrorText => "出错了：";
        public override string NoMatchesFoundText => "没有找到";
    }

    /// <summary>在出错的地方画红色波浪线，出错的那一行淡淡地涂一层红。</summary>
    sealed class IssueRenderer : IBackgroundRenderer
    {
        public IReadOnlyList<CodeIssue> Issues = Array.Empty<CodeIssue>();
        public Color ErrorColor = Colors.Red;

        public KnownLayer Layer => KnownLayer.Selection;

        public void Draw(TextView textView, DrawingContext dc)
        {
            var document = textView.Document;
            if (Issues.Count == 0 || document == null || !textView.VisualLinesValid || textView.VisualLines.Count == 0) return;
            var pen = new Pen(Brush(ErrorColor), 1.2);
            pen.Freeze();
            var tint = Brush(Color.FromArgb(0x24, ErrorColor.R, ErrorColor.G, ErrorColor.B));
            var firstLine = textView.VisualLines[0].FirstDocumentLine.LineNumber;
            var lastLine = textView.VisualLines[^1].LastDocumentLine.LineNumber;
            foreach (var issue in Issues.Take(200))
            {
                var length = document.TextLength;
                var start = Math.Clamp(issue.Offset, 0, length);
                var size = Math.Max(1, issue.Length);
                if (start + size > length) { start = Math.Max(0, length - 1); size = length > 0 ? 1 : 0; }
                var line = document.GetLineByOffset(start);
                if (line.LineNumber < firstLine || line.LineNumber > lastLine) continue;

                var visual = textView.GetVisualLine(line.LineNumber);
                if (visual != null)
                    dc.DrawRectangle(tint, null, new Rect(0, visual.VisualTop - textView.ScrollOffset.Y, Math.Max(textView.ActualWidth, 1), visual.Height));
                if (size == 0) continue;
                foreach (var r in BackgroundGeometryBuilder.GetRectsForSegment(textView, new TextSegment { StartOffset = start, Length = size }))
                    Zigzag(dc, pen, r);
            }
        }

        static void Zigzag(DrawingContext dc, Pen pen, Rect r)
        {
            var left = r.Left;
            var right = Math.Max(r.Right, left + 6);
            var y = r.Bottom - 1;
            var geometry = new StreamGeometry();
            using (var g = geometry.Open())
            {
                g.BeginFigure(new Point(left, y), false, false);
                var up = true;
                for (var x = left + 2; x <= right; x += 2)
                {
                    g.LineTo(new Point(x, up ? y - 2 : y), true, false);
                    up = !up;
                }
            }
            geometry.Freeze();
            dc.DrawGeometry(null, pen, geometry);
        }
    }
}
