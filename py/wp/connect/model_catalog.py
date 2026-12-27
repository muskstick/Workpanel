"""
「获取最新模型」：向 AI 服务要它现在提供的模型列表，省得照着文档手抄模型名（和 C# 版 ModelCatalog.cs 一样）。
OpenAI 兼容接口是 GET {地址}/models，Claude 原生接口是 GET {地址}/v1/models，这两个都是各家通用的做法。
不是每家都提供（比如有的套餐接口没有），取不到时说明原因，模型名称仍然可以手动填。

一个模型是 dict：{"Id", "Created"(datetime 或 None), "Label"(服务给的显示名或 None)}。
fetch 返回 {"models": [...], "note": 一句说明, "from_service": 是不是刚从服务那边取到的}；取不到抛 CatalogError（中文原因）。
"""
import datetime
import json
import re
from urllib.parse import quote, urlsplit

from wp.connect import net, presets
from wp.core import model, secret

NOT_CHAT = re.compile(
    "embed|rerank|bge-|tts|whisper|asr|speech|audio|voice|dall-e|image|imagen|sora|video|veo-|wan\\d|cogview|cogvideo|kling|flux|"
    "stable-diffusion|sdxl|seedream|seedance|moderation|guard|ocr|realtime|transcri|music|t2v|i2v|t2i|paraformer|sensevoice|cosyvoice",
    re.IGNORECASE)


class CatalogError(Exception):
    """取不到模型列表的原因（中文）。"""


class _NoList(Exception):
    def __init__(self, status):
        super().__init__(f"这个地址没有提供模型列表（HTTP {status}）。")


def looks_like_chat(model_id):
    """看名字像不像对话用的模型（向量、语音、绘图一类的默认不显示）。"""
    return NOT_CHAT.search(model_id or "") is None


def info(model_id, created=None, label=None):
    return {"Id": model_id, "Created": created, "Label": label}


def display(m):
    return m["Id"] if m["Id"] else "（留空 = 用 Claude Code 的默认模型）"


def hint(m):
    """右边灰色的小字：服务给的显示名和发布日期，有什么显示什么。"""
    parts = [m.get("Label") or "", m["Created"].strftime("%Y-%m-%d") if m.get("Created") else ""]
    return " · ".join(p for p in parts if p.strip())


def parse_pairs(text, separator="="):
    """“环境变量”一栏：一行一个 名字=值（# 开头的是注释）。名字不分大小写。"""
    result = {}
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        i = line.find(separator)
        if not line or line.startswith("#") or i <= 0:
            continue
        result[line[:i].strip().upper()] = line[i + 1:].strip()
    return result


def _is_plan(ai):
    return ai.get("Protocol") == "claude-code" and bool(ai.get("PlanMode"))


def key_of(ai):
    """套餐模式下密钥也可能写在“环境变量”里。"""
    key = (secret.get(ai, "ApiKey") or "").strip()
    if key or not _is_plan(ai):
        return key
    pairs = parse_pairs(secret.get(ai, "Env"))
    for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        if name in pairs:
            return pairs[name].strip()
    return ""


