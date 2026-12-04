"""
看代码、改代码的框（同 C# Views/CodeView.xaml(.cs)）：按语言上色、显示行号、边看边查语法错误（错的地方画红色波浪线、那一行淡淡地涂一层红，
底下列出来，点一下跳过去，鼠标停在那一行上有说明）、Ctrl+F 查找、Ctrl+滚轮调字号。
颜色和这些开关来自 cfg["CodeEditor"]，在「代码的配色和显示」（wp/ui/code_colors.py）里改；改完发 "code-settings-changed"，所有打开着的框一起跟着变。

用法（「服务器」方框里）：
    view = code_view.CodeView(k, read_only=True)
    view.set_partial(文件太大只读了开头)       # 要在放文字之前设：只显示了开头的不查语法
    view.set_text(文字, 文件名或路径)          # 按文件名、开头的 #!、内容认语言；language= 可以直接指定
    view.text() / view.is_modified() / view.set_read_only(False) / view.issues() / view.check_now()
    view.textChanged、view.saveRequested（Ctrl+S）、view.checked（一次检查有了结果）
编辑框本身的 objectName 是 "CodeEditor"（view.editor_id 可以改，同 C# 的 EditorId）；
编辑框上的属性 itemStatus 写着 "lang=…;theme=…;bg=…;keyword=…;size=…;wrap=…"（给测试看，同 C# 的 ItemStatus）。
"""
import threading

import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from wp.code import checks, highlighter, issues, languages, theme, xshd
from wp.core import model, store
from wp.ui import theme as ui_theme

LONG_LINE = 20000           # 有一行超过这么长（压缩过的 js、css、json 常见）就不上色
CHECK_DELAY = 450           # 停止打字这么多毫秒后再查


def _rgba(hex_color, alpha):
    c = QtGui.QColor(hex_color)
    return f"rgba({c.red()},{c.green()},{c.blue()},{alpha})"


def _longest_line(text):
    longest = 0
    for line in text.replace("\r", "\n").split("\n"):
        if len(line) > longest:
            longest = len(line)
    return longest


def _utf16(text, index):
    """Python 字符串里的位置 → Qt（UTF-16）里的位置。"""
    if text.isascii():
        return index
    return len(text[:index].encode("utf-16-le", "surrogatepass")) // 2


class _Gutter(QtWidgets.QWidget):
    """左边的行号。"""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setObjectName("CodeLineNumbers")

    def sizeHint(self):
        return QtCore.QSize(self.editor.gutter_width(), 0)

    def paintEvent(self, event):
        self.editor.paint_gutter(event)


