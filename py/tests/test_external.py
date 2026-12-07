"""
自测：外部智能体那一块——Claude Code（用 tools/mock_claude.py 和一个会报告处理进度的小模拟程序）、工具通道（传话筒）、
ACP 外部智能体（tools/mock_acp.py）、MCP 服务（tools/mock_mcp.py 和一个本机的网址型模拟服务）、
把 Claude Code 放进工作台（本机的模拟下载站）、「设置 → MCP 服务」页。

不开窗口（Qt 的 offscreen），数据放在临时文件夹，不碰真的 Claude Code、真的 AI 服务、dist、py-data。

    python py/tests/test_external.py
"""
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]           # py/
REPO = SRC.parent
TOOLS = REPO / "tools"
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-ext-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
os.environ["WORKPANEL_DATA"] = str(work / "mock-state")     # mock_claude.py 把它认得的会话记在这里
(work / "mock-state").mkdir()
for name in ("WORKPANEL_RELAY_PIPE", "WORKPANEL_RELAY_TOKEN", "WORKPANEL_CLAUDE_RELEASES"):
    os.environ.pop(name, None)
sys.path[:0] = [str(SRC), str(DEPS)]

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


def in_background(fn, timeout=90):
    """在后台线程里跑 fn，界面线程照常处理事件（工具要转回界面线程做的事不会卡住）。返回 fn 的结果。"""
    box = {}

    def run():
        try:
            box["r"] = fn()
        except BaseException as e:      # noqa: BLE001
            box["e"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    end = time.time() + timeout
    while t.is_alive() and time.time() < end:
        app.processEvents()
        t.join(0.02)
    if t.is_alive():
        raise TimeoutError("后台的事 %d 秒没做完" % timeout)
    if "e" in box:
        raise box["e"]
    return box.get("r")


k = kernel.Kernel(app)
store.load(k)
cfg = model.cfg(k)
cfg["ShowThinking"] = False

asked = []          # 弹过的确认框：(标题, 正文, 按钮)
answers = {"next": "允许这一次"}


def auto_answer(title, text, buttons):
    asked.append((title, text, list(buttons)))
    want = answers["next"]
    return want if want in buttons else buttons[0]


k.runtime["auto_answer"] = auto_answer

from wp.connect import acp, claude_code, installer, mcp, tool_relay  # noqa: E402

try:
    from wp.agents import run_context
except Exception:           # 引擎那一块还没有时，用一个最小的替身
    run_context = None


class MiniCtx:
    def __init__(self):
        self.cancel = threading.Event()
        self.depth = 0
        self.steer = []
        self.approve_all_writes = False
        self.approved_mcp = set()

    def take_steering(self):
        out, self.steer = self.steer, []
        return out


def new_ctx():
    if run_context is not None:
        return run_context.RunContext(k)
    return MiniCtx()


def steer(ctx, agent, text, interrupt=False):
    """用户在它干活时插一句话。"""
    if run_context is not None:
        if ctx.live is None:
            ctx.live = run_context.LiveRun(k, agent, ctx)
        k.ui(lambda: ctx.live.add(text, interrupt, False))
    else:
        ctx.steer.append({"text": text, "interrupt": interrupt})


def collect():
    events = []

    def on_event(kind, data):
        events.append((kind, data))
    return events, on_event


def texts(events, kind):
    return [d for kd, d in events if kd == kind]


# ───────────────────────── 工作目录、AI、主体 ─────────────────────────

proj = work / "proj"
proj.mkdir()
wrapper = work / "fake-claude.cmd"
wrapper.write_text(f'@echo off\r\n"{sys.executable}" "{TOOLS / "mock_claude.py"}" %*\r\n', encoding="ascii")

cc_ai = model.new_ai("模拟 Claude Code", "claude-code")
cc_ai["Command"] = str(wrapper)
cfg["Ais"].append(cc_ai)
coder = model.new_agent("编程测试", AiId=cc_ai["Id"], WorkDir=str(proj), CodeAccess="WriteConfirm")
cfg["Agents"].append(coder)


def cc_turn(prompt, agent=coder, ai=cc_ai, ctx=None, answer="允许这一次"):
    answers["next"] = answer
    ctx = ctx or new_ctx()
    events, on_event = collect()
    result = in_background(lambda: claude_code.run_turn(k, agent, ai, prompt, ctx, on_event))
    return result, events


# ───────────────────────── 1. Claude Code：找程序 ─────────────────────────

check(claude_code.locate(k, cc_ai) == str(wrapper) and claude_code.where(k, cc_ai) == "custom",
      "claude code: a filled-in command is used as is (where = custom)")
check(claude_code.own_folders(k) == [Path(store.data_dir()) / "claude-code"],
      "claude code: with a test data folder the own copy lives only there (never %LOCALAPPDATA%)")
check(claude_code.tools_for(coder) == ["Read", "Glob", "Grep", "Edit", "Write", "NotebookEdit"],
      "claude code: built-in tools follow the agent's permissions (no Bash without command permission)")
rules = claude_code.settings(k)["permissions"]
check(any(r.startswith("Read(//") and "/**" in r for r in rules["deny"]) and "Read(**/.env)" in rules["deny"]
      and rules["ask"] == ["Bash", "PowerShell"], "claude code: settings.json denies secrets and the fenced folders, asks for every command")

# ───────────────────────── 2. 一轮对话：文字、会话编号、思考过程 ─────────────────────────

r, ev = cc_turn("你好 CC-TEXT")
check(r.get("error") == "" and r["text"] == "CC-REPLY: 你好 CC-TEXT", f"claude code: a plain turn returns its answer ({r})")
check("".join(texts(ev, "text")) == "CC-REPLY: 你好 CC-TEXT", "claude code: the answer streams in as text pieces")
check(not any("MUST-NOT-SHOW" in str(d) for _, d in ev), "claude code: thinking is not shown while 'show thinking' is off")
first_session = coder.get("AcpSessionId")
check(bool(first_session) and coder.get("AcpSessionAi") == cc_ai["Id"], "claude code: its session id is remembered on the agent")

cfg["ShowThinking"] = True
r, ev = cc_turn("CC-INFO THINK-ALOUD")
info = r["text"]
check("resumed=True" in info and coder["AcpSessionId"] == first_session, f"claude code: the next turn resumes the session ({info[:80]})")
check("restricted=True" in info and "strict=True" in info and "prompts=stdio" in info and "asks=Bash+PowerShell" in info
      and "tilde=True" in info and "role_ok=True" in info, "claude code: started headless with --restricted, strict MCP, stdio permission prompts, the role file")
check("tools=[Read,Glob,Grep,Edit,Write,NotebookEdit]" in info, "claude code: only the allowed built-in tools are offered")
check("".join(texts(ev, "thinking")) == "SHOW-THIS-THOUGHT-CC", "claude code: streamed thinking is shown once when switched on")
cfg["ShowThinking"] = False

# 设置页的“测试连接”：看版本和登录状态，不发消息
ok, text = in_background(lambda: claude_code.test(k, cc_ai))
check(ok and "9.9.9" in text and "已登录（mock-user@example.com，max）" in text, f"setup: the connection test reads version and login ({text[:60]})")

# 套餐模式：同一个官方程序连到别家的套餐接口（环境变量），代理也交给它
plan_ai = model.new_ai("模拟套餐", "claude-code")
plan_ai.update({"Command": str(wrapper), "PlanMode": True, "BaseUrl": "https://open.example.com/api/anthropic", "Model": "glm-x"})
secret.put(plan_ai, "ApiKey", "plan-key-123")
secret.put(plan_ai, "Env", "WP_TEST_EXTRA=yes")
secret.put(plan_ai, "Proxy", "127.0.0.1:18869")
cfg["Ais"].append(plan_ai)
planner = model.new_agent("套餐测试", AiId=plan_ai["Id"])
cfg["Agents"].append(planner)
r, _ = cc_turn("CC-INFO", agent=planner, ai=plan_ai)
check("base=https://open.example.com/api/anthropic token_ok=True apikey_set=False model_env=glm-x haiku=glm-x traffic_off=1 extra=yes"
      in r["text"] and "proxy=http://127.0.0.1:18869" in r["text"] and "model_arg=glm-x" in r["text"],
      f"plan: base url, key, model tiers, extra env and proxy reach Claude Code ({r['text'][-150:]})")
check("tools=[]" in r["text"] and Path(r["text"].split("cwd=")[1].split(" ")[0]).name == planner["Id"],
      "plan: an agent without file access gets no tools and works in its own empty folder")
ok, text = in_background(lambda: claude_code.test(k, plan_ai))
check(ok and "PLAN-TEST-REPLY asked=True restricted=True tools=[]" in text and "token_ok=True" in text,
      f"plan: the connection test asks one question through the plan ({text[-80:]})")
secret.put(plan_ai, "ApiKey", "")
plan_ai["BaseUrl"] = "https://open.example.com/x"
r, _ = cc_turn("CC-INFO", agent=planner, ai=plan_ai)
check("还没填套餐的密钥" in r["error"], "plan: without a key it never starts (the Claude login could leak to the third party)")

# ───────────────────────── 3. 许可请求：允许 / 拒绝 / 不问就拒绝 ─────────────────────────

asked.clear()
r, ev = cc_turn("CC-WRITE", answer="允许这一次")
written = proj / "cc-out.txt"
check(r["text"] == "WRITE-ALLOWED" and written.exists(), f"permission: an allowed write goes through ({r})")
check(len(asked) == 1 and "cc-out.txt" in asked[0][1] and "允许这一次" in asked[0][2], "permission: the user was asked, with the file named")
check(any(isinstance(d, dict) and d.get("result") == "完成" for d in texts(ev, "tool_result")), "permission: the tool line ends with 完成")
audit = (Path(store.data_dir()) / "audit.log").read_text(encoding="utf-8")
check("Claude Code 请求许可：写入文件 cc-out.txt\t允许" in audit, "permission: the decision is written to audit.log")

asked.clear()
written.unlink()
r, ev = cc_turn("CC-WRITE", answer="拒绝")
check(r["text"] == "WRITE-REJECTED" and not written.exists() and len(asked) == 1, f"permission: a denied write does not happen ({r})")
check(any(isinstance(d, dict) and "用户拒绝了" in d.get("line", "") and d.get("is_error") for d in texts(ev, "tool_result")),
      "permission: the tool line says the user refused")

asked.clear()
r, _ = cc_turn("CC-ESCAPE")
check(r["text"] == "ESCAPE-REJECTED" and not asked and not (work / "cc-escape.txt").exists(),
      "permission: a write outside the work folder is refused without asking")
r, _ = cc_turn("CC-SECRET")
check(r["text"] == "SECRET-REJECTED" and not asked and not (proj / ".env").exists(), "permission: a write to .env is refused without asking")
r, _ = cc_turn("CC-EXEC")
check(r["text"] == "EXEC-REJECTED" and not asked, "permission: a command is refused for an agent without command permission")
coder["AllowCommands"] = True
r, _ = cc_turn("CC-EXEC", answer="允许这一次")
check(r["text"] == "EXEC-ALLOWED" and len(asked) == 1 and "echo cc-ran" in asked[0][1], "permission: with command permission every command is asked about")
coder["AllowCommands"] = False

# 写大文件时它一边等答复一边往外写很多东西：工作台必须一直读（旧版要把内容原样抄回去，新版只回一句“允许”）
t0 = time.time()
r, _ = cc_turn("CC-FLOOD")
check(r["text"] == "CC-FLOOD-OK allowed=True shape_ok=True size=100000" and time.time() - t0 < 60,
      f"deadlock: an old version streaming 400 KB while a 100 KB answer is written does not hang ({r['text'][:60]})")
r, _ = cc_turn("CC-FLOODNEW")
check(r["text"] == "CC-FLOOD-OK allowed=True shape_ok=True size=100000", "deadlock: a new version gets a bare allow")

r, _ = cc_turn("CC-NOLOGIN")
check("还没有登录" in r["error"], f"claude code: 'not logged in' becomes a clear message ({r['error'][:40]})")

coder["AcpSessionId"] = "no-such-session"
r, ev = cc_turn("你好 again")
check(r["text"] == "CC-REPLY: 你好 again" and any("找不到之前的会话" in str(d) for d in texts(ev, "status"))
      and coder["AcpSessionId"] != "no-such-session", "claude code: a lost session starts over with a note")

# ───────────────────────── 4. 插话（用户在它干活时说话） ─────────────────────────

fake_life = work / "fake_life.py"
fake_life.write_text(r'''
import json, sys, threading, queue, time, uuid
def emit(o):
    sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n"); sys.stdout.flush()
inbox = queue.Queue()
def pump():
    for line in sys.stdin:
        if line.strip():
            inbox.put(json.loads(line))
    inbox.put(None)
threading.Thread(target=pump, daemon=True).start()
first = inbox.get()
sid = str(uuid.uuid4())
emit({"type": "system", "subtype": "init", "session_id": sid, "claude_code_version": "9.9.9"})
def life(u, state):
    emit({"type": "command_lifecycle", "command_uuid": u, "state": state})
def say(t):
    emit({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": t}]}, "parent_tool_use_id": None})
def result(t, err=False, sub="success"):
    emit({"type": "result", "subtype": sub, "is_error": err, "result": t, "session_id": sid})
life(first["uuid"], "started")
queued, interrupted = [], False
end = time.time() + 8
while time.time() < end:
    try:
        m = inbox.get(timeout=0.1)
    except queue.Empty:
        continue
    if m is None:
        sys.exit(0)
    if m.get("type") == "user":
        life(m["uuid"], "queued"); queued.append(m)
    elif m.get("type") == "control_request" and m["request"].get("subtype") == "interrupt":
        emit({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"]}})
        interrupted = True
    if queued and (interrupted or time.time() > end - 7):
        break
if interrupted:
    result("", True, "error_during_execution")
else:
    say("FIRST-DONE"); result("FIRST-DONE")
life(first["uuid"], "completed")
for m in queued:
    life(m["uuid"], "started")
    say("SECOND: " + m["message"]["content"]); result("SECOND: " + m["message"]["content"])
    life(m["uuid"], "completed")
while inbox.get() is not None:
    pass
''', encoding="utf-8")
life_cmd = work / "fake-life.cmd"
life_cmd.write_text(f'@echo off\r\n"{sys.executable}" "{fake_life}" %*\r\n', encoding="ascii")
life_ai = model.new_ai("会报告进度的 Claude Code", "claude-code")
life_ai["Command"] = str(life_cmd)
cfg["Ais"].append(life_ai)
lifer = model.new_agent("插话测试", AiId=life_ai["Id"], WorkDir=str(proj), CodeAccess="ReadOnly")
cfg["Agents"].append(lifer)


def steered_turn(agent, ai, prompt, text, interrupt=False, delay=1.0, timeout=90):
    ctx = new_ctx()
    events, on_event = collect()
    timer = threading.Timer(delay, lambda: steer(ctx, agent, text, interrupt))
    timer.start()
    result = in_background(lambda: claude_code.run_turn(k, agent, ai, prompt, ctx, on_event), timeout)
    return result, events


r, ev = steered_turn(lifer, life_ai, "LIFE", "PLEASE-ALSO")
check(r["text"] == "SECOND: PLEASE-ALSO" and r["error"] == "", f"steering: a newer version gets the note right away and answers it ({r})")
r, ev = steered_turn(lifer, life_ai, "LIFE", "STOP-AND-DO", interrupt=True)
check(r["text"] == "SECOND: STOP-AND-DO" and r["error"] == "", f"steering: 'interrupt and send' stops the step (not an error) and goes on ({r})")
r, ev = steered_turn(coder, cc_ai, "CC-STEER-OLD", "OLD-NOTE", delay=1.0, timeout=60)
check(r["text"] == "CC-FOLLOWUP: OLD-NOTE", f"steering: an older version gets the note when its step is done ({r})")

# 停止：在它干活时按“停止”
ctx = new_ctx()
threading.Timer(1.5, ctx.cancel.set).start()
t0 = time.time()
r = in_background(lambda: claude_code.run_turn(k, coder, cc_ai, "CC-STEER-OLD", ctx, lambda *a: None), 30)
check(r.get("cancelled") and time.time() - t0 < 10, f"stop: pressing stop ends a busy turn within seconds ({r}, {time.time() - t0:.1f}s)")
check(not claude_code._rt(k)["alive"], "stop: no Claude Code process is left running")

# ───────────────────────── 5. 工具通道（传话筒） ─────────────────────────

env = {key: v for key, v in os.environ.items() if key not in ("WORKPANEL_RELAY_PIPE", "WORKPANEL_RELAY_TOKEN")}
probe = subprocess.run([sys.executable, str(SRC / "main.py"), "--tool-relay"], env=env, capture_output=True, timeout=60)
check(probe.returncode == 2, f"relay: started without a pipe it exits with 2 ({probe.returncode} {probe.stderr[-200:]!r})")


class FakeTools:
    """代替 wp.agents.tools：两个工具，记下每次执行。"""
    calls = []

    @staticmethod
    def definitions(k_, agent, ctx=None):
        return [{"name": "panel_read", "description": "读面板", "parameters": {"type": "object", "properties": {"widget": {"type": "string"}}}},
                {"name": "server_read_file", "description": "读服务器上的文件", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}},
                {"name": "read_file", "description": "文件工具不走通道", "parameters": {"type": "object"}},
                {"name": "mcp__x__y", "description": "MCP 工具不走通道", "parameters": {"type": "object"}}]

    @staticmethod
    def execute(k_, agent, name, args, ctx=None):
        FakeTools.calls.append((agent.get("Name"), name, args, ctx.cancel.is_set()))
        return {"text": f"FAKE-RESULT {name} {json.dumps(args, ensure_ascii=False)}", "is_error": False, "brief": "读到了"}

    @staticmethod
    def describe(k_, name, args):
        return f"假工具 {name}"


