"""
AI 团队层级的画布（和 C# 版 Views/OrgView.Canvas.cs 一样）：方框、连线、拖动、连上下级、双击连线断开、按住滚轮移动画面。

画布是一个自己画连线的部件（Surface），每个主体是上面的一个小部件（Node，objectName "Agent_<编号>"），
方框下面的蓝色圆点是另一个小部件（Dot，objectName "Dot_<编号>"）。重画时只增删、挪动方框，不整个重建，
所以拖动中途不会把正在拖的方框换掉。

缩放（view.zoom()，0.3～2 倍）：方框、字、圆点、连线都按比例画，位置是“画布坐标 × 缩放”。
方框记的坐标（X / Y）和下面这些方法收的点都是画布坐标（没缩放时的像素），鼠标的位置进来时先除以缩放。

测试可以直接调用：surface.node_pressed(a, 点) / dot_pressed(a, 点) / drag_to(点) / end_drag(点)，点是画布上的坐标。

多选（2026-12-07）：在空白处按住拖出一个框，框到的方框（主体和项目方框）都选中；Ctrl+点方框加选、减选；Ctrl+A 全选；Esc 取消。
按住多选里的一个拖动，一起移动（能撤销）。测试调用 band_start(点) / band_to(点) / band_end(点)。
"""
import math

from PySide6 import QtCore, QtGui, QtWidgets

from wp.agents import org, projects
from wp.core import store
from wp.ui import theme
from wp.ui.team import access
from wp.ui.widgets import team_menu

DOT = 16
LINE_COLOR = QtGui.QColor(0x94, 0xA3, 0xC4)

NODE_STYLE = f"""
QFrame[node="true"] {{ background:white; border:1px solid {theme.LINE}; border-radius:10px; }}
QFrame[node="true"][picked="true"] {{ background:#EEF3FF; border:2px solid {theme.ACCENT}; }}
QFrame[node="true"] QLabel {{ background:transparent; border:none; }}
"""


def curve(frm, to):
    """从上级方框底边到下级方框顶边的一条 S 形曲线。"""
    bend = max(30.0, abs(to.y() - frm.y()) / 2)
    path = QtGui.QPainterPath(frm)
    path.cubicTo(QtCore.QPointF(frm.x(), frm.y() + bend), QtCore.QPointF(to.x(), to.y() - bend), to)
    return path


def _near(path, p, within=7.0):
    """点 p 离这条曲线够不够近（和 C# 那条 14 像素粗的透明线一样好点中）。"""
    last = path.pointAtPercent(0)
    for i in range(1, 33):
        cur = path.pointAtPercent(i / 32)
        dx, dy = cur.x() - last.x(), cur.y() - last.y()
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 == 0 else max(0.0, min(1.0, ((p.x() - last.x()) * dx + (p.y() - last.y()) * dy) / length2))
        px, py = last.x() + t * dx, last.y() + t * dy
        if math.hypot(p.x() - px, p.y() - py) <= within:
            return True
        last = cur
    return False


