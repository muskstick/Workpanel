"""
自测：「AI 团队」的三个方框（AI 项目表、AI 团队层级、AI 明细）和 wp.agents.org / projects。
照 C# 版 tools\\projects-test.ps1 的检查来：总监、新建项目（新总管 + 文件夹）、项目的团队图、就地切换团队（“当前团队”和项目表）、
新成员、小项目、挪主体和项目、删除、右键菜单的各项、撤销、团队规则；再加上画布的拖动、连线、双击断开、自动排列，
“完全放开”的警告，以及改了代码重新载入后状态还在。

不开窗口（Qt 的 offscreen），数据放在临时文件夹，对话框由 k.runtime["auto_answer"] 代替用户点。不调用任何 AI。

    python py/tests/test_team.py
"""
import importlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-team-"))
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


# ───────────────────────── 准备：四个主体，一个老板带两个下级，再加一个单独的 ─────────────────────────

config = {
    "Version": 2, "DefaultAiId": "a1", "ShowThinking": True,
    "Ais": [{"Id": "a1", "Name": "mock", "Protocol": "openai", "BaseUrl": "http://127.0.0.1:1/v1", "Model": "m",
             "Enabled": True, "SupportsTools": True}],
    "Agents": [
        {"Id": "boss", "Name": "Boss", "AiId": "a1", "ParentId": "", "X": 300, "Y": 40},
        {"Id": "w1", "Name": "Writer", "AiId": "a1", "ParentId": "boss", "X": 200, "Y": 170},
        {"Id": "w2", "Name": "Tester", "AiId": "a1", "ParentId": "boss", "X": 420, "Y": 170},
        {"Id": "solo", "Name": "Solo", "AiId": "a1", "ParentId": "", "X": 700, "Y": 40},
    ],
    "Servers": [{"Id": "s1", "Name": "web1", "Host": "10.0.0.9", "Port": 22, "User": "deploy", "Auth": "password", "HostKey": ""}],
    "McpServers": [{"Id": "m1", "Name": "files-mcp", "Transport": "stdio", "Command": "mcp-files", "Args": [], "Enabled": True,
                    "AutoApprove": False}],
}
(data / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

k = kernel.Kernel(app)
from wp.core import model, store  # noqa: E402
from wp.ui import board as boards, theme  # noqa: E402

store.load(k)
app.setStyleSheet(theme.STYLE)
asked = []          # 弹过的框：(标题, 正文)
answers = []        # 接下来要点的按钮（空了就点第一个，也就是“确定”）


def auto(title, text, buttons):
    asked.append((title, text))
    if answers:
        a = answers.pop(0)
        return a
    return buttons[0]


k.runtime["auto_answer"] = auto
chats = []
k.bus.on("chat-with", lambda aid: chats.append(aid))

cfg = model.cfg(k)
team_section = next(s for s in cfg["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
team_index = cfg["Sections"].index(team_section)
sections_before = len(cfg["Sections"])

holder = {}


def build():
    """画出 AI 团队那个栏目（和主窗口里一样：一个 board，里面三个方框）。"""
    old = holder.get("board")
    if old is not None:
        old.hide()
        old.deleteLater()
    b = boards.Board(k, team_section)
    b.resize(1700, 1000)
    b.show()
    holder["board"] = b
    pump(0.2)
    return b


b = build()


def find(name, cls=QtWidgets.QWidget):
    return holder["board"].findChild(cls, name)


def chart():
    return find("OrgView")


def ptable():
    return find("OrgProjectsView")


def detail():
    return find("OrgDetailView")


def node(agent_id):
    """画布上代表这个主体的方框（objectName "Agent_<编号>"，和 C# 版的 AutomationId 一样）。"""
    n = find("Agent_" + agent_id, QtWidgets.QFrame)
    return n if n is not None and n.isVisible() else None


def saved():
    return json.loads((data / "config.json").read_text(encoding="utf-8"))


def agent_named(c, name):
    return next((a for a in c["Agents"] if a.get("Name") == name), None)


def agent_by_id(c, id_):
    return next((a for a in c["Agents"] if a.get("Id") == id_), None)


def proj_named(c, name):
    return next((p for p in c["Projects"] if p.get("Name") == name), None)


def shown(name):
    w = find(name)
    return w is not None and w.isVisible()


def team_text():
    return find("TeamBox", QtWidgets.QComboBox).currentText()


def rows():
    return ptable().table.count()


def has_loose_row():
    """项目表里有没有「没放进项目的主体」那一行（按行里记的编号看；删掉的行的小部件可能还没真的销毁）。"""
    t = ptable().table
    return any((t.item(i).data(QtCore.Qt.ItemDataRole.UserRole) or "") == "" for i in range(t.count()))


def show_row(project_id):
    ptable().select_row(project_id)
    pump(0.2)


def pick(agent_id):
    n = node(agent_id)
    if n is not None:
        n.pick()
    pump(0.1)
    return n is not None


def menu(agent_id):
    n = node(agent_id)
    m = n.open_menu() if n is not None else None
    pump(0.1)
    return m


def menu_item(name):
    m = chart().menu
    return m.findChild(QtGui.QAction, name) if m is not None else None


def menu_click(name):
    act = menu_item(name)
    if act is None:
        print("      (menu item not found: " + name + ")")
        return False
    act.trigger()
    if chart().menu is not None:
        chart().menu.hide()
    pump(0.25)
    return True


def set_combo(name, index):
    box = find(name, QtWidgets.QComboBox)
    box.setCurrentIndex(index)
    pump(0.25)
    return box


def combo_texts(name):
    box = find(name, QtWidgets.QComboBox)
    return [box.itemText(i) for i in range(box.count())]


def dialog_filler(**values):
    """「新建项目」对话框：填好、点「创建」（代替用户）。"""
    seen = {}

    def fill(dlg):
        seen["parent"] = dlg.parent_box.currentText()
        if "name" in values:
            dlg.name_box.setText(values["name"])
        seen["folder"] = dlg.folder_box.text()
        if "folder" in values:
            dlg.folder_box.setText(values["folder"])
        if "lead_name" in values:
            dlg.lead_name_box.setText(values["lead_name"])
        if "lead_id" in values:
            for i in range(dlg.lead_box.count()):
                if dlg.lead_box.itemData(i) == values["lead_id"]:
                    dlg.lead_box.setCurrentIndex(i)
        seen["ok"] = dlg.ok()
        seen["problem"] = dlg.problem.text()
    k.runtime["test_dialog"] = fill
    return seen


# ───────────────────────── 1. 还没有项目：团队图和以前一样 ─────────────────────────

check(not shown("ScopeBanner"), "no projects: no banner above the team chart")
check(node("boss") is not None and node("solo") is not None, "no projects: every agent is on the chart")
check(find("ProjectTable") is not None and shown("OrgScroll") and shown("AgentPick"), "team boxes: the AI team section has a project table, the hierarchy and a details box")
check(shown("NewProjectBtn"), "team boxes: the new-project button is in the project table")
# 空白的工作台（没有项目）：项目表只写一句怎么建项目，没有什么特殊的一层——分享给别人时对方看到的就是这样
check(not shown("TeamBox") and find("TeamBox", QtWidgets.QComboBox).count() == 1,
      "blank workbench: no team switcher above the chart (there is only one team)")
check(not shown("ProjectTable") and rows() == 0 and find("ProjRow_loose") is None and shown("NoProjectsNote"),
      "blank workbench: the project table has no rows, only how to make a project")
check(not shown("NewSubProjectBtn") and not shown("ScopeTitle") and not shown("LooseNote"),
      "blank workbench: no sub-project button, no settings below the table")
check(shown("DeepBox") and shown("ReviewBox"), "blank workbench: the team rules are still there")
check(model.cfg(k).get("TopIsProject") is True and not model.cfg(k)["Projects"],
      "blank workbench: the old top-level team upgrade is marked done without making a project")
pick("w1")
check(find("NameBox", QtWidgets.QLineEdit).text() == "Writer", "details box: shows the box picked in the hierarchy")
check(shown("Detail") and not shown("NoSelection"), "details box: the settings are shown once something is picked")

# ───────────────────────── 2. 没有总监了：要谁管几个项目，就建一个项目把它们放进去 ─────────────────────────

check(find("DirectorBox") is None and find("TopNameBox") is None and find("TopFolderBox") is None,
      "no director: the project table has no director or top-level settings")
menu("boss")
check(menu_item("MenuMakeDirector") is None, "no director: a box's menu does not offer 「设为总监」")
chart().menu.hide()

# ───────────────────────── 3. 新项目，新总管、项目文件夹（不加左边栏的栏目） ─────────────────────────

alpha_dir = str(work / "work" / "alpha")
asked.clear()
seen = dialog_filler(name="Alpha", folder=alpha_dir, lead_name="AlphaLead")
QTest.mouseClick(find("NewProjectBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
check(any("还不存在" in t for _, t in asked), "new project: asked whether to create the missing folder")
c = saved()
alpha = proj_named(c, "Alpha")
alpha_lead = agent_named(c, "AlphaLead")
check(alpha is not None and alpha_lead is not None, "new project: saved with its new lead")
check(alpha and alpha_lead and alpha["LeadId"] == alpha_lead["Id"] and alpha_lead["ProjectId"] == alpha["Id"], "new project: the lead belongs to it")
check(alpha_lead and alpha_lead["ParentId"] == "", "new project: its lead reports to you directly (there is no director)")
parts = ",".join(f"{w['Type']}/{w.get('OrgPart') or ''}" for w in c["Sections"][team_index]["Widgets"])
check(parts == "Org/Projects,Org/,Org/Detail" and c.get("TeamSplit"), f"team boxes: saved as three team boxes an older version can read ({parts})")
check(alpha_lead and alpha_lead["WorkDir"] == alpha_dir and os.path.isdir(alpha_dir), "new project: the folder was made and is the lead's work folder")
no_rights = alpha_lead and alpha_lead.get("CodeAccess") in (None, "None") and not alpha_lead.get("AllowCommands") and \
    not alpha_lead.get("FullLocal") and not alpha_lead.get("PanelAccess") and not alpha_lead.get("CanCreateSubordinates")
check(bool(no_rights), "new project: the new lead has no permissions at all")
check(len(c["Sections"]) == sections_before and all(not s.get("ProjectId") for s in c["Sections"]), "new project: no side bar section was added")
check(node(alpha_lead["Id"]) is not None and node("boss") is None, "project chart: the boxes switched to the new project right here (its lead, not the others)")
check(shown("ScopeBanner") and "AlphaLead" in find("ScopeBanner", QtWidgets.QLabel).text(), "project chart: the grey line says who it reports to")
check("Alpha" in team_text(), "team bar: on the project chart it shows the project")
check(find("NewSubProjectBtn").isEnabled() and rows() == 2 and shown("ProjFolderBox"), "project table: the shown project is picked, its settings below")
check(find(f"ProjRow_{alpha['Id']}") is not None, "project table: the project row is findable as ProjRow_<id>")
check(os.path.exists(data / "config.before-projects.json"), "a copy of the settings from before the first project was kept")

# 从画布上面的“当前团队”切换：先到没放进项目的主体，再回到 Alpha，都在这个栏目里
tbx = find("TeamBox", QtWidgets.QComboBox)
check(shown("TeamBox") and tbx.count() == 2 and "Alpha" in tbx.itemText(0) and "没放进项目" in tbx.itemText(1),
      f"team bar: lists Alpha, then the agents not in any project ({[tbx.itemText(i) for i in range(tbx.count())]})")
check(has_loose_row() and (ptable().table.item(rows() - 1).data(QtCore.Qt.ItemDataRole.UserRole) or "") == "",
      "project table: the agents not in any project are the last row")
set_combo("TeamBox", 1)
pump(0.2)
check(node("boss") is not None and node("solo") is not None and "没放进项目" in team_text(),
      "team bar: picking the agents not in any project shows them right here")
check(node(alpha_lead["Id"]) is not None and node(alpha_lead["Id"]).badge.text().startswith("📂"),
      "outside chart: the project is shown by its lead with a 📂 badge")
set_combo("TeamBox", 0)
pump(0.2)
check(node(alpha_lead["Id"]) is not None and node("boss") is None, "team bar: picking Alpha shows its team right here")
# 项目表也一样：点一行，层级和明细换成那个团队
show_row("")
check(node("boss") is not None and "没放进项目" in team_text() and shown("LooseNote") and not shown("ProjNameBox")
      and not find("NewSubProjectBtn").isEnabled(),
      "project table: the row of agents not in any project shows them here; it is not a project (no settings, no sub-project)")
show_row(alpha["Id"])
check(node(alpha_lead["Id"]) is not None and "Alpha" in team_text() and shown("ProjFolderBox"), "project table: clicking Alpha shows its team here, its settings below")
# 关着的“当前团队”按方向键只打开列表，不直接换团队
tb = find("TeamBox", QtWidgets.QComboBox)
QTest.keyClick(tb, QtCore.Qt.Key.Key_Up)
pump(0.2)
check(tb.view().isVisible() and "Alpha" in tb.currentText(), "team bar: an arrow key opens the list instead of switching teams")
tb.hidePopup()
pump(0.2)
check(node(alpha_lead["Id"]) is not None and "Alpha" in team_text(), "team bar: closing the list without picking stays on the same team")
# 鼠标滚轮滚过关着的下拉框不换团队
QtWidgets.QApplication.sendEvent(tb, QtGui.QWheelEvent(QtCore.QPointF(5, 5), QtCore.QPointF(5, 5), QtCore.QPoint(0, 0), QtCore.QPoint(0, -120),
                                                       QtCore.Qt.MouseButton.NoButton, QtCore.Qt.KeyboardModifier.NoModifier,
                                                       QtCore.Qt.ScrollPhase.NoScrollPhase, False))
pump(0.2)
check("Alpha" in team_text(), "team bar: the mouse wheel does not switch teams")

# ───────────────────────── 4. 项目的团队里新建主体：在项目里、归总管管、工作目录填了项目文件夹、没有权限 ─────────────────────────

QTest.mouseClick(find("NewBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
c = saved()
member = next((a for a in c["Agents"] if a.get("ProjectId") == alpha["Id"] and a["Id"] != alpha_lead["Id"]), None)
check(member is not None and member["ParentId"] == alpha_lead["Id"] and member["WorkDir"] == alpha_dir,
      "new member: in the project, under its lead, project folder as work folder")
check(member is not None and member.get("CodeAccess") in (None, "None") and not member.get("AllowCommands"), "new member: no permissions")
check(member is not None and member.get("WorkDirFromProject") is True, "new member: the work folder is marked as filled in from the project")
check(member is not None and find("NameBox", QtWidgets.QLineEdit).text() == member["Name"], "new member: it is picked, the details box shows it")
parents = combo_texts("ParentBox")
offered = sum(1 for p in parents if "AlphaLead" in p) == 1 and not any(n in p for p in parents for n in ("Boss", "Solo", "Writer"))
check(offered, f"new member: superior can only be someone in the same project ({' | '.join(parents)})")
# 名字不能重名：重名的退回去
nb = find("NameBox", QtWidgets.QLineEdit)
nb.selectAll()
QTest.keyClicks(nb, "Writer")
pump(0.1)
check(node(member["Id"]).name.text() == "Writer", "names: typing a name shows on the chart right away")
nb.editingFinished.emit()
pump(0.2)
QTest.mouseClick(find("ArrangeBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
check(agent_by_id(saved(), member["Id"])["Name"] != "Writer" and "名称没有改" in find("DetailTip", QtWidgets.QLabel).text(),
      "names: a duplicate name is put back, and the details box says why")
nb.selectAll()
QTest.keyClicks(nb, "Helper")
nb.editingFinished.emit()
pump(0.2)
check(agent_by_id(saved(), member["Id"])["Name"] == "Helper", "names: a new unique name is kept")

# ───────────────────────── 5. 在 Alpha 里建小项目：文件夹默认在 Alpha 的文件夹里，建好马上显示 ─────────────────────────

seen = dialog_filler(name="Beta", lead_name="BetaLead")
QTest.mouseClick(find("NewSubProjectBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
check("Alpha" in seen.get("parent", ""), "project table: the new sub-project goes inside Alpha unless changed")
c = saved()
beta = proj_named(c, "Beta")
beta_lead = agent_named(c, "BetaLead")
check(beta is not None and beta.get("Folder") == os.path.join(alpha_dir, "Beta"), "sub-project: folder suggested inside the parent's")
check(beta and beta_lead and beta["ParentProjectId"] == alpha["Id"] and beta_lead["ParentId"] == alpha_lead["Id"], "sub-project: its lead reports to the parent's lead")
check(len(c["Sections"]) == sections_before and "Beta" in team_text(), "sub-project: no side bar section; the boxes now show Beta")

# ───────────────────────── 6. 把没放进项目的主体挪进 Alpha（先问） ─────────────────────────

show_row("")
pick("solo")
asked.clear()
set_combo("ProjectBox", 1)                      # （不放进任何项目）、Alpha、Alpha › Beta
pump(0.2)
check(any(t == "挪到别的项目" for t, _ in asked), "move agent: asked first")
c = saved()
solo = agent_named(c, "Solo")
check(solo["ProjectId"] == alpha["Id"] and solo["ParentId"] == alpha_lead["Id"], "move agent: now in Alpha, under its lead")
check(node("solo") is None, "move agent: gone from the chart of agents not in any project")
check(node(beta_lead["Id"]) is None, "outside chart: a sub-project lead is not shown here")

# ───────────────────────── 7. 把 Beta 挪到最外层 ─────────────────────────

show_row(beta["Id"])
places = combo_texts("ParentProjectBox")
check(len(places) == 2 and "最外层" in places[0], f"move project: offers the outermost level and Alpha, not itself ({places})")
asked.clear()
set_combo("ParentProjectBox", 0)
pump(0.2)
check(any(t == "挪动项目" for t, _ in asked), "move project: asked first")
c = saved()
check(not proj_named(c, "Beta")["ParentProjectId"] and agent_named(c, "BetaLead")["ParentId"] == "", "move project out: its lead now reports to you directly")
check(len(c["Sections"]) == sections_before and "Beta" in team_text(), "move project out: still no section, the boxes still show Beta")

# ───────────────────────── 8. 删除：总管不能直接删；删 Alpha 后成员回到项目外面 ─────────────────────────

show_row(alpha["Id"])
pick(alpha_lead["Id"])
asked.clear()
QTest.mouseClick(find("DeleteAgentBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
check(agent_named(saved(), "AlphaLead") is not None and "不能直接删除" in find("DetailTip", QtWidgets.QLabel).text() and not asked,
      "delete: a project lead cannot be deleted directly (and nothing was asked)")
asked.clear()
QTest.mouseClick(find("DeleteProjectBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
check(any(t == "删除项目" for t, _ in asked), "delete project: asked first")
c = saved()
check(proj_named(c, "Alpha") is None and len(c["Sections"]) == sections_before, "delete project: the project is gone, no section was touched")
check("没放进项目" in team_text() and node("boss") is not None, "delete project: the boxes go back to the level it was in (outside any project)")
back = sum(1 for a in c["Agents"] if a["Name"] in ("AlphaLead", "Solo") and not a.get("ProjectId"))
check(back == 2, "delete project: its people are back outside any project, sessions kept")
check(len(c["Agents"]) == 7, f"delete project: no agent was deleted ({len(c['Agents'])})")

# ───────────────────────── 8b. 方框的右键菜单：添加、复制、归类、归纳、转移、删除 ─────────────────────────

show_row("")
c = saved()
solo_boss = agent_named(c, "Solo")["ParentId"]
m = menu("solo")
check(m is not None and menu_item("MenuTitle") is not None and not menu_item("MenuTitle").isEnabled(), "menu: a right-click on a box opens its menu")
names = [a.objectName() for a in m.actions()]
check(all(x in names for x in ("MenuTitle", "MenuChat", "MenuAdd", "MenuClassify", "MenuGather", "MenuBoss", "MenuDelete")),
      f"menu: the usual items are there ({', '.join(n for n in names if n)})")
menu_click("MenuAddSub")
kid = next((a for a in saved()["Agents"] if a.get("ParentId") == "solo"), None)
check(kid is not None and not kid.get("ProjectId") and kid.get("CodeAccess") in (None, "None") and not kid.get("AllowCommands") and not kid.get("FullLocal"),
      "menu add: a new subordinate under Solo, with no permissions")
menu(kid["Id"])
menu_click("MenuAddSub")
grand = next((a for a in saved()["Agents"] if a.get("ParentId") == kid["Id"]), None)
check(grand is not None, "menu add: a subordinate of that subordinate")
menu("solo")
menu_click("MenuCopy")
copy = next((a for a in saved()["Agents"] if a["Name"].startswith("Solo 副本")), None)
check(copy is not None and copy["ParentId"] == solo_boss and copy.get("CodeAccess") in (None, "None") and not copy.get("FullLocal")
      and not copy.get("PanelAccess") and not copy.get("Messages"), "menu copy: same boss, no permissions, no conversation")
# 归类到项目：只挪它自己（下级留在原地，交给它原来的上级），再连同下级一起挪
menu("solo")
asked.clear()
menu_click("MenuClassifyAlone_" + beta["Id"])
pump(0.2)
check(any(t == "挪到别的项目" for t, _ in asked), "menu classify: asked first")
c = saved()
solo = agent_named(c, "Solo")
kid_now = agent_by_id(c, kid["Id"])
check(solo["ProjectId"] == beta["Id"] and solo["ParentId"] == beta_lead["Id"], "menu classify (only itself): Solo is in Beta, under its lead")
check(not kid_now.get("ProjectId") and kid_now["ParentId"] == solo_boss, "menu classify (only itself): its subordinate stayed, now under the old boss")
menu(kid["Id"])
menu_click("MenuClassify_" + beta["Id"])
pump(0.2)
c = saved()
kid_now, grand_now = agent_by_id(c, kid["Id"]), agent_by_id(c, grand["Id"])
check(kid_now["ProjectId"] == beta["Id"] and kid_now["ParentId"] == beta_lead["Id"] and grand_now["ProjectId"] == beta["Id"] and grand_now["ParentId"] == kid["Id"],
      "menu classify (with subordinates): both moved into Beta, still boss and subordinate")
# 归纳：Writer 的同级归到它下面（项目总管直接对你负责，不是它的同级，不动）；撤销一次全部改回来
siblings = [a["Id"] for a in c["Agents"] if a.get("ParentId") == "boss" and a["Id"] not in ("w1", beta_lead["Id"])]
menu("w1")
asked.clear()
menu_click("MenuGatherSiblings")
pump(0.2)
check(any(t == "归纳" for t, _ in asked), "menu gather: asked first")
c = saved()
check(len(siblings) >= 1 and all(agent_by_id(c, x)["ParentId"] == "w1" for x in siblings) and agent_by_id(c, beta_lead["Id"])["ParentId"] == "",
      f"menu gather: the {len(siblings)} siblings of Writer are under it now, the project lead stays")
check(shown("UndoBtn") and "归到" in find("UndoBtn", QtWidgets.QPushButton).text(), "undo: the undo button names the last step")
QTest.mouseClick(find("UndoBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
c = saved()
check(all(agent_by_id(c, x)["ParentId"] == "boss" for x in siblings), "menu gather: one undo puts them all back")
check(not shown("UndoBtn"), "undo: only one step is kept, the button goes away")
# 转移：给 Tester 换上级，再撤销
menu("w2")
menu_click("MenuBoss_w1")
check(agent_named(saved(), "Tester")["ParentId"] == "w1", "menu transfer: Tester reports to Writer now")
QTest.mouseClick(find("UndoBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
check(agent_named(saved(), "Tester")["ParentId"] == "boss", "menu transfer: undo puts its boss back")
# 没放进项目的主体：能归类到项目，没有“设为总监”
menu("boss")
check(menu_item("MenuClassify") is not None and menu_item("MenuClassify").isEnabled(), "menu: an agent outside projects can be classified into a project")
check(menu_item("MenuMakeDirector") is None, "menu: no 「设为总监」 any more")
chart().menu.hide()
# 项目总管：能挪整个项目，不能换上级
menu(beta_lead["Id"])
check(menu_item("MenuMoveProject") is not None and menu_item("MenuMoveProject_top") is not None and not menu_item("MenuMoveProject_top").isEnabled(),
      "menu: a project lead can move its whole project (not to where it already is)")
check(menu_item("MenuOpenProject") is not None, "menu: a project box offers to open the project's team")
chart().menu.hide()
# 删除一个方框，再删一个带下级的（先问；取消就什么都不改）
menu(copy["Id"])
asked.clear()
menu_click("MenuDelete")
pump(0.2)
check(any(t == "删除主体" for t, _ in asked), "menu delete: asked first")
check(agent_by_id(saved(), copy["Id"]) is None, "menu delete: the copy is gone")
show_row(beta["Id"])
menu(kid["Id"])
answers[:] = ["取消"]
menu_click("MenuDeleteAll")
pump(0.2)
check(sum(1 for a in saved()["Agents"] if a["Id"] in (kid["Id"], grand["Id"])) == 2, "menu delete all: Cancel deletes nothing")
menu(kid["Id"])
menu_click("MenuDeleteAll")
pump(0.2)
c = saved()
check(sum(1 for a in c["Agents"] if a["Id"] in (kid["Id"], grand["Id"])) == 0 and len(c["Agents"]) == 7, "menu delete all: it and its subordinate are gone, nobody else")

# ───────────────────────── 画布：拖动、连线、双击断开、自动排列、双击项目方框 ─────────────────────────

show_row("")
surface = chart().surface
w2 = model.find_agent(k, "w2")
x0, y0 = w2["X"], w2["Y"]
surface.node_pressed(w2, QtCore.QPointF(x0 + 10, y0 + 10))
surface.drag_to(QtCore.QPointF(x0 + 60, y0 + 90))
surface.end_drag(QtCore.QPointF(x0 + 60, y0 + 90))
pump(0.1)
c = saved()
check(agent_by_id(c, "w2")["X"] == x0 + 50 and agent_by_id(c, "w2")["Y"] == y0 + 80 and node("w2").x() == int(x0 + 50), "canvas: dragging a box moves it and saves the place")
# 从 Solo… 现在在 Beta 里；用 Tester 的圆点拖到 Writer 身上
w1 = model.find_agent(k, "w1")
surface.dot_pressed(w2, QtCore.QPointF(w2["X"] + 85, w2["Y"] + 65))
surface.drag_to(QtCore.QPointF(w1["X"] + 20, w1["Y"] + 20))
surface.end_drag(QtCore.QPointF(w1["X"] + 20, w1["Y"] + 20))
pump(0.1)
link = menu_item("LinkOtherAsBoss")
check(link is not None and "Writer" in link.text() and "Tester" in link.text(), "canvas: dropping the dot on another box asks who is whose boss")
check(menu_item("LinkFromAsBoss") is not None and menu_item("LinkCancel") is not None, "canvas: both directions and cancel are offered")
menu_click("LinkOtherAsBoss")
check(agent_named(saved(), "Tester")["ParentId"] == "w1", "canvas: picking 'Writer is the boss' links them")
# 双击连线断开
pump(0.1)
hit = None
for child, boss, path, managed in surface.lines():
    if child["Id"] == "w2":
        hit = path.pointAtPercent(0.5)
check(hit is not None, "canvas: the new link is drawn")
if hit is not None:
    QTest.mouseDClick(surface, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, hit.toPoint())
    pump(0.2)
check(not agent_named(saved(), "Tester")["ParentId"] and "已断开" in find("Tip", QtWidgets.QLabel).text(), "canvas: double-clicking a line breaks it")
QTest.mouseClick(find("UndoBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
check(agent_named(saved(), "Tester")["ParentId"] == "w1", "canvas: undo puts the broken link back")
# 最外层项目的总管直接对你负责：画布上没有连到它的线，也就断不了
check(not any(child["Id"] == beta_lead["Id"] for child, _b, _p, _m in surface.lines())
      and agent_named(saved(), "BetaLead")["ParentId"] == "", "canvas: an outermost project's lead has no line here (it reports to you)")
# 自动排列：方框都不重叠，撤销后回到原位
from wp.agents import org  # noqa: E402
before = {a["Id"]: (a["X"], a["Y"]) for a in org.Scene(k, "").boxes}
QTest.mouseClick(find("ArrangeBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
sc = org.Scene(k, "")
overlap = any(a is not o and abs(sc.x(a) - sc.x(o)) < org.NODE_W and abs(sc.y(a) - sc.y(o)) < org.NODE_H for a in sc.boxes for o in sc.boxes)
boss_y, w1_y = sc.y(model.find_agent(k, "boss")), sc.y(model.find_agent(k, "w1"))
check(not overlap and boss_y < w1_y, "arrange: no two boxes overlap, bosses above their subordinates")
QTest.mouseClick(find("UndoBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
after = {a["Id"]: (a["X"], a["Y"]) for a in org.Scene(k, "").boxes}
check(after == before, "arrange: undo puts every box back where it was")
# 双击代表小项目的方框：换成那个项目的团队
bl = node(beta_lead["Id"])
QTest.mouseDClick(bl, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, QtCore.QPoint(20, 20))
pump(0.3)
check("Beta" in team_text() and node("solo") is not None, "canvas: double-clicking a project box opens that project's team")
show_row("")
# 空白处右键菜单
team_menu_mod = importlib.import_module("wp.ui.widgets.team_menu")
team_menu_mod.show_canvas_menu(chart(), QtCore.QPointF(1500, 900))
pump(0.1)
check(menu_item("CanvasNewAgent") is not None and menu_item("CanvasArrange") is not None and menu_item("CanvasNewProject") is not None,
      "canvas menu: new agent here, arrange, new project")
count = len(model.cfg(k)["Agents"])
menu_click("CanvasNewAgent")
new_one = model.cfg(k)["Agents"][-1]
check(len(model.cfg(k)["Agents"]) == count + 1 and abs(new_one["X"] - 1415) <= 220 and node(new_one["Id"]) is not None,
      "canvas menu: a new agent is put near where you clicked")

# ───────────────────────── 明细：完全放开（先警告）、服务器、MCP、额外查看、聊天 ─────────────────────────

pick("w1")
flb = find("FullLocalBox", QtWidgets.QCheckBox)
answers[:] = ["取消"]
asked.clear()
flb.click()
pump(0.2)
check(any(t == "完全放开本机权限" for t, _ in asked) and not model.find_agent(k, "w1").get("FullLocal") and not flb.isChecked(),
      "full access: a warning comes first; Cancel leaves it off")
flb.click()
pump(0.2)
w1 = model.find_agent(k, "w1")
check(w1.get("FullLocal") is True and agent_by_id(saved(), "w1")["FullLocal"] is True, "full access: OK turns it on and saves it")
check((node("w1").full.isVisible() and "本机" in node("w1").full.toolTip()) or
      (node("w1").warn.isVisible() and "没选工作目录" in node("w1").warn.text() and "本机" in node("w1").warn.toolTip()),
      "full access: the box on the chart is marked (with no work folder it says that, and the tooltip still says 完全放开)")
check(not find("CodeBox").isEnabled() and find("CodeBox", QtWidgets.QComboBox).currentIndex() == 3 and find("CmdBox", QtWidgets.QCheckBox).isChecked(),
      "full access: files and commands show the top level and are locked")
check("已完全放开本机权限" in find("CodeSummary", QtWidgets.QLabel).text(), "full access: the summary says so first")
flb.click()
pump(0.2)
check(not model.find_agent(k, "w1").get("FullLocal") and not node("w1").full.isVisible(), "full access: turning it off needs no question")
# 服务器：一台一个下拉框，最后一项“完全放开”先警告
srv = find("SrvGrant0", QtWidgets.QComboBox)
check(srv is not None and srv.count() == 5 and srv.currentIndex() == 0, "servers: one box per server, nothing granted by default")
srv.setCurrentIndex(1)
pump(0.1)
g = next((x for x in model.find_agent(k, "w1")["Servers"] if x["ServerId"] == "s1"), None)
check(g is not None and g["Access"] == "ReadOnly" and not g.get("NoConfirm"), "servers: picking 'read only' grants it")
answers[:] = ["取消"]
asked.clear()
find("SrvGrant0", QtWidgets.QComboBox).setCurrentIndex(4)
pump(0.2)
g = next((x for x in model.find_agent(k, "w1")["Servers"] if x["ServerId"] == "s1"), None)
check(any(t == "完全放开服务器" for t, _ in asked) and g["Access"] == "ReadOnly" and find("SrvGrant0", QtWidgets.QComboBox).currentIndex() == 1,
      "servers: full access asks first; Cancel keeps the old level")
find("SrvGrant0", QtWidgets.QComboBox).setCurrentIndex(4)
pump(0.2)
g = next((x for x in agent_by_id(saved(), "w1")["Servers"] if x["ServerId"] == "s1"), None)
check(g is not None and g["Access"] == "EditAndRun" and g.get("NoConfirm") is True, "servers: OK saves full access (EditAndRun + NoConfirm)")
check(node("w1").full.isVisible() and "web1" in node("w1").full.toolTip(), "servers: the box on the chart is marked too")
check("web1" in find("ServerGrantSummary", QtWidgets.QLabel).text(), "servers: the summary names the fully open server")
find("SrvGrant0", QtWidgets.QComboBox).setCurrentIndex(0)
pump(0.2)
check(not model.find_agent(k, "w1")["Servers"], "servers: 'cannot use' removes the grant")
# MCP、额外查看
mcp = find("Mcp_m1", QtWidgets.QCheckBox)
check(mcp is not None and not mcp.isChecked(), "mcp: listed, not allowed by default")
mcp.click()
pump(0.1)
check(model.find_agent(k, "w1")["McpServerIds"] == ["m1"], "mcp: ticking it allows that service")
grant = find("Grant_boss", QtWidgets.QCheckBox)
check(grant is not None and find("Grant_w2") is None, "session view: its subordinates are not in the extra list, others are")
check(model.find_agent(k, "solo")["ProjectId"] and find("Grant_solo") is None,
      "session view: agents in another big project are not listed (big projects are kept apart)")
grant.click()
pump(0.1)
check(model.find_agent(k, "w1")["ExtraViewIds"] == ["boss"], "session view: an extra grant is saved")
find("Grant_boss", QtWidgets.QCheckBox).click()
pump(0.1)
check(model.find_agent(k, "w1")["ExtraViewIds"] == [], "session view: unticking takes the grant back")
panel = find("PanelBox", QtWidgets.QCheckBox)
panel.click()
pump(0.1)
check(model.find_agent(k, "w1")["PanelAccess"] is True and "改不了" in find("PanelSummary", QtWidgets.QLabel).text(), "panel access: ticking it allows it, the summary lists what stays off-limits")
QTest.mouseClick(find("ChatBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.1)
check(chats == ["w1"], "chat: 'chat with it' asks the main window to switch to a chat box")
# 上级下拉框改上级：和画布上连线一样能撤销
pick("w2")
pb = find("ParentBox", QtWidgets.QComboBox)
idx = next(i for i in range(pb.count()) if pb.itemData(i) == "boss")
pb.setCurrentIndex(idx)
pump(0.2)
check(agent_named(saved(), "Tester")["ParentId"] == "boss" and shown("UndoBtn"), "details box: changing the superior works and can be undone")
check(find("AgentPick", QtWidgets.QComboBox).currentText() == "Tester", "details box: the picker shows the picked agent")

# ───────────────────────── 团队规则 ─────────────────────────

set_combo("SendBackBox", 1)
check(saved()["SendBackLimit"] == 1 and not saved()["SendBackUnlimited"], "review limit: saved")
set_combo("SendBackBox", 8)
check(saved()["SendBackUnlimited"] is True, "review limit: 'no limit' is saved")
find("ReviewBox", QtWidgets.QCheckBox).click()
pump(0.1)
check(saved()["RequireReview"] is False and not find("SendBackBox").isEnabled(), "review: turning it off saves it and locks the limit")
find("ReviewBox", QtWidgets.QCheckBox).click()
pump(0.1)
find("DeepBox", QtWidgets.QCheckBox).click()
pump(0.1)
check(saved()["ViewAllDescendants"] is False and saved()["RequireReview"] is True, "team rules: who sees how deep is saved")
find("DeepBox", QtWidgets.QCheckBox).click()
pump(0.1)

# ───────────────────────── 规矩本身（org / projects） ─────────────────────────

from wp.agents import projects  # noqa: E402
boss, w1, w2 = model.find_agent(k, "boss"), model.find_agent(k, "w1"), model.find_agent(k, "w2")
check(org.can_assign(k, boss, w1) and not org.can_assign(k, w1, boss) and not org.can_assign(k, boss, w2) or w2["ParentId"] == "boss",
      "org: a boss can assign work only to direct subordinates")
check(org.can_view(k, boss, w1) and not org.can_view(k, w1, boss) and org.can_view(k, w1, w1), "org: bosses see subordinates, not the other way round")
check([a["Id"] for a in org.ancestors(k, w1)] == ["boss"], "org: ancestors")
check(projects.link_problem(k, w1, boss) is not None and "圈" in projects.link_problem(k, w1, boss), "projects: a link that would make a circle is refused")
check(not projects.is_director(k, boss) and not model.cfg(k).get("DirectorId"), "projects: there is no director")
check(projects.problems(k) == [], f"projects: no problems in the data ({projects.problems(k)})")
# 读进来时整理：指向不存在的东西的编号清掉，上下级不动
bad = {"Agents": [{"Id": "x1", "Name": "X", "ParentId": "nobody", "ProjectId": "gone"}],
       "Projects": [{"Id": "p1", "Name": "P", "LeadId": "nobody", "ParentProjectId": "p1"},
                    {"Id": "", "Name": "no id"}], "DirectorId": "nobody", "TopIsProject": True,
       "Sections": [{"Name": "s", "Widgets": [{"Type": "Note"}]}]}


class _K:
    runtime = {}
    state = {"config": bad}


bad.update({k2: v for k2, v in config.items() if k2 not in bad})
store.ensure(_K)
check(bad["Agents"][0]["ProjectId"] == "" and bad["Agents"][0]["ParentId"] == "nobody" and len(bad["Projects"]) == 1
      and bad["Projects"][0]["LeadId"] == "" and bad["Projects"][0]["ParentProjectId"] == "" and bad["DirectorId"] == "",
      "repair: dangling ids are cleared on load, superiors are left alone")

# ───────────────────────── 换项目的总管：右键菜单、项目表的「总管」 ─────────────────────────

show_row(beta["Id"])
menu("solo")
asked.clear()
menu_click("MenuMakeLead")
pump(0.2)
c = saved()
check(any(t == "换总管" for t, _ in asked) and proj_named(c, "Beta")["LeadId"] == "solo", "new lead (menu): asked first, then Solo leads Beta")
check(agent_named(c, "BetaLead")["ParentId"] == "solo" and agent_named(c, "Solo")["ParentId"] == "",
      "new lead (menu): the old lead stays in the project under the new one; the new one reports to you directly")
lb = find("LeadBox", QtWidgets.QComboBox)
idx = next(i for i in range(lb.count()) if lb.itemData(i) == beta_lead["Id"])
answers[:] = ["取消"]
lb.setCurrentIndex(idx)
pump(0.3)
lb = find("LeadBox", QtWidgets.QComboBox)
check(proj_named(saved(), "Beta")["LeadId"] == "solo" and lb.itemData(lb.currentIndex()) == "solo",
      "new lead (project table): Cancel changes nothing and puts the box back")
find("LeadBox", QtWidgets.QComboBox).setCurrentIndex(idx)
pump(0.3)
c = saved()
check(proj_named(c, "Beta")["LeadId"] == beta_lead["Id"] and agent_named(c, "Solo")["ParentId"] == beta_lead["Id"]
      and agent_named(c, "BetaLead")["ParentId"] == "", "new lead (project table): OK swaps them back")
check(projects.problems(k) == [], "projects: still no problems after changing leads")
# 项目改名、文件夹（项目表）
pn = find("ProjNameBox", QtWidgets.QLineEdit)
pn.setText("")
pn.editingFinished.emit()
pump(0.1)
check(proj_named(saved(), "Beta") is not None and pn.text() == "Beta" and "不能为空" in find("ProjectsTip", QtWidgets.QLabel).text(),
      "rename project: an empty name is put back")
pn.setText("Beta2")
pn.editingFinished.emit()
pump(0.2)
check(proj_named(saved(), "Beta2") is not None and "Beta2" in team_text(), "rename project: the new name is saved and shown in the team bar")

# ───────────────────────── 旧设置里特殊的「最上层的团队」变成一个普通项目，能删 ─────────────────────────
# 做一份“旧设置”：最上层起了名字、有文件夹、选过总监（boss），最外层有项目 Beta2
c = model.cfg(k)
check(projects.attempt(lambda: projects.set_director(k, boss)).startswith("「"), "old settings: (setting up) Boss is the old-style director")
top_dir = str(work / "work" / "hq")
c.update({"TopIsProject": False, "TopTeamName": "总部", "TopFolder": top_dir, "TopX": 300.0, "TopY": 40.0})
loose_before = [a["Id"] for a in c["Agents"] if not a.get("ProjectId")]
outer_before = [p["Id"] for p in c["Projects"] if not p.get("ParentProjectId")]
bosses_before = {a["Id"]: a.get("ParentId") or "" for a in c["Agents"]}
check(projects.upgrade_top(k) and not projects.upgrade_top(k), "old settings: converted once, and only once")
hq = c["Projects"][0]
check(hq["Name"] == "总部" and hq["Folder"] == top_dir and hq["LeadId"] == "boss" and not hq["ParentProjectId"],
      "old settings: the top level is now a normal project with its name and folder; the old director leads it")
check(all(model.find_agent(k, i)["ProjectId"] == hq["Id"] for i in loose_before) and not projects.loose(k),
      f"old settings: the {len(loose_before)} agents that were not in a project are in it now")
check(all(projects.find(k, i)["ParentProjectId"] == hq["Id"] for i in outer_before), "old settings: the old outermost projects sit inside it")
check(all((a.get("ParentId") or "") == bosses_before[a["Id"]] for a in c["Agents"]), "old settings: nobody's superior changed (no permission changed)")
check(not c.get("DirectorId") and not any(x in c for x in ("TopTeamName", "TopFolder", "TopX", "TopY")), "old settings: the old top-level keys are gone")
check(projects.problems(k) == [], f"old settings: no problems after the change ({projects.problems(k)})")
check(os.path.exists(data / "config.before-top-project.json"), "old settings: a copy of the settings from before the change was kept")
store.save(k)
k.bus.emit("projects-changed")
pump(0.3)
hq_row, b2_row = find("ProjRow_" + hq["Id"]), find("ProjRow_" + proj_named(saved(), "Beta2")["Id"])
check(hq_row is not None and b2_row is not None and b2_row.layout().contentsMargins().left() > hq_row.layout().contentsMargins().left(),
      "project table: the former top level is a normal row, the old projects are indented under it")
check(not has_loose_row(), "project table: no row for agents outside projects (there are none)")
show_row(hq["Id"])
check(find("ProjNameBox", QtWidgets.QLineEdit).text() == "总部" and shown("DeleteProjectBtn") and find("NewSubProjectBtn").isEnabled(),
      "project table: it has a name box, 「删除项目…」 and 「＋ 小项目…」 like any project")
check(find("ProjFolderBox", QtWidgets.QLineEdit).text() == top_dir, "project table: its folder is the old top-level folder")
before_ids = {a["Id"] for a in saved()["Agents"]}
QTest.mouseClick(find("NewBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
fresh = [a for a in saved()["Agents"] if a["Id"] not in before_ids]
check(len(fresh) == 1 and fresh[0].get("ProjectId") == hq["Id"] and fresh[0].get("WorkDir") == top_dir,
      "a new agent made in it gets its folder as work folder")
asked.clear()
QTest.mouseClick(find("DeleteProjectBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
c2 = saved()
check(any(t == "删除项目" for t, _ in asked) and proj_named(c2, "总部") is None, "delete: the former top level can be deleted like any project")
check(not proj_named(c2, "Beta2")["ParentProjectId"] and all(not agent_by_id(c2, i).get("ProjectId") for i in loose_before),
      "delete: its sub-projects move out, its people are back outside any project (nobody deleted)")
check(has_loose_row() and "没放进项目" in team_text(), "delete: the row of agents not in any project is back")
check(projects.problems(k) == [], f"delete: no problems ({projects.problems(k)})")
show_row(proj_named(c2, "Beta2")["Id"])

# ───────────────────────── 接管小项目：它当项目的总管，自己留在原地——两张画布上都有它（右键、拖线、换回里面的总管） ─────────────────────────

beta2 = proj_named(saved(), "Beta2")
show_row(beta2["Id"])
seen = dialog_filler(name="Gamma", lead_name="GammaLead")
QTest.mouseClick(find("NewSubProjectBtn", QtWidgets.QPushButton), QtCore.Qt.MouseButton.LeftButton)
pump(0.3)
c = saved()
gamma, gamma_lead = proj_named(c, "Gamma"), agent_named(c, "GammaLead")
gid, gl = gamma["Id"], gamma_lead["Id"]
beta2_lead_id = proj_named(c, "Beta2")["LeadId"]
check(gamma is not None and gamma["ParentProjectId"] == beta2["Id"] and gamma_lead is not None, "take over: (setting up) Gamma is a sub-project of Beta2")
show_row(beta2["Id"])


def new_member(x, y):
    """在现在看的团队画布上（x, y）处新建一个主体（代替用户点空白处右键 →「在这里新建主体」）。"""
    team_menu_mod.show_canvas_menu(chart(), QtCore.QPointF(x, y))
    pump(0.1)
    menu_click("CanvasNewAgent")
    return model.cfg(k)["Agents"][-1]


def drag_dot(frm, onto):
    """从 frm 方框下面的蓝色圆点拖到 onto（主体或项目方框）上松开。"""
    surface = chart().surface
    sc = surface.scene
    surface.dot_pressed(frm, QtCore.QPointF(sc.x(frm) + 85, sc.y(frm) + 65))
    surface.drag_to(QtCore.QPointF(sc.x(onto) + 20, sc.y(onto) + 20))
    surface.end_drag(QtCore.QPointF(sc.x(onto) + 20, sc.y(onto) + 20))
    pump(0.1)


def up_line(child_id):
    """画布上从这个方框（主体或项目方框）往上连的线：(上级的编号, 是不是跟着项目走的虚线)；没有就是 None。"""
    for child, boss, _path, managed in chart().surface.lines():
        if child["Id"] == child_id:
            return boss["Id"], managed
    return None


def project_box(pid):
    w = find("Project_" + pid, QtWidgets.QFrame)
    return w if w is not None and w.isVisible() else None


def gamma_state():
    c = saved()
    g = proj_named(c, "Gamma")
    return g["LeadId"], bool(g.get("LeadOutside"))


m1 = new_member(1500, 700)
m1_boss = m1.get("ParentId") or ""
check(m1["ProjectId"] == beta2["Id"] and projects.led_by(k, m1) is None, "take over: (setting up) a plain new member of Beta2")
check(up_line(gl) == (beta2_lead_id, True) and project_box(gid) is None,
      "take over: (before) Gamma is drawn as its lead's box under Beta2's lead, no separate project box")
menu(m1["Id"])
take = menu_item("MenuTakeOver_" + gid)
check(take is not None and take.isEnabled() and "Gamma" in take.text(), "take over (menu): a member is offered to take over the sub-project on its chart")
answers[:] = ["取消"]
asked.clear()
menu_click("MenuTakeOver_" + gid)
pump(0.2)
check(any(t == "接管项目" for t, _ in asked) and gamma_state() == (gl, False), "take over (menu): asked first; Cancel changes nothing")
menu(m1["Id"])
asked.clear()
menu_click("MenuTakeOver_" + gid)
pump(0.3)
c = saved()
check(any(t == "接管项目" and "GammaLead" in q and "普通成员" in q for t, q in asked),
      "take over (menu): the question says the old lead becomes a plain member")
check(gamma_state() == (m1["Id"], True), "take over (menu): the member is Gamma's lead now")
check(agent_by_id(c, m1["Id"])["ProjectId"] == beta2["Id"] and (agent_by_id(c, m1["Id"])["ParentId"] or "") == m1_boss,
      "take over (menu): the member itself stays in Beta2 under the same boss")
check(agent_by_id(c, gl)["ProjectId"] == gid and agent_by_id(c, gl)["ParentId"] == m1["Id"] and projects.led_by(k, model.find_agent(k, gl)) is None,
      "take over (menu): the old lead stays in Gamma as a plain member under it")
check(node(m1["Id"]) is not None and node(gl) is None and project_box(gid) is not None and up_line(gid) == (m1["Id"], True),
      "take over (Beta2 chart): its own box stays, and a separate Gamma project box hangs under it")
check("Gamma" in project_box(gid).name.text() and m1["Name"] in project_box(gid).role.text(),
      "take over (Beta2 chart): the project box shows the project and its lead")
check("接管了" in find("Tip", QtWidgets.QLabel).text(), "take over (menu): the result is shown under the chart")
check(projects.problems(k) == [], f"take over: no problems ({projects.problems(k)})")
check(gl in [x["Id"] for x in org.children(k, model.find_agent(k, m1["Id"]))], "take over: it can delegate to the people in Gamma")
menu(m1["Id"])
check(menu_item("MenuTakeOver") is None and menu_item("MenuClassify") is not None and not menu_item("MenuClassify").isEnabled(),
      "take over (menu): a lead cannot take over another project or be moved away")
chart().menu.hide()
# 拖动项目方框、双击打开
sc = chart().surface.scene
gp = model.find_project(k, gid)
x0, y0 = sc.x(gp), sc.y(gp)
chart().surface.node_pressed(gp, QtCore.QPointF(x0 + 10, y0 + 10))
chart().surface.drag_to(QtCore.QPointF(x0 + 70, y0 + 60))
chart().surface.end_drag(QtCore.QPointF(x0 + 70, y0 + 60))
pump(0.1)
check(proj_named(saved(), "Gamma")["X"] == x0 + 60 and proj_named(saved(), "Gamma")["Y"] == y0 + 50, "project box: dragging it moves it and saves the place")
QTest.mouseDClick(project_box(gid), QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, QtCore.QPoint(20, 20))
pump(0.3)
check("Gamma" in team_text(), "project box: double-clicking it opens Gamma's team")
# 打开 Gamma：最上面也是它，原来的总管在它下面；在这里给它加下级，新下级在 Gamma 里
check(node(m1["Id"]) is not None and node(gl) is not None and up_line(gl) == (m1["Id"], False),
      "Gamma chart: the same agent is drawn here too, with the old lead under it")
check(node(m1["Id"]).badge.text() == "总管", "Gamma chart: it is marked as the lead here")
menu(m1["Id"])
menu_click("MenuAddSub")
newbie = model.cfg(k)["Agents"][-1]
check(newbie["ProjectId"] == gid and newbie["ParentId"] == m1["Id"] and node(newbie["Id"]) is not None,
      "Gamma chart: a subordinate added here goes into Gamma, under it")
check(projects.problems(k) == [], f"Gamma chart: no problems ({projects.problems(k)})")
# 拖线：另一个成员的圆点拖到 Gamma 的项目方框上，只有“接管”
show_row(beta2["Id"])
m2 = new_member(1500, 900)
drag_dot(model.find_agent(k, m2["Id"]), model.find_project(k, gid))
link = menu_item("LinkTakeOver")
check(link is not None and link.isEnabled() and m2["Name"] in link.text() and "Gamma" in link.text() and menu_item("LinkOtherAsBoss") is None,
      "take over (line): dropping the dot on the project box offers only to take it over")
menu_click("LinkTakeOver")
pump(0.3)
c = saved()
check(gamma_state() == (m2["Id"], True) and agent_by_id(c, gl)["ParentId"] == m2["Id"] and agent_by_id(c, newbie["Id"])["ParentId"] == m2["Id"]
      and agent_by_id(c, m1["Id"])["ProjectId"] == beta2["Id"],
      "take over (line): the second member leads Gamma; the people the first one managed there move under it; the first stays in Beta2")
check(projects.problems(k) == [], f"take over (line): no problems ({projects.problems(k)})")
# 换回项目里面的总管：打开 Gamma，右键原来的总管「设为总管」
show_row(gid)
menu(gl)
menu_click("MenuMakeLead")
pump(0.3)
c = saved()
check(gamma_state() == (gl, False) and agent_by_id(c, gl)["ParentId"] == beta2_lead_id and agent_by_id(c, newbie["Id"])["ParentId"] == gl
      and agent_by_id(c, m2["Id"])["ProjectId"] == beta2["Id"],
      "back inside: an inside lead again reports to Beta2's lead; the outside one just stops leading Gamma")
show_row(beta2["Id"])
check(project_box(gid) is None and up_line(gl) == (beta2_lead_id, True), "back inside: Gamma is drawn as its lead's box again")
check(projects.problems(k) == [], f"back inside: no problems ({projects.problems(k)})")

# 上一版留下的“负责人”（OwnerId）读进来时变成住在外面的总管，上下级不动
mig = {"Agents": [{"Id": "pl", "Name": "PL", "ProjectId": "P"}, {"Id": "o", "Name": "O", "ProjectId": "P", "ParentId": "pl"},
                  {"Id": "cl", "Name": "CL", "ProjectId": "C", "ParentId": "o"}],
       "Projects": [{"Id": "P", "Name": "P", "LeadId": "pl", "ParentProjectId": ""},
                    {"Id": "C", "Name": "C", "LeadId": "cl", "ParentProjectId": "P", "OwnerId": "o"}],
       "DirectorId": "", "TopIsProject": True, "Sections": [{"Name": "s", "Widgets": [{"Type": "Note"}]}]}


class _KM:
    runtime = {}
    state = {"config": mig}


mig.update({k2: v for k2, v in config.items() if k2 not in mig})
store.ensure(_KM)
cp = next(p for p in mig["Projects"] if p["Id"] == "C")
check(cp["LeadId"] == "o" and cp["LeadOutside"] is True and "OwnerId" not in cp
      and next(a for a in mig["Agents"] if a["Id"] == "o")["ProjectId"] == "P"
      and next(a for a in mig["Agents"] if a["Id"] == "cl")["ParentId"] == "o",
      "repair: last version's owner becomes the project's outside lead, nobody's boss changes")

# ───────────────────────── 找同事商量：「AI 明细」里勾谁，它就能直接找谁 ─────────────────────────

show_row(beta2["Id"])
pick(beta2_lead_id)
pal = newbie["Id"]          # Gamma 里的成员：同一个大项目，又不是它的直接下级
check(model.find_agent(k, gl)["ParentId"] == beta2_lead_id and find("Talk_" + gl) is None,
      "talk: its own direct subordinates are not in the tick list")
check("默认可以直接沟通" in find("TalkDefault", QtWidgets.QLabel).text() and "GammaLead" in find("TalkDefault", QtWidgets.QLabel).text(),
      "talk: the panel says boss and direct subordinates can talk by default, and names them")
talk = find("Talk_" + pal, QtWidgets.QCheckBox)
check(talk is not None and not talk.isChecked(), "talk: other agents in the big project are listed, none allowed by default")
talk.click()
pump(0.2)
check(pal in (agent_by_id(saved(), beta2_lead_id).get("TalkIds") or []), "talk: ticking it saves the permission")
check(beta2_lead_id not in (agent_by_id(saved(), pal).get("TalkIds") or []), "talk: it only goes one way")
from wp.agents import tools_team  # noqa: E402
check(any(t["name"] == "ask_peer" for t in tools_team.team_tools(k, model.find_agent(k, beta2_lead_id))),
      "talk: the agent now has the ask_peer tool")
find("Talk_" + pal, QtWidgets.QCheckBox).click()
pump(0.2)
check(not (agent_by_id(saved(), beta2_lead_id).get("TalkIds") or []) and
      not org.contains(tools_team.peers(k, model.find_agent(k, beta2_lead_id)), model.find_agent(k, pal)),
      "talk: unticking takes the permission away (it can still talk to its own boss / subordinates)")

# ───────────────────────── 大项目之间互相隔离：查看会话、找同事商量都只在同一个大项目里 ─────────────────────────

lead_a = model.find_agent(k, beta2_lead_id)
outsider = next(x for x in model.cfg(k)["Agents"] if not projects.same_team(k, lead_a, x))
check(find("Grant_" + outsider["Id"]) is None and find("Talk_" + outsider["Id"]) is None,
      "isolation: agents outside this big project are in neither list")
check(find("Talk_" + pal, QtWidgets.QCheckBox) is not None and projects.same_team(k, lead_a, model.find_agent(k, pal)),
      "isolation: people in its sub-projects still count as the same big project")
lead_a["ExtraViewIds"], lead_a["TalkIds"] = [outsider["Id"]], [outsider["Id"]]
check(not org.can_view(k, lead_a, outsider) and not org.contains(tools_team.peers(k, lead_a), outsider),
      "isolation: a leftover cross-project grant does not work (no session view, no ask_peer)")
check(projects.prune_grants(k) == 2 and not lead_a["ExtraViewIds"] and not lead_a["TalkIds"],
      "isolation: leftover cross-project grants are cleaned up")
m1_a = model.find_agent(k, m1["Id"])
m1_a["ExtraViewIds"] = [gl]
check(org.can_view(k, m1_a, model.find_agent(k, gl)), "isolation: (setting up) a grant inside the same big project works")
projects.move_agent(k, m1_a, "", True)
check(not agent_by_id(saved(), m1["Id"])["ExtraViewIds"], "isolation: moving it out of the big project drops its grants there")

# ───────────────────────── 本机权限没配好：画布的方框上和「AI 明细」里直接标出来 ─────────────────────────

show_row(beta2["Id"])
wa = model.find_agent(k, beta2_lead_id)
saved_setup = {key: wa.get(key) for key in ("FullLocal", "WorkDir", "CodeAccess", "AllowCommands")}


def setup_mark(**fields):
    wa.update(fields)
    k.bus.emit("agents-changed")
    pump(0.2)
    pick(beta2_lead_id)
    n = node(beta2_lead_id)
    warn = n.warn.text() if n is not None and n.warn.isVisibleTo(n) else ""
    note = find("DirWarn", QtWidgets.QLabel)
    return warn, (note.text() if note is not None and note.isVisibleTo(detail()) else "")


w_, d_ = setup_mark(FullLocal=True, WorkDir="", CodeAccess="None", AllowCommands=False)
check("没选工作目录" in w_ and "只能聊天" in d_, f"setup: permissions on but no work folder is marked on the box and in the details ({w_!r})")
w_, d_ = setup_mark(FullLocal=False, CodeAccess="WriteConfirm", WorkDir=str(work / "不存在的文件夹"))
check("不在了" in w_ and "找不到了" in d_, f"setup: a work folder that is gone is marked ({w_!r})")
drive = os.path.splitdrive(str(work))[0] + "\\"
w_, d_ = setup_mark(FullLocal=True, WorkDir=drive)
check(w_.startswith("⚠ 整个") and "完全放开" in d_, f"setup: a whole drive as work folder is marked, and says it is fully open ({w_!r})")
(work / "proj").mkdir(exist_ok=True)
w_, d_ = setup_mark(FullLocal=True, WorkDir=str(work / "proj"))
check(w_ == "" and d_ == "" and node(beta2_lead_id).full.isVisibleTo(node(beta2_lead_id)),
      "setup: a proper folder shows no warning (the 完全放开 mark is back)")
w_, d_ = setup_mark(FullLocal=False, CodeAccess="None", AllowCommands=False, WorkDir="")
check(w_ == "" and d_ == "", "setup: no local permissions, no folder needed, no warning")
wa.update(saved_setup)
k.bus.emit("agents-changed")
pump(0.1)

# ───────────────────────── 改了代码重新载入：现在看的团队、选中的主体都还在 ─────────────────────────

show_row(beta["Id"])
pick("solo")
for name in ("wp.agents.org", "wp.agents.projects", "wp.ui.team.access", "wp.ui.team.focus", "wp.ui.team.ui", "wp.ui.team.project_dialog",
             "wp.ui.widgets.team_menu", "wp.ui.widgets.team_canvas", "wp.ui.widgets.team_chart", "wp.ui.widgets.team_summaries",
             "wp.ui.widgets.team_detail_fields", "wp.ui.widgets.team_detail", "wp.ui.widgets.team_projects"):
    importlib.reload(sys.modules[name])
build()
check("Beta2" in team_text() and find("NameBox", QtWidgets.QLineEdit).text() == "Solo", "live reload: the shown team and the picked agent survive a reload")
check(node("solo") is not None and node("solo").property("picked") == "true", "live reload: the chart is drawn again with the same selection")

# ───────────────────────── 没有出过错 ─────────────────────────

check(not k.errors, "no errors were reported while doing all this" + ("" if not k.errors else ": " + k.errors[-1]["detail"][-600:]))
print(f"passed: {passed}  failed: {failed}")
holder["board"].deleteLater()
pump(0.1)
shutil.rmtree(work, ignore_errors=True)
sys.exit(failed)