real_tools = tool_relay._tools
tool_relay._tools = lambda: FakeTools
relay_ctx = new_ctx()
entry = tool_relay.open_session(k, coder, relay_ctx)
check([d["name"] for d in tool_relay.tools_for(k, coder)] == ["panel_read", "server_read_file"],
      "relay: only the app's own tools go through the channel (no file tools, no MCP tools)")
check(entry["command"] == sys.executable and entry["args"][-1] == "--tool-relay" and set(entry["env"]) == {"WORKPANEL_RELAY_PIPE", "WORKPANEL_RELAY_TOKEN"},
      "relay: the MCP entry starts this Python with --tool-relay and the pipe name and token")


def relay_talk(entry, messages, token=None):
    env = dict(os.environ)
    env.update(entry["env"])
    if token:
        env["WORKPANEL_RELAY_TOKEN"] = token
    p = subprocess.Popen([entry["command"]] + entry["args"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    replies = []
    try:
        for m in messages:
            try:
                p.stdin.write((json.dumps(m, ensure_ascii=False) + "\n").encode("utf-8"))
                p.stdin.flush()
            except OSError:         # 传话筒已经退出了（连不上、口令不对）
                replies.append(None)
                continue
            if "id" in m:
                line = p.stdout.readline()
                replies.append(json.loads(line.decode("utf-8")) if line.strip() else None)
        try:
            p.stdin.close()
        except OSError:
            pass
        p.wait(20)
    finally:
        if p.poll() is None:
            p.kill()
    return replies, p.returncode


replies, code = in_background(lambda: relay_talk(entry, [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "panel_read", "arguments": {"widget": "待办"}}},
    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": "a"}}},
]))
check(replies[0] and replies[0]["result"]["serverInfo"]["name"] == "workpanel" and replies[0]["result"]["protocolVersion"] == "2025-06-18",
      "relay: initialize answered by the app through the pipe")