class Node(QtWidgets.QFrame):
    """画布上代表一个主体的方框。pick() = 选中（读屏软件“按下”），open_menu() = 右键菜单（“展开”）。"""

    def __init__(self, surface, agent_id):
        super().__init__(surface)
        self.surface = surface
        self.agent_id = agent_id
        self.setObjectName("Agent_" + agent_id)
        self.setProperty("node", "true")
        self.setCursor(QtCore.Qt.CursorShape.SizeAllCursor)
        self.lay = lay = QtWidgets.QVBoxLayout(self)
        lay.addStretch(1)
        self.name = QtWidgets.QLabel()
        lay.addWidget(self.name)
        self.row = row = QtWidgets.QHBoxLayout()
        self.badge = QtWidgets.QLabel()
        self.full = QtWidgets.QLabel("⚠ 完全放开")
        self.full.setObjectName("FullMark")
        # 本机权限没配好（开了权限却没选工作目录、工作目录是整个盘……）：见 access.setup_warning
        self.warn = QtWidgets.QLabel()
        self.warn.setObjectName("WarnMark")
        self.warn.hide()
        self.role = QtWidgets.QLabel()
        row.addWidget(self.badge)
        row.addWidget(self.full)
        row.addWidget(self.warn)
        row.addWidget(self.role, 1)
        lay.addLayout(row)
        lay.addStretch(1)
        self.zoom = None
        self.set_zoom(1.0)

    def set_zoom(self, z):
        """按缩放改方框的大小、边距和字号（没变就什么都不做：换字号要重新套样式，比较慢）。"""
        if self.zoom == z:
            return
        self.zoom = z
        self.setFixedSize(max(1, round(org.NODE_W * z)), max(1, round(org.NODE_H * z)))
        self.lay.setContentsMargins(round(12 * z), round(6 * z), round(12 * z), round(6 * z))
        self.lay.setSpacing(round(2 * z))
        self.row.setSpacing(round(6 * z))
        self.name.setStyleSheet(f"font-weight:600; font-size:{11 * z:.2f}pt;")
        self.badge.setStyleSheet(f"color:{theme.ACCENT}; font-size:{8 * z:.2f}pt; font-weight:600;")
        self.full.setStyleSheet(f"color:{theme.DANGER}; font-size:{8 * z:.2f}pt; font-weight:600;")
        self.warn.setStyleSheet(f"color:{theme.DANGER}; font-size:{8 * z:.2f}pt; font-weight:600;")
        self.role.setStyleSheet(f"color:{theme.SUB}; font-size:{8 * z:.2f}pt;")

    def agent(self):
        return org.find(self.surface.k, self.agent_id)

    def update_from(self, a, scene, picked):
        k = self.surface.k
        fm = self.name.fontMetrics()
        inner = int((org.NODE_W - 24) * (self.zoom or 1.0))
        self.name.setText(fm.elidedText(a.get("Name") or "", QtCore.Qt.TextElideMode.ElideRight, inner))
        via = scene.via(a)
        badge = ""
        if projects.is_director(k, a):
            badge = "总监"
            self.badge.setToolTip("管所有最上层的项目")
        else:
            led = projects.led_by(k, a)
            if led is not None and via is None and scene.lead_in(a) is None and led.get("Id") != a.get("ProjectId"):
                # 住在这一层、接管了下面一个小项目的总管：在这里它是自己的方框，项目方框挂在它下面
                badge = "📂 " + (led.get("Name") or "") + " 总管"
                self.badge.setToolTip(f"它在这一层，同时是项目「{led.get('Name')}」的总管：项目的方框挂在它下面，打开那个项目最上面也是它")
            elif led is not None:
                badge = ("📂 " + (led.get("Name") or "")) if via is not None else "总管"
                self.badge.setToolTip(f"代表项目「{led.get('Name')}」：双击打开这个项目的团队" if via is not None else
                                      f"项目「{led.get('Name')}」的总管" + ("（它住在上一层，这里也画出来）" if scene.lead_in(a) is not None else ""))
        self.badge.setText(badge)
        self.badge.setVisible(bool(badge))
        # 完全放开了的主体在方框上标出来，一眼就能看到哪几个是不问你就动手的
        full = access.full_text(k, a)
        # 本机权限没配好的：标在同一个位置（方框窄，有它时“完全放开”的说明并进它的提示里）
        warn, warn_detail = access.setup_warning(k, a)
        gap = self.row.spacing()
        badge_w = self.badge.sizeHint().width() + gap if badge else 0
        self.warn.setVisible(bool(warn))
        if warn:
            self.warn.setText(self.warn.fontMetrics().elidedText(warn, QtCore.Qt.TextElideMode.ElideRight, max(20, inner - badge_w)))
            self.warn.setToolTip(warn_detail + ("\n" + full if full else ""))
        self.full.setVisible(bool(full) and not warn)
        self.full.setToolTip(full)
        used = badge_w + (self.warn.sizeHint().width() + gap if warn else self.full.sizeHint().width() + gap if full else 0)
        self.role.setText(self.role.fontMetrics().elidedText(a.get("Role") or "", QtCore.Qt.TextElideMode.ElideRight, max(10, inner - used)))
        self.setToolTip(f"代表项目「{via.get('Name')}」：双击打开这个项目的团队；点击选中，按住拖动可以移动位置，右键可以归类、转移、添加、删除"
                        if via is not None else "点击选中，按住拖动可以移动位置；右键可以归类、转移、添加、删除")
        self.setAccessibleName(a.get("Name") or "")
        self.setAccessibleDescription("；".join(x for x in (warn_detail, full) if x))     # 读屏软件也能读到“完全放开”和没配好的地方
        if (self.property("picked") == "true") != picked:
            self.setProperty("picked", "true" if picked else "false")
            self.style().unpolish(self)
            self.style().polish(self)

    # 读屏软件 / 测试：“按下”= 选中；“展开”= 打开右键菜单
    def pick(self):
        a = self.agent()
        if a is not None:
            self.surface.view.select(a)

    def open_menu(self, global_pos=None):
        a = self.agent()
        if a is None:
            return None
        self.surface.view.select(a)
        return team_menu.show_menu(self.surface.view, a, global_pos)

    def _at(self, e):
        return self.surface.to_canvas(QtCore.QPointF(self.mapTo(self.surface, e.position().toPoint())))

    def mousePressEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            e.ignore()          # 滚轮按下：交给画布去移动整个画面
            return
        a = self.agent()
        if a is not None:
            self.surface.node_pressed(a, self._at(e), ctrl=bool(e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier))
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            e.ignore()
            return
        a = self.agent()
        p = self.surface.scene.via(a) if a is not None else None
        if p is not None:
            # 双击代表小项目的方框：打开那个项目的团队
            self.surface.end_drag(None)
            pid = p["Id"]
            self.surface.k.later(lambda: self.surface.view.show_team(pid))
            e.accept()
            return
        self.mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self.surface.drag_to(self._at(e), bool(e.buttons() & QtCore.Qt.MouseButton.LeftButton))

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.surface.end_drag(self._at(e))
        else:
            e.ignore()

    def contextMenuEvent(self, e):
        # 右键：选中它，弹出操作菜单（归类到项目、转移、添加、删除……见 team_menu.py）
        e.accept()
        if self.surface.moving is not None or self.surface.linking is not None:
            return
        self.open_menu(e.globalPos())


