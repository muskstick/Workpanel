"""
「服务器」方框里的文件树和它的右键菜单（和 C# 版 Views/ServerWidget.Tree.cs、ServerNode.cs 一样）。

- 文件夹先放一行“正在读取…”占位，展开时才去读；刷新时已经展开的跟着读最新的，收起来的标成“没读过”。
- 点文件夹的名字（不只是前面的小箭头）就展开或收起它；点文件就在右边查看区打开。
- 右键菜单（右键点在某一项上是对它的，点在空白处是对当前显示的目录的；“⋯”按钮打开同一个菜单）：
  复制路径、复制名称、复制、剪切、粘贴、重命名、新建文件夹、新建文件、删除、刷新。
  规矩：同名的不覆盖；复制到同一个地方自动起名“xxx - 副本”；删除文件前先备份到本机；不是空的文件夹不删；
  “复制 / 剪切”只在工作台里记着是哪个文件，不占用 Windows 的剪贴板；“复制路径 / 名称”才用剪贴板。

这里的函数第一个参数 w 是「服务器」方框（server.ServerBox）。
"""
from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import store
from wp.servers import link, types
from wp.ui import dialogs, theme
from wp.ui.widgets import server_viewer

FOLDER_LIMIT = 2000                 # 一个文件夹最多列这么多项
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".tif", ".tiff")


def extension(name) -> str:
    """和 .NET 的 Path.GetExtension 一样：从最后一个点开始，点在最后时没有后缀。"""
    name = name or ""
    at = name.rfind(".")
    return "" if at < 0 or at == len(name) - 1 or "/" in name[at:] else name[at:]


def is_image(name) -> bool:
    return extension(name).lower() in IMAGE_TYPES


# ───────────────────────── 文件树上的一项 ─────────────────────────

class Node(QtWidgets.QTreeWidgetItem):
    """一个文件、一个文件夹，或者一行说明（“正在读取…”“还有 N 项没有显示”）。"""

    def __init__(self, name, path="", is_dir=False, is_link=False, is_note=False, detail=""):
        super().__init__()
        self.name, self.path, self.is_dir, self.is_link, self.is_note = name, path, is_dir, is_link, is_note
        self.loaded = False         # 这个文件夹里面的内容读过了没有（没读过时只有一行“正在读取…”占位）
        icon = "" if is_note else "📁" if is_dir else "🔗" if is_link else "🖼" if is_image(name) else "📄"
        self.setText(0, (icon + "  " if icon else "") + name)
        self.setToolTip(0, path or name)
        if is_note:
            self.setForeground(0, QtGui.QBrush(QtGui.QColor(theme.SUB)))
            self.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled)
        self.setForeground(1, QtGui.QBrush(QtGui.QColor(theme.SUB)))
        self.detail = ""
        self.set_detail(detail)

    def set_detail(self, text):
        """名字后面的小字：文件是大小，文件夹展开后是“3 个文件夹，12 个文件”。"""
        self.detail = text or ""
        self.setText(1, self.detail)


def note(text):
    return Node(text, is_note=True)


def make(e):
    node = Node(e["name"], e["path"], e["is_dir"], e["is_link"], detail="" if e["is_dir"] else types.byte_text(e["size"]))
    # 文件夹先放一行占位，这样它前面才有可以点开的小箭头；真正的内容等展开时再读
    if e["is_dir"]:
        node.addChild(note("正在读取…"))
    return node


def real(item):
    """真的文件或文件夹（不是“正在读取…”这样的说明行）；不是就返回 None。"""
    return item if item is not None and not getattr(item, "is_note", True) else None


