using System.Text;

namespace Workpanel;

/// <summary>
/// AI 主体对服务器能用的工具，以及每个工具背后的权限检查。和电脑上的文件工具是同一套规矩：
///
///  - 用户在「AI 团队」里把哪台服务器分配给了这个主体、给到哪一档，它才能用到哪一档；没分配的服务器连名字都看不到。
///    只能查看 → 用量、目录、文件内容；可以改文件 → 再加新建和修改文件；可以运行命令 → 再加运行命令。
///  - 每一次改文件、每一条命令都要用户在确认框里点“允许”，没有“本轮都允许”；改之前原文件先备份到这台电脑上。
///  - 服务器的身份指纹必须是用户亲自确认过的。AI 的工具永远不会替用户确认指纹，对不上就不连。
///  - 服务器的密码、密钥从不出现在给 AI 的任何内容里；保存登录密钥、账号密码的文件（.ssh、.env、*.pem、/etc/shadow…）不让读写，
///    而且先把路径里的链接解开再检查，免得换个名字绕过去。
/// </summary>
public static class ServerTools
{
    const int MaxFileBytes = 2 * 1024 * 1024;
    const int DefaultReadLines = 400;
    const int MaxReadLines = 2000;
    const int MaxListEntries = 500;
    const int MaxCommandOutput = 20000;
    const int CommandTimeoutSeconds = 120;

    public static bool IsServerTool(string name) => name != null && name.StartsWith("server_");

    public static ServerAccess AccessOf(Agent a, ServerProfile s) =>
        a.Servers.FirstOrDefault(g => g.ServerId == s.Id)?.Access ?? ServerAccess.None;

    /// <summary>用户分配给这个主体的服务器（已经删掉的服务器不算）。</summary>
    public static List<(ServerProfile server, ServerAccess access)> Granted(Agent a) =>
        Store.Config.Servers.Select(s => (server: s, access: AccessOf(a, s))).Where(x => x.access > ServerAccess.None).ToList();

    /// <summary>用户对这台服务器“完全放开”了：改文件、运行命令都直接执行，不弹确认框。只在“可以改文件、运行命令”这一档上才算数。</summary>
    public static bool Unconfirmed(Agent a, ServerProfile s) =>
        a.Servers.FirstOrDefault(g => g.ServerId == s.Id) is { Access: ServerAccess.EditAndRun, NoConfirm: true };

    /// <summary>给 AI 和审计记录看的一句话：它对这台服务器能做到哪一步。</summary>
    public static string AccessText(Agent a, ServerProfile s) =>
        Unconfirmed(a, s) ? FullText : AccessText(AccessOf(a, s));

    public const string FullText = "完全放开（改文件、运行命令都直接执行，不再经过用户确认；改文件前仍会备份）";

    public static string AccessText(ServerAccess access) => access switch
    {
        ServerAccess.ReadOnly => "只能查看（含固定的只读安全巡检）",
        ServerAccess.Edit => "可以改文件（每次修改要用户确认）",
        ServerAccess.EditAndRun => "可以改文件、运行命令（每次都要用户确认）",
        _ => "不能用"
    };

    // ───────────────────────── 工具清单 ─────────────────────────

