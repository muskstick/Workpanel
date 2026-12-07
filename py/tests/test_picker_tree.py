"""
自测：选 AI 主体的下拉框是一棵树（2026-12-06 加的；聊天框、定时任务共用 wp.ui.widgets.pickers）。不连 AI。

· 按大项目分组（分组标题不能选），下级缩进在上级下面，小项目的总管旁边标出它管的项目；
· 每一项的文字还是名字、数据还是编号：选中后框里只显示名字，findData / 选中 / “选了谁”都和以前一样；
· 只有一组时不写分组标题（比如只列某个项目的成员）。

    python py/tests/test_picker_tree.py
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-picker-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.core import model, store  # noqa: E402
from wp.ui.widgets import pickers  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(n=10):
    for _ in range(n):
        app.processEvents()


try:
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    c["Agents"][:] = []
    c["Projects"] = []

    def proj(name, parent=None, lead=None, outside=False):
        p = {"Id": "p-" + name, "Name": name, "ParentProjectId": parent["Id"] if parent else "", "LeadId": lead["Id"] if lead else "",
             "LeadOutside": outside, "Folder": "", "X": 0, "Y": 0}
        c["Projects"].append(p)
        return p

    def ag(name, p=None, boss=None):
        a = model.new_agent(name, ParentId=boss["Id"] if boss else "")
        a["ProjectId"] = p["Id"] if p else ""
        c["Agents"].append(a)
        return a

    boss = ag("甲项目总管")
    big = proj("甲项目", lead=boss)
    boss["ProjectId"] = big["Id"]
    analyst = ag("分析员", big, boss)
    analysis = proj("分析组", big, analyst, True)          # 接管：总管住在大项目里
    maker = ag("制作组长", None, boss)
    newmap = proj("制作组", big, maker)                    # 总管住在小项目里
    maker["ProjectId"] = newmap["Id"]
    glm = ag("建模员A", newmap, maker)
    gpt = ag("建模员B", newmap, maker)
    hero = ag("编辑员", analysis, analyst)
    novel = ag("乙项目总管")
    book = proj("乙项目", lead=novel)
    novel["ProjectId"] = book["Id"]
    loner = ag("散兵")

    rows = pickers.agent_tree(k)
    shape = [(r[0], r[1], r[3]) for r in rows]
    check(shape == [("group", "甲项目", 0), ("agent", "甲项目总管", 0), ("agent", "分析员", 1), ("agent", "编辑员", 2),
                    ("agent", "制作组长", 1), ("agent", "建模员A", 2), ("agent", "建模员B", 2),
                    ("group", "乙项目", 0), ("agent", "乙项目总管", 0), ("group", "不在项目里", 0), ("agent", "散兵", 0)],
          f"tree: grouped by big project, subordinates under their boss across sub-projects ({shape})")
    hints = {r[1]: r[5] for r in rows if r[0] == "agent"}
    check(hints["甲项目总管"] == "总管" and hints["分析员"] == "📂 分析组 总管" and hints["制作组长"] == "📂 制作组 总管"
          and hints["建模员A"] == "", f"tree: leads are marked with what they lead ({hints})")
    trail = {r[1]: r[4] for r in rows if r[0] == "agent"}
    check(trail["分析员"] == (False,) and trail["制作组长"] == (True,) and trail["建模员B"] == (True, True),
          "tree: last-child flags for drawing the tree lines")

    box = QtWidgets.QComboBox()
    pickers.refill_agents(k, box, hero["Id"])
    check(box.currentText() == "编辑员" and box.currentData() == hero["Id"], "closed box shows just the name of the chosen agent")
    head = box.model().item(0)
    check(not (head.flags() & QtCore.Qt.ItemFlag.ItemIsSelectable) and not (head.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled),
          "group titles cannot be picked")
    pickers.refill_agents(k, box, "")
    check(box.currentData() == boss["Id"], "with nothing chosen, the first agent (not a title) is selected")
    pickers.refill_agents(k, box, "no-such-id")
    check(box.currentData() is not None, "an unknown id never leaves a title selected")
    check(box.findData(gpt["Id"]) > 0 and box.itemText(box.findData(gpt["Id"])) == "建模员B", "findData / itemText work as before")

    one = QtWidgets.QComboBox()
    pickers.fill_agents(k, one, [maker, glm, gpt], glm["Id"])
    check([one.itemText(i) for i in range(one.count())] == ["制作组长", "建模员A", "建模员B"],
          "a single group (one project's members) has no title row")
    check(one.model().item(1).data(pickers.ROLE_TREE)[0] == 1, "…but is still indented under its boss")

    # 画出来不出错，展开的列表够宽
    w = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(w)
    box.setMaximumWidth(150)
    lay.addWidget(box)
    w.resize(400, 500)
    w.show()
    pump()
    box.showPopup()
    pump(20)
    check(box.view().isVisible() and box.view().minimumWidth() > 150, f"the open list is wider than the box ({box.view().minimumWidth()} px)")
    box.view().window().grab()
    box.hidePopup()

    # 聊天框：从树里选一个下级，会话跟着换
    from wp.ui import board as boards  # noqa: E402
    chat_section = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    b = boards.Board(k, chat_section)
    b.resize(1200, 800)
    b.show()
    pump(20)
    cbox = b.findChild(QtWidgets.QComboBox, "AgentBox")
    check(cbox is not None and cbox.model().item(0).data(pickers.ROLE_KIND) == "group", "the chat's agent box is the tree")
    idx = cbox.findData(gpt["Id"])
    cbox.setCurrentIndex(idx)
    cbox.activated.emit(idx)
    pump(10)
    view = b.findChild(QtWidgets.QWidget, "ChatWidget")
    check(view is not None and view.current is gpt and cbox.currentText() == "建模员B", "picking a nested agent in the chat opens its session")
    cbox.activated.emit(0)          # 点到分组标题（正常点不到）：什么都不变
    pump(5)
    check(view.current is gpt, "a title row picks nobody")
    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