class _Tree(QtWidgets.QTreeWidget):
    def __init__(self, box):
        super().__init__()
        self.box = box

    def mousePressEvent(self, e):
        # 右键按下：先把点中的那一项选中（这样看得出菜单是对谁的），但不打开文件
        if e.button() == QtCore.Qt.MouseButton.RightButton:
            item = real(self.itemAt(e.position().toPoint()))
            if item is not None:
                self.box.quiet += 1
                try:
                    self.setCurrentItem(item)
                finally:
                    self.box.quiet -= 1
            e.accept()
            return
        super().mousePressEvent(e)

    def contextMenuEvent(self, e):
        if e.reason() == QtGui.QContextMenuEvent.Reason.Keyboard:
            node = real(self.currentItem())
            rect = self.visualItemRect(node) if node is not None else QtCore.QRect(0, 0, 0, 0)
            at = self.viewport().mapToGlobal(rect.bottomLeft())
        else:
            node = real(self.itemAt(e.pos()))
            at = e.globalPos()
        open_menu(self.box, node, at=at)
        e.accept()

    def keyPressEvent(self, e):
        if key(self.box, e):
            e.accept()
            return
        super().keyPressEvent(e)


def build(w, layout):
    """路径栏 + 文件树，放进左边的 layout。"""
    row = QtWidgets.QHBoxLayout()
    row.setSpacing(4)
    w.up_btn = QtWidgets.QPushButton("↑")
    w.up_btn.setObjectName("SrvUpBtn")
    w.up_btn.setToolTip("到上一级目录")
    theme.flag(w.up_btn, "flat")
    w.up_btn.clicked.connect(lambda: up(w))
    row.addWidget(w.up_btn)
    w.path_box = QtWidgets.QLineEdit()
    w.path_box.setObjectName("SrvPathBox")
    w.path_box.setFont(QtGui.QFont(theme.MONO, 9))
    w.path_box.setToolTip("文件树从这个目录开始显示。输入一个路径，按回车或点“前往”；下次打开还从这里开始")
    w.path_box.returnPressed.connect(lambda: go(w))
    row.addWidget(w.path_box, 1)
    w.go_btn = QtWidgets.QPushButton("前往")
    w.go_btn.setObjectName("SrvGoBtn")
    w.go_btn.clicked.connect(lambda: go(w))
    row.addWidget(w.go_btn)
    w.refresh_btn = QtWidgets.QPushButton("刷新")
    w.refresh_btn.setObjectName("SrvRefreshBtn")
    w.refresh_btn.setToolTip("重新读取文件树")
    theme.flag(w.refresh_btn, "flat")
    w.refresh_btn.clicked.connect(lambda: refresh(w))
    row.addWidget(w.refresh_btn)
    w.actions_btn = QtWidgets.QPushButton("⋯")
    w.actions_btn.setObjectName("SrvActionsBtn")
    w.actions_btn.setToolTip("对选中的文件或文件夹：复制路径、复制、剪切、粘贴、重命名、新建、删除。在文件上点右键也是这个菜单")
    w.actions_btn.setStyleSheet("font-weight:bold;")
    theme.flag(w.actions_btn, "flat")
    w.actions_btn.clicked.connect(lambda: open_menu(w, real(w.tree.currentItem()), below=w.actions_btn))
    row.addWidget(w.actions_btn)
    layout.addLayout(row)

    frame = QtWidgets.QFrame()
    frame.setObjectName("SrvTreeFrame")
    frame.setStyleSheet(f"#SrvTreeFrame {{ background:white; border:1px solid {theme.LINE}; border-radius:8px; }}")
    grid = QtWidgets.QGridLayout(frame)
    grid.setContentsMargins(2, 2, 2, 2)
    w.tree = _Tree(w)
    w.tree.setObjectName("SrvTree")
    w.tree.setHeaderHidden(True)
    w.tree.setColumnCount(2)
    w.tree.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    w.tree.setExpandsOnDoubleClick(False)
    w.tree.setStyleSheet("QTreeWidget { background:transparent; border:none; }")
    header = w.tree.header()
    header.setStretchLastSection(False)
    header.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
    w.tree.itemExpanded.connect(lambda item: expanded(w, item))
    w.tree.itemClicked.connect(lambda item, _col: clicked(w, item))
    w.tree.currentItemChanged.connect(lambda cur, _prev: selected(w, cur))
    grid.addWidget(w.tree, 0, 0)
    w.tree_hint = QtWidgets.QLabel("")
    w.tree_hint.setObjectName("TreeHint")
    w.tree_hint.setWordWrap(True)
    w.tree_hint.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    w.tree_hint.setStyleSheet(f"color:{theme.SUB}; margin:16px; background:transparent;")
    w.tree_hint.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    grid.addWidget(w.tree_hint, 0, 0)
    layout.addWidget(frame, 1)


