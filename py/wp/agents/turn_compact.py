"""
一轮之内的压缩（2026-12-19）：直接接入的模型（DeepSeek、OpenAI 兼容接口、Claude API 等，走 runner._loop 的）。

一轮里它每用一次工具，工作台都要把这一轮到现在的整段往来（它说的话、工具调用、工具结果）再发一遍，越做越长，每一步越贵。
Claude Code、Codex 自己会压缩；直接接入的由工作台来压：
  · 每次发送前估一下这次要带多少 tokens：上一次请求对方报的用量（输入 + 输出）加上之后新加的工具结果（按字数估）；
    对方没报用量就整段按字数估（中日韩字一个算一个，别的约 3.5 个字符一个，宁可估多一点）。
  · 超过定的大小（context.compact_window：AI 接入里的 < 主体自己的 < 上级给这件事定的，和 Claude Code、Codex 同一套）
    就把这一轮前面的往来交给同一个模型（最低档思考）写成“工作摘要”，接在这一轮那句话后面，原文不再发；
    最近一步（它最后一次说的话、那一步的工具结果和之后的插话）原样留着，它接着往下做。再压时旧摘要和之后的往来合成一份新的。
  · 用户中途插的话、工作台的提醒原样留在摘要后面，不交给模型改写。
  · 模型直接说太长了（HTTP 413，或者 400/422 里说 context length、too long 之类）：不看估算，马上压一次再发；
    没有可压的了（只剩最近一步）就照常报错。
  · 压完还是很大（以前的轮次带得多、最近一步的结果本身就大）：要再长出定的大小的四分之一才再压，不会每一步都压。
  · 整理失败不耽误干活：照原样发出去，会话里记一行；同样要再长出四分之一才再试。
以前的轮次（省 token 时是最近几轮 + 进展摘要）和这一轮的那句话本身不动。整理请求的用量算进这一轮的用量。
"""
import json
import re

from wp.agents import context, usage
from wp.connect import ai_client

STEP_CHARS = 60000          # 一次交给它整理的往来最多多少字（更长的分几次，后一次带上前一次写好的摘要）
RESULT_CHARS = 2400         # 整理时一个工具结果最多带多少字（前面四分之三 + 后面四分之一）
ARGS_CHARS = 1200           # 整理时一次工具调用的参数最多带多少字（写文件的内容很长）
TEXT_CHARS = 4000           # 整理时它说的一段话、一句插话最多带多少字
TASK_CHARS = 4000           # 这一轮的那句话最多给整理的人看多少字
SUMMARY_CHARS = 5000        # 工作摘要最多留多少字
VOICE_KEEP = 20             # 原样留着的插话最多几句（更早的已经写进摘要）
PICTURE_TOKENS = 1500       # 估算时一张图片算多少 tokens

HEADER = "【这一轮前面的工作摘要（上下文太长了，工作台把前面的工具往来整理成了这份摘要，原文不再发送。接着往下做，不要从头再来）】"
VOICES = "【这一轮中途用户插的话、工作台的提醒（原话）】"
ASK = ("AI 主体「{name}」正在做一件事，这一轮已经连续用了很多次工具，上下文太长了。下面是这件事本身、之前写好的工作摘要（第一次压缩时没有）"
       "和这之后的工作过程（它说的话、调用的工具和结果；很长的结果只截了一部分）。请写一份新的工作摘要，代替这些原文交给它，让它能接着做下去：\n"
       "· 要做的事和要求（用户、上级的原话要点）；\n"
       "· 已经做完的：改过、建过哪些文件，跑过哪些命令，结果怎样（关键数字、报错原文要留着）；\n"
       "· 查到的、接着做要用的细节：文件路径、函数名、行号、配置值、版本号等；\n"
       "· 试过不行的办法和原因（免得再走一遍）；\n"
       "· 还没做完的、下一步打算怎么做。\n"
       "按先后写，只写接着干活要用的；不要寒暄，不要评价。不超过 3000 字，用中文，直接写摘要正文。")

_WIDE = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")
_TOO_LONG = re.compile(r"context[_ ]?length|context[_ ]?window|maximum context|too long|too many tokens|token limit|"
                       r"reduce the length|input is too large|prompt is too large|上下文.{0,8}(过长|太长|超)|超出.{0,10}(长度|上下文|限制)|"
                       r"(输入|请求|内容).{0,4}(过长|太长)", re.I)


# ───────────────────────── 估算 ─────────────────────────

def tokens(value) -> int:
    """按字数估 tokens：中日韩字一个算一个，别的约 3.5 个字符一个（偏多估，宁可早一点压）。"""
    if not value:
        return 0
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    wide = len(_WIDE.findall(s))
    return wide + (len(s) - wide) * 2 // 7 + 1


