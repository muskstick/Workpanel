"""AI 团队几个方框共用的小部件和写法。"""
from PySide6 import QtCore, QtGui, QtWidgets

from wp.ui import theme

ID_ROLE = QtCore.Qt.ItemDataRole.UserRole


class Combo(QtWidgets.QComboBox):
    """
    下拉框：鼠标滚轮滚过时不换选中项（Qt 的下拉框默认会换，滚动页面时容易误改权限、误换团队）；
    关着的时候按方向键也不直接换，而是先把列表打开，挑好再按回车（和 C# 版「当前团队」一样）。
    """

    def wheelEvent(self, e):
        if self.view().isVisible():
            super().wheelEvent(e)
        else:
            e.ignore()

    def keyPressEvent(self, e):
        keys = (QtCore.Qt.Key.Key_Up, QtCore.Qt.Key.Key_Down, QtCore.Qt.Key.Key_Home, QtCore.Qt.Key.Key_End,
                QtCore.Qt.Key.Key_PageUp, QtCore.Qt.Key.Key_PageDown)
        if e.key() in keys and e.modifiers() == QtCore.Qt.KeyboardModifier.NoModifier and not self.view().isVisible():
            self.showPopup()
            e.accept()
            return
        super().keyPressEvent(e)


def combo(name=None, tip=None):
    c = Combo()
    if name:
        c.setObjectName(name)
    if tip:
        c.setToolTip(tip)
    c.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    c.setMinimumContentsLength(8)
    return c


def fill(box, items, current_id):
    """把 [(编号, 文字)] 放进下拉框，选中 current_id（找不到选第一项）。调用的地方自己挡住 currentIndexChanged。"""
    box.blockSignals(True)
    try:
        box.clear()
        index = 0
        for i, (id_, text) in enumerate(items):
            box.addItem(text, id_)
            if id_ == current_id:
                index = i
        if items:
            box.setCurrentIndex(index)
    finally:
        box.blockSignals(False)


def current_id(box):
    i = box.currentIndex()
    return box.itemData(i, ID_ROLE) if i >= 0 else None


def label(text="", name=None, kind=None, wrap=True):
    lab = QtWidgets.QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(wrap)
    if kind:
        theme.flag(lab, kind)
    return lab


def note(text="", name=None, color=None):
    """灰色（或指定颜色）的小字说明。"""
    lab = QtWidgets.QLabel(text)
    if name:
        lab.setObjectName(name)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{color or theme.SUB}; font-size:9pt;")
    lab.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    return lab


def heading(text):
    lab = QtWidgets.QLabel(text)
    lab.setStyleSheet("font-weight:600; margin-top:12px;")
    lab.setWordWrap(True)
    return lab


def line():
    f = QtWidgets.QFrame()
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{theme.LINE}; margin-top:14px;")
    return f


def say(lab, text):
    """操作结果那一行：空字符串就不显示。"""
    lab.setText(text or "")
    lab.setVisible(bool(text))


def check(text, name=None, color=None):
    """可以自动换行的勾选框（勾选框 + 一段会换行的文字）。返回 (外层部件, 勾选框)。"""
    box = QtWidgets.QCheckBox()
    if name:
        box.setObjectName(name)
    box.setAccessibleName(text)
    holder = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(holder)
    lay.setContentsMargins(0, 6, 0, 0)
    lay.setSpacing(6)
    lay.addWidget(box, 0, QtCore.Qt.AlignmentFlag.AlignTop)
    lab = ClickLabel(text, box)
    if color:
        lab.setStyleSheet(f"color:{color};")
    lay.addWidget(lab, 1)
    box.text_label = lab
    return holder, box


class ClickLabel(QtWidgets.QLabel):
    """勾选框旁边那段文字：点它也算点了勾选框。"""

    def __init__(self, text, box):
        super().__init__(text)
        self.box = box
        self.setWordWrap(True)

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.LeftButton and self.box.isEnabled():
            self.box.click()


def scroll(inner):
    area = QtWidgets.QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


def elide(text, n):
    text = text or ""
    return text if len(text) <= n else text[:n] + "…"


def font_bold(widget, on=True):
    f = QtGui.QFont(widget.font())
    f.setBold(on)
    widget.setFont(f)
