"""
统一的 AI 调用入口（和 C# 版 AiClient.cs 一样）。用户可以绑定任意厂商，所以这里按“接口协议”适配，而不是绑死某一家的 SDK：
OpenAI 兼容协议（/chat/completions）与 Claude 原生协议（/v1/messages）。两种协议都用流式（SSE）返回，边生成边显示，
并且都支持工具调用和思考过程。

对话历史（messages）一律用 OpenAI 风格的 dict：
  {"role": "user"/"assistant"/"tool"/"system", "content": 文字}
  助手调用工具：{"role": "assistant", "content": 文字, "tool_calls": [{"id", "name", "arguments"(dict)} 或 OpenAI 原样的写法]}
  工具结果：    {"role": "tool", "tool_call_id": 编号, "content": 结果文字, "is_error": True/False}
发给 Claude 时在这里换成它自己的写法。Claude 的思考内容和它之前的对话绑定（带签名），改动历史会让后续请求被拒绝，
所以 chat() 返回的 "raw"（要原样放回历史的那条助手消息）里多一个 "blocks"：Claude 原样的内容块，下一次请求原样带回。

带工具的多轮循环里，调用方维护一个 messages 列表，只往后追加、不改前面的内容：
start_messages 建立开头，每轮之后用 append_assistant / append_tool_results / append_user_text 追加。
"""
import copy
import json
import re
import threading
import uuid
from urllib.parse import urlsplit

from wp.connect import effort, net, presets
from wp.core import model, secret

ANTHROPIC_VERSION = "2026-10-21"

# 支持“自适应思考”的 Claude 模型（取自官方文档列出的那几代）。要显示思考过程时，对这些模型请求“思考摘要”。
ADAPTIVE_THINKING = ("claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-opus-4-8",
                     "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-4-6")

# 直连官方接口时开启“服务端回退”的模型：被安全分类器拒绝时由服务端在同一次调用里换用备用模型重试。
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


class AiError(Exception):
    """给人看的出错原因（中文）。"""


Cancelled = net.Cancelled


# ───────────────────────── 这个 AI 能不能用 ─────────────────────────

def api_key(ai):
    return (secret.get(ai or {}, "ApiKey") or "").strip()


def is_claude(ai):
    return (ai or {}).get("Protocol") == "anthropic"