def _content_tokens(content) -> int:
    if isinstance(content, list):
        n = 0
        for p in content:
            if not isinstance(p, dict):
                continue
            if p.get("type") in ("image", "image_url"):
                n += PICTURE_TOKENS
            else:
                n += tokens(p.get("text") or "")
        return n
    return tokens(content or "")


def message_tokens(m) -> int:
    """一条消息大约多少 tokens（文字、工具调用、要带回去的思考；图片按固定的算）。"""
    n = 4 + _content_tokens(m.get("content"))
    if m.get("reasoning"):
        n += tokens(m["reasoning"])
    for tc in m.get("tool_calls") or []:
        n += tokens(tc)
    for b in m.get("blocks") or []:       # Claude 原样的内容块：文字和工具调用上面算过了，这里只算思考
        if isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"):
            n += tokens(b.get("thinking") or b.get("data") or "")
    return n


def wan(n) -> str:
    """12.3 万 / 8,000（给人看的 tokens 数）。"""
    if n >= 10000:
        return f"{n / 10000:.1f}".rstrip("0").rstrip(".") + " 万"
    return f"{int(n):,}"


def too_long(error) -> bool:
    """模型说这次请求太长了（超过它的上下文）。"""
    if not isinstance(error, ai_client.AiError):
        return False
    s = str(error)
    m = re.match(r"HTTP (\d{3})", s)
    if not m:
        return False
    status = int(m.group(1))
    return status == 413 or (status in (400, 422) and bool(_TOO_LONG.search(s)))


# ───────────────────────── 整理 ─────────────────────────

def _text_of(content) -> str:
    if isinstance(content, list):
        parts = []
        for p in content:
            if not isinstance(p, dict):
                continue
            if p.get("type") in ("image", "image_url"):
                parts.append("[图片]")
            elif p.get("text"):
                parts.append(p["text"])
        return "\n".join(parts)
    return content or ""


def _clip(text, n) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + f"……（后面还有 {len(text) - n:,} 字，略）"


def _middle(text, n) -> str:
    """留头留尾（命令输出的结论常在最后）。"""
    text = text or ""
    if len(text) <= n:
        return text
    head, tail = n * 3 // 4, n // 4
    return text[:head] + f"\n……（中间略 {len(text) - head - tail:,} 字）……\n" + text[-tail:]


def _voice(m) -> str:
    """一条用户角色的消息里的话（插话、提醒）；只是附图片的那种不算。"""
    if m.get("role") != "user":
        return ""
    text = _text_of(m.get("content")).replace(ai_client.PICTURES_NOTE, "").replace("[图片]", "").strip()
    return _clip(text, TEXT_CHARS) if text else ""


def render(steps) -> list:
    """这一轮的往来 → 一段段给整理的人看的文字。"""
    out = []
    for m in steps:
        role = m.get("role")
        if role == "assistant":
            said = _text_of(m.get("content")).strip()
            if said:
                out.append("它说：" + _clip(said, TEXT_CHARS))
            for tc in m.get("tool_calls") or []:
                _, name, args = ai_client._call_parts(tc)
                out.append(f"它调用 {name}：" + _clip(json.dumps(args, ensure_ascii=False), ARGS_CHARS))
        elif role == "tool":
            out.append(("结果（出错）：" if m.get("is_error") else "结果：") + _middle(_text_of(m.get("content")), RESULT_CHARS))
        else:
            v = _voice(m)
            if v:
                out.append("中途插话：" + v)
    return out


def _parts(pieces) -> list:
    out, cur, size = [], [], 0
    for p in pieces:
        if cur and size + len(p) > STEP_CHARS:
            out.append("\n\n".join(cur))
            cur, size = [], 0
        cur.append(p)
        size += len(p) + 2
    if cur:
        out.append("\n\n".join(cur))
    return out


def _cheap(ai):
    """整理用最低档思考（和进展摘要一样，见 context.ask）。"""
    from wp.connect import effort
    levels = effort.rule(ai).levels
    return dict(ai, Effort=levels[0]) if levels else ai


# ───────────────────────── 一轮里的压缩 ─────────────────────────

