"""
外部智能体要动手前的确认框（同 C# ConfirmDialog）：「允许这一次」「本轮……都允许」「拒绝」。
任何线程都能调用（经 wp.ui.dialogs，会转到界面线程弹框并等用户点完）。

cancel（threading.Event）：发起它的那一轮已经结束或被停止。弹框之前就已经作废的直接按拒绝算；
wp.ui.dialogs.ask 支持 cancel 参数时一并交给它（作废时框自己关掉），不支持时框会一直开着、点了也不算数。
"""
import inspect

ALLOW, ALL, DENY = "allow", "all", "deny"
HEAD = "请看清楚下面的内容再决定。拒绝不会有任何影响，AI 会被告知这次没有执行。"


def _supports_cancel(fn) -> bool:
    try:
        return "cancel" in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def ask(k, agent, what, detail, offer_all=False, all_text="本轮的文件修改都允许", cancel=None, hint=None) -> str:
    """返回 ALLOW / ALL / DENY。agent 是主体（dict）或它的名字。文件工具那一块有同样的确认框时用它的（样子一致）。"""
    if cancel is not None and cancel.is_set():
        return DENY
    a = agent if isinstance(agent, dict) else {"Name": agent or "AI"}
    try:
        from wp.agents import tools_files
        theirs = getattr(tools_files, "ask", None)
    except ModuleNotFoundError as e:
        if e.name not in ("wp.agents", "wp.agents.tools_files"):
            raise
        theirs = None
    if theirs is not None:
        answer = theirs(k, a, what, detail, offer_all=offer_all, all_text=all_text, cancel=cancel, hint=hint)
        if cancel is not None and cancel.is_set():
            return DENY
        return answer if answer in (ALLOW, ALL, DENY) else DENY
    from wp.ui import dialogs
    title = f"「{a.get('Name')}」{what}"
    shown = detail if len(detail) <= 3000 else detail[:3000] + f"\n\n……（共 {len(detail):,} 字，完整内容见“详细信息”）"
    text = title + "\n\n" + (hint + "\n\n" if hint else "") + shown + "\n\n" + HEAD
    buttons = ("允许这一次", all_text, "拒绝") if offer_all else ("允许这一次", "拒绝")
    kwargs = {"default": "拒绝", "danger": True, "detail": detail if len(detail) > 3000 else None}
    if cancel is not None and _supports_cancel(dialogs.ask):
        kwargs["cancel"] = cancel
    try:
        if "attention" in inspect.signature(dialogs.ask).parameters:
            kwargs["attention"] = True      # AI 在等你点头：把工作台叫到前面、任务栏闪烁
    except (TypeError, ValueError):
        pass
    answer = dialogs.ask(k, title, text, buttons, **kwargs)
    if cancel is not None and cancel.is_set():
        return DENY
    if answer == "允许这一次":
        return ALLOW
    if offer_all and answer == all_text:
        return ALL
    return DENY


def approved_mcp(ctx) -> set:
    """这一轮里用户点过“本轮这个服务都允许”的 MCP 服务（放在引擎的 RunContext 上；没有就临时建一个）。"""
    if ctx is None:
        return set()
    got = getattr(ctx, "approved_mcp", None)
    if got is None:
        got = set()
        try:
            setattr(ctx, "approved_mcp", got)
        except Exception:
            pass
    return got


def all_writes(ctx) -> bool:
    return bool(getattr(ctx, "approve_all_writes", False)) if ctx is not None else False


def set_all_writes(ctx):
    if ctx is not None:
        try:
            setattr(ctx, "approve_all_writes", True)
        except Exception:
            pass


def cancel_of(ctx):
    """引擎 RunContext 上的停止开关（threading.Event）；没有就是 None。"""
    return getattr(ctx, "cancel", None) if ctx is not None else None
