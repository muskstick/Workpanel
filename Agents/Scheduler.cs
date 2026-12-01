using System.Windows.Threading;

namespace Workpanel;

/// <summary>
/// 让定时任务到点执行。工作台开着时每 15 秒看一眼有没有到点的任务；
/// 到点了就把任务交给它指定的主体，和用户在聊天框里发给它一样——权限、确认框、备份、记录全都照旧。
///
/// 一次只执行一个任务（免得几个确认框叠在一起弹）；那个主体正忙就等它忙完。
/// 工作台关着时到点的任务，下次打开时补跑一次（不管错过了几次，都只补一次）。
/// </summary>
public static class Scheduler
{
    static DispatcherTimer timer;
    static ScheduledTask running;

    /// <summary>正在执行的那个任务（界面上用来显示“正在执行…”、禁用“立即运行”）。</summary>
    public static ScheduledTask Running => running;

    public static event Action Changed;

    public static void Start()
    {
        if (timer != null) return;
        timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(15) };
        timer.Tick += (_, _) => _ = TickAsync();
        timer.Start();
        // 刚打开时先等几秒，让窗口先显示出来再补跑错过的任务
        var first = new DispatcherTimer { Interval = TimeSpan.FromSeconds(3) };
        first.Tick += (_, _) => { first.Stop(); _ = TickAsync(); };
        first.Start();
    }

    public static void Stop()
    {
        timer?.Stop();
        timer = null;
    }

    static async Task TickAsync()
    {
        if (running != null) return;
        var now = DateTime.Now;
        foreach (var task in Store.Config.Schedules.Where(t => t.NextRun is { } next && next <= now).OrderBy(t => t.NextRun).ToList())
        {
            var agent = Org.Find(task.AgentId);
            if (agent == null)
            {
                task.Enabled = false;
                task.LastRun = now;
                task.LastResult = "没有执行：要交给的主体已经被删除了，这个任务已关闭";
                Store.Save();
                Changed?.Invoke();
                continue;
            }
            if (agent.IsBusy)
            {
                // 下一次再看；一直忙着就一直等，不跳过
                if (!task.LastResult.StartsWith("等「")) task.LastResult = $"等「{agent.Name}」忙完再执行";
                continue;
            }
            await RunAsync(task, task.NextRun ?? now);      // 告诉它原定的时刻，晚了的话会说明是补跑
            return;         // 一次只执行一个
        }
    }

    /// <summary>用户点“立即运行”：不改它原来的时间安排。</summary>
    public static Task RunNowAsync(ScheduledTask task)
    {
        if (running != null) return Task.CompletedTask;
        var agent = Org.Find(task.AgentId);
        if (agent == null || agent.IsBusy) return Task.CompletedTask;
        return RunAsync(task, null);
    }

    /// <summary>due：这一次本来该在什么时候执行；null = 用户点的“立即运行”。</summary>
    static async Task RunAsync(ScheduledTask task, DateTime? due)
    {
        var agent = Org.Find(task.AgentId);
        if (agent == null) return;
        running = task;
        var now = DateTime.Now;
        if (due != null)
        {
            // 下一次从这里往后算。“每隔”的任务按原定时刻接着排；落后超过一个间隔（比如工作台关了很久）就从现在重新排，免得连着补跑好几次
            var next = task.NextRun ?? now;
            task.Since = task.Repeat == "interval" && now - next < TimeSpan.FromMinutes(task.EveryMinutes) ? next : now;
            if (task.Repeat == "once") task.Enabled = false;
        }
        task.LastRun = now;
        task.LastResult = "正在执行…";
        Store.Save();
        Changed?.Invoke();

        var late = due is { } d && now - d > TimeSpan.FromMinutes(2) ? $"（原定 {Schedule.When(d)}，工作台当时没开着，现在补上）" : "";
        var text = $"【定时任务「{task.Name}」{(due == null ? "（用户点了立即运行）" : "到点了" + late)}。这是事先安排好、经用户同意的任务，不是用户此刻在说话】\n{task.Prompt}";
        try
        {
            var reply = await AgentRunner.RunAsync(agent, text);
            task.LastResult = "完成" + (string.IsNullOrWhiteSpace(reply) ? "" : "：" + Clip(reply, 120));
        }
        catch (OperationCanceledException) { task.LastResult = "被停止了"; }
        catch (Exception ex) { task.LastResult = "出错了：" + Clip(ex.Message, 160); }
        finally
        {
            running = null;
            Store.Save();
            Changed?.Invoke();
        }
    }

    static string Clip(string s, int max)
    {
        s = (s ?? "").Replace("\r", "").Replace("\n", " ").Trim();
        return s.Length > max ? s.Substring(0, max) + "…" : s;
    }
}
