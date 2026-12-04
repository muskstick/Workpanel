"""
用户在 AI 干活时插的话（C# 的 LiveRun / “插话 / 打断并发送”），外部智能体这一边怎么取、怎么交代结果。

引擎的 RunContext 是“鸭子类型”的，这里只用到：
    ctx.take_steering() -> list        取走攒着的插话（引擎取走时就标成“交给它了”）；每一项是一段文字，或 {"text", "interrupt"} 这样的 dict
    ctx.steering_interrupts() -> bool  （可选）攒着的插话里有没有“打断并发送”（取走之前问）
    ctx.steering_delivered(items)      （可选）这几句交给它了
    ctx.steering_lost(items, why)      （可选）这几句没送到
    ctx.steering_back(items)           （可选）没交出去，放回去（排在后来的前面），这一轮结束后由引擎说清楚
没有这些可选的函数时，在对话里用一行进展说明代替。
"""


def take(ctx):
    """取走攒着的插话，变成 [{"text", "interrupt", "raw"}]。"""
    fn = getattr(ctx, "take_steering", None) if ctx is not None else None
    if fn is None:
        return []
    interrupt = False
    probe = getattr(ctx, "steering_interrupts", None)      # 攒着的插话里有没有“打断并发送”（取走之前看）
    if probe is not None:
        try:
            interrupt = bool(probe())
        except Exception:
            interrupt = False
    try:
        items = fn() or []
    except Exception:
        return []
    out = []
    for item in items:
        if isinstance(item, dict):
            out.append({"text": str(item.get("text") or item.get("Text") or ""),
                        "interrupt": bool(item.get("interrupt") or item.get("Interrupt")), "raw": item})
        else:
            out.append({"text": str(getattr(item, "text", item)),
                        "interrupt": bool(getattr(item, "interrupt", False)) or interrupt, "raw": item})
    return [n for n in out if n["text"].strip()]


def _call(ctx, name, *args):
    fn = getattr(ctx, name, None) if ctx is not None else None
    if fn is None:
        return False
    try:
        fn(*args)
    except Exception:
        pass
    return True


def delivered(ctx, notes, on_event=None):
    """交给它了。引擎的 take_steering 取走时就已经在界面上标成“交给它了”，这里只在它另有 steering_delivered 时通知一声。"""
    if notes:
        _call(ctx, "steering_delivered", [n["raw"] for n in notes])


def lost(ctx, notes, why, on_event=None):
    if not notes:
        return
    if not _call(ctx, "steering_lost", [n["raw"] for n in notes], why) and on_event is not None:
        _emit(on_event, "status", f"（这句插话没送到：{why}。需要的话请重新发送）")


def back(ctx, notes, on_event=None, why="这一轮已经结束了"):
    """没交出去的：放回去；引擎没有“放回去”就当没送到说清楚。"""
    if not notes:
        return
    if not _call(ctx, "steering_back", [n["raw"] for n in notes]):
        lost(ctx, notes, why, on_event)


def wrap(notes, stopped=False) -> str:
    """交给模型的那段话：说清楚这是用户在它干活时插的话。stopped：它手头的事已经停下了。"""
    head = ("【用户打断了你正在做的事，插话如下。请先按这段话调整，再决定接下来做什么】\n"
            if stopped or any(n["interrupt"] for n in notes)
            else "【用户在你工作时插话，内容如下。请按这段话调整接下来要做的事】\n")
    return head + "\n\n".join(n["text"] for n in notes)


def _emit(on_event, kind, data):
    try:
        on_event(kind, data)
    except Exception:
        pass