    public static List<ToolDef> For(Agent a)
    {
        var tools = new List<ToolDef>();
        var granted = Granted(a);
        if (granted.Count == 0) return tools;
        var most = granted.Max(g => g.access);

        var which = AgentTools.P("server", "string", "服务器的名称（用 server_list 查看）。只分配给你一台时可以不填", false);

        tools.Add(AgentTools.Def("server_list", "列出用户分配给你的服务器、你对每台的权限，以及用户此刻在「服务器」栏目里正在看哪台服务器的哪个文件。"));
        tools.Add(AgentTools.Def("server_status", "查看一台服务器此刻的 CPU、负载、内存、硬盘使用情况。", which));
        tools.Add(AgentTools.Def("server_list_files", "列出服务器上某个文件夹里的文件和子文件夹。",
            which, AgentTools.P("path", "string", "文件夹的完整路径，比如 /var/www；留空表示这台服务器设置的起始目录", false)));
        tools.Add(AgentTools.Def("server_read_file",
            "读取服务器上的一个文本文件，返回带行号的内容。大文件请分段读；看日志这类只关心结尾的文件，用 tail_lines。",
            which,
            AgentTools.P("path", "string", "文件的完整路径，比如 /etc/nginx/nginx.conf", true),
            AgentTools.P("start_line", "integer", "从第几行开始，默认 1", false),
            AgentTools.P("max_lines", "integer", $"最多读多少行，默认 {DefaultReadLines}", false),
            AgentTools.P("tail_lines", "integer", "只看文件最后多少行（填了它就忽略 start_line 和 max_lines）", false)));

        tools.Add(AgentTools.Def("server_security_check",
            "对一台服务器做一次安全巡检，看有没有被入侵的痕迹：最近的登录和失败的登录、能登录的账号和 uid 为 0 的账号、登录公钥（只看指纹）、" +
            "监听的端口和已建立的连接、最忙的进程、从临时目录或已删除文件运行的程序、定时任务、开机启动的服务、最近三天被改过的系统文件、" +
            "临时目录里的可执行文件、预加载库。要运行的命令由工作台写死、全部只读，所以不用用户逐条确认；结果是原始输出，交给你分析。" +
            "发现可疑的要明确指出、说明依据，不要自己动手修改服务器。",
            which));

        // 只有用户对其中某台完全放开了，才在说明里提这一句；没有的话说明和以前一字不差
        var anyFull = granted.Any(g => Unconfirmed(a, g.server));
        if (most >= ServerAccess.Edit)
        {
            tools.Add(AgentTools.Def("server_write_file",
                "在服务器上新建文件，或用给定内容整个覆盖已有文件。只改一小处时请用 server_edit_file。" +
                "用户会先看到内容并决定是否允许" + (anyFull ? "（用户对这台服务器完全放开时直接写入）" : "") + "；覆盖前原文件会自动备份。",
                which,
                AgentTools.P("path", "string", "文件的完整路径", true),
                AgentTools.P("content", "string", "文件的完整内容", true)));
            tools.Add(AgentTools.Def("server_edit_file",
                "把服务器上某个文件里的一段文字替换成另一段。old_text 必须和文件里的内容完全一致，且只出现一次。" +
                "用户会先看到改动并决定是否允许" + (anyFull ? "（用户对这台服务器完全放开时直接修改）" : "") + "；修改前原文件会自动备份。",
                which,
                AgentTools.P("path", "string", "文件的完整路径", true),
                AgentTools.P("old_text", "string", "要被替换的原文", true),
                AgentTools.P("new_text", "string", "替换成的新内容", true)));
        }

        if (most >= ServerAccess.EditAndRun)
            tools.Add(AgentTools.Def("server_run_command",
                "在服务器上运行一条 Linux 命令（比如重启服务、看进程）。每一条都要用户点头才会执行" + (anyFull ? "（用户对这台服务器完全放开时直接执行）" : "") + "，" +
                $"最长运行 {CommandTimeoutSeconds} 秒；不要运行需要中途输入的命令。",
                which,
                AgentTools.P("command", "string", "要运行的命令", true),
                AgentTools.P("folder", "string", "在哪个文件夹里运行，留空表示登录后的主目录", false)));

        return tools;
    }

    static string Named(ToolCall c) => string.IsNullOrWhiteSpace(c.Str("server")) ? "服务器" : $"服务器「{c.Str("server")}」";

    public static string Describe(ToolCall c) => c.Name switch
    {
        "server_list" => "查看分配给它的服务器",
        "server_status" => $"查看{Named(c)}的用量",
        "server_list_files" => $"列出{Named(c)}上的文件夹 {(string.IsNullOrWhiteSpace(c.Str("path")) ? "（起始目录）" : c.Str("path"))}",
        "server_read_file" => $"读取{Named(c)}上的文件 {c.Str("path")}",
        "server_security_check" => $"对{Named(c)}做安全巡检（固定的只读检查）",
        "server_write_file" => $"写入{Named(c)}上的文件 {c.Str("path")}",
        "server_edit_file" => $"修改{Named(c)}上的文件 {c.Str("path")}",
        "server_run_command" => $"在{Named(c)}上运行命令：{Clip(c.Str("command"), 80)}",
        _ => $"调用 {c.Name}"
    };

    /// <summary>写进系统提示里的几句说明：有哪些服务器、各是什么权限、用户正在看什么。只是说明，限制由下面的代码强制执行。</summary>
    /// <param name="prefix">工具名前面多出来的一段（经工作台自带通道交给 Claude Code 时，名字前会多 mcp__workpanel__）。</param>
    public static string Brief(Agent a, string prefix = "")
    {
        var granted = Granted(a);
        if (granted.Count == 0) return "";
        var sb = new StringBuilder();
        sb.AppendLine($"用户把这些服务器（Linux，通过 SSH 连接）分配给了你，用名字以 {prefix}server_ 开头的工具操作（先用 {prefix}server_list 看一眼）：");
        foreach (var (server, _) in granted)
            sb.AppendLine($"- 「{server.Name}」：{AccessText(a, server)}");
        var full = granted.Where(g => Unconfirmed(a, g.server)).Select(g => "「" + g.server.Name + "」").ToList();
        sb.AppendLine("服务器上的路径都写完整路径（以 / 开头）。" +
                      (full.Count == granted.Count ? "" : (full.Count > 0 ? "除了下面说的完全放开的服务器，" : "") + "修改文件和运行命令每次都要用户确认，被拒绝时不要重复尝试；") +
                      (a.CommandsUnconfirmed && AgentTools.WorkDirOf(a) != null
                          ? "工作台不会把服务器的密码和密钥交给你，也不要向用户索要，或用命令去本机读取。"
                          : "服务器的密码和密钥你看不到，也不要向用户索要。"));
        if (full.Count > 0)
            sb.AppendLine($"用户对{string.Join("、", full)}完全放开了：在上面改文件、运行命令都会直接执行，没有人替你逐条把关。" +
                          "动手前先想清楚影响；删除数据、停掉正在用的服务、改登录和防火墙设置这类不好撤销的操作，只在用户明确要求时才做。");
        sb.AppendLine($"检查服务器有没有被入侵、做日常安全巡检时，先用 {prefix}server_security_check：它只读、不需要用户逐条确认，" +
                      "定时任务里用户不在电脑前也能做完。确实需要更多信息时，再用读文件的工具；尽量不要为巡检去运行别的命令。");
        var viewing = Viewing(a);
        if (viewing.Length > 0) sb.AppendLine(viewing);
        return sb.ToString().TrimEnd();
    }

