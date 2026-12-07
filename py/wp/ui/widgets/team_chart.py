"""
AI 团队层级（和 C# 版 Views/OrgView 一样）：每个主体是一个方框，连线表示上下级。
拖方框 = 移动位置；从方框下方的圆点拖到另一个方框 = 选谁当谁的上级；双击连线 = 断开；右键方框 = 归类、转移、添加、删除等。
点一个方框就选中它，同一个栏目里的「AI 明细」方框显示它的设置（见 wp.ui.team.focus）。
显示哪个团队由同一个栏目的几个方框共用（focus.scope），在「AI 项目表」或上面的“当前团队”里就地切换，不换栏目。

画布本身在 team_canvas.py，右键菜单在 team_menu.py。
测试用：画布上的方框是 objectName 为 "Agent_<编号>" 的小部件，node.pick() = 点一下选中，node.open_menu() = 右键菜单；
右键菜单是 view.menu（QMenu），里面每一项的 objectName 和 C# 版的 AutomationId 一样。
"""
from PySide6 import QtCore, QtWidgets

from wp.agents import org, projects
from wp.core import model, store
from wp.ui import theme
from wp.ui.team import focus as focuses
from wp.ui.team import ui
from wp.ui.widgets import team_canvas

HELP = ("点方框选中它，在「AI 明细」里改设置；右键方框可以归类到项目、转移、添加下级、删除。按住方框拖动可以移动位置；"
        "按住鼠标滚轮拖动可以移动整个画面，按住 Ctrl 滚动滚轮可以缩放。连上下级：按住方框下面的蓝色圆点，拖到另一个方框上松开。双击连线可以断开。"
        "在空白处按住拖出一个框可以多选（Ctrl+点加选、Ctrl+A 全选），选中的一起拖动；「全屏」铺满整个屏幕。")

ZOOM_MIN, ZOOM_MAX = 0.3, 2.0


