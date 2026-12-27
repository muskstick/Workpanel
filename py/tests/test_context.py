"""
自测：上下文（2026-12-18）——省 token：只原样带最近几轮，更早的整理成进展摘要（见 wp.agents.context）。
不开窗口，AI 用 tools\\mock_server.py 假扮（只用 18893 端口）；有 codex.exe、claude.exe 就用真的连模拟模型再测一遍。

· 设置：默认 = Claude Code 接着它自己的会话，别的最近 3 轮 + 摘要；可以选几轮、选完整；外部智能体不管；
· 攒够 N 轮（或字数太多）才整理一次，用同一个 AI 的最低档思考、不给工具；摘要接着上一份写；
· 整理失败不丢东西：照样把原话带上；用户停下就真停；
· 旧聊天很长时一轮只整理一段，剩下的照样带上、下一轮接着整理；
· 直接接入的模型、Codex、Claude Code（选了省 token 时不接着它自己的会话）真的只带最近几轮 + 摘要；
· Codex、Claude Code 自己压缩时会话里记一行；
· 设置页、聊天框抬头、知识点栏里看摘要 / 清掉摘要；清空会话连摘要一起清。

    python py/tests/test_context.py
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
import threading
import time
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-context-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18893

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import context, runner  # noqa: E402
from wp.connect import claude_turn, codex  # noqa: E402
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


def bodies():
    if not log.exists():
        return []
    return [json.loads(x).get("body") or {} for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


T0 = datetime.datetime(2026, 12, 1, 9, 0, 0)


def fill(agent, rounds, start=0, size=0, current=True):
    """往会话里放 rounds 轮（第 i 轮：用户说 FACT-Ui，它答 FACT-Ri）；current：最后再放一句还没回答的。时间一秒一条。"""
    msgs = agent.setdefault("Messages", [])
    pad = "字" * size
    for i in range(start, start + rounds):
        for role, tag in (("user", "U"), ("assistant", "R")):
            m = model.new_message(role, f"第 {i} 轮 FACT-{tag}{i} {pad}")
            m["Time"] = model.to_text(T0 + datetime.timedelta(seconds=len(msgs)))
            msgs.append(m)
    if current:
        m = model.new_message("user", f"现在这一句 FACT-NOW{start + rounds}")
        m["Time"] = model.to_text(T0 + datetime.timedelta(seconds=len(msgs)))
        msgs.append(m)


def facts(msgs):
    return re.findall(r"FACT-[A-Z]+\d+", "\n".join(m.get("Content") or "" for m in msgs))


try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]

    # ───────── 1. 设置 ─────────
    st = context.setting
    check(st({"Protocol": "openai"}) == ("lean", 3) and st({"Protocol": "codex"}) == ("lean", 3),
          "setting: by default models connected directly and Codex get the last 3 rounds + a summary")
    check(st({"Protocol": "claude-code"}) == ("full", 0) and st({"Protocol": "acp", "Context": "lean:2"}) == ("full", 0),
          "setting: by default Claude Code keeps its own session; external agents are never touched")
    check(st({"Protocol": "claude-code", "Context": "lean:5"}) == ("lean", 5) and st({"Protocol": "openai", "Context": "full"}) == ("full", 0),
          "setting: either can be switched")
    check(st({"Protocol": "openai", "Context": "lean:0"}) == ("lean", 1) and st({"Protocol": "openai", "Context": "lean:999"}) == ("lean", 50)
          and st({"Protocol": "openai", "Context": "zzz"}) == ("lean", 3), "setting: odd values are kept in range or fall back to the default")

    # ───────── 2. 什么时候整理、带什么 ─────────
    ai = model.new_ai("mock")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock", "Context": "lean:3"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    a = model.new_agent("甲", AiId=ai["Id"])
    c["Agents"][:] = [a]
    fill(a, 5)
    p = context.plan(k, a, ai)
    check(facts(p["recent"]) == ["FACT-U2", "FACT-R2", "FACT-U3", "FACT-R3", "FACT-U4", "FACT-R4", "FACT-NOW5"] and facts(p["backlog"]) == ["FACT-U0", "FACT-R0", "FACT-U1", "FACT-R1"],
          f"plan: the last 3 rounds + the question being answered go as they are; older ones wait ({facts(p['recent'])})")
    asked = []

    def fake_ask(k_, ai_, prompt, cancel=None, agent=None):
        asked.append(prompt)
        return "摘要：" + " ".join(re.findall(r"FACT-[A-Z]+\d+", prompt))
    real_ask = context.ask
    context.ask = fake_ask
    sent = context.prepare(k, a, ai)
    check(not asked and facts(sent) == facts(p["backlog"] + p["recent"]) and not a.get("ContextSummary"),
          "prepare: with only 2 older rounds nothing is summarized yet, everything still goes")
    a["Messages"].pop()
    fill(a, 1, start=5)
    sent = context.prepare(k, a, ai)
    check(len(asked) == 1 and facts(sent)[0] == "FACT-U3" and "FACT-U0" in a.get("ContextSummary", "") and "FACT-R2" in a["ContextSummary"],
          f"prepare: once 3 older rounds piled up they are folded into the summary and only the last 3 go ({facts(sent)[:2]})")
    check(a.get("ContextSummaryUntil") == next(m for m in a["Messages"] if "FACT-R2" in m["Content"])["Time"],
          "prepare: it remembers up to which message the summary goes")
    line = a["Messages"][-1].get("Content") or ""
    check(a["Messages"][-1].get("Role") == "tool" and "整理了一次之前的对话" in line and "较早的 3 轮" in line and "最近 3 轮" in line,
          f"prepare: the conversation gets one line about it ({line[:40]})")
    check(facts(context.plan(k, a, ai)["backlog"]) == [] and "FACT-U0" in context.summary_section(k, a, ai)
          and "只当资料用" in context.summary_section(k, a, ai), "prompt: the summary goes into the system prompt, marked as material")
    a["Messages"].pop()         # the note
    a["Messages"].pop()         # the current question
    fill(a, 3, start=6)
    sent = context.prepare(k, a, ai)
    check(len(asked) == 2 and "【之前的进展摘要】\n摘要：FACT-U0" in asked[-1] and "FACT-U3" in asked[-1] and "FACT-U0" not in asked[-1].split("【要整理进去的对话】")[1],
          "prepare: the next time the old summary and only the new rounds are handed over")
    check("FACT-U0" in a["ContextSummary"] and "FACT-U5" in a["ContextSummary"], "prepare: …so nothing older is lost")

    # 失败、停下
    a["Messages"].pop()
    fill(a, 3, start=9)
    before = dict(a)

    def broken(*args, **kw):
        raise RuntimeError("网络断了")
    context.ask = broken
    sent = context.prepare(k, a, ai)
    check(a.get("ContextSummary") == before.get("ContextSummary") and "FACT-U6" in facts(sent) and "没能整理之前的对话：网络断了" in a["Messages"][-1]["Content"],
          "failure: the summary stays, the unsummarized rounds still go as they are, and the user is told")
    a["Messages"].pop()
    stop = threading.Event()
    stop.set()
    try:
        context.prepare(k, a, ai, stop)
        stopped = False
    except RuntimeError:
        stopped = True
    check(stopped and "没能整理" not in a["Messages"][-1]["Content"], "stop: when the user stops meanwhile it really stops")
    context.ask = fake_ask

    # 很长的旧聊天：一轮只整理一段
    b = model.new_agent("乙", AiId=ai["Id"])
    c["Agents"].append(b)
    fill(b, 12, size=20000)
    asked.clear()
    sent = context.prepare(k, b, ai)
    left = facts(sent)
    check(len(asked) == 1 and len(asked[0]) < context.CHUNK_CHARS + 5000 and "FACT-U0" in b["ContextSummary"] and "FACT-U8" not in b["ContextSummary"]
          and "FACT-U8" in left and "还有" in b["Messages"][-1]["Content"],
          f"long history: one piece is folded in, the rest still goes as it is ({len(asked[0])} chars handed over)")
    for _ in range(5):
        b["Messages"].pop() if b["Messages"][-1].get("Role") == "tool" else None
        context.prepare(k, b, ai)
    check("FACT-U8" in b["ContextSummary"] and facts(context.plan(k, b, ai)["backlog"]) == [],
          "long history: a few turns later it has caught up")

    # 没有时间的老消息
    old = model.new_agent("丙", AiId=ai["Id"])
    fill(old, 6)
    for m in old["Messages"]:
        m.pop("Time", None)
    asked.clear()
    sent = context.prepare(k, old, ai)
    check(not asked and len(facts(sent)) == 13, "messages without a time are never summarized (nothing could tell where it stopped)")
    context.ask = real_ask

    # 抬头、清空
    short, tip = context.describe(k, a, ai)
    check(short.startswith("上下文：最近 3 轮 + 摘要 · 约") and "省 token" in tip, f"header: lean shows the rounds and the size ({short})")
    check(context.describe(k, a, dict(ai, Context="full"))[0].startswith("上下文：完整 · 约")
          and context.describe(k, a, {"Protocol": "claude-code"})[0] == "上下文：接着它自己的会话（超过 15 万 tokens 就压缩）"
          and context.describe(k, a, {"Protocol": "claude-code", "Context": "full"})[0] == "上下文：接着它自己的会话（快到上限才压缩）"
          and context.describe(k, a, {"Protocol": "acp"})[0] == "", "header: full, Claude Code's own session, and nothing for external agents")
    context.forget(a)
    check("ContextSummary" not in a and "ContextSummaryUntil" not in a and context.summary_section(k, a, ai) == "", "forget: the summary goes away")

    # Claude Code 省 token：话前面写上最近几轮
    cc_lean = {"Id": "ccl", "Protocol": "claude-code", "Context": "lean:2"}
    d = model.new_agent("丁", AiId="ccl")
    fill(d, 3)
    lead = context.prompt_prefix(k, d, cc_lean)
    check(lead.startswith("【最近的对话") and "FACT-U1" in lead and "FACT-R2" in lead and "FACT-NOW3" not in lead and lead.endswith("【现在这一句】\n"),
          "claude code: the last rounds are written in front of the message, the current one is not repeated")
    check(context.prompt_prefix(k, model.new_agent("戊"), cc_lean) == "", "claude code: nothing in front when there is nothing earlier")

    # ───────── 3. Codex、Claude Code 自己压缩时记一行 ─────────
    said = []
    t = codex._Turn(k, {}, {"Protocol": "codex"}, None, lambda kind, data: said.append((kind, data)), None, "th", set())
    t.on_notification({"method": "item/completed", "params": {"threadId": "th", "item": {"type": "contextCompaction", "id": "c1"}}})
    t.on_notification({"method": "thread/compacted", "params": {"threadId": "th", "turnId": "u1"}})
    check(len(said) == 1 and said[0][0] == "status" and "Codex 的上下文快满了" in said[0][1], f"codex: its own compaction is one line in the conversation ({len(said)})")
    said.clear()
    claude_turn.Turn._on_system(SimpleNamespace(emit=lambda kind, data: said.append((kind, data))),
                                {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto", "pre_tokens": 167000}})
    check(len(said) == 1 and "Claude Code 的上下文到了该压缩的大小" in said[0][1] and "16.7 万" in said[0][1], f"claude code: so is its own ({said[0][1][:60] if said else ''})")

    # ───────── 4. 直接接入的模型：真的只带最近几轮 + 摘要 ─────────
    ai["Context"] = "lean:2"
    e = model.new_agent("己", AiId=ai["Id"])
    c["Agents"][:] = [e]

    def say(agent, text, timeout=180):
        n = len(agent.get("Messages") or [])
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        pump(0.3)
        while time.time() < end and any(model.is_busy(k, x["Id"]) for x in c["Agents"]):
            pump(0.05)
        pump(0.2)
        return agent["Messages"][n:]

    answer = lambda msgs: next((m.get("Content") or "" for m in reversed(msgs) if m.get("Role") == "assistant"), "")      # noqa: E731
    before = len(bodies())
    for i in range(1, 6):
        say(e, f"记住 FACT-A{i}")
    sums = [b_ for b_ in bodies()[before:] if "【要整理进去的对话】" in json.dumps(b_.get("messages"), ensure_ascii=False)]
    check(len(sums) == 1 and not sums[0].get("tools") and sums[0].get("reasoning_effort") == "low"
          and sums[0]["messages"][0]["content"] == context.SUMMARY_SYSTEM,
          f"api: one summary request after enough rounds: same AI, no tools, the lowest thinking level ({[x.get('reasoning_effort') for x in sums]})")
    got = answer(say(e, "CTX-ECHO"))
    check(got == "CTX msgs=[FACT-A3 FACT-A4 FACT-A5] sys=[FACT-A1 FACT-A2]",
          f"api: the earliest rounds come only through the summary, the latest as they are ({got})")
    check(any("整理了一次之前的对话" in (m.get("Content") or "") for m in e["Messages"]), "api: the conversation says when it was summarized")
    ai["Context"] = "full"
    got = answer(say(e, "CTX-ECHO"))
    check(got.startswith("CTX msgs=[FACT-A1 FACT-A2 FACT-A3 FACT-A4 FACT-A5]") and got.endswith("sys=[]"),
          f"api: with 完整 everything goes again and the summary is left out ({got})")
    ai["Context"] = ""

    # ───────── 5. 真的 Codex ─────────
    exe = os.environ.get("WORKPANEL_CODEX_EXE") or codex.locate(k, {"Protocol": "codex"})
    if not exe or not Path(exe).is_file():
        print("SKIP  找不到 codex.exe")
    else:
        provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                    'wire_api="responses",requires_openai_auth=false}')
        cx_ai = {"Id": "cx", "Name": "Codex", "Protocol": "codex", "Command": exe, "Enabled": True, "SupportsTools": True, "Context": "lean:2",
                 "Model": os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol", "Args": ["-c", 'model_provider="mock"', "-c", provider]}
        cx = model.new_agent("扣得克斯", AiId="cx")
        c["Ais"].append(cx_ai)
        c["Agents"].append(cx)
        before = len(bodies())
        for i in range(1, 6):
            say(cx, f"记住 FACT-C{i}")
        sums = [b_ for b_ in bodies()[before:] if "【要整理进去的对话】" in json.dumps(b_.get("input"), ensure_ascii=False)]
        efforts_ = [(b_.get("reasoning") or {}).get("effort") for b_ in sums]
        check(len(sums) == 1 and not any(t_.get("name", "").startswith(("knowledge", "delegate")) for t_ in sums[0].get("tools") or []),
              f"codex: one summary request, without the app's tools ({len(sums)}, effort {efforts_})")
        got = answer(say(cx, "CTX-ECHO"))
        check(got.startswith("CTX msgs=[FACT-C3 FACT-C4 FACT-C5]") and "FACT-C1" in got.split("sys=")[1] and "FACT-C1" not in got.split("sys=")[0],
              f"codex: the earliest rounds come only through the summary in its instructions ({got})")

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
        for i in range(1, 3):
            say(cc, f"记住 FACT-K{i}")
        session = cc.get("AcpSessionId")
        got = answer(say(cc, "CTX-ECHO"))
        check(bool(session) and "FACT-K1" in got.split("sys=")[0] and "整理" not in json.dumps(cc["Messages"], ensure_ascii=False),
              f"claude code: by default it goes on in its own session, nothing summarized ({got})")
        cc_ai["Context"] = "lean:2"
        before = len(bodies())
        for i in range(3, 6):
            say(cc, f"记住 FACT-K{i}")
        got = answer(say(cc, "CTX-ECHO"))
        sums = [b_ for b_ in bodies()[before:] if "【要整理进去的对话】" in json.dumps(b_.get("messages"), ensure_ascii=False)]
        levels = [(b_.get("output_config") or {}).get("effort") for b_ in sums]
        check(len(sums) >= 1 and not [t_ for t_ in sums[0].get("tools") or [] if not str(t_.get("name", "")).startswith("mcp__")]
              and all(x == "low" for x in levels), f"claude code: the summary request has no tools and the lowest level ({len(sums)}, {levels})")
        msgs_part, sys_part = got.split("sys=")[0], got.split("sys=")[1] if "sys=" in got else ""
        check("FACT-K4" in msgs_part and "FACT-K5" in msgs_part and "FACT-K1" not in msgs_part and "FACT-K1" in sys_part,
              f"claude code: with 省 token it starts fresh, the last rounds in front of the message, older ones in the summary ({got})")

        # 接着它自己的会话时，上下文超过多少就让它自己压缩（默认 15 万）
        from wp.connect import claude_code  # noqa: E402

        def env_of(ai_):
            return {k_.upper(): v for k_, v in claude_code.prepare_env(k, ai_, exe, []).items()}.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
        check(env_of(dict(cc_ai, Context="")) == "150000" and env_of(dict(cc_ai, Context="compact:300000")) == "300000"
              and env_of(dict(cc_ai, Context="full")) in (None, os.environ.get("CLAUDE_CODE_AUTO_COMPACT_WINDOW")),
              "claude code: the size goes to it as CLAUDE_CODE_AUTO_COMPACT_WINDOW (default 150000; nothing with 快到上限才压缩)")
        mine = dict(cc_ai, Context="")
        secret.put(mine, "Env", secret.get(cc_ai, "Env") + "\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=1000000")      # 智谱套餐预设带的那一行
        small = dict(mine)
        secret.put(small, "Env", secret.get(cc_ai, "Env") + "\nCLAUDE_CODE_AUTO_COMPACT_WINDOW=120000")
        check(env_of(mine) == "150000" and env_of(small) == "120000" and env_of(dict(mine, Context="full")) == "1000000",
              "claude code: with a size also in the environment box (a plan preset puts =1000000 there) the smaller one counts; 快到上限才压缩 uses the box's")
        said_compact = {}
        for name_, value, aid in (("压缩甲", "full", "ccf"), ("压缩乙", "", "ccd")):
            ai_ = dict(cc_ai, Id=aid, Name=name_, Context=value)
            secret.put(ai_, "Env", secret.get(cc_ai, "Env"))
            secret.put(ai_, "ApiKey", "sk-test-not-real")
            ag = model.new_agent(name_, AiId=aid)
            c["Ais"].append(ai_)
            c["Agents"].append(ag)
            say(ag, "第一句")
            say(ag, "第二句")
            say(ag, "HUGE-CONTEXT 读了一大堆文件")     # 模拟服务说：这一轮之后会话多了 13 万 tokens
            new = say(ag, "接着做")
            said_compact[name_] = ([m.get("Content") for m in ag["Messages"] if "Claude Code 的上下文到了该压缩的大小" in (m.get("Content") or "")],
                                   answer(new))
        print("      ", {x: (len(y[0]), y[1][:30]) for x, y in said_compact.items()})
        check(not said_compact["压缩甲"][0] and said_compact["压缩甲"][1].startswith("收到"),
              "claude code: with 快到上限才压缩 a session of about 15万 tokens is not compacted")
        check(len(said_compact["压缩乙"][0]) == 1 and said_compact["压缩乙"][1].startswith("收到"),
              f"claude code: by default the same session gets compacted, it says so once, and it answers ({said_compact['压缩乙'][0][:1]})")

    # ───────── 7. 设置页 ─────────
    from wp.ui.settings import ais  # noqa: E402
    plain = model.new_ai("丙")
    plain.update({"BaseUrl": "https://api.deepseek.com", "Model": "deepseek-flash"})
    cc_s = {"Id": "s2", "Name": "乙", "Protocol": "claude-code", "Enabled": True}
    acp = {"Id": "s3", "Name": "丁", "Protocol": "acp", "Command": "x", "Enabled": True}
    c["Ais"][:] = [plain, cc_s, acp]
    view = ais.AisView(k)
    view.resize(1100, 900)
    view.show()
    pump(0.3)
    box, row, note = view.context_box, view.context_row, view.context_note
    view.select(plain)
    pump(0.2)
    check(not row.isHidden() and box.currentData() == "" and [box.itemData(i) for i in range(box.count())] == ["", "lean:2", "lean:3", "lean:5", "lean:10", "full"]
          and "最近 3 轮" in box.itemText(0), "settings: 上下文 is there, on 默认 (last 3 rounds + summary)")
    box.setCurrentIndex(box.findData("lean:5"))
    pump(0.4)
    check(plain.get("Context") == "lean:5" and "最近 5 轮" in note.text() and "知识点" in note.text(), f"settings: choosing saves it, the note explains ({note.text()[:40]})")
    view.select(cc_s)
    pump(0.2)
    check(box.currentData() == "" and "超过 15 万 tokens 就让它压缩" in box.itemText(0) and "超过 15 万 tokens 时" in note.text()
          and [box.itemData(i) for i in range(box.count())] == ["", "compact:100000", "compact:150000", "compact:300000", "full", "lean:2", "lean:3", "lean:5", "lean:10"],
          "settings: for Claude Code 默认 is its own session, compacted past 15万 tokens; other sizes and 省 token can be chosen")
    box.setCurrentIndex(box.findData("full"))
    pump(0.3)
    check(cc_s.get("Context") == "full" and "100 万" in note.text(), "settings: 快到上限才压缩 is there too, and the note says what it costs")
    box.setCurrentIndex(box.findData("lean:2"))
    pump(0.4)
    check(cc_s.get("Context") == "lean:2" and "不再接着它自己的会话" in note.text(), "settings: …and the note says what 省 token costs there")
    view.select(acp)
    pump(0.2)
    check(row.isHidden(), "settings: external agents have no such row")
    view.close()

    # ───────── 8. 聊天框：抬头、看摘要、清掉、清空会话 ─────────
    from wp.ui import board as boards  # noqa: E402
    c["Ais"][:] = [ai]
    ai["Context"] = "lean:3"
    f = model.new_agent("庚", AiId=ai["Id"])
    c["Agents"][:] = [f]
    fill(f, 6, current=False)
    f["ContextSummary"] = "摘要：FACT-OLD 以前定下来的事"
    f["ContextSummaryUntil"] = f["Messages"][1]["Time"]
    section = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    chat_widget = next(x for x in section["Widgets"] if model.kind_of(x) == "Chat")
    chat_widget["AgentId"] = f["Id"]
    board = boards.Board(k, section)
    board.resize(1300, 800)
    board.show()
    pump(0.3)
    cview = board.findChild(QtWidgets.QWidget, "ChatWidget")
    cview.show_agent(f)
    pump(0.2)
    check("上下文：最近 3 轮 + 摘要 · 约" in cview.info._full, f"chat: the header says how much earlier talk goes along ({cview.info._full})")
    panel = cview.findChild(QtWidgets.QFrame, "KnowledgePanel")
    panel._more_menu()
    acts = {x.objectName(): x for x in panel.last_menu.actions()}
    show = acts.get("ShowContextSummary")
    check(show is not None and show.isEnabled() and show.text() == "看之前的进展摘要…", "knowledge bar: “⋯” has the progress summary")
    panel.last_menu.close()
    show.trigger()
    pump(0.3)
    dialog = panel.summary_dialog
    text = dialog.findChild(QtWidgets.QPlainTextEdit, "ContextSummaryText")
    check(dialog.isVisible() and text.isReadOnly() and "FACT-OLD" in text.toPlainText(), "knowledge bar: it shows the summary, read-only")
    dialog.findChild(QtWidgets.QPushButton, "ForgetContextSummary").click()
    pump(0.3)
    check("ContextSummary" not in f and not dialog.isVisible(), "knowledge bar: it can be cleared (after asking)")
    panel._more_menu()
    acts = {x.objectName(): x for x in panel.last_menu.actions()}
    check(not acts["ShowContextSummary"].isEnabled() and "还没有" in acts["ShowContextSummary"].text(), "knowledge bar: …then the item says there is none yet")
    panel.last_menu.close()
    f["ContextSummary"] = "摘要"
    f["ContextSummaryUntil"] = f["Messages"][1]["Time"]
    cview.clear_session()
    pump(0.2)
    check(not f["Messages"] and "ContextSummary" not in f, "clear session: the summary goes with the conversation")
    board.close()
finally:
    mock.kill()
    if os.environ.get("WP_KEEP_LOG") and log.exists():
        shutil.copy(log, os.environ["WP_KEEP_LOG"])
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
