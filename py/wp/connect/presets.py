"""
常用 AI 服务的接口地址和默认模型（「从常用服务快速填入」）。和 C# 版 AiPresets.cs 是同一份数据：
地址和模型名取自各家官方文档（2026-11 核对）；模型更新很快，填进去之后可以随时在「模型名称」里改，
或者点“获取最新模型”从服务那边取列表（见 model_catalog）。

列表按服务商排，同一家的两种连接挨在一起，因为它们的地址和密钥都不一样：
 - 按量付费的 API：工作台自己直接调用；
 - 套餐（Coding Plan / Token Plan / 会员）：各家基本都规定“只能在指定的编程工具里用”，
   Claude Code 都在支持名单上，所以这一类交给官方的 Claude Code 程序去调用。
   MiniMax 的 M Plan 是例外，它允许任何兼容的工具直接用。

每一项是一个 dict：Label、Name、Protocol、BaseUrl、Model、Family、Region、KeySite、IsHeader、Provider、
Plan、PlanDirect、OpenAiUrl、Env、Models、Note（字段意思同 C# 的 AiPreset）。
"""
from urllib.parse import urlsplit


def _preset(label, name, protocol, base_url, model, family=None, region=None, key_site=None, **extra):
    p = {"Label": label, "Name": name, "Protocol": protocol, "BaseUrl": base_url, "Model": model,
         "Family": family, "Region": region, "KeySite": key_site, "IsHeader": False, "Provider": None,
         "Plan": False, "PlanDirect": False, "OpenAiUrl": "", "Env": "", "Models": [], "Note": ""}
    p.update(extra)
    return p


def _header(text):
    return _preset("── " + text + " ──", None, None, None, None, IsHeader=True)


def _api(provider, label, name, protocol, base_url, model, family=None, region=None, key_site=None):
    return _preset(label, name, protocol, base_url, model, family, region, key_site, Provider=provider)


def _plan(provider, label, name, base_url, model, family, region, key_site, env="", models=None, note="", openai_url=""):
    return _preset(label, name, "claude-code", base_url, model, family, region, key_site, Provider=provider, Plan=True,
                   Env=env, Models=list(models or []), Note=note, OpenAiUrl=openai_url)


ALIYUN_CN = "阿里云百炼（aliyun.com）"
ALIYUN_INTL = "Alibaba Cloud Model Studio（alibabacloud.com）"

GLM_MODELS = ["glm-5.4[1m]", "glm-5.4", "glm-5.3-flash[1m]", "glm-5.3-flash"]

KIMI_MODELS = ["k3.1-pro", "k3.1-pro-highspeed", "k3", "k3-256k", "kimi-for-coding", "kimi-for-coding-highspeed"]
KIMI_ENV = "CLAUDE_CODE_EFFORT_LEVEL=high\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=262144\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=262144"
KIMI_NOTE = "k3.1-pro 需要 Plus（老套餐 Moderato）及以上档位；老套餐 Andante 档请把模型改成 kimi-for-coding。"

TOKEN_PLAN_MODELS = ["auto", "qwen4-max", "qwen3.8-flash", "qwen3.6-flash"]
TOKEN_PLAN_ENV = ("ANTHROPIC_DEFAULT_HAIKU_MODEL=qwen3.6-flash\nANTHROPIC_DEFAULT_SONNET_MODEL=qwen3.8-flash\nANTHROPIC_DEFAULT_OPUS_MODEL=qwen4-max\n"
                  "CLAUDE_CODE_SUBAGENT_MODEL=auto\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=983616")
TOKEN_PLAN_NOTE = "模型填 auto 表示由套餐自己挑模型；想固定用某一个，可以改成 qwen4-max 这样的名字。"

# Grok Build 的命令行程序（grok）：官方文档（docs.grok.com/build/cli/headless-scripting，2026-12-29 核对）写明可以用
# grok agent stdio 当 ACP 外部智能体，登录用 grok 自己的流程（浏览器或 grok login --device-auth），工作台不碰。
GROK_BUILD_NOTE = ("已填入启动命令 grok 和参数 agent stdio（官方文档写的 ACP 用法）。前提是这台电脑上装好了 Grok Build 的命令行程序，"
                   "安装方法见 docs.grok.com 的 Grok Build 页面。装好后点下面的「登录 Grok 账号…」，在浏览器里用你的账号登录一次"
                   "（也可以在命令行里运行 grok；远程或没有浏览器时用 grok login --device-auth），再点「测试连接」。\n"
                   "用账号登录时花的是你订阅里的额度；文档没有写明各档订阅的额度怎么算，请以你自己账号里的用量为准。"
                   "如果你在“环境变量”里写了 XAI_API_KEY，又没有登录账号，它会改用这个密钥、按量计费。")

