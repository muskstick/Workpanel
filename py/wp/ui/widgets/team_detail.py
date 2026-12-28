"""
AI 明细（和 C# 版 Views/OrgDetailView 一样）：同一个栏目的「AI 团队层级」里选中的主体（见 wp.ui.team.focus），
它的名称、职责、驱动它的 AI、所属项目、上级和各项权限。上面的下拉框也能直接选这个团队里的主体，所以没有层级方框时也能用。
权限默认都是关的；打开“完全放开”之类的危险项之前都会先弹框把后果说清楚。

把每一项填进框里在 team_detail_fields.py，说明文字和警告在 team_summaries.py。
"""
from PySide6 import QtWidgets

from wp.agents import org, projects
from wp.core import model, store
from wp.ui import dialogs, theme
from wp.ui.team import access
from wp.ui.team import focus as focuses
from wp.ui.team import ui
from wp.ui.widgets import team_detail_fields as fields
from wp.ui.widgets import team_summaries as summaries

CODE_CHOICES = ["不允许（默认）", "只能查看", "可以修改，每次都先问我", "可以直接修改（自动备份原文件）"]


class DetailView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.focus = focuses.get(self.k, ctx.section)
        self.loading = False
        self.emitting = False           # 自己发出的 agent-changed：不用回头再整个刷新（免得冲掉正在打的字）
        self.shown_id = ""              # 现在显示的主体（跟着 focus.selected）
        self.name_before = ""           # 显示的主体改名之前的名字：改成重名的话退回去
        self.name_for = ""
        self.dir_before = ""
        self.setObjectName("OrgDetailView")
        self._build()
        bus = self.k.bus
        bus.on("agents-changed", self._agents_changed, self)
        bus.on("agent-changed", self._agent_changed, self)
        bus.on("projects-changed", self._agents_changed, self)
        bus.on("team-select", self._focus_changed, self)
        bus.on("team-show", lambda sid, _pid="": sid == self.focus.sid and self.refresh(), self)
        bus.on("team-rename", self._rename_requested, self)
        bus.on("team-rules", self.refresh, self)
        for topic in ("servers-changed", "mcp-changed", "ais-changed"):
            bus.on(topic, self.refresh, self)
        self.focus.check(quiet=True)
        self.shown_id = self.focus.st["Selected"]
        self.refresh()

    # ───────────────────────── 画出来 ─────────────────────────

    def _build(self):
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(14, 0, 14, 12)
        outer.setSpacing(4)
        top = QtWidgets.QHBoxLayout()
        t = QtWidgets.QLabel("主体")
        t.setStyleSheet("font-weight:600;")
        top.addWidget(t)
        self.pick = ui.combo("AgentPick", "选一个这个团队里的主体；在「AI 团队层级」里点方框也一样")
        self.pick.setAccessibleName("选择主体")
        top.addWidget(self.pick, 1)
        outer.addLayout(top)
        # 刚才的操作结果（改名没改成、挪到别的项目、删除……）
        self.tip = ui.note("", "DetailTip", theme.ACCENT)
        self.tip.hide()
        outer.addWidget(self.tip)
        self.none_label = ui.note("在「AI 团队层级」里点一个方框（或者在上面选一个主体），这里就显示它的职责、上级和各项权限。", "NoSelection")
        outer.addWidget(self.none_label)

        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        lay.setContentsMargins(0, 2, 6, 8)
        lay.setSpacing(4)
        lay.addWidget(ui.label("名称", kind="field"))
        self.name_box = QtWidgets.QLineEdit()
        self.name_box.setObjectName("NameBox")
        lay.addWidget(self.name_box)
        lay.addWidget(ui.label("职责（它负责什么、该怎么做事）", kind="field"))
        self.role_box = QtWidgets.QPlainTextEdit()
        self.role_box.setObjectName("RoleBox")
        self.role_box.setMinimumHeight(62)
        self.role_box.setMaximumHeight(150)
        lay.addWidget(self.role_box)
        lay.addWidget(ui.label("由哪个 AI 驱动", kind="field"))
        self.ai_box = ui.combo("AiBox")
        lay.addWidget(self.ai_box)
        # 这个主体自己的思考档位（主体的 "Effort"）：它自己能用 set_effort 调，你也可以在这里定、改回去
        self.effort_label = ui.label("思考程度（这个主体平时想多深；它自己觉得需要时也可以调）", kind="field")
        lay.addWidget(self.effort_label)
        self.effort_box = ui.combo("AgentEffortBox")
        lay.addWidget(self.effort_box)
        self.effort_note = ui.note("", "AgentEffortNote")
        lay.addWidget(self.effort_note)
        # 什么时候压缩上下文（主体的 "CompactAt"；外部智能体没有）：它自己能用 set_compact 调，你也可以在这里定
        self.compact_label = ui.label("什么时候压缩上下文（一轮里超过这么多，就把前面的内容压缩成摘要）", kind="field")
        lay.addWidget(self.compact_label)
        self.compact_box = ui.combo("AgentCompactBox")
        lay.addWidget(self.compact_box)
        self.compact_note = ui.note("", "AgentCompactNote")
        lay.addWidget(self.compact_note)
        lay.addWidget(ui.label("所属项目", kind="field"))
        self.project_box = ui.combo("ProjectBox")
        lay.addWidget(self.project_box)
        self.project_note = ui.note("", "ProjectNote")
        lay.addWidget(self.project_note)
        lay.addWidget(ui.label("上级", kind="field"))
        self.parent_box = ui.combo("ParentBox")
        lay.addWidget(self.parent_box)
        holder, self.create_sub_box = ui.check("允许它申请新建自己的下级（每次都先问我）", "CreateSubBox")
        lay.addWidget(holder)
        self.team_summary = ui.note("", "TeamSummary")
        lay.addWidget(self.team_summary)

        # ═════════ 它的权限：每一类各管各的 ═════════
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("它的权限"))
        lay.addWidget(ui.note("下面每一类各管各的、互不影响：本机的权限不管服务器，服务器的权限不管本机；会话查看、交流只管它和别的主体之间。"
                              "新主体一开始全都不允许（只有上下级之间默认能直接沟通）。", "PermIntro"))

        # 1. 本机（这台电脑）
        lay.addWidget(ui.heading("🖥 本机（这台电脑）：修改项目文件、运行命令"))
        lay.addWidget(ui.note("只管这台电脑上的文件和命令，和下面的服务器无关。先选工作目录：没有工作目录，文件和命令的工具一样都不会给它。",
                              "LocalNote"))
        self.dir_label = ui.label("工作目录（它只能碰这个文件夹里的东西）", "DirLabel", kind="field")
        lay.addWidget(self.dir_label)
        row = QtWidgets.QHBoxLayout()
        self.dir_box = QtWidgets.QLineEdit()
        self.dir_box.setObjectName("DirBox")
        browse = QtWidgets.QPushButton("选择…")
        browse.setObjectName("BrowseBtn")
        row.addWidget(self.dir_box, 1)
        row.addWidget(browse)
        lay.addLayout(row)
        # 本机权限没配好（开了权限却没选工作目录、文件夹不在了、工作目录是整个盘）：见 access.setup_warning
        self.dir_warn = ui.note("", "DirWarn", theme.DANGER)
        self.dir_warn.hide()
        lay.addWidget(self.dir_warn)
        lay.addWidget(ui.label("文件：能做到哪一步", kind="field"))
        self.code_box = ui.combo("CodeBox")
        self.code_box.addItems(CODE_CHOICES)
        lay.addWidget(self.code_box)
        holder, self.cmd_box = ui.check("允许它请求运行命令（每条都要我确认）", "CmdBox")
        lay.addWidget(holder)
        holder, self.full_local_box = ui.check("完全放开本机：在这台电脑上改文件、运行命令都直接做，不再问我", "FullLocalBox", theme.DANGER)
        lay.addWidget(holder)
        # 本机放开了、服务器还没放开：说清楚这个勾不管服务器，列出还会先问的那几台
        self.full_local_server_note = ui.note("", "FullLocalServerNote", theme.DANGER)
        self.full_local_server_note.setContentsMargins(22, 0, 0, 0)
        self.full_local_server_note.hide()
        lay.addWidget(self.full_local_server_note)
        self.code_summary = ui.note("", "CodeSummary")
        lay.addWidget(self.code_summary)

        # 2. 服务器（远程）
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("🌐 服务器（远程）：在服务器上看文件、改文件、运行命令"))
        lay.addWidget(ui.note("只管下面这些服务器，和本机的权限互不影响：本机「完全放开」不会放开服务器，服务器的权限也不会让它碰这台电脑。"
                              "默认一台都不能用，每台能做到哪一步分别选。服务器在「设置 → 服务器」里添加。", "ServerNote"))
        self.server_list = QtWidgets.QWidget()
        self.server_list.setObjectName("ServerGrantList")
        QtWidgets.QVBoxLayout(self.server_list).setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.server_list)
        self.server_summary = ui.note("", "ServerGrantSummary")
        lay.addWidget(self.server_summary)
        # 上面勾的是“它自己能用哪几台”；要让它给下级分服务器，是下面这个开关（两件事分开管）
        holder, self.assign_servers_box = ui.check(
            "允许它把服务器分给直接下级（不用每次问我，以后新加的服务器也算；最高到“改文件、运行命令”，改动照样每次问我；不能给“完全放开”；我设的它改不了）", "AssignServersBox")
        lay.addWidget(holder)

        # 3. 会话查看
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("👁 会话查看：能看谁的聊天记录"))
        self.view_summary = ui.note("", "ViewSummary")
        lay.addWidget(self.view_summary)
        lay.addWidget(ui.label("额外允许它查看（默认都不允许；只列同一个大项目里的，大项目之间互相隔离）", kind="field"))
        self.grant_list = QtWidgets.QWidget()
        self.grant_list.setObjectName("GrantList")
        QtWidgets.QVBoxLayout(self.grant_list).setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.grant_list)

        # 4. 交流
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("💬 交流：能直接找谁说话"))
        self.talk_default = ui.note("", "TalkDefault")          # 上下级默认就能沟通：列出是谁（见 team_detail_fields）
        lay.addWidget(self.talk_default)
        lay.addWidget(ui.note("下面勾上的同事，它也可以不经过上级、直接把话发给对方并拿回回复。对方用自己的权限做事，改文件、运行命令照样按对方的设置问你。"
                              "只管这一个方向：要两个主体互相找，两边都要勾。", "TalkNote"))
        lay.addWidget(ui.label("另外允许它直接找的同事（默认都不允许；只列同一个大项目里的）", kind="field"))
        self.talk_list = QtWidgets.QWidget()
        self.talk_list.setObjectName("TalkList")
        QtWidgets.QVBoxLayout(self.talk_list).setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.talk_list)

        # 5. 面板
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("🧩 面板：栏目里的便签、待办、布局等"))
        holder, self.panel_box = ui.check("允许它查看和修改面板上的内容（每次修改都先问我，架构图除外）", "PanelBox")
        lay.addWidget(holder)
        lay.addWidget(ui.note("「项目架构图」不需要这个权限：在项目里的主体都能看、改自己大项目里各个项目的架构图，改动直接生效、不再每次问你"
                              "（挂程序、脚本文件除外；画布上能一次撤销它这一轮的改动）；"
                              "它所在项目的图（方框、连线、挂的资料）每一轮都会自动带给它。", "ArchNote"))
        lay.addWidget(ui.note("「知识点框架」也不需要开权限：每个主体都能自己总结、整理自己的知识点（在聊天框右上角点「知识点」就能看），"
                              "改的只是它自己的笔记，不会每次问你；大改之前会留一份底，随时可以恢复。"
                              "你还可以把知识点定为📌规范（或者自己写一条）：规范每一轮都放在它的提示最前面，它必须照做、自己改不了，"
                              "它只能提议，你点头才生效。", "KnowledgeNote"))
        self.panel_summary = ui.note("", "PanelSummary")
        lay.addWidget(self.panel_summary)

        # 6. 外部服务
        lay.addWidget(ui.line())
        lay.addWidget(ui.heading("🔌 外部服务（MCP）"))
        lay.addWidget(ui.note("默认一个都不允许。勾上后，它就能使用该服务提供的工具。服务在「设置 → MCP 服务」里添加。"))
        self.mcp_list = QtWidgets.QWidget()
        self.mcp_list.setObjectName("McpList")
        QtWidgets.QVBoxLayout(self.mcp_list).setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.mcp_list)

        lay.addWidget(ui.line())
        self.chat_btn = QtWidgets.QPushButton("和它聊天")
        self.chat_btn.setObjectName("ChatBtn")
        theme.flag(self.chat_btn, "primary")
        lay.addWidget(self.chat_btn)
        self.delete_btn = QtWidgets.QPushButton("删除这个主体")
        self.delete_btn.setObjectName("DeleteAgentBtn")
        theme.flag(self.delete_btn, "danger")
        lay.addWidget(self.delete_btn)
        lay.addStretch(1)
        self.detail = ui.scroll(inner)
        self.detail.setObjectName("Detail")
        outer.addWidget(self.detail, 1)

        self.pick.currentIndexChanged.connect(self._pick_changed)
        self.name_box.textEdited.connect(self._name_edited)
        self.name_box.editingFinished.connect(self.commit_name)
        self.role_box.textChanged.connect(self._role_edited)
        self.ai_box.currentIndexChanged.connect(self._ai_changed)
        self.effort_box.currentIndexChanged.connect(self._effort_changed)
        self.compact_box.currentIndexChanged.connect(self._compact_changed)
        self.project_box.currentIndexChanged.connect(self._project_changed)
        self.parent_box.currentIndexChanged.connect(self._parent_changed)
        self.create_sub_box.toggled.connect(self._create_sub_changed)
        self.assign_servers_box.toggled.connect(self._assign_servers_changed)
        self.code_box.currentIndexChanged.connect(self._code_changed)
        self.dir_box.textEdited.connect(self._dir_edited)
        self.dir_box.editingFinished.connect(self._dir_finished)
        browse.clicked.connect(self._browse)
        self.cmd_box.toggled.connect(self._cmd_changed)
        self.full_local_box.toggled.connect(self._full_local_changed)
        self.panel_box.toggled.connect(self._panel_changed)
        self.chat_btn.clicked.connect(self._chat)
        self.delete_btn.clicked.connect(self._delete)

    # ───────────────────────── 跟着变 ─────────────────────────

    @property
    def shown(self):
        return org.find(self.k, self.shown_id) if self.shown_id else None

    def say(self, text):
        ui.say(self.tip, text)

    def changed(self, a, whole=False):
        """改了显示的主体的一项：存盘（打字的话过一会儿再存），告诉别的方框（层级上的名字、标记跟着变）。"""
        if whole:
            store.save(self.k)
        else:
            store.save_soon(self.k)
        self.emitting = True
        try:
            self.k.bus.emit("agent-changed", a.get("Id") or "")
        finally:
            self.emitting = False

    def refresh(self, *_):
        fields.refresh(self)

    def _agents_changed(self):
        self.focus.check()
        sel = self.focus.st["Selected"]
        if sel != self.shown_id:
            self.commit_name()
            self.shown_id = sel
        self.refresh()

    def _agent_changed(self, agent_id=""):
        if self.emitting:
            # 自己改的（正在打名字、职责……）：只更新说明和上面的下拉框，别的框不动，免得冲掉正在打的字
            was = self.loading
            self.loading = True
            try:
                fields.refresh_pick(self)
            finally:
                self.loading = was
            fields.refresh_summaries(self)
            return
        self.refresh()

    def _focus_changed(self, sid, aid=""):
        if sid != self.focus.sid:
            return
        self.commit_name()          # 换选之前先把正在改的名字定下来（重名就退回）
        self.shown_id = aid or ""
        self.say("")
        self.refresh()

    def _rename_requested(self, sid, aid=""):
        """刚新建的主体：光标放进名称框，马上就能改名。"""
        if sid != self.focus.sid or aid != self.shown_id:
            return

        def go():
            if aid == self.shown_id and self.isVisible():
                self.name_box.setFocus()
                self.name_box.selectAll()
        self.k.later(go)

    def _pick_changed(self, _i):
        aid = ui.current_id(self.pick)
        if self.loading or not aid or aid == self.shown_id:
            return
        self.focus.select(org.find(self.k, aid))

    # ───────────────────────── 名称、职责、AI、工作目录 ─────────────────────────

    def _name_edited(self, text):
        a = self.shown
        if a is None or self.loading:
            return
        a["Name"] = text
        self.changed(a)

    def commit_name(self):
        """改名改完了（离开名称框，或者换选别的主体之前）：和别的主体重名（派活、看会话都按名字找人）就退回原来的名字。"""
        a = self.shown
        if a is None or a.get("Name") == self.name_before:
            return
        why = projects.name_problem(self.k, a, a.get("Name"))
        if why:
            a["Name"] = self.name_before
            self.loading = True
            self.name_box.setText(self.name_before)
            self.loading = False
            self.say("名称没有改：" + why + "。")
            self.changed(a, whole=True)
            return
        self.name_before = a.get("Name") or ""
        store.save(self.k)

    def _role_edited(self):
        a = self.shown
        if a is None or self.loading:
            return
        a["Role"] = self.role_box.toPlainText()
        self.changed(a)

    def _ai_changed(self, _i):
        a = self.shown
        if a is None or self.loading:
            return
        a["AiId"] = ui.current_id(self.ai_box) or ""
        self.changed(a, whole=True)

    def _effort_changed(self, _i):
        a = self.shown
        if a is None or self.loading:
            return
        level = ui.current_id(self.effort_box) or ""
        if level == (a.get("Effort") or ""):
            return
        if level:
            a["Effort"] = level
        else:
            a.pop("Effort", None)
        store.audit(self.k, a, "用户把它平时的思考程度设为" + (f"「{model.effort_label(level)}」" if level else "不另外定"), "已生效")
        self.changed(a, whole=True)

    def _compact_changed(self, _i):
        from wp.agents import context
        a = self.shown
        if a is None or self.loading:
            return
        raw = ui.current_id(self.compact_box)
        if raw is None:
            return
        value = int(raw) if raw != "" else None
        if value == a.get("CompactAt"):
            return
        if value is None:
            a.pop("CompactAt", None)
        else:
            a["CompactAt"] = value
        ai = model.find_ai(self.k, a.get("AiId"))
        store.audit(self.k, a, "用户把它什么时候压缩上下文设为" + (context.compact_text(value, ai) if value is not None else "不另外定"), "已生效")
        self.changed(a, whole=True)

    def _dir_edited(self, text):
        a = self.shown
        if a is None or self.loading:
            return
        a["WorkDir"] = text
        self.changed(a)

    def _dir_finished(self):
        """用户自己改了工作目录：不再算“按项目文件夹自动填的”（外部智能体从此按它干活）。"""
        a = self.shown
        if a is None:
            return
        if (a.get("WorkDir") or "") != self.dir_before and a.get("WorkDirFromProject"):
            a.pop("WorkDirFromProject", None)
            self.changed(a, whole=True)
        self.dir_before = a.get("WorkDir") or ""

    def _browse(self):
        a = self.shown
        if a is None:
            return
        got = dialogs.pick_folder(self.k, f"选择「{a.get('Name')}」可以访问的文件夹", a.get("WorkDir") or "")
        if got:
            a["WorkDir"] = got
            a.pop("WorkDirFromProject", None)        # 用户自己选的
            self.dir_before = got
            self.changed(a, whole=True)
            self.refresh()

    # ───────────────────────── 所属项目、上级 ─────────────────────────

    def _project_changed(self, _i):
        """显示的主体挪到别的项目（连同它下面的人）。先把框退回原来的样子，等这次选择处理完再问；点了“确定”才挪。"""
        a = self.shown
        cid = ui.current_id(self.project_box)
        if self.loading or a is None or cid is None or cid == (a.get("ProjectId") or ""):
            return
        k = self.k

        def run():
            self.refresh()
            if not org.exists(k, a):
                return
            if not focuses.ask_ok(k, "挪到别的项目", focuses.move_question(k, a, cid, True)):
                return
            self.say(projects.attempt(lambda: projects.move_agent(k, a, cid)))
            self.refresh()
        k.later(run)

    def _parent_changed(self, _i):
        a = self.shown
        cid = ui.current_id(self.parent_box)
        if self.loading or a is None or cid is None:
            return
        boss = org.find(self.k, cid)
        if cid == (a.get("ParentId") or "") or (cid and boss is None):
            return
        # 和画布上连线一样：记下来可以撤销（「AI 团队层级」下面的「撤销」），并说清楚改了什么
        text = self.focus.change_parent(a, boss)
        self.say(text)
        self.k.later(self.refresh)      # change_parent 没改成时，框要退回原来的样子

    def _create_sub_changed(self, on):
        a = self.shown
        if self.loading or a is None or bool(a.get("CanCreateSubordinates")) == on:
            return
        a["CanCreateSubordinates"] = on
        store.audit(self.k, a, f"用户{'允许' if on else '取消允许'}它申请新建下级", "已生效")
        self.changed(a, whole=True)

    def _assign_servers_changed(self, on):
        a = self.shown
        if self.loading or a is None or bool(a.get("CanAssignServers")) == on:
            return
        a["CanAssignServers"] = on
        store.audit(self.k, a, f"用户{'允许' if on else '取消允许'}它把服务器分给直接下级" +
                    ("" if on else "（它以前分出去的跟着失效）"), "已生效")
        self.changed(a, whole=True)

    # ───────────────────────── 文件、命令、完全放开 ─────────────────────────

    def _code_changed(self, i):
        a = self.shown
        if self.loading or a is None or i < 0 or a.get("FullLocal"):
            return
        a["CodeAccess"] = access.CODE_LEVELS[i]
        store.audit(self.k, a, "用户调整了文件权限", str(i))
        self.changed(a, whole=True)

    def _cmd_changed(self, on):
        a = self.shown
        if self.loading or a is None or a.get("FullLocal") or bool(a.get("AllowCommands")) == on:
            return
        a["AllowCommands"] = on
        self.changed(a)

    def _full_local_changed(self, on):
        a = self.shown
        if self.loading or a is None or bool(a.get("FullLocal")) == on:
            return
        k = self.k
        if not on:
            a["FullLocal"] = False
            store.audit(k, a, "用户关掉了本机的完全放开", "已生效")
            self.changed(a, whole=True)
            self.refresh()
            return
        # 打开之前先把后果讲清楚：先把勾去掉，用户在提示框里点了“确定”才真的打开。
        # 提示框等这次点击处理完再弹，不在勾选框自己的事件里套一个对话框。
        self.loading = True
        self.full_local_box.setChecked(False)
        self.loading = False

        def run():
            if self.shown is not a or a.get("FullLocal") or not org.exists(k, a):
                return
            if not summaries.confirm_full_local(k, a):
                return
            a["FullLocal"] = True
            store.audit(k, a, "用户对它完全放开了本机权限（改文件、运行命令都不再询问）", "已生效")
            self.changed(a, whole=True)
            self.refresh()
        k.later(run)

    # ───────────────────────── 服务器、面板、MCP、额外查看 ─────────────────────────

    def set_server_level(self, a, server, index):
        """把它对一台服务器的权限设成下拉框里的第 index 项（最后一项是“完全放开”），存盘并记下来。"""
        level = 3 if index == summaries.FULL_LEVEL else index
        a["Servers"] = [g for g in a.get("Servers") or [] if g.get("ServerId") != server.get("Id")]
        if level > 0:
            a["Servers"].append({"ServerId": server["Id"], "Access": access.SERVER_LEVELS[level], "NoConfirm": index == summaries.FULL_LEVEL})
        store.audit(self.k, a, f"用户把它对服务器「{server.get('Name')}」的权限设为“{access.access_text(a, server)}”", "已生效")
        self.changed(a, whole=True)     # 层级里方框上的“完全放开”标记、别处的明细跟着变

    def server_level_changed(self, a, server, box):
        def level():
            return summaries.FULL_LEVEL if access.unconfirmed(a, server) else access.access_of(a, server)
        index = max(0, min(box.currentIndex(), summaries.FULL_LEVEL))
        if self.loading or index == level():
            return
        if index != summaries.FULL_LEVEL:
            self.set_server_level(a, server, index)
            fields.refresh_summaries(self)
            return
        # 完全放开之前先把后果讲清楚：先退回原来那一档，用户在提示框里点了“确定”才真的放开。
        self.loading = True
        box.setCurrentIndex(level())
        self.loading = False
        k = self.k

        def run():
            if self.shown is not a or level() == summaries.FULL_LEVEL or not any(s is server for s in model.cfg(k)["Servers"]):
                return
            if not summaries.confirm_full_server(k, a, server):
                return
            self.set_server_level(a, server, summaries.FULL_LEVEL)
            self.refresh()      # 下拉框重新按存好的那一档显示
        k.later(run)

    def _panel_changed(self, on):
        a = self.shown
        if self.loading or a is None or bool(a.get("PanelAccess")) == on:
            return
        a["PanelAccess"] = on
        store.audit(self.k, a, f"用户{'允许' if on else '取消允许'}它查看和修改面板", "已生效")
        self.changed(a, whole=True)

    def grant_view(self, a, other, on):
        ids = [x for x in a.get("ExtraViewIds") or [] if x != other["Id"]]
        if on:
            ids.append(other["Id"])
        a["ExtraViewIds"] = ids
        store.audit(self.k, a, f"用户{'授权' if on else '取消授权'}查看「{other.get('Name')}」的会话", "已生效")
        self.changed(a, whole=True)

    def grant_talk(self, a, other, on):
        ids = [x for x in a.get("TalkIds") or [] if x != other["Id"]]
        if on:
            ids.append(other["Id"])
        a["TalkIds"] = ids
        store.audit(self.k, a, f"用户{'允许' if on else '不再允许'}它直接找「{other.get('Name')}」商量", "已生效")
        self.changed(a, whole=True)

    def grant_mcp(self, a, server, on):
        ids = [x for x in a.get("McpServerIds") or [] if x != server["Id"]]
        if on:
            ids.append(server["Id"])
        a["McpServerIds"] = ids
        store.audit(self.k, a, f"用户{'授权' if on else '取消授权'}使用 MCP 服务「{server.get('Name')}」", "已生效")
        self.changed(a, whole=True)

    # ───────────────────────── 聊天、删除 ─────────────────────────

    def _chat(self):
        a = self.shown
        if a is not None:
            self.k.bus.emit("chat-with", a["Id"])

    def _delete(self):
        a = self.shown
        if a is None:
            return
        self.commit_name()
        said = self.focus.delete(a, False)
        if said is not None:
            self.say(said)


def create(ctx):
    return DetailView(ctx)