# ───────────────────────── 读、刷新 ─────────────────────────

def hint(w, text):
    w.tree_hint.setText(text or "")
    update_hint(w)


def update_hint(w):
    w.tree_hint.setVisible(bool(w.tree_hint.text()) and w.tree.topLevelItemCount() == 0)


def clear(w):
    w.quiet += 1
    try:
        w.tree.clear()
    finally:
        w.quiet -= 1
    update_hint(w)


def children(w, parent):
    if parent is None:
        return [w.tree.topLevelItem(i) for i in range(w.tree.topLevelItemCount())]
    return [parent.child(i) for i in range(parent.childCount())]


def _take(w, parent, i):
    return parent.takeChild(i) if parent is not None else w.tree.takeTopLevelItem(i)


def _insert(w, parent, i, item):
    if parent is not None:
        parent.insertChild(i, item)
    else:
        w.tree.insertTopLevelItem(i, item)


def _add(w, parent, item):
    if parent is not None:
        parent.addChild(item)
    else:
        w.tree.addTopLevelItem(item)


def counts(entries) -> str:
    dirs = sum(1 for e in entries if e["is_dir"])
    files = len(entries) - dirs
    if not entries:
        return "空"
    if dirs == 0:
        return f"{files} 个文件"
    if files == 0:
        return f"{dirs} 个文件夹"
    return f"{dirs} 个文件夹，{files} 个文件"


def merge(w, parent, entries):
    """
    把列表更新成最新的内容：没了的去掉，新出现的插到该在的位置，原来就有的留着不动
    （这样已经展开的文件夹、正选中的文件都不受影响）。
    """
    wanted = entries[:FOLDER_LIMIT]
    by_path = {e["path"]: e for e in wanted}
    w.quiet += 1
    try:
        items = children(w, parent)
        for i in range(len(items) - 1, -1, -1):
            node = items[i]
            e = None if getattr(node, "is_note", True) else by_path.get(node.path)
            if e is None or e["is_dir"] != node.is_dir:
                _take(w, parent, i)
            elif not node.is_dir:
                node.set_detail(types.byte_text(e["size"]))
        for i, e in enumerate(wanted):
            items = children(w, parent)
            if i >= len(items) or getattr(items[i], "path", None) != e["path"]:
                _insert(w, parent, i, make(e))
        if len(entries) > len(wanted):
            _add(w, parent, note(f"… 还有 {len(entries) - len(wanted)} 项没有显示"))
    finally:
        w.quiet -= 1
    update_hint(w)


def _reset(w, node):
    """收起来的文件夹：标成“没读过”，下次展开再读。"""
    w.quiet += 1
    try:
        node.loaded = False
        node.set_detail("")
        node.takeChildren()
        node.addChild(note("正在读取…"))
    finally:
        w.quiet -= 1


def load_root(w, then=None):
    """读当前显示的目录（w.root）。then(成功与否)：读完以后调用。"""
    if w.server is None:
        return
    k, target, path = w.k, w.server, w.root
    if w.tree.topLevelItemCount() == 0:
        hint(w, "正在读取…")

    def done(entries):
        if w.server is not target or w.root != path:
            return
        merge(w, None, entries)
        w.root_ok = True
        hint(w, "这个文件夹是空的。" if not entries else "")
        refresh_open(w, None, target)
        if then is not None:
            then(True)

    def fail(ex):
        if w.server is not target or w.root != path:
            return
        clear(w)
        hint(w, f"读不了 {path}：\n{ex}")
        if then is not None:
            then(False)
    w.bg(lambda: link.get(k, target).listdir(path), done, fail)


