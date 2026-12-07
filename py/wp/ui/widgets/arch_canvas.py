"""
架构图的画布（QGraphicsView）：方框是圆角矩形（颜色按种类，或者方框自己选的颜色），写着名称、种类和挂了几份资料（📎 3）；
连线是带箭头的线，中间写着关系（从代码生成的还写着 ×N：有多少处引用）。

- 按住方框拖动：移动（对齐到 10 像素），松开后过一会儿存盘；
- 从方框右边的蓝色小圆点（或者按住 Shift）拖到另一个方框上松开：连一条线，关系先写成「依赖」；
- 点一下选中方框 / 连线，右边的面板显示它的详细；按 Delete 删除（先问）；
- 双击空白处：在那里加一个方框；右键方框、连线、空白处都有菜单（每一项的 objectName 见下面）；
- Ctrl+滚轮缩放，按住滚轮拖动（或者滚动条）移动画面。

画布上的东西每次都按数据重画（rebuild），拖动时只挪那一个方框和连到它的线。选中的是哪个、缩放多少都在 view.st 里
（k.runtime，改了代码重新载入也留着）。

测试可以直接调用：canvas.node_items[编号]、canvas.link_items[编号]；
press_node(编号, 点, link=False) / drag_to(点) / release(点)，点是画布（scene）上的坐标；double_click_at(点)；click_node(编号)；
open_node_menu(编号) / open_link_menu(编号) / open_canvas_menu(点)：菜单开着时是 canvas.menu。
"""
import math

from PySide6 import QtCore, QtGui, QtWidgets

from wp.ui import theme
from wp.ui.widgets import arch_scan

HANDLE = 6                  # 方框右边那个连线用的小圆点的半径
MIN_ZOOM, MAX_ZOOM = 0.15, 3.0
PRESET_COLORS = [("蓝", "#3D6BF2"), ("绿", "#1E8E4E"), ("紫", "#8E44AD"), ("橙", "#D35400"), ("红", "#C8372D"),
                 ("青", "#16A085"), ("金", "#B7950B"), ("灰", "#7B8494")]
LINE_AUTO = QtGui.QColor(0x94, 0xA3, 0xC4)
LINE_HAND = QtGui.QColor(0x5B, 0x64, 0x76)


def _font(size, bold=False):
    f = QtGui.QFont(theme.FONT)
    f.setPointSizeF(size)
    f.setBold(bold)
    return f


def _edge_point(rect, start, toward):
    """从方框里面的 start 朝 toward 走，走到方框边上的那一点（连线从方框边上出发、停在方框边上）。"""
    dx, dy = toward.x() - start.x(), toward.y() - start.y()
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return QtCore.QPointF(start)
    ts = []
    if dx > 0:
        ts.append((rect.right() - start.x()) / dx)
    elif dx < 0:
        ts.append((rect.left() - start.x()) / dx)
    if dy > 0:
        ts.append((rect.bottom() - start.y()) / dy)
    elif dy < 0:
        ts.append((rect.top() - start.y()) / dy)
    t = max(0.0, min([x for x in ts if x >= 0] or [0.0]))
    return QtCore.QPointF(start.x() + dx * t, start.y() + dy * t)


def link_text(link) -> str:
    label = link.get("Label") or ""
    if link.get("Auto") and link.get("Count"):
        label = (label + " " if label else "") + f"×{link['Count']}"
    return label


# ───────────────────────── 方框 ─────────────────────────

