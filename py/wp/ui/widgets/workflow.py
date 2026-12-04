"""
工作流（和 C# 版 WorkflowView 一样）：多个 AI 步骤按顺序自动执行，上一步的结果交给下一步。

方框里存的：WorkflowInput（初始输入）、Steps：[{"Name", "AiId", "Prompt", "Output", "Status"}]。
提示词里 {{input}} 换成初始输入、{{prev}} 换成上一步的结果；两个都没写时，把上一步的结果接在提示词后面。

运行在后台线程里（wp.connect.ai_client.simple：边生成边显示，点“停止”能中途停下）。
正在运行的记在 k.runtime["workflow_jobs"][方框编号]，改了代码、界面重画也不会丢；进度通过事件
「workflow-progress」(方框编号) 通知方框刷新。
"""
import inspect
import threading
import time

from PySide6 import QtCore, QtWidgets

from wp.core import model, store
from wp.ui import theme
from wp.ui.widgets import pickers

HINT = "提示词里可用 {{input}} 代表初始输入、{{prev}} 代表上一步的结果"


class Cancelled(Exception):
    pass


def jobs(k):
    return k.runtime.setdefault("workflow_jobs", {})


def results(k):
    return k.runtime.setdefault("workflow_results", {})


def fill_prompt(prompt, input_text, prev):
    """把 {{input}} / {{prev}} 换掉；两个都没写时，把上一步的结果接在提示词后面（和 C# 版一样）。"""
    prompt = prompt or ""
    uses = "{{input}}" in prompt or "{{prev}}" in prompt
    prompt = prompt.replace("{{input}}", input_text).replace("{{prev}}", prev)
    if not uses and prev:
        prompt += "\n\n" + prev
    return prompt


def run(k, widget):
    """开始运行整个工作流（后台线程）。已经在运行就什么也不做。返回 False 表示没开始（原因写在 results 里）。"""
    wid = widget.get("Id")
    if jobs(k).get(wid):
        return False
    steps = list(widget.get("Steps") or [])
    if not steps:
        results(k)[wid] = "先添加至少一个步骤。"
        k.bus.emit("workflow-progress", wid)
        return False
    client = pickers.optional("wp.connect.ai_client")
    if client is None:
        results(k)[wid] = "AI 接口那一块还没搬过来，暂时运行不了。"
        k.bus.emit("workflow-progress", wid)
        return False
    cancel = threading.Event()
    job = {"cancel": cancel, "status": "", "running": None}
    jobs(k)[wid] = job
    for s in steps:
        s["Output"] = ""
        s["Status"] = "等待中"
    k.bus.emit("workflow-progress", wid)

    def on_ui(fn):
        """在界面线程里改数据、通知方框；用户已经点了停止的话就不改了。"""
        def go():
            if not cancel.is_set():
                fn()
                k.bus.emit("workflow-progress", wid)
        k.ui(go)

    def work():
        input_text = widget.get("WorkflowInput") or ""
        prev = input_text
        outcome = "全部步骤已完成。"
        try:
            for i, step in enumerate(steps):
                if cancel.is_set():
                    raise Cancelled()
                ai = model.find_ai(k, step.get("AiId"))
                if ai is None:
                    raise RuntimeError("还没有可用的 AI，请先到「设置」中绑定。")
                name = ai.get("Name") or ""

                def started(i=i, step=step, name=name):
                    job["running"] = step
                    job["status"] = f"正在执行第 {i + 1} / {len(steps)} 步…"
                    step["Status"] = f"运行中 · {name}"
                on_ui(started)
                prompt = fill_prompt(step.get("Prompt"), input_text, prev)
                prev = _ask(k, client, ai, prompt, cancel, lambda text, step=step: on_ui(lambda: step.__setitem__("Output", text)))
                if cancel.is_set():
                    raise Cancelled()

                def finished(step=step, name=name, text=prev):
                    step["Output"] = text
                    step["Status"] = f"已完成 · {name}"
                on_ui(finished)
        except Cancelled:
            return                      # 点停止时界面已经处理好了
        except Exception as e:
            why = str(e) or type(e).__name__

            def failed():
                if job.get("running") is not None:
                    job["running"]["Status"] = "出错了：" + why
            on_ui(failed)
            outcome = "运行中断，请查看出错的步骤。"

        def end():
            if cancel.is_set():
                return
            _finish(k, wid, steps, outcome)
        k.ui(end)

    threading.Thread(target=work, name="工作流", daemon=True).start()
    return True


