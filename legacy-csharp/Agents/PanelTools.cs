using System.Text;
using Workpanel.Views;

namespace Workpanel;

/// <summary>
/// 让 AI 主体查看和修改面板上的内容。只有用户在「AI 团队」里给它打开了“修改面板的权限”才有这些工具。
///
/// 能碰的只有这些：便签、随手记、待办、工作流的步骤、栏目和方框的布局，以及服务器的名称、地址、端口、用户名、起始目录。
/// 每一次修改都先弹确认框（没有“本轮都允许”），改之前整份面板数据先备份一份。
///
/// 这里没有、以后也不要加的：改任何主体的权限（包括它自己的）、看或改密码和密钥、改 AI 接入、读别的主体的会话。
/// 道理很简单：权限本身就存在面板数据里，AI 要是能改权限，用户设的其他限制就都不算数了。
/// </summary>
public static partial class PanelTools
{
    const int Cols = BoardView.Cols, Rows = BoardView.Rows;
    const int MaxText = 20000;
    const string Denied = "用户拒绝了这次修改。请不要重试，先问问用户想怎么做。";

    // 这些参数名一出现就拒绝：登录信息只能由用户自己填，免得模型以为“改成功了”
    static readonly string[] SecretArgs =
        { "password", "pass", "passwd", "key", "key_path", "private_key", "passphrase", "host_key", "hostkey", "fingerprint", "auth", "token", "secret" };

    public static bool IsPanelTool(string name) => name != null && name.StartsWith("panel_");

    // ───────────────────────── 工具清单 ─────────────────────────

