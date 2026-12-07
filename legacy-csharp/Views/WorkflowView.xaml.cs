using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

public partial class WorkflowView : UserControl
{
    readonly Widget widget;
    CancellationTokenSource cts;

    public WorkflowView(Widget w)
    {
        InitializeComponent();
        widget = w;
        DataContext = w;
        Scroll.PreviewMouseWheel += (_, e) =>
        {
            Scroll.ScrollToVerticalOffset(Scroll.VerticalOffset - e.Delta);
            e.Handled = true;
        };
    }

    static WorkflowStep StepOf(object sender) => (sender as FrameworkElement)?.DataContext as WorkflowStep;

    void AddStep_Click(object sender, RoutedEventArgs e)
    {
        widget.Steps.Add(new WorkflowStep
        {
            Name = $"第 {widget.Steps.Count + 1} 步",
            Prompt = widget.Steps.Count == 0 ? "请处理下面的内容：\n\n{{input}}" : "请继续处理上一步的结果：\n\n{{prev}}"
        });
        Scroll.ScrollToEnd();
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        if (cts == null && StepOf(sender) is { } step) widget.Steps.Remove(step);
    }

    void Up_Click(object sender, RoutedEventArgs e) => Move(StepOf(sender), -1);
    void Down_Click(object sender, RoutedEventArgs e) => Move(StepOf(sender), 1);

    void Move(WorkflowStep step, int offset)
    {
        if (step == null || cts != null) return;
        var from = widget.Steps.IndexOf(step);
        var to = from + offset;
        if (from < 0 || to < 0 || to >= widget.Steps.Count) return;
        widget.Steps.Move(from, to);
    }

    async void Run_Click(object sender, RoutedEventArgs e)
    {
        if (cts != null) { cts.Cancel(); return; }
        if (widget.Steps.Count == 0)
        {
            Status.Text = "先添加至少一个步骤。";
            return;
        }

        cts = new CancellationTokenSource();
        RunBtn.Content = "■  停止";
        foreach (var s in widget.Steps) { s.Output = ""; s.Status = "等待中"; }

        var input = widget.WorkflowInput ?? "";
        var prev = input;
        WorkflowStep running = null;
        var steps = widget.Steps.ToList();

        try
        {
            for (var i = 0; i < steps.Count; i++)
            {
                var step = running = steps[i];
                var ai = Store.FindAi(step.AiId)
                    ?? throw new InvalidOperationException("还没有可用的 AI，请先到「设置」中绑定。");

                Status.Text = $"正在执行第 {i + 1} / {steps.Count} 步…";
                step.Status = $"运行中 · {ai.Name}";

                var prompt = step.Prompt ?? "";
                var usesPlaceholder = prompt.Contains("{{input}}") || prompt.Contains("{{prev}}");
                prompt = prompt.Replace("{{input}}", input).Replace("{{prev}}", prev);
                // 没写占位符时，默认把上一步的结果接在提示词后面。
                if (!usesPlaceholder && prev.Length > 0) prompt += "\n\n" + prev;

                prev = await AiClient.SendAsync(ai, new[] { new ChatTurn("user", prompt) },
                    delta => step.Output += delta, cts.Token);

                step.Status = $"已完成 · {ai.Name}";
            }
            Status.Text = "全部步骤已完成。";
        }
        catch (OperationCanceledException)
        {
            if (running != null) running.Status = "已停止";
            Status.Text = "已停止。";
        }
        catch (Exception ex)
        {
            if (running != null) running.Status = "出错了：" + ex.Message;
            Status.Text = "运行中断，请查看出错的步骤。";
        }
        finally
        {
            foreach (var s in steps.Where(s => s.Status == "等待中")) s.Status = "未执行";
            cts.Dispose();
            cts = null;
            RunBtn.Content = "▶  运行工作流";
            Store.Save();
        }
    }
}
