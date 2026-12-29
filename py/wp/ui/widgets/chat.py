"""
AI 聊天方框（和 C# 版 ChatWidget 一样）：选哪个主体，就显示并延续哪个主体的会话。
会话属于主体本身，所以在别的栏目里再放一个聊天方框、选同一个主体，看到的是同一份记录。

- 上面：AgentBox 选主体；Info 说明由哪个 AI 驱动、上级是谁、是不是正在处理；「显示思考」开关（全局的，
  每个聊天方框上都有，一处改了别处跟着变）；「📚 知识点」开关（右边那一栏，开没开记在方框的 ShowKnowledge 里）；
  「会话查看权限 ▾」；「清空会话」。
- 中间：消息列表（chat_messages.MessageList）；右边可以拉开它自己总结、整理的知识点框架（chat_knowledge.KnowledgePanel）。
- 下面：AttachBtn（📎）+ Input + SendBtn。Enter 发送，Shift + Enter 换行。它在干活时：输入框空着 SendBtn 是“停止”，
  写了字就是“打断并发送”；旁边多一个 SteerBtn“插话”（不让它停下，做完手头这一步就把话交给它）。
- 附件：点 📎、把文件拖到会话框里、或者 Ctrl+V 粘贴截图 / 复制的文件，都附在下一句话上（输入框上面一排小牌子 AttachChip，
  点 × 去掉）。做成附件、发给 AI 的样子见 wp.agents.attachments。带附件的话不能插话：它在干活时只能“打断并发送”。
  测试时 k.runtime["pick_hook"]("files", 标题) 代替选文件的框。

只能选某个项目的 AI（方框的 ProjectOnly，「栏目架构图」右边那个）：主体只列出同一个栏目里项目架构图正在显示的那个项目的成员，
架构图换了项目（"project-arch-shown" 事件）就跟着换，每个项目上次选的是谁记在 ProjectAgents 里；「和它聊天」不会跳到这种方框。

真正干活的是 AI 引擎那一块（wp.agents.runner 的 send / steer / stop），这里只在用到时才去取；
还没搬过来时显示“AI 引擎还没搬过来”，不出错。消息、状态的变化都靠事件通知：
messages-changed、message-updated（流式输出）、busy-changed。
"""
import importlib
import inspect
import os
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from wp.agents import context, projects, usage
from wp.connect import effort
from wp.core import model, store
from wp.ui import dialogs, notify, theme
from wp.ui.widgets import chat_knowledge, chat_messages, pickers

STEER_TIP = ("不让它停下：等它做完手头这一步（比如正在跑的命令），就把这句话交给它，它会按你说的调整接下来要做的事。直接按 Enter 也是插话。"
             "它要是正在等下级交回（你直接交代给它的事），就不等了：下级转到后台接着做，它马上看你这句话，下级做完结果会自动交给它。")
EXTERNAL_STEER_TIP = "外部智能体没法边做边听：会先请它停下手头这一步，再把这句话交给它，之前做过的它都记得。直接按 Enter 也是插话。"
INTERRUPT_TIP = "马上停下手头的事（正在跑的命令会被终止，开着的确认框按拒绝算），再按这句话接着做。之前做过的它都记得。"
IDLE_INPUT_TIP = "Enter 发送，Shift + Enter 换行"
THINKING_TIP = ("在 AI 的回答上方显示它的思考过程（模型给了才有）。思考内容只给你看：不会再发给模型，别的主体也看不到。"
                "关掉后不显示，也不再记录。")
NO_ENGINE = "AI 引擎还没搬过来，暂时发不出去"
ATTACH_TIP = ("附上文件或图片，和下一句话一起发给 AI。也可以把文件拖到会话框里，或者按 Ctrl+V 粘贴截图。\n"
              "图片直接交给 AI 看（它用的模型要能看图）；代码、文本这类文字文件把内容附上；别的文件（PDF、Word 等）只告诉它文件在哪里。")
MAX_ATTACH = 10
KNOWLEDGE_TIP = ("看它自己总结、整理的知识点框架：对话里值得记住的东西，它会自己记下、分好类。"
                 "每一轮它都带着这份框架干活；清空会话也不会丢。")


def runner():
    return pickers.optional("wp.agents.runner")


def _takes(fn, name):
    """fn 收不收名叫 name 的参数（引擎那一块的 steer 可能有、也可能没有 interrupt）。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind == p.VAR_KEYWORD for p in params.values())


def parent_of(k, agent):
    return model.find_agent(k, (agent or {}).get("ParentId"))


def sees_by_rank(k, viewer, target):
    """viewer 按上下级本来就能看 target 的会话（和 C# 版 Org.SeesByRank 一样）。"""
    if viewer is None or target is None or viewer is target:
        return False
    if not model.cfg(k).get("ViewAllDescendants", True):
        return target.get("ParentId") == viewer.get("Id")
    seen, queue = set(), [a for a in model.cfg(k)["Agents"] if a.get("ParentId") == viewer.get("Id")]
    while queue:
        a = queue.pop()
        if a.get("Id") in seen or a is viewer:
            continue
        if a is target:
            return True
        seen.add(a.get("Id"))
        queue += [x for x in model.cfg(k)["Agents"] if x.get("ParentId") == a.get("Id")]
    return False


