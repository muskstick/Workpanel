using Workpanel.Views;

namespace Workpanel;

public static partial class PanelTools
{
    // ───────────────────────── 服务器的名称和地址 ─────────────────────────

    static ToolOutcome Server(Agent a, ToolCall call)
    {
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var servers = Store.Config.Servers;
        var name = (call.Str("name") ?? "").Trim();
        var host = (call.Str("host") ?? "").Trim();
        var user = (call.Str("user") ?? "").Trim();
        var startDir = (call.Str("start_dir") ?? "").Trim();
        var port = call.Int("port");

        if (host.Any(char.IsWhiteSpace) || host.Contains('@') || host.Contains('/'))
            return ToolOutcome.Fail("host 只写地址本身（IP 或域名），不要带用户名、端口或别的内容。", "地址格式不对");
        if (port is < 1 or > 65535) return ToolOutcome.Fail("port 要在 1 到 65535 之间。", "端口不对");
        if (user.Any(char.IsWhiteSpace)) return ToolOutcome.Fail("user 里不能有空格。", "用户名不对");
        if (startDir.Length > 0 && !startDir.StartsWith("/")) return ToolOutcome.Fail("start_dir 要写完整路径（以 / 开头）。", "路径不完整");
        bool Taken(string wanted, ServerProfile except) =>
            servers.Any(s => s != except && string.Equals(s.Name.Trim(), wanted, StringComparison.OrdinalIgnoreCase));

        if (action == "add")
        {
            if (name.Length == 0 || host.Length == 0) return ToolOutcome.Fail("add 需要 name（名称）和 host（地址）。", "参数不完整");
            if (Taken(name, null)) return ToolOutcome.Fail($"已经有一台叫「{name}」的服务器了，请换个名称，或者用 edit 修改它。", "服务器重名");
            var added = new ServerProfile { Name = name, Host = host, Port = port ?? 22, User = user.Length > 0 ? user : "root", StartDir = startDir.Length > 0 ? startDir : "/" };
            return Change(a, $"想添加服务器「{name}」",
                $"名称：{name}\n地址：{added.Host}\n端口：{added.Port}\n用户名：{added.User}\n起始目录：{added.StartDir}\n\n" +
                "只是把这几项记下来。登录密码或密钥要你自己到「设置 → 服务器」里填；它也不会被分配给任何 AI，要用的话由你在「AI 团队」里分配。",
                () => servers.Add(added),
                $"已添加服务器「{name}」（{added.Summary}）。还不能连接：登录密码或密钥需要用户自己到「设置 → 服务器」里填；" +
                "要让某个主体使用它，也需要用户在「AI 团队」里分配。请把这两件事告诉用户。", "已添加（登录信息待用户填写）");
        }

        if (action != "edit") return ToolOutcome.Fail("action 只能是 add 或 edit。", "参数不对");
        var wanted = (call.Str("server") ?? "").Trim();
        var target = servers.FirstOrDefault(s => string.Equals(s.Name.Trim(), wanted, StringComparison.OrdinalIgnoreCase));
        if (target == null)
            return ToolOutcome.Fail(wanted.Length == 0 ? "edit 需要 server：要修改的服务器现在的名称。"
                : $"没有名叫「{wanted}」的服务器。现有的：{string.Join("、", servers.Select(s => "「" + s.Name + "」"))}。", "没找到服务器");
        if (name.Length > 0 && Taken(name, target)) return ToolOutcome.Fail($"已经有一台叫「{name}」的服务器了，请换个名称。", "服务器重名");

        var newName = name.Length > 0 ? name : target.Name;
        var newHost = host.Length > 0 ? host : target.Host;
        var newPort = port ?? target.Port;
        var newUser = user.Length > 0 ? user : target.User;
        var newDir = startDir.Length > 0 ? startDir : target.StartDir;
        var lines = new List<string>();
        void Compare(string label, string before, string after) { if (before != after) lines.Add($"{label}：{before}  →  {after}"); }
        Compare("名称", target.Name, newName);
        Compare("地址", target.Host, newHost);
        Compare("端口", target.Port.ToString(), newPort.ToString());
        Compare("用户名", target.User, newUser);
        Compare("起始目录", target.StartDir, newDir);
        if (lines.Count == 0) return ToolOutcome.Fail("给的内容和现在的一样，没有要改的。", "没有变化");

        // 改了连接到哪里、用谁登录：保存着的密码或密钥下次会用到新的地方去，要让用户看清楚
        var moves = newHost != target.Host || newPort != target.Port || newUser != target.User;
        // 有主体对这台服务器完全放开了：改了账号或地址，放开照样算数，要说出来
        var unasked = moves
            ? Store.Config.Agents.Where(x => ServerTools.Unconfirmed(x, target)).Select(x => "「" + x.Name + "」").ToList()
            : new List<string>();
        return Change(a, $"想修改服务器「{target.Name}」的设置",
            string.Join("\n", lines) +
            (moves ? "\n\n注意：这会改变它连接到哪里、用谁登录。保存着的登录密码或密钥下次连接时会用在新的地址上；" +
                     "请确认新地址确实是你自己的服务器。对方出示的身份指纹和以前确认的不一样时，工作台会拦住并提醒你。" : "") +
            (unasked.Count > 0
                ? $"\n⚠ 你对{string.Join("、", unasked)}完全放开了这台服务器，改好后照样算数：它们之后在这台服务器上改文件、运行命令，" +
                  $"会以账号 {newUser} 的身份（连到 {newHost}:{newPort}）直接执行，不再问你。不想这样就拒绝，或者先到「AI 团队」里把它们改回逐条确认。"
                : ""),
            () =>
            {
                if (moves) ServerLink.Drop(target);         // 断开旧连接；记住的身份指纹不动，对不上时由用户决定
                target.Name = newName;
                target.Host = newHost;
                target.Port = newPort;
                target.User = newUser;
                target.StartDir = newDir;
            }, $"服务器的设置已修改：{string.Join("；", lines)}。", "已修改服务器设置");
    }

    static string Clip(string s, int max, bool keepLines = false)
    {
        s ??= "";
        if (!keepLines) s = s.Replace("\r", "").Replace("\n", " ");
        return s.Length > max ? s.Substring(0, max) + "…" : s;
    }
}
