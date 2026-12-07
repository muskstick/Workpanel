namespace Workpanel;

/// <summary>
/// 「从常用服务快速填入」里的一项。Family / Region 只有分“国内版、国际版”的服务才有：
/// 同一家的两个版本接口地址不同，账号和密钥也不通用。
/// </summary>
public record AiPreset(string Label, string Name, string Protocol, string BaseUrl, string Model,
    string Family = null, string Region = null, string KeySite = null)
{
    /// <summary>分组标题，只用来把列表分段，不能选。</summary>
    public bool IsHeader { get; init; }
    public bool Selectable => !IsHeader;

    /// <summary>是哪一家的（智谱、Kimi……）。同一家的“按量 API”和“套餐”靠它互相找到。</summary>
    public string Provider { get; init; }

    /// <summary>
    /// 套餐（Coding Plan 一类的包月订阅）：由官方的 Claude Code 程序去调用它的接口。
    /// BaseUrl 是各家文档里“给 Claude Code 用”的那个地址（Anthropic 兼容）。
    /// </summary>
    public bool Plan { get; init; }

    /// <summary>也是包月套餐，但这家允许任何兼容的工具直接调用（目前只有 MiniMax 的 M Plan）。</summary>
    public bool PlanDirect { get; init; }

    public bool IsPlanKind => Plan || PlanDirect;

    /// <summary>
    /// 这个套餐的另一个地址：OpenAI 兼容的那个。只用来展示——按各家的规则它只给指定的编程工具用，
    /// 工作台不直接调用它。
    /// </summary>
    public string OpenAiUrl { get; init; } = "";

    /// <summary>套餐预设带出来的环境变量：各家文档里推荐给 Claude Code 的设置（一行一个，不含密钥）。</summary>
    public string Env { get; init; } = "";

    /// <summary>这家文档里列出的模型。它的接口不提供模型列表时，拿这些当候选。</summary>
    public string[] Models { get; init; } = Array.Empty<string>();

    /// <summary>填入后要多说的一句（比如哪个档位才能用默认模型）。</summary>
    public string Note { get; init; } = "";

    /// <summary>下拉列表里每一项下面那行小字：连的是哪个地址、怎么计费、由谁调用。</summary>
    public string Detail =>
        IsHeader || Protocol == null ? ""
        : Plan ? $"{BaseUrl}　·　包月套餐，由 Claude Code 调用"
        : PlanDirect ? $"{BaseUrl}　·　包月套餐（这家允许直接调用），用套餐的密钥"
        : Protocol == "claude-code" ? "不用填地址和密钥，在 Claude Code 里用 Claude 账号登录"
        : Protocol == "acp" ? "装在这台电脑上的另一个 AI 程序，由工作台启动"
        : BaseUrl.Contains("localhost") ? $"{BaseUrl}　·　本机运行，不需要密钥"
        : $"{BaseUrl}　·　按量付费的 API，工作台直接调用";

    // 下拉列表里读屏软件和自动化测试看到的名字
    public override string ToString() => IsHeader || string.IsNullOrEmpty(BaseUrl) ? Label : $"{Label}  {BaseUrl}";
}

/// <summary>
/// 常用 AI 服务的接口地址和默认模型。地址和模型名取自各家官方文档（2026-11 核对）；
/// 模型更新很快，填进去之后可以随时在「模型名称」里改，或者点“获取最新模型”从服务那边取列表。
///
/// 列表按服务商排，同一家的两种连接挨在一起，因为它们的地址和密钥都不一样：
///  - 按量付费的 API：工作台自己直接调用；
///  - 套餐（Coding Plan / Token Plan / 会员）：各家基本都规定“只能在指定的编程工具里用”，
///    Claude Code 都在支持名单上，所以这一类交给官方的 Claude Code 程序去调用（见 ClaudeCode.cs）。
///    MiniMax 的 M Plan 是例外，它允许任何兼容的工具直接用。
/// </summary>
public static class AiPresets
{
    const string AliyunCn = "阿里云百炼（aliyun.com）";
    const string AliyunIntl = "Alibaba Cloud Model Studio（alibabacloud.com）";

