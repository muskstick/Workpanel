"""
架构图右边的面板，跟着画布上选中的东西变：
- 选中方框：名称（ArchTitle）、种类（ArchKind）、说明（ArchText）；从代码生成的方框还有代码位置（ArchPath）和「打开文件夹」；
  挂的资料（ArchItems）：加笔记（ArchAddNote）、加文件（ArchAddFile）、加网址（ArchAddUrl）、打开（ArchOpenItem，或者双击）、
  删除（ArchRemoveItem）；选中一份资料，下面可以直接改它的标题（ArchItemTitle）和内容 / 路径 / 网址（ArchItemValue）；
- 选中连线：从哪到哪（ArchLinkEnds）、关系（ArchLinkLabel，可以自己写）、反过来（ArchLinkReverse）、删除（ArchLinkDelete）；
- 什么都没选：资料库（ArchLibrary）：所有方框和挂的资料，按上面的搜索框（ArchSearch）筛；点一条就选中那个方框、画布移过去。

打开文件、网址：测试时设 k.runtime["open_hook"] = 函数(种类, 值)（种类是 "file" / "url" / "folder"），就不会真的打开。
选文件：k.runtime["pick_hook"] = 函数(种类, 标题) -> 路径或 None（见 arch.py 的 pick）。
"""
import os

from PySide6 import QtCore, QtGui, QtWidgets

from wp.ui import dialogs, theme
from wp.ui.widgets import arch_scan

ROLE = QtCore.Qt.ItemDataRole.UserRole
LIBRARY_HINT = ("在上面的搜索框里输入文字，能在方框的名称、说明和挂的资料（标题、笔记内容、文件路径、网址）里找。"
                "点一条就选中那个方框，画布移过去；双击资料直接打开。")
VALUE_LABELS = {"note": "笔记内容", "file": "文件的位置", "url": "网址"}


def open_target(k, kind, value):
    """打开一份资料：文件、文件夹用系统默认的程序，网址用浏览器。测试时交给 k.runtime["open_hook"]。"""
    hook = k.runtime.get("open_hook")
    if hook is not None:
        hook(kind, value)
        return True
    if kind == "url":
        return QtGui.QDesktopServices.openUrl(QtCore.QUrl(value))
    path = os.path.expandvars(os.path.expanduser((value or "").strip().strip('"')))
    if not path or not os.path.exists(path):
        what = "文件夹" if kind == "folder" else "文件"
        dialogs.info(k, "打不开", f"找不到这个{what}：\n{value}\n\n它可能被挪走或删掉了。可以删掉这份资料再重新加。")
        return False
    if kind != "folder" and os.path.isfile(path) and path.lower().endswith(arch_scan.RUNNABLE):
        if not dialogs.confirm(k, "运行程序？", f"这是一个程序或脚本，“打开”它就是运行它：\n{path}\n\n确定要运行吗？", ok="运行", danger=True):
            return False
    if hasattr(os, "startfile"):
        os.startfile(path)          # noqa: S606 —— 用户自己挂上的文件，用它的默认程序打开
        return True
    return QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))


def breakable(path):
    """长路径里在 \\ 和 / 后面放一个看不见的断行点：自动换行的标签才折得开，不会把右边的面板撑宽。"""
    return (path or "").replace("\\", "\\​").replace("/", "/​")


def _label(text, field=True):
    lab = QtWidgets.QLabel(text)
    lab.setProperty("field" if field else "sub", "true")
    lab.setWordWrap(True)
    return lab


def _button(text, name, tip=None, flat=False):
    b = QtWidgets.QPushButton(text)
    b.setObjectName(name)
    if tip:
        b.setToolTip(tip)
    if flat:
        theme.flag(b, "flat")
    return b


