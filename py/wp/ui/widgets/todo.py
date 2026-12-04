"""
待办清单（和 C# 版 TodoView 一样）：勾选式待办，可以把输入框里的大目标交给 AI 拆成几条待办。

待办存在方框的 Todos 里：[{"Text", "Done"}]；拆任务用的 AI 是方框的 AiId（空 = 跟随默认 AI）。
拆任务在后台线程里问 AI（wp.connect.ai_client.simple）。正在拆的任务记在 k.runtime["todo_jobs"][方框编号]，
所以中途改了代码、界面重画，新的方框照样知道它还在拆、拆完的结果照样放进清单。
"""
import re
import threading

from PySide6 import QtCore, QtWidgets

from wp.core import model, store
from wp.ui import theme
from wp.ui.widgets import pickers

PROMPT = ("请把下面的目标拆解成 3 到 8 条具体、可以直接动手做的待办事项。\n"
          "每行只写一条，不要编号、不要符号前缀、不要任何额外说明。\n\n目标：")


def jobs(k):
    return k.runtime.setdefault("todo_jobs", {})


def split_lines(reply):
    """AI 的回复 → 一条条待办：去掉编号、符号前缀和空行。"""
    lines = []
    for line in (reply or "").replace("\r", "").split("\n"):
        line = line.strip().lstrip("-*•· \t")
        line = re.sub(r"^\d+[\.、\)）]\s*", "", line)
        if line:
            lines.append(line)
    return lines


class _Row(QtWidgets.QFrame):
    def __init__(self, view, item):
        super().__init__()
        self.item = item
        self.setObjectName("TodoItem")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 4, 4)
        self.check = QtWidgets.QCheckBox()
        self.check.setObjectName("TodoDone")
        self.check.setChecked(bool(item.get("Done")))
        lay.addWidget(self.check)
        self.text = QtWidgets.QLineEdit(item.get("Text") or "")
        self.text.setObjectName("TodoText")
        lay.addWidget(self.text, 1)
        delete = QtWidgets.QPushButton("✕")
        delete.setObjectName("TodoDelete")
        theme.flag(delete, "flat")
        lay.addWidget(delete)
        self.style_done()

        def done(on):
            item["Done"] = on
            self.style_done()
            view.ctx.save()
            view.update_count()

        def text(value):
            item["Text"] = value
            view.ctx.save(soon=True)
        self.check.toggled.connect(done)
        self.text.textChanged.connect(text)
        delete.clicked.connect(lambda: view.delete(item))

    def style_done(self):
        done = bool(self.item.get("Done"))
        self.setStyleSheet(f"#TodoItem {{ background:{theme.SOFT}; border-radius:8px; }}"
                           f"#TodoText {{ border:none; background:transparent; padding:0; {'color:' + theme.SUB + ';' if done else ''} }}")
        font = self.text.font()
        font.setStrikeOut(done)
        self.text.setFont(font)