    /// <summary>用户此刻在「服务器」栏目里看的东西（只有那台服务器分配给了这个主体才说）。</summary>
    static string Viewing(Agent a)
    {
        var server = Store.FindServer(ServerView.ServerId);
        if (server == null || AccessOf(a, server) == ServerAccess.None) return "";
        if (ServerView.File.Length > 0)
            return $"用户此刻在「服务器」栏目里打开着「{server.Name}」上的文件 {ServerView.File}。他说“这个文件”时多半指它。";
        if (ServerView.Folder.Length > 0)
            return $"用户此刻在「服务器」栏目里看着「{server.Name}」上的文件夹 {ServerView.Folder}。";
        return $"用户此刻在「服务器」栏目里看着「{server.Name}」。";
    }

    // ───────────────────────── 执行 ─────────────────────────

    static ToolOutcome Refuse(string text, string brief = null) => ToolOutcome.Fail(text, brief ?? "已拒绝：" + text);

    public static async Task<ToolOutcome> ExecuteAsync(Agent a, ToolCall call, RunContext ctx)
    {
        if (call.Name == "server_list") return List(a);

        // 是哪台服务器：只在分配给这个主体的服务器里找
        var granted = Granted(a);
        var wanted = (call.Str("server") ?? "").Trim();
        var names = string.Join("、", granted.Select(g => "「" + g.server.Name + "」"));
        (ServerProfile server, ServerAccess access) pick;
        if (wanted.Length == 0)
        {
            if (granted.Count != 1) return Refuse($"分配给你的服务器不止一台，请用 server 参数说明是哪一台：{names}。", "没说是哪台服务器");
            pick = granted[0];
        }
        else
        {
            pick = granted.FirstOrDefault(g => string.Equals(g.server.Name.Trim(), wanted, StringComparison.OrdinalIgnoreCase));
            if (pick.server == null)
                return Refuse($"没有分配给你名叫「{wanted}」的服务器。你能用的有：{names}。如确实需要别的服务器，请让用户在「AI 团队」里分配给你。", "没有分配这台服务器");
        }
        var (server, access) = pick;

        var need = call.Name switch
        {
            "server_write_file" or "server_edit_file" => ServerAccess.Edit,
            "server_run_command" => ServerAccess.EditAndRun,
            _ => ServerAccess.ReadOnly
        };
        if (access < need)
            return Refuse($"你对服务器「{server.Name}」的权限是“{AccessText(a, server)}”，不能{(need == ServerAccess.Edit ? "修改文件" : "运行命令")}。" +
                          "如确实需要，请让用户在「AI 团队」里调整。", "权限不够，已拒绝");

        // 服务器的身份只能由用户亲自确认：没确认过，或者和确认过的对不上，都不连
        if (server.Problem.Length > 0)
            return Refuse($"服务器「{server.Name}」{server.Problem}。请告诉用户到「设置 → 服务器」里补上。", "服务器还没设置好");
        if (server.HostKey.Length == 0)
            return Refuse($"服务器「{server.Name}」还没有连接过，它的身份指纹需要用户亲自确认。请告诉用户：到「服务器」栏目里选中它、点一次“连接”。",
                "服务器身份还没确认");

        try
        {
            return call.Name switch
            {
                "server_status" => await Status(server),
                "server_security_check" => await SecurityCheck(server, ctx),
                "server_list_files" => await ListFiles(server, call),
                "server_read_file" => await ReadFile(server, call),
                "server_write_file" => await WriteFile(a, server, call, ctx),
                "server_edit_file" => await EditFile(a, server, call, ctx),
                "server_run_command" => await RunCommand(a, server, call, ctx),
                _ => ToolOutcome.Fail("没有这个工具。")
            };
        }
        catch (UnknownHostKey)
        {
            return Refuse($"服务器「{server.Name}」出示的身份指纹和用户确认过的不一样，为了安全没有连接。请告诉用户：到「服务器」栏目里点“连接”查看原因。",
                "服务器身份对不上，没有连接");
        }
        catch (ServerException ex)
        {
            return ToolOutcome.Fail($"服务器「{server.Name}」：{ex.Message}", ex.Message);
        }
    }