    static AiPreset Header(string text) => new("── " + text + " ──", null, null, null, null) { IsHeader = true };

    static AiPreset Api(string provider, string label, string name, string protocol, string baseUrl, string model,
        string family = null, string region = null, string keySite = null) =>
        new(label, name, protocol, baseUrl, model, family, region, keySite) { Provider = provider };

    static AiPreset PlanOf(string provider, string label, string name, string baseUrl, string model, string family, string region,
        string keySite, string env = "", string[] models = null, string note = "", string openAiUrl = "") =>
        new(label, name, "claude-code", baseUrl, model, family, region, keySite)
        {
            Provider = provider, Plan = true, Env = env, Models = models ?? Array.Empty<string>(), Note = note, OpenAiUrl = openAiUrl
        };

    static readonly string[] GlmModels = { "glm-5.4[1m]", "glm-5.4", "glm-5.3-flash[1m]", "glm-5.3-flash" };

    static readonly string[] KimiModels = { "k3.1-pro", "k3.1-pro-highspeed", "k3", "k3-256k", "kimi-for-coding", "kimi-for-coding-highspeed" };
    const string KimiEnv = "CLAUDE_CODE_EFFORT_LEVEL=high\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=262144\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=262144";
    const string KimiNote = "k3.1-pro 需要 Plus（老套餐 Moderato）及以上档位；老套餐 Andante 档请把模型改成 kimi-for-coding。";

    static readonly string[] TokenPlanModels = { "auto", "qwen4-max", "qwen3.8-flash", "qwen3.6-flash" };
    const string TokenPlanEnv =
        "ANTHROPIC_DEFAULT_HAIKU_MODEL=qwen3.6-flash\nANTHROPIC_DEFAULT_SONNET_MODEL=qwen3.8-flash\nANTHROPIC_DEFAULT_OPUS_MODEL=qwen4-max\n" +
        "CLAUDE_CODE_SUBAGENT_MODEL=auto\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=983616";
    const string TokenPlanNote = "模型填 auto 表示由套餐自己挑模型；想固定用某一个，可以改成 qwen4-max 这样的名字。";

    const string ArkNote = "ark-code-latest 表示“用你在套餐控制台里选的那个模型”；也可以直接填某个模型的名字。";
    static readonly string[] ArkModels = { "ark-code-latest" };