def is_local_service(ai):
    """跑在本机或局域网里的服务（比如 Ollama）通常不需要密钥。"""
    try:
        host = (urlsplit((ai.get("BaseUrl") or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if host in ("localhost", "::1", "[::1]") or host.endswith(".local"):
        return True
    parts = host.split(".")
    if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return False
    b = [int(p) for p in parts]
    return b[0] in (127, 10) or (b[0] == 192 and b[1] == 168) or (b[0] == 172 and 16 <= b[1] <= 31)


def problem(k, ai):
    """这个 AI 还缺什么才能用；空字符串表示已经填全（同 C# AiProfile.Problem）。"""
    if ai is None:
        return "还没有可用的 AI"
    if net.parse_proxy(net.proxy_of(ai))[0] == "invalid":
        return "代理地址填得不对"
    protocol = ai.get("Protocol")
    if protocol == "claude-code":
        try:
            from wp.connect import claude_code
        except ModuleNotFoundError as e:
            if e.name != "wp.connect.claude_code":
                raise
            return "Claude Code 接入还没有搬到新版里"
        if claude_code.locate(k, ai) is None:
            return "在这台电脑上没有找到 Claude Code 程序"
        if not ai.get("PlanMode"):
            return ""
        if not (ai.get("BaseUrl") or "").strip():
            return "还没填套餐的接口地址"
        has_key = getattr(claude_code, "has_plan_key", None)
        if has_key is not None and not has_key(ai):
            return "还没填套餐的密钥"
        return ""
    if protocol == "acp":
        return "" if (ai.get("Command") or "").strip() else "还没填启动命令"
    if protocol == "codex":
        from wp.connect import codex
        if codex.locate(k, ai) is None:
            return "在这台电脑上没有找到 Codex 程序" if not (ai.get("Command") or "").strip() else "填的 Codex 位置找不到程序"
        return ""
    if not (ai.get("BaseUrl") or "").strip():
        return "还没填接口地址"
    if not (ai.get("Model") or "").strip():
        return "还没填模型名称"
    if not api_key(ai) and not is_local_service(ai):
        return "还没填 API 密钥"
    return ""


# ───────────────────────── 对话历史 ─────────────────────────

def as_parts(content):
    """一条消息的内容 → 片段列表。文字是 {"type": "text"}；用户发的图片是“中性”的 {"type": "image", "media_type", "data"}
    （见 wp.agents.attachments），发请求时才换成 OpenAI / Claude 各自的写法。"""
    if isinstance(content, list):
        return [dict(x) for x in content if isinstance(x, dict)]
    return [{"type": "text", "text": content}] if content else []


def _merge(a, b):
    if isinstance(a, str) and isinstance(b, str):
        return a + "\n\n" + b
    return as_parts(a) + as_parts(b)


def _blank(content):
    if isinstance(content, list):
        return not any(x.get("type") != "text" or (x.get("text") or "").strip() for x in content if isinstance(x, dict))
    return not content or not str(content).strip()


def start_messages(turns):
    """
    把对话历史变成可以发送的 messages（相邻的同角色消息会合并，开头不是用户的去掉）。
    turns：[(role, content)] 或 [{"role", "content"}]；content 是文字，或者片段列表（带图片的用户消息）。
    """
    merged = []
    for t in turns:
        role, content = (t.get("role"), t.get("content")) if isinstance(t, dict) else t
        if _blank(content):
            continue
        if merged and merged[-1][0] == role:
            merged[-1] = (role, _merge(merged[-1][1], content))
        else:
            merged.append((role, content))
    while merged and merged[0][0] != "user":
        merged.pop(0)
    return [{"role": r, "content": c} for r, c in merged]


def append_assistant(messages, result):
    """把模型刚说的这一轮原样追加到历史里（包含它的工具调用和思考内容）。"""
    messages.append(copy.deepcopy(result["raw"]))


def append_user_text(messages, text):
    """在历史末尾加一段用户的话（插话、提醒）。末尾已经是用户的话就并进去，免得出现两条相邻的用户消息。"""
    if messages and messages[-1].get("role") == "user" and isinstance(messages[-1].get("content"), (str, list)):
        messages[-1]["content"] = _merge(messages[-1]["content"], text)
        return
    messages.append({"role": "user", "content": text})


PICTURES_NOTE = "【上面的工具结果里附的图片】"


def append_tool_results(ai, messages, results):
    """
    把工具的执行结果追加到历史里。一轮里的所有结果必须一起交回。results：[(call, 结果文字, 是否出错[, 图片片段])]。
    有的结果带图片（下级汇报里附的图、读到的图片文件）：图片片段是“中性”的 {"type": "image", ...}（见 as_parts），
    工具结果里放不了图片（OpenAI 的工具消息只收文字），所以紧跟在这些结果后面再加一条带图的用户消息；
    Claude 的写法里它会和工具结果并进同一条用户消息（工具结果在前、图片在后）。
    """
    pictures = []
    for r in results:
        call, text, is_error = r[0], r[1], r[2]
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": text or "（无输出）", "is_error": bool(is_error)})
        if len(r) > 3 and r[3]:
            pictures += list(r[3])
    if pictures:
        messages.append({"role": "user", "content": [{"type": "text", "text": PICTURES_NOTE}] + pictures})


def drop_tool_pictures(messages) -> int:
    """
    模型不收图片（发过去就报 HTTP 4xx）时用：把工具结果后面附的图片换成一句说明，图片本身不再发。返回去掉了几张。
    这样一个看不了图的模型读到图片文件、收到带图的汇报，也只是看不到图，不会整件事出错。
    """
    dropped = 0
    for m in messages:
        c = m.get("content")
        if m.get("role") == "user" and isinstance(c, list) and c and isinstance(c[0], dict) and c[0].get("text") == PICTURES_NOTE:
            n = sum(1 for p in c if isinstance(p, dict) and p.get("type") == "image")
            if n:
                dropped += n
                m["content"] = [{"type": "text", "text": f"【上面的工具结果里本来附了 {n} 张图片，但这个模型看不了图片，没有附上】"}]
    return dropped


def _call_parts(tc):
    """历史里的一个工具调用（两种写法都认）→ (id, 名字, 参数 dict)。"""
    if "function" in tc:
        fn = tc.get("function") or {}
        raw = fn.get("arguments")
        if isinstance(raw, dict):
            args = raw
        else:
            try:
                args = json.loads(raw or "{}")
            except ValueError:
                args = {}
        return tc.get("id"), fn.get("name"), args if isinstance(args, dict) else {}
    args = tc.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            args = {}
    return tc.get("id"), tc.get("name"), args if isinstance(args, dict) else {}


def _openai_part(x):
    if x.get("type") == "image" and "data" in x:
        return {"type": "image_url", "image_url": {"url": f"data:{x.get('media_type') or 'image/png'};base64,{x['data']}"}}
    return copy.deepcopy(x)


def _claude_part(x):
    if x.get("type") == "image" and "data" in x:
        return {"type": "image", "source": {"type": "base64", "media_type": x.get("media_type") or "image/png", "data": x["data"]}}
    return copy.deepcopy(x)


def _openai_messages(messages, replay=""):
    """replay：以前的回答要不要带上思考内容（reasoning_content），见 effort.replay。"""
    out = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id"), "content": m.get("content") or "（无输出）"})
        elif role == "assistant":
            item = {"role": "assistant", "content": m.get("content") or ""}
            calls = []
            for tc in m.get("tool_calls") or []:
                cid, name, args = _call_parts(tc)
                calls.append({"id": cid, "type": "function",
                              "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
            if calls:
                item["tool_calls"] = calls
            if replay == "all" or (replay and m.get("reasoning")):
                item["reasoning_content"] = m.get("reasoning") or ""
            out.append(item)
        else:
            content = m.get("content")
            out.append({"role": role, "content": [_openai_part(x) for x in content if isinstance(x, dict)]
                        if isinstance(content, list) else copy.deepcopy(content)})
    return out


def _claude_messages(messages):
    """OpenAI 风格的历史 → Claude 的写法。相邻的用户消息（工具结果 + 插话）并成一条。返回 (messages, 额外的系统提示)。"""
    out, extra_system = [], []

    def as_blocks(content):
        if isinstance(content, list):
            return copy.deepcopy(content)
        return [{"type": "text", "text": content}] if content else []

    def add_user(content):
        if out and out[-1]["role"] == "user":
            prev = out[-1]["content"]
            if isinstance(prev, str) and isinstance(content, str):
                out[-1]["content"] = prev + "\n\n" + content
            else:
                out[-1]["content"] = as_blocks(prev) + as_blocks(content)
        else:
            out.append({"role": "user", "content": copy.deepcopy(content)})

    for m in messages:
        role = m.get("role")
        if role == "system":
            if m.get("content"):
                extra_system.append(m["content"])
        elif role == "tool":
            block = {"type": "tool_result", "tool_use_id": m.get("tool_call_id"), "content": m.get("content") or "（无输出）"}
            if m.get("is_error"):
                block["is_error"] = True
            add_user([block])
        elif role == "assistant":
            if isinstance(m.get("blocks"), list):
                content = copy.deepcopy(m["blocks"])
            elif m.get("tool_calls"):
                content = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                for tc in m["tool_calls"]:
                    cid, name, args = _call_parts(tc)
                    content.append({"type": "tool_use", "id": cid, "name": name, "input": args})
            else:
                content = m.get("content") or ""
            out.append({"role": "assistant", "content": content})
        else:
            content = m.get("content") or ""
            add_user([_claude_part(x) for x in content if isinstance(x, dict)] if isinstance(content, list) else content)
    return out, extra_system


# ───────────────────────── 发请求、读流 ─────────────────────────

def chat(k, ai, messages, system="", tools=None, on_text=None, on_thinking=None, cancel=None):
    """
    向模型发一次请求并读完它的流式回复。messages 不会被修改。
    on_text / on_thinking：边生成边交出来的文字 / 思考过程（思考过程只给人看，不放回历史发给模型）。
    cancel：threading.Event，设上就马上断开、抛出 Cancelled。
    返回 {"text", "thinking", "tool_calls": [{"id", "name", "arguments"(dict，不合法时 None), "raw_arguments", "error"}],
          "stop_reason"（end_turn / tool_use / max_tokens / refusal / 其他）, "raw"（要原样放回历史的那条助手消息）,
          "usage"（这一次请求真实用了多少：{"Input", "Cached", "Output", "Reasoning"}，对方没报就是 None；Cached 不知道时是 None）}
    """
    if ai is None:
        raise AiError("还没有可用的 AI，请先到「设置」中绑定。")
    if model.is_external(ai) or model.is_codex(ai):
        raise AiError(f"「{ai.get('Name', '')}」是{'Codex' if model.is_codex(ai) else '外部智能体'}，只能通过「AI 聊天」里的 AI 主体来使用，这里请换一个普通的 AI。")
    # 缺地址、缺模型或缺密钥时不发请求，直接告诉用户去哪里补，比服务器返回的英文/代码报错好懂。
    p = problem(k, ai)
    if p:
        raise AiError(f"「{ai.get('Name', '')}」{p}。请点左下角「设置」，选中它补上，再点「测试连接」确认。")
    if not messages:
        raise AiError("没有要发送的内容。")
    if cancel is not None and cancel.is_set():
        raise Cancelled("已停止")

    system = "\n\n".join(s for s in ((ai.get("SystemPrompt") or ""), system or "") if s and s.strip())
    base_url = (ai.get("BaseUrl") or "").strip().rstrip("/")
    claude = is_claude(ai)
    proxy = net.proxy_of(ai)
    if claude:
        url, headers, body = _build_claude(ai, base_url, system, messages, tools, on_thinking is not None)
    else:
        url, headers, body = _build_openai(ai, base_url, system, messages, tools)

    import requests
    resp = None
    for _attempt in range(2):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        try:
            resp = net.send(k, proxy, "POST", url, cancel=cancel, data=data, headers=headers, stream=True, timeout=(30, None))
        except net.NetError as e:
            raise AiError(str(e))
        except (requests.ConnectionError, requests.Timeout) as e:
            raise AiError(net.explain_failure(proxy, e, k))
        # 有的兼容接口不认“顺便报一下用量”（stream_options）：去掉再发一次，记住这个地址以后不再带
        if resp.status_code in (400, 422) and "stream_options" in body:
            err = _read_error(resp)
            if re.search("stream_options|include_usage", err, re.I):
                _NO_STREAM_USAGE.add(url)
                body.pop("stream_options", None)
                resp.close()
                continue
            resp._wp_error = err            # 已经读过了，下面接着用
        break

    try:
        if resp.status_code >= 300:
            err = getattr(resp, "_wp_error", None)
            if err is None:
                err = _read_error(resp)
            status = resp.status_code
            # 分“国内版 / 国际版”的服务，密钥被拒绝最常见的原因是版本没对上
            region = (region_hint(err) or presets.wrong_region_hint(base_url)) if status in (401, 403) else ""
            said = extract_error(err)
            # 选了思考程度、对方又说不认：告诉用户改哪里（不悄悄去掉再试，免得以为选的那一档生效了）
            picky = ("（可能是「思考程度」引起的：到「设置 → AI 接入」把它改回「默认」再试）"
                     if status in (400, 422) and effort.value(ai) and "reasoning_content" not in (said or "")
                     and re.search("effort|reasoning|thinking", said or "", re.I) else "")
            raise AiError(f"HTTP {status} {describe_status(status)}：{shorten(said)}{region}{picky}")

        stream = _ClaudeStream() if claude else _OpenAiStream()
        done = threading.Event()
        if cancel is not None:
            def watch():
                while not done.wait(0.1):
                    if cancel.is_set():
                        net.abort(resp)
                        return
            threading.Thread(target=watch, name="wp-ai-cancel", daemon=True).start()
        seen = 0                # 认得出的流式数据有几段
        other = []              # 不是流式数据的那些行（服务器回的是别的东西时，拿它说明原因）
        try:
            for line in _lines(resp):
                if not line.startswith("data:"):
                    if line.strip() and not line.startswith(("event:", "id:", "retry:", ":")) and sum(map(len, other)) < 4000:
                        other.append(line)
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                if payload == "[DONE]":
                    break
                try:
                    root = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(root, dict):
                    _check_shape(root, claude, ai, base_url)
                    seen += 1
                    stream.feed(root, on_text, on_thinking)
        except _NETWORK_ERRORS() as e:
            if cancel is not None and cancel.is_set():
                raise Cancelled("已停止")
            raise AiError("回复读到一半连接断了：" + net.plain_error(e))
        finally:
            done.set()
        if cancel is not None and cancel.is_set():
            raise Cancelled("已停止")
        if not seen:
            # 有的服务不管要没要流式，都一次回一整段（OpenAI 的非流式格式）：照样读出来；别的读不懂的就说清楚
            whole = None if claude else _whole_openai("\n".join(other))
            if whole is None:
                raise AiError(_not_stream("\n".join(other), claude, ai, base_url))
            stream.feed(whole, on_text, on_thinking)
        return stream.finish(on_text, on_thinking)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def _type_name(claude):
    return "Claude 原生接口" if claude else "OpenAI 兼容接口"


def _check_shape(root, claude, ai, base_url):
    """流式数据是另一种接口的格式：说明接口类型选错了（不然读出来是空的，看着像“没回复”）。"""
    if claude and isinstance(root.get("choices"), list):
        raise AiError("这个地址回的是 OpenAI 兼容接口的格式，现在的接口类型是「Claude 原生接口」：请到「设置」把接口类型改成「OpenAI 兼容接口」。")
    if not claude and "choices" not in root and root.get("type") in ("message_start", "content_block_start", "content_block_delta", "message_delta", "ping"):
        hint = presets.format_hint(ai.get("Protocol"), base_url)
        raise AiError("这个地址回的是 Claude 接口的格式，现在的接口类型是「OpenAI 兼容接口」。" +
                      (hint or "请到「设置」把接口类型改成「Claude 原生接口」。"))


def _whole_openai(raw):
    """一整段的 OpenAI 回复（{"choices": [{"message": …}]}）换成一段流式数据的样子；不是这种格式返回 None。"""
    try:
        doc = json.loads(raw)
    except ValueError:
        return None
    choices = doc.get("choices") if isinstance(doc, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    msg = choices[0].get("message")
    if not isinstance(msg, dict):
        return None
    delta = {"content": msg.get("content") or ""}
    if msg.get("reasoning_content"):
        delta["reasoning_content"] = msg["reasoning_content"]
    calls = [dict(tc, index=i) for i, tc in enumerate(msg.get("tool_calls") or []) if isinstance(tc, dict)]
    if calls:
        delta["tool_calls"] = calls
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": choices[0].get("finish_reason")}]}


def _not_stream(raw, claude, ai, base_url):
    """服务器回了内容，但不是对话的流式回复（常见：接口类型和地址对不上，服务器回了一段 JSON 报错，状态却是 200）。"""
    said = ""
    try:
        doc = json.loads(raw)
        if isinstance(doc, dict):
            err = doc.get("error")
            said = (err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else "") or \
                doc.get("msg") or doc.get("message") or doc.get("detail") or ""
            said = said if isinstance(said, str) else json.dumps(said, ensure_ascii=False)
    except ValueError:
        pass
    said = shorten(said or raw or "（什么都没有）")
    hint = presets.format_hint(ai.get("Protocol"), base_url) or \
        f"多半是「接口类型」（现在是「{_type_name(claude)}」）和「接口地址」没对上，或者模型名称不对。请照服务商的文档核对。"
    return f"服务器没有按「{_type_name(claude)}」的格式回复，它回的是：{said}。{hint}"


def region_hint(raw):
    """服务器说不对你所在的地区提供服务（OpenAI 对一些国家和地区是这样）：告诉用户设代理。"""
    text = (raw or "").lower()
    if "unsupported_country" in text or "country, region, or territory not supported" in text:
        return "（它不对你现在所在的地区提供服务——看的是你这台电脑连出去的 IP。请在这个 AI 的「代理」一栏填一个它支持的地区的代理，再试。）"
    return ""


def _NETWORK_ERRORS():
    """读流时可能遇到的连接层异常（requests、urllib3、系统的）。"""
    import requests
    import urllib3
    return requests.RequestException, urllib3.exceptions.HTTPError, OSError


def _read_error(resp):
    try:
        return resp.content.decode("utf-8", "replace")
    except Exception:
        return ""


def _lines(resp):
    """一行一行读流式回复：来一点交一点（不等凑满一大块）。"""
    raw = resp.raw
    read1 = getattr(raw, "read1", None)
    buf = b""
    while True:
        if read1 is not None:
            chunk = read1(65536, decode_content=True)
        else:
            chunk = raw.read(1)
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.rstrip(b"\r").decode("utf-8", "replace")
    if buf:
        yield buf.rstrip(b"\r").decode("utf-8", "replace")


# ───────────────────────── OpenAI 兼容协议 ─────────────────────────

def _tool_defs(tools):
    return [t for t in (tools or []) if t and t.get("name")]


_NO_STREAM_USAGE = set()        # 说过不认 stream_options 的地址（这次运行内记着）


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def openai_usage(u):
    """OpenAI 兼容接口报的用量 → {"Input", "Cached", "Output", "Reasoning"}。各家写法：OpenAI prompt_tokens_details.cached_tokens，
    DeepSeek prompt_cache_hit_tokens，Kimi 等 cached_tokens。没有 prompt_tokens 就当没报。"""
    if not isinstance(u, dict) or _int(u.get("prompt_tokens")) is None:
        return None
    details = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    cached = next((x for x in (_int(details.get("cached_tokens")), _int(u.get("prompt_cache_hit_tokens")), _int(u.get("cached_tokens")))
                   if x is not None), None)
    out = u.get("completion_tokens_details") if isinstance(u.get("completion_tokens_details"), dict) else {}
    return {"Input": u["prompt_tokens"], "Cached": cached, "Output": _int(u.get("completion_tokens")) or 0,
            "Reasoning": _int(out.get("reasoning_tokens")) or 0}


def claude_usage(u):
    """Claude 格式报的用量 → 同上。input_tokens 不含命中缓存的和新写进缓存的，三样加起来才是这次的全部输入。"""
    if not isinstance(u, dict) or _int(u.get("input_tokens")) is None:
        return None
    read = _int(u.get("cache_read_input_tokens")) or 0
    made = _int(u.get("cache_creation_input_tokens")) or 0
    return {"Input": u["input_tokens"] + read + made, "Cached": read, "Output": _int(u.get("output_tokens")) or 0, "Reasoning": 0}


# 这几家的文档说 max_tokens 已经作废、改用 max_completion_tokens（Grok：docs.grok.com 的 chat completions 页，2026-12-29）
_MAX_COMPLETION_HOSTS = ("grok.com", "x.ai")


def _max_tokens_name(url):
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    new = any(host == d or host.endswith("." + d) for d in _MAX_COMPLETION_HOSTS)
    return "max_completion_tokens" if new else "max_tokens"


def _build_openai(ai, base_url, system, messages, tools):
    url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
    lst = ([{"role": "system", "content": system}] if system else []) + _openai_messages(messages, effort.replay(ai, _tool_defs(tools)))
    body = {"model": (ai.get("Model") or "").strip(), "stream": True, "messages": lst}
    if url not in _NO_STREAM_USAGE:
        body["stream_options"] = {"include_usage": True}        # 流的最后报一下这次用了多少（含命中缓存的部分）
    effort.apply(ai, body, claude=False)
    if ai.get("Temperature") is not None:
        body["temperature"] = ai["Temperature"]
    if (ai.get("MaxTokens") or 0) > 0:
        body[_max_tokens_name(url)] = ai["MaxTokens"]
    defs = _tool_defs(tools)
    if defs:
        body["tools"] = [{"type": "function", "function": {
            "name": t["name"], "description": t.get("description") or "",
            "parameters": copy.deepcopy(t.get("parameters") or {"type": "object", "properties": {}})}} for t in defs]
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "Accept-Encoding": "identity"}
    key = api_key(ai)
    if key:
        headers["Authorization"] = "Bearer " + key
    return url, headers, body


def _parse_args(raw):
    """严格解析模型给的工具参数。必须是一个完整的 JSON 对象，否则记下原因、不执行。返回 (参数, 出错原因)。"""
    text = raw if raw and raw.strip() else "{}"
    try:
        value = json.loads(text)
    except ValueError as e:
        return None, "参数不是合法的 JSON：" + str(e)
    if not isinstance(value, dict):
        return None, "参数不是一个 JSON 对象"
    return value, None


class _OpenAiStream:
    # 有些模型不用单独的字段，而是把思考过程写在回答开头的 <think>…</think> 里。这里把它从正文里分出来：
    # thinking = None 还没看出开头是不是 <think>；True 正在思考那一段里；False 正文。
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.text = []
        self.thought = []
        self.calls = {}             # 序号 → [id, name, [参数片段]]
        self.finish_reason = ""
        self.thinking = None
        self.pending = ""
        self.usage = None

    def _text(self, piece, emit):
        if not piece:
            return
        self.text.append(piece)
        if emit:
            emit(piece)

    def _think(self, piece, think):
        if not piece:
            return
        self.thought.append(piece)
        if think:
            think(piece)

    def _content(self, piece, emit, think):
        """把一段正文按“思考 / 回答”分流。标签可能被切在两段之间，所以拿不准的尾巴先留着。"""
        if self.thinking is False:
            self._text(piece, emit)
            return
        self.pending += piece
        if self.thinking is None:
            head = self.pending.lstrip()
            if len(head) < len(self.OPEN) and self.OPEN.startswith(head):
                return              # 还可能是 <think> 的前半截，再等等
            if not head.startswith(self.OPEN):
                self.thinking = False
                everything, self.pending = self.pending, ""
                self._text(everything, emit)
                return
            self.thinking = True
            self.pending = head[len(self.OPEN):]
        end = self.pending.find(self.CLOSE)
        if end >= 0:
            self._think(self.pending[:end], think)
            rest = self.pending[end + len(self.CLOSE):].lstrip("\r\n")
            self.thinking = False
            self.pending = ""
            self._text(rest, emit)
            return
        # 末尾可能是 </think> 的前半截：留着，其余的先交出去
        keep = 0
        for n in range(min(len(self.CLOSE) - 1, len(self.pending)), 0, -1):
            if self.pending.endswith(self.CLOSE[:n]):
                keep = n
                break
        self._think(self.pending[:len(self.pending) - keep], think)
        self.pending = self.pending[len(self.pending) - keep:]

    def feed(self, root, emit, think):
        error = root.get("error")
        if isinstance(error, dict):
            raise AiError(str(error.get("message") or error))
        if isinstance(root.get("usage"), dict):
            self.usage = openai_usage(root["usage"]) or self.usage       # 一般在最后一段（choices 是空的）
        choices = root.get("choices")
        if not isinstance(choices, list):
            return
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            if isinstance(choice.get("finish_reason"), str):
                self.finish_reason = choice["finish_reason"]
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                continue
            # 思考过程：多数服务放在 reasoning_content 里，也有叫 reasoning 的
            for name in ("reasoning_content", "reasoning"):
                thought = delta.get(name)
                if isinstance(thought, str) and thought:
                    self._think(thought, think)
                    break
            content = delta.get("content")
            if isinstance(content, str) and content:
                self._content(content, emit, think)
            tcs = delta.get("tool_calls")
            if not isinstance(tcs, list):
                continue
            for position, tc in enumerate(tcs):
                # 工具调用是一小段一小段到的：先到 id 和名字，参数分多次拼起来。
                if not isinstance(tc, dict):
                    continue
                index = tc.get("index") if isinstance(tc.get("index"), int) else position
                entry = self.calls.setdefault(index, [None, None, []])
                if isinstance(tc.get("id"), str) and tc["id"]:
                    entry[0] = tc["id"]
                fn = tc.get("function")
                if isinstance(fn, dict):
                    if isinstance(fn.get("name"), str) and fn["name"]:
                        entry[1] = fn["name"]
                    if isinstance(fn.get("arguments"), str):
                        entry[2].append(fn["arguments"])

    def finish(self, emit, think):
        # 流结束时还留着没分流的尾巴：没等到 <think> 的算正文，思考段没闭合的算思考
        if self.pending:
            rest, self.pending = self.pending, ""
            if self.thinking is True:
                self._think(rest, think)
            else:
                self._text(rest, emit)
        text = "".join(self.text)
        stop = {"tool_calls": "tool_use", "function_call": "tool_use", "length": "max_tokens",
                "content_filter": "refusal", "stop": "end_turn"}.get(self.finish_reason, self.finish_reason)
        calls, raw_calls = [], []
        for index in sorted(self.calls):
            cid, name, parts = self.calls[index]
            if not name:
                continue
            raw_args = "".join(parts)
            args, error = _parse_args(raw_args)
            call = {"id": cid or "call_" + uuid.uuid4().hex, "name": name, "arguments": args,
                    "raw_arguments": raw_args, "error": error}
            calls.append(call)
            # 参数不合法时放回一个空对象，否则下一次请求会因为历史里有坏 JSON 而失败。
            raw_calls.append({"id": call["id"], "type": "function",
                              "function": {"name": name, "arguments": raw_args if args is not None else "{}"}})
        raw = {"role": "assistant", "content": text}
        if self.thought:
            raw["reasoning"] = "".join(self.thought)        # 有的服务要求带回去（见 effort.replay）；不要求的不发
        if raw_calls:
            raw["tool_calls"] = raw_calls
            if stop in ("", "end_turn"):
                stop = "tool_use"
        return {"text": text, "thinking": "".join(self.thought), "tool_calls": calls, "stop_reason": stop or "", "raw": raw,
                "usage": self.usage}


# ───────────────────────── Claude 原生协议 ─────────────────────────

def supports_adaptive_thinking(name):
    return any((name or "").lower().startswith(p) for p in ADAPTIVE_THINKING)


def _build_claude(ai, base_url, system, messages, tools, want_thinking=False):
    url = base_url if base_url.endswith("/messages") else base_url + "/messages" if base_url.endswith("/v1") else base_url + "/v1/messages"
    # 第三方中转地址不一定认识较新的参数，所以这些只对官方地址开启。
    try:
        official = (urlsplit(url).hostname or "").lower() == "api.anthropic.com"
    except ValueError:
        official = False
    converted, extra_system = _claude_messages(messages)
    system = "\n\n".join([s for s in [system] + extra_system if s])
    # 当前版本的 Claude 接口不接受 temperature 等采样参数，所以这里不发送；
    # max_tokens 是必填项（且包含模型思考用掉的部分），未设置时给足余量，避免回答被截断。
    name = (ai.get("Model") or "").strip()
    body = {"model": name, "max_tokens": ai.get("MaxTokens") if (ai.get("MaxTokens") or 0) > 0 else 64000,
            "stream": True, "messages": converted}
    if system:
        body["system"] = system
    # 用户想看思考过程：请模型把思考的摘要也发回来（只对官方地址和支持的模型这样做）
    if want_thinking and official and supports_adaptive_thinking(name):
        body["thinking"] = {"type": "adaptive", "display": "summarized"}
    if effort.apply(ai, body, claude=True) and official and supports_adaptive_thinking(name):
        body.setdefault("thinking", {"type": "adaptive"})       # 4.6～4.8 不写这一项就不思考，光选档位没用
    defs = _tool_defs(tools)
    if defs:
        array = []
        for t in defs:
            tool = {"name": t["name"], "description": t.get("description") or "",
                    "input_schema": copy.deepcopy(t.get("parameters") or {"type": "object", "properties": {}})}
            # 让大段的工具参数（比如整份文件内容）边生成边传回来。代价是服务端不再替我们校验参数，
            # 所以执行前会自己严格解析并检查（见 _parse_args 和 tools）。
            if official:
                tool["eager_input_streaming"] = True
            array.append(tool)
        body["tools"] = array
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "Accept-Encoding": "identity",
               "x-api-key": api_key(ai), "anthropic-version": ANTHROPIC_VERSION}
    # 这些模型的安全分类器偶尔会拒绝一次请求。直连官方接口时开启“服务端回退”。
    if official and name.lower() in FALLBACK_MODELS:
        body["fallbacks"] = "default"
        headers["anthropic-beta"] = "server-side-fallback-2026-07-01"
    return url, headers, body


class _ClaudeStream:
    # 模型的回复由若干“内容块”组成（思考、文字、工具调用……）。这里把每一块按原样拼回去，
    # 因为下一次请求必须把它们原封不动地放回历史里。
    def __init__(self):
        self.blocks = {}
        self.partial = {}
        self.stop = ""
        self.thought = []
        self.raw_usage = {}

    def feed(self, root, emit, think):
        kind = root.get("type")
        if kind == "message_start":
            msg = root.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("usage"), dict):
                self.raw_usage.update(msg["usage"])
        if kind in ("message_delta",) and isinstance(root.get("usage"), dict):
            self.raw_usage.update({key: v for key, v in root["usage"].items() if v is not None})     # 输出的数是累计的
        if kind == "content_block_start":
            index, block = root.get("index"), root.get("content_block")
            if not isinstance(index, int) or not isinstance(block, dict):
                return
            self.blocks[index] = copy.deepcopy(block)
            if block.get("type") == "tool_use":
                self.partial[index] = []
        elif kind == "content_block_delta":
            index, delta = root.get("index"), root.get("delta")
            if not isinstance(index, int) or not isinstance(delta, dict) or index not in self.blocks:
                return
            block = self.blocks[index]
            dk = delta.get("type")
            if dk == "text_delta" and "text" in delta:
                piece = delta.get("text") or ""
                block["text"] = (block.get("text") or "") + piece
                if piece and emit:
                    emit(piece)
            elif dk == "thinking_delta" and "thinking" in delta:
                piece = delta.get("thinking") or ""
                block["thinking"] = (block.get("thinking") or "") + piece
                if piece:
                    self.thought.append(piece)
                    if think:
                        think(piece)
            elif dk == "signature_delta" and "signature" in delta:
                block["signature"] = delta["signature"]
            elif dk == "input_json_delta" and "partial_json" in delta and index in self.partial:
                self.partial[index].append(delta.get("partial_json") or "")
        elif kind == "message_delta":
            d = root.get("delta")
            if isinstance(d, dict) and isinstance(d.get("stop_reason"), str):
                self.stop = d["stop_reason"]
        elif kind == "error":
            e = root.get("error")
            raise AiError(str(e.get("message")) if isinstance(e, dict) and e.get("message") else json.dumps(root, ensure_ascii=False))

    def finish(self, emit=None, think=None):
        text, calls, content, raw_calls = [], [], [], []
        for index in sorted(self.blocks):
            block = self.blocks[index]
            kind = block.get("type")
            if kind == "text":
                t = block.get("text") or ""
                if not t:
                    continue            # 空的文字块放回历史会被接口拒绝
                text.append(t)
            elif kind == "tool_use":
                raw_args = "".join(self.partial.get(index, []))
                if not raw_args and isinstance(block.get("input"), dict) and block["input"]:
                    raw_args = json.dumps(block["input"], ensure_ascii=False)
                args, error = _parse_args(raw_args)
                call = {"id": block.get("id"), "name": block.get("name"), "arguments": args,
                        "raw_arguments": raw_args, "error": error}
                block["input"] = copy.deepcopy(args) if args is not None else {}
                calls.append(call)
                raw_calls.append({"id": call["id"], "name": call["name"], "arguments": block["input"]})
            content.append(block)
        joined = "".join(text)
        raw = {"role": "assistant", "content": joined, "blocks": content}
        if raw_calls:
            raw["tool_calls"] = raw_calls
        return {"text": joined, "thinking": "".join(self.thought), "tool_calls": calls, "stop_reason": self.stop, "raw": raw,
                "usage": claude_usage(self.raw_usage)}


# ───────────────────────── 简单的用法 ─────────────────────────

def simple(k, ai, prompt, system="", cancel=None, on_text=None):
    """最简单的用法：发一段话，拿回一段文字（待办拆任务、工作流的一步用）。出错抛 AiError，停下抛 Cancelled。"""
    result = chat(k, ai, start_messages([("user", prompt)]), system, None, on_text, None, cancel)
    note = {"refusal": "\n\n（模型拒绝了这次请求）",
            "max_tokens": "\n\n（已达到最大输出长度，回答被截断。可在设置里调大“最大输出长度”）"}.get(result["stop_reason"])
    text = result["text"]
    if note:
        if on_text:
            on_text(note)
        text += note
    return text


def test(k, ai, timeout=45):
    """设置页「测试连接」：返回 (成功没有, 给人看的一段话)。"""
    protocol = (ai or {}).get("Protocol")
    if protocol in ("claude-code", "acp", "codex"):
        name = {"claude-code": "wp.connect.claude_code", "codex": "wp.connect.codex"}.get(protocol, "wp.connect.acp")
        try:
            import importlib
            module = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
            return False, "这种接入还没有搬到新版里，暂时测试不了。"
        fn = getattr(module, "test", None)
        if fn is None:
            return False, "这种接入还没有搬到新版里，暂时测试不了。"
        try:
            result = fn(k, ai)
        except Exception as e:
            return False, "连接失败：" + str(e)
        if isinstance(result, tuple):
            return result
        if protocol == "acp":
            return True, "连接成功。" + str(result or "") + "\n接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。"
        return True, str(result or "")
    cancel = threading.Event()
    timer = threading.Timer(timeout, cancel.set)
    timer.daemon = True
    timer.start()
    try:
        reply = simple(k, ai, "你好，请用一句话介绍你自己。", cancel=cancel)
        via = net.describe(net.proxy_of(ai), k)
        if not (reply or "").strip():
            # 连上了、也没报错，可是一个字都没回：多半是接口类型和地址没对上，不能算成功
            hint = presets.format_hint(ai.get("Protocol"), (ai.get("BaseUrl") or "").strip()) or \
                "请检查「接口类型」和「接口地址」是不是对得上（照服务商的文档），模型名称有没有填对。"
            return False, "连上了，但 AI 一个字都没有回。" + hint
        return True, "连接成功" + (f"（{via}）" if via else "") + "。AI 的回复：\n" + reply.strip()
    except Exception as e:
        if cancel.is_set():
            return False, f"连接超时（{timeout} 秒内没有收到回复）。请检查接口地址和网络。"
        return False, "连接失败：" + str(e)
    finally:
        timer.cancel()


# ───────────────────────── 出错时说人话 ─────────────────────────

def extract_error(raw):
    try:
        doc = json.loads(raw)
        if isinstance(doc, dict) and "error" in doc:
            e = doc["error"]
            if isinstance(e, dict) and "message" in e:
                return str(e["message"])
            return e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)
    except ValueError:
        pass
    return raw


def describe_status(status):
    if status == 400:
        return "请求参数有误"
    if status == 401:
        return "密钥不对或已失效（请到「设置」里检查这个 AI 的 API 密钥）"
    if status == 403:
        return "没有权限"
    if status == 404:
        return "地址或模型不存在"
    if status == 407:
        return "代理不接受这个用户名或密码（请检查“代理”一栏里的账号）"
    if status == 429:
        return "请求过于频繁或额度不足"
    if status >= 500:
        return "服务端出错"
    return ""


def shorten(s):
    s = (s or "").strip()
    return s[:400] + "…" if len(s) > 400 else s