    static ToolOutcome List(Agent a)
    {
        var granted = Granted(a);
        if (granted.Count == 0) return ToolOutcome.Ok("用户还没有分配服务器给你。", "没有服务器");
        var sb = new StringBuilder("分配给你的服务器：\n");
        foreach (var (server, _) in granted)
            sb.AppendLine($"- 「{server.Name}」（{server.Summary}）：{AccessText(a, server)}；" +
                          (server.Connected ? "已连接" : server.HostKey.Length == 0 ? "还没连接过（需要用户先在「服务器」栏目里点“连接”确认它的身份）" : "没有连着，用到时会自动连接") +
                          $"；起始目录 {ServerPath.Normalize(server.StartDir)}");
        var viewing = Viewing(a);
        if (viewing.Length > 0) sb.AppendLine(viewing);
        return ToolOutcome.Ok(sb.ToString().TrimEnd(), $"{granted.Count} 台");
    }

    static async Task<ToolOutcome> Status(ServerProfile s)
    {
        var stats = await ServerLink.For(s).StatsAsync();
        var text = $"服务器「{s.Name}」（主机名 {stats.HostName}，{stats.System}，{stats.Cores} 核）此刻：\n" +
                   $"- CPU：{(stats.Cpu == null ? "暂时读不到" : $"{stats.Cpu:0}%")}\n" +
                   $"- 负载（1 / 5 / 15 分钟）：{stats.Load1:0.00} / {stats.Load5:0.00} / {stats.Load15:0.00}\n" +
                   $"- 内存：已用 {ByteSize.Text(stats.MemUsed)}，共 {ByteSize.Text(stats.MemTotal)}（{stats.MemPercent:0}%）\n" +
                   $"- 硬盘（根目录 /）：已用 {ByteSize.Text(stats.DiskUsed)}，共 {ByteSize.Text(stats.DiskTotal)}（{stats.DiskPercent:0}%）";
        return ToolOutcome.Ok(text, $"CPU {(stats.Cpu == null ? "—" : $"{stats.Cpu:0}%")}，内存 {stats.MemPercent:0}%，硬盘 {stats.DiskPercent:0}%");
    }

    // ───────────────────────── 安全巡检 ─────────────────────────

    /// <summary>
    /// 安全巡检要运行的命令。由工作台写死、全部只读，AI 只能决定“对哪台服务器做一次”，改不了内容，所以不用用户逐条确认。
    /// 有意不看的：/etc/shadow、私钥、进程的完整命令行和环境变量（里面常有密码），登录公钥只看指纹。
    /// 有些项要 root 才看得全；不同的 Linux 发行版缺某个命令时，那一项会报错，其他项照常。
    /// </summary>
    internal const string AuditScript = """
        export LC_ALL=C
        sec() { printf '\n=== %s ===\n' "$1"; }
        logs() { (tail -q -n 20000 /var/log/auth.log /var/log/secure 2>/dev/null || journalctl -u ssh -u sshd --no-pager -n 5000 2>/dev/null); }
        sec 'system'; uname -a 2>&1; uptime 2>&1; date 2>&1; id 2>&1
        sec 'logged in now'; who 2>&1 | head -n 30
        sec 'recent logins'; (last -a -n 30 2>/dev/null || last -n 30 2>&1) | head -n 35
        sec 'recent failed logins'; lastb -a -n 20 2>&1 | head -n 25
        sec 'ssh log: accepted and failed logins'; logs | grep -E 'Accepted|Failed password|Invalid user' | tail -n 40
        sec 'failed ssh logins by source address'; logs | grep -E 'Failed password|Invalid user' | grep -oE 'from [0-9a-fA-F:.]+' | sort | uniq -c | sort -rn | head -n 15
        sec 'accounts that can log in'; awk -F: '$7 !~ /(nologin|false|sync|shutdown|halt)$/ {print $1":"$3":"$6":"$7}' /etc/passwd 2>&1
        sec 'accounts with uid 0'; awk -F: '$3 == 0 {print $1}' /etc/passwd 2>&1
        sec 'account and sudo files'; ls -la /etc/passwd /etc/shadow /etc/group /etc/sudoers /etc/sudoers.d 2>&1
        sec 'login keys (fingerprints only)'; for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do [ -f "$f" ] && { ls -la "$f"; ssh-keygen -lf "$f" 2>&1; }; done
        sec 'listening ports'; (ss -tulpn 2>/dev/null || netstat -tulpn 2>&1) | head -n 60
        sec 'established connections'; (ss -tnp state established 2>/dev/null || netstat -tnp 2>/dev/null | grep ESTAB) | head -n 40
        sec 'busiest processes'; ps -eo pid,user,pcpu,pmem,etime,comm --sort=-pcpu 2>&1 | head -n 15
        sec 'programs running from temporary folders or deleted files'; ls -l /proc/[0-9]*/exe 2>/dev/null | grep -E '/tmp/|/dev/shm/|/var/tmp/|\(deleted\)' | head -n 20
        sec 'scheduled jobs'; grep -vhE '^[[:space:]]*(#|$)' /etc/crontab 2>/dev/null; ls -la /etc/cron.d 2>&1; for u in $(cut -d: -f1 /etc/passwd); do crontab -l -u "$u" 2>/dev/null | grep -vE '^[[:space:]]*(#|$)' | sed "s/^/$u: /"; done
        sec 'enabled services'; systemctl list-unit-files --type=service --state=enabled --no-pager 2>&1 | head -n 60
        sec 'system files changed in the last 3 days'; find /etc /bin /sbin /usr/bin /usr/sbin /usr/local/bin /lib/systemd /usr/lib/systemd -xdev -type f -mtime -3 2>/dev/null | head -n 40
        sec 'executable files in temporary folders'; find /tmp /var/tmp /dev/shm -xdev -type f -perm -u+x 2>/dev/null | head -n 30
        sec 'preloaded libraries'; cat /etc/ld.so.preload 2>&1
        sec 'disk'; df -h 2>&1
        """;