    public static List<ToolDef> For(Agent a)
    {
        var tools = new List<ToolDef>();
        if (!a.PanelAccess) return tools;

        var widget = AgentTools.P("widget", "string", "方框的编号（panel_overview 里 # 后面那几位）或标题。面板上这种方框只有一个时可以不填", false);
        var index = AgentTools.P("index", "integer", "第几条（从 1 开始，顺序以 panel_read 列出的为准）", false);

        tools.Add(AgentTools.Def("panel_overview",
            "查看工作台面板上有什么：有哪些栏目，每个栏目里有哪些方框（编号、位置、大小、内容概况），以及已添加的服务器。"));
        tools.Add(AgentTools.Def("panel_read", "读取面板上一个方框的完整内容：随手记的文字、便签、待办、工作流的步骤。", widget));
        tools.Add(AgentTools.Def("panel_note", "修改一个“随手记”方框里的文字。用户会先看到改动并决定是否允许。",
            widget,
            AgentTools.P("text", "string", "新的文字", true),
            AgentTools.P("mode", "string", "replace = 整个替换（默认）；append = 接在原来的后面", false)));
        tools.Add(AgentTools.Def("panel_sticky", "在一个“时间便签”方框里加、改、删便签，或者勾上、取消勾选。用户会先确认。",
            AgentTools.P("action", "string", "add = 加一条；edit = 改一条；remove = 删一条；done = 勾上；undone = 取消勾选", true),
            widget, index,
            AgentTools.P("text", "string", "便签的内容（add 必填，edit 可选）", false),
            AgentTools.P("time", "string", "提醒时间，比如 15:30、明天 9:00、11-27 14:00；不要时间就不填。edit 时填 none 表示去掉时间", false)));
        tools.Add(AgentTools.Def("panel_todo", "在一个“待办清单”方框里加、改、删待办，或者勾上、取消勾选。用户会先确认。",
            AgentTools.P("action", "string", "add = 添加（text 里一行一条，可以一次加多条）；edit = 改一条；remove = 删一条；done = 勾上；undone = 取消勾选", true),
            widget, index,
            AgentTools.P("text", "string", "待办的内容（add、edit 必填）", false)));
        tools.Add(AgentTools.Def("panel_workflow", "修改一个“工作流”方框：加、改、删步骤，或者改它的输入内容。用户会先确认。",
            AgentTools.P("action", "string", "add_step = 加一个步骤；edit_step = 改一个步骤；remove_step = 删一个步骤；set_input = 改工作流的输入内容", true),
            widget, index,
            AgentTools.P("name", "string", "步骤的名称", false),
            AgentTools.P("prompt", "string", "步骤的提示词。里面可以写 {{input}}（工作流的输入）和 {{prev}}（上一步的结果）", false),
            AgentTools.P("input", "string", "工作流的输入内容（set_input 用）", false)));
        tools.Add(AgentTools.Def("panel_layout",
            $"调整栏目和方框的布局。每个栏目是 {Cols} 列 × {Rows} 行的网格，方框的位置和大小都用格子数。用户会先确认；删除栏目或方框会连里面的内容一起删。",
            AgentTools.P("action", "string",
                "add_section = 新建栏目；rename_section = 给栏目改名或换图标；remove_section = 删除栏目；" +
                "add_widget = 在栏目里加一个方框；rename_widget = 给方框改标题；move_widget = 移动方框、改大小，或挪到另一个栏目；remove_widget = 删除方框", true),
            AgentTools.P("section", "string", "栏目的名称或序号（从 1 开始）", false),
            widget,
            AgentTools.P("name", "string", "新的名称或标题", false),
            AgentTools.P("icon", "string", "栏目的图标（一个表情符号）", false),
            AgentTools.P("type", "string", "方框的种类（add_widget 用）：sticky 时间便签、note 随手记、todo 待办清单、workflow 工作流、chat AI 聊天、projects AI 项目表、team AI 团队层级、details AI 明细、server 服务器、schedule 定时任务", false),
            AgentTools.P("col", "integer", $"左边从第几列开始（0 到 {Cols - 1}）", false),
            AgentTools.P("row", "integer", $"上边从第几行开始（0 到 {Rows - 1}）", false),
            AgentTools.P("w", "integer", "宽几列", false),
            AgentTools.P("h", "integer", "高几行", false)));
        tools.Add(AgentTools.Def("panel_schedule",
            "安排定时任务：到点把一段话交给某个主体去做，就像用户到点在聊天框里发给它一样（权限、确认框都照旧）。" +
            "只能交给你自己或你的下级。用户会先确认。只在工作台开着时运行。",
            AgentTools.P("action", "string", "add = 新建；edit = 修改；remove = 删除；enable = 打开；disable = 关闭", true),
            AgentTools.P("task", "string", "要修改、删除、打开或关闭的定时任务现在的名称", false),
            AgentTools.P("name", "string", "名称（add 必填；edit 时表示改成的新名称）", false),
            AgentTools.P("agent", "string", "交给哪个主体去做（名称），默认是你自己", false),
            AgentTools.P("prompt", "string", "到点时发给它的话：要做什么，写完整（add 必填）", false),
            AgentTools.P("repeat", "string", "once = 只一次；daily = 每天；weekly = 每周；interval = 每隔一段时间（add 必填）", false),
            AgentTools.P("time", "string", "once 写日期和时间（比如 明天 9:00、11-28 14:30）；daily、weekly 写几点（比如 9:00）", false),
            AgentTools.P("days", "string", "weekly 用：每周哪几天，写 1 到 7（1 = 星期一，7 = 星期日），用逗号隔开，比如 1,3,5", false),
            AgentTools.P("every_minutes", "integer", "interval 用：每隔多少分钟（最少 5）", false)));
        tools.Add(AgentTools.Def("panel_server",
            "添加一台服务器，或者修改已有服务器的名称、地址、端口、用户名、起始目录。用户会先确认。" +
            "登录密码和密钥只能由用户自己到「设置 → 服务器」里填，这里看不到也改不了；删除服务器、给主体分配服务器也只能由用户来做。",
            AgentTools.P("action", "string", "add = 添加；edit = 修改", true),
            AgentTools.P("server", "string", "要修改的服务器现在的名称（edit 必填）", false),
            AgentTools.P("name", "string", "名称（add 必填；edit 时表示改成的新名称）", false),
            AgentTools.P("host", "string", "地址：IP 或域名（add 必填）", false),
            AgentTools.P("port", "integer", "SSH 端口，默认 22", false),
            AgentTools.P("user", "string", "登录用的用户名，默认 root", false),
            AgentTools.P("start_dir", "string", "文件树从哪个目录开始显示，默认 /", false)));
        return tools;
    }

