using System.Text;
using System.Text.Json.Nodes;
using Workpanel.Views;

namespace Workpanel;

/// <summary>
/// AI 主体能用的全部工具，以及每个工具背后的权限检查。
///
/// 原则：权限由代码强制执行，不靠提示词约束。
///  - 工具清单按主体的权限生成，没有权限的工具根本不会出现在清单里；
///  - 即使模型自己编出一个不在清单里的调用，执行前也会再查一遍并拒绝；
///  - 文件只能在主体自己的工作目录内访问，路径会先解析成绝对路径再比对。
/// </summary>
public static partial class AgentTools
{
    const int MaxFileBytes = 2 * 1024 * 1024;
    const int DefaultReadLines = 400;
    const int MaxListEntries = 500;
    const int MaxSearchHits = 100;
    const int MaxCommandOutput = 20000;
    const int CommandTimeoutSeconds = 120;
    public const int MaxDepth = 4;

    static readonly string[] SkipDirs = { ".git", "node_modules", "bin", "obj", ".vs", ".idea", "dist", "__pycache__" };

    // 这些文件通常存的是密钥，即使在工作目录里也不让 AI 读写。
    internal static readonly string[] SecretNames = { ".env", "id_rsa", "id_ed25519", "id_ecdsa", "credentials.json" };
    internal static readonly string[] SecretExtensions = { ".pem", ".key", ".pfx", ".p12", ".kdbx" };

    // ───────────────────────── 工具清单 ─────────────────────────

    /// <summary>
    /// 团队里的工具：查看会话、把任务交给直接下级、申请新建下级。
    /// 这几样不碰用户的文件，所以 Claude Code 驱动的主体也通过工作台自带的通道拿到它们（见 ToolRelay）。
    /// </summary>
    public static List<ToolDef> TeamTools(Agent a)
    {
        var tools = new List<ToolDef>();
        if (Store.Config.Agents.Count > 1)
        {
            tools.Add(Def("list_sessions", "列出你有权查看的其他主体的会话（你的下级，以及用户额外授权给你的）。"));
            tools.Add(Def("read_session",
                "读取另一个主体的会话记录。只能读你的下级和用户授权给你的主体；上级、同级和其他人的会话读不到。",
                P("agent", "string", "对方的名称", true),
                P("last", "integer", "只取最近多少条，默认 40，最多 200", false)));
        }

        // 能新建下级的主体，一开始可能还没有下级：先把“派活”也给它，新建之后这一轮里就能直接用
        if (Org.Children(a).Count > 0 || a.CanCreateSubordinates)
            tools.Add(Def("delegate_task",
                "把一项任务交给你的一位直接下级去做，并拿回它的结果。对方看不到你和用户的对话，所以任务描述要写完整。" +
                "几件互不相干的事可以同时交给几位下级。下级还可以把任务再交给它自己的下级，最多往下传 " + MaxDepth + " 层。",
                P("agent", "string", "直接下级的名称", true),
                P("task", "string", "任务的完整描述：要做什么、背景、期望的结果", true)));

        // 上级验收（用户在「团队设置」里打开的）：能派活的上级，还要能验收、打回下级的汇报
        if (Store.Config.RequireReview && tools.Any(t => t.Name == "delegate_task"))
        {
            tools.Add(Def("accept_report", "验收通过一位直接下级的汇报：你检查过了，它做的这件事合格。",
                P("agent", "string", "直接下级的名称", true),
                P("note", "string", "给它的一句话（可以不写）", false)));
            tools.Add(Def("send_back",
                "打回一位直接下级的汇报：它做的不合格。写清楚哪里不行、要怎么改，它会接着改（之前做过的它都记得），改完再汇报给你。" +
                "同一件事打回的次数有上限，到了上限整件事会停下来交给用户。",
                P("agent", "string", "直接下级的名称", true),
                P("problems", "string", "哪里不行、要怎么改，写具体", true)));
        }

        if (a.CanCreateSubordinates)
            tools.Add(Def("create_subordinate",
                "申请新建一个你的直接下级，用来分担任务。用户会先看到并决定是否同意。" +
                "新下级一开始没有任何权限（只能对话、出主意）；要让它碰文件、服务器或面板，需要用户自己在「AI 团队」里给。",
                P("name", "string", "下级的名称（不能和已有的主体重名）", true),
                P("role", "string", "它的职责：负责什么、该怎么做事", true),
                P("ai", "string", "用哪个 AI 驱动它：填「设置 → AI 接入」里已有的名称。留空就和你用同一个", false)));
        return tools;
    }