    const int MaxAuditOutput = 60000;

    static async Task<ToolOutcome> SecurityCheck(ServerProfile s, RunContext ctx)
    {
        var result = await ServerLink.For(s).RunAsync(AuditScript.Replace("\r\n", "\n"), 240, ctx?.Token ?? default);
        var text = (result.Output + (result.Error.Trim().Length > 0 ? "\n" + result.Error : "")).Replace("\r\n", "\n").Trim();
        var cut = text.Length > MaxAuditOutput;
        if (cut) text = text.Substring(0, MaxAuditOutput);
        var head = $"服务器「{s.Name}」的安全巡检结果（命令由工作台固定、全部只读；登录账号是 {s.User}，" +
                   (s.User == "root" ? "能看到全部内容" : "不是 root，有些项可能看不全") + "）。" +
                   (result.TimedOut ? "巡检超过 4 分钟，被停下了，下面是已经拿到的部分。" : "") +
                   (cut ? $"输出太长，只保留了前 {MaxAuditOutput:N0} 字。" : "") +
                   "\n请逐项判断有没有入侵的迹象（陌生的登录来源、新增的账号或公钥、陌生的监听端口和连接、从临时目录运行的程序、可疑的定时任务、近期被改的系统文件等），" +
                   "说明依据；某一项报错或为空只说明这台服务器缺那个命令或没有那类记录。\n\n";
        return ToolOutcome.Ok(head + text, result.TimedOut ? "巡检超时，只拿到一部分" : "巡检完成");
    }

    // ───────────────────────── 文件 ─────────────────────────

    /// <summary>这个路径是不是通常保存登录密钥、账号密码的地方；是的话说明原因。</summary>
    internal static string SecretReason(string path)
    {
        path = ServerPath.Normalize(path);
        var lower = path.ToLowerInvariant();
        var parts = lower.Split('/', StringSplitOptions.RemoveEmptyEntries);
        var name = parts.Length > 0 ? parts[^1] : "";
        if (parts.Contains(".ssh") || parts.Contains(".gnupg")) return "这是存放登录密钥的文件夹";
        if (lower is "/etc/shadow" or "/etc/shadow-" or "/etc/gshadow" or "/etc/gshadow-" || lower.StartsWith("/etc/sudoers"))
            return "这是系统保存账号密码和管理员权限的文件";
        if (name.StartsWith("ssh_host_") && name.EndsWith("_key")) return "这是服务器自己的身份密钥";
        if (name is ".netrc" or ".pgpass" or ".git-credentials" or "authorized_keys") return "这类文件保存登录凭据";
        if (AgentTools.LooksLikeKeyName(name)) return "这类文件通常保存密钥";
        return null;
    }

    /// <summary>
    /// 把模型给的路径整理成完整路径，并做密钥检查——按它写的名字查一遍，再按解开链接后的真实位置查一遍。
    /// 不允许时 refused 说明原因。
    /// </summary>
    static async Task<(string path, string real, ToolOutcome refused)> Safe(ServerProfile s, string given)
    {
        if (string.IsNullOrWhiteSpace(given) || !given.Trim().Replace('\\', '/').StartsWith("/"))
            return (null, null, Refuse("服务器上的路径要写完整路径（以 / 开头）。", "路径不完整"));
        var path = ServerPath.Normalize(given);
        var reason = SecretReason(path);
        var real = path;
        if (reason == null)
        {
            real = await ServerLink.For(s).RealPathAsync(path);
            reason = SecretReason(real);
            if (reason != null) reason += $"（{path} 是一个链接，实际指向 {real}）";
        }
        return reason == null
            ? (path, real, null)
            : (null, null, Refuse($"{reason}，不允许 AI 读写。需要的话请用户自己在「服务器」栏目里处理。", "密钥类文件，已拒绝"));
    }