class ProjectBox(Node):
    """
    项目方框（objectName "Project_<项目编号>"）：总管住在这一层的小项目。总管自己另有方框，项目方框挂在它下面。
    不是主体：按住拖动可以移动，双击（或右键「打开」）打开那个项目的团队；把别的主体的圆点拖到上面可以让它接管。
    """

    def __init__(self, surface, project_id):
        super().__init__(surface, project_id)
        self.project_id = project_id
        self.setObjectName("Project_" + project_id)

    def project(self):
        return projects.find(self.surface.k, self.project_id)

    def agent(self):
        return None

    def update_project(self, p, picked=False):
        k = self.surface.k
        ld = projects.lead(k, p)
        inner = int((org.NODE_W - 24) * (self.zoom or 1.0))
        self.name.setText(self.name.fontMetrics().elidedText("📂 " + (p.get("Name") or ""), QtCore.Qt.TextElideMode.ElideRight, inner))
        self.badge.setText("总管")
        self.badge.setVisible(True)
        self.badge.setToolTip("这个项目的总管")
        self.full.setVisible(False)
        gap = self.row.spacing()
        self.role.setText(self.role.fontMetrics().elidedText((ld or {}).get("Name") or "（还没有总管）", QtCore.Qt.TextElideMode.ElideRight,
                                                            max(10, inner - self.badge.sizeHint().width() - gap)))
        self.setToolTip(f"项目「{p.get('Name')}」，总管是「{(ld or {}).get('Name')}」（就是上面连着的那个方框）。"
                        "双击打开这个项目的团队；按住拖动可以移动位置。")
        self.setAccessibleName("项目 " + (p.get("Name") or ""))
        self.setAccessibleDescription("")
        if (self.property("picked") == "true") != picked:
            self.setProperty("picked", "true" if picked else "false")
            self.style().unpolish(self)
            self.style().polish(self)

    def pick(self):
        pass

    def open_menu(self, global_pos=None):
        p = self.project()
        return team_menu.show_project_menu(self.surface.view, p, global_pos) if p is not None else None

    def mousePressEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            e.ignore()
            return
        p = self.project()
        if p is not None:
            self.surface.node_pressed(p, self._at(e), ctrl=bool(e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier))
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            e.ignore()
            return
        self.surface.end_drag(None)
        pid = self.project_id
        self.surface.k.later(lambda: self.surface.view.show_team(pid))
        e.accept()


class Dot(QtWidgets.QWidget):
    """方框下面的蓝色圆点：按住拖到另一个方框上，松开后选谁当谁的上级。圆点挂在方框外面，按方框本身永远是移动。"""

    def __init__(self, surface, agent_id):
        super().__init__(surface)
        self.surface = surface
        self.agent_id = agent_id
        self.setObjectName("Dot_" + agent_id)
        self.setFixedSize(DOT, DOT)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self.zoom = 1.0

    def set_zoom(self, z):
        size = max(10, round(DOT * z))
        if self.width() != size:
            self.setFixedSize(size, size)
        self.setToolTip("按住拖到另一个方框上松开，再选谁当谁的上级")

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtGui.QPen(QtGui.QColor("white"), 2.5))
        p.setBrush(QtGui.QColor(theme.ACCENT))
        p.drawEllipse(QtCore.QRectF(1.5, 1.5, self.width() - 3, self.height() - 3))

    def _at(self, e):
        return self.surface.to_canvas(QtCore.QPointF(self.mapTo(self.surface, e.position().toPoint())))

    def mousePressEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            e.ignore()
            return
        a = org.find(self.surface.k, self.agent_id)
        if a is not None:
            self.surface.dot_pressed(a, self._at(e))
        e.accept()

    def mouseMoveEvent(self, e):
        self.surface.drag_to(self._at(e), bool(e.buttons() & QtCore.Qt.MouseButton.LeftButton))

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self.surface.end_drag(self._at(e))
        else:
            e.ignore()