def _ask(k, client, ai, prompt, cancel, show):
    """问一步：边生成边显示（每 0.1 秒刷新一次界面），点了停止就中途停下（ai_client.simple 支持的话）。"""
    parts = []
    last = [0.0]

    def on_text(piece):
        parts.append(piece or "")
        now = time.monotonic()
        if now - last[0] >= 0.1:
            last[0] = now
            show("".join(parts))
    simple = client.simple
    kwargs = {}
    try:
        params = inspect.signature(simple).parameters
        if "cancel" in params:
            kwargs["cancel"] = cancel
        if "on_text" in params:
            kwargs["on_text"] = on_text
    except (TypeError, ValueError):
        pass
    text = simple(k, ai, prompt, **kwargs)
    return text if text is not None else "".join(parts)


def stop(k, wid, widget):
    """点了停止：马上结束（还在等的 AI 回复回来也不要了）。"""
    job = jobs(k).get(wid)
    if not job:
        return
    job["cancel"].set()
    if job.get("running") is not None and str(job["running"].get("Status", "")).startswith("运行中"):
        job["running"]["Status"] = "已停止"
    _finish(k, wid, list(widget.get("Steps") or []), "已停止。")


def _finish(k, wid, steps, outcome):
    for s in steps:
        if s.get("Status") == "等待中":
            s["Status"] = "未执行"
    jobs(k).pop(wid, None)
    results(k)[wid] = outcome
    store.save(k)
    k.bus.emit("workflow-progress", wid)


# ───────────────────────── 方框 ─────────────────────────

def _card(soft=False):
    card = QtWidgets.QFrame()
    card.setObjectName("StepCard")
    card.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
    card.setStyleSheet(f"#StepCard {{ background:{theme.SOFT if soft else theme.CARD}; border:1px solid {theme.LINE}; border-radius:10px; }}")
    lay = QtWidgets.QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(4)
    return card, lay


class _Step(QtWidgets.QWidget):
    def __init__(self, view, step):
        super().__init__()
        self.view = view
        self.step = step
        k = view.k
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        arrow = QtWidgets.QLabel("↓")
        arrow.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        arrow.setStyleSheet(f"color:{theme.SUB}; font-size:13pt; margin:4px 0;")
        outer.addWidget(arrow)
        card, lay = _card()
        outer.addWidget(card)

        top = QtWidgets.QHBoxLayout()
        self.name = QtWidgets.QLineEdit(step.get("Name") or "")
        self.name.setObjectName("StepName")
        self.name.setToolTip("点击修改步骤名称")
        self.name.setStyleSheet("QLineEdit { border:none; background:transparent; font-weight:600; font-size:11pt; padding:0; }")
        self.name.textChanged.connect(lambda t: (step.__setitem__("Name", t), view.ctx.save(soon=True)))
        top.addWidget(self.name, 1)
        who = QtWidgets.QLabel("执行的 AI")
        who.setProperty("sub", "true")
        top.addWidget(who)

        def set_ai(ai_id):
            step["AiId"] = ai_id
            view.ctx.save()
        picker = pickers.ai_picker(k, lambda: step.get("AiId") or "", set_ai)
        picker.setObjectName("StepAiBox")
        picker.setFixedWidth(170)
        top.addWidget(picker)
        for text, name, fn in (("上移", "StepUp", lambda: view.move(step, -1)), ("下移", "StepDown", lambda: view.move(step, 1)),
                               ("删除", "StepDelete", lambda: view.delete(step))):
            b = QtWidgets.QPushButton(text)
            b.setObjectName(name)
            theme.flag(b, "flat")
            b.clicked.connect(fn)
            top.addWidget(b)
        lay.addLayout(top)

        label = QtWidgets.QLabel("给 AI 的提示词")
        label.setProperty("field", "true")
        lay.addWidget(label)
        self.prompt = QtWidgets.QPlainTextEdit(step.get("Prompt") or "")
        self.prompt.setObjectName("StepPrompt")
        self.prompt.setMinimumHeight(64)
        self.prompt.setMaximumHeight(130)
        self.prompt.textChanged.connect(lambda: (step.__setitem__("Prompt", self.prompt.toPlainText()), view.ctx.save(soon=True)))
        lay.addWidget(self.prompt)
        self.status = QtWidgets.QLabel()
        self.status.setObjectName("StepStatus")
        self.status.setProperty("sub", "true")
        self.status.setStyleSheet("margin-top:6px;")
        lay.addWidget(self.status)
        self.out_box = QtWidgets.QFrame()
        self.out_box.setObjectName("StepOutputBox")
        self.out_box.setStyleSheet(f"#StepOutputBox {{ background:{theme.SOFT}; border-radius:8px; }}")
        ol = QtWidgets.QVBoxLayout(self.out_box)
        ol.setContentsMargins(12, 10, 12, 10)
        self.output = QtWidgets.QLabel()
        self.output.setObjectName("StepOutput")
        self.output.setWordWrap(True)
        self.output.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.output.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.output.setStyleSheet("background:transparent;")
        ol.addWidget(self.output)
        lay.addWidget(self.out_box)
        self.refresh()

    def refresh(self):
        status = self.step.get("Status") or ""
        output = self.step.get("Output") or ""
        if self.status.text() != status:
            self.status.setText(status)
        self.status.setVisible(bool(status))
        if self.output.text() != output:
            self.output.setText(output)
        self.out_box.setVisible(bool(output))


