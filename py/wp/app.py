"""
工作台开起来以后、关之前要做的事（由内核调用）：
- started(k)：开定时任务的时钟、给各种后台服务一个机会启动；
- stopping(k)：结束还在跑的 AI 程序、断开服务器、关掉外部服务。

每一项都是“有这个模块就调用”：功能还没搬过来时跳过。
"""
import importlib
import sys

# (模块, 启动时调用的函数, 关闭时调用的函数)
SERVICES = [
    ("wp.agents.scheduler", "start", "stop"),
    ("wp.agents.runner", None, "shutdown"),     # 停下还在跑的对话；没送到的插话标成“没送到”
    ("wp.connect.claude_code", None, "kill_all"),
    ("wp.connect.mcp", None, "dispose_all"),
    ("wp.connect.acp", None, "dispose_all"),
    ("wp.connect.tool_relay", None, "stop"),
    ("wp.servers.link", None, "dispose_all"),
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


def stopping(k):
    k.runtime["closing"] = True
    _each(k, "stop", "关闭后台服务")
