"""
工作台的内核：开窗口、盯着源代码、改了就重新载入、出错就显示在面板上。

这个文件自己**不会**被重新载入（改它要重开工作台），所以这里只放最少、最稳的东西：
- 主窗口的外壳：最上面一条“载入出错”的红字，中间放界面（由 wp.ui.shell 来画），最下面一条「问题」栏；
- 每半秒看一眼 py/wp 下面的 .py 文件，有改动就把所有 wp.* 模块（内核除外）按原来导入的顺序重新载入一遍，再重画界面；
  改出了语法错误或载入时出错：现在的界面不动，红字写出哪个文件、第几行、什么错；改好保存后红字自动消失；
- 运行中任何地方出错（点了按钮、后台任务、方框画不出来）：记进「问题」栏，程序照常运行；
- ui(fn)：后台线程要动界面时，经这里转回界面线程；
- bus：很小的事件总线，方框之间靠它互相通知（例如“主体变了”）。

其余代码必须遵守的规矩（不然重新载入后会出怪问题），详见 py/ARCHITECTURE.md：
- 要一直留着的数据放 kernel.state（设置在 kernel.state["config"]），正在运行的东西（AI 任务、服务器连接、子进程……）放 kernel.runtime；
  模块里不要放会变的全局变量（重新载入时会被清空），可以丢的缓存除外。
- 引用别的模块写 `from wp.core import store`，用的时候 `store.save(k)`；不要 `from wp.core.store import save`。
"""
import importlib
import os
import sys
import threading
import time
import traceback
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

ROOT = Path(__file__).resolve().parent.parent      # py/
CODE = ROOT / "wp"
SELF = "wp.kernel"


def _rel(path):
    try:
        return str(Path(path).resolve().relative_to(ROOT)).replace("\\", "/")
    except Exception:
        return str(path)


def describe(exc_info):
    """把一个异常整理成给人看的两部分：一句话（哪个文件第几行、什么错）和完整的经过。"""
    etype, value, tb = exc_info
    if isinstance(value, SyntaxError):
        line = (value.text or "").rstrip()
        head = f"{_rel(value.filename or '?')} 第 {value.lineno} 行：语法错误：{value.msg}"
        detail = head + ("\n\n    " + line + ("\n    " + " " * max(0, (value.offset or 1) - 1) + "^" if value.offset else "") if line else "")
        return head, detail
    frames = traceback.extract_tb(tb) if tb else []
    ours = [f for f in frames if str(CODE) in str(Path(f.filename).resolve()) or "wp" in Path(f.filename).parts]
    where = ours[-1] if ours else (frames[-1] if frames else None)
    head = f"{type(value).__name__}：{value}"
    if where is not None:
        head = f"{_rel(where.filename)} 第 {where.lineno} 行：" + head
    detail = "".join(traceback.format_exception(etype, value, tb))
    return head, detail


class _Invoker(QtCore.QObject):
    """把一个函数送回界面线程去执行。"""
    call = QtCore.Signal(object)

    def __init__(self, kernel):
        super().__init__()
        self._k = kernel
        self.call.connect(self._run, QtCore.Qt.ConnectionType.QueuedConnection)

    def _run(self, fn):
        try:
            fn()
        except Exception:
            self._k.report(sys.exc_info(), "界面")


