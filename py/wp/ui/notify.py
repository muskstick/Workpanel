"""
AI 做完一件事时提醒你（run-finished 事件，见 wp.agents.runner）。

只提醒一整件事的最外层（你或定时任务交代的那一轮）；交给下级的那些不单独提醒，上级做完才算这件事做完。
你自己点的“停止”不提醒（你知道）。
- 你正看着工作台：右上角小字提示一下；
- 你在别的窗口：任务栏图标一直闪到你切回工作台，标题上写明谁做完了（几个做完了就写几个），切回来就恢复原来的标题。
"""
from PySide6 import QtCore, QtWidgets

from wp.core import model

TITLE = "Workpanel 工作台"


def _state(k):
    return k.runtime.setdefault("notify", {"pending": [], "filter": None})


class _BackFilter(QtCore.QObject):
    """主窗口被你切回来（激活）时：清掉标题上的“做完了”。"""

    def __init__(self, k):
        super().__init__()
        self.k = k

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.WindowActivate:
            clear(self.k)
        return False


def _watch(k, win):
    st = _state(k)
    if st["filter"] is None:
        st["filter"] = _BackFilter(k)
        win.installEventFilter(st["filter"])


def clear(k):
    st = _state(k)
    st["pending"].clear()
    win = getattr(k, "window", None)
    if win is not None:
        try:
            win.setWindowTitle(TITLE)
        except RuntimeError:
            pass


def run_finished(k, agent_id, top, how):
    if not top or how == "stopped":
        return
    win = getattr(k, "window", None)
    if win is None:
        return
    a = model.find_agent(k, agent_id) or {}
    name = a.get("Name") or "AI"
    text = {"done": f"「{name}」做完了", "error": f"「{name}」出错停下了",
            "halted": f"「{name}」停下来等你决定"}.get(how, f"「{name}」做完了")
    mark = "✓ " if how == "done" else "⚠ "
    try:
        win.toast(mark + text)
        if win.isActiveWindow():
            return
        _watch(k, win)
        st = _state(k)
        if text not in st["pending"]:
            st["pending"].append(text)
        head = st["pending"][0] if len(st["pending"]) == 1 else f"{len(st['pending'])} 件事有结果了"
        win.setWindowTitle(f"{mark}{head} — {TITLE}")
        QtWidgets.QApplication.alert(win, 0)        # 0 = 一直闪，直到你切回工作台
    except RuntimeError:
        pass                                        # 窗口正在关
