"""
「思考程度」（存在 AI 接入的 "Effort"，空 = 用模型自己的默认）：哪个模型有哪几档、参数怎么写（2026-12-16，照各家官方文档）。

- rule(ai) -> Rule(levels, default, why)：levels 是这个模型真正有的档位（model.EFFORTS 里的几个）；空 = 它没有档位，why 说原因。
  设置页只列 levels 里的，免得选了一档、对方其实并到另一档去。
- value(ai)：这次真正要发的那一档（""= 什么都不发）。存着的档位这个模型没有时（换过模型），往上找最近的一档。
- for_task(ai, want)：上级派活、打回时给这一件事定的档位，用不用得上、按哪一档。用户自己选过档位的以用户的为准（见 fixed）。
- 主体自己的档位（主体的 "Effort"：它用 set_effort 自己调的，或者用户在「AI 明细」里给它定的）：own(ai, agent)。
  一轮真正用哪一档见 for_turn：AI 接入里固定的 > 上级给这一件事定的 > 主体自己的 > 模型的默认。
- apply(ai, body)：普通 API 把它写进请求里：OpenAI 兼容接口是 reasoning_effort，Claude 格式的接口是 output_config.effort。
  Claude Code 用环境变量、Codex 用 turn/start 的 effort，在它们自己那里写，档位也从这里取。
- replay(ai, tools)：以前的回答要不要把思考内容（reasoning_content）一起带回去。

档位按模型的名字认（同一个模型放在哪家平台，档位大体一样），个别平台不一样的单独写。不认识的模型五档都给，按通用写法发；
对方不认时 ai_client 会在报错后面提醒改回「默认」。
"""
import re
from collections import namedtuple
from urllib.parse import urlsplit

from wp.core import model, secret

Rule = namedtuple("Rule", "levels default why")
ALL = tuple(v for v, _ in model.EFFORTS)        # low medium high xhigh max
LOW_HIGH_MAX = ("low", "high", "max")
UNKNOWN = "没有查到这个模型有哪几档，按通用的写法发。要是报错，就改回「默认」。"


def _none(why):
    return Rule((), "", why)