    public static List<ToolDef> For(Agent a)
    {
        var tools = TeamTools(a);

        if (a.Files >= CodeAccess.ReadOnly && WorkDirOf(a) != null)
        {
            tools.Add(Def("list_files", "列出工作目录里某个文件夹的内容。",
                P("path", "string", "相对工作目录的文件夹路径，留空表示工作目录本身", false)));
            tools.Add(Def("read_file", "读取工作目录里的一个文本文件，返回带行号的内容。大文件请分段读。",
                P("path", "string", "相对工作目录的文件路径", true),
                P("start_line", "integer", "从第几行开始，默认 1", false),
                P("max_lines", "integer", $"最多读多少行，默认 {DefaultReadLines}", false)));
            tools.Add(Def("search_text", "在工作目录的文本文件里搜索一段文字（不区分大小写），返回 路径:行号: 内容。",
                P("query", "string", "要找的文字", true),
                P("path", "string", "只在这个子文件夹里找，留空表示整个工作目录", false)));
        }

        if (a.Files >= CodeAccess.WriteConfirm && WorkDirOf(a) != null)
        {
            tools.Add(Def("write_file", "新建文件，或用给定内容整个覆盖已有文件。只改一小处时请用 edit_file。",
                P("path", "string", "相对工作目录的文件路径", true),
                P("content", "string", "文件的完整内容", true)));
            tools.Add(Def("edit_file", "把文件里的一段文字替换成另一段。old_text 必须和文件里的内容完全一致，且只出现一次。",
                P("path", "string", "相对工作目录的文件路径", true),
                P("old_text", "string", "要被替换的原文", true),
                P("new_text", "string", "替换成的新内容", true)));
        }

        if (a.Commands && WorkDirOf(a) != null)
            tools.Add(Def("run_command",
                "在工作目录里运行一条 PowerShell 命令（比如编译、运行测试）。" +
                (a.CommandsUnconfirmed ? "用户已经完全放开：命令会直接执行，不再经过用户确认。" : "每条命令都要用户点头才会执行，") +
                $"最长运行 {CommandTimeoutSeconds} 秒。",
                P("command", "string", "要运行的 PowerShell 命令", true)));

        // 用户分配给它的服务器（SSH）：按每台给到的权限档位出工具
        tools.AddRange(ServerTools.For(a));

        // 用户允许它查看和修改面板内容时才有
        tools.AddRange(PanelTools.For(a));

        // 用户授权给它、并且已经连上的 MCP 服务所提供的工具
        foreach (var server in Mcp.ServersFor(a))
        foreach (var tool in server.Tools)
            tools.Add(new ToolDef
            {
                Name = tool.ExposedName,
                Description = $"[外部服务「{server.Name}」提供] {tool.Description}".Trim(),
                Parameters = tool.Schema
            });

        return tools;
    }

    public static bool IsMcp(string toolName) => toolName != null && toolName.StartsWith("mcp__");

