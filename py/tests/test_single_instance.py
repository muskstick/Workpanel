"""
自测：同一个数据文件夹只能开一个工作台（wp.kernel._single_instance）。
开着一个（子程序 A 拿到锁、开着通道）的时候再开一个（子程序 B）：B 不开、把 A 叫到前面（A 收到通道里的呼叫）；
A 关掉以后再开就能开；A 没关好（被强行结束、锁文件还留着）时，下一个会认出这是空锁、接手；
换一个数据文件夹互不影响。不开窗口，不调用任何 AI。

    python py/tests/test_single_instance.py
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
work = Path(tempfile.mkdtemp(prefix="wp-single-"))

CHILD = r'''
import os, sys, time
sys.path.insert(0, sys.argv[1])
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6 import QtCore, QtWidgets
app = QtWidgets.QApplication([])
from wp import kernel
called = []

class FakeWindow:
    def toast(self, text):
        called.append(text)

class FakeK:
    window = FakeWindow()
    runtime = {}
    def report(self, *a):
        pass

import wp.ui.dialogs as dialogs
dialogs.get_attention = lambda k, box=None: called.append("attention")
kernel._current[0] = FakeK()
single = kernel._single_instance(app)
print("OPENED" if single else "NOT-OPENED", flush=True)
if single:
    end = time.time() + float(sys.argv[2])
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    print("CALLED" if "attention" in called else "NOT-CALLED", flush=True)
'''

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


def start(data, hold):
    env = dict(os.environ, WORKPANEL_PY_DATA=str(data))
    return subprocess.Popen([sys.executable, "-c", CHILD, str(SRC), str(hold)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")


def first_line(p, timeout=20):
    end = time.time() + timeout
    line = ""
    while time.time() < end and not line:
        line = p.stdout.readline().strip()
    return line


data_a = work / "a"
data_b = work / "b"

a = start(data_a, 6)
check(first_line(a) == "OPENED", "the first workbench opens")
b = start(data_a, 0)
out_b, _ = b.communicate(timeout=30)
check(out_b.strip() == "NOT-OPENED", "a second one on the same data folder does not open")
out_a, _ = a.communicate(timeout=30)
check("CALLED" in out_a, "…and it calls the first one to the front instead")

c = start(data_a, 0)
check(first_line(c) == "OPENED", "after the first is closed, a new one opens")
c.communicate(timeout=30)

d = start(data_a, 30)
check(first_line(d) == "OPENED", "(setting up) one is open")
d.kill()                                    # 强行结束：锁文件还留在那里
d.communicate(timeout=30)
e = start(data_a, 0)
check(first_line(e) == "OPENED", "a lock left behind by a killed workbench is taken over")
e.communicate(timeout=30)

f = start(data_a, 6)
g = start(data_b, 0)
check(first_line(f) == "OPENED" and first_line(g) == "OPENED", "different data folders do not block each other")
f.communicate(timeout=30)
g.communicate(timeout=30)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