    static string Where(string path, string real) => real == path ? path : $"{path}（是一个链接，实际位置 {real}）";

    static async Task<ToolOutcome> ListFiles(ServerProfile s, ToolCall call)
    {
        var path = ServerPath.Normalize(string.IsNullOrWhiteSpace(call.Str("path")) ? s.StartDir : call.Str("path"));
        var entries = await ServerLink.For(s).ListAsync(path);
        var sb = new StringBuilder($"{path} 下共 {entries.Count} 项");
        if (entries.Count > MaxListEntries) sb.Append($"，只列出前 {MaxListEntries} 项");
        sb.AppendLine("：");
        foreach (var e in entries.Take(MaxListEntries))
            sb.AppendLine(e.IsDir ? $"{e.Name}/{(e.IsLink ? "  （链接）" : "")}"
                : $"{e.Name}  （{ByteSize.Text(e.Size)}，{e.Modified:yyyy-MM-dd HH:mm}{(e.IsLink ? "，链接" : "")}）");
        return ToolOutcome.Ok(sb.ToString(), $"{entries.Count} 项");
    }

    static async Task<ToolOutcome> ReadFile(ServerProfile s, ToolCall call)
    {
        var (path, _, refused) = await Safe(s, call.Str("path"));
        if (refused != null) return refused;

        var tail = call.Int("tail_lines");
        var file = await ServerLink.For(s).ReadAsync(path, MaxFileBytes, fromEnd: tail != null);
        var data = file.Data;
        if (tail != null && file.Truncated)
        {
            // 从文件中间开始读的：第一行多半不完整，丢掉它
            var firstBreak = Array.IndexOf(data, (byte)'\n');
            data = firstBreak >= 0 ? data[(firstBreak + 1)..] : data;
        }

        var decoded = ServerText.Decode(data, file.Truncated && tail == null);
        if (decoded == null) return ToolOutcome.Fail("这不是文本文件，无法读取。", "不是文本文件");
        var lines = decoded.Text.Replace("\r\n", "\n").Split('\n').ToList();
        if (lines.Count > 0 && lines[^1].Length == 0) lines.RemoveAt(lines.Count - 1);     // 文件以换行结尾时多出来的空行
        var sb = new StringBuilder();

        if (tail != null)
        {
            var count = Math.Clamp(tail.Value, 1, MaxReadLines);
            var shown = lines.Skip(Math.Max(0, lines.Count - count)).ToList();
            sb.AppendLine($"{path}（共 {ByteSize.Text(file.Size)}）的最后 {shown.Count} 行：");
            foreach (var line in shown) sb.AppendLine(line);
            return ToolOutcome.Ok(sb.ToString(), $"读了最后 {shown.Count} 行");
        }

        if (file.Truncated && lines.Count > 0) lines.RemoveAt(lines.Count - 1);            // 只读到开头一段：最后一行可能不完整
        var start = Math.Max(1, call.Int("start_line") ?? 1);
        var max = Math.Clamp(call.Int("max_lines") ?? DefaultReadLines, 1, MaxReadLines);
        var end = Math.Min(lines.Count, start + max - 1);
        var total = file.Truncated
            ? $"{path} 有 {ByteSize.Text(file.Size)}，太大了，只读到了开头的 {lines.Count} 行（结尾部分请用 tail_lines 看）"
            : $"{path} 共 {lines.Count} 行";
        sb.AppendLine(end < lines.Count || start > 1 ? $"{total}，下面是第 {start}–{end} 行（其余部分用 start_line 继续读）：" : $"{total}：");
        for (var i = start; i <= end; i++) sb.Append(i).Append('\t').AppendLine(lines[i - 1]);
        return ToolOutcome.Ok(sb.ToString(), $"读了 {Math.Max(0, end - start + 1)} 行");
    }

    /// <summary>
    /// 弹确认框（一定在界面线程上弹）。服务器上的改动没有“本轮都允许”，每次都问；
    /// 只有用户对这台服务器“完全放开”了才不问（这一轮已经结束的话照样不做）。
    /// </summary>
    static bool Approve(Agent a, ServerProfile s, string title, string detail, RunContext ctx)
    {
        if (ctx?.Token.IsCancellationRequested == true) return false;
        if (Unconfirmed(a, s)) return true;
        return AgentTools.Confirm(a, title, detail, ctx?.Token ?? default, LocalOnlyHint(a, s));     // 这一轮结束了，确认框自己关掉、按拒绝算
    }

