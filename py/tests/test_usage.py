"""
自测：省 token 的另外两件事（2026-12-18）。
不开窗口，AI 用 tools\\mock_server.py 假扮（只用 18894 端口；它像真的服务一样，和以前的请求开头一样的部分算“命中缓存”）；
有 codex.exe、claude.exe 就用真的连模拟模型再测一遍。

一、缓存：系统提示里只写日期，具体时间写在每句话前面（runner.stamp），所以以前的聊天每次发出去都一模一样，
    下一轮请求的开头和上一轮的一样、能命中缓存（以前把几点几分写在系统提示最后，每轮都对不上）。
二、真实用量：对方报多少记多少（含命中缓存的、思考的），一轮里每一步加起来，记在这一轮最后一条回答上、显示在气泡上；
    聊天框抬头显示上一轮的。不认 stream_options 的接口：去掉再发、记住以后不带。Codex、Claude Code 的也接上。

    python py/tests/test_usage.py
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
work = Path(tempfile.mkdtemp(prefix="wp-usage-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18894

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner, tools, usage  # noqa: E402
from wp.agents import run_context  # noqa: E402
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


def first_file(*paths):
    for p in paths:
        if p and Path(p).is_file():
            return str(p)
    return None


log = work / "ai.log"
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)


def rows():
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


def bodies():
    return [r.get("body") or {} for r in rows()]


STAMP = re.compile(r"^〔\d{4}-\d\d-\d\d \d\d:\d\d〕\n")

try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    ai = model.new_ai("mock")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock-usage", "Context": "full"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    a = model.new_agent("甲", AiId=ai["Id"])
    c["Agents"][:] = [a]

    def say(agent, text, timeout=180):
        n = len(agent.get("Messages") or [])
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        pump(0.3)
        while time.time() < end and any(model.is_busy(k, x["Id"]) for x in c["Agents"]):
            pump(0.05)
        pump(0.2)
        return agent["Messages"][n:]

    def last_reply(msgs):
        return next((m for m in reversed(msgs) if m.get("Role") == "assistant"), {})

    # ───────── 1. 格式 ─────────
    check(usage.number(1200) == "1,200" and usage.number(32000) == "3.2 万", "format: numbers read like 1,200 and 3.2 万")
    u = {"Input": 32000, "Cached": 27840, "Output": 1200, "Reasoning": 800}
    check(usage.label(u) == "输入 3.2 万 tokens（命中缓存 87%，新算的 4,160） · 输出 1,200（其中思考 800）", f"format: the line on a reply ({usage.label(u)})")
    check(usage.label(dict(u, Cached=None, Reasoning=0)) == "输入 3.2 万 tokens · 输出 1,200", "format: unknown cache hits are left out, not shown as 0")
    check(usage.short(u) == "上一轮 3.3 万 tokens（缓存 87%）", f"format: the header ({usage.short(u)})")
    big = {"Input": 2231311, "Cached": 2224042, "Output": 2854, "Reasoning": 0, "Requests": 10}
    check(usage.label(big) == "输入 223.1 万 tokens（命中缓存 99.6%，新算的 7,269） · 共 10 次请求，平均每次 22.3 万 · 输出 2,854"
          and usage.short(big) == "上一轮每次约 22.3 万 tokens × 10 次（缓存 99.6%）",
          f"format: a long session: how many requests, how big each was, how much was new; 99.6% is not rounded up to 100% ({usage.short(big)})")

    # ───────── 2. 系统提示只写日期，每句话带自己的时间 ─────────
    ctx = run_context.RunContext(k)
    sysp = runner.system_prompt(k, a, tools.definitions(k, a, ctx))
    today = datetime.date.today().strftime("%Y-%m-%d")
    check(f"今天是 {today}" in sysp and not re.search(r"\d\d:\d\d", sysp), "prompt: the system prompt has the date, no time of day")
    check(re.search(r"现在是 \d{4}-\d\d-\d\d \d\d:\d\d", runner.context_for(k, a)), "prompt: external agents (which get no stamps) still get the time")
    clock = [datetime.datetime(2026, 12, 18, 9, 0)]
    real_now = runner._now
    runner._now = lambda: clock[0]
    say(a, "第一句")
    t1 = bodies()[-1]
    clock[0] = datetime.datetime(2026, 12, 18, 9, 47)
    new = say(a, "第二句")
    t2 = bodies()[-1]
    users = [m["content"] for m in t2["messages"] if m["role"] == "user"]
    check(len(users) == 2 and all(STAMP.match(x) for x in users) and users[0].endswith("第一句") and users[1].endswith("第二句"),
          f"history: every message handed over starts with the time it was sent ({users[0][:22]!r})")
    check(t2["messages"][0] == t1["messages"][0] and t2["messages"][:len(t1["messages"])] == t1["messages"],
          "cache: 47 minutes later the next request starts exactly like the previous one (system prompt and earlier talk unchanged)")
    hit = last_reply(new).get("Usage") or {}
    check(hit.get("Cached") and hit["Cached"] >= 0.6 * hit["Input"], f"cache: so most of it is a cache hit ({hit})")
    # 以前的做法（几点几分在系统提示最后）对比一下
    real_today = runner._today_line
    runner._today_line = runner._now_line
    clock[0] = datetime.datetime(2026, 12, 18, 10, 5)
    say(a, "第三句")
    clock[0] = datetime.datetime(2026, 12, 18, 10, 6)
    old = last_reply(say(a, "第四句")).get("Usage") or {}
    runner._today_line = real_today
    clock[0] = datetime.datetime(2026, 12, 18, 10, 7)
    say(a, "第五句")
    clock[0] = datetime.datetime(2026, 12, 18, 10, 8)
    fixed = last_reply(say(a, "第六句")).get("Usage") or {}
    full_old = old.get("Input", 0) - old.get("Cached", 0)
    full_new = fixed.get("Input", 0) - fixed.get("Cached", 0)
    print(f"      cache hits with the time in the system prompt: {old.get('Cached')}/{old.get('Input')}; now: {fixed.get('Cached')}/{fixed.get('Input')}")
    check(old.get("Input") and fixed.get("Input") and full_new * 2 < full_old,
          f"cache: the part paid at full price is less than half of what it was the old way ({full_new} vs {full_old})")
    runner._now = real_now

    # ───────── 3. 真实用量记在回答上 ─────────
    reply = last_reply(say(a, "CMD-LOOP:2"))
    got = reply.get("Usage") or {}
    reqs = [b for b in bodies() if "CMD-LOOP:2" in json.dumps(b, ensure_ascii=False)]
    check(len(reqs) == 3 and got.get("Output") == 15 and got.get("Reasoning") == 6 and got.get("Input", 0) > 0 and got.get("Requests") == 3,
          f"usage: a turn of 3 requests adds them up ({got})")
    check(all((b.get("stream_options") or {}).get("include_usage") for b in reqs), "usage: the app asks the service to report usage")
    check(a.get("LastUsage", {}).get("Input") == got.get("Input"), "usage: the agent remembers the last turn's usage")

    # 不认 stream_options 的接口
    ai["Model"] = "mock-no-opts"
    before = len(rows())
    new = say(a, "不报用量的接口")
    sent = [r for r in rows()[before:] if r["body"].get("model") == "mock-no-opts"]
    check(len(sent) == 2 and "stream_options" in sent[0]["body"] and "stream_options" not in sent[1]["body"]
          and last_reply(new).get("Content", "").startswith("收到") and not last_reply(new).get("Usage")
          and not any("出错" in (m.get("Content") or "") for m in new),
          "no usage: a service that refuses stream_options gets the request again without it, and nothing is shown")
    before = len(rows())
    say(a, "再来一句")
    check(all("stream_options" not in r["body"] for r in rows()[before:]), "no usage: …and it is not asked again")
    ai["Model"] = "mock-usage"

    # Claude 格式
    cl = model.new_ai("claude-mock")
    cl.update({"Protocol": "anthropic", "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "claude-mock"})
    secret.put(cl, "ApiKey", "sk-test-not-real")
    c["Ais"].append(cl)
    b = model.new_agent("乙", AiId=cl["Id"])
    c["Agents"].append(b)
    say(b, "你好")
    got = last_reply(say(b, "再说一句")).get("Usage") or {}
    check(got.get("Input", 0) > 0 and got.get("Cached", 0) > 0 and got.get("Output") == 5,
          f"claude format: input counts the cached part too, cache hits come from cache_read_input_tokens ({got})")

    # ───────── 4. 界面 ─────────
    from wp.ui import board as boards  # noqa: E402
    section = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    chat_widget = next(x for x in section["Widgets"] if model.kind_of(x) == "Chat")
    chat_widget["AgentId"] = a["Id"]
    a["LastUsage"] = dict(u, Time=model.now_text())
    reply = last_reply(a["Messages"])
    reply["Usage"] = u
    board = boards.Board(k, section)
    board.resize(1300, 800)
    board.show()
    pump(0.4)
    cview = board.findChild(QtWidgets.QWidget, "ChatWidget")
    cview.show_agent(a)
    pump(0.4)
    check("上一轮 3.3 万 tokens（缓存 87%）" in cview.info._full, f"chat: the header shows the last turn ({cview.info._full})")
    labels = [w.text() for w in cview.findChildren(QtWidgets.QLabel) if "这一轮用量" in (w.text() or "")]
    check(any("这一轮用量：输入 3.2 万 tokens（命中缓存 87%，新算的 4,160） · 输出 1,200（其中思考 800）" in x for x in labels),
          f"chat: the reply says what the turn used ({labels[-1][:60] if labels else 'nothing'})")
    board.close()

    # ───────── 5. 真的 Codex ─────────
    exe = os.environ.get("WORKPANEL_CODEX_EXE") or codex.locate(k, {"Protocol": "codex"})
    if not exe or not Path(exe).is_file():
        print("SKIP  找不到 codex.exe")
    else:
        provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                    'wire_api="responses",requires_openai_auth=false}')
        cx_ai = {"Id": "cx", "Name": "Codex", "Protocol": "codex", "Command": exe, "Enabled": True, "SupportsTools": True, "Context": "full",
                 "Model": os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol", "Args": ["-c", 'model_provider="mock"', "-c", provider]}
        cx = model.new_agent("扣得克斯", AiId="cx")
        c["Ais"].append(cx_ai)
        c["Agents"].append(cx)
        say(cx, "第一句")
        got = last_reply(say(cx, "第二句")).get("Usage") or {}
        req = [x for x in bodies() if "input" in x and "第二句" in json.dumps(x.get("input"), ensure_ascii=False)][-1]
        texts = [p_.get("text", "") for it in req["input"] if it.get("type") == "message" and it.get("role") == "user"
                 for p_ in it.get("content") or [] if "第一句" in p_.get("text", "") or "第二句" in p_.get("text", "")]
        check(len(texts) == 2 and all(STAMP.match(x) for x in texts), f"codex: the turns it is handed carry their times too ({[x[:20] for x in texts]})")
        check(got.get("Input", 0) > 0 and got.get("Cached") is not None and got.get("Output", 0) >= 5 and got.get("Requests", 0) >= 1,
              f"codex: its usage shows on the reply, with how many requests ({got})")

    # ───────── 6. 真的 Claude Code ─────────
    exe = first_file(os.environ.get("WORKPANEL_CLAUDE_EXE"), REPO / "py-data" / "claude-code" / "claude.exe", shutil.which("claude"))
    if not exe:
        print("SKIP  找不到 claude.exe")
    else:
        cc_ai = {"Id": "cc", "Name": "Claude Code", "Protocol": "claude-code", "PlanMode": True, "Command": exe, "Enabled": True,
                 "SupportsTools": True, "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "claude-opus-5-5"}
        secret.put(cc_ai, "Env", f"CLAUDE_CONFIG_DIR={work / 'cc-config'}\nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1")
        secret.put(cc_ai, "ApiKey", "sk-test-not-real")
        cc = model.new_agent("克劳德", AiId="cc")
        c["Ais"].append(cc_ai)
        c["Agents"].append(cc)
        say(cc, "第一句")
        got = last_reply(say(cc, "第二句")).get("Usage") or {}
        check(got.get("Input", 0) > 0 and got.get("Output", 0) >= 5 and got.get("Cached") is not None and got.get("Requests", 0) >= 1,
              f"claude code: its usage shows on the reply, with how many requests ({got})")
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
