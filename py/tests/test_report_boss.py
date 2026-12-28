"""
自测：下级主动向上级汇报（report_to_boss，2026-12-28 用户要的：他不常看面板，下级巡检发现问题要自己报上去，由上级处理）。

规矩：有上级的主体才有这个工具；交了就接着做，不等回复；上级正忙就排队（存在上级身上，关了工作台也不丢），忙完把排着的几份一起交；
在做上级交下来的事时不能用（结果写进交回的汇报）；一位上级最多积 20 份。
前半段换掉 runner.run_and_wait 只看排队；后半段用 tools\\mock_server.py 假扮 AI（只用 18903 端口）真跑一遍。不连真的 AI。

    python py/tests/test_report_boss.py
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = tempfile.mkdtemp(prefix="wp-report-")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18903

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
from wp.agents import reports, run_context, runner, tools  # noqa: E402
from wp.connect import tool_relay  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

store.load(k)
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
c = model.cfg(k)
boss = model.new_agent("香港服务器助手")
h7 = model.new_agent("香港-7助手", ParentId=boss["Id"])
ldy = model.new_agent("LDY助手", ParentId=boss["Id"])
top = model.new_agent("总管")
boss["ParentId"] = top["Id"]
c["Agents"][:] = [top, boss, h7, ldy]


def names(a):
    return {d["name"] for d in tools.definitions(k, a, run_context.RunContext(k))}


def report(a, text, ctx=None):
    return tools.execute_full(k, a, "report_to_boss", {"report": text}, ctx or run_context.RunContext(k))


# ───────────────────────── 1. 谁有这个工具 ─────────────────────────

check("report_to_boss" in names(h7) and "report_to_boss" in names(boss), "anyone with a boss has report_to_boss")
check("report_to_boss" not in names(top), "the top one (no boss) does not")
note = runner.team_note(k, h7)
check("report_to_boss" in note and "一切正常不要报" in note, "its instructions say when to report (and not to report when all is well)")
check("report_to_boss" in {d["name"] for d in tool_relay.tools_for(k, h7)}, "subordinates driven by Claude Code get it through the relay too")

# ───────────────────────── 2. 不等回复；上级忙就排队 ─────────────────────────

calls = []
gate = threading.Event()
real_run = runner.run_and_wait


def fake_run(k_, agent_id, text, **kw):
    calls.append({"id": agent_id, "text": text, **kw})
    return "已知悉"


runner.run_and_wait = fake_run
out = report(h7, "香港-7 发现可疑项：/tmp/.x 里有不认识的程序")
pump(0.4)
check(not out["is_error"] and "现在就看" in out["text"], "boss idle: the report is handed over at once, the subordinate does not wait")
check(len(calls) == 1 and calls[0]["id"] == boss["Id"] and calls[0].get("peer") and calls[0].get("from_name") == "香港-7助手"
      and "【下级「香港-7助手」主动汇报】" in calls[0]["text"] and "/tmp/.x" in calls[0]["text"],
      "the boss gets a turn with the report, marked as from 香港-7助手 (not as a task from its boss)")
check(not boss.get(reports.KEY), "nothing is left queued")
check(any("主动向上级「香港服务器助手」汇报" in line for line in (store.data_dir() / "audit.log").read_text(encoding="utf-8").splitlines()),
      "it is written in the audit log")

calls.clear()
model.busy(k).add(boss["Id"])           # 上级正在干别的
out1 = report(h7, "第一份：香港-7 有可疑登录")
out2 = report(ldy, "第二份：LDY 的后门进程又出现了")
pump(0.3)
check(not out1["is_error"] and "排在第 1 份" in out1["text"] and "排在第 2 份" in out2["text"], "boss busy: reports queue up, the subordinates still do not wait")
check(not calls and len(boss.get(reports.KEY) or []) == 2, "…and nothing is handed over while it is busy")
store.save(k)
check("第二份：LDY" in (store.data_dir() / "config.json").read_text(encoding="utf-8-sig"), "the queue is saved (not lost if the workbench is closed)")
model.busy(k).discard(boss["Id"])
pump(reports.WAIT_MS / 1000 + 0.8)
check(len(calls) == 1 and "共 2 份" in calls[0]["text"] and "「香港-7助手」" in calls[0]["text"] and "「LDY助手」" in calls[0]["text"],
      "once it is free, the queued reports go over together in one turn")
check(not boss.get(reports.KEY), "…and the queue is empty afterwards")

# 别人刚好抢先开了一轮：放回去，不丢
calls.clear()
tries = {"n": 0}


def racing_run(k_, agent_id, text, **kw):
    tries["n"] += 1
    if tries["n"] == 1:
        raise RuntimeError("正在处理别的任务")
    calls.append({"id": agent_id, "text": text, **kw})
    return ""


runner.run_and_wait = racing_run
report(h7, "抢先的那一份 RACE-1")
pump(1.0)
check(tries["n"] == 2 and len(calls) == 1 and "RACE-1" in calls[0]["text"], "if another turn starts first, the report is put back and handed over later")
runner.run_and_wait = fake_run

# ───────────────────────── 3. 不能用的时候 ─────────────────────────

ctx = run_context.RunContext(k)
ctx.from_agent = boss                   # 它正在做上级交下来的事
out = report(h7, "这件事做完了", ctx)
check(out["is_error"] and "写进你最后的回复里" in out["text"], "while working on a task from its boss: refused (the result goes into its hand-back)")
check(report(h7, "  ")["is_error"], "an empty report is refused")
check(report(h7, "长" * (reports.MAX_TEXT + 1))["is_error"], "a report that is too long is refused")
model.busy(k).add(boss["Id"])
boss[reports.KEY] = [{"From": "LDY助手", "Text": f"旧的 {i}", "Time": model.now_text()} for i in range(reports.MAX_PENDING)]
out = report(h7, "再来一份")
check(out["is_error"] and "积了" in out["text"], f"at most {reports.MAX_PENDING} unread reports pile up at one boss")
boss.pop(reports.KEY, None)
model.busy(k).discard(boss["Id"])
pump(reports.WAIT_MS / 1000 + 0.5)

# ───────────────────────── 4. 关了再开：补交 ─────────────────────────

calls.clear()
boss[reports.KEY] = [{"From": "LDY助手", "FromId": ldy["Id"], "Text": "上次没交出去的 LEFTOVER-1", "Time": model.now_text()}]
reports.start(k)
pump(4.8)
check(len(calls) == 1 and "LEFTOVER-1" in calls[0]["text"], "reports still queued when the workbench closed are handed over after it opens")
runner.run_and_wait = real_run

# ───────────────────────── 5. 真跑一遍：下级报上去，上级在自己的会话里处理 ─────────────────────────


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


work = Path(tempfile.mkdtemp(prefix="wp-report-ai-"))
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(work / "ai.log")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    ai = model.new_ai("mock")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    for a in c["Agents"]:
        a["AiId"] = ai["Id"]
        a["Messages"] = []
    runner.send(k, h7["Id"], "做一次巡检 CMD-REPORTUP")
    end = time.time() + 120
    pump(0.5)
    while time.time() < end and any(model.is_busy(k, x["Id"]) for x in c["Agents"]):
        pump(0.05)
    pump(0.3)
    tool_line = next((m.get("Content") or "" for m in h7["Messages"] if m.get("Role") == "tool" and "主动向上级汇报" in (m.get("Content") or "")), "")
    check("已交出" in tool_line, f"the subordinate called report_to_boss and was told it was handed over ({tool_line[:60]})")
    got = next((m for m in boss["Messages"] if m.get("Role") == "user" and "REPORT-SENTINEL" in (m.get("Content") or "")), None)
    check(got is not None and got.get("From") == "香港-7助手" and got.get("Peer"), "the boss's session has the report, from 香港-7助手")
    after = boss["Messages"][boss["Messages"].index(got) + 1:] if got is not None else []
    check(any(m.get("Role") == "assistant" and (m.get("Content") or "").strip() for m in after), "…and the boss handled it in a turn of its own")
    check(not any(m.get("Role") == "user" and "REPORT-SENTINEL" in (m.get("Content") or "") for m in h7["Messages"][1:]),
          "the subordinate's own session is not filled with the boss's handling")
finally:
    mock.kill()

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
