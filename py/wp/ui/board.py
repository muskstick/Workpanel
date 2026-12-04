"""
一个栏目的内容区：一张 24 列 × 16 行的网格，上面摆着若干方框（和 C# 版 BoardView、WidgetFrame 一样）。
方框的位置和大小存的是格子数，窗口缩放时所有方框跟着等比变化。
编辑布局时：拖方框移动，拖右下角改大小，中间改标题，右上角删除。
"""
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model, store, templates
from wp.ui import dialogs, theme
from wp.ui import widgets as kinds

GAP = 10


class Frame(QtWidgets.QFrame):
    """一个方框的外壳：标题 + 内容；编辑布局时盖上一层用来拖动、改大小、改标题、删除。"""

    def __init__(self, board, widget):
        super().__init__(board)
        self.board = board
        self.k = board.k
        self.widget = widget
        kind = model.kind_of(widget)
        self.setObjectName("Card")
        self.setProperty("boxId", widget.get("Id"))
        self.setAccessibleName("Box-" + kind)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)
        self.title = QtWidgets.QLabel(widget.get("Title") or model.LABELS.get(kind, ""))
        self.title.setObjectName("BoxTitle")
        self.title.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; font-weight:600; padding:9px 13px 7px 13px; background:transparent;")
        lay.addWidget(self.title)
        ctx = kinds.Ctx(self.k, board.section, widget)
        try:
            body = kinds.create(ctx)
        except Exception:
            self.k.report(sys.exc_info(), f"画「{widget.get('Title') or model.LABELS.get(kind, kind)}」")
            body = kinds.error_view(self.k, widget.get("Title") or model.LABELS.get(kind, kind), sys.exc_info())
        ctx.root = body
        self.body = body
        lay.addWidget(body, 1)
        self.overlay = _EditLayer(self)
        self.overlay.hide()

    def set_editing(self, on):
        self.overlay.setVisible(on)
        if on:
            self.overlay.setGeometry(self.rect())
            self.overlay.raise_()
            self.overlay.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.overlay.setGeometry(self.rect())


