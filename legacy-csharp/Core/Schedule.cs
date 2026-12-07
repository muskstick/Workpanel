using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

/// <summary>
/// 一个定时任务：到点把 Prompt 交给 AgentId 那个主体去做，和用户在聊天框里发给它一样（权限、确认框都照旧）。
/// Repeat："once" 只一次（At 是那个时刻）；"daily" 每天（At 只看几点几分）；"weekly" 每周的 Days 这几天（同上）；
/// "interval" 每隔 EveryMinutes 分钟。只在工作台开着时运行；关着时错过的，下次打开补跑一次。
/// </summary>
public class ScheduledTask : Observable
{
    string name = "新的定时任务", agentId = "", prompt = "", repeat = "daily", lastResult = "", createdBy = "";
    DateTime at = DateTime.Today.AddHours(9), since = DateTime.Now;
    DateTime? lastRun;
    int everyMinutes = 60;
    bool enabled = true;
    List<int> days = new();

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set { Set(ref name, value ?? ""); Raise(nameof(Summary)); } }
    public string AgentId { get => agentId; set { Set(ref agentId, value ?? ""); Raise(nameof(Summary)); } }
    public string Prompt { get => prompt; set => Set(ref prompt, value ?? ""); }
    public string Repeat { get => repeat; set { Set(ref repeat, value ?? "daily"); Changed(); } }
    public DateTime At { get => at; set { Set(ref at, value); Changed(); } }
    /// <summary>每周的哪几天：0 = 星期日，1 = 星期一 …… 6 = 星期六。</summary>
    public List<int> Days { get => days; set { days = value ?? new(); Changed(); } }
    public int EveryMinutes { get => everyMinutes; set { Set(ref everyMinutes, Math.Max(5, value)); Changed(); } }
    public bool Enabled { get => enabled; set { Set(ref enabled, value); Changed(); } }
    /// <summary>从这个时刻之后开始算下一次（新建、修改、打开、刚执行过时都会更新），所以改时间不会让它马上补跑。</summary>
    public DateTime Since { get => since; set { Set(ref since, value); Changed(); } }
    public DateTime? LastRun { get => lastRun; set { Set(ref lastRun, value); Raise(nameof(LastText)); } }
    public string LastResult { get => lastResult; set { Set(ref lastResult, value ?? ""); Raise(nameof(LastText)); } }
    /// <summary>谁建的：空 = 用户自己；否则是经用户同意后建它的那个主体的名字。</summary>
    public string CreatedBy { get => createdBy; set => Set(ref createdBy, value ?? ""); }

    void Changed()
    {
        Raise(nameof(NextRun));
        Raise(nameof(NextText));
        Raise(nameof(Summary));
    }

    /// <summary>下一次什么时候执行；不会再执行了（关掉了、只一次的已经执行过）时为 null。</summary>
    [JsonIgnore] public DateTime? NextRun => enabled ? Schedule.NextAfter(this, since) : null;

    [JsonIgnore] public string NextText => NextRun is { } next ? "下次：" + Schedule.When(next) : enabled ? "不会再执行" : "已关闭";

    [JsonIgnore] public string LastText => lastRun is { } last ? $"上次 {Schedule.When(last)}：{lastResult}" : lastResult;

    [JsonIgnore]
    public string Summary => $"{Schedule.Describe(this)} · 交给「{Org.Find(agentId)?.Name ?? "（主体已删除）"}」";

    /// <summary>界面上有东西变了（主体改名之类）：重新显示。</summary>
    public void Refresh() { Changed(); Raise(nameof(LastText)); }
}

/// <summary>定时任务的时间计算。</summary>
public static class Schedule
{
    static readonly string[] DayNames = { "日", "一", "二", "三", "四", "五", "六" };

    public static string When(DateTime t)
    {
        var days = (t.Date - DateTime.Today).Days;
        var day = days switch { 0 => "今天", 1 => "明天", 2 => "后天", -1 => "昨天", _ => t.ToString(t.Year == DateTime.Today.Year ? "M-d" : "yyyy-M-d") };
        return $"{day} {t:HH:mm}";
    }

    public static string Describe(ScheduledTask t) => t.Repeat switch
    {
        "once" => $"只一次，{t.At:yyyy-M-d HH:mm}",
        "weekly" => $"每周{string.Join("、", t.Days.Where(d => d is >= 0 and <= 6).Distinct().OrderBy(d => d == 0 ? 7 : d).Select(d => DayNames[d]))} {t.At:HH:mm}",
        "interval" => t.EveryMinutes % 60 == 0 ? $"每隔 {t.EveryMinutes / 60} 小时" : $"每隔 {t.EveryMinutes} 分钟",
        _ => $"每天 {t.At:HH:mm}"
    };

    /// <summary>在 after 之后的下一次。</summary>
    public static DateTime? NextAfter(ScheduledTask t, DateTime after)
    {
        var time = t.At.TimeOfDay;
        switch (t.Repeat)
        {
            case "once":
                return t.At > after ? t.At : null;      // 执行时 Since 会挪到执行的时刻，所以执行过就不会再来
            case "interval":
                return after.AddMinutes(Math.Max(5, t.EveryMinutes));
            case "weekly":
                var days = t.Days.Where(x => x is >= 0 and <= 6).ToHashSet();
                if (days.Count == 0) return null;
                for (var i = 0; i <= 7; i++)
                {
                    var candidate = after.Date.AddDays(i) + time;
                    if (candidate > after && days.Contains((int)candidate.DayOfWeek)) return candidate;
                }
                return null;
            default:
                var today = after.Date + time;
                return today > after ? today : today.AddDays(1);
        }
    }
}
