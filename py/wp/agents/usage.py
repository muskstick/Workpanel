"""
每一轮真实用了多少 token（2026-12-18）：对方报多少就记多少，不估算。

一次请求的用量是 {"Input": 输入（含命中缓存的）, "Cached": 其中命中缓存的（不知道是 None）, "Output": 输出（含思考）, "Reasoning": 其中思考的}，
一轮的还有 "Requests"：发了几次请求（每用一次工具就要再发一次，每次都把整段上下文带上，所以输入是“每次的大小 × 次数”）。
· 直接接入的模型：ai_client.chat 返回的 "usage"，一轮里每一步加起来（add）；
· Codex：thread/tokenUsage/updated 里这一轮的累计；Claude Code：结果里的 usage。由 on_event("usage", ...) 报上来，后来的盖过先前的（engine）。
一轮结束时（runner._execute）记在这一轮最后一条回答的 "Usage" 上（聊天气泡上面那一行小字显示），也记在主体的 "LastUsage" 上
（聊天框抬头显示）。这一轮一条回答都没有（只做了操作就停了）时，会话里记一行。整理进展摘要那一次请求不算在里面。
"""
import math
import threading

from wp.core import model

_lock = threading.Lock()


def add(live, u):
    """直接接入的模型：一步的用量加到这一轮上。"""
    if not u or live is None:
        return
    with _lock:
        total = getattr(live, "usage_sum", None) or {"Input": 0, "Cached": 0, "Output": 0, "Reasoning": 0, "Requests": 0}
        for key in ("Input", "Output", "Reasoning"):
            total[key] += int(u.get(key) or 0)
        total["Requests"] += 1
        if u.get("Cached") is None:
            total["Cached"] = None              # 有一步没报命中多少：整轮的就不知道了
        elif total["Cached"] is not None:
            total["Cached"] += int(u["Cached"])
        live.usage_sum = total


def engine(live, u):
    """Codex、Claude Code：它们报的是这一轮到现在的累计，直接换上。"""
    if not u or live is None or not isinstance(u, dict):
        return
    live.usage_engine = {"Input": int(u.get("Input") or 0), "Cached": None if u.get("Cached") is None else int(u["Cached"]),
                         "Output": int(u.get("Output") or 0), "Reasoning": int(u.get("Reasoning") or 0),
                         "Requests": int(u.get("Requests") or 0)}


def total(live):
    """这一轮一共用了多少；对方什么都没报是 None。"""
    parts = [x for x in (getattr(live, "usage_sum", None), getattr(live, "usage_engine", None)) if x]
    if not parts:
        return None
    out = {"Input": 0, "Cached": 0, "Output": 0, "Reasoning": 0, "Requests": 0}
    for x in parts:
        for key in ("Input", "Output", "Reasoning", "Requests"):
            out[key] += int(x.get(key) or 0)
        out["Cached"] = None if x.get("Cached") is None or out["Cached"] is None else out["Cached"] + int(x["Cached"])
    return out if out["Input"] or out["Output"] else None


def number(n):
    n = int(n or 0)
    return f"{n / 10000:.1f} 万" if n >= 10000 else f"{n:,}"


def percent(part, whole):
    """87%；99% 到 100% 之间留一位小数（不然 99.7% 会显示成 100%）。"""
    p = 100 * part / whole
    return f"{math.floor(p * 10) / 10:.1f}%" if 99 < p < 100 else f"{round(p)}%"


def label(u):
    """“输入 223.1 万 tokens（命中缓存 99.6%，新算的 7,269） · 共 10 次请求，平均每次 22.3 万 · 输出 2,854（其中思考 800）”"""
    if not u:
        return ""
    inp = int(u.get("Input") or 0)
    text = f"输入 {number(inp)} tokens"
    cached = u.get("Cached")
    if cached is not None and inp:
        text += f"（命中缓存 {percent(cached, inp)}，新算的 {number(inp - cached)}）"
    n = int(u.get("Requests") or 0)
    if n > 1:
        text += f" · 共 {n} 次请求，平均每次 {number(inp // n)}"
    text += f" · 输出 {number(u.get('Output'))}"
    if u.get("Reasoning"):
        text += f"（其中思考 {number(u['Reasoning'])}）"
    return text


def short(u):
    """聊天框抬头用的短句：“上一轮每次约 22.3 万 tokens × 10 次（缓存 99.6%）”，只发了一次请求的是“上一轮 3.2 万 tokens”。"""
    if not u:
        return ""
    inp = int(u.get("Input") or 0)
    n = int(u.get("Requests") or 0)
    text = (f"上一轮每次约 {number(inp // n)} tokens × {n} 次" if n > 1
            else f"上一轮 {number(inp + int(u.get('Output') or 0))} tokens")
    if u.get("Cached") is not None and inp:
        text += f"（缓存 {percent(u['Cached'], inp)}）"
    return text


def finish(k, agent, live):
    """一轮结束：把用量记到这一轮最后一条回答上（没有回答就在会话里记一行），主体的 LastUsage 也换上。"""
    from wp.agents import runner
    u = total(live)
    if not u:
        return
    agent["LastUsage"] = dict(u, Time=model.now_text())
    msgs = agent.get("Messages") or []
    start = getattr(live, "prompt_msg", None)
    begin = next((i for i, m in enumerate(msgs) if m is start), None)
    if begin is None:
        return
    reply = next((m for m in reversed(msgs[begin + 1:]) if m.get("Role") == "assistant"), None)
    if reply is None:
        runner.note(k, agent, "（这一轮用量：" + label(u) + "）")
        return
    reply["Usage"] = u
    runner.updated(k, agent, reply, force=True)
