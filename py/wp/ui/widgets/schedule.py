"""
「定时任务」方框（和 C# 版 ScheduleView 一样）：左边列出所有定时任务，右边改选中的那个。
任务存在 cfg["Schedules"] 里（字段见 model.new_schedule），所以面板上放几个这种方框，看到的都是同一份。
到点执行由定时任务那一块负责（wp.agents.scheduler）；这里只管列出、新建、修改、删除、打开 / 关闭、立即运行一次。
改了就存盘并发出「schedules-changed」；别处（比如 AI 经你同意后）改了，这里也跟着刷新。

下面几个函数照搬 C# 版 Core/Schedule.cs：任务怎么描述、下一次什么时候。
"""
import datetime
import sys
import threading

from PySide6 import QtCore, QtWidgets

from wp.core import model, store
from wp.ui import dialogs, theme
from wp.ui.widgets import pickers, sticky

REPEATS = ["once", "daily", "weekly", "interval"]
REPEAT_LABELS = ["只一次", "每天", "每周", "每隔一段时间"]
DAY_NAMES = ["日", "一", "二", "三", "四", "五", "六"]      # 0 = 星期日（和 C# 的 DayOfWeek 一样）


# ───────────────────────── 时间计算（Core/Schedule.cs） ─────────────────────────

def _at(t):
    return model.parse_time(t.get("At")) or datetime.datetime.combine(datetime.date.today(), datetime.time(9, 0))


def _every(t):
    try:
        return max(5, int(t.get("EveryMinutes") or 60))
    except (TypeError, ValueError):
        return 60


def _days(t):
    out = []
    for d in t.get("Days") or []:
        try:
            d = int(d)
        except (TypeError, ValueError):
            continue
        if 0 <= d <= 6 and d not in out:
            out.append(d)
    return out


def when(dt, today=None):
    today = today or datetime.date.today()
    days = (dt.date() - today).days
    day = {0: "今天", 1: "明天", 2: "后天", -1: "昨天"}.get(days)
    if day is None:
        day = f"{dt.month}-{dt.day}" if dt.year == today.year else f"{dt.year}-{dt.month}-{dt.day}"
    return f"{day} {dt:%H:%M}"


def describe(t):
    repeat = t.get("Repeat") or "daily"
    at = _at(t)
    if repeat == "once":
        return f"只一次，{at.year}-{at.month}-{at.day} {at:%H:%M}"
    if repeat == "weekly":
        days = sorted(_days(t), key=lambda d: 7 if d == 0 else d)
        return f"每周{'、'.join(DAY_NAMES[d] for d in days)} {at:%H:%M}"
    if repeat == "interval":
        every = _every(t)
        return f"每隔 {every // 60} 小时" if every % 60 == 0 else f"每隔 {every} 分钟"
    return f"每天 {at:%H:%M}"


def next_after(t, after):
    """在 after 之后的下一次；不会再有了返回 None。"""
    repeat = t.get("Repeat") or "daily"
    at = _at(t)
    if repeat == "once":
        return at if at > after else None      # 执行时 Since 会挪到执行的时刻，所以执行过就不会再来
    if repeat == "interval":
        return after + datetime.timedelta(minutes=_every(t))
    if repeat == "weekly":
        days = set(_days(t))
        if not days:
            return None
        for i in range(8):
            candidate = datetime.datetime.combine(after.date() + datetime.timedelta(days=i), at.time())
            if candidate > after and (candidate.weekday() + 1) % 7 in days:
                return candidate
        return None
    today = datetime.datetime.combine(after.date(), at.time())
    return today if today > after else today + datetime.timedelta(days=1)


def next_run(t):
    if not t.get("Enabled", True):
        return None
    return next_after(t, model.parse_time(t.get("Since")) or datetime.datetime.now())


def next_text(t):
    nxt = next_run(t)
    if nxt is not None:
        return "下次：" + when(nxt)
    return "不会再执行" if t.get("Enabled", True) else "已关闭"


def last_text(t):
    last = model.parse_time(t.get("LastRun"))
    result = t.get("LastResult") or ""
    return f"上次 {when(last)}：{result}" if last else result


