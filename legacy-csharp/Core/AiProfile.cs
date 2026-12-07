using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Serialization;

namespace Workpanel;

// ───────────────────────── AI 接入（模型 + 密钥） ─────────────────────────

/// <summary>一个已绑定的 AI 服务（接口地址 + 密钥 + 模型）。它只是“引擎”，真正干活的是 Agent（AI 主体）。</summary>
public class AiProfile : Observable
{
    string name = "新的 AI", protocol = "openai", baseUrl = "", apiKey = "", model = "", systemPrompt = "";
    string command = "", env = "", proxy = "";
    List<string> args = new();
    double? temperature;
    int maxTokens;
    bool enabled = true, isDefault, supportsTools = true, planMode;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value); }
    /// <summary>
    /// "openai"（OpenAI 兼容接口）、"anthropic"（Claude 原生接口），
    /// "acp"（外部智能体：在本机启动一个程序，比如 DSH，由它自己完成整个任务），
    /// 或 "claude-code"（官方的 Claude Code 程序，用 Claude 账号登录，不需要 API 密钥）。
    /// </summary>
    public string Protocol
    {
        get => protocol;
        set { Set(ref protocol, value); Raise(nameof(Problem)); Raise(nameof(IsAgent)); Raise(nameof(IsClaudeCode)); Raise(nameof(Summary)); }
    }

    /// <summary>自己会动手干活的外部程序（不是单纯的模型接口）。</summary>
    [JsonIgnore] public bool IsAgent => protocol is "acp" or "claude-code";
    [JsonIgnore] public bool IsClaudeCode => protocol == "claude-code";

    /// <summary>
    /// 只对 Claude Code 有意义：不用 Claude 账号登录，而是让官方的 Claude Code 程序连到别家的“套餐”接口
    /// （智谱、Kimi、阿里云百炼、火山方舟等的 Coding Plan 一类）。这时要填套餐的接口地址和密钥。
    /// 这些套餐大多规定只能在指定的编程工具里用，所以由 Claude Code 去调用，工作台自己不直接调。
    /// </summary>
    public bool PlanMode
    {
        get => planMode;
        set { Set(ref planMode, value); Raise(nameof(IsPlan)); Raise(nameof(Problem)); Raise(nameof(Summary)); }
    }
    [JsonIgnore] public bool IsPlan => IsClaudeCode && planMode;

    // 以下三项只用于外部智能体。Claude Code 的启动命令可以留空（自动查找）
    public string Command { get => command; set { Set(ref command, value ?? ""); Raise(nameof(Problem)); Raise(nameof(Summary)); } }
    public List<string> Args { get => args; set { args = value ?? new(); Raise(nameof(ArgsText)); Raise(nameof(Summary)); } }
    [JsonIgnore] public string Env { get => env; set { Set(ref env, value ?? ""); Raise(nameof(Problem)); } }
    public string EnvProtected { get => Secret.Protect(env); set => env = Secret.Unprotect(value); }

    [JsonIgnore]
    public string ArgsText
    {
        get => string.Join("\n", args);
        set
        {
            args = (value ?? "").Replace("\r", "").Split('\n').Select(l => l.Trim()).Where(l => l.Length > 0).ToList();
            Raise(nameof(ArgsText));
            Raise(nameof(Summary));
        }
    }

    /// <summary>列表里显示的第二行：普通 AI 显示模型名，外部智能体显示启动命令。</summary>
    [JsonIgnore]
    public string Summary =>
        IsPlan ? "Claude Code · 套餐 " + PlanHost + (string.IsNullOrWhiteSpace(model) ? "" : " · " + model.Trim())
        : IsClaudeCode ? "Claude Code · 用 Claude 账号登录" + (string.IsNullOrWhiteSpace(model) ? "" : " · " + model.Trim())
        : IsAgent ? ("外部智能体 · " + command + " " + string.Join(" ", args)).Trim()
        : model;

    string PlanHost =>Uri.TryCreate((baseUrl ?? "").Trim(), UriKind.Absolute, out var uri) ? uri.Host : "（还没填地址）";

    public string BaseUrl { get => baseUrl; set { Set(ref baseUrl, value); Raise(nameof(Problem)); Raise(nameof(Summary)); } }
    public string Model { get => model; set { Set(ref model, value); Raise(nameof(Problem)); Raise(nameof(Summary)); } }
    public string SystemPrompt { get => systemPrompt; set => Set(ref systemPrompt, value); }
    public double? Temperature { get => temperature; set => Set(ref temperature, value); }
    public int MaxTokens { get => maxTokens; set => Set(ref maxTokens, value); }
    public bool Enabled { get => enabled; set => Set(ref enabled, value); }
    /// <summary>这个模型是否支持工具调用。关掉后它只能聊天，不能看会话、读写文件或给下级派活。</summary>
    public bool SupportsTools { get => supportsTools; set => Set(ref supportsTools, value); }

    [JsonIgnore] public string ApiKey { get => apiKey; set { Set(ref apiKey, value ?? ""); Raise(nameof(Problem)); } }
    [JsonIgnore] public bool IsDefault { get => isDefault; set => Set(ref isDefault, value); }

    /// <summary>
    /// 只给这一个 AI 用的代理：留空跟随系统设置；填代理地址（如 http://127.0.0.1:7890）就从它走；
    /// 填 direct 表示不走任何代理。地址里可能带用户名密码，所以落盘时加密（见 Net.cs）。
    /// </summary>
    [JsonIgnore] public string Proxy { get => proxy; set { Set(ref proxy, value ?? ""); Raise(nameof(Problem)); } }
    public string ProxyProtected { get => Secret.Protect(proxy); set => proxy = Secret.Unprotect(value); }

    /// <summary>这个 AI 还缺什么才能用；空字符串表示已经填全。</summary>
    [JsonIgnore]
    public string Problem =>
        Net.Parse(proxy, out _) == Net.ProxyKind.Invalid ? "代理地址填得不对"
        : IsClaudeCode ?(ClaudeCode.Locate(this) == null ? "在这台电脑上没有找到 Claude Code 程序"
                        : !planMode ? ""
                        : string.IsNullOrWhiteSpace(baseUrl) ? "还没填套餐的接口地址"
                        : !ClaudeCode.HasPlanKey(this) ? "还没填套餐的密钥"
                        : "")
        : IsAgent ? (string.IsNullOrWhiteSpace(command) ? "还没填启动命令" : "")
        : string.IsNullOrWhiteSpace(baseUrl) ? "还没填接口地址"
        : string.IsNullOrWhiteSpace(model) ? "还没填模型名称"
        : string.IsNullOrWhiteSpace(apiKey) && !IsLocalService ? "还没填 API 密钥"
        : "";

    /// <summary>外部条件变了（比如 Claude Code 程序刚装好），让界面重新看一遍“还缺什么”。</summary>
    public void Recheck() { Raise(nameof(Problem)); Raise(nameof(Summary)); }

    /// <summary>跑在本机或局域网里的服务（比如 Ollama）通常不需要密钥。</summary>
    [JsonIgnore]
    public bool IsLocalService
    {
        get
        {
            if (!Uri.TryCreate((baseUrl ?? "").Trim(), UriKind.Absolute, out var uri)) return false;
            var host = uri.Host.ToLowerInvariant();
            if (host is "localhost" or "::1" or "[::1]" || host.EndsWith(".local")) return true;
            if (!System.Net.IPAddress.TryParse(host, out var ip)) return false;
            var b = ip.GetAddressBytes();
            return b.Length == 4 && (b[0] == 127 || b[0] == 10 || (b[0] == 192 && b[1] == 168) ||
                                     (b[0] == 172 && b[1] >= 16 && b[1] <= 31));
        }
    }

    /// <summary>密钥落盘时用 Windows 当前账户加密，配置文件里不出现明文。</summary>
    public string ApiKeyProtected { get => Secret.Protect(apiKey); set => apiKey = Secret.Unprotect(value); }
}

/// <summary>用 Windows 当前账户加密/解密一段文字（DPAPI）。换一个账户或换一台电脑就解不开。</summary>
public static class Secret
{
    public static string Protect(string plain)
    {
        if (string.IsNullOrEmpty(plain)) return "";
        var bytes = ProtectedData.Protect(Encoding.UTF8.GetBytes(plain), null, DataProtectionScope.CurrentUser);
        return Convert.ToBase64String(bytes);
    }

    public static string Unprotect(string stored)
    {
        if (string.IsNullOrEmpty(stored)) return "";
        try
        {
            return Encoding.UTF8.GetString(
                ProtectedData.Unprotect(Convert.FromBase64String(stored), null, DataProtectionScope.CurrentUser));
        }
        catch { return ""; }
    }
}