class _Editor(QtWidgets.QPlainTextEdit):
    """编辑框本身：多了行号、Ctrl+滚轮、错误的提示、中文右键菜单。"""

    def __init__(self, view):
        super().__init__(view)
        self.view = view
        self.show_numbers = True
        self.number_color = QtGui.QColor("#9AA1AD")
        self.gutter_color = QtGui.QColor("#FFFFFF")
        self.current_number_color = QtGui.QColor("#1E2330")
        self.gutter = _Gutter(self)
        self.blockCountChanged.connect(self.update_gutter_width)
        self.updateRequest.connect(self.update_gutter)
        self.setTabChangesFocus(False)
        self.update_gutter_width()

    # ───── 行号 ─────

    def gutter_width(self):
        if not self.show_numbers:
            return 0
        digits = max(3, len(str(max(1, self.blockCount()))))
        return 14 + self.fontMetrics().horizontalAdvance("9") * digits

    def update_gutter_width(self, *_):
        self.setViewportMargins(self.gutter_width(), 0, 0, 0)
        self.gutter.setVisible(self.show_numbers)
        self.layout_gutter()

    def layout_gutter(self):
        cr = self.contentsRect()
        self.gutter.setGeometry(QtCore.QRect(cr.left(), cr.top(), self.gutter_width(), cr.height()))

    def update_gutter(self, rect, dy):
        if not self.show_numbers:
            return
        if dy:
            self.gutter.scroll(0, dy)
        else:
            self.gutter.update(0, rect.y(), self.gutter.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_gutter_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_gutter()

    def paint_gutter(self, event):
        painter = QtGui.QPainter(self.gutter)
        painter.fillRect(event.rect(), self.gutter_color)
        painter.setFont(self.font())
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        current = self.textCursor().blockNumber()
        width = self.gutter.width() - 8
        height = self.fontMetrics().height()
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.setPen(self.current_number_color if number == current else self.number_color)
                painter.drawText(0, top, width, height, QtCore.Qt.AlignmentFlag.AlignRight, str(number + 1))
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            number += 1
        painter.end()

    # ───── 鼠标、键盘 ─────

    def wheelEvent(self, event):
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.view.change_font_size(1 if delta > 0 else -1)
            event.accept()
            return
        super().wheelEvent(event)

    def viewportEvent(self, event):
        if event.type() == QtCore.QEvent.Type.ToolTip:
            self.view.show_issue_tip(event)
            return True
        return super().viewportEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & QtCore.Qt.KeyboardModifier.ControlModifier)
        if ctrl and key == QtCore.Qt.Key.Key_F:
            self.view.show_find()
            return
        if ctrl and key == QtCore.Qt.Key.Key_S:
            self.view.saveRequested.emit()
            return
        if key == QtCore.Qt.Key.Key_F3:
            self.view.find_next(backward=bool(mods & QtCore.Qt.KeyboardModifier.ShiftModifier))
            return
        if key == QtCore.Qt.Key.Key_Escape and self.view.find_bar.isVisible():
            self.view.hide_find()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        menu = QtWidgets.QMenu(self)
        menu.setObjectName("CodeMenu")
        read_only = self.isReadOnly()
        has_selection = self.textCursor().hasSelection()

        def add(label, keys, fn, enabled=True):
            action = menu.addAction(label)
            action.setShortcut(QtGui.QKeySequence(keys))
            action.setEnabled(enabled)
            action.triggered.connect(fn)

        add("撤销", "Ctrl+Z", self.undo, not read_only and self.document().isUndoAvailable())
        add("重做", "Ctrl+Y", self.redo, not read_only and self.document().isRedoAvailable())
        menu.addSeparator()
        add("剪切", "Ctrl+X", self.cut, not read_only and has_selection)
        add("复制", "Ctrl+C", self.copy, has_selection)
        add("粘贴", "Ctrl+V", self.paste, not read_only and self.canPaste())
        menu.addSeparator()
        add("全选", "Ctrl+A", self.selectAll)
        add("查找", "Ctrl+F", self.view.show_find)
        menu.exec(event.globalPos())