def local_files(mime):
    """拖进来 / 粘贴的东西里的本机文件路径。"""
    if mime is None or not mime.hasUrls():
        return []
    return [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and u.toLocalFile()]


class InputBox(QtWidgets.QPlainTextEdit):
    """输入框：Enter 发送（发出 submitted），Shift + Enter 换行；高度跟着内容变（34 ~ 150）。
    拖进来的文件、粘贴的图片（截图）、复制的文件不插成文字，交给会话框做成附件（files_given / image_given）。"""
    submitted = QtCore.Signal()
    files_given = QtCore.Signal(list)
    image_given = QtCore.Signal(object)

    def __init__(self):
        super().__init__()
        self.setObjectName("Input")
        self.setTabChangesFocus(True)
        self.setToolTip(IDLE_INPUT_TIP)
        self.setPlaceholderText("输入消息，Enter 发送，Shift + Enter 换行")
        self.setStyleSheet("QPlainTextEdit { border:none; background:transparent; }")
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.textChanged.connect(self._fit)
        self._fit()

    def keyPressEvent(self, e):
        if e.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            mods = e.modifiers() & ~QtCore.Qt.KeyboardModifier.KeypadModifier
            if mods == QtCore.Qt.KeyboardModifier.NoModifier:
                e.accept()
                self.submitted.emit()
                return
            if mods == QtCore.Qt.KeyboardModifier.ShiftModifier:
                e.accept()
                self.textCursor().insertText("\n")
                return
        super().keyPressEvent(e)

    def canInsertFromMimeData(self, source):
        if local_files(source) or (source.hasImage() and not source.hasText()):
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        files = local_files(source)
        if files:
            self.files_given.emit(files)
            return
        if source.hasImage() and not source.hasText():
            self.image_given.emit(QtGui.QImage(source.imageData()))
            return
        super().insertFromMimeData(source)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()

    def _fit(self):
        doc = self.document()
        lines = 0
        block = doc.begin()
        while block.isValid():
            layout = block.layout()
            lines += max(1, layout.lineCount() if layout is not None else 1)
            block = block.next()
        h = int(lines * self.fontMetrics().lineSpacing() + 2 * doc.documentMargin() + 6)
        self.setFixedHeight(max(34, min(150, h)))


