"""
几个方框共用的小东西：
- optional(模块名)：取别人那一块的模块，还没搬过来时返回 None；
- ai_picker：选 AI 接入的下拉框（待办、工作流用，第一项是“跟随默认 AI”），AI 接入增删改（ais-changed）时自动刷新；
- refill_agents：把所有 AI 主体填进一个下拉框（聊天、定时任务用），选中的那一项不变；
- ElideLabel：放不下时末尾显示“…”的一行字。
"""
import importlib

from PySide6 import QtCore, QtWidgets

from wp.core import model

ROLE_ID = QtCore.Qt.ItemDataRole.UserRole


def optional(name):
    """
    取别人那一块的模块（AI 引擎、Claude Code、定时任务……）。还没搬过来时返回 None，界面上说明一句就行，不出错。
    模块在、但它自己载入时出错（缺了它要用的东西）：照样抛出来，好让「问题」栏写出真正的原因。
    """
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        missing = e.name or ""
        if missing and (name == missing or name.startswith(missing + ".")):
            return None
        raise


class ElideLabel(QtWidgets.QLabel):
    """一行字：放不下时末尾显示“…”，完整的写在提示里。可以被挤窄（不会把同一行右边的东西挤出去）。"""

    def __init__(self, text=""):
        super().__init__()
        self._full = None
        self.setMinimumWidth(30)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.set_full(text)

    def set_full(self, text):
        text = text or ""
        if text == self._full:
            return
        self._full = text
        self.setToolTip(text)
        self._elide()

    def full(self):
        return self._full or ""

    def sizeHint(self):
        fm = self.fontMetrics()
        return QtCore.QSize(fm.horizontalAdvance(self.full()) + 4, super().sizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.full(), QtCore.Qt.TextElideMode.ElideRight, max(10, self.width())))


def _fill(box, items, current_id):
    """items: [(显示的文字, 编号)]。填好后选中 current_id（找不到就选第一项），不触发“选中变了”。"""
    box.blockSignals(True)
    box.clear()
    for text, id_ in items:
        box.addItem(text, id_)
    index = box.findData(current_id or "")
    box.setCurrentIndex(index if index >= 0 else (0 if items else -1))
    box.blockSignals(False)


def ai_items(k):
    return [("跟随默认 AI", "")] + [(a.get("Name") or "（没有名字）", a.get("Id")) for a in model.cfg(k)["Ais"]]


def agent_items(k):
    return [(a.get("Name") or "（没有名字）", a.get("Id")) for a in model.cfg(k)["Agents"]]


def ai_picker(k, get_id, set_id, owner=None, tooltip="不选时使用默认 AI"):
    """
    选 AI 接入的下拉框。get_id() 读现在选的编号，set_id(编号) 写回去（空字符串 = 跟随默认 AI）。
    owner：跟着谁一起销毁（默认就是这个下拉框自己）。
    """
    box = QtWidgets.QComboBox()
    box.setObjectName("AiPicker")
    box.setToolTip(tooltip)
    box.setMinimumWidth(120)
    _fill(box, ai_items(k), get_id())
    box.activated.connect(lambda i: set_id(box.itemData(i) or ""))
    k.bus.on("ais-changed", lambda: _fill(box, ai_items(k), get_id()), owner or box)
    return box


def refill_agents(k, box, current_id):
    _fill(box, agent_items(k), current_id)


def fill_agents(k, box, agents, current_id):
    """只放这些主体（比如某个项目的成员）。"""
    _fill(box, [(a.get("Name") or "（没有名字）", a.get("Id")) for a in agents], current_id)
