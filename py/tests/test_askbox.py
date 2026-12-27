"""
自测：问一句 / 提示的框（wp.ui.dialogs.AskBox）。确认一条很长的命令时，框不能比屏幕高，按钮要一直看得见、点得到。
真的弹框（不用 auto_answer），在框打开以后用定时器去看、去点。不开窗口（offscreen），不调用任何 AI。

    python py/tests/test_askbox.py
"""
import os
import sys
import tempfile
import threading
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = tempfile.mkdtemp(prefix="wp-askbox-")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


k = kernel.Kernel(app)
from wp.core import store  # noqa: E402
from wp.ui import dialogs  # noqa: E402

store.load(k)
k.window.resize(1200, 800)
k.window.show()
app.processEvents()


def the_box():
    for w in app.topLevelWidgets():
        if isinstance(w, dialogs.AskBox) and w.isVisible():
            return w
    return None


def while_open(fn, delay=150):
    """框打开以后执行 fn(框)（框是模态的，ask 要等它关掉才返回）。"""
    seen = {}

    def go():
        box = the_box()
        if box is None:
            QtCore.QTimer.singleShot(50, go)
            return
        seen["box"] = box
        fn(box)
    QtCore.QTimer.singleShot(delay, go)
    return seen


area = (k.window.screen() or QtGui.QGuiApplication.primaryScreen()).availableGeometry()

# ───────────────────────── 1. 很长的命令：框不比屏幕高，按钮看得见、点得到 ─────────────────────────

cmd = "\n".join(f"H(){{ echo; echo \"===== 第 {i} 段 =====\"; }}; H; ls -la /opt/1panel/www/sites/site{i}/index && cat /etc/nginx/conf.d/site{i}.conf" for i in range(300))
cmd += "\n" + "x" * 4000          # 一长串没有空格的字
text = "「谷歌服务器助手」想在服务器「越-2」上运行命令：\n\n" + cmd + "\n\n要允许吗？"
facts = {}


def inspect_long(box):
    yes = box.findChild(QtWidgets.QPushButton, "AskBtn_0")
    body = box.findChild(QtWidgets.QTextEdit, "AskText")
    facts["box_h"], facts["area_h"] = box.frameGeometry().height(), area.height()
    pos = yes.mapTo(box, QtCore.QPoint(0, 0))
    facts["button_inside"] = yes.isVisible() and pos.y() + yes.height() <= box.height() and pos.y() >= 0
    facts["scrolls"] = body.verticalScrollBar().maximum() > 0
    facts["no_sideways"] = body.horizontalScrollBar().maximum() == 0 and body.document().idealWidth() <= body.viewport().width() + 2
    facts["selectable"] = bool(body.textInteractionFlags() & QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    body.verticalScrollBar().setValue(body.verticalScrollBar().maximum())       # 滚到最后也看得到“要允许吗”
    facts["end_visible"] = body.cursorForPosition(QtCore.QPoint(5, body.viewport().height() - 5)).block().text().startswith(("要允许吗", "x"))
    QTest.mouseClick(yes, QtCore.Qt.MouseButton.LeftButton)


while_open(inspect_long)
got = dialogs.ask(k, "需要你的确认", text, ("允许这一次", "拒绝"), attention=True)
check(got == "允许这一次", f"a very long command: the first button can be clicked ({got})")
check(facts.get("box_h", 99999) <= facts.get("area_h", 0), f"the box is not taller than the screen ({facts.get('box_h')} ≤ {facts.get('area_h')})")
check(facts.get("button_inside"), "the buttons are inside the box (visible)")
check(facts.get("scrolls") and facts.get("end_visible"), "the long text scrolls inside the box, down to the last line")
check(facts.get("no_sideways"), "a very long word wraps instead of making the box wider")
check(facts.get("selectable"), "the text can be selected and copied")

# ───────────────────────── 2. Esc / 关掉 = 最后一个按钮；危险的默认是最后一个 ─────────────────────────

while_open(lambda box: QTest.keyClick(box, QtCore.Qt.Key.Key_Escape))
check(dialogs.ask(k, "确认", "删除这 3 个站点？", ("删除", "取消")) == "取消", "Esc means the last button (取消)")
while_open(lambda box: box.close())
check(dialogs.ask(k, "确认", "删除这 3 个站点？", ("删除", "取消")) == "取消", "closing the box also means the last button")
facts.clear()


def enter(box):
    facts["default"] = next(b.text() for b in box.made if b.isDefault())
    QTest.keyClick(box, QtCore.Qt.Key.Key_Return)


while_open(enter)
got = dialogs.ask(k, "删除", "确定删除吗？无法恢复。", ("删除", "取消"), danger=True)
check(facts.get("default") == "取消" and got == "取消", f"for a dangerous question Enter means the safe last button ({got})")
while_open(enter)
got = dialogs.ask(k, "确认", "好吗？", ("好", "不好"))
check(got == "好", "otherwise Enter means the first button")

# ───────────────────────── 3. 短的：框紧凑，不出滚动条 ─────────────────────────

facts.clear()


def inspect_short(box):
    body = box.findChild(QtWidgets.QTextEdit, "AskText")
    facts["scroll"] = body.verticalScrollBar().maximum()
    facts["h"] = box.height()
    box.made[0].click()


while_open(inspect_short)
dialogs.ask(k, "确认", "确定把「写手」挪到项目「Alpha」吗？", ("确定", "取消"))
check(facts.get("scroll") == 0 and facts.get("h", 999) < 260, f"a short question: a small box without a scroll bar ({facts.get('h')} px)")

# ───────────────────────── 4. 详细内容、提示框、被停下 ─────────────────────────

facts.clear()


def detail(box):
    btn = box.findChild(QtWidgets.QPushButton, "AskDetailBtn")
    d = box.findChild(QtWidgets.QPlainTextEdit, "AskDetail")
    facts["hidden"] = not d.isVisible()
    btn.click()
    QtWidgets.QApplication.processEvents()
    facts["shown"] = d.isVisible() and "第二行" in d.toPlainText()
    box.made[0].click()


while_open(detail)
dialogs.ask(k, "出错了", "命令运行失败。", ("知道了",), detail="第一行\n第二行")
check(facts.get("hidden") and facts.get("shown"), "the details are folded until 「显示详细内容」 is clicked")
facts.clear()


def info_box(box):
    facts["h"] = box.frameGeometry().height()
    facts["name"] = box.objectName()
    box.made[0].click()


while_open(info_box)
dialogs.info(k, "巡检报告", "\n".join(f"第 {i} 行" for i in range(400)))
check(facts.get("name") == "Info" and facts.get("h", 99999) <= area.height(), "a long notice also stays on the screen")
stop = threading.Event()
QtCore.QTimer.singleShot(300, stop.set)
check(dialogs.ask(k, "需要你的确认", "运行命令？", ("允许", "拒绝"), cancel=stop) is None, "when the turn is stopped, the open box closes by itself")

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