    /// <summary>把一次工具调用翻译成一句人话，显示在对话里。</summary>
    public static string Describe(ToolCall c) => c.Name switch
    {
        "list_sessions" => "查看有哪些会话可以看",
        "read_session" => $"查看「{c.Str("agent")}」的会话",
        "delegate_task" => $"把任务交给「{c.Str("agent")}」：{Clip(c.Str("task"), 60)}",
        "create_subordinate" => $"申请新建下级「{c.Str("name")}」",
        "accept_report" => $"验收通过「{c.Str("agent")}」的汇报",
        "send_back" => $"打回「{c.Str("agent")}」的汇报：{Clip(c.Str("problems"), 60)}",
        "list_files" => $"列出文件夹 {Show(c.Str("path"))}",
        "read_file" => $"读取文件 {c.Str("path")}",
        "search_text" => $"搜索“{Clip(c.Str("query"), 40)}”",
        "write_file" => $"写入文件 {c.Str("path")}",
        "edit_file" => $"修改文件 {c.Str("path")}",
        "run_command" => $"运行命令：{Clip(c.Str("command"), 80)}",
        _ when ServerTools.IsServerTool(c.Name) => ServerTools.Describe(c),
        _ when PanelTools.IsPanelTool(c.Name) => PanelTools.Describe(c),
        _ when IsMcp(c.Name) && Mcp.Find(c.Name) is var found && found.server != null
            => $"使用外部服务「{found.server.Name}」的工具 {found.tool.Name}",
        _ => $"调用 {c.Name}"
    };

    // ───────────────────────── 执行 ─────────────────────────

    public static async Task<ToolOutcome> ExecuteAsync(Agent a, ToolCall call, RunContext ctx)
    {
        ToolOutcome outcome;
        try
        {
            outcome = await Dispatch(a, call, ctx);
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            outcome = ToolOutcome.Fail("执行出错：" + ex.Message);
        }
        Store.Audit(a, Describe(call), outcome.IsError
            ? ctx.Cut ? "被打断：用户插话打断了这一步，没有做完" : "失败/拒绝：" + outcome.Brief
            : outcome.Brief);
        return outcome;
    }