class CodeView(QtWidgets.QWidget):
    """看代码、改代码的框。k：内核；read_only：一开始是不是只读。"""

    textChanged = QtCore.Signal()           # 文字改了（用户打字，或者换了一份文字）
    fontSizeChanged = QtCore.Signal()       # Ctrl+滚轮在预览里改了字号（「配色和显示」里的字号滑块要跟着变）
    saveRequested = QtCore.Signal()         # 按了 Ctrl+S
    checked = QtCore.Signal()               # 一次语法检查有了结果（或者不查了）

    def __init__(self, k, read_only=True, parent=None, editor_id="CodeEditor"):
        super().__init__(parent)
        self.k = k
        self.setObjectName("CodeView")
        self._own = None                    # 预览用：用这一份设置，不跟着全局走
        self._lang = languages.TEXT
        self._partial = False               # 文字只是文件的开头：不检查
        self._version = 0                   # 文字或语言每变一次加一：查完时已经变了的结果不要
        self._result = None                 # 最近一次检查的结果
        self._result_version = -1
        self._issues = []
        self._setting_text = False
        self._newline = "\n"
        self._too_long = False
        self._last_check_setting = None
        self._colors = theme.resolve(theme.DEFAULT_PRESET)
        self._cancel_box = [None]           # 正在跑的检查的“停下”开关（框被销毁时也要能停）
        self._applying = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # 查找条（Ctrl+F）
        self.find_bar = QtWidgets.QFrame()
        self.find_bar.setObjectName("CodeFindBar")
        fl = QtWidgets.QHBoxLayout(self.find_bar)
        fl.setContentsMargins(8, 4, 8, 4)
        self.find_box = QtWidgets.QLineEdit()
        self.find_box.setObjectName("CodeFindBox")
        self.find_box.setPlaceholderText("查找")
        self.find_case = QtWidgets.QCheckBox("区分大小写")
        self.find_case.setObjectName("CodeFindCase")
        self.find_prev_btn = QtWidgets.QPushButton("上一个（Shift+F3）")
        self.find_prev_btn.setObjectName("CodeFindPrev")
        self.find_next_btn = QtWidgets.QPushButton("下一个（F3）")
        self.find_next_btn.setObjectName("CodeFindNext")
        self.find_note = QtWidgets.QLabel("")
        self.find_note.setObjectName("CodeFindNote")
        close = QtWidgets.QPushButton("×")
        close.setObjectName("CodeFindClose")
        close.setFixedWidth(28)
        ui_theme.flag(close, "flat")
        fl.addWidget(self.find_box, 1)
        fl.addWidget(self.find_case)
        fl.addWidget(self.find_prev_btn)
        fl.addWidget(self.find_next_btn)
        fl.addWidget(self.find_note)
        fl.addWidget(close)
        self.find_bar.hide()
        lay.addWidget(self.find_bar)
        self.find_box.returnPressed.connect(lambda: self.find_next())
        self.find_box.textChanged.connect(lambda _t: self.find_note.setText(""))
        self.find_next_btn.clicked.connect(lambda: self.find_next())
        self.find_prev_btn.clicked.connect(lambda: self.find_next(backward=True))
        close.clicked.connect(self.hide_find)
        self.find_box.installEventFilter(self)

        # 编辑框
        self.editor = _Editor(self)
        self.editor.setObjectName(editor_id or "CodeEditor")
        self.editor.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        lay.addWidget(self.editor, 1)

        # 查出来的错：点一下跳到那里
        self.issue_list = QtWidgets.QListWidget()
        self.issue_list.setObjectName("CodeIssues")
        self.issue_list.setAccessibleName("语法错误")
        self.issue_list.setMaximumHeight(110)
        self.issue_list.setWordWrap(True)
        self.issue_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.issue_list.setStyleSheet(f"QListWidget {{ border:none; border-top:1px solid {ui_theme.LINE}; border-radius:0; background:white; }}"
                                      "QListWidget::item { padding:3px 10px; }")
        self.issue_list.hide()
        self.issue_list.itemClicked.connect(self._issue_clicked)
        lay.addWidget(self.issue_list)

        # 底下一条：语法检查的结果、光标在第几行第几列
        bar = QtWidgets.QFrame()
        bar.setObjectName("CodeCheckBar")
        bar.setStyleSheet(f"#CodeCheckBar {{ background:{ui_theme.SOFT}; border-top:1px solid {ui_theme.LINE}; }}")
        bl = QtWidgets.QHBoxLayout(bar)
        bl.setContentsMargins(10, 4, 10, 4)
        self.check_text = QtWidgets.QLabel("")
        self.check_text.setObjectName("CodeCheckNote")
        self.check_text.setStyleSheet("font-size:9pt;")
        self.check_text.setMinimumWidth(10)
        # 说明很长时不把整个框撑宽（C# 是 TextTrimming，超出的部分不显示）
        self.check_text.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.caret_text = QtWidgets.QLabel("")
        self.caret_text.setObjectName("CodeCaret")
        self.caret_text.setStyleSheet(f"color:{ui_theme.SUB}; font-size:8pt;")
        bl.addWidget(self.check_text, 1)
        bl.addWidget(self.caret_text)
        lay.addWidget(bar)

        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(CHECK_DELAY)
        self._timer.timeout.connect(self._start_check)

        self._hl = highlighter.Highlighter(self, self.editor.document())

        self.editor.textChanged.connect(self._text_changed)
        self.editor.document().contentsChange.connect(self._contents_change)
        self.editor.cursorPositionChanged.connect(self._caret_moved)
        box = self._cancel_box
        self.destroyed.connect(lambda *_: box[0].set() if box[0] is not None else None)

        self.set_read_only(read_only)
        k.bus.on("code-settings-changed", self._apply, owner=self)
        self._apply()
        self._caret_moved()
        self._show(None)

    # ───────────────────────── 对外 ─────────────────────────

    @property
    def editor_id(self):
        """编辑框本身的 objectName（测试用，同 C# 的 EditorId）。"""
        return self.editor.objectName()

    @editor_id.setter
    def editor_id(self, value):
        self.editor.setObjectName(value or "")

    def set_text(self, text, file_name="", language=None):
        """
        放一份文字进去：撤销记录清空、光标回到开头、按文件名（路径也行）、开头的 #!、内容认语言（language 给了就用它：语言 dict 或 id）。
        """
        text = text or ""
        lang = language if language is not None else languages.detect(file_name or "", text)
        if isinstance(lang, str):
            lang = languages.by_id(lang)
        self._lang = lang or languages.TEXT
        self._newline = "\r\n" if "\r\n" in text else "\n"
        self._too_long = _longest_line(text) > LONG_LINE
        self._highlight(new_text=True)
        self._setting_text = True
        try:
            self.editor.setPlainText(text)
        finally:
            self._setting_text = False
        self.editor.document().setModified(False)
        self.scroll_to_home()
        self._status()
        self._changed(immediate=True)

    def text(self):
        """现在的文字。放进来的文字用的是 \\r\\n 换行的，取出来也是 \\r\\n。"""
        plain = self.editor.toPlainText()
        return plain.replace("\n", "\r\n") if self._newline == "\r\n" else plain

    def set_read_only(self, value):
        self.editor.setReadOnly(bool(value))
        if value:
            # 只读时也能用键盘移动光标、选字
            self.editor.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
                                                | QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard)

    def is_read_only(self):
        return self.editor.isReadOnly()

    def is_modified(self):
        """放进文字之后改过没有（撤销回去算没改）。"""
        return self.editor.document().isModified()

    def set_modified(self, value):
        self.editor.document().setModified(bool(value))

    def language(self):
        return self._lang

    def set_language(self, lang):
        """换一种语言（语言 dict 或 id）：按它重新上色、重新检查。"""
        if isinstance(lang, str):
            lang = languages.by_id(lang)
        lang = lang or languages.TEXT
        if lang["id"] == self._lang["id"]:
            return
        self._lang = lang
        self._highlight()
        self._status()
        self._changed(immediate=True)

    def set_partial(self, value):
        """文字只是文件的开头（文件太大，没有全读出来）：不检查语法（查了会在截断的地方报假错）。要在放文字进去之前设。"""
        value = bool(value)
        if value == self._partial:
            return
        self._partial = value
        self._changed(immediate=True)

    def is_partial(self):
        return self._partial

    def issues(self):
        """现在显示着的语法错误：[{"line", "column", "message", "sure", "offset", "length"}, ...]。"""
        return list(self._issues)

    def result(self):
        """最近一次检查的结果（{"issues", "note"}）；还没查完、没有检查时是 None。"""
        return self._result if self._result_version == self._version else None

    def check_now(self, text=None):
        """
        查 text（None = 现在的文字）的结果：保存之前用，查的就是要存的那一份（同 C# CheckNowAsync，这里是直接查，最多等 checks.BUDGET 秒）。
        现在的文字已经查过就直接用那个结果。没打开检查、只显示了开头时返回空结果。
        """
        current = self.text()
        if text is None:
            text = current
        lang = self._lang
        if not self.settings()["CheckSyntax"] or lang["checker"] == "None" or self._partial:
            return issues.clean()
        if self._result_version == self._version and text == current and self._result is not None:
            return self._result
        result = checks.run(lang, text)
        if text == self.text() and lang is self._lang:
            self._result = result
            self._result_version = self._version
            self._show(result)
        return result

    def is_checking(self):
        """还有一次检查没出结果（等着打字停下来，或者正在后台查）。"""
        return self._timer.isActive() or (self._checks_enabled() and self._result_version != self._version)

    def scroll_to_home(self):
        cursor = self.editor.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cursor)
        self.editor.verticalScrollBar().setValue(0)
        self.editor.horizontalScrollBar().setValue(0)

    scroll_to_top = scroll_to_home        # 「服务器」方框里用的名字

    def focus_text(self):
        self.editor.setFocus()

    def set_preview_settings(self, settings):
        """设了这一份（dict，字段同 cfg["CodeEditor"]），就按它显示（「配色和显示」里的预览）；None = 跟着全局设置。"""
        self._own = settings
        self._apply()

    def settings(self):
        """现在用的设置（收拾过的一份拷贝）。"""
        raw = self._own if self._own is not None else model.cfg(self.k).get("CodeEditor")
        return theme.settings_of(raw)

    def colors(self):
        return dict(self._colors)

    def status(self):
        return self.editor.property("itemStatus") or ""

    def finish_highlighting(self):
        """一口气上完色（测试用）。"""
        self._hl.finish()

    def highlighting_done(self):
        return self._hl.done()

    def highlight_definition(self):
        """现在用的上色规则（xshd.Definition；没有上色时是 None）。"""
        return self._hl.definition()

    # ───────────────────────── 外观 ─────────────────────────

    def _apply(self):
        """按设置重新上色、调字号和开关。"""
        if not shiboken6.isValid(self):
            return
        s = self.settings()
        self._colors = theme.resolve(s["Theme"], s["Colors"])
        c = self._colors
        font = QtGui.QFont()
        font.setFamilies(["Consolas", "Microsoft YaHei UI"])
        font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
        font.setPixelSize(max(6, round(float(s["FontSize"]))))
        self.editor.setFont(font)
        self.editor.setTabStopDistance(QtGui.QFontMetricsF(font).horizontalAdvance(" ") * 4)
        self.editor.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.WidgetWidth if s["WordWrap"]
                                    else QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        # 盖住整个程序的样式（那里给所有输入框统一设了白底、圆角、边框）
        self.editor.setStyleSheet(
            f"QPlainTextEdit {{ background:{c['Background']}; color:{c['Text']}; border:none; border-radius:0; padding:0;"
            f" selection-background-color:{_rgba(c['Selection'], 208)}; selection-color:{c['Text']}; }}")
        self.editor.show_numbers = bool(s["LineNumbers"])
        self.editor.number_color = QtGui.QColor(c["LineNumber"])
        self.editor.current_number_color = QtGui.QColor(c["Text"])
        self.editor.gutter_color = QtGui.QColor(c["Background"])
        self.editor.update_gutter_width()
        self.editor.gutter.update()
        self._hl.set_colors(c)
        self._highlight()
        self._status()
        if s["CheckSyntax"] != self._last_check_setting:
            first = self._last_check_setting is None
            self._last_check_setting = s["CheckSyntax"]
            if not first:
                self._changed(immediate=True)
        self._extra_selections()

    def _highlight(self, new_text=False):
        """按语言选上色规则；有特别长的行就不上色。"""
        name = self._lang.get("highlight") or ""
        definition = None
        if name and not self._too_long:
            try:
                definition = xshd.get(name)
            except Exception:
                definition = None       # 上色规则坏了也不能让程序出错：不上色就是了
        if definition is not self._hl.definition():
            self._hl.set_definition(definition, rehighlight=not new_text)
        elif new_text:
            self._hl.prepare()

    def _status(self):
        """给测试看的：现在是什么语言、哪一套配色（同 C# 的 ItemStatus）。"""
        s = self.settings()
        size = s["FontSize"]
        size_text = f"{size:g}" if isinstance(size, (int, float)) else str(size)
        status = (f"lang={self._lang['id']};theme={s['Theme']};bg={self._colors['Background']};keyword={self._colors['Keyword']};"
                  f"size={size_text};wrap={'True' if s['WordWrap'] else 'False'}")
        self.editor.setProperty("itemStatus", status)
        self.editor.setAccessibleDescription(status)

    def _caret_moved(self):
        cursor = self.editor.textCursor()
        self.caret_text.setText(f"第 {cursor.blockNumber() + 1} 行，第 {cursor.positionInBlock() + 1} 列")
        self._extra_selections()
        if self.editor.show_numbers:
            self.editor.gutter.update()

    def change_font_size(self, step):
        """Ctrl + 滚轮：调字号（记下来，下次打开还是这个大小）。"""
        s = self.settings()
        size = max(8, min(40, round(float(s["FontSize"])) + step))
        if size == s["FontSize"]:
            return
        if self._own is not None:
            self._own["FontSize"] = size
            self._apply()
            self.fontSizeChanged.emit()
            return
        ce = model.cfg(self.k).setdefault("CodeEditor", {})
        ce["FontSize"] = size
        store.save(self.k)
        self.k.bus.emit("code-settings-changed")

    # ───────────────────────── 查找 ─────────────────────────

    def show_find(self):
        self.find_bar.show()
        selected = self.editor.textCursor().selectedText()
        if selected and " " not in selected:
            self.find_box.setText(selected)
        self.find_box.setFocus()
        self.find_box.selectAll()

    def hide_find(self):
        self.find_bar.hide()
        self.editor.setFocus()

    def find_next(self, backward=False):
        word = self.find_box.text()
        if not word:
            self.show_find()
            return False
        flags = QtGui.QTextDocument.FindFlag(0)
        if backward:
            flags |= QtGui.QTextDocument.FindFlag.FindBackward
        if self.find_case.isChecked():
            flags |= QtGui.QTextDocument.FindFlag.FindCaseSensitively
        if self.editor.find(word, flags):
            self.find_note.setText("")
            return True
        # 到头了：从另一头接着找
        cursor = self.editor.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.End if backward else QtGui.QTextCursor.MoveOperation.Start)
        self.editor.setTextCursor(cursor)
        if self.editor.find(word, flags):
            self.find_note.setText("")
            return True
        self.find_note.setText("没有找到")
        return False

    def eventFilter(self, obj, event):
        if obj is self.find_box and event.type() == QtCore.QEvent.Type.KeyPress:
            if event.key() == QtCore.Qt.Key.Key_Escape:
                self.hide_find()
                return True
            if event.key() == QtCore.Qt.Key.Key_F3:
                self.find_next(backward=bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier))
                return True
        return super().eventFilter(obj, event)

    # ───────────────────────── 语法检查 ─────────────────────────

    def _text_changed(self):
        if not self._setting_text:
            self._changed(immediate=False)
        self.textChanged.emit()

    def _contents_change(self, position, removed, added):
        """粘贴、打字让某一行超过了 LONG_LINE：从这时起也不上色（不然每改一下那一行都要卡一阵）。"""
        if self._setting_text or self._too_long or added == 0:
            return
        doc = self.editor.document()
        block = doc.findBlock(position)
        end = position + added
        while block.isValid() and block.position() <= end:
            if block.length() > LONG_LINE:
                self._too_long = True
                QtCore.QTimer.singleShot(0, self._after_too_long)
                return
            block = block.next()

    def _after_too_long(self):
        if shiboken6.isValid(self):
            self._highlight()
            self._show(self._result if self._result_version == self._version else None)

    def _checks_enabled(self):
        return self.settings()["CheckSyntax"] and self._lang["checker"] != "None" and not self._partial

    def _changed(self, immediate):
        self._version += 1
        self._timer.stop()
        if not self._checks_enabled():
            self._cancel_running()
            self._show(None)
            self.checked.emit()
            return
        if immediate:
            self._start_check()
        else:
            self._timer.start()

    def _cancel_running(self):
        event = self._cancel_box[0]
        if event is not None:
            event.set()
        self._cancel_box[0] = None

    def _start_check(self):
        v = self._version
        text = self.text()
        lang = self._lang
        if not self._checks_enabled():
            self._show(None)
            self.checked.emit()
            return
        self._cancel_running()
        event = threading.Event()
        self._cancel_box[0] = event
        if len(text) > 300_000:
            self._set_note("正在检查语法…", ui_theme.SUB)
        k = self.k
        slots = k.runtime.setdefault("code_check_slots", threading.BoundedSemaphore(3))

        def work():
            if not slots.acquire(blocking=False):
                result = issues.skipped("前面的检查还没结束，这次先不检查语法")
            else:
                try:
                    result = checks.run(lang, text, event=event)
                finally:
                    slots.release()
            k.ui(lambda: self._check_done(v, event, result))

        threading.Thread(target=work, name="code-check", daemon=True).start()

    def _check_done(self, v, event, result):
        if not shiboken6.isValid(self) or event.is_set() or v != self._version:
            return
        self._cancel_box[0] = None
        self._result = result
        self._result_version = v
        self._show(result)
        self.checked.emit()

    def _set_note(self, text, color):
        self.check_text.setText(text)
        self.check_text.setStyleSheet(f"font-size:9pt; color:{color};")

    def _show(self, result):
        """把结果画出来、列出来。result 为 None：没有检查。"""
        found = list(result["issues"]) if result else []
        self._issues = found
        self._extra_selections()
        self.issue_list.clear()
        for issue in found:
            item = QtWidgets.QListWidgetItem(issues.describe(issue))
            item.setToolTip("点一下跳到这里")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, issue)
            self.issue_list.addItem(item)
        if found:
            # 高度跟着条数走，最多 110（同 C# 的 MaxHeight）
            rows = sum(max(self.issue_list.sizeHintForRow(r), 18) for r in range(min(len(found), 6)))
            self.issue_list.setFixedHeight(min(110, rows + 2 * self.issue_list.frameWidth() + 4))
        self.issue_list.setVisible(bool(found))
        note = self._summary(result, found)
        if self._too_long and self._lang.get("highlight"):
            note += "（有特别长的行，没有上色）"
        self._set_note(note, ui_theme.DANGER if found else ui_theme.SUB)
        self.check_text.setToolTip("" if self._lang["checker"] == "None" or languages.exact(self._lang)
                                   else "这种语言没有完整的语法解析，只查括号、引号、缩进、配对的关键字这些最常见的错，查到的是第一处。")

    def _summary(self, result, found):
        lang = self._lang
        name = lang["name"]
        if lang["checker"] == "None":
            return "纯文字：不检查语法" if lang["id"] == "text" else f"{name}：这种文件不检查语法"
        if self._partial:
            return f"{name}：文件太大，只显示了开头，没有检查语法"
        if not self.settings()["CheckSyntax"]:
            return f"{name}：没有检查语法（在「配色和显示」里可以打开）"
        if result is None:
            return name
        if not found:
            if result.get("note"):
                return f"{name}：{result['note']}"
            return f"✔ {name}：没有发现语法错误" if languages.exact(lang) else f"✔ {name}：没有发现常见的语法错误（括号、引号、缩进这类）"
        count = f" {len(found)} 处" if len(found) > 1 else ""
        # 一定有错的才说“有错”；按括号、缩进推断的只说“可能有错”
        return f"✖ {name}：有语法错误{count}" if any(x["sure"] for x in found) else f"⚠ {name}：可能有语法错误{count}"

    def _issue_range(self, issue):
        """一处错在编辑框里的位置（Qt 的位置）和长度。"""
        doc = self.editor.document()
        block = doc.findBlockByNumber(max(0, issue["line"] - 1))
        if not block.isValid():
            block = doc.lastBlock()
        line = block.text()
        col = max(0, min(issue["column"] - 1, len(line)))
        start = _utf16(line, col)
        end = _utf16(line, min(len(line), col + max(1, issue["length"])))
        return block.position() + start, max(0, end - start), block

    def _extra_selections(self):
        """当前行的底色、出错那一行的淡红、出错地方的红色波浪线。"""
        selections = []
        c = self._colors
        if self.settings()["HighlightLine"]:
            sel = QtWidgets.QTextEdit.ExtraSelection()
            sel.format.setBackground(QtGui.QColor(c["CurrentLine"]))
            sel.format.setProperty(QtGui.QTextFormat.Property.FullWidthSelection, True)
            sel.cursor = self.editor.textCursor()
            sel.cursor.clearSelection()
            selections.append(sel)
        error = QtGui.QColor(c["Error"])
        tint = QtGui.QColor(error)
        tint.setAlpha(0x24)
        for issue in self._issues[:200]:
            pos, length, block = self._issue_range(issue)
            line_sel = QtWidgets.QTextEdit.ExtraSelection()
            line_sel.format.setBackground(tint)
            line_sel.format.setProperty(QtGui.QTextFormat.Property.FullWidthSelection, True)
            line_sel.cursor = QtGui.QTextCursor(block)
            selections.append(line_sel)
            if length > 0:
                wave = QtWidgets.QTextEdit.ExtraSelection()
                wave.format.setUnderlineStyle(QtGui.QTextCharFormat.UnderlineStyle.WaveUnderline)
                wave.format.setUnderlineColor(error)
                cursor = QtGui.QTextCursor(self.editor.document())
                cursor.setPosition(pos)
                cursor.setPosition(pos + length, QtGui.QTextCursor.MoveMode.KeepAnchor)
                wave.cursor = cursor
                selections.append(wave)
        self.editor.setExtraSelections(selections)

    def _issue_clicked(self, item):
        issue = item.data(QtCore.Qt.ItemDataRole.UserRole)
        if not issue:
            return
        self.jump_to(issue)
        self.issue_list.clearSelection()

    def jump_to(self, issue):
        """把光标放到这一处错上（选中它），滚过去。"""
        pos, length, _ = self._issue_range(issue)
        cursor = self.editor.textCursor()
        cursor.setPosition(pos)
        cursor.setPosition(pos + length, QtGui.QTextCursor.MoveMode.KeepAnchor)
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()
        self.editor.setFocus()

    def show_issue_tip(self, event):
        """鼠标停在出错的那一行上：说一下错在哪。"""
        cursor = self.editor.cursorForPosition(event.pos())
        line = cursor.blockNumber() + 1
        for issue in self._issues:
            if issue["line"] == line:
                QtWidgets.QToolTip.showText(event.globalPos(), ("语法错误：" if issue["sure"] else "可能有错：") + issue["message"],
                                            self.editor.viewport())
                return
        QtWidgets.QToolTip.hideText()
