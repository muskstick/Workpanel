"""
「服务器」方框（和 C# 版 Views/ServerWidget.xaml(.cs) 一样）：选一台服务器，看它的 CPU、负载、内存、硬盘，翻它的文件，
点一个文件就在旁边显示内容。只读为主；用户自己点“编辑”改文件时，保存前先把原文件备份到本机。

这个文件：选服务器、连接、四个用量。文件树和右键菜单在 server_tree.py，查看区在 server_viewer.py。
连服务器、读文件都要等网络，都放到后台线程里做（ServerBox.bg），做完再回到界面线程更新。
连接本身放在 k.runtime（wp.servers.link），方框重画（换栏目、代码重新载入）时不断开。
"""
import sys
import threading

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model, store
from wp.servers import link, types
from wp.ui import theme
from wp.ui.widgets import server_tree, server_viewer

POLL_MS = 5000
FINE, BUSY, FULL = "#2FA36B", "#E08A1E", "#C8372D"


def create(ctx):
    return ServerBox(ctx)


# ───────────────────────── 一个用量：一圈进度 + 中间的数字 + 下面的名字和明细 ─────────────────────────

class _Ring(QtWidgets.QWidget):
    def __init__(self, key):
        super().__init__()
        self.setFixedSize(62, 62)
        self.percent = None
        self.number = QtWidgets.QLabel("—", self)
        self.number.setObjectName(key + "Text")
        self.number.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.number.setStyleSheet("font-size:10pt; font-weight:600; background:transparent;")
        self.number.setGeometry(0, 0, 62, 62)

    def set(self, percent, shown):
        self.number.setText(shown)
        self.percent = percent
        self.update()

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = QtCore.QRectF(3, 3, 56, 56)
        p.setPen(QtGui.QPen(QtGui.QColor("#E7EAF0"), 6))
        p.drawEllipse(rect)
        value = max(0.0, min(100.0, self.percent or 0.0))
        if value > 0:
            color = FULL if value >= 90 else BUSY if value >= 70 else FINE      # 用得越满颜色越警示
            pen = QtGui.QPen(QtGui.QColor(color), 6)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawArc(rect, 90 * 16, int(-value / 100 * 360 * 16))
        p.end()


