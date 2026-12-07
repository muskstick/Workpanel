"""
自测：「项目架构图」方框（ProjectArch，栏目「栏目架构图」）—— 跟着「AI 团队」里的项目走，每个项目一张架构图。

读设置时补上这个栏目；第一次看有项目文件夹的项目自动生成；换项目换图、各自的图互不影响；「AI 团队」里换团队这里跟着换；
项目改名、新建、删除跟着变；「用项目文件夹生成」更新；存盘的写法 C# 版读得懂；AI 的 arch_read / arch_change 用 project 参数。
不开窗口（offscreen），数据和示例代码都放临时文件夹，不调用任何 AI。

    python py/tests/test_project_arch.py
"""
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
work = Path(tempfile.mkdtemp(prefix="wp-projarch-"))
data = work / "data"
data.mkdir()
os.environ["WORKPANEL_PY_DATA"] = str(data)
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtWidgets  # noqa: E402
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


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


# 一个小小的 Python 项目：app/main.py 用 app/core，app/core 用 app/util
code = work / "alpha"
for folder in ("app", "app/core", "app/util"):
    (code / folder).mkdir(parents=True, exist_ok=True)
    (code / folder / "__init__.py").write_text("", encoding="utf-8")
(code / "app" / "main.py").write_text("from app.core import engine\n", encoding="utf-8")
(code / "app" / "core" / "engine.py").write_text("from app.util import helpers\n", encoding="utf-8")
(code / "app" / "util" / "helpers.py").write_text("X = 1\n", encoding="utf-8")

config = {
    "Version": 2, "Ais": [],
    "Agents": [{"Id": "lead_a", "Name": "AlphaLead", "ProjectId": "pa", "ParentId": "", "X": 40, "Y": 40, "PanelAccess": True},
               {"Id": "lead_b", "Name": "BetaLead", "ProjectId": "pb", "ParentId": "lead_a", "X": 40, "Y": 40}],
    "Projects": [{"Id": "pa", "Name": "Alpha", "Folder": str(code), "LeadId": "lead_a", "ParentProjectId": "", "X": 40, "Y": 40},
                 {"Id": "pb", "Name": "Beta", "Folder": "", "LeadId": "lead_b", "ParentProjectId": "pa", "X": 300, "Y": 40}],
    "TopIsProject": True,
    "Sections": [{"Id": "s1", "Name": "总览", "Icon": "🏠", "Widgets": [{"Id": "n1", "Type": "Note", "Title": "随手记", "Col": 0, "Row": 0, "W": 8, "H": 8}]}],
}
(data / "config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")

k = kernel.Kernel(app)
from wp.agents import projects  # noqa: E402
from wp.core import model, store  # noqa: E402
from wp.ui import board as boards, theme  # noqa: E402
from wp.ui.widgets import arch_scan  # noqa: E402

store.load(k)
app.setStyleSheet(theme.STYLE)
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
c = model.cfg(k)

# ───────────────────────── 1. 补上栏目 ─────────────────────────

sec = next((s for s in c["Sections"] if s.get("Name") == "栏目架构图"), None)
w = sec["Widgets"][0] if sec else {}
check(sec is not None and model.kind_of(w) == "ProjectArch", "load: the 「栏目架构图」 section is added with a project-architecture box")
check(w.get("Type") == "Note" and w.get("Part") == "ProjectArch", "it is saved as a Note + Part, so the old C# version can still read the file")
store.upgrade(k)
check(sum(1 for s in c["Sections"] if s.get("Name") == "栏目架构图") == 1, "it is added only once")
check(not any(model.kind_of(x) == "Arch" for s in c["Sections"] for x in s["Widgets"]) and c.get("SingleArchSection"),
      "only one architecture section: the empty plain 架构图 section is not kept next to it")

b = boards.Board(k, sec)
b.resize(1600, 900)
b.show()
pump(0.4)
pv = b.findChild(QtWidgets.QWidget, "ProjectArchView")
box = b.findChild(QtWidgets.QComboBox, "ProjectArchBox")
items = [box.itemText(i) for i in range(box.count())]
check(len(items) == 2 and "Alpha" in items[0] and "Beta" in items[1] and items[1].startswith("　"),
      f"the project list is the AI team's projects, sub-projects indented ({items})")