    public static readonly AiPreset[] All =
    {
        new("选择一个服务…", null, null, null, null),

        Header("Claude（Anthropic）"),
        Api("Claude", "Claude · 按量 API", "Claude", "anthropic", "https://api.anthropic.com", "claude-opus-5-5"),
        // Claude 自己的订阅：位置留空自动查找，模型留空用它的默认
        Api("Claude", "Claude · 订阅（用 Claude 账号登录，不用 API 密钥）", "Claude Code", "claude-code", "", ""),

        Header("OpenAI、DeepSeek"),
        Api("OpenAI", "OpenAI · 按量 API", "OpenAI", "openai", "https://api.openai.com/v1", "gpt-6.2-astra"),
        Api("DeepSeek", "DeepSeek · 按量 API（只有一个版本，国内外通用）", "DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash"),

        Header("智谱 GLM"),
        Api("智谱", "智谱 GLM · 按量 API · 国内版（bigmodel.cn）", "智谱 GLM（国内版）", "openai",
            "https://open.bigmodel.cn/api/paas/v4", "glm-5.4", "智谱 GLM", "国内版", "bigmodel.cn"),
        Api("智谱", "智谱 GLM · 按量 API · 国际版（Z.ai）", "智谱 GLM（国际版）", "openai",
            "https://api.z.ai/api/paas/v4", "glm-5.4", "智谱 GLM", "国际版", "z.ai"),
        PlanOf("智谱", "智谱 GLM · Coding Plan 套餐 · 国内版（bigmodel.cn）", "智谱 GLM Coding Plan（国内版）",
            "https://open.bigmodel.cn/api/anthropic", "glm-5.4[1m]", "智谱 GLM Coding Plan", "国内版",
            "bigmodel.cn 的「编程套餐」页面（套餐专用的 Key，和标准 API 的 Key 不通用）",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL=glm-5.3-flash[1m]\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=512000\nAPI_TIMEOUT_MS=3000000",
            GlmModels, openAiUrl: "https://open.bigmodel.cn/api/coding/paas/v4"),
        PlanOf("智谱", "智谱 GLM · Coding Plan 套餐 · 国际版（Z.ai）", "智谱 GLM Coding Plan（国际版）",
            "https://api.z.ai/api/anthropic", "glm-5.4[1m]", "智谱 GLM Coding Plan", "国际版",
            "z.ai 的 Coding Plan 页面（套餐专用的 Key，和标准 API 的 Key 不通用）",
            "ANTHROPIC_DEFAULT_HAIKU_MODEL=glm-5.3-flash[1m]\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=1000000\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=1000000\nAPI_TIMEOUT_MS=3000000",
            GlmModels, openAiUrl: "https://api.z.ai/api/coding/paas/v4"),

        Header("通义千问（阿里云百炼）"),
        Api("阿里云", "通义千问 · 按量 API · 国内版（北京）", "通义千问（国内版）", "openai",
            "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国内版", AliyunCn),
        Api("阿里云", "通义千问 · 按量 API · 国际版（新加坡）", "通义千问（国际版·新加坡）", "openai",
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国际版（新加坡）", AliyunIntl),
        Api("阿里云", "通义千问 · 按量 API · 国际版（美国）", "通义千问（国际版·美国）", "openai",
            "https://dashscope-us.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国际版（美国）", AliyunIntl),
        Api("阿里云", "通义千问 · 按量 API · 香港", "通义千问（香港）", "openai",
            "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "香港", AliyunIntl),
        PlanOf("阿里云", "阿里云百炼 · Token Plan 套餐 · 国内版（北京）", "百炼 Token Plan（国内版）",
            "https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic", "auto", "阿里云百炼 Token Plan", "国内版",
            "阿里云百炼的 Token Plan 页面（以 sk-sp- 开头的套餐 Key，和按量计费的 Key 不通用）", TokenPlanEnv, TokenPlanModels, TokenPlanNote),
        PlanOf("阿里云", "阿里云百炼 · Token Plan 套餐 · 国际版（新加坡）", "百炼 Token Plan（国际版）",
            "https://token-plan.ap-southeast-1.maas.aliyuncs.com/apps/anthropic", "auto", "阿里云百炼 Token Plan", "国际版（新加坡）",
            "Alibaba Cloud Model Studio 的 Token Plan 页面（以 sk-sp- 开头的套餐 Key）", TokenPlanEnv, TokenPlanModels, TokenPlanNote),
        PlanOf("阿里云", "阿里云百炼 · Coding Plan 套餐（旧版）· 国内版", "百炼 Coding Plan（旧版）",
            "https://coding.dashscope.aliyuncs.com/apps/anthropic", "qwen3.7-plus", "阿里云百炼 Coding Plan（旧版）", "国内版",
            "阿里云百炼的 Coding Plan 页面（以 sk-sp- 开头的套餐 Key，和按量计费的 Key 不通用）", "",
            new[] { "qwen3.7-plus", "qwen3.6-plus", "qwen3.5-plus", "kimi-k2.5", "glm-5", "MiniMax-M2.5" },
            "旧版套餐只认文档里列出的这几个模型的准确名字。", "https://coding.dashscope.aliyuncs.com/v1"),

        Header("Kimi（月之暗面）"),
        Api("Kimi", "Kimi · 按量 API · 国内版（moonshot.cn）", "Kimi（国内版）", "openai",
            "https://api.moonshot.cn/v1", "kimi-k3.1-pro", "Kimi", "国内版", "platform.kimi.com"),
        Api("Kimi", "Kimi · 按量 API · 国际版（moonshot.ai）", "Kimi（国际版）", "openai",
            "https://api.moonshot.ai/v1", "kimi-k3.1-pro", "Kimi", "国际版", "platform.kimi.ai"),
        PlanOf("Kimi", "Kimi · Kimi Code 会员套餐 · 国内版（kimi.com）", "Kimi Code（国内版）",
            "https://api.kimi.com/coding/", "k3.1-pro", "Kimi Code 会员", "国内版",
            "kimi.com 的 Kimi Code 控制台（会员专用的 Key，和开放平台的 Key 不通用）", KimiEnv, KimiModels, KimiNote,
            "https://api.kimi.com/coding/v1"),
        PlanOf("Kimi", "Kimi · Kimi Code 会员套餐 · 国际版（kimi.ai）", "Kimi Code（国际版）",
            "https://api.kimi.ai/coding/", "k3.1-pro", "Kimi Code 会员", "国际版",
            "kimi.ai 的 Kimi Code 控制台（会员专用的 Key，和开放平台的 Key 不通用）", KimiEnv, KimiModels, KimiNote,
            "https://api.kimi.ai/coding/v1"),

        Header("MiniMax"),
        Api("MiniMax", "MiniMax · 按量 API · 国内版（minimax.cn）", "MiniMax（国内版）", "openai",
            "https://api.minimax.cn/v1", "MiniMax-M3", "MiniMax", "国内版", "platform.minimax.cn"),
        Api("MiniMax", "MiniMax · 按量 API · 国际版（minimax.io）", "MiniMax（国际版）", "openai",
            "https://api.minimax.io/v1", "MiniMax-M3", "MiniMax", "国际版", "platform.minimax.io"),
        // MiniMax 的套餐允许任何兼容的工具直接调用，地址和按量的一样，只是密钥和默认模型不同
        new("MiniMax · M Plan 套餐 · 国内版", "MiniMax M Plan（国内版）", "openai",
            "https://api.minimax.cn/v1", "MiniMax-M3.1-Flash", "MiniMax M Plan", "国内版",
            "platform.minimax.cn 的「套餐详情」页面（订阅 Key，和按量计费的 Key 不通用）") { Provider = "MiniMax", PlanDirect = true },
        new("MiniMax · M Plan 套餐 · 国际版", "MiniMax M Plan（国际版）", "openai",
            "https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "MiniMax M Plan", "国际版",
            "platform.minimax.io 的 M Plan 页面（订阅 Key，和按量计费的 Key 不通用）") { Provider = "MiniMax", PlanDirect = true },

        Header("豆包（火山方舟 / BytePlus）"),
        Api("火山", "豆包 · 按量 API · 国内版（火山方舟）", "豆包（国内版）", "openai",
            "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260915", "豆包", "国内版", "火山引擎的火山方舟（volcengine.com）"),
        Api("火山", "豆包 · 按量 API · 国际版（BytePlus ModelArk）", "豆包（国际版）", "openai",
            "https://ark.ap-southeast.bytepluses.com/api/v3", "dola-seed-2-1-turbo-260628", "豆包", "国际版", "BytePlus ModelArk（byteplus.com）"),
        PlanOf("火山", "火山方舟 · Agent Plan 套餐 · 国内版", "方舟 Agent Plan（国内版）",
            "https://ark.cn-beijing.volces.com/api/plan", "ark-code-latest", "火山方舟 Agent Plan", "国内版",
            "火山方舟的 Agent Plan 页面（套餐专属 Key，和方舟平台普通的 Key 不通用）", "", ArkModels, ArkNote,
            "https://ark.cn-beijing.volces.com/api/plan/v3"),
        PlanOf("火山", "火山方舟 · Coding Plan 套餐 · 国内版", "方舟 Coding Plan（国内版）",
            "https://ark.cn-beijing.volces.com/api/coding", "ark-code-latest", "火山方舟 Coding Plan", "国内版",
            "火山方舟的 Coding Plan 页面（套餐专属 Key，和方舟平台普通的 Key 不通用）", "", ArkModels, ArkNote),
        PlanOf("火山", "BytePlus · Agent Plan 套餐 · 国际版", "BytePlus Agent Plan（国际版）",
            "https://ark.ap-southeast.bytepluses.com/api/plan", "ark-code-latest", "火山方舟 Agent Plan", "国际版",
            "BytePlus ModelArk 的 Agent Plan 页面（套餐专属 Key）", "", ArkModels, ArkNote),
        PlanOf("火山", "BytePlus · Coding Plan 套餐 · 国际版", "BytePlus Coding Plan（国际版）",
            "https://ark.ap-southeast.bytepluses.com/api/coding", "ark-code-latest", "火山方舟 Coding Plan", "国际版",
            "BytePlus ModelArk 的 Coding Plan 页面（套餐专属 Key）", "", ArkModels, ArkNote,
            "https://ark.ap-southeast.bytepluses.com/api/coding/v3"),

        Header("硅基流动"),
        Api("硅基流动", "硅基流动 · 按量 API · 国内版（siliconflow.cn）", "硅基流动（国内版）", "openai",
            "https://api.siliconflow.cn/v1", "Pro/deepseek-ai/DeepSeek-R1", "硅基流动", "国内版", "siliconflow.cn"),
        Api("硅基流动", "硅基流动 · 按量 API · 国际版（siliconflow.com）", "硅基流动（国际版）", "openai",
            "https://api.siliconflow.com/v1", "deepseek-ai/DeepSeek-R1", "硅基流动", "国际版", "siliconflow.com"),

        Header("本机运行的模型与外部智能体"),
        new("Ollama（本机运行的模型）", "本地 Ollama", "openai", "http://localhost:11434/v1", "llama3"),
        // 外部智能体：BaseUrl 一栏借用来放启动命令，Model 一栏放参数（空格分隔）
        new("DeepSeek Harness（DSH，外部智能体）", "DSH", "acp", "dsh", "--profile acp"),
    };

    /// <summary>
    /// 各家“套餐专用”的 OpenAI 兼容地址（按主机名和路径开头认）。这些地址只该由指定的编程工具去调，
    /// 填在普通 AI 条目里、由工作台自己调用，按它们的规则可能被限制权益甚至封号。
    /// </summary>
    static readonly (string host, string path, string name)[] PlanOnly =
    {
        ("open.bigmodel.cn", "/api/coding", "智谱 GLM Coding Plan"),
        ("api.z.ai", "/api/coding", "智谱 GLM Coding Plan（国际版）"),
        ("api.kimi.com", "/coding", "Kimi Code 会员"),
        ("api.kimi.ai", "/coding", "Kimi Code 会员（国际版）"),
        ("coding.dashscope.aliyuncs.com", "", "阿里云百炼 Coding Plan"),
        ("coding-intl.dashscope.aliyuncs.com", "", "阿里云百炼 Coding Plan（国际版）"),
        ("token-plan.cn-beijing.maas.aliyuncs.com", "", "阿里云百炼 Token Plan"),
        ("token-plan.ap-southeast-1.maas.aliyuncs.com", "", "阿里云百炼 Token Plan（国际版）"),
        ("ark.cn-beijing.volces.com", "/api/coding", "火山方舟 Coding Plan"),
        ("ark.cn-beijing.volces.com", "/api/plan", "火山方舟 Agent Plan"),
        ("ark.ap-southeast.bytepluses.com", "/api/coding", "BytePlus Coding Plan"),
        ("ark.ap-southeast.bytepluses.com", "/api/plan", "BytePlus Agent Plan"),
    };

    static Uri Parse(string url) => Uri.TryCreate((url ?? "").Trim(), UriKind.Absolute, out var uri) ? uri : null;

    static string HostOf(string url) => Parse(url)?.Host.ToLowerInvariant() ?? "";

    static string PathOf(string url) => (Parse(url)?.AbsolutePath ?? "").TrimEnd('/').ToLowerInvariant();

    /// <summary>
    /// 按接口地址认出它是哪一家的哪个版本；认不出（或这家不分版本）时返回 null。
    /// plan = true 时在“经 Claude Code 调用的套餐”预设里找，否则在工作台直接调用的预设里找。
    /// 同一个主机名下有几项时，取路径对得上的那一项。
    /// </summary>
    public static AiPreset Recognize(string baseUrl, bool plan = false)
    {
        var host = HostOf(baseUrl);
        if (host.Length == 0) return null;
        var path = PathOf(baseUrl);
        var sameHost = All.Where(p => p.Family != null && p.Plan == plan && HostOf(p.BaseUrl) == host).ToList();
        return sameHost.FirstOrDefault(p => path.StartsWith(PathOf(p.BaseUrl))) ?? sameHost.FirstOrDefault();
    }

    /// <summary>这个地址如果是某家“套餐专用”的地址，返回套餐的名字；否则返回 null。</summary>
    public static string PlanOnlyName(string baseUrl)
    {
        var host = HostOf(baseUrl);
        if (host.Length == 0) return null;
        var path = PathOf(baseUrl);
        foreach (var (h, p, name) in PlanOnly)
            if (host == h && (p.Length == 0 || path == p || path.StartsWith(p + "/"))) return name;
        return null;
    }

    /// <summary>
    /// 同一家的另一种连接：给定的是按量 API，就返回这家的套餐；给定的是套餐，就返回这家的按量 API。
    /// 同一个版本（国内 / 国际）的排在前面。两种连接的地址和密钥都不通用，界面上要让人看得见。
    /// </summary>
    public static List<AiPreset> OtherBilling(AiPreset preset)
    {
        if (preset?.Provider == null) return new();
        return All.Where(p => p.Provider == preset.Provider && p.Protocol != null && p.IsPlanKind != preset.IsPlanKind &&
                              !(p.Protocol == "claude-code" && !p.Plan) && !(preset.Protocol == "claude-code" && !preset.Plan))
            .OrderByDescending(p => p.Region == preset.Region)
            .ToList();
    }

    /// <summary>
    /// 套餐的密钥通过哪个环境变量交给 Claude Code。各家文档大多用 ANTHROPIC_AUTH_TOKEN，
    /// Kimi 的文档用的是 ANTHROPIC_API_KEY。用户在“环境变量”里自己写了其中一个的话，以用户写的为准。
    /// </summary>
    public static string KeyVariable(string baseUrl) =>
        HostOf(baseUrl) is "api.kimi.com" or "api.kimi.ai" ? "ANTHROPIC_API_KEY" : "ANTHROPIC_AUTH_TOKEN";

    /// <summary>同一家服务的其他版本叫什么（比如当前是国内版，返回“国际版”）。</summary>
    public static string OtherRegions(AiPreset preset) =>
        string.Join("、", All.Where(p => p.Family == preset.Family && p.Region != preset.Region).Select(p => p.Region).Distinct());

    /// <summary>密钥被拒绝时的补充提示：分版本的服务，最常见的原因是密钥和接口地址不是同一个版本的。</summary>
    public static string WrongRegionHint(string baseUrl, bool plan = false)
    {
        var mine = Recognize(baseUrl, plan);
        if (mine == null) return "";
        var others = OtherRegions(mine);
        return others.Length == 0 ? ""
            : $" 另外请确认版本没有选错：现在填的是「{mine.Family}」{mine.Region}的地址，{others}的密钥在这里不能用。";
    }

    /// <summary>名字是不是工作台自动起的（选预设时带出来的）。是的话，换预设时可以跟着改名。</summary>
    public static bool IsAutoName(string name) =>
        string.IsNullOrWhiteSpace(name) || name == "新的 AI" || All.Any(p => p.Name == name);
}
