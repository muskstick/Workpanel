"""
「架构图」方框：画项目的架构（方框 + 连线），每个方框可以挂资料（笔记、本机文件、网址），旁边是能搜的资料库。
也能「从代码生成…」：选一个项目文件夹，读出模块（按文件夹或按文件）和它们之间的引用，画出来再自己调；
「重新扫描」只更新从代码生成的方框和连线，用户的说明、资料、位置、手画的都不动；代码里没了的先标出来、问了再删。

上面一条：＋ 方框（ArchAddNode）、自动排列（ArchArrange）、从代码生成…（ArchScan）、重新扫描（ArchRescan）、
缩小 / 放大 / 放进窗口（ArchZoomOut / ArchZoomIn / ArchZoomFit）、搜索（ArchSearch）、显示 / 收起右边的面板（ArchTogglePanel）。
中间是画布（arch_canvas.py），右边是面板（arch_panel.py），下面一行是说明 / 进度（ArchTip、ArchProgress、ArchScanCancel）和「撤销」（ArchUndo）。

数据都在方框的 widget["Arch"]（格式见 py/ARCHITECTURE.md），改了就 store.save / save_soon。
选中的是哪个、缩放、画面停在哪、搜的字、撤销那一步，都放在 k.runtime["arch_ui"][方框编号]（改了代码重新载入也留着，不存盘）；
缩放同时存进 Arch.Zoom。后台扫描的状态在 k.runtime["arch_scans"]（见 arch_scan.start）。

AI 经用户同意改了图（或者别处改了）会发 "arch-changed"（方框编号），这里就按数据重画。
测试钩子：k.runtime["pick_hook"] = 函数(种类 "folder" / "file", 标题) -> 路径或 None，代替选文件夹 / 选文件的对话框；
k.runtime["open_hook"] 见 arch_panel.open_target。
"""
import copy
import os

from PySide6 import QtCore, QtWidgets

from wp.core import model, store
from wp.ui import dialogs, theme
from wp.ui.widgets import arch_canvas, arch_panel, arch_scan

HELP = ("双击空白处加方框；按住方框拖动；从方框右边的蓝色小圆点（或按住 Shift）拖到另一个方框上就连上线；"
        "右键方框、连线有更多操作；选中后按 Delete 删除。在空白处按住拖出一个框可以多选（Ctrl+点加选、Ctrl+A 全选），"
        "选中的一起拖、一起删。Ctrl+滚轮缩放，按住滚轮拖动移动画面；「全屏」铺满整个屏幕。")
SCAN_QUESTION = ("怎么分方框？\n\n按文件夹：每个放了源代码的文件夹一个方框，文件夹之间的引用合成一条线（项目大的推荐）。\n"
                 "按文件：每个源文件一个方框。\n\n只读你选的这个文件夹里面的代码（跳过 .git、node_modules、bin、obj、dist、虚拟环境、数据文件夹等），"
                 "什么都不会改。")


def state(k, widget_id) -> dict:
    """这个方框的界面状态（不存盘，改了代码重新载入也留着）。"""
    st = k.runtime.setdefault("arch_ui", {}).setdefault(widget_id, {})
    for key, default in (("Sel", None), ("Item", ""), ("Zoom", None), ("Center", None), ("Panel", True), ("Search", ""),
                         ("Missing", []), ("Undo", None), ("Rev", 0), ("Tip", ""), ("Multi", [])):
        st.setdefault(key, default)
    return st


def _tool(text, name, tip, primary=False):
    b = QtWidgets.QPushButton(text)
    b.setObjectName(name)
    b.setToolTip(tip)
    if primary:
        theme.flag(b, "primary")
    return b


