"""
「设置 → 程序」。C# 版这一页是“检查更新 / 编译并换上新版本 / 退回上一个版本”；Python 版不用编译、也不从 GitHub 换版本：
改了源代码马上自动生效。所以这一页讲清楚数据和源代码各在哪、改动是怎么生效的，显示这次打开以后自动载入了几次、
最近出过什么问题，并且可以在资源管理器里打开这两个文件夹。
最上面一张「AI 做完事时提醒我」：你不在工作台时要不要在 Windows 右下角弹通知（三档，见 wp.ui.notify），可以「发一条试试」。
"""
import platform
import sys
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from wp import kernel
from wp.core import model, share, store
from wp.ui import dialogs, notify, theme

INTRO = ("这是工作台（Python 写的，从 1.3.0 起只有这一个版本）。改了源代码（py\\wp 下面的 .py 文件）不用重开：工作台每半秒看一次，改了就自动载入，"
         "改出了错会在窗口最上面用红字写出是哪个文件、第几行，改好保存后红字自动消失；运行中出的问题记在窗口最下面的「问题」栏。"
         "只有内核（wp\\kernel.py）改了要重开工作台。你的设置、会话和其他数据都不受影响。")


def open_folder(k, path):
    """在资源管理器里打开一个文件夹（测试时 k.runtime["open_folder"] 可以换成别的做法，不真的打开窗口）。"""
    hook = k.runtime.get("open_folder")
    if callable(hook):
        return hook(str(path))
    Path(path).mkdir(parents=True, exist_ok=True)
    QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)))


def _card(title):
    card = QtWidgets.QFrame()
    card.setObjectName("Card")
    lay = QtWidgets.QVBoxLayout(card)
    lay.setContentsMargins(16, 14, 16, 16)
    lay.setSpacing(4)
    lab = QtWidgets.QLabel(title)
    lab.setProperty("field", "true")
    lab.setStyleSheet("margin-top:0;")
    lay.addWidget(lab)
    return card, lay


def _text(text="", name=None, sub=False, mono=False):
    lab = QtWidgets.QLabel(text)
    lab.setWordWrap(True)
    lab.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    if name:
        lab.setObjectName(name)
    if sub:
        lab.setProperty("sub", "true")
    if mono:
        lab.setFont(QtGui.QFont(theme.MONO, 9))
    return lab


def describe_problems(k, limit=10):
    errors = list(k.errors)[-limit:]
    if not errors:
        return "这次打开以后没有出过问题。"
    return "\n".join(f"[{e.get('time')}] {e.get('where')}：{e.get('head')}" for e in reversed(errors))


