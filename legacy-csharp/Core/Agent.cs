using System.Collections.ObjectModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

// ───────────────────────── AI 主体（有会话、有上下级、有权限） ─────────────────────────

public class ChatMessage : Observable
{
    string content = "", thinking = "";
    bool isError, thinkingOpen;

    /// <summary>user / assistant / tool（tool 是“它做了什么”的记录，只给人看，不发回给模型）。</summary>
    public string Role { get; set; } = "user";
    /// <summary>user 消息是谁说的：空 = 用户本人；否则是把任务交下来的上级主体的名字。</summary>
    public string From { get; set; } = "";
    public string AiName { get; set; } = "";
    public DateTime Time { get; set; } = DateTime.Now;
    public string Content { get => content; set { Set(ref content, value ?? ""); Raise(nameof(HasContent)); } }
    public bool IsError { get => isError; set => Set(ref isError, value); }

    /// <summary>
    /// 用户在它干活时插的话、但没送到（这一轮先结束了）。界面上照样显示，以后的轮次不再当成用户说过的话交给模型，
    /// 免得用户照提示重新发送后它收到两遍。只在为 true 时写进设置文件。
    /// </summary>
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)]
    public bool NotSent { get; set; }

    /// <summary>
    /// 模型在回答之前的思考过程（有的模型会给，有的不给）。只给用户本人看：
    /// 不会放回对话历史发给模型，别的主体查看这个会话时也看不到。没有时存为 null，不占配置文件的地方。
    /// </summary>
    public string Thinking
    {
        get => thinking.Length == 0 ? null : thinking;
        set { Set(ref thinking, value ?? ""); Raise(nameof(ShowThinking)); }
    }

    /// <summary>思考过程那一块现在是不是展开着（生成时展开，开始回答后收起）。不保存。</summary>
    [JsonIgnore] public bool ThinkingOpen { get => thinkingOpen; set => Set(ref thinkingOpen, value); }

    /// <summary>界面上要不要显示“思考过程”这一块：有内容，而且用户没有把这个功能关掉。</summary>
    [JsonIgnore] public bool ShowThinking => thinking.Length > 0 && Store.Config.ShowThinking;

    /// <summary>有没有正文。只有思考、还没开始回答时，正文那一块先不显示。</summary>
    [JsonIgnore] public bool HasContent => content.Length > 0;

    /// <summary>用户切换了“显示思考过程”的开关后，让界面重新判断这条消息要不要显示那一块。</summary>
    public void RefreshThinking() => Raise(nameof(ShowThinking));

    /// <summary>收到一段思考内容。用户关掉了显示时不收集（也就不会存下来）。</summary>
    public void AddThinking(string piece)
    {
        if (string.IsNullOrEmpty(piece) || !Store.Config.ShowThinking) return;
        Thinking = thinking + piece;
        if (content.Length == 0) ThinkingOpen = true;       // 还没开始回答：展开着，让人看到它在想什么
    }
}

/// <summary>AI 能对电脑上的文件做什么。级别越往后权限越大。</summary>
public enum CodeAccess
{
    None,           // 不能碰任何文件
    ReadOnly,       // 只能看
    WriteConfirm,   // 能改，但每次修改都要用户点“允许”
    WriteAuto       // 能改，直接生效（仍会自动备份）
}

