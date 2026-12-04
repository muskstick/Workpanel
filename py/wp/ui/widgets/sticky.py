"""
时间便签：上面是当前时间，下面是一条条可以带提醒时间的便签（和 C# 版 StickyView 一样）。

便签存在方框的 Stickies 里：{"Text", "Due"（提醒时间，可为空）, "Done", "Created"}。
方框自己带一个每秒走一次的时钟（跟着方框一起销毁）：刷新时间，到点且没勾掉的便签高亮。
parse_time 也给「定时任务」方框用（同一套时间写法）。
"""
import datetime
import re

from PySide6 import QtCore, QtWidgets

from wp.core import model
from wp.ui import theme

WEEKDAYS = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


# ───────────────────────── 时间的写法 ─────────────────────────

def parse_time(text, now=None):
    """
    读用户写的时间：15:30、9点05、明天 9:00、后天 8:00、11-27 14:00、2026-11-27 14:00、11月27日 14:00。
    读不懂返回 None（和 C# 版 StickyView.ParseTime 一样）。
    """
    now = now or datetime.datetime.now()
    t = (text or "").strip().replace("：", ":").replace("点", ":").replace("分", "")
    if t.endswith(":"):
        t += "00"
    day = now.date()
    has_day = False
    for word, offset in (("今天", 0), ("明天", 1), ("后天", 2)):
        if t.startswith(word):
            day = day + datetime.timedelta(days=offset)
            t = t[len(word):].strip()
            has_day = True
            break

    # 只有钟点：15:30 / 9:05
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            return datetime.datetime.combine(day, datetime.time(h, mi))
        return None
    if has_day:
        return None

    # 带日期：11-27 14:00 / 2026-11-27 14:00 / 11月27日 14:00
    patterns = [
        r"(?:(\d{4})[-/])?(\d{1,2})[-/](\d{1,2})\s+(\d{1,2}):(\d{2})",
        r"(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d{2})",
        r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})",
    ]
    for i, pattern in enumerate(patterns):
        m = re.fullmatch(pattern, t)
        if not m:
            continue
        parts = m.groups()
        if i == 1:
            parts = (None,) + parts
        year, month, dd, h, mi = parts
        try:
            return datetime.datetime(int(year) if year else now.year, int(month), int(dd), int(h), int(mi))
        except ValueError:
            return None
    return None


def due_text(due, today=None):
    """便签上显示的提醒时间：今天 15:30、明天 9:00、11-27 14:00。"""
    if due is None:
        return ""
    today = today or datetime.date.today()
    days = (due.date() - today).days
    day = {0: "今天", 1: "明天", 2: "后天", -1: "昨天"}.get(days, f"{due.month}-{due.day}")
    return f"{day} {due:%H:%M}"


def insert(notes, note):
    """有时间的排前面并按时间先后，没时间的跟在后面。"""
    due = model.parse_time(note.get("Due"))
    index = len(notes)
    if due is not None:
        index = 0
        while index < len(notes):
            other = model.parse_time(notes[index].get("Due"))
            if other is None or other > due:
                break
            index += 1
    notes.insert(index, note)


# ───────────────────────── 方框 ─────────────────────────

class _Row(QtWidgets.QFrame):
    """一条便签：勾选框、提醒时间、内容（可以直接改）、删除。"""

    def __init__(self, view, note):
        super().__init__()
        self.view = view
        self.note = note
        self.setObjectName("StickyItem")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 4, 4)
        lay.setSpacing(6)
        self.check = QtWidgets.QCheckBox()
        self.check.setObjectName("StickyDone")
        self.check.setToolTip("勾上表示已处理")
        self.check.setChecked(bool(note.get("Done")))
        self.check.toggled.connect(self._done)
        lay.addWidget(self.check)
        self.when = QtWidgets.QLabel()
        self.when.setObjectName("StickyWhen")
        lay.addWidget(self.when)
        self.text = QtWidgets.QLineEdit(note.get("Text") or "")
        self.text.setObjectName("StickyText")
        self.text.textChanged.connect(self._text)
        lay.addWidget(self.text, 1)
        delete = QtWidgets.QPushButton("✕")
        delete.setObjectName("StickyDelete")
        delete.setToolTip("删除这条便签")
        theme.flag(delete, "flat")
        delete.clicked.connect(lambda: view.delete(note))
        lay.addWidget(delete)
        self._state = None
        self.refresh(datetime.datetime.now())

    def _done(self, on):
        self.note["Done"] = on
        self.view.ctx.save()
        self.refresh(datetime.datetime.now())

    def _text(self, text):
        self.note["Text"] = text
        self.view.ctx.save(soon=True)

    def refresh(self, now):
        due = model.parse_time(self.note.get("Due"))
        done = bool(self.note.get("Done"))
        is_due = due is not None and due <= now and not done
        when = due_text(due, now.date())
        state = (is_due, done, when)
        if state == self._state:        # 没变就不重设样式（每秒都会调用）
            return
        self._state = state
        self.when.setText(when)
        self.when.setVisible(bool(when))
        self.setProperty("due", "true" if is_due else "false")
        bg = "#FFF0CC" if is_due else theme.SOFT
        when_color = theme.SUB if done else ("#A2560A" if is_due else theme.ACCENT)
        self.setStyleSheet(
            f"#StickyItem {{ background:{bg}; border-radius:8px; }}"
            f"#StickyWhen {{ color:{when_color}; font-size:9pt; {'font-weight:700;' if is_due else ''} background:transparent; }}"
            f"#StickyText {{ border:none; background:transparent; padding:0; {'color:' + theme.SUB + ';' if done else ''} }}")
        font = self.text.font()
        font.setStrikeOut(done)
        self.text.setFont(font)


