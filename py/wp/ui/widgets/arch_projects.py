"""
「项目架构图」方框（ProjectArch，2026-12-05 用户要的「栏目架构图」）：跟着「AI 团队」里的项目走，每个项目一张架构图。

- 上面一行：项目（ProjectArchBox，和「AI 团队」的项目表一样的树，小项目缩进）、项目文件夹（ProjectArchFolder）、
  「用项目文件夹生成」（ProjectArchScan）。下面是一张普通的架构图（wp.ui.widgets.arch.ArchView，画法、资料、扫描全都一样）。
- 每个项目的图存在方框的 ProjectArchs[项目编号] 里（见 arch_scan.project_sheet），上次看的是哪个项目记在 ProjectId。
- 第一次看某个项目、图还是空的、项目有文件夹：自动用项目文件夹生成一次（只读那个文件夹；生成过就记下 AutoScanned，
  之后不再自动生成，要更新点「用项目文件夹生成」或「重新扫描」）。
- 「AI 团队」里换了团队（team-show 事件）、项目增删改名（projects-changed），这里跟着换。项目删了，它的图先留在数据里。
"""
import os

from PySide6 import QtCore, QtWidgets

from wp.agents import projects
from wp.core import store
from wp.ui import theme
from wp.ui import widgets as kinds
from wp.ui.team import ui
from wp.ui.widgets import arch, arch_scan

EMPTY = "还没有项目。到「AI 团队」里新建项目（「AI 项目表」里点「＋ 新建项目…」），这里每个项目会有一张自己的架构图。"
NO_FOLDER = "这个项目还没有项目文件夹：到「AI 团队 → AI 项目表」里给它设一个，这里就能一键生成；也可以在下面点「从代码生成…」自己选文件夹。"


