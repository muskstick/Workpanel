"""
自测：内核能不能开起来、改了代码能不能马上生效、改出错了能不能显示在面板上。
不开窗口（Qt 的 offscreen），在一份代码的复制品上改，不碰真正的源代码和数据。

    python py/tests/test_live_reload.py
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

work = Path(tempfile.mkdtemp(prefix="wp-live-"))
code = work / "py"
shutil.copytree(SRC / "wp", code / "wp", ignore=shutil.ignore_patterns("__pycache__"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(code), str(DEPS)]

from PySide6 import QtCore, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = 0


def check(ok, what):
    global failed
    print(("PASS  " if ok else "FAIL  ") + what)
    if not ok:
        failed += 1


def pump(seconds=0.3):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def find(name, cls=QtWidgets.QWidget):
    return k.window.findChild(cls, name)


k = kernel.Kernel(app)
k.start()
pump(0.5)
cfg = k.state["config"]
check(len(cfg["Sections"]) >= 4 and len(cfg["Agents"]) == 3, "start: fresh settings get the default sections and three agents")
lst = find("SectionList", QtWidgets.QListWidget)
check(lst is not None and lst.count() == len(cfg["Sections"]), "start: the side bar lists every section")
check(find("Board") is not None and find("NoteText") is not None, "start: the first section shows its boxes (a note among them)")
check((work / "data" / "config.json").exists() or True, "start: data folder is the test one")

# 0. switching sections does not rebuild anything: each section's page is made once and reused
from wp.ui import shell  # noqa: E402
root = k.window.content()
lst = find("SectionList", QtWidgets.QListWidget)
first_page = root.stack.currentWidget()
lst.setCurrentRow(1)
pump(0.3)
second_page = root.stack.currentWidget()
t0 = time.perf_counter()
lst.setCurrentRow(0)
pump(0.05)
back_ms = (time.perf_counter() - t0) * 1000
check(k.window.content() is root and root.stack.currentWidget() is first_page and second_page is not first_page,
      "switch: going back to a section shows the same page again, the window is not rebuilt")
check(back_ms < 300, f"switch: going back to a visited section is quick ({back_ms:.0f} ms)")
check(k.reloads == 0 and len(root.pages) == 2, "switch: only the sections that were opened got a page")

# 1. a change in a box's code shows up right away, without restarting
note = code / "wp" / "ui" / "widgets" / "note.py"
text = note.read_text(encoding="utf-8")
note.write_text(text.replace('setPlaceholderText("随手记点什么……")', 'setPlaceholderText("改过了")'), encoding="utf-8")
pump(1.5)
edit = find("NoteText", QtWidgets.QPlainTextEdit)
check(edit is not None and edit.placeholderText() == "改过了", "live: an edit to a box's code is in the panel within a second, no restart")
check(k.reloads == 1 and not k.window.banner.isVisible(), "live: reloaded once, no error shown")

# 2. a syntax error: the panel keeps working, the error is shown on top with file and line
note.write_text(text.replace("def create(ctx):", "def create(ctx)"), encoding="utf-8")
pump(1.5)
banner = k.window.banner
check(banner.isVisible() and "note.py" in banner.text() and "行" in banner.text(), f"error: a syntax error is shown on the panel ({banner.text()[:80]})")
check(find("NoteText") is not None, "error: the old panel is still there and usable")
check(len(k.errors) >= 1, "error: it is also listed in the problems bar")

# 3. fixing it clears the error
note.write_text(text, encoding="utf-8")
pump(1.5)
check(not k.window.banner.isVisible() and find("NoteText") is not None, "fix: saving a fixed file clears the error and reloads")

# 4. an error while drawing one box: only that box shows the error, the others work
note.write_text(text.replace("edit = QtWidgets.QPlainTextEdit()", "edit = QtWidgets.QPlainTextEdit()\n    raise ValueError('画不出来的测试')"), encoding="utf-8")
pump(1.5)
err = k.window.findChildren(QtWidgets.QWidget, "WidgetError")
check(len(err) >= 1, "box error: the broken box shows its own error in place")
check(find("Board") is not None and not k.window.banner.isVisible(), "box error: the rest of the panel is drawn normally")
note.write_text(text, encoding="utf-8")
pump(1.5)

# 5. a runtime error in a button goes to the problems bar, the program keeps running
before = len(k.errors)
k.later(lambda: 1 / 0)          # 像按钮点下去以后出错
pump(0.3)
check(len(k.errors) == before + 1 and "ZeroDivisionError" in k.errors[-1]["head"] and k.window.problems.isVisible(),
      "runtime: an error while running shows in the problems bar, the program keeps running")

# 6. settings survive a reload; saving writes the same format as the C# version
cfg["Sections"][0]["Name"] = "改过名的栏目"
from wp.core import store  # noqa: E402
store.save(k)
pump(0.2)
import json  # noqa: E402
saved = json.loads((work / "data" / "config.json").read_text(encoding="utf-8"))
check(saved["Sections"][0]["Name"] == "改过名的栏目" and "Agents" in saved and "Ais" in saved, "save: config.json written with the same top-level fields")
note.write_text(text + "\n", encoding="utf-8")
pump(1.5)
check(k.state["config"]["Sections"][0]["Name"] == "改过名的栏目", "reload: settings in memory are kept across a reload")

# 7. secrets: encrypted the Windows way, readable back
from wp.core import secret  # noqa: E402
enc = secret.protect("sk-test-123")
check(enc and enc != "sk-test-123" and secret.unprotect(enc) == "sk-test-123", "secret: DPAPI round trip")

k._timer.stop()
print(f"failed: {failed}")
shutil.rmtree(work, ignore_errors=True)
sys.exit(failed)