    static string Ref(ToolCall c) => string.IsNullOrWhiteSpace(c.Str("widget")) ? "" : $"「{c.Str("widget")}」";

    public static string Describe(ToolCall c) => c.Name switch
    {
        "panel_overview" => "查看面板上有什么",
        "panel_read" => $"查看面板上的方框{Ref(c)}",
        "panel_note" => $"{(c.Str("mode") == "append" ? "往随手记里追加内容" : "修改随手记")}{Ref(c)}",
        "panel_sticky" => (c.Str("action") switch
        {
            "add" => "添加便签：" + Clip(c.Str("text"), 40),
            "edit" => $"修改第 {c.Int("index")} 条便签",
            "remove" => $"删除第 {c.Int("index")} 条便签",
            "done" => $"勾上第 {c.Int("index")} 条便签",
            "undone" => $"取消勾选第 {c.Int("index")} 条便签",
            _ => "修改便签"
        }),
        "panel_todo" => (c.Str("action") switch
        {
            "add" => "添加待办：" + Clip(c.Str("text"), 40),
            "edit" => $"修改第 {c.Int("index")} 条待办",
            "remove" => $"删除第 {c.Int("index")} 条待办",
            "done" => $"勾上第 {c.Int("index")} 条待办",
            "undone" => $"取消勾选第 {c.Int("index")} 条待办",
            _ => "修改待办"
        }),
        "panel_workflow" => (c.Str("action") switch
        {
            "add_step" => "给工作流加一个步骤" + (string.IsNullOrWhiteSpace(c.Str("name")) ? "" : $"「{c.Str("name")}」"),
            "edit_step" => $"修改工作流的第 {c.Int("index")} 步",
            "remove_step" => $"删除工作流的第 {c.Int("index")} 步",
            "set_input" => "修改工作流的输入内容",
            _ => "修改工作流"
        }),
        "panel_layout" => (c.Str("action") switch
        {
            "add_section" => $"新建栏目「{c.Str("name")}」",
            "rename_section" => $"修改栏目「{c.Str("section")}」的名称或图标",
            "remove_section" => $"删除栏目「{c.Str("section")}」",
            "add_widget" => $"在栏目「{c.Str("section")}」里加一个方框",
            "rename_widget" => $"把方框{Ref(c)}的标题改成「{c.Str("name")}」",
            "move_widget" => $"移动方框{Ref(c)}",
            "remove_widget" => $"删除方框{Ref(c)}",
            _ => "调整面板布局"
        }),
        "panel_server" => c.Str("action") == "add" ? $"添加服务器「{c.Str("name")}」" : $"修改服务器「{c.Str("server")}」的设置",
        "panel_schedule" => (c.Str("action") switch
        {
            "add" => $"新建定时任务「{c.Str("name")}」",
            "edit" => $"修改定时任务「{c.Str("task")}」",
            "remove" => $"删除定时任务「{c.Str("task")}」",
            "enable" => $"打开定时任务「{c.Str("task")}」",
            "disable" => $"关闭定时任务「{c.Str("task")}」",
            _ => "安排定时任务"
        }),
        _ => $"调用 {c.Name}"
    };

    /// <summary>写进系统提示里的说明。只是说明，限制由下面的代码强制执行。</summary>
    /// <param name="prefix">工具名前面多出来的一段（经工作台自带通道交给 Claude Code 时，名字前会多 mcp__workpanel__）。</param>
    public static string Brief(Agent a, string prefix = "") => !a.PanelAccess
        ? ""
        : $"用户允许你查看和修改工作台面板上的内容：便签、随手记、待办、工作流的步骤、栏目和方框的布局、定时任务，以及服务器的名称和地址。" +
          $"用名字以 {prefix}panel_ 开头的工具操作，动手前先用 {prefix}panel_overview 看一眼。每一次修改用户都会先确认，被拒绝时不要重复尝试。" +
          (a.CommandsUnconfirmed && AgentTools.WorkDirOf(a) != null
              ? "主体的权限、密码和密钥、AI 接入、别的主体的会话、项目和上下级都不在其中：面板工具改不了它们，也不要试着通过改文件、运行命令等别的办法去改，需要时请用户自己到界面上操作。"
              : "主体的权限、密码和密钥、AI 接入、别的主体的会话、项目和上下级都不在其中：你改不了，也不要试着通过改文件等别的办法去改，需要时请用户自己到界面上操作。");