class WorkflowView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.setObjectName("WorkflowView")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        top = QtWidgets.QHBoxLayout()
        self.run_btn = QtWidgets.QPushButton("▶  运行工作流")
        self.run_btn.setObjectName("RunBtn")
        theme.flag(self.run_btn, "primary")
        self.run_btn.clicked.connect(self.run_clicked)
        top.addWidget(self.run_btn)
        add = QtWidgets.QPushButton("＋ 添加步骤")
        add.setObjectName("AddStepBtn")
        add.clicked.connect(self.add_step)
        top.addWidget(add)
        self.status = QtWidgets.QLabel()
        self.status.setObjectName("Status")
        self.status.setStyleSheet(f"color:{theme.SUB}; margin-left:8px;")
        top.addWidget(self.status, 1)
        hint = QtWidgets.QLabel(HINT)
        hint.setProperty("sub", "true")
        hint.setWordWrap(True)
        top.addWidget(hint, 1, QtCore.Qt.AlignmentFlag.AlignRight)
        lay.addLayout(top)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("Scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget()
        self.body = QtWidgets.QVBoxLayout(holder)
        self.body.setContentsMargins(0, 12, 10, 20)
        self.body.setSpacing(0)
        card, cl = _card(soft=True)
        title = QtWidgets.QLabel("初始输入")
        title.setStyleSheet("font-weight:600; background:transparent;")
        cl.addWidget(title)
        self.input = QtWidgets.QPlainTextEdit(self.widget.get("WorkflowInput") or "")
        self.input.setObjectName("WorkflowInputBox")
        self.input.setMinimumHeight(64)
        self.input.setMaximumHeight(140)
        self.input.textChanged.connect(self._input_changed)
        cl.addWidget(self.input)
        self.body.addWidget(card)
        self.body.addStretch(1)
        self.scroll.setWidget(holder)
        lay.addWidget(self.scroll, 1)
        self.step_views = []
        self.fill()
        self.k.bus.on("workflow-progress", self._progress, self)
        self.show_state()

    def steps(self):
        return self.widget.setdefault("Steps", [])

    def running(self):
        return bool(jobs(self.k).get(self.widget.get("Id")))

    def _input_changed(self):
        self.widget["WorkflowInput"] = self.input.toPlainText()
        self.ctx.save(soon=True)

    def fill(self):
        for v in self.step_views:
            v.setParent(None)
            v.deleteLater()
        self.step_views = [_Step(self, s) for s in self.steps()]
        for i, v in enumerate(self.step_views):
            self.body.insertWidget(1 + i, v)

    def _progress(self, wid):
        if wid != self.widget.get("Id"):
            return
        current = self.steps()
        if len(current) != len(self.step_views) or any(v.step is not s for v, s in zip(self.step_views, current)):
            self.fill()
        for v in self.step_views:
            v.refresh()
        self.show_state()

    def show_state(self):
        job = jobs(self.k).get(self.widget.get("Id"))
        self.run_btn.setText("■  停止" if job else "▶  运行工作流")
        if job:
            self.status.setText(job.get("status") or "")
        else:
            self.status.setText(results(self.k).get(self.widget.get("Id"), ""))

    def run_clicked(self):
        wid = self.widget.get("Id")
        if self.running():
            stop(self.k, wid, self.widget)
            return
        run(self.k, self.widget)
        self.show_state()

    def add_step(self):
        steps = self.steps()
        steps.append(model.new_step(f"第 {len(steps) + 1} 步",
                                    "请处理下面的内容：\n\n{{input}}" if not steps else "请继续处理上一步的结果：\n\n{{prev}}"))
        self.ctx.save()
        self.fill()
        QtCore.QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))

    def delete(self, step):
        if self.running():
            return
        steps = self.steps()
        for i, s in enumerate(steps):
            if s is step:
                del steps[i]
                break
        self.ctx.save()
        self.fill()

    def move(self, step, offset):
        if self.running():
            return
        steps = self.steps()
        i = next((n for n, s in enumerate(steps) if s is step), -1)
        j = i + offset
        if i < 0 or j < 0 or j >= len(steps):
            return
        steps.insert(j, steps.pop(i))
        self.ctx.save()
        self.fill()


def create(ctx):
    return WorkflowView(ctx)
