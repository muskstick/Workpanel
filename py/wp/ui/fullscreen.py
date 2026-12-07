"""
把一个方框（架构图、AI 团队）铺满整个屏幕（2026-12-07 加的）。

做法：开一个全屏窗口，在里面用同一个 ctx 再做一个同样的视图——数据是同一份，在里面改了就是改了；
关掉时调 on_close，让原来那个方框按数据重画。原来的部件不搬动（全屏期间方框可能因为改代码、换栏目被重建，搬回去会出错）。
Esc、F11、右上角「退出全屏」都能退出；一次只开一个（再开会先关掉上一个）。
窗口挂在主窗口下面：主窗口关了它跟着关，不会留下一个孤零零的全屏窗口。
测试从 k.runtime["fullscreen"] 拿到它。
"""
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from wp.ui import theme


class FullScreen(QtWidgets.QWidget):
    def __init__(self, k, owner, title, make):
        super().__init__(owner.window() if owner is not None else None, QtCore.Qt.WindowType.Window)
        self.k = k
        self.on_close = []
        self.setObjectName("FullScreen")
        self.setWindowTitle(f"{title} · 全屏")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#FullScreen {{ background:{theme.CARD}; }}")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 8, 10, 8)
        lay.setSpacing(6)
        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(10, 0, 0, 0)
        name = QtWidgets.QLabel(title)
        name.setObjectName("FullScreenTitle")
        name.setStyleSheet("font-weight:bold; font-size:11pt;")
        top.addWidget(name)
        top.addStretch(1)
        hint = QtWidgets.QLabel("按 Esc 或 F11 退出全屏")
        hint.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        top.addWidget(hint)
        self.exit_btn = QtWidgets.QPushButton("退出全屏")
        self.exit_btn.setObjectName("FullScreenExit")
        self.exit_btn.clicked.connect(self.close)
        top.addWidget(self.exit_btn)
        lay.addLayout(top)
        self.view = make()
        lay.addWidget(self.view, 1)
        f11 = QtGui.QShortcut(QtGui.QKeySequence("F11"), self)
        f11.setContext(QtCore.Qt.ShortcutContext.WindowShortcut)
        f11.activated.connect(self.close)

    def keyPressEvent(self, e):
        # 画布自己用 Esc（取消连线、取消选中）时不会传到这里；没有可以取消的了，Esc 就是退出全屏
        if e.key() == QtCore.Qt.Key.Key_Escape:
            self.close()
            e.accept()
            return
        super().keyPressEvent(e)

    def closeEvent(self, e):
        fns, self.on_close = self.on_close, []
        for fn in fns:
            try:
                fn()
            except RuntimeError:
                pass                # 原来的方框在全屏期间已经没了
            except Exception:
                self.k.report(sys.exc_info(), "退出全屏")
        if self.k.runtime.get("fullscreen") is self:
            self.k.runtime.pop("fullscreen", None)
        super().closeEvent(e)


def show(k, owner, title, make, on_close=None):
    """开全屏：make() 做出里面的视图；on_close 在退出时调用（让原来的方框重画）。返回那个窗口。"""
    old = k.runtime.get("fullscreen")
    if old is not None:
        try:
            old.close()
        except RuntimeError:
            pass
    win = FullScreen(k, owner, title, make)
    if on_close is not None:
        win.on_close.append(on_close)
    screen = owner.screen() if owner is not None else None
    if screen is not None:
        win.setGeometry(screen.geometry())
    k.runtime["fullscreen"] = win
    win.showFullScreen()
    win.raise_()
    win.activateWindow()
    return win


def current(k):
    return k.runtime.get("fullscreen")
