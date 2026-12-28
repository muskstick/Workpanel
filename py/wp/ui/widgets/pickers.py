"""
几个方框共用的小东西：
- optional(模块名)：取别人那一块的模块，还没搬过来时返回 None；
- ai_picker：选 AI 接入的下拉框（待办、工作流用，第一项是“跟随默认 AI”），AI 接入增删改（ais-changed）时自动刷新；
- refill_agents：把所有 AI 主体填进一个下拉框（聊天、定时任务用），选中的那一项不变。展开的列表是一棵树：
  按大项目分组（只有一组时不写组名），下级缩进在上级下面、连着树线，小项目的总管旁边标出它管的项目；
  每一项的文字还是主体的名字（选中后框里只显示名字，按名字找、按编号找都和以前一样），树线和标注是画上去的；
- ElideLabel：放不下时末尾显示“…”的一行字。
"""
import importlib

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model
from wp.ui import theme

ROLE_ID = QtCore.Qt.ItemDataRole.UserRole
ROLE_KIND = QtCore.Qt.ItemDataRole.UserRole + 11       # "group"（大项目的分组标题，不能选）/ "agent"
ROLE_TREE = QtCore.Qt.ItemDataRole.UserRole + 12       # (层数, 每一层是不是最后一个)：画树线用
ROLE_HINT = QtCore.Qt.ItemDataRole.UserRole + 13       # 名字后面灰色的小字：总监 / 总管 / 📂 小项目 总管
ROLE_NEW = QtCore.Qt.ItemDataRole.UserRole + 14        # 它做完了事、你还没看（wp.ui.notify）：名字前面画个蓝点
TREE_INDENT = 16                                        # 每深一层缩进这么多


def optional(name):
    """
    取别人那一块的模块（AI 引擎、Claude Code、定时任务……）。还没搬过来时返回 None，界面上说明一句就行，不出错。
    模块在、但它自己载入时出错（缺了它要用的东西）：照样抛出来，好让「问题」栏写出真正的原因。
    """
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        missing = e.name or ""
        if missing and (name == missing or name.startswith(missing + ".")):
            return None
        raise


class ElideLabel(QtWidgets.QLabel):
    """一行字：放不下时末尾显示“…”，完整的写在提示里。可以被挤窄（不会把同一行右边的东西挤出去）。"""

    def __init__(self, text=""):
        super().__init__()
        self._full = None
        self.setMinimumWidth(30)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.set_full(text)

    def set_full(self, text):
        text = text or ""
        if text == self._full:
            return
        self._full = text
        self.setToolTip(text)
        self._elide()

    def full(self):
        return self._full or ""

    def sizeHint(self):
        fm = self.fontMetrics()
        return QtCore.QSize(fm.horizontalAdvance(self.full()) + 4, super().sizeHint().height())

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._elide()

    def _elide(self):
        self.setText(self.fontMetrics().elidedText(self.full(), QtCore.Qt.TextElideMode.ElideRight, max(10, self.width())))


def _fill(box, items, current_id):
    """items: [(显示的文字, 编号)]。填好后选中 current_id（找不到就选第一项），不触发“选中变了”。"""
    box.blockSignals(True)
    box.clear()
    for text, id_ in items:
        box.addItem(text, id_)
    index = box.findData(current_id or "")
    box.setCurrentIndex(index if index >= 0 else (0 if items else -1))
    box.blockSignals(False)


def ai_items(k):
    return [("跟随默认 AI", "")] + [(a.get("Name") or "（没有名字）", a.get("Id")) for a in model.cfg(k)["Ais"]]


def agent_items(k):
    return [(a.get("Name") or "（没有名字）", a.get("Id")) for a in model.cfg(k)["Agents"]]


def ai_picker(k, get_id, set_id, owner=None, tooltip="不选时使用默认 AI"):
    """
    选 AI 接入的下拉框。get_id() 读现在选的编号，set_id(编号) 写回去（空字符串 = 跟随默认 AI）。
    owner：跟着谁一起销毁（默认就是这个下拉框自己）。
    """
    box = QtWidgets.QComboBox()
    box.setObjectName("AiPicker")
    box.setToolTip(tooltip)
    box.setMinimumWidth(120)
    _fill(box, ai_items(k), get_id())
    box.activated.connect(lambda i: set_id(box.itemData(i) or ""))
    k.bus.on("ais-changed", lambda: _fill(box, ai_items(k), get_id()), owner or box)
    return box


