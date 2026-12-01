using System.ComponentModel;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace Workpanel.Views;

public partial class TodoView : UserControl
{
    readonly Widget widget;
    CancellationTokenSource cts;

    public TodoView(Widget w)
    {
        InitializeComponent();
        widget = w;
        DataContext = w;

        foreach (var item in widget.Todos) item.PropertyChanged += Item_Changed;
        widget.Todos.CollectionChanged += (_, e) =>
        {
            if (e.NewItems != null)
                foreach (TodoItem item in e.NewItems) item.PropertyChanged += Item_Changed;
            UpdateCount();
        };
        UpdateCount();
    }

    void Item_Changed(object sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == nameof(TodoItem.Done)) UpdateCount();
    }

    void UpdateCount()
    {
        if (cts != null) return;
        var total = widget.Todos.Count;
        var left = widget.Todos.Count(t => !t.Done);
        Status.Text = total == 0 ? "还没有待办。" : $"共 {total} 条，剩余 {left} 条未完成";
    }

    void Input_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter) { e.Handled = true; Add(); }
    }

    void Add_Click(object sender, RoutedEventArgs e) => Add();

    void Add()
    {
        var text = Input.Text.Trim();
        if (text.Length == 0) return;
        widget.Todos.Add(new TodoItem { Text = text });
        Input.Clear();
        Store.Save();
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        if ((sender as FrameworkElement)?.DataContext is TodoItem item) widget.Todos.Remove(item);
    }

    void ClearDone_Click(object sender, RoutedEventArgs e)
    {
        foreach (var item in widget.Todos.Where(t => t.Done).ToList()) widget.Todos.Remove(item);
        Store.Save();
    }

    async void Split_Click(object sender, RoutedEventArgs e)
    {
        if (cts != null) { cts.Cancel(); return; }

        var goal = Input.Text.Trim();
        if (goal.Length == 0)
        {
            Status.Text = "先在输入框里写下要拆解的目标。";
            Input.Focus();
            return;
        }

        var ai = Store.FindAi(widget.AiId);
        cts = new CancellationTokenSource();
        AiBtn.Content = "停止";
        Status.Text = ai == null ? "" : $"{ai.Name} 正在拆解…";
        try
        {
            var prompt = "请把下面的目标拆解成 3 到 8 条具体、可以直接动手做的待办事项。\n" +
                         "每行只写一条，不要编号、不要符号前缀、不要任何额外说明。\n\n目标：" + goal;
            var reply = await AiClient.SendAsync(ai, new[] { new ChatTurn("user", prompt) }, null, cts.Token);

            var lines = reply.Split('\n')
                .Select(l => l.Trim().TrimStart('-', '*', '•', '·', ' ', '\t'))
                .Select(l => Regex.Replace(l, @"^\d+[\.、\)）]\s*", ""))
                .Where(l => l.Length > 0)
                .ToList();

            foreach (var line in lines) widget.Todos.Add(new TodoItem { Text = line });
            Input.Clear();
            cts.Dispose();
            cts = null;
            Status.Text = $"已添加 {lines.Count} 条由 {ai.Name} 拆解的待办。";
        }
        catch (OperationCanceledException) { Status.Text = "已停止。"; }
        catch (Exception ex) { Status.Text = "出错了：" + ex.Message; }
        finally
        {
            cts?.Dispose();
            cts = null;
            AiBtn.Content = "让 AI 拆解成任务";
            Store.Save();
        }
    }
}