    static async Task<ToolOutcome> Dispatch(Agent a, ToolCall call, RunContext ctx)
    {
        // 第二道闸：只执行当前确实授权给这个主体的工具。
        var allowed = For(a);
        if (allowed.All(t => t.Name != call.Name))
            return ToolOutcome.Fail($"没有授权使用 {call.Name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "未授权");

        if (call.Args == null)
            return ToolOutcome.Fail("INVALID_JSON：" + call.ParseError + "。请重新给出完整的参数。", "参数格式有误");

        if (IsMcp(call.Name)) return await CallMcp(a, call, ctx);

        // 必填参数缺失时不执行（流式传回的参数没有经过服务端校验）。
        var def = allowed.First(t => t.Name == call.Name);
        if (def.Parameters["required"] is JsonArray required)
            foreach (var r in required)
            {
                var key = r.GetValue<string>();
                if (call.Args[key] is not JsonValue v || !v.TryGetValue<string>(out _))
                    return ToolOutcome.Fail($"缺少必填参数 {key}（应为文字）。", "参数不完整");
            }

        if (ServerTools.IsServerTool(call.Name)) return await ServerTools.ExecuteAsync(a, call, ctx);
        if (PanelTools.IsPanelTool(call.Name)) return PanelTools.Execute(a, call, ctx);

        return call.Name switch
        {
            "list_sessions" => ListSessions(a),
            "read_session" => ReadSession(a, call),
            "delegate_task" => await Delegate(a, call, ctx),
            "create_subordinate" => CreateSubordinate(a, call, ctx),
            "accept_report" => AcceptReport(a, call, ctx),
            "send_back" => await SendBack(a, call, ctx),
            "list_files" => ListFiles(a, call),
            "read_file" => ReadFile(a, call),
            "search_text" => SearchText(a, call),
            "write_file" => WriteFile(a, call, ctx),
            "edit_file" => EditFile(a, call, ctx),
            "run_command" => await RunCommand(a, call, ctx),
            _ => ToolOutcome.Fail("没有这个工具。")
        };
    }

    // ───────────────────────── MCP（外部服务的工具） ─────────────────────────

    static async Task<ToolOutcome> CallMcp(Agent a, ToolCall call, RunContext ctx)
    {
        var (server, tool) = Mcp.Find(call.Name);
        // 再查一遍授权：服务必须仍然启用，并且仍然授权给了这个主体。
        if (server == null || !server.Enabled || !a.McpServerIds.Contains(server.Id))
            return ToolOutcome.Fail("没有授权使用这个外部服务。如确实需要，请让用户在「AI 团队」里给你授权。", "未授权");

        // 外部服务能做什么由它自己决定，工作台管不到，所以默认每次调用都让用户过目。
        if (!server.AutoApprove && !ctx.ApprovedMcp.Contains(server.Id))
        {
            var pretty = call.Args.ToJsonString(new System.Text.Json.JsonSerializerOptions
            {
                WriteIndented = true,
                Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
            });
            var detail = $"外部服务：{server.Name}\n工具：{tool.Display}\n说明：{tool.Description}\n\n──── 它要传过去的内容 ────\n{pretty}" +
                         "\n\n这个工具由外部服务执行，实际会做什么取决于该服务。";
            var answer = ConfirmDialog.Ask(a.Name, $"想使用外部服务「{server.Name}」的工具 {tool.Name}", detail,
                offerAll: true, allText: "本轮这个服务都允许", cancel: ctx.Token);
            if (ctx.Token.IsCancellationRequested) return Abandoned;
            if (answer == ConfirmResult.Deny)
                return ToolOutcome.Fail("用户拒绝了这次调用。请不要重试，先问问用户想怎么做。", "用户已拒绝");
            if (answer == ConfirmResult.AllowAll) ctx.ApprovedMcp.Add(server.Id);
        }

        try
        {
            var (text, isError) = await Mcp.CallAsync(server, tool, call.Args, ctx.Token);
            return isError ? ToolOutcome.Fail(text, "外部服务报告执行失败") : ToolOutcome.Ok(text, "完成");
        }
        catch (OperationCanceledException) { throw; }
        catch (Exception ex)
        {
            return ToolOutcome.Fail($"外部服务「{server.Name}」没能完成这次调用：{ex.Message}", "外部服务出错");
        }
    }

    // ───────────────────────── 小工具 ─────────────────────────

    /// <summary>
    /// 别的程序（比如 Claude Code）报上来的绝对路径 → 相对工作目录的路径。出了工作目录、经过链接或属于密钥文件时返回 null：
    /// 它们要碰哪个文件不由工作台决定，所以报来的每一个路径都要过和读文件一样的检查。
    /// </summary>
    internal static string Inside(Agent a, string absolute)
    {
        var root = WorkDirOf(a);
        if (root == null || string.IsNullOrWhiteSpace(absolute)) return null;
        string full;
        try { full = LongPath(Path.GetFullPath(absolute).TrimEnd('\\')); }
        catch { return null; }
        if (full.Length <= root.Length || !IsUnder(full, root)) return null;
        var relative = full.Substring(root.Length + 1);
        return Resolve(a, relative, out _) != null ? relative : null;
    }

    internal record Param(string Name, string Type, string Description, bool Required);

    internal static Param P(string name, string type, string description, bool required) => new(name, type, description, required);

    internal static ToolDef Def(string name, string description, params Param[] parameters)
    {
        var props = new JsonObject();
        var required = new JsonArray();
        foreach (var p in parameters)
        {
            props[p.Name] = new JsonObject { ["type"] = p.Type, ["description"] = p.Description };
            if (p.Required) required.Add(p.Name);
        }
        return new ToolDef
        {
            Name = name,
            Description = description,
            Parameters = new JsonObject { ["type"] = "object", ["properties"] = props, ["required"] = required }
        };
    }

    static string Clip(string s, int max)
    {
        s = (s ?? "").Replace("\r", "").Replace("\n", " ");
        return s.Length > max ? s.Substring(0, max) + "…" : s;
    }

    static string Show(string path) => string.IsNullOrWhiteSpace(path) || path == "." ? "（工作目录）" : path;
}
