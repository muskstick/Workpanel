using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;
using Workpanel.Views;

namespace Workpanel;

sealed partial class ClaudeTurn
{
    // ───────────────────────── 它来请求许可 ─────────────────────────

    async Task OnControl(JsonObject m, Func<JsonObject, Task> send, CancellationToken cancel)
    {
        var requestId = Str(m["request_id"]);
        var request = m["request"] as JsonObject ?? new JsonObject();
        JsonObject Reply(string subtype, JsonNode body, string error = null)
        {
            var response = new JsonObject { ["subtype"] = subtype, ["request_id"] = requestId };
            if (body != null) response["response"] = body;
            if (error != null) response["error"] = error;
            return new JsonObject { ["type"] = "control_response", ["response"] = response };
        }

        if (Str(request["subtype"]) != "can_use_tool")
        {
            await send(Reply("error", null, "not supported by this host"));
            return;
        }

        var tool = Str(request["tool_name"]);
        var input = request["input"] as JsonObject ?? new JsonObject();
        string reason;
        bool allow;
        try
        {
            (allow, reason) = Decide(tool, input, request, cancel);
        }
        catch (Exception ex)
        {
            (allow, reason) = (false, "工作台检查这次操作时出错：" + ex.Message);
        }

        var what = Describe(tool, input);
        if (cancel.IsCancellationRequested)
        {
            // 这一轮已经结束、被停止，或者它自己撤回了这个请求：不用再答了（它的输入可能也已经关了）
            Store.Audit(agent, "Claude Code 请求许可：" + what, "作废：" + (gone.IsCancellationRequested ? "这一轮已经结束" : "Claude Code 撤回了这个请求"));
            return;
        }
        Store.Audit(agent, "Claude Code 请求许可：" + what, allow ? (reason.Length > 0 ? "允许（" + reason + "）" : "允许") : "拒绝：" + reason);

        var useId = Str(request["tool_use_id"]);
        if (!allow && lines.TryGetValue(useId, out var line) && settled.Add(useId))
        {
            line.Content += $"  →  已拒绝（{reason}）";
            line.IsError = true;
        }

        await send(Reply("success", !allow
            ? new JsonObject { ["behavior"] = "deny", ["message"] = $"工作台没有允许这次操作：{reason}。请不要重试，直接告诉用户。" }
            // 允许时，新一点的版本不用把操作的内容原样抄回去（实测 2.1.332 照原样执行）：写大文件时回复就只有一百来字节。
            // 不知道版本、或者版本更旧的，照旧带上
            : BareAllow ? new JsonObject { ["behavior"] = "allow" }
            : new JsonObject { ["behavior"] = "allow", ["updatedInput"] = input.DeepClone() }));
    }

    /// <summary>它的版本是不是已经确认过：允许时可以只回一句“允许”。</summary>
    bool BareAllow => AtLeast(version, 2, 1, 332);

    /// <summary>“2.1.332”这样的版本号是不是不低于给定的版本。认不出来的算低。</summary>
    internal static bool AtLeast(string version, params int[] min)
    {
        var parts = (version ?? "").Trim().Split('.', '-', ' ', '+');
        for (var i = 0; i < min.Length; i++)
        {
            if (i >= parts.Length || !int.TryParse(parts[i], out var n)) return false;
            if (n != min[i]) return n > min[i];
        }
        return true;
    }

    /// <summary>
    /// 按主体的权限回答。即使 Claude Code 自己也会拦，这里仍然独立再查一遍：
    /// 文件必须在工作目录内、不是密钥类文件；改文件和运行命令要有对应的权限，需要时弹窗问用户。
    /// </summary>
    /// <summary>允许时带上的说明：用户完全放开了，所以没有弹框问（写进 audit.log，事后查得到哪些是没问就做的）。</summary>
    const string Unasked = "完全放开，没有询问";

