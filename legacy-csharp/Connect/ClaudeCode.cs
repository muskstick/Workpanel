using System.Diagnostics;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

/// <summary>
/// 用官方的 Claude Code 程序驱动一个主体。两种用法：
///  - 用 Claude 账号（订阅）登录，不需要 API 密钥；
///  - “套餐模式”：让同一个官方程序连到别家的套餐接口（Coding Plan 一类），见 ApplyPlan。
///
/// 做法：每轮对话启动一次未经改动的官方程序（claude -p，不带界面），用它公开的“流式 JSON”
/// 输入输出和它对话；它那边的会话编号存在主体上，下一轮用 --resume 接着聊。
///
/// 账号这一块工作台完全不经手：登录由 Claude Code 自己打开浏览器完成，凭据由它自己保存，
/// 工作台不读、不存、不转发。这是 Anthropic 的条款允许的用法（用户用自己的账号登录未经改动的官方程序）。
///
/// 权限分两层，都不靠提示词：
///  - 启动参数：只给它主体权限允许的那几种工具；--restricted 把文件操作限制在工作目录内，
///    并且不读用户和项目里的设置文件（那里面可能有放宽权限的规则或会自动执行的钩子）；
///    密钥类文件用拒绝规则挡住；
///  - 它来请求许可时（改文件、运行命令、用外部服务）由工作台回答：再查一遍路径，需要时弹窗问用户。
/// </summary>
public static partial class ClaudeCode
{
    const string NotFound =
        "在这台电脑上没有找到 Claude Code 程序。请到「设置 → AI 接入」选中这个条目，点“下载到工作台里”，" +
        "工作台会从 Anthropic 官方下载一份放进自己的文件夹。";

    const string NotLoggedIn =
        "Claude Code 还没有登录。请到「设置 → AI 接入」选中它，点“登录 Claude 账号”，在弹出的窗口里完成登录后再试。";

    static readonly char[] BatchUnsafe = { '&', '|', '<', '>', '^', '%', '!', '"', '\r', '\n' };
    // 往 JSON 数组里直接加字符串时，写出来需要用到类型信息，所以这里把解析器配上
    static readonly JsonSerializerOptions Json = new()
    {
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        TypeInfoResolver = new System.Text.Json.Serialization.Metadata.DefaultJsonTypeInfoResolver()
    };
    static readonly JsonSerializerOptions Pretty = new(Json) { WriteIndented = true };

    sealed class SessionLost : Exception { }

    // 正在跑的 Claude Code 程序。工作台退出时一并结束，不留在后台接着干活（交过去还没处理的插话也就不会再被处理）
    static readonly HashSet<Process> alive = new();

    // 往它的输入里写一句话，这么久还没写进去，就在对话里说一声（正常情况下一瞬间就写完了）
    static readonly TimeSpan SlowWrite = TimeSpan.FromSeconds(30);

    /// <summary>工作台要退出了：结束所有还在跑的 Claude Code 程序。</summary>
    public static void KillAll()
    {
        lock (alive)
            foreach (var p in alive)
                try { if (!p.HasExited) p.Kill(entireProcessTree: true); } catch { }
    }

    // ───────────────────────── 找程序 ─────────────────────────

    static readonly Dictionary<string, string> located = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>这个接入要启动的程序的完整路径；填了就用填的，没填就自动找。找不到返回 null。</summary>
    public static string Locate(AiProfile ai, bool refresh = false)
    {
        var command = (ai.Command ?? "").Trim().Trim('"');
        if (!refresh && located.TryGetValue(command, out var known) && (known == null || File.Exists(known))) return known;

        string found = null;
        try { found = command.Length > 0 ? Proc.Resolve(command, Environment.SystemDirectory) : Detect(); }
        catch { }
        return located[command] = found;
    }

    // ───────────────────────── 工作台自己的那一份 ─────────────────────────

