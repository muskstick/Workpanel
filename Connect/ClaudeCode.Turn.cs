using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

public static partial class ClaudeCode
{
    // ───────────────────────── 一轮对话 ─────────────────────────

    /// <summary>把一条消息交给由 Claude Code 驱动的主体，等它干完，返回它最后说的话。</summary>
    public static async Task<string> RunAsync(Agent agent, AiProfile ai, string text, Agent from, RunContext ctx, LiveRun live)
    {
        var resume = agent.AcpSessionAi == ai.Id ? agent.AcpSessionId ?? "" : "";
        try
        {
            return await Turn(agent, ai, text, from, ctx, resume, live);
        }
        catch (SessionLost) when (resume.Length > 0)
        {
            agent.AcpSessionId = "";
            Note(agent, "（Claude Code 那边找不到之前的会话了，这次从头开始，它不记得之前聊过的内容。）");
            return await Turn(agent, ai, text, from, ctx, "", live);
        }
    }

    /// <summary>
    /// 它干活的文件夹：有看文件的权限就是主体的工作目录，否则给一个专属的空文件夹（和外部智能体用的是同一处，见 AgentTools.PrivateRoot）。
    /// 那一处是禁区，启动它时写进了拒绝规则（见 Settings），它的文件工具在自己的专属文件夹里也读写不了；用到专属文件夹时它本来也没有文件工具。
    /// </summary>
    public static string Workspace(Agent agent) =>
        agent.Files >= CodeAccess.ReadOnly && AgentTools.WorkDirOf(agent) is { } dir ? dir : AgentTools.PrivateFolder(agent);

    /// <summary>按主体的权限，决定交给它哪些内置工具。没有权限的工具根本不出现。</summary>
    public static List<string> ToolsFor(Agent agent)
    {
        var tools = new List<string>();
        if (AgentTools.WorkDirOf(agent) == null) return tools;
        if (agent.Files >= CodeAccess.ReadOnly) tools.AddRange(new[] { "Read", "Glob", "Grep" });
        if (agent.Files >= CodeAccess.WriteConfirm) tools.AddRange(new[] { "Edit", "Write", "NotebookEdit" });
        if (agent.Commands) tools.AddRange(new[] { "Bash", "PowerShell" });
        return tools;
    }

    static JsonObject Settings()
    {
        var deny = new JsonArray();
        void Block(string pattern)
        {
            deny.Add($"Read({pattern})");
            deny.Add($"Edit({pattern})");
        }
        foreach (var name in AgentTools.SecretNames) { Block($"**/{name}"); Block($"**/{name}.*"); }
        foreach (var ext in AgentTools.SecretExtensions) Block($"**/*{ext}");
        foreach (var part in new[] { "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519" }) Block($"**/*{part}*");
        // Windows 的“短文件名”别名（.env 的别名是 ENV~1）能绕过上面按名字写的规则，所以带 ~数字 的名字一并拒绝。
        Block("**/*~[0-9]*");
        // 工作台自己的禁区（数据文件夹、程序文件夹、各主体的专属文件夹）和服务器的密钥文件：工作目录把它们包在里面时，里面的东西照样碰不到。
        // 绝对路径要写成 //c/路径 的形式（真实的 Claude Code 2.1.332 上验证过：读、搜内容、列文件都会被挡住）
        foreach (var (path, _) in AgentTools.FencedFolders()) Block(Posix(path) + "/**");
        foreach (var file in AgentTools.FencedFiles()) Block(Posix(file));

        return new JsonObject
        {
            ["permissions"] = new JsonObject
            {
                ["deny"] = deny,
                // 每一条命令都要来问，包括它自认为“只读”的命令
                ["ask"] = new JsonArray("Bash", "PowerShell")
            }
        };
    }

    /// <summary>C:\work\x → //c/work/x：Claude Code 权限规则里写绝对路径的方式。</summary>
    static string Posix(string path) =>
        path.Length >= 2 && path[1] == ':' ? "//" + char.ToLowerInvariant(path[0]) + path.Substring(2).Replace('\\', '/') : path.Replace('\\', '/');

