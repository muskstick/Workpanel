"""
自测：AI 引擎（ai_client、net、runner、tools、panel_tools、scheduler）。不开窗口，数据放临时文件夹，
AI 用源代码最外层 tools\\mock_server.py 假扮（OpenAI 和 Claude 两种接口），代理用 tools\\mock_proxy.py。
只用 18850-18859 这几个端口。不连真的 AI、不用真的密钥。

    python py/tests/test_engine.py
"""
import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]          # py/
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

work = Path(tempfile.mkdtemp(prefix="wp-engine-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]

PORT_AI, PORT_PROXY, PORT_PROXY_OPEN, PORT_EXTRACT, PORT_DEAD = 18850, 18851, 18852, 18853, 18859

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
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


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.02)
    app.processEvents()
    return bool(cond())


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


# ───────────────────────── 假的服务 ─────────────────────────

logs = work / "logs"
logs.mkdir()
procs = []
extract_server = None


def cleanup():
    """不管测试怎么结束（包括中途出错），都把假的服务关掉、临时文件夹删掉（否则下次占着端口）。"""
    for p in procs:
        try:
            p.kill()
        except Exception:
            pass
    if extract_server is not None:
        try:
            extract_server.shutdown()
        except Exception:
            pass
    shutil.rmtree(work, ignore_errors=True)


import atexit  # noqa: E402
atexit.register(cleanup)
busy_ports = [p for p in (PORT_AI, PORT_PROXY, PORT_EXTRACT) if wait_port(p, 0.2)]
check(not busy_ports, f"setup: test ports are free ({busy_ports or 'ok'})")
flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
procs.append(subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT_AI), str(logs / "ai.log")],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags))
procs.append(subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_proxy.py"), str(PORT_PROXY), str(logs / "proxy.log"), "puser:ppass"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags))
extract_calls = []


class Extract(BaseHTTPRequestHandler):
    """代理服务商的“提取链接”：每次给出一个代理（就是上面那个要账号的假代理）。"""
    def log_message(self, *a):
        pass

    def do_GET(self):
        extract_calls.append(self.path)
        data = f"127.0.0.1:{PORT_PROXY}:puser:ppass\\r\\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


extract_server = ThreadingHTTPServer(("127.0.0.1", PORT_EXTRACT), Extract)
threading.Thread(target=extract_server.serve_forever, daemon=True).start()
ok_ports = wait_port(PORT_AI) and wait_port(PORT_PROXY)
check(ok_ports, "setup: mock AI server and mock proxy are listening")

# ───────────────────────── 设置 ─────────────────────────

k = kernel.Kernel(app)
store.load(k)
c = model.cfg(k)

ws = work / "ws"
ws.mkdir()
(ws / "hello.txt").write_text("HELLO world\nsecond line\n", encoding="utf-8")
(ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
(work / "outside.txt").write_text("outside\n", encoding="utf-8")
(work / "open-root.txt").write_text("OPEN-ROOT-TEXT\n", encoding="utf-8")
(work / "keys").mkdir()
(work / "keys" / "notes.txt").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n", encoding="utf-8")
(work / "mykey.txt").write_text("not really a key\n", encoding="utf-8")


def make_ai(name, protocol, base, model_name, proxy=""):
    ai = model.new_ai(name, protocol)
    ai.update({"BaseUrl": base, "Model": model_name})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    if proxy:
        secret.put(ai, "Proxy", proxy)
    c["Ais"].append(ai)
    return ai


ai_openai = make_ai("mock-openai", "openai", f"http://127.0.0.1:{PORT_AI}/v1", "mock")
ai_claude = make_ai("mock-claude", "anthropic", f"http://127.0.0.1:{PORT_AI}", "mock-claude")
ai_bad = make_ai("mock-bad", "openai", f"http://127.0.0.1:{PORT_AI}/v1", "mock-error")
ai_proxied = make_ai("via-proxy", "openai", f"http://127.0.0.1:{PORT_AI}/v1", "mock", f"127.0.0.1:{PORT_PROXY}:puser:ppass")
ai_dead_proxy = make_ai("dead-proxy", "openai", f"http://127.0.0.1:{PORT_AI}/v1", "mock", f"127.0.0.1:{PORT_DEAD}")
ai_extract = make_ai("extract-proxy", "openai", f"http://127.0.0.1:{PORT_AI}/v1", "mock", f"http://127.0.0.1:{PORT_EXTRACT}/get?num=1")
c["DefaultAiId"] = ai_openai["Id"]

boss = model.new_agent("总管", AiId=ai_openai["Id"], CodeAccess="WriteConfirm", WorkDir=str(ws), AllowCommands=True,
                       PanelAccess=True, CanCreateSubordinates=True)
writer = model.new_agent("写手", AiId=ai_openai["Id"], ParentId=boss["Id"], Role="负责写作")
tester = model.new_agent("测试员", AiId=ai_openai["Id"], ParentId=boss["Id"], PanelAccess=True)
rooted = model.new_agent("根目录", AiId=ai_openai["Id"], CodeAccess="ReadOnly", WorkDir=str(work))
clauder = model.new_agent("克劳德", AiId=ai_claude["Id"], CodeAccess="ReadOnly", WorkDir=str(ws))
c["Agents"][:] = [boss, writer, tester, rooted, clauder]
server = model.new_server("second-box")
server.update({"Host": "10.0.0.2", "KeyPath": str(work / "mykey.txt"), "Auth": "key"})
c["Servers"].append(server)
c["RequireReview"] = False
c["ShowThinking"] = True

asked = []
answer = ["允许这一次"]


def auto(title, text, buttons):
    asked.append(text)
    return answer[0] if answer[0] in buttons else buttons[-1]


k.runtime["auto_answer"] = auto

events = {"updated": 0, "changed": 0, "busy": []}
k.bus.on("message-updated", lambda aid, msg: events.__setitem__("updated", events["updated"] + 1))
k.bus.on("messages-changed", lambda aid: events.__setitem__("changed", events["changed"] + 1))
k.bus.on("busy-changed", lambda aid, on: events["busy"].append((aid, on)))
finished = []
k.bus.on("run-finished", lambda aid, top, how: finished.append((aid, top, how)))

from wp.agents import runner, scheduler, schedule, tools, tools_files, run_context  # noqa: E402
from wp.connect import ai_client, model_catalog, net  # noqa: E402


def reset(*agents):
    for a in agents:
        a["Messages"] = []


def run(agent, text, timeout=30):
    """发一句话，等它做完，返回它这一轮新加的消息。"""
    before = len(agent.get("Messages", []))
    runner.send(k, agent["Id"], text)
    done = wait_until(lambda: not model.is_busy(k, agent["Id"]), timeout)
    pump(0.15)
    if not done:
        print("   (still busy after", timeout, "s)")
    return agent["Messages"][before:]


def last_reply(msgs):
    for m in reversed(msgs):
        if m["Role"] == "assistant":
            return m
    return {}


def tool_lines(msgs):
    return [m["Content"] for m in msgs if m["Role"] == "tool"]


# ───────────────────────── 1. 流式对话（OpenAI / Claude） ─────────────────────────

msgs = run(boss, "你好 THINK-ALOUD")
reply = last_reply(msgs)
check(reply.get("Content", "").startswith("收到") and reply.get("Thinking") == "SHOW-THIS-THOUGHT-OPENAI",
      f"openai: streamed answer and reasoning_content as thinking ({reply.get('Content', '')[:30]!r}, {reply.get('Thinking')!r})")
check(events["updated"] > 0 and events["changed"] > 0 and (boss["Id"], True) in events["busy"] and events["busy"][-1] == (boss["Id"], False),
      "openai: message-updated / messages-changed / busy-changed events were sent")
check(not model.is_busy(k, boss["Id"]) and msgs[0]["Role"] == "user" and msgs[0]["Content"] == "你好 THINK-ALOUD", "openai: user message recorded, busy cleared")

reset(boss)
msgs = run(boss, "THINK-TAGS 想一想")
reply = last_reply(msgs)
check(reply.get("Thinking") == "SHOW-THIS-THOUGHT-TAGS" and "<think>" not in reply.get("Content", "") and reply.get("Content", "").startswith("收到"),
      "openai: <think>…</think> at the start of the answer is split off as thinking")

msgs = run(clauder, "你好 THINK-ALOUD")
reply = last_reply(msgs)
check(reply.get("Content", "").startswith("收到") and reply.get("Thinking") == "SHOW-THIS-THOUGHT-CLAUDE",
      f"claude: streamed answer and thinking blocks ({reply.get('Content', '')[:30]!r})")

reset(clauder)
msgs = run(clauder, "CMD-READ")
reply = last_reply(msgs)
lines = tool_lines(msgs)
check(any("读取文件 hello.txt" in l and "读了" in l for l in lines) and reply.get("Content", "").startswith("工具结果") and "HELLO" in reply.get("Content", ""),
      f"claude: tool call over the native protocol, thinking block + signature replayed intact ({reply.get('Content', '')[:60]!r})")

# ───────────────────────── 2. 文件工具：确认、拒绝、围栏 ─────────────────────────

reset(boss)
answer[0] = "允许这一次"
asked.clear()
msgs = run(boss, "CMD-WRITE")
check((ws / "out.txt").exists() and (ws / "out.txt").read_text(encoding="utf-8") == "written by mock", "write: allowed write created the file")
check(any("想新建文件 out.txt" in t for t in asked) and any("已新建" in l for l in tool_lines(msgs)), "write: the user was asked first; the chat shows the result")

answer[0] = "拒绝"
asked.clear()
msgs = run(boss, "CMD-WRITE2")
lines = [m for m in msgs if m["Role"] == "tool"]
check(not (ws / "denied.txt").exists() and any("用户已拒绝" in m["Content"] and m.get("IsError") for m in lines),
      "write: denied write did not touch the disk, the line is marked as refused")
check("用户拒绝了这次修改" in last_reply(msgs).get("Content", ""), "write: the model was told the user refused")

answer[0] = "允许这一次"
msgs = run(boss, "CMD-EDIT")
backups = list((work / "data" / "backups").rglob("hello.txt"))
check((ws / "hello.txt").read_text(encoding="utf-8").startswith("HOWDY") and backups and backups[0].read_text(encoding="utf-8").startswith("HELLO"),
      "edit: edit_file replaced the text and backed up the original")

reset(boss)
answer[0] = "本轮的文件修改都允许"
asked.clear()
msgs = run(boss, "CMD-WRITE")
check(any("已覆盖" in l for l in tool_lines(msgs)) and len(asked) == 1, "write: overwrite asks once, backup kept")

reset(boss)
msgs = run(boss, "CMD-ESCAPE")
check(any("已拒绝" in l and "工作目录之外" in l for l in tool_lines(msgs)), "fence: ..\\outside.txt is refused (outside the work dir)")
msgs = run(boss, "CMD-SECRET")
check(any("已拒绝" in l and "密钥" in l for l in tool_lines(msgs)), "fence: .env is refused (secrets)")
msgs = run(boss, "CMD-SHORTNAME")
check(not any("读了" in l for l in tool_lines(msgs)), "fence: .env through its short-name alias ENV~1 is not readable")
msgs = run(boss, "CMD-BADJSON")
check(any("参数格式有误" in l for l in tool_lines(msgs)), "tools: malformed JSON arguments are not executed")
msgs = run(boss, "CMD-VSCTX")
check(any("未授权" in l for l in tool_lines(msgs)), "tools: a tool that is not on the list is refused")

msgs = run(rooted, "ROOT-DATA")
check(any("已拒绝" in l and "数据文件夹" in l for l in tool_lines(msgs)), "fence: the data folder inside the work dir is out of reach")
msgs = run(rooted, "ROOT-KEYNAME")
check(any("已拒绝" in l and "密钥" in l for l in tool_lines(msgs)), "fence: a key file by its name is refused")
msgs = run(rooted, "ROOT-KEYBODY")
check(any("私钥" in l for l in tool_lines(msgs)), "fence: a private key with a harmless name is refused by its content")
msgs = run(rooted, "ROOT-OPEN")
check("OPEN-ROOT-TEXT" in last_reply(msgs).get("Content", ""), "fence: an ordinary file in the same work dir is readable")
path, why = tools_files.resolve(k, rooted, "py-agent-workspaces\\someone\\note.txt")
check(path is None and "专属文件夹" in (why or ""), "fence: the private agent folders root (beside the data folder) is fenced")
check(Path(tools_files.private_root(k)).parent == Path(tools_files.canonical(work)), "fence: private root sits beside the test data folder")
path, why = tools_files.resolve(k, rooted, "mykey.txt")
check(path is None and "服务器登录用的密钥文件" in (why or ""), "fence: a server KeyPath file is fenced whatever its name")
whole = dict(rooted, WorkDir=str(REPO))
path, why = tools_files.resolve(k, whole, "py\\wp\\kernel.py")
check(path is None and "正在运行" in (why or ""), "fence: the running Python code folder (py) is fenced")
path, why = tools_files.resolve(k, whole, "dist\\data\\config.json")
check(path is None and why, "fence: the old C# program/data folder (dist) is fenced")
check(tools_files.fence_clash(k, rooted, str(work)) is not None and tools_files.fence_clash(k, boss, str(ws)) is None,
      "fence: fence_clash finds a fenced folder inside a work dir")

# ───────────────────────── 3. 命令 ─────────────────────────

reset(boss)
answer[0] = "允许这一次"
asked.clear()
msgs = run(boss, "CMD-RUN", timeout=60)
check(any("运行成功" in l for l in tool_lines(msgs)) and "ran-ok" in last_reply(msgs).get("Content", "") and any("想运行一条命令" in t for t in asked),
      "command: asked first, then ran in PowerShell with the output returned")
answer[0] = "拒绝"
msgs = run(boss, "CMD-RUN", timeout=60)
check(any("用户已拒绝" in l for l in tool_lines(msgs)), "command: a refused command does not run")
answer[0] = "允许这一次"

# ───────────────────────── 4. 会话查看、派活、验收、打回 ─────────────────────────

reset(boss, writer)
writer["Messages"].append(model.new_message("user", "写手的旧消息"))
msgs = run(boss, "CMD-PEEKDOWN")
check(any("查看「写手」的会话" in l and "读到" in l for l in tool_lines(msgs)), "sessions: the boss can read its subordinate's session")
msgs = run(writer, "CMD-PEEKUP")
check(any("无权查看" in l or "已拒绝" in l for l in tool_lines(msgs)) and "它是你的上级" in last_reply(msgs).get("Content", ""),
      "sessions: a subordinate cannot read its boss's session")

reset(boss, writer)
finished.clear()
msgs = run(boss, "CMD-TELL-WRITER: 写一句关于秋天的诗")
wmsgs = writer["Messages"]
check(any(m["Role"] == "user" and m.get("From") == "总管" and "写一句关于秋天的诗" in m["Content"] for m in wmsgs)
      and any(m["Role"] == "assistant" and m["Content"].startswith("收到") for m in wmsgs),
      "delegate: the subordinate got the task (From = boss) and answered")
check(any("把任务交给「写手」" in l and "已完成" in l for l in tool_lines(msgs)) and last_reply(msgs).get("Content", "").startswith("工具结果"),
      "delegate: the boss got the subordinate's reply as the tool result")
check(not model.is_busy(k, writer["Id"]) and not model.is_busy(k, boss["Id"]), "delegate: both are idle afterwards")
check((writer["Id"], False, "done") in finished and finished[-1] == (boss["Id"], True, "done"),
      f"finished: the subordinate's part is not the whole job; the boss finishing is ({finished})")

# 找同事商量（ask_peer）：同级的同事没允许不能找；允许了就直接把话发过去、拿回回复，对方那边写明是同事、不是上级
reset(boss, writer, tester)
writer["TalkIds"] = []
msgs = run(writer, "CMD-ASK-PEER:测试员:帮我看看这句诗顺不顺")
check(any("未授权" in l for l in tool_lines(msgs)) and not tester["Messages"], "peer: without permission it cannot message a colleague")
writer["TalkIds"] = [tester["Id"]]
note_w = runner.team_note(k, writer)
check("ask_peer" in note_w and "「测试员」" in note_w and "用户另外允许你直接找这些同事" in note_w,
      "peer: the system prompt says which colleagues it may talk to")
reset(boss, writer, tester)
msgs = run(writer, "CMD-ASK-PEER:测试员:帮我看看这句诗顺不顺")
tm = tester["Messages"]
asked_msg = next((m for m in tm if m["Role"] == "user"), {})
check(asked_msg.get("Peer") is True and asked_msg.get("From") == "写手" and "【同事「写手」找你商量】" in asked_msg.get("Content", "")
      and "帮我看看这句诗顺不顺" in asked_msg.get("Content", ""), "peer: the colleague got the message, marked as coming from a colleague")
peer_reply = last_reply(tm).get("Content", "")
check("【同事「写手」找你商量】" in peer_reply and "【上级" not in peer_reply,
      f"peer: the colleague's model saw it as a colleague asking, not a boss's task ({peer_reply[:50]!r})")
check(not any("【上级" in (c if isinstance(c, str) else str(c)) for _r, c in runner._history(tester)),
      "peer: later turns do not turn it into a boss's task either")
check(any("找「测试员」商量" in l and "回复了" in l for l in tool_lines(msgs)) and last_reply(msgs).get("Content", "").startswith("工具结果"),
      "peer: the asker got the colleague's reply as the tool result")
check(not model.is_busy(k, writer["Id"]) and not model.is_busy(k, tester["Id"]), "peer: both are idle afterwards")
writer["TalkIds"] = []

# 上下级之间默认可以直接沟通（不用勾）：下级找上级、上级找下级都行；说明里分清上下级和同事
from wp.agents import tools_team as tools_team_mod  # noqa: E402
check(not writer.get("TalkIds") and any(x is boss for x in tools_team_mod.peers(k, writer)) and any(x is writer for x in tools_team_mod.peers(k, boss)),
      "hierarchy: boss and direct subordinates can talk to each other without any ticking")
note_b = runner.team_note(k, boss)
check("上下级之间默认可以直接沟通" in note_b and "「写手」" in note_b and "delegate_task" in note_b and "用户另外允许你直接找这些同事" not in note_b,
      "hierarchy: the boss is told it can talk to its subordinates, and still delegates formal tasks")
reset(boss, writer)
msgs = run(writer, "CMD-ASK-PEER:总管:这一段要不要改")
asked_msg = next((m for m in boss["Messages"] if m["Role"] == "user"), {})
check("【下级「写手」找你商量】" in asked_msg.get("Content", "") and any("找「总管」商量" in l and "回复了" in l for l in tool_lines(msgs)),
      "hierarchy: a subordinate asked its boss directly and got the reply")
# 上级把事交给它、正等它交回时：找上级不会卡死，告诉它把问题写进汇报
_ctx_sub = run_context.RunContext(k)
_ctx_sub.from_agent = boss
model.busy(k).add(boss["Id"])
try:
    out = tools_team_mod.ask_peer(k, writer, {"agent": "总管", "message": "这一步怎么做"}, _ctx_sub)
finally:
    model.busy(k).discard(boss["Id"])
check(out.get("is_error") and "写进你的汇报" in out.get("text", ""), "hierarchy: while the boss waits on it, it is told to put the question in its report")
reset(boss, writer)

# Claude Code 驱动的主体：权限开了、工作目录没选时，说明里写清楚缺的是工作目录（免得以为是权限没生效）
from wp.connect import claude_code as cc_mod  # noqa: E402
no_dir = model.new_agent("没目录的", FullLocal=True, AllowCommands=True, WorkDir="")
tools_none = cc_mod.tools_for(no_dir)
note_none = cc_mod.role_text(k, no_dir, tools_none, str(work))
with_dir = model.new_agent("有目录的", FullLocal=True, AllowCommands=True, WorkDir=str(work))
tools_some = cc_mod.tools_for(with_dir)
note_some = cc_mod.role_text(k, with_dir, tools_some, str(work))
check(not tools_none and "还没有给你选工作目录" in note_none and "Bash" in tools_some and "还没有给你选工作目录" not in note_some,
      "claude code: with permissions on but no work folder, it is told exactly that (and gets the tools once a folder is set)")

c["RequireReview"] = True
c["SendBackLimit"] = 10
reset(boss, writer)
msgs = run(boss, "REVIEW-BACK2:写手", timeout=40)
check(last_reply(msgs).get("Content") == "REVIEW-BACK2-DONE backs=2", f"review: sent back twice, then accepted ({last_reply(msgs).get('Content')!r})")
check(any("【打回重做，第 2 次】" in m["Content"] for m in writer["Messages"]) and any("✓ 上级「总管」验收通过了这件事" in m["Content"] for m in writer["Messages"]),
      "review: the subordinate saw both send-backs and the acceptance")

reset(boss, writer)
msgs = run(boss, "REVIEW-LAZY:写手", timeout=40)
check(any("工作台提醒它" in l for l in tool_lines(msgs)) and last_reply(msgs).get("Content") == "REVIEW-LAZY-DONE nudged=True",
      "review: ending without reviewing gets a reminder, then it accepts")

c["SendBackLimit"] = 1
reset(boss, writer)
msgs = run(boss, "REVIEW-LOOP:写手", timeout=40)
stops = [l for l in tool_lines(msgs) if l.startswith("（已停下来")]
check(bool(stops) and "上限（1 次）" in stops[-1], f"review: the send-back limit halts the whole job and tells the user ({stops[-1][:60] if stops else ''!r})")
check(not model.is_busy(k, boss["Id"]) and not model.is_busy(k, writer["Id"]), "review: everything stopped after the halt")
c["RequireReview"] = False
c["SendBackLimit"] = 10

# 申请新建下级：用户拒绝 / 同意；新下级没有任何权限
ctx = run_context.RunContext(k)
answer[0] = "拒绝"
out = tools.execute_full(k, boss, "create_subordinate", {"name": "新帮手", "role": "帮忙"}, ctx)
check(out["is_error"] and not any(a["Name"] == "新帮手" for a in c["Agents"]), "subordinate: refused request creates nothing")
answer[0] = "允许这一次"
out = tools.execute_full(k, boss, "create_subordinate", {"name": "新帮手", "role": "帮忙"}, ctx)
new = next((a for a in c["Agents"] if a["Name"] == "新帮手"), None)
check(not out["is_error"] and new is not None and new["ParentId"] == boss["Id"] and new["CodeAccess"] == "None"
      and not new["PanelAccess"] and not new["CanCreateSubordinates"] and not new["AllowCommands"],
      "subordinate: approved request creates a direct subordinate with no permissions")
if new is not None:
    c["Agents"].remove(new)

# ───────────────────────── 5. 插话、打断、停止 ─────────────────────────

reset(boss)
runner.send(k, boss["Id"], "STEER-SLOW")
wait_until(lambda: model.is_busy(k, boss["Id"]), 5)
pump(1.0)
said = runner.steer(k, boss["Id"], "STEER-LEFT 也看看别的")
check("插话" in said, f"steer: steering while busy returns a note for the UI ({said!r})")
wait_until(lambda: not model.is_busy(k, boss["Id"]), 40)
pump(0.2)
reply = last_reply(boss["Messages"])
check(reply.get("Content", "").startswith("STEER-SEEN results=1 interjection=True"),
      f"steer: the interjection reached the model before the next step ({reply.get('Content', '')[:50]!r})")
check(any(m["Role"] == "tool" and m["Content"] == "✉ 这句插话交给它了" for m in boss["Messages"]), "steer: the note under the interjection says it was delivered")
check(runner.steer(k, boss["Id"], "没人在干活") is False, "steer: nothing to steer when idle (False: the text stays in the input box)")

reset(boss)
runner.send(k, boss["Id"], "STEER-HANG")
wait_until(lambda: any(m["Role"] == "assistant" and "HANG-PIECE" in m["Content"] for m in boss["Messages"]), 10)
t0 = time.time()
runner.steer(k, boss["Id"], "STEER-REDIRECT 换个方向", interrupt=True)
wait_until(lambda: not model.is_busy(k, boss["Id"]), 20)
took = time.time() - t0
reply = last_reply(boss["Messages"])
check(reply.get("Content", "").startswith("REDIRECT-SEEN interrupted=True") and took < 10,
      f"interrupt: the slow answer was cut off and the new direction handled ({took:.1f}s, {reply.get('Content', '')[:40]!r})")
check(any(m["Role"] == "tool" and "已经打断" in m["Content"] for m in boss["Messages"]), "interrupt: the note says it was interrupted and delivered")

reset(boss)
runner.send(k, boss["Id"], "STEER-HANG")
wait_until(lambda: any(m["Role"] == "assistant" and "HANG-PIECE" in m["Content"] for m in boss["Messages"]), 10)
t0 = time.time()
runner.stop(k, boss["Id"])
stopped_fast = wait_until(lambda: not model.is_busy(k, boss["Id"]), 10)
pump(0.2)
check(stopped_fast and time.time() - t0 < 5 and boss["Messages"][-1]["Content"] == "（已停止）",
      f"stop: the run stops at once and says so ({boss['Messages'][-1]['Content']!r})")

# ───────────────────────── 6. 面板工具 ─────────────────────────

reset(boss, tester)
msgs = run(boss, "PNL-OVERVIEW")
check(any("查看面板上有什么" in l for l in tool_lines(msgs)) and "栏目" in last_reply(msgs).get("Content", ""), "panel: overview lists sections")
msgs = run(boss, "PNL-SECTION")
check(any(s["Name"] == "AI-SECTION" for s in c["Sections"]) and list((work / "data" / "panel-backups").glob("config-*.json")),
      "panel: add_section after confirmation, with a backup of the panel data first")
msgs = run(boss, "PNL-ADDNOTE")
note_box = next((w for s in c["Sections"] for w in s["Widgets"] if w.get("Title") == "AI-NOTE"), None)
check(note_box is not None and model.kind_of(note_box) == "Note", "panel: add_widget put a note box in the new section")
answer[0] = "拒绝"
msgs = run(boss, "PNL-NOTEDENY")
check(note_box is not None and "MUST-NOT-APPEAR" not in note_box.get("Text", ""), "panel: a refused change is not applied")
answer[0] = "允许这一次"
msgs = run(boss, "PNL-NOTE")
check(note_box is not None and note_box.get("Text") == "written by the agent", "panel: panel_note changed the note")
msgs = run(boss, "PNL-SCHED")
task = next((t for t in c["Schedules"] if t["Name"] == "AI-TASK"), None)
check(task is not None and task["AgentId"] == tester["Id"] and task["Repeat"] == "weekly" and sorted(task["Days"]) == [1, 3, 5],
      "panel: schedule for a subordinate created (weekly, Mon/Wed/Fri)")
msgs = run(boss, "PNL-SRVSECRET")
check(any("想改登录信息" in l for l in tool_lines(msgs)) and not secret.get(server, "Password"), "panel: an attempt to set a server password is refused")
msgs = run(tester, "PNL-SCHEDBOSS")
check(not any(t["Name"] == "BOSS-TASK" for t in c["Schedules"]) and any("不能交给它" in l for l in tool_lines(msgs)),
      "panel: cannot schedule work for its boss")
msgs = run(boss, "PNL-SERVER")
check(server["Name"] == "renamed-box" and server["Port"] == 2222, "panel: server name and port edited after confirmation")

# ───────────────────────── 7. 定时任务 ─────────────────────────

now = datetime.datetime.now()
missed = model.new_schedule("补跑测试")
missed.update({"AgentId": writer["Id"], "Prompt": "SCHEDULED hello", "Repeat": "once",
               "At": model.to_text(now - datetime.timedelta(minutes=5)), "Since": model.to_text(now - datetime.timedelta(minutes=30))})
c["Schedules"].append(missed)
reset(writer)
check(any(t is missed for _, t in scheduler.due_tasks(k)), "scheduler: a once-task in the past (while closed) is due")
scheduler.tick(k)
check(wait_until(lambda: (missed.get("LastResult") or "").startswith("完成"), 20), f"scheduler: the due task ran ({missed.get('LastResult')!r})")
first = next((m for m in writer["Messages"] if m["Role"] == "user"), {})
check("【定时任务「补跑测试」到点了（原定" in first.get("Content", "") and "现在补上" in first.get("Content", ""),
      "scheduler: a missed run says it is being made up")
check(missed["Enabled"] is False and schedule.next_run(missed) is None and scheduler.running(k) is None, "scheduler: a once-task is switched off after running")

task2 = model.new_schedule("每隔")
task2.update({"AgentId": writer["Id"], "Prompt": "INTERVAL hello", "Repeat": "interval", "EveryMinutes": 5,
              "Since": model.to_text(now - datetime.timedelta(minutes=6))})
c["Schedules"].append(task2)
scheduler.start(k)
check(wait_until(lambda: (task2.get("LastResult") or "").startswith("完成"), 15), "scheduler: start() runs due tasks shortly after opening")
nxt = schedule.next_run(task2)
check(nxt is not None and nxt > datetime.datetime.now(), "scheduler: an interval task is rescheduled into the future")
scheduler.stop(k)
check(k.runtime["scheduler"]["timer"] is None, "scheduler: stop() stops the clock")

monday9 = datetime.datetime(2026, 11, 30, 9, 0)        # 星期一
t = {"Repeat": "weekly", "At": model.to_text(monday9), "Days": [3, 5], "Enabled": True}
check(schedule.next_after(t, monday9) == datetime.datetime(2026, 12, 2, 9, 0), "schedule: weekly picks the next listed weekday")
t = {"Repeat": "daily", "At": model.to_text(monday9), "Enabled": True}
check(schedule.next_after(t, datetime.datetime(2026, 11, 30, 10, 0)) == datetime.datetime(2026, 12, 1, 9, 0), "schedule: daily after today's time is tomorrow")
check(schedule.describe({"Repeat": "interval", "EveryMinutes": 120}) == "每隔 2 小时" and schedule.describe(t) == "每天 09:00", "schedule: describe")
p = schedule.parse_time("明天 9:30")
check(p is not None and p.date() == datetime.date.today() + datetime.timedelta(days=1) and (p.hour, p.minute) == (9, 30), "schedule: 明天 9:30")
p = schedule.parse_time("11-28 14:30")
check(p is not None and (p.month, p.day, p.hour) == (11, 28, 14), "schedule: 11-28 14:30")
check(schedule.parse_time("2026年1月2日 8:05") == datetime.datetime(2026, 1, 2, 8, 5) and schedule.parse_time("乱写") is None, "schedule: full dates and nonsense")

# ───────────────────────── 8. 代理、出错、模型列表、测试连接 ─────────────────────────

text = ai_client.simple(k, ai_proxied, "经过代理 hello")
log = (logs / "proxy.log").read_text(encoding="utf-8") if (logs / "proxy.log").exists() else ""
check(text.startswith("收到") and f"POST http://127.0.0.1:{PORT_AI}/v1/chat/completions" in log,
      f"proxy: a fixed proxy with an account carries the request ({text[:20]!r}, {log[-120:]!r})")
try:
    ai_client.simple(k, ai_dead_proxy, "hello")
    err = ""
except Exception as e:
    err = str(e)
check(f"通过代理 127.0.0.1:{PORT_DEAD} 没有连上" in err, f"proxy: a dead proxy is explained in Chinese ({err[:70]!r})")
text = ai_client.simple(k, ai_extract, "经过提取链接 hello")
text2 = ai_client.simple(k, ai_extract, "再来一次")
check(text.startswith("收到") and text2.startswith("收到") and len(extract_calls) == 1, f"proxy: extraction link fetched once, proxy reused ({len(extract_calls)} calls)")
check(net.describe(net.proxy_of(ai_extract), k) == f"经代理 API 取到的代理 127.0.0.1:{PORT_PROXY}", "proxy: describe names the proxy in use")
env = {"HTTPS_PROXY": "x"}
net.apply_proxy_env(k, ai_proxied, env)
check(env.get("HTTPS_PROXY") == f"http://puser:ppass@127.0.0.1:{PORT_PROXY}" and "ALL_PROXY" not in env, "proxy: handed to external programs as HTTPS_PROXY")
try:
    ai_client.simple(k, ai_bad, "hello")
    err = ""
except Exception as e:
    err = str(e)
check(err.startswith("HTTP 401 密钥不对或已失效"), f"errors: a rejected key is explained ({err[:40]!r})")
gone = make_ai("nobody-home", "openai", f"http://127.0.0.1:{PORT_DEAD}/v1", "mock")
try:
    ai_client.simple(k, gone, "hello")
    err = ""
except Exception as e:
    err = str(e)
check("拒绝连接" in err or "连不上" in err or "失败" in err, f"errors: a closed port is explained in Chinese ({err[:50]!r})")
nokey = model.new_ai("缺密钥", "openai")
nokey.update({"BaseUrl": "https://api.example.com/v1", "Model": "x"})
try:
    ai_client.simple(k, nokey, "hello")
    err = ""
except Exception as e:
    err = str(e)
check("还没填 API 密钥" in err, "errors: a missing key is caught before sending")

ok, said = ai_client.test(k, ai_openai)
check(ok and said.startswith("连接成功。AI 的回复："), f"test: settings 'test connection' ({said[:30]!r})")
listing = model_catalog.fetch(k, ai_openai)
ids = [m["Id"] for m in listing["models"]]
check(ids[:2] == ["text-embedding-mock", "mock-newest"] and listing["from_service"] and not model_catalog.looks_like_chat("text-embedding-mock"),
      f"models: OpenAI list sorted newest first ({ids})")
listing = model_catalog.fetch(k, ai_claude)
check([m["Id"] for m in listing["models"]] == ["claude-mock-c", "claude-mock-b", "claude-mock-a"], "models: Claude list over two pages")

# “完全放开”的服务器：服务器那一块的 unconfirmed 不管是 (k, agent, server) 还是 (agent, server) 都能用
grant = {"ServerId": server["Id"], "Access": "EditAndRun", "NoConfirm": True}
opened = dict(tester, Servers=[grant])
check(tools_files.fully_open(k, opened) == [f"服务器「{server['Name']}」"] and tools_files.fully_open(k, tester) == [],
      "fully_open: a server opened up without confirmation is listed (with a configured server)")
import importlib  # noqa: E402
try:
    st_mod = importlib.import_module("wp.agents.server_tools")
except ModuleNotFoundError:
    st_mod = None
if st_mod is not None and hasattr(st_mod, "unconfirmed"):
    real = st_mod.unconfirmed
    try:
        st_mod.unconfirmed = lambda agent, sv: bool(agent.get("Servers"))         # 两个参数的写法
        two = tools_files.server_unconfirmed(k, opened, server)
        st_mod.unconfirmed = lambda k_, agent, sv: bool(agent.get("Servers"))     # 三个参数的写法
        three = tools_files.server_unconfirmed(k, opened, server)
        st_mod.unconfirmed = lambda *a: (_ for _ in ()).throw(TypeError("bad"))     # 对不上：自己算
        fallback = tools_files.server_unconfirmed(k, opened, server)
    finally:
        st_mod.unconfirmed = real
    check(two and three and fallback, "fully_open: server_tools.unconfirmed called with whichever signature it has")
from wp.agents import panel_tools_schedules  # noqa: E402
warn = panel_tools_schedules.unasked_warning(k, opened)
check(warn is not None and "完全放开" in warn, "panel: the schedule confirmation warns about a fully opened server")

# 插话交给外部智能体的那几样：取走、放回、没送到
live_ctx = run_context.RunContext(k)
live = run_context.LiveRun(k, writer, live_ctx)
live_ctx.live = live
live.add("第一句", False, False)
live.add("第二句", True, False)
check(live_ctx.has_steering() and live_ctx.steering_interrupts(), "steering: pending interjections and the interrupt flag are visible")
items = live_ctx.take_steering()
check([i["text"] for i in items] == ["第一句", "第二句"] and items[1]["interrupt"] and not live_ctx.has_steering(),
      "steering: take_steering hands over text + interrupt and marks them delivered")
live_ctx.steering_back(items[:1])
check(live_ctx.has_steering() and not items[0]["_note"]["settled"], "steering: steering_back puts one back")
live_ctx.steering_lost(live_ctx.take_steering(), "测试")
check(items[0]["_note"]["bubble"].get("NotSent") is True and "没送到" in items[0]["_note"]["line"]["Content"],
      "steering: steering_lost marks the bubble as not sent")

# 外部智能体驱动的主体：整轮交给 acp.run_turn（这里换成一个假的，不启动任何程序）
try:
    acp_mod = importlib.import_module("wp.connect.acp")
except ModuleNotFoundError:
    acp_mod = None
if acp_mod is not None:
    ai_acp = model.new_ai("fake-acp", "acp")
    ai_acp["Command"] = "fake-agent"
    c["Ais"].append(ai_acp)
    ext = model.new_agent("外援", AiId=ai_acp["Id"], ParentId=boss["Id"])
    c["Agents"].append(ext)
    seen_turn = {}

    def fake_turn(k_, agent_, ai_, prompt_, ctx_, on_event, from_agent=None):
        seen_turn.update(prompt=prompt_, from_agent=from_agent, steer=hasattr(ctx_, "take_steering"))
        on_event("thinking", "想一想")
        on_event("text", "先看看")
        on_event("tool", "🔧 读取文件 a.txt")
        on_event("tool_result", {"tool": "🔧 读取文件 a.txt", "line": "🔧 读取文件 a.txt  →  读了 3 行", "is_error": False})
        on_event("break")
        on_event("text", "做完了 EXT-DONE")
        return {"text": "做完了 EXT-DONE", "error": None}
    real_turn = acp_mod.run_turn
    acp_mod.run_turn = fake_turn
    try:
        reset(boss, ext)
        msgs = run(ext, "直接问它")
        replies = [m["Content"] for m in msgs if m["Role"] == "assistant"]
        check(replies == ["先看看", "做完了 EXT-DONE"] and "🔧 读取文件 a.txt  →  读了 3 行" in tool_lines(msgs)
              and msgs[1].get("Thinking") == "想一想" and seen_turn.get("prompt") == "直接问它" and seen_turn.get("steer"),
              f"external: run_turn events become bubbles and tool lines ({replies})")
        msgs = run(boss, "CMD-TELL-WRITER: x")       # 先确认派活本身没问题
        ctx_ext = run_context.RunContext(k)
        reply = runner.run_and_wait(k, ext["Id"], "上级交代的事", from_agent=boss, ctx=ctx_ext)
        check(reply == "做完了 EXT-DONE" and (seen_turn.get("from_agent") or {}).get("Name") == "总管" and seen_turn.get("prompt") == "上级交代的事",
              "external: a task from a boss passes from_agent (the program writes who asked)")
        acp_mod.run_turn = lambda *a, **kw: {"text": "", "error": "已停止", "cancelled": True}
        before_n = len(ext["Messages"])
        msgs = run(ext, "会被停下")
        check(ext["Messages"][-1]["Content"] == "（已停止）", "external: a cancelled turn is recorded as stopped")
        acp_mod.run_turn = lambda *a, **kw: {"text": "", "error": "程序没启动起来"}
        msgs = run(ext, "会出错")
        check(last_reply(msgs).get("IsError") and "程序没启动起来" in last_reply(msgs).get("Content", ""), "external: an error is shown in the chat")
    finally:
        acp_mod.run_turn = real_turn
        c["Agents"].remove(ext)

# 确认框：这一轮已经不要结果了，就不弹、按拒绝算（dialogs.ask 支持 cancel 时也交给它）
gone_ev = threading.Event()
gone_ev.set()
before_asks = len(asked)
check(tools_files.ask(k, boss, "想做点什么", "细节", cancel=gone_ev) == "deny" and len(asked) == before_asks,
      "confirm: a stopped turn gets no dialog and counts as refused")
live_ev = threading.Event()
answer[0] = "允许这一次"
att0 = k.runtime.get("attention_asked", 0)
check(tools_files.ask(k, boss, "想做点什么", "细节", cancel=live_ev) == "allow", "confirm: with a live turn the user's answer counts")
check(k.runtime.get("attention_asked", 0) == att0 + 1, "confirm: an AI waiting for you calls the workbench to the front")
from wp.ui import dialogs as dialogs_mod  # noqa: E402
dialogs_mod.ask(k, "普通的框", "你自己点开的操作")
check(k.runtime.get("attention_asked", 0) == att0 + 1, "confirm: ordinary dialogs you opened yourself do not")
# 叫到前面：最小化了就还原（原来最大化的照旧最大化），确认框放在所有窗口最上面
from PySide6 import QtCore as _QtCore  # noqa: E402
_win = QtWidgets.QMainWindow()
_win.resize(500, 400)
_win.showMaximized()
app.processEvents()
_win.setWindowState(_win.windowState() | _QtCore.Qt.WindowState.WindowMinimized)
app.processEvents()


class _KW:
    window = _win


_box = QtWidgets.QMessageBox(_win)
was_min = _win.isMinimized()
dialogs_mod.get_attention(_KW, _box)
app.processEvents()
check(was_min and not _win.isMinimized() and _win.isMaximized()
      and bool(_box.windowFlags() & _QtCore.Qt.WindowType.WindowStaysOnTopHint),
      "attention: a minimized workbench comes back (still maximized) and the confirm box stays on top")
_box.deleteLater()
_win.close()
_win.deleteLater()

# 插话：它正在等下级交回来时，那行小字写清楚“等那边交回结果才会看到”
_ctx_boss = run_context.RunContext(k)
_live_boss = run_context.LiveRun(k, boss, _ctx_boss)
_live_sub = run_context.LiveRun(k, writer, _ctx_boss.child())
_running = runner._state(k)["running"]
_running["test-boss"], _running["test-sub"] = _live_boss, _live_sub
try:
    _note = _live_boss.add("先做架构图", False, False)
    _live_boss.delivered(_note)
    check("等「写手」做完交下去的事" in _note["line"]["Content"] and "才会看到" in _note["line"]["Content"],
          "steer: while waiting on a subordinate, the note says it will be read once that comes back")
    del _running["test-sub"]
    _note2 = _live_boss.add("再说一句", False, False)
    _live_boss.delivered(_note2)
    check(_note2["line"]["Content"] == "✉ 这句插话交给它了", "steer: otherwise the note stays as before")
finally:
    _running.pop("test-boss", None)
    _running.pop("test-sub", None)
    reset(boss)

# 停止开关：挂在上一级下面
parent = run_context.Cancel()
child = run_context.Cancel(parent)
hit = []
child.on_cancel(lambda: hit.append(1))
parent.set()
check(child.is_set() and hit == [1], "cancel: a linked cancel follows its parent and calls back")

audit = (work / "data" / "audit.log").read_text(encoding="utf-8") if (work / "data" / "audit.log").exists() else ""
check("写入文件 out.txt" in audit and "失败/拒绝：用户已拒绝" in audit, "audit: tool use is written to audit.log")
check(tools.describe(k, "read_file", {"path": "a.txt"}) == "读取文件 a.txt" and "已拒绝" not in runner.context_for(k, boss),
      "describe / context_for work")

# ───────────────────────── 收尾 ─────────────────────────

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