    (bool allow, string reason) Decide(string tool, JsonObject input, JsonObject request, CancellationToken cancel)
    {
        var root = AgentTools.WorkDirOf(agent);
        switch (tool)
        {
            case "Read":
            case "Glob":
            case "Grep":
            {
                if (agent.Files < CodeAccess.ReadOnly || root == null) return (false, "这个主体没有查看文件的权限");
                var target = Str(input["file_path"]);
                if (target.Length == 0) target = Str(input["path"]);
                return target.Length == 0 || IsWorkDir(target, root) || AgentTools.Inside(agent, Absolute(target)) != null
                    ? (true, "")
                    : (false, "在工作目录之外，或属于密钥类文件");
            }

            case "Edit":
            case "MultiEdit":
            case "Write":
            case "NotebookEdit":
            {
                if (agent.Files < CodeAccess.WriteConfirm || root == null) return (false, "这个主体没有修改文件的权限");
                var path = Str(input["file_path"]);
                if (path.Length == 0) path = Str(input["notebook_path"]);
                var relative = path.Length == 0 ? null : AgentTools.Inside(agent, Absolute(path));
                if (relative == null) return (false, "在工作目录之外，或属于密钥类文件");
                var full = Path.Combine(root, relative);
                // 这一轮已经结束或被停止（停止后 Claude Code 还会再跑几秒）：不管是不是完全放开，都不再放行
                if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");

                if (agent.Files != CodeAccess.WriteAuto && !ctx.ApproveAllWrites)
                {
                    var detail = WriteDetail(tool, input, full);
                    var answer = ConfirmDialog.Ask(agent.Name, (tool == "Write" ? "想写入文件 " : "想修改文件 ") + relative, detail,
                        offerAll: true, cancel: cancel);
                    if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");
                    if (answer == ConfirmResult.Deny) return (false, "用户拒绝了");
                    if (answer == ConfirmResult.AllowAll) ctx.ApproveAllWrites = true;
                }
                if (File.Exists(full)) AgentTools.Backup(agent, full);      // 和工作台自己改文件一样，先备份
                return (true, "");
            }

            case "Bash":
            case "PowerShell":
            {
                if (!agent.Commands || root == null) return (false, "这个主体没有运行命令的权限");
                if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");
                if (agent.CommandsUnconfirmed) return (true, Unasked);      // 用户对它完全放开了：不再逐条问（照样记进 audit.log）
                var command = Str(input["command"]);
                var note = Str(input["description"]);
                var answer = ConfirmDialog.Ask(agent.Name, "想运行一条命令",
                    $"运行位置：{cwd}\n由谁执行：Claude Code（{tool}）\n" + (note.Length > 0 ? $"它的说明：{note}\n" : "") +
                    $"\n──── 命令 ────\n{command}\n\n命令能做的事不受工作目录限制，请确认看得懂再允许。", offerAll: false, cancel: cancel);
                if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");
                return answer == ConfirmResult.Deny ? (false, "用户拒绝了") : (true, "");
            }
        }

        // 工作台自己的工具（服务器工具、面板工具）：这里只确认它确实给了这个主体。
        // 真正的把关——哪一档权限、弹确认框、先备份——在工具执行时由工作台自己做（ServerTools、PanelTools），不在这里重复问一遍。
        if (tool.StartsWith(ToolRelay.ToolPrefix))
        {
            var name = tool.Substring(ToolRelay.ToolPrefix.Length);
            return relay != null && ToolRelay.ToolsFor(agent).Any(t => t.Name == name)
                ? (true, "")
                : (false, "用户没有给这个主体这项权限");
        }

        if (tool.StartsWith("mcp__"))
        {
            var parts = tool.Split("__", 3);
            var serverName = Str(request["mcp_server"]?["name"]);
            if (serverName.Length == 0 && parts.Length >= 2) serverName = parts[1];
            if (!mcp.TryGetValue(serverName, out var server) || !server.Enabled || !agent.McpServerIds.Contains(server.Id))
                return (false, "没有授权使用这个外部服务");
            if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");      // 停止后 Claude Code 还会再跑几秒
            if (server.AutoApprove || ctx.ApprovedMcp.Contains(server.Id)) return (true, "");

            var toolName = parts.Length == 3 ? parts[2] : tool;
            var answer = ConfirmDialog.Ask(agent.Name, $"想使用外部服务「{server.Name}」的工具 {toolName}",
                $"外部服务：{server.Name}\n工具：{toolName}\n\n──── 它要传过去的内容 ────\n{ClaudeCode.PrettyJson(input)}" +
                "\n\n这个工具由外部服务执行，实际会做什么取决于该服务。",
                offerAll: true, allText: "本轮这个服务都允许", cancel: cancel);
            if (cancel.IsCancellationRequested) return (false, "这一轮已经结束，请求作废");
            if (answer == ConfirmResult.Deny) return (false, "用户拒绝了");
            if (answer == ConfirmResult.AllowAll) ctx.ApprovedMcp.Add(server.Id);
            return (true, "");
        }

        return (false, "工作台没有给这类操作开放权限");
    }