class Bus:
    """
    事件总线：bus.on("主题", 函数, owner=某个界面部件)，bus.emit("主题", 参数...)。
    owner 被销毁（比如重画界面、方框被删）后，它订阅的就自动作废。不在界面线程里 emit 的，会转回界面线程再通知。
    """

    def __init__(self, kernel):
        self._k = kernel
        self._subs = {}

    def on(self, topic, fn, owner=None):
        self._subs.setdefault(topic, []).append((fn, owner))
        return fn

    def off(self, owner):
        for topic, items in self._subs.items():
            self._subs[topic] = [(f, o) for f, o in items if o is not owner]

    def emit(self, topic, *args):
        if threading.get_ident() != self._k.main_thread:
            self._k.ui(lambda: self.emit(topic, *args))
            return
        import shiboken6
        snapshot = list(self._subs.get(topic, []))
        dead = []
        for fn, owner in snapshot:
            if owner is not None and not shiboken6.isValid(owner):
                dead.append((fn, owner))
                continue
            try:
                fn(*args)
            except Exception:
                self._k.report(sys.exc_info(), f"处理「{topic}」")
        if dead:        # 通知的过程中新订阅的照样留着
            self._subs[topic] = [x for x in self._subs.get(topic, []) if x not in dead]


class _Problems(QtWidgets.QFrame):
    """窗口最下面的「问题」栏：平时只有一行，点开看每个问题的完整经过。"""

    def __init__(self, kernel):
        super().__init__()
        self._k = kernel
        self.setObjectName("ProblemsBar")
        self.setStyleSheet("#ProblemsBar { background:#FFF4F2; border-top:1px solid #F0C9C4; }"
                           "QLabel { color:#B3261E; } QPushButton { padding:2px 10px; }")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(12, 4, 12, 4)
        row = QtWidgets.QHBoxLayout()
        self.summary = QtWidgets.QLabel()
        self.summary.setObjectName("ProblemsSummary")
        self.toggle = QtWidgets.QPushButton("展开")
        self.toggle.setObjectName("ProblemsToggle")
        self.clear = QtWidgets.QPushButton("清空")
        self.clear.setObjectName("ProblemsClear")
        row.addWidget(self.summary, 1)
        row.addWidget(self.toggle)
        row.addWidget(self.clear)
        lay.addLayout(row)
        self.detail = QtWidgets.QPlainTextEdit()
        self.detail.setObjectName("ProblemsDetail")
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(160)
        self.detail.setFont(QtGui.QFont("Consolas", 9))
        self.detail.hide()
        lay.addWidget(self.detail)
        self.toggle.clicked.connect(self._toggle)
        self.clear.clicked.connect(self._clear)
        self.refresh()

    def _toggle(self):
        self.detail.setVisible(not self.detail.isVisible())
        self.refresh()

    def _clear(self):
        self._k.errors.clear()
        self.detail.hide()
        self.refresh()

    def refresh(self):
        errors = self._k.errors
        self.setVisible(bool(errors))
        if not errors:
            return
        last = errors[-1]
        self.summary.setText(f"⚠ {len(errors)} 个问题　最近：{last['time']} {last['where']}：{last['head']}")
        self.toggle.setText("收起" if self.detail.isVisible() else "展开")
        if self.detail.isVisible():
            self.detail.setPlainText("\n\n".join(
                f"[{e['time']}] {e['where']}\n{e['detail']}" for e in reversed(errors)))


class Window(QtWidgets.QMainWindow):
    """主窗口的外壳。中间的内容由 wp.ui.shell 放进来（set_content）。"""

    def __init__(self, kernel):
        super().__init__()
        self._k = kernel
        self.setWindowTitle("Workpanel 工作台")
        self.resize(1280, 820)
        self.setMinimumSize(900, 560)
        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.banner = QtWidgets.QLabel()
        self.banner.setObjectName("ReloadError")
        self.banner.setWordWrap(True)
        self.banner.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.banner.setStyleSheet("#ReloadError { background:#B3261E; color:white; padding:8px 14px; font-family:Consolas, 'Microsoft YaHei UI'; }")
        self.banner.hide()
        lay.addWidget(self.banner)
        self.holder = QtWidgets.QStackedWidget()
        lay.addWidget(self.holder, 1)
        self.problems = _Problems(kernel)
        lay.addWidget(self.problems)
        self.setCentralWidget(central)
        self._content = None
        self._toast = QtWidgets.QLabel(self)
        self._toast.setObjectName("ReloadToast")
        self._toast.setStyleSheet("#ReloadToast { background:rgba(30,35,48,220); color:white; padding:6px 12px; border-radius:6px; }")
        self._toast.hide()
        self._toast_timer = QtCore.QTimer(self, singleShot=True, interval=2500, timeout=self._toast.hide)

    def set_content(self, widget):
        old = self._content
        self.holder.addWidget(widget)
        self.holder.setCurrentWidget(widget)
        self._content = widget
        if old is not None:
            self.holder.removeWidget(old)
            old.deleteLater()

    def content(self):
        return self._content

    def set_banner(self, text):
        self.banner.setVisible(bool(text))
        self.banner.setText(text or "")

    def toast(self, text):
        self._toast.setText(text)
        self._toast.adjustSize()
        self._toast.move(self.width() - self._toast.width() - 20, 14)
        self._toast.raise_()
        self._toast.show()
        self._toast_timer.start()

    def closeEvent(self, event):
        try:
            self._k.shutdown()
        finally:
            event.accept()


