"""
AI 项目表：所有项目（小项目缩进在大项目下面），每行写着总管和人数。表里全是普通项目，都能新建、改名、挪动、删除
（2026-12-04 起没有特殊的「最上层的团队」了，旧设置里的那一层由 projects.upgrade_top 变成了一个普通项目）。
真有没放进任何项目的主体时，表的最后多一行「没放进项目的主体」（不是团队，没有名字、文件夹、总管）。
点一行，同一个栏目里的「AI 团队层级」「AI 明细」就换成那个团队（就地换，不跳栏目）；下面是它的设置：
项目改名字、文件夹、放在哪里、总管，或者删除。项目只在这里管，左边栏不会因为项目多出栏目。
最下面是所有团队共用的规则（上级能看几层下级、上级验收、最多打回几次）。
项目结构的每个改动都先弹框说清楚后果，点了“确定”才改；放进项目、当总管都不会多给任何权限。

表里每一行是一个小部件，objectName "ProjRow_<项目编号>"，没放进项目的那一行是 "ProjRow_loose"；select_row(编号) 等于点那一行。
"""
from PySide6 import QtCore, QtWidgets

from wp.agents import org, projects
from wp.core import model, store
from wp.ui import dialogs, theme
from wp.ui.team import access
from wp.ui.team import focus as focuses
from wp.ui.team import project_dialog, ui

LIMITS = [0, 1, 2, 3, 5, 10, 20, 50]
STEP_LIMITS = [40, 100, 200, 500, 1000]       # 一轮最多连续用几次工具（设置的 MaxSteps；再加一项“不限”= 0）