def refill_agents(k, box, current_id):
    _fill_tree(box, agent_tree(k), current_id)


def fill_agents(k, box, agents, current_id):
    """只放这些主体（比如某个项目的成员）。"""
    _fill_tree(box, agent_tree(k, agents), current_id)


# ───────────────────────── 主体下拉框里的树 ─────────────────────────

def agent_tree(k, agents=None):
    """
    下拉框里的一行一行：[(kind, 文字, 编号, 层数, 每一层是不是最后一个, 补充)]。kind 是 "group"（大项目的分组标题）或 "agent"。
    · 按所在的大项目分组（在小项目里的也归它的大项目），不在任何项目里的放最后；只有一组时不写分组标题；
    · 组里按上下级排：上级不在这一组（或没有上级）的是第一层，下级缩进在上级下面；
    · 补充：总监、大项目的总管写“总管”，小项目的总管写“📂 项目名 总管”。
    """
    agents = list(model.cfg(k)["Agents"] if agents is None else agents)
    projects = optional("wp.agents.projects")

    def top(a):
        try:
            p = projects.root_of(k, a) if projects is not None else None
        except Exception:
            p = None
        return (p or {}).get("Id") or ""

    def hint(a):
        if projects is None:
            return ""
        try:
            if projects.is_director(k, a):
                return "总监"
            led = projects.led_by(k, a)
        except Exception:
            return ""
        if led is None:
            return ""
        return "总管" if not led.get("ParentProjectId") else f"📂 {led.get('Name') or ''} 总管"

    order = []
    if projects is not None:
        try:
            order = [p.get("Id") for p in projects.children(k, None)]
        except Exception:
            order = []
    groups = {}
    for a in agents:
        groups.setdefault(top(a), []).append(a)
    order = [g for g in order if g in groups] + [g for g in groups if g not in order and g] + ([""] if "" in groups else [])
    headers = len(order) > 1
    rows = []
    for gid in order:
        members = groups[gid]
        if headers:
            p = projects.find(k, gid) if (projects is not None and gid) else None
            rows.append(("group", (p or {}).get("Name") or "不在项目里", None, 0, (), ""))
        ids = {a.get("Id") for a in members}
        seen = set()

        def walk(a, depth, trail):
            if id(a) in seen:
                return
            seen.add(id(a))
            rows.append(("agent", a.get("Name") or "（没有名字）", a.get("Id"), depth, tuple(trail), hint(a)))
            kids = [x for x in members if x is not a and x.get("ParentId") and x.get("ParentId") == a.get("Id") and id(x) not in seen]
            for i, kid in enumerate(kids):
                walk(kid, depth + 1, list(trail) + [i == len(kids) - 1])
        for a in members:
            if (a.get("ParentId") or "") not in ids:        # 上级不在这一组：第一层
                walk(a, 0, [])
        for a in members:                                   # 数据里万一有圈：照样列出来
            walk(a, 0, [])
    return rows