class NodeItem(QtWidgets.QGraphicsItem):
    def __init__(self, canvas, node):
        super().__init__()
        self.canvas = canvas
        self.n = node
        self.node_id = node["Id"]
        self.arch_kind = "node"         # 画布按这个分辨点到的是方框还是连线（不用 isinstance）
        self.w, self.h = float(node["W"]), float(node["H"])
        self.setZValue(2)
        self.setAcceptHoverEvents(True)
        self.sync()

    def sync(self):
        n = self.n
        if (float(n["W"]), float(n["H"])) != (self.w, self.h):
            self.prepareGeometryChange()
            self.w, self.h = float(n["W"]), float(n["H"])
        self.setPos(n["X"], n["Y"])
        tip = n.get("Title") or "（没有名称）"
        if n.get("Text"):
            tip += "\n" + arch_scan.snippet(n["Text"], "", 200)
        if n.get("Auto") and n.get("Path"):
            tip += f"\n代码位置：{n['Path']}"
        if n.get("Items"):
            tip += f"\n挂了 {len(n['Items'])} 份资料"
        self.setToolTip(tip + "\n\n按住拖动；从右边的小圆点拖到另一个方框上连线；右键有更多操作")
        self.update()

    def rect(self):
        return QtCore.QRectF(self.n["X"], self.n["Y"], self.w, self.h)

    def boundingRect(self):
        return QtCore.QRectF(-3, -3, self.w + HANDLE + 9, self.h + 6)

    def handle_pos(self):
        """连线用的小圆点在画布上的位置。"""
        return QtCore.QPointF(self.n["X"] + self.w, self.n["Y"] + self.h / 2)

    def on_handle(self, scene_pt):
        c = self.handle_pos()
        return math.hypot(scene_pt.x() - c.x(), scene_pt.y() - c.y()) <= HANDLE + 4

    def paint(self, p, option, widget=None):
        n = self.n
        view = self.canvas.view
        picked = view.is_selected("node", self.node_id)
        missing = self.node_id in self.canvas.missing
        base = QtGui.QColor(arch_scan.color_of(n))
        rect = QtCore.QRectF(0, 0, self.w, self.h)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor("white"))
        p.drawRoundedRect(rect, 9, 9)
        tint = QtGui.QColor(base)
        tint.setAlpha(46 if picked else 28)
        p.setBrush(tint)
        p.drawRoundedRect(rect, 9, 9)
        p.setBrush(base)
        p.drawRoundedRect(QtCore.QRectF(0, 0, 5, self.h), 2.5, 2.5)
        if missing:
            pen = QtGui.QPen(QtGui.QColor(theme.DANGER), 2.2, QtCore.Qt.PenStyle.DashLine)
        else:
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT) if picked else base, 2.6 if picked else 1.3)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 9, 9)
        # 名称
        f1 = _font(10, True)
        fm1 = QtGui.QFontMetricsF(f1)
        p.setFont(f1)
        p.setPen(QtGui.QColor(theme.TEXT))
        title = fm1.elidedText(n.get("Title") or "（没有名称）", QtCore.Qt.TextElideMode.ElideRight, self.w - 22)
        p.drawText(QtCore.QRectF(13, 6, self.w - 20, fm1.height() + 2), int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter), title)
        # 种类、资料数
        f2 = _font(8)
        fm2 = QtGui.QFontMetricsF(f2)
        p.setFont(f2)
        count = len(n.get("Items") or [])
        clip = f"📎 {count}" if count else ""
        clip_w = fm2.horizontalAdvance(clip) + 4 if clip else 0
        sub = (n.get("Kind") or "") + (" · 自动" if n.get("Auto") else "") + (" · 代码里没了" if missing else "")
        y2 = self.h - 7 - fm2.height()
        p.setPen(QtGui.QColor(theme.DANGER) if missing else QtGui.QColor(theme.SUB))
        p.drawText(QtCore.QRectF(13, y2, self.w - 22 - clip_w, fm2.height() + 2), int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
                   fm2.elidedText(sub, QtCore.Qt.TextElideMode.ElideRight, self.w - 24 - clip_w))
        if clip:
            p.setPen(QtGui.QColor(theme.ACCENT))
            p.drawText(QtCore.QRectF(self.w - 10 - clip_w, y2, clip_w, fm2.height() + 2),
                       int(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter), clip)
        # 连线用的小圆点
        p.setPen(QtGui.QPen(QtGui.QColor("white"), 2))
        p.setBrush(QtGui.QColor(theme.ACCENT))
        p.drawEllipse(QtCore.QPointF(self.w, self.h / 2), HANDLE, HANDLE)


# ───────────────────────── 连线 ─────────────────────────

