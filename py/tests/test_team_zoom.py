"""
自测：「AI 团队层级」的缩放（－ / 比例 / ＋ / 适合、Ctrl+滚轮）。缩放以后拖方框、双击连线、新建主体的位置都要换算对，
缩放比例存在这个方框的 OrgZoom 里。不开窗口（offscreen），数据放临时文件夹，不调用任何 AI。

    python py/tests/test_team_zoom.py
"""
import os, sys, tempfile, time
from pathlib import Path
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = tempfile.mkdtemp(prefix="wp-zoom-")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages"))]
from PySide6 import QtWidgets, QtCore, QtGui
from PySide6.QtTest import QTest
app = QtWidgets.QApplication([])
from wp import kernel
k = kernel.Kernel(app)
from wp.core import model, store
from wp.agents import org
from wp.ui import board as boards, theme
store.load(k)
app.setStyleSheet(theme.STYLE)
k.runtime["auto_answer"] = lambda t, x, b: b[0]
fails = 0


def check(ok, what):
    global fails
    print(("PASS  " if ok else "FAIL  ") + what)
    fails += 0 if ok else 1


def pump(s=0.15):
    end = time.time() + s
    while time.time() < end:
        app.processEvents(); time.sleep(0.01)


c = model.cfg(k)
team = next(s for s in c["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
b = boards.Board(k, team); b.resize(1600, 900); b.show(); pump(0.5)
view = b.findChild(QtWidgets.QWidget, "OrgView")
surf = view.surface
lead = next(a for a in c["Agents"] if a["Name"] == "总管")
writer = next(a for a in c["Agents"] if a["Name"] == "写作助手")
node = lambda a: surf.nodes[a["Id"]]
check(view.zoom() == 1.0 and node(lead).width() == int(org.NODE_W), "start at 100%")

QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "OrgZoomIn"), QtCore.Qt.MouseButton.LeftButton); pump()
z = view.zoom()
chart_widget = view.ctx.widget
check(z == 1.25 and chart_widget.get("OrgZoom") == 1.25, f"＋ zooms in to 125% and remembers it in the box ({z})")
check(b.findChild(QtWidgets.QPushButton, "OrgZoomText").text() == "125%", "the percentage is shown")
check(node(lead).width() == round(org.NODE_W * z) and node(lead).x() == round(lead["X"] * z) and node(lead).y() == round(lead["Y"] * z),
      "boxes are bigger and further apart")
check(abs(surf.width() - round(org.CANVAS_W * z)) <= 2, "the canvas grew with the zoom")
fs = node(lead).name.font().pointSizeF()
check(fs > 11.5, f"the text got bigger ({fs:.1f}pt)")

# 用鼠标拖一个方框：画布坐标挪了 鼠标距离 / 缩放
n = node(writer)
x0, y0 = writer["X"], writer["Y"]
start = QtCore.QPointF(n.width() / 2, n.height() / 2)


def send(w, typ, pos, buttons):
    ev = QtGui.QMouseEvent(typ, pos, w.mapToGlobal(pos), QtCore.Qt.MouseButton.LeftButton, buttons, QtCore.Qt.KeyboardModifier.NoModifier)
    app.sendEvent(w, ev)


grab = QtCore.QPointF(n.pos()) + start          # 鼠标在画布部件上的位置（方框动了，鼠标不跟着它动）


def local(d):
    return grab + d - QtCore.QPointF(n.pos())


send(n, QtCore.QEvent.Type.MouseButtonPress, local(QtCore.QPointF(0, 0)), QtCore.Qt.MouseButton.LeftButton)
for i in range(1, 6):
    send(n, QtCore.QEvent.Type.MouseMove, local(QtCore.QPointF(20 * i, 10 * i)), QtCore.Qt.MouseButton.LeftButton)
send(n, QtCore.QEvent.Type.MouseButtonRelease, local(QtCore.QPointF(100, 50)), QtCore.Qt.MouseButton.NoButton)
pump()
check(abs(writer["X"] - (x0 + 100 / z)) <= 1.5 and abs(writer["Y"] - (y0 + 50 / z)) <= 1.5,
      f"dragging at 125% moves the box by mouse distance / zoom ({writer['X'] - x0:.0f}, {writer['Y'] - y0:.0f})")
