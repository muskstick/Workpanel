"""
自测：上级把自己能用的服务器分给直接下级（assign_server，2026-12-27 用户要的：他不常在面板前，要让上级自己分发服务器跑自动化、批量检查）。

规矩：用户在「AI 明细」里打开「允许它把服务器分给直接下级」才有这个工具；任何一台都能分，包括以后新加的（12-28 用户选的，
不要求上级自己有那台）；不能给“完全放开”；用户亲自设的它改不了；只能给直接下级。AI 分的跟着那位上级走：开关关掉 / 下级换了上级 / 上级删掉，就跟着失效。
不开窗口（offscreen），不连真的服务器，不调用任何 AI。

    python py/tests/test_assign_server.py
"""
import os
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = tempfile.mkdtemp(prefix="wp-assign-")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtWidgets  # noqa: E402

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


k = kernel.Kernel(app)
from wp.agents import run_context, runner, server_tools, tools, tools_team  # noqa: E402
from wp.core import model, store  # noqa: E402

store.load(k)
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
c = model.cfg(k)
s1, s2, s3 = model.new_server("香港-5"), model.new_server("香港-7"), model.new_server("LDY")
c["Servers"][:] = [s1, s2, s3]
boss = model.new_agent("香港服务器助手", Servers=[{"ServerId": s1["Id"], "Access": "EditAndRun", "NoConfirm": True},
                                               {"ServerId": s2["Id"], "Access": "ReadOnly"}])
h5 = model.new_agent("香港-5助手", ParentId=boss["Id"])
h7 = model.new_agent("香港-7助手", ParentId=boss["Id"], Servers=[{"ServerId": s2["Id"], "Access": "ReadOnly"}])     # 用户亲自设的
grand = model.new_agent("孙辈", ParentId=h5["Id"])
other = model.new_agent("别的上级")
c["Agents"][:] = [boss, h5, h7, grand, other]
ctx = run_context.RunContext(k)


def call(a, **args):
    return tools.execute_full(k, a, "assign_server", args, ctx)


def names(a):
    return {d["name"] for d in tools.definitions(k, a, run_context.RunContext(k))}


# ───────────────────────── 1. 开关：默认没有 ─────────────────────────

check("assign_server" not in names(boss), "by default a boss has no assign_server tool")
note = runner.team_note(k, boss)
check("「允许它把服务器分给直接下级」" in note and "🌐 服务器" in note,
      "…and its instructions say exactly which switch the user has to tick, and where (so it can point the user there)")
out = call(boss, agent="香港-5助手", server="香港-5", access="read")
check(out["is_error"] and not h5.get("Servers"), "…and calling it anyway changes nothing")
boss["CanAssignServers"] = True
check("assign_server" in names(boss), "after the user turns the switch on, the boss gets assign_server")
check("assign_server" in runner.team_note(k, boss), "…and its instructions mention it")
desc = next(d for d in tools.definitions(k, boss, run_context.RunContext(k)) if d["name"] == "assign_server")
check("「LDY」" in str(desc), "the tool lists the servers there are (including ones the boss itself does not have)")
from wp.connect import tool_relay  # noqa: E402
check("assign_server" in {d["name"] for d in tool_relay.tools_for(k, boss)}, "a boss driven by Claude Code gets it through the relay too")

# ───────────────────────── 2. 分给直接下级：任何一台都行 ─────────────────────────

out = call(boss, agent="香港-5助手", server="香港-5", access="read")
check(not out["is_error"] and server_tools.access_of(k, h5, s1) == 1, "the boss gives 香港-5 to its subordinate as read-only")
g = server_tools._grant(h5, s1)
check(g and g.get("By") == boss["Id"], "the grant records who gave it")
check(any("上级「香港服务器助手」把服务器「香港-5」分给了它" in line for line in
          (store.data_dir() / "audit.log").read_text(encoding="utf-8").splitlines()),
      "it is written in the audit log")
check(any("分给了你" in (m.get("Content") or "") or "分给了它" in (m.get("Content") or "") for m in h5.get("Messages") or []),
      "the subordinate's session says so")
out = call(boss, agent="香港-5助手", server="香港-5", access="run")
check(not out["is_error"] and server_tools.access_of(k, h5, s1) == 3 and not server_tools.unconfirmed(k, h5, s1),
      "up to edit-and-run, but never “fully open” even though the boss's is")