class TodoView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.setObjectName("TodoView")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 10)
        lay.setSpacing(0)

        box = QtWidgets.QFrame()
        box.setObjectName("TodoInputBox")
        box.setStyleSheet(f"#TodoInputBox {{ background:{theme.SOFT}; border:1px solid {theme.LINE}; border-radius:10px; }}"
                          "#TodoInputBox QLineEdit { border:none; background:transparent; }")
        row = QtWidgets.QHBoxLayout(box)
        row.setContentsMargins(8, 8, 8, 8)
        self.input = QtWidgets.QLineEdit()
        self.input.setObjectName("Input")
        self.input.setToolTip("输入一条待办后按 Enter；或输入一个大目标，让 AI 拆解")
        self.input.setPlaceholderText("写一条待办，按 Enter 添加")
        self.input.returnPressed.connect(self.add)
        row.addWidget(self.input, 1)
        add = QtWidgets.QPushButton("添加")
        add.setObjectName("TodoAddBtn")
        theme.flag(add, "primary")
        add.clicked.connect(self.add)
        row.addWidget(add)
        self.ai_btn = QtWidgets.QPushButton("让 AI 拆解成任务")
        self.ai_btn.setObjectName("AiBtn")
        self.ai_btn.setToolTip("把输入框里的目标交给 AI，拆成几条可执行的待办")
        self.ai_btn.clicked.connect(self.split)
        row.addWidget(self.ai_btn)
        lay.addWidget(box)

        bar = QtWidgets.QHBoxLayout()
        bar.setContentsMargins(2, 10, 0, 8)
        self.status = QtWidgets.QLabel()
        self.status.setObjectName("Status")
        self.status.setProperty("sub", "true")
        self.status.setWordWrap(True)
        bar.addWidget(self.status, 1)
        picker = pickers.ai_picker(self.k, lambda: self.widget.get("AiId") or "", self._set_ai, tooltip="拆解任务时使用的 AI")
        picker.setObjectName("TodoAiBox")
        picker.setMaximumWidth(170)
        bar.addWidget(picker)
        clear = QtWidgets.QPushButton("清除已完成")
        clear.setObjectName("ClearDoneBtn")
        theme.flag(clear, "flat")
        clear.clicked.connect(self.clear_done)
        bar.addWidget(clear)
        lay.addLayout(bar)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget()
        self.list = QtWidgets.QVBoxLayout(holder)
        self.list.setContentsMargins(0, 0, 10, 6)
        self.list.setSpacing(5)
        self.list.addStretch(1)
        self.scroll.setWidget(holder)
        lay.addWidget(self.scroll, 1)
        self.rows = []
        self.fill()
        self.k.bus.on("todo-changed", self._changed, self)
        self.show_job()

    # ── 数据 ──

    def todos(self):
        return self.widget.setdefault("Todos", [])

    def _set_ai(self, ai_id):
        self.widget["AiId"] = ai_id
        self.ctx.save()

    def _changed(self, widget_id):
        if widget_id == self.widget.get("Id"):
            self.fill()
            self.show_job()

    def fill(self):
        for r in self.rows:
            r.setParent(None)
            r.deleteLater()
        self.rows = [_Row(self, t) for t in self.todos()]
        for i, r in enumerate(self.rows):
            self.list.insertWidget(i, r)
        self.update_count()

    def update_count(self):
        if jobs(self.k).get(self.widget.get("Id")):
            return
        items = self.todos()
        left = sum(1 for t in items if not t.get("Done"))
        self.status.setText("还没有待办。" if not items else f"共 {len(items)} 条，剩余 {left} 条未完成")

    def add(self):
        text = self.input.text().strip()
        if not text:
            return
        self.todos().append({"Text": text, "Done": False})
        self.input.clear()
        self.ctx.save()
        self.fill()
        self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum())

    def delete(self, item):
        items = self.todos()
        for i, t in enumerate(items):
            if t is item:
                del items[i]
                break
        self.ctx.save()
        self.fill()

    def clear_done(self):
        self.todos()[:] = [t for t in self.todos() if not t.get("Done")]
        self.ctx.save()
        self.fill()

    # ── 让 AI 拆解 ──

    def show_job(self):
        """按后台任务的状态显示按钮和说明；拆完了就显示结果（拆成功的话清掉输入框里的目标，和 C# 版一样）。"""
        wid = self.widget.get("Id")
        job = jobs(self.k).get(wid)
        self.ai_btn.setText("停止" if job else "让 AI 拆解成任务")
        if job:
            self.status.setText(job.get("status", ""))
            return
        last = results(self.k).pop(wid, None)
        if last:
            text, clear_input = last
            self.status.setText(text)
            if clear_input:
                self.input.clear()

    def split(self):
        k = self.k
        wid = self.widget.get("Id")
        job = jobs(k).get(wid)
        if job:
            job["cancel"].set()
            jobs(k).pop(wid, None)
            results(k)[wid] = ("已停止。", False)
            k.bus.emit("todo-changed", wid)
            return
        goal = self.input.text().strip()
        if not goal:
            self.status.setText("先在输入框里写下要拆解的目标。")
            self.input.setFocus()
            return
        client = pickers.optional("wp.connect.ai_client")
        if client is None:
            self.status.setText("AI 接口那一块还没搬过来，暂时不能让 AI 拆解。")
            return
        ai = model.find_ai(k, self.widget.get("AiId"))
        if ai is None:
            self.status.setText("还没有可用的 AI，请先到「设置」中绑定。")
            return
        cancel = threading.Event()
        jobs(k)[wid] = {"cancel": cancel, "status": f"{ai.get('Name')} 正在拆解…"}
        widget = self.widget

        def work():
            try:
                reply, error = client.simple(k, ai, PROMPT + goal), None
            except Exception as e:
                reply, error = "", str(e) or type(e).__name__

            def done():
                if cancel.is_set():
                    return              # 用户点了停止：结果不要了
                jobs(k).pop(wid, None)
                if error is not None:
                    results(k)[wid] = ("出错了：" + error, False)
                else:
                    lines = split_lines(reply)
                    widget.setdefault("Todos", []).extend({"Text": line, "Done": False} for line in lines)
                    results(k)[wid] = (f"已添加 {len(lines)} 条由 {ai.get('Name')} 拆解的待办。", True)
                store.save(k)
                k.bus.emit("todo-changed", wid)
            k.ui(done)
        threading.Thread(target=work, name="待办-拆解任务", daemon=True).start()
        self.show_job()


def results(k):
    """拆完之后要显示的那句话（拆完时方框可能正在重画，先记在这里，画好的方框取走）：{方框编号: (文字, 要不要清空输入框)}。"""
    return k.runtime.setdefault("todo_results", {})


def create(ctx):
    return TodoView(ctx)