    // ───────────────────────── 执行 ─────────────────────────

    /// <summary>
    /// 正在执行的这次调用属于哪一轮（Change 里的确认框用它：这一轮结束了，确认框自己关掉）。
    /// 先存后恢复：确认框开着时界面还在动，别的主体的调用可能插进来。
    /// </summary>
    static RunContext current;

    public static ToolOutcome Execute(Agent a, ToolCall call, RunContext ctx = null)
    {
        var outer = current;
        current = ctx;
        try { return Run(a, call); }
        finally { current = outer; }
    }

    static ToolOutcome Run(Agent a, ToolCall call)
    {
        if (!a.PanelAccess)
            return ToolOutcome.Fail("用户没有允许你查看或修改面板。如确实需要，请让用户在「AI 团队」里打开“修改面板的权限”。", "未授权");

        if (call.Args.Select(p => p.Key.ToLowerInvariant()).FirstOrDefault(k => SecretArgs.Contains(k)) is { } secret)
            return ToolOutcome.Fail($"参数 {secret} 不被接受：登录密码、密钥和服务器的身份指纹只能由用户自己到「设置 → 服务器」里填，AI 改不了。" +
                                    "这次什么都没有修改。", "想改登录信息，已拒绝");

        return call.Name switch
        {
            "panel_overview" => Overview(),
            "panel_read" => Read(call),
            "panel_note" => Note(a, call),
            "panel_sticky" => Sticky(a, call),
            "panel_todo" => Todo(a, call),
            "panel_workflow" => Workflow(a, call),
            "panel_layout" => Layout(a, call),
            "panel_server" => Server(a, call),
            "panel_schedule" => ScheduleTask(a, call),
            _ => ToolOutcome.Fail("没有这个工具。")
        };
    }

    /// <summary>所有修改都走这里：先问用户，再备份整份面板数据，然后才改、才保存。</summary>
    static ToolOutcome Change(Agent a, string title, string detail, Action apply, string done, string brief)
    {
        var ctx = current;
        if (!AgentTools.Confirm(a, title, detail + "\n\n允许后，修改前会先把整份面板数据备份一份。", ctx?.Token ?? default))
            return ctx?.Token.IsCancellationRequested == true ? AgentTools.Abandoned : ToolOutcome.Fail(Denied, "用户已拒绝");
        try
        {
            Store.BackupPanel();
        }
        catch (Exception ex)
        {
            return ToolOutcome.Fail("没能先备份面板数据，所以没有修改：" + ex.Message, "备份失败，没有修改");
        }
        apply();
        Store.Save();
        return ToolOutcome.Ok(done, brief);
    }

    // ───────────────────────── 找栏目、找方框 ─────────────────────────

    static string Id(Widget w) => w.Id.Length > 6 ? w.Id.Substring(0, 6) : w.Id;

    static string Kind(Widget w) => WidgetKinds.Label(w.Type);

    static string Named(Section s, Widget w) => $"栏目「{s.Name}」里的{Kind(w)}「{w.Title}」";

