using System.Globalization;
using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

/// <summary>
/// 「定时任务」方框：左边列出所有定时任务，右边改选中的那个。任务本身存在 Store.Config.Schedules 里，
/// 所以面板上放几个这种方框，看到的都是同一份。到点执行由 Scheduler 负责。
/// </summary>
public partial class ScheduleView : UserControl
{
    static readonly string[] Repeats = { "once", "daily", "weekly", "interval" };

    ScheduledTask current;      // 右边正在看的那个；新建还没保存时，它还不在列表里
    bool isNew, loading;

    CheckBox[] DayBoxes => new[] { SchedDay0, SchedDay1, SchedDay2, SchedDay3, SchedDay4, SchedDay5, SchedDay6 };

    public ScheduleView(Widget w)
    {
        InitializeComponent();
        SchedList.ItemsSource = Store.Config.Schedules;
        SchedAgentBox.ItemsSource = Store.Config.Agents;
        Loaded += (_, _) =>
        {
            foreach (var t in Store.Config.Schedules) t.Refresh();      // 主体可能改过名
            Scheduler.Changed -= Scheduler_Changed;
            Scheduler.Changed += Scheduler_Changed;
            Store.Config.Schedules.CollectionChanged -= List_CollectionChanged;
            Store.Config.Schedules.CollectionChanged += List_CollectionChanged;
            UpdateCount();
            if (current != null && !isNew && !Store.Config.Schedules.Contains(current)) Show(null);
        };
        Unloaded += (_, _) =>
        {
            Scheduler.Changed -= Scheduler_Changed;
            Store.Config.Schedules.CollectionChanged -= List_CollectionChanged;
        };
        Show(null);
    }

    void List_CollectionChanged(object sender, System.Collections.Specialized.NotifyCollectionChangedEventArgs e)
    {
        UpdateCount();
        // 选中的任务在别处被删掉了（比如 AI 经你同意后删的）
        if (current != null && !isNew && !Store.Config.Schedules.Contains(current)) Show(null);
    }

    void Scheduler_Changed()
    {
        foreach (var t in Store.Config.Schedules) t.Refresh();
        UpdateButtons();
    }

    void UpdateCount()
    {
        var all = Store.Config.Schedules;
        SchedEmpty.Visibility = all.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        SchedCount.Text = all.Count == 0 ? "" : $"共 {all.Count} 个，{all.Count(t => t.Enabled)} 个打开着";
    }

    void UpdateButtons()
    {
        var agent = current == null ? null : Org.Find(current.AgentId);
        SchedRunBtn.IsEnabled = !isNew && current != null && Scheduler.Running == null && agent is { IsBusy: false };
        SchedRunBtn.Content = Scheduler.Running == current && current != null ? "正在执行…" : "立即运行一次";
        SchedDeleteBtn.Visibility = isNew ? Visibility.Collapsed : Visibility.Visible;
        SchedSaveBtn.Content = isNew ? "创建" : "保存";
        if (current != null && !isNew)
            SchedInfo.Text = current.NextText + (current.LastText.Length > 0 ? "\n" + current.LastText : "") +
                             (current.CreatedBy.Length > 0 ? $"\n（由「{current.CreatedBy}」经你同意后创建）" : "");
    }

