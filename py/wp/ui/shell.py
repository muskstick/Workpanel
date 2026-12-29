"""
主窗口里面的样子：左边栏（栏目列表、添加栏目、设置），右边上面一条（图标、栏目名、添加方框、编辑布局、删除栏目），
下面是这个栏目的方框（board）或者设置页。和 C# 版 MainWindow 一样。

每次代码改过（重新载入）都会整个重画；现在看的是哪个栏目、是不是在编辑布局，记在 k.state["ui"] 里，重画后照旧。
"""
import importlib
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model, store, templates
from wp.ui import board as boards
from wp.ui import dialogs, theme


def ui_state(k):
    return k.state.setdefault("ui", {"section": None, "page": "board", "editing": False, "settings_tab": None})


# ───────────────────────── 窗口大小、位置 ─────────────────────────

def restore_window(k):
    w = model.cfg(k).get("Window") or {}
    win = k.window
    try:
        if w.get("Width", 0) >= 900 and w.get("Height", 0) >= 560:
            win.resize(int(w["Width"]), int(w["Height"]))
            screen = QtGui.QGuiApplication.screenAt(QtCore.QPoint(int(w.get("Left", 0)) + 100, int(w.get("Top", 0)) + 30))
            if screen is not None:
                win.move(int(w.get("Left", 0)), int(w.get("Top", 0)))
        if w.get("Maximized"):
            win.showMaximized()
            return
    except Exception:
        k.report(sys.exc_info(), "恢复窗口位置")
    win.show()


def remember_window(k):
    win = k.window
    w = model.cfg(k).setdefault("Window", {})
    g = win.normalGeometry() if win.isMaximized() else win.geometry()
    w.update({"Width": g.width(), "Height": g.height(), "Left": g.x(), "Top": g.y(), "Maximized": win.isMaximized()})
    side = k.runtime.get("sidebar_width")
    if side:
        w["Sidebar"] = side


# ───────────────────────── 画整个界面 ─────────────────────────

EDIT_START, EDIT_DONE = "✏ 编辑布局", "✓ 完成编辑"


def build(k):
    """
    画整个界面：启动时、代码改过之后、栏目增删挪的时候。平常点左边栏换栏目不走这里（见 _show）：
    每个栏目的方框只做一次、做好就留着，换栏目只是把它翻到前面，所以很快，里面正在跑的东西也不会丢。
    """
    # 整个程序的样式只在变了的时候才设：设一次要把所有控件（包括聊天记录里的每个气泡）重新排一遍，要一两秒
    if k.app.styleSheet() != theme.STYLE:
        k.app.setStyleSheet(theme.STYLE)
    ui = ui_state(k)
    if store.upgrade(k):        # 后来加的功能（比如「架构图」栏目）：改了代码、重新载入后也马上补上
        store.save(k)
    c = model.cfg(k)
    sections = c["Sections"]
    if ui.get("page") != "settings" and not model.find_section(k, ui.get("section")):
        ui["section"] = sections[0]["Id"] if sections else None
        if not sections:
            ui["page"] = "settings"

    root = QtWidgets.QWidget()
    root.setObjectName("Main")
    root.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
    outer = QtWidgets.QHBoxLayout(root)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    split = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
    split.setHandleWidth(4)
    split.setChildrenCollapsible(False)
    outer.addWidget(split)

    split.addWidget(_sidebar(k, root))
    right = QtWidgets.QWidget()
    rl = QtWidgets.QVBoxLayout(right)
    rl.setContentsMargins(0, 0, 0, 0)
    rl.setSpacing(0)
    root.header_holder = QtWidgets.QWidget()
    hl = QtWidgets.QVBoxLayout(root.header_holder)
    hl.setContentsMargins(0, 0, 0, 0)
    rl.addWidget(root.header_holder)
    root.stack = QtWidgets.QStackedWidget()      # 每个栏目一页（做过的留着），设置页也是一页
    rl.addWidget(root.stack, 1)
    root.pages = {}
    root.header = None
    split.addWidget(right)
    side = int((c.get("Window") or {}).get("Sidebar") or 224)
    side = k.runtime.get("sidebar_width") or (side if 150 <= side <= 420 else 224)
    split.setSizes([side, 2000])
    split.setStretchFactor(1, 1)
    split.splitterMoved.connect(lambda *_: k.runtime.__setitem__("sidebar_width", split.sizes()[0]))

    k.bus.on("show-section", lambda sid: _go(k, sid), root)
    k.bus.on("chat-with", lambda agent_id: _chat_with(k, agent_id), root)
    k.bus.on("manage-servers", lambda: _settings(k, "servers"), root)
    k.bus.on("open-settings", lambda tab=None: _settings(k, tab), root)
    k.bus.on("sections-changed", lambda: k.later(k.rebuild), root)
    # AI 做完一件事：提醒你是谁、到哪里看（提示卡、左边栏「🔔」、栏目名后面的「●」；不在工作台窗口时任务栏闪、标题写明谁）
    k.bus.on("run-finished", lambda aid, top, how: importlib.import_module("wp.ui.notify").run_finished(k, aid, top, how), root)
    k.bus.on("unseen-changed", lambda: _refresh_items(k), root)
    k.window.set_content(root)
    k.runtime["shell_root"] = root
    _drop_leftovers(k)
    _show(k)