def refresh_open(w, parent, target):
    """刷新时，展开着的文件夹也跟着读最新的；收起来的只标成“没读过”，下次展开再读。"""
    for node in children(w, parent):
        if w.server is not target:
            return
        if real(node) is None or not node.is_dir or not node.loaded:
            continue
        if node.isExpanded():
            load_node(w, node, then=lambda n=node: refresh_open(w, n, target))
        else:
            _reset(w, node)


def load_node(w, node, then=None):
    import shiboken6
    target = w.server
    if target is None:
        return
    k, path = w.k, node.path
    node.loaded = True          # 先标上，免得同一个文件夹同时读两遍

    def done(entries):
        if w.server is not target or not shiboken6.isValid(node):
            return
        merge(w, node, entries)
        node.set_detail(counts(entries))
        if then is not None:
            then()

    def fail(ex):
        if not shiboken6.isValid(node):
            return
        w.quiet += 1
        try:
            node.loaded = False     # 收起再展开可以重试
            node.set_detail("")
            node.takeChildren()
            node.addChild(note("读不了：" + str(ex)))
        finally:
            w.quiet -= 1
    w.bg(lambda: link.get(k, target).listdir(path), done, fail)


def expanded(w, item):
    node = real(item)
    if node is not None and node.is_dir and not node.loaded:
        load_node(w, node)


def clicked(w, item):
    """点文件夹的名字（不只是前面的小箭头）就展开或收起它。点的是已经选中的文件、而查看区没开着它（比如关掉过）：再打开。"""
    node = real(item)
    if node is None or w.quiet:
        return
    if node.is_dir:
        node.setExpanded(not node.isExpanded())
    elif w.server is not None and w.viewing != node.path:
        server_viewer.open_file(w, node.path, ask=True)


def selected(w, item):
    node = real(item)
    if w.quiet or node is None or w.server is None:
        return
    if node.is_dir:
        w.watch(w.server, node.path, None)
    else:
        server_viewer.open_file(w, node.path, ask=True)


def find(w, path, parent=None):
    """文件树里（已经读过的部分）找这个路径的那一项。"""
    for node in children(w, parent):
        if real(node) is None:
            continue
        if node.path == path:
            return node
        if node.is_dir and node.loaded and path.startswith(node.path.rstrip("/") + "/"):
            inner = find(w, path, node)
            if inner is not None:
                return inner
    return None


def refresh_folder(w, folder):
    """文件树里某个文件夹（如果已经读过）重新读一遍，这样新建的文件马上看得到。"""
    if w.server is None or not w.is_connected():
        return
    if folder == w.root:
        load_root(w)
        return
    node = find(w, folder)
    if node is not None and node.is_dir and node.loaded:
        load_node(w, node)


def refresh(w):
    if w.server is None:
        return
    if not w.is_connected():
        w.connect(auto=False)
    else:
        load_root(w)


def up(w):
    w.path_box.setText(types.parent(w.root))
    go(w)


def go(w):
    if w.server is None:
        return
    target, before = w.server, w.root
    w.root = types.normalize(w.path_box.text())
    w.path_box.setText(w.root)
    clear(w)
    w.watch(target, w.root, None)
    w.root_ok = False

    def after(_ok=None):
        # 能打开才记住，下次从这里开始；打不开的路径不记
        if w.root_ok and w.root == w.path_box.text() and w.server is target and w.root != before:
            target["StartDir"] = w.root
            store.save(w.k)
    if w.is_connected():
        load_root(w, after)
    else:
        w.connect(auto=False, then=after)      # 连上之后会自己读这个目录


# ───────────────────────── 右键菜单：复制、粘贴、改名、新建、删除 ─────────────────────────

def folder_of(w, node):
    """新建、粘贴落在哪个文件夹：选中的是文件夹就是它，是文件就是它所在的文件夹，什么都没选就是当前显示的目录。"""
    if node is None:
        return w.root
    return node.path if node.is_dir else types.parent(node.path)


