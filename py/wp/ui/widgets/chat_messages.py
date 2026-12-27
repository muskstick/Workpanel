"""
聊天方框里的消息列表（和 C# 版 ChatWidget 里的 ItemsControl 一样的样子）：

- 我自己说的话：靠右，蓝色气泡；上级交下来的任务：靠左，淡黄色，上面写「上级「某某」交给它的任务」；
- AI 的回答：靠左，白色气泡，上面是它的名字；回答上方可以有“思考过程”（只在「显示思考」打开时出现，
  生成时展开、开始回答后收起，点标题可以再展开 / 收起）；
- “它做了什么”（tool）：一行灰色小字；出错的消息：红字；
- 用户附上的文件、图片（消息的 Attachments，见 wp.agents.attachments）：图片显示成小图，文件显示成一行名字，点一下用系统默认的程序打开。

会话可能很长：只画最后 PAGE 条，最上面有「显示更早的 N 条」；新消息只往后追加，流式输出只改那一条，
不会每次都整个重画。停在底部时跟着新内容滚动；用户往上翻了就不打扰。
"""
import importlib
import os

from PySide6 import QtCore, QtGui, QtWidgets

from wp.agents import usage
from wp.core import model
from wp.ui import theme

PAGE = 30           # 一开始画最后这么多条；点「显示更早的」每次多画这么多（第一次打开栏目时少画一些，快一点）
KEEP = 400          # 一直在底部跟着看时，画着的超过这么多条就把最上面的收掉（还能点「显示更早的」找回来）
BUBBLE_MAX = 760
THUMB_W, THUMB_H = 220, 160     # 会话里图片附件的小图最大这么大

# 整个消息列表的样式（一次设在列表上，比每个气泡各设一份快得多）
STYLE = f"""
#Who {{ color:{theme.SUB}; font-size:8pt; margin-left:4px; background:transparent; }}
#ThinkToggle {{ border:none; background:transparent; color:{theme.SUB}; font-size:9pt; text-align:left; padding:0; }}
#ThinkTxt {{ color:{theme.SUB}; font-size:9pt; border-left:2px solid {theme.LINE}; padding-left:10px; margin:4px 0 4px 6px; background:transparent; }}
#Bubble {{ border-radius:10px; background:{theme.CARD}; border:1px solid {theme.LINE}; }}
#Bubble[kind="mine"] {{ background:{theme.ACCENT}; border:1px solid {theme.ACCENT}; }}
#Bubble[kind="withdrawn"] {{ background:{theme.SOFT}; border:1px dashed {theme.LINE}; }}
#Bubble[kind="boss"] {{ background:#FFF7E3; border:1px solid #EFD9A7; }}
#Bubble[kind="tool"] {{ background:transparent; border:none; border-radius:0; }}
#Txt {{ color:{theme.TEXT}; font-size:10pt; background:transparent; }}
#Txt[kind="mine"] {{ color:white; }}
#Txt[kind="withdrawn"] {{ color:{theme.SUB}; }}
#Txt[kind="tool"] {{ color:{theme.SUB}; font-size:9pt; }}
#Txt[err="true"] {{ color:{theme.DANGER}; }}
#Empty {{ color:{theme.SUB}; }}
#AttachFile {{ border:none; background:transparent; text-align:left; padding:0; color:{theme.ACCENT}; font-size:9pt; }}
#AttachFile[kind="mine"] {{ color:white; text-decoration:underline; }}
#AttachThumb {{ border:1px solid {theme.LINE}; border-radius:4px; background:white; }}
"""


def open_attachment(k, att):
    """点了会话里的附件：用系统默认的程序打开（复制过来的那份；只发位置的就是原来那个文件）。测试时交给 open_hook。"""
    path = att.get("Path") or att.get("Source") or ""
    arch_panel = importlib.import_module("wp.ui.widgets.arch_panel")
    arch_panel.open_target(k, "file", path)


class Thumb(QtWidgets.QLabel):
    """一张图片附件的小图，点一下打开原图。"""

    def __init__(self, k, att, pix):
        super().__init__()
        self.k, self.att = k, att
        self.setObjectName("AttachThumb")
        self.setPixmap(pix)
        self.setFixedSize(pix.size() + QtCore.QSize(2, 2))
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{att.get('Name')}\n点一下打开原图")
        self.setAccessibleName("图片附件 " + (att.get("Name") or ""))

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            open_attachment(self.k, self.att)