class LinkItem(QtWidgets.QGraphicsItem):
    def __init__(self, canvas, link, a, b):
        super().__init__()
        self.canvas = canvas
        self.l = link
        self.a, self.b = a, b           # 两头的方框（数据）
        self.link_id = link["Id"]
        self.arch_kind = "link"
        self.setZValue(1)
        self.p1 = self.p2 = QtCore.QPointF()
        self.text = ""
        self.label_rect = QtCore.QRectF()
        self._shape = QtGui.QPainterPath()
        self._bounds = QtCore.QRectF()
        self.recompute()

    def recompute(self):
        self.prepareGeometryChange()
        a, b = self.a, self.b
        ra = QtCore.QRectF(a["X"], a["Y"], a["W"], a["H"])
        rb = QtCore.QRectF(b["X"], b["Y"], b["W"], b["H"])
        c1, c2 = ra.center(), rb.center()
        if self.canvas.has_reverse(self.l):
            # 两个方向都有线：各自往自己的右边让开一点，免得叠在一起
            dx, dy = c2.x() - c1.x(), c2.y() - c1.y()
            length = math.hypot(dx, dy) or 1.0
            off = QtCore.QPointF(-dy / length * 7, dx / length * 7)
            c1, c2 = c1 + off, c2 + off
        self.p1 = _edge_point(ra, c1, c2)
        self.p2 = _edge_point(rb, c2, c1)
        path = QtGui.QPainterPath(self.p1)
        path.lineTo(self.p2)
        self.text = link_text(self.l)
        stroker = QtGui.QPainterPathStroker()
        stroker.setWidth(10)
        shape = stroker.createStroke(path)
        if self.text:
            fm = QtGui.QFontMetricsF(_font(8))
            w, h = fm.horizontalAdvance(self.text) + 12, fm.height() + 4
            mid = (self.p1 + self.p2) / 2
            self.label_rect = QtCore.QRectF(mid.x() - w / 2, mid.y() - h / 2, w, h)
            shape.addRect(self.label_rect)
        else:
            self.label_rect = QtCore.QRectF()
        self._shape = shape
        self._bounds = shape.boundingRect().adjusted(-14, -14, 14, 14)
        kind = "从代码生成" if self.l.get("Auto") else "手画的"
        self.setToolTip(f"「{a.get('Title')}」→「{b.get('Title')}」：{self.l.get('Label') or '（没写关系）'}"
                        + (f"，代码里有 {self.l['Count']} 处引用" if self.l.get("Auto") and self.l.get("Count") else "")
                        + f"（{kind}）\n点一下选中，右键改关系、反过来或删除")
        self.update()

    def boundingRect(self):
        return self._bounds

    def shape(self):
        return self._shape

    def paint(self, p, option, widget=None):
        picked = self.canvas.view.is_selected("link", self.link_id)
        color = QtGui.QColor(theme.ACCENT) if picked else (LINE_AUTO if self.l.get("Auto") else LINE_HAND)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.setPen(QtGui.QPen(color, 2.4 if picked else 1.5))
        p.drawLine(self.p1, self.p2)
        # 箭头（指向被用的那一头）
        angle = math.atan2(self.p2.y() - self.p1.y(), self.p2.x() - self.p1.x())
        size = 11 if picked else 9
        left = QtCore.QPointF(self.p2.x() - size * math.cos(angle - 0.42), self.p2.y() - size * math.sin(angle - 0.42))
        right = QtCore.QPointF(self.p2.x() - size * math.cos(angle + 0.42), self.p2.y() - size * math.sin(angle + 0.42))
        p.setBrush(color)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.drawPolygon(QtGui.QPolygonF([self.p2, left, right]))
        if self.text:
            p.setBrush(QtGui.QColor("white"))
            p.setPen(QtGui.QPen(color if picked else QtGui.QColor(theme.LINE), 1))
            p.drawRoundedRect(self.label_rect, 6, 6)
            p.setFont(_font(8))
            p.setPen(QtGui.QColor(theme.ACCENT) if picked else QtGui.QColor(theme.SUB))
            p.drawText(self.label_rect, int(QtCore.Qt.AlignmentFlag.AlignCenter), self.text)


# ───────────────────────── 菜单的小工具 ─────────────────────────

def _act(menu, text, fn, name, enabled=True, checked=None, icon=None):
    act = QtGui.QAction(text.replace("&", "&&"), menu)
    act.setObjectName(name)
    act.setEnabled(enabled)
    if checked is not None:
        act.setCheckable(True)
        act.setChecked(checked)
    if icon is not None:
        act.setIcon(icon)
    if fn is not None:
        act.triggered.connect(lambda _=False: fn())
    menu.addAction(act)
    return act


def _sub(menu, text, name):
    m = QtWidgets.QMenu(text, menu)
    m.setObjectName(name)
    m.menuAction().setObjectName(name)
    menu.addMenu(m)
    return m


def _swatch(hex_color):
    pix = QtGui.QPixmap(14, 14)
    pix.fill(QtGui.QColor(hex_color))
    return QtGui.QIcon(pix)


# ───────────────────────── 画布 ─────────────────────────