def build_menu(w, node):
    """按点中的那一项做一份菜单（每一项作用在谁身上，做菜单时就定好了）。"""
    folder = folder_of(w, node)
    menu = QtWidgets.QMenu(w)
    menu.setObjectName("SrvMenu")

    def add(id_, text, act, enabled=True):
        a = menu.addAction(text)
        a.setObjectName(id_)
        a.setEnabled(enabled and not w.working)
        # 先让菜单收起来，再动手：有的操作会弹出询问框或提示框，不能让菜单还挂在那里
        a.triggered.connect(lambda _=False: w.k.later(act))
        return a

    add("SrvMenuCopyPath", "复制路径", lambda: to_clipboard(w, node.path if node is not None else w.root))
    if node is not None:
        add("SrvMenuCopyName", "复制名称", lambda: to_clipboard(w, node.name))
    menu.addSeparator()
    if node is not None:
        add("SrvMenuCopy", "复制", lambda: remember(w, node, cut=False))
        add("SrvMenuCut", "剪切", lambda: remember(w, node, cut=True))
    held = w.clip if w.clip is not None and w.clip["server"] is w.server else None
    add("SrvMenuPaste", f"粘贴「{types.name_of(held['path'])}」到 {folder}" if held else "粘贴", lambda: paste(w, folder), held is not None)
    menu.addSeparator()
    if node is not None:
        add("SrvMenuRename", "重命名…", lambda: rename(w, node))
    add("SrvMenuNewFolder", f"在 {folder} 里新建文件夹…", lambda: new(w, folder, is_folder=True))
    add("SrvMenuNewFile", f"在 {folder} 里新建文件…", lambda: new(w, folder, is_folder=False))
    menu.addSeparator()
    if node is not None:
        add("SrvMenuDelete", "删除…", lambda: delete(w, node))
    add("SrvMenuRefresh", "刷新", lambda: load_root(w))
    return menu


def open_menu(w, node, below=None, at=None):
    """弹出菜单。点在某一项上就是对它的；点在空白处（node=None）是对当前显示的这个目录的。"""
    if w.server is None or not w.is_connected():
        return
    old = getattr(w, "menu", None)
    if old is not None:
        try:
            old.close()
            old.deleteLater()
        except RuntimeError:
            pass
    w.menu = build_menu(w, node)
    if below is not None:
        w.menu.popup(below.mapToGlobal(QtCore.QPoint(0, below.height())))
    else:
        w.menu.popup(at if at is not None else QtGui.QCursor.pos())


def key(w, e) -> bool:
    if not w.is_connected() or w.working:
        return False
    node = real(w.tree.currentItem())
    ctrl = e.modifiers() == QtCore.Qt.KeyboardModifier.ControlModifier
    k = e.key()
    Key = QtCore.Qt.Key
    if k == Key.Key_F2 and node is not None:
        w.k.later(lambda: rename(w, node))
    elif k == Key.Key_Delete and node is not None:
        w.k.later(lambda: delete(w, node))
    elif k == Key.Key_C and ctrl and node is not None:
        remember(w, node, cut=False)
    elif k == Key.Key_X and ctrl and node is not None:
        remember(w, node, cut=True)
    elif k == Key.Key_V and ctrl and w.clip is not None:
        folder = folder_of(w, node)
        w.k.later(lambda: paste(w, folder))
    else:
        return False
    return True


def to_clipboard(w, text):
    """复制到剪贴板。自测时 k.runtime["clipboard_hook"] 接走，不碰真正的剪贴板（它是用户的）。"""
    try:
        hook = w.k.runtime.get("clipboard_hook")
        if hook is not None:
            hook(text)
        else:
            QtGui.QGuiApplication.clipboard().setText(text)
        w.set_status("已复制：" + text, False)
    except Exception as ex:
        w.set_status("没能复制到剪贴板（可能正被别的程序占用）：" + str(ex), True)