    static (JsonObject config, Dictionary<string, McpServer> byName) McpConfig(Agent agent, string cwd)
    {
        var servers = new JsonObject();
        var byName = new Dictionary<string, McpServer>(StringComparer.OrdinalIgnoreCase);
        var index = 0;
        foreach (var s in Mcp.ServersFor(agent))
        {
            index++;
            var name = new string((s.Name ?? "").Where(ch => ch < 128 && (char.IsLetterOrDigit(ch) || ch is '-' or '_')).ToArray());
            // “workpanel” 这个名字留给工作台自己的工具通道（见 ToolRelay），用户的服务不能占用
            if (name.Length == 0 || byName.ContainsKey(name) || name.Equals(ToolRelay.ServerName, StringComparison.OrdinalIgnoreCase))
                name = "server" + index;

            JsonObject entry;
            if (s.Transport == "http")
            {
                entry = new JsonObject { ["type"] = "http", ["url"] = (s.Url ?? "").Trim() };
                var headers = Mcp.ParsePairs(s.Headers, ':');
                if (headers.Count > 0) entry["headers"] = Pairs(headers);
            }
            else
            {
                // npx 这类命令在 Windows 上其实是 .cmd 脚本，要经 cmd 启动
                var program = Proc.Resolve(s.Command, cwd) ?? (s.Command ?? "").Trim();
                var args = new JsonArray();
                if (IsBatch(program))
                {
                    args.Add("/c");
                    args.Add(program);
                    program = "cmd";
                }
                foreach (var a in s.Args) args.Add(a);
                entry = new JsonObject { ["command"] = program, ["args"] = args };
                var env = Mcp.ParsePairs(s.Env, '=');
                if (env.Count > 0) entry["env"] = Pairs(env);
            }
            servers[name] = entry;
            byName[name] = s;
        }
        return (new JsonObject { ["mcpServers"] = servers }, byName);

        static JsonObject Pairs(Dictionary<string, string> pairs)
        {
            var o = new JsonObject();
            foreach (var (k, v) in pairs) o[k] = v;
            return o;
        }
    }

    static string RoleText(Agent agent, List<string> tools, string cwd)
    {
        var sb = new StringBuilder();
        sb.AppendLine($"你现在接入了用户的个人 AI 工作台，在这里的名字是「{agent.Name}」。");
        if (!string.IsNullOrWhiteSpace(agent.Role)) sb.AppendLine("用户给你的职责是：" + agent.Role.Trim());
        var boss = Org.Parent(agent);
        if (boss != null) sb.AppendLine($"你的上级是「{boss.Name}」，它或用户都可能给你布置任务。");
        sb.Append(AgentRunner.TeamNote(agent, ToolRelay.ToolPrefix));
        var servers = ServerTools.Brief(agent, ToolRelay.ToolPrefix);
        var panel = PanelTools.Brief(agent, ToolRelay.ToolPrefix);
        sb.AppendLine(tools.Count == 0
            ? servers.Length + panel.Length == 0 ? "在这里你只能对话，不能读写文件或运行命令。" : "在这里你不能读写用户电脑上的文件，也不能在用户电脑上运行命令。"
            : agent.FullLocal
                ? $"工作台的限制：你的文件工具（Read、Edit 等）只能访问工作目录 {cwd} 里的文件，密钥类文件（.env、.pem 等）除外；命令不受这个限制。" + AgentRunner.FullLocalNote
                : $"工作台的限制：你只能访问工作目录 {cwd} 里的文件，密钥类文件（.env、.pem 等）除外。" +
                  "修改文件、运行命令、使用外部服务前，用户可能需要先确认；被拒绝后不要重复尝试，直接告诉用户。");
        if (tools.Count > 0 && AgentRunner.SourceNote(agent, cwd) is { Length: > 0 } source) sb.AppendLine(source);
        if (servers.Length > 0) sb.AppendLine(servers);
        if (panel.Length > 0) sb.AppendLine(panel);
        sb.Append("请用用户使用的语言回答。");
        return sb.ToString();
    }

