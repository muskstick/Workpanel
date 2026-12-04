"""
「设置 → MCP 服务」（同 C# McpView）：添加、连接、查看每个服务提供了哪些工具。

左边是已添加的服务（名字 + 连接状态），右边改选中的那个：名称、连接方式（在本机启动一个程序 / 连接一个网址）、
启动命令、参数（一行一个）、环境变量（加密保存）、工作目录；或者地址、请求头（加密保存）；启用、使用它的工具前不用问我；
“连接并读取工具”“断开”“删除这个服务”；状态和工具清单。还可以从别处给的 JSON 配置导入。

改了就存盘（打字时稍等一下再存）并发出「mcp-changed」。连接状态由 wp.connect.mcp 放在 k.runtime 里，变了也会发「mcp-changed」。
"""

import shiboken6
from PySide6 import QtCore, QtWidgets

from wp.connect import mcp
from wp.core import model, secret, store
from wp.ui import dialogs, theme

IMPORT_TEMPLATE = '{\n  "mcpServers": {\n    "名称": {\n      "command": "npx",\n      "args": ["-y", "某个-mcp-包"]\n    }\n  }\n}'
GREEN = "#1E8E4E"


def _card():
    card = QtWidgets.QFrame()
    card.setObjectName("Card")
    return card


def _label(text):
    lab = QtWidgets.QLabel(text)
    lab.setProperty("field", "true")
    lab.setWordWrap(True)
    return lab


def _note(text, name=None):
    lab = QtWidgets.QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{theme.SUB}; font-size:8pt; margin-top:3px;")
    if name:
        lab.setObjectName(name)
    return lab


def _alive(w):
    try:
        return w is not None and shiboken6.isValid(w)
    except Exception:
        return False


def _page_state(k):
    return k.state.setdefault("mcp_page", {"selected": None})


def build(k):
    return McpPage(k)