def _drop_leftovers(k):
    """
    改代码重新载入以后，清掉还挂在事件总线上的旧部件：没有上级部件、没显示、而且是旧版本代码做出来的
    （比如以前某个方框做到一半出错留下的）。它们不在界面里，却会用旧代码接着处理事件、不停报错。
    """
    import shiboken6
    window = getattr(k, "window", None)
    gone = []
    for topic, items in k.bus._subs.items():
        keep = []
        for fn, owner in items:
            if isinstance(owner, QtWidgets.QWidget) and shiboken6.isValid(owner) and owner is not window \
                    and owner.parent() is None and not owner.isVisible() and _stale(owner):
                if not any(owner is g for g in gone):
                    gone.append(owner)
                continue
            keep.append((fn, owner))
        items[:] = keep
    for w in gone:
        w.deleteLater()


def _stale(obj) -> bool:
    """obj 的类是不是重新载入之前的旧版本（模块里现在同名的类已经换成新的了）。"""
    cls = type(obj)
    mod = sys.modules.get(cls.__module__)
    return mod is not None and cls.__module__.startswith("wp.") and getattr(mod, cls.__name__, None) is not cls


def _root(k):
    """现在的主界面（还在、还是窗口里显示的那个）；没有就返回 None。"""
    import shiboken6
    root = k.runtime.get("shell_root")
    if root is None or not shiboken6.isValid(root) or k.window.content() is not root:
        return None
    return root


def _show(k):
    """按 k.state["ui"] 把现在要看的栏目（或设置页）翻到前面：上面一条现做（很小），栏目的方框第一次看时才做，之后留着。"""
    root = _root(k)
    if root is None:
        k.later(k.rebuild)
        return
    ui = ui_state(k)
    section = model.find_section(k, ui.get("section"))
    on_settings = ui.get("page") == "settings" or section is None
    key = "settings" if on_settings else section["Id"]

    if root.header is not None:
        root.header_holder.layout().removeWidget(root.header)
        root.header.deleteLater()
    root.header, parts = _header(k)
    root.header_holder.layout().addWidget(root.header)

    page = root.pages.get(key)
    if page is None:
        page = _settings_page(k) if on_settings else _board_page(k, section)
        root.pages[key] = page
        root.stack.addWidget(page)
    root.stack.setCurrentWidget(page)
    for other_key, other in root.pages.items():         # 编辑布局只对正在看的栏目
        board = getattr(other, "board", None)
        if board is not None:
            board.set_editing(other_key == key and bool(ui.get("editing")))
    if not on_settings:
        _wire(k, parts, page.board)
    _sync_sidebar(k, root)


def _sync_sidebar(k, root):
    """左边栏的选中项、「设置」按钮的高亮跟着现在看的页走（不触发“换栏目”）。"""
    ui = ui_state(k)
    lst = root.section_list
    lst.blockSignals(True)
    if ui.get("page") == "settings":
        lst.setCurrentRow(-1)
        lst.clearSelection()
    else:
        for row in range(lst.count()):
            if lst.item(row).data(QtCore.Qt.ItemDataRole.UserRole) == ui.get("section"):
                lst.setCurrentRow(row)
                break
    lst.blockSignals(False)
    theme.flag(root.settings_btn, "current", ui.get("page") == "settings")


