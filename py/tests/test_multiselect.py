"""
自测：架构图和「AI 团队层级」的多选、全屏（2026-12-07 加的）。不开窗口（offscreen），数据放临时文件夹，不调用任何 AI。

· 在空白处按住拖出一个框：框到的方框都选中；Ctrl+点加选、减选；Ctrl+A 全选；Esc 取消；
· 按住多选里的一个拖动：一起移动，能一步撤销；只点一下（不拖）就只选它；
· 架构图：Delete 一起删（问一次，一步撤销），右键多选里的一个有“删除选中的 N 个方框”；
· 「全屏」：开一个铺满屏幕的窗口，里面是同一份数据；在里面改了，退出（Esc / F11 / 按钮）后原来的方框跟着变，缩放回到原来的样子。

    python py/tests/test_multiselect.py
"""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

work = Path(tempfile.mkdtemp(prefix="wp-multi-"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(Path(__file__).resolve().parents[1]),
                str(Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages"))]
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

k = kernel.Kernel(app)
from wp.agents import org  # noqa: E402
from wp.core import model, store, templates  # noqa: E402
from wp.ui import board as boards, theme  # noqa: E402
from wp.ui.widgets import arch_scan  # noqa: E402

store.load(k)
app.setStyleSheet(theme.STYLE)
asked = []
k.runtime["auto_answer"] = lambda title, text, buttons: asked.append(title) or buttons[0]
passed = failed = 0
Qt = QtCore.Qt


def check(ok, what):
    global passed, failed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(s=0.15):
    end = time.time() + s
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def mouse(w, typ, pos, button=Qt.MouseButton.LeftButton, buttons=Qt.MouseButton.LeftButton, mods=Qt.KeyboardModifier.NoModifier):
    pos = QtCore.QPointF(pos)
    app.sendEvent(w, QtGui.QMouseEvent(typ, pos, QtCore.QPointF(w.mapToGlobal(pos.toPoint())), button, buttons, mods))


def drag(w, frm, to, mods=Qt.KeyboardModifier.NoModifier, steps=6):
    mouse(w, QtCore.QEvent.Type.MouseButtonPress, frm, mods=mods)
    for i in range(1, steps + 1):
        p = QtCore.QPointF(frm) + (QtCore.QPointF(to) - QtCore.QPointF(frm)) * (i / steps)
        mouse(w, QtCore.QEvent.Type.MouseMove, p, button=Qt.MouseButton.NoButton, mods=mods)
    mouse(w, QtCore.QEvent.Type.MouseButtonRelease, to, buttons=Qt.MouseButton.NoButton, mods=mods)
    pump(0.1)


def key(w, k_, mods=Qt.KeyboardModifier.NoModifier):
    QTest.keyClick(w, k_, mods)
    pump(0.1)


try:
    cfg = model.cfg(k)

    # ═════════════════════════ 架构图 ═════════════════════════
    cfg["Sections"].append(templates.arch("架构图"))
    section = cfg["Sections"][-1]
    aw = section["Widgets"][0]
    arch = arch_scan.arch_of(aw)
    for title, x, y in (("界面", 100, 100), ("数据", 400, 100), ("网络", 100, 400), ("日志", 700, 400)):
        arch["Nodes"].append(arch_scan.new_node(title, "模块", x, y))
    ids = {n["Title"]: n["Id"] for n in arch["Nodes"]}
    arch["Links"].append(arch_scan.new_link(ids["界面"], ids["数据"]))
    b = boards.Board(k, section)
    b.resize(1500, 900)
    b.show()
    pump(0.4)
    view = b.findChild(QtWidgets.QWidget, "ArchView")
    canvas = view.canvas
    canvas.set_zoom(1.0)
    canvas.centerOn(QtCore.QPointF(450, 300))
    pump(0.1)
    vp = canvas.viewport()
    def at(x, y):
        canvas.centerOn(QtCore.QPointF(450, 300))       # 每次都从同一个画面算位置（拖框到边上时画面会跟着滚）
        return canvas.mapFromScene(QtCore.QPointF(x, y))
    node = lambda t: view.node(ids[t])      # noqa: E731

    # 1. 拖框多选
    drag(vp, at(60, 60), at(620, 200))
    check(sorted(view.multi()) == sorted([ids["界面"], ids["数据"]]), f"arch: dragging a box over empty space selects what it touches ({len(view.multi())})")
    check(view.is_selected("node", ids["界面"]) and view.is_selected("node", ids["数据"]) and not view.is_selected("node", ids["网络"]),
          "arch: the selected boxes are drawn selected")
    check("选中了 2 个方框" in view.tip.text(), "arch: the tip says what can be done with them")
    check(canvas.band_item is None or not canvas.band_item.isVisible(), "arch: the dashed box goes away on release")

    # 2. 一起拖动，一步撤销
    before = {t: (node(t)["X"], node(t)["Y"]) for t in ids}
    drag(vp, at(180, 130), at(280, 180))
    dx, dy = node("界面")["X"] - before["界面"][0], node("界面")["Y"] - before["界面"][1]
    check(dx > 0 and dy > 0 and (node("数据")["X"] - before["数据"][0], node("数据")["Y"] - before["数据"][1]) == (dx, dy)
          and (node("网络")["X"], node("网络")["Y"]) == before["网络"], f"arch: dragging one of them moves both by the same amount ({dx}, {dy})")
    check(sorted(view.multi()) == sorted([ids["界面"], ids["数据"]]), "arch: they stay selected after the drag")
    check(view.undo_btn.isVisible() and "移动 2 个方框" in view.undo_btn.text(), f"arch: the move can be undone ({view.undo_btn.text()})")
    view.undo()
    pump(0.1)
    check({t: (node(t)["X"], node(t)["Y"]) for t in ids} == before, "arch: undo puts them back")

    # 3. Ctrl+点加选、减选；只点一下就只选它
    drag(vp, at(60, 60), at(620, 200))
    mouse(vp, QtCore.QEvent.Type.MouseButtonPress, at(180, 430), mods=Qt.KeyboardModifier.ControlModifier)
    mouse(vp, QtCore.QEvent.Type.MouseButtonRelease, at(180, 430), buttons=Qt.MouseButton.NoButton, mods=Qt.KeyboardModifier.ControlModifier)
    pump(0.1)
    check(len(view.multi()) == 3 and ids["网络"] in view.multi(), "arch: Ctrl+click adds a box")
    mouse(vp, QtCore.QEvent.Type.MouseButtonPress, at(180, 130), mods=Qt.KeyboardModifier.ControlModifier)
    mouse(vp, QtCore.QEvent.Type.MouseButtonRelease, at(180, 130), buttons=Qt.MouseButton.NoButton, mods=Qt.KeyboardModifier.ControlModifier)
    pump(0.1)
    check(sorted(view.multi()) == sorted([ids["数据"], ids["网络"]]), "arch: Ctrl+click again takes it out")
    drag(vp, at(480, 130), at(480, 130))
    check(view.multi() == [] and view.selection() == ("node", ids["数据"]), "arch: a plain click on one of them selects just that one")
    drag(vp, at(950, 250), at(950, 250))
    check(view.selection() is None and not view.multi(), "arch: a click on empty space selects nothing")

    # Ctrl+拖框：加进已经选中的
    drag(vp, at(60, 60), at(320, 200))
    drag(vp, at(650, 360), at(950, 520), mods=Qt.KeyboardModifier.ControlModifier)
    check(sorted(view.multi()) == sorted([ids["界面"], ids["日志"]]), "arch: Ctrl+drag adds to the selection")

    # 4. Esc 取消；没东西可取消时 Esc 交给外面
    canvas.setFocus()
    key(canvas, Qt.Key.Key_Escape)
    check(not view.multi() and view.selection() is None, "arch: Esc clears the selection")
    ev = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    canvas.keyPressEvent(ev)
    check(not ev.isAccepted(), "arch: with nothing to cancel, Esc is left to the window (full screen uses it to close)")

    # 5. 右键多选里的一个；Ctrl+A；Delete 一起删（问一次），一步撤销
    key(canvas, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    check(len(view.multi()) == 4, "arch: Ctrl+A selects every box")
    menu = canvas.open_node_menu(ids["数据"])
    names = [a.objectName() for a in menu.actions()]
    menu.close()
    check("ArchMenuDeleteMany" in names and len(view.multi()) == 4, f"arch: right-clicking one of them offers to delete them all ({names})")
    asked.clear()
    key(canvas, Qt.Key.Key_Delete)
    pump(0.2)
    check(asked == ["删除方框"] and not arch["Nodes"] and not arch["Links"], f"arch: Delete removes all of them after one question ({asked})")
    view.undo()
    pump(0.1)
    check(len(arch["Nodes"]) == 4 and len(arch["Links"]) == 1 and not canvas.node_items.keys() - {n["Id"] for n in arch["Nodes"]},
          "arch: one undo brings them all back, with the link")

    # 6. 全屏：同一份数据；在里面改了，退出后原来的方框跟着变，缩放回到原来的样子
    zoom_before = canvas.zoom()
    QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "ArchFullScreen"), Qt.MouseButton.LeftButton)
    pump(0.4)
    win = k.runtime.get("fullscreen")
    full = win.view if win is not None else None
    check(win is not None and win.isVisible() and win.isFullScreen() and "架构图" in win.windowTitle(), "arch: 全屏 opens a full-screen window")
    check(full is not None and full is not view and len(full.canvas.node_items) == 4 and full.full_btn.isHidden() and win.findChild(QtWidgets.QPushButton, "FullScreenExit") is not None,
          "arch: it shows the same diagram; the window has one 退出全屏 button")
    full.add_node_at(300, 700, rename=False, title="全屏里加的")
    pump(0.1)
    fv = full.canvas.viewport()
    full.canvas.setFocus()
    key(full.canvas, Qt.Key.Key_Escape)          # 选中了新方框：第一次 Esc 是取消选中
    check(win.isVisible(), "arch: Esc first clears the selection inside the full-screen view")
    key(full.canvas, Qt.Key.Key_Escape)
    pump(0.3)
    check(k.runtime.get("fullscreen") is None, "arch: the next Esc leaves full screen")
    titles = sorted(n.get("Title") for n in arch["Nodes"])
    check("全屏里加的" in titles and len(view.canvas.node_items) == 5, "arch: the box added in full screen is in the original view too")
    check(abs(canvas.zoom() - zoom_before) < 1e-6, "arch: the original keeps its zoom")
    QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "ArchFullScreen"), Qt.MouseButton.LeftButton)
    pump(0.3)
    win = k.runtime.get("fullscreen")
    QTest.mouseClick(win.findChild(QtWidgets.QPushButton, "FullScreenExit"), Qt.MouseButton.LeftButton)
    pump(0.3)
    check(k.runtime.get("fullscreen") is None, "arch: the 退出全屏 button closes it too")
    QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "ArchFullScreen"), Qt.MouseButton.LeftButton)
    pump(0.3)
    win = k.runtime.get("fullscreen")
    QTest.keyClick(win, Qt.Key.Key_F11)
    pump(0.3)
    check(k.runtime.get("fullscreen") is None, "arch: …and F11")
    b.hide()

    # ═════════════════════════ AI 团队 ═════════════════════════
    team = next(s for s in cfg["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
    tb = boards.Board(k, team)
    tb.resize(1500, 900)
    tb.show()
    pump(0.4)
    org_view = tb.findChild(QtWidgets.QWidget, "OrgView")
    surf = org_view.surface
    org_view.set_zoom(1.0)
    agents = [a for a in surf.scene.boxes]
    check(len(agents) >= 3, f"team: there are boxes to pick ({len(agents)})")
    one, two, rest = agents[0], agents[1], agents[2:]
    sc = surf.scene
    sc.move(one, 100, 100)
    sc.move(two, 400, 100)
    for i, a in enumerate(rest):
        sc.move(a, 100 + 300 * i, 500)
    org_view.redraw()
    org_view.scroll.horizontalScrollBar().setValue(0)
    org_view.scroll.verticalScrollBar().setValue(0)
    pump(0.1)
    pos = lambda a: (sc.x(a), sc.y(a))      # noqa: E731

    drag(surf, QtCore.QPointF(60, 60), QtCore.QPointF(650, 200))
    check(surf.multi == {one["Id"], two["Id"]}, f"team: dragging a box over empty space selects what it touches ({len(surf.multi)})")
    check(surf.nodes[one["Id"]].property("picked") == "true" and surf.nodes[two["Id"]].property("picked") == "true"
          and surf.nodes[rest[0]["Id"]].property("picked") != "true", "team: they are drawn selected")
    check("选中了 2 个方框" in org_view.tip.text(), "team: the tip says what can be done with them")

    before = {a["Id"]: pos(a) for a in agents}
    n1 = surf.nodes[one["Id"]]
    drag(n1, QtCore.QPointF(40, 20), QtCore.QPointF(140, 80))
    d1 = (pos(one)[0] - before[one["Id"]][0], pos(one)[1] - before[one["Id"]][1])
    d2 = (pos(two)[0] - before[two["Id"]][0], pos(two)[1] - before[two["Id"]][1])
    check(d1 == d2 and d1[0] > 0 and d1[1] > 0 and pos(rest[0]) == before[rest[0]["Id"]], f"team: dragging one moves both by the same amount ({d1})")
    check(org_view.undo_btn.isVisible() and "一起移动 2 个方框" in org_view.undo_btn.text(), f"team: the move can be undone ({org_view.undo_btn.text()})")
    org_view.undo()
    pump(0.1)
    sc = surf.scene
    check({a["Id"]: (sc.x(a), sc.y(a)) for a in sc.boxes if a["Id"] in before} == before, "team: undo puts them back")

    drag(surf, QtCore.QPointF(60, 60), QtCore.QPointF(650, 200))
    third = rest[0]
    n3 = surf.nodes[third["Id"]]
    mouse(n3, QtCore.QEvent.Type.MouseButtonPress, QtCore.QPointF(30, 20), mods=Qt.KeyboardModifier.ControlModifier)
    mouse(n3, QtCore.QEvent.Type.MouseButtonRelease, QtCore.QPointF(30, 20), buttons=Qt.MouseButton.NoButton, mods=Qt.KeyboardModifier.ControlModifier)
    pump(0.1)
    check(third["Id"] in surf.multi and len(surf.multi) == 3, "team: Ctrl+click adds a box")
    drag(surf.nodes[two["Id"]], QtCore.QPointF(30, 20), QtCore.QPointF(30, 20))
    check(not surf.multi and org_view.focus.selected is two, "team: a plain click on one of them selects just that one (for AI 明细)")
    surf.setFocus()
    key(surf, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    check(len(surf.multi) == len(surf.scene.items()), "team: Ctrl+A selects every box")
    key(surf, Qt.Key.Key_Escape)
    check(not surf.multi, "team: Esc clears the selection")
    drag(surf, QtCore.QPointF(1200, 800), QtCore.QPointF(1200, 800))
    check(not surf.multi and org_view.focus.selected is None, "team: a click on empty space selects nothing")

    # 全屏
    zoom_before = org_view.zoom()
    QTest.mouseClick(tb.findChild(QtWidgets.QPushButton, "OrgFullScreen"), Qt.MouseButton.LeftButton)
    pump(0.4)
    win = k.runtime.get("fullscreen")
    full = win.view if win is not None else None
    check(win is not None and win.isFullScreen() and "AI 团队" in win.windowTitle() and full is not org_view
          and len(full.surface.nodes) == len(surf.nodes) and full.full_btn.isHidden(), "team: 全屏 opens the same team in a full-screen window")
    sc_full = full.surface.scene
    a_full = next(a for a in sc_full.boxes if a["Id"] == third["Id"])
    full.surface.node_pressed(a_full, QtCore.QPointF(sc_full.x(a_full) + 20, sc_full.y(a_full) + 20))
    full.surface.drag_to(QtCore.QPointF(sc_full.x(a_full) + 220, sc_full.y(a_full) + 120))
    full.surface.end_drag(QtCore.QPointF(sc_full.x(a_full) + 220, sc_full.y(a_full) + 120))
    moved_to = (sc_full.x(a_full), sc_full.y(a_full))
    win.close()
    pump(0.3)
    check(k.runtime.get("fullscreen") is None and (surf.scene.x(third), surf.scene.y(third)) == moved_to
          and surf.nodes[third["Id"]].x() == round(moved_to[0] * org_view.zoom()),
          "team: a box moved in full screen is moved in the original view too")
    check(org_view.zoom() == zoom_before, "team: the original keeps its zoom")

    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