check(pv.shown == "pa" and "Alpha" in box.currentText(), "it starts on the first project")

# ───────────────────────── 2. 第一次看：用项目文件夹自动生成 ─────────────────────────

sheet_a = w["ProjectArchs"]["pa"]
done = wait_until(lambda: len(sheet_a["Arch"]["Nodes"]) >= 3 and arch_scan.job(k, pv.view.wid) is None, 30)
titles = {n["Title"] for n in sheet_a["Arch"]["Nodes"]}
check(done and sheet_a.get("AutoScanned") and sheet_a["Arch"]["Source"]["Folder"] == str(code),
      f"first look: Alpha's diagram is made from its project folder ({sorted(titles)})")
check(len(sheet_a["Arch"]["Links"]) >= 2, f"…with the links between modules ({len(sheet_a['Arch']['Links'])})")
check(str(code) in b.findChild(QtWidgets.QLabel, "ProjectArchFolder").text(), "the project folder is shown above the diagram")
wait_until(lambda: b.findChild(QtWidgets.QPushButton, "ProjectArchScan").isEnabled(), 5)
check(b.findChild(QtWidgets.QPushButton, "ProjectArchScan").isEnabled(), "「用项目文件夹生成」 is ready again after the scan")

# ───────────────────────── 3. 换项目：各自的图 ─────────────────────────

pv.select("pb")
pump(0.3)
sheet_b = w["ProjectArchs"]["pb"]
check(pv.shown == "pb" and not sheet_b["Arch"]["Nodes"], "Beta has its own (empty) diagram")
check("还没有项目文件夹" in b.findChild(QtWidgets.QLabel, "ProjectArchFolder").text() and
      not b.findChild(QtWidgets.QPushButton, "ProjectArchScan").isEnabled(), "a project without a folder says so; the generate button is off")
check(not sheet_b.get("AutoScanned"), "nothing is scanned for a project without a folder")
pv.view.add_node_at(100, 100, rename=False, title="手画的方框")
pump(0.1)
check(len(sheet_b["Arch"]["Nodes"]) == 1 and len(sheet_a["Arch"]["Nodes"]) == len(titles), "drawing in Beta does not touch Alpha")
pv.select("pa")
pump(0.3)
check(len(pv.view.arch["Nodes"]) == len(titles) and pv.view.wid == "%s:pa" % w["Id"], "back to Alpha: its diagram is still there")
check(w.get("ProjectId") == "pa", "the box remembers the project last looked at")

# ───────────────────────── 4. 跟着「AI 团队」 ─────────────────────────

k.bus.emit("team-show", "some-team-section", "pb")
pump(0.3)
check(pv.shown == "pb" and "Beta" in box.currentText(), "switching to Beta in the AI team switches the diagram too")
k.bus.emit("team-show", "some-team-section", "")
pump(0.2)
check(pv.shown == "pb", "switching the AI team to agents outside projects leaves the diagram alone")
projects.rename(k, projects.find(k, "pa"), "Alpha2")
pump(0.2)
check(any("Alpha2" in box.itemText(i) for i in range(box.count())), "renaming a project renames it here")
new = projects.create(k, projects.new_request(name="Gamma", new_lead_name="GammaLead"))
pump(0.3)
check(box.count() == 3 and any("Gamma" in box.itemText(i) for i in range(box.count())), "a new project shows up here")
check(pv.shown == "pb", "…without switching away from the one being looked at")
projects.delete(k, projects.find(k, "pb"))
pump(0.3)
check(box.count() == 2 and pv.shown in ("pa", new["Id"]) and "pb" in w["ProjectArchs"],
      "deleting the project shown switches to another one; its diagram stays in the data")

# ───────────────────────── 4b. 右边的聊天：只能选这个项目的 AI ─────────────────────────

chat = b.findChild(QtWidgets.QWidget, "ChatWidget")
cw = next(x for x in sec["Widgets"] if model.kind_of(x) == "Chat")
check(cw.get("ProjectOnly") and cw["Col"] == 16 and cw["W"] == 8 and w["W"] == 16,
      "the section has a chat on the right of the diagram that only offers the project's AI")
