"""
各种方框。每种方框一个模块，模块里有 create(ctx) -> QWidget（方框里面的内容，外面的标题栏由 board 加）。

ctx（Ctx）里有：k（内核）、section（所在栏目的 dict）、widget（这个方框自己的 dict，字段见 model.new_widget）、
以及 save(soon=False)、on(主题, 函数)（订阅事件，方框被销毁后自动作废）。

某种方框的模块还没写好（还没从 C# 版搬过来）时，显示一句说明，不影响别的方框。
"""
import importlib
import sys
import traceback

from PySide6 import QtCore, QtWidgets

from wp.core import model, store

MODULES = {
    "Sticky": "wp.ui.widgets.sticky",
    "Note": "wp.ui.widgets.note",
    "Chat": "wp.ui.widgets.chat",
    "Todo": "wp.ui.widgets.todo",
    "Workflow": "wp.ui.widgets.workflow",
    "Org": "wp.ui.widgets.team_chart",
    "OrgProjects": "wp.ui.widgets.team_projects",
    "OrgDetail": "wp.ui.widgets.team_detail",
    "Server": "wp.ui.widgets.server",
    "Schedule": "wp.ui.widgets.schedule",
    "Arch": "wp.ui.widgets.arch",
    "ProjectArch": "wp.ui.widgets.arch_projects",
}


class Ctx:
    def __init__(self, k, section, widget):
        self.k = k
        self.section = section
        self.widget = widget
        self.root = None        # 方框内容的最外层部件（create 返回以后由 board 填上）

    @property
    def kind(self):
        return model.kind_of(self.widget)

    @property
    def config(self):
        return model.cfg(self.k)

    def save(self, soon=False):
        (store.save_soon if soon else store.save)(self.k)

    def on(self, topic, fn, owner=None):
        """订阅事件：owner（默认是方框内容本身）被销毁后自动作废。"""
        return self.k.bus.on(topic, fn, owner if owner is not None else self.root)

    def report(self, where=""):
        """在 except 里调用：把正在处理的异常记进「问题」栏。"""
        return self.k.report(sys.exc_info(), where or model.LABELS.get(self.kind, "方框"))


def placeholder(text):
    lab = QtWidgets.QLabel(text)
    lab.setWordWrap(True)
    lab.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    lab.setProperty("sub", "true")
    lab.setContentsMargins(16, 16, 16, 16)
    return lab


def error_view(k, title, exc_info):
    """方框画不出来：就在方框里用红字写出原因（哪个文件第几行），别的方框照常。改好代码保存后会自动重画。"""
    from wp import kernel
    head, detail = kernel.describe(exc_info)
    w = QtWidgets.QWidget()
    w.setObjectName("WidgetError")
    lay = QtWidgets.QVBoxLayout(w)
    lay.setContentsMargins(12, 4, 12, 12)
    lab = QtWidgets.QLabel(f"「{title}」画不出来：{head}")
    lab.setWordWrap(True)
    lab.setStyleSheet("color:#B3261E; font-weight:600;")
    lab.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    lay.addWidget(lab)
    box = QtWidgets.QPlainTextEdit(detail)
    box.setReadOnly(True)
    box.setStyleSheet("font-family:Consolas; font-size:9pt; color:#7A1F17; background:#FFF6F5;")
    lay.addWidget(box, 1)
    return w


def create(ctx: Ctx):
    kind = ctx.kind
    name = MODULES.get(kind)
    if not name:
        return placeholder(f"不认识的方框种类：{kind}")
    try:
        module = importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return placeholder(f"「{model.LABELS.get(kind, kind)}」还在从旧版搬过来，暂时用不了。")
        raise
    # 方框做到一半出错时，它已经订阅的事件要撤掉：不然那个做了一半的部件一直被事件总线拉着，
    # 永远不会被销毁，以后每来一次事件就用旧代码报一次错
    before = {topic: len(items) for topic, items in ctx.k.bus._subs.items()}
    try:
        return module.create(ctx)
    except Exception:
        for topic, items in ctx.k.bus._subs.items():
            del items[before.get(topic, 0):]
        raise
