"""
自测：上级派活时指定服务器（2026-12-27 用户要的“分配一下 AI 用哪台服务器”）。

- 上级的系统提示里写着每位下级能用哪几台服务器、各能做到哪一步；
- delegate_task 多一个 server：只能选用户分配给那位下级的服务器，选了别的就不交出去，并说明它能用哪几台；
- 下级接到的任务前面写明在哪台服务器上做；它的服务器工具没写哪台时，用指定的那台（不改任何权限）；
- 打回重做时还在那台服务器上做。

用 tools\\mock_server.py 当假的 AI；服务器只到“选哪台”为止，不真的连（指纹没确认，工具会先拒绝）。不调用任何真的 AI。

    python py/tests/test_server_route.py
"""
import atexit
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-route-"))
data = work / "data"
data.mkdir()
os.environ["WORKPANEL_PY_DATA"] = str(data)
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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
LOG = work / "ai.log"
proc = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(LOG)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)


def cleanup():
    try:
        proc.kill()
    except Exception:
        pass
    shutil.rmtree(work, ignore_errors=True)


atexit.register(cleanup)
end = time.time() + 10
while time.time() < end:
    try:
        with socket.create_connection(("127.0.0.1", PORT), 0.3):
            break
    except OSError:
        time.sleep(0.1)

k = kernel.Kernel(app)
from wp.agents import run_context, runner, server_tools, tools  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

store.load(k)
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
c = model.cfg(k)
ai = model.new_ai("mock-openai", "openai")
ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
secret.put(ai, "ApiKey", "sk-test-not-real")
c["Ais"].append(ai)
yue1, yue2, c1 = model.new_server("越-1"), model.new_server("越-2"), model.new_server("C1")
for s in (yue1, yue2, c1):
    s.update({"Host": "127.0.0.1", "Port": free_port()})      # 没人在听的端口：真连也连不上
c["Servers"][:] = [yue1, yue2, c1]
boss = model.new_agent("总管", AiId=ai["Id"])
ops = model.new_agent("运维", AiId=ai["Id"], ParentId=boss["Id"],
                      Servers=[{"ServerId": yue1["Id"], "Access": "ReadOnly"}, {"ServerId": yue2["Id"], "Access": "EditAndRun"}])
writer = model.new_agent("写手", AiId=ai["Id"], ParentId=boss["Id"])
c["Agents"][:] = [boss, ops, writer]
c["RequireReview"] = False

# ───────────────────────── 1. 上级看得到下级能用哪几台 ─────────────────────────

note = runner.team_note(k, boss)
check("「运维」" in note and "「越-1」只能查看" in note and "「越-2」可以改文件、运行命令" in note,
      "the boss is told which servers each subordinate can use, and how far")
check("服务器：没有分配" in note.split("「写手」", 1)[1].split("\n", 1)[0], "…and that 写手 has none")
check("server 写明去哪台" in note, "…and how to name the server when delegating")
defs = {d["name"]: d for d in tools.definitions(k, boss, run_context.RunContext(k))}
check("server" in defs["delegate_task"]["parameters"]["properties"], "delegate_task has a server parameter")

# ───────────────────────── 2. 只能选下级能用的服务器 ─────────────────────────

ctx = run_context.RunContext(k)
out = tools.execute_full(k, boss, "delegate_task", {"agent": "运维", "task": "看看站点", "server": "C1"}, ctx)
check(out["is_error"] and "没有把服务器「C1」分配给「运维」" in out["text"] and "「越-2」" in out["text"] and not ops.get("Messages"),
      "a server the subordinate has no access to: not delegated, it says which ones it can use")
out = tools.execute_full(k, boss, "delegate_task", {"agent": "写手", "task": "看看站点", "server": "越-2"}, ctx)
check(out["is_error"] and "一台都没有" in out["text"], "a subordinate with no servers at all: not delegated")
out = tools.execute_full(k, boss, "delegate_task", {"agent": "运维", "task": "看看站点", "server": "不存在"}, ctx)
check(out["is_error"] and "没有名叫「不存在」的服务器" in out["text"], "an unknown server name: not delegated")
check(not ops.get("Servers") or len(ops["Servers"]) == 2 and not writer.get("Servers"), "nobody's server permissions changed")

# ───────────────────────── 3. 选对了：任务写明在哪台做 ─────────────────────────

out = tools.execute_full(k, boss, "delegate_task", {"agent": "运维", "task": "检查站点的解析还在不在", "server": "越-2"}, ctx)
first = next((m for m in ops.get("Messages") or [] if m.get("Role") == "user"), {})
check(not out["is_error"] and first.get("Content", "").startswith("【这件事在服务器「越-2」上做】") and "检查站点的解析" in first.get("Content", ""),
      "delegated: the subordinate's task starts by naming the server")

# ───────────────────────── 4. 下级的服务器工具：没写哪台时用指定的那台 ─────────────────────────

sub = run_context.RunContext(k)
out = server_tools.execute_outcome(k, ops, "server_list_files", {"path": "/"}, sub, audit=False)
check("不止一台" in out["text"], "without a named server and nothing assigned, it still asks which one (two servers)")


class Live:
    server = "越-2"


sub.live = Live()
out = server_tools.execute_outcome(k, ops, "server_list_files", {"path": "/"}, sub.step(), audit=False)
check("不止一台" not in out["text"] and "越-2" in out["text"], f"with 越-2 assigned, it goes to 越-2 ({out['text'][:60]}…)")
out = server_tools.execute_outcome(k, ops, "server_list_files", {"path": "/", "server": "越-1"}, sub, audit=False)
check("越-1" in out["text"] and "不止一台" not in out["text"], "naming another server it has access to still works")
out = server_tools.execute_outcome(k, ops, "server_list_files", {"path": "/", "server": "C1"}, sub, audit=False)
check("没有分配给你" in out["text"], "a server it was never given is still refused (permissions unchanged)")

# ───────────────────────── 5. 打回重做：还在那台服务器上 ─────────────────────────

c["RequireReview"] = True
ops["Messages"] = []
ctx2 = run_context.RunContext(k)            # 上级验收在这之前打开了：这件事要验收
out = tools.execute_full(k, boss, "delegate_task", {"agent": "运维", "task": "清理旧日志", "server": "越-2"}, ctx2)
item = ctx2.job.last(boss["Id"], ops["Id"])
check(not out["is_error"] and item is not None and item.get("server") == "越-2", "the job remembers the server for a redo")
seen = {}
real = runner.run_and_wait


def spy(*a, **kw):
    seen.update(kw)
    return real(*a, **kw)


runner.run_and_wait = spy
out = tools.execute_full(k, boss, "send_back", {"agent": "运维", "problems": "日志没清干净"}, ctx2)
runner.run_and_wait = real
check(seen.get("server") == "越-2", "sending it back keeps it on 越-2")

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