    static (Section section, string error) FindSection(string reference)
    {
        reference = (reference ?? "").Trim();
        var sections = Store.Config.Sections;
        if (reference.Length == 0) return (null, "请用 section 参数说明是哪个栏目（名称或序号，见 panel_overview）。");
        var byName = sections.Where(s => string.Equals(s.Name.Trim(), reference, StringComparison.OrdinalIgnoreCase)).ToList();
        if (byName.Count == 1) return (byName[0], null);
        if (byName.Count > 1) return (null, $"名叫「{reference}」的栏目不止一个，请改用序号（见 panel_overview）。");
        if (int.TryParse(reference, out var number) && number >= 1 && number <= sections.Count) return (sections[number - 1], null);
        return (null, $"没有找到栏目「{reference}」。现有的栏目：{string.Join("、", sections.Select(s => "「" + s.Name + "」"))}。");
    }

    /// <summary>按编号或标题找方框。kind：只接受这一种方框（没给 widget 参数、而面板上这种方框只有一个时，就是它）。</summary>
    static (Section section, Widget widget, string error) FindWidget(string reference, WidgetType? kind = null)
    {
        reference = (reference ?? "").Trim().TrimStart('#');
        var all = Store.Config.Sections.SelectMany(s => s.Widgets.Select(w => (section: s, widget: w))).ToList();
        var label = kind == null ? "方框" : $"“{WidgetKinds.Label(kind.Value)}”方框";

        if (reference.Length == 0)
        {
            var only = all.Where(x => kind == null || x.widget.Type == kind).ToList();
            if (only.Count == 1) return (only[0].section, only[0].widget, null);
            return (null, null, only.Count == 0
                ? $"面板上没有{label}。"
                : $"面板上的{label}不止一个，请用 widget 参数说明是哪一个（编号见 panel_overview）。");
        }

        var found = all.Where(x => x.widget.Id.StartsWith(reference, StringComparison.OrdinalIgnoreCase)).ToList();
        if (found.Count != 1)
        {
            var byTitle = all.Where(x => string.Equals((x.widget.Title ?? "").Trim(), reference, StringComparison.OrdinalIgnoreCase)).ToList();
            // 标题重名时，只在要找的那一种里再挑一次
            if (byTitle.Count > 1 && kind != null && byTitle.Count(x => x.widget.Type == kind) == 1)
                byTitle = byTitle.Where(x => x.widget.Type == kind).ToList();
            if (byTitle.Count > 1 || (byTitle.Count == 0 && found.Count > 1))
                return (null, null, $"对得上「{reference}」的方框不止一个，请改用编号（见 panel_overview）。");
            if (byTitle.Count == 0) return (null, null, $"没有找到方框「{reference}」。编号和标题见 panel_overview。");
            found = byTitle;
        }

        var (section, widget) = found[0];
        if (kind != null && widget.Type != kind)
            return (null, null, $"{Named(section, widget)}不是{label}。");
        return (section, widget, null);
    }

    static string Summary(Widget w) => w.Type switch
    {
        WidgetType.Sticky => w.Stickies.Count == 0 ? "没有便签" : $"{w.Stickies.Count} 条便签，{w.Stickies.Count(s => s.Done)} 条已勾上",
        WidgetType.Note => string.IsNullOrEmpty(w.Text) ? "空的" : $"{w.Text.Length} 字",
        WidgetType.Todo => w.Todos.Count == 0 ? "没有待办" : $"{w.Todos.Count} 条待办，{w.Todos.Count(t => !t.Done)} 条未完成",
        WidgetType.Workflow => $"{w.Steps.Count} 个步骤",
        WidgetType.Chat => Org.Find(w.AgentId) is { } agent ? $"正在显示「{agent.Name}」的会话" : "",
        WidgetType.Server => Store.FindServer(w.ServerId) is { } server ? $"正在看「{server.Name}」" : "",
        _ => ""
    };

    // ───────────────────────── 查看 ─────────────────────────