class ProjectArchView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.widget = ctx.widget
        self.view = None            # 正在显示的那张架构图（ArchView）
        self.shown = None           # 它是哪个项目的
        self.setObjectName("ProjectArchView")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        top = QtWidgets.QHBoxLayout()
        top.setContentsMargins(14, 0, 14, 0)
        top.setSpacing(8)
        title = QtWidgets.QLabel("项目")
        title.setStyleSheet("font-weight:600;")
        top.addWidget(title)
        self.project_box = ui.combo("ProjectArchBox", "选一个「AI 团队」里的项目，看它的架构图")
        self.project_box.setMinimumWidth(180)
        self.project_box.setMaximumWidth(340)
        top.addWidget(self.project_box, 1)
        self.folder = QtWidgets.QLabel()
        self.folder.setObjectName("ProjectArchFolder")
        self.folder.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        self.folder.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        top.addWidget(self.folder, 2)
        self.scan_btn = QtWidgets.QPushButton("用项目文件夹生成")
        self.scan_btn.setObjectName("ProjectArchScan")
        theme.flag(self.scan_btn, "primary")
        top.addWidget(self.scan_btn)
        lay.addLayout(top)

        self.empty = ui.note(EMPTY, "ProjectArchEmpty")
        self.empty.setContentsMargins(14, 8, 14, 0)
        lay.addWidget(self.empty)
        self.holder = QtWidgets.QVBoxLayout()
        self.holder.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self.holder, 1)

        # 扫描的时候按钮变灰，扫完了（ArchView 自己取结果）再亮起来
        self.watch = QtCore.QTimer(self)
        self.watch.setInterval(400)
        self.watch.timeout.connect(self._watch)
        self.project_box.currentIndexChanged.connect(self._picked)
        self.scan_btn.clicked.connect(self.scan_project)
        bus = self.k.bus
        bus.on("projects-changed", self.refresh, self)
        bus.on("team-show", self._team_shown, self)
        self.refresh()

    # ───────────────────────── 项目 ─────────────────────────

    def project(self):
        return projects.find(self.k, self.shown) if self.shown else None

    def _wanted(self):
        """该显示哪个项目：上次看的（还在的话），不然第一个项目。"""
        order = projects.tree_order(self.k)
        last = self.widget.get("ProjectId") or ""
        if any(p["Id"] == last for p in order):
            return last
        return order[0]["Id"] if order else ""

    def refresh(self, *_):
        order = projects.tree_order(self.k)
        has = bool(order)
        self.empty.setVisible(not has)
        for w in (self.project_box, self.folder, self.scan_btn):
            w.setVisible(has)
        want = self.shown if self.shown and projects.find(self.k, self.shown) else self._wanted()
        ui.fill(self.project_box, [(p["Id"], "　" * (projects.depth(self.k, p) * 2) + "📂 " + (p.get("Name") or "")) for p in order], want)
        self.show_project(want)

    def _picked(self, _i):
        pid = ui.current_id(self.project_box)
        if pid and pid != self.shown:
            self.k.later(lambda: self.show_project(pid))

    def _team_shown(self, _section_id, project_id=""):
        """「AI 团队」里换到了某个项目：这里也换过去（换到“没放进项目的主体”不跟）。"""
        if project_id and project_id != self.shown and projects.find(self.k, project_id) is not None:
            self.select(project_id)

    def select(self, project_id):
        """换到这个项目（测试、别处用）。"""
        for i in range(self.project_box.count()):
            if self.project_box.itemData(i, ui.ID_ROLE) == project_id:
                self.project_box.blockSignals(True)
                self.project_box.setCurrentIndex(i)
                self.project_box.blockSignals(False)
                self.show_project(project_id)
                return True
        return False

    def show_project(self, project_id):
        p = projects.find(self.k, project_id) if project_id else None
        if p is None:
            self._drop_view()
            self.shown = None
            return
        if project_id != self.shown or self.view is None:
            self._drop_view()
            sheet = arch_scan.project_sheet(self.widget, project_id)
            self.view = arch.ArchView(kinds.Ctx(self.k, self.ctx.section, sheet))
            self.view.full_title = f"{self.widget.get('Title') or '项目架构图'} · 项目「{projects.path_name(self.k, p)}」"
            self.holder.addWidget(self.view, 1)
            self.shown = project_id
            if self.widget.get("ProjectId") != project_id:
                self.widget["ProjectId"] = project_id
                store.save_soon(self.k)
            # 同一个栏目里“只能选这个项目的 AI”的聊天方框跟着换
            self.k.bus.emit("project-arch-shown", (self.ctx.section or {}).get("Id") or "", project_id)
        self.refresh_header()
        self._auto_scan()
        if self.view is not None and arch_scan.job(self.k, self.view.wid) is not None:
            self.watch.start()          # 换回一个还在扫描的项目

    def _drop_view(self):
        if self.view is not None:
            self.view.hide()
            self.view.setParent(None)
            self.view.deleteLater()
            self.view = None

    # ───────────────────────── 项目文件夹、生成 ─────────────────────────

    def folder_of(self):
        p = self.project()
        return ((p or {}).get("Folder") or "").strip()

    def refresh_header(self):
        folder = self.folder_of()
        ok = bool(folder) and os.path.isdir(folder)
        if not folder:
            self.folder.setText(NO_FOLDER)
        elif not ok:
            self.folder.setText(f"项目文件夹找不到了：{folder}（它可能被挪走了，到「AI 项目表」里改一下）")
        else:
            self.folder.setText("项目文件夹：" + folder)
        self.folder.setToolTip(self.folder.text())
        scanning = self.view is not None and arch_scan.job(self.k, self.view.wid) is not None
        self.scan_btn.setEnabled(ok and not scanning)
        self.scan_btn.setToolTip(f"读一遍 {folder}，画出（或者更新）这个项目的架构：模块和它们之间的引用。"
                                 "已经画过的，只更新自动生成的方框和连线，你写的说明、挂的资料、摆的位置、手画的都不动。" if ok else NO_FOLDER)

    def _auto_scan(self):
        """这个项目的图还是空的、有项目文件夹、还没自动生成过：用项目文件夹生成一次。"""
        sheet = arch_scan.project_sheet(self.widget, self.shown)
        folder = self.folder_of()
        if self.view is None or sheet["Arch"]["Nodes"] or sheet.get("AutoScanned") or not folder or not os.path.isdir(folder):
            return
        if arch_scan.job(self.k, self.view.wid) is not None:
            return
        sheet["AutoScanned"] = True
        store.save_soon(self.k)
        self.view.start_scan(folder, "folder")
        self.watch.start()
        self.view.set_tip(f"第一次打开这个项目：正在用项目文件夹 {folder} 生成架构图……")
        self.refresh_header()

    def scan_project(self):
        """「用项目文件夹生成」：画过的就按上次的粗细（按文件夹 / 按文件）重新扫描，没画过的按文件夹。"""
        folder = self.folder_of()
        if self.view is None or not folder or not os.path.isdir(folder):
            return False
        src = self.view.arch["Source"]
        same = os.path.normcase(src.get("Folder") or "") == os.path.normcase(folder)
        detail = (src.get("Detail") or "folder") if same else "folder"
        arch_scan.project_sheet(self.widget, self.shown)["AutoScanned"] = True
        ok = self.view.start_scan(folder, detail)
        self.refresh_header()
        self.watch.start()
        return ok

    def _watch(self):
        if self.view is None or arch_scan.job(self.k, self.view.wid) is None:
            self.watch.stop()
        self.refresh_header()


def create(ctx):
    return ProjectArchView(ctx)