class ArchCanvas(QtWidgets.QGraphicsView):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.k = view.k
        self.setObjectName("ArchCanvas")
        self.scene_ = QtWidgets.QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
        self.setBackgroundBrush(QtGui.QColor(theme.SOFT))
        self.setStyleSheet(f"#ArchCanvas {{ border:1px solid {theme.LINE}; border-radius:8px; background:{theme.SOFT}; }}")
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QtWidgets.QGraphicsView.ViewportUpdateMode.SmartViewportUpdate)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.setAccessibleName("架构图画布")
        self.node_items = {}
        self.link_items = {}
        self.links_by_node = {}
        self._pairs = set()             # (起点, 终点)：两个方向都有线时各自让开一点
        self.missing = set()
        self.menu = None
        self.temp = None
        self.moving = None
        self.linking = None
        self.link_mode = None           # 右键「连线到另一个方框…」以后：下一次点到的方框是另一头
        self.grab = QtCore.QPointF()
        self.down_at = QtCore.QPointF()
        self.start_pos = None
        self.drag_started = False
        self.panning = False
        self.pan_from = QtCore.QPointF()
        self.pan_h = self.pan_v = 0
        # 拖框多选：按下的地方、框（QGraphicsRectItem）、是不是加选（按着 Ctrl）、加选前已经选中的
        self.band = None
        self.band_item = None
        self.band_add = False
        self.band_base = []
        # 一起拖动好几个方框：{编号: 拖之前的 (X, Y)}，拖之前整张图的样子（撤销用）
        self.group = None
        self.group_snap = None
        self.horizontalScrollBar().valueChanged.connect(self._scrolled)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)

    # ───────────── 画 ─────────────

    def rebuild(self):
        """按数据整个重画（结构变了：加、删方框或连线，撤销，AI 改了图……）。"""
        self.end_drag()
        self.band = None
        self.scene_.clear()
        self.temp = None
        self.band_item = None
        self.node_items, self.link_items, self.links_by_node = {}, {}, {}
        self.missing = set(self.view.st.get("Missing") or [])
        a = self.view.arch
        for n in a["Nodes"]:
            item = NodeItem(self, n)
            self.scene_.addItem(item)
            self.node_items[n["Id"]] = item
            self.links_by_node[n["Id"]] = []
        self._pairs = {(l["From"], l["To"]) for l in a["Links"]}
        for l in a["Links"]:
            na, nb = self.node_items.get(l["From"]), self.node_items.get(l["To"])
            if na is None or nb is None or na is nb:
                continue
            item = LinkItem(self, l, na.n, nb.n)
            self.scene_.addItem(item)
            self.link_items[l["Id"]] = item
            self.links_by_node[l["From"]].append(l["Id"])
            self.links_by_node[l["To"]].append(l["Id"])
        self.fit_scene_rect()

    def has_reverse(self, link):
        return (link.get("To"), link.get("From")) in self._pairs

    def update_node(self, node_id):
        item = self.node_items.get(node_id)
        if item is None:
            return
        item.sync()
        for lid in self.links_by_node.get(node_id, []):
            li = self.link_items.get(lid)
            if li is not None:
                li.recompute()

    def update_link(self, link_id):
        li = self.link_items.get(link_id)
        if li is not None:
            li.recompute()

    def restyle(self):
        """选中的东西、“代码里没了”的标记变了：重画一下样子。"""
        self.missing = set(self.view.st.get("Missing") or [])
        for item in self.node_items.values():
            item.update()
        for item in self.link_items.values():
            item.update()

    def fit_scene_rect(self):
        """能滚动到的范围：所有方框外面再留一圈空地（双击空地可以加方框）。"""
        rect = self.scene_.itemsBoundingRect().united(QtCore.QRectF(0, 0, 1200, 800))
        self.setSceneRect(rect.adjusted(-300, -300, 600, 400))

    def _grow_scene(self, rect):
        r = self.sceneRect()
        if not r.contains(rect.adjusted(-150, -150, 150, 150)):
            self.setSceneRect(r.united(rect.adjusted(-300, -300, 300, 300)))

    # ───────────── 缩放 ─────────────

    def zoom(self):
        return self.transform().m11()

    def set_zoom(self, z, under_mouse=False):
        z = max(MIN_ZOOM, min(MAX_ZOOM, float(z)))
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse if under_mouse
                                     else QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setTransform(QtGui.QTransform.fromScale(z, z))
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.view.zoom_changed(z)

    def fit_all(self):
        """整张图放进看得见的地方（最多放大到 150%）。"""
        rect = self.scene_.itemsBoundingRect()
        if rect.isEmpty():
            self.set_zoom(1.0)
            return
        vp = self.viewport().rect()
        z = min(vp.width() / (rect.width() + 80), vp.height() / (rect.height() + 80))
        self.set_zoom(min(1.5, z))
        self.centerOn(rect.center())

    def center_on_node(self, node_id):
        item = self.node_items.get(node_id)
        if item is not None:
            self.centerOn(item.sceneBoundingRect().center())

    def center_point(self):
        return self.mapToScene(self.viewport().rect().center())

    def _scrolled(self, *_):
        c = self.center_point()
        self.view.st["Center"] = [c.x(), c.y()]

    # ───────────── 找东西 ─────────────

    def hit(self, view_pos):
        """鼠标下面是什么：("node", 编号) / ("link", 编号) / None。"""
        for it in self.items(view_pos):
            kind = getattr(it, "arch_kind", None)
            if kind == "node":
                return "node", it.node_id
            if kind == "link":
                return "link", it.link_id
        return None

    def node_at(self, scene_pt, except_=None):
        for it in self.scene_.items(scene_pt):
            if getattr(it, "arch_kind", None) == "node" and it.node_id != except_:
                return it.node_id
        return None

    # ───────────── 拖动、连线（测试也直接调用这几个） ─────────────

    def press_node(self, node_id, scene_pt, link=False):
        item = self.node_items.get(node_id)
        if item is None:
            return
        n = item.n
        self.down_at = QtCore.QPointF(scene_pt)
        self.drag_started = False
        self.group = None
        if link:
            self.linking = node_id
            self._temp_line(item.handle_pos(), scene_pt)
        else:
            self.moving = node_id
            self.start_pos = (n["X"], n["Y"])
            self.grab = QtCore.QPointF(scene_pt.x() - n["X"], scene_pt.y() - n["Y"])
            many = self.view.multi()
            if node_id in many:         # 按住的是多选里的一个：一起拖
                self.group = {x: (self.view.node(x)["X"], self.view.node(x)["Y"]) for x in many}
                self.group_snap = self.view.snapshot()
                return
        self.view.select("node", node_id)

    def drag_to(self, scene_pt):
        if self.moving is None and self.linking is None:
            return
        if not self.drag_started:
            dist = QtWidgets.QApplication.startDragDistance() / max(0.2, self.zoom())
            if abs(scene_pt.x() - self.down_at.x()) < dist and abs(scene_pt.y() - self.down_at.y()) < dist:
                return          # 手抖不算拖
        self.drag_started = True
        if self.moving is not None:
            item = self.node_items.get(self.moving)
            if item is None:
                return
            n = item.n
            x = max(0, arch_scan.snap(scene_pt.x() - self.grab.x()))
            y = max(0, arch_scan.snap(scene_pt.y() - self.grab.y()))
            if self.group:
                self._drag_group(x, y)
            elif (x, y) != (n["X"], n["Y"]):
                n["X"], n["Y"] = x, y
                self.update_node(self.moving)
                self._grow_scene(item.rect())
        else:
            item = self.node_items.get(self.linking)
            if item is not None:
                self._temp_line(item.handle_pos(), scene_pt)
        self.ensureVisible(QtCore.QRectF(scene_pt, QtCore.QSizeF(1, 1)), 20, 20)

    def _drag_group(self, x, y):
        """多选的方框跟着按住的那个一起挪（整组不会挪出左边、上边）。"""
        x0, y0 = self.group[self.moving]
        dx = max(x - x0, -min(p[0] for p in self.group.values()))
        dy = max(y - y0, -min(p[1] for p in self.group.values()))
        for nid, (gx, gy) in self.group.items():
            node = self.view.node(nid)
            item = self.node_items.get(nid)
            if node is None or item is None:
                continue
            if (gx + dx, gy + dy) != (node["X"], node["Y"]):
                node["X"], node["Y"] = gx + dx, gy + dy
                self.update_node(nid)
                self._grow_scene(item.rect())

    def release(self, scene_pt=None):
        """松开鼠标。scene_pt 为 None：拖动被打断了（松开时鼠标不在这里、按了 Esc）。"""
        moved, linked, started, group = self.moving, self.linking, self.drag_started, self.group
        self.moving = self.linking = None
        self.group = None
        self.drag_started = False
        if self.temp is not None:
            self.temp.hide()
        if moved is not None and started and group:
            self.fit_scene_rect()
            self.view.nodes_moved(list(group), self.group_snap)
        elif moved is not None and group and scene_pt is not None:
            self.view.select("node", moved)         # 多选里点了一下（没拖）：只选它
        elif moved is not None and started:
            self.fit_scene_rect()
            self.view.node_moved(moved)
        if linked is not None and scene_pt is not None:
            target = self.node_at(scene_pt, except_=linked)
            if target is not None:
                self.view.add_link(linked, target)
            elif started:
                self.view.set_tip("连线没有落在别的方框上，什么都没改。要连线：从方框右边的蓝色小圆点按住，拖到另一个方框上松开。")
            else:
                self.view.set_tip("蓝色小圆点用来连线：按住它，拖到另一个方框上松开。")

    def end_drag(self):
        self.moving = self.linking = None
        self.group = None
        self.drag_started = False
        if self.temp is not None:
            self.temp.hide()

    def _temp_line(self, p1, p2):
        if self.temp is None:
            self.temp = QtWidgets.QGraphicsLineItem()
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT), 2)
            pen.setDashPattern([4, 3])
            self.temp.setPen(pen)
            self.temp.setZValue(5)
            self.scene_.addItem(self.temp)
        self.temp.setLine(QtCore.QLineF(p1, p2))
        self.temp.show()

    # ───────────── 拖框多选（测试也直接调用这几个） ─────────────

    def nodes_in(self, rect):
        return [nid for nid, item in self.node_items.items() if rect.intersects(item.rect())]

    def band_start(self, scene_pt, add=False):
        """在空白处按下：开始拖一个框。add（按着 Ctrl）：框到的加进已经选中的里面。"""
        self.end_drag()
        sel = self.view.selection()
        self.band = QtCore.QPointF(scene_pt)
        self.band_add = add
        self.band_base = (self.view.multi() or ([sel[1]] if sel and sel[0] == "node" else [])) if add else []
        if not add:
            self.view.select(None)

    def band_to(self, scene_pt):
        if self.band is None:
            return
        rect = QtCore.QRectF(self.band, scene_pt).normalized()
        if self.band_item is None:
            self.band_item = QtWidgets.QGraphicsRectItem()
            pen = QtGui.QPen(QtGui.QColor(theme.ACCENT), 1.2)
            pen.setDashPattern([4, 3])
            pen.setCosmetic(True)
            self.band_item.setPen(pen)
            fill = QtGui.QColor(theme.ACCENT)
            fill.setAlpha(26)
            self.band_item.setBrush(fill)
            self.band_item.setZValue(10)
            self.scene_.addItem(self.band_item)
        self.band_item.setRect(rect)
        self.band_item.show()
        hits = self.nodes_in(rect)
        self.view.set_multi(self.band_base + [x for x in hits if x not in self.band_base], live=True)
        self.ensureVisible(QtCore.QRectF(scene_pt, QtCore.QSizeF(1, 1)), 20, 20)

    def band_end(self, scene_pt=None):
        """松开：框到的方框都选中。scene_pt 为 None：取消了（Esc），回到拖之前选中的样子。"""
        if self.band is None:
            return
        start, base, self.band = self.band, self.band_base, None
        if self.band_item is not None:
            self.band_item.hide()
        rect = QtCore.QRectF(start, scene_pt).normalized() if scene_pt is not None else None
        dist = QtWidgets.QApplication.startDragDistance() / max(0.2, self.zoom())
        if rect is None or (rect.width() < dist and rect.height() < dist):
            self.view.set_multi(base)           # 只是点了一下空白处（不按 Ctrl 时 base 是空的：都不选）
            return
        self.view.set_multi(base + [x for x in self.nodes_in(rect) if x not in base])

    def toggle_node(self, node_id):
        """Ctrl+点方框：加选 / 减选。"""
        sel = self.view.selection()
        ids = self.view.multi() or ([sel[1]] if sel and sel[0] == "node" else [])
        ids = [x for x in ids if x != node_id] if node_id in ids else ids + [node_id]
        self.view.set_multi(ids)

    def click_node(self, node_id):
        """点一下方框（读屏软件、测试）：在“连线到…”的状态下就是选另一头，平时是选中它。"""
        if self.link_mode is not None:
            frm, self.link_mode = self.link_mode, None
            self.viewport().unsetCursor()
            if node_id != frm:
                self.view.add_link(frm, node_id)
            else:
                self.view.set_tip("不能连到自己身上，什么都没改。")
            return
        self.view.select("node", node_id)

    def start_link_mode(self, node_id):
        n = self.view.node(node_id)
        if n is None:
            return
        self.link_mode = node_id
        self.viewport().setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self.view.set_tip(f"点另一个方框，连上从「{n.get('Title')}」出发的线；按 Esc 取消。")

    def double_click_at(self, scene_pt):
        """双击：空白处加一个方框；方框上就去改名称；连线上就去改关系。"""
        self.end_drag()
        hit = self.hit(self.mapFromScene(scene_pt))
        if hit is None:
            self.view.add_node_at(scene_pt.x(), scene_pt.y(), rename=True)
        elif hit[0] == "node":
            self.view.select("node", hit[1])
            self.view.panel.focus_title()
        else:
            self.view.select("link", hit[1])
            self.view.panel.focus_label()

    # ───────────── 鼠标、键盘 ─────────────

    def mousePressEvent(self, e):
        pos = e.position().toPoint()
        sp = self.mapToScene(pos)
        if e.button() == QtCore.Qt.MouseButton.MiddleButton:
            if self.moving is None and self.linking is None:
                self.panning = True
                self.pan_from = QtCore.QPointF(e.globalPosition())
                self.pan_h, self.pan_v = self.horizontalScrollBar().value(), self.verticalScrollBar().value()
                self.viewport().setCursor(QtCore.Qt.CursorShape.SizeAllCursor)
            e.accept()
            return
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(e)
            return
        self.setFocus()
        hit = self.hit(pos)
        if self.link_mode is not None:
            if hit is not None and hit[0] == "node":
                self.click_node(hit[1])
            else:
                self.link_mode = None
                self.viewport().unsetCursor()
                self.view.set_tip("没有点到别的方框，连线取消了。")
            e.accept()
            return
        ctrl = bool(e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
        if hit is None:
            self.band_start(sp, add=ctrl)       # 空白处按住拖：拖出一个框，框到的方框都选中
        elif hit[0] == "node" and ctrl:
            self.toggle_node(hit[1])
        elif hit[0] == "node":
            item = self.node_items[hit[1]]
            shift = bool(e.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
            self.press_node(hit[1], sp, link=shift or item.on_handle(sp))
        else:
            self.view.select("link", hit[1])
        e.accept()

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        if self.panning:
            if not e.buttons() & QtCore.Qt.MouseButton.MiddleButton:
                self._end_pan()
                return
            d = QtCore.QPointF(e.globalPosition()) - self.pan_from
            self.horizontalScrollBar().setValue(int(self.pan_h - d.x()))
            self.verticalScrollBar().setValue(int(self.pan_v - d.y()))
            return
        if self.band is not None:
            if e.buttons() & QtCore.Qt.MouseButton.LeftButton:
                self.band_to(self.mapToScene(pos))
            else:
                self.band_end(self.mapToScene(pos))
            return
        if self.moving is not None or self.linking is not None:
            if e.buttons() & QtCore.Qt.MouseButton.LeftButton:
                self.drag_to(self.mapToScene(pos))
            else:
                self.release(None)          # 按钮已经松开了（比如松开时鼠标在窗口外面）
            return
        if self.link_mode is not None:
            return
        hit = self.hit(pos)
        if hit is not None and hit[0] == "node":
            on = self.node_items[hit[1]].on_handle(self.mapToScene(pos))
            self.viewport().setCursor(QtCore.Qt.CursorShape.CrossCursor if on else QtCore.Qt.CursorShape.SizeAllCursor)
        elif hit is not None:
            self.viewport().setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        else:
            self.viewport().unsetCursor()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == QtCore.Qt.MouseButton.MiddleButton:
            self._end_pan()
            return
        if e.button() == QtCore.Qt.MouseButton.LeftButton and self.band is not None:
            self.band_end(self.mapToScene(e.position().toPoint()))
            return
        if e.button() == QtCore.Qt.MouseButton.LeftButton and (self.moving is not None or self.linking is not None):
            self.release(self.mapToScene(e.position().toPoint()))
            return
        super().mouseReleaseEvent(e)

    def _end_pan(self):
        self.panning = False
        self.viewport().unsetCursor()

    def mouseDoubleClickEvent(self, e):
        if e.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(e)
            return
        self.double_click_at(self.mapToScene(e.position().toPoint()))
        e.accept()

    def keyPressEvent(self, e):
        key = e.key()
        if key in (QtCore.Qt.Key.Key_Delete, QtCore.Qt.Key.Key_Backspace):
            self.view.delete_selection()
            e.accept()
            return
        if key == QtCore.Qt.Key.Key_A and e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            self.view.select_all()
            e.accept()
            return
        if key == QtCore.Qt.Key.Key_Escape:
            if self.band is not None:
                self.band_end(None)
            elif self.link_mode is not None:
                self.link_mode = None
                self.viewport().unsetCursor()
                self.view.set_tip("连线取消了。")
            elif self.moving is not None and self.group:
                for nid, (gx, gy) in self.group.items():
                    node = self.view.node(nid)
                    if node is not None:
                        node["X"], node["Y"] = gx, gy
                        self.update_node(nid)
                self.end_drag()
            elif self.moving is not None and self.start_pos is not None:
                item = self.node_items.get(self.moving)
                if item is not None:
                    item.n["X"], item.n["Y"] = self.start_pos
                    self.update_node(self.moving)
                self.end_drag()
            elif self.linking is not None:
                self.end_drag()
            elif self.view.multi() or self.view.selection() is not None:
                self.view.select(None)
            else:
                e.ignore()              # 没什么可取消的：交给外面（全屏窗口里就是退出全屏）
                return
            e.accept()
            return
        super().keyPressEvent(e)

    def wheelEvent(self, e):
        if e.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            steps = e.angleDelta().y() / 120.0
            if steps:
                self.set_zoom(self.zoom() * (1.15 ** steps), under_mouse=True)
            e.accept()
            return
        super().wheelEvent(e)

    def contextMenuEvent(self, e):
        if self.moving is not None or self.linking is not None:
            return
        e.accept()
        pos = e.pos()
        hit = self.hit(pos)
        if hit is None:
            self.open_canvas_menu(self.mapToScene(pos), e.globalPos())
        elif hit[0] == "node":
            self.open_node_menu(hit[1], e.globalPos())
        else:
            self.open_link_menu(hit[1], e.globalPos())

    # ───────────── 右键菜单 ─────────────

    def _new_menu(self, name):
        old = self.menu
        if old is not None:
            try:
                old.hide()
                old.deleteLater()
            except RuntimeError:
                pass
        m = QtWidgets.QMenu(self)
        m.setObjectName(name)
        m.setToolTipsVisible(True)
        self.menu = m
        return m

    def _popup(self, m, global_pos):
        m.popup(global_pos if global_pos is not None else QtGui.QCursor.pos())
        return m

    def _later(self, fn):
        """等菜单关掉再做（弹确认框、选文件都不在菜单自己的事件里做）。"""
        self.k.later(fn)

    def open_node_menu(self, node_id, global_pos=None):
        view = self.view
        n = view.node(node_id)
        if n is None:
            return None
        many = view.multi()
        if node_id in many:             # 右键多选里的一个：先给“对这几个一起”的操作
            m = self._new_menu("ArchNodeMenu")
            _act(m, f"选中了 {len(many)} 个方框", None, "ArchMenuTitle", enabled=False)
            _act(m, f"删除选中的 {len(many)} 个方框…", lambda: self._later(lambda: view.delete_nodes(many)), "ArchMenuDeleteMany")
            _act(m, "取消多选", lambda: view.select("node", node_id), "ArchMenuSelectOne")
            return self._popup(m, global_pos)
        view.select("node", node_id)
        m = self._new_menu("ArchNodeMenu")
        _act(m, f"「{n.get('Title') or '（没有名称）'}」", None, "ArchMenuTitle", enabled=False)
        add = _sub(m, "挂资料", "ArchMenuAddItem")
        _act(add, "加笔记…", lambda: self._later(lambda: view.panel.add_note(node_id)), "ArchMenuAddNote")
        _act(add, "加文件…", lambda: self._later(lambda: view.panel.add_file(node_id)), "ArchMenuAddFile")
        _act(add, "加网址…", lambda: self._later(lambda: view.panel.add_url(node_id)), "ArchMenuAddUrl")
        _act(m, "连线到另一个方框…", lambda: self.start_link_mode(node_id), "ArchMenuLink")
        colors = _sub(m, "颜色", "ArchMenuColor")
        _act(colors, "按种类（默认）", lambda: view.set_color(node_id, ""), "ArchColor_default", checked=not n.get("Color"))
        for i, (name, hex_color) in enumerate(PRESET_COLORS):
            _act(colors, name, lambda h=hex_color: view.set_color(node_id, h), f"ArchColor_{i}",
                 checked=(n.get("Color") or "").upper() == hex_color.upper(), icon=_swatch(hex_color))
        if n.get("Auto") and n.get("Path"):
            _act(m, "打开代码所在的文件夹", lambda: self._later(lambda: view.open_path(node_id)), "ArchMenuOpenPath")
        m.addSeparator()
        _act(m, "删除方框…", lambda: self._later(lambda: view.delete_node(node_id)), "ArchMenuDelete")
        return self._popup(m, global_pos)

    def open_link_menu(self, link_id, global_pos=None):
        view = self.view
        l = view.link(link_id)
        if l is None:
            return None
        view.select("link", link_id)
        a, b = view.node(l["From"]) or {}, view.node(l["To"]) or {}
        m = self._new_menu("ArchLinkMenu")
        _act(m, f"「{a.get('Title')}」→「{b.get('Title')}」", None, "ArchMenuTitle", enabled=False)
        labels = _sub(m, "关系", "ArchMenuLabel")
        for i, text in enumerate(arch_scan.LABELS):
            _act(labels, text, lambda t=text: view.set_label(link_id, t), f"ArchLabel_{i}", checked=l.get("Label") == text)
        _act(labels, "自定义…", lambda: self._later(lambda: view.ask_label(link_id)), "ArchLabelCustom")
        _act(m, "反过来（箭头换个方向）", lambda: view.reverse_link(link_id), "ArchMenuReverse")
        m.addSeparator()
        _act(m, "删除连线…", lambda: self._later(lambda: view.delete_link(link_id)), "ArchMenuDelete")
        return self._popup(m, global_pos)

    def open_canvas_menu(self, scene_pt, global_pos=None):
        view = self.view
        m = self._new_menu("ArchCanvasMenu")
        x, y = scene_pt.x(), scene_pt.y()
        _act(m, "在这里加方框", lambda: view.add_node_at(x, y, rename=True), "ArchMenuNewNode")
        _act(m, "自动排列", view.arrange, "ArchMenuArrange", enabled=bool(view.arch["Nodes"]))
        _act(m, "整张图放进窗口", self.fit_all, "ArchMenuFit", enabled=bool(view.arch["Nodes"]))
        _act(m, "全选（Ctrl+A）", view.select_all, "ArchMenuSelectAll", enabled=len(view.arch["Nodes"]) > 1)
        return self._popup(m, global_pos)
