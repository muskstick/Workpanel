"""
自测（用真的 Claude Code 程序）：Claude Code 驱动的主体和普通接口的主体之间传图片。

真的 claude.exe 连到本机的模拟模型（tools\\mock_server.py），不用登录、不花额度；Claude Code 自己的数据放在一次性的
文件夹里（CLAUDE_CONFIG_DIR），不碰你真正在用的设置和会话。模拟模型数一数每次请求里真的有几张图片：

1. Claude Code 当上级：派活时附图（delegate_task 的 images）→ 下级（普通接口）的模型看到 1 张；
2. Claude Code 当上级：下级汇报里 ![说明](路径) 的图 → 经工作台的工具结果（MCP 图片块）交到 Claude Code，它的模型看到 1 张；
3. Claude Code 当下级：上级（普通接口）派活附的图 → Claude Code 的模型看到 1 张；
4. Claude Code 当下级：它汇报里写的图 → 上级（普通接口）的模型看到 1 张。

找 claude.exe：先看环境变量 WORKPANEL_CLAUDE_EXE，再看工作台数据文件夹 py-data\\claude-code、PATH。都没有就跳过。

    python py/tests/test_cc_real_images.py
"""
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
work = Path(tempfile.mkdtemp(prefix="wp-ccimg-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18875

exe = os.environ.get("WORKPANEL_CLAUDE_EXE") or ""
if not exe:
    for cand in (REPO / "py-data" / "claude-code" / "claude.exe", shutil.which("claude") or ""):
        if cand and Path(cand).is_file():
            exe = str(cand)
            break
if not exe:
    print("SKIP: 找不到 claude.exe（可以用 WORKPANEL_CLAUDE_EXE 指定）")
    sys.exit(0)

from PySide6 import QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.1):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def picture(path, color):
    img = QtGui.QImage(60, 40, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path))
    return path


flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(work / "ai.log")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
try:
    time.sleep(1.0)
    boss_ws, sub_ws = work / "boss-ws", work / "sub-ws"
    boss_ws.mkdir()
    sub_ws.mkdir()
    red = picture(boss_ws / "red.png", "red")
    blue = picture(sub_ws / "render.png", "blue")

    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    cc_ai = {"Id": "cc", "Name": "模拟的 Claude Code", "Protocol": "claude-code", "PlanMode": True, "Command": exe,
             "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "mock", "Enabled": True, "SupportsTools": True}
    secret.put(cc_ai, "Env", f"CLAUDE_CONFIG_DIR={work / 'cc-config'}\nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1")
    api_ai = {"Id": "api", "Name": "模拟接口", "Protocol": "openai", "BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock",
              "Enabled": True, "SupportsTools": True}
    secret.put(api_ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [cc_ai, api_ai]
    cc_boss = model.new_agent("CC上级", AiId="cc", CodeAccess="ReadOnly", WorkDir=str(boss_ws))
    api_sub = model.new_agent("乙", AiId="api", ParentId=cc_boss["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
    api_boss = model.new_agent("接口上级", AiId="api", CodeAccess="ReadOnly", WorkDir=str(boss_ws))
    cc_sub = model.new_agent("ccsub", AiId="cc", ParentId=api_boss["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
    everyone = [cc_boss, api_sub, api_boss, cc_sub]
    c["Agents"][:] = everyone
    c["RequireReview"] = False
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[-1]

    def run(agent, text, timeout=150):
        for x in everyone:
            x["Messages"] = []
            x["AcpSessionId"] = ""
        started = time.time()
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        while time.time() < end and (any(model.is_busy(k, x["Id"]) for x in everyone) or time.time() - started < 1):
            pump(0.1)
        pump(0.3)
        return last(agent)

    def last(agent):
        return next((m.get("Content") or "" for m in reversed(agent.get("Messages") or []) if m.get("Role") == "assistant"), "")

    # 1. Claude Code 当上级，派活附图
    final = run(cc_boss, f"CC-IMGSEND 乙 {red} IMG-SEE 看看这张图")
    got = next((m for m in api_sub.get("Messages") or [] if m.get("Role") == "user"), {})
    check(len(got.get("Attachments") or []) == 1 and last(api_sub) == "IMG-SEEN n=1",
          f"claude code boss -> api subordinate: the picture arrived and its model saw 1 ({last(api_sub)!r})")
    check("CC-IMG-DONE" in final and "IMG-SEEN n=1" in final, f"claude code boss: got the subordinate's answer back ({final[:120]!r})")

    # 2. Claude Code 当上级，下级汇报里带图
    final = run(cc_boss, f"CC-IMGSEND 乙 {red} IMG-REPLY:{blue}")
    check("CC-IMG-DONE images=1" in final,
          f"claude code boss: the picture in the report reached Claude Code's model as an image ({final[:160]!r})")

    # 3. Claude Code 当下级，上级派活附图
    final = run(api_boss, "IMG-SEND ccsub red.png IMG-SEE 看看这张图")
    check(last(cc_sub) == "IMG-SEEN n=1", f"api boss -> claude code subordinate: Claude Code's model saw the picture ({last(cc_sub)!r})")
    check("IMG-SEEN n=1" in final, f"api boss: got the answer back ({final[:80]!r})")

    # 4. Claude Code 当下级，汇报里带图
    final = run(api_boss, f"IMG-SEND ccsub red.png IMG-REPLY:{blue}")
    check("![渲染图1]" in last(cc_sub), f"claude code subordinate: its report has the picture written in ({last(cc_sub)[:80]!r})")
    check("IMG-COUNT=1" in final, f"api boss: the picture from Claude Code's report reached its model ({final[-120:]!r})")
    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