class Kernel:
    def __init__(self, app):
        self.app = app
        self.main_thread = threading.get_ident()
        self.state = {}         # 一直留着的数据：config（设置）、ui（现在看的是哪个栏目）……
        self.runtime = {}       # 正在运行的东西：AI 任务、服务器连接、子进程……（重新载入时不清空）
        self.errors = []
        self._invoker = _Invoker(self)
        self.bus = Bus(self)
        self.window = Window(self)
        self.reloads = 0
        self._mtimes = self._scan()
        self._timer = QtCore.QTimer()
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._poll)
        sys.excepthook = lambda t, v, tb: self.report((t, v, tb), "未处理的错误")
        threading.excepthook = lambda a: self.report((a.exc_type, a.exc_value, a.exc_traceback),
                                                     f"后台线程 {a.thread.name if a.thread else ''}")

    # ───────────── 线程、错误 ─────────────

    def ui(self, fn):
        """在界面线程里执行 fn：已经在界面线程就直接执行，否则排队。"""
        if threading.get_ident() == self.main_thread:
            fn()
        else:
            self._invoker.call.emit(fn)

    def later(self, fn, ms=0):
        """过一会儿（默认等这次事件处理完）在界面线程里执行 fn，出错也只进「问题」栏。"""
        def run():
            try:
                fn()
            except Exception:
                self.report(sys.exc_info(), "界面")
        if threading.get_ident() == self.main_thread:
            QtCore.QTimer.singleShot(ms, run)
        else:
            self._invoker.call.emit(lambda: QtCore.QTimer.singleShot(ms, run))

    def report(self, exc_info=None, where="", head=None):
        """记下一个问题，显示在窗口下面的「问题」栏里。exc_info 不给就用当前正在处理的异常。"""
        try:
            info = exc_info or sys.exc_info()
            if info and info[1] is not None:
                h, detail = describe(info)
            else:
                h, detail = head or "（没有详细信息）", head or ""
            entry = {"time": time.strftime("%H:%M:%S"), "where": where or "运行中", "head": head or h, "detail": detail}
            print(f"[{entry['time']}] {entry['where']}: {detail}", file=sys.stderr)
            self.errors.append(entry)
            del self.errors[:-50]
            self._log(entry)
            self.ui(self.window.problems.refresh)
            return entry
        except Exception:
            traceback.print_exc()

    def _log(self, entry):
        try:
            store = sys.modules.get("wp.core.store")
            folder = store.data_dir() if store else None
            if folder:
                with open(Path(folder) / "errors.log", "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{entry['where']}\n{entry['detail']}\n")
        except Exception:
            pass

    # ───────────── 启动、关闭 ─────────────

    def start(self):
        try:
            importlib.import_module("wp.core.store").load(self)
        except Exception:
            self.report(sys.exc_info(), "读取设置")
            self.state.setdefault("config", {})
        self.rebuild()
        try:
            importlib.import_module("wp.ui.shell").restore_window(self)
        except Exception:
            self.report(sys.exc_info(), "恢复窗口位置")
            self.window.show()
        try:
            importlib.import_module("wp.app").started(self)
        except ModuleNotFoundError:
            pass
        except Exception:
            self.report(sys.exc_info(), "启动后台服务")
        self._timer.start()

    def rebuild(self):
        """重画整个界面（启动时、代码改过之后）。画不出来就留着原来的界面，把原因写在上面。"""
        try:
            importlib.import_module("wp.ui.shell").build(self)
            return True
        except Exception:
            head, detail = describe(sys.exc_info())
            self.window.set_banner("界面画不出来（原来的界面先留着）：" + head)
            self.report(sys.exc_info(), "画界面")
            return False

    def shutdown(self):
        self._timer.stop()
        try:
            importlib.import_module("wp.app").stopping(self)
        except ModuleNotFoundError:
            pass
        except Exception:
            traceback.print_exc()
        for fn in list(self.runtime.get("on_exit", [])):
            try:
                fn()
            except Exception:
                traceback.print_exc()
        try:
            importlib.import_module("wp.ui.shell").remember_window(self)
        except Exception:
            traceback.print_exc()
        try:
            importlib.import_module("wp.core.store").save(self)
        except Exception:
            traceback.print_exc()

    # ───────────── 改了代码就重新载入 ─────────────

    def _scan(self):
        found = {}
        for path in CODE.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            try:
                found[str(path)] = path.stat().st_mtime_ns
            except OSError:
                pass
        return found

    def _poll(self):
        now = self._scan()
        if now == self._mtimes:
            return
        changed = [p for p, t in now.items() if self._mtimes.get(p) != t]
        self._mtimes = now
        if changed:
            self.reload(changed)

    def reload(self, changed):
        """有文件改了：先查语法，再把 wp.* 全部重新载入，再重画界面。任何一步出错：界面不动，红字说明。"""
        names = ", ".join(_rel(p) for p in changed[:4]) + (" 等" if len(changed) > 4 else "")
        for path in changed:
            try:
                source = Path(path).read_text(encoding="utf-8-sig")
                compile(source, path, "exec")
            except SyntaxError:
                head, detail = describe(sys.exc_info())
                self.window.set_banner("改动没有载入（现在用的还是改之前的）：" + head)
                self.report(sys.exc_info(), "载入改动")
                return False
            except OSError:
                pass        # 编辑器正在写这个文件：下次再看
        if any(Path(p).resolve() == Path(__file__).resolve() for p in changed):
            self.window.toast("内核（wp/kernel.py）改了：要重开工作台才生效")
        importlib.invalidate_caches()
        modules = [n for n in list(sys.modules) if (n == "wp" or n.startswith("wp.")) and n != SELF]
        for name in modules:
            module = sys.modules.get(name)
            if module is None:
                continue
            try:
                importlib.reload(module)
            except Exception:
                head, detail = describe(sys.exc_info())
                self.window.set_banner("改动没有载入（" + name + " 出错，界面先不动）：" + head)
                self.report(sys.exc_info(), "载入改动")
                return False
        self.reloads += 1
        if not self.rebuild():
            return False
        self.window.set_banner(None)
        self.window.toast("已载入改动：" + names)
        try:
            self.bus.emit("reloaded")
        except Exception:
            self.report(sys.exc_info(), "载入改动")
        return True


def run(argv):
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(argv)
    app.setApplicationName("Workpanel")
    app.setFont(QtGui.QFont("Microsoft YaHei UI", 10))
    icon = ROOT.parent / "Assets" / "Workpanel.ico"
    if icon.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon)))
    kernel = Kernel(app)
    app.setProperty("workpanel_kernel", id(kernel))
    _current[0] = kernel
    kernel.start()
    return app.exec()


_current = [None]


def current():
    """正在运行的内核（测试和调试用）。"""
    return _current[0]