class ProjectsView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.focus = focuses.get(self.k, ctx.section)
        self.loading = False
        self.setObjectName("OrgProjectsView")
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(14, 0, 14, 12)
        outer.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        self.new_btn = QtWidgets.QPushButton("＋ 新建项目…")
        self.new_btn.setObjectName("NewProjectBtn")
        self.new_btn.setToolTip("新建一个最外层的项目：它有自己的团队和总管。建好后在这张表里点它，就能看它的团队；要建在某个项目里面，用「＋ 小项目…」")
        theme.flag(self.new_btn, "primary")
        self.new_sub_btn = QtWidgets.QPushButton("＋ 小项目…")
        self.new_sub_btn.setObjectName("NewSubProjectBtn")
        top.addWidget(self.new_btn)
        top.addWidget(self.new_sub_btn)
        top.addStretch(1)
        outer.addLayout(top)
        self.tip = ui.note("", "ProjectsTip", theme.ACCENT)
        self.tip.hide()
        outer.addWidget(self.tip)

        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        lay.setContentsMargins(0, 2, 6, 8)
        lay.setSpacing(4)
        # 还没有项目：只写一句怎么建项目
        self.empty_note = ui.note("还没有项目。点上面的「＋ 新建项目…」，或者在「AI 团队层级」里右键一个主体选「归纳 → 以它为总管新建项目」。",
                                  "NoProjectsNote")
        self.empty_note.hide()
        lay.addWidget(self.empty_note)
        # 点一行，「AI 团队层级」和「AI 明细」就换成那个团队（就在这个栏目里换，不跳到别处）
        self.table = QtWidgets.QListWidget()
        self.table.setObjectName("ProjectTable")
        self.table.setAccessibleName("项目表")
        self.table.setMaximumHeight(280)
        self.table.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.table)

        self.scope_line = ui.line()
        lay.addWidget(self.scope_line)
        self.scope_title = QtWidgets.QLabel()
        self.scope_title.setObjectName("ScopeTitle")
        self.scope_title.setWordWrap(True)
        self.scope_title.setStyleSheet("font-weight:600; font-size:11pt; margin-top:6px;")
        lay.addWidget(self.scope_title)

        # 选的是「没放进项目的主体」那一行：它不是团队，只写一句说明
        self.loose_note = ui.note("这些主体还没放进任何项目。在「AI 团队层级」里右键一个主体，可以把它挪进某个项目，"
                                  "或者选「归纳 → 以它为总管新建项目」。", "LooseNote")
        self.loose_note.hide()
        lay.addWidget(self.loose_note)

        # 项目：名字、文件夹、放在哪里、总管
        self.project_panel = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(self.project_panel)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(ui.label("项目名称", kind="field"))
        self.name_box = QtWidgets.QLineEdit()
        self.name_box.setObjectName("ProjNameBox")
        pl.addWidget(self.name_box)
        pl.addWidget(ui.label("项目文件夹（新建成员时工作目录默认填它）", kind="field"))
        row = QtWidgets.QHBoxLayout()
        self.folder_box = QtWidgets.QLineEdit()
        self.folder_box.setObjectName("ProjFolderBox")
        pick = QtWidgets.QPushButton("选择…")
        pick.setObjectName("ProjFolderPickBtn")
        row.addWidget(self.folder_box, 1)
        row.addWidget(pick)
        pl.addLayout(row)
        pl.addWidget(ui.label("放在哪里", kind="field"))
        self.parent_box = ui.combo("ParentProjectBox")
        pl.addWidget(self.parent_box)
        pl.addWidget(ui.label("总管", kind="field"))
        self.lead_box = ui.combo("LeadBox")
        pl.addWidget(self.lead_box)
        self.summary = ui.note("", "ProjectSummary")
        pl.addWidget(self.summary)
        self.delete_btn = QtWidgets.QPushButton("删除项目…")
        self.delete_btn.setObjectName("DeleteProjectBtn")
        theme.flag(self.delete_btn, "danger")
        pl.addWidget(self.delete_btn, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
        self.project_panel.hide()
        lay.addWidget(self.project_panel)

        self.problem = ui.note("", "ProblemText", theme.DANGER)
        self.problem.hide()
        lay.addWidget(self.problem)

        # 团队规则：所有团队共用
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("团队规则（所有团队共用）"))
        holder, self.deep_box = ui.check("上级可以看所有层级的下级的会话（不勾则只看直接下级）", "DeepBox")
        lay.addWidget(holder)
        holder, self.review_box = ui.check("上级验收：下级做完要向上级汇报，上级检查后验收通过或打回重做", "ReviewBox")
        lay.addWidget(holder)
        lay.addWidget(ui.label("同一件事最多打回几次（到了就停下来问我）", kind="field"))
        self.send_back_box = ui.combo("SendBackBox")
        for n in LIMITS:
            self.send_back_box.addItem("0 次（汇报不合格就停下来问我）" if n == 0 else f"{n} 次")
        self.send_back_box.addItem("不限（只有我按「停止」才停，可能花很多钱）")
        lay.addWidget(self.send_back_box)
        self.review_note = ui.note("", "ReviewNote")
        lay.addWidget(self.review_note)
        lay.addWidget(ui.label("一轮最多连续用几次工具（到了就先停下，等我说“继续”）", kind="field"))
        self.steps_box = ui.combo("MaxStepsBox")
        lay.addWidget(self.steps_box)
        lay.addWidget(ui.note("这是防止 AI 停不下来、一直花额度的保险：读一个文件、改一处、跑一条命令各算一次。停下后回它一句“继续”就接着做。"
                              "管的是直接接入的模型和 Codex；Claude Code 和外部智能体用它们自己的循环，不受这里限制。"
                              "上级派活时可以给某一件事单独定次数：活大就多给（最多放宽到这里的 5 倍），小事可以少给。", "MaxStepsNote"))
        lay.addStretch(1)
        outer.addWidget(ui.scroll(inner), 1)

        self.new_btn.clicked.connect(lambda: self.new_project(""))
        self.new_sub_btn.clicked.connect(self._new_sub)
        self.table.currentItemChanged.connect(self._table_changed)
        self.name_box.editingFinished.connect(self.commit_name)
        self.folder_box.editingFinished.connect(self.commit_folder)
        pick.clicked.connect(self._pick_folder)
        self.parent_box.currentIndexChanged.connect(self._parent_changed)
        self.lead_box.currentIndexChanged.connect(self._lead_changed)
        self.delete_btn.clicked.connect(self.delete_project)
        self.deep_box.toggled.connect(self._deep_changed)
        self.review_box.toggled.connect(self._review_changed)
        self.send_back_box.currentIndexChanged.connect(self._send_back_changed)
        self.steps_box.currentIndexChanged.connect(self._steps_changed)

        bus = self.k.bus
        bus.on("agents-changed", self.refresh, self)
        bus.on("agent-changed", self._agent_changed, self)
        bus.on("projects-changed", self.refresh, self)
        bus.on("team-show", lambda sid, _pid="": sid == self.focus.sid and self.refresh(), self)
        bus.on("team-rules", self.load_rules, self)
        self.refresh()

    def _shows(self):
        """表里和下面的框里写着的、跟主体有关的东西（名字、人数、所在的项目）：没变就不用重画。"""
        k = self.k
        return (tuple((a.get("Id"), a.get("Name"), a.get("ProjectId"), a.get("ParentId")) for a in model.cfg(k)["Agents"]),
                model.cfg(k).get("DirectorId"), self.focus.scope)

    def _agent_changed(self, _id=None):
        # 别处改了某个主体（比如正在明细里打它的职责）：表里写的东西没变就不重画，免得一直闪
        if getattr(self, "_last_shows", None) != self._shows():
            self.refresh()

    @property
    def picked(self):
        """选中的那一行是哪个项目（None = 「没放进项目的主体」那一行）。表里选中的那一行就是正在显示的团队。"""
        return projects.find(self.k, self.focus.scope)

    def say(self, text):
        ui.say(self.tip, text)

    # ───────────────────────── 项目表 ─────────────────────────

    def refresh(self, *_):
        k = self.k
        self._last_shows = self._shows()
        was = self.loading
        self.loading = True
        try:
            pick = self.focus.scope
            has = bool(projects.all_projects(k))
            loose = projects.loose(k)
            self.table.setVisible(has)
            self.empty_note.setVisible(not has)
            self.new_sub_btn.setVisible(has)
            self.table.clear()
            for p in projects.tree_order(k):
                self._row(p["Id"], "📂 " + (p.get("Name") or ""), self.row_note(p), projects.depth(k, p), pick)
            if has and (loose or pick == ""):
                self._row("", "🧩 " + projects.LOOSE_NAME, self.row_note(None), 0, pick)
            for i in range(self.table.count()):
                if self.table.item(i).data(ui.ID_ROLE) == pick:
                    self.table.setCurrentRow(i)
            self.refresh_settings()
            if has and pick == "" and not loose:
                # 外面一个主体都没有了：直接看第一个项目，不留一行空的「没放进项目的主体」
                first = projects.tree_order(k)[0]["Id"]
                self.k.later(lambda: self.focus.scope == "" and self.focus.show_team(first))
        finally:
            self.loading = was

    def _row(self, id_, name, note, depth, pick):
        """表里的一行：名字（缩进表示小项目），下面一行灰字写总管和人数。正在显示的那个团队加粗。"""
        here = id_ == pick
        it = QtWidgets.QListWidgetItem()
        it.setData(ui.ID_ROLE, id_)
        it.setToolTip(name + "\n" + note + "\n点一下，旁边的层级和明细就换成这个团队")
        w = QtWidgets.QWidget()
        w.setObjectName("ProjRow_" + (id_ or "loose"))
        w.setAccessibleName(name)
        w.setProperty("projectId", id_)
        lay = QtWidgets.QVBoxLayout(w)
        # 画成一棵树：最外层的项目顶格，小项目缩进挂在大项目下面
        lay.setContentsMargins(6 + depth * 16, 3, 4, 3)
        lay.setSpacing(0)
        title = QtWidgets.QLabel(("└ " if depth > 0 else "") + name)
        title.setStyleSheet("background:transparent;" + ("font-weight:600;" if here else ""))
        sub = QtWidgets.QLabel(note)
        sub.setStyleSheet(f"background:transparent; color:{theme.SUB}; font-size:8pt;")
        lay.addWidget(title)
        lay.addWidget(sub)
        it.setSizeHint(w.sizeHint())
        self.table.addItem(it)
        self.table.setItemWidget(it, w)

    def row_note(self, p):
        k = self.k
        agents = model.cfg(k)["Agents"]
        if p is None:
            return f"{len(projects.loose(k))} 个主体 · 不是团队，右键主体可以挪进项目"
        lead = projects.lead(k, p)
        n = len(projects.children(k, p))
        return (f"总管：{(lead or {}).get('Name') or '还没有'} · {sum(1 for m in agents if m.get('ProjectId') == p['Id'])} 个主体" +
                (f" · {n} 个小项目" if n > 0 else ""))

    def select_row(self, project_id):
        """等于点了表里的那一行（测试、读屏软件用）。"""
        for i in range(self.table.count()):
            if self.table.item(i).data(ui.ID_ROLE) == (project_id or ""):
                self.table.setCurrentRow(i)
                return True
        return False

    def _table_changed(self, cur, _old):
        if self.loading or cur is None:
            return
        pid = cur.data(ui.ID_ROLE) or ""
        self.say("")
        # 等这次选择处理完再换，换的时候会重做这张表
        self.k.later(lambda: self.focus.show_team(pid))

    # ───────────────────────── 选中那一行的设置 ─────────────────────────

    def refresh_settings(self):
        k = self.k
        was = self.loading
        self.loading = True
        try:
            p = self.picked
            outside = p is None          # 选的是「没放进项目的主体」那一行（或者还没有项目）
            has = bool(projects.all_projects(k))
            self.new_sub_btn.setEnabled(not outside)
            if p is not None:
                boss = projects.lead(k, p)
                self.new_sub_btn.setToolTip(f"在项目「{p.get('Name')}」里面建一个小项目：它有自己的团队，总管" +
                                            (f"向「{p.get('Name')}」的总管「{boss.get('Name')}」汇报" if boss is not None else "直接对你负责（这个项目还没有总管）") +
                                            "。建的时候可以改放在哪里。")
            else:
                self.new_sub_btn.setToolTip("先在表里点一个项目，再在它里面建小项目。")
            self.scope_title.setText(projects.LOOSE_NAME if outside else f"项目「{projects.path_name(k, p)}」")
            self.scope_line.setVisible(has)
            self.scope_title.setVisible(has)
            self.loose_note.setVisible(outside and has)
            self.project_panel.setVisible(not outside)
            if not outside:
                if not self.name_box.hasFocus():
                    self.name_box.setText(p.get("Name") or "")
                if not self.folder_box.hasFocus():
                    self.folder_box.setText(p.get("Folder") or "")
                below = projects.descendants(k, p)
                places = [("", "最外层（不放进别的项目）")] + [(x["Id"], "放进「" + projects.path_name(k, x) + "」")
                                                    for x in projects.tree_order(k) if x is not p and not any(x is y for y in below)]
                ui.fill(self.parent_box, places, p.get("ParentProjectId") or "")
                members = [x for x in model.cfg(k)["Agents"] if x.get("ProjectId") == p["Id"]]
                leads = [(x["Id"], x.get("Name") or "") for x in members]
                if not p.get("LeadId"):
                    leads.insert(0, ("", "（还没有总管）"))
                ui.fill(self.lead_box, leads, p.get("LeadId") or "")
                outer = projects.outer_boss(k, p)
                depth = projects.depth(k, p) + (1 if projects.director(k) is not None else 0)
                lead = projects.lead(k, p)
                limit = access.max_depth()
                self.summary.setText(
                    (f"总管「{lead.get('Name')}」向{'你' if outer is None else '「' + (outer.get('Name') or '') + '」'}汇报。" if lead is not None else "") +
                    f"项目里有 {len(members)} 个主体，{len(projects.children(k, p))} 个小项目。" +
                    "放进项目、当总管都不会多给任何权限。" +
                    (f"⚠ 项目套得比较深：任务从最上面往下派，最多转 {limit} 层，这一层的成员可能接不到最上面派下来的活。"
                     if depth + 2 > limit else ""))
            problems = projects.problems(k)
            self.problem.setText("" if not problems else "要你看一下：\n· " + "\n· ".join(problems))
            self.problem.setVisible(bool(problems))
            self.load_rules()
        finally:
            self.loading = was

    def ask_then(self, title, question, apply):
        """项目的结构要变：先把框退回原来的样子，等这次选择处理完再问用户；用户点了“确定”才真的改。"""
        def run():
            self.refresh()
            if not focuses.ask_ok(self.k, title, question):
                return
            self.say(projects.attempt(apply))
            self.refresh()
        self.k.later(run)

    def _new_sub(self):
        """在选中的那个项目里面建小项目。"""
        p = self.picked
        if p is not None:
            self.new_project(p["Id"])

    def new_project(self, parent_id):
        result = project_dialog.run(self.k, self.window(), parent_id)
        if result is not None:
            self.focus.show_team(result["Id"])      # 建好就看它的团队
        return result

    def delete_project(self):
        p = self.picked
        if p is None:
            return
        if not dialogs.confirm(self.k, "删除项目", projects.delete_question(self.k, p), danger=True):
            return
        self.say(projects.attempt(lambda: projects.delete(self.k, p), "没有删："))

    def _parent_changed(self, _i):
        p = self.picked
        cid = ui.current_id(self.parent_box)
        if self.loading or p is None or cid is None or cid == (p.get("ParentProjectId") or ""):
            return
        self.ask_then("挪动项目", focuses.move_project_question(self.k, p, cid), lambda: projects.move_project(self.k, p, cid))

    def _lead_changed(self, _i):
        k = self.k
        p = self.picked
        cid = ui.current_id(self.lead_box)
        if self.loading or p is None or not cid or cid == (p.get("LeadId") or ""):
            return
        nxt = org.find(k, cid)
        if nxt is None:
            return
        self.ask_then("换总管", focuses.lead_question(k, p, nxt), lambda: projects.set_lead(k, p, nxt))

    def commit_name(self):
        """项目改名。空的、太长的退回原来的名字。"""
        p = self.picked
        if self.loading or p is None:
            return
        name = self.name_box.text().strip()
        if name == p.get("Name"):
            return
        if not name or len(name) > 40:
            self.name_box.setText(p.get("Name") or "")
            self.say("项目名称不能为空。" if not name else "项目名称太长了，请控制在 40 个字以内。")
            return
        old = p.get("Name")
        projects.rename(self.k, p, name)       # 会刷新这张表和“当前团队”
        self.say(f"项目「{old}」改名为「{name}」。")

    def commit_folder(self):
        p = self.picked
        if self.loading or p is None:
            return
        projects.set_folder(self.k, p, self.folder_box.text())

    def _pick_folder(self):
        p = self.picked
        if p is None:
            return
        got = dialogs.pick_folder(self.k, f"选择项目「{p.get('Name')}」的文件夹", p.get("Folder") or "")
        if got:
            self.folder_box.setText(got)
            projects.set_folder(self.k, p, got)

    def load_rules(self):
        c = model.cfg(self.k)
        was = self.loading
        self.loading = True
        try:
            self.deep_box.setChecked(bool(c.get("ViewAllDescendants", True)))
            self.review_box.setChecked(bool(c.get("RequireReview", True)))
            limit = int(c.get("SendBackLimit") or 0)
            index = LIMITS.index(limit) if limit in LIMITS else LIMITS.index(10)
            self.send_back_box.setCurrentIndex(len(LIMITS) if c.get("SendBackUnlimited") else index)
            self.send_back_box.setEnabled(bool(c.get("RequireReview", True)))
            if c.get("RequireReview", True):
                text = ("派过活的上级，要把每个下级的汇报验收通过或打回重做，都验收了才算做完；它不验收就想结束时，工作台会提醒它。" +
                        ("打回不限次数：只有你按「停止」才会停。" if c.get("SendBackUnlimited") else f"同一件事打回 {limit} 次还不合格，就停下来问你。"))
            else:
                text = "关着：下级做完就把结果交给上级，上级自己决定接着做什么（和以前一样）。"
            self.review_note.setText(text)
            steps = int(c.get("MaxSteps", 200) or 0)
            choices = sorted(set(STEP_LIMITS) | ({steps} if steps > 0 else set()))      # 手改成别的数的，也照实列出来
            self.steps_box.clear()
            for n in choices:
                self.steps_box.addItem(f"{n} 次", n)
            self.steps_box.addItem("不限（只有我按「停止」才停，可能花很多钱）", 0)
            self.steps_box.setCurrentIndex(self.steps_box.findData(steps))
        finally:
            self.loading = was

    def _deep_changed(self, on):
        if self.loading:
            return
        c = model.cfg(self.k)
        c["ViewAllDescendants"] = bool(on)
        store.audit(self.k, None, "用户让上级可以看所有层级的下级的会话" if on else "用户让上级只能看直接下级的会话", "已生效")
        store.save(self.k)
        self.k.bus.emit("team-rules")        # 「AI 明细」里“会话查看权限”的说明跟着变

    def _review_changed(self, on):
        if self.loading:
            return
        c = model.cfg(self.k)
        c["RequireReview"] = bool(on)
        store.audit(self.k, None, f"用户{'打开' if on else '关掉'}了上级验收", "已生效")
        store.save(self.k)
        self.k.bus.emit("team-rules")

    def _steps_changed(self, i):
        if self.loading or i < 0:
            return
        c = model.cfg(self.k)
        n = int(self.steps_box.itemData(i) or 0)
        if n == int(c.get("MaxSteps", 200) or 0):
            return
        c["MaxSteps"] = n
        store.audit(self.k, None, "用户把一轮最多连续用工具的次数设为" + ("不限" if n == 0 else f" {n} 次"), "已生效")
        store.save(self.k)
        self.k.bus.emit("team-rules")

    def _send_back_changed(self, i):
        if self.loading or i < 0:
            return
        c = model.cfg(self.k)
        c["SendBackUnlimited"] = i >= len(LIMITS)
        if i < len(LIMITS):
            c["SendBackLimit"] = LIMITS[i]
        store.audit(self.k, None, "用户把同一件事最多打回的次数设为" + ("不限" if c["SendBackUnlimited"] else f" {c['SendBackLimit']} 次"), "已生效")
        store.save(self.k)
        self.k.bus.emit("team-rules")


def create(ctx):
    return ProjectsView(ctx)