    /// <summary>
    /// 用户对它完全放开了本机、却还在服务器上被问：在确认框里说清楚本机那个勾不放开服务器工具，去哪里改。
    /// 没放开本机时不说（用户本来就选了“每次都先问我”）。它在本机的命令真能用时照实说：命令能自己连上服务器，不经过这个确认框。
    /// </summary>
    static string LocalOnlyHint(Agent a, ServerProfile s)
    {
        if (!a.FullLocal) return null;
        var what = AccessOf(a, s) == ServerAccess.EditAndRun ? "改文件、运行命令" : "改文件";
        var commandsLive = a.CommandsUnconfirmed && AgentTools.WorkDirOf(a) != null &&
                           Store.FindAi(a.AiId) is not { IsClaudeCode: false, SupportsTools: false };
        var where = Projects.Of(a) is { } p ? $"左边栏项目「{p.Name}」的团队" : "「AI 团队」";
        return $"为什么还会问：「{a.Name}」的「完全放开本机」只放开这台电脑，不放开服务器工具，所以它用服务器工具在「{s.Name}」上{what}还是每次都先问你。" +
               (commandsLive ? "（不过它在本机的命令能读到工作台保存的服务器密码和密钥、自己连上去，那样不经过这个确认框。）" : "") +
               $"要它用服务器工具时也不再问，到{where}里点「{a.Name}」，在右边「可以使用的服务器」里把「{s.Name}」改成最后一项「完全放开」（会先提醒你后果）。";
    }

    /// <summary>没批准时该怎么回：这一轮已经结束（确认框是自己关掉的）就说作废，否则是用户拒绝。</summary>
    static ToolOutcome NotApproved(Agent a, ServerProfile s, RunContext ctx, string denied) =>
        ctx?.Token.IsCancellationRequested == true ? Unwanted(a, s) : ToolOutcome.Fail(denied, "用户已拒绝");

    /// <summary>这一轮已经结束或被停止，什么都没做。完全放开的服务器上没有弹过确认框，回话里就不说“确认框关掉了”。</summary>
    static ToolOutcome Unwanted(Agent a, ServerProfile s) => Unconfirmed(a, s) ? AgentTools.Stopped : AgentTools.Abandoned;

    const string Denied = "用户拒绝了这次操作。请不要重试，先问问用户想怎么做。";

    static async Task<ToolOutcome> WriteFile(Agent a, ServerProfile s, ToolCall call, RunContext ctx)
    {
        var (path, real, refused) = await Safe(s, call.Str("path"));
        if (refused != null) return refused;
        var link = ServerLink.For(s);
        var content = (call.Str("content") ?? "").Replace("\r\n", "\n");

        // 覆盖已有文件时沿用它原来的编码和换行方式；新建的文件用 UTF-8 和 Linux 换行
        Encoding encoding = new UTF8Encoding(false);
        var bom = false;
        var exists = await link.ExistsAsync(path);
        long oldSize = 0;
        if (exists)
        {
            var old = await link.ReadAsync(path, MaxFileBytes);
            oldSize = old.Size;
            var decoded = old.Truncated ? null : ServerText.Decode(old.Data, false);
            if (decoded is { Exact: true })
            {
                encoding = decoded.Encoding;
                bom = decoded.Bom;
                if (decoded.Text.Contains("\r\n")) content = content.Replace("\n", "\r\n");
            }
        }

        var detail = $"服务器：{s.Name}（{s.Summary}）\n文件：{Where(path, real)}\n" +
                     (exists ? $"覆盖已有文件（原文件 {ByteSize.Text(oldSize)}，会先备份到这台电脑上）" : "新建文件") +
                     $"\n\n──── 新内容 ────\n{call.Str("content")}";
        if (!Approve(a, s, exists ? $"想覆盖服务器「{s.Name}」上的文件 {path}" : $"想在服务器「{s.Name}」上新建文件 {path}", detail, ctx))
            return NotApproved(a, s, ctx, Denied);

        var backup = await ServerBackups.SaveAsync(s, path);        // 备份不成会抛出来，下面就不会写
        if (ctx?.Token.IsCancellationRequested == true) return AgentTools.Stopped;     // 备份的这会儿这一轮被停止了：不写（用户可能已经点过允许，不说“确认框关掉了”）
        await link.WriteAsync(path, ServerText.Encode(content, encoding, bom));
        return ToolOutcome.Ok(backup != null ? $"已覆盖 {path}。原文件备份在用户电脑上：{backup}" : $"已新建 {path}。",
            backup != null ? "已覆盖（原文件已备份）" : "已新建");
    }