class _Gauge(QtWidgets.QWidget):
    def __init__(self, key, label, tip):
        super().__init__()
        self.setToolTip(tip)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.ring = _Ring(key)
        lay.addWidget(self.ring, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        name = QtWidgets.QLabel(label)
        name.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(name)
        self.detail = QtWidgets.QLabel("")
        self.detail.setObjectName(key + "Detail")
        self.detail.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.detail.setStyleSheet(f"color:{theme.SUB}; font-size:8pt;")
        self.detail.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        lay.addWidget(self.detail)

    def set(self, percent, shown, detail=""):
        self.ring.set(percent, shown)
        self.detail.setText(detail)


# ───────────────────────── 方框 ─────────────────────────

class ServerBox(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.setObjectName("ServerWidget")
        self.server = None
        self.root = "/"
        self.shown = True
        self.picking = self.connecting = self.polling = self.root_ok = False
        self.working = False            # 正在做一件整理文件的事（复制大文件夹可能要一会儿），这期间不接新的
        self.quiet = 0                  # 程序自己在改文件树（或右键选中某一项）：选中变化不打开文件
        self.clip = None                # 文件树上“复制 / 剪切”的是哪一项（只在工作台里记着，不占用 Windows 的剪贴板）
        self.stay_off = False           # 用户自己点了“断开”：回到这个栏目时不要又自动连上
        self.pending = 0                # 还在后台做着的事（自测用来等）
        self.gone = {"token": model.new_id()}   # 方框被销毁时要用的（那时 Qt 部件已经不能碰了）
        server_viewer.init_state(self)

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 12)
        lay.setSpacing(10)

        # 选哪台服务器
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(8)
        lab = QtWidgets.QLabel("服务器")
        lab.setStyleSheet(f"color:{theme.SUB};")
        top.addWidget(lab)
        self.picker = QtWidgets.QComboBox()
        self.picker.setObjectName("SrvPicker")
        self.picker.setFixedWidth(190)
        self.picker.setToolTip("选一台服务器。服务器在「设置 → 服务器」里添加")
        self.picker.currentIndexChanged.connect(lambda _i: self.picker_changed())
        top.addWidget(self.picker)
        self.connect_btn = QtWidgets.QPushButton("连接")
        self.connect_btn.setObjectName("SrvConnectBtn")
        self.connect_btn.clicked.connect(lambda: self.connect_clicked())
        top.addWidget(self.connect_btn)
        self.status = QtWidgets.QLabel("")
        self.status.setObjectName("SrvStatus")
        self.status.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        top.addWidget(self.status, 1)
        manage = QtWidgets.QPushButton("管理服务器")
        manage.setObjectName("SrvManageBtn")
        manage.setToolTip("添加、修改或删除服务器（到「设置 → 服务器」）")
        theme.flag(manage, "flat")
        manage.clicked.connect(lambda: self.k.bus.emit("manage-servers"))
        top.addWidget(manage)
        lay.addLayout(top)

        split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(8)
        split.setToolTip("拖动可以调整文件树和查看区的宽度")
        lay.addWidget(split, 1)

        # 左：四个用量 + 文件树
        left = QtWidgets.QWidget()
        left.setMinimumWidth(220)
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        gauges = QtWidgets.QHBoxLayout()
        gauges.setSpacing(4)
        self.cpu = _Gauge("Cpu", "CPU", "CPU 此刻用了多少（所有核加在一起）。下面是这台服务器的核数。每 5 秒更新一次")
        self.load = _Gauge("Load", "负载", "最近 1 分钟的平均负载；下面是最近 5 分钟 / 15 分钟的。负载等于 CPU 核数时，圆环算满")
        self.mem = _Gauge("Mem", "内存", "内存用了多少（不算系统随时可以让出来的缓存）。下面是 已用 / 总共")
        self.disk = _Gauge("Disk", "硬盘", "系统盘（根目录 / 所在的硬盘）用了多少。下面是 已用 / 总共")
        for g in (self.cpu, self.load, self.mem, self.disk):
            gauges.addWidget(g, 1)
        ll.addLayout(gauges)
        server_tree.build(self, ll)
        split.addWidget(left)

        # 右：点了哪个文件，就在这里显示它
        split.addWidget(server_viewer.build(self))
        split.setSizes([320, 600])
        split.setStretchFactor(1, 1)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(lambda: self.poll())

        k = self.k
        k.bus.on("servers-changed", lambda: self.servers_changed(), self)
        k.bus.on("server-file-changed", lambda sid, path: server_viewer.file_changed(self, sid, path), self)
        gone = self.gone
        self.destroyed.connect(lambda *_: _gone(k, gone))
        link.listen(k)
        self.fill_picker()
        k.later(lambda: self.choose() if _alive(self) else None)

    # ───────────────────────── 后台做事 ─────────────────────────

    def bg(self, work, done=None, fail=None):
        """在后台线程里做 work()（要等网络的事），做完回到界面线程调用 done(结果) 或 fail(异常)。方框已经没了就不回调。"""
        import shiboken6
        k = self.k
        self.pending += 1

        def run():
            try:
                result, ok = work(), True
            except Exception as ex:
                result, ok = ex, False
                if not types.is_server_error(ex):
                    k.report(sys.exc_info(), "服务器")

            def back():
                try:
                    self.pending -= 1
                except Exception:
                    pass
                if not shiboken6.isValid(self):
                    return
                if ok:
                    if done is not None:
                        done(result)
                elif fail is not None:
                    fail(result)
                elif types.is_server_error(result):
                    self.set_status(str(result), True)
            k.ui(back)
        threading.Thread(target=run, daemon=True, name="服务器方框").start()

    # ───────────────────────── 选哪台服务器 ─────────────────────────

    def servers(self):
        return model.cfg(self.k)["Servers"]

    def fill_picker(self):
        """按现在的服务器列表重填下拉框（名字改了、增删了）；选中的保持不变。没变就不动（连接状态变了也会通知到这里）。"""
        wanted = [(s.get("Name") or "（没有名字）", s["Id"]) for s in self.servers()]
        now = [(self.picker.itemText(i), self.picker.itemData(i)) for i in range(self.picker.count())]
        if wanted == now and self.picker.count():
            return
        self.picking = True
        try:
            want = self.server["Id"] if self.server else self.widget.get("ServerId")
            self.picker.clear()
            for name, sid in wanted:
                self.picker.addItem(name, sid)
            at = self.picker.findData(want) if want else -1
            self.picker.setCurrentIndex(at if at >= 0 else (0 if self.server is None and self.picker.count() else -1))
        finally:
            self.picking = False

    def choose(self):
        """回到这个栏目时：上次选的服务器还在就接着用，不在了（或者从没选过）就选第一台。"""
        servers = self.servers()
        want = model.find_server(self.k, self.widget.get("ServerId")) or (servers[0] if servers else None)
        if want is self.server and (want is None or self.picker.currentData() == want["Id"]):
            self.resume()
            return
        self.picking = True
        self.picker.setCurrentIndex(self.picker.findData(want["Id"]) if want else -1)
        self.picking = False
        self.use(want)

    def servers_changed(self):
        self.fill_picker()
        if self.server is None or all(s is not self.server for s in self.servers()):
            self.choose()
            return
        # 别处把它连上了或断开了（比如在设置里点了“测试连接”，或者 AI 用它的时候连上的）
        if self.connecting:
            return
        self.show_state()
        if link.connected(self.k, self.server) and self.shown and not self.timer.isActive():
            self.load_all()

    def picker_changed(self):
        if self.picking:
            return
        sid = self.picker.currentData()
        if self.saving:
            # 正在保存：先不换（换了会关掉正在保存的文件）
            self.picking = True
            self.picker.setCurrentIndex(self.picker.findData(self.server["Id"]) if self.server else -1)
            self.picking = False
            server_viewer.info(self, "正在保存到服务器，保存完再换服务器")
            return
        self.use(model.find_server(self.k, sid))
        store.save(self.k)

    def use(self, s):
        self.server = s
        self.widget["ServerId"] = s["Id"] if s else ""
        self.stay_off = False
        self.timer.stop()
        self.root = types.start_dir(s) if s else "/"
        self.path_box.setText(self.root if s else "")
        server_tree.clear(self)
        self.clear_gauges()
        server_viewer.close_file(self, "在左边的文件树里点一个文件，这里会显示它的内容。")
        self.set_status("", False)
        self.watch(s, self.root if s else None, None)
        self.resume()

    def resume(self):
        """已经连着就接着显示；以前连成功过就自动连上；否则等用户点“连接”。"""
        self.show_state()
        s = self.server
        if s is None or not self.shown:
            return
        if link.connected(self.k, s):
            self.load_all()
        elif not self.stay_off and not self.connecting and s.get("HostKey") and not types.problem(s):
            self.connect(auto=True)

    def is_connected(self):
        return self.server is not None and link.connected(self.k, self.server)

    def show_state(self):
        on = self.is_connected()
        has = self.server is not None
        self.connect_btn.setText("正在连接…" if self.connecting else "断开" if on else "连接")
        self.connect_btn.setEnabled(has and not self.connecting)
        for b in (self.path_box, self.go_btn, self.up_btn, self.refresh_btn):
            b.setEnabled(has and not self.connecting)
        self.actions_btn.setEnabled(on and not self.connecting)
        if not has:
            self.set_status("", False)
            server_tree.hint(self, "还没有添加服务器。\n点右上角的“管理服务器”添加一台。")
        elif not on:
            self.timer.stop()
            if self.tree.topLevelItemCount() == 0:
                server_tree.hint(self, "正在连接…" if self.connecting else "点上面的“连接”后，这里显示服务器上的文件。")

    def set_status(self, text, bad=False):
        self.status.setText(text)
        self.status.setToolTip(text or "")
        self.status.setStyleSheet(f"color:{theme.DANGER if bad else theme.SUB}; font-size:9pt;")

    def watch(self, s, folder, file):
        """记下用户此刻在看什么，AI 干活时会被告知（只是提示，不是权限）。"""
        if not self.shown and s is not None:
            return
        link.watching(self.k, s["Id"] if s else "", folder, file, owner=self.gone["token"])

    # ───────────────────────── 连接 ─────────────────────────

    def connect_clicked(self):
        s = self.server
        if s is None or self.connecting:
            return
        if self.is_connected():
            self.stay_off = True
            self.timer.stop()
            link.get(self.k, s).disconnect()
            server_tree.clear(self)
            self.clear_gauges()
            self.show_state()
            self.set_status("已断开", False)
            return
        self.connect(auto=False)

    def connect(self, auto, then=None):
        """
        连接。auto = 回到栏目时自动连：不弹任何窗口，服务器身份对不上就停下来等用户点“连接”。
        用户自己点“连接”时，第一次会把服务器的身份指纹给他看，由他确认（link.connect_confirming）。
        then(成功与否)：连上并读完文件树之后（或者没连上时）调用。
        """
        s = self.server
        if s is None or self.connecting:
            return
        k = self.k
        self.connecting = True
        self.show_state()
        self.set_status("正在连接…", False)

        def work():
            if auto:
                link.get(k, s).connect()
            else:
                link.connect_confirming(k, s)

        def done(_):
            self.connecting = False
            self.stay_off = False
            if self.server is s:
                self.load_all(then)

        def fail(ex):
            self.connecting = False
            if self.server is not s:
                return
            self.show_state()
            self.set_status(str(ex) + "点“连接”查看。" if auto and types.is_unknown_host_key(ex) else str(ex), True)
            if then is not None:
                then(False)
        self.bg(work, done, fail)

    def load_all(self, then=None):
        self.show_state()
        if not self.shown:
            return
        self.timer.start()
        self.poll()
        if self.tree.topLevelItemCount() == 0:
            server_tree.load_root(self, then)
        elif then is not None:
            then(True)

    # ───────────────────────── 四个用量 ─────────────────────────

    def poll(self):
        s = self.server
        if s is None or self.polling or not self.shown:
            return
        lk = link.get(self.k, s)
        if not lk.is_connected():
            # 连接在别处断开了：停下来，不要每 5 秒自己重连一次
            self.timer.stop()
            self.clear_gauges()
            self.show_state()
            return
        self.polling = True

        def done(stats):
            self.polling = False
            if self.server is s:
                self.show_stats(stats)

        def fail(ex):
            self.polling = False
            if self.server is s:
                self.timer.stop()
                self.clear_gauges()
                self.show_state()
                self.set_status(str(ex) + ("" if self.is_connected() else " 点“连接”重试。"), True)
        self.bg(lk.stats, done, fail)

    def show_stats(self, st):
        self.cpu.set(st["cpu"], "—" if st["cpu"] is None else f"{types.num(st['cpu'])}%", f"{st['cores']} 核")
        self.load.set(st["load_percent"], types.num(st["load1"], 2), f"{types.num(st['load5'], 2)} / {types.num(st['load15'], 2)}")
        self.mem.set(st["mem_percent"], f"{types.num(st['mem_percent'])}%", f"{types.gb(st['mem_used'])} / {types.gb(st['mem_total'])} GB")
        self.disk.set(st["disk_percent"], f"{types.num(st['disk_percent'])}%", f"{types.gb(st['disk_used'])} / {types.gb(st['disk_total'])} GB")
        self.set_status(f"已连接 · {st['hostname']} · {st['system']}", False)

    def clear_gauges(self):
        for g in (self.cpu, self.load, self.mem, self.disk):
            g.set(None, "—", "")


def _alive(widget):
    import shiboken6
    return shiboken6.isValid(widget)


def _gone(k, gone):
    """
    方框被销毁了（换了栏目、方框被删、界面重画）：AI 不该再以为“用户正在看这个文件”。
    只清掉这个方框自己记的那条（界面重画时新方框先建好、旧方框后销毁，不能把新方框记的清掉）。
    """
    try:
        view = link.viewing(k)
        if view.get("ServerId") and view.get("Owner") == gone.get("token"):
            link.watching(k, "", "", "")
    except Exception:
        pass
