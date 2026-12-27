"""
聊天框右边的「知识点框架」（2026-12-06 加的）：当前这个主体自己总结、整理的知识点树（数据和工具见 wp.agents.knowledge）。

知识点由 AI 自己写（不用开权限、不弹确认框）；用户在这里看、复制、删掉某条、让它总结整理一下、恢复到上次大改之前、清空。
每一轮开始时，整份框架都会放进它的系统提示里，所以它聊天、干活时一直“记得”这些。
"""
import html
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from wp.agents import context, knowledge
from wp.core import model, store
from wp.ui import dialogs, theme

ORGANIZE_PROMPT = ("请回顾我们这段对话，把里面值得长期记住的知识点总结进你的知识点框架，再整理一下结构"
                   "（合并重复的、调整层级、把标题写清楚）。整理完简单告诉我改了哪些。")
ROLE_ID = QtCore.Qt.ItemDataRole.UserRole + 1
RULE_TIP = ("写一条规范：像 skill 一样约束它做事的方向和内容。每一轮都放在它的提示最前面，"
            "要求它动手前对照、做完自查；它自己改不了、删不了。也可以右键已有的知识点“定为规范”。")
RULE_LABEL = ("第一行写标题（一句话说清这条规范管什么），下面几行写具体要求：要怎么做、不能怎么做、做完怎么检查。\n"
              "比如：\n交付前必须自测\n改完代码先跑相关的测试，全部通过才汇报；跑不了就说明原因。")
STATUS_RULE = "📌 你定的规范：它每一轮都必须照做，它自己改不了。\n\n"
STATUS_SUGGESTED = "💡 它建议定为规范，右键“采纳”才生效。\n\n"
EMPTY = ("还没有知识点。\n\n聊着聊着，它会自己把值得记住的东西（结论、你的偏好和约定、做法、踩过的坑）记进来、分好类；"
         "也可以点下面的「让它总结整理」，让它回顾这段对话、整理一遍。\n\n清空会话不会清掉这里。")

STYLE = f"""
#KnowledgePanel {{ background:{theme.SOFT}; border:1px solid {theme.LINE}; border-radius:10px; }}
#KnowledgePanel QLabel {{ background:transparent; }}
#KnowledgeTree {{ background:transparent; border:none; }}
#KnowledgeTree::item {{ padding:3px 2px; }}
#KnowledgeTree::item:selected {{ background:#E3EAFD; color:{theme.TEXT}; }}
#KnowledgeDetail {{ background:white; border:1px solid {theme.LINE}; border-radius:6px; padding:2px 4px; font-size:9pt; }}
#KnowledgeMore {{ border:none; background:transparent; color:{theme.SUB}; font-size:12pt; padding:0 4px; }}
#KnowledgeMore:hover {{ color:{theme.ACCENT}; }}
"""


def usable(k, agent):
    """它用得上知识点工具吗：(能不能, 不能时的原因)。"""
    ai = model.find_ai(k, (agent or {}).get("AiId"))
    if ai is None:
        return False, "它还没有绑定 AI。"
    if model.is_external(ai) and not model.is_claude_code(ai):
        return False, (f"它由外部智能体「{ai.get('Name')}」驱动，这类 AI 用不了知识点工具，不能自己记、自己整理"
                       "（你定的规范照样每一句都带给它）。")
    if not model.is_claude_code(ai) and not model.is_codex(ai) and ai.get("SupportsTools", True) is False:
        return False, "它绑定的模型没有开“工具调用”，没法自己记知识点。"
    return True, ""


