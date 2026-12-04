"""
设置页（和 C# 版 SettingsPage 一样）：上面一排分页按钮，下面是选中的那一页。
分页：AI 接入（ais）、MCP 服务（mcp，MCP 那一块写的 wp.ui.settings.mcp）、服务器（servers，服务器那一块写的
wp.ui.settings.servers）、程序（program）。每一页第一次点开时才画；别人那一块还没搬过来时显示一句说明。
现在看的是哪一页记在 k.state["ui"]["settings_tab"]，改了代码重画以后还在这一页。
"""
import sys

from PySide6 import QtWidgets

from wp.ui import widgets as kinds
from wp.ui.widgets import pickers

# (分页名, 按钮上的字, 按钮的 objectName, 模块, 还没搬过来时的说明)
TABS = [
    ("ais", "AI 接入", "AiTabBtn", "wp.ui.settings.ais", "「AI 接入」还在从旧版搬过来。"),
    ("mcp", "MCP 服务（给 AI 用的外部工具）", "McpTabBtn", "wp.ui.settings.mcp", "「MCP 服务」的设置还在从旧版搬过来，暂时用不了。"),
    ("servers", "服务器", "ServersTabBtn", "wp.ui.settings.servers", "「服务器」的设置还在从旧版搬过来，暂时用不了。"),
    ("program", "程序", "ProgramTabBtn", "wp.ui.settings.program", "「程序」这一页还在从旧版搬过来。"),
]
NAMES = [t[0] for t in TABS]


def _page(k, name):
    """画一页。模块还没有：说明一句；画的时候出错：只有这一页显示红字，别的分页照常。"""
    _n, label, _btn, module_name, missing = TABS[NAMES.index(name)]
    try:
        module = pickers.optional(module_name)
        if module is None:
            return kinds.placeholder(missing)
        return module.build(k)
    except Exception:
        k.report(sys.exc_info(), f"画「设置 → {label}」")
        return kinds.error_view(k, "设置 → " + label, sys.exc_info())


def build(k, tab=None):
    ui = k.state.setdefault("ui", {})
    root = QtWidgets.QWidget()
    root.setObjectName("SettingsPage")
    lay = QtWidgets.QVBoxLayout(root)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    bar = QtWidgets.QHBoxLayout()
    bar.setContentsMargins(24, 14, 24, 0)
    bar.setSpacing(8)
    group = QtWidgets.QButtonGroup(root)
    group.setExclusive(True)        # 几个按钮当单选用：点已选中的那个不会取消选中
    stack = QtWidgets.QStackedWidget()
    stack.setObjectName("SettingsHost")
    pages = {}
    buttons = {}
    for name, label, btn_name, _m, _missing in TABS:
        b = QtWidgets.QPushButton(label)
        b.setObjectName(btn_name)
        b.setCheckable(True)
        group.addButton(b)
        bar.addWidget(b)
        buttons[name] = b
    bar.addStretch(1)
    lay.addLayout(bar)
    lay.addWidget(stack, 1)

    def show(name):
        if name not in NAMES:
            name = "ais"
        if name not in pages:
            pages[name] = _page(k, name)
            stack.addWidget(pages[name])
        stack.setCurrentWidget(pages[name])
        b = buttons[name]
        if not b.isChecked():
            b.setChecked(True)
        ui["settings_tab"] = name

    for name, b in buttons.items():
        b.clicked.connect(lambda _=False, name=name: show(name))
    show(tab if tab in NAMES else ui.get("settings_tab") if ui.get("settings_tab") in NAMES else "ais")
    root.show_tab = show            # 测试和别的地方可以直接切到某一页
    return root
