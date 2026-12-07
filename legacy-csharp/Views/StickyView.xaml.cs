using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace Workpanel.Views;

/// <summary>时间便签：上面是当前时间，下面是一条条可以带提醒时间的便签。</summary>
public partial class StickyView : UserControl
{
    static readonly CultureInfo Zh = new("zh-CN");
    static readonly string[] DateFormats =
    {
        "M-d H:mm", "M/d H:mm", "M.d H:mm", "M月d日 H:mm",
        "yyyy-M-d H:mm", "yyyy/M/d H:mm", "yyyy年M月d日 H:mm"
    };

    readonly Widget widget;
    readonly DispatcherTimer timer = new() { Interval = TimeSpan.FromSeconds(1) };

    public StickyView(Widget w)
    {
        InitializeComponent();
        widget = w;
        DataContext = w;
        timer.Tick += (_, _) => Tick();
        Loaded += (_, _) => { Tick(); timer.Start(); };
        Unloaded += (_, _) => timer.Stop();
    }

    void Tick()
    {
        var now = DateTime.Now;
        Clock.Text = now.ToString("HH:mm:ss");
        Date.Text = now.ToString("M月d日 dddd", Zh);
        foreach (var s in widget.Stickies) s.Refresh(now);
    }

    void Box_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) { e.Handled = true; Add(); }
    }

    void Add_Click(object sender, RoutedEventArgs e) => Add();

    void Add()
    {
        var text = ContentBox.Text.Trim();
        if (text.Length == 0) { ContentBox.Focus(); return; }

        DateTime? due = null;
        var timeText = TimeBox.Text.Trim();
        if (timeText.Length > 0)
        {
            due = ParseTime(timeText);
            if (due == null)
            {
                Hint.Text = "这个时间没看懂。可以写：15:30、明天 9:00、11-27 14:00，或者留空。";
                Hint.Visibility = Visibility.Visible;
                TimeBox.Focus();
                return;
            }
        }

        var note = new StickyNote { Text = text, Due = due };
        Insert(widget.Stickies, note);
        note.Refresh(DateTime.Now);
        ContentBox.Clear();
        TimeBox.Clear();
        Hint.Visibility = Visibility.Collapsed;
        Store.Save();
    }

    /// <summary>有时间的排前面并按时间先后，没时间的跟在后面。</summary>
    public static void Insert(System.Collections.ObjectModel.ObservableCollection<StickyNote> list, StickyNote note)
    {
        var index = list.Count;
        if (note.Due is { } due)
        {
            index = 0;
            while (index < list.Count && list[index].Due is { } other && other <= due) index++;
        }
        list.Insert(index, note);
    }

    public static DateTime? ParseTime(string input)
    {
        var text = input.Trim().Replace('：', ':').Replace('点', ':').Replace("分", "");
        if (text.EndsWith(":")) text += "00";

        var day = DateTime.Today;
        var hasDayWord = false;
        foreach (var (word, offset) in new[] { ("今天", 0), ("明天", 1), ("后天", 2) })
            if (text.StartsWith(word))
            {
                day = day.AddDays(offset);
                text = text.Substring(word.Length).Trim();
                hasDayWord = true;
                break;
            }

        // 只有钟点：15:30 / 9:05
        if (TimeSpan.TryParseExact(text, new[] { @"h\:mm", @"hh\:mm" }, CultureInfo.InvariantCulture, out var time) &&
            time < TimeSpan.FromDays(1))
            return day + time;
        if (hasDayWord) return null;

        // 带日期：11-27 14:00 / 2026-11-27 14:00
        if (DateTime.TryParseExact(text, DateFormats, CultureInfo.InvariantCulture, DateTimeStyles.AllowWhiteSpaces, out var full))
            return full;
        return null;
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        if ((sender as FrameworkElement)?.DataContext is StickyNote note)
        {
            widget.Stickies.Remove(note);
            Store.Save();
        }
    }
}
