"""
对话框：问一句、确认、提示、输入一行字。都可以在任何线程里调用——后台线程（AI 干活时要用户点“允许”）调用时，
会转到界面线程弹框，等用户点完再返回。

测试时不弹框：k.runtime["auto_answer"] = 函数(标题, 正文, 按钮列表) -> 要点的按钮文字（或 None 表示关掉）。
"""
import threading
import time

from PySide6 import QtCore, QtWidgets


def _parent(k):
    w = QtWidgets.QApplication.activeWindow()
    return w if w is not None else k.window


def _on_ui(k, fn):
    """在界面线程里执行 fn 并等它的结果（本来就在界面线程就直接执行）。工作台要关了就不等了，返回 None。"""
    if threading.get_ident() == k.main_thread:
        return fn()
    box, done = [None], threading.Event()

    def run():
        try:
            box[0] = fn()
        finally:
            done.set()
    k.ui(run)
    while not done.wait(0.25):
        if k.runtime.get("closing"):
            return None
    return box[0]


def get_attention(k, box=None):
    """
    AI 在等你点头：把工作台叫到你眼前。最小化了就还原（原来是最大化的照旧最大化），放到最前面，
    任务栏图标一直闪到你切回工作台（Windows 不让后台程序直接抢走焦点，所以靠闪烁提醒）；
    确认框本身放在所有窗口最上面，工作台被别的程序挡住时也看得见。
    """
    win = getattr(k, "window", None)
    if win is not None:
        try:
            if win.isMinimized():
                win.setWindowState(win.windowState() & ~QtCore.Qt.WindowState.WindowMinimized)
                win.show()
            win.raise_()
            win.activateWindow()
            QtWidgets.QApplication.alert(win, 0)        # 0 = 一直闪，直到工作台窗口被激活
        except RuntimeError:
            pass        # 窗口正在关
    if box is not None:
        box.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint, True)

        def front():
            try:
                box.raise_()
                box.activateWindow()
            except RuntimeError:
                pass
        QtCore.QTimer.singleShot(0, front)              # 框显示出来以后再放到最前面


def _close_when(box, cancel):
    """cancel（threading.Event）一旦被设上（比如 AI 这一轮被停下了），就把还开着的框关掉，当作没点。"""
    if cancel is None:
        return
    timer = QtCore.QTimer(box)
    timer.setInterval(200)
    timer.timeout.connect(lambda: cancel.is_set() and box.done(0))
    timer.start()


def ask(k, title, text, buttons=("确定", "取消"), default=None, danger=False, detail=None, cancel=None, attention=False):
    """
    弹一个框，返回用户点的按钮文字；直接关掉框（或 cancel 被设上）返回 None。
    attention：AI 干活时等你点头的框——把工作台叫到前面、任务栏闪烁、框放在最上面（见 get_attention）。
    """
    if cancel is not None and cancel.is_set():
        return None
    auto = k.runtime.get("auto_answer")
    if auto is not None:
        if attention:
            k.runtime["attention_asked"] = k.runtime.get("attention_asked", 0) + 1     # 测试用：数一数要过几次注意
        return auto(title, text, list(buttons))

    def show():
        box = QtWidgets.QMessageBox(_parent(k))
        _close_when(box, cancel)
        if attention:
            get_attention(k, box)
        box.setObjectName("Ask")
        box.setWindowTitle(title)
        box.setText(text)
        if detail:
            box.setDetailedText(detail)
        box.setIcon(QtWidgets.QMessageBox.Icon.Warning if danger else QtWidgets.QMessageBox.Icon.Question)
        made = []
        for i, label in enumerate(buttons):
            role = QtWidgets.QMessageBox.ButtonRole.AcceptRole if i == 0 else QtWidgets.QMessageBox.ButtonRole.RejectRole
            b = box.addButton(label, role)
            b.setObjectName(f"AskBtn_{i}")
            made.append(b)
        if made:
            box.setDefaultButton(made[buttons.index(default)] if default in buttons else made[-1 if danger else 0])
            box.setEscapeButton(made[-1])
        box.exec()
        if cancel is not None and cancel.is_set():
            return None
        clicked = box.clickedButton()
        return clicked.text() if clicked in made else None
    return _on_ui(k, show)