out = call(boss, agent="香港-5助手", server="香港-7", access="edit")
check(not out["is_error"] and server_tools.access_of(k, h5, s2) == 2, "more than the boss's own level is fine now (user chose “all servers”)")
out = call(boss, agent="香港-5助手", server="LDY", access="read")
check(not out["is_error"] and server_tools.access_of(k, h5, s3) == 1, "a server the boss itself does not have can be given too")
s4 = model.new_server("香港-8")
c["Servers"].append(s4)
h8 = model.new_agent("香港-8助手", ParentId=boss["Id"])
c["Agents"].append(h8)
out = call(boss, agent="香港-8助手", server="香港-8", access="run")
check(not out["is_error"] and server_tools.access_of(k, h8, s4) == 3,
      "a server added later goes to a new subordinate without the user touching AI 明细 (the 香港-8 case)")
out = call(boss, agent="香港-5助手", server="香港-9", access="read")
check(out["is_error"] and "「香港-8」" in out["text"], "an unknown server name lists the ones there are")
out = call(boss, agent="香港-7助手", server="香港-7", access="none")
check(out["is_error"] and "用户亲自设的" in out["text"] and server_tools.access_of(k, h7, s2) == 1, "a grant the user set cannot be changed")
out = call(boss, agent="孙辈", server="香港-5", access="read")
check(out["is_error"] and server_tools.access_of(k, grand, s1) == 0, "only direct subordinates")
out = call(boss, agent="香港-5助手", server="香港-5", access="不知道")
check(out["is_error"] and "access 只能是" in out["text"], "an unknown level is refused")

# ───────────────────────── 3. 派活：分了就能派过去 ─────────────────────────

srv, err = tools_team._server_choice(k, h5, "香港-5")
check(srv == "香港-5" and err is None, "after assigning, delegating with server 香港-5 to it is accepted")
srv, err = tools_team._server_choice(k, h7, "香港-5")
check(srv is None and "assign_server" in err, "delegating to someone without it suggests assign_server first")
check("香港-5" in [s.get("Name") for s, _ in server_tools.granted(k, h5)], "the subordinate's server tools see 香港-5")

# ───────────────────────── 4. 跟着上级走 ─────────────────────────

boss["CanAssignServers"] = False
check(server_tools.access_of(k, h5, s1) == 0 and server_tools.access_of(k, h8, s4) == 0, "the user turns the switch off: everything it gave stops working")
boss["CanAssignServers"] = True
check(server_tools.access_of(k, h5, s1) == 3, "turned back on: it works again")
h5["ParentId"] = other["Id"]
check(server_tools.access_of(k, h5, s1) == 0, "the subordinate is moved under another boss: the old boss's grant stops working")
h5["ParentId"] = boss["Id"]
check(server_tools.access_of(k, h5, s1) == 3, "moved back: it works again")
out = call(boss, agent="香港-5助手", server="香港-5", access="none")
check(not out["is_error"] and server_tools._grant(h5, s1) is None, "the boss can take back what it gave")

# ───────────────────────── 5. AI 明细：开关和“上级分的”标记 ─────────────────────────

call(boss, agent="香港-5助手", server="香港-5", access="read")
from wp.ui import board as boards, theme  # noqa: E402
app.setStyleSheet(theme.STYLE)
team = next(s for s in c["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
b = boards.Board(k, team)
b.resize(1600, 1000)
b.show()
pump(0.4)
chart = b.findChild(QtWidgets.QWidget, "OrgView")
chart.focus.show_team("")
pump(0.3)
chart.surface.nodes[h5["Id"]].pick()
pump(0.3)
labels = [w.text() for w in b.findChildren(QtWidgets.QLabel) if w.isVisible() and "香港-5" in w.text()]
check(any("上级「香港服务器助手」分的" in t for t in labels), f"AI 明细 marks the server as given by the boss ({labels[:2]})")
chart.surface.nodes[boss["Id"]].pick()
pump(0.3)
box = b.findChild(QtWidgets.QCheckBox, "AssignServersBox")
check(box is not None and box.isChecked(), "the boss's switch shows as on")
grants = b.findChild(QtWidgets.QWidget, "ServerGrantList")
check(box is not None and grants is not None and box.mapTo(b, box.rect().topLeft()).y() > grants.mapTo(b, grants.rect().topLeft()).y(),
      "the switch sits in the 🌐 server part, under the list of servers (where the user looks when giving servers)")
box.setChecked(False)
pump(0.2)
check(not boss.get("CanAssignServers") and server_tools.access_of(k, h5, s1) == 0, "turning it off in AI 明细 takes effect right away")

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