class Surface(QtWidgets.QWidget):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.k = view.k
        self.setObjectName("Surface")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("#Surface { background:transparent; }" + NODE_STYLE)
        self.setMouseTracking(True)
        self.resize(int(org.CANVAS_W), int(org.CANVAS_H))
        self.nodes = {}
        self.dots = {}
        self.scene = org.Scene(self.k, view.focus.scope)
        # 拖动状态：要么在移动一个方框，要么在从圆点拉一条线
        self.moving = None
        self.linking = None
        self.grab = QtCore.QPointF()
        self.link_end = QtCore.QPointF()
        self.down_at = QtCore.QPointF()
        self.drag_started = False
        self.panning = False
        self.pan_from = QtCore.QPointF()
        self.pan_h = self.pan_v = 0
        # 多选：选中的方框编号（主体、项目方框都有）；拖框（按下的点、现在的点、是不是加选、加选前选中的）
        self.multi = set()
        self.band = None
        self.band_now = None
        self.band_add = False
        self.band_base = set()
        # 一起拖动：{编号: 拖之前的 (x, y)}，拖之前整张图的位置（撤销用）
        self.group = None
        self.group_before = None
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)

    # ───────────────────────── 缩放 ─────────────────────────

    @property
    def z(self):
        return self.view.zoom()

    def to_canvas(self, pos):
        """部件上的位置（像素）→ 画布坐标。"""
        z = self.z
        return QtCore.QPointF(pos.x() / z, pos.y() / z)

    def place(self, aid, x, y):
        """把一个方框（和它的圆点）放到画布坐标 (x, y)。"""
        z = self.z
        node = self.nodes.get(aid)
        if node is not None:
            node.move(round(x * z), round(y * z))
        dot = self.dots.get(aid)
        if dot is not None:
            dot.move(round((x + org.NODE_W / 2) * z - dot.width() / 2), round((y + org.NODE_H) * z - 3 * z))

    def wheelEvent(self, e):
        # Ctrl + 滚轮：以鼠标所在的地方为中心缩放；不按 Ctrl 交给外面滚动
        if e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            steps = e.angleDelta().y() / 120.0
            if steps:
                vp = self.view.scroll.viewport()
                self.view.set_zoom(self.z * (1.15 ** steps), QtCore.QPointF(self.mapTo(vp, e.position().toPoint())))
            e.accept()
            return
        e.ignore()

    # ───────────────────────── 画 ─────────────────────────

    def redraw(self):
        view = self.view
        self.scene = sc = org.Scene(self.k, view.focus.scope)
        view.refresh_banner()
        if self.moving is not None and not (sc.has(self.moving) or sc.is_project(self.moving)):
            self.end_drag(None)
        if self.linking is not None and not sc.has(self.linking):
            self.end_drag(None)
        if self.moving is None:
            self.fit()
        picked = view.focus.selected
        z = self.z
        alive = set()
        for a in sc.boxes:
            aid = a.get("Id") or ""
            alive.add(aid)
            node = self.nodes.get(aid)
            if node is None:
                node = self.nodes[aid] = Node(self, aid)
            node.set_zoom(z)
            node.update_from(a, sc, picked is a or aid in self.multi)
            node.show()
            dot = self.dots.get(aid)
            if sc.via(a) is None:           # 代表小项目的方框不能在这里连上下级
                if dot is None:
                    dot = self.dots[aid] = Dot(self, aid)
                dot.set_zoom(z)
                dot.show()
                dot.raise_()
            elif dot is not None:
                self._drop(self.dots.pop(aid))
            self.place(aid, sc.x(a), sc.y(a))
        # 项目方框（总管住在这一层的小项目）：和主体的方框放在同一个表里，编号不会撞
        for p in sc.projects:
            pid = p.get("Id") or ""
            alive.add(pid)
            node = self.nodes.get(pid)
            if not isinstance(node, ProjectBox):
                if node is not None:
                    self._drop(node)
                node = self.nodes[pid] = ProjectBox(self, pid)
            node.set_zoom(z)
            node.update_project(p, self.moving is p or pid in self.multi)
            node.show()
            self.place(pid, sc.x(p), sc.y(p))
        self.multi &= alive
        for aid in [x for x in self.nodes if x not in alive]:
            self._drop(self.nodes.pop(aid))
        for aid in [x for x in self.dots if x not in alive]:
            self._drop(self.dots.pop(aid))
        for dot in self.dots.values():
            dot.raise_()
        self.update()

    @staticmethod
    def _drop(w):
        """不再画的方框、圆点：藏起来、去掉名字（按名字找时不会找到它），等空下来再删。"""
        w.hide()
        w.setObjectName("")
        w.deleteLater()

    def restyle(self):
        """只换了选中的主体：改改方框的样子就行。"""
        picked = self.view.focus.selected
        for aid, node in self.nodes.items():
            if isinstance(node, ProjectBox):
                p = projects.find(self.k, aid)
                if p is not None:
                    node.update_project(p, aid in self.multi)
                continue
            a = org.find(self.k, aid)
            if a is not None:
                node.update_from(a, self.scene, picked is a or aid in self.multi)

    def node(self, agent_id):
        return self.nodes.get(agent_id)

    def fit(self):
        """画布至少 2400×1600（画布坐标）；有方框跑到外面时撑大，免得滚动条够不着它。部件的大小 = 画布 × 缩放。"""
        boxes = self.scene.items()
        w = max(org.CANVAS_W, max((self.scene.x(a) for a in boxes), default=0) + org.NODE_W + 200)
        h = max(org.CANVAS_H, max((self.scene.y(a) for a in boxes), default=0) + org.NODE_H + DOT + 200)
        z = self.z
        self.resize(round(w * z), round(h * z))

    def lines(self):
        """每条连线：(下级, 上级, 曲线, 是不是跟着项目走的那种)。项目方框连到它的总管，下级是那个项目（dict）。"""
        sc = self.scene
        out = []
        for child in sc.items():
            boss = sc.parent_in(child)
            if boss is None:
                continue
            frm = QtCore.QPointF(sc.x(boss) + org.NODE_W / 2, sc.y(boss) + org.NODE_H)
            to = QtCore.QPointF(sc.x(child) + org.NODE_W / 2, sc.y(child))
            out.append((child, boss, curve(frm, to), sc.is_project(child) or projects.inside_led(self.k, child) is not None))
        return out

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.scale(self.z, self.z)             # 下面都按画布坐标画
        for _child, _boss, path, managed in self.lines():
            pen = QtGui.QPen(LINE_COLOR, 2)
            if managed:         # 项目总管和它上级之间的线跟着项目走：画成虚线，在这里断不开
                pen.setDashPattern([5, 4])
            p.setPen(pen)
            p.drawPath(path)
        if self.linking is not None and self.scene.has(self.linking):
            sc = self.scene
            frm = QtCore.QPointF(sc.x(self.linking) + org.NODE_W / 2, sc.y(self.linking) + org.NODE_H + DOT / 2)
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT), 2)
            pen.setDashPattern([4, 3])
            p.setPen(pen)
            p.drawPath(curve(frm, self.link_end))
        if self.band is not None and self.band_now is not None:
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT), 1.2 / self.z)
            pen.setDashPattern([4, 3])
            fill = QtGui.QColor(theme.ACCENT)
            fill.setAlpha(26)
            p.setPen(pen)
            p.setBrush(fill)
            p.drawRect(QtCore.QRectF(self.band, self.band_now).normalized())

    def line_at(self, pos):
        """画布坐标 pos 附近的那条连线（离线 7 个屏幕像素以内都算点中）。"""
        within = 7.0 / self.z
        for child, boss, path, managed in reversed(self.lines()):
            if _near(path, pos, within):
                return child, boss, managed
        return None

    def event(self, e):
        if e.type() == QtCore.QEvent.Type.ToolTip:
            hit = self.line_at(self.to_canvas(QtCore.QPointF(e.pos())))
            if hit is None:
                QtWidgets.QToolTip.hideText()
            else:
                child, boss, managed = hit
                led = projects.led_by(self.k, child)
                text = (f"「{boss.get('Name')}」是项目「{child.get('Name')}」的总管：它在这一层，项目挂在它下面。"
                        "要换总管，从别的主体的圆点拖到项目方框上选「接管」，或者打开项目、右键里面的成员选「设为总管」。"
                        if self.scene.is_project(child) else
                        f"「{child.get('Name')}」是项目「{(led or {}).get('Name')}」的总管，向「{boss.get('Name')}」汇报。"
                        "这条线跟着项目走：要让别的主体管这个项目，从它的圆点拖到项目的方框上选「接管」。"
                        if managed else f"「{boss.get('Name')}」是「{child.get('Name')}」的上级。双击断开。")
                QtWidgets.QToolTip.showText(e.globalPos(), text, self)
            return True
        return super().event(e)

    # ───────────────────────── 鼠标 ─────────────────────────

    def node_pressed(self, a, pos, ctrl=False):
        self.setFocus()
        if ctrl:                                # Ctrl+点：加选、减选，不拖
            self.toggle(a)
            return
        # 先记下拖动状态，再选中
        self.down_at = QtCore.QPointF(pos)
        self.drag_started = False
        self.moving = a
        self.grab = QtCore.QPointF(pos.x() - self.scene.x(a), pos.y() - self.scene.y(a))
        self.group = None
        aid = a.get("Id") or ""
        if aid in self.multi and len(self.multi) >= 2:      # 按住的是多选里的一个：一起拖
            sc = self.scene
            self.group = {x.get("Id"): (sc.x(x), sc.y(x)) for x in sc.items() if x.get("Id") in self.multi}
            self.group_before = sc.positions()
            return
        if self.multi:
            self.multi.clear()
            self.restyle()
        if not self.scene.is_project(a):        # 项目方框不是主体：只拖动，不选中
            self.view.select(a)

    # ───────────────────────── 多选 ─────────────────────────

    def _find(self, item_id):
        return next((x for x in self.scene.items() if x.get("Id") == item_id), None)

    def in_rect(self, rect):
        sc = self.scene
        return {x.get("Id") or "" for x in sc.items()
                if rect.intersects(QtCore.QRectF(sc.x(x), sc.y(x), org.NODE_W, org.NODE_H))}

    def set_multi(self, ids, live=False):
        """选中这几个方框。只剩一个主体就是普通的选中；live：拖框的途中（只重画，不改说明）。"""
        ids = {x for x in ids if self._find(x) is not None}
        if len(ids) < 2 and not live:
            self.multi = set()
            only = self._find(next(iter(ids))) if ids else None
            self.view.select(only if only is not None and not self.scene.is_project(only) else None)
            self.restyle()
            return
        self.multi = ids
        if self.view.focus.selected is not None:
            self.view.select(None)
        self.restyle()
        if not live:
            self.view.set_tip(f"选中了 {len(ids)} 个方框：按住其中一个拖动，一起移动（能撤销）；按住 Ctrl 点方框可以加选、减选；"
                              "按 Esc 或点空白处取消。")

    def toggle(self, a):
        ids = set(self.multi) or ({self.view.focus.selected.get("Id")} if self.view.focus.selected is not None else set())
        aid = a.get("Id") or ""
        self.set_multi(ids - {aid} if aid in ids else ids | {aid})

    def select_all(self):
        self.set_multi({x.get("Id") or "" for x in self.scene.items()})

    def band_start(self, pos, add=False):
        """在空白处按下：开始拖一个框（pos 是画布坐标）。add（按着 Ctrl）：框到的加进已经选中的里面。"""
        self.setFocus()
        sel = self.view.focus.selected
        self.band = self.band_now = QtCore.QPointF(pos)
        self.band_add = add
        self.band_base = (set(self.multi) or ({sel.get("Id")} if sel is not None else set())) if add else set()
        if not add:
            self.multi = set()
            self.view.select(None)
            self.restyle()

    def band_to(self, pos):
        if self.band is None:
            return
        self.band_now = QtCore.QPointF(pos)
        self.set_multi(self.band_base | self.in_rect(QtCore.QRectF(self.band, self.band_now).normalized()), live=True)
        self.auto_scroll(pos)
        self.update()

    def band_end(self, pos=None):
        """松开：框到的都选中。pos 为 None：取消了（Esc），回到拖之前选中的样子。"""
        if self.band is None:
            return
        start, base = self.band, self.band_base
        self.band = self.band_now = None
        self.update()
        dist = QtWidgets.QApplication.startDragDistance() / self.z
        if pos is None or (abs(pos.x() - start.x()) < dist and abs(pos.y() - start.y()) < dist):
            self.set_multi(base)            # 只是点了一下空白处（不按 Ctrl 时 base 是空的：都不选）
            return
        self.set_multi(base | self.in_rect(QtCore.QRectF(start, pos).normalized()))

    def keyPressEvent(self, e):
        if e.key() == QtCore.Qt.Key.Key_A and e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.select_all()
            e.accept()
            return
        if e.key() == QtCore.Qt.Key.Key_Escape:
            if self.band is not None:
                self.band_end(None)
            elif self.moving is not None or self.linking is not None:
                self.end_drag(None)
            elif self.multi:
                self.set_multi(set())
            else:
                e.ignore()              # 没什么可取消的：交给外面（全屏窗口里就是退出全屏）
                return
            e.accept()
            return
        super().keyPressEvent(e)

    def dot_pressed(self, a, pos):
        self.down_at = self.link_end = QtCore.QPointF(pos)
        self.drag_started = False
        self.linking = a

    def drag_to(self, pos, pressed=True):
        if self.moving is None and self.linking is None:
            return
        # 按钮已经松开了（比如松开时鼠标不在窗口里、被别的窗口抢走了）：当作拖动结束
        if not pressed:
            self.end_drag(None)
            return
        dist = QtWidgets.QApplication.startDragDistance()
        if not self.drag_started and abs(pos.x() - self.down_at.x()) < dist and abs(pos.y() - self.down_at.y()) < dist:
            return          # 手抖不算拖
        self.drag_started = True
        if self.moving is not None and self.group:
            self._drag_group(pos)
        elif self.moving is not None:
            a = self.moving
            z = self.z
            w0, h0 = self.width() / z, self.height() / z          # 画布坐标
            w, h = w0, h0
            # 拖到画布边上时画布跟着变大，可以一直往右、往下拖
            if pos.x() - self.grab.x() + org.NODE_W + 80 > w:
                w = max(w, min(w + 200, 20000))
            if pos.y() - self.grab.y() + org.NODE_H + DOT + 80 > h:
                h = max(h, min(h + 200, 20000))
            if (w, h) != (w0, h0):
                self.resize(round(w * z), round(h * z))
            x = round(min(max(pos.x() - self.grab.x(), 0), w - org.NODE_W))
            y = round(min(max(pos.y() - self.grab.y(), 0), h - org.NODE_H - DOT))
            self.scene.move(a, x, y)
            self.place(a.get("Id") or "", x, y)
        else:
            self.link_end = QtCore.QPointF(pos)
        self.auto_scroll(pos)
        self.update()

    def _drag_group(self, pos):
        """多选的方框跟着按住的那个一起挪（整组不会挪出左边、上边；拖到边上画布跟着变大）。"""
        aid = self.moving.get("Id") or ""
        x0, y0 = self.group[aid]
        dx = max(round(pos.x() - self.grab.x() - x0), -min(p[0] for p in self.group.values()))
        dy = max(round(pos.y() - self.grab.y() - y0), -min(p[1] for p in self.group.values()))
        z = self.z
        w, h = self.width() / z, self.height() / z
        right = max(p[0] for p in self.group.values()) + dx + org.NODE_W + 80
        bottom = max(p[1] for p in self.group.values()) + dy + org.NODE_H + DOT + 80
        if right > w or bottom > h:
            self.resize(round(max(w, min(right + 200, 20000)) * z), round(max(h, min(bottom + 200, 20000)) * z))
        for gid, (gx, gy) in self.group.items():
            item = self._find(gid)
            if item is not None:
                self.scene.move(item, gx + dx, gy + dy)
                self.place(gid, gx + dx, gy + dy)

    def auto_scroll(self, pos):
        """拖到看得见的区域边上时，画布跟着滚动。"""
        scroll = self.view.scroll
        vp = scroll.viewport()
        z = self.z
        v = self.mapTo(vp, QtCore.QPoint(round(pos.x() * z), round(pos.y() * z)))
        edge, step = 30, 20
        hb, vb = scroll.horizontalScrollBar(), scroll.verticalScrollBar()
        if v.x() > vp.width() - edge:
            hb.setValue(hb.value() + step)
        elif v.x() < edge:
            hb.setValue(hb.value() - step)
        if v.y() > vp.height() - edge:
            vb.setValue(vb.value() + step)
        elif v.y() < edge:
            vb.setValue(vb.value() - step)

    def end_drag(self, drop=None):
        """结束移动或连线。drop：松开的位置；None = 拖动被打断了。"""
        frm, moved, started, group = self.linking, self.moving, self.drag_started, self.group
        if frm is None and moved is None:
            return
        self.linking = self.moving = None
        self.group = None
        self.drag_started = False
        if group and moved is not None:
            if started and drop is not None:
                self.view.focus.remember({"What": f"一起移动 {len(group)} 个方框", "Before": self.group_before,
                                          "After": self.scene.positions()})
            elif started:                       # 拖到一半被打断：放回原处
                for gid, (gx, gy) in group.items():
                    item = self._find(gid)
                    if item is not None:
                        self.scene.move(item, gx, gy)
            elif drop is not None:              # 多选里点了一下（没拖）：只选它
                self.set_multi({moved.get("Id") or ""})
        if frm is not None and drop is not None:
            other = self.agent_at(drop, frm) or self.project_at(drop)
            if other is not None:
                team_menu.ask_link(self.view, frm, other)
            elif started:
                self.view.set_tip("连线没有落在别的方框上，什么都没改。要连上下级：按住蓝色圆点，拖到另一个方框上松开。要移动方框：按住方框本身拖。")
            else:
                self.view.set_tip("蓝色圆点用来连上下级：按住它，拖到另一个方框上松开，再选谁当上级。")
        self.redraw()
        if moved is not None and started:
            store.save(self.k)

    def agent_at(self, pos, except_=None):
        sc = self.scene
        for a in reversed(sc.boxes):
            if a is except_:
                continue
            if sc.x(a) <= pos.x() <= sc.x(a) + org.NODE_W and sc.y(a) <= pos.y() <= sc.y(a) + org.NODE_H:
                return a
        return None

    def project_at(self, pos):
        """pos 落在哪个项目方框上（总管住在这一层的小项目）；没有就是 None。"""
        sc = self.scene
        for p in reversed(sc.projects):
            if sc.x(p) <= pos.x() <= sc.x(p) + org.NODE_W and sc.y(p) <= pos.y() <= sc.y(p) + org.NODE_H:
                return p
        return None

    def break_line(self, child, boss):
        """双击连线：断开（跟着项目走的那种断不开）。"""
        if self.scene.is_project(child) or projects.inside_led(self.k, child) is not None:
            return
        self.view.set_tip(self.view.focus.break_link(child, boss))

    def mousePressEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.MiddleButton:
            # 按住滚轮拖动：移动整个画面（正在拖方框或连线时不打断它）
            if self.panning or self.moving is not None or self.linking is not None:
                return
            scroll = self.view.scroll
            self.pan_from = QtCore.QPointF(e.globalPosition())
            self.pan_h, self.pan_v = scroll.horizontalScrollBar().value(), scroll.verticalScrollBar().value()
            self.panning = True
            self.setCursor(QtCore.Qt.CursorShape.SizeAllCursor)
            e.accept()
            return
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            if self.line_at(self.to_canvas(e.position())) is None:
                # 空白处按住拖：拖出一个框，框到的方框都选中（按着 Ctrl 是加选）
                self.band_start(self.to_canvas(e.position()), bool(e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier))
        e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        hit = self.line_at(self.to_canvas(e.position()))
        if hit is not None and not hit[2]:
            self.break_line(hit[0], hit[1])
        e.accept()

    def mouseMoveEvent(self, e):
        if self.panning:
            if not e.buttons() & QtCore.Qt.MouseButton.MiddleButton:
                self.end_pan()
                return
            scroll = self.view.scroll
            d = QtCore.QPointF(e.globalPosition()) - self.pan_from
            # 画面跟着鼠标走：鼠标往右拖，画面里的东西也往右移
            scroll.horizontalScrollBar().setValue(int(self.pan_h - d.x()))
            scroll.verticalScrollBar().setValue(int(self.pan_v - d.y()))
            return
        if self.band is not None:
            if e.buttons() & QtCore.Qt.MouseButton.LeftButton:
                self.band_to(self.to_canvas(e.position()))
            else:
                self.band_end(self.to_canvas(e.position()))
            return
        if not e.buttons():
            hit = self.line_at(self.to_canvas(e.position()))
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor if hit is not None and not hit[2] else QtCore.Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.MiddleButton and self.panning:
            self.end_pan()
        elif e.button() == QtCore.Qt.MouseButton.LeftButton and self.band is not None:
            self.band_end(self.to_canvas(e.position()))

    def end_pan(self):
        if not self.panning:
            return
        self.panning = False
        self.unsetCursor()

    def contextMenuEvent(self, e):
        """在空白处点右键：在这里新建主体、自动排列、新建项目。"""
        if self.moving is not None or self.linking is not None:
            return
        e.accept()
        team_menu.show_canvas_menu(self.view, self.to_canvas(QtCore.QPointF(e.pos())), e.globalPos())