class ArchPanel(QtWidgets.QFrame):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.k = view.k
        self.loading = False
        self.setObjectName("ArchPanel")
        self.setMinimumWidth(220)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self._library_page())
        self.stack.addWidget(self._node_page())
        self.stack.addWidget(self._link_page())
        lay.addWidget(self.stack)

    # ───────────────────────── 资料库 ─────────────────────────

    def _library_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        head = QtWidgets.QLabel("资料库")
        head.setStyleSheet("font-weight:600;")
        lay.addWidget(head)
        self.lib_count = _label("", field=False)
        self.lib_count.setObjectName("ArchLibraryCount")
        lay.addWidget(self.lib_count)
        self.library = QtWidgets.QListWidget()
        self.library.setObjectName("ArchLibrary")
        self.library.setAccessibleName("资料库")
        self.library.setWordWrap(True)
        self.library.itemClicked.connect(self._library_clicked)
        self.library.itemActivated.connect(self._library_clicked)
        self.library.itemDoubleClicked.connect(self._library_double)
        lay.addWidget(self.library, 1)
        hint = _label(LIBRARY_HINT, field=False)
        lay.addWidget(hint)
        return page

    def refresh_library(self):
        a = self.view.arch
        query = self.view.st.get("Search") or ""
        hits = arch_scan.search(a, query)
        self.library.clear()
        items_total = 0
        for n, items, node_hit in hits:
            line = "▣ " + (n.get("Title") or "（没有名称）") + "　" + (n.get("Kind") or "")
            if n.get("Items"):
                line += f"　📎{len(n['Items'])}"
            if query and node_hit and (n.get("Text") or "") and any(w in (n.get("Text") or "").lower() for w in query.lower().split()):
                line += "\n　" + arch_scan.snippet(n.get("Text"), query)
            row = QtWidgets.QListWidgetItem(line)
            row.setData(ROLE, {"node": n["Id"], "item": ""})
            f = row.font()
            f.setBold(True)
            row.setFont(f)
            row.setToolTip("点一下选中这个方框" + (f"\n代码位置：{n['Path']}" if n.get("Path") else ""))
            self.library.addItem(row)
            for it in items:
                items_total += 1
                text = "　　" + arch_scan.item_label(it)
                if query and it.get("Type") != "file":
                    text += "\n　　　" + arch_scan.snippet(it.get("Value"), query, 34)
                elif it.get("Type") == "file":
                    text += "\n　　　" + breakable(it.get("Value") or "")
                sub = QtWidgets.QListWidgetItem(text)
                sub.setData(ROLE, {"node": n["Id"], "item": it["Id"]})
                sub.setToolTip("点一下选中它所在的方框；双击打开")
                self.library.addItem(sub)
        nodes = len(a["Nodes"])
        if not nodes:
            self.lib_count.setText("图还是空的：双击画布加一个方框，或者点上面的「从代码生成…」。")
        elif query:
            self.lib_count.setText(f"找“{query}”：{len(hits)} 个方框、{items_total} 份资料对得上。" if hits else f"没找到“{query}”。")
        else:
            self.lib_count.setText(f"{nodes} 个方框，挂了 {sum(len(n.get('Items') or []) for n in a['Nodes'])} 份资料。")

    def library_rows(self):
        """资料库里现在列出的每一行：[(方框编号, 资料编号或 "", 文字)]（测试用）。"""
        out = []
        for i in range(self.library.count()):
            row = self.library.item(i)
            d = row.data(ROLE) or {}
            out.append((d.get("node"), d.get("item"), row.text()))
        return out

    def _library_clicked(self, row):
        d = row.data(ROLE) or {}
        if d.get("node"):
            self.view.jump(d["node"], d.get("item") or "")

    def _library_double(self, row):
        d = row.data(ROLE) or {}
        n = self.view.node(d.get("node"))
        it = arch_scan.find_item(n, d.get("item"))
        if it is not None:
            self.view.jump(n["Id"], it["Id"])
            self.open_item(it)

    # ───────────────────────── 方框 ─────────────────────────

    def _node_page(self):
        page = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        top = QtWidgets.QHBoxLayout()
        self.back_btn = _button("← 资料库", "ArchBackToLibrary", "不选这个方框，回到资料库", flat=True)
        self.back_btn.clicked.connect(lambda: self.view.select(None))
        top.addWidget(self.back_btn)
        top.addStretch(1)
        outer.addLayout(top)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(3)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        lay.addWidget(_label("名称"))
        self.title = QtWidgets.QLineEdit()
        self.title.setObjectName("ArchTitle")
        self.title.setAccessibleName("方框的名称")
        self.title.textEdited.connect(self._title_edited)
        lay.addWidget(self.title)
        lay.addWidget(_label("种类"))
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName("ArchKind")
        self.kind.setAccessibleName("方框的种类")
        self.kind.addItems(arch_scan.KINDS)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        lay.addWidget(self.kind)
        lay.addWidget(_label("说明"))
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setObjectName("ArchText")
        self.text.setAccessibleName("方框的说明")
        self.text.setPlaceholderText("这一块是做什么的、要注意什么……")
        self.text.setMinimumHeight(70)
        self.text.setMaximumHeight(140)
        self.text.textChanged.connect(self._text_changed)
        lay.addWidget(self.text)

        self.path_box = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(self.path_box)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(2)
        pl.addWidget(_label("代码位置（从代码生成的）"))
        row = QtWidgets.QHBoxLayout()
        self.path = QtWidgets.QLabel()
        self.path.setObjectName("ArchPath")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.path, 1)
        self.open_path_btn = _button("打开文件夹", "ArchOpenPath", "用资源管理器打开这一块代码所在的文件夹")
        self.open_path_btn.clicked.connect(lambda: self.view.open_path(self._node_id()))
        row.addWidget(self.open_path_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        pl.addLayout(row)
        lay.addWidget(self.path_box)

        self.items_label = _label("资料")
        lay.addWidget(self.items_label)
        self.items = QtWidgets.QListWidget()
        self.items.setObjectName("ArchItems")
        self.items.setAccessibleName("挂在这个方框上的资料")
        self.items.setMinimumHeight(90)
        self.items.setMaximumHeight(170)
        self.items.itemSelectionChanged.connect(self._item_picked)
        self.items.itemDoubleClicked.connect(lambda _row: self.open_item())
        lay.addWidget(self.items)
        adds = QtWidgets.QHBoxLayout()
        adds.setSpacing(4)
        self.add_note_btn = _button("加笔记", "ArchAddNote", "写一段笔记挂在这个方框上")
        self.add_file_btn = _button("加文件", "ArchAddFile", "挂一个本机文件（只记下位置，文件本身不动）")
        self.add_url_btn = _button("加网址", "ArchAddUrl", "挂一个网址（文档、接口说明、需求单……）")
        self.add_note_btn.clicked.connect(lambda: self.add_note())
        self.add_file_btn.clicked.connect(lambda: self.add_file())
        self.add_url_btn.clicked.connect(lambda: self.add_url())
        for b in (self.add_note_btn, self.add_file_btn, self.add_url_btn):
            adds.addWidget(b)
        lay.addLayout(adds)
        ops = QtWidgets.QHBoxLayout()
        ops.setSpacing(4)
        self.open_item_btn = _button("打开", "ArchOpenItem", "文件用默认程序打开，网址用浏览器打开（双击也可以）")
        self.remove_item_btn = _button("删除", "ArchRemoveItem", "从这个方框上拿掉这份资料（文件本身不会删）")
        theme.flag(self.remove_item_btn, "danger")
        self.open_item_btn.clicked.connect(lambda: self.open_item())
        self.remove_item_btn.clicked.connect(lambda: self.remove_item())
        ops.addWidget(self.open_item_btn)
        ops.addWidget(self.remove_item_btn)
        ops.addStretch(1)
        lay.addLayout(ops)

        self.item_box = QtWidgets.QWidget()
        il = QtWidgets.QVBoxLayout(self.item_box)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(3)
        il.addWidget(_label("资料的标题"))
        self.item_title = QtWidgets.QLineEdit()
        self.item_title.setObjectName("ArchItemTitle")
        self.item_title.textEdited.connect(self._item_title_edited)
        il.addWidget(self.item_title)
        self.item_value_label = _label("内容")
        il.addWidget(self.item_value_label)
        self.item_value = QtWidgets.QPlainTextEdit()
        self.item_value.setObjectName("ArchItemValue")
        self.item_value.setMinimumHeight(60)
        self.item_value.setMaximumHeight(160)
        self.item_value.textChanged.connect(self._item_value_changed)
        il.addWidget(self.item_value)
        lay.addWidget(self.item_box)
        lay.addStretch(1)
        return page

    def _node_id(self):
        sel = self.view.selection()
        return sel[1] if sel and sel[0] == "node" else None

    def _node(self, node_id=None):
        return self.view.node(node_id or self._node_id())

    def show_selection(self):
        sel = self.view.selection()
        self.loading = True
        try:
            if sel is None:
                self.stack.setCurrentIndex(0)
                self.refresh_library()
            elif sel[0] == "node":
                self.stack.setCurrentIndex(1)
                self._fill_node(self.view.node(sel[1]))
            else:
                self.stack.setCurrentIndex(2)
                self._fill_link(self.view.link(sel[1]))
        finally:
            self.loading = False

    def _fill_node(self, n):
        if n is None:
            return
        self.title.setText(n.get("Title") or "")
        kind = n.get("Kind") or "模块"
        if self.kind.findText(kind) < 0:
            self.kind.clear()
            self.kind.addItems(arch_scan.KINDS + [kind])
        elif self.kind.count() != len(arch_scan.KINDS):
            self.kind.clear()
            self.kind.addItems(arch_scan.KINDS)
        self.kind.setCurrentIndex(self.kind.findText(kind))
        if self.text.toPlainText() != (n.get("Text") or ""):
            self.text.setPlainText(n.get("Text") or "")
        auto = bool(n.get("Auto") and n.get("Path"))
        self.path_box.setVisible(auto)
        if auto:
            folder = self.view.arch["Source"].get("Folder") or ""
            self.path.setText(breakable(n["Path"]) + (f"\n（在 {breakable(folder)} 里）" if folder else ""))
            self.path.setToolTip(os.path.join(folder, n["Path"]) if folder else n["Path"])
        self.refresh_items(self.view.st.get("Item") or "")

    def refresh_items(self, select_id=""):
        n = self._node()
        was = self.loading
        self.loading = True
        try:
            self.items.clear()
            for it in (n or {}).get("Items", []):
                row = QtWidgets.QListWidgetItem(arch_scan.item_label(it))
                row.setData(ROLE, it["Id"])
                row.setToolTip((it.get("Value") or "")[:400])
                self.items.addItem(row)
            count = len((n or {}).get("Items", []))
            self.items_label.setText(f"资料（{count}）" if count else "资料（还没有：可以挂笔记、文件、网址）")
            target = None
            for i in range(self.items.count()):
                if self.items.item(i).data(ROLE) == select_id:
                    target = i
            if target is not None:
                self.items.setCurrentRow(target)
        finally:
            self.loading = was
        self._item_picked()

    def _item(self):
        row = self.items.currentItem()
        if row is None or not row.isSelected():
            return None
        return arch_scan.find_item(self._node(), row.data(ROLE))

    def _item_picked(self):
        it = self._item()
        if self.stack.currentIndex() == 1:
            self.view.st["Item"] = it["Id"] if it else ""
        was = self.loading
        self.loading = True
        try:
            self.item_box.setVisible(it is not None)
            self.open_item_btn.setEnabled(it is not None)
            self.remove_item_btn.setEnabled(it is not None)
            if it is not None:
                self.item_title.setText(it.get("Title") or "")
                self.item_value_label.setText(VALUE_LABELS.get(it.get("Type"), "内容"))
                if self.item_value.toPlainText() != (it.get("Value") or ""):
                    self.item_value.setPlainText(it.get("Value") or "")
                self.item_value.setPlaceholderText({"note": "写点什么……", "file": r"比如 C:\docs\设计说明.pdf",
                                                    "url": "比如 https://example.com/docs"}.get(it.get("Type"), ""))
        finally:
            self.loading = was

    def focus_title(self):
        self.title.setFocus()
        self.title.selectAll()

    def focus_label(self):
        self.label.setFocus()
        self.label.lineEdit().selectAll()

    def _title_edited(self, text):
        n = self._node()
        if n is not None:
            n["Title"] = text
            self.view.node_edited(n["Id"])

    def _kind_changed(self, _i):
        n = self._node()
        if self.loading or n is None:
            return
        n["Kind"] = self.kind.currentText()
        self.view.node_edited(n["Id"])

    def _text_changed(self):
        n = self._node()
        if self.loading or n is None:
            return
        n["Text"] = self.text.toPlainText()
        self.view.node_edited(n["Id"])

    def _item_title_edited(self, text):
        it = self._item()
        if it is None:
            return
        it["Title"] = text
        row = self.items.currentItem()
        if row is not None:
            row.setText(arch_scan.item_label(it))
        self.view.data_edited()

    def _item_value_changed(self):
        it = self._item()
        if self.loading or it is None:
            return
        it["Value"] = self.item_value.toPlainText()
        row = self.items.currentItem()
        if row is not None:
            row.setToolTip(it["Value"][:400])
        self.view.data_edited()

    # ───────────── 加、开、删资料 ─────────────

    def _target(self, node_id):
        n = self._node(node_id)
        if n is None:
            self.view.set_tip("先在画布上选中一个方框，再给它挂资料。")
        return n

    def _attach(self, n, item):
        n.setdefault("Items", []).append(item)
        self.view.items_changed(n["Id"], item["Id"])
        self.view.set_tip(f"给「{n.get('Title')}」挂上了{arch_scan.ITEM_TYPES[item['Type']]}「{item['Title']}」。")
        return item

    def add_note(self, node_id=None):
        n = self._target(node_id)
        if n is None:
            return None
        text = dialogs.text_input(self.k, "加笔记", f"给「{n.get('Title')}」写一段笔记（第一行会当成标题）：", "", multiline=True)
        if text is None or not text.strip():
            return None
        return self._attach(n, arch_scan.new_item("note", arch_scan.item_title("note", text.strip()), text))

    def add_file(self, node_id=None):
        n = self._target(node_id)
        if n is None:
            return None
        path = self.view.pick("file", f"选一个文件挂到「{n.get('Title')}」上")
        if not path:
            return None
        path = os.path.normpath(path)
        return self._attach(n, arch_scan.new_item("file", arch_scan.item_title("file", path), path))

    def add_url(self, node_id=None):
        n = self._target(node_id)
        if n is None:
            return None
        text = dialogs.text_input(self.k, "加网址", f"给「{n.get('Title')}」挂一个网址（比如 https://example.com/docs）：", "https://",
                                  validate=lambda v: None if arch_scan.normalize_url(v) else
                                  "这不像一个网址：要以 http:// 或 https:// 开头，中间不能有空格。")
        url = arch_scan.normalize_url(text)
        if url is None:
            return None
        return self._attach(n, arch_scan.new_item("url", arch_scan.item_title("url", url), url))

    def open_item(self, it=None):
        it = it or self._item()
        if it is None:
            return False
        if it.get("Type") == "note":
            self.item_value.setFocus()
            return True
        return open_target(self.k, it.get("Type"), it.get("Value"))

    def remove_item(self):
        n, it = self._node(), self._item()
        if n is None or it is None:
            return False
        extra = "（只是从这里拿掉，文件本身不会删。）" if it.get("Type") == "file" else ""
        if not dialogs.confirm(self.k, "删除资料", f"从「{n.get('Title')}」上删除{arch_scan.ITEM_TYPES[it['Type']]}「{it.get('Title')}」吗？{extra}",
                               ok="删除", danger=True):
            return False
        n["Items"] = [x for x in n.get("Items", []) if x.get("Id") != it["Id"]]
        self.view.items_changed(n["Id"], "")
        self.view.set_tip(f"已从「{n.get('Title')}」上删除「{it.get('Title')}」。")
        return True

    # ───────────────────────── 连线 ─────────────────────────

    def _link_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        top = QtWidgets.QHBoxLayout()
        back = _button("← 资料库", "ArchLinkBack", "不选这条连线，回到资料库", flat=True)
        back.clicked.connect(lambda: self.view.select(None))
        top.addWidget(back)
        top.addStretch(1)
        lay.addLayout(top)
        lay.addWidget(_label("连线"))
        self.ends = QtWidgets.QLabel()
        self.ends.setObjectName("ArchLinkEnds")
        self.ends.setWordWrap(True)
        self.ends.setStyleSheet("font-weight:600;")
        lay.addWidget(self.ends)
        lay.addWidget(_label("关系（可以自己写）"))
        self.label = QtWidgets.QComboBox()
        self.label.setObjectName("ArchLinkLabel")
        self.label.setAccessibleName("连线的关系")
        self.label.setEditable(True)
        self.label.setInsertPolicy(QtWidgets.QComboBox.InsertPolicy.NoInsert)
        self.label.addItems(arch_scan.LABELS)
        self.label.editTextChanged.connect(self._label_edited)
        lay.addWidget(self.label)
        self.link_info = _label("", field=False)
        self.link_info.setObjectName("ArchLinkInfo")
        lay.addWidget(self.link_info)
        row = QtWidgets.QHBoxLayout()
        self.reverse_btn = _button("反过来", "ArchLinkReverse", "箭头换个方向")
        self.reverse_btn.clicked.connect(lambda: self.view.reverse_link(self._link_id()))
        self.delete_link_btn = _button("删除连线", "ArchLinkDelete")
        theme.flag(self.delete_link_btn, "danger")
        self.delete_link_btn.clicked.connect(lambda: self.view.delete_link(self._link_id()))
        row.addWidget(self.reverse_btn)
        row.addWidget(self.delete_link_btn)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        return page

    def _link_id(self):
        sel = self.view.selection()
        return sel[1] if sel and sel[0] == "link" else None

    def _fill_link(self, l):
        if l is None:
            return
        a, b = self.view.node(l["From"]) or {}, self.view.node(l["To"]) or {}
        self.ends.setText(f"{a.get('Title') or '（没有名称）'}  →  {b.get('Title') or '（没有名称）'}")
        if self.label.currentText() != (l.get("Label") or ""):
            self.label.setEditText(l.get("Label") or "")
        if l.get("Auto"):
            self.link_info.setText(f"从代码生成的：代码里有 {l.get('Count') or 0} 处引用。重新扫描时会更新这个数（关系的文字不会被改掉）。")
        else:
            self.link_info.setText("你画的连线：重新扫描代码不会动它。")

    def _label_edited(self, text):
        l = self.view.link(self._link_id())
        if self.loading or l is None:
            return
        l["Label"] = text.strip()
        self.view.link_edited(l["Id"])