check(replies[1] and [t["name"] for t in replies[1]["result"]["tools"]] == ["panel_read", "server_read_file"], "relay: tools/list through the pipe")
check(replies[1] and not any("annotations" in t for t in replies[1]["result"]["tools"]),
      "relay: ordinary tools are not marked (Claude Code keeps running them one at a time)")
_listed = tool_relay.listing([{"name": n, "parameters": {"type": "object"}} for n in ("delegate_task", "send_back", "ask_peer", "panel_note", "accept_report")])
check([t.get("annotations", {}).get("readOnlyHint") is True for t in _listed] == [True, True, True, False, False],
      "relay: delegating, sending back and asking are marked so Claude Code runs several of them at the same time")
check(replies[2] and replies[2]["result"]["content"][0]["text"] == 'FAKE-RESULT panel_read {"widget": "待办"}'
      and replies[2]["result"]["isError"] is False and FakeTools.calls[-1][:2] == ("编程测试", "panel_read"),
      "relay: tools/call runs in the app (through its tools module) and the result comes back")
check(replies[3] and replies[3]["result"]["isError"] is True and "没有授权" in replies[3]["result"]["content"][0]["text"],
      "relay: a tool that is not offered is refused")
check(code == 0, f"relay: the relay exits when its input closes ({code})")
check(tool_relay.take(k, entry, "panel_read", {"widget": "待办"}) == ("读到了", False), "relay: the one-line result waits for the chat line")
replies, code = in_background(lambda: relay_talk(entry, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}], token="0" * 48))
check(code != 0 and not replies[0], "relay: a wrong token is hung up on")
tool_relay.close_session(k, entry)
replies, code = in_background(lambda: relay_talk(entry, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}]))
check(code == 1, f"relay: after the turn the pipe is gone and the token is void ({code})")