class ChatView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.current = None
        self.note = ""              # 跟在 Info 后面的一句临时说明（比如“它正在停下，这句话还没发出去”）
        self.pending = None         # (主体编号, 话, 附件)：引擎不支持“打断”（或者带着附件）时，先停下、停下后再发的那句话
        self.attachments = []       # 附在下一句话上的文件、图片（wp.agents.attachments 做好的 dict）
        self.setObjectName("ChatWidget")
        self.setAcceptDrops(True)   # 文件拖到会话框的任何地方都行
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 12)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        label = QtWidgets.QLabel("AI 主体")
        label.setStyleSheet(f"color:{theme.SUB};")
        top.addWidget(label)
        self.agent_box = QtWidgets.QComboBox()
        self.agent_box.setObjectName("AgentBox")
        self.agent_box.setMinimumWidth(90)
        self.agent_box.setMaximumWidth(150)
        self.agent_box.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        self.agent_box.setToolTip("选一个 AI 主体，下面会自动调出它的会话")
        self.agent_box.activated.connect(self._picked)
        top.addWidget(self.agent_box)
        self.info = pickers.ElideLabel()
        self.info.setObjectName("Info")
        self.info.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; margin:0 6px;")
        top.addWidget(self.info, 1)
        self.thinking = QtWidgets.QCheckBox("显示思考")
        self.thinking.setObjectName("ThinkingToggle")
        self.thinking.setToolTip(THINKING_TIP)
        self.thinking.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        self.thinking.setChecked(bool(model.cfg(self.k).get("ShowThinking", True)))
        self.thinking.toggled.connect(self._thinking_toggled)
        top.addWidget(self.thinking)
        self.know_btn = QtWidgets.QPushButton("📚 知识点")
        self.know_btn.setObjectName("KnowledgeBtn")
        self.know_btn.setCheckable(True)
        self.know_btn.setToolTip(KNOWLEDGE_TIP)
        self.know_btn.setChecked(bool(self.widget.get("ShowKnowledge")))
        self.know_btn.toggled.connect(self._knowledge_toggled)
        top.addWidget(self.know_btn)
        self.grant = QtWidgets.QPushButton("会话查看权限 ▾")
        self.grant.setObjectName("GrantBtn")
        self.grant.setToolTip("决定这个主体可以看哪些其他主体的会话")
        theme.flag(self.grant, "flat")
        self.grant.clicked.connect(self._grant_menu)
        top.addWidget(self.grant)
        clear = QtWidgets.QPushButton("清空会话")
        clear.setObjectName("ClearBtn")
        theme.flag(clear, "flat")
        clear.clicked.connect(self.clear_session)
        top.addWidget(clear)
        for w in (self.thinking, self.know_btn, self.grant, clear):
            w.setMinimumWidth(w.sizeHint().width())        # 方框窄的时候挤的是 Info，按钮上的字不被截掉
        lay.addLayout(top)

        self.list = chat_messages.MessageList(self.k)
        self.knowledge = chat_knowledge.KnowledgePanel(self.k)
        self.knowledge.organize.connect(self._organize)
        self.split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.split.setObjectName("ChatSplit")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(8)
        self.split.addWidget(self.list)
        self.split.addWidget(self.knowledge)
        self.knowledge.setVisible(self.know_btn.isChecked())       # 放进去以后再显示，不然会单独成一个小窗口闪一下
        self.split.setStretchFactor(0, 3)
        self.split.setStretchFactor(1, 2)
        lay.addWidget(self.split, 1)

        box = QtWidgets.QFrame()
        box.setObjectName("InputFrame")
        box.setStyleSheet(f"#InputFrame {{ background:{theme.SOFT}; border:1px solid {theme.LINE}; border-radius:10px; }}"
                          f"#AttachChip {{ background:white; border:1px solid {theme.LINE}; border-radius:6px; }}"
                          "#AttachChip QLabel { background:transparent; border:none; font-size:9pt; }"
                          f"#AttachRemove {{ border:none; background:transparent; color:{theme.SUB}; padding:0 2px; }}"
                          f"#AttachRemove:hover {{ color:{theme.DANGER}; }}")
        outer = QtWidgets.QVBoxLayout(box)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.setSpacing(6)
        # 附在下一句话上的文件、图片：一排小牌子，每个可以点 × 去掉
        self.chips_box = QtWidgets.QWidget()
        self.chips_box.setObjectName("AttachChips")
        self.chips = QtWidgets.QHBoxLayout(self.chips_box)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(6)
        self.chips_box.hide()
        outer.addWidget(self.chips_box)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        outer.addLayout(row)
        self.attach_btn = QtWidgets.QPushButton("📎")
        self.attach_btn.setObjectName("AttachBtn")
        self.attach_btn.setFixedSize(34, 34)
        self.attach_btn.setToolTip(ATTACH_TIP)
        self.attach_btn.setAccessibleName("附上文件或图片")
        theme.flag(self.attach_btn, "flat")
        self.attach_btn.clicked.connect(self.pick_attachments)
        row.addWidget(self.attach_btn, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        self.input = InputBox()
        self.input.submitted.connect(self._enter)
        self.input.textChanged.connect(self.refresh_buttons)
        self.input.files_given.connect(self.add_files)
        self.input.image_given.connect(self.add_image)
        row.addWidget(self.input, 1)
        self.steer_btn = QtWidgets.QPushButton("插话")
        self.steer_btn.setObjectName("SteerBtn")
        self.steer_btn.setMinimumWidth(64)
        self.steer_btn.setFixedHeight(34)
        self.steer_btn.clicked.connect(lambda: self.steer(interrupt=False))
        self.steer_btn.hide()
        row.addWidget(self.steer_btn, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        self.send_btn = QtWidgets.QPushButton("发送")
        self.send_btn.setObjectName("SendBtn")
        theme.flag(self.send_btn, "primary")
        self.send_btn.setMinimumWidth(72)
        self.send_btn.setFixedHeight(34)
        self.send_btn.clicked.connect(self._send_clicked)
        row.addWidget(self.send_btn, 0, QtCore.Qt.AlignmentFlag.AlignBottom)
        lay.addWidget(box)

        on = lambda topic, fn: self.k.bus.on(topic, fn, self)
        on("messages-changed", self._messages_changed)
        on("message-updated", self._message_updated)
        on("busy-changed", self._busy_changed)
        on("agents-changed", self._agents_changed)
        on("agent-changed", lambda *_: self._agents_changed())
        on("projects-changed", lambda *_: self._scope_changed() if self.project_only else self.refresh())
        on("project-arch-shown", self._project_shown)
        on("ais-changed", lambda *_: self.refresh())
        on("show-thinking-changed", self._thinking_changed)
        on("message-withdrawn", self._withdrawn)
        on("knowledge-changed", self._knowledge_changed)
        on("unseen-changed", self._mark_new)
        on("chat-box-agent", self._set_from_outside)
        on("background-changed", self._background_changed)

        if self.project_only:
            self.agent_box.setToolTip("只能选这个项目里的 AI 主体（跟着同一个栏目里架构图选的项目走）")
            self._fill_agents()
            self._pick_for_project()
            return
        self._fill_agents()
        agent = model.find_agent(self.k, self.widget.get("AgentId"))
        if agent is None:
            # 还没选过，或选中的主体已被删除：默认选第一个没有上级的主体
            agents = model.cfg(self.k)["Agents"]
            agent = next((a for a in agents if parent_of(self.k, a) is None), agents[0] if agents else None)
            self.widget["AgentId"] = agent.get("Id") if agent else ""
            if agent is not None:
                self.ctx.save(soon=True)
        self.show_agent(agent)

    # ───────────── 选主体 ─────────────

    def _fill_agents(self):
        if self.project_only:
            pickers.fill_agents(self.k, self.agent_box, self.allowed(), self.widget.get("AgentId"))
        else:
            pickers.refill_agents(self.k, self.agent_box, self.widget.get("AgentId"))
        if not model.find_agent(self.k, self.widget.get("AgentId")):
            self.agent_box.setCurrentIndex(-1)
        self._mark_new()

    def _mark_new(self, *_):
        """下拉列表里：做完了事、你还没看的主体名字前面有个蓝点（wp.ui.notify）。"""
        pickers.mark_new(self.agent_box, notify.unseen(self.k))

    def _seen_now(self):
        """你正看着这个聊天方框（工作台在前面、这个栏目正显示）：它的新结果算看过了。"""
        try:
            a = self.current
            if a is not None and self.isVisibleTo(self.window()) and self.window().isActiveWindow():
                notify.seen(self.k, a.get("Id"))
        except RuntimeError:
            pass                    # 方框刚被删掉（换了布局、重新载入）

    def showEvent(self, e):
        super().showEvent(e)
        self.k.later(self._seen_now)        # 翻到这个栏目时

    def _set_from_outside(self, widget):
        """「和它聊天」、提示卡的「查看」把这个方框换成了别的主体（方框已经做好了，得自己跟着换）。"""
        if widget is not self.widget or self.project_only:
            return
        agent = model.find_agent(self.k, widget.get("AgentId"))
        if agent is not None and agent is not self.current:
            self._fill_agents()
            self.show_agent(agent)

    def _picked(self, index):
        agent = model.find_agent(self.k, self.agent_box.itemData(index))
        if agent is None or agent is self.current:
            return
        self.widget["AgentId"] = agent.get("Id")
        p = self.project() if self.project_only else None
        if p is not None:
            self.widget.setdefault("ProjectAgents", {})[p["Id"]] = agent.get("Id")
        self.ctx.save()
        self.show_agent(agent)

    # ───────────── 只能选某个项目的 AI ─────────────

    @property
    def project_only(self):
        return bool(self.widget.get("ProjectOnly"))

    def project(self):
        """跟着的项目：同一个栏目里项目架构图正在显示的那个；栏目里没有项目架构图时是第一个项目。"""
        k = self.k
        for w in (self.ctx.section or {}).get("Widgets", []):
            if model.kind_of(w) == "ProjectArch":
                p = projects.find(k, w.get("ProjectId"))
                if p is not None:
                    return p
        order = projects.tree_order(k)
        return order[0] if order else None

    def allowed(self):
        """能选的主体：一般是全部；ProjectOnly 时只有那个项目的成员。"""
        agents = model.cfg(self.k)["Agents"]
        if not self.project_only:
            return list(agents)
        p = self.project()
        return [a for a in agents if p is not None and a.get("ProjectId") == p["Id"]]

    def _pick_for_project(self):
        """项目换了、成员变了：现在这个主体不在项目里了，就换成这个项目上次选的、它的总管，或者第一个成员。"""
        allowed = self.allowed()
        if self.current is not None and any(a is self.current for a in allowed):
            self._fill_agents()
            self.refresh()
            return
        p = self.project()
        remembered = (self.widget.get("ProjectAgents") or {}).get(p["Id"]) if p else None
        agent = (next((a for a in allowed if a.get("Id") == remembered), None)
                 or next((a for a in allowed if p is not None and a.get("Id") == p.get("LeadId")), None)
                 or (allowed[0] if allowed else None))
        new_id = agent.get("Id") if agent else ""
        if self.widget.get("AgentId") != new_id:
            self.widget["AgentId"] = new_id
            self.ctx.save(soon=True)
        self._fill_agents()
        self.show_agent(agent)

    def _scope_changed(self):
        self._pick_for_project()

    def _project_shown(self, section_id, project_id=""):
        """同一个栏目里的项目架构图换了项目。"""
        if self.project_only and section_id == (self.ctx.section or {}).get("Id"):
            self._pick_for_project()

    def show_agent(self, agent):
        """切换到某个主体：调出它的会话。"""
        self.current = agent
        self.note = ""
        index = self.agent_box.findData(agent.get("Id")) if agent else -1
        self.agent_box.setCurrentIndex(index)
        self.list.set_agent(agent, self._empty_text())
        self.knowledge.show_agent(agent)
        self.knowledge.set_busy(agent is not None and model.is_busy(self.k, agent.get("Id")))
        self._knowledge_count()
        self.refresh()
        self._seen_now()

    def _agents_changed(self, *_):
        if self.project_only:
            return self._pick_for_project()          # 成员可能挪进、挪出了这个项目
        self._fill_agents()
        if self.current is not None and not any(a is self.current for a in model.cfg(self.k)["Agents"]):
            agent = model.find_agent(self.k, self.widget.get("AgentId"))
            if agent is None:
                agents = model.cfg(self.k)["Agents"]
                agent = next((a for a in agents if parent_of(self.k, a) is None), agents[0] if agents else None)
                self.widget["AgentId"] = agent.get("Id") if agent else ""
            self._fill_agents()
            self.show_agent(agent)
            return
        self.refresh()

    # ───────────── 事件 ─────────────

    def _is_current(self, agent_id):
        return self.current is not None and agent_id == self.current.get("Id")

    def _messages_changed(self, agent_id=None):
        if self._is_current(agent_id):
            self.list.sync()
            self.refresh()

    def _message_updated(self, agent_id=None, message=None):
        if self._is_current(agent_id):
            if message is None:
                self.list.sync()
            else:
                self.list.update_message(message)

    def _busy_changed(self, agent_id=None, busy=None):
        if self.pending and agent_id == self.pending[0] and not model.is_busy(self.k, agent_id):
            # 引擎不支持“打断”时：已经停下来了，把那句话发出去
            pending_id, text, atts = self.pending
            self.pending = None
            self.k.later(lambda: self._send_text(model.find_agent(self.k, pending_id), text, atts))
        if self._is_current(agent_id):
            self.note = ""
            self.list.refresh_all()         # 思考过程：干完活就收起来
            self.knowledge.set_busy(model.is_busy(self.k, agent_id))
            self.refresh()

    def _thinking_toggled(self, on):
        c = model.cfg(self.k)
        if bool(c.get("ShowThinking", True)) == on:
            return
        c["ShowThinking"] = on
        store.save(self.k)
        self.k.bus.emit("show-thinking-changed")

    def _thinking_changed(self, *_):
        on = bool(model.cfg(self.k).get("ShowThinking", True))
        if self.thinking.isChecked() != on:
            self.thinking.blockSignals(True)
            self.thinking.setChecked(on)
            self.thinking.blockSignals(False)
        self.list.refresh_all()

    # ───────────── 知识点框架 ─────────────

    def _knowledge_toggled(self, on):
        self.knowledge.setVisible(on)
        if on:
            self.knowledge.refresh()
            w = max(1, self.split.width())
            self.split.setSizes([w - min(320, w * 2 // 5), min(320, w * 2 // 5)])
        if bool(self.widget.get("ShowKnowledge")) != on:
            self.widget["ShowKnowledge"] = on
            self.ctx.save(soon=True)

    def _knowledge_changed(self, agent_id=None):
        if self._is_current(agent_id):
            self.knowledge.refresh()
            self._knowledge_count()

    def _knowledge_count(self):
        n = chat_knowledge.knowledge.count(chat_knowledge.knowledge.nodes(self.current)) if self.current is not None else 0
        self.know_btn.setText(f"📚 知识点 {n}" if n else "📚 知识点")
        self.know_btn.setMinimumWidth(self.know_btn.sizeHint().width())

    def _organize(self):
        """「让它总结整理」：发一句话给它（和用户自己打字发的一样，会话里看得到）。"""
        a = self.current
        if a is None:
            return
        if model.is_busy(self.k, a.get("Id")):
            return self._set_note(" · 它正在忙，等它做完这一轮再让它整理知识点")
        if model.find_ai(self.k, a.get("AiId")) is None:
            dialogs.info(self.k, "需要先绑定 AI", "还没有可用的 AI。请点击左下角的「设置」绑定至少一个 AI。")
            return
        if runner() is None:
            return self._set_note(" · " + NO_ENGINE)
        self._send_text(a, chat_knowledge.ORGANIZE_PROMPT)

    # ───────────── 显示 ─────────────

    def _empty_text(self):
        if self.current is None and self.project_only:
            p = self.project()
            return ("还没有项目。请到「AI 团队」里新建项目。" if p is None else
                    f"项目「{p.get('Name')}」里还没有 AI 主体。\n到「AI 团队」里给这个项目加成员，就能在这里和它们聊。")
        if self.current is None:
            return "还没有 AI 主体。请到「AI 团队」里新建一个。"
        return f"这是「{self.current.get('Name')}」的会话，现在还是空的。\n在下面输入内容开始。"

    def refresh(self):
        a = self.current
        self.list.set_empty_text(self._empty_text())
        if a is None:
            self.info.set_full("")
            self.send_btn.setEnabled(False)
            self.steer_btn.hide()
            return
        k = self.k
        ai = model.find_ai(k, a.get("AiId"))
        problem = ""
        if ai is not None:
            try:
                ais = pickers.optional("wp.ui.settings.ais")
                problem = ais.problem(k, ai) if ais else ""
            except Exception:
                k.report(sys.exc_info(), "检查 AI 接入")
        name = ai.get("Name") if ai else ""
        boss = parent_of(k, a)
        text = ("还没有绑定 AI" if ai is None
                else f"⚠ {name} {problem}，请到「设置」补上" if problem
                else f"由 Claude Code（{name}）驱动" if model.is_claude_code(ai)
                else f"由 Codex（{name}）驱动" if model.is_codex(ai)
                else f"由外部智能体 {name} 驱动" if model.is_external(ai)
                else f"由 {name} 驱动")
        text += f" · 上级：{boss.get('Name')}" if boss else ""
        level = effort.value(effort.for_turn(ai, a)) if ai is not None and not problem else ""
        if level:                   # 它现在想多深：AI 接入里固定的，或者它自己的档位（它自己调的、你在「AI 明细」里定的）
            text += f" · 思考：{model.effort_label(level)}" + ("" if effort.fixed(ai) else "（它自己的档位）")
        if ai is not None and not problem:      # 每次交给它多少以前的聊天（AI 接入里选的，见 wp.agents.context）
            try:
                short = context.describe(k, a, ai)[0]
            except Exception:
                short = ""
                k.report(sys.exc_info(), "算上下文大小")
            text += " · " + short if short else ""
            text += " · " + usage.short(a["LastUsage"]) if a.get("LastUsage") else ""      # 上一轮真实用了多少
        if self.project_only:
            p = self.project()
            text = (f"项目「{p.get('Name')}」 · " if p else "") + text
        text += " · 正在处理…" if model.is_busy(k, a.get("Id")) else ""
        text += self._background_text(a)
        if runner() is None:
            text += " · " + NO_ENGINE
        text += self.note
        self.info.set_full(text)
        self.send_btn.setEnabled(True)
        self.refresh_buttons()

    def _background_changed(self, boss_id=None, sub_id=None):
        if self._is_current(boss_id) or self._is_current(sub_id):
            self.refresh()

    def _background_text(self, a):
        """上级不等了、转到后台接着做的那些（wp.agents.background）：上级这边写出谁还在后台做；下级那边写明点停止只停它。"""
        bg = pickers.optional("wp.agents.background")
        if bg is None:
            return ""
        try:
            subs = bg.of_boss(self.k, a.get("Id"))
            boss = bg.boss_of(self.k, a.get("Id"))
        except Exception:
            return ""
        text = ""
        if subs:
            text += " · 后台还在做：" + "、".join(f"「{s.get('Name', '')}」" for s in subs) + "（做完结果自动交回）"
        if boss is not None:
            text += f" · 在后台做「{boss.get('Name', '')}」交下来的事（点停止只停它）"
        return text

    def refresh_buttons(self):
        """按钮跟着状态变：没在干活时是“发送”。在干活时，输入框空着是“停止”，写了字就是“打断并发送”，旁边多一个“插话”。"""
        a = self.current
        if a is None:
            return
        busy = model.is_busy(self.k, a.get("Id"))
        typed = bool(self.input.toPlainText().strip()) or bool(self.attachments)
        self.send_btn.setText("发送" if not busy else "打断并发送" if typed else "停止")
        if not busy:
            self.send_btn.setToolTip("")
        elif typed:
            self.send_btn.setToolTip(INTERRUPT_TIP)
        else:
            self.send_btn.setToolTip(("停下这一轮。它在做上级交下来的事：上级的整轮（连同其他下级）也会一起停下"
                                      if self._stops_boss(a) else "停下这一轮（连同它交给下级的部分）")
                                     + ("。已经转到后台的下级不会停：要停就到它们自己的会话里点停止" if self._background_text(a).startswith(" · 后台") else ""))
        self.steer_btn.setVisible(busy)
        self.steer_btn.setEnabled(typed and not self.attachments)       # 带附件的话不能插话，只能“打断并发送”
        ai = model.find_ai(self.k, a.get("AiId"))
        external = model.is_external(ai) and not model.is_claude_code(ai)
        self.steer_btn.setToolTip(EXTERNAL_STEER_TIP if external else STEER_TIP)
        self.input.setToolTip(IDLE_INPUT_TIP if not busy
                              else "它正在处理：Enter 插话（外部智能体会先停下手头这一步，再听你说），Shift + Enter 换行" if external
                              else "它正在处理：Enter 插话（不让它停下，做完手头这一步就交给它），Shift + Enter 换行")

    def _stops_boss(self, a):
        r = runner()
        fn = getattr(r, "stops_boss", None) if r else None
        try:
            return bool(fn(self.k, a.get("Id"))) if fn else False
        except Exception:
            return False

    def _set_note(self, text):
        self.note = text
        self.refresh()

    # ───────────── 发送、插话、停止 ─────────────

    def _enter(self):
        if self.current is not None and model.is_busy(self.k, self.current.get("Id")):
            self.steer(interrupt=False)
        else:
            self.send()

    def _send_clicked(self):
        a = self.current
        if a is not None and model.is_busy(self.k, a.get("Id")):
            # 空着是“停止”，写了字（或者附了文件）是“打断并发送”
            if not self.input.toPlainText().strip() and not self.attachments:
                self.stop()
            else:
                self.steer(interrupt=True)
        else:
            self.send()

    def stop(self):
        a = self.current
        r = runner()
        if a is None:
            return
        if r is None:
            return self._set_note(" · " + NO_ENGINE)
        try:
            r.stop(self.k, a.get("Id"))
        except Exception:
            self.k.report(sys.exc_info(), "停止")

    def send(self):
        a = self.current
        text = self.input.toPlainText().strip()
        atts = list(self.attachments)
        if a is None or (not text and not atts) or model.is_busy(self.k, a.get("Id")):
            return
        if model.find_ai(self.k, a.get("AiId")) is None:
            dialogs.info(self.k, "需要先绑定 AI", "还没有可用的 AI。请点击左下角的「设置」绑定至少一个 AI。")
            return
        if runner() is None:
            return self._set_note(" · " + NO_ENGINE)
        if atts and not _takes(runner().send, "attachments"):
            return self._set_note(" · AI 引擎还不支持附件，请去掉附件再发")
        self.input.clear()
        self.set_attachments([])
        self._send_text(a, text, atts)

    def _send_text(self, agent, text, atts=None):
        r = runner()
        if agent is None or r is None:
            return
        self.note = ""
        if agent is self.current:
            self.list.to_end()
        try:
            result = r.send(self.k, agent.get("Id"), text, attachments=atts) if atts else r.send(self.k, agent.get("Id"), text)
        except Exception as e:
            # 出错或被停止的原因一般已经写进会话里了；没写进去的（比如它正忙）在这里说一句，话放回输入框
            self.k.report(sys.exc_info(), "发送消息")
            self._put_back(agent, text, atts)
            self._set_note(f" · 没发出去：{e}")
            return
        if atts and result is False:
            # 它又忙起来了（带附件的话不能当插话）：话和附件放回去
            self._put_back(agent, text, atts)
            self._set_note(" · 它正在处理别的事，带附件的消息等它做完再发")
            return
        self.refresh()

    def _put_back(self, agent, text, atts):
        if agent is not self.current:
            return
        if text and not self.input.toPlainText().strip():
            self.input.setPlainText(text)
        if atts and not self.attachments:
            self.set_attachments(atts)

    def steer(self, interrupt):
        """它在干活时插话：话交给正在进行的这一轮。交出去了就清空输入框。"""
        a = self.current
        text = self.input.toPlainText().strip()
        atts = list(self.attachments)
        if a is None or (not text and not atts):
            return False
        r = runner()
        if r is None:
            self._set_note(" · " + NO_ENGINE)
            return False
        if atts and not interrupt:
            self._set_note(" · 带附件的话不能插话：点「打断并发送」，或者等它做完再发")
            return False
        fn = getattr(r, "steer", None)
        if interrupt and (atts or fn is None or not _takes(fn, "interrupt")):
            # 引擎没有“打断”，或者带着附件（插话只能交文字）：先停下，停下后马上把这句话连同附件发给它
            self.pending = (a.get("Id"), text, atts)
            self.input.clear()
            self.set_attachments([])
            try:
                r.stop(self.k, a.get("Id"))
            except Exception:
                self.k.report(sys.exc_info(), "打断并发送")
            self._set_note(" · 正在让它停下，停下后马上发送这句话")
            return True
        if fn is None:
            self._set_note(" · AI 引擎还不支持插话，请等它做完再发")
            return False
        before = len(a.get("Messages") or [])
        try:
            result = fn(self.k, a.get("Id"), text, interrupt=True) if interrupt else fn(self.k, a.get("Id"), text)
        except Exception as e:
            self.k.report(sys.exc_info(), "插话")
            self._set_note(f" · 插话没送到：{e}")
            return False
        # 交出去了，会话里会多出这句话（和 C# 版一样）；没多出来、只回了一句说明的，当作没交出去
        grew = len(a.get("Messages") or []) > before
        said = result.strip() if isinstance(result, str) else ""
        if result is False or (said and not grew):
            # 它正在停下：话留在输入框里，等它停下再发
            hint = f" · {said}" if said else " · 它正在停下，这句话还没发出去，等它停下后再发送"
            if not self.note.endswith(hint):
                self._set_note(hint)
            return False
        self.input.clear()
        self.list.to_end()
        self._set_note("")
        return True

    # ───────────── 附件 ─────────────

    def pick_attachments(self):
        paths = dialogs.pick_files(self.k, "选要发给 AI 的文件或图片")
        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        """把几个本机文件做成附件，附在下一句话上。做不成的在上面说一句原因。"""
        attaching = importlib.import_module("wp.agents.attachments")
        problems = []
        added = []
        for path in paths:
            if len(self.attachments) + len(added) >= MAX_ATTACH:
                problems.append(f"一次最多附 {MAX_ATTACH} 个")
                break
            try:
                added.append(attaching.from_file(self.k, path))
            except ValueError as e:
                problems.append(str(e))
            except Exception as e:
                self.k.report(sys.exc_info(), "附上文件")
                problems.append(f"「{os.path.basename(str(path))}」附不上：{e}")
        if added:
            self.set_attachments(self.attachments + added)
        self._set_note((" · " + "；".join(problems)) if problems else "")
        self.input.setFocus()

    def add_image(self, img):
        """粘贴的图片（截图）。"""
        attaching = importlib.import_module("wp.agents.attachments")
        if len(self.attachments) >= MAX_ATTACH:
            return self._set_note(f" · 一次最多附 {MAX_ATTACH} 个")
        try:
            att = attaching.from_image(self.k, img, "截图.png")
        except Exception as e:
            self.k.report(sys.exc_info(), "粘贴图片")
            return self._set_note(f" · 图片附不上：{e}")
        self.set_attachments(self.attachments + [att])
        self._set_note("")

    def _withdrawn(self, agent_id, text, atts=None):
        """撤回了一句话：正看着这个主体、输入框又是空的，就把那句话（和它的附件）放回去，改了可以再发。"""
        a = self.current
        if a is None or a.get("Id") != agent_id or self.input.toPlainText().strip() or self.attachments:
            return
        self.input.setPlainText(text or "")
        if atts:
            self.set_attachments(atts)
        cursor = self.input.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()
        self._set_note(" · 撤回了，原话放回输入框了，可以改了再发")

    def set_attachments(self, atts):
        """换掉附件，重画输入框上面那排小牌子。"""
        self.attachments = list(atts)
        while self.chips.count():
            item = self.chips.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        attaching = importlib.import_module("wp.agents.attachments")
        for i, a in enumerate(self.attachments):
            chip = QtWidgets.QFrame()
            chip.setObjectName("AttachChip")
            chip.setProperty("index", i)
            cl = QtWidgets.QHBoxLayout(chip)
            cl.setContentsMargins(6, 2, 2, 2)
            cl.setSpacing(4)
            if a.get("Kind") == "image":
                pix = QtGui.QPixmap(a.get("Path") or "")
                if not pix.isNull():
                    icon = QtWidgets.QLabel()
                    icon.setPixmap(pix.scaled(28, 28, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                              QtCore.Qt.TransformationMode.SmoothTransformation))
                    cl.addWidget(icon)
            name = QtWidgets.QLabel(attaching.label(a))
            name.setObjectName("AttachName")
            cl.addWidget(name)
            x = QtWidgets.QPushButton("×")
            x.setObjectName("AttachRemove")
            x.setToolTip("不附这个了")
            x.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            x.clicked.connect(lambda _=False, a=a: self.remove_attachment(a))
            cl.addWidget(x)
            chip.setToolTip((a.get("Source") or a.get("Path") or "") +
                            ("\n这种文件 AI 看不了内容，只告诉它文件在哪里" if a.get("Kind") == "file" else ""))
            self.chips.addWidget(chip)
        self.chips.addStretch(1)
        self.chips_box.setVisible(bool(self.attachments))
        self.refresh_buttons()

    def remove_attachment(self, att):
        self.set_attachments([a for a in self.attachments if a is not att])

    def dragEnterEvent(self, e):
        if local_files(e.mimeData()) or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if local_files(e.mimeData()) or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = local_files(e.mimeData())
        if files:
            self.add_files(files)
        elif e.mimeData().hasImage():
            self.add_image(QtGui.QImage(e.mimeData().imageData()))
        e.acceptProposedAction()

    # ───────────── 清空会话、会话查看权限 ─────────────

    def clear_session(self):
        a = self.current
        if a is None or model.is_busy(self.k, a.get("Id")) or not a.get("Messages"):
            return
        if not dialogs.confirm(self.k, "清空会话", f"确定清空「{a.get('Name')}」的全部会话吗？清空后它会忘记之前聊过的内容，无法恢复。"
                               + ("\n\n它的知识点框架会留着，不受影响。" if chat_knowledge.knowledge.nodes(a) else "")):
            return
        a["Messages"].clear()
        a["AcpSessionId"] = ""          # 由外部智能体驱动时，让对方那边也从头开始，否则它还记得
        context.forget(a)               # 省 token 时写的进展摘要也一起清掉
        store.save(self.k)
        self.k.bus.emit("messages-changed", a.get("Id"))

    def _grant_menu(self):
        a = self.current
        if a is None:
            return
        menu = self.grant_menu(a)
        menu.popup(self.grant.mapToGlobal(QtCore.QPoint(0, self.grant.height())))

    def grant_menu(self, agent):
        """一个小菜单：勾选这个主体额外可以查看哪些主体的会话（勾选框点了菜单不关，可以连着勾几个）。"""
        k = self.k
        menu = QtWidgets.QMenu(self)
        menu.setObjectName("GrantMenu")
        head = menu.addAction(f"允许「{agent.get('Name')}」查看这些主体的会话：")
        head.setEnabled(False)
        menu.addSeparator()
        from wp.agents import projects
        others = [x for x in model.cfg(k)["Agents"] if x is not agent and projects.same_team(k, agent, x)]     # 大项目之间互相隔离
        if not others:
            menu.addAction("（同一个大项目里没有别的主体）").setEnabled(False)
        for other in others:
            by_rank = sees_by_rank(k, agent, other)
            box = QtWidgets.QCheckBox(other.get("Name", "") + ("（它的下级，本来就能看）" if by_rank else ""))
            box.setObjectName("GrantItem")
            box.setStyleSheet("QCheckBox { padding:5px 16px; }")
            box.setChecked(by_rank or other.get("Id") in (agent.get("ExtraViewIds") or []))
            box.setEnabled(not by_rank)
            act = QtWidgets.QWidgetAction(menu)
            act.setDefaultWidget(box)
            menu.addAction(act)

            def toggled(on, other=other):
                ids = agent.setdefault("ExtraViewIds", [])
                if on and other.get("Id") not in ids:
                    ids.append(other.get("Id"))
                elif not on and other.get("Id") in ids:
                    ids.remove(other.get("Id"))
                store.audit(k, agent, f"用户{'授权' if on else '取消授权'}查看「{other.get('Name')}」的会话", "已生效")
                store.save(k)
                k.bus.emit("agent-changed", agent.get("Id"))
            box.toggled.connect(toggled)
        return menu


def create(ctx):
    return ChatView(ctx)