agent_box = chat.findChild(QtWidgets.QComboBox, "AgentBox")


def offered():
    return {agent_box.itemText(i) for i in range(agent_box.count())}


def members(pid):
    return {a["Name"] for a in c["Agents"] if a.get("ProjectId") == pid}


pv.select("pa")
pump(0.3)
check(offered() == members("pa") and chat.current is not None and chat.current.get("ProjectId") == "pa",
      f"the chat offers exactly Alpha's members ({sorted(offered())})")
helper = model.new_agent("AlphaHelper", ProjectId="pa", ParentId="lead_a")
outsider = model.new_agent("Outsider")
c["Agents"] += [helper, outsider]
k.bus.emit("agents-changed")
pump(0.2)
check("AlphaHelper" in offered() and "Outsider" not in offered(), "a new member shows up; an agent outside the project does not")
idx = agent_box.findData(helper["Id"])
agent_box.setCurrentIndex(idx)
agent_box.activated.emit(idx)
pump(0.2)
check(chat.current is helper and cw["AgentId"] == helper["Id"], "picking a member shows its session")
check("项目「Alpha2」" in (chat.info._full or ""), f"the chat says which project it is for ({chat.info._full})")
pv.select(new["Id"])
pump(0.3)
check(offered() == members(new["Id"]) == {"GammaLead"} and chat.current.get("Name") == "GammaLead",
      "switching the diagram to Gamma switches the chat to Gamma's AI (its lead)")
pv.select("pa")
pump(0.3)
check(chat.current is helper, "back to Alpha: the member picked last time is picked again")
helper["ProjectId"] = new["Id"]
k.bus.emit("agents-changed")
pump(0.2)
check(chat.current is not helper and chat.current.get("ProjectId") == "pa" and "AlphaHelper" not in offered(),
      "a member moved to another project leaves this chat; it switches to someone in the project")
helper["ProjectId"] = "pa"
k.bus.emit("agents-changed")
before_agent = cw["AgentId"]
k.bus.emit("chat-with", outsider["Id"])
pump(0.3)
check(cw["AgentId"] == before_agent, "「和它聊天」 does not put an outside agent into the project chat")

# ───────────────────────── 5. 用项目文件夹重新生成 ─────────────────────────

pv.select("pa")
pump(0.3)
(code / "app" / "api").mkdir()
(code / "app" / "api" / "__init__.py").write_text("", encoding="utf-8")
(code / "app" / "api" / "routes.py").write_text("from app.core import engine\n", encoding="utf-8")
before = len(sheet_a["Arch"]["Nodes"])
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "ProjectArchScan"), QtCore.Qt.MouseButton.LeftButton)
pump(0.1)
check(not b.findChild(QtWidgets.QPushButton, "ProjectArchScan").isEnabled(), "while scanning the button is off")
wait_until(lambda: len(sheet_a["Arch"]["Nodes"]) > before and arch_scan.job(k, pv.view.wid) is None, 30)
check(len(sheet_a["Arch"]["Nodes"]) > before, f"「用项目文件夹生成」 adds the new module ({before} → {len(sheet_a['Arch']['Nodes'])})")

# ───────────────────────── 6. 存盘、AI 工具 ─────────────────────────

store.save(k)
saved = json.loads(store.config_path().read_text(encoding="utf-8-sig"))
sw = next(x for s in saved["Sections"] for x in s["Widgets"] if x["Id"] == w["Id"])
check(set(sw["ProjectArchs"]) >= {"pa", "pb"} and sw["ProjectArchs"]["pa"]["Arch"]["Nodes"], "each project's diagram is saved in the box")

