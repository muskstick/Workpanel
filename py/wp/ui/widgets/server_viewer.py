"""
「服务器」方框右边的查看区（和 C# 版 Views/ServerWidget.Viewer.cs 一样）：点了哪个文件，就在这里显示它。

- 文字文件：按语言上色、行号、语法检查（用 wp.ui.code_view.CodeView；那一块还没搬过来时用普通的文字框）；
  只读了开头的大文件、编码拿不准的文件只给看、不给改，免得把文件存坏。
- 图片：比查看区大就缩小到刚好放下，比查看区小就按原样大小显示。
- 用户点“编辑”自己改：保存前（查出语法错误、打开后服务器上的文件被改过）先问一声；写之前原文件先备份到本机；
  写回时沿用原来的编码、BOM 和换行方式。

这里的函数第一个参数 w 是「服务器」方框（server.ServerBox）。
"""
from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model
from wp.servers import link, types
from wp.ui import dialogs, theme

TEXT_LIMIT = 1024 * 1024            # 文字文件最多显示开头这么多
IMAGE_LIMIT = 20 * 1024 * 1024      # 图片超过这个大小就不显示


def init_state(w):
    w.opened = None         # 查看区里现在打开的文件（link.read 的结果）
    w.encoding = None       # 这份文字是按什么编码读出来的；None = 只能看不能改（编码拿不准）
    w.has_bom = False
    w.crlf = False
    w.editing = False
    w.saving = False        # 正在保存到服务器：这期间不让换文件、换服务器
    w.original = ""
    w.saving_path = None
    w.viewing = ""          # 查看区现在显示（或正在读）的是哪个路径；空 = 没开着文件
    w.view_token = 0
    w.pane = "note"
    w.rich_editor = False