ARK_NOTE = "ark-code-latest 表示“用你在套餐控制台里选的那个模型”；也可以直接填某个模型的名字。"
ARK_MODELS = ["ark-code-latest"]


def all_presets():
    """全部预设（每次调用都是新的一份，可以随便改）。每一项多带一个 Detail：下拉列表里那行小字。"""
    items = _raw()
    for p in items:
        p["Detail"] = detail(p)
    return items


def _raw():
    return [
        _preset("选择一个服务…", None, None, None, None),

        _header("Claude（Anthropic）"),
        _api("Claude", "Claude · 按量 API", "Claude", "anthropic", "https://api.anthropic.com", "claude-opus-5-5"),
        # Claude 自己的订阅：位置留空自动查找，模型留空用它的默认
        _api("Claude", "Claude · 订阅（用 Claude 账号登录，不用 API 密钥）", "Claude Code", "claude-code", "", ""),

        _header("OpenAI、DeepSeek"),
        _api("OpenAI", "OpenAI · 按量 API", "OpenAI", "openai", "https://api.openai.com/v1", "gpt-6.2-astra"),
        # ChatGPT 账号里的 Codex 额度：由官方的 Codex 程序调用，位置留空自动查找，模型留空用它的默认
        _api("OpenAI", "OpenAI · Codex（用 ChatGPT 账号登录，花 Codex 的额度，不用 API 密钥）", "Codex", "codex", "", ""),
        _api("DeepSeek", "DeepSeek · 按量 API（只有一个版本，国内外通用）", "DeepSeek", "openai", "https://api.deepseek.com", "deepseek-flash"),

        # 2026-12-29 照 docs.grok.com 核对（docs.x.ai 已经跳到那里）：接口地址改叫 api.grok.com（旧的 api.x.ai 还能用，
        # 密钥通用）；grok-4.7 是现在最强的，grok-4.3 便宜一半、上下文 1M。另有只在美国处理请求的 us.api.grok.com（只有 4.7 / 4.6，贵 10%）。
        _header("Grok（xAI）"),
        _api("xAI", "Grok · 按量 API（xAI）", "Grok", "openai", "https://api.grok.com/v1", "grok-4.7",
             key_site="console.x.ai 的 API Keys 页面（先充值才能用）"),
        # 外部智能体：BaseUrl 一栏借用来放启动命令，Model 一栏放参数（空格分隔）
        _preset("Grok Build · 套餐（用你的账号登录，外部智能体）", "Grok Build", "acp", "grok", "agent stdio",
                Note=GROK_BUILD_NOTE, DetailText="装在这台电脑上的 Grok Build 程序（grok），由工作台启动，用你登录的账号和订阅额度"),

        _header("智谱 GLM"),
        _api("智谱", "智谱 GLM · 按量 API · 国内版（bigmodel.cn）", "智谱 GLM（国内版）", "openai",
             "https://open.bigmodel.cn/api/paas/v4", "glm-5.4", "智谱 GLM", "国内版", "bigmodel.cn"),
        _api("智谱", "智谱 GLM · 按量 API · 国际版（Z.ai）", "智谱 GLM（国际版）", "openai",
             "https://api.z.ai/api/paas/v4", "glm-5.4", "智谱 GLM", "国际版", "z.ai"),
        _plan("智谱", "智谱 GLM · Coding Plan 套餐 · 国内版（bigmodel.cn）", "智谱 GLM Coding Plan（国内版）",
              "https://open.bigmodel.cn/api/anthropic", "glm-5.4[1m]", "智谱 GLM Coding Plan", "国内版",
              "bigmodel.cn 的「编程套餐」页面（套餐专用的 Key，和标准 API 的 Key 不通用）",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL=glm-5.3-flash[1m]\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=512000\nAPI_TIMEOUT_MS=3000000",
              GLM_MODELS, openai_url="https://open.bigmodel.cn/api/coding/paas/v4"),
        _plan("智谱", "智谱 GLM · Coding Plan 套餐 · 国际版（Z.ai）", "智谱 GLM Coding Plan（国际版）",
              "https://api.z.ai/api/anthropic", "glm-5.4[1m]", "智谱 GLM Coding Plan", "国际版",
              "z.ai 的 Coding Plan 页面（套餐专用的 Key，和标准 API 的 Key 不通用）",
              "ANTHROPIC_DEFAULT_HAIKU_MODEL=glm-5.3-flash[1m]\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=1000000\nCLAUDE_CODE_MAX_CONTEXT_TOKENS=1000000\nAPI_TIMEOUT_MS=3000000",
              GLM_MODELS, openai_url="https://api.z.ai/api/coding/paas/v4"),

        _header("通义千问（阿里云百炼）"),
        _api("阿里云", "通义千问 · 按量 API · 国内版（北京）", "通义千问（国内版）", "openai",
             "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国内版", ALIYUN_CN),
        _api("阿里云", "通义千问 · 按量 API · 国际版（新加坡）", "通义千问（国际版·新加坡）", "openai",
             "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国际版（新加坡）", ALIYUN_INTL),
        _api("阿里云", "通义千问 · 按量 API · 国际版（美国）", "通义千问（国际版·美国）", "openai",
             "https://dashscope-us.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "国际版（美国）", ALIYUN_INTL),
        _api("阿里云", "通义千问 · 按量 API · 香港", "通义千问（香港）", "openai",
             "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1", "qwen4-max", "通义千问", "香港", ALIYUN_INTL),
        _plan("阿里云", "阿里云百炼 · Token Plan 套餐 · 国内版（北京）", "百炼 Token Plan（国内版）",
              "https://token-plan.cn-beijing.maas.aliyuncs.com/apps/anthropic", "auto", "阿里云百炼 Token Plan", "国内版",
              "阿里云百炼的 Token Plan 页面（以 sk-sp- 开头的套餐 Key，和按量计费的 Key 不通用）", TOKEN_PLAN_ENV, TOKEN_PLAN_MODELS, TOKEN_PLAN_NOTE),
        _plan("阿里云", "阿里云百炼 · Token Plan 套餐 · 国际版（新加坡）", "百炼 Token Plan（国际版）",
              "https://token-plan.ap-southeast-1.maas.aliyuncs.com/apps/anthropic", "auto", "阿里云百炼 Token Plan", "国际版（新加坡）",
              "Alibaba Cloud Model Studio 的 Token Plan 页面（以 sk-sp- 开头的套餐 Key）", TOKEN_PLAN_ENV, TOKEN_PLAN_MODELS, TOKEN_PLAN_NOTE),
        _plan("阿里云", "阿里云百炼 · Coding Plan 套餐（旧版）· 国内版", "百炼 Coding Plan（旧版）",
              "https://coding.dashscope.aliyuncs.com/apps/anthropic", "qwen3.7-plus", "阿里云百炼 Coding Plan（旧版）", "国内版",
              "阿里云百炼的 Coding Plan 页面（以 sk-sp- 开头的套餐 Key，和按量计费的 Key 不通用）", "",
              ["qwen3.7-plus", "qwen3.6-plus", "qwen3.5-plus", "kimi-k2.5", "glm-5", "MiniMax-M2.5"],
              "旧版套餐只认文档里列出的这几个模型的准确名字。", "https://coding.dashscope.aliyuncs.com/v1"),

        _header("Kimi（月之暗面）"),
        _api("Kimi", "Kimi · 按量 API · 国内版（moonshot.cn）", "Kimi（国内版）", "openai",
             "https://api.moonshot.cn/v1", "kimi-k3.1-pro", "Kimi", "国内版", "platform.kimi.com"),
        _api("Kimi", "Kimi · 按量 API · 国际版（moonshot.ai）", "Kimi（国际版）", "openai",
             "https://api.moonshot.ai/v1", "kimi-k3.1-pro", "Kimi", "国际版", "platform.kimi.ai"),
        _plan("Kimi", "Kimi · Kimi Code 会员套餐 · 国内版（kimi.com）", "Kimi Code（国内版）",
              "https://api.kimi.com/coding/", "k3.1-pro", "Kimi Code 会员", "国内版",
              "kimi.com 的 Kimi Code 控制台（会员专用的 Key，和开放平台的 Key 不通用）", KIMI_ENV, KIMI_MODELS, KIMI_NOTE,
              "https://api.kimi.com/coding/v1"),
        _plan("Kimi", "Kimi · Kimi Code 会员套餐 · 国际版（kimi.ai）", "Kimi Code（国际版）",
              "https://api.kimi.ai/coding/", "k3.1-pro", "Kimi Code 会员", "国际版",
              "kimi.ai 的 Kimi Code 控制台（会员专用的 Key，和开放平台的 Key 不通用）", KIMI_ENV, KIMI_MODELS, KIMI_NOTE,
              "https://api.kimi.ai/coding/v1"),

        _header("MiniMax"),
        _api("MiniMax", "MiniMax · 按量 API · 国内版（minimax.cn）", "MiniMax（国内版）", "openai",
             "https://api.minimax.cn/v1", "MiniMax-M3", "MiniMax", "国内版", "platform.minimax.cn"),
        _api("MiniMax", "MiniMax · 按量 API · 国际版（minimax.io）", "MiniMax（国际版）", "openai",
             "https://api.minimax.io/v1", "MiniMax-M3", "MiniMax", "国际版", "platform.minimax.io"),
        # MiniMax 的套餐允许任何兼容的工具直接调用，地址和按量的一样，只是密钥和默认模型不同
        _preset("MiniMax · M Plan 套餐 · 国内版", "MiniMax M Plan（国内版）", "openai",
                "https://api.minimax.cn/v1", "MiniMax-M3.1-Flash", "MiniMax M Plan", "国内版",
                "platform.minimax.cn 的「套餐详情」页面（订阅 Key，和按量计费的 Key 不通用）", Provider="MiniMax", PlanDirect=True),
        _preset("MiniMax · M Plan 套餐 · 国际版", "MiniMax M Plan（国际版）", "openai",
                "https://api.minimax.io/v1", "MiniMax-M3.1-Flash", "MiniMax M Plan", "国际版",
                "platform.minimax.io 的 M Plan 页面（订阅 Key，和按量计费的 Key 不通用）", Provider="MiniMax", PlanDirect=True),

        _header("豆包（火山方舟 / BytePlus）"),
        _api("火山", "豆包 · 按量 API · 国内版（火山方舟）", "豆包（国内版）", "openai",
             "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260915", "豆包", "国内版", "火山引擎的火山方舟（volcengine.com）"),
        _api("火山", "豆包 · 按量 API · 国际版（BytePlus ModelArk）", "豆包（国际版）", "openai",
             "https://ark.ap-southeast.bytepluses.com/api/v3", "dola-seed-2-1-turbo-260628", "豆包", "国际版", "BytePlus ModelArk（byteplus.com）"),
        _plan("火山", "火山方舟 · Agent Plan 套餐 · 国内版", "方舟 Agent Plan（国内版）",
              "https://ark.cn-beijing.volces.com/api/plan", "ark-code-latest", "火山方舟 Agent Plan", "国内版",
              "火山方舟的 Agent Plan 页面（套餐专属 Key，和方舟平台普通的 Key 不通用）", "", ARK_MODELS, ARK_NOTE,
              "https://ark.cn-beijing.volces.com/api/plan/v3"),
        _plan("火山", "火山方舟 · Coding Plan 套餐 · 国内版", "方舟 Coding Plan（国内版）",
              "https://ark.cn-beijing.volces.com/api/coding", "ark-code-latest", "火山方舟 Coding Plan", "国内版",
              "火山方舟的 Coding Plan 页面（套餐专属 Key，和方舟平台普通的 Key 不通用）", "", ARK_MODELS, ARK_NOTE),
        _plan("火山", "BytePlus · Agent Plan 套餐 · 国际版", "BytePlus Agent Plan（国际版）",
              "https://ark.ap-southeast.bytepluses.com/api/plan", "ark-code-latest", "火山方舟 Agent Plan", "国际版",
              "BytePlus ModelArk 的 Agent Plan 页面（套餐专属 Key）", "", ARK_MODELS, ARK_NOTE),
        _plan("火山", "BytePlus · Coding Plan 套餐 · 国际版", "BytePlus Coding Plan（国际版）",
              "https://ark.ap-southeast.bytepluses.com/api/coding", "ark-code-latest", "火山方舟 Coding Plan", "国际版",
              "BytePlus ModelArk 的 Coding Plan 页面（套餐专属 Key）", "", ARK_MODELS, ARK_NOTE,
              "https://ark.ap-southeast.bytepluses.com/api/coding/v3"),

        _header("硅基流动"),
        _api("硅基流动", "硅基流动 · 按量 API · 国内版（siliconflow.cn）", "硅基流动（国内版）", "openai",
             "https://api.siliconflow.cn/v1", "Pro/deepseek-ai/DeepSeek-R1", "硅基流动", "国内版", "siliconflow.cn"),
        _api("硅基流动", "硅基流动 · 按量 API · 国际版（siliconflow.com）", "硅基流动（国际版）", "openai",
             "https://api.siliconflow.com/v1", "deepseek-ai/DeepSeek-R1", "硅基流动", "国际版", "siliconflow.com"),

        _header("本机运行的模型与外部智能体"),
        _preset("Ollama（本机运行的模型）", "本地 Ollama", "openai", "http://localhost:11434/v1", "llama3"),
        # 外部智能体：BaseUrl 一栏借用来放启动命令，Model 一栏放参数（空格分隔）
        _preset("DeepSeek Harness（DSH，外部智能体）", "DSH", "acp", "dsh", "--profile acp"),
    ]


# 各家“套餐专用”的 OpenAI 兼容地址（按主机名和路径开头认）。这些地址只该由指定的编程工具去调，
# 填在普通 AI 条目里、由工作台自己调用，按它们的规则可能被限制权益甚至封号。
PLAN_ONLY = [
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
]


def is_plan_kind(p):
    return bool(p.get("Plan") or p.get("PlanDirect"))


def selectable(p):
    return not p.get("IsHeader")


def detail(p):
    """下拉列表里每一项下面那行小字：连的是哪个地址、怎么计费、由谁调用。"""
    if p.get("IsHeader") or p.get("Protocol") is None:
        return ""
    base = p.get("BaseUrl") or ""
    if p.get("Plan"):
        return f"{base}　·　包月套餐，由 Claude Code 调用"
    if p.get("PlanDirect"):
        return f"{base}　·　包月套餐（这家允许直接调用），用套餐的密钥"
    if p["Protocol"] == "claude-code":
        return "不用填地址和密钥，在 Claude Code 里用 Claude 账号登录"
    if p["Protocol"] == "acp":
        return p.get("DetailText") or "装在这台电脑上的另一个 AI 程序，由工作台启动"
    if p["Protocol"] == "codex":
        return "不用填地址和密钥，由官方的 Codex 程序调用，用 ChatGPT 账号登录"
    if "localhost" in base:
        return f"{base}　·　本机运行，不需要密钥"
    return f"{base}　·　按量付费的 API，工作台直接调用"


def display(p):
    """下拉列表里读屏软件和自动化测试看到的名字。"""
    return p["Label"] if p.get("IsHeader") or not p.get("BaseUrl") else f"{p['Label']}  {p['BaseUrl']}"


def _parse(url):
    try:
        u = urlsplit((url or "").strip())
        return u if u.scheme and u.hostname else None
    except ValueError:
        return None


def host_of(url):
    u = _parse(url)
    return (u.hostname or "").lower() if u else ""


def path_of(url):
    u = _parse(url)
    return (u.path or "").rstrip("/").lower() if u else ""


def recognize(base_url, plan=False):
    """
    按接口地址认出它是哪一家的哪个版本；认不出（或这家不分版本）时返回 None。
    plan = True 时在“经 Claude Code 调用的套餐”预设里找，否则在工作台直接调用的预设里找。
    同一个主机名下有几项时，取路径对得上的那一项。
    """
    host = host_of(base_url)
    if not host:
        return None
    path = path_of(base_url)
    same = [p for p in all_presets() if p.get("Family") and bool(p.get("Plan")) == bool(plan) and host_of(p["BaseUrl"]) == host]
    for p in same:
        if path.startswith(path_of(p["BaseUrl"])):
            return p
    return same[0] if same else None


def plan_preset(base_url):
    """这个地址正好是某个“经 Claude Code 调用的套餐”预设的地址（主机一样、路径对得上）：返回那个预设；不是返回 None。"""
    host, path = host_of(base_url), path_of(base_url)
    if not host:
        return None
    for p in all_presets():
        if p.get("Plan") and p.get("BaseUrl") and host_of(p["BaseUrl"]) == host:
            want = path_of(p["BaseUrl"])
            if path == want or path.startswith(want + "/"):
                return p
    return None


OPENAI_SHAPED = ("/chat/completions", "/compatible-mode", "/paas/v4", "/openai", "/api/v3", "/v1/chat")


def format_hint(protocol, base_url):
    """
    「接口类型」和「接口地址」对不上时的提示（按地址的样子判断）；对得上（或看不出来）返回 ""。
    比如把套餐给 Claude Code 用的 Claude 格式地址（…/api/anthropic）配上「OpenAI 兼容接口」：服务器回的东西工作台读不懂，
    以前「测试连接」还会显示“连接成功”、回复却是空的（2026-12-11 用户遇到的）。
    """
    path = path_of(base_url)
    if not path and not host_of(base_url):
        return ""
    if protocol == "openai" and "/anthropic" in path:
        plan = plan_preset(base_url)
        if plan is not None:
            return (f"这是「{plan.get('Family')}」{plan.get('Region')}的套餐地址：给 Claude Code 用的、Claude 格式的接口，"
                    "选「OpenAI 兼容接口」读不懂它的回复；而且套餐按规则只能在指定的编程工具里用。"
                    f"请在上面的列表里选「{plan.get('Label')}」，由 Claude Code 去调用。")
        return "这个地址看起来是 Claude 格式的接口（地址里有 /anthropic），选「OpenAI 兼容接口」读不懂它的回复：接口类型请选「Claude 原生接口」。"
    if protocol == "anthropic" and any(x in path for x in OPENAI_SHAPED):
        return "这个地址看起来是 OpenAI 兼容的接口，选「Claude 原生接口」读不懂它的回复：接口类型请选「OpenAI 兼容接口」。"
    return ""


def plan_only_name(base_url):
    """这个地址如果是某家“套餐专用”的地址，返回套餐的名字；否则返回 None。"""
    host = host_of(base_url)
    if not host:
        return None
    path = path_of(base_url)
    for h, p, name in PLAN_ONLY:
        if host == h and (not p or path == p or path.startswith(p + "/")):
            return name
    return None


def other_billing(preset):
    """
    同一家的另一种连接：给定的是按量 API，就返回这家的套餐；给定的是套餐，就返回这家的按量 API。
    同一个版本（国内 / 国际）的排在前面。
    """
    if not preset or not preset.get("Provider"):
        return []
    found = [p for p in all_presets()
             if p.get("Provider") == preset["Provider"] and p.get("Protocol") is not None
             and is_plan_kind(p) != is_plan_kind(preset)
             and not (p["Protocol"] == "claude-code" and not p.get("Plan"))
             and not (preset.get("Protocol") == "claude-code" and not preset.get("Plan"))]
    return sorted(found, key=lambda p: p.get("Region") != preset.get("Region"))


def key_variable(base_url):
    """套餐的密钥通过哪个环境变量交给 Claude Code。Kimi 的文档用 ANTHROPIC_API_KEY，其余用 ANTHROPIC_AUTH_TOKEN。"""
    return "ANTHROPIC_API_KEY" if host_of(base_url) in ("api.kimi.com", "api.kimi.ai") else "ANTHROPIC_AUTH_TOKEN"


def other_regions(preset):
    """同一家服务的其他版本叫什么（比如当前是国内版，返回“国际版”）。"""
    seen = []
    for p in all_presets():
        if p.get("Family") == preset.get("Family") and p.get("Region") != preset.get("Region") and p.get("Region") not in seen:
            seen.append(p.get("Region"))
    return "、".join(r for r in seen if r)


def wrong_region_hint(base_url, plan=False):
    """密钥被拒绝时的补充提示：分版本的服务，最常见的原因是密钥和接口地址不是同一个版本的。"""
    mine = recognize(base_url, plan)
    if not mine:
        return ""
    others = other_regions(mine)
    if not others:
        return ""
    return f" 另外请确认版本没有选错：现在填的是「{mine['Family']}」{mine['Region']}的地址，{others}的密钥在这里不能用。"


def is_auto_name(name):
    """名字是不是工作台自动起的（选预设时带出来的）。是的话，换预设时可以跟着改名。"""
    return not (name or "").strip() or name == "新的 AI" or any(p.get("Name") == name for p in all_presets())