def attachments_view(k, atts, kind):
    """一条消息下面的附件：图片排成一行小图，文件一个一行。"""
    box = QtWidgets.QWidget()
    box.setObjectName("Attachments")
    box.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
    lay = QtWidgets.QVBoxLayout(box)
    lay.setContentsMargins(0, 2, 0, 0)
    lay.setSpacing(3)
    thumbs = QtWidgets.QHBoxLayout()
    thumbs.setSpacing(6)
    attaching = importlib.import_module("wp.agents.attachments")
    for a in atts:
        if not isinstance(a, dict):
            continue
        path = a.get("Path") or ""
        if a.get("Kind") == "image" and os.path.isfile(path):
            pix = QtGui.QPixmap(path)
            if not pix.isNull():
                if pix.width() > THUMB_W or pix.height() > THUMB_H:
                    pix = pix.scaled(THUMB_W, THUMB_H, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                     QtCore.Qt.TransformationMode.SmoothTransformation)
                thumbs.addWidget(Thumb(k, a, pix))
                continue
        b = QtWidgets.QPushButton(attaching.label(a) + ("" if os.path.exists(path or a.get("Source") or "") else "（文件找不到了）"))
        b.setObjectName("AttachFile")
        b.setProperty("kind", kind)
        b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        b.setToolTip((a.get("Source") or path) + "\n点一下打开")
        b.clicked.connect(lambda _=False, a=a: open_attachment(k, a))
        lay.addWidget(b, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
    if thumbs.count():
        thumbs.addStretch(1)
        lay.insertLayout(0, thumbs)
    return box



class WrapLabel(QtWidgets.QLabel):
    """
    自动换行的一段字。宽度按文字本身来（最宽 CAP，放不下再换行）——QLabel 自己会挑一个很窄的宽度，
    短短一句话也折成好几行，气泡看起来又窄又高。
    """
    CAP = 700

    def __init__(self):
        super().__init__()
        self._hint = None
        self._raw = ""              # 原文（排版前的字）
        self.setWordWrap(True)
        self.setTextFormat(QtCore.Qt.TextFormat.PlainText)

    def raw(self):
        return self._raw

    def set_text(self, text):
        """照原样显示（你自己说的话、操作记录、出错信息）。"""
        if text != self._raw or self.textFormat() != QtCore.Qt.TextFormat.PlainText:
            self._raw = text
            self._hint = None
            self.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self.setText(text)
            self.updateGeometry()

    def set_markdown(self, text, base=None):
        """
        AI 写的字：有 Markdown 写法（**粗体**、# 标题、列表、表格、代码块、![说明](图片路径)……）就按样式显示，
        不再露出符号；没有的话和 set_text 一样照原样显示。流式输出时每来一段都会调用，原文没变就什么都不做。
        base：图片写的是相对路径时从这个文件夹找（这位 AI 的工作目录）。
        """
        md = importlib.import_module("wp.ui.widgets.chat_markdown")
        rich = md.has_markup(text)
        fmt = QtCore.Qt.TextFormat.RichText if rich else QtCore.Qt.TextFormat.PlainText
        if text == self._raw and self.textFormat() == fmt and base == getattr(self, "_base", None):
            return
        self._raw = text
        self._base = base
        self._hint = None
        self.setTextFormat(fmt)
        self.setText(md.to_html(text, base) if rich else text)
        self.updateGeometry()

    def changeEvent(self, e):
        if e.type() in (QtCore.QEvent.Type.FontChange, QtCore.QEvent.Type.StyleChange):
            self._hint = None
        super().changeEvent(e)

    def _natural(self):
        text = self.text()
        if not text:
            return 0
        if len(self._raw or text) > 600:    # 这么长，肯定要占满最宽
            return self.CAP
        if self.textFormat() == QtCore.Qt.TextFormat.RichText:
            # 排过版的：按排好的样子量（表格、代码块、标题的字号都算进去）
            doc = QtGui.QTextDocument()
            doc.setDefaultFont(self.font())
            doc.setHtml(text)
            doc.setTextWidth(self.CAP)
            return min(self.CAP, int(doc.idealWidth()) + 6)
        r = self.fontMetrics().boundingRect(QtCore.QRect(0, 0, self.CAP, 1 << 24), int(QtCore.Qt.TextFlag.TextWordWrap), text)
        return min(self.CAP, r.width() + 4)

    def sizeHint(self):
        if self._hint is None:
            m = self.contentsMargins()
            self._hint = self._natural() + m.left() + m.right()
        w = self._hint
        return QtCore.QSize(w, self.heightForWidth(w) if w else 0)


def _style_key(msg):
    role = msg.get("Role") or "user"
    mine = role == "user" and not (msg.get("From") or "")
    return role, mine


class Bubble(QtWidgets.QWidget):
    """一条消息。"""

    def __init__(self, owner, msg, parent):
        super().__init__(parent)        # 一开始就有父部件：后面 setVisible 不会弹出单独的窗口
        self.owner = owner
        self.msg = msg
        self.key = _style_key(msg)
        role, mine = self.key
        tool = role == "tool"
        self.setObjectName("Message")
        self.setProperty("role", role)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 1 if tool else 6, 0, 1 if tool else 6)
        row.setSpacing(0)
        col = QtWidgets.QWidget()
        col.setMaximumWidth(BUBBLE_MAX)
        cl = QtWidgets.QVBoxLayout(col)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        self.who = QtWidgets.QLabel()
        self.who.setObjectName("Who")
        cl.addWidget(self.who)
        self.frame = QtWidgets.QFrame()
        self.frame.setObjectName("Bubble")
        self.frame.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        fl = QtWidgets.QVBoxLayout(self.frame)
        if tool:
            fl.setContentsMargins(5, 1, 5, 1)
        else:
            fl.setContentsMargins(13, 10, 13, 10)
        fl.setSpacing(4)
        # 思考过程：标题可以点，下面是内容（左边一条竖线）
        self.think_btn = QtWidgets.QPushButton()
        self.think_btn.setObjectName("ThinkToggle")
        self.think_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.think_btn.clicked.connect(self._toggle_think)
        fl.addWidget(self.think_btn)
        self.think = WrapLabel()
        self.think.setObjectName("ThinkTxt")
        self.think.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        fl.addWidget(self.think)
        self.text = WrapLabel()
        self.text.setObjectName("Txt")
        self.text.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse |
                                          QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard |
                                          QtCore.Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.text.setOpenExternalLinks(True)        # AI 回答里的 [文字](https://…) 链接：点了用浏览器打开；![说明](图片) 的小图：点了用看图程序打开原图
        self.text.setCursor(QtCore.Qt.CursorShape.IBeamCursor)
        fl.addWidget(self.text)
        # 用户附上的文件、图片（附件发出去就不会再变，只做一次）
        atts = msg.get("Attachments") if role == "user" else None
        self.atts = None
        if atts:
            self.atts = attachments_view(owner.k, atts, "mine" if mine else "boss")
            fl.addWidget(self.atts)
        cl.addWidget(self.frame)
        if mine:
            # 你自己说的话：右键可以复制；它还没收到（或还没开始回应）时可以撤回
            for w in (self.frame, self.text):
                w.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
                w.customContextMenuRequested.connect(lambda pos, w=w: self._menu(w.mapToGlobal(pos)))
            row.addStretch(1)
            row.addWidget(col)
        else:
            row.addWidget(col)
            row.addStretch(1)
        self._shown = None
        self._colors = None
        self.refresh()

    def _menu(self, where):
        """右键菜单：复制；它在干活时还可以撤回（还没交给它的插话、它还没开始回应的那句话）。"""
        k, agent, m = self.owner.k, self.owner.agent, self.msg
        menu = QtWidgets.QMenu(self)
        menu.setObjectName("BubbleMenu")
        copy = menu.addAction("复制")
        copy.triggered.connect(lambda: QtWidgets.QApplication.clipboard().setText(m.get("Content") or ""))
        aid = (agent or {}).get("Id")
        runner = importlib.import_module("wp.agents.runner")
        if aid and model.is_busy(k, aid) and not m.get("Withdrawn"):
            ok, why = runner.can_withdraw(k, aid, m)
            act = menu.addAction("撤回这句话（" + why.rstrip("。") + "）" if ok else "撤回不了：" + why)
            act.setObjectName("WithdrawAction")
            act.setEnabled(ok)
            act.triggered.connect(lambda: self.withdraw())
        self.owner.last_menu = menu         # 测试用：看菜单里有什么
        menu.popup(where)
        return menu

    def withdraw(self):
        """撤回这句话：成功的话文字放回输入框（没在打字时），可以改了再发。"""
        k, agent, m = self.owner.k, self.owner.agent, self.msg
        runner = importlib.import_module("wp.agents.runner")
        ok, why = runner.withdraw(k, (agent or {}).get("Id"), m)
        if ok:
            k.bus.emit("message-withdrawn", (agent or {}).get("Id"), m.get("Content") or "", list(m.get("Attachments") or []))
        self.refresh()
        return ok, why

    def _toggle_think(self):
        opened = self.owner.think_open(self.msg)
        self.owner.opened[id(self.msg)] = not opened
        self.refresh()

    def refresh(self):
        """按消息现在的内容更新（没变的部分不动，流式输出时每次只改文字）。"""
        m = self.msg
        role, mine = self.key
        content = m.get("Content") or ""
        thinking = m.get("Thinking") or ""
        show_thinking = bool(thinking) and bool(model.cfg(self.owner.k).get("ShowThinking", True))
        error = bool(m.get("IsError"))
        kind = ("tool" if role == "tool" else ("withdrawn" if m.get("Withdrawn") else "mine") if mine
                else "boss" if role == "user" else "ai")
        colors = (kind, error)
        if colors != self._colors:
            # 样式写在整个列表的样式表里（STYLE），这里只换标记（一条一条地设样式表太慢）。要在显示之前设好
            self._colors = colors
            for w in (self.frame, self.text):
                w.setProperty("kind", kind)
            self.text.setProperty("err", "true" if error else "false")
            for w in (self.frame, self.text):
                if w.testAttribute(QtCore.Qt.WidgetAttribute.WA_WState_Polished):     # 已经按旧的标记上过样式了
                    w.style().unpolish(w)
                    w.style().polish(w)
        sender = m.get("From") or ""
        who = "已撤回，它没有收到" if mine and m.get("Withdrawn") else "" if role == "tool" or mine else (
            (f"「{sender}」找它商量" if m.get("Peer") else f"上级「{sender}」交给它的任务"
             + (f" · 这件事的思考程度：{model.effort_label(m['Effort'])}" if m.get("Effort") else "")
             + (f" · 最多用 {m['MaxSteps']} 次工具" if m.get("MaxSteps") else "")
             + (f" · 之前的内容：{'只带摘要' if m['History'] == 'summary' else '不带'}" if m.get("History") in ("summary", "none") else "")
             + (f" · {_compact_text(m['CompactAt'])}" if isinstance(m.get("CompactAt"), int) else "")) if role == "user" else (m.get("AiName") or ""))
        if role == "assistant" and m.get("Usage"):          # 这一轮真实用了多少（对方报的，见 wp.agents.usage）
            who = (who + " · " if who else "") + "这一轮用量：" + usage.label(m["Usage"])
        opened = show_thinking and self.owner.think_open(m)
        shown = (content, thinking if opened else "", show_thinking, opened, who)
        if shown != self._shown:
            self._shown = shown
            # AI 写的字（回答、上级 / 同事交下来的话）按 Markdown 排版；你自己说的话、操作记录、出错信息照原样
            if kind in ("ai", "boss") and not error:
                wd = ((self.owner.agent or {}).get("WorkDir") or "").strip()
                self.text.set_markdown(content, os.path.abspath(wd) if wd and os.path.isdir(wd) else None)
            else:
                self.text.set_text(content)
            self.text.setVisible(bool(content))
            self.think_btn.setVisible(show_thinking)
            self.think_btn.setText(("▾ " if opened else "▸ ") + "思考过程")
            self.think.setVisible(opened)
            if opened:
                self.think.set_markdown(thinking)
            self.who.setText(who)
            self.who.setVisible(bool(who))
            # 既没有正文、思考过程也不显示，也没有附件：整条不显示，免得留一个空气泡
            self.setVisible(bool(content) or show_thinking or self.atts is not None)
            self.setToolTip(_time_tip(m))