class _TreeDelegate(QtWidgets.QStyledItemDelegate):
    """下拉列表里一行：分组标题（粗体、灰底，不能选）；主体（按层缩进，前面画树线，名字后面灰色小字）。"""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QtCore.QSize(size.width(), max(size.height(), 24))

    def paint(self, painter, option, index):
        kind = index.data(ROLE_KIND)
        if kind is None:
            return super().paint(painter, option, index)
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        rect = opt.rect
        painter.save()
        if kind == "group":
            painter.fillRect(rect, QtGui.QColor(theme.SOFT))
            font = QtGui.QFont(opt.font)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(QtGui.QColor(theme.SUB))
            painter.drawText(rect.adjusted(8, 0, -6, 0), QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                             "📁 " + (index.data() or ""))
            painter.restore()
            return
        opt.text = ""
        style.drawPrimitive(QtWidgets.QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)
        depth, trail = index.data(ROLE_TREE) or (0, ())
        base = rect.left() + (20 if index.model().data(index.model().index(0, 0), ROLE_KIND) == "group" else 8)
        mid = rect.center().y()
        pen = QtGui.QPen(QtGui.QColor("#C3C9D4"), 1)       # 比分隔线深一点，树线才看得清
        painter.setPen(pen)
        for level in range(1, depth + 1):
            x = base + (level - 1) * TREE_INDENT + TREE_INDENT // 2
            last = trail[level - 1] if level - 1 < len(trail) else True
            if level < depth:
                if not last:
                    painter.drawLine(x, rect.top(), x, rect.bottom())
            else:
                painter.drawLine(x, rect.top(), x, mid if last else rect.bottom())
                painter.drawLine(x, mid, base + depth * TREE_INDENT - 3, mid)
        x0 = base + depth * TREE_INDENT
        if index.data(ROLE_NEW):            # 有新结果：名字前面一个蓝点
            painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(theme.ACCENT))
            painter.drawEllipse(QtCore.QRectF(x0 + 1, mid - 3.5, 7, 7))
            x0 += 13
        selected = bool(opt.state & QtWidgets.QStyle.StateFlag.State_Selected)
        painter.setPen(opt.palette.color(QtGui.QPalette.ColorRole.HighlightedText if selected else QtGui.QPalette.ColorRole.Text))
        painter.setFont(opt.font)
        name = index.data() or ""
        fm = QtGui.QFontMetrics(opt.font)
        painter.drawText(QtCore.QRect(x0, rect.top(), rect.right() - x0, rect.height()),
                         QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft, name)
        hint = index.data(ROLE_HINT) or ""
        if hint:
            small = QtGui.QFont(opt.font)
            small.setPointSizeF(max(7.0, opt.font.pointSizeF() - 1))
            painter.setFont(small)
            if not selected:
                painter.setPen(QtGui.QColor(theme.SUB))
            hx = x0 + fm.horizontalAdvance(name) + 8
            painter.drawText(QtCore.QRect(hx, rect.top(), max(0, rect.right() - hx), rect.height()),
                             QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft, hint)
        painter.restore()


def mark_new(box, ids):
    """下拉框里这些主体（做完了事、你还没看的）名字前面画蓝点，别的去掉。"""
    items = box.model()
    if not hasattr(items, "item"):
        return
    for i in range(box.count()):
        item = items.item(i)
        if item is not None and item.data(ROLE_KIND) == "agent":
            on = box.itemData(i) in ids
            if bool(item.data(ROLE_NEW)) != on:
                item.setData(on, ROLE_NEW)


def _fill_tree(box, rows, current_id):
    """把 agent_tree 的结果填进下拉框：每一项的文字是名字、数据是编号（和以前一样），树线和标注由 _TreeDelegate 画。"""
    box.blockSignals(True)
    box.clear()
    if not isinstance(box.itemDelegate(), _TreeDelegate):
        box.setItemDelegate(_TreeDelegate(box))
    items = box.model()
    fm = QtGui.QFontMetrics(box.font())
    widest = 0
    headers = any(r[0] == "group" for r in rows)
    first_agent = -1
    for kind, text, id_, depth, trail, hint in rows:
        box.addItem(text, id_)
        i = box.count() - 1
        item = items.item(i) if hasattr(items, "item") else None
        if item is not None:
            item.setData(kind, ROLE_KIND)
            item.setData((depth, tuple(trail)), ROLE_TREE)
            item.setData(hint, ROLE_HINT)
            if kind == "group":
                item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)       # 分组标题：不能选
        if kind == "agent" and first_agent < 0:
            first_agent = i
        width = ((20 if headers else 8) + depth * TREE_INDENT + fm.horizontalAdvance(text) +
                 (fm.horizontalAdvance(hint) + 12 if hint else 0) + 24)
        widest = max(widest, width)
    box.view().setMinimumWidth(min(widest + 13, 520))  # 展开的列表比框宽：名字和标注（还有新结果的蓝点）不被截断
    index = box.findData(current_id or "") if current_id else -1
    box.setCurrentIndex(index if index >= 0 else first_agent)
    box.blockSignals(False)
