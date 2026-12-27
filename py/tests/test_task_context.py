"""
自测：什么时候压缩、派活时带多少之前的内容（2026-12-19）。
不开窗口，AI 用 tools\\mock_server.py 假扮（只用 18895 端口）；有 codex.exe、claude.exe 就用真的连模拟模型再测一遍。

一、什么时候压缩（Claude Code、Codex）：AI 接入里的 < 主体自己的（set_compact，「AI 明细」）< 上级给这件事定的（compact_at）。
    Codex 也按 15 万压缩（-c model_auto_compact_token_limit），真的 Codex 超过了会自己压缩、会话里记一行。
二、上级派活时选 history：all 照平时的；summary 以前的对话只给摘要（没整理的先整理）；none 都不带。
    这件事本身的来回（任务、汇报、打回）总是带上；打回时不另外定就照第一次的；Claude Code 这件事单独开新会话，原来的会话不动。

    python py/tests/test_task_context.py
"""
import datetime
import json
import os
import re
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
work = Path(tempfile.mkdtemp(prefix="wp-taskctx-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18895

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import context, run_context, runner, tools  # noqa: E402
from wp.connect import claude_code, codex  # noqa: E402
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


def first_file(*paths):
    for p in paths:
        if p and Path(p).is_file():
            return str(p)
    return None


log = work / "ai.log"
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
T0 = datetime.datetime(2026, 12, 1, 9, 0, 0)


def fill(agent, rounds, tag):
    """以前聊过的 rounds 轮：第 i 轮用户说 FACT-<tag>Ui，它答 FACT-<tag>Ri（时间都在过去）。"""
    msgs = agent.setdefault("Messages", [])
    for i in range(rounds):
        for role, who in (("user", "U"), ("assistant", "R")):
            m = model.new_message(role, f"第 {i} 轮 FACT-{tag}{who}{i}")
            m["Time"] = model.to_text(T0 + datetime.timedelta(seconds=len(msgs)))
            msgs.append(m)


try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    ai = model.new_ai("mock")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    boss = model.new_agent("总管", AiId=ai["Id"])
    writer = model.new_agent("写手", AiId=ai["Id"], ParentId=boss["Id"])
    c["Agents"][:] = [boss, writer]
    c["RequireReview"] = False

    def say(agent, text, timeout=240):
        n = len(agent.get("Messages") or [])
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        pump(0.3)
        while time.time() < end and any(model.is_busy(k, x["Id"]) for x in c["Agents"]):
            pump(0.05)
        pump(0.2)
        return agent["Messages"][n:]

    answer = lambda msgs: next((m.get("Content") or "" for m in reversed(msgs) if m.get("Role") == "assistant"), "")      # noqa: E731

    # ───────── 1. 什么时候压缩：谁说了算 ─────────
    cc_ai = {"Id": "cc", "Protocol": "claude-code"}
    cx_ai = {"Id": "cx", "Protocol": "codex"}
    check(context.compact_window(context.for_turn(cx_ai, {})) == 150000, "codex: by default it compacts past 150k tokens too")
    check(context.compact_window(context.for_turn(cc_ai, {"CompactAt": 300000})) == 300000
          and context.compact_window(context.for_turn(cc_ai, {"CompactAt": 0})) is None
          and context.compact_window(context.for_turn(cc_ai, {"CompactAt": 300000}, 100000)) == 100000,
          "order: the agent's own size beats the AI access, the boss's beats both; 0 = only near the model's limit")
    check(context.compact_window(context.for_turn(ai, {"CompactAt": 300000})) == 300000 and context.compact_window(ai) == 100000,
          "models connected directly: the workbench folds within a turn, past 10 万 by default (see test_turn_compact)")
    check([context.parse_compact(x) for x in ("15万", "300k", "500000", "上限", "default", "5万", "abc")]
          == [(150000, True), (300000, True), (500000, True), (0, True), (None, True), (100000, True), (None, False)],
          "parse: 15万 / 300k / 500000 / 上限 / default; below 10万 becomes 10万; nonsense is refused")
    args = codex.server_args(context.for_turn(dict(cx_ai), {"CompactAt": 300000}))
    check("model_auto_compact_token_limit=300000" in args and "model_auto_compact_token_limit=150000" in codex.server_args(cx_ai)
          and not any("model_auto_compact" in x for x in codex.server_args(context.for_turn(dict(cx_ai), {"CompactAt": 0}))),
          "codex: the size goes to it as -c model_auto_compact_token_limit (nothing for 上限)")

    # 主体自己调：set_compact
    cc_agent = model.new_agent("克劳德甲", AiId="cc")
    c["Ais"].append(dict(cc_ai, Name="cc", Enabled=True))
    c["Agents"].append(cc_agent)
    names = lambda a_: {d["name"] for d in tools.definitions(k, a_, run_context.RunContext(k))}      # noqa: E731
    check("set_compact" in names(cc_agent) and "set_compact" in names(writer),
          "set_compact: Claude Code and Codex agents have it, and since the workbench folds within a turn, agents on a model connected directly too")
    out = tools.execute_full(k, cc_agent, "set_compact", {"at": "30万"}, run_context.RunContext(k))
    check(not out["is_error"] and cc_agent.get("CompactAt") == 300000 and "下一次开口" in out["text"],
          f"set_compact: it sets its own size, from its next turn on ({out["text"][:40]})")
    out = tools.execute_full(k, cc_agent, "set_compact", {"at": "很多"}, run_context.RunContext(k))
    check(out["is_error"] and cc_agent.get("CompactAt") == 300000, "set_compact: nonsense is refused and changes nothing")
    tools.execute_full(k, cc_agent, "set_compact", {"at": "default"}, run_context.RunContext(k))
    check("CompactAt" not in cc_agent and tools.describe(k, "set_compact", {"at": "50万"}) == "调自己什么时候压缩：超过 50 万 tokens 就压缩",
          "set_compact: default goes back to the AI access; the line in the chat says what it did")
    audit = (Path(store.data_dir()) / "audit.log").read_text(encoding="utf-8")
    check("set_compact" in audit or "调自己什么时候压缩" in audit, "set_compact: it is in audit.log")
    c["Agents"].remove(cc_agent)

    # ───────── 2. 派活时带多少之前的内容（直接接入的模型） ─────────
    fill(writer, 6, "W")
    writer["ContextSummary"] = "摘要：FACT-WOLD 很早以前的事"
    writer["ContextSummaryUntil"] = writer["Messages"][1]["Time"]        # 只盖住了第 0 轮
    new = say(boss, "CMD-TELL-HIST:none:写手:CTX-ECHO")
    got = next((m.get("Content") for m in writer["Messages"] if (m.get("Content") or "").startswith("CTX ")), "")
    check(got == "CTX msgs=[] sys=[]", f"none: the subordinate sees only the task, no earlier talk and no summary ({got})")
    task_msg = next(m for m in reversed(writer["Messages"]) if m.get("Role") == "user")
    check(task_msg.get("History") == "none", "none: the task message remembers the choice (the chat shows it)")
    check("不带之前的内容" in (next((m.get("Content") for m in new if (m.get("Content") or "").startswith("🔧")), "")),
          "none: the boss's line says so")
    before = len(writer["Messages"])
    say(boss, "CMD-TELL-HIST:summary:写手:CTX-ECHO")
    got = [m.get("Content") for m in writer["Messages"][before:] if (m.get("Content") or "").startswith("CTX ")][-1:]
    got = got[0] if got else ""
    sys_part = got.split("sys=")[1] if "sys=" in got else ""
    check(got.startswith("CTX msgs=[] ") and "FACT-WOLD" in sys_part and "FACT-WU5" in sys_part,
          f"summary: no earlier talk as it was, but a summary that now covers all of it ({got[:90]})")
    check(any("只带之前的摘要" in (m.get("Content") or "") and "整理进了进展摘要" in (m.get("Content") or "") for m in writer["Messages"][before:]),
          "summary: what had not been summarized yet is folded in first, and the conversation says so")
    before = len(writer["Messages"])
    say(boss, "CMD-TELL-HIST:all:写手:CTX-ECHO")
    got = [m.get("Content") for m in writer["Messages"][before:] if (m.get("Content") or "").startswith("CTX ")][-1]
    check("FACT-WU5" in got.split("sys=")[0], f"all: as usual, the last rounds go as they are ({got[:60]})")
    check(context.turn_mode(k, writer) == "", "the choice is only for that turn")

    # 打回时照第一次的，这件事前面的来回照样带上
    c["RequireReview"] = True
    before = len(writer["Messages"])
    new = say(boss, "HIST-BACK:none:写手")
    echoes = [m.get("Content") for m in writer["Messages"][before:] if (m.get("Content") or "").startswith("CTX ")]
    lines = [m.get("Content") or "" for m in new if (m.get("Content") or "").startswith("🔧")]
    check("HIST-BACK-DONE" in answer(new) and len(echoes) == 2 and any(x.startswith("🔧 打回「写手」") for x in lines)
          and not any("未授权" in x or "失败" in x for x in lines),
          f"send back: the boss sends it back once and accepts ({answer(new)[:30]}, {len(echoes)}, {[x[:30] for x in lines]})")
    check(echoes and echoes[-1].startswith("CTX msgs=[") and "FACT-W" not in echoes[-1],
          f"send back: still nothing from before the task, the choice is kept ({echoes[-1][:70] if echoes else ''})")
    req = [b_ for b_ in (json.loads(x)["body"] for x in log.read_text(encoding="utf-8").splitlines() if "CTX-ECHO again" in x)
           if "你是「写手」" in str((b_.get("messages") or [{}])[0].get("content"))][-1]      # the subordinate's request, not the boss's
    said = json.dumps(req["messages"], ensure_ascii=False)
    check("CTX-ECHO first" in said and "FACT-WU" not in said, "send back: the task's own back and forth (the first task, its report) goes along")
    c["RequireReview"] = False

    # ───────── 3. 界面 ─────────
    from wp.ui import board as boards  # noqa: E402
    from wp.ui.team import focus as focuses  # noqa: E402
    task_msg = next(m for m in writer["Messages"] if m.get("History") == "summary")
    task_msg["CompactAt"] = 300000
    section = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    next(x for x in section["Widgets"] if model.kind_of(x) == "Chat")["AgentId"] = writer["Id"]
    board = boards.Board(k, section)
    board.resize(1300, 800)
    board.show()
    pump(0.4)
    cview = board.findChild(QtWidgets.QWidget, "ChatWidget")
    cview.show_agent(writer)
    pump(0.4)
    labels = [w.text() for w in cview.findChildren(QtWidgets.QLabel) if "上级「总管」交给它的任务" in (w.text() or "")]
    check(any("之前的内容：只带摘要" in x and "超过 30 万 tokens 就压缩" in x for x in labels),
          f"chat: the task line says what the boss chose ({[x for x in labels if '摘要' in x][:1]})")
    board.close()
    cc_agent = model.new_agent("克劳德乙", AiId="cc", ParentId=boss["Id"])
    c["Agents"].append(cc_agent)
    team_sec = next(s for s in c["Sections"] if any(model.kind_of(x) == "Org" for x in s["Widgets"]))
    tb = boards.Board(k, team_sec)
    tb.resize(1400, 900)
    tb.show()
    pump(0.4)
    focuses.get(k, team_sec).select(cc_agent)
    pump(0.4)
    box = tb.findChild(QtWidgets.QComboBox, "AgentCompactBox")
    check(box is not None and box.isVisible() and "15 万" in box.itemText(0)
          and [box.itemData(i) for i in range(box.count())] == ["", "100000", "150000", "300000", "500000", "0"],
          "AI detail: a Claude Code agent has 什么时候压缩, on 不另外定 (the AI access's 15万)")
    box.setCurrentIndex(box.findData("500000"))
    pump(0.3)
    check(cc_agent.get("CompactAt") == 500000 and "什么时候压缩上下文设为超过 50 万" in (Path(store.data_dir()) / "audit.log").read_text(encoding="utf-8"),
          "AI detail: choosing saves it for the agent, and audit.log has it")
    focuses.get(k, team_sec).select(writer)
    pump(0.3)
    check(box.isVisible() and "10 万" in box.itemText(0)
          and [box.itemData(i) for i in range(box.count())] == ["", "30000", "50000", "100000", "150000", "300000", "0"],
          "AI detail: an agent on a model connected directly has it too, with smaller sizes (the workbench folds within a turn)")
    tb.close()
    c["Agents"].remove(cc_agent)

    # ───────── 4. 真的 Codex：按 15 万压缩 ─────────
    exe = os.environ.get("WORKPANEL_CODEX_EXE") or codex.locate(k, {"Protocol": "codex"})
    if not exe or not Path(exe).is_file():
        print("SKIP  找不到 codex.exe")
    else:
        provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                    'wire_api="responses",requires_openai_auth=false}')
        cxa = {"Id": "cx", "Name": "Codex", "Protocol": "codex", "Command": exe, "Enabled": True, "SupportsTools": True,
               "Model": os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol", "Args": ["-c", 'model_provider="mock"', "-c", provider]}
        c["Ais"].append(cxa)
        results = {}
        for name_, own in (("扣甲", 0), ("扣乙", None)):
            ag = model.new_agent(name_, AiId="cx")
            if own is not None:
                ag["CompactAt"] = own
            c["Agents"].append(ag)
            new = say(ag, f"HUGE-CONTEXT {name_}\nCMD-LOOP:2")
            results[name_] = ([m.get("Content") for m in new if "Codex 的上下文" in (m.get("Content") or "")], answer(new))
        print("      ", {x: (len(y[0]), y[1][:40]) for x, y in results.items()})
        check(not results["扣甲"][0], "codex: with 上限 a 170k-token turn is not compacted")
        check(len(results["扣乙"][0]) == 1, "codex: with the default 15万 the same turn gets compacted by Codex, and the conversation says so")

    # ───────── 5. 真的 Claude Code：只带摘要时单独开新会话，原来的会话不动 ─────────
    exe = first_file(os.environ.get("WORKPANEL_CLAUDE_EXE"), REPO / "py-data" / "claude-code" / "claude.exe", shutil.which("claude"))
    if not exe:
        print("SKIP  找不到 claude.exe")
    else:
        cca = {"Id": "ccr", "Name": "Claude Code", "Protocol": "claude-code", "PlanMode": True, "Command": exe, "Enabled": True,
               "SupportsTools": True, "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "claude-opus-5-5"}
        secret.put(cca, "Env", f"CLAUDE_CONFIG_DIR={work / 'cc-config'}\nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1")
        secret.put(cca, "ApiKey", "sk-test-not-real")
        c["Ais"].append(cca)
        ccx = model.new_agent("克劳德", AiId="ccr", ParentId=boss["Id"])
        c["Agents"].append(ccx)
        say(ccx, "记住 FACT-CC1")
        say(ccx, "记住 FACT-CC2")
        session = ccx.get("AcpSessionId")
        seen = {}
        real_env = claude_code.prepare_env

        def spy(k_, ai_, exe_, args_):
            env = real_env(k_, ai_, exe_, args_)
            seen["window"] = {x.upper(): v for x, v in env.items()}.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
            seen["resume"] = "--resume" in args_
            return env
        claude_code.prepare_env = spy
        say(boss, "CMD-TELL-HIST:summary:克劳德:CTX-ECHO")
        got = next((m.get("Content") for m in reversed(ccx["Messages"]) if (m.get("Content") or "").startswith("CTX ")), "")
        check(not seen.get("resume") and ccx.get("AcpSessionId") == session,
              "claude code: with summary it does the job in a fresh session, and keeps its own session for later")
        check(got.startswith("CTX msgs=[]") and "FACT-CC1" in got.split("sys=")[1],
              f"claude code: earlier talk only as a summary in its instructions ({got[:80]})")
        say(boss, "CMD-TELL-COMPACT:30万:克劳德:做点事")
        check(seen.get("window") == "300000", f"claude code: the boss's compact_at is what it is started with ({seen.get('window')})")
        say(ccx, "接着聊")
        check(seen.get("resume") and seen.get("window") == "150000", "claude code: afterwards it goes on in its own session with its usual size")
        claude_code.prepare_env = real_env
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