def remember(w, node, cut):
    """“复制 / 剪切”只在工作台里记一下是哪个文件，不占用 Windows 的剪贴板；真正动手是在“粘贴”的时候。"""
    w.clip = {"server": w.server, "path": node.path, "is_dir": node.is_dir, "cut": cut}
    w.set_status(f"{'已剪切' if cut else '已复制'}「{node.name}」，到要放的文件夹上点右键选“粘贴”。", False)


def work(w, doing, job, done=None):
    """
    做一件整理文件的事：job() 在后台线程里做（可以弹询问框），做的时候显示在状态栏上，出了错弹框说明。
    done(job 的结果) 在界面线程里收尾，返回要显示的一句话。
    """
    if w.server is None or w.working:
        return
    w.working = True
    w.set_status(doing, False)

    def ok(result):
        w.working = False
        text = done(result) if done is not None else result
        w.set_status(text if isinstance(text, str) else "", False)

    def fail(ex):
        w.working = False
        w.set_status("", False)
        dialogs.info(w.k, "没有成功", str(ex))
    w.bg(job, ok, fail)


def relocated(w, src, dst):
    """查看区里开着的文件被改名、移走或删掉了：跟过去，或者关掉。"""
    # 按“查看区现在显示的是哪个路径”来判断：文件一变动，查看区可能正好在重新读它（读的还是旧路径），这时也要跟过去
    path = w.viewing
    if not path or not types.is_under(path, src):
        return
    if dst is None:
        server_viewer.close_file(w, "这个文件已经被删除了。")
    else:
        server_viewer.open_file(w, dst + path[len(src):], ask=False)


def blocked_by_edit(w, path) -> bool:
    """要动的这一项（或它里面的文件）正在查看区里编辑、还没保存：先不让动。"""
    if not server_viewer.unsaved(w) or w.opened is None:
        return False
    if not types.is_under(w.opened["path"], path):
        return False
    dialogs.info(w.k, "还没保存", f"「{types.name_of(w.opened['path'])}」正在右边编辑，还有没保存的修改。请先保存或取消编辑。")
    return True


def name_problem(name):
    if not name:
        return "名字不能是空的。"
    if name in (".", ".."):
        return "不能用这个名字。"
    if "/" in name or "\0" in name:
        return "名字里不能有 / 。"
    if len(name.encode("utf-8")) > 255:
        return "名字太长了。"
    return None


def ask_name(w, title, label, default):
    text = default
    for _ in range(20):
        name = dialogs.text_input(w.k, title, label, text)
        if name is None:
            return None
        name = name.strip()
        problem = name_problem(name)
        if problem is None:
            return name
        dialogs.info(w.k, title, problem)
        text = name
    return None


def rename(w, node):
    if w.server is None or blocked_by_edit(w, node.path):
        return
    name = ask_name(w, "重命名", f"把「{node.name}」改成：", node.name)
    if name is None or name == node.name:
        return
    k, s, src = w.k, w.server, node.path
    dst = types.combine(types.parent(src), name)

    def job():
        link.get(k, s).move(src, dst)

    def done(_):
        if w.clip is not None and w.clip["path"] == src:
            w.clip = None           # 记着要粘贴的就是它：名字变了，作废
        relocated(w, src, dst)
        return f"已改名为「{name}」"
    work(w, "正在改名…", job, done)


def new(w, folder, is_folder):
    if w.server is None:
        return
    name = ask_name(w, "新建文件夹" if is_folder else "新建文件",
                    f"在 {folder} 里新建{'文件夹' if is_folder else '文件'}，名字是：", "新建文件夹" if is_folder else "新建文件.txt")
    if name is None:
        return
    k, s = w.k, w.server
    target = types.combine(folder, name)

    def job():
        lk = link.get(k, s)
        if lk.exists(target):
            raise types.ServerError(f"{folder} 里已经有「{name}」了。")
        if is_folder:
            lk.mkdir(target)
        else:
            lk.write(target, b"")

    def done(_):
        if not is_folder and w.is_connected():
            server_viewer.open_file(w, target, ask=True)       # 新文件直接打开，点“编辑”就能写
        return f"已新建 {target}"
    work(w, "正在新建…", job, done)