class StickyView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.setObjectName("StickyView")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 12)
        lay.setSpacing(0)

        top = QtWidgets.QHBoxLayout()
        self.clock = QtWidgets.QLabel()
        self.clock.setObjectName("Clock")
        self.clock.setStyleSheet(f"font-size:26pt; font-weight:300; color:{theme.TEXT};")
        top.addWidget(self.clock)
        self.date = QtWidgets.QLabel()
        self.date.setObjectName("Date")
        self.date.setStyleSheet(f"color:{theme.SUB};")
        top.addWidget(self.date, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addSpacing(8)

        self.content = QtWidgets.QLineEdit()
        self.content.setObjectName("ContentBox")
        self.content.setPlaceholderText("写一条便签，按 Enter 添加")
        self.content.returnPressed.connect(self.add)
        lay.addWidget(self.content)
        lay.addSpacing(6)
        row = QtWidgets.QHBoxLayout()
        self.time = QtWidgets.QLineEdit()
        self.time.setObjectName("TimeBox")
        self.time.setPlaceholderText("提醒时间，可不填：15:30 / 明天 9:00")
        self.time.setToolTip("提醒时间，可留空。写法：15:30、明天 9:00、11-27 14:00")
        self.time.returnPressed.connect(self.add)
        row.addWidget(self.time, 1)
        add = QtWidgets.QPushButton("添加")
        add.setObjectName("StickyAddBtn")
        theme.flag(add, "primary")
        add.clicked.connect(self.add)
        row.addWidget(add)
        lay.addLayout(row)
        self.hint = QtWidgets.QLabel()
        self.hint.setObjectName("Hint")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet(f"color:{theme.DANGER}; font-size:9pt; margin-top:5px;")
        self.hint.hide()
        lay.addWidget(self.hint)
        lay.addSpacing(8)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget()
        self.list = QtWidgets.QVBoxLayout(holder)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setSpacing(5)
        self.list.addStretch(1)
        self.scroll.setWidget(holder)
        lay.addWidget(self.scroll, 1)
        self.rows = []
        self.fill()

        # 每秒走一次：时间、到点高亮。时钟属于这个方框，方框没了它也就停了
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tick()

    def notes(self):
        return self.widget.setdefault("Stickies", [])

    def fill(self):
        for r in self.rows:
            r.setParent(None)
            r.deleteLater()
        self.rows = [_Row(self, n) for n in self.notes()]
        for i, r in enumerate(self.rows):
            self.list.insertWidget(i, r)

    def tick(self):
        now = datetime.datetime.now()
        self.clock.setText(now.strftime("%H:%M:%S"))
        self.date.setText(f"{now.month}月{now.day}日 {WEEKDAYS[now.weekday()]}")
        for r in self.rows:
            r.refresh(now)

    def add(self):
        text = self.content.text().strip()
        if not text:
            self.content.setFocus()
            return
        due = None
        when = self.time.text().strip()
        if when:
            due = parse_time(when)
            if due is None:
                self.hint.setText("这个时间没看懂。可以写：15:30、明天 9:00、11-27 14:00，或者留空。")
                self.hint.show()
                self.time.setFocus()
                return
        note = {"Text": text, "Due": model.to_text(due) if due else None, "Done": False, "Created": model.now_text()}
        insert(self.notes(), note)
        self.content.clear()
        self.time.clear()
        self.hint.hide()
        self.ctx.save()
        self.fill()

    def delete(self, note):
        notes = self.notes()
        for i, n in enumerate(notes):
            if n is note:
                del notes[i]
                self.ctx.save()
                break
        self.fill()


def create(ctx):
    return StickyView(ctx)