def _go(k, section_id):
    ui = ui_state(k)
    if not model.find_section(k, section_id):
        return
    if ui.get("page") == "board" and ui.get("section") == section_id and _root(k) is not None:
        return
    ui["page"], ui["section"], ui["editing"] = "board", section_id, False
    _show(k)


def _settings(k, tab=None):
    ui = ui_state(k)
    ui["page"], ui["editing"] = "settings", False
    root = _root(k)
    if tab and tab != ui.get("settings_tab") and root is not None and "settings" in root.pages:
        old = root.pages.pop("settings")         # 要直接打开某一页：设置页重做一次
        root.stack.removeWidget(old)
        old.deleteLater()
    if tab:
        ui["settings_tab"] = tab
    _show(k)


def _chat_with(k, agent_id):
    """从「AI 团队」点“和它聊天”：切到第一个放着 AI 聊天方框的栏目，并选中这个主体。"""
    for s in model.cfg(k)["Sections"]:
        for w in s["Widgets"]:
            if model.kind_of(w) == "Chat" and not w.get("ProjectOnly"):      # 只能选某个项目的 AI 的那种不算
                w["AgentId"] = agent_id
                store.save(k)
                k.bus.emit("chat-box-agent", w)     # 那个聊天方框已经做好了的话：马上换成它（见 chat.ChatView）
                _go(k, s["Id"])
                _refresh_items(k)
                return
    dialogs.info(k, "找不到聊天方框", "还没有哪个栏目放了「AI 聊天」方框。请先在某个栏目里点「＋ 添加方框」加一个。")


# ───────────────────────── 左边栏 ─────────────────────────

def _sidebar(k, root):
    ui = ui_state(k)
    side = QtWidgets.QFrame()
    side.setObjectName("Sidebar")
    side.setMinimumWidth(150)
    side.setMaximumWidth(420)
    side.setStyleSheet(f"""
        #Sidebar {{ background:{theme.SIDE}; }}
        #Sidebar QLabel {{ color:#7F8798; background:transparent; }}
        #Sidebar #AppName {{ color:white; font-size:14pt; font-weight:600; }}
        #Sidebar QPushButton {{ background:transparent; border:none; color:#C7CCD8; text-align:left; padding:8px 12px; border-radius:8px; }}
        #Sidebar QPushButton:hover {{ background:#242A38; }}
        #Sidebar QPushButton[current="true"] {{ background:#31406A; color:white; }}
        #SectionList {{ background:transparent; border:none; color:#C7CCD8; outline:none; }}
        #SectionList::item {{ padding:9px 12px; margin:2px 0; border-radius:8px; }}
        #SectionList::item:hover {{ background:#242A38; }}
        #SectionList::item:selected {{ background:#31406A; color:white; }}
    """)
    lay = QtWidgets.QVBoxLayout(side)
    lay.setContentsMargins(10, 18, 10, 12)
    name = QtWidgets.QLabel("Workpanel")
    name.setObjectName("AppName")
    lay.addWidget(name)
    from wp import version
    sub = QtWidgets.QLabel(f"我的 AI 工作台 · {version.VERSION}")
    lay.addWidget(sub)
    lay.addSpacing(12)
    # AI 做完了事、你还没看的：「🔔 N 个新结果」，点开选一个直接打开它的会话（见 wp.ui.notify）
    notify = importlib.import_module("wp.ui.notify")
    lay.addWidget(notify.bell(k, side))
    lay.addSpacing(4)
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel("栏目"))
    row.addStretch(1)
    plus = QtWidgets.QPushButton("＋")
    plus.setObjectName("AddSectionPlus")
    plus.setToolTip("添加一个新栏目")
    plus.clicked.connect(lambda: _add_section(k))
    row.addWidget(plus)
    lay.addLayout(row)

    lst = QtWidgets.QListWidget()
    lst.setObjectName("SectionList")
    lst.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    lst.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
    lst.setToolTip("右键可以重命名、调整顺序或删除；选中后按 Delete 键也能删除")
    for s in model.cfg(k)["Sections"]:
        item = QtWidgets.QListWidgetItem(_item_text(s, k))
        item.setData(QtCore.Qt.ItemDataRole.UserRole, s["Id"])
        lst.addItem(item)
    lst.setMinimumHeight(60)
    root.section_list = lst
    # 只认“选中项变了”这一个信号（以前点一下同时触发两个，界面要重画两遍）；
    # 在设置页时左边栏没有选中项，点哪一行都会触发它
    lst.currentItemChanged.connect(lambda item, _old: item is not None and _go(k, item.data(QtCore.Qt.ItemDataRole.UserRole)))
    lst.customContextMenuRequested.connect(lambda pos: _section_menu(k, lst, lst.itemAt(pos), lst.viewport().mapToGlobal(pos)))
    lay.addWidget(lst, 1)
    QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Delete), lst, context=QtCore.Qt.ShortcutContext.WidgetShortcut,
                    activated=lambda: lst.currentItem() and _delete_section(k, lst.currentItem().data(QtCore.Qt.ItemDataRole.UserRole)))
    add = QtWidgets.QPushButton("＋   添加栏目")
    add.setObjectName("AddSection")
    add.clicked.connect(lambda: _add_section(k))
    lay.addWidget(add)
    line = QtWidgets.QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet("background:#2A3040;")
    lay.addWidget(line)
    settings = QtWidgets.QPushButton("⚙   设置")
    settings.setObjectName("SettingsBtn")
    theme.flag(settings, "current", ui.get("page") == "settings")
    settings.clicked.connect(lambda: _settings(k))
    lay.addWidget(settings)
    root.settings_btn = settings
    return side