class ProgramView(QtWidgets.QScrollArea):
    def __init__(self, k):
        super().__init__()
        self.k = k
        self.setObjectName("ProgramView")
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        holder = QtWidgets.QWidget()
        hl = QtWidgets.QHBoxLayout(holder)
        hl.setContentsMargins(24, 16, 24, 24)
        body = QtWidgets.QWidget()
        body.setMaximumWidth(820)
        hl.addWidget(body, 1)
        hl.addStretch(0)
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        title = QtWidgets.QLabel("工作台程序")
        title.setStyleSheet("font-size:13pt; font-weight:600;")
        lay.addWidget(title)
        intro = _text(INTRO, sub=True)
        lay.addWidget(intro)

        self._notify_card(lay)

        card, cl = _card("数据")
        self.data_dir = _text(str(store.data_dir()), "DataDirText", mono=True)
        cl.addWidget(self.data_dir)
        copied = k.state.get("copied_from_old") or ""
        cl.addWidget(_text("设置、会话、操作记录（audit.log）、出错记录（errors.log）都在这里。设置文件 config.json 和 C# 版的格式一样。" +
                           (f"\n这次启动时从 {copied} 复制了一份过来；之后新版和旧版各用各的，互不影响。" if copied else ""), sub=True))
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        b = QtWidgets.QPushButton("打开数据文件夹")
        b.setObjectName("OpenDataBtn")
        b.clicked.connect(lambda: open_folder(k, store.data_dir()))
        row.addWidget(b)
        row.addStretch(1)
        cl.addLayout(row)
        lay.addWidget(card)

        card, cl = _card("源代码")
        self.code_dir = _text(str(kernel.ROOT), "CodeDirText", mono=True)
        cl.addWidget(self.code_dir)
        try:
            from PySide6 import __version__ as qt_version
        except ImportError:
            qt_version = "?"
        from wp import version
        cl.addWidget(_text(f"入口是 main.py，各部分在 wp 文件夹里（结构和规矩见 ARCHITECTURE.md）。"
                           f"\n工作台 {version.VERSION} · Python {platform.python_version()} · PySide6 {qt_version} · {sys.executable}", "VersionText", sub=True))
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        b = QtWidgets.QPushButton("打开源代码文件夹")
        b.setObjectName("OpenCodeBtn")
        b.clicked.connect(lambda: open_folder(k, kernel.ROOT))
        row.addWidget(b)
        row.addStretch(1)
        cl.addLayout(row)
        lay.addWidget(card)

        card, cl = _card("分享给别人")
        cl.addWidget(_text("把程序本身打成一个 zip 发给别人：只有代码（py 文件夹里的 main.py 和 wp）、代码上色规则、"
                           "「打开工作台.bat」和一份「使用说明.txt」。\n"
                           "你的设置、AI 接入和密钥、项目和 AI 团队、会话、操作记录都在上面的数据文件夹里，一律不打包。"
                           "对方解压后双击「打开工作台.bat」，得到的是一个空白的工作台（没有任何项目）；"
                           "第一次打开时会问他要不要下载用到的 Python 库。", sub=True))
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        b = QtWidgets.QPushButton("打包给别人…")
        b.setObjectName("ShareBtn")
        theme.flag(b, "primary")
        b.clicked.connect(self._share)
        row.addWidget(b)
        self.share_open = QtWidgets.QPushButton("打开所在文件夹")
        self.share_open.setObjectName("ShareOpenBtn")
        self.share_open.hide()
        row.addWidget(self.share_open)
        row.addStretch(1)
        cl.addLayout(row)
        self.share_result = _text("", "ShareResult")
        self.share_result.hide()
        cl.addWidget(self.share_result)
        self.share_open.clicked.connect(lambda: open_folder(k, Path(self.share_result.property("zipPath") or ".").parent))
        lay.addWidget(card)

        card, cl = _card("改动自动生效")
        self.reloads = _text("", "ReloadCount")
        cl.addWidget(self.reloads)
        cl.addWidget(_text("最近的问题（新的在上面；完整的经过在窗口最下面的「问题」栏里点“展开”）", sub=True))
        self.problems = _text("", "ProblemsText", mono=True)
        self.problems.setStyleSheet(f"background:{theme.SOFT}; border-radius:6px; padding:8px;")
        cl.addWidget(self.problems)
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        clear = QtWidgets.QPushButton("清空问题记录")
        clear.setObjectName("ClearProblemsBtn")
        clear.clicked.connect(self._clear)
        row.addWidget(clear)
        row.addStretch(1)
        cl.addLayout(row)
        lay.addWidget(card)
        lay.addStretch(1)
        self.setWidget(holder)

        k.bus.on("reloaded", self.refresh, self)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def _notify_card(self, lay):
        """AI 做完事时：你不在工作台的话，要不要在 Windows 右下角弹通知（wp.ui.notify）。"""
        k = self.k
        card, cl = _card("AI 做完事时提醒我")
        cl.addWidget(_text("工作台里的提醒一直都有：右上角的提示卡、左边栏的「🔔 N 个新结果」、栏目名后面的「●」。"
                           "下面这个管的是你不在工作台时（切到了别的程序、或者最小化了），要不要在 Windows 右下角弹一条通知："
                           "写明是哪个 AI、它最后说了什么，点通知直接打开它的会话。交给下级的那部分不单独通知，上级整件事做完才通知。", sub=True))
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 8, 0, 0)
        row.addWidget(QtWidgets.QLabel("Windows 通知"))
        box = QtWidgets.QComboBox()
        box.setObjectName("SystemNotifyBox")
        for mode, label in notify.SYSTEM_MODES:
            box.addItem(label, mode)
        box.setCurrentIndex(max(0, box.findData(notify.system_mode(k))))
        row.addWidget(box)
        test = QtWidgets.QPushButton("发一条试试")
        test.setObjectName("SystemNotifyTest")
        test.setToolTip("马上在 Windows 右下角弹一条试试，看看这台电脑上能不能收到")
        row.addWidget(test)
        row.addStretch(1)
        cl.addLayout(row)
        note = _text("", "SystemNotifyNote", sub=True)
        cl.addWidget(note)
        available = notify.system_available(k)

        def show_state():
            off = box.currentData() == "off"
            test.setEnabled(available and not off)
            if not available:
                note.setText("这台电脑上现在用不了 Windows 通知（找不到系统托盘）。工作台里的提醒照常有。")
            elif off:
                note.setText("已关掉：你不在工作台时只有任务栏图标闪、标题写明是谁。")
            else:
                note.setText("第一次通知时，右下角通知区域里会多一个工作台的小图标（点它把工作台叫到前面），选“不通知”就收起来。")

        def changed(_index):
            notify.set_system_mode(k, box.currentData())
            show_state()

        def try_it():
            if notify.system_test(k):
                note.setText("已发出。要是没看到：看看 Windows 有没有开「专注助手 / 勿扰」，"
                             "或者「设置 → 系统 → 通知」里有没有关掉 Python 的通知。")
            else:
                note.setText("没发出去：这台电脑上找不到系统托盘。")

        box.currentIndexChanged.connect(changed)
        test.clicked.connect(try_it)
        show_state()
        lay.addWidget(card)

    def refresh(self):
        k = self.k
        busy = [a.get("Name") for a in model.cfg(k)["Agents"] if model.is_busy(k, a.get("Id"))]
        text = (f"这次打开以后已经自动载入了 {k.reloads} 次改动。" if k.reloads else "这次打开以后还没有改过代码。")
        if busy:
            text += "　正在干活的：" + "、".join(f"「{n}」" for n in busy)
        if self.reloads.text() != text:
            self.reloads.setText(text)
        problems = describe_problems(k)
        if self.problems.text() != problems:
            self.problems.setText(problems)

    def _share(self):
        """选个文件夹，把程序打成分享包放进去（只挑程序文件，见 wp/core/share.py）。"""
        k = self.k
        start = QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.StandardLocation.DesktopLocation)
        folder = dialogs.pick_folder(k, "把分享包放在哪个文件夹", start or str(Path.home()))
        if not folder:
            return
        try:
            path, count = share.make(folder)
        except Exception as e:
            k.report(sys.exc_info(), "打分享包")
            self.share_result.setStyleSheet(f"color:{theme.DANGER};")
            self.share_result.setText(f"没打成：{e}")
            self.share_result.show()
            self.share_open.hide()
            return
        size = path.stat().st_size / 1024 / 1024
        self.share_result.setStyleSheet("")
        self.share_result.setProperty("zipPath", str(path))
        self.share_result.setText(f"已打好：{path}（{count} 个文件，{size:.1f} MB）。把这个 zip 发给对方就行。")
        self.share_result.show()
        self.share_open.show()

    def _clear(self):
        self.k.errors.clear()
        try:
            self.k.window.problems.refresh()
        except Exception:
            pass
        self.refresh()


def build(k):
    return ProgramView(k)
