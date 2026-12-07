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

/// <summary>
/// 方框的种类。AI 团队拆成了三种方框：Org（AI 团队层级，画布）、OrgProjects（AI 项目表）、OrgDetail（AI 明细）。
/// 后两种存进设置文件时仍写成 "Org"，另加一项 OrgPart（见 Widget.SavedType）：退回不认识它们的旧版本时，设置文件照样读得进去。
/// </summary>
public enum WidgetType { Sticky, Note, Chat, Todo, Workflow, Org, Server, Schedule, OrgProjects, OrgDetail }

/// <summary>
/// 栏目里的一个方框。位置和大小用网格坐标表示（每个栏目是 24 列 × 16 行的网格），
/// 所以窗口变大变小时，方框会跟着等比缩放。
/// </summary>
public class Widget : Observable
{
    string title = "", text = "", agentId = "", aiId = "", workflowInput = "";
    int col, row, w = 8, h = 8;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");

    WidgetType type;
    string orgPart;
    [JsonIgnore] public WidgetType Type { get => type; set { type = value; orgPart = null; } }

    /// <summary>
    /// 设置文件里的 "Type"：AI 项目表、AI 明细也写成 "Org"，是哪一种记在 OrgPart 里。
    /// 读的时候这两项谁先谁后都行；旧版本不认识 OrgPart，会把它们当成普通的 AI 团队方框，不会读坏整个设置文件。
    /// </summary>
    [JsonPropertyName("Type")]
    public WidgetType SavedType
    {
        get => WidgetKinds.IsTeam(type) ? WidgetType.Org : type;
        set { type = value; Resolve(); }
    }

    /// <summary>AI 团队拆出来的方框是哪一种："Projects"（AI 项目表）、"Detail"（AI 明细）；画布和别的方框不写这一项。</summary>
    public string OrgPart
    {
        get => type switch { WidgetType.OrgProjects => "Projects", WidgetType.OrgDetail => "Detail", _ => null };
        set { orgPart = value; Resolve(); }
    }

    void Resolve()
    {
        if (type == WidgetType.Org)
            type = orgPart switch { "Projects" => WidgetType.OrgProjects, "Detail" => WidgetType.OrgDetail, _ => WidgetType.Org };
    }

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
    /// <summary>
    /// 以前的版本里“每个项目一个栏目”，这里记着是哪个项目的。现在项目都在「AI 团队」里切换，
    /// 只为了读旧的设置文件时认出那些栏目（见 Projects.Repair）；读进来以后都是空的。
    /// </summary>
    public string ProjectId { get => projectId; set => projectId = value ?? ""; }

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
    {
        WidgetType.Sticky, WidgetType.Note, WidgetType.Chat, WidgetType.Todo, WidgetType.Workflow,
        WidgetType.OrgProjects, WidgetType.Org, WidgetType.OrgDetail, WidgetType.Server, WidgetType.Schedule
    };

    /// <summary>AI 团队的三种方框（项目表、层级、明细）：显示哪个团队都跟着所在的栏目走。</summary>
    public static bool IsTeam(WidgetType t) => t is WidgetType.Org or WidgetType.OrgProjects or WidgetType.OrgDetail;

    public static string Label(WidgetType t) => t switch
    {
        WidgetType.Sticky => "时间便签",
        WidgetType.Note => "随手记",
        WidgetType.Chat => "AI 聊天",
        WidgetType.Todo => "待办清单",
        WidgetType.Workflow => "工作流",
        WidgetType.Org => "AI 团队层级",
        WidgetType.OrgProjects => "AI 项目表",
        WidgetType.OrgDetail => "AI 明细",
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
        WidgetType.Org => "用方框和连线规划 AI 的上下级；右键方框可以归类、转移、添加、删除",
        WidgetType.OrgProjects => "所有项目一览：新建、挪动、删除项目，选总管、总监和团队规则",
        WidgetType.OrgDetail => "在层级里选中的 AI：职责、上级、所属项目和各项权限",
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
        WidgetType.Org => (13, 14),
        WidgetType.OrgProjects => (5, 14),
        WidgetType.OrgDetail => (6, 14),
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
        WidgetType.Org => (5, 6),
        WidgetType.OrgProjects => (3, 5),
        WidgetType.OrgDetail => (4, 6),
        WidgetType.Server => (10, 8),
        WidgetType.Schedule => (10, 8),
        _ => (3, 2)
    };
}