UNSEEN_DOT = "  ●"


def _item_text(section, k=None):
    """左边栏一行：图标、名字；这个栏目的聊天方框正显示着有新结果（做完了、你还没看）的 AI 时，后面带「●」。"""
    text = f"{section.get('Icon') or '📁'}  {section.get('Name') or ''}"
    if k is not None and importlib.import_module("wp.ui.notify").section_has_unseen(k, section):
        text += UNSEEN_DOT
    return text


def _refresh_item(k, section):
    """栏目改了名字或图标：只改左边栏那一行的字，不重画界面。"""
    root = _root(k)
    if root is None:
        return
    lst = root.section_list
    for row in range(lst.count()):
        item = lst.item(row)
        if item.data(QtCore.Qt.ItemDataRole.UserRole) == section["Id"]:
            item.setText(_item_text(section, k))
            return


def _refresh_items(k):
    """有新结果的变了、聊天方框换了主体：左边栏每一行后面的「●」跟着变。"""
    if _root(k) is None:
        return
    for s in model.cfg(k)["Sections"]:
        _refresh_item(k, s)


def _section_menu(k, lst, item, at):
    """在栏目上点右键：给这个栏目现做一份菜单（每一项作用在哪个栏目，做菜单时就定好了）。"""
    if item is None:
        return
    sid = item.data(QtCore.Qt.ItemDataRole.UserRole)
    menu = QtWidgets.QMenu(lst)
    menu.setObjectName("SectionMenu")
    menu.addAction("✏ 编辑布局（挪动方框、改大小、删方框）", lambda: _edit_layout(k, sid)).setObjectName("SectionMenuEdit")
    menu.addSeparator()
    menu.addAction("重命名", lambda: _rename(k, sid)).setObjectName("SectionMenuRename")
    menu.addAction("上移", lambda: _move(k, sid, -1)).setObjectName("SectionMenuUp")
    menu.addAction("下移", lambda: _move(k, sid, 1)).setObjectName("SectionMenuDown")
    menu.addSeparator()
    menu.addAction("删除栏目", lambda: _delete_section(k, sid)).setObjectName("SectionMenuDelete")
    menu.popup(at)


def _edit_layout(k, sid):
    """左边栏右键「编辑布局」：翻到那个栏目，直接进入编辑布局。"""
    ui = ui_state(k)
    ui["page"], ui["section"], ui["editing"] = "board", sid, True
    _show(k)