class _Picture(QtWidgets.QLabel):
    """显示图片：比地方大就等比缩小到刚好放下，比地方小就按原样大小。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("ViewImage")
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(1, 1)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored)
        self.picture = None

    def set_picture(self, pixmap):
        self.picture = pixmap
        self._fit()

    def _fit(self):
        p = self.picture
        if p is None or p.isNull():
            self.clear()
            return
        room = self.size() - QtCore.QSize(24, 24)
        if p.width() > room.width() or p.height() > room.height():
            p = p.scaled(max(1, room.width()), max(1, room.height()), QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                         QtCore.Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(p)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit()


def _make_editor(w):
    """有代码查看控件（wp.ui.code_view）就用它，没有就用普通的文字框。"""
    try:
        from wp.ui import code_view
        editor = code_view.CodeView(w.k, read_only=True)
        editor.setObjectName("ViewCode")
        w.rich_editor = True
        return editor
    except ImportError:
        pass
    except Exception:
        w.k.report(None, "代码查看区（先用普通的文字框）")
    editor = QtWidgets.QPlainTextEdit()
    editor.setObjectName("ViewText")
    editor.setReadOnly(True)
    ce = model.cfg(w.k).get("CodeEditor") or {}
    editor.setFont(QtGui.QFont(theme.MONO, max(6, int(ce.get("FontSize") or 13) - 3)))
    editor.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.WidgetWidth if ce.get("WordWrap")
                           else QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
    editor.setStyleSheet("QPlainTextEdit { border:none; border-radius:0; }")
    w.rich_editor = False
    return editor


def build(w):
    panel = QtWidgets.QFrame()
    panel.setObjectName("SrvViewer")
    panel.setMinimumWidth(200)
    panel.setStyleSheet(f"#SrvViewer {{ background:white; border:1px solid {theme.LINE}; border-radius:8px; }}")
    lay = QtWidgets.QVBoxLayout(panel)
    lay.setContentsMargins(1, 1, 1, 1)
    lay.setSpacing(0)

    head = QtWidgets.QHBoxLayout()
    head.setContentsMargins(12, 8, 8, 6)
    texts = QtWidgets.QVBoxLayout()
    texts.setSpacing(2)
    w.path_label = QtWidgets.QLabel("")
    w.path_label.setObjectName("ViewPath")
    w.path_label.setStyleSheet(f"font-family:{theme.MONO}, '{theme.FONT}'; font-weight:600;")
    w.path_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
    texts.addWidget(w.path_label)
    w.info_label = QtWidgets.QLabel("")
    w.info_label.setObjectName("ViewInfo")
    w.info_label.setStyleSheet(f"color:{theme.SUB}; font-size:8pt;")
    w.info_label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
    texts.addWidget(w.info_label)
    head.addLayout(texts, 1)

    # 代码查看控件在：先做出来（决定要不要语言下拉框和「配色」按钮），下面再放进查看区
    w.editor = _make_editor(w)
    w.lang_box = None
    if w.rich_editor:
        from wp.code import languages
        w.lang_box = QtWidgets.QComboBox()
        w.lang_box.setObjectName("ViewLangBox")
        w.lang_box.setToolTip("按哪种语言上色、检查语法（按文件名自动认，认错了可以在这里换）")
        for lang in languages.ALL:
            w.lang_box.addItem(lang["name"], lang["id"])
        w.lang_box.setMaximumWidth(170)
        w.lang_box.hide()

        def pick_language(_index):
            if not w.lang_syncing:
                w.editor.set_language(w.lang_box.currentData())
        w.lang_syncing = False
        w.lang_box.currentIndexChanged.connect(pick_language)
        head.addWidget(w.lang_box)

    def button(name, text, tip, act, kind="flat"):
        b = QtWidgets.QPushButton(text)
        b.setObjectName(name)
        if tip:
            b.setToolTip(tip)
        theme.flag(b, kind)
        b.clicked.connect(act)
        b.hide()
        head.addWidget(b)
        return b
    w.edit_btn = button("ViewEditBtn", "编辑", "自己动手改这个文件。保存时原文件会先备份到这台电脑上", lambda: edit(w))
    w.save_btn = button("ViewSaveBtn", "保存到服务器", "把改好的内容写回服务器（也可以按 Ctrl+S）。写之前原文件会先备份到这台电脑上",
                        lambda: save(w), kind="primary")
    w.cancel_btn = button("ViewCancelBtn", "取消", "", lambda: cancel(w))
    w.reload_btn = button("ViewReloadBtn", "重新读取", "", lambda: reload(w))
    w.colors_btn = None
    if w.rich_editor:
        from wp.ui import code_colors
        w.colors_btn = button("ViewColorsBtn", "配色", "代码查看区的配色、字号、行号、自动换行、语法检查",
                              lambda: code_colors.open_dialog(w.k))
    lay.addLayout(head)
    line = QtWidgets.QFrame()
    line.setFixedHeight(1)
    line.setStyleSheet(f"background:{theme.LINE};")
    lay.addWidget(line)

    w.view_stack = QtWidgets.QStackedWidget()
    w.note_label = QtWidgets.QLabel("在左边的文件树里点一个文件，这里会显示它的内容。")
    w.note_label.setObjectName("ViewNote")
    w.note_label.setWordWrap(True)
    w.note_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    w.note_label.setStyleSheet(f"color:{theme.SUB}; margin:24px;")
    w.view_stack.addWidget(w.note_label)
    w.code_host = QtWidgets.QWidget()
    w.code_host.setObjectName("ViewCodeHost")
    hl = QtWidgets.QVBoxLayout(w.code_host)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.addWidget(w.editor)
    w.view_stack.addWidget(w.code_host)
    w.image_host = QtWidgets.QWidget()
    w.image_host.setObjectName("ViewImageHost")
    w.image_host.setStyleSheet(f"#ViewImageHost {{ background:{theme.SOFT}; }}")
    il = QtWidgets.QVBoxLayout(w.image_host)
    il.setContentsMargins(0, 0, 0, 0)
    w.image = _Picture()
    il.addWidget(w.image)
    w.view_stack.addWidget(w.image_host)
    lay.addWidget(w.view_stack, 1)

    # 正在编辑时 Ctrl+S 就是“保存到服务器”
    QtGui.QShortcut(QtGui.QKeySequence(QtGui.QKeySequence.StandardKey.Save), w.code_host,
                    context=QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut,
                    activated=lambda: save(w) if w.editing and w.save_btn.isEnabled() else None)
    return panel


# ───────────────────────── 文字框（代码查看控件或普通文字框） ─────────────────────────

def _set_text(w, text, file_name=""):
    if w.rich_editor:
        w.editor.set_text(text, file_name)
        if w.lang_box is not None:          # 下拉框跟着自动认出来的语言走（不当成用户换的）
            w.lang_syncing = True
            i = w.lang_box.findData(w.editor.language()["id"])
            if i >= 0:
                w.lang_box.setCurrentIndex(i)
            w.lang_syncing = False
    else:
        w.editor.setPlainText(text)


def get_text(w) -> str:
    if w.rich_editor:
        return w.editor.text()
    # toPlainText 会把不换行空格换成普通空格，存回去就和原文件对不上了：取原样的文字
    return w.editor.document().toRawText().replace(" ", "\n").replace(" ", "\n")


def _set_read_only(w, on):
    if w.rich_editor:
        w.editor.set_read_only(on)
    else:
        w.editor.setReadOnly(on)


def _issues(w):
    if not w.rich_editor:
        return []
    try:
        return list(w.editor.issues() or [])
    except Exception:
        w.k.report(None, "语法检查")
        return []


def _issues_of(w, text):
    """保存之前：查要存的这一份文字。没有代码查看控件时不查。"""
    if not w.rich_editor:
        return []
    try:
        if hasattr(w.editor, "check_now"):
            return list((w.editor.check_now(text) or {}).get("issues") or [])
        return list(w.editor.issues() or [])
    except Exception:
        w.k.report(None, "语法检查")
        return []


def _describe(issue) -> str:
    """“第 3 行，第 5 列：说明”。"""
    try:
        from wp.code import issues
        return issues.describe(issue)
    except Exception:
        return str(issue.get("message") if isinstance(issue, dict) else issue)


def _issue_sure(issue) -> bool:
    if isinstance(issue, dict):
        return bool(issue.get("Sure", issue.get("sure", True)))
    return bool(getattr(issue, "sure", getattr(issue, "Sure", True)))


# ───────────────────────── 显示 ─────────────────────────

def show(w, pane):
    w.pane = pane
    w.view_stack.setCurrentWidget({"note": w.note_label, "text": w.code_host, "image": w.image_host}[pane])
    if pane != "image":
        w.image.set_picture(None)
    if pane != "text":
        _set_text(w, "", "")
    buttons(w)


def buttons(w):
    text = w.pane == "text"
    f = w.opened
    w.edit_btn.setVisible(text and not w.editing and f is not None and not f["truncated"] and w.encoding is not None)
    w.save_btn.setVisible(w.editing)
    w.cancel_btn.setVisible(w.editing)
    w.reload_btn.setVisible(f is not None and not w.editing)
    if w.lang_box is not None:
        w.lang_box.setVisible(text)
    if w.colors_btn is not None:
        w.colors_btn.setVisible(text)
    _set_read_only(w, not w.editing)


def info(w, text):
    w.info_label.setText(text or "")
    w.info_label.setToolTip(text or "")


def note(w, text):
    w.note_label.setText(text or "")
    show(w, "note")


def close_file(w, text):
    w.view_token += 1
    w.opened = None
    w.viewing = ""
    w.editing = False
    # 查看区关掉了：AI 不该再被告知“用户正开着这个文件”
    view = link.viewing(w.k)
    if w.server is not None and view.get("ServerId") == w.server["Id"] and view.get("File"):
        link.watching(w.k, view["ServerId"], view.get("Folder"), "", owner=w.gone["token"])
    w.path_label.setText("")
    w.path_label.setToolTip("")
    info(w, "")
    note(w, text)


def unsaved(w) -> bool:
    return w.editing and get_text(w) != w.original


def about(f) -> str:
    return f"{types.byte_text(f['size'])} · 修改于 {types.when(f['modified'])}"


def open_file(w, path, ask, then=None):
    """打开一个文件显示出来。ask：正改着别的文件、还没保存时，先问一声。then()：显示出来以后调用。"""
    from wp.ui.widgets import server_tree
    if w.server is None:
        return
    if w.saving:
        info(w, "正在保存到服务器，保存完再打开别的文件")
        return
    if ask and unsaved(w) and not dialogs.confirm(
            w.k, "还没保存", f"「{types.name_of(w.opened['path'])}」还有没保存的修改。\n\n放弃这些修改，打开另一个文件吗？"):
        return
    k, target = w.k, w.server
    w.view_token += 1
    token = w.view_token
    w.editing = False
    w.opened = None
    w.viewing = path
    w.path_label.setText(path)
    w.path_label.setToolTip(path)
    info(w, "正在读取…")
    note(w, "")
    image = server_tree.is_image(path)

    def done(f):
        if token != w.view_token:
            return          # 这期间用户又点了别的文件
        w.opened = f
        w.watch(target, types.parent(path), path)
        if image:
            show_image(w, f)
        else:
            show_text(w, f)
        if then is not None:
            then()

    def fail(ex):
        if token != w.view_token:
            return
        info(w, "")
        note(w, "打不开这个文件：" + str(ex))
    w.bg(lambda: link.get(k, target).read(path, IMAGE_LIMIT if image else TEXT_LIMIT), done, fail)


def show_image(w, f):
    if f["truncated"]:
        info(w, about(f))
        note(w, f"这张图片有 {types.byte_text(f['size'])}，超过了 {types.byte_text(IMAGE_LIMIT)}，没有显示。")
        return
    picture = QtGui.QImage.fromData(f["data"])
    if picture.isNull():
        info(w, about(f))
        note(w, "这个图片文件显示不了（可能已经损坏，或者不是常见的图片格式）。")
        return
    show(w, "image")
    w.image.set_picture(QtGui.QPixmap.fromImage(picture))
    info(w, f"{picture.width()} × {picture.height()} 像素 · {about(f)}")


def show_text(w, f):
    decoded = types.decode(f["data"], f["truncated"])
    if decoded is None:
        info(w, about(f))
        note(w, "这不是文字文件（是程序、压缩包之类的二进制文件），这里显示不了它的内容。")
        return
    text = decoded["text"]
    w.encoding = decoded["encoding"] if decoded["exact"] else None      # 编码拿不准的只给看、不给改，免得把文件存坏
    w.has_bom = decoded["bom"]
    w.crlf = "\r\n" in text
    if w.rich_editor and hasattr(w.editor, "set_partial"):
        w.editor.set_partial(f["truncated"])        # 只读了开头的大文件：不检查语法（截断的地方会被当成错）
    w.pane = "text"
    _set_text(w, text.replace("\r\n", "\n"), types.name_of(f["path"]))
    w.original = get_text(w)
    info(w, about(f) + " · " + decoded["label"] +
         (f" · 文件太大，只显示了开头 {types.byte_text(TEXT_LIMIT)}，不能在这里编辑" if f["truncated"]
          else "" if decoded["exact"] else " · 编码拿不准，只能查看"))
    show(w, "text")
    if not w.rich_editor:
        w.editor.moveCursor(QtGui.QTextCursor.MoveOperation.Start)
    elif hasattr(w.editor, "scroll_to_top"):
        w.editor.scroll_to_top()


def edit(w):
    if w.opened is None or w.encoding is None:
        return
    w.editing = True
    w.original = get_text(w)
    buttons(w)
    w.editor.setFocus()


def cancel(w):
    w.editing = False
    _set_text(w, w.original, types.name_of(w.opened["path"]) if w.opened else "")
    buttons(w)


def reload(w):
    if w.opened is not None:
        open_file(w, w.opened["path"], ask=False)


def _finish(w):
    w.saving = False
    w.save_btn.setEnabled(True)
    w.cancel_btn.setEnabled(True)
    buttons(w)          # 没存成：接着编辑；存好了：已经在重新读取，只能看


def save(w):
    from wp.ui.widgets import server_tree
    if not w.editing or w.saving or w.opened is None or w.encoding is None or w.server is None:
        return
    k, target, f = w.k, w.server, w.opened
    path = f["path"]
    name = types.name_of(path)
    # 存的就是这一刻的内容和编码：后面要等网络，这期间不管界面上发生什么，都不会把别的东西写上去
    text = get_text(w)
    enc, bom, keep_crlf = w.encoding, w.has_bom, w.crlf
    w.saving = True
    w.save_btn.setEnabled(False)
    w.cancel_btn.setEnabled(False)
    _set_read_only(w, True)         # 保存的时候不能再改（改了也存不上，保存完重新读取时还会丢掉）

    # 查出语法错误：先问一声（改坏的配置文件存上去，服务可能就起不来了）
    ce = model.cfg(k).get("CodeEditor") or {}
    if ce.get("CheckSyntax", True) and ce.get("AskBeforeSaveWithErrors", True):
        # 查的是要存的这一份（和 C# 版一样），不是界面上刚才显示的结果
        found = _issues_of(w, text)
        if found:
            sure = any(_issue_sure(x) for x in found)
            if not dialogs.confirm(
                    k, "保存之前检查了一下",
                    f"「{name}」{'有语法错误' if sure else '可能有语法错误'}：\n\n{_describe(found[0])}" +
                    (f"\n（一共 {len(found)} 处）" if len(found) > 1 else "") +
                    "\n\n仍然保存到服务器吗？（保存之前原文件照样会先备份到这台电脑上）", danger=True):
                _finish(w)
                return

    def job():
        lk = link.get(k, target)
        # 打开之后，服务器上的这个文件有没有被别人（或 AI）改过
        if lk.exists(path):
            now = lk.read(path, 0)
            if (now["size"] != f["size"] or now["modified"] != f["modified"]) and not dialogs.confirm(
                    k, "文件已经变了",
                    f"服务器上的「{name}」在你打开之后被改动过了。\n\n"
                    "继续保存，会用你现在的内容盖掉那些改动（盖之前仍然会先备份一份到这台电脑上）。\n\n继续保存吗？", danger=True):
                return None
        backup = link.save_backup(k, target, path)       # 备份不成会抛出来，下面就不会写
        # 文字框里的换行都是 \n；原文件用的是 Windows 换行的话，统一换回去
        body = text.replace("\r\n", "\n")
        if keep_crlf:
            body = body.replace("\n", "\r\n")
        lk.write(path, types.encode(body, enc, bom))
        return {"backup": backup}

    def done(result):
        w.saving_path = None
        if result is None or w.server is not target or w.opened is not f:
            _finish(w)
            return
        backup = result["backup"]
        w.saving = False
        w.editing = False

        def after():
            if w.opened is not None and w.opened["path"] == path:
                info(w, "已保存到服务器" + (" · 原来的文件备份在 " + backup if backup else "") + " · " + w.info_label.text())
        open_file(w, path, ask=False, then=after)
        server_tree.refresh_folder(w, types.parent(path))
        _finish(w)

    def fail(ex):
        w.saving_path = None
        _finish(w)
        dialogs.info(k, "保存失败", "没有保存成功：" + str(ex) + ("\n\n你的修改还在输入框里，没有丢。" if w.opened is f and w.editing else ""))
    w.saving_path = path
    w.bg(job, done, fail)


# ───────────────────────── 文件被改动时 ─────────────────────────

def file_changed(w, server_id, path):
    """服务器上的某个文件刚被工作台写过（AI 改的，或别的方框里保存的）。"""
    from wp.ui.widgets import server_tree
    if w.server is None or server_id != w.server["Id"] or path == w.saving_path or not w.shown:
        return
    server_tree.refresh_folder(w, types.parent(path))
    if w.opened is None or w.opened["path"] != path:
        return
    if unsaved(w):
        info(w, "⚠ 这个文件刚刚在服务器上被改动了（可能是 AI 改的），而你这里还有没保存的修改。")
    else:
        open_file(w, path, ask=False)
