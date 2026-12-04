"""
把 xshd 的上色结果交给 Qt 的 QSyntaxHighlighter（每一行结束时还开着的 Span 记成这一行的“状态”编号）。

大文件不能一口气上完色（Python 一行要 0.1 毫秒左右，几万行就是几秒，界面会卡住）：
每一轮上色最多用 BUDGET 秒，超过了就先停在那里（后面的行先不上色），界面空闲时再接着往下上——
和 AvalonEdit 只给看得见的行上色是一个意思。测试或者确实需要时可以调用 finish() 一口气上完。
"""
import time

from PySide6 import QtCore, QtGui

from wp.code import xshd

BUDGET = 0.04           # 每一轮最多上色这么多秒
NOT_YET = -2            # 还没上色的行的状态


class Highlighter(QtGui.QSyntaxHighlighter):
    def __init__(self, parent, document=None):
        super().__init__(parent)
        self._def = None
        self._colors = {}
        self._formats = {}
        self._stacks = [()]          # 状态编号 → 还开着的 Span
        self._ids = {(): 0}
        self.limit = 1 << 30         # 行号超过这个的先不上色
        self._pass_start = 0.0
        self._pass_last = 0.0
        self._unlimited = False
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self._step)
        if document is not None:
            self.setDocument(document)

    # ───── 设置 ─────

    def set_definition(self, definition, rehighlight=True):
        """换一种语言的规则（None = 不上色）。rehighlight=False：马上要换文字了，不用把现在的文字重新上一遍色。"""
        self._def = definition
        self._stacks = [()]
        self._ids = {(): 0}
        if rehighlight:
            self.restart()
        else:
            self.prepare()

    def prepare(self):
        """马上要换一份文字：下一轮从头开始算时间，行数不设限。"""
        self.limit = 1 << 30
        self._pass_last = 0.0

    def definition(self):
        return self._def

    def set_colors(self, colors):
        """换配色：colors 是 {类: "#RRGGBB"}。"""
        if colors == self._colors:
            return
        self._colors = dict(colors)
        self._formats = {}
        self.restart()

    def restart(self):
        """从头重新上色（先上一轮，剩下的空闲时接着上）。"""
        self.limit = 1 << 30
        self._pass_start = time.monotonic()
        self._pass_last = self._pass_start
        if self.document() is not None:
            self.rehighlight()
            self._schedule()

    def finish(self):
        """一口气把所有的行上完色（测试用，或者要马上看全的时候）。"""
        if self.document() is None:
            return
        self._unlimited = True
        try:
            self._timer.stop()
            self.limit = 1 << 30
            self.rehighlight()
        finally:
            self._unlimited = False

    def done(self):
        """所有的行都已经上过色了。"""
        doc = self.document()
        return doc is None or self._def is None or self.limit >= doc.blockCount() - 1

    # ───── 上色 ─────

    def _format(self, style):
        fmt = self._formats.get(style)
        if fmt is None:
            fmt = QtGui.QTextCharFormat()
            color = self._colors.get(style[0]) or self._colors.get("Text")
            if color:
                fmt.setForeground(QtGui.QColor(color))
            if style[1] is not None:
                fmt.setFontWeight(QtGui.QFont.Weight.Bold if style[1] else QtGui.QFont.Weight.Normal)
            if style[2] is not None:
                fmt.setFontItalic(bool(style[2]))
            self._formats[style] = fmt
        return fmt

    def _intern(self, stack):
        sid = self._ids.get(stack)
        if sid is None:
            sid = len(self._stacks)
            self._stacks.append(stack)
            self._ids[stack] = sid
        return sid

    def highlightBlock(self, text):
        if self._def is None:
            return
        now = time.monotonic()
        if now - self._pass_last > 0.02:
            self._pass_start = now          # 中间隔了一会儿：是新的一轮
        self._pass_last = now
        number = self.currentBlock().blockNumber()
        if not self._unlimited and number > self.limit:
            self.setCurrentBlockState(NOT_YET)
            return
        if not self._unlimited and now - self._pass_start > BUDGET and number > 0:
            # 这一轮用的时间够了：从这一行起先不上色，空闲时接着上
            self.limit = number - 1
            self.setCurrentBlockState(NOT_YET)
            self._schedule()
            return
        prev = self.previousBlockState()
        stack = self._stacks[prev] if 0 <= prev < len(self._stacks) else ()
        try:
            sections, stack = xshd.highlight_line(self._def, text, stack)
        except Exception:
            sections = []       # 规则出了意外：这一行不上色，不能让程序出错
        if sections:
            if text.isascii() or len(text.encode("utf-16-le", "surrogatepass")) == 2 * len(text):
                for a, b, style in sections:
                    self.setFormat(a, b - a, self._format(style))
            else:
                # 有 emoji 这类占两个 UTF-16 单位的字：位置换算一下
                pos = [0]
                for ch in text:
                    pos.append(pos[-1] + (2 if ord(ch) > 0xFFFF else 1))
                for a, b, style in sections:
                    self.setFormat(pos[a], pos[b] - pos[a], self._format(style))
        self.setCurrentBlockState(self._intern(stack))

    def _schedule(self):
        if not self._timer.isActive():
            self._timer.start()

    def _step(self):
        doc = self.document()
        if doc is None or self._def is None:
            return
        count = doc.blockCount()
        if self.limit >= count - 1:
            return
        start = self.limit + 1
        self.limit = 1 << 30
        self._pass_start = time.monotonic()
        self._pass_last = self._pass_start
        block = doc.findBlockByNumber(start)
        if block.isValid():
            self.rehighlightBlock(block)
        if self.limit < doc.blockCount() - 1:
            self._schedule()
