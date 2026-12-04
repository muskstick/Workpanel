"""
「设置 → 服务器」（和 C# 版 Views/ServersView.xaml(.cs) 一样）：已添加的服务器列表；选中一台改名称、地址、端口、用户名、
登录方式（密码 / 密钥文件 + 口令）、文件树的起始目录；看它确认过的身份指纹、忘记指纹；测试连接（第一次会让用户确认指纹）；删除。

密码和口令只保存在这台电脑上，用 Windows 账户加密（wp.core.secret，和 C# 版互通）；密钥文件留在原处，只在连接时读它。
"""
import os
import sys
import threading

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model, secret, store
from wp.servers import link, types
from wp.ui import dialogs, theme


def build(k):
    return ServersPage(k)


class ServersPage(QtWidgets.QWidget):
    def __init__(self, k):
        super().__init__()
        self.k = k
        self.setObjectName("ServersView")
        self.loading = False
        self.filling = False
        self.testing = False
        self.selected = None
        self.pending = 0

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(24, 12, 24, 20)
        lay.setSpacing(14)

        # 已添加的服务器
        left = QtWidgets.QFrame()
        left.setObjectName("Card")
        left.setFixedWidth(290)
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        title = QtWidgets.QLabel("服务器")
        title.setStyleSheet("font-weight:600; font-size:11pt; margin:2px 0 8px 4px;")
        ll.addWidget(title)
        self.empty_hint = QtWidgets.QLabel("还没有添加服务器。点下面的按钮添加第一台。")
        self.empty_hint.setObjectName("EmptyHint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setProperty("sub", "true")
        ll.addWidget(self.empty_hint)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SrvList")
        self.list.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.list.setStyleSheet("QListWidget { background:transparent; border:none; }"
                                "QListWidget::item { padding:8px 10px; margin:2px 0; border-radius:8px; }"
                                f"QListWidget::item:hover {{ background:{theme.SOFT}; }}"
                                f"QListWidget::item:selected {{ background:#E9EFFF; color:{theme.TEXT}; }}")
        self.list.currentItemChanged.connect(lambda cur, _prev: self.selection_changed())
        ll.addWidget(self.list, 1)
        add = QtWidgets.QPushButton("＋ 添加服务器")
        add.setObjectName("AddSrvBtn")
        theme.flag(add, "primary")
        add.clicked.connect(lambda: self.add())
        ll.addWidget(add)
        note = QtWidgets.QLabel("这里添加用 SSH 连接的 Linux 服务器。添加之后，到「服务器」栏目里查看它的用量和文件；"
                                "想让 AI 帮忙，再到「AI 团队」里把服务器分配给某个主体。")
        note.setWordWrap(True)
        note.setProperty("sub", "true")
        note.setContentsMargins(4, 12, 4, 0)
        ll.addWidget(note)
        lay.addWidget(left)

        # 选中服务器的设置
        right = QtWidgets.QFrame()
        right.setObjectName("Card")
        rl = QtWidgets.QStackedLayout(right)
        self.no_selection = QtWidgets.QLabel("在左侧选择一台服务器，或添加一台新的。")
        self.no_selection.setObjectName("NoSelection")
        self.no_selection.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.no_selection.setProperty("sub", "true")
        rl.addWidget(self.no_selection)
        self.form = QtWidgets.QScrollArea()
        self.form.setObjectName("Form")
        self.form.setWidgetResizable(True)
        self.form.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.form.setWidget(self._build_form())
        rl.addWidget(self.form)
        self.right = rl
        lay.addWidget(right, 1)

        k.bus.on("servers-changed", lambda: self.refresh_list(), self)
        self.destroyed.connect(lambda *_: store.save(k))
        self.refresh_list()
        if self.list.count():
            self.list.setCurrentRow(0)
        self.selection_changed()

    # ───────────────────────── 表单 ─────────────────────────

    def _build_form(self):
        body = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(body)
        outer.setContentsMargins(22, 16, 22, 22)
        box = QtWidgets.QWidget()
        box.setMaximumWidth(680)
        f = QtWidgets.QVBoxLayout(box)
        f.setContentsMargins(0, 0, 0, 0)
        f.setSpacing(4)
        outer.addWidget(box)
        outer.addStretch(1)
        mono = QtGui.QFont(theme.MONO, 10)

        def label(text, into=f, wrap=True):
            lab = QtWidgets.QLabel(text)
            lab.setWordWrap(wrap)
            lab.setProperty("field", "true")
            into.addWidget(lab)
            return lab

        def edit(name, into, monospace=False):
            e = QtWidgets.QLineEdit()
            e.setObjectName(name)
            if monospace:
                e.setFont(mono)
            into.addWidget(e)
            return e

        label("名称（自己起，方便辨认）")
        self.name_box = edit("SrvNameBox", f)
        self.name_box.textChanged.connect(lambda t: self._set("Name", t))

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(14)
        col = QtWidgets.QVBoxLayout()
        label("地址（IP 或域名）", col, wrap=False)
        self.host_box = edit("SrvHostBox", col, True)
        self.host_box.textChanged.connect(lambda t: self._set("Host", t))
        row.addLayout(col, 1)
        col = QtWidgets.QVBoxLayout()
        label("端口", col, wrap=False)
        self.port_box = edit("SrvPortBox", col, True)
        self.port_box.setFixedWidth(110)
        self.port_box.setValidator(QtGui.QIntValidator(1, 65535, self.port_box))
        self.port_box.textChanged.connect(self._port)
        row.addLayout(col)
        col = QtWidgets.QVBoxLayout()
        label("用户名", col, wrap=False)
        self.user_box = edit("SrvUserBox", col, True)
        self.user_box.setFixedWidth(180)
        self.user_box.textChanged.connect(lambda t: self._set("User", t))
        row.addLayout(col)
        f.addLayout(row)

        label("登录方式")
        auth = QtWidgets.QHBoxLayout()
        self.auth_password = QtWidgets.QRadioButton("密码")
        self.auth_password.setObjectName("SrvAuthPassword")
        self.auth_key = QtWidgets.QRadioButton("密钥文件")
        self.auth_key.setObjectName("SrvAuthKey")
        group = QtWidgets.QButtonGroup(body)
        group.addButton(self.auth_password)
        group.addButton(self.auth_key)
        self.auth_password.toggled.connect(lambda _on: self._auth())
        auth.addWidget(self.auth_password)
        auth.addSpacing(22)
        auth.addWidget(self.auth_key)
        auth.addStretch(1)
        f.addLayout(auth)

        self.password_panel = QtWidgets.QWidget()
        self.password_panel.setObjectName("PasswordPanel")
        pp = QtWidgets.QVBoxLayout(self.password_panel)
        pp.setContentsMargins(0, 0, 0, 0)
        label("密码", pp)
        self.password_box = edit("SrvPasswordBox", pp)
        self.password_box.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.password_box.textChanged.connect(lambda t: self._secret("Password", t))
        f.addWidget(self.password_panel)

        self.key_panel = QtWidgets.QWidget()
        self.key_panel.setObjectName("KeyPanel")
        kp = QtWidgets.QVBoxLayout(self.key_panel)
        kp.setContentsMargins(0, 0, 0, 0)
        label("私钥文件在这台电脑上的位置（比如 C:\\Users\\你\\.ssh\\id_ed25519）", kp)
        krow = QtWidgets.QHBoxLayout()
        self.key_box = QtWidgets.QLineEdit()
        self.key_box.setObjectName("SrvKeyBox")
        self.key_box.setFont(mono)
        self.key_box.textChanged.connect(lambda t: self._set("KeyPath", t))
        krow.addWidget(self.key_box, 1)
        browse = QtWidgets.QPushButton("选择…")
        browse.setObjectName("SrvKeyBrowseBtn")
        browse.clicked.connect(lambda: self.browse_key())
        krow.addWidget(browse)
        kp.addLayout(krow)
        label("密钥的口令（没设口令就留空）", kp)
        self.passphrase_box = edit("SrvPassphraseBox", kp)
        self.passphrase_box.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.passphrase_box.textChanged.connect(lambda t: self._secret("KeyPassphrase", t))
        self.key_panel.hide()
        f.addWidget(self.key_panel)
        tip = QtWidgets.QLabel("密码和口令只保存在这台电脑上，并用你的 Windows 账户加密；密钥文件留在原处，工作台只在连接时读它，不复制。"
                               "它们只用来登录这台服务器，不会发给任何 AI。")
        tip.setWordWrap(True)
        tip.setProperty("sub", "true")
        f.addWidget(tip)

        label("文件树从哪个目录开始显示")
        self.start_box = edit("SrvStartDirBox", f, True)
        self.start_box.editingFinished.connect(lambda: self._start_dir())

        label("服务器的身份指纹")
        frow = QtWidgets.QHBoxLayout()
        self.fingerprint = QtWidgets.QLabel("")
        self.fingerprint.setObjectName("SrvFingerprint")
        self.fingerprint.setWordWrap(True)
        self.fingerprint.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.fingerprint.setStyleSheet(f"color:{theme.SUB}; font-family:{theme.MONO}, '{theme.FONT}'; font-size:9pt;")
        frow.addWidget(self.fingerprint, 1)
        self.forget_btn = QtWidgets.QPushButton("忘记这个指纹")
        self.forget_btn.setObjectName("SrvForgetBtn")
        self.forget_btn.setToolTip("服务器重装系统后指纹会变。确认是你自己重装的，才点这个，然后重新连接并核对新的指纹。")
        self.forget_btn.clicked.connect(lambda: self.forget())
        frow.addWidget(self.forget_btn)
        f.addLayout(frow)
        tip = QtWidgets.QLabel("第一次连接时，工作台会把服务器出示的指纹给你看，你确认后记下来。以后每次连接都核对：对不上就不连，"
                               "免得连到冒充的机器上、把密码交出去。")
        tip.setWordWrap(True)
        tip.setProperty("sub", "true")
        f.addWidget(tip)

        f.addSpacing(16)
        brow = QtWidgets.QHBoxLayout()
        self.test_btn = QtWidgets.QPushButton("测试连接")
        self.test_btn.setObjectName("SrvTestBtn")
        theme.flag(self.test_btn, "primary")
        self.test_btn.clicked.connect(lambda: self.test())
        brow.addWidget(self.test_btn)
        brow.addStretch(1)
        delete = QtWidgets.QPushButton("删除这台服务器")
        delete.setObjectName("SrvDeleteBtn")
        theme.flag(delete, "danger")
        delete.clicked.connect(lambda: self.delete())
        brow.addWidget(delete)
        f.addLayout(brow)
        self.result = QtWidgets.QLabel("")
        self.result.setObjectName("SrvResult")
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.result.setContentsMargins(0, 12, 0, 0)
        f.addWidget(self.result)
        return body

    # ───────────────────────── 列表 ─────────────────────────

    def servers(self):
        return model.cfg(self.k)["Servers"]

    def _line(self, s):
        problem = types.problem(s)
        return (s.get("Name") or "（没有名字）") + "\n" + (f"⚠ {problem}" if problem else types.summary(s))

    def refresh_list(self):
        """服务器增删了就重填列表，只是改了名字、地址就原地换文字（不打断正在输入的框）。"""
        servers = self.servers()
        ids = [s["Id"] for s in servers]
        now = [self.list.item(i).data(QtCore.Qt.ItemDataRole.UserRole) for i in range(self.list.count())]
        self.filling = True
        try:
            if ids != now:
                keep = self.selected["Id"] if self.selected else None
                self.list.clear()
                for s in servers:
                    item = QtWidgets.QListWidgetItem(self._line(s))
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, s["Id"])
                    self.list.addItem(item)
                at = ids.index(keep) if keep in ids else -1
                self.list.setCurrentRow(at)
            else:
                for i, s in enumerate(servers):
                    item = self.list.item(i)
                    text = self._line(s)
                    if item.text() != text:
                        item.setText(text)
                    item.setForeground(QtGui.QBrush(QtGui.QColor(theme.DANGER if types.problem(s) else theme.TEXT)))
        finally:
            self.filling = False
        self.empty_hint.setVisible(not servers)
        self.list.setVisible(bool(servers))
        current = self.list.currentItem()
        sid = current.data(QtCore.Qt.ItemDataRole.UserRole) if current else None
        if (self.selected["Id"] if self.selected else None) != sid:
            self.selection_changed()
        elif self.selected is not None:
            self.show_fingerprint()

    def selection_changed(self):
        if self.filling:
            return
        item = self.list.currentItem()
        s = model.find_server(self.k, item.data(QtCore.Qt.ItemDataRole.UserRole)) if item else None
        self.selected = s
        self.right.setCurrentWidget(self.form if s else self.no_selection)
        self.loading = True
        try:
            self.name_box.setText((s or {}).get("Name") or "")
            self.host_box.setText((s or {}).get("Host") or "")
            self.port_box.setText(str(types.port_of(s)) if s else "")
            self.user_box.setText((s or {}).get("User") or "")
            self.password_box.setText(secret.get(s, "Password") if s else "")
            self.key_box.setText((s or {}).get("KeyPath") or "")
            self.passphrase_box.setText(secret.get(s, "KeyPassphrase") if s else "")
            self.start_box.setText((s or {}).get("StartDir") or "/")
            self.auth_key.setChecked(types.uses_key(s))
            self.auth_password.setChecked(not types.uses_key(s))
            self.result.setText("")
        finally:
            self.loading = False
        self.show_auth()
        self.show_fingerprint()

    def show_auth(self):
        key = types.uses_key(self.selected)
        self.password_panel.setVisible(not key)
        self.key_panel.setVisible(key)

    def show_fingerprint(self):
        s = self.selected
        known = bool(s and s.get("HostKey"))
        self.fingerprint.setText("SHA256:" + s["HostKey"] if known else "（还没连接过，第一次连接时确认）")
        self.forget_btn.setVisible(known)

    # ───────────────────────── 改字段 ─────────────────────────

    def _changed(self):
        store.save_soon(self.k)
        self.k.bus.emit("servers-changed")

    def _set(self, key, value):
        if self.loading or self.selected is None:
            return
        self.selected[key] = value or ""
        self._changed()

    def _port(self, text):
        if self.loading or self.selected is None:
            return
        try:
            port = int(text)
        except ValueError:
            return
        if 1 <= port <= 65535:
            self.selected["Port"] = port
            self._changed()

    def _secret(self, key, value):
        if self.loading or self.selected is None:
            return
        secret.put(self.selected, key, value or "")
        self._changed()

    def _auth(self):
        if self.loading or self.selected is None:
            return
        self.selected["Auth"] = "key" if self.auth_key.isChecked() else "password"
        self.show_auth()
        self._changed()

    def _start_dir(self):
        if self.loading or self.selected is None:
            return
        text = self.start_box.text().strip() or "/"
        if self.selected.get("StartDir") != text:
            self.selected["StartDir"] = text
            self._changed()

    def browse_key(self):
        if self.selected is None:
            return
        ssh = os.path.join(os.path.expanduser("~"), ".ssh")
        path = dialogs.pick_file(self.k, "选择私钥文件", ssh if os.path.isdir(ssh) else "", "所有文件 (*.*)")
        if path:
            self.key_box.setText(os.path.normpath(path))

    # ───────────────────────── 按钮 ─────────────────────────

    def add(self):
        s = model.new_server()
        self.servers().append(s)
        store.save(self.k)
        self.k.bus.emit("servers-changed")
        self.refresh_list()
        for i in range(self.list.count()):
            if self.list.item(i).data(QtCore.Qt.ItemDataRole.UserRole) == s["Id"]:
                self.list.setCurrentRow(i)
        self.name_box.setFocus()
        self.name_box.selectAll()

    def forget(self):
        s = self.selected
        if s is None:
            return
        if not dialogs.confirm(self.k, "忘记指纹",
                               f"忘记「{s.get('Name')}」的身份指纹吗？\n\n下次连接时会重新给你看它出示的指纹，由你确认。"
                               "只有在你自己重装过这台服务器时才需要这样做。"):
            return
        link.drop(self.k, s)
        s["HostKey"] = ""
        self.show_fingerprint()
        store.save(self.k)
        self.k.bus.emit("servers-changed")

    def delete(self):
        s = self.selected
        if s is None:
            return
        if not dialogs.confirm(self.k, "删除服务器",
                               f"确定删除「{s.get('Name')}」吗？它的地址、账号和保存的密码会从这台电脑上删除，"
                               "分配给 AI 主体的权限也一并取消。服务器本身不受影响。", danger=True):
            return
        link.drop(self.k, s)
        changed = []
        for a in model.cfg(self.k)["Agents"]:
            grants = a.get("Servers") or []
            kept = [g for g in grants if not (isinstance(g, dict) and g.get("ServerId") == s["Id"])]
            if len(kept) != len(grants):
                a["Servers"] = kept
                changed.append(a["Id"])
        if s in self.servers():
            self.servers().remove(s)
        self.selected = None
        store.save(self.k)
        self.k.bus.emit("servers-changed")
        for aid in changed:
            self.k.bus.emit("agent-changed", aid)
        self.refresh_list()
        if self.list.count():
            self.list.setCurrentRow(0)

    def show_result(self, text, ok):
        color = theme.OK if ok is True else theme.DANGER if ok is False else theme.SUB
        self.result.setStyleSheet(f"color:{color};")
        self.result.setText(text)

    def test(self):
        import shiboken6
        s = self.selected
        if s is None or self.testing:
            return
        self._start_dir()               # 让正在编辑的输入框把内容写回去
        k = self.k
        self.testing = True
        self.pending += 1
        self.test_btn.setEnabled(False)
        self.show_result("正在连接…", None)

        def work():
            try:
                link.drop(k, s)                 # 按现在填的内容重新连，不沿用旧连接
                link.connect_confirming(k, s)   # 第一次会把指纹拿给用户确认（会弹框，等用户点完）
                result = (True, link.get(k, s).stats())
            except Exception as ex:
                if not types.is_server_error(ex):
                    k.report(sys.exc_info(), "测试连接")
                result = (False, ex)
            k.ui(lambda: back(*result))

        def back(ok, value):
            if not shiboken6.isValid(self):
                return
            self.pending -= 1
            self.testing = False
            self.test_btn.setEnabled(True)
            if self.selected is s:
                self.show_fingerprint()
            if ok:
                st = value
                if self.selected is s:
                    self.show_result(f"连接成功：{st['hostname']}（{st['system']}，{st['cores']} 核）。\n"
                                     f"内存已用 {types.num(st['mem_percent'])}%，硬盘已用 {types.num(st['disk_percent'])}%，负载 {types.num(st['load1'], 2)}。\n"
                                     "接下来可以到「服务器」栏目里查看它（左边栏没有这个栏目的话，点“＋ 添加栏目”选“服务器”）。", True)
                store.save(k)
            elif self.selected is s:
                self.show_result("连接失败：" + str(value), False)
        threading.Thread(target=work, daemon=True, name="测试连接").start()
