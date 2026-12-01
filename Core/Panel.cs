using System.Collections.ObjectModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

// ───────────────────────── 方框（模块）里的数据 ─────────────────────────

public class StickyNote : Observable
{
    string text = "";
    DateTime? due;
    bool done, isDue;

    public string Text { get => text; set => Set(ref text, value); }
    /// <summary>到点提醒的时间；空 = 没有时间的普通便签。</summary>
    public DateTime? Due { get => due; set { Set(ref due, value); Raise(nameof(DueText)); } }
    public bool Done { get => done; set => Set(ref done, value); }
    public DateTime Created { get; set; } = DateTime.Now;

    [JsonIgnore] public bool IsDue { get => isDue; private set => Set(ref isDue, value); }

    [JsonIgnore]
    public string DueText
    {
        get
        {
            if (due is not { } d) return "";
            var days = (d.Date - DateTime.Today).Days;
            var day = days switch { 0 => "今天", 1 => "明天", 2 => "后天", -1 => "昨天", _ => d.ToString("M-d") };
            return $"{day} {d:HH:mm}";
        }
    }

    /// <summary>由时钟每秒调用：到点且没勾掉的便签会高亮。</summary>
    public void Refresh(DateTime now)
    {
        IsDue = due is { } d && d <= now && !done;
        Raise(nameof(DueText));     // 过了零点，“明天”要变成“今天”
    }
}

public class WorkflowStep : Observable
{
    string name = "新步骤", aiId = "", prompt = "", output = "", status = "";
    public string Name { get => name; set => Set(ref name, value); }
    public string AiId { get => aiId; set => Set(ref aiId, value ?? ""); }
    public string Prompt { get => prompt; set => Set(ref prompt, value); }
    public string Output { get => output; set => Set(ref output, value ?? ""); }
    public string Status { get => status; set => Set(ref status, value ?? ""); }
}

public class TodoItem : Observable
{
    string text = "";
    bool done;
    public string Text { get => text; set => Set(ref text, value); }
    public bool Done { get => done; set => Set(ref done, value); }
}

// ───────────────────────── 方框与栏目 ─────────────────────────

public enum WidgetType { Sticky, Note, Chat, Todo, Workflow, Org, Server, Schedule }

/// <summary>
/// 栏目里的一个方框。位置和大小用网格坐标表示（每个栏目是 24 列 × 16 行的网格），
/// 所以窗口变大变小时，方框会跟着等比缩放。
/// </summary>
public class Widget : Observable
{
    string title = "", text = "", agentId = "", aiId = "", workflowInput = "";
    int col, row, w = 8, h = 8;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public WidgetType Type { get; set; }
    public string Title { get => title; set => Set(ref title, value); }

    public int Col { get => col; set => Set(ref col, value); }
    public int Row { get => row; set => Set(ref row, value); }
    public int W { get => w; set => Set(ref w, value); }
    public int H { get => h; set => Set(ref h, value); }

    // 随手记
    public string Text { get => text; set => Set(ref text, value); }
    // AI 聊天：当前选中的主体
    public string AgentId { get => agentId; set => Set(ref agentId, value ?? ""); }

    /// <summary>「服务器」方框：上次看的是哪台服务器。</summary>
    public string ServerId { get; set; } = "";
    // 待办、工作流：默认使用的 AI
    public string AiId { get => aiId; set => Set(ref aiId, value ?? ""); }
    // 工作流
    public string WorkflowInput { get => workflowInput; set => Set(ref workflowInput, value); }

    public ObservableCollection<StickyNote> Stickies { get; set; } = new();
    public ObservableCollection<TodoItem> Todos { get; set; } = new();
    public ObservableCollection<WorkflowStep> Steps { get; set; } = new();
}

public class Section : Observable
{
    string name = "新栏目", icon = "📁";

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value); }
    public string Icon { get => icon; set => Set(ref icon, value); }
    public ObservableCollection<Widget> Widgets { get; set; } = new();

    string projectId = "";
    int depth;
    /// <summary>这个栏目是哪个项目的（空 = 普通栏目）。项目栏目里的 AI 团队方框只显示这个项目的团队，栏目名就是项目名。</summary>
    public string ProjectId { get => projectId; set { Set(ref projectId, value ?? ""); Raise(nameof(IsProject)); } }
    [JsonIgnore] public bool IsProject => projectId.Length > 0;
    /// <summary>左边栏里缩进几层（小项目排在大项目下面）。不保存，每次整理左边栏时算。</summary>
    [JsonIgnore] public int Depth { get => depth; set { Set(ref depth, value); Raise(nameof(IndentWidth)); } }
    [JsonIgnore] public double IndentWidth => Math.Min(depth, 4) * 14;

    // ── 以下字段只用于读取第一版的配置文件，迁移后就不再保存 ──
    [JsonPropertyName("Type")] public string LegacyType { get; set; }
    public string NoteText { get; set; }
    public string WorkflowInput { get; set; }
    public string AiId { get; set; }
    public ObservableCollection<ChatMessage> Messages { get; set; }
    public ObservableCollection<WorkflowStep> Steps { get; set; }
    public ObservableCollection<TodoItem> Todos { get; set; }
}

public static class WidgetKinds
{
    public static readonly WidgetType[] All =
        { WidgetType.Sticky, WidgetType.Note, WidgetType.Chat, WidgetType.Todo, WidgetType.Workflow, WidgetType.Org, WidgetType.Server, WidgetType.Schedule };

    public static string Label(WidgetType t) => t switch
    {
        WidgetType.Sticky => "时间便签",
        WidgetType.Note => "随手记",
        WidgetType.Chat => "AI 聊天",
        WidgetType.Todo => "待办清单",
        WidgetType.Workflow => "工作流",
        WidgetType.Org => "AI 团队层级",
        WidgetType.Server => "服务器",
        WidgetType.Schedule => "定时任务",
        _ => ""
    };

    public static string Describe(WidgetType t) => t switch
    {
        WidgetType.Sticky => "当前时间 + 带提醒时间的小便签",
        WidgetType.Note => "一块随便写的文本区",
        WidgetType.Chat => "选一个 AI 主体聊天，自动调出它的会话",
        WidgetType.Todo => "勾选式待办，可让 AI 把目标拆成任务",
        WidgetType.Workflow => "多个 AI 步骤按顺序自动执行",
        WidgetType.Org => "用方框和连线规划 AI 的上下级与权限",
        WidgetType.Server => "连接服务器：CPU、负载、内存、硬盘用量，浏览和查看文件",
        WidgetType.Schedule => "到点把任务交给指定的 AI 主体去做：一次、每天、每周或每隔一段时间",
        _ => ""
    };

    public static (int w, int h) DefaultSize(WidgetType t) => t switch
    {
        WidgetType.Sticky => (7, 8),
        WidgetType.Note => (7, 8),
        WidgetType.Chat => (12, 12),
        WidgetType.Todo => (8, 10),
        WidgetType.Workflow => (12, 14),
        WidgetType.Org => (18, 14),
        WidgetType.Server => (16, 16),
        WidgetType.Schedule => (14, 14),
        _ => (8, 8)
    };

    public static (int w, int h) MinSize(WidgetType t) => t switch
    {
        WidgetType.Note => (3, 2),
        WidgetType.Sticky => (5, 5),
        WidgetType.Todo => (5, 4),
        WidgetType.Chat => (6, 6),
        WidgetType.Workflow => (8, 6),
        WidgetType.Org => (12, 8),
        WidgetType.Server => (10, 8),
        WidgetType.Schedule => (10, 8),
        _ => (3, 2)
    };
}