class KnowledgePanel(QtWidgets.QFrame):
    organize = QtCore.Signal()          # 点了「让它总结整理」：聊天框把 ORGANIZE_PROMPT 发给它

    def __init__(self, k):
        super().__init__()
        self.k = k
        self.agent = None
        self.busy = False
        self.collapsed = set()          # 用户收起来的条目（按编号记）
        self.last_menu = None
        self.setObjectName("KnowledgePanel")
        self.setStyleSheet(STYLE)
        self.setMinimumWidth(190)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 8, 10)
        lay.setSpacing(6)

        head = QtWidgets.QHBoxLayout()
        head.setSpacing(4)
        title = QtWidgets.QLabel("📚 知识点框架")
        title.setStyleSheet("font-weight:bold;")
        head.addWidget(title)
        head.addStretch(1)
        self.more = QtWidgets.QPushButton("⋯")
        self.more.setObjectName("KnowledgeMore")
        self.more.setToolTip("复制、恢复到上次大改之前、清空")
        self.more.clicked.connect(self._more_menu)
        head.addWidget(self.more)
        lay.addLayout(head)

        self.sub = QtWidgets.QLabel()
        self.sub.setObjectName("KnowledgeSub")
        self.sub.setWordWrap(True)
        self.sub.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        lay.addWidget(self.sub)

        self.tree = QtWidgets.QTreeWidget()
        self.tree.setObjectName("KnowledgeTree")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setTextElideMode(QtCore.Qt.TextElideMode.ElideRight)
        self.tree.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._item_menu)
        self.tree.currentItemChanged.connect(lambda *_: self._show_detail())
        self.tree.itemExpanded.connect(lambda it: self.collapsed.discard(it.data(0, ROLE_ID)))
        self.tree.itemCollapsed.connect(lambda it: self.collapsed.add(it.data(0, ROLE_ID)))
        lay.addWidget(self.tree, 1)

        self.empty = QtWidgets.QLabel(EMPTY)
        self.empty.setObjectName("KnowledgeEmpty")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.empty.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; padding-top:6px;")
        lay.addWidget(self.empty, 1)

        self.detail = QtWidgets.QTextBrowser()
        self.detail.setObjectName("KnowledgeDetail")
        self.detail.setOpenLinks(False)
        self.detail.setMaximumHeight(150)
        self.detail.document().setDocumentMargin(2)
        self.detail.hide()
        lay.addWidget(self.detail)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(6)
        self.organize_btn = QtWidgets.QPushButton("让它总结整理")
        self.organize_btn.setObjectName("OrganizeBtn")
        self.organize_btn.clicked.connect(self.organize.emit)
        row.addWidget(self.organize_btn, 1)
        self.rule_btn = QtWidgets.QPushButton(knowledge.RULE_MARK + " 写规范")
        self.rule_btn.setObjectName("AddRuleBtn")
        self.rule_btn.setToolTip(RULE_TIP)
        self.rule_btn.clicked.connect(self.add_rule)
        row.addWidget(self.rule_btn)
        lay.addLayout(row)

    # ───────────── 显示 ─────────────

    def show_agent(self, agent):
        self.agent = agent
        self.refresh()

    def set_busy(self, busy):
        self.busy = bool(busy)
        self._refresh_button()

    def _selected_id(self):
        it = self.tree.currentItem()
        return it.data(0, ROLE_ID) if it is not None else None

    def refresh(self):
        a = self.agent
        items = knowledge.nodes(a) if a is not None else []
        keep = self._selected_id()
        self.tree.blockSignals(True)
        self.tree.clear()
        chosen = None

        def add(parent, nodes, base):
            nonlocal chosen
            for i, n in enumerate(nodes):
                path = base + (i + 1,)
                it = QtWidgets.QTreeWidgetItem([f"{knowledge.path_text(path)}  {knowledge._mark(n)}{n['Title']}"])
                it.setData(0, ROLE_ID, n.get("Id"))
                tip = (STATUS_RULE if n.get("Rule") else STATUS_SUGGESTED if n.get("Suggested") else "") + \
                    n["Title"] + ("\n\n" + n["Text"] if n.get("Text") else "")
                it.setToolTip(0, tip if len(tip) <= 1200 else tip[:1200] + "…")
                if n.get("Rule"):
                    font = it.font(0)
                    font.setBold(True)
                    it.setFont(0, font)
                    it.setForeground(0, QtGui.QBrush(QtGui.QColor(theme.ACCENT)))
                elif n.get("Suggested"):
                    it.setForeground(0, QtGui.QBrush(QtGui.QColor(theme.SUB)))
                if parent is None:
                    self.tree.addTopLevelItem(it)
                else:
                    parent.addChild(it)
                add(it, n.get("Children") or [], path)
                it.setExpanded(n.get("Id") not in self.collapsed)
                if keep and n.get("Id") == keep:
                    chosen = it

        add(None, items, ())
        if chosen is not None:
            self.tree.setCurrentItem(chosen)
        self.tree.blockSignals(False)
        self.tree.setVisible(bool(items))
        self.empty.setVisible(a is not None and not items)
        if a is None:
            self.sub.setText("还没有选 AI 主体。")
        else:
            when = knowledge.short_time(a.get("KnowledgeTime"))
            rules = len(knowledge.rules(items))
            asked = sum(1 for _, n, _, _ in knowledge.walk(items) if n.get("Suggested") and not n.get("Rule"))
            text = f"「{a.get('Name')}」自己总结、整理的" + (f" · 共 {knowledge.count(items)} 条" if items else "") + \
                   (f" · {rules} 条规范" if rules else "") + (f" · {asked} 条等你确认" if asked else "") + \
                   (f" · {when} 更新" if when and items else "")
            ok, why = usable(self.k, a)
            if rules and knowledge.rules_overflow(a):
                text += "\n⚠ 规范太长了，有几条只能把标题交给它（全文它要自己去查）。可以精简一下。"
            self.sub.setText(text + ("" if ok else "\n⚠ " + why))
        self._show_detail()
        self._refresh_button()

    def _refresh_button(self):
        a = self.agent
        ok, why = usable(self.k, a) if a is not None else (False, "")
        self.organize_btn.setEnabled(a is not None and ok and not self.busy)
        self.organize_btn.setToolTip(why if not ok else "它正在忙，等它做完这一轮再让它整理" if self.busy else
                                     "发一句话给它：回顾这段对话，把值得记住的知识点总结进框架，再整理一下结构")
        self.rule_btn.setEnabled(a is not None)

    def _show_detail(self):
        found = knowledge.find_id(knowledge.nodes(self.agent), self._selected_id()) if self.agent is not None else None
        if found is None:
            self.detail.hide()
            return
        path, n, _, _ = found
        esc = lambda s: html.escape(s or "").replace("\n", "<br>")      # noqa: E731
        when = knowledge.short_time(n.get("Time"))
        lock = knowledge.lock_of(knowledge.nodes(self.agent), path)
        status = ("📌 你定的规范：它每一轮都必须照做，它自己改不了。" if lock is n else
                  f"📌 是规范「{lock['Title']}」里的一部分：它必须照做，它自己改不了。" if lock is not None else
                  "💡 它建议把这条定为规范：右键“采纳”才生效。" if n.get("Suggested") else "")
        self.detail.setHtml((f"<span style='color:{theme.ACCENT}'>{esc(status)}</span><br>" if status else "")
                            + f"<b>{esc(knowledge.path_text(path) + '  ' + n['Title'])}</b><br>"
                            + (esc(n.get("Text")) if n.get("Text") else f"<span style='color:{theme.SUB}'>（没有要点）</span>")
                            + (f"<br><span style='color:{theme.SUB}'>{when} 记下或改过</span>" if when else ""))
        self.detail.show()
        # 高度跟着内容走（最多 150）：要点短的时候不空着一大块
        self.detail.document().setTextWidth(max(80, self.detail.viewport().width()))
        self.detail.setFixedHeight(int(min(150, self.detail.document().size().height() + 8)))

    # ───────────── 菜单 ─────────────

    def _item_menu(self, where):
        it = self.tree.itemAt(where)
        if it is None or self.agent is None:
            return
        found = knowledge.find_id(knowledge.nodes(self.agent), it.data(0, ROLE_ID))
        if found is None:
            return
        path, n, _, _ = found
        under = knowledge.count(n.get("Children") or [])
        nid = n.get("Id")
        lock = knowledge.lock_of(knowledge.nodes(self.agent), path)
        menu = QtWidgets.QMenu(self)

        def act(text, name, fn):
            action = menu.addAction(text)
            action.setObjectName(name)
            action.triggered.connect(fn)
            return action
        if n.get("Rule"):
            act("取消规范（变回普通知识点）", "UnsetRule", lambda: self._set_rule(nid, False))
        elif lock is None and n.get("Suggested"):
            act("💡 采纳：定为规范", "AcceptRule", lambda: self._set_rule(nid, True))
            act("不采纳这个建议", "DismissRule", lambda: self._dismiss(nid))
        elif lock is None:
            act("📌 定为规范（它必须照做）", "SetRule", lambda: self._set_rule(nid, True))
        act("修改…", "EditKnowledge", lambda: self._edit(nid))
        menu.addSeparator()
        menu.addAction("复制这条", lambda: QtGui.QGuiApplication.clipboard().setText(knowledge.markdown([n])))
        remove = menu.addAction("删掉这条" + (f"（连同下面 {under} 条）" if under else "") + "…")
        remove.setObjectName("RemoveKnowledge")
        remove.triggered.connect(lambda: self._remove(n.get("Id"), n["Title"], under))
        self.last_menu = menu
        menu.popup(self.tree.viewport().mapToGlobal(where))

    def _more_menu(self):
        a = self.agent
        items = knowledge.nodes(a) if a is not None else []
        menu = QtWidgets.QMenu(self)
        copy_all = menu.addAction("复制整个框架（Markdown）",
                                  lambda: QtGui.QGuiApplication.clipboard().setText(knowledge.markdown(knowledge.nodes(self.agent))))
        copy_all.setEnabled(bool(items))
        undo = knowledge.undo_of(a)
        if undo is not None:
            when = knowledge.short_time(undo.get("Time"))
            back = menu.addAction(f"恢复到「{undo.get('What') or '上次大改'}」之前" + (f"（{when}）" if when else ""))
            back.setObjectName("RestoreKnowledge")
            back.triggered.connect(self._restore)
        # 省 token 时（AI 接入里选的，见 wp.agents.context）：更早的对话整理成的进展摘要
        has_summary = bool(a is not None and (a.get("ContextSummary") or "").strip())
        summary = menu.addAction("看之前的进展摘要…" if has_summary else "还没有进展摘要（省 token 时聊久了才会整理）")
        summary.setObjectName("ShowContextSummary")
        summary.setEnabled(has_summary)
        summary.triggered.connect(self.show_summary)
        menu.addSeparator()
        clear = menu.addAction("清空知识点框架…")
        clear.setObjectName("ClearKnowledge")
        clear.setEnabled(bool(items))
        clear.triggered.connect(self._clear)
        self.last_menu = menu
        menu.popup(self.more.mapToGlobal(QtCore.QPoint(0, self.more.height())))

    def show_summary(self):
        """省 token 时工作台写的进展摘要：只能看、能清掉（清掉后下次整理从头写）。"""
        a = self.agent
        if a is None:
            return
        box = QtWidgets.QDialog(self)
        box.setObjectName("ContextSummaryDialog")
        box.setWindowTitle(f"「{a.get('Name')}」之前的进展摘要")
        lay = QtWidgets.QVBoxLayout(box)
        tip = QtWidgets.QLabel("更早的对话没有原样发给它，工作台把它们整理成了这段摘要，每一轮放在它的说明里。"
                               "最近几轮的原话、知识点框架另外照常带上。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        view = QtWidgets.QPlainTextEdit((a.get("ContextSummary") or "").strip())
        view.setObjectName("ContextSummaryText")
        view.setReadOnly(True)
        lay.addWidget(view, 1)
        row = QtWidgets.QHBoxLayout()
        forget = QtWidgets.QPushButton("清掉这份摘要…")
        forget.setObjectName("ForgetContextSummary")
        close = QtWidgets.QPushButton("关闭")
        close.setObjectName("CloseContextSummary")
        row.addWidget(forget)
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)

        def drop():
            if not dialogs.confirm(self.k, "清掉进展摘要", "清掉以后，更早的对话它就不记得了（知识点框架不受影响）。下次整理时从头写。",
                                   ok="清掉", danger=True):
                return
            context.forget(a)
            store.save(self.k)
            self.k.bus.emit("agent-changed", a.get("Id"))
            box.accept()
        forget.clicked.connect(drop)
        close.clicked.connect(box.accept)
        box.resize(600, 460)
        self.summary_dialog = box
        box.open()

    def _remove(self, node_id, title, under):
        if self.agent is None:
            return
        if not dialogs.confirm(self.k, "删掉知识点", f"删掉「{title}」" + (f"，连同下面的 {under} 条" if under else "") + "？",
                               ok="删掉", danger=True, detail="删掉以后可以在右上角“⋯”里恢复。"):
            return
        try:
            knowledge.user_remove(self.k, self.agent, node_id)
        except Exception:
            self.k.report(sys.exc_info(), "删掉知识点")

    # ───────────── 规范：只有用户能定、能改 ─────────────

    def _ask_entry(self, title, default=""):
        """让用户写一条（第一行标题，下面要点）：(标题, 要点) 或 None。"""
        def check(text):
            try:
                knowledge.parse_entry(text)
            except ValueError as e:
                return str(e)
            return None
        text = dialogs.text_input(self.k, title, RULE_LABEL, default=default, multiline=True, validate=check)
        if text is None:
            return None
        try:
            return knowledge.parse_entry(text)
        except ValueError:
            return None

    def add_rule(self):
        a = self.agent
        if a is None:
            return
        entry = self._ask_entry(f"给「{a.get('Name')}」写一条规范")
        if entry is None:
            return
        try:
            node = knowledge.user_add_rule(self.k, a, *entry)
        except Exception:
            self.k.report(sys.exc_info(), "写规范")
            return
        self._select(node.get("Id"))

    def _select(self, node_id):
        it = next((x for x in self._items() if x.data(0, ROLE_ID) == node_id), None)
        if it is not None:
            self.tree.setCurrentItem(it)

    def _items(self):
        out, stack = [], [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while stack:
            it = stack.pop(0)
            out.append(it)
            stack[:0] = [it.child(i) for i in range(it.childCount())]
        return out

    def _set_rule(self, node_id, on):
        if self.agent is None:
            return
        try:
            knowledge.user_set_rule(self.k, self.agent, node_id, on)
        except Exception:
            self.k.report(sys.exc_info(), "定为规范" if on else "取消规范")

    def _dismiss(self, node_id):
        if self.agent is None:
            return
        try:
            knowledge.user_dismiss(self.k, self.agent, node_id)
        except Exception:
            self.k.report(sys.exc_info(), "不采纳建议")

    def _edit(self, node_id):
        a = self.agent
        found = knowledge.find_id(knowledge.nodes(a), node_id) if a is not None else None
        if found is None:
            return
        n = found[1]
        entry = self._ask_entry(f"修改「{n['Title']}」", n["Title"] + ("\n" + n["Text"] if n.get("Text") else ""))
        if entry is None:
            return
        try:
            knowledge.user_edit(self.k, a, node_id, *entry)
        except Exception:
            self.k.report(sys.exc_info(), "修改知识点")

    def _restore(self):
        if self.agent is None:
            return
        try:
            knowledge.user_restore(self.k, self.agent)
        except Exception:
            self.k.report(sys.exc_info(), "恢复知识点框架")

    def _clear(self):
        a = self.agent
        if a is None or not knowledge.nodes(a):
            return
        if not dialogs.confirm(self.k, "清空知识点框架", f"清空「{a.get('Name')}」的整个知识点框架（{knowledge.count(knowledge.nodes(a))} 条）？",
                               ok="清空", danger=True, detail="清空以后可以在右上角“⋯”里恢复。"):
            return
        try:
            knowledge.user_clear(self.k, a)
        except Exception:
            self.k.report(sys.exc_info(), "清空知识点框架")