class _EditLayer(QtWidgets.QWidget):
    def __init__(self, frame):
        super().__init__(frame)
        self.frame = frame
        self.setObjectName("EditLayer")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#EditLayer {{ background: rgba(232,237,242,235); border: 2px solid {theme.ACCENT}; border-radius: 10px; }}")
        self.setCursor(QtCore.Qt.CursorShape.SizeAllCursor)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addStretch(1)
        self.title = QtWidgets.QLineEdit(frame.widget.get("Title") or "")
        self.title.setObjectName("BoxTitleEdit")
        self.title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title.setMaximumWidth(240)
        self.title.setToolTip("方框的标题")
        self.title.textChanged.connect(self._title)
        lay.addWidget(self.title, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.hint = QtWidgets.QLabel()
        self.hint.setWordWrap(True)
        self.hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.hint.setProperty("sub", "true")
        lay.addWidget(self.hint)
        lay.addStretch(1)
        self.remove = QtWidgets.QPushButton("✕ 删除", self)
        self.remove.setObjectName("BoxRemove")
        theme.flag(self.remove, "danger")
        self.remove.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        self.remove.clicked.connect(self._remove)
        self.grip = QtWidgets.QLabel("⤡", self)
        self.grip.setObjectName("BoxGrip")
        self.grip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.grip.setFixedSize(24, 24)
        self.grip.setStyleSheet(f"background:{theme.ACCENT}; color:white; border-top-left-radius:10px; border-bottom-right-radius:9px;")
        self.grip.setCursor(QtCore.Qt.CursorShape.SizeFDiagCursor)
        self.grip.setToolTip("拖动改变大小")
        self._drag = None

    def refresh(self):
        w = self.frame.widget
        full = w["W"] >= model.COLS and w["H"] >= model.ROWS
        self.hint.setText("拖动移动 · 拖右下角改大小" if not full else
                          "这个方框占满了整个栏目，挪不动；拖右下角可以把它缩小。\n要使用里面的内容，请先点右上角「完成编辑」。")

    def resizeEvent(self, e):
        self.remove.adjustSize()
        self.remove.move(self.width() - self.remove.width() - 8, 8)
        self.grip.move(self.width() - 24, self.height() - 24)

    def _title(self, text):
        self.frame.widget["Title"] = text
        self.frame.title.setText(text)
        store.save_soon(self.frame.k)

    def _remove(self):
        w = self.frame.widget
        kind = model.kind_of(w)
        extra = "\n\n（AI 主体和它们的会话不受影响，只是不在这里显示。）" if kind == "Chat" or model.is_team(kind) else ""
        if not dialogs.confirm(self.frame.k, "删除方框", f"删除方框「{w.get('Title')}」吗？方框里的内容会一起删除。{extra}", danger=True):
            return
        section = self.frame.board.section
        if w in section["Widgets"]:
            section["Widgets"].remove(w)
        store.save(self.frame.k)
        self.frame.board.reload()

    def mousePressEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        w = self.frame.widget
        resize = self.grip.geometry().contains(e.position().toPoint())
        self._drag = (resize, e.globalPosition(), w["Col"], w["Row"], w["W"], w["H"])
        self.frame.raise_()

    def mouseMoveEvent(self, e):
        if not self._drag:
            return
        resize, start, col, row, ww, hh = self._drag
        d = e.globalPosition() - start
        board = self.frame.board
        w = self.frame.widget
        if resize:
            mw, mh = model.MIN_SIZE.get(model.kind_of(w), (3, 2))
            w["W"] = max(min(mw, model.COLS - w["Col"]), min(model.COLS - w["Col"], ww + round(d.x() / board.cell_w)))
            w["H"] = max(min(mh, model.ROWS - w["Row"]), min(model.ROWS - w["Row"], hh + round(d.y() / board.cell_h)))
        else:
            w["Col"] = max(0, min(model.COLS - w["W"], col + round(d.x() / board.cell_w)))
            w["Row"] = max(0, min(model.ROWS - w["H"], row + round(d.y() / board.cell_h)))
        board.place(self.frame)
        self.refresh()

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = None
            store.save(self.frame.k)


class Board(QtWidgets.QWidget):
    def __init__(self, k, section):
        super().__init__()
        self.k = k
        self.section = section
        self.setObjectName("Board")
        self.setMinimumSize(860, 520)
        self.cell_w = self.cell_h = 1.0
        self.frames = []
        self.editing = False
        self.empty = QtWidgets.QLabel("这个栏目还是空的\n\n点右上角的「＋ 添加方框」，选一种内容放进来。", self)
        self.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.empty.setProperty("sub", "true")
        self.reload()
        k.bus.on("widgets-changed", self._widgets_changed, self)

    def _widgets_changed(self, section_id=None):
        if section_id in (None, self.section.get("Id")):
            self.reload()

    def reload(self):
        for f in self.frames:
            f.hide()
            f.deleteLater()
        self.frames = [Frame(self, w) for w in self.section["Widgets"]]
        for f in self.frames:
            f.show()
            f.set_editing(self.editing)
        self.empty.setVisible(not self.frames)
        self.arrange()

    def set_editing(self, on):
        self.editing = on
        for f in self.frames:
            f.set_editing(on)
        self.update()

    def add(self, kind):
        w = model.new_widget(kind)
        templates.place_new(self.section, w)
        self.section["Widgets"].append(w)
        store.save(self.k)
        self.reload()
        return w

    def resizeEvent(self, e):
        self.arrange()

    def arrange(self):
        width, height = self.width() - 20, self.height() - 18
        if width <= 0 or height <= 0:
            return
        self.cell_w = width / model.COLS
        self.cell_h = height / model.ROWS
        for f in self.frames:
            self.place(f)
        self.empty.setGeometry(self.rect())

    def place(self, f):
        w = f.widget
        col = max(0, min(model.COLS - 1, int(w.get("Col", 0))))
        row = max(0, min(model.ROWS - 1, int(w.get("Row", 0))))
        span_w = max(1, min(model.COLS - col, int(w.get("W", 1))))
        span_h = max(1, min(model.ROWS - row, int(w.get("H", 1))))
        x = 10 + col * self.cell_w + GAP / 2
        y = 8 + row * self.cell_h + GAP / 2
        f.setGeometry(int(x), int(y), max(20, int(span_w * self.cell_w - GAP)), max(20, int(span_h * self.cell_h - GAP)))

    def paintEvent(self, e):
        if not self.editing or self.cell_w <= 1:
            return
        p = QtGui.QPainter(self)
        p.setPen(QtGui.QPen(QtGui.QColor(61, 107, 242, 40), 1))
        for c in range(model.COLS + 1):
            x = int(10 + c * self.cell_w)
            p.drawLine(x, 8, x, int(8 + model.ROWS * self.cell_h))
        for r in range(model.ROWS + 1):
            y = int(8 + r * self.cell_h)
            p.drawLine(10, y, int(10 + model.COLS * self.cell_w), y)