def host_of(ai):
    try:
        return (urlsplit((ai.get("BaseUrl") or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _under(host, *domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def _version(name, family):
    """“glm-5.4-x”“kimi-k3.1-pro”里的 (5, 4)、(3, 1)；豆包那种“2-1”也认。没有就是 None。"""
    m = re.search(family + r"[-_]?[a-z]?(\d+)(?:[.\-](\d{1,2})(?!\d))?", name)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else None


def _claude(name):
    if re.search(r"haiku-4|sonnet-4-5|sonnet-4-2|opus-4-1|opus-4-2|claude-3", name):
        return _none("这个型号的 Claude 没有思考程度这一项，4.6 以后的才有。")
    if "opus-4-5" in name:
        return Rule(("low", "medium", "high"), "high", "")
    if re.search(r"(opus|sonnet)-4-6", name):
        return Rule(("low", "medium", "high", "max"), "high", "")
    return Rule(ALL, "medium" if re.search(r"opus-5-5|haiku-5-5", name) else "high", "")


def _openai(name):
    v = _version(name, "gpt")
    if v is None:                       # o1、o3、o4-mini……
        return Rule(("low", "medium", "high"), "medium", "")
    if v < (5, 0) or "chat" in name:
        return _none("这个模型不会先思考再回答，没有这一项。")
    return Rule(ALL if v >= (5, 6) else ("low", "medium", "high", "xhigh") if v >= (5, 2) else ("low", "medium", "high"), "", "")


def _grok(name):
    """照 docs.grok.com 的 reasoning 页（2026-12-29）。注意 grok-4.20 比 4.3 还早，版本号不能直接比大小。"""
    if "non-reasoning" in name:
        return _none("这是 Grok 不先思考的版本，没有这一项。")
    v = _version(name, "grok")
    if v is None or v[0] != 4 or v[1] >= 10:            # grok-4.20 这些文档没写档位
        return Rule(ALL, "", UNKNOWN)
    if v >= (4, 6):
        return Rule(("low", "medium", "high", "xhigh"), "high", "")
    if v == (4, 5):
        return Rule(("low", "medium", "high"), "high", "")
    if v == (4, 3):
        return Rule(("low", "medium"), "low", "")
    return Rule(ALL, "", UNKNOWN)


def rule(ai) -> Rule:
    if not ai or ai.get("Protocol") == "acp":
        return _none("外部智能体想多久由它自己的设置决定。")
    if model.is_codex(ai) or (model.is_claude_code(ai) and not ai.get("PlanMode")):
        return Rule(ALL, "", "")
    host = host_of(ai)
    full = (ai.get("Model") or "").strip().lower()
    name = full.rsplit("/", 1)[-1]      # 平台上常写成“厂商/模型”
    if not name:
        return Rule(ALL, "", "")

    if _under(host, "siliconflow.cn", "siliconflow.com"):
        if "deepseek-v4" in name or "glm-5.2" in name:
            return Rule(("high", "max"), "high", "")
        return _none("硅基流动上的这个模型没有档位（它用的是“最多想多少字”，工作台没有做）。")
    if _under(host, "aliyuncs.com") and full.startswith("kimi/"):
        return _none("百炼上月之暗面直供的 Kimi 只有「最高」一档。")

    if "claude" in name:
        return _claude(name)
    if name.startswith("grok"):
        return _grok(name)
    if re.match(r"(gpt-|o\d)", name):
        return _openai(name)
    if "deepseek" in name:
        if re.search(r"r1|v[123](?!\d)", name):
            return _none("这个型号的 DeepSeek 没有档位，V4 以后的才有。")
        return Rule(LOW_HIGH_MAX, "high", "")
    if "glm" in name:
        v = _version(name, "glm")
        if v and v >= (5, 3):
            return Rule(LOW_HIGH_MAX, "max", "")
        if v == (5, 2):
            return Rule(("high", "max"), "max", "")
        return _none("这个型号的 GLM 只能自己决定想不想，没有档位；GLM-5.2 以后的才有。")
    if "kimi" in name or re.match(r"k\d", name):
        v = _version(name, "kimi" if "kimi" in name else "")
        if v and v >= (3, 0):
            return Rule(LOW_HIGH_MAX, "max", "")
        return _none("这个型号的 Kimi 没有档位，K3 以后的才有。")
    if "minimax" in name:
        v = _version(name, "minimax")
        return Rule(ALL, "max", "") if v and v >= (3, 1) else _none("这个型号的 MiniMax 会忽略思考程度，M3.1 以后的才认。")
    if re.search(r"(doubao|dola)-seed", name):
        v = _version(name, "seed")
        if v and v[0] == 2 and v[1] < 2:
            return Rule(("low", "medium", "high"), "high" if v[1] == 1 else "medium", "")
        if "evolving" in name or (v and (2, 2) <= v < (100, 0)):
            return Rule(LOW_HIGH_MAX, "high", "")
        return _none("这个型号的豆包没有档位，Seed 2.0 以后的才有。")
    if re.match(r"(qwen|qwq|qvq)", name):
        v = _version(name, "qwen")
        if v and v >= (4, 0):
            return Rule(("low", "high", "xhigh"), "high", "")
        if v and (v >= (3, 8) or name.startswith("qwen3.6-flash")):
            return Rule(("low", "medium", "xhigh"), "xhigh", "")
        return _none("这个型号的千问没有档位（它用的是“最多想多少字”，工作台没有做），qwen3.8 以后的才有。")
    return Rule(ALL, "", UNKNOWN)


def value(ai) -> str:
    """这次要发的那一档；不用发是空字符串。"""
    want = str((ai or {}).get("Effort") or "").strip().lower()
    if want not in ALL:
        return ""
    levels = rule(ai).levels
    if not levels or want in levels:
        return want if levels else ""
    higher = [x for x in levels if ALL.index(x) > ALL.index(want)]
    return higher[0] if higher else levels[-1]


def fixed(ai) -> str:
    """用户自己给这个 AI 定死的档位：在「思考程度」里选的，或者写在 Claude Code 的“环境变量”里的。没定是空字符串。"""
    v = value(ai)
    if v or not model.is_claude_code(ai):
        return v
    for line in (secret.get(ai, "Env") or "").splitlines():
        key, eq, text = line.partition("=")
        if eq and key.strip().upper() == "CLAUDE_CODE_EFFORT_LEVEL":
            return text.strip().lower()
    return ""


def parse(text):
    """上级写的档位：英文、中文名都认。返回 (档位, 认不认得)；没写是 ("", True)。"""
    t = str(text or "").strip().lower()
    if t in ("", "default", "默认"):
        return "", True
    t = {name: v for v, name in model.EFFORTS}.get(t, t)
    return (t, True) if t in ALL else ("", False)


def for_task(ai, want):
    """
    上级给这一件事定了 want 这一档：返回 (真正要用的档位, 要告诉上级的一句话)。
    档位为空 = 这一档用不上（用户已经定死了、这个模型没有档位），照这个 AI 平时的来；那句话为空 = 就是按它说的。
    """
    if not want or not ai:
        return "", ""
    mine = fixed(ai)
    if mine:
        return "", f"用户已经把它的思考程度定成「{model.effort_label(mine)}」，这次按用户定的来"
    r = rule(ai)
    if not r.levels:
        return "", "它用的模型没有思考档位，这次按它自己的来"
    got = value(dict(ai, Effort=want))
    return got, "" if got == want else f"它的模型没有「{model.effort_label(want)}」这一档，这次用的是最近的「{model.effort_label(got)}」"


def can_adjust(ai) -> bool:
    """这个 AI 的档位还能不能另外定（上级定、主体自己调）：模型有档位，用户又没在 AI 接入里定死。"""
    return bool(ai) and bool(rule(ai).levels) and not fixed(ai)


def own(ai, agent) -> str:
    """这个主体自己平时用的档位（核对过、用得上的）；没有或用不上是空字符串。"""
    return for_task(ai, parse((agent or {}).get("Effort"))[0])[0]


def for_turn(ai, agent, boss=""):
    """这一轮用的那份 AI 设置：上级给这一件事定了（boss，已经核对过）就按上级的，不然按主体自己的；都没有就原样（固定的、默认的）。"""
    level = boss or own(ai, agent)
    return dict(ai, Effort=level) if ai and level else ai


def boss_note(ai) -> str:
    """写在上级看到的下级名单后面：这位的思考程度它能不能定、有哪几档。"""
    if not ai or not rule(ai).levels:
        return ""
    mine = fixed(ai)
    return (f"思考程度用户定成「{model.effort_label(mine)}」" if mine else
            "思考程度你派活时可以定：" + " / ".join(rule(ai).levels))


def apply(ai, body, claude):
    """把选的那一档写进普通 API 的请求（claude：是不是 Claude 格式的接口）。没选就什么都不加。返回写进去的那一档。"""
    v = value(ai)
    if v:
        if claude:
            body.setdefault("output_config", {})["effort"] = v
        else:
            body["reasoning_effort"] = v
    return v


def replay(ai, tools) -> str:
    """
    以前的回答里的思考内容要不要带回去（OpenAI 兼容接口）：
    "all"：每一条都得有这个字段，没有的写成空的（DeepSeek：官方文档说带工具的请求缺了会报 400。
    2026-12-16 拿 deepseek-flash 实测，缺了也没报，但照文档做：它哪天严格起来也不会坏，思路也接得上）；
    "have"：有就带上（Kimi、GLM：官方要求 / 建议原样带回，想到一半的思路才接得上）；
    ""：不带（别家不认识这个字段，有的会因此拒绝整个请求）。
    """
    if not tools:
        return ""
    host, name = host_of(ai), (ai.get("Model") or "").lower()
    if _under(host, "deepseek.com"):
        return "all"
    if _under(host, "moonshot.cn", "moonshot.ai", "kimi.com", "kimi.ai") or (_under(host, "z.ai", "bigmodel.cn") and "glm" in name):
        return "have"
    return ""