# 整个过程：Claude Code 自己经通道用工作台的工具（它先来请求许可，工作台确认这项工具确实给了它）
asked.clear()
r, ev = cc_turn("CC-SRVREAD")
check(r["text"].startswith("SRV-RESULT offered=[panel_read,server_read_file] host_allowed=True failed=False text=FAKE-RESULT server_read_file")
      and not asked, f"relay: Claude Code uses the app's tools end to end ({r['text'][:90]})")
check(any(isinstance(d, dict) and d.get("result") == "读到了" for d in texts(ev, "tool_result")) and "🔧 假工具 server_read_file" in texts(ev, "tool"),
      "relay: the chat line shows the app's own one-line result")
check(not tool_relay._rt(k)["sessions"], "relay: the turn's channel is closed afterwards")
tool_relay._tools = real_tools

if real_tools() is not None:
    helper = model.new_agent("帮手", ParentId=coder["Id"])
    cfg["Agents"].append(helper)
    entry = tool_relay.open_session(k, coder, new_ctx())
    names = [d["name"] for d in tool_relay.tools_for(k, coder)]
    replies, code = in_background(lambda: relay_talk(entry, [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_sessions", "arguments": {}}}]))
    tool_relay.close_session(k, entry)
    check("list_sessions" in names and "read_file" not in names and replies[0] and "帮手" in replies[0]["result"]["content"][0]["text"],
          f"relay: with the real tools module the team tools work through the channel ({names})")

# ───────────────────────── 6. ACP 外部智能体 ─────────────────────────

acp_ai = model.new_ai("模拟 DSH", "acp")
acp_ai["Command"] = sys.executable
acp_ai["Args"] = [str(TOOLS / "mock_acp.py")]
cfg["Ais"].append(acp_ai)
proj2 = work / "proj2"
proj2.mkdir()
ext = model.new_agent("外部测试", AiId=acp_ai["Id"], WorkDir=str(proj2), CodeAccess="WriteConfirm", Role="测试 ACP")
cfg["Agents"].append(ext)


def acp_turn(prompt, agent=ext, answer="允许这一次", ctx=None):
    answers["next"] = answer
    ctx = ctx or new_ctx()
    events, on_event = collect()
    return in_background(lambda: acp.run_turn(k, agent, acp_ai, prompt, ctx, on_event)), events


summary = in_background(lambda: acp.test(k, acp_ai))
check("Mock DSH 0.0.1" in summary and "支持重启后接着" in summary, f"acp: the connection test shakes hands ({summary[:40]})")
r, ev = acp_turn("你好 ACP")
check(r["text"] == "ACP-REPLY: 你好 ACP (preface=True)" and r["error"] == "", f"acp: a turn returns the answer, the first prompt carries the preface ({r})")
check("🔧 Reading workspace" in texts(ev, "tool") and not any("MUST-NOT-SHOW" in str(d) for _, d in ev),
      "acp: tool calls are shown, thinking stays hidden while switched off")
r, _ = acp_turn("ACP-INFO")
check(f"cwd={proj2}" in r["text"] and "turns=2" in r["text"], f"acp: the same session continues in the agent's work folder ({r['text'][:80]})")
asked.clear()
r, _ = acp_turn("ACP-EDIT", answer="允许这一次")
check(r["text"] == "EDIT-ALLOWED" and len(asked) == 1, "acp: an edit request is asked about and allowed")
r, ev = acp_turn("ACP-EDIT", answer="拒绝")
check(r["text"] == "EDIT-REJECTED" and any(isinstance(d, dict) and "用户拒绝了" in d.get("line", "") for d in texts(ev, "tool_result")),
      "acp: a refused edit is reported as refused")
asked.clear()
r, _ = acp_turn("ACP-EXEC")
check(r["text"] == "EXEC-REJECTED" and not asked, "acp: a command is refused without asking when the agent may not run commands")
ctx = new_ctx()
threading.Timer(1.0, lambda: steer(ctx, ext, "改成做这个")).start()
r, ev = acp_turn("ACP-SLOW", ctx=ctx)
check(r["text"].startswith("ACP-REPLY: 改成做这个") and any(isinstance(d, dict) and d.get("result") == "被打断" for d in texts(ev, "tool_result")),
      f"acp: steering stops the step and hands over the note ({r})")
ctx = new_ctx()
threading.Timer(1.0, ctx.cancel.set).start()
t0 = time.time()
r, _ = acp_turn("ACP-SLOW", ctx=ctx)
check(r.get("cancelled") and time.time() - t0 < 12, "acp: stop ends a slow turn")
bad = model.new_agent("越界", AiId=acp_ai["Id"], WorkDir=str(REPO), CodeAccess="ReadOnly")
cfg["Agents"].append(bad)
r, _ = acp_turn("你好", agent=bad)
check("包了进去" in r["error"], f"acp: a work folder that contains the app's own folders is refused ({r['error'][:50]})")
acp.dispose_all(k)
check(not acp._rt(k)["live"], "acp: dispose_all closes the agent programs")

# ───────────────────────── 7. MCP 服务 ─────────────────────────

srv = model.new_mcp("mock")
srv["Command"] = sys.executable
srv["Args"] = [str(TOOLS / "mock_mcp.py")]
cfg["McpServers"].append(srv)
ok = in_background(lambda: mcp.connect(k, srv))
st = mcp.state(k, srv)
check(ok and st["State"] == "Connected" and "旧版协议 2025-06-18" in st["Status"] and len(st["Tools"]) == 2,
      f"mcp: a legacy stdio server connects, tools are read across pages ({st['Status']})")
check([t["ExposedName"] for t in st["Tools"]] == ["mcp__mock__echo", "mcp__mock__second_page-tool"], "mcp: tool names get the server prefix")
user = model.new_agent("MCP 用户", McpServerIds=[srv["Id"]])
cfg["Agents"].append(user)
tools = mcp.tools_for(k, user)
check([t["name"] for t in tools] == ["mcp__mock__echo", "mcp__mock__second_page-tool"] and tools[0]["server_id"] == srv["Id"]
      and tools[0]["tool_name"] == "echo" and mcp.tools_for(k, coder) == [], "mcp: tools_for gives only the servers granted to the agent")
asked.clear()
answers["next"] = "允许这一次"
out = in_background(lambda: mcp.call_ex(k, srv["Id"], "mcp__mock__echo", {"text": "hi"}, agent=user, ctx=new_ctx()))
check(out["text"] == "echo: hi" and not out["is_error"] and len(asked) == 1 and "本轮这个服务都允许" in asked[0][2],
      f"mcp: a call is confirmed first and returns the tool's text ({out})")
asked.clear()
answers["next"] = "拒绝"
out = in_background(lambda: mcp.call_ex(k, srv["Id"], "echo", {"text": "no"}, agent=user, ctx=new_ctx()))
check(out["is_error"] and "拒绝" in out["text"] and len(asked) == 1, "mcp: a refused call is not made")
asked.clear()
ctx = new_ctx()
answers["next"] = "本轮这个服务都允许"
in_background(lambda: mcp.call_ex(k, srv["Id"], "echo", {"text": "1"}, agent=user, ctx=ctx))
out = in_background(lambda: mcp.call_ex(k, srv["Id"], "echo", {"text": "2"}, agent=user, ctx=ctx))
check(out["text"] == "echo: 2" and len(asked) == 1, "mcp: 'allow this server for this round' is not asked again in the same round")
asked.clear()
srv["AutoApprove"] = True
out = in_background(lambda: mcp.call(k, srv["Id"], "echo", {"text": "auto"}, agent=user))
check(out["text"] == "echo: auto" and not asked, "mcp: an auto-approved server is not asked about")
srv["AutoApprove"] = False
out = in_background(lambda: mcp.call_ex(k, srv["Id"], "echo", {"text": "x"}, agent=coder))
check(out["is_error"] and "没有授权" in out["text"], "mcp: an agent the server is not granted to is refused")
modern = model.new_mcp("modern")
modern["Command"] = sys.executable
modern["Args"] = [str(TOOLS / "mock_mcp.py"), "modern"]
cfg["McpServers"].append(modern)
ok = in_background(lambda: mcp.connect(k, modern))
out = in_background(lambda: mcp.call(k, modern["Id"], "echo", {"text": "m"}))
check(ok and "新版协议 2026-07-28" in mcp.state(k, modern)["Status"] and out["text"] == "modern-echo: m",
      f"mcp: a modern server is detected with server/discover ({mcp.state(k, modern)['Status']})")
broken = model.new_mcp("broken")
broken["Command"] = "no-such-program-xyz"
cfg["McpServers"].append(broken)
ok = in_background(lambda: mcp.connect(k, broken))
check(not ok and mcp.state(k, broken)["State"] == "Failed" and "找不到命令" in mcp.state(k, broken)["Status"],
      "mcp: a missing program fails with a clear status")
mcp.disconnect(k, srv)
check(mcp.state(k, srv)["State"] == "Idle" and not mcp.is_connected(k, srv), "mcp: disconnect")


# 网址型（Streamable HTTP）：本机的小服务，tools/call 用事件流答复
class McpHttp(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        method, mid = body.get("method"), body.get("id")
        if mid is None:
            self.send_response(202)
            self.end_headers()
            return
        if method == "server/discover":
            reply = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}}
        elif method == "initialize":
            reply = {"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}}
        elif method == "tools/list":
            reply = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [{"name": "shout", "inputSchema": {"type": "object"}}]}}
        else:
            text = "SHOUT " + str(((body.get("params") or {}).get("arguments") or {}).get("text")) + " " + str(self.headers.get("Authorization"))
            reply = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}}
            data = ("event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}) +
                    "\n\nevent: message\ndata: " + json.dumps(reply) + "\n\n").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        data = json.dumps(reply).encode("utf-8")
        self.send_response(200 if "result" in reply else 404 if False else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Mcp-Session-Id", "sess-1")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


http_server = http.server.ThreadingHTTPServer(("127.0.0.1", 18861), McpHttp)
threading.Thread(target=http_server.serve_forever, daemon=True).start()
web = model.new_mcp("web")
web["Transport"] = "http"
web["Url"] = "http://127.0.0.1:18861/mcp"
secret.put(web, "Headers", "Authorization: Bearer t0ken")
cfg["McpServers"].append(web)
ok = in_background(lambda: mcp.connect(k, web))
out = in_background(lambda: mcp.call(k, web["Id"], "shout", {"text": "hey"})) if ok else {"text": mcp.state(k, web)["Status"]}
check(ok and out["text"] == "SHOUT hey Bearer t0ken", f"mcp: a web (Streamable HTTP) server: handshake, headers, event-stream answer ({out['text'][:60]})")
http_server.shutdown()

added = mcp.import_json(k, '{"mcpServers": {"fs": {"command": "npx", "args": ["-y", "pkg"], "env": {"TOKEN": "abc"}}, '
                           '"remote": {"url": "https://example.com/mcp", "headers": {"X-Key": "1"}},}}  // 注释')
check(len(added) == 2 and added[0]["Args"] == ["-y", "pkg"] and secret.get(added[0], "Env") == "TOKEN=abc"
      and added[1]["Transport"] == "http" and secret.get(added[1], "Headers") == "X-Key: 1" and not added[0]["AutoApprove"],
      "mcp: importing a JSON config (comments and a trailing comma allowed); secrets are encrypted, nothing auto-approved")

# ───────────────────────── 8. Claude Code 里的 MCP 服务 ─────────────────────────

coder["McpServerIds"] = [srv["Id"]]
asked.clear()
r, _ = cc_turn("CC-MCP", answer="允许这一次")
check(r["text"] == "MCP-ALLOWED" and len(asked) == 1 and "mock" in asked[0][0] + asked[0][1], f"claude code: using an MCP server is asked about ({r})")
r, _ = cc_turn("CC-MCP", answer="拒绝")
check(r["text"] == "MCP-REJECTED", "claude code: a refused MCP use is refused")
coder["McpServerIds"] = []
mcp.dispose_all(k)

# ───────────────────────── 9. 把 Claude Code 放进工作台（本机的模拟下载站） ─────────────────────────

payload = b"MZ fake claude " * 5000
digest = hashlib.sha256(payload).hexdigest()
site = {"checksum": digest}


class Releases(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/latest":
            data = b"9.9.9\n"
        elif self.path == "/9.9.9/manifest.json":
            data = json.dumps({"version": "9.9.9", "platforms": {p: {"checksum": site["checksum"]} for p in ("win32-x64", "win32-arm64")}}).encode()
        elif self.path.endswith("/claude.exe"):
            data = payload
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


release_server = http.server.ThreadingHTTPServer(("127.0.0.1", 18862), Releases)
threading.Thread(target=release_server.serve_forever, daemon=True).start()
os.environ["WORKPANEL_CLAUDE_RELEASES"] = "http://127.0.0.1:18862"
real_elsewhere = claude_code.elsewhere
claude_code.elsewhere = lambda k_: []         # 不去看这台电脑上别处装的那一份
check(installer.base_url() == "http://127.0.0.1:18862", "installer: the test download site is used (loopback only)")
os.environ["WORKPANEL_CLAUDE_RELEASES"] = "https://evil.example.com"
check(installer.base_url() == installer.OFFICIAL, "installer: a non-local override is ignored")
os.environ["WORKPANEL_CLAUDE_RELEASES"] = "http://127.0.0.1:18862"
lines = []
res = in_background(lambda: claude_code.install(k, lines.append, threading.Event(), "direct"))
own = Path(store.data_dir()) / "claude-code" / "claude.exe"
check(res["changed"] and own.read_bytes() == payload and Path(res["path"]) == own, f"installer: downloads, checks the checksum, places the file ({res['summary'][:40]})")
check(claude_code.own_exe(k) == str(own) and claude_code.where(k, model.new_ai("x", "claude-code")) == "own",
      "installer: the own copy is found first when no command is filled in")
res = in_background(lambda: claude_code.install(k, lines.append, threading.Event(), "direct"))
check(not res["changed"] and "已经是最新版" in res["summary"], "installer: already up to date: nothing downloaded")
site["checksum"] = "0" * 64
own.unlink()
try:
    in_background(lambda: claude_code.install(k, lines.append, threading.Event(), "direct"))
    check(False, "installer: a wrong checksum is refused")
except RuntimeError as e:
    check("校验值对不上" in str(e) and not own.exists() and not Path(str(own) + ".part").exists(),
          "installer: a file with the wrong checksum is thrown away, nothing half-written is left")
release_server.shutdown()
claude_code.elsewhere = real_elsewhere
os.environ.pop("WORKPANEL_CLAUDE_RELEASES", None)

# ───────────────────────── 10. 「设置 → MCP 服务」页 ─────────────────────────

from wp.ui.settings import mcp as mcp_page  # noqa: E402

page = mcp_page.build(k)
page.resize(1000, 700)
page.show()
pump(0.2)
lst = page.findChild(QtWidgets.QListWidget, "ServerList")
count = lst.count()
check(count == len(cfg["McpServers"]) and page.findChild(QtWidgets.QPushButton, "ConnectBtn") is not None
      and page.findChild(QtWidgets.QComboBox, "TransportBox") is not None, "mcp page: lists the servers, has the C# names")
page.findChild(QtWidgets.QPushButton, "McpAddBtn").click()
pump(0.1)
name_box = page.findChild(QtWidgets.QLineEdit, "McpNameBox")
name_box.setText("页面里加的")
page.findChild(QtWidgets.QLineEdit, "McpCommandBox").setText(sys.executable)
page.findChild(QtWidgets.QPlainTextEdit, "McpArgsBox").setPlainText(str(TOOLS / "mock_mcp.py"))
page.findChild(QtWidgets.QPlainTextEdit, "McpEnvBox").setPlainText("A=1")
newest = cfg["McpServers"][-1]
check(lst.count() == count + 1 and newest["Name"] == "页面里加的" and newest["Args"] == [str(TOOLS / "mock_mcp.py")]
      and secret.get(newest, "Env") == "A=1" and "A=1" not in json.dumps(newest), "mcp page: adding and filling in a server (env encrypted)")
page.findChild(QtWidgets.QPushButton, "ConnectBtn").click()
end = time.time() + 20
while time.time() < end and mcp.state(k, newest)["State"] != "Connected":
    pump(0.1)
pump(0.3)
status = page.findChild(QtWidgets.QLabel, "StatusText").text()
check(mcp.state(k, newest)["State"] == "Connected" and "已连接" in status and "2 个工具" in status, f"mcp page: connect shows the status ({status})")
answers["next"] = "确定"
page.findChild(QtWidgets.QPushButton, "McpDeleteBtn").click()
pump(0.2)
check(newest not in cfg["McpServers"] and lst.count() == count, "mcp page: delete (after confirming) removes it")
page.close()

# ───────────────────────── 收尾 ─────────────────────────

mcp.dispose_all(k)
acp.dispose_all(k)
tool_relay.stop(k)
claude_code.kill_all(k)
pump(0.3)
print(f"passed: {passed}  failed: {failed}")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if failed else 0)
