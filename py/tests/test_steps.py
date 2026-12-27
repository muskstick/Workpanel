"""
自测：一轮最多连续用几次工具（2026-12-18 改成可以调的设置 MaxSteps，默认 200，0 = 不限；以前写死 40）。
不开窗口，AI 用 tools\\mock_server.py 假扮（只用 18892 端口）；有 codex.exe 就用真的 Codex 连模拟模型再测一遍。

· 到了上限就先停下，会话里说清楚是什么、怎么接着做、在哪里调；回一句话就能接着聊；
· 上限调高、调成不限，同样的活就做得完（包括超过以前那 40 次的）；
· 上级派活时可以给那一件事另外定次数（多给、少给都行；最多放宽到用户定的 5 倍；打回时不填就和上次一样）；
· 替上级干活时被拦下：交回上级的话里写明没做完，免得上级把半截的话当成做完了；
· Codex 和直接接入的模型一样按“用了几次工具”算；
· 团队规则里的下拉框：选了就存、记进 audit.log；设置里没有、写坏了的都当 200。

    python py/tests/test_steps.py
"""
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
work = Path(tempfile.mkdtemp(prefix="wp-steps-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18892

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner  # noqa: E402
from wp.connect import codex  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

passed = failed = 0


def check(ok, what):
    global passed, failed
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


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(work / "ai.log")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    check(c.get("MaxSteps") == 200 and runner.max_steps(k) == 200, f"setting: a fresh config allows 200 tool calls a turn ({c.get('MaxSteps')})")
    ai = model.new_ai("mock")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    boss = model.new_agent("总管", AiId=ai["Id"])
    writer = model.new_agent("写手", AiId=ai["Id"], ParentId=boss["Id"])
    c["Agents"][:] = [boss, writer]
    c["RequireReview"] = False
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]

    def say(agent, text, timeout=120):
        """说一句，等它做完；返回这一轮新加的消息。"""
        n = len(agent["Messages"])
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        pump(0.3)
        while time.time() < end and any(model.is_busy(k, a["Id"]) for a in c["Agents"]):
            pump(0.05)
        pump(0.2)
        return agent["Messages"][n:]

    tools_used = lambda msgs: sum(1 for m in msgs if m.get("Role") == "tool" and (m.get("Content") or "").startswith("🔧"))      # noqa: E731
    stopped = lambda msgs: next((m.get("Content") or "" for m in msgs if "先停在这里" in (m.get("Content") or "")), "")      # noqa: E731
    answer = lambda msgs: next((m.get("Content") or "" for m in reversed(msgs) if m.get("Role") == "assistant"), "")      # noqa: E731

    # ───────── 1. 直接接入的模型 ─────────
    c["MaxSteps"] = 5
    new = say(boss, "CMD-LOOP:8")
    line = stopped(new)
    check(tools_used(new) == 5 and "连续用了 5 次工具" in line and "LOOP-DONE" not in answer(new), f"api: it stops after the 5 allowed tool calls ({tools_used(new)} used)")
    check("回它一句“继续”" in line and "团队规则" in line and "保险" in line, f"api: the line says what this is, how to go on and where to change it ({line[:50]})")
    new = say(boss, "继续")
    check(tools_used(new) == 5 and not any(m.get("IsError") for m in new), f"api: one word from the user and it works on, with a fresh count ({tools_used(new)} more)")
    c["MaxSteps"] = 40
    new = say(boss, "CMD-LOOP:8")
    check(tools_used(new) == 8 and "LOOP-DONE after 8" in answer(new) and not stopped(new), "api: with a higher limit the same job finishes")
    c["MaxSteps"] = 0
    new = say(boss, "CMD-LOOP:45")
    check(tools_used(new) == 45 and "LOOP-DONE after 45" in answer(new) and not stopped(new), "api: with no limit, a job past the old 40 finishes too")

    # ───────── 2. 替上级干活时被拦下：上级要知道没做完 ─────────
    c["MaxSteps"] = 5
    new = say(boss, "CMD-TELL-WRITER:CMD-LOOP:9")
    told = answer(new)
    check("被工作台拦下了" in told and "还没有做完" in told, f"boss: the report it gets back says the job was cut short ({told[-70:]!r})")
    check("连续用了 5 次工具" in stopped(writer["Messages"]) and tools_used([m for m in writer["Messages"]]) == 5, "boss: the subordinate's chat shows the stop too")
    check("拦下" not in "".join(m.get("Content") or "" for m in writer["Messages"] if m.get("Role") == "assistant"), "boss: that note is for the boss, not put in the subordinate's own words")

    # ───────── 上级派活时给这一件事定次数 ─────────
    def tell(n, task):
        """总管交给写手一件事，定 n 次；返回 (写手这一轮用了几次工具, 写手那边的新消息, 交回总管的话)。"""
        before = len(writer["Messages"])
        new_ = say(boss, f"CMD-TELL-STEPS:{n}:写手:{task}")
        mine = writer["Messages"][before:]
        return tools_used(mine), mine, answer(new_)
    c["MaxSteps"] = 5
    used, mine, told = tell(12, "CMD-LOOP:9")
    check(used == 9 and "LOOP-DONE after 9" in told and not stopped(mine), f"boss: with more calls allowed for this one job, the subordinate finishes it ({used} used)")
    first = next(m for m in mine if m.get("Role") == "user")
    check(first.get("MaxSteps") == 12 and any("最多用 12 次工具" in (m.get("Content") or "") for m in boss["Messages"]), "boss: both chats show the number it gave")
    new = say(writer, "CMD-LOOP:8")
    check(tools_used(new) == 5 and stopped(new), "boss: that was for that job only; talking to it directly, the user's limit counts again")
    used, mine, told = tell(3, "CMD-LOOP:9")
    check(used == 3 and "到了上级这次给它定的次数" in stopped(mine) and "到了你这次给它定的次数" in told and "最多 25" in told,
          f"boss: it can also give fewer, and is told when that ran out ({told[-60:]!r})")
    used, mine, told = tell(500, "CMD-LOOP:30")
    check(used == 25 and "最多能给到 25" in told and next(m for m in mine if m.get("Role") == "user").get("MaxSteps") == 25,
          f"boss: it cannot go past 5 times what the user set ({used} used)")
    used, mine, told = tell(0, "不该交出去")
    check(used == 0 and not mine and "大于 0" in told, "boss: a number that makes no sense is refused, the task is not sent")
    c["MaxSteps"] = 0
    used, mine, told = tell(4, "CMD-LOOP:9")
    check(used == 4 and stopped(mine), "boss: with no limit from the user, the boss can still set one for a job")
    from wp.agents import tools as agent_tools  # noqa: E402
    prompt = runner.system_prompt(k, boss, agent_tools.definitions(k, boss))
    check("用工具的次数用户没有限制" in prompt, "boss: its instructions say what the user allows (no limit)")
    c["MaxSteps"] = 200
    prompt = runner.system_prompt(k, boss, agent_tools.definitions(k, boss))
    check("最多连续用 200 次工具" in prompt and "最多 1000" in prompt, "boss: …and with a limit, how far it may stretch it")
    cc_ai = {"Id": "cc", "Name": "cc", "Protocol": "claude-code", "Enabled": True}
    c["Ais"].append(cc_ai)
    writer["AiId"] = "cc"
    from wp.agents import tools_team  # noqa: E402
    check(tools_team._steps(k, writer, 300)[1:] == (0, "它由 Claude Code 驱动，用的是自己的循环，工作台不数它的工具次数，max_steps 对它不起作用"),
          "boss: for a Claude Code subordinate it is told the number has no effect")
    writer["AiId"] = ai["Id"]
    c["Ais"].remove(cc_ai)

    # 打回重做：不填就和上次一样
    import threading  # noqa: E402
    from wp.agents import run_context  # noqa: E402
    c["RequireReview"], c["MaxSteps"] = True, 5
    rctx, got = run_context.RunContext(k), {}

    def review():
        for key, name_, args in (("first", "delegate_task", {"agent": "写手", "task": "CMD-LOOP:20", "max_steps": 7}),
                                 ("again", "send_back", {"agent": "写手", "problems": "CMD-LOOP:20"}),
                                 ("more", "send_back", {"agent": "写手", "problems": "CMD-LOOP:20", "max_steps": 9})):
            n_ = len(writer["Messages"])
            agent_tools.execute_full(k, boss, name_, args, rctx)
            got[key] = tools_used(writer["Messages"][n_:])
    t = threading.Thread(target=review)
    t.start()
    while t.is_alive():
        pump(0.05)
    check(got == {"first": 7, "again": 7, "more": 9}, f"boss: sent back, it keeps the number unless the boss changes it ({got})")
    c["RequireReview"] = False

    # ───────── 3. 真的 Codex ─────────
    exe = os.environ.get("WORKPANEL_CODEX_EXE") or codex.locate(k, {"Protocol": "codex"})
    if not exe or not Path(exe).is_file():
        print("SKIP  找不到 codex.exe")
    else:
        provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                    'wire_api="responses",requires_openai_auth=false}')
        cx_ai = {"Id": "cx", "Name": "Codex", "Protocol": "codex", "Command": exe, "Enabled": True, "SupportsTools": True,
                 "Model": os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol", "Args": ["-c", 'model_provider="mock"', "-c", provider]}
        cx = model.new_agent("扣得克斯", AiId="cx")
        c["Ais"].append(cx_ai)
        c["Agents"].append(cx)
        c["MaxSteps"] = 3
        new = say(cx, "CMD-LOOP:6")
        done = sum(1 for m in new if m.get("Role") == "tool" and "🔧" in (m.get("Content") or "") and "上限" not in (m.get("Content") or ""))
        check(done == 3 and "连续用了 3 次工具" in stopped(new) and "LOOP-DONE" not in answer(new), f"codex: it stops after the 3 allowed tool calls ({done} done)")
        check(any("到了工具次数的上限，没有执行" in (m.get("Content") or "") for m in new), "codex: the call past the limit is refused, and shown as such")
        cx["ParentId"] = boss["Id"]
        before = len(cx["Messages"])
        new = say(boss, "CMD-TELL-STEPS:5:扣得克斯:CMD-LOOP:9")
        mine = cx["Messages"][before:]
        done = sum(1 for m in mine if m.get("Role") == "tool" and "🔧" in (m.get("Content") or "") and "上限" not in (m.get("Content") or ""))
        check(done == 5 and "到了上级这次给它定的次数" in stopped(mine) and "到了你这次给它定的次数" in answer(new),
              f"codex: the number its boss gave for the job is the one that counts ({done} done)")
        cx["ParentId"] = ""
        c["MaxSteps"] = 0
        new = say(cx, "CMD-LOOP:6")
        check("LOOP-DONE after 6" in answer(new) and not stopped(new), f"codex: with no limit the same job finishes ({answer(new)[:40]!r})")

    # ───────── 4. 团队规则里的下拉框 ─────────
    from wp.ui import board as boards  # noqa: E402
    c["MaxSteps"] = 200
    team = next(s for s in c["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
    b = boards.Board(k, team)
    b.resize(1500, 900)
    b.show()
    pump(0.4)
    box = b.findChild(QtWidgets.QComboBox, "MaxStepsBox")
    listed = [box.itemData(i) for i in range(box.count())] if box is not None else []
    check(listed == [40, 100, 200, 500, 1000, 0] and box.currentData() == 200, f"settings: the team rules offer the limits, 200 chosen ({listed})")
    box.setCurrentIndex(box.findData(0))
    pump(0.6)
    saved = json.loads((Path(store.data_dir()) / "config.json").read_text(encoding="utf-8"))
    check(c["MaxSteps"] == 0 and saved.get("MaxSteps") == 0 and runner.max_steps(k) == 0, "settings: choosing 不限 saves it")
    check("一轮最多连续用工具的次数设为不限" in (Path(store.data_dir()) / "audit.log").read_text(encoding="utf-8"), "settings: the change is in audit.log")
    for bad, want in ((None, 200), ("abc", 200), (-3, 0), (10 ** 9, 100000), (77, 77)):
        k.state["config"]["MaxSteps"] = bad
        store.ensure(k)
        if k.state["config"]["MaxSteps"] != want:
            check(False, f"settings: {bad!r} in the config should become {want} (got {k.state['config']['MaxSteps']})")
            break
    else:
        check(True, "settings: a missing or broken value becomes a sane one")
    c["MaxSteps"] = 77
    b2 = boards.Board(k, team)
    b2.show()
    pump(0.4)
    box2 = b2.findChild(QtWidgets.QComboBox, "MaxStepsBox")
    check(box2.currentData() == 77 and 77 in [box2.itemData(i) for i in range(box2.count())], "settings: a number set by hand is listed as it is")

    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    mock.kill()
    mock.wait(5)
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