def summary(k, t):
    agent = model.find_agent(k, t.get("AgentId"))
    return f"{describe(t)} · 交给「{agent.get('Name') if agent else '（主体已删除）'}」"


def calc():
    """时间怎么算、怎么描述：用定时任务那一块的（和到点执行用的是同一套）；那一块还没搬过来时用上面这几个。"""
    mod = pickers.optional("wp.agents.schedule")
    if mod is not None and all(hasattr(mod, n) for n in ("describe", "next_text", "last_text", "summary")):
        return mod
    return sys.modules[__name__]


def running_id(k):
    """正在执行的定时任务的编号（定时任务那一块告诉我们的，或者这里点的“立即运行一次”）。"""
    rid = k.runtime.get("schedule_run_now")
    if rid:
        return rid
    sched = pickers.optional("wp.agents.scheduler")
    fn = getattr(sched, "running", None) if sched else None
    try:
        value = fn(k) if callable(fn) else None
    except Exception:
        value = None
    if isinstance(value, dict):
        return value.get("Id")
    return value or None


# ───────────────────────── 方框 ─────────────────────────

class _Item(QtWidgets.QWidget):
    """列表里的一项：名字、下一次、怎么重复 · 交给谁、上次的结果。"""

    def __init__(self, k, t):
        super().__init__()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 5)
        lay.setSpacing(2)
        top = QtWidgets.QHBoxLayout()
        name = pickers.ElideLabel(t.get("Name") or "")
        name.setObjectName("SchedItemName")
        name.setStyleSheet("font-weight:600; background:transparent;")
        top.addWidget(name, 1)
        nxt = QtWidgets.QLabel(calc().next_text(t))
        nxt.setObjectName("SchedItemNext")
        nxt.setStyleSheet(f"color:{theme.SUB}; font-size:8pt; background:transparent;")
        top.addWidget(nxt)
        lay.addLayout(top)
        for text, size, name_ in ((calc().summary(k, t), "9pt", "SchedItemSummary"), (calc().last_text(t), "8pt", "SchedItemLast")):
            lab = pickers.ElideLabel(text)
            lab.setObjectName(name_)
            lab.setStyleSheet(f"color:{theme.SUB}; font-size:{size}; background:transparent;")
            lay.addWidget(lab)
            # 先放进布局再决定显不显示：还没有父部件时 setVisible(True) 会让它单独成一个小窗口闪一下
            # （列表每 30 秒刷新一次，用户看到的“老是一闪就没了”就是这个）
            lab.setVisible(bool(text))