class ArchView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.wid = self.widget.get("Id") or ""
        self.arch = arch_scan.arch_of(self.widget)
        self.st = state(self.k, self.wid)
        saved_center = self.st.get("Center")       # 先记下：画布一出来，滚动条一动就会改掉它
        self.setObjectName("ArchView")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 0, 12, 10)
        lay.setSpacing(6)
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(6)
        self.add_btn = _tool("＋ 方框", "ArchAddNode", "在看得见的地方加一个方框（也可以双击画布的空白处）", primary=True)
        self.arrange_btn = _tool("自动排列", "ArchArrange", "按连线分层排好：用别人的在上面，被用的在下面；不满意可以撤销")
        self.scan_btn = _tool("从代码生成…", "ArchScan", "选一个项目文件夹，读出模块和它们之间的引用，画成方框和连线")
        self.rescan_btn = _tool("重新扫描", "ArchRescan", "再读一遍上次的项目文件夹：只更新自动生成的方框和连线")
        for b in (self.add_btn, self.arrange_btn, self.scan_btn, self.rescan_btn):
            bar.addWidget(b)
        bar.addSpacing(6)
        self.zoom_out_btn = _tool("－", "ArchZoomOut", "缩小（Ctrl+滚轮也可以）")
        self.zoom_text = QtWidgets.QLabel("100%")
        self.zoom_text.setObjectName("ArchZoomText")
        self.zoom_text.setMinimumWidth(40)
        self.zoom_text.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.zoom_text.setProperty("sub", "true")
        self.zoom_in_btn = _tool("＋", "ArchZoomIn", "放大（Ctrl+滚轮也可以）")
        self.fit_btn = _tool("适合", "ArchZoomFit", "整张图放进窗口")
        for w in (self.zoom_out_btn, self.zoom_text, self.zoom_in_btn, self.fit_btn):
            bar.addWidget(w)
        bar.addSpacing(6)
        self.search = QtWidgets.QLineEdit()
        self.search.setObjectName("ArchSearch")
        self.search.setPlaceholderText("搜方框和资料……")
        self.search.setAccessibleName("搜索方框和资料")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(120)
        bar.addWidget(self.search, 1)
        self.panel_btn = _tool("资料", "ArchTogglePanel", "显示 / 收起右边的面板")
        self.panel_btn.setCheckable(True)
        bar.addWidget(self.panel_btn)
        self.full_btn = _tool("全屏", "ArchFullScreen", "铺满整个屏幕来看、来改（Esc 或 F11 退出）")
        bar.addWidget(self.full_btn)
        self.full_window = None         # 这个视图就在全屏窗口里时，是那个窗口（按钮变成“退出全屏”）
        self.full_title = ""            # 全屏窗口的标题（项目架构图那边会填上项目名）
        lay.addLayout(bar)

        self.split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(5)
        self.canvas = arch_canvas.ArchCanvas(self)
        self.panel = arch_panel.ArchPanel(self)
        self.split.addWidget(self.canvas)
        self.split.addWidget(self.panel)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([900, 290])
        lay.addWidget(self.split, 1)

        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(6)
        self.tip = QtWidgets.QLabel()
        self.tip.setObjectName("ArchTip")
        self.tip.setWordWrap(True)
        self.tip.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        self.tip.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        bottom.addWidget(self.tip, 1)
        self.progress = QtWidgets.QLabel()
        self.progress.setObjectName("ArchProgress")
        self.progress.setStyleSheet(f"color:{theme.ACCENT}; font-size:9pt;")
        self.progress.hide()
        bottom.addWidget(self.progress)
        self.cancel_btn = _tool("取消扫描", "ArchScanCancel", "不扫了（图不会改）")
        self.cancel_btn.hide()
        bottom.addWidget(self.cancel_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        self.undo_btn = QtWidgets.QPushButton("撤销")
        self.undo_btn.setObjectName("ArchUndo")
        self.undo_btn.setStyleSheet(f"QPushButton {{ background:transparent; border:none; color:{theme.ACCENT}; }}")
        self.undo_btn.hide()
        bottom.addWidget(self.undo_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        lay.addLayout(bottom)

        self.add_btn.clicked.connect(self.add_node_clicked)
        self.arrange_btn.clicked.connect(self.arrange)
        self.scan_btn.clicked.connect(self.scan_clicked)
        self.rescan_btn.clicked.connect(self.rescan_clicked)
        self.zoom_out_btn.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom() / 1.25))
        self.zoom_in_btn.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom() * 1.25))
        self.fit_btn.clicked.connect(self.canvas.fit_all)
        self.full_btn.clicked.connect(self.toggle_fullscreen)
        self.search.textChanged.connect(self.search_changed)
        self.panel_btn.toggled.connect(self.show_panel)
        self.cancel_btn.clicked.connect(lambda: arch_scan.cancel(self.k, self.wid))
        self.undo_btn.clicked.connect(self.undo)

        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self._poll_scan)

        self.k.bus.on("arch-changed", self._arch_changed, self)

        # 按留着的状态画出来（改了代码重新载入后照旧）
        self.search.blockSignals(True)
        self.search.setText(self.st.get("Search") or "")
        self.search.blockSignals(False)
        self.panel_btn.blockSignals(True)
        self.panel_btn.setChecked(bool(self.st.get("Panel", True)))
        self.panel_btn.blockSignals(False)
        self.panel.setVisible(bool(self.st.get("Panel", True)))
        self.canvas.rebuild()
        zoom = self.st.get("Zoom") or self.arch.get("Zoom") or 1.0
        self.canvas.set_zoom(zoom)
        if self.selection() is None:
            self.st["Sel"] = None
        self.panel.show_selection()
        self.set_tip(self.st.get("Tip") or "")
        self.refresh_undo()
        self.ai_undo()              # 没开着这张图时 AI 改了它：打开时照样能撤销
        self.refresh_undo()
        self.refresh_toolbar()
        if arch_scan.job(self.k, self.wid) is not None:
            self._scanning(True)
            self.timer.start()
        QtCore.QTimer.singleShot(0, lambda: self._restore_center(saved_center))

    def _restore_center(self, center):
        try:
            if center:
                self.canvas.centerOn(QtCore.QPointF(center[0], center[1]))
            elif self.arch["Nodes"]:
                self.canvas.centerOn(self.canvas.scene_.itemsBoundingRect().center())
            else:
                self.canvas.centerOn(QtCore.QPointF(500, 320))
        except RuntimeError:
            pass        # 方框已经没了

    # ───────────────────────── 查、选 ─────────────────────────

    def node(self, node_id):
        return arch_scan.find_node(self.arch, node_id) if node_id else None

    def link(self, link_id):
        return arch_scan.find_link(self.arch, link_id) if link_id else None

    def selection(self):
        sel = self.st.get("Sel")
        if not sel or len(sel) != 2:
            return None
        if (sel[0] == "node" and self.node(sel[1]) is None) or (sel[0] == "link" and self.link(sel[1]) is None):
            return None
        return sel[0], sel[1]

    def multi(self):
        """多选的方框（按住鼠标拖出一个框、Ctrl+点、Ctrl+A）：还在图上的那些编号。少于两个就不算多选。"""
        ids = [x for x in self.st.get("Multi") or [] if self.node(x) is not None]
        return ids if len(ids) >= 2 else []

    def is_selected(self, kind, id_):
        sel = self.st.get("Sel")
        if kind == "node" and id_ in (self.st.get("Multi") or []):
            return True
        return bool(sel) and sel[0] == kind and sel[1] == id_

    def set_multi(self, ids, live=False):
        """选中好几个方框。只剩一个就是普通的选中，一个都没有就是都不选。live：拖框的途中（只重画，不换右边、不改说明）。"""
        ids = [x for i, x in enumerate(ids) if self.node(x) is not None and x not in ids[:i]]
        if len(ids) < 2 and not live:
            return self.select("node", ids[0]) if ids else self.select(None)
        self.st["Multi"] = ids
        self.st["Sel"] = None
        self.canvas.restyle()
        if live:
            return
        self.panel.show_selection()
        self.set_tip(f"选中了 {len(ids)} 个方框：按住其中一个拖动，一起移动；按 Delete 一起删除；"
                     "按住 Ctrl 点方框可以加选、减选；按 Esc 或点空白处取消。")

    def select_all(self):
        self.set_multi([n["Id"] for n in self.arch["Nodes"]])

    def select(self, kind, id_=None, center=False, item=""):
        """选中一个方框（"node"）或一条连线（"link"）；kind 为 None 表示都不选（右边显示资料库）。多选跟着取消。"""
        self.st["Multi"] = []
        self.st["Sel"] = [kind, id_] if kind and id_ else None
        self.st["Item"] = item or ""
        self.canvas.restyle()
        if center and kind == "node":
            self.canvas.center_on_node(id_)
        self.panel.show_selection()

    def jump(self, node_id, item_id=""):
        """资料库里点了一条：选中那个方框，画布移过去；是一份资料就在右边选中它。"""
        if self.node(node_id) is None:
            return
        if not self.panel.isVisible():
            self.panel_btn.setChecked(True)
        self.select("node", node_id, center=True, item=item_id)

    def set_tip(self, text):
        self.st["Tip"] = text or ""
        self.tip.setText(text or HELP)

    # ───────────────────────── 改了以后 ─────────────────────────

    def touch(self):
        """数据改了：「撤销」那一步作废（撤销只撤刚做的那一步，后面又改了别的就不撤了）。"""
        self.st["Rev"] = int(self.st.get("Rev") or 0) + 1
        self.refresh_undo()

    def snapshot(self):
        return copy.deepcopy({"Nodes": self.arch["Nodes"], "Links": self.arch["Links"], "Source": self.arch["Source"]})

    def record(self, what, snap):
        """刚做完一步可以撤销的改动（自动排列、删除、从代码生成）。"""
        self.st["Rev"] = int(self.st.get("Rev") or 0) + 1
        self.st["Undo"] = {"What": what, "Data": snap, "Rev": self.st["Rev"]}
        self.refresh_undo()

    def ai_undo(self, advanced=False):
        """
        AI 不用问就改了这张图（panel_tools_arch._direct 把改之前的样子放在 k.runtime["arch_ai_undo"]）：
        「撤销」就是把它这一轮对这张图的改动一次撤回。中间用户自己又改过（Rev 对不上）就不给撤了。
        advanced：刚刚因为它的改动 touch 过一次（Rev 多了 1）。
        """
        pending = (self.k.runtime.get("arch_ai_undo") or {}).get(self.wid)
        if not pending:
            return
        rev = int(self.st.get("Rev") or 0)
        if pending.get("Rev") != (rev - 1 if advanced else rev):
            return
        pending["Rev"] = rev
        self.st["Undo"] = {"What": pending.get("What") or "AI 刚才改的图", "Data": pending["Data"], "Rev": rev}
        self.refresh_undo()

    def refresh_undo(self):
        u = self.st.get("Undo")
        ok = bool(u) and u.get("Rev") == self.st.get("Rev")
        self.undo_btn.setVisible(ok)
        if ok:
            self.undo_btn.setText("撤销：" + u.get("What", ""))

    def undo(self):
        u = self.st.get("Undo")
        if not u or u.get("Rev") != self.st.get("Rev"):
            return False
        data = u["Data"]
        self.arch["Nodes"], self.arch["Links"], self.arch["Source"] = data["Nodes"], data["Links"], data["Source"]
        self.st["Undo"] = None
        self.st["Missing"] = []
        self.touch()
        store.save(self.k)
        self.canvas.rebuild()
        self.panel.show_selection()
        self.refresh_toolbar()
        self.set_tip(f"已撤销：{u.get('What')}。")
        return True

    def data_edited(self):
        self.touch()
        store.save_soon(self.k)

    def node_edited(self, node_id):
        self.canvas.update_node(node_id)
        self.data_edited()

    def node_moved(self, node_id):
        self.data_edited()

    def items_changed(self, node_id, select_item=""):
        self.canvas.update_node(node_id)
        self.st["Item"] = select_item or ""
        self.panel.refresh_items(select_item)
        self.touch()
        store.save(self.k)

    def link_edited(self, link_id):
        self.canvas.update_link(link_id)
        self.data_edited()

    def _structure_changed(self, save_now=True):
        self.canvas.rebuild()
        self.panel.show_selection()
        self.arrange_btn.setEnabled(bool(self.arch["Nodes"]))
        if save_now:
            store.save(self.k)

    def _arch_changed(self, widget_id=None):
        """AI 经用户同意改了图（或者别处改的）：按数据整个重画。"""
        if widget_id not in (None, self.wid):
            return
        self.arch = arch_scan.arch_of(self.widget)
        ids = {n["Id"] for n in self.arch["Nodes"]}
        self.st["Missing"] = [x for x in self.st.get("Missing") or [] if x in ids]
        self.touch()
        self.ai_undo(advanced=True)
        if self.selection() is None:
            self.st["Sel"] = None
        self._structure_changed(save_now=False)
        self.refresh_toolbar()

    # ───────────────────────── 方框 ─────────────────────────

    def add_node_at(self, x, y, rename=True, title="新方框"):
        n = arch_scan.new_node(title, "模块")
        others = list(self.arch["Nodes"])
        n["X"], n["Y"] = arch_scan.free_spot(others, x - n["W"] / 2, y - n["H"] / 2, n["W"], n["H"])
        self.arch["Nodes"].append(n)
        self.touch()
        self._structure_changed()
        self.select("node", n["Id"])
        self.canvas.ensureVisible(self.canvas.node_items[n["Id"]].sceneBoundingRect(), 40, 40)
        if rename:
            if not self.panel.isVisible():
                self.panel_btn.setChecked(True)
            self.panel.focus_title()
        self.set_tip("加了一个方框：在右边写名称和说明；从它右边的蓝色小圆点拖到别的方框上就能连线。")
        return n

    def add_node_clicked(self):
        c = self.canvas.center_point()
        return self.add_node_at(c.x(), c.y())

    def set_color(self, node_id, color):
        n = self.node(node_id)
        if n is None:
            return
        n["Color"] = color if arch_scan.is_color(color) else ""
        self.node_edited(node_id)
        store.save(self.k)

    def open_path(self, node_id):
        n = self.node(node_id)
        folder = self.arch["Source"].get("Folder") or ""
        if n is None or not n.get("Path") or not folder:
            return False
        full = os.path.normpath(os.path.join(folder, n["Path"]))
        if os.path.isfile(full) or (n.get("Kind") == "文件" and not os.path.isdir(full)):
            full = os.path.dirname(full)
        return arch_panel.open_target(self.k, "folder", full)

    def delete_node(self, node_id, ask=True):
        n = self.node(node_id)
        if n is None:
            return False
        links = arch_scan.links_of(self.arch, node_id)
        items = n.get("Items") or []
        text = f"删除方框「{n.get('Title') or '（没有名称）'}」吗？"
        if links:
            text += f"\n\n连到它的 {len(links)} 条连线会一起删除。"
        if items:
            text += f"\n挂在它上面的 {len(items)} 份资料也会一起删除（只是记录，文件本身不会删）。"
        if ask and not dialogs.confirm(self.k, "删除方框", text, ok="删除", danger=True):
            return False
        snap = self.snapshot()
        arch_scan.remove_node(self.arch, node_id)
        self.st["Missing"] = [x for x in self.st.get("Missing") or [] if x != node_id]
        if self.is_selected("node", node_id):
            self.st["Sel"] = None
        self.record(f"删除「{n.get('Title') or '方框'}」", snap)
        self._structure_changed()
        self.set_tip(f"已删除方框「{n.get('Title')}」。点下面的「撤销」可以找回来。")
        return True

    # ───────────────────────── 连线 ─────────────────────────

    def add_link(self, frm, to, label=arch_scan.DEFAULT_LABEL):
        a, b = self.node(frm), self.node(to)
        if a is None or b is None or frm == to:
            return None
        old = arch_scan.link_between(self.arch, frm, to)
        if old is not None:
            self.select("link", old["Id"])
            self.set_tip(f"「{a.get('Title')}」→「{b.get('Title')}」已经连着了（关系：{old.get('Label') or '没写'}）。")
            return old
        l = arch_scan.new_link(frm, to, label)
        self.arch["Links"].append(l)
        self.touch()
        self._structure_changed()
        self.select("link", l["Id"])
        self.set_tip(f"连上了「{a.get('Title')}」→「{b.get('Title')}」，关系先写成「{label}」：在右边可以改成调用、包含、读写……或者自己写。")
        return l

    def set_label(self, link_id, text):
        l = self.link(link_id)
        if l is None:
            return
        l["Label"] = (text or "").strip()
        self.link_edited(link_id)
        store.save(self.k)
        if self.is_selected("link", link_id):
            self.panel.show_selection()

    def ask_label(self, link_id):
        l = self.link(link_id)
        if l is None:
            return
        text = dialogs.text_input(self.k, "连线的关系", "这两块之间是什么关系？（比如：调用、依赖、包含、读写、引用、通知……）", l.get("Label") or "")
        if text is not None:
            self.set_label(link_id, text)

    def reverse_link(self, link_id):
        l = self.link(link_id)
        if l is None:
            return
        if arch_scan.link_between(self.arch, l["To"], l["From"]) is not None:
            self.set_tip("反方向已经有一条连线了，没有改。")
            return
        l["From"], l["To"] = l["To"], l["From"]
        self.touch()
        self._structure_changed()
        a, b = self.node(l["From"]) or {}, self.node(l["To"]) or {}
        self.set_tip(f"箭头换了方向：现在是「{a.get('Title')}」→「{b.get('Title')}」。")

    def delete_link(self, link_id, ask=True):
        l = self.link(link_id)
        if l is None:
            return False
        a, b = self.node(l["From"]) or {}, self.node(l["To"]) or {}
        extra = "\n\n这是从代码生成的连线：重新扫描时如果代码里还有这个引用，它会再出现。" if l.get("Auto") else ""
        if ask and not dialogs.confirm(self.k, "删除连线", f"删除「{a.get('Title')}」→「{b.get('Title')}」这条连线吗？{extra}", ok="删除", danger=True):
            return False
        snap = self.snapshot()
        arch_scan.remove_link(self.arch, link_id)
        if self.is_selected("link", link_id):
            self.st["Sel"] = None
        self.record("删除连线", snap)
        self._structure_changed()
        self.set_tip("已删除连线。点下面的「撤销」可以找回来。")
        return True

    def delete_selection(self):
        many = self.multi()
        if many:
            return self.delete_nodes(many)
        sel = self.selection()
        if sel is None:
            self.set_tip("先点一下要删除的方框或连线（按住鼠标拖出一个框可以选好几个），再按 Delete。")
            return False
        return self.delete_node(sel[1]) if sel[0] == "node" else self.delete_link(sel[1])

    def delete_nodes(self, ids, ask=True):
        """一起删掉好几个方框（问一次，一步撤销）。"""
        nodes = [n for n in (self.node(x) for x in ids) if n is not None]
        if not nodes:
            return False
        if len(nodes) == 1:
            return self.delete_node(nodes[0]["Id"], ask)
        gone = {n["Id"] for n in nodes}
        links = [l for l in self.arch["Links"] if l["From"] in gone or l["To"] in gone]
        items = sum(len(n.get("Items") or []) for n in nodes)
        names = "、".join(f"「{n.get('Title') or '（没有名称）'}」" for n in nodes[:5]) + ("等" if len(nodes) > 5 else "")
        text = f"删除选中的 {len(nodes)} 个方框（{names}）吗？"
        if links:
            text += f"\n\n连到它们的 {len(links)} 条连线会一起删除。"
        if items:
            text += f"\n挂在它们上面的 {items} 份资料也会一起删除（只是记录，文件本身不会删）。"
        if ask and not dialogs.confirm(self.k, "删除方框", text, ok="删除", danger=True):
            return False
        snap = self.snapshot()
        for n in nodes:
            arch_scan.remove_node(self.arch, n["Id"])
        self.st["Missing"] = [x for x in self.st.get("Missing") or [] if x not in gone]
        self.st["Multi"] = []
        if self.selection() is None:
            self.st["Sel"] = None
        self.record(f"删除 {len(nodes)} 个方框", snap)
        self._structure_changed()
        self.set_tip(f"已删除 {len(nodes)} 个方框。点下面的「撤销」可以找回来。")
        return True

    def nodes_moved(self, ids, snap):
        """一起拖动了好几个方框：能一步撤销。"""
        self.record(f"移动 {len(ids)} 个方框", snap)
        store.save_soon(self.k)

    # ───────────────────────── 全屏 ─────────────────────────

    def toggle_fullscreen(self):
        """铺满整个屏幕（见 wp.ui.fullscreen）；已经在全屏窗口里就是退出。"""
        if self.full_window is not None:
            self.full_window.close()
            return None
        from wp.ui import fullscreen
        zoom = (self.st.get("Zoom"), self.arch.get("Zoom"))
        title = self.full_title or self.widget.get("Title") or "架构图"

        def make():
            view = ArchView(self.ctx)
            view.full_title = title
            return view

        def back():
            self.st["Zoom"], self.arch["Zoom"] = zoom       # 全屏里缩放过：方框里还是原来的大小
            self.reload_from_data()
        win = fullscreen.show(self.k, self, title, make, back)
        win.view.full_window = win
        win.view.full_btn.hide()        # 全屏窗口上面自己有「退出全屏」
        win.view.canvas.setFocus()
        QtCore.QTimer.singleShot(0, win.view.canvas.fit_all)        # 整张图放进屏幕（窗口摆好以后）
        return win

    def reload_from_data(self):
        """数据在别处（全屏窗口）改过了：按数据整个重画，选中、撤销都接着用。"""
        self.arch = arch_scan.arch_of(self.widget)
        self.canvas.rebuild()
        self.panel.show_selection()
        self.refresh_undo()
        self.refresh_toolbar()

    # ───────────────────────── 排列、缩放、搜索、面板 ─────────────────────────

    def arrange(self):
        if not self.arch["Nodes"]:
            return
        snap = self.snapshot()
        arch_scan.arrange(self.arch)
        self.record("自动排列", snap)
        self._structure_changed()
        self.canvas.fit_all()
        self.set_tip("已按连线分层排好：用别人的在上面，被用的在下面；没有连线的排在最下面。不满意可以点「撤销」。")

    def zoom_changed(self, z):
        self.st["Zoom"] = z
        self.zoom_text.setText(f"{round(z * 100)}%")
        if abs(float(self.arch.get("Zoom") or 1.0) - z) > 0.001:
            self.arch["Zoom"] = round(z, 3)
            store.save_soon(self.k)

    def search_changed(self, text):
        self.st["Search"] = text
        if not self.panel.isVisible():
            self.panel_btn.setChecked(True)
        if self.selection() is not None:
            self.select(None)           # 搜东西时右边换成资料库
        else:
            self.panel.refresh_library()

    def show_panel(self, on):
        self.st["Panel"] = bool(on)
        self.panel.setVisible(bool(on))

    # ───────────────────────── 从代码生成 ─────────────────────────

    def pick(self, kind, title):
        """选文件夹 / 文件（测试时交给 k.runtime["pick_hook"]）。"""
        hook = self.k.runtime.get("pick_hook")
        if hook is not None:
            return hook(kind, title)
        start = self.arch["Source"].get("Folder") or ""
        if kind == "folder":
            return dialogs.pick_folder(self.k, title, start)
        return dialogs.pick_file(self.k, title)

    def refresh_toolbar(self):
        src = self.arch["Source"]
        scanning = arch_scan.job(self.k, self.wid) is not None
        self.rescan_btn.setEnabled(bool(src.get("Folder")) and not scanning)
        self.scan_btn.setEnabled(not scanning)
        if src.get("Folder"):
            when = model.parse_time(src.get("Scanned"))
            self.rescan_btn.setToolTip(f"再读一遍 {src['Folder']}（{'按文件' if src.get('Detail') == 'file' else '按文件夹'}"
                                       + (f"，上次 {when:%Y-%m-%d %H:%M}" if when else "") + "）：只更新自动生成的方框和连线，"
                                       "你写的说明、挂的资料、摆的位置、手画的都不动。")
        self.arrange_btn.setEnabled(bool(self.arch["Nodes"]))

    def scan_clicked(self):
        folder = self.pick("folder", "选一个项目文件夹（只读这个文件夹里面的代码）")
        if not folder:
            return False
        answer = dialogs.ask(self.k, "从代码生成", SCAN_QUESTION, ("按文件夹", "按文件", "取消"))
        if answer not in ("按文件夹", "按文件"):
            return False
        return self.start_scan(folder, "file" if answer == "按文件" else "folder")

    def rescan_clicked(self):
        src = self.arch["Source"]
        folder = src.get("Folder") or ""
        if not folder:
            return False
        if not os.path.isdir(folder):
            dialogs.info(self.k, "重新扫描", f"找不到上次的项目文件夹：\n{folder}\n\n它可能被挪走了。请点「从代码生成…」重新选。")
            return False
        return self.start_scan(folder, src.get("Detail") or "folder")

    def start_scan(self, folder, detail):
        arch_scan.start(self.k, self.wid, folder, detail)
        self._scanning(True)
        self.timer.start()
        return True

    def _scanning(self, on):
        self.progress.setVisible(on)
        self.cancel_btn.setVisible(on)
        if on:
            self.progress.setText("正在扫描……")
            self.scan_btn.setEnabled(False)
            self.rescan_btn.setEnabled(False)
        else:
            self.refresh_toolbar()

    def _poll_scan(self):
        entry = arch_scan.job(self.k, self.wid)
        if entry is None:
            self.timer.stop()
            self._scanning(False)
            return
        if not entry.get("done"):
            self.progress.setText(entry.get("text") or "正在扫描……")
            return
        arch_scan.take(self.k, self.wid)
        self.timer.stop()
        self._scanning(False)
        if entry.get("error"):
            self.set_tip("扫描取消了，图没有改。" if entry.get("cancelled") else "没能从代码生成：" + entry["error"])
            return
        self.apply_scan(entry["result"])

    def apply_scan(self, result):
        """把扫描结果并进图里；代码里没了的自动方框先标出来，问用户删不删。"""
        if result.get("too_many"):
            self.set_tip(result.get("note") or "")
            dialogs.info(self.k, "方框太多", result.get("note") or "")
            return None
        first = not self.arch["Nodes"]
        snap = self.snapshot()
        report = arch_scan.merge(self.arch, result)
        self.st["Missing"] = []
        self.record("从代码生成", snap)
        store.save(self.k)
        self.canvas.rebuild()
        if first:
            self.canvas.fit_all()
        self.refresh_toolbar()
        msg = (f"从代码生成：新加了 {report['added']} 个方框、{report['links_added']} 条连线"
               + (f"，更新了 {report['updated']} 个方框的说明" if report["updated"] else "")
               + (f"，去掉了 {report['links_removed']} 条代码里已经没有的自动连线" if report["links_removed"] else "")
               + "。" + (result.get("note") or ""))
        missing = [x for x in report["missing"] if self.node(x) is not None]
        if missing:
            self.st["Missing"] = list(missing)
            self.canvas.restyle()
            names = "、".join(f"「{self.node(x).get('Title')}」" for x in missing[:12]) + (" 等" if len(missing) > 12 else "")
            answer = dialogs.ask(self.k, "代码里没了的方框",
                                 f"这次扫描在代码里找不到这 {len(missing)} 个自动生成的方框对应的模块：\n{names}\n\n"
                                 "要删除它们吗？连到它们的连线、挂在上面的资料会一起删除。\n选「留着」的话，它们会用红色虚线框标出来。",
                                 ("删除这些方框", "留着"), default="留着", danger=True)
            if answer == "删除这些方框":
                for x in missing:
                    arch_scan.remove_node(self.arch, x)
                self.st["Missing"] = []
                self.record("从代码生成", snap)
                store.save(self.k)
                self.canvas.rebuild()
                msg += f" 删掉了代码里没了的 {len(missing)} 个方框。"
            else:
                msg += f" 代码里没了的 {len(missing)} 个方框先留着（红色虚线框），下次扫描还会再问。"
        if self.selection() is None:
            self.st["Sel"] = None
        self.panel.show_selection()
        self.set_tip(msg + " 不满意可以点「撤销」。")
        return report


def create(ctx):
    return ArchView(ctx)