from wp.agents import run_context, tools  # noqa: E402
lead = model.find_agent(k, "lead_a")
ctx = run_context.RunContext(k)
out = tools.execute_full(k, lead, "arch_read", {"widget": "栏目架构图", "project": "Alpha2"}, ctx)
check(not out["is_error"] and "core" in out["text"].lower(), "ai: arch_read with project reads that project's diagram")
out = tools.execute_full(k, lead, "arch_read", {"widget": w["Id"][:8], "project": "Beta"}, ctx)
check(out["is_error"], "ai: a deleted project's diagram is not offered")
out = tools.execute_full(k, lead, "arch_read", {"widget": w["Id"][:8], "project": "不存在"}, ctx)
check(out["is_error"] and "Alpha2" in out["text"], "ai: an unknown project is refused and the projects are listed")
from wp.core import templates  # noqa: E402
c["Sections"].append(templates.arch("普通架构图"))      # 用户自己从「添加栏目」加一个普通的架构图
out = tools.execute_full(k, lead, "arch_read", {"project": "Alpha2"}, ctx)
check(not out["is_error"] and "core" in out["text"].lower(), "ai: with only project given, the project-architecture box is used")
out = tools.execute_full(k, lead, "arch_read", {}, ctx)
check(not out["is_error"] and "core" not in out["text"].lower(), "ai: with nothing given, the plain 架构图 box is used (as before)")
out = tools.execute_full(k, lead, "arch_change", {"widget": "栏目架构图", "project": "Alpha2", "action": "add_node", "title": "AI 加的方框"}, ctx)
pump(0.3)
check(not out["is_error"] and any(n["Title"] == "AI 加的方框" for n in sheet_a["Arch"]["Nodes"]), "ai: arch_change (asked first) changes that project's diagram")
check(any(n["Title"] == "AI 加的方框" for n in pv.view.arch["Nodes"]) and
      any(n["Title"] == "AI 加的方框" for n in [pv.view.node(i) for i in pv.view.canvas.node_items] if n),
      "ai: the open diagram redraws")
out = tools.execute_full(k, lead, "panel_overview", {}, ctx)
check("项目架构图" in out["text"] and "project" in out["text"], "ai: panel_overview explains the box and the project parameter")

# 没开面板权限：只有项目架构图的两个工具，只能碰自己大项目里的项目，每次修改照样先问
from wp.agents import panel_tools  # noqa: E402
helper = model.find_agent(k, "lead_b")
helper["PanelAccess"] = False
own = projects.of(k, helper)
names = [t["name"] for t in tools.definitions(k, helper)]
check(own is not None and "arch_read" in names and "arch_change" in names and "panel_overview" not in names and "panel_note" not in names,
      "no panel access: only the two project-architecture tools")
check("项目架构图" in panel_tools.brief(k, helper) and own["Name"] in panel_tools.brief(k, helper),
      "no panel access: its instructions say it may use its own big project's diagrams")
out = tools.execute_full(k, helper, "arch_read", {}, ctx)
check(not out["is_error"] and own["Name"] in out["text"], "no panel access: with nothing given it reads its own project's diagram (not the plain one)")
out = tools.execute_full(k, helper, "arch_read", {"widget": "普通架构图"}, ctx)
check(out["is_error"] and "修改面板的权限" in out["text"], "no panel access: the plain 架构图 box is refused")
out = tools.execute_full(k, helper, "arch_change", {"action": "add_node", "title": "没权限也能加"}, ctx)
pump(0.3)
check(not out["is_error"] and any(n["Title"] == "没权限也能加" for n in w["ProjectArchs"][own["Id"]]["Arch"]["Nodes"]),
      "no panel access: arch_change on its own project's diagram works (asked first)")
out = tools.execute_full(k, helper, "panel_overview", {}, ctx)
check(out["is_error"] and ("没有授权使用 panel_overview" in out["text"] or "修改面板的权限" in out["text"]),
      "no panel access: the other panel tools are still refused")
projects.create(k, projects.new_request("别的大项目", "", "", None, "别的总管"))
out = tools.execute_full(k, helper, "arch_read", {"project": "别的大项目"}, ctx)
check(out["is_error"] and "别的大项目" not in out["text"].split("能选的项目")[-1],
      "no panel access: a project in another big project is refused and not even listed")
loose = model.new_agent("项目外的")
c["Agents"].append(loose)
check(not [t for t in tools.definitions(k, loose) if t["name"].startswith("arch_")],
      "no panel access and not in any project: no architecture tools")

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
shutil.rmtree(work, ignore_errors=True)
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