def fetch(k, ai, cancel=None):
    if ai.get("Protocol") == "claude-code" and not _is_plan(ai):
        return {"models": [info(""), info("fable", None, "最强的一档"), info("opus"), info("sonnet"), info("haiku", None, "最快的一档")],
                "note": "用 Claude 账号登录时，Claude Code 没有“列出模型”的功能。下面是它认识的简称，每个简称总是指向那一档里最新的模型；"
                        "你的订阅能用哪几档，以 Claude 那边为准。",
                "from_service": False}
    if ai.get("Protocol") == "codex":
        from wp.connect import codex
        try:
            found = codex.models(k, ai, cancel)
        except Exception as e:
            raise CatalogError(str(e) or "Codex 没有给出模型列表。")
        def label(m):
            text = (m["name"] if m["name"] != m["id"] else "") + ("（默认）" if m["default"] else "")
            effort = f"不选思考程度时是「{model.effort_label(m['effort'])}」" if m.get("effort") else ""
            return " · ".join(x for x in (text, effort) if x)
        return {"models": [info(m["id"], None, label(m)) for m in found if m["id"]],
                "note": "这是 Codex 告诉工作台、你的 ChatGPT 账号现在能用的模型（只是查询，不花额度）。模型名称留空就用 Codex 的默认。",
                "from_service": True}
    if model.is_external(ai) and not _is_plan(ai):
        raise CatalogError("外部智能体用哪个模型由它自己的设置决定，这里取不到列表。")

    base_url = (ai.get("BaseUrl") or "").strip().rstrip("/")
    try:
        u = urlsplit(base_url)
        ok = u.scheme in ("http", "https") and u.hostname
    except ValueError:
        ok = False
    if not ok:
        raise CatalogError("请先填好接口地址。")
    host = u.hostname
    # 接口类型和地址对不上（比如 OpenAI 兼容接口配了套餐的 Claude 格式地址）：取到的东西读不懂，直接说清楚该怎么改
    if not _is_plan(ai):
        mismatch = presets.format_hint(ai.get("Protocol"), base_url)
        if mismatch:
            raise CatalogError(mismatch)
    key = key_of(ai)
    claude = ai.get("Protocol") == "anthropic" or _is_plan(ai)
    proxy = net.proxy_of(ai)            # 这个 AI 单独设了代理的话，查模型列表也从那里走
    import requests
    try:
        models = _list_claude(k, proxy, base_url, host, key, cancel) if claude else _list_openai(k, proxy, base_url, key, cancel)
    except _NoList as e:
        # 这家不提供列表：如果是认得的套餐，就拿它文档里列出的模型当候选
        known = presets.recognize(base_url, _is_plan(ai))
        if known and known.get("Models"):
            return {"models": [info(m) for m in known["Models"]],
                    "note": f"{host} 没有提供模型列表。下面是「{known['Family']}」官方文档里列出的模型（2026-11 核对），可能不全，以它的文档为准。",
                    "from_service": False}
        raise CatalogError(str(e) + "模型名称请照服务商的文档手动填写。")
    except net.NetError as e:
        raise CatalogError(str(e))
    except (requests.ConnectionError, requests.Timeout) as e:
        raise CatalogError(f"连不上 {host}：{net.explain_failure(proxy, e, k)}")

    seen, unique = set(), []
    for m in models:
        if m["Id"] and m["Id"] not in seen:
            seen.add(m["Id"])
            unique.append(m)
    if not unique:
        raise CatalogError("服务返回的模型列表是空的。模型名称请照服务商的文档手动填写。")
    # 服务给了发布时间就按从新到旧排；没给（或全都一样）就保持它返回的顺序
    dated = len({m["Created"] for m in unique if m["Created"] is not None}) >= 2
    if dated:
        unique.sort(key=lambda m: m["Created"] or datetime.datetime.min, reverse=True)
    return {"models": unique,
            "note": f"从 {host} 取到 {len(unique)} 个模型，" + ("已按发布时间从新到旧排列。" if dated else "按它返回的顺序排列（它没有给出发布时间）。"),
            "from_service": True}


def _list_openai(k, proxy, base_url, key, cancel):
    if base_url.endswith("/chat/completions"):
        base_url = base_url[:-len("/chat/completions")]
    headers = {"Authorization": "Bearer " + key} if key else {}
    doc = _send(k, proxy, base_url + "/models", headers, base_url, key, False, cancel)
    return _parse(doc)


def _list_claude(k, proxy, base_url, host, key, cancel):
    root = base_url if base_url.endswith("/v1") else base_url + "/v1"
    official = (host or "").lower() == "api.anthropic.com"
    found, after = [], None
    for _ in range(10):
        url = root + "/models?limit=1000" + ("&after_id=" + quote(after, safe="") if after else "")
        headers = {"anthropic-version": "2026-10-21"}
        if key:
            headers["x-api-key"] = key
            # 兼容 Claude 协议的第三方服务，有的认 x-api-key，有的认 Bearer，两样都带上
            if not official:
                headers["Authorization"] = "Bearer " + key
        doc = _send(k, proxy, url, headers, base_url, key, not official, cancel)
        found += _parse(doc)
        more = isinstance(doc, dict) and doc.get("has_more") is True
        after = doc.get("last_id") if more and isinstance(doc.get("last_id"), str) else None
        if not after:
            break
    return found