    static async Task<ToolOutcome> EditFile(Agent a, ServerProfile s, ToolCall call, RunContext ctx)
    {
        var (path, real, refused) = await Safe(s, call.Str("path"));
        if (refused != null) return refused;
        var link = ServerLink.For(s);
        if (!await link.ExistsAsync(path)) return ToolOutcome.Fail("没有这个文件。新建文件请用 server_write_file。", "文件不存在");

        var file = await link.ReadAsync(path, MaxFileBytes);
        var decoded = file.Truncated ? null : ServerText.Decode(file.Data, false);
        if (decoded == null) return ToolOutcome.Fail("文件太大或不是文本文件，无法修改。", "无法修改");
        if (!decoded.Exact) return ToolOutcome.Fail("这个文件的文字编码拿不准，改了可能把它存坏，所以没有修改。", "编码拿不准，没有修改");

        var text = decoded.Text;
        string oldText = call.Str("old_text") ?? "", newText = call.Str("new_text") ?? "";
        if (oldText.Length == 0) return ToolOutcome.Fail("old_text 不能为空。", "参数不完整");

        // 模型给的换行和文件里的换行方式对齐之后再比对
        oldText = oldText.Replace("\r\n", "\n");
        newText = newText.Replace("\r\n", "\n");
        if (text.Contains("\r\n"))
        {
            oldText = oldText.Replace("\n", "\r\n");
            newText = newText.Replace("\n", "\r\n");
        }

        var first = text.IndexOf(oldText, StringComparison.Ordinal);
        if (first < 0) return ToolOutcome.Fail("在文件里没有找到 old_text。请先用 server_read_file 确认原文，要求一字不差。", "没找到要替换的原文");
        if (text.IndexOf(oldText, first + oldText.Length, StringComparison.Ordinal) >= 0)
            return ToolOutcome.Fail("old_text 在文件里出现了不止一次。请多带几行上下文，让它只匹配一处。", "原文不唯一");

        var detail = $"服务器：{s.Name}（{s.Summary}）\n文件：{Where(path, real)}\n原文件会先备份到这台电脑上。" +
                     $"\n\n──── 原来 ────\n{call.Str("old_text")}\n\n──── 改成 ────\n{call.Str("new_text")}";
        if (!Approve(a, s, $"想修改服务器「{s.Name}」上的文件 {path}", detail, ctx))
            return NotApproved(a, s, ctx, Denied);

        // 用户看确认框的这段时间里，文件要是被别人改了，就不能再按刚才读到的内容写回去
        var now = await link.ReadAsync(path, 0);
        if (now.Size != file.Size || now.Modified != file.Modified)
            return ToolOutcome.Fail("这个文件刚刚被别处改动过，没有修改。请重新读取后再试。", "文件刚被改动，没有修改");

        var backup = await ServerBackups.SaveAsync(s, path);
        var updated = text.Substring(0, first) + newText + text.Substring(first + oldText.Length);
        if (ctx?.Token.IsCancellationRequested == true) return AgentTools.Stopped;
        await link.WriteAsync(path, ServerText.Encode(updated, decoded.Encoding, decoded.Bom));
        return ToolOutcome.Ok($"已修改 {path}。原文件备份在用户电脑上：{backup}", "已修改（原文件已备份）");
    }

    // ───────────────────────── 命令 ─────────────────────────

    static async Task<ToolOutcome> RunCommand(Agent a, ServerProfile s, ToolCall call, RunContext ctx)
    {
        var command = call.Str("command");
        if (string.IsNullOrWhiteSpace(command)) return ToolOutcome.Fail("命令是空的。", "参数不完整");
        var folder = (call.Str("folder") ?? "").Trim();
        if (folder.Length > 0 && !folder.StartsWith("/")) return Refuse("folder 要写完整路径（以 / 开头）。", "路径不完整");

        // 命令能做什么没法事先限定，所以逐条确认（用户完全放开了这台服务器时除外）
        if (!Approve(a, s, $"想在服务器「{s.Name}」上运行一条命令",
                $"服务器：{s.Name}（{s.Summary}）\n运行位置：{(folder.Length > 0 ? folder : "登录后的主目录")}\n\n──── 命令 ────\n{command}\n\n" +
                $"命令会以账号 {s.User} 的身份在服务器上执行，这个账号能做的事它都能做。请确认看得懂再允许。", ctx))
            return NotApproved(a, s, ctx, "用户拒绝运行这条命令。请不要重试，先问问用户想怎么做。");

        var full = folder.Length > 0 ? $"cd -- {ServerPath.Quote(folder)} || exit 1\n{command}" : command;
        var result = await ServerLink.For(s).RunAsync(full, CommandTimeoutSeconds, ctx?.Token ?? default);

        var text = (result.Output.TrimEnd() + (result.Error.Trim().Length > 0 ? "\n" + result.Error.TrimEnd() : "")).Trim().Replace("\r\n", "\n");
        var length = text.Length;
        if (length > MaxCommandOutput)
            text = $"（输出共 {length:N0} 字，只保留最后 {MaxCommandOutput:N0} 字）\n" + text.Substring(length - MaxCommandOutput);

        if (result.TimedOut)
            return ToolOutcome.Fail($"命令运行超过 {CommandTimeoutSeconds} 秒，已被终止。已有输出：\n{text}", "超时，已终止");
        var body = $"退出码 {result.ExitCode}。\n{(text.Length == 0 ? "（没有输出）" : text)}";
        return result.ExitCode == 0 ? ToolOutcome.Ok(body, "运行成功") : ToolOutcome.Fail(body, $"运行失败（退出码 {result.ExitCode}）");
    }

    static string Clip(string s, int max)
    {
        s = (s ?? "").Replace("\r", "").Replace("\n", " ");
        return s.Length > max ? s.Substring(0, max) + "…" : s;
    }
}