def _compact_text(value):
    from wp.agents import context
    return context.compact_text(value)


def _time_tip(m):
    t = model.parse_time(m.get("Time"))
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""


class MessageList(QtWidgets.QWidget):
    """一个主体的会话。set_agent 换主体；sync 在消息多了 / 少了时调用；update_message 在某一条内容变了时调用。"""

    def __init__(self, k):
        super().__init__()
        self.k = k
        self.agent = None
        self.items = []             # 画着的气泡，和 agent["Messages"][first:] 一一对应
        self.first = 0
        self.by_id = {}
        self.opened = {}            # 用户点过“思考过程”的：{id(消息): 展开吗}
        self.follow = True
        self._adjusting = False
        self.setObjectName("MessageList")
        self.setStyleSheet(STYLE)
        self.stack = QtWidgets.QStackedLayout(self)
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QtWidgets.QWidget()
        inner.setObjectName("List")
        self.lay = QtWidgets.QVBoxLayout(inner)
        self.lay.setContentsMargins(0, 0, 10, 0)
        self.lay.setSpacing(0)
        self.more = QtWidgets.QPushButton()
        self.more.setObjectName("MoreBtn")
        theme.flag(self.more, "flat")
        self.more.clicked.connect(self.load_earlier)
        self.lay.addWidget(self.more, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        self.lay.addStretch(1)
        self.scroll.setWidget(inner)
        self.stack.addWidget(self.scroll)
        self.empty = QtWidgets.QLabel()
        self.empty.setObjectName("Empty")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(self.empty)
        bar = self.scroll.verticalScrollBar()
        bar.rangeChanged.connect(self._range_changed)
        bar.valueChanged.connect(self._value_changed)

    # ── 滚动：停在底部时跟着新内容走 ──

    def _range_changed(self, _lo, hi):
        if self.follow:
            self._adjusting = True
            self.scroll.verticalScrollBar().setValue(hi)
            self._adjusting = False

    def _value_changed(self, value):
        if not self._adjusting:
            bar = self.scroll.verticalScrollBar()
            self.follow = value >= bar.maximum() - 30

    def to_end(self):
        self.follow = True
        bar = self.scroll.verticalScrollBar()
        self._adjusting = True
        bar.setValue(bar.maximum())
        self._adjusting = False

    # ── 消息 ──

    def think_open(self, msg):
        """思考过程展开吗：用户点过就听用户的；没点过的，还在生成、还没开始回答时展开。"""
        key = id(msg)
        if key in self.opened:
            return self.opened[key]
        return not (msg.get("Content") or "") and self.agent is not None and model.is_busy(self.k, self.agent.get("Id"))

    def messages(self):
        return (self.agent or {}).get("Messages") or []

    def set_agent(self, agent, empty_text=""):
        self.agent = agent
        self.opened = {}
        self._clear()
        msgs = self.messages()
        self.first = max(0, len(msgs) - PAGE)
        self._append(msgs[self.first:])
        self.empty.setText(empty_text)
        self._after()
        self.to_end()

    def set_empty_text(self, text):
        if self.empty.text() != text:
            self.empty.setText(text)

    def _clear(self):
        for b in self.items:
            b.setParent(None)
            b.deleteLater()
        self.items = []
        self.by_id = {}

    def _make(self, msg):
        b = Bubble(self, msg, self.scroll.widget())
        self.by_id[id(msg)] = b
        return b

    def _append(self, msgs):
        for m in msgs:
            b = self._make(m)
            self.lay.insertWidget(self.lay.count() - 1, b)      # 最后一项是撑开的空白
            self.items.append(b)

    def _after(self):
        msgs = self.messages()
        self.stack.setCurrentWidget(self.empty if not msgs else self.scroll)
        self.more.setVisible(self.first > 0)
        self.more.setText(f"显示更早的 {min(PAGE, self.first)} 条（前面还有 {self.first} 条）")

    def sync(self):
        """会话多了 / 少了消息：新的接在后面；对不上了（被清空、被换掉）就重画。"""
        msgs = self.messages()
        n = len(self.items)
        same = self.first + n <= len(msgs) and all(self.items[i].msg is msgs[self.first + i] for i in range(n))
        if same:
            self._append(msgs[self.first + n:])
        else:
            self._clear()
            self.first = max(0, len(msgs) - max(PAGE, n))
            self._append(msgs[self.first:])
        stale = []
        for b in self.items:
            if b.key != _style_key(b.msg):
                stale.append(b)
            else:
                b.refresh()
        for b in stale:              # 角色变了（很少见）：这一条换一个新气泡
            i = self.lay.indexOf(b)
            nb = self._make(b.msg)
            self.lay.insertWidget(i, nb)
            self.items[self.items.index(b)] = nb
            b.setParent(None)
            b.deleteLater()
        if self.follow and len(self.items) > KEEP:
            drop = len(self.items) - (KEEP - 100)
            for b in self.items[:drop]:
                self.by_id.pop(id(b.msg), None)
                b.setParent(None)
                b.deleteLater()
            self.items = self.items[drop:]
            self.first += drop
        self._after()

    def update_message(self, msg):
        """正在生成的那条内容变了：只改那一条。还没画出来（刚加上）就当作消息多了。"""
        b = self.by_id.get(id(msg))
        if b is not None and b.msg is msg:
            b.refresh()
        else:
            self.sync()

    def refresh_all(self):
        for b in self.items:
            b.refresh()

    def load_earlier(self):
        if self.first <= 0:
            return
        msgs = self.messages()
        start = max(0, self.first - PAGE)
        bar = self.scroll.verticalScrollBar()
        from_bottom = bar.maximum() - bar.value()
        self.follow = False
        new = [self._make(m) for m in msgs[start:self.first]]
        for i, b in enumerate(new):
            self.lay.insertWidget(1 + i, b)          # 第 0 项是「显示更早的」按钮
        self.items = new + self.items
        self.first = start
        self._after()

        def keep_place():
            self._adjusting = True
            bar.setValue(max(0, bar.maximum() - from_bottom))
            self._adjusting = False
        QtCore.QTimer.singleShot(0, keep_place)
