"""
工作台开起来以后、关之前要做的事（由内核调用）：
- started(k)：开定时任务的时钟、给各种后台服务一个机会启动；
- stopping(k)：结束还在跑的 AI 程序、断开服务器、关掉外部服务。

每一项都是“有这个模块就调用”：功能还没搬过来时跳过。
"""
import importlib
import importlib.util
import sys

# (模块, 启动时调用的函数, 关闭时调用的函数)
SERVICES = [
    ("wp.agents.scheduler", "start", "stop"),
    ("wp.agents.reports", "start", None),        # 下级主动交给上级、上次还没交出去的汇报：打开后补交
    ("wp.agents.runner", None, "shutdown"),     # 停下还在跑的对话；没送到的插话标成“没送到”
    ("wp.connect.claude_code", None, "kill_all"),
    ("wp.connect.codex", None, "kill_all"),
    ("wp.connect.mcp", None, "dispose_all"),
    ("wp.connect.acp", None, "dispose_all"),
    ("wp.connect.tool_relay", None, "stop"),
    ("wp.servers.link", None, "dispose_all"),
    ("wp.agents.shoujian", "start", "stop"),    # 收件：从外面往开着的工作台里放项目、架构图（2026-12-06）
]


def _each(k, which, where):
    for name, start, stop in SERVICES:
        fn_name = start if which == "start" else stop
        if not fn_name:
            continue
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name == name:
                continue
            k.report(sys.exc_info(), where)
            continue
        except Exception:
            k.report(sys.exc_info(), where)
            continue
        fn = getattr(module, fn_name, None)
        if fn is None:
            continue
        try:
            fn(k)
        except Exception:
            k.report(sys.exc_info(), where)


def started(k):
    _each(k, "start", "启动后台服务")
    k.later(lambda: _offer_resume(k), 1500)        # 上次关闭（或意外退出）时没做完的任务：问要不要接着做


def _offer_resume(k):
    try:
        importlib.import_module("wp.agents.resume").offer(k)
    except Exception:
        k.report(sys.exc_info(), "接着做上次没做完的任务")


def may_close(k) -> bool:
    """关窗口之前（内核调用）：有 AI 在干活就先问用户。出了错也让它关。"""
    try:
        return bool(importlib.import_module("wp.agents.resume").ask_close(k))
    except Exception:
        k.report(sys.exc_info(), "关闭工作台")
        return True


def stopping(k):
    k.runtime["closing"] = True
    _each(k, "stop", "关闭后台服务")


def _jie_shou_jian():
    """工作台开着时改了代码、重新载入：收件那个口子要是还没开，就在这里接上（刚开工作台时照 SERVICES 走 started）。"""
    try:
        if importlib.util.find_spec("wp.agents.shoujian") is None:
            return              # 收件是本机自用的，源代码仓库里没有它：没有就不接
        from wp import kernel
        k = kernel.current()
        timer = getattr(k, "_timer", None) if k is not None else None
        if timer is not None and timer.isActive() and "shoujian_timer" not in k.runtime and not k.runtime.get("closing"):
            importlib.import_module("wp.agents.shoujian").start(k)
    except Exception:
        try:
            k.report(sys.exc_info(), "接上收件")
        except Exception:
            pass


_jie_shou_jian()