class McpPage(QtWidgets.QWidget):
    def __init__(self, k):
        super().__init__()
        self.k = k
        self.loading = False
        self.setObjectName("McpPage")
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 20)
        outer.setSpacing(14)

        # ───── 左边：已添加的服务 ─────
        left = _card()
        left.setFixedWidth(290)
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        title = QtWidgets.QLabel("已添加的 MCP 服务")
        title.setStyleSheet("font-weight:600; font-size:11pt;")
        ll.addWidget(title)
        self.empty = QtWidgets.QLabel("还没有添加任何服务。添加之后，还要到「AI 团队」里勾选哪些主体可以用它。")
        self.empty.setObjectName("EmptyHint")
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet(f"color:{theme.SUB}; margin:6px 4px;")
        ll.addWidget(self.empty)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("ServerList")
        self.list.setStyleSheet("QListWidget { border:none; background:transparent; } "
                                "QListWidget::item { padding:8px 10px; border-radius:8px; margin:2px 0; } "
                                "QListWidget::item:selected { background:#E9EFFF; color:#1E2330; }")
        self.list.currentRowChanged.connect(self._selected)
        ll.addWidget(self.list, 1)
        add = QtWidgets.QPushButton("＋ 添加 MCP 服务")
        add.setObjectName("McpAddBtn")
        theme.flag(add, "primary")
        add.clicked.connect(self._add)
        ll.addWidget(add)
        imp = QtWidgets.QPushButton("从 JSON 配置导入…")
        imp.setObjectName("ImportBtn")
        imp.setToolTip("很多 MCP 服务的说明里会给一段 mcpServers 配置，粘贴进来即可")
        imp.clicked.connect(self._import)
        ll.addWidget(imp)
        ll.addWidget(_note("MCP 服务是给 AI 提供额外工具的外部程序或网站。它能做什么由它自己决定，工作台只能决定“谁可以用它”和“用之前要不要问你”。"
                           "请只添加你信任的来源。"))
        outer.addWidget(left)

        # ───── 右边：选中服务的设置 ─────
        right = _card()
        rl = QtWidgets.QStackedLayout(right)
        self.none = QtWidgets.QLabel("在左侧选择一个服务，或添加一个新的。")
        self.none.setObjectName("NoSelection")
        self.none.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.none.setStyleSheet(f"color:{theme.SUB};")
        rl.addWidget(self.none)
        self.form_scroll = QtWidgets.QScrollArea()
        self.form_scroll.setObjectName("Form")
        self.form_scroll.setWidgetResizable(True)
        rl.addWidget(self.form_scroll)
        self.stack = rl
        outer.addWidget(right, 1)
        self._build_form()

        k.bus.on("mcp-changed", self._refresh_status, owner=self)
        self._fill_list(_page_state(k).get("selected"))

    # ───────── 表单 ─────────

    def _build_form(self):
        form = QtWidgets.QWidget()
        f = QtWidgets.QVBoxLayout(form)
        f.setContentsMargins(22, 16, 22, 22)
        f.setSpacing(2)
        row = QtWidgets.QHBoxLayout()
        col1 = QtWidgets.QVBoxLayout()
        col1.addWidget(_label("名称（自己起，方便辨认）"))
        self.name = QtWidgets.QLineEdit()
        self.name.setObjectName("McpNameBox")
        self.name.textChanged.connect(lambda t: self._set("Name", t))
        col1.addWidget(self.name)
        col2 = QtWidgets.QVBoxLayout()
        col2.addWidget(_label("连接方式"))
        self.transport = QtWidgets.QComboBox()
        self.transport.setObjectName("TransportBox")
        self.transport.addItem("在本机启动一个程序（最常见）", "stdio")
        self.transport.addItem("连接一个网址", "http")
        self.transport.currentIndexChanged.connect(self._transport_changed)
        col2.addWidget(self.transport)
        row.addLayout(col1, 1)
        row.addSpacing(14)
        row.addLayout(col2, 1)
        f.addLayout(row)

        # 本机程序
        self.stdio_panel = QtWidgets.QWidget()
        self.stdio_panel.setObjectName("StdioPanel")
        sp = QtWidgets.QVBoxLayout(self.stdio_panel)
        sp.setContentsMargins(0, 0, 0, 0)
        sp.setSpacing(2)
        sp.addWidget(_label("启动命令（例如 npx、uvx、python、node，或某个 exe 的完整路径）"))
        self.command = QtWidgets.QLineEdit()
        self.command.setObjectName("McpCommandBox")
        self.command.setStyleSheet(f"font-family:{theme.MONO}, '{theme.FONT}';")
        self.command.textChanged.connect(lambda t: self._set("Command", t))
        sp.addWidget(self.command)
        sp.addWidget(_label("参数（一行一个，照着服务的说明填）"))
        self.args = QtWidgets.QPlainTextEdit()
        self.args.setObjectName("McpArgsBox")
        self.args.setFixedHeight(84)
        self.args.setStyleSheet(f"font-family:{theme.MONO}, '{theme.FONT}';")
        self.args.textChanged.connect(self._args_changed)
        sp.addWidget(self.args)
        sp.addWidget(_label("环境变量（选填，一行一个：名称=值。常用来放令牌，会加密保存）"))
        self.env = QtWidgets.QPlainTextEdit()
        self.env.setObjectName("McpEnvBox")
        self.env.setFixedHeight(64)
        self.env.setStyleSheet(f"font-family:{theme.MONO}, '{theme.FONT}';")
        self.env.textChanged.connect(lambda: self._set_secret("Env", self.env.toPlainText()))
        sp.addWidget(self.env)
        sp.addWidget(_label("工作目录（选填，留空则用你的用户文件夹）"))
        self.work_dir = QtWidgets.QLineEdit()
        self.work_dir.setObjectName("McpWorkDirBox")
        self.work_dir.textChanged.connect(lambda t: self._set("WorkDir", t))
        sp.addWidget(self.work_dir)
        f.addWidget(self.stdio_panel)

        # 网址
        self.http_panel = QtWidgets.QWidget()
        self.http_panel.setObjectName("HttpPanel")
        hp = QtWidgets.QVBoxLayout(self.http_panel)
        hp.setContentsMargins(0, 0, 0, 0)
        hp.setSpacing(2)
        hp.addWidget(_label("地址（例如 https://example.com/mcp）"))
        self.url = QtWidgets.QLineEdit()
        self.url.setObjectName("McpUrlBox")
        self.url.textChanged.connect(lambda t: self._set("Url", t))
        hp.addWidget(self.url)
        hp.addWidget(_label("请求头（选填，一行一个：名称: 值。常用来放令牌，会加密保存）"))
        self.headers = QtWidgets.QPlainTextEdit()
        self.headers.setObjectName("McpHeadersBox")
        self.headers.setFixedHeight(64)
        self.headers.setStyleSheet(f"font-family:{theme.MONO}, '{theme.FONT}';")
        self.headers.textChanged.connect(lambda: self._set_secret("Headers", self.headers.toPlainText()))
        hp.addWidget(self.headers)
        hp.addWidget(_note("例如　Authorization: Bearer 你的令牌　。需要网页登录授权（OAuth）的服务目前连不了。"))
        f.addWidget(self.http_panel)

        f.addSpacing(12)
        self.enabled = QtWidgets.QCheckBox("启用这个服务")
        self.enabled.setObjectName("McpEnabledBox")
        self.enabled.toggled.connect(lambda v: self._set("Enabled", bool(v)))
        f.addWidget(self.enabled)
        f.addSpacing(6)
        self.auto = QtWidgets.QCheckBox("使用它的工具前不用问我")
        self.auto.setObjectName("McpAutoApproveBox")
        self.auto.toggled.connect(lambda v: self._set("AutoApprove", bool(v)))
        f.addWidget(self.auto)
        hint = _note("默认不勾：AI 每次要用这个服务的工具，都会先弹出确认框让你看它要传什么。只有完全信任、且只读不改的服务才建议勾上。")
        hint.setContentsMargins(20, 0, 0, 0)
        f.addWidget(hint)

        f.addSpacing(16)
        buttons = QtWidgets.QHBoxLayout()
        self.connect_btn = QtWidgets.QPushButton("连接并读取工具")
        self.connect_btn.setObjectName("ConnectBtn")
        theme.flag(self.connect_btn, "primary")
        self.connect_btn.clicked.connect(self._connect)
        buttons.addWidget(self.connect_btn)
        self.disconnect_btn = QtWidgets.QPushButton("断开")
        self.disconnect_btn.setObjectName("DisconnectBtn")
        self.disconnect_btn.clicked.connect(self._disconnect)
        buttons.addWidget(self.disconnect_btn)
        buttons.addStretch(1)
        delete = QtWidgets.QPushButton("删除这个服务")
        delete.setObjectName("McpDeleteBtn")
        theme.flag(delete, "danger")
        delete.clicked.connect(self._delete)
        buttons.addWidget(delete)
        f.addLayout(buttons)

        self.status = QtWidgets.QLabel()
        self.status.setObjectName("StatusText")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setStyleSheet(f"color:{theme.SUB}; margin-top:12px;")
        f.addWidget(self.status)
        self.tools_box = QtWidgets.QWidget()
        self.tools_box.setObjectName("ToolList")
        self.tools_lay = QtWidgets.QVBoxLayout(self.tools_box)
        self.tools_lay.setContentsMargins(0, 10, 0, 0)
        self.tools_lay.setSpacing(5)
        f.addWidget(self.tools_box)
        f.addStretch(1)
        form.setMaximumWidth(744)
        self.form_scroll.setWidget(form)

    # ───────── 列表 ─────────

    def server(self):
        sid = _page_state(self.k).get("selected")
        return mcp.find_server(self.k, sid) if sid else None

    def _fill_list(self, select_id=None):
        servers = mcp.servers(self.k)
        self.loading = True
        try:
            self.list.clear()
            for s in servers:
                item = QtWidgets.QListWidgetItem()
                item.setData(QtCore.Qt.ItemDataRole.UserRole, s.get("Id"))
                self.list.addItem(item)
                self._paint_item(item, s)
            self.empty.setVisible(not servers)
        finally:
            self.loading = False
        ids = [s.get("Id") for s in servers]
        row = ids.index(select_id) if select_id in ids else (0 if servers else -1)
        self.list.setCurrentRow(row)
        if row < 0:
            self._selected(-1)

    def _paint_item(self, item, s):
        st = mcp.state(self.k, s)
        item.setText(f"{s.get('Name') or '（没有名字）'}\n{st['Status']}")
        color = {"Connected": GREEN, "Failed": theme.DANGER}.get(st["State"])
        from PySide6 import QtGui
        if not s.get("Enabled", True):
            item.setForeground(QtGui.QBrush(QtGui.QColor("#9AA1AE")))
        elif color:
            item.setForeground(QtGui.QBrush(QtGui.QColor(color)))
        else:
            item.setForeground(QtGui.QBrush(QtGui.QColor(theme.TEXT)))
        item.setToolTip(mcp.summary(s))

    def _selected(self, row):
        if self.loading:
            return
        item = self.list.item(row) if row >= 0 else None
        sid = item.data(QtCore.Qt.ItemDataRole.UserRole) if item is not None else None
        _page_state(self.k)["selected"] = sid
        s = self.server()
        self.stack.setCurrentWidget(self.form_scroll if s is not None else self.none)
        if s is None:
            return
        self.loading = True
        try:
            self.name.setText(s.get("Name") or "")
            self.transport.setCurrentIndex(1 if s.get("Transport") == "http" else 0)
            self.command.setText(s.get("Command") or "")
            self.args.setPlainText("\n".join(s.get("Args") or []))
            self.env.setPlainText(secret.get(s, "Env"))
            self.work_dir.setText(s.get("WorkDir") or "")
            self.url.setText(s.get("Url") or "")
            self.headers.setPlainText(secret.get(s, "Headers"))
            self.enabled.setChecked(bool(s.get("Enabled", True)))
            self.auto.setChecked(bool(s.get("AutoApprove")))
        finally:
            self.loading = False
        self._show_panels()
        self._refresh_status()

    def _show_panels(self):
        http = self.transport.currentData() == "http"
        self.stdio_panel.setVisible(not http)
        self.http_panel.setVisible(http)

    # ───────── 改设置 ─────────

    def _changed(self, list_too=True):
        store.save_soon(self.k)
        if list_too:
            item = self.list.currentItem()
            s = self.server()
            if item is not None and s is not None:
                self._paint_item(item, s)

    def _set(self, field, value):
        s = self.server()
        if self.loading or s is None or s.get(field) == value:
            return
        s[field] = value
        self._changed()

    def _set_secret(self, field, value):
        s = self.server()
        if self.loading or s is None or secret.get(s, field) == value:
            return
        secret.put(s, field, value)
        self._changed(False)

    def _args_changed(self):
        lines = [x.strip() for x in self.args.toPlainText().replace("\r", "").split("\n") if x.strip()]
        self._set("Args", lines)

    def _transport_changed(self, _index):
        self._show_panels()
        self._set("Transport", self.transport.currentData() or "stdio")

    # ───────── 按钮 ─────────

    def _add(self):
        s = model.new_mcp()
        mcp.servers(self.k).append(s)
        store.save(self.k)
        self.k.bus.emit("mcp-changed")
        self._fill_list(s.get("Id"))
        self.name.setFocus()
        self.name.selectAll()

    def _connect(self):
        s = self.server()
        if s is None:
            return
        self._args_changed()        # 让正在编辑的输入框先把内容写回去
        mcp.disconnect(self.k, s)   # 改过配置后重新连接，以新配置为准
        store.save(self.k)
        self.connect_btn.setEnabled(False)
        k = self.k

        def done(ok):
            def back():
                if _alive(self):
                    self.connect_btn.setEnabled(True)
                    self._refresh_status()
                store.save(k)
            k.ui(back)
        mcp.connect_async(k, s, done)
        self._refresh_status()

    def _disconnect(self):
        s = self.server()
        if s is not None:
            mcp.disconnect(self.k, s)

    def _delete(self):
        s = self.server()
        if s is None:
            return
        if not dialogs.confirm(self.k, "删除服务", f"确定删除 MCP 服务「{s.get('Name')}」吗？已授权给各主体的使用权限会一并取消。",
                               danger=True):
            return
        mcp.delete(self.k, s)
        store.save(self.k)
        self.k.bus.emit("agents-changed")
        self._fill_list()

    def _import(self):
        text = dialogs.text_input(self.k, "从 JSON 配置导入",
                                  "把 MCP 服务说明里给的那段配置粘贴到下面（通常以 \"mcpServers\" 开头）。导入后默认“每次调用都问你”，"
                                  "且不会自动授权给任何主体。", IMPORT_TEMPLATE, multiline=True)
        if not (text or "").strip():
            return
        try:
            added = mcp.import_json(self.k, text)
        except ValueError as e:
            dialogs.info(self.k, "导入失败", "这段内容不是合法的 JSON：\n" + str(e))
            return
        if not added:
            dialogs.info(self.k, "导入", "没有在这段内容里找到服务配置。")
            return
        store.save(self.k)
        self.k.bus.emit("mcp-changed")
        self._fill_list(added[0].get("Id"))

    # ───────── 状态 ─────────

    def _refresh_status(self, *_):
        if not _alive(self):
            return
        ids = [s.get("Id") for s in mcp.servers(self.k)]
        if [self.list.item(i).data(QtCore.Qt.ItemDataRole.UserRole) for i in range(self.list.count())] != ids:
            self._fill_list(_page_state(self.k).get("selected"))
            return
        for i, s in enumerate(mcp.servers(self.k)):
            self._paint_item(self.list.item(i), s)
        s = self.server()
        if s is None:
            return
        st = mcp.state(self.k, s)
        self.status.setText(st["Status"])
        color = {"Connected": GREEN, "Failed": theme.DANGER}.get(st["State"], theme.SUB)
        self.status.setStyleSheet(f"color:{color}; margin-top:12px;")
        self.connect_btn.setEnabled(st["State"] != "Connecting")
        while self.tools_lay.count():
            w = self.tools_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        for t in st["Tools"]:
            box = QtWidgets.QFrame()
            box.setObjectName("McpTool")
            box.setStyleSheet(f"QFrame#McpTool {{ background:{theme.SOFT}; border-radius:8px; }}")
            bl = QtWidgets.QVBoxLayout(box)
            bl.setContentsMargins(10, 7, 10, 7)
            head = QtWidgets.QLabel(mcp.display(t))
            head.setStyleSheet(f"font-weight:600; font-family:{theme.MONO}, '{theme.FONT}';")
            bl.addWidget(head)
            desc = (t.get("Description") or "").strip()
            if desc:
                d = QtWidgets.QLabel(desc if len(desc) <= 240 else desc[:240] + "…")
                d.setWordWrap(True)
                d.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
                bl.addWidget(d)
            self.tools_lay.addWidget(box)