class Squeeze:
    """一轮一个：runner._loop 开始时用刚拼好的 messages 建，之后每步发送前问 due、要压就 compact。"""

    def __init__(self, messages, system="", tools=None):
        self.base = len(messages)       # messages[:base]：以前的轮次和这一轮的那句话（最后一条），不压
        self.task = None                # 那句话原来的内容（第一次压缩时记下；之后摘要接在它后面，再压就换成新的摘要）
        self.voices = []                # 原样留着的插话
        self.summary = ""
        self.fixed = tokens(system) + tokens(tools or [])     # 系统提示、工具清单（一轮之内不变）
        self.seen = None                # 上一次请求对方报的 输入 + 输出 tokens；None = 没报，按字数估
        self.seen_len = 0               # 那次请求发出去时 messages 有多长
        self.floor = 0                  # 要长到这么大才再压（压完还是大、或者整理失败以后）
        self.count = 0                  # 这一轮压了几次

    def note_usage(self, u, messages):
        """刚发出去的那次请求，对方报的用量（chat 之后、把回答放进历史之前调用）。"""
        u = u or {}
        try:
            inp, out = int(u.get("Input") or 0), int(u.get("Output") or 0)
        except (TypeError, ValueError):
            inp, out = 0, 0
        self.seen = inp + out if inp > 0 else None
        self.seen_len = len(messages)

    def size(self, messages) -> int:
        """下一次发送大约要带多少 tokens。"""
        if self.seen is not None and self.seen_len <= len(messages):
            # 那次的回答（messages[seen_len]）已经算在输出里了
            return self.seen + sum(message_tokens(m) for m in messages[self.seen_len + 1:])
        return self.fixed + sum(message_tokens(m) for m in messages)

    def _tail(self, messages) -> int:
        """最近一步从哪条开始：最后一条它说的话（后面跟着那一步的工具结果和插话）。没有就是 base（没有可压的）。"""
        for i in range(len(messages) - 1, self.base - 1, -1):
            if messages[i].get("role") == "assistant":
                return i
        return self.base

    def due(self, window, messages) -> bool:
        if not window or self.base < 1 or self._tail(messages) <= self.base:
            return False
        n = self.size(messages)
        return n > window and n > self.floor

    def compact(self, k, agent, ai, messages, window, cancel=None, live=None, say=None, forced=False) -> bool:
        """压一次：成功返回 True（messages 已经换好）；没有可压的、整理失败返回 False。被停下照常抛出。"""
        cut = self._tail(messages)
        if self.base < 1 or cut <= self.base:
            return False
        before = self.size(messages)
        steps = messages[self.base:cut]
        task = self.task if self.task is not None else messages[self.base - 1].get("content")
        try:
            summary = self._summarize(k, agent, ai, task, steps, cancel, live)
        except Exception as e:
            if getattr(e, "stopped", False) or (cancel is not None and cancel.is_set()):
                raise
            self.floor = before + (window or before) // 4
            if say:
                say(f"（这一轮的上下文到了约 {wan(before)} tokens，想把前面的工具往来整理成摘要，但没有成功（{_clip(str(e), 120)}），"
                    "先照原样发送；再长一些会再试。）")
            return False
        if self.task is None:
            self.task = task
        self.voices = (self.voices + [v for v in (_voice(m) for m in steps) if v])[-VOICE_KEEP:]
        block = HEADER + "\n" + summary
        if self.voices:
            block += "\n\n" + VOICES + "\n" + "\n".join("· " + v for v in self.voices)
        messages[self.base - 1] = dict(messages[self.base - 1], content=ai_client._merge(self.task, block))
        del messages[self.base:cut]
        self.summary = summary
        self.seen = None
        self.count += 1
        after = self.size(messages)
        self.floor = after + (window or after) // 4
        if say:
            head = (f"模型说这一轮的上下文太长了（约 {wan(before)} tokens）" if forced
                    else f"这一轮的上下文到了约 {wan(before)} tokens，超过了定的 {wan(window)}")
            say(f"（{head}：工作台让它把前面的工具往来整理成了工作摘要，原文不再发送，接着往下做（压缩后约 {wan(after)} tokens）。"
                "很早的细节它可能只记得个大概。）")
        return True

    def _summarize(self, k, agent, ai, task, steps, cancel, live):
        cheap = _cheap(ai)
        text = self.summary
        for part in _parts(render(steps)) or ["（没有新的往来）"]:
            prompt = (ASK.format(name=(agent or {}).get("Name") or "")
                      + "\n\n【这件事】\n" + _clip(_text_of(task), TASK_CHARS)
                      + "\n\n【之前的工作摘要】\n" + (text or "（还没有）")
                      + "\n\n【这之后的工作过程】\n" + part)
            r = ai_client.chat(k, cheap, ai_client.start_messages([("user", prompt)]), context.SUMMARY_SYSTEM, None, None, None, cancel)
            if live is not None:
                usage.add(live, r.get("usage"))
            out = (r.get("text") or "").strip()
            if not out:
                raise RuntimeError("它没有写出摘要")
            text = out
        return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS] + "……"