def confirm(k, title, text, ok="确定", cancel="取消", danger=False, detail=None, stop=None) -> bool:
    """问一句，点了 ok 返回 True。stop：threading.Event，被设上时框自动关掉、算作没同意。"""
    return ask(k, title, text, (ok, cancel), default=cancel if danger else ok, danger=danger, detail=detail, cancel=stop) == ok


def info(k, title, text):
    auto = k.runtime.get("auto_answer")
    if auto is not None:
        auto(title, text, ["确定"])
        return

    def show():
        box = QtWidgets.QMessageBox(_parent(k))
        box.setObjectName("Info")
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QtWidgets.QMessageBox.Icon.Information)
        box.exec()
    _on_ui(k, show)


def text_input(k, title, label, default="", multiline=False, validate=None, select=None):
    """
    让用户输入一段字，返回输入的内容；点了取消返回 None。
    validate：函数(内容) -> 出错的说明或 None；有说明时框不关，把说明用红字写在下面。
    select：(开始, 长度)，打开时先选中这一段（比如改文件名时只选中名字、不选扩展名）。
    """
    auto = k.runtime.get("auto_answer")
    if auto is not None:
        answer = auto(title, label, ["确定", "取消"])
        value = default if answer == "确定" else (answer if answer not in (None, "取消") else None)
        if value is not None and validate is not None and validate(value):
            return None
        return value

    def show():
        dlg = QtWidgets.QDialog(_parent(k))
        dlg.setObjectName("TextInput")
        dlg.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(dlg)
        lab = QtWidgets.QLabel(label)
        lab.setWordWrap(True)
        lay.addWidget(lab)
        edit = QtWidgets.QPlainTextEdit(default) if multiline else QtWidgets.QLineEdit(default)
        edit.setObjectName("TextInputBox")
        lay.addWidget(edit)
        if select is not None and not multiline:
            edit.setSelection(select[0], select[1])
        problem = QtWidgets.QLabel()
        problem.setObjectName("TextInputProblem")
        problem.setWordWrap(True)
        problem.setStyleSheet("color:#C8372D;")
        problem.hide()
        lay.addWidget(problem)
        row = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        row.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("确定")
        row.button(QtWidgets.QDialogButtonBox.StandardButton.Cancel).setText("取消")

        def ok():
            value = edit.toPlainText() if multiline else edit.text()
            why = validate(value) if validate is not None else None
            if why:
                problem.setText(why)
                problem.show()
                return
            dlg.accept()
        row.accepted.connect(ok)
        row.rejected.connect(dlg.reject)
        if validate is not None:
            text_changed = edit.textChanged
            text_changed.connect(lambda *_: problem.hide())
        lay.addWidget(row)
        dlg.resize(460, 220 if multiline else 120)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return None
        return edit.toPlainText() if multiline else edit.text()
    return _on_ui(k, show)


def pick_folder(k, title, start=""):
    """选一个文件夹，返回路径；取消返回 None。测试时 k.runtime["pick_hook"](\"folder\", 标题) 代替弹框。"""
    hook = k.runtime.get("pick_hook")
    if hook is not None:
        return hook("folder", title)

    def show():
        return QtWidgets.QFileDialog.getExistingDirectory(_parent(k), title, start) or None
    return _on_ui(k, show)


def pick_files(k, title, start="", filter_=""):
    """选几个文件，返回路径列表；取消返回 []。测试时 k.runtime["pick_hook"]("files", 标题) 代替弹框（返回列表或一个路径）。"""
    hook = k.runtime.get("pick_hook")
    if hook is not None:
        got = hook("files", title)
        return list(got) if isinstance(got, (list, tuple)) else ([got] if got else [])

    def show():
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(_parent(k), title, start, filter_)
        return list(paths or [])
    return _on_ui(k, show) or []


def pick_file(k, title, start="", filter_=""):
    """选一个文件，返回路径；取消返回 None。测试时 k.runtime["pick_hook"](\"file\", 标题) 代替弹框。"""
    hook = k.runtime.get("pick_hook")
    if hook is not None:
        return hook("file", title)

    def show():
        path, _ = QtWidgets.QFileDialog.getOpenFileName(_parent(k), title, start, filter_)
        return path or None
    return _on_ui(k, show)