    void List_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading) return;
        if (SchedList.SelectedItem is ScheduledTask t) Show(t);
    }

    void New_Click(object sender, RoutedEventArgs e)
    {
        var start = DateTime.Now.AddHours(1);
        var agent = Store.Config.Agents.FirstOrDefault(a => Org.Parent(a) == null) ?? Store.Config.Agents.FirstOrDefault();
        loading = true;
        SchedList.SelectedItem = null;
        loading = false;
        Show(new ScheduledTask { Name = "新的定时任务", AgentId = agent?.Id ?? "", At = start.Date.AddHours(start.Hour) }, fresh: true);
        SchedNameBox.Focus();
        SchedNameBox.SelectAll();
    }

    /// <summary>把一个任务显示到右边；null = 什么都没选。</summary>
    void Show(ScheduledTask t, bool fresh = false)
    {
        current = t;
        isNew = fresh;
        SchedForm.Visibility = t == null ? Visibility.Collapsed : Visibility.Visible;
        SchedNoSelection.Visibility = t == null ? Visibility.Visible : Visibility.Collapsed;
        SchedProblem.Visibility = Visibility.Collapsed;
        SchedInfo.Text = fresh ? "填好后点“创建”。" : "";
        if (t == null) return;

        loading = true;
        SchedNameBox.Text = t.Name;
        SchedAgentBox.SelectedItem = Org.Find(t.AgentId);
        SchedPromptBox.Text = t.Prompt;
        SchedRepeatBox.SelectedIndex = Math.Max(0, Array.IndexOf(Repeats, t.Repeat));
        SchedTimeBox.Text = t.Repeat == "once" ? t.At.ToString("yyyy-M-d HH:mm") : t.At.ToString("H:mm");
        foreach (var (box, day) in DayBoxes.Select((b, i) => (b, i))) box.IsChecked = t.Days.Contains(day);
        var hours = t.EveryMinutes % 60 == 0;
        SchedEveryBox.Text = (hours ? t.EveryMinutes / 60 : t.EveryMinutes).ToString();
        SchedUnitBox.SelectedIndex = hours ? 1 : 0;
        SchedEnabledBox.IsChecked = t.Enabled;
        loading = false;
        ShowRepeat();
        UpdateButtons();
    }

    void Repeat_Changed(object sender, SelectionChangedEventArgs e) => ShowRepeat();

    void ShowRepeat()
    {
        if (SchedTimePanel == null) return;
        var repeat = Repeats[Math.Max(0, SchedRepeatBox.SelectedIndex)];
        SchedTimePanel.Visibility = repeat == "interval" ? Visibility.Collapsed : Visibility.Visible;
        SchedDaysPanel.Visibility = repeat == "weekly" ? Visibility.Visible : Visibility.Collapsed;
        SchedEveryPanel.Visibility = repeat == "interval" ? Visibility.Visible : Visibility.Collapsed;
        SchedTimeLabel.Text = repeat == "once" ? "日期和时间（比如：明天 9:00、11-28 14:30、2026-12-1 8:00）" : "几点（比如：9:00、21:30）";
    }

    void Problem(string text)
    {
        SchedProblem.Text = text;
        SchedProblem.Visibility = Visibility.Visible;
    }

    void Save_Click(object sender, RoutedEventArgs e)
    {
        if (current == null) return;
        SchedProblem.Visibility = Visibility.Collapsed;
        var name = SchedNameBox.Text.Trim();
        var prompt = SchedPromptBox.Text.Trim();
        var repeat = Repeats[Math.Max(0, SchedRepeatBox.SelectedIndex)];
        if (name.Length == 0) { Problem("请给它起个名字。"); return; }
        if (SchedAgentBox.SelectedItem is not Agent agent) { Problem("请选择交给哪个主体去做。"); return; }
        if (prompt.Length == 0) { Problem("请写上要它做什么。"); return; }

        var at = current.At;
        var days = new List<int>();
        var every = current.EveryMinutes;
        if (repeat != "interval")
        {
            var parsed = StickyView.ParseTime(SchedTimeBox.Text);
            if (parsed == null) { Problem("这个时间没看懂。可以写：9:00、明天 9:00、11-28 14:30。"); return; }
            if (repeat == "once" && parsed <= DateTime.Now) { Problem($"{parsed:yyyy-M-d HH:mm} 已经过去了，请写一个以后的时间。"); return; }
            at = parsed.Value;
        }
        if (repeat == "weekly")
        {
            days = DayBoxes.Select((b, i) => (b, i)).Where(x => x.b.IsChecked == true).Select(x => x.i).ToList();
            if (days.Count == 0) { Problem("请勾选每周的哪几天。"); return; }
        }
        if (repeat == "interval")
        {
            if (!int.TryParse(SchedEveryBox.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var n) || n < 1)
            { Problem("“每隔”里请填一个正整数。"); return; }
            every = SchedUnitBox.SelectedIndex == 1 ? n * 60 : n;
            if (every < 5) { Problem("最短每隔 5 分钟。"); return; }
            if (every > 60 * 24 * 31) { Problem("间隔太长了，最长 31 天。"); return; }
        }

        var t = current;
        var wasNew = isNew;
        t.Name = name;
        t.AgentId = agent.Id;
        t.Prompt = prompt;
        t.Repeat = repeat;
        t.At = at;
        t.Days = days;
        t.EveryMinutes = every;
        t.Enabled = SchedEnabledBox.IsChecked == true;
        t.Since = DateTime.Now;         // 从现在往后算下一次：改了时间不会马上补跑
        if (isNew)
        {
            Store.Config.Schedules.Add(t);
            isNew = false;
            loading = true;
            SchedList.SelectedItem = t;
            loading = false;
        }
        Store.Audit(agent, $"用户{(wasNew ? "新建" : "修改")}了定时任务「{name}」：{Schedule.Describe(t)}", "已生效");
        Store.Save();
        UpdateCount();
        UpdateButtons();
        SchedInfo.Text = "已保存。" + SchedInfo.Text;
    }

    void Enabled_Changed(object sender, RoutedEventArgs e)
    {
        // 已经建好的任务：打开 / 关闭马上生效；新建的等点“创建”
        if (loading || isNew || current == null) return;
        current.Enabled = SchedEnabledBox.IsChecked == true;
        current.Since = DateTime.Now;
        Store.Save();
        UpdateCount();
        UpdateButtons();
    }

    async void Run_Click(object sender, RoutedEventArgs e)
    {
        if (current == null || isNew) return;
        var agent = Org.Find(current.AgentId);
        if (agent == null) { Problem("它要交给的主体已经被删除了。"); return; }
        if (agent.IsBusy) { Problem($"「{agent.Name}」正在忙，等它做完再试。"); return; }
        var task = Scheduler.RunNowAsync(current);
        UpdateButtons();
        await task;
        UpdateButtons();
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        if (current == null || isNew) return;
        if (MessageBox.Show(Window.GetWindow(this), $"删除定时任务「{current.Name}」吗？", "删除定时任务",
                MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        var t = current;
        Store.Config.Schedules.Remove(t);
        if (Org.Find(t.AgentId) is { } agent) Store.Audit(agent, $"用户删除了定时任务「{t.Name}」", "已生效");
        Store.Save();
        Show(null);
    }
}
