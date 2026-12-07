"""
自测（用真的 Claude Code 程序）：上级在一条消息里同时交出两件事，两位下级同时开工，不是一件做完再开始下一件。

真的 claude.exe 连到本机的模拟模型（tools\\mock_server.py），不用登录、不花额度；Claude Code 自己的数据放在一次性的
文件夹里（CLAUDE_CONFIG_DIR），不碰你真正在用的设置和会话。模拟模型收到 CC-PARALLEL:甲,乙 时，在一条回答里交出两个
delegate_task；两位下级（模拟的普通接口模型）收到任务后各等 3 秒再回复。同时开工的话，两位开工的时间差不到 1.5 秒，
整件事 3 秒多就完；排队的话要 6 秒以上。

找 claude.exe：先看环境变量 WORKPANEL_CLAUDE_EXE，再看工作台数据文件夹 py-data\\claude-code、PATH。都没有就跳过。

    python py/tests/test_cc_real_parallel.py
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
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-ccpar-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18871

exe = os.environ.get("WORKPANEL_CLAUDE_EXE") or ""
if not exe:
    for cand in (REPO / "py-data" / "claude-code" / "claude.exe", shutil.which("claude") or ""):
        if cand and Path(cand).is_file():
            exe = str(cand)
            break
if not exe:
    print("SKIP: 找不到 claude.exe（可以用 WORKPANEL_CLAUDE_EXE 指定）")
    sys.exit(0)

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.1):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(work / "ai.log")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    time.sleep(1.0)
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    cc_ai = {"Id": "cc", "Name": "模拟的 Claude Code", "Protocol": "claude-code", "PlanMode": True, "Command": exe,
             "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "mock", "Enabled": True, "SupportsTools": True}
    secret.put(cc_ai, "Env", f"CLAUDE_CONFIG_DIR={work / 'cc-config'}\nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1")
    api_ai = {"Id": "api", "Name": "模拟接口", "Protocol": "openai", "BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock",
              "Enabled": True, "SupportsTools": True}
    c["Ais"][:] = [cc_ai, api_ai]
    boss = model.new_agent("上级", AiId="cc")
    a = model.new_agent("甲", AiId="api", ParentId=boss["Id"])
    b = model.new_agent("乙", AiId="api", ParentId=boss["Id"])
    c["Agents"][:] = [boss, a, b]
    c["RequireReview"] = False

    def first_task(agent):
        m = next((x for x in agent.get("Messages") or [] if x.get("Role") == "user"), None)
        t = model.parse_time(m.get("Time")) if m else None
        return t.timestamp() if t else None

    def run_once():
        for x in (boss, a, b):
            x["Messages"] = []
        boss["AcpSessionId"] = ""
        started = time.time()
        runner.send(k, boss["Id"], "CC-PARALLEL:甲,乙")
        end = time.time() + 150
        while time.time() < end and (model.is_busy(k, boss["Id"]) or time.time() - started < 1):
            pump(0.1)
        final = next((x.get("Content") or "" for x in reversed(boss.get("Messages") or []) if x.get("Role") == "assistant"), "")
        return time.time() - started, first_task(a), first_task(b), final

    # 对照：不给 Claude Code 那个标记时，同一条消息里的两件事排队（证明是标记让它们同时进行）
    from wp.connect import tool_relay  # noqa: E402
    real_listing = tool_relay.listing
    tool_relay.listing = lambda defs: [{key: v for key, v in t.items() if key != "annotations"} for t in real_listing(defs)]
    try:
        took0, ta0, tb0, final0 = run_once()
    finally:
        tool_relay.listing = real_listing
    check(ta0 is not None and tb0 is not None and abs(ta0 - tb0) >= 2.5,
          f"control: without the marker the real program runs them one after another (gap {abs((ta0 or 0) - (tb0 or 0)):.1f} s)")

    took, ta, tb, final = run_once()
    check(ta is not None and tb is not None, f"real claude code: both subordinates got their task ({final[:80]!r})")
    check(ta is not None and tb is not None and abs(ta - tb) < 1.5,
          f"real claude code: both started at the same time (gap {abs((ta or 0) - (tb or 0)):.1f} s; one after another would be 3 s+)")
    check("CC-PARALLEL-DONE results=2" in final, f"real claude code: the boss got both reports back ({final[:80]!r})")
    print(f"      whole job took {took:.1f} s (each subordinate needs 3 s)")
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