    /// <summary>
    /// 工作台可以在自己的文件夹里放一份官方的 Claude Code（见 ClaudeInstaller），这样就不依赖
    /// VS Code，也不依赖装在别处的那一份。平时放在程序所在的文件夹里（跟着程序走）；
    /// 数据文件夹被指定到别处时（测试、便携用法），放在数据文件夹里。
    /// 程序文件夹里不放 exe 的放法（本机：只有源代码最外层一个「打开工作台.exe」，见 SourceCode.ExeOutside），
    /// 新放的一份放在本机的应用数据文件夹 %LOCALAPPDATA%\Workpanel\claude-code，不放进 dist，也不放进源代码文件夹。
    /// </summary>
    static string AppCopy => Path.Combine(AppContext.BaseDirectory, "claude-code");
    static string DataCopy => Path.Combine(Path.GetFullPath(Store.Dir), "claude-code");
    static string LocalCopy => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Workpanel", "claude-code");
    static bool DataMoved => !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("WORKPANEL_DATA"));

    static string[] OwnFolders =>
        DataMoved ? new[] { DataCopy, AppCopy }
        : SourceCode.ExeOutside ? new[] { LocalCopy, AppCopy, DataCopy }
        : new[] { AppCopy, DataCopy };

    /// <summary>工作台自己的那一份（如果有）。</summary>
    public static string OwnExe() =>
        OwnFolders.Select(f => Path.Combine(f, "claude.exe")).FirstOrDefault(File.Exists);

    /// <summary>新放一份、或者更新时放在哪个文件夹：已经有一份就原地换；没有就放第一个能写的。</summary>
    public static string OwnTarget()
    {
        var existing = OwnExe();
        if (existing != null) return Path.GetDirectoryName(existing);
        foreach (var folder in OwnFolders)
        {
            try
            {
                Directory.CreateDirectory(folder);
                var probe = Path.Combine(folder, ".write-test");
                File.WriteAllText(probe, "");
                File.Delete(probe);
                return folder;
            }
            catch { }       // 比如程序装在不能写的地方，就换下一个
        }
        throw new InvalidOperationException("工作台的文件夹都不能写入，没法把 Claude Code 放进来。");
    }

    static bool IsOwn(string exe) =>
        OwnFolders.Any(f => AgentTools.IsUnder(Path.GetFullPath(exe), Path.GetFullPath(f).TrimEnd('\\')));

    /// <summary>程序的位置变了（比如刚放进来一份），下次用到时重新找。</summary>
    public static void Forget() => located.Clear();

    static string Detect()
    {
        // 0. 工作台自己文件夹里的那一份
        var own = OwnExe();
        if (own != null) return own;

        // 1. 单独安装的 Claude Code（在 PATH 上，或官方安装器的默认位置）
        var onPath = Proc.Resolve("claude", Environment.SystemDirectory);
        if (onPath != null) return onPath;

        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var native = Path.Combine(home, ".local", "bin", "claude.exe");
        if (File.Exists(native)) return native;

        // 2. VS Code 的 Claude Code 扩展里自带的那一份（有多个版本时取最新的）
        foreach (var editor in new[] { ".vscode", ".vscode-insiders" })
        {
            var root = Path.Combine(home, editor, "extensions");
            if (!Directory.Exists(root)) continue;
            var bundled = Directory.GetDirectories(root, "anthropic.claude-code-*")
                .Select(d => Path.Combine(d, "resources", "native-binary", "claude.exe"))
                .Where(File.Exists)
                .OrderByDescending(File.GetLastWriteTimeUtc)
                .FirstOrDefault();
            if (bundled != null) return bundled;
        }
        return null;
    }

    /// <summary>找到的这一份 Claude Code 是哪来的。</summary>
    public enum Source { NotFound, Own, Standalone, VsCodeExtension, Custom }

    /// <summary>
    /// 现在会用哪一份程序。界面上要能看出来：用的是工作台自己文件夹里的，还是装在别处的
    /// （装在别处的会随着那边被卸载而消失），并提供“放进工作台里”的入口。
    /// </summary>
    public static Source Where(AiProfile ai)
    {
        var path = Locate(ai);
        if (path == null) return Source.NotFound;
        if (!string.IsNullOrWhiteSpace(ai.Command)) return Source.Custom;
        if (IsOwn(path)) return Source.Own;
        return path.Contains(@"\.vscode\extensions\", StringComparison.OrdinalIgnoreCase) ||
               path.Contains(@"\.vscode-insiders\extensions\", StringComparison.OrdinalIgnoreCase)
            ? Source.VsCodeExtension : Source.Standalone;
    }

    /// <summary>这台电脑上装在别处的官方程序（单独安装的、VS Code 扩展里自带的），新的在前。</summary>
    public static List<string> Elsewhere()
    {
        var found = new List<string>();
        var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var native = Path.Combine(home, ".local", "bin", "claude.exe");
        if (File.Exists(native)) found.Add(native);
        foreach (var editor in new[] { ".vscode", ".vscode-insiders" })
        {
            var root = Path.Combine(home, editor, "extensions");
            if (!Directory.Exists(root)) continue;
            found.AddRange(Directory.GetDirectories(root, "anthropic.claude-code-*")
                .Select(d => Path.Combine(d, "resources", "native-binary", "claude.exe"))
                .Where(File.Exists)
                .OrderByDescending(File.GetLastWriteTimeUtc));
        }
        return found;
    }

    // ───────────────────────── 启动 ─────────────────────────

    static bool IsBatch(string path) => Path.GetExtension(path).ToLowerInvariant() is ".cmd" or ".bat";

    static ProcessStartInfo Prepare(AiProfile ai, string exe, string cwd, IEnumerable<string> args, bool piped)
    {
        var list = args.ToList();
        // 启动器是 .cmd/.bat 时参数会被 cmd.exe 再解释一遍；带这些字符的参数可能被当成别的命令
        if (IsBatch(exe) && list.Any(a => a.IndexOfAny(BatchUnsafe) >= 0))
            throw new InvalidOperationException("路径里有特殊字符（& | < > ^ % ! 或引号），无法安全地传给这个启动脚本。请把 Claude Code 的位置改成 claude.exe 本身。");

        var psi = new ProcessStartInfo(exe) { UseShellExecute = false, CreateNoWindow = piped };
        if (cwd != null) psi.WorkingDirectory = cwd;
        foreach (var a in list) psi.ArgumentList.Add(a);
        if (piped)
        {
            psi.RedirectStandardInput = psi.RedirectStandardOutput = psi.RedirectStandardError = true;
            psi.StandardInputEncoding = new UTF8Encoding(false);
            psi.StandardOutputEncoding = psi.StandardErrorEncoding = Encoding.UTF8;
        }

        // 工作台如果是从另一个 Claude 会话里被启动的，会继承到那个会话专用的变量（会话编号、临时凭据、
        // “精简模式”开关等）。它们不属于用户的配置，不能再往下传，否则这里启动的 Claude Code 会表现得不像用户自己启动的。
        if (psi.Environment.ContainsKey("CLAUDECODE"))
            foreach (var key in psi.Environment.Keys
                         .Where(k => k.StartsWith("CLAUDE", StringComparison.OrdinalIgnoreCase) ||
                                     k.StartsWith("ANTHROPIC_", StringComparison.OrdinalIgnoreCase)).ToList())
                psi.Environment.Remove(key);

        // 工作台自己文件夹里的那一份由工作台负责更新（设置页里的“检查更新”），所以不让它自己在后台更新、
        // 也不让它因为“没装在标准位置”而报警。这两个开关是官方为“自己管理安装位置”的情况提供的。
        if (IsOwn(exe))
        {
            psi.Environment["DISABLE_AUTOUPDATER"] = "1";
            psi.Environment["DISABLE_INSTALLATION_CHECKS"] = "1";
        }
        // 工作台自己的工具里，“派活给下级”要等下级做完才返回，确认框也可能要等用户一会儿：别让它等不及就放弃。
        // Claude Code 有两道时限：MCP_TOOL_TIMEOUT 是一次调用的总时长；CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT 是“多久没有回音就放弃”，
        // 本地工具默认 30 分钟。两个都放宽到 1 小时（用户在环境变量里另设了的话按用户的）。超时放弃时，开着的确认框会自己关掉。
        psi.Environment["MCP_TOOL_TIMEOUT"] = "3600000";
        psi.Environment["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] = "3600000";

        if (ai.IsPlan) ApplyPlan(ai, psi.Environment);
        Net.ApplyProxyEnv(ai, psi.Environment);         // 这个 AI 单独设了代理的话，交给 Claude Code
        foreach (var (key, value) in Mcp.ParsePairs(ai.Env, '=')) psi.Environment[key] = value;
        return psi;
    }

    // ───────────────────────── 套餐模式 ─────────────────────────

    static readonly string[] KeyVariables = { "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY" };

    static readonly string[] ModelVariables =
    {
        "ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"
    };

    /// <summary>用户有没有在“环境变量”里自己写密钥（那样就以用户写的为准，不用“密钥”那一栏）。</summary>
    static bool EnvHasKey(AiProfile ai) =>
        Mcp.ParsePairs(ai.Env, '=').Any(p => KeyVariables.Contains(p.Key, StringComparer.OrdinalIgnoreCase) && p.Value.Length > 0);

    /// <summary>套餐模式下密钥是不是齐了。本机地址（测试用的模拟服务）可以没有密钥。</summary>
    public static bool HasPlanKey(AiProfile ai) =>
        !string.IsNullOrWhiteSpace(ai.ApiKey) || ai.IsLocalService || EnvHasKey(ai);

    /// <summary>
    /// 套餐模式：让 Claude Code 连到别家的套餐接口，而不是 Anthropic。做法就是各家文档里写的那几个环境变量。
    /// 先把继承来的同类变量清掉，免得用户系统里设过的别的地址、别的密钥混进来。
    /// </summary>
    static void ApplyPlan(AiProfile ai, IDictionary<string, string> env)
    {
        var baseUrl = (ai.BaseUrl ?? "").Trim();
        if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out var uri) || uri.Scheme is not ("http" or "https"))
            throw new InvalidOperationException($"「{ai.Name}」的套餐接口地址不对（要以 https:// 开头）。请到「设置 → AI 接入」里检查。");
        // 没有密钥时绝不启动：否则 Claude Code 可能把你登录 Claude 账号的凭据发给这个第三方地址。
        if (!HasPlanKey(ai))
            throw new InvalidOperationException($"「{ai.Name}」还没填套餐的密钥。请到「设置 → AI 接入」里填上。");

        foreach (var key in env.Keys.Where(k => k.StartsWith("ANTHROPIC_", StringComparison.OrdinalIgnoreCase) ||
                                                k.StartsWith("CLAUDE_CODE_USE_", StringComparison.OrdinalIgnoreCase) ||
                                                k.Equals("CLAUDE_CODE_OAUTH_TOKEN", StringComparison.OrdinalIgnoreCase)).ToList())
            env.Remove(key);

        env["ANTHROPIC_BASE_URL"] = baseUrl;
        if (!EnvHasKey(ai))
            env[AiPresets.KeyVariable(baseUrl)] = string.IsNullOrWhiteSpace(ai.ApiKey) ? "local" : ai.ApiKey.Trim();

        // Claude Code 内部会按“大、中、小”几档去要模型；没有单独指定的档位都用这个条目的模型，
        // 否则它会把 Claude 自己的模型名发给套餐接口。用户在“环境变量”里写了的档位，后面会盖掉这里的。
        var model = (ai.Model ?? "").Trim();
        if (model.Length > 0)
            foreach (var name in ModelVariables) env[name] = model;

        // 不让它把统计之类的附带请求也发到套餐接口去（那会白白消耗套餐额度）
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1";
    }

    static string PlanHost(AiProfile ai) =>
        Uri.TryCreate((ai.BaseUrl ?? "").Trim(), UriKind.Absolute, out var uri) ? uri.Host : "套餐接口";

    /// <summary>运行一条很快就结束的命令（看版本、看登录状态），拿回输出。</summary>
    static async Task<(int code, string output)> Quick(AiProfile ai, string exe, params string[] args)
    {
        await Net.ReadyAsync(ai);       // 用的是代理 API 时，先把代理取好
        using var process = Process.Start(Prepare(ai, exe, null, args, piped: true));
        process.StandardInput.Close();
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30));
        try
        {
            await process.WaitForExitAsync(timeout.Token);
        }
        catch (OperationCanceledException)
        {
            try { process.Kill(entireProcessTree: true); } catch { }
            throw new InvalidOperationException("Claude Code 半分钟内没有回应。");
        }
        var text = (await stdout).Trim();
        return (process.ExitCode, text.Length > 0 ? text : (await stderr).Trim());
    }

    // ───────────────────────── 小工具 ─────────────────────────

    internal static void Note(Agent agent, string text) =>
        agent.Messages.Add(new ChatMessage { Role = "tool", AiName = agent.Name, Content = text });

    internal static string Str(JsonNode node) =>
        node is JsonValue value && value.TryGetValue<string>(out var s) ? s ?? "" : "";

    internal static bool Flag(JsonNode node) => node is JsonValue value && value.TryGetValue<bool>(out var b) && b;

    internal static string Clip(string s, int max)
    {
        s = (s ?? "").Replace("\r", "").Replace("\n", " ").Trim();
        return s.Length > max ? s.Substring(0, max) + "…" : s;
    }

    internal static string PrettyJson(JsonNode node) => node?.ToJsonString(Pretty) ?? "";
}