public class Agent : Observable
{
    string name = "新主体", role = "", aiId = "", parentId = "", workDir = "", projectId = "";
    double x, y;
    CodeAccess codeAccess;
    bool allowCommands, fullLocal, panelAccess, canCreateSubordinates, isBusy;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value); }
    /// <summary>职责说明：这个主体负责什么、该怎么做事。</summary>
    public string Role { get => role; set => Set(ref role, value ?? ""); }
    /// <summary>由哪个已绑定的 AI 驱动；空 = 跟随默认 AI。</summary>
    public string AiId { get => aiId; set => Set(ref aiId, value ?? ""); }
    /// <summary>上级主体；空 = 没有上级，直接对用户负责。</summary>
    public string ParentId { get => parentId; set => Set(ref parentId, value ?? ""); }
    /// <summary>
    /// 属于哪个项目；空 = 最上层（总监，和还没放进项目的主体）。项目的总管属于它自己的项目。
    /// 只由用户在界面上改（见 Projects）：AI 的工具碰不到。
    /// </summary>
    public string ProjectId { get => projectId; set => Set(ref projectId, value ?? ""); }

    // 在层级画布上的位置
    public double X { get => x; set => Set(ref x, value); }
    public double Y { get => y; set => Set(ref y, value); }

    /// <summary>用户额外授权它查看的其他主体的会话（上下级关系之外的例外）。</summary>
    public List<string> ExtraViewIds { get; set; } = new();

    /// <summary>用户允许它使用的 MCP 服务。默认一个都不允许。</summary>
    public List<string> McpServerIds { get; set; } = new();

    /// <summary>分配给这个主体的服务器，以及各自的权限。没有列在这里的服务器它完全不能碰。</summary>
    public List<ServerGrant> Servers { get; set; } = new();

    /// <summary>由外部智能体驱动时，对方那边的会话编号（重启后靠它接着聊），以及它属于哪个 AI 接入。</summary>
    public string AcpSessionId { get; set; } = "";
    public string AcpSessionAi { get; set; } = "";

    /// <summary>用户在下拉框里选的文件权限。真正生效的是 <see cref="Files"/>（打开了“完全放开”时按最高一档算）。</summary>
    public CodeAccess CodeAccess { get => codeAccess; set { Set(ref codeAccess, value); Raise(nameof(Files)); } }
    /// <summary>它能读写的唯一文件夹。留空 = 即使开了权限也碰不到任何文件。</summary>
    public string WorkDir { get => workDir; set => Set(ref workDir, value ?? ""); }
    /// <summary>
    /// 工作目录是新建它时按项目文件夹自动填的（用户自己选、改过之后就不是了）。外部智能体（ACP）不用这样的工作目录，
    /// 仍在专属文件夹里干活：对它来说工作目录就等于能碰的地方，不看文件权限，所以要用户自己选过才算。只在为 true 时写进设置文件。
    /// </summary>
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)]
    public bool WorkDirFromProject { get; set; }
    /// <summary>用户勾的“允许它请求运行命令”（每一条都要确认）。真正生效的是 <see cref="Commands"/>。</summary>
    public bool AllowCommands { get => allowCommands; set { Set(ref allowCommands, value); Raise(nameof(Commands)); } }

    /// <summary>
    /// 本机完全放开：工作目录里的文件直接改（仍会自动备份），命令直接运行，都不再弹确认框。默认关，只能由用户在「AI 团队」里打开。
    /// 打开时不改动上面两项的值，关掉后就回到原来的设置。工作目录、禁区、密钥类文件的限制照旧（命令本身不受工作目录限制，这一点和以前一样）。
    /// </summary>
    public bool FullLocal { get => fullLocal; set { Set(ref fullLocal, value); Raise(nameof(Files)); Raise(nameof(Commands)); } }

    /// <summary>实际生效的文件权限：完全放开时就是“可以直接修改”。</summary>
    [JsonIgnore] public CodeAccess Files => fullLocal ? CodeAccess.WriteAuto : codeAccess;
    /// <summary>实际上能不能运行命令。</summary>
    [JsonIgnore] public bool Commands => fullLocal || allowCommands;
    /// <summary>命令直接运行、不逐条确认（只有完全放开时）。</summary>
    [JsonIgnore] public bool CommandsUnconfirmed => fullLocal;

    /// <summary>
    /// 是否可以查看和修改面板上的内容：便签、随手记、待办、工作流的步骤、栏目和方框的布局、服务器的名称和地址。默认不可以。
    /// 打开后每一次修改仍然要用户确认。主体的权限、密码密钥、AI 接入、别人的会话永远不在其中（见 PanelTools）。
    /// </summary>
    public bool PanelAccess { get => panelAccess; set => Set(ref panelAccess, value); }

    /// <summary>
    /// 是否可以申请新建自己的直接下级。默认不可以。打开后每次新建都要用户确认；
    /// 新下级一开始没有任何权限（只能对话），权限只能由用户在「AI 团队」里给。
    /// </summary>
    public bool CanCreateSubordinates { get => canCreateSubordinates; set => Set(ref canCreateSubordinates, value); }

    /// <summary>这个主体自己的会话。</summary>
    public ObservableCollection<ChatMessage> Messages { get; set; } = new();

    [JsonIgnore] public bool IsBusy { get => isBusy; set => Set(ref isBusy, value); }
}

/// <summary>
/// 项目：一个独立的 AI 团队。一位总管（LeadId）带着成员（成员的 ProjectId 就是这个项目）。
/// 项目可以放在大项目里面（ParentProjectId）：它的总管向大项目的总管汇报；最上层的项目由总监管。
/// 结构只能由用户在界面上改，见 Projects。
/// </summary>
public class Project : Observable
{
    string name = "新项目", folder = "", leadId = "", parentProjectId = "";
    double x, y;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value ?? ""); }
    /// <summary>项目文件夹：在这个项目里新建主体时，工作目录默认填它（还能改；不会因此多给任何权限）。</summary>
    public string Folder { get => folder; set => Set(ref folder, value ?? ""); }
    public string LeadId { get => leadId; set => Set(ref leadId, value ?? ""); }
    /// <summary>放在哪个大项目里；空 = 最上层（由总监管）。</summary>
    public string ParentProjectId { get => parentProjectId; set => Set(ref parentProjectId, value ?? ""); }
    /// <summary>代表这个项目的方框（它的总管）在上一层团队图上的位置。在项目自己的团队图上，总管用它自己的位置。</summary>
    public double X { get => x; set => Set(ref x, value); }
    public double Y { get => y; set => Set(ref y, value); }
}