def _rename(k, sid):
    ui = ui_state(k)
    ui["page"], ui["section"], ui["focus_title"] = "board", sid, True
    _show(k)


def _move(k, sid, offset):
    sections = model.cfg(k)["Sections"]
    s = model.find_section(k, sid)
    i = sections.index(s) if s in sections else -1
    j = i + offset
    if i < 0 or j < 0 or j >= len(sections):
        return
    sections.insert(j, sections.pop(i))
    store.save(k)
    k.later(k.rebuild)


def _delete_section(k, sid):
    s = model.find_section(k, sid)
    if s is None:
        return
    if not dialogs.confirm(k, "删除栏目", f"确定删除栏目「{s.get('Name')}」吗？里面所有方框的内容会一起删除，无法恢复。\n\n（AI 主体和它们的会话不受影响。）",
                           danger=True):
        return
    sections = model.cfg(k)["Sections"]
    sections.remove(s)
    ui = ui_state(k)
    if ui.get("section") == sid:
        ui["section"] = sections[0]["Id"] if sections else None
    store.save(k)
    k.later(k.rebuild)


def _add_section(k):
    dlg = QtWidgets.QDialog(k.window)
    dlg.setObjectName("NewSection")
    dlg.setWindowTitle("添加栏目")
    lay = QtWidgets.QVBoxLayout(dlg)
    lay.addWidget(QtWidgets.QLabel("选一种布局（之后还能自己加、删、挪方框）："))
    types = QtWidgets.QListWidget()
    types.setObjectName("TypeList")
    for icon, title, desc, _make in templates.LAYOUTS:
        types.addItem(f"{icon}  {title}　—　{desc}")
    types.setCurrentRow(0)
    lay.addWidget(types, 1)
    lay.addWidget(QtWidgets.QLabel("栏目名称"))
    name = QtWidgets.QLineEdit("新栏目")
    name.setObjectName("NameBox")
    lay.addWidget(name)
    last = ["新栏目"]

    def changed(row):
        title = templates.LAYOUTS[row][1]
        suggested = "新栏目" if title == "空白" else title.replace("式", "")
        if name.text() in (last[0], ""):
            name.setText(suggested)
        last[0] = suggested
    types.currentRowChanged.connect(changed)
    buttons = QtWidgets.QHBoxLayout()
    buttons.addStretch(1)
    ok = QtWidgets.QPushButton("创建")
    ok.setObjectName("OkBtn")
    theme.flag(ok, "primary")
    cancel = QtWidgets.QPushButton("取消")
    buttons.addWidget(cancel)
    buttons.addWidget(ok)
    lay.addLayout(buttons)
    ok.clicked.connect(dlg.accept)
    cancel.clicked.connect(dlg.reject)
    dlg.resize(520, 420)
    if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
        return
    make = templates.LAYOUTS[types.currentRow()][3]
    s = make(name.text().strip() or last[0])
    model.cfg(k)["Sections"].append(s)
    ui = ui_state(k)
    ui["page"], ui["section"], ui["editing"] = "board", s["Id"], not s["Widgets"]
    store.save(k)
    k.later(k.rebuild)


# ───────────────────────── 右边：上面一条 + 内容 ─────────────────────────