class OrgView(QtWidgets.QWidget):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self.k = ctx.k
        self.section = ctx.section
        self.focus = focuses.get(self.k, ctx.section)
        self.menu = None            # 现在开着的右键菜单（测试从这里找菜单项）
        self.loading = False
        self.setObjectName("OrgView")

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 12)
        lay.setSpacing(4)
        top = QtWidgets.QHBoxLayout()
        self.team_title = QtWidgets.QLabel("当前团队")
        self.team_title.setStyleSheet("font-weight:600;")
        top.addWidget(self.team_title)
        self.team_box = ui.combo("TeamBox", "切换到别的项目的团队（没放进项目的主体也在这里）")
        self.team_box.setAccessibleName("切换团队")
        self.team_box.setMinimumWidth(180)
        self.team_box.setMaximumWidth(340)
        top.addWidget(self.team_box, 1)
        self.new_btn = QtWidgets.QPushButton("＋ 新建主体")
        self.new_btn.setObjectName("NewBtn")
        theme.flag(self.new_btn, "primary")
        top.addWidget(self.new_btn)
        self.arrange_btn = QtWidgets.QPushButton("自动排列")
        self.arrange_btn.setObjectName("ArrangeBtn")
        top.addWidget(self.arrange_btn)
        # 缩放：－ / 比例（点一下回到 100%）/ ＋ / 整张图放进窗口；Ctrl+滚轮也行。比例存在这个方框的 OrgZoom 里
        zoom_row = QtWidgets.QHBoxLayout()
        zoom_row.setSpacing(2)
        self.zoom_out_btn = QtWidgets.QPushButton("－")
        self.zoom_out_btn.setObjectName("OrgZoomOut")
        self.zoom_out_btn.setToolTip("缩小（按住 Ctrl 滚动滚轮也可以）")
        self.zoom_text = QtWidgets.QPushButton("100%")
        self.zoom_text.setObjectName("OrgZoomText")
        self.zoom_text.setToolTip("现在的缩放比例；点一下回到 100%")
        self.zoom_in_btn = QtWidgets.QPushButton("＋")
        self.zoom_in_btn.setObjectName("OrgZoomIn")
        self.zoom_in_btn.setToolTip("放大（按住 Ctrl 滚动滚轮也可以）")
        self.zoom_fit_btn = QtWidgets.QPushButton("适合")
        self.zoom_fit_btn.setObjectName("OrgZoomFit")
        self.zoom_fit_btn.setToolTip("把这张图上所有的方框都放进看得见的区域")
        for b in (self.zoom_out_btn, self.zoom_in_btn):
            b.setFixedWidth(30)
        self.zoom_text.setMinimumWidth(52)
        for b in (self.zoom_out_btn, self.zoom_text, self.zoom_in_btn, self.zoom_fit_btn):
            zoom_row.addWidget(b)
        top.addSpacing(6)
        top.addLayout(zoom_row)
        self.full_btn = QtWidgets.QPushButton("全屏")
        self.full_btn.setObjectName("OrgFullScreen")
        self.full_btn.setToolTip("铺满整个屏幕来看、来改（Esc 或 F11 退出）")
        top.addWidget(self.full_btn)
        self.full_window = None         # 这个视图就在全屏窗口里时，是那个窗口（按钮变成“退出全屏”）
        lay.addLayout(top)

        # 灰色的说明：这是哪个项目的团队、向谁汇报
        self.banner = QtWidgets.QLabel()
        self.banner.setObjectName("ScopeBanner")
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet(f"background:#EEF0F4; border:1px solid {theme.LINE}; border-radius:6px; padding:6px 10px;"
                                  "color:#5B6476; font-size:9pt;")
        self.banner.hide()
        lay.addWidget(self.banner)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setObjectName("OrgScroll")
        self.scroll.setWidgetResizable(False)
        self.scroll.setStyleSheet(f"#OrgScroll {{ background:{theme.SOFT}; border:1px solid {theme.LINE}; border-radius:8px; }}")
        self.surface = team_canvas.Surface(self)
        self.scroll.setWidget(self.surface)
        lay.addWidget(self.scroll, 1)

        bottom = QtWidgets.QHBoxLayout()
        bottom.setContentsMargins(2, 4, 0, 0)
        self.tip = QtWidgets.QLabel()
        self.tip.setObjectName("Tip")
        self.tip.setWordWrap(True)
        self.tip.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
        self.tip.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        bottom.addWidget(self.tip, 1)
        self.undo_btn = QtWidgets.QPushButton("撤销")
        self.undo_btn.setObjectName("UndoBtn")
        self.undo_btn.setStyleSheet(f"QPushButton {{ background:transparent; border:none; color:{theme.ACCENT}; }}")
        self.undo_btn.hide()
        bottom.addWidget(self.undo_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        lay.addLayout(bottom)

        self.team_box.currentIndexChanged.connect(self._team_changed)
        self.new_btn.clicked.connect(self.new_clicked)
        self.arrange_btn.clicked.connect(self.arrange)
        self.undo_btn.clicked.connect(self.undo)
        self.zoom_out_btn.clicked.connect(lambda: self.set_zoom(self.zoom() / 1.25))
        self.zoom_in_btn.clicked.connect(lambda: self.set_zoom(self.zoom() * 1.25))
        self.zoom_text.clicked.connect(lambda: self.set_zoom(1.0))
        self.zoom_fit_btn.clicked.connect(self.zoom_to_fit)
        self.full_btn.clicked.connect(self.toggle_fullscreen)

        bus = self.k.bus
        bus.on("agents-changed", self._agents_changed, self)
        bus.on("agent-changed", lambda _id=None: self.redraw(), self)
        bus.on("projects-changed", self._projects_changed, self)
        bus.on("servers-changed", self.redraw, self)
        bus.on("team-show", self._scope_changed, self)
        bus.on("team-select", self._focus_changed, self)
        bus.on("team-undo", lambda sid: sid == self.focus.sid and self.refresh_undo(), self)

        self.focus.check(quiet=True)
        self.refresh_teams()
        self.redraw()
        self.refresh_undo()
        self.refresh_zoom()
        self.set_tip(self.focus.tip)

    # ───────────────────────── 跟着变 ─────────────────────────

    @property
    def scope(self):
        return self.focus.scope

    @property
    def proj(self):
        return projects.find(self.k, self.scope)

    def _agents_changed(self):
        self.focus.check()
        self.refresh_teams()
        self.redraw()
        self.refresh_undo()

    def _projects_changed(self):
        self.focus.check()
        self.refresh_teams()
        self.redraw()
        self.refresh_undo()

    def _scope_changed(self, sid, pid=""):
        """换了显示的团队（项目表里点了别的项目、双击了代表小项目的方框……）：换一张图，从左上角看起。"""
        if sid != self.focus.sid:
            return
        self.focus.show_team(pid)       # 别处直接发来的请求也照办（本来就是这个团队时什么都不做）
        self.surface.end_drag(None)
        self.set_tip("")
        self.refresh_teams()
        self.redraw()
        self.refresh_undo()
        self.scroll.horizontalScrollBar().setValue(0)
        self.scroll.verticalScrollBar().setValue(0)

    def _focus_changed(self, sid, aid=""):
        if sid != self.focus.sid:
            return
        moving = self.surface.moving
        if moving is not None and moving.get("Id") != aid:
            self.surface.end_drag(None)     # 拖动中途选中项被别处换掉：先结束拖动
        self.surface.restyle()

    def redraw(self):
        self.surface.redraw()

    def set_tip(self, text):
        self.focus.tip = text
        self.tip.setText(text or HELP)

    def refresh_undo(self):
        step = self.focus.undo
        if step is None:
            self.undo_btn.hide()
            return
        what = step.get("What") or ""
        self.undo_btn.setText("撤销：" + ui.elide(what, 24))
        self.undo_btn.setToolTip("撤销：" + what)
        self.undo_btn.show()

    def undo(self):
        self.set_tip(self.focus.undo_last())
        self.redraw()

    def refresh_banner(self):
        """画布上方那条灰色的说明：这是哪个项目的团队、向谁汇报。还没有项目时不显示。"""
        k = self.k
        if not self.scope:
            has = bool(projects.all_projects(k))
            self.banner.setVisible(has)
            self.banner.setText(f"{projects.LOOSE_NAME}：它们不属于哪个团队。旁边的 📂 是最外层的项目，双击打开那个项目的团队"
                                "（也可以在上面的「当前团队」或「AI 项目表」里切换）。右键主体可以把它挪进项目。")
            return
        p = self.proj
        if p is None:
            self.banner.hide()
            return
        lead = projects.lead(k, p)
        outer = projects.outer_boss(k, p)
        self.banner.show()
        self.banner.setText(f"项目「{projects.path_name(k, p)}」的团队。" +
                            ("还没有总管。" if lead is None else
                             f"总管「{lead.get('Name')}」向{'你' if outer is None else '「' + (outer.get('Name') or '') + '」'}汇报。") +
                            (f"项目文件夹：{p.get('Folder')}" if p.get("Folder") else ""))

    def select(self, a):
        self.focus.select(a)
        if a is not None and not self.focus.has_detail:
            self.set_tip(f"已选中「{a.get('Name')}」。这个栏目里没有「AI 明细」方框，看不到它的设置：右键它选「查看明细」，或者从「＋ 添加方框」里加一个「AI 明细」。")

    # ───────────────────────── 工具栏 ─────────────────────────

    def view_rect(self):
        """看得见的那一块，用画布坐标（没缩放时的像素）表示：(x, y, 宽, 高)。"""
        vp = self.scroll.viewport()
        z = self.zoom()
        return (self.scroll.horizontalScrollBar().value() / z, self.scroll.verticalScrollBar().value() / z,
                vp.width() / z, vp.height() / z)

    # ───────────────────────── 缩放 ─────────────────────────

    def zoom(self):
        try:
            z = float(self.ctx.widget.get("OrgZoom") or 1.0)
        except (TypeError, ValueError):
            z = 1.0
        return min(ZOOM_MAX, max(ZOOM_MIN, z))

    def set_zoom(self, z, anchor=None):
        """换缩放比例。anchor：看得见的区域里的一个点（像素），缩放前后它下面的东西不动；默认是正中间。"""
        z = min(ZOOM_MAX, max(ZOOM_MIN, round(float(z), 2)))
        if abs(z - 1.0) < 0.04:
            z = 1.0                     # 来回缩放几次后停在 100% 附近：就当 100%
        old = self.zoom()
        if z == old:
            return
        vp = self.scroll.viewport()
        if anchor is None:
            anchor = QtCore.QPointF(vp.width() / 2, vp.height() / 2)
        hb, vb = self.scroll.horizontalScrollBar(), self.scroll.verticalScrollBar()
        cx, cy = (hb.value() + anchor.x()) / old, (vb.value() + anchor.y()) / old
        self.ctx.widget["OrgZoom"] = z
        self.surface.end_drag(None)
        self.surface.redraw()
        hb.setValue(round(cx * z - anchor.x()))
        vb.setValue(round(cy * z - anchor.y()))
        self.refresh_zoom()
        store.save_soon(self.k)

    def zoom_to_fit(self):
        """把这张图上所有的方框都放进看得见的区域（最大放到 100%）。"""
        boxes = self.surface.scene.items()          # 主体的方框和项目方框
        if not boxes:
            self.set_zoom(1.0)
            return
        sc = self.surface.scene
        x0 = min(sc.x(a) for a in boxes) - org.MARGIN / 2
        y0 = min(sc.y(a) for a in boxes) - org.MARGIN / 2
        x1 = max(sc.x(a) for a in boxes) + org.NODE_W + org.MARGIN / 2
        y1 = max(sc.y(a) for a in boxes) + org.NODE_H + team_canvas.DOT + org.MARGIN / 2
        vp = self.scroll.viewport()
        z = min(1.0, vp.width() / max(1.0, x1 - x0), vp.height() / max(1.0, y1 - y0))
        self.set_zoom(z)
        z = self.zoom()
        self.scroll.horizontalScrollBar().setValue(round(max(0.0, x0) * z))
        self.scroll.verticalScrollBar().setValue(round(max(0.0, y0) * z))

    def toggle_fullscreen(self):
        """铺满整个屏幕（见 wp.ui.fullscreen）：里面是同一个团队，整张图放进屏幕；已经在全屏窗口里就是退出。"""
        if self.full_window is not None:
            self.full_window.close()
            return None
        from wp.ui import fullscreen
        had, zoom = "OrgZoom" in self.ctx.widget, self.ctx.widget.get("OrgZoom")
        p = self.proj
        title = "AI 团队" + (f" · 项目「{projects.path_name(self.k, p)}」" if p is not None else "")

        def back():
            if had:
                self.ctx.widget["OrgZoom"] = zoom           # 全屏里缩放过：方框里还是原来的大小
            else:
                self.ctx.widget.pop("OrgZoom", None)
            self.refresh_teams()
            self.redraw()
            self.refresh_zoom()
            self.refresh_undo()
            self.set_tip(self.focus.tip)
        win = fullscreen.show(self.k, self, title, lambda: OrgView(self.ctx), back)
        view = win.view
        view.full_window = win
        view.full_btn.hide()        # 全屏窗口上面自己有「退出全屏」
        QtCore.QTimer.singleShot(0, view.zoom_to_fit)
        view.surface.setFocus()
        return win

    def refresh_zoom(self):
        z = self.zoom()
        self.zoom_text.setText(f"{round(z * 100)}%")
        self.zoom_out_btn.setEnabled(z > ZOOM_MIN + 1e-6)
        self.zoom_in_btn.setEnabled(z < ZOOM_MAX - 1e-6)

    def new_clicked(self):
        # 先在看得见的区域里找一块空地，不压住别的方框；看得见的地方满了才往外放（放完会滚过去让你看到）
        view = self.view_rect()
        x, y = org.free_spot(org.Scene(self.k, self.scope), view[0] + org.MARGIN, view[1] + org.MARGIN, within=view)
        agent = self.add_agent(x, y, self.scope, projects.lead(self.k, self.proj))
        found = view[0] <= x and x + org.NODE_W <= view[0] + view[2] and view[1] <= y and y + org.NODE_H + team_canvas.DOT <= view[1] + view[3]
        if not found:
            self.scroll_into_view(agent)
        return agent

    def add_agent(self, x, y, scope, boss):
        """
        新建一个主体放在 (x, y)：属于 scope 这个项目，上级是 boss，工作目录默认是项目文件夹。权限照旧一个都没开。
        新建完选中它，「AI 明细」把光标放进名称框。
        """
        k = self.k
        agents = model.cfg(k)["Agents"]
        n = len(agents)
        name, i = f"新主体 {n + 1}", n + 2
        while org.by_name(k, name) is not None:
            name, i = f"新主体 {i}", i + 1
        p = projects.find(k, scope)
        agent = model.new_agent(name, X=float(x), Y=float(y), ProjectId=scope or "", ParentId=(boss or {}).get("Id") or "",
                                WorkDir=projects.default_work_dir(k, p, ""))
        if agent["WorkDir"]:
            agent["WorkDirFromProject"] = True
        agents.append(agent)
        store.audit(k, agent, "用户新建了这个主体" if boss is None else f"用户新建了这个主体，上级是「{boss.get('Name')}」", "已生效")
        store.save(k)
        k.bus.emit("agents-changed")
        self.set_tip(f"新建了「{name}」" + (f"，在项目「{p.get('Name')}」里" if p is not None else "") +
                     (f"，上级是「{boss.get('Name')}」" if boss is not None else "") +
                     ("，工作目录先填了项目文件夹" if agent["WorkDir"] else "") + "。它的权限一个都没开，要用什么到「AI 明细」里打开。")
        if org.Scene(k, self.scope).has(agent):
            self.select(agent)
            self.focus.request_rename(agent)
        return agent

    def scroll_into_view(self, a):
        """方框不在看得见的区域里时，把画布滚过去。"""
        sc = self.surface.scene
        if not sc.has(a):
            return
        x, y = sc.x(a), sc.y(a)
        hx, vy, w, h = self.view_rect()
        z = self.zoom()
        if x < hx or x + org.NODE_W > hx + w:
            self.scroll.horizontalScrollBar().setValue(round(max(0, x - org.MARGIN) * z))
        if y < vy or y + org.NODE_H + team_canvas.DOT > vy + h:
            self.scroll.verticalScrollBar().setValue(round(max(0, y - org.MARGIN) * z))

    def arrange(self):
        before = self.focus.positions()
        _hx, _vy, w, h = self.view_rect()
        org.auto_arrange(org.Scene(self.k, self.scope), w, h)
        self.focus.remember({"What": "自动排列", "Before": before, "After": self.focus.positions()})
        self.redraw()
        self.scroll.horizontalScrollBar().setValue(0)
        self.scroll.verticalScrollBar().setValue(0)
        self.set_tip("已按上下级排好：上级在上，下级在下，左右顺序按你原来摆的位置；没有上下级的方框排在下面。不满意可以点「撤销」。")
        store.save(self.k)

    # ───────────────────────── 当前团队 ─────────────────────────

    def refresh_teams(self):
        """画布上面的“当前团队”：每个项目（小项目缩进），真有没放进项目的主体时再加一项。选一个就在这里换成那个团队。"""
        k = self.k
        items = [(p["Id"], "　" * (projects.depth(k, p) * 2) + "📂 " + (p.get("Name") or "")) for p in projects.tree_order(k)]
        if projects.loose(k) or self.scope == "":
            items.append(("", "🧩 " + projects.LOOSE_NAME))
        ui.fill(self.team_box, items, self.scope)
        # 还没有项目：只有那些主体，不用选
        has = bool(projects.all_projects(k))
        self.team_title.setVisible(has)
        self.team_box.setVisible(has)

    def _team_changed(self, _i):
        pid = ui.current_id(self.team_box)
        if self.loading or pid is None or pid == self.scope:
            return
        # 等这次选择处理完再换（换的时候会重做这个列表）
        self.k.later(lambda: self.focus.show_team(pid))

    def show_team(self, project_id):
        self.focus.show_team(project_id)


def create(ctx):
    return OrgView(ctx)