check(n.x() == round(writer["X"] * z), "the box is drawn where it was dropped")

# 连线：在缩放后的画布上双击线的中点能断开
lines = [l for l in surf.lines() if l[0] is writer]
mid = lines[0][2].pointAtPercent(0.5) if lines else None
check(mid is not None and surf.line_at(mid) is not None, "the line under a point is found in canvas coordinates")
if mid is not None:
    QTest.mouseDClick(surf, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier,
                      QtCore.QPoint(round(mid.x() * z), round(mid.y() * z)))
    pump()
check(not writer.get("ParentId"), "double-clicking the line on the zoomed canvas breaks it")
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "UndoBtn"), QtCore.Qt.MouseButton.LeftButton); pump()
check(writer.get("ParentId") == lead["Id"], "undo puts it back")

# Ctrl + 滚轮：以鼠标为中心缩放，鼠标下面的东西不动
vp = view.scroll.viewport()
at = QtCore.QPointF(node(lead).x() + 10, node(lead).y() + 10)        # 画布部件上的点
before_canvas = surf.to_canvas(at)
in_vp = QtCore.QPointF(surf.mapTo(vp, at.toPoint()))
wheel = QtGui.QWheelEvent(at, surf.mapToGlobal(at), QtCore.QPoint(0, 0), QtCore.QPoint(0, -240),
                          QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.ControlModifier,
                          QtCore.Qt.ScrollPhase.NoScrollPhase, False)
app.sendEvent(surf, wheel); pump()
z2 = view.zoom()
after = QtCore.QPointF(surf.mapFrom(vp, in_vp.toPoint()))
moved = surf.to_canvas(after)
check(z2 < z, f"Ctrl + wheel down zooms out ({z} → {z2})")
check(abs(moved.x() - before_canvas.x()) < 4 or view.scroll.horizontalScrollBar().value() == 0,
      f"the point under the mouse stays put ({before_canvas.x():.0f},{before_canvas.y():.0f} → {moved.x():.0f},{moved.y():.0f})")
plain = QtGui.QWheelEvent(at, surf.mapToGlobal(at), QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
                          QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
                          QtCore.Qt.ScrollPhase.NoScrollPhase, False)
app.sendEvent(surf, plain); pump()
check(view.zoom() == z2, "the wheel without Ctrl does not zoom")

# 最小 / 最大
for _ in range(12):
    QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "OrgZoomOut"), QtCore.Qt.MouseButton.LeftButton)
pump()
check(view.zoom() == 0.3 and not b.findChild(QtWidgets.QPushButton, "OrgZoomOut").isEnabled(), "zoom out stops at 30%")
check(node(lead).width() == round(org.NODE_W * 0.3), "boxes are small at 30%")
# 适合
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "OrgZoomFit"), QtCore.Qt.MouseButton.LeftButton); pump()
hx, vy, w, h = view.view_rect()
inside = all(hx <= a["X"] and a["X"] + org.NODE_W <= hx + w + 1 and vy <= a["Y"] and a["Y"] + org.NODE_H <= vy + h + 1
             for a in surf.scene.boxes)
check(inside and view.zoom() <= 1.0, f"适合 puts every box in view ({view.zoom()})")
# 点比例回到 100%
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "OrgZoomText"), QtCore.Qt.MouseButton.LeftButton); pump()
check(view.zoom() == 1.0 and node(lead).width() == int(org.NODE_W), "clicking the percentage goes back to 100%")
# 在缩放后新建主体：放在看得见的地方
view.set_zoom(0.5); pump()
new = view.new_clicked(); pump()
hx, vy, w, h = view.view_rect()
check(hx <= new["X"] <= hx + w and vy <= new["Y"] <= vy + h, "a new agent made at 50% lands in the visible area")
# 存盘
store.save(k)
import json
saved = json.loads(store.config_path().read_text(encoding="utf-8-sig"))
sw = next(w for s in saved["Sections"] for w in s["Widgets"] if w.get("Id") == chart_widget.get("Id"))
check(sw.get("OrgZoom") == 0.5, "the zoom is saved with the box")
print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
print("failed:", fails)
sys.exit(1 if fails else 0)