def _header(k):
    ui = ui_state(k)
    bar = QtWidgets.QFrame()
    bar.setObjectName("Header")
    bar.setStyleSheet(f"#Header {{ background:white; border-bottom:1px solid {theme.LINE}; }}"
                      "#Header QLineEdit { border:none; background:transparent; }")
    lay = QtWidgets.QHBoxLayout(bar)
    lay.setContentsMargins(20, 10, 20, 10)
    parts = {}
    section = model.find_section(k, ui.get("section"))
    if ui.get("page") == "settings" or section is None:
        title = QtWidgets.QLabel("设置")
        title.setStyleSheet("font-size:14pt; font-weight:600;")
        lay.addWidget(title)
        lay.addStretch(1)
        return bar, parts

    icon = QtWidgets.QLineEdit(section.get("Icon") or "")
    icon.setObjectName("IconBox")
    icon.setFixedWidth(40)
    icon.setToolTip("栏目图标，可改成任意符号")
    icon.setStyleSheet("font-size:14pt;")
    title = QtWidgets.QLineEdit(section.get("Name") or "")
    title.setObjectName("TitleBox")
    title.setToolTip("点击即可修改栏目名称")
    title.setStyleSheet("font-size:14pt; font-weight:600;")

    def rename(text):
        section["Name"] = text
        store.save_soon(k)
        _refresh_item(k, section)       # 左边栏那一行跟着变，不重画界面
        k.bus.emit("section-renamed", section["Id"])

    def reicon(text):
        section["Icon"] = text
        store.save_soon(k)
        _refresh_item(k, section)
    title.textChanged.connect(rename)
    icon.textChanged.connect(reicon)
    lay.addWidget(icon)
    lay.addWidget(title, 1)
    hint = QtWidgets.QLabel("正在编辑布局：拖动方框移动，拖右下角改大小")
    hint.setObjectName("EditHint")
    hint.setStyleSheet(f"color:{theme.ACCENT}; font-size:9pt;")
    lay.addWidget(hint)
    hint.setVisible(bool(ui.get("editing")))        # 先放进布局再显示，不然会单独成一个小窗口闪一下
    add = QtWidgets.QPushButton("＋ 添加方框")
    add.setObjectName("AddBoxBtn")
    add.setToolTip("往这个栏目里加一个新的方框")
    edit = QtWidgets.QPushButton(EDIT_DONE if ui.get("editing") else EDIT_START)
    edit.setObjectName("EditBtn")
    edit.setCheckable(True)
    edit.setChecked(bool(ui.get("editing")))
    edit.setToolTip("编辑这个栏目的布局：拖动方框挪位置，拖右下角改大小，改方框标题，点「删除」去掉方框；"
                    "要加新方框点「＋ 添加方框」。改完点「完成编辑」。左边栏右键栏目也能进入。")
    delete = QtWidgets.QPushButton("删除栏目")
    delete.setObjectName("DeleteBtn")
    theme.flag(delete, "flat")
    lay.addWidget(add)
    lay.addWidget(edit)
    lay.addWidget(delete)
    parts.update(add=add, edit=edit, hint=hint, title=title)
    delete.clicked.connect(lambda: _delete_section(k, section["Id"]))
    if ui.pop("focus_title", False):
        k.later(lambda: (title.setFocus(), title.selectAll()))
    return bar, parts


def _settings_page(k):
    ui = ui_state(k)
    try:
        page = importlib.import_module("wp.ui.settings.page")
    except ModuleNotFoundError as e:
        if not (e.name or "").startswith("wp.ui.settings"):
            raise
        from wp.ui.widgets import placeholder
        widget = placeholder("设置页还在从旧版搬过来。")
    else:
        widget = page.build(k, ui.get("settings_tab"))
    widget.board = None
    return widget


def _board_page(k, section):
    """一个栏目的那一页：可以滚动的方框网格。做一次就留着（换栏目时只是翻过去）。"""
    scroll = QtWidgets.QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    b = boards.Board(k, section)
    scroll.setWidget(b)
    scroll.board = b
    return scroll


def _wire(k, parts, b):
    """把上面一条的「编辑布局」「＋ 添加方框」接到现在这一页的方框网格上。"""
    ui = ui_state(k)

    def toggle(on):
        ui["editing"] = on
        b.set_editing(on)
        parts["edit"].setText(EDIT_DONE if on else EDIT_START)
        parts["hint"].setVisible(on)
        if not on:
            store.save(k)
    parts["edit"].toggled.connect(toggle)

    def add_menu():
        menu = QtWidgets.QMenu(parts["add"])
        menu.setObjectName("AddBoxMenu")
        for kind in model.KINDS:
            act = menu.addAction(f"{model.LABELS[kind]}　—　{model.DESCRIBE[kind]}")
            act.setObjectName("AddBox_" + kind)
            act.triggered.connect(lambda _=False, kind=kind: (b.add(kind), parts["edit"].setChecked(True)))
        menu.popup(parts["add"].mapToGlobal(QtCore.QPoint(0, parts["add"].height())))
    parts["add"].clicked.connect(add_menu)