    static ToolOutcome Overview()
    {
        var sections = Store.Config.Sections;
        var sb = new StringBuilder();
        sb.AppendLine($"面板上有 {sections.Count} 个栏目（每个栏目是 {Cols} 列 × {Rows} 行的网格；下面“位置”是 列,行，“大小”是 宽×高，单位都是格子）：");
        for (var i = 0; i < sections.Count; i++)
        {
            var s = sections[i];
            sb.AppendLine($"{i + 1}. {s.Icon} {s.Name}" + (s.Widgets.Count == 0 ? "（空的）" : ""));
            foreach (var w in s.Widgets)
            {
                var summary = Summary(w);
                sb.AppendLine($"   - #{Id(w)} {Kind(w)}「{w.Title}」 位置 {w.Col},{w.Row} 大小 {w.W}×{w.H}" + (summary.Length > 0 ? "：" + summary : ""));
            }
        }

        sb.Append(Schedules());

        var servers = Store.Config.Servers;
        sb.AppendLine(servers.Count == 0 ? "还没有添加服务器。" : "已添加的服务器（登录密码和密钥只有用户自己能看、能改）：");
        foreach (var s in servers)
            sb.AppendLine($"- 「{s.Name}」 {s.Summary}，起始目录 {ServerPath.Normalize(s.StartDir)}，" +
                          (s.Problem.Length > 0 ? s.Problem : "登录信息已填") + (s.HostKey.Length > 0 ? "，身份已由用户确认" : "，还没连接过"));
        return ToolOutcome.Ok(sb.ToString().TrimEnd(), $"{sections.Count} 个栏目，{sections.Sum(s => s.Widgets.Count)} 个方框");
    }

    static string Tick(bool done) => done ? "[x]" : "[ ]";

    static ToolOutcome Read(ToolCall call)
    {
        var (section, w, error) = FindWidget(call.Str("widget"));
        if (w == null) return ToolOutcome.Fail(error, "没找到方框");
        var sb = new StringBuilder($"{Named(section, w)}（#{Id(w)}）");
        switch (w.Type)
        {
            case WidgetType.Note:
                var text = w.Text ?? "";
                sb.AppendLine(text.Length == 0 ? "是空的。" : $"，共 {text.Length} 字：");
                sb.Append(text.Length > MaxText ? text.Substring(0, MaxText) + $"\n（太长，只列出前 {MaxText} 字）" : text);
                break;
            case WidgetType.Sticky:
                sb.AppendLine(w.Stickies.Count == 0 ? "里没有便签。" : $"里有 {w.Stickies.Count} 条便签：");
                for (var i = 0; i < w.Stickies.Count; i++)
                {
                    var s = w.Stickies[i];
                    sb.AppendLine($"{i + 1}. {Tick(s.Done)} {s.Text}" + (s.Due is { } due ? $"（提醒时间 {due:yyyy-MM-dd HH:mm}）" : ""));
                }
                break;
            case WidgetType.Todo:
                sb.AppendLine(w.Todos.Count == 0 ? "里没有待办。" : $"里有 {w.Todos.Count} 条待办：");
                for (var i = 0; i < w.Todos.Count; i++) sb.AppendLine($"{i + 1}. {Tick(w.Todos[i].Done)} {w.Todos[i].Text}");
                break;
            case WidgetType.Workflow:
                sb.AppendLine($"有 {w.Steps.Count} 个步骤。输入内容：{(string.IsNullOrEmpty(w.WorkflowInput) ? "（空）" : w.WorkflowInput)}");
                for (var i = 0; i < w.Steps.Count; i++)
                {
                    var step = w.Steps[i];
                    sb.AppendLine($"第 {i + 1} 步「{step.Name}」");
                    sb.AppendLine("  提示词：" + step.Prompt);
                    if (!string.IsNullOrWhiteSpace(step.Output)) sb.AppendLine("  上次的结果：" + Clip(step.Output, 1500));
                }
                break;
            case WidgetType.Chat:
                sb.AppendLine("是一个 AI 聊天方框。里面显示的是某个主体的会话，会话不属于面板内容，在这里看不到。");
                break;
            case WidgetType.Schedule:
                sb.AppendLine("是一个定时任务方框。");
                sb.Append(Schedules(withPrompts: true));
                break;
            default:
                sb.AppendLine($"是一个“{Kind(w)}”方框，它显示的内容不存在面板里，这里只能调整它的位置、大小和标题。");
                break;
        }
        return ToolOutcome.Ok(sb.ToString().TrimEnd(), "已读取");
    }
}
