"""
自测：「架构图」方框（wp.ui.widgets.arch / arch_canvas / arch_panel / arch_scan）和 AI 的 arch_read / arch_change。

- 读设置后有「架构图」栏目；画布上加方框、拖动、连线、改关系、删除（Delete 键、右键菜单）；颜色；撤销；
- 资料：加笔记 / 文件 / 网址、改、打开（k.runtime["open_hook"] 代替真的打开）、删；资料库搜索、点一条跳过去；
- 缩放、放进窗口、自动排列（200 个方框也不重叠）；存盘的格式和 py/ARCHITECTURE.md 一致；改了代码重新载入（kernel.reload）后状态还在；
- 从代码生成：在临时文件夹里造的 Python、JS/TS、C#、Go、Java/Kotlin 小项目，按文件夹 / 按文件；跳过的文件夹、大文件、联接点、文件数上限；
  重新扫描的合并（用户改的都留着、新模块加上、没了的先问）；
- AI：没开“修改面板的权限”的用不了；arch_read 能看；arch_change 先问，允许了才改（备份、audit.log、"arch-changed"），拒绝了不改。

不开窗口（Qt 的 offscreen），数据放在临时文件夹，对话框由 k.runtime["auto_answer"] 代替用户点；只扫这里自己造的临时文件夹。

    python py/tests/test_arch.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-arch-"))
data = work / "data"
data.mkdir()
os.environ["WORKPANEL_PY_DATA"] = str(data)
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.15):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()


config = {
    "Version": 2,
    "Agents": [
        {"Id": "boss", "Name": "Boss", "ParentId": "", "PanelAccess": True},
        {"Id": "nop", "Name": "NoPanel", "ParentId": "", "PanelAccess": False},
    ],
}
(data / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

k = kernel.Kernel(app)
from wp.core import model, store  # noqa: E402
from wp.ui import board as boards, shell, theme  # noqa: E402
from wp.ui.widgets import arch_canvas, arch_scan  # noqa: E402

store.load(k)
app.setStyleSheet(theme.STYLE)
asked = []          # 弹过的框：(标题, 正文)
answers = []        # 接下来要点的按钮（或者输入框里要填的字）；空了就点第一个


def auto(title, text, buttons):
    asked.append((title, text))
    if answers:
        return answers.pop(0)
    return buttons[0]


opened = []
picks = []
k.runtime["auto_answer"] = auto
k.runtime["open_hook"] = lambda kind, value: opened.append((kind, value))
k.runtime["pick_hook"] = lambda kind, title: picks.pop(0) if picks else None
changed_events = []
k.bus.on("arch-changed", lambda wid: changed_events.append(wid))


def saved():
    return json.loads((data / "config.json").read_text(encoding="utf-8"))


def saved_arch():
    c = saved()
    for s in c["Sections"]:
        for w in s["Widgets"]:
            if w.get("Type") == "Note" and w.get("Part") == "Arch":
                return w
    return None


# ───────────────────────── 1. 读设置以后就有「架构图」栏目 ─────────────────────────

cfg = model.cfg(k)
# 2026-12-05 起默认只有一个架构图栏目（跟着 AI 项目的「栏目架构图」）：空的普通架构图栏目不留；这里自己加一个来测
check(not any(model.kind_of(w) == "Arch" for s in cfg["Sections"] for w in s["Widgets"]) and cfg.get("ArchSectionAdded") is True
      and sum(1 for s in cfg["Sections"] for w in s["Widgets"] if model.kind_of(w) == "ProjectArch") == 1,
      "load: only one architecture section by default (the project one); the empty plain one is dropped")
from wp.core import templates  # noqa: E402
cfg["Sections"].append(templates.arch("架构图"))
store.upgrade(k)
arch_section = next((s for s in cfg["Sections"] if any(model.kind_of(w) == "Arch" for w in s["Widgets"])), None)
check(arch_section is not None and arch_section["Name"] == "架构图",
      "a plain 架构图 section added later (添加栏目 → 架构图) is kept")
aw = next(w for w in arch_section["Widgets"] if model.kind_of(w) == "Arch")
check(aw["Type"] == "Note" and aw["Part"] == "Arch" and aw["Arch"] == model.new_arch(),
      "load: the box is saved as Type=Note + Part=Arch with an empty Arch (the C# version sees an empty note)")
store.save(k)
check(saved_arch() is not None, "load: the arch box is in config.json")
WID = aw["Id"]

holder = {}


def build():
    old = holder.get("board")
    if old is not None:
        old.hide()
        old.deleteLater()
    b = boards.Board(k, arch_section)
    b.resize(1600, 1000)
    b.show()
    holder["board"] = b
    pump(0.3)
    return b


build()


def find(name, cls=QtWidgets.QWidget):
    root = holder.get("board")
    hit = root.findChild(cls, name) if root is not None else None
    if hit is None and k.window is not None:
        hit = k.window.findChild(cls, name)
    return hit


def view():
    return find("ArchView")


def arch():
    return aw["Arch"]


def node_by_title(title):
    return next((n for n in arch()["Nodes"] if n.get("Title") == title), None)


def click(name):
    b = find(name, QtWidgets.QPushButton)
    if b is None:
        print("      (button not found: " + name + ")")
        return False
    QTest.mouseClick(b, QtCore.Qt.MouseButton.LeftButton)
    pump(0.15)
    return True


def menu_item(name):
    m = view().canvas.menu
    return m.findChild(QtGui.QAction, name) if m is not None else None


def menu_click(name):
    act = menu_item(name)
    if act is None:
        print("      (menu item not found: " + name + ")")
        return False
    act.trigger()
    view().canvas.menu.hide()
    pump(0.25)
    return True


def center_of(n):
    return QtCore.QPointF(n["X"] + n["W"] / 2, n["Y"] + n["H"] / 2)


def vp_point(scene_pt):
    return view().canvas.mapFromScene(scene_pt)


check(view() is not None and find("ArchCanvas") is not None and find("ArchLibrary") is not None, "box: the 架构图 box shows a canvas and the library")
for name in ("ArchAddNode", "ArchArrange", "ArchScan", "ArchRescan", "ArchZoomOut", "ArchZoomIn", "ArchZoomFit", "ArchSearch"):
    check(find(name) is not None, f"toolbar: {name} is there")
check(not find("ArchRescan").isEnabled(), "toolbar: 重新扫描 is off until a folder was scanned")

# ───────────────────────── 2. 加方框、改名称 / 种类 / 说明 ─────────────────────────

click("ArchAddNode")
check(len(arch()["Nodes"]) == 1 and arch()["Nodes"][0]["Title"] == "新方框", "add: ＋ 方框 adds a box called 新方框")
n1 = arch()["Nodes"][0]
check(view().is_selected("node", n1["Id"]) and find("ArchTitle", QtWidgets.QLineEdit).text() == "新方框",
      "add: the new box is picked, the side panel shows its name")
check(n1["Id"] in view().canvas.node_items, "add: the box is on the canvas (canvas.node_items)")
title_box = find("ArchTitle", QtWidgets.QLineEdit)
title_box.selectAll()
QTest.keyClicks(title_box, "Core")
pump(0.1)
check(n1["Title"] == "Core", "edit: typing in the name box renames the box")
kind_box = find("ArchKind", QtWidgets.QComboBox)
kind_box.setCurrentIndex(arch_scan.KINDS.index("服务"))
pump(0.05)
check(n1["Kind"] == "服务", "edit: the kind combo sets Kind")
find("ArchText", QtWidgets.QPlainTextEdit).setPlainText("订单和存储的核心逻辑")
pump(0.05)
check(n1["Text"] == "订单和存储的核心逻辑", "edit: the description box sets Text")
pump(1.0)
check(next(n for n in saved_arch()["Arch"]["Nodes"] if n["Id"] == n1["Id"])["Title"] == "Core", "edit: saved soon after typing (store.save_soon)")

# 双击空白处加方框（直接调用和真的鼠标双击都试一下）
canvas = view().canvas
canvas.double_click_at(QtCore.QPointF(700, 420))
pump(0.1)
n2 = arch()["Nodes"][-1]
check(len(arch()["Nodes"]) == 2 and abs(n2["X"] + n2["W"] / 2 - 700) <= 20 and abs(n2["Y"] + n2["H"] / 2 - 420) <= 20,
      "double-click: a new box right where you double-clicked")
check(view().is_selected("node", n2["Id"]), "double-click: the new box is picked (ready to name)")
title_box.selectAll()
QTest.keyClicks(title_box, "Store")
empty = QtCore.QPointF(300, 650)
QTest.mouseDClick(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, vp_point(empty))
pump(0.15)
n3 = arch()["Nodes"][-1]
check(len(arch()["Nodes"]) == 3 and n3["Title"] == "新方框", "double-click (real mouse): another new box")
title_box.selectAll()
QTest.keyClicks(title_box, "UI")
pump(0.05)

# ───────────────────────── 3. 拖动：对齐到 10 像素，存盘 ─────────────────────────

x0, y0 = n1["X"], n1["Y"]
start = QtCore.QPointF(x0 + 30, y0 + 20)
canvas.press_node(n1["Id"], start)
canvas.drag_to(QtCore.QPointF(start.x() + 53, start.y() + 27))
canvas.release(QtCore.QPointF(start.x() + 53, start.y() + 27))
pump(0.05)
check((n1["X"], n1["Y"]) == (x0 + 50, y0 + 30), f"drag: the box moved and snapped to 10 px ({n1['X'] - x0},{n1['Y'] - y0})")
check(canvas.node_items[n1["Id"]].pos() == QtCore.QPointF(n1["X"], n1["Y"]), "drag: the drawn box is where the data says")
# 真的鼠标拖
x1, y1 = n3["X"], n3["Y"]
p_from = vp_point(QtCore.QPointF(n3["X"] + 40, n3["Y"] + 30))
p_to = p_from + QtCore.QPoint(100, 40)
QTest.mousePress(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, p_from)
QTest.mouseMove(canvas.viewport(), p_from + QtCore.QPoint(20, 10))
QTest.mouseMove(canvas.viewport(), p_to)
QTest.mouseRelease(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, p_to)
pump(0.1)
z = canvas.zoom()
check(abs((n3["X"] - x1) - 100 / z) <= 10 and abs((n3["Y"] - y1) - 40 / z) <= 10, f"drag (real mouse): the box follows the mouse ({n3['X'] - x1},{n3['Y'] - y1})")
pump(1.0)
sn = next(n for n in saved_arch()["Arch"]["Nodes"] if n["Id"] == n1["Id"])
check((sn["X"], sn["Y"]) == (n1["X"], n1["Y"]), "drag: the new place is saved")

# ───────────────────────── 4. 连线：从小圆点拖、按住 Shift 拖、右键「连线到…」 ─────────────────────────

handle = canvas.node_items[n1["Id"]].handle_pos()
QTest.mousePress(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, vp_point(handle))
check(canvas.linking == n1["Id"], "link: pressing the little dot on a box's edge starts a link")
canvas.drag_to(center_of(n2))
canvas.release(center_of(n2))
pump(0.1)
l1 = arch_scan.link_between(arch(), n1["Id"], n2["Id"])
check(l1 is not None and l1["Label"] == "依赖" and not l1["Auto"], "link: dropping on another box links them, labelled 依赖")
check(view().is_selected("link", l1["Id"]) and find("ArchLinkLabel", QtWidgets.QComboBox).currentText() == "依赖",
      "link: the new link is picked, its label is in the side panel")
check(l1["Id"] in canvas.link_items, "link: drawn as an arrow (canvas.link_items)")
QTest.mouseRelease(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, vp_point(center_of(n2)))
pump(0.05)
# Shift + 拖
QTest.mousePress(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.ShiftModifier, vp_point(center_of(n3)))
check(canvas.linking == n3["Id"], "link: Shift+drag from the middle of a box also starts a link")
canvas.drag_to(center_of(n1))
canvas.release(center_of(n1))
QTest.mouseRelease(canvas.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, vp_point(center_of(n1)))
pump(0.1)
l2 = arch_scan.link_between(arch(), n3["Id"], n1["Id"])
check(l2 is not None, "link: UI → Core linked with Shift+drag")
# 拖到空地上：什么都不改
count = len(arch()["Links"])
canvas.press_node(n2["Id"], canvas.node_items[n2["Id"]].handle_pos(), link=True)
canvas.drag_to(QtCore.QPointF(1500, 1200))
canvas.release(QtCore.QPointF(1500, 1200))
pump(0.05)
check(len(arch()["Links"]) == count and "没有落在别的方框上" in find("ArchTip", QtWidgets.QLabel).text(),
      "link: dropping on empty space changes nothing and says why")
# 关系：下拉框选、自己写
lab = find("ArchLinkLabel", QtWidgets.QComboBox)
view().select("link", l1["Id"])
pump(0.05)
lab.setCurrentIndex(arch_scan.LABELS.index("调用"))
pump(0.05)
check(l1["Label"] == "调用", "label: picking 调用 in the side panel changes the link")
lab.setEditText("通知")
pump(0.05)
check(l1["Label"] == "通知" and canvas.link_items[l1["Id"]].text == "通知", "label: typing a custom label works and is drawn")

# ───────────────────────── 5. 右键菜单 ─────────────────────────

m = canvas.open_link_menu(l1["Id"])
pump(0.05)
check(m is not None and all(menu_item(x) is not None for x in ("ArchMenuLabel", "ArchMenuReverse", "ArchMenuDelete")),
      "link menu: label, reverse and delete are there")
menu_click("ArchLabel_3")
check(l1["Label"] == "读写", "link menu: picking a label (读写) sets it")
canvas.open_link_menu(l1["Id"])
menu_click("ArchMenuReverse")
check(l1["From"] == n2["Id"] and l1["To"] == n1["Id"], "link menu: reverse flips the arrow")
canvas.open_link_menu(l1["Id"])
answers[:] = ["包装成接口"]
menu_click("ArchLabelCustom")
pump(0.1)
check(l1["Label"] == "包装成接口", "link menu: a custom label from the input box")

m = canvas.open_node_menu(n1["Id"])
pump(0.05)
check(m is not None and all(menu_item(x) is not None for x in ("ArchMenuAddItem", "ArchMenuLink", "ArchMenuColor", "ArchMenuDelete",
                                                              "ArchMenuAddNote", "ArchMenuAddFile", "ArchMenuAddUrl")),
      "node menu: add resource (note / file / url), link, color, delete")
menu_click("ArchColor_2")
check(n1["Color"] == arch_canvas.PRESET_COLORS[2][1], "node menu: picking a color sets the box's Color")
canvas.open_node_menu(n1["Id"])
menu_click("ArchColor_default")
check(n1["Color"] == "", "node menu: 按种类（默认） clears the color")
canvas.open_node_menu(n2["Id"])
menu_click("ArchMenuLink")
check(canvas.link_mode == n2["Id"], "node menu: 连线到另一个方框… waits for a click on the other box")
canvas.click_node(n3["Id"])
pump(0.05)
check(arch_scan.link_between(arch(), n2["Id"], n3["Id"]) is not None and canvas.link_mode is None, "node menu: clicking another box completes the link")
canvas.open_node_menu(n3["Id"])
answers[:] = ["这是界面层\n画所有的窗口"]
menu_click("ArchMenuAddNote")
pump(0.15)
check(len(n3["Items"]) == 1 and n3["Items"][0]["Type"] == "note" and n3["Items"][0]["Title"] == "这是界面层",
      "node menu: 加笔记… attaches a note (first line is the title)")
canvas.open_canvas_menu(QtCore.QPointF(1100, 300))
check(menu_item("ArchMenuNewNode") is not None and menu_item("ArchMenuArrange") is not None, "canvas menu: new box here, arrange")
menu_click("ArchMenuNewNode")
n4 = arch()["Nodes"][-1]
check(len(arch()["Nodes"]) == 4 and abs(n4["X"] + n4["W"] / 2 - 1100) <= 20, "canvas menu: a new box where you right-clicked")
title_box.selectAll()
QTest.keyClicks(title_box, "Temp")
pump(0.05)

# ───────────────────────── 6. 资料：笔记、文件、网址；改、开、删 ─────────────────────────

view().select("node", n1["Id"])
pump(0.05)
answers[:] = ["接口约定\n所有金额用分做单位"]
click("ArchAddNote")
doc = work / "设计说明.txt"
doc.write_text("hello", encoding="utf-8")
picks[:] = [str(doc)]
click("ArchAddFile")
answers[:] = ["example.com/docs/api"]
click("ArchAddUrl")
types = [it["Type"] for it in n1["Items"]]
check(types == ["note", "file", "url"], f"resources: note, file and url attached ({types})")
check(n1["Items"][1]["Value"] == os.path.normpath(str(doc)) and n1["Items"][1]["Title"] == "设计说明.txt", "resources: a file is kept as its path, titled by its name")
check(n1["Items"][2]["Value"] == "https://example.com/docs/api", "resources: a url without http gets https:// in front")
answers[:] = ["not a url at all"]
click("ArchAddUrl")
check(len(n1["Items"]) == 3, "resources: something that is not a url is not attached")
items = find("ArchItems", QtWidgets.QListWidget)
check(items.count() == 3 and "资料（3）" in view().panel.items_label.text(), "resources: the list shows all three")
# 改：选中第一份，改标题和内容
items.setCurrentRow(0)
pump(0.05)
it_title = find("ArchItemTitle", QtWidgets.QLineEdit)
it_value = find("ArchItemValue", QtWidgets.QPlainTextEdit)
check(it_title.isVisible() and it_title.text() == "接口约定", "resources: picking one shows its title and content below")
it_title.selectAll()
QTest.keyClicks(it_title, "Money rules")
it_value.setPlainText("所有金额用分做单位，四舍五入只在显示时做")
pump(0.05)
check(n1["Items"][0]["Title"] == "Money rules" and n1["Items"][0]["Value"].startswith("所有金额用分"), "resources: title and content edited in place")
check("Money rules" in items.item(0).text(), "resources: the list row follows the new title")
# 打开：文件、网址交给 open_hook
items.setCurrentRow(1)
pump(0.05)
click("ArchOpenItem")
check(opened and opened[-1] == ("file", os.path.normpath(str(doc))), "resources: opening a file goes to the default program (open_hook in tests)")
rect = items.visualItemRect(items.item(2))
QTest.mouseClick(items.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, rect.center())
QTest.mouseDClick(items.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, rect.center())
pump(0.1)
check(opened[-1] == ("url", "https://example.com/docs/api"), "resources: double-clicking a url opens it in the browser (open_hook)")
# 删
items.setCurrentRow(2)
pump(0.05)
answers[:] = ["取消"]
click("ArchRemoveItem")
check(len(n1["Items"]) == 3, "resources: Cancel keeps it")
items.setCurrentRow(2)
click("ArchRemoveItem")
check(len(n1["Items"]) == 2 and any(t == "删除资料" for t, _ in asked), "resources: removed after asking")
answers[:] = ["https://wiki.example.com/core"]
click("ArchAddUrl")
pump(0.05)

# ───────────────────────── 7. 资料库：搜索、点一条跳过去 ─────────────────────────

view().select(None)
pump(0.05)
lib = view().panel
check(find("ArchLibrary").isVisible() and len(lib.library_rows()) >= 4 + 4, f"library: with nothing picked it lists every box and resource ({len(lib.library_rows())} rows)")
search = find("ArchSearch", QtWidgets.QLineEdit)
search.setText("四舍五入")
pump(0.1)
rows = lib.library_rows()
check(len(rows) == 2 and rows[0][0] == n1["Id"] and rows[1][1] == n1["Items"][0]["Id"],
      f"search: finds the note by its content, under its box ({[r[2][:12] for r in rows]})")
search.setText("wiki core")
pump(0.1)
rows = lib.library_rows()
check(any(r[1] and "wiki.example.com" in r[2] for r in rows), "search: several words must all match (box name + url)")
search.setText("订单")
pump(0.1)
rows = lib.library_rows()
check(len(rows) >= 1 and rows[0][0] == n1["Id"], "search: finds a box by its description")
# 先把画布移开，再点资料库里的那一条：选中它，画布移过去
canvas.centerOn(QtCore.QPointF(3000, 3000))
search.setText("Money")
pump(0.1)
lw = find("ArchLibrary", QtWidgets.QListWidget)
row_index = next(i for i, r in enumerate(lib.library_rows()) if r[1] == n1["Items"][0]["Id"])
row_item = lw.item(row_index)
lw.scrollToItem(row_item)
QTest.mouseClick(lw.viewport(), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, lw.visualItemRect(row_item).center())
pump(0.15)
check(view().is_selected("node", n1["Id"]), "jump: clicking a result picks its box")
vc = canvas.viewport().rect().center()
nc = canvas.mapFromScene(center_of(n1))
check(abs(nc.x() - vc.x()) <= 40 and abs(nc.y() - vc.y()) <= 40, "jump: the canvas is centred on that box")
check(items.currentRow() == 0 and find("ArchItemTitle", QtWidgets.QLineEdit).text() == "Money rules", "jump: the resource is picked in the side panel")
search.setText("找不到的字xyz")
pump(0.1)
check(not lib.library_rows() and "没找到" in find("ArchLibraryCount", QtWidgets.QLabel).text(), "search: nothing found says so")
search.setText("")
pump(0.05)

# ───────────────────────── 8. 缩放、放进窗口 ─────────────────────────

canvas.set_zoom(1.0)
click("ArchZoomIn")
check(abs(canvas.zoom() - 1.25) < 0.01 and find("ArchZoomText", QtWidgets.QLabel).text() == "125%", "zoom: ＋ zooms in, the label follows")
click("ArchZoomOut")
check(abs(canvas.zoom() - 1.0) < 0.01, "zoom: － zooms back out")
wheel = QtGui.QWheelEvent(QtCore.QPointF(200, 200), QtCore.QPointF(200, 200), QtCore.QPoint(0, 0), QtCore.QPoint(0, 120),
                          QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.ControlModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False)
QtWidgets.QApplication.sendEvent(canvas.viewport(), wheel)
pump(0.05)
check(canvas.zoom() > 1.1, f"zoom: Ctrl+wheel zooms ({canvas.zoom():.2f})")
pump(1.0)
check(abs(saved_arch()["Arch"]["Zoom"] - canvas.zoom()) < 0.01 and abs(view().st["Zoom"] - canvas.zoom()) < 0.01,
      "zoom: kept in Arch.Zoom (saved) and in k.runtime")
click("ArchZoomFit")
bounds = canvas.mapFromScene(canvas.scene_.itemsBoundingRect()).boundingRect()
check(canvas.viewport().rect().adjusted(-2, -2, 2, 2).contains(bounds) and canvas.zoom() <= 1.5, "zoom: 适合 fits the whole drawing in the window")

# ───────────────────────── 9. 自动排列 + 撤销；200 个方框 ─────────────────────────

before = {n["Id"]: (n["X"], n["Y"]) for n in arch()["Nodes"]}
click("ArchArrange")
nodes = arch()["Nodes"]
overlap = any(a is not b and abs(a["X"] - b["X"]) < a["W"] and abs(a["Y"] - b["Y"]) < a["H"] for a in nodes for b in nodes)
check(not overlap, "arrange: no two boxes overlap")
check(n2["Y"] < n3["Y"] and n3["Y"] < n1["Y"], "arrange: users above what they use (Store → UI → Core)")
check(find("ArchUndo").isVisible() and "自动排列" in find("ArchUndo", QtWidgets.QPushButton).text(), "arrange: can be undone")
click("ArchUndo")
check({n["Id"]: (n["X"], n["Y"]) for n in arch()["Nodes"]} == before and not find("ArchUndo").isVisible(), "undo: every box is back where it was")
import random  # noqa: E402
rnd = random.Random(7)
big = [arch_scan.new_node(f"m{i}", "模块", rnd.randint(0, 3000), rnd.randint(0, 3000)) for i in range(200)]
links = []
for i in range(1, 200):
    links.append(arch_scan.new_link(big[rnd.randrange(0, i)]["Id"], big[i]["Id"]))
for _ in range(60):
    a_, b_ = rnd.sample(big, 2)
    links.append(arch_scan.new_link(a_["Id"], b_["Id"]))
t0 = time.perf_counter()
pos = arch_scan.layered_positions(big, links)
ms = (time.perf_counter() - t0) * 1000
pts = sorted(pos.values())
clash = any(abs(p[0] - q[0]) < arch_scan.NODE_W and abs(p[1] - q[1]) < arch_scan.NODE_H for i, p in enumerate(pts) for q in pts[i + 1:i + 40])
xs, ys = [p[0] for p in pts], [p[1] for p in pts]
check(len(pos) == 200 and not clash and ms < 3000, f"arrange: 200 boxes with cycles in {ms:.0f} ms, none overlapping")
check(max(xs) - min(xs) < 6000 and max(ys) - min(ys) < 6000, f"arrange: 200 boxes stay readable ({max(xs) - min(xs)}×{max(ys) - min(ys)} px)")

# ───────────────────────── 10. 删除：Delete 键（先问）、删方框连着线一起删、撤销 ─────────────────────────

l3 = arch_scan.link_between(arch(), n2["Id"], n3["Id"])
view().select("link", l3["Id"])
canvas.setFocus()
answers[:] = ["取消"]
asked.clear()
QTest.keyClick(canvas, QtCore.Qt.Key.Key_Delete)
pump(0.1)
check(any(t == "删除连线" for t, _ in asked) and arch_scan.find_link(arch(), l3["Id"]) is not None, "delete key: asks first; Cancel keeps the link")
QTest.keyClick(canvas, QtCore.Qt.Key.Key_Delete)
pump(0.1)
check(arch_scan.find_link(arch(), l3["Id"]) is None and l3["Id"] not in canvas.link_items, "delete key: OK deletes the link")
links_of_core = len(arch_scan.links_of(arch(), n1["Id"]))
canvas.open_node_menu(n1["Id"])
asked.clear()
menu_click("ArchMenuDelete")
pump(0.15)
check(any(t == "删除方框" and f"{links_of_core} 条连线" in x for t, x in asked), "delete box: the question says how many links go with it")
check(node_by_title("Core") is None and not arch_scan.links_of(arch(), n1["Id"]), "delete box: the box and its links are gone")
click("ArchUndo")
n1 = node_by_title("Core")
check(n1 is not None and len(arch_scan.links_of(arch(), n1["Id"])) == links_of_core and len(n1["Items"]) == 3, "undo: the box comes back with its links and resources")
view().select("node", n4["Id"])
QTest.keyClick(canvas, QtCore.Qt.Key.Key_Delete)
pump(0.1)
check(node_by_title("Temp") is None, "delete key: deletes a picked box too")

# ───────────────────────── 11. 存盘的格式（和 py/ARCHITECTURE.md 一样） ─────────────────────────

store.save(k)
sw = saved_arch()
A = sw["Arch"]
check(set(A) == {"Nodes", "Links", "Source", "Zoom"} and set(A["Source"]) == {"Folder", "Detail", "Scanned"}, "format: Arch has Nodes, Links, Source, Zoom")
node_keys = {"Id", "Title", "Kind", "Text", "X", "Y", "W", "H", "Color", "Items", "Path", "Auto"}
check(all(set(n) == node_keys for n in A["Nodes"]), "format: every node has exactly the documented fields")
check(all(set(it) == {"Id", "Type", "Title", "Value"} and it["Type"] in ("note", "file", "url") for n in A["Nodes"] for it in n["Items"]),
      "format: every resource is {Id, Type (note/file/url), Title, Value}")
check(all(set(l) == {"Id", "From", "To", "Label", "Auto", "Count"} for l in A["Links"]), "format: every link is {Id, From, To, Label, Auto, Count}")
check(sw["Type"] == "Note" and sw["Part"] == "Arch", "format: still Type=Note + Part=Arch")
check(A == json.loads(json.dumps(aw["Arch"])), "format: what is on disk is exactly what is in memory")
reread = json.loads(json.dumps(A))
check(arch_scan.normalize(reread) == A, "format: reading the saved data back changes nothing")

# ───────────────────────── 12. 改了代码重新载入：图、选中的、缩放、搜索都还在 ─────────────────────────

view().select("node", n2["Id"])
canvas.set_zoom(0.8)
search_text = ""
holder["board"].hide()
holder["board"].deleteLater()
holder["board"] = None
pump(0.1)
shell.ui_state(k)["section"] = arch_section["Id"]
k.window.show()
before_nodes = len(arch()["Nodes"])
ok = k.reload([str(SRC / "wp" / "ui" / "widgets" / "arch.py")])
pump(0.5)
check(ok and k.reloads == 1 and not k.window.banner.isVisible(), "reload: all wp modules reloaded, no error on top")
check(view() is not None and len(view().canvas.node_items) == before_nodes, "reload: the drawing is there again")
check(view().is_selected("node", n2["Id"]) and find("ArchTitle", QtWidgets.QLineEdit).text() == "Store", "reload: the picked box is still picked")
check(abs(view().canvas.zoom() - 0.8) < 0.01, "reload: the zoom is kept")
canvas = view().canvas

# ───────────────────────── 13. 从代码生成：各种语言的小项目 ─────────────────────────


def write(root, rel, text):
    p = Path(root, *rel.split("/"))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def links_of_result(r):
    return {(l["From"], l["To"]) for l in r["links"]}


def paths_of_result(r):
    return {m["Path"] for m in r["modules"]}


proj = work / "projects"
py = proj / "py_app"
write(py, "app/__init__.py", "")
write(py, "app/main.py", "import json\nfrom app.core import model\nfrom app import util\n")
write(py, "app/util.py", "def helper():\n    pass\n")
write(py, "app/core/__init__.py", "")
write(py, "app/core/model.py", "from . import store\nfrom ..util import helper\nimport types\n")
write(py, "app/core/store.py", "x = 1\n")
write(py, "scripts/run.py", "import app.main\n")
write(py, "legacy/old.py", "print 'python 2'\nfrom app.core import store\n")
r = arch_scan.scan(str(py), "folder")
check(paths_of_result(r) == {"app", "app/core", "scripts", "legacy"}, f"python/folder: one box per folder with code ({sorted(paths_of_result(r))})")
check(links_of_result(r) == {("app", "app/core"), ("app/core", "app"), ("scripts", "app"), ("legacy", "app/core")},
      f"python/folder: imports between folders ({sorted(links_of_result(r))})")
check(next(m for m in r["modules"] if m["Path"] == "app")["Text"] == "Python 3 个文件", "python/folder: the text says what is in it")
r = arch_scan.scan(str(py), "file")
want = {("app/main.py", "app/core/model.py"), ("app/main.py", "app/util.py"), ("app/core/model.py", "app/core/store.py"),
        ("app/core/model.py", "app/util.py"), ("scripts/run.py", "app/main.py"), ("legacy/old.py", "app/core/store.py")}
check(links_of_result(r) == want, f"python/file: absolute, relative (from . / from ..) and broken-syntax files resolve ({sorted(links_of_result(r) ^ want)})")
check(next(m for m in r["modules"] if m["Path"] == "app/core/model.py")["Text"] == "Python 文件，3 行", "python/file: one box per file, with its line count")

js = proj / "js_app"
write(js, "src/index.ts", "import { a } from './lib/a';\nimport lib from './lib';\nimport React from 'react';\nexport * from './types';\n")
write(js, "src/lib/a.ts", "export const a = 1;\n")
write(js, "src/lib/index.ts", "export * from './a.js';\n")
write(js, "src/types.d.ts", "export type T = number;\n")
write(js, "web/app.jsx", "// import x from './nope'\nconst u = require('../src/lib/a');\nconst lazy = import('./lazy.js');\n")
write(js, "web/lazy.js", "export default 1;\n")
write(js, "web/nope.js", "export default 2;\n")
r = arch_scan.scan(str(js), "file")
want = {("src/index.ts", "src/lib/a.ts"), ("src/index.ts", "src/lib/index.ts"), ("src/index.ts", "src/types.d.ts"),
        ("src/lib/index.ts", "src/lib/a.ts"), ("web/app.jsx", "src/lib/a.ts"), ("web/app.jsx", "web/lazy.js")}
check(links_of_result(r) == want, f"js/ts/file: import, export from, require, import(), index files, .js→.ts ({sorted(links_of_result(r) ^ want)})")
r = arch_scan.scan(str(js), "folder")
check(links_of_result(r) == {("src", "src/lib"), ("web", "src/lib")} and
      next(l for l in r["links"] if l["From"] == "src")["Count"] == 2, "js/ts/folder: folder links with a count (×2)")

cs = proj / "cs_app"
write(cs, "Core/Model.cs", "namespace Shop.Core;\npublic class Order { }\npublic record Item(int Id);\n")
write(cs, "Core/Store.cs", "namespace Shop.Core\n{\n    public class Store { Order last; }\n}\n")
write(cs, "Views/MainView.cs", "using System;\nusing Shop.Core;\nnamespace Shop.Views;\npublic partial class MainView\n{\n    Store s; // Order o;\n    string t = \"Item\";\n}\n")
write(cs, "Views/MainView.Part.cs", "namespace Shop.Views;\npartial class MainView { Helper h; }\n")
write(cs, "Views/Helper.cs", "namespace Shop.Views { class Helper { } }\n")
write(cs, "App.cs", "using Shop.Views;\nnamespace Shop;\nclass App { MainView v; }\n")
r = arch_scan.scan(str(cs), "file")
want = {("Core/Store.cs", "Core/Model.cs"), ("Views/MainView.cs", "Core/Store.cs"), ("Views/MainView.Part.cs", "Views/Helper.cs"),
        ("App.cs", "Views/MainView.cs"), ("App.cs", "Views/MainView.Part.cs")}
check(links_of_result(r) == want, f"c#/file: namespaces + using + the types actually used (not in comments/strings) ({sorted(links_of_result(r) ^ want)})")
r = arch_scan.scan(str(cs), "folder")
check(links_of_result(r) == {("Views", "Core"), (".", "Views")} and any(m["Path"] == "." and m["Title"] == "(根目录)" for m in r["modules"]),
      f"c#/folder: folders that declare the namespaces; the root is (根目录) ({sorted(links_of_result(r))})")

go = proj / "go_app"
write(go, "go.mod", "module example.com/shop\n\ngo 1.21\n")
write(go, "main.go", 'package main\n\nimport (\n\t"fmt"\n\t"example.com/shop/store"\n\tdb "example.com/shop/internal/db"\n)\n\nfunc main() {\n\tstore.Open()\n\tdb.Connect()\n\tfmt.Println()\n}\n')
write(go, "store/store.go", "package store\n\nfunc Open() {}\n")
write(go, "store/cache.go", "package store\n\ntype Cache struct{}\n")
write(go, "internal/db/db.go", "package db\n\nfunc Connect() {}\n")
r = arch_scan.scan(str(go), "folder")
check(links_of_result(r) == {(".", "store"), (".", "internal/db")}, f"go/folder: module path from go.mod + import paths ({sorted(links_of_result(r))})")
r = arch_scan.scan(str(go), "file")
check(links_of_result(r) == {("main.go", "store/store.go"), ("main.go", "internal/db/db.go")}, f"go/file: linked to the files that declare what is used ({sorted(links_of_result(r))})")

jv = proj / "jvm_app"
write(jv, "src/main/java/com/acme/App.java", "package com.acme;\n\nimport com.acme.repo.UserRepo;\nimport com.acme.util.*;\n\npublic class App { UserRepo r; Strings s; Local l; }\n")
write(jv, "src/main/java/com/acme/Local.java", "package com.acme;\nclass Local {}\n")
write(jv, "src/main/java/com/acme/repo/UserRepo.kt", "package com.acme.repo\n\nclass UserRepo\nfun helper() {}\n")
write(jv, "src/main/java/com/acme/util/Strings.java", "package com.acme.util;\npublic final class Strings {}\n")
write(jv, "src/main/kotlin/com/acme/Main.kt", "package com.acme\n\nimport com.acme.repo.helper\n\nfun main() { helper() }\n")
r = arch_scan.scan(str(jv), "file")
want = {("src/main/java/com/acme/App.java", "src/main/java/com/acme/repo/UserRepo.kt"),
        ("src/main/java/com/acme/App.java", "src/main/java/com/acme/util/Strings.java"),
        ("src/main/java/com/acme/App.java", "src/main/java/com/acme/Local.java"),
        ("src/main/kotlin/com/acme/Main.kt", "src/main/java/com/acme/repo/UserRepo.kt")}
check(links_of_result(r) == want, f"java/kotlin/file: package + import (+ wildcard, same package, Kotlin functions) ({sorted(links_of_result(r) ^ want)})")
r = arch_scan.scan(str(jv), "folder")
check(("src/main/java/com/acme", "src/main/java/com/acme/repo") in links_of_result(r) and
      ("src/main/kotlin/com/acme", "src/main/java/com/acme/repo") in links_of_result(r), "java/kotlin/folder: folder links")

# 跳过的东西
sk = proj / "skip_app"
write(sk, "keep/a.py", "from keep import b\n")
write(sk, "keep/b.py", "")
for d in ("node_modules/pkg/index.js", "bin/Debug/x.cs", "obj/y.cs", ".git/hooks/h.py", "__pycache__/z.py", "venv/lib.py",
          ".venv/l.py", "env/e.py", "Data/d.py", "py-data/p.py", "dist/e.js", "build/f.js", "out/o.js", "target/T.java", ".idea/i.py", ".vs/v.cs"):
    write(sk, d, "x = 1\n")
write(sk, "keep/big.py", "#" + "x" * (1024 * 1024 + 10) + "\n")
outside = work / "outside"
write(outside, "secret.py", "import os\n")
junction = sk / "linked"
made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], capture_output=True).returncode == 0 if os.name == "nt" else False
r = arch_scan.scan(str(sk), "folder")
check(paths_of_result(r) == {"keep"} and r["files"] == 2, f"skip: .git, node_modules, bin, obj, dist, build, out, __pycache__, venvs, data, .idea, .vs, target are skipped ({sorted(paths_of_result(r))})")
check("超过 1 MB" in r["note"], "skip: files over 1 MB are skipped and the note says so")
check(made and "linked" not in str(paths_of_result(r)), "skip: a junction to a folder outside is not followed" + ("" if made else " (could not make a junction)"))
r = arch_scan.scan(str(py), "folder", max_files=3)
check(r["truncated"] and "只看了前 3 个" in r["note"], "skip: stops after the file limit and says so")
try:
    arch_scan.scan(str(work / "no-such-folder"), "folder")
    check(False, "scan: a missing folder is refused")
except ValueError:
    check(True, "scan: a missing folder is refused")
import threading  # noqa: E402
stop = threading.Event()
stop.set()
try:
    arch_scan.scan(str(py), "folder", cancel=stop)
    check(False, "scan: can be cancelled")
except InterruptedError:
    check(True, "scan: can be cancelled")
progress = []
arch_scan.scan(str(py), "file", progress=progress.append)
check(progress and "源代码" in progress[0], f"scan: reports progress ({progress[:1]})")

# ───────────────────────── 14. 界面上从代码生成、重新扫描的合并 ─────────────────────────

live = proj / "live"
shutil.copytree(py, live)
shutil.rmtree(live / "legacy")
manual_count = len(arch()["Nodes"])
picks[:] = [str(live)]
answers[:] = ["按文件夹"]
asked.clear()


def wait_scan(seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        pump(0.05)
        if arch_scan.job(k, WID) is None:
            break
    pump(0.2)


click("ArchScan")
check(any(t == "从代码生成" for t, _ in asked), "scan: asks 按文件夹 / 按文件 first")
wait_scan()
autos = {n["Path"]: n for n in arch()["Nodes"] if n["Auto"]}
check(set(autos) == {"app", "app/core", "scripts"} and len(arch()["Nodes"]) == manual_count + 3, f"scan: auto boxes for the folders, hand-drawn boxes kept ({sorted(autos)})")
check(arch()["Source"]["Folder"] == str(live) and arch()["Source"]["Detail"] == "folder" and model.parse_time(arch()["Source"]["Scanned"]) is not None,
      "scan: Source {Folder, Detail, Scanned} is saved")
check(all(autos[p]["Kind"] == "文件夹" for p in autos) and autos["app"]["Text"] == "Python 3 个文件", "scan: kind 文件夹 and a generated description")
auto_link = arch_scan.link_between(arch(), autos["app"]["Id"], autos["app/core"]["Id"])
check(auto_link is not None and auto_link["Auto"] and auto_link["Count"] == 1, "scan: auto links with Count")
check(find("ArchRescan").isEnabled(), "scan: 重新扫描 is on now")
check(not any(n["X"] == 0 and n["Y"] == 0 for n in autos.values()) or len(autos) == 1, "scan: new boxes were placed (not piled at 0,0)")
# 用户的修改：挪、写说明、挂资料、改关系、手画一个方框和一条连线
core = autos["app/core"]
core["X"], core["Y"] = 1200, 900
core["Text"] = "核心：订单和存储"
core["Items"].append(arch_scan.new_item("note", "注意", "别在这里写界面代码"))
auto_link["Label"] = "调用"
pay = view().add_node_at(1500, 1200, rename=False, title="外部支付")
manual_link = view().add_link(core["Id"], pay["Id"])
store.save(k)
# 项目变了：多了 app/api，少了 scripts，app 里多了一个文件
write(live, "app/api/__init__.py", "")
write(live, "app/api/routes.py", "from app.core import model\n")
write(live, "app/extra.py", "")
shutil.rmtree(live / "scripts")
answers[:] = ["留着"]
asked.clear()
click("ArchRescan")
wait_scan()
autos2 = {n["Path"]: n for n in arch()["Nodes"] if n["Auto"]}
check(any(t == "代码里没了的方框" and "scripts" in x for t, x in asked), "rescan: asks before deleting the box whose folder is gone")
check("scripts" in autos2 and autos2["scripts"]["Id"] in view().st["Missing"] and autos2["scripts"]["Id"] in view().canvas.missing,
      "rescan: 留着 keeps it, marked as gone (red dashed on the canvas)")
check(autos2.get("app/core") is core and (core["X"], core["Y"]) == (1200, 900), "rescan: the moved auto box keeps its place")
check(core["Text"] == "核心：订单和存储" and len(core["Items"]) == 1, "rescan: the user's description and resources are kept")
check(autos2["app"]["Text"] == "Python 4 个文件", "rescan: an untouched generated description is updated (3 → 4 files)")
check("app/api" in autos2 and arch_scan.link_between(arch(), autos2["app/api"]["Id"], core["Id"]) is not None, "rescan: the new module is added with its link")
check(node_by_title("外部支付") is not None and arch_scan.find_link(arch(), manual_link["Id"]) is not None, "rescan: hand-drawn boxes and links are untouched")
check(arch_scan.find_link(arch(), auto_link["Id"]) is not None and auto_link["Label"] == "调用", "rescan: an auto link keeps the label the user gave it")
api = autos2["app/api"]
check(not any(o is not api and abs(o["X"] - api["X"]) < o["W"] and abs(o["Y"] - api["Y"]) < o["H"] for o in arch()["Nodes"]),
      "rescan: the new box is put in a free spot")
answers[:] = ["删除这些方框"]
click("ArchRescan")
wait_scan()
check(not any(n["Path"] == "scripts" for n in arch()["Nodes"]) and not view().st["Missing"], "rescan: 删除这些方框 removes the gone box")
click("ArchUndo")
check(any(n["Path"] == "scripts" for n in arch()["Nodes"]), "rescan: can be undone")
# 自动方框：打开代码所在的文件夹
view().select("node", core["Id"])
pump(0.05)
check(find("ArchPath").isVisible() and "app/core" in find("ArchPath", QtWidgets.QLabel).text().replace("​", ""), "auto box: the side panel shows its code path")
check(view().panel.minimumSizeHint().width() < 300, "auto box: a long code path wraps instead of widening the side panel")
click("ArchOpenPath")
check(opened[-1] == ("folder", os.path.normpath(str(live / "app" / "core"))), "auto box: 打开文件夹 opens that folder (open_hook)")

# ───────────────────────── 15. AI：arch_read / arch_change ─────────────────────────

from wp.agents import panel_tools, run_context, tools  # noqa: E402
boss, nop = model.find_agent(k, "boss"), model.find_agent(k, "nop")
names = {t["name"] for t in tools.definitions(k, boss)}
check({"arch_read", "arch_change"} <= names and not {"arch_read", "arch_change"} & {t["name"] for t in tools.definitions(k, nop)},
      "ai: only agents with the panel permission get arch_read / arch_change")
ctx = run_context.RunContext(k)
out = tools.execute_full(k, nop, "arch_read", {}, ctx)
check(out["is_error"] and "没有授权" in out["text"], "ai: without the panel permission arch_read is refused")
out = tools.execute_full(k, boss, "arch_read", {}, ctx)
check(not out["is_error"] and "Core" in out["text"] and "外部支付" in out["text"] and "app/core" in out["text"], "ai: arch_read lists the boxes and links")
out = tools.execute_full(k, boss, "arch_read", {"node": "Core"}, ctx)
check(not out["is_error"] and "所有金额用分做单位" in out["text"] and "wiki.example.com" in out["text"], "ai: arch_read with node shows the full notes and urls")
out = tools.execute_full(k, boss, "arch_read", {"query": "四舍五入"}, ctx)
check(not out["is_error"] and "Money rules" in out["text"], "ai: arch_read with query searches the resources")
out = tools.execute_full(k, boss, "panel_overview", {}, ctx)
check("架构图" in out["text"] and "arch_read" in out["text"], "ai: panel_overview points at arch_read for the arch box")
backups = data / "panel-backups"
before_backups = len(list(backups.glob("config-*.json"))) if backups.exists() else 0
changed_events.clear()
asked.clear()
nodes_before = len(arch()["Nodes"])
out = tools.execute_full(k, boss, "arch_change", {"action": "add_node", "title": "消息队列", "kind": "服务", "text": "订单事件都发到这里"}, ctx)
pump(0.2)
mq = node_by_title("消息队列")
check(not asked, "ai: arch_change does not ask: having the tool is the permission (2026-12-06)")
check(not out["is_error"] and mq is not None and mq["Kind"] == "服务" and len(arch()["Nodes"]) == nodes_before + 1, "ai: the box is added at once")
check(len(list(backups.glob("config-*.json"))) == before_backups + 1, "ai: the panel data was backed up first")
check(changed_events == [WID] and mq["Id"] in view().canvas.node_items, "ai: 'arch-changed' is sent and the open canvas redraws")
audit = (data / "audit.log").read_text(encoding="utf-8")
check("Boss" in audit and "加方框「消息队列」" in audit, "ai: the change is in audit.log")
check(any(n["Title"] == "消息队列" for n in saved_arch()["Arch"]["Nodes"]), "ai: the change is saved")
answers[:] = ["拒绝"]
out = tools.execute_full(k, boss, "arch_change", {"action": "attach_item", "node": "消息队列", "type": "file", "value": "C:\\tools\\run.bat"}, ctx)
pump(0.1)
check(any(t == "需要你的确认" and "run.bat" in x and "运行" in x for t, x in asked), "ai: hanging a script on a box still asks first")
check(out["is_error"] and "拒绝" in out["text"] and not mq.get("Items"), "ai: denied → nothing changes")
answers[:] = []
asked.clear()
out = tools.execute_full(k, boss, "arch_change", {"action": "add_link", "node": "Core", "to": "消息队列", "label": "调用"}, ctx)
pump(0.1)
check(not out["is_error"] and arch_scan.link_between(arch(), n1["Id"], mq["Id"])["Label"] == "调用", "ai: add_link")
out = tools.execute_full(k, boss, "arch_change", {"action": "update_link", "node": "Core", "to": "消息队列", "label": "发消息", "reverse": True}, ctx)
pump(0.1)
lk = arch_scan.link_between(arch(), mq["Id"], n1["Id"])
check(not out["is_error"] and lk is not None and lk["Label"] == "发消息", "ai: update_link changes the label and the direction")
out = tools.execute_full(k, boss, "arch_change", {"action": "attach_item", "node": "消息队列", "type": "url", "value": "mq.example.com/admin"}, ctx)
pump(0.1)
check(not out["is_error"] and mq["Items"] and mq["Items"][0]["Value"] == "https://mq.example.com/admin", "ai: attach_item (a url)")
out = tools.execute_full(k, boss, "arch_change", {"action": "attach_item", "node": "消息队列", "type": "url", "value": "javascript:alert(1)"}, ctx)
check(out["is_error"] and len(mq["Items"]) == 1, "ai: a bad url is refused without asking")
out = tools.execute_full(k, boss, "arch_change", {"action": "update_node", "node": "消息队列", "text": "改过的说明", "color": "#16A085"}, ctx)
pump(0.1)
check(not out["is_error"] and mq["Text"] == "改过的说明" and mq["Color"] == "#16A085", "ai: update_node")
out = tools.execute_full(k, boss, "arch_change", {"action": "remove_item", "node": "消息队列", "item": mq["Items"][0]["Id"][:6]}, ctx)
pump(0.1)
check(not out["is_error"] and not mq["Items"], "ai: remove_item")
out = tools.execute_full(k, boss, "arch_change", {"action": "remove_node", "node": "消息队列"}, ctx)
pump(0.1)
check(not out["is_error"] and node_by_title("消息队列") is None and mq["Id"] not in view().canvas.node_items, "ai: remove_node (the canvas redraws)")
out = tools.execute_full(k, boss, "arch_change", {"action": "explode"}, ctx)
check(out["is_error"] and "action 只能是" in out["text"], "ai: an unknown action is refused")
check(not asked and len(list(backups.glob("config-*.json"))) == before_backups + 1,
      "ai: a whole turn of changes asked nothing and backed the panel up once")

# 新的一轮：AI 直接改了几下，画布上的「撤销」一次撤回这一轮的改动
ctx2 = run_context.RunContext(k)
titles_before = sorted(n["Title"] for n in arch()["Nodes"])
for name in ("临时A", "临时B"):
    tools.execute_full(k, boss, "arch_change", {"action": "add_node", "title": name}, ctx2)
    pump(0.1)
tools.execute_full(k, boss, "arch_change", {"action": "add_link", "node": "临时A", "to": "Core", "label": "调用"}, ctx2)
pump(0.2)
check(len(list(backups.glob("config-*.json"))) == before_backups + 2, "ai: the next turn backs up once more")
ub = view().undo_btn
check(ub.isVisible() and "Boss" in ub.text() and "刚才改的图" in ub.text(), f"ai: the canvas offers to undo the AI's changes ({ub.text()})")
ub.click()
pump(0.2)
check(sorted(n["Title"] for n in arch()["Nodes"]) == titles_before and not ub.isVisible(), "ai: one click takes back the whole turn")
check(node_by_title("临时A") is None and not any(n["Title"] == "临时A" for n in saved_arch()["Arch"]["Nodes"]), "ai: …and the undo is saved")
tools.execute_full(k, boss, "arch_change", {"action": "add_node", "title": "临时C"}, ctx2)
pump(0.2)
view().undo()
pump(0.1)
check(node_by_title("临时C") is None, "ai: a later change in the same turn can be undone again")
check(panel_tools.is_panel_tool("arch_change") and "架构图" in panel_tools.describe("arch_read", {}), "ai: the tools are registered in panel_tools")

# ───────────────────────── 没有出过错 ─────────────────────────

check(not k.errors, "no errors were reported while doing all this" + ("" if not k.errors else ": " + k.errors[-1]["detail"][-800:]))
print(f"passed: {passed}  failed: {failed}")
k.window.hide()
pump(0.1)
if junction.exists():
    try:
        os.rmdir(junction)          # 先拿掉联接点，免得删临时文件夹时删到外面去
    except OSError:
        pass
shutil.rmtree(work, ignore_errors=True)
sys.exit(failed)