def paste(w, folder):
    c = w.clip
    if c is None or c["server"] is not w.server:
        return
    name = types.name_of(c["path"])
    if c["cut"] and blocked_by_edit(w, c["path"]):
        return
    k, s = w.k, w.server

    def job():
        lk = link.get(k, s)
        if c["is_dir"] and types.is_under(folder, c["path"]):
            raise types.ServerError("不能把文件夹放到它自己里面。")
        if c["cut"]:
            if types.parent(c["path"]) == folder:
                raise types.ServerError(f"「{name}」本来就在 {folder} 里。")
            moved = types.combine(folder, name)
            lk.move(c["path"], moved)           # 那里已经有同名的就不覆盖，直接报错
            return {"moved": moved}
        # 复制：同名的不覆盖，自动起名“xxx - 副本”
        stem, ext = name, ""
        dot = -1 if c["is_dir"] else name.rfind(".")
        if dot > 0:
            stem, ext = name[:dot], name[dot:]
        copy = types.combine(folder, name)
        n = 1
        while lk.exists(copy):
            if n > 200:
                raise types.ServerError("同名的副本太多了，请先整理一下。")
            copy = types.combine(folder, f"{stem} - 副本{'' if n == 1 else f' ({n})'}{ext}")
            n += 1
        lk.copy(c["path"], copy)
        return {"copy": copy}

    def done(result):
        if "moved" in result:
            if w.clip is c:
                w.clip = None
            relocated(w, c["path"], result["moved"])
            return f"已把「{name}」移到 {folder}"
        return f"已复制为 {result['copy']}"
    work(w, f"正在移动「{name}」…" if c["cut"] else f"正在复制「{name}」…", job, done)


def delete(w, node):
    if w.server is None or blocked_by_edit(w, node.path):
        return
    k, s = w.k, w.server
    name, path, is_dir, is_link = node.name, node.path, node.is_dir, node.is_link

    def sure(text):
        return dialogs.confirm(k, "删除", text, danger=True)

    def job():
        lk = link.get(k, s)
        if is_link:
            if not sure(f"删除链接「{name}」吗？\n\n{path}\n\n只删除链接本身，它指向的内容不受影响。"):
                return {"text": ""}
            lk.delete_file(path)
            return {"text": "已删除", "deleted": True}
        if is_dir:
            inside = lk.listdir(path)
            if inside:
                dialogs.info(k, "没有删除", f"文件夹「{name}」不是空的（里面有 {len(inside)} 项）。\n\n"
                                         "为了安全，这里只能删除空文件夹：请先把里面的东西删掉或移走。")
                return {"text": ""}
            if not sure(f"删除空文件夹「{name}」吗？\n\n{path}"):
                return {"text": ""}
            lk.delete_folder(path)
            return {"text": "已删除", "deleted": True}
        size = lk.read(path, 0)["size"]
        big = size > link.MAX_BACKUP
        if not sure(f"删除文件「{name}」吗？\n\n{path}（{types.byte_text(size)}）\n\n服务器上没有回收站，删了就找不回来。" +
                    (f"\n这个文件超过 {types.byte_text(link.MAX_BACKUP)}，太大了，删除前不会备份。" if big else "\n删除前会先备份一份到这台电脑上。")):
            return {"text": ""}
        backup = None if big else link.save_backup(k, s, path)      # 备份不成会抛出来，就不删了
        lk.delete_file(path)
        return {"text": f"已删除，备份在 {backup}" if backup else "已删除", "deleted": True}

    def done(result):
        if result.get("deleted"):
            if w.clip is not None and w.clip["path"] == path:
                w.clip = None
            relocated(w, path, None)
        return result["text"]
    work(w, "正在删除…", job, done)