    string Absolute(string path)
    {
        try { return Path.GetFullPath(path, cwd); }
        catch { return path; }
    }

    static bool IsWorkDir(string path, string root)
    {
        try { return AgentTools.LongPath(Path.GetFullPath(path, root).TrimEnd('\\')).Equals(root, StringComparison.OrdinalIgnoreCase); }
        catch { return false; }
    }

    /// <summary>确认框里显示的内容。</summary>
    static string WriteDetail(string tool, JsonObject input, string full)
    {
        var exists = File.Exists(full);
        const string footer = "\n\n这次修改由 Claude Code 执行；允许后，原文件会先自动备份。";

        if (tool == "Write")
        {
            var content = Str(input["content"]);
            var head = exists ? $"覆盖已有文件（原文件 {new FileInfo(full).Length:N0} 字节）" : "新建文件";
            return $"{head}\n位置：{full}\n\n──── 新内容 ────\n{content}{footer}";
        }

        if (tool == "Edit")
        {
            string before = Str(input["old_string"]), after = Str(input["new_string"]);
            var all = ClaudeCode.Flag(input["replace_all"]);
            return $"位置：{full}{(all ? "\n（文件里每一处都替换）" : "")}\n\n──── 原来 ────\n{before}\n\n──── 改成 ────\n{after}{footer}";
        }

        return $"位置：{full}\n\n──── 它要做的修改 ────\n{ClaudeCode.PrettyJson(input)}{footer}";
    }

    // ───────────────────────── 把操作翻译成人话 ─────────────────────────

    string Describe(string tool, JsonObject input)
    {
        string Shown(string key)
        {
            var path = Str(input[key]);
            if (path.Length == 0) return "";
            try
            {
                var full = Path.GetFullPath(path, cwd);
                return AgentTools.IsUnder(full, cwd) && full.Length > cwd.Length ? full.Substring(cwd.Length + 1) : path;
            }
            catch { return path; }
        }

        switch (tool)
        {
            case "Read": return "读取文件 " + Shown("file_path");
            case "Glob": return "查找文件 " + ClaudeCode.Clip(Str(input["pattern"]), 60);
            case "Grep": return $"搜索“{ClaudeCode.Clip(Str(input["pattern"]), 40)}”";
            case "Edit":
            case "MultiEdit": return "修改文件 " + Shown("file_path");
            case "Write": return "写入文件 " + Shown("file_path");
            case "NotebookEdit": return "修改笔记本 " + Shown("notebook_path");
            case "Bash":
            case "PowerShell": return "运行命令：" + ClaudeCode.Clip(Str(input["command"]), 80);
        }
        if (tool.StartsWith(ToolRelay.ToolPrefix))
            return AgentTools.Describe(new ToolCall { Name = tool.Substring(ToolRelay.ToolPrefix.Length), Args = input });
        if (tool.StartsWith("mcp__"))
        {
            var parts = tool.Split("__", 3);
            var shown = parts.Length >= 2 && mcp.TryGetValue(parts[1], out var server) ? server.Name : parts.ElementAtOrDefault(1);
            return $"使用外部服务「{shown}」的工具 {parts.ElementAtOrDefault(2)}";
        }
        return "使用工具 " + tool;
    }
}