class ScheduleView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.current = None         # 右边正在看的那个；新建还没保存时，它还不在列表里
        self.is_new = False
        self.loading = False
        self.setObjectName("ScheduleView")
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(12, 0, 12, 12)
        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        outer.addWidget(split)

        # 左：所有定时任务
        left = QtWidgets.QWidget()
        left.setMinimumWidth(200)
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        new = QtWidgets.QPushButton("＋ 新建定时任务")
        new.setObjectName("SchedNewBtn")
        theme.flag(new, "primary")
        new.clicked.connect(self.new)
        top.addWidget(new)
        self.count = QtWidgets.QLabel()
        self.count.setObjectName("SchedCount")
        self.count.setProperty("sub", "true")
        top.addWidget(self.count, 1)
        ll.addLayout(top)
        stack = QtWidgets.QStackedWidget()
        self.empty = QtWidgets.QLabel("还没有定时任务。\n点上面的“新建定时任务”，或者在右边跟有“修改面板的权限”的主体说一声，让它帮你安排。")
        self.empty.setObjectName("SchedEmpty")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.empty.setProperty("sub", "true")
        self.empty.setStyleSheet(f"background:white; border:1px solid {theme.LINE}; border-radius:8px; padding:18px;")
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SchedList")
        self.list.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)     # 列表变宽变窄时，每一行跟着变
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setStyleSheet(f"#SchedList {{ background:white; border:1px solid {theme.LINE}; border-radius:8px; outline:none; padding:2px; }}"
                                f"#SchedList::item {{ border-radius:6px; }}"
                                f"#SchedList::item:hover {{ background:{theme.SOFT}; }}"
                                f"#SchedList::item:selected {{ background:#E9EFFF; }}")
        self.list.currentItemChanged.connect(self._picked)
        stack.addWidget(self.list)
        stack.addWidget(self.empty)
        self.left_stack = stack
        ll.addWidget(stack, 1)
        note = QtWidgets.QLabel("只在工作台开着时运行；关着时错过的，下次打开会补跑一次。到点后就像你在聊天框里发给它一样：权限照旧，要确认的照样先问你。")
        note.setWordWrap(True)
        note.setProperty("sub", "true")
        ll.addWidget(note)
        split.addWidget(left)

        # 右：选中的那个任务
        right = QtWidgets.QFrame()
        right.setObjectName("SchedRight")
        right.setMinimumWidth(240)
        right.setStyleSheet(f"#SchedRight {{ background:white; border:1px solid {theme.LINE}; border-radius:8px; }}")
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(1, 1, 1, 1)
        self.right_stack = QtWidgets.QStackedWidget()
        self.none = QtWidgets.QLabel("在左边选一个定时任务，或者新建一个。")
        self.none.setObjectName("SchedNoSelection")
        self.none.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.none.setWordWrap(True)
        self.none.setProperty("sub", "true")
        self.right_stack.addWidget(self.none)
        self.form = self._build_form()
        self.right_stack.addWidget(self.form)
        rl.addWidget(self.right_stack)
        split.addWidget(right)
        split.setSizes([400, 500])

        self.k.bus.on("schedules-changed", self.refresh_list, self)
        self.k.bus.on("agents-changed", self._agents_changed, self)
        self.k.bus.on("agent-changed", self._agents_changed, self)
        self.k.bus.on("busy-changed", lambda *_: self.update_buttons(), self)
        # “下次：今天 9:00”过了零点要变成“明天”：隔一会儿刷新一次
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(30000)
        self.timer.timeout.connect(self.refresh_list)
        self.timer.start()
        self.refresh_list()
        self.show_task(None)

    # ── 右边的表单 ──

    def _field(self, lay, text, name=None):
        lab = QtWidgets.QLabel(text)
        lab.setProperty("field", "true")
        lab.setWordWrap(True)
        if name:
            lab.setObjectName(name)
        lay.addWidget(lab)
        return lab

    def _build_form(self):
        scroll = QtWidgets.QScrollArea()
        scroll.setObjectName("SchedForm")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(14, 4, 14, 14)
        lay.setSpacing(4)
        self._field(lay, "名称")
        self.name_box = QtWidgets.QLineEdit()
        self.name_box.setObjectName("SchedNameBox")
        lay.addWidget(self.name_box)
        self._field(lay, "交给哪个主体去做")
        self.agent_box = QtWidgets.QComboBox()
        self.agent_box.setObjectName("SchedAgentBox")
        lay.addWidget(self.agent_box)
        self._field(lay, "要它做什么（到点时原样发给它）")
        self.prompt_box = QtWidgets.QPlainTextEdit()
        self.prompt_box.setObjectName("SchedPromptBox")
        self.prompt_box.setMinimumHeight(70)
        self.prompt_box.setMaximumHeight(180)
        lay.addWidget(self.prompt_box)
        self._field(lay, "什么时候")
        self.repeat_box = QtWidgets.QComboBox()
        self.repeat_box.setObjectName("SchedRepeatBox")
        self.repeat_box.addItems(REPEAT_LABELS)
        self.repeat_box.currentIndexChanged.connect(lambda _: self.show_repeat())
        lay.addWidget(self.repeat_box)

        self.time_panel = QtWidgets.QWidget()
        tl = QtWidgets.QVBoxLayout(self.time_panel)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(4)
        self.time_label = self._field(tl, "几点", "SchedTimeLabel")
        self.time_box = QtWidgets.QLineEdit()
        self.time_box.setObjectName("SchedTimeBox")
        tl.addWidget(self.time_box)
        lay.addWidget(self.time_panel)

        self.days_panel = QtWidgets.QWidget()
        dl = QtWidgets.QHBoxLayout(self.days_panel)
        dl.setContentsMargins(0, 10, 0, 0)
        self.day_boxes = {}
        for d in (1, 2, 3, 4, 5, 6, 0):
            box = QtWidgets.QCheckBox(DAY_NAMES[d])
            box.setObjectName(f"SchedDay{d}")
            self.day_boxes[d] = box
            dl.addWidget(box)
        dl.addStretch(1)
        lay.addWidget(self.days_panel)

        self.every_panel = QtWidgets.QWidget()
        el = QtWidgets.QHBoxLayout(self.every_panel)
        el.setContentsMargins(0, 10, 0, 0)
        el.addWidget(QtWidgets.QLabel("每隔"))
        self.every_box = QtWidgets.QLineEdit()
        self.every_box.setObjectName("SchedEveryBox")
        el.addWidget(self.every_box, 1)
        self.unit_box = QtWidgets.QComboBox()
        self.unit_box.setObjectName("SchedUnitBox")
        self.unit_box.addItems(["分钟", "小时"])
        self.unit_box.setFixedWidth(80)
        el.addWidget(self.unit_box)
        lay.addWidget(self.every_panel)

        self.enabled_box = QtWidgets.QCheckBox("打开（关掉后不再执行，设置都保留）")
        self.enabled_box.setObjectName("SchedEnabledBox")
        self.enabled_box.setStyleSheet("margin-top:14px;")
        self.enabled_box.toggled.connect(self._enabled_changed)
        lay.addWidget(self.enabled_box)
        self.problem = QtWidgets.QLabel()
        self.problem.setObjectName("SchedProblem")
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet(f"color:{theme.DANGER}; font-size:9pt; margin-top:10px;")
        self.problem.hide()
        lay.addWidget(self.problem)
        self.info = QtWidgets.QLabel()
        self.info.setObjectName("SchedInfo")
        self.info.setWordWrap(True)
        self.info.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; margin-top:10px;")
        lay.addWidget(self.info)

        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 14, 0, 0)
        self.save_btn = QtWidgets.QPushButton("保存")
        self.save_btn.setObjectName("SchedSaveBtn")
        theme.flag(self.save_btn, "primary")
        self.save_btn.clicked.connect(self.save)
        row.addWidget(self.save_btn)
        self.run_btn = QtWidgets.QPushButton("立即运行一次")
        self.run_btn.setObjectName("SchedRunBtn")
        self.run_btn.setToolTip("现在就交给它做一次，不改原来的时间安排")
        self.run_btn.clicked.connect(self.run_now)
        row.addWidget(self.run_btn)
        row.addStretch(1)
        self.delete_btn = QtWidgets.QPushButton("删除")
        self.delete_btn.setObjectName("SchedDeleteBtn")
        theme.flag(self.delete_btn, "danger")
        self.delete_btn.clicked.connect(self.delete)
        row.addWidget(self.delete_btn)
        lay.addLayout(row)
        lay.addStretch(1)
        scroll.setWidget(body)
        return scroll

    # ── 列表 ──

    def tasks(self):
        return model.cfg(self.k)["Schedules"]

    def refresh_list(self):
        keep = self.current.get("Id") if self.current is not None and not self.is_new else None
        self.loading = True
        self.list.clear()
        for t in self.tasks():
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.ItemDataRole.UserRole, t.get("Id"))
            item.setData(QtCore.Qt.ItemDataRole.AccessibleTextRole, t.get("Name") or "")
            view = _Item(self.k, t)
            item.setSizeHint(QtCore.QSize(0, view.sizeHint().height()))      # 宽度跟着列表走，不按文字撑宽
            self.list.addItem(item)
            self.list.setItemWidget(item, view)
            if keep and t.get("Id") == keep:
                self.list.setCurrentItem(item)
        self.loading = False
        all_ = self.tasks()
        self.left_stack.setCurrentWidget(self.empty if not all_ else self.list)
        on = sum(1 for t in all_ if t.get("Enabled", True))
        self.count.setText("" if not all_ else f"共 {len(all_)} 个，{on} 个打开着")
        # 选中的任务在别处被删掉了（比如 AI 经你同意后删的）
        if self.current is not None and not self.is_new and not any(t is self.current for t in all_):
            self.show_task(None)
        else:
            self.update_buttons()

    def _picked(self, item, _old=None):
        if self.loading or item is None:
            return
        t = model.find_schedule(self.k, item.data(QtCore.Qt.ItemDataRole.UserRole))
        if t is not None:
            self.show_task(t)

    def _agents_changed(self, *_):
        current = self.agent_box.currentData()
        pickers.refill_agents(self.k, self.agent_box, current)
        self.refresh_list()

    # ── 显示 / 新建 ──

    def new(self):
        start = datetime.datetime.now() + datetime.timedelta(hours=1)
        agents = model.cfg(self.k)["Agents"]
        agent = next((a for a in agents if not model.find_agent(self.k, a.get("ParentId"))), agents[0] if agents else None)
        t = model.new_schedule("新的定时任务")
        t["AgentId"] = agent.get("Id") if agent else ""
        t["At"] = model.to_text(datetime.datetime(start.year, start.month, start.day, start.hour))
        self.loading = True
        self.list.setCurrentItem(None)
        self.list.clearSelection()
        self.loading = False
        self.show_task(t, fresh=True)
        self.name_box.setFocus()
        self.name_box.selectAll()

    def show_task(self, t, fresh=False):
        """把一个任务显示到右边；None = 什么都没选。"""
        self.current = t
        self.is_new = fresh
        self.right_stack.setCurrentWidget(self.none if t is None else self.form)
        self.problem.hide()
        self.info.setText("填好后点“创建”。" if fresh else "")
        if t is None:
            return
        self.loading = True
        self.name_box.setText(t.get("Name") or "")
        pickers.refill_agents(self.k, self.agent_box, t.get("AgentId"))
        if not model.find_agent(self.k, t.get("AgentId")):
            self.agent_box.setCurrentIndex(-1)
        self.prompt_box.setPlainText(t.get("Prompt") or "")
        repeat = t.get("Repeat") or "daily"
        self.repeat_box.setCurrentIndex(REPEATS.index(repeat) if repeat in REPEATS else 1)
        at = _at(t)
        self.time_box.setText(f"{at.year}-{at.month}-{at.day} {at:%H:%M}" if repeat == "once" else f"{at.hour}:{at.minute:02d}")
        days = _days(t)
        for d, box in self.day_boxes.items():
            box.setChecked(d in days)
        every = _every(t)
        hours = every % 60 == 0
        self.every_box.setText(str(every // 60 if hours else every))
        self.unit_box.setCurrentIndex(1 if hours else 0)
        self.enabled_box.setChecked(bool(t.get("Enabled", True)))
        self.loading = False
        self.show_repeat()
        self.update_buttons()

    def show_repeat(self):
        repeat = REPEATS[max(0, self.repeat_box.currentIndex())]
        self.time_panel.setVisible(repeat != "interval")
        self.days_panel.setVisible(repeat == "weekly")
        self.every_panel.setVisible(repeat == "interval")
        self.time_label.setText("日期和时间（比如：明天 9:00、11-28 14:30、2026-12-1 8:00）" if repeat == "once" else "几点（比如：9:00、21:30）")

    def update_buttons(self):
        t = self.current
        agent = model.find_agent(self.k, t.get("AgentId")) if t else None
        running = running_id(self.k)
        self.run_btn.setEnabled(not self.is_new and t is not None and not running and agent is not None
                                and not model.is_busy(self.k, agent.get("Id")))
        self.run_btn.setText("正在执行…" if t is not None and running and running == t.get("Id") else "立即运行一次")
        self.delete_btn.setVisible(not self.is_new)
        self.save_btn.setText("创建" if self.is_new else "保存")
        if t is not None and not self.is_new:
            last = calc().last_text(t)
            by = t.get("CreatedBy") or ""
            self.info.setText(calc().next_text(t) + ("\n" + last if last else "") + (f"\n（由「{by}」经你同意后创建）" if by else ""))

    def show_problem(self, text):
        self.problem.setText(text)
        self.problem.show()

    # ── 保存、打开 / 关闭、立即运行、删除 ──

    def save(self):
        t = self.current
        if t is None:
            return
        self.problem.hide()
        name = self.name_box.text().strip()
        prompt = self.prompt_box.toPlainText().strip()
        repeat = REPEATS[max(0, self.repeat_box.currentIndex())]
        agent = model.find_agent(self.k, self.agent_box.currentData())
        if not name:
            return self.show_problem("请给它起个名字。")
        if agent is None:
            return self.show_problem("请选择交给哪个主体去做。")
        if not prompt:
            return self.show_problem("请写上要它做什么。")
        at = _at(t)
        days = []
        every = _every(t)
        if repeat != "interval":
            parsed = sticky.parse_time(self.time_box.text())
            if parsed is None:
                return self.show_problem("这个时间没看懂。可以写：9:00、明天 9:00、11-28 14:30。")
            if repeat == "once" and parsed <= datetime.datetime.now():
                return self.show_problem(f"{parsed.year}-{parsed.month}-{parsed.day} {parsed:%H:%M} 已经过去了，请写一个以后的时间。")
            at = parsed
        if repeat == "weekly":
            days = [d for d in range(7) if self.day_boxes[d].isChecked()]
            if not days:
                return self.show_problem("请勾选每周的哪几天。")
        if repeat == "interval":
            try:
                n = int(self.every_box.text().strip())
            except ValueError:
                n = 0
            if n < 1:
                return self.show_problem("“每隔”里请填一个正整数。")
            every = n * 60 if self.unit_box.currentIndex() == 1 else n
            if every < 5:
                return self.show_problem("最短每隔 5 分钟。")
            if every > 60 * 24 * 31:
                return self.show_problem("间隔太长了，最长 31 天。")

        was_new = self.is_new
        t.update({"Name": name, "AgentId": agent.get("Id"), "Prompt": prompt, "Repeat": repeat, "At": model.to_text(at),
                  "Days": days, "EveryMinutes": every, "Enabled": self.enabled_box.isChecked(),
                  "Since": model.now_text()})        # 从现在往后算下一次：改了时间不会马上补跑
        if was_new:
            self.tasks().append(t)
            self.is_new = False
        store.audit(self.k, agent, f"用户{'新建' if was_new else '修改'}了定时任务「{name}」：{calc().describe(t)}", "已生效")
        store.save(self.k)
        self.k.bus.emit("schedules-changed")         # 列表（包括这里）跟着刷新
        self.update_buttons()
        self.info.setText("已保存。" + self.info.text())

    def _enabled_changed(self, on):
        # 已经建好的任务：打开 / 关闭马上生效；新建的等点“创建”
        if self.loading or self.is_new or self.current is None:
            return
        self.current["Enabled"] = on
        self.current["Since"] = model.now_text()
        store.save(self.k)
        self.k.bus.emit("schedules-changed")

    def run_now(self):
        t = self.current
        if t is None or self.is_new:
            return
        agent = model.find_agent(self.k, t.get("AgentId"))
        if agent is None:
            return self.show_problem("它要交给的主体已经被删除了。")
        if model.is_busy(self.k, agent.get("Id")):
            return self.show_problem(f"「{agent.get('Name')}」正在忙，等它做完再试。")
        sched = pickers.optional("wp.agents.scheduler")
        fn = getattr(sched, "run_now", None) if sched else None
        if fn is None:
            return self.show_problem("定时任务那一块还没搬过来，暂时不能立即运行。")
        k = self.k
        k.runtime["schedule_run_now"] = t.get("Id")
        self.update_buttons()

        def work():
            try:
                fn(k, t)
            except Exception:
                k.report(None, "立即运行定时任务")
            finally:
                def done():
                    if k.runtime.get("schedule_run_now") == t.get("Id"):
                        k.runtime.pop("schedule_run_now", None)
                    k.bus.emit("schedules-changed")
                k.ui(done)
        threading.Thread(target=work, name="定时任务-立即运行", daemon=True).start()

    def delete(self):
        t = self.current
        if t is None or self.is_new:
            return
        if not dialogs.confirm(self.k, "删除定时任务", f"删除定时任务「{t.get('Name')}」吗？"):
            return
        tasks = self.tasks()
        for i, x in enumerate(tasks):
            if x is t:
                del tasks[i]
                break
        agent = model.find_agent(self.k, t.get("AgentId"))
        if agent is not None:
            store.audit(self.k, agent, f"用户删除了定时任务「{t.get('Name')}」", "已生效")
        store.save(self.k)
        self.show_task(None)
        self.k.bus.emit("schedules-changed")


def create(ctx):
    return ScheduleView(ctx)