def _send(k, proxy, url, headers, base_url, key, plan, cancel):
    resp = net.send(k, proxy, "GET", url, cancel=cancel, headers=headers, timeout=(20, 60))
    text = resp.text
    status = resp.status_code
    if status in (404, 405, 501):
        raise _NoList(status)
    if status in (401, 403):
        from wp.connect import ai_client
        region = ai_client.region_hint(text)
        if region:
            raise CatalogError(f"服务拒绝了（HTTP {status}）{region}")
        said = _short(ai_client.extract_error(text)).rstrip("。. ")
        raise CatalogError("这个服务要先填上密钥，才能看它的模型列表。" if not key
                           else f"密钥被拒绝了（HTTP {status}）" + (f"：{said}" if said else "") + "。" +
                           presets.wrong_region_hint(base_url, plan).strip())
    if status >= 300:
        raise CatalogError(f"服务返回了错误（HTTP {status}）：{_short(text)}")
    try:
        doc = json.loads(text)
    except ValueError:
        raise CatalogError("服务返回的内容不是模型列表：" + _short(text))
    _check_error_body(doc, base_url, key, plan)
    return doc


def _check_error_body(doc, base_url, key, plan):
    """
    有的服务出错时也回 HTTP 200，错误写在内容里（智谱：{"code": 500, "msg": "404 NOT_FOUND", "success": false}、
    {"code": 1001, "msg": "Authentication parameter not received…"}）。不认出来的话，看着像“模型列表是空的”。
    """
    if not isinstance(doc, dict) or isinstance(doc.get("data"), list) or isinstance(doc.get("models"), list):
        return
    err = doc.get("error")
    msg = (err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else "") or doc.get("msg") or doc.get("message") or ""
    failed = doc.get("success") is False or err is not None or (doc.get("code") not in (None, 0, 200, "0", "200") and msg)
    if not failed:
        return
    msg = msg if isinstance(msg, str) else json.dumps(msg, ensure_ascii=False)
    low = msg.lower()
    if "404" in low or "not_found" in low or "not found" in low:
        raise _NoList(404)
    if "auth" in low or "api key" in low or "apikey" in low or str(doc.get("code")) in ("1000", "1001", "1002", "1003", "401", "403"):
        raise CatalogError("这个服务要先填上密钥，才能看它的模型列表。" if not key else
                           f"密钥被拒绝了：{_short(msg)}。" + presets.wrong_region_hint(base_url, plan).strip())
    raise CatalogError("服务返回了错误：" + _short(msg))


def _parse(root):
    """各家返回的样子略有不同：多数是 {"data":[{"id":…}]}，也有 {"models":[…]} 或者直接一个数组。"""
    items = root
    if isinstance(root, dict):
        if isinstance(root.get("data"), list):
            items = root["data"]
        elif isinstance(root.get("models"), list):
            items = root["models"]
    result = []
    if not isinstance(items, list):
        return result
    for item in items:
        if isinstance(item, str):
            result.append(info(item))
            continue
        if not isinstance(item, dict):
            continue
        mid = _text(item, "id") or _text(item, "name") or _text(item, "model")
        if mid.startswith("models/"):
            mid = mid[7:]
        label = _text(item, "display_name")
        result.append(info(mid.strip(), _when(item), label if label and label != mid else None))
    return result


def _text(o, name):
    v = o.get(name)
    return v if isinstance(v, str) else ""


def _when(o):
    for name in ("created", "created_at"):
        v = o.get(name)
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, (int, float)):
            n = int(v)
            if n >= 100_000_000_000:
                n //= 1000                      # 毫秒
            if n > 946_684_800:                 # 2000 年以后才算数
                return datetime.datetime.fromtimestamp(n, datetime.timezone.utc).replace(tzinfo=None)
        elif isinstance(v, str):
            try:
                t = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
                if t.tzinfo is not None:
                    t = t.astimezone(datetime.timezone.utc).replace(tzinfo=None)
                return t
            except ValueError:
                pass
    return None


def _short(s):
    s = (s or "").replace("\r", "").replace("\n", " ").strip()
    return s[:200] + "…" if len(s) > 200 else s