    static async Task<string> Turn(Agent agent, AiProfile ai, string text, Agent from, RunContext ctx, string resume, LiveRun live)
    {
        var ct = ctx.Cts.Token;
        var exe = Locate(ai) ?? Locate(ai, refresh: true) ?? throw new InvalidOperationException(NotFound);

        var cwd = Workspace(agent);
        var data = Path.GetFullPath(Store.Dir).TrimEnd('\\');
        // 工作目录可以把工作台自己的文件夹包在里面（启动它时会把那些文件夹设成禁区，见 Settings）；
        // 但工作目录本身就在禁区里面的话，它什么都碰不了，干脆说清楚。给没有文件权限的主体准备的那个空文件夹除外。
        if (AgentTools.WorkDirOf(agent) is { } own && own.Equals(cwd, StringComparison.OrdinalIgnoreCase) && AgentTools.FenceOf(cwd) != null)
            throw new InvalidOperationException(
                "这个主体的工作目录在工作台自己的程序或数据文件夹里，那里的东西 AI 一律不能碰。请到「AI 团队」里给它换一个工作目录（可以是包含它们的上一级文件夹）。");

        // 长内容都写进临时文件再把文件名传过去：不受命令行长度和转义的限制，令牌也不会出现在进程的命令行里
        var temp = Path.Combine(data, "tmp", "cc-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(temp);
        Process process = null;
        ToolRelay.Session relay = null;
        // 这一轮还要不要结果：被停止、Claude Code 退出、这一轮结束，都会让它取消；开着的确认框靠它自动关掉
        var turnGone = CancellationTokenSource.CreateLinkedTokenSource(ct);
        Action arrived = null;
        // 交过去了、它还没开始看的插话。结束时还没看的放回去，好说清楚没送到（或者重来的那一次接着交）
        var waiting = new Dictionary<string, LiveRun.Interjection>();
        try
        {
            var tools = ToolsFor(agent);
            var (mcp, mcpByName) = McpConfig(agent, cwd);
            // 工作台自己的工具（分配给它的服务器、允许它改的面板内容）：通过工作台自带的通道交给它，这一轮结束通道就关
            if (ToolRelay.ToolsFor(agent).Count > 0)
            {
                relay = ToolRelay.Open(agent, ctx, turnGone.Token);
                ((JsonObject)mcp["mcpServers"])[ToolRelay.ServerName] = relay.Entry;
            }
            var utf8 = new UTF8Encoding(false);
            File.WriteAllText(Path.Combine(temp, "settings.json"), Settings().ToJsonString(Json), utf8);
            File.WriteAllText(Path.Combine(temp, "role.txt"), RoleText(agent, tools, cwd), utf8);

            var args = new List<string>
            {
                "-p", "--output-format", "stream-json", "--input-format", "stream-json", "--verbose", "--include-partial-messages",
                "--permission-prompt-tool", "stdio",        // 需要许可的操作都来问工作台
                "--restricted", "--strict-mcp-config",      // 文件操作限制在工作目录内；不读用户和项目里的设置文件；只用工作台交给它的外部服务
                "--settings", Path.Combine(temp, "settings.json"),
                "--append-system-prompt-file", Path.Combine(temp, "role.txt"),
                "--tools", string.Join(",", tools)
            };
            if (mcpByName.Count > 0 || relay != null)
            {
                File.WriteAllText(Path.Combine(temp, "mcp.json"), mcp.ToJsonString(Json), utf8);
                args.Add("--mcp-config");
                args.Add(Path.Combine(temp, "mcp.json"));
            }
            if (!string.IsNullOrWhiteSpace(ai.Model)) { args.Add("--model"); args.Add(ai.Model.Trim()); }
            if (resume.Length > 0) { args.Add("--resume"); args.Add(resume); }

            await Net.ReadyAsync(ai, ct);
            process = Process.Start(Prepare(ai, exe, cwd, args, piped: true));
            lock (alive) alive.Add(process);
            // Exited 在线程池上触发；取消要回到界面线程上做，后面挂着的确认框、中继会话都只在界面线程上动。
            // 先挂上再打开事件：程序要是已经退出了，打开时就会马上报一次
            process.Exited += (_, _) => System.Windows.Application.Current?.Dispatcher.InvokeAsync(() =>
            {
                try { turnGone.Cancel(); } catch (ObjectDisposedException) { }
            });
            process.EnableRaisingEvents = true;

            var stderr = new StringBuilder();
            process.ErrorDataReceived += (_, e) =>
            {
                if (e.Data != null) lock (stderr) { if (stderr.Length < 6000) stderr.AppendLine(e.Data); }
            };
            process.BeginErrorReadLine();

            var stdin = process.StandardInput;
            // 往它的输入里写的地方不止一处（回答许可请求、用户插话、停止）：一次只让一处写。
            // 读它输出的那头（下面的循环）绝不能等着这里写完：它的输出没人读、塞满了管道，它就停下来，也不再收这边写过去的东西，
            // 两边互相等着谁也动不了（实测：工作台把两万字的写文件内容原样抄回去时就这样卡死过五十分钟）。
            // 万一还是写不进去（它自己卡住了），在对话里如实说一句，不让用户对着一直“在干活”干等
            var writing = new SemaphoreSlim(1, 1);
            var slowNoted = false;
            async Task Send(JsonObject message)
            {
                await writing.WaitAsync();
                try
                {
                    var write = WriteLine(message.ToJsonString(Json));
                    if (!slowNoted && await Task.WhenAny(write, Task.Delay(SlowWrite)) != write && !turnGone.IsCancellationRequested)
                    {
                        slowNoted = true;
                        System.Windows.Application.Current?.Dispatcher.InvokeAsync(() => Note(agent,
                            $"（工作台要交给 Claude Code 的话，{SlowWrite.TotalSeconds:0} 秒了还没送进去：它那边可能卡住了。可以再等一会儿，或者按「停止」。）"));
                    }
                    await write;
                }
                finally { writing.Release(); }
            }
            async Task WriteLine(string line)
            {
                await stdin.WriteLineAsync(line);
                await stdin.FlushAsync();
            }
            async Task TrySend(JsonObject message)
            {
                try { await Send(message); } catch { }
            }
            // 每条消息带上编号：新一点的版本会报告这条消息排队了、开始处理了、处理完了（command_lifecycle）
            static JsonObject UserMessage(string content) => new()
            {
                ["type"] = "user",
                ["uuid"] = Guid.NewGuid().ToString(),
                ["message"] = new JsonObject { ["role"] = "user", ["content"] = content },
                ["parent_tool_use_id"] = null,
                ["session_id"] = ""
            };
            static JsonObject Interrupt() => new()
            {
                ["type"] = "control_request", ["request_id"] = Guid.NewGuid().ToString("N"),
                ["request"] = new JsonObject { ["subtype"] = "interrupt" }
            };

            // 第一条也不等它写完就开始读：交下来的任务可能很长，它一启动就往外输出的话，同样会互相等着。
            // 写不进去说明它已经退出了，下面读到头就会按它留下的报错说明
            _ = TrySend(UserMessage(from != null ? $"【上级「{from.Name}」交给你的任务】\n{text}" : text));

            // 用户点“停止”：先请它自己收尾，三秒后还没停就强制结束。
            // 交过去的插话还排着队时不能这样：“停下”会让它马上接着处理那句话（实测），所以直接结束它
            var running = process;
            using var registration = ct.Register(() =>
            {
                if (waiting.Count > 0)
                {
                    try { if (!running.HasExited) running.Kill(entireProcessTree: true); } catch { }
                    return;
                }
                _ = TrySend(Interrupt());
                _ = Task.Delay(3000).ContinueWith(_ => { try { if (!running.HasExited) running.Kill(entireProcessTree: true); } catch { } });
            });

            var turn = new ClaudeTurn(agent, ctx, cwd, mcpByName, ai.IsPlan ? PlanHost(ai) : "Claude", relay, turnGone.Token);

            // 用户插话。它会报告处理进度时，插话马上交给它：它做完手头这一步就会看到，正好在收尾的话就接着另起一段。
            // “打断”先请它停下、再交话（实测：它闲着时“停下”什么也不做；正在做时停下这一段，排着队的话随后另起一段）。
            // 不报告进度的旧版本：“打断”照样马上请它停下，话等这一段结束再交给它。
            var progress = false;
            var busy = true;            // 它正在处理某一段（第一条消息一发出去就算）
            var asked = new HashSet<LiveRun.Interjection>();                // 已经为它请过“停下”的打断
            // 请它停下：只是排进写的队里，不等写完（Send 一调用就排上队，写出去的先后就是调用的先后）
            void StopFor(LiveRun.Interjection note)
            {
                if (!note.Interrupt || !asked.Add(note)) return;
                turn.Cutting = true;        // 这一段里请它停下过（这一段若以“执行中出错”结束，就是被用户打断的）
                _ = TrySend(Interrupt());
            }
            async Task Pass()
            {
                // 用户已经点了停止：攒着的不再交过去（它会马上接着处理），留着，最后说清楚没送到
                if (ct.IsCancellationRequested) return;
                // 先全部记下再写：它报告“开始处理”可能比这边写完还快；这边等着写的时候，读结果的那头也不会以为没事了
                var batch = live.Take().Select(n => (note: n, message: UserMessage(n.Text))).ToList();
                foreach (var (note, message) in batch) waiting[Str(message["uuid"])] = note;
                // 这一批全部排上队再等：中间不等，后来的插话就不会抢到前面去
                var writes = new List<Task>();
                foreach (var (note, message) in batch)
                {
                    StopFor(note);
                    writes.Add(Send(message));
                }
                for (var i = 0; i < writes.Count; i++)
                {
                    try { await writes[i]; }
                    catch
                    {
                        // 没写进去的放回去。这一轮可能已经收尾、把 waiting 里的都放回去过了，那样这里就不再放第二遍
                        live.Back(batch.Skip(i).Where(b => waiting.Remove(Str(b.message["uuid"]))).Select(b => b.note).ToList());
                        foreach (var later in writes.Skip(i + 1)) _ = later.ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
                        throw;
                    }
                }
            }
            async Task PassQuietly()
            {
                try { await Pass(); }
                catch { }       // 它已经退出了：没交出去的已经放回去
            }
            async Task OnArrived()
            {
                try
                {
                    if (progress) await Pass();
                    else foreach (var note in live.Pending.ToList()) StopFor(note);
                }
                catch { }       // 它已经退出了：没交出去的在最后放回去
            }
            arrived = () => _ = OnArrived();
            live.Arrived += arrived;
            if (live.HasPending) arrived();     // 它启动的时候用户就插了话

            JsonObject result = null;
            var cutLast = false;        // 最后那一段是被用户打断的
            var reminders = 0;          // 还有下级的汇报没验收就想结束时，工作台提醒过它几次
            // 这一轮完了：没有在处理的段落，没有交过去还没开始看的插话，也没有攒着的
            bool Done() => !busy && waiting.Count == 0 && !live.HasPending;
            while (true)
            {
                var line = await process.StandardOutput.ReadLineAsync();
                if (line == null) break;
                if (line.Length == 0 || line[0] != '{') continue;
                JsonObject message;
                try { message = JsonNode.Parse(line) as JsonObject; }
                catch { continue; }
                if (message == null) continue;

                if (Str(message["type"]) == "command_lifecycle")
                {
                    progress = true;
                    var state = Str(message["state"]);
                    if (state == "started")
                    {
                        if (!busy) turn.Cutting = false;     // 新的一段开始了：之前那个“停下”落了空
                        busy = true;
                    }
                    if (state != "queued" && waiting.Remove(Str(message["command_uuid"]), out var seen))
                    {
                        if (state == "cancelled") LiveRun.Lost(seen, "Claude Code 把它取消了");
                        else LiveRun.Delivered(seen);
                    }
                    // 不等写完（见 Send 的说明）。Pass 在写之前就把要交的话全记进了 waiting，下面判断“完了没有”照样准
                    if (live.HasPending) _ = PassQuietly();
                    // 交过去的话被它取消了、又没有别的事：不等了（它闲着，不会再有结果）
                    if (result != null && Done()) break;
                    continue;
                }

                var r = turn.Handle(message, Send);
                if (r == null) continue;
                result = r;
                busy = false;
                cutLast = turn.Cutting && Str(r["subtype"]) == "error_during_execution";
                turn.Cutting = false;
                // 上级验收：交下去的事还有汇报没验收就要结束了，提醒它（最多三次，再不验收就照实说明）
                if (Done() && !ct.IsCancellationRequested && !Flag(r["is_error"]) && AgentRunner.Unreviewed(agent, ctx) is { Length: > 0 } names)
                {
                    if (reminders < 3)
                    {
                        reminders++;
                        Note(agent, $"（工作台提醒它：{names}的汇报还没有验收）");
                        turn.NextSegment(false);
                        busy = true;            // 提醒交过去了：它会接着另起一段（不等写完，见 Send 的说明）
                        _ = TrySend(UserMessage(AgentRunner.Reminder(names, ToolRelay.ToolPrefix)));
                        continue;
                    }
                    Note(agent, $"（提醒了 3 次，它还是没有验收{names}的汇报就结束了。需要的话请让它接着检查。）");
                }
                // 没有要接着处理的插话，或者用户点了“停止”（排着队的插话不再接着处理）：这一轮完了
                if (Done() || ct.IsCancellationRequested) break;

                // 还有：这一段到此为止，接下来的回答另起一个气泡
                if (Flag(r["is_error"]) && !cutLast)
                {
                    var detail = turn.ErrorText.Length > 0 ? turn.ErrorText
                        : Str(r["result"]) is { Length: > 0 } said ? said
                        : string.Join("；", (r["errors"] as JsonArray)?.Select(Str).Where(e => e.Length > 0) ?? Enumerable.Empty<string>());
                    Note(agent, "（这一段没有做完：" + Clip(detail.Length > 0 ? detail : "Claude Code 没有说原因", 300) + "。接着处理你插的话。）");
                }
                turn.NextSegment(cutLast);
                if (!progress && live.HasPending)
                {
                    var notes = live.Take();
                    // 这里可以等写完：一段刚结束，它闲着在读输入、不往外写，不会互相卡住
                    try { await Send(UserMessage(string.Join("\n\n", notes.Select(n => n.Text)))); }
                    catch { live.Back(notes); break; }
                    busy = true;
                    foreach (var given in notes) LiveRun.Delivered(given);
                }
            }

            // 这一轮到此为止：还开着的确认框马上关掉，晚到的许可请求不再答（它的输入马上就关了）
            try { turnGone.Cancel(); } catch (ObjectDisposedException) { }
            try { stdin.Close(); } catch { }
            using (var grace = new CancellationTokenSource(TimeSpan.FromSeconds(5)))
            {
                try { await process.WaitForExitAsync(grace.Token); }
                catch (OperationCanceledException) { try { process.Kill(entireProcessTree: true); } catch { } }
            }
            ct.ThrowIfCancellationRequested();

            string errorText;
            lock (stderr) errorText = stderr.ToString().Trim();
            if (result == null)
                throw new InvalidOperationException(Friendly(errorText.Length > 0 ? errorText : "Claude Code 没有给出结果就退出了。"));

            var errors = (result["errors"] as JsonArray)?.Select(Str).Where(s => s.Length > 0).ToList() ?? new();
            if (errors.Any(e => e.Contains("No conversation found", StringComparison.OrdinalIgnoreCase))) throw new SessionLost();

            var resultText = Str(result["result"]);
            if (turn.AuthFailed || resultText.StartsWith("Not logged in", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException(ai.IsPlan
                    ? $"{PlanHost(ai)} 没有接受这个套餐密钥。请到「设置 → AI 接入」选中「{ai.Name}」检查：套餐有专用的密钥，和按量计费的密钥不通用，国内版和国际版也不通用。"
                    : NotLoggedIn);

            // 记下它那边的会话编号，下一轮接着聊
            var session = Str(result["session_id"]);
            if (session.Length > 0)
            {
                agent.AcpSessionId = session;
                agent.AcpSessionAi = ai.Id;
            }

            // 最后那一段是用户“打断”停下的（它的插话没能接着处理）：不当成出错
            if (Flag(result["is_error"]) && !cutLast)
            {
                var detail = turn.ErrorText.Length > 0 ? turn.ErrorText
                    : resultText.Length > 0 ? resultText
                    : errors.Count > 0 ? string.Join("；", errors)
                    : errorText;
                throw new InvalidOperationException(Friendly(detail, turn.ErrorKind, ai.IsPlan ? PlanHost(ai) : null));
            }

            var note = Str(result["subtype"]) switch
            {
                "error_max_turns" => "（Claude Code 这一轮已经连续操作了太多步，先停下了。需要的话请让它继续。）",
                "error_max_budget_usd" => "（达到了设定的花费上限，Claude Code 停下了。）",
                _ => Str(result["stop_reason"]) == "refusal" ? "（模型拒绝了这次请求）" : null
            };
            if (note != null) Note(agent, note);

            var final = turn.LastText.Length > 0 ? turn.LastText : resultText;
            if (final.Length == 0 && note == null && !cutLast) Note(agent, "（Claude Code 没有返回文字）");
            return final;
        }
        finally
        {
            if (arrived != null) live.Arrived -= arrived;
            live.Back(waiting.Values.ToList());
            waiting.Clear();        // 还在写的那几句写失败时，就不会再放回去第二遍
            try { turnGone.Cancel(); } catch (ObjectDisposedException) { }
            relay?.Dispose();       // 这一轮的口令作废
            if (process != null)
            {
                try { if (!process.HasExited) process.Kill(entireProcessTree: true); } catch { }
                lock (alive) alive.Remove(process);
                process.Dispose();
            }
            try { Directory.Delete(temp, true); } catch { }
            turnGone.Dispose();
        }
    }

    /// <param name="plan">套餐模式下是套餐接口的主机名，否则为 null（用的是 Claude 账号）。</param>
    static string Friendly(string detail, string kind = "", string plan = null)
    {
        detail = (detail ?? "").Trim();
        if (detail.Contains("unknown option", StringComparison.OrdinalIgnoreCase))
            return "这台电脑上的 Claude Code 版本太旧，不认识工作台需要的启动参数。请把 Claude Code 升级到最新版再试。\n" + Clip(detail, 300);
        var who = plan ?? "Claude";
        return kind switch
        {
            "rate_limit" => (plan != null ? $"已达到 {who} 套餐的用量上限，或请求太频繁：" : "已达到 Claude 的用量上限，或请求太频繁：") + Clip(detail, 400),
            "billing_error" or "account_on_hold" => (plan != null ? $"{who} 的套餐或账号状态有问题：" : "Claude 账号的付费或状态有问题：") + Clip(detail, 400),
            "overloaded" or "server_error" => $"{who} 的服务暂时不可用：" + Clip(detail, 400),
            _ => (plan != null ? $"Claude Code 报告（接口：{who}）：" : "Claude Code 报告：") + Clip(detail, 600)
        };
    }
}
