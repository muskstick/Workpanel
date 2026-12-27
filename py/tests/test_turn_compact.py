"""
自测：直接接入的模型一轮之内超过定的大小就压缩（2026-12-19，wp.agents.turn_compact），和派活等待超时的原因。
不开窗口，AI 用 tools\\mock_server.py 假扮（只用 18897 端口）：
  mock-fat   每个工具结果报 3 万 tokens（像读了一个大文件），看按“对方报的用量”压缩；
  mock-small 一次请求里有 3 个工具结果就回 400“超过了模型的上下文”，看模型说太长了时马上压一次再发。

· 压缩时把这一轮前面的工具往来换成工作摘要，接在这一轮那句话后面；最近一步原样留着；以前的轮次不动；
  OpenAI、Claude 两种写法发出去都还是合法的（工具调用和结果配得上）；用户中途插的话原样留着；
· 再压时旧摘要和之后的往来合成一份新的；只剩最近一步时不压；整理失败照原样发，要再长出四分之一才再试；
· 大小谁说了算：AI 接入里的（默认 10 万）< 主体自己的 < 上级给这件事定的；最少 2 万；0 = 等模型说太长了才压；
· 设置页「一轮之内什么时候压缩」只有直接接入的模型有；
· 上级（Claude Code）等下级超过它的等待时限、放弃了这次调用：下级停下时写明是超时，不说成用户打断。

    python py/tests/test_turn_compact.py
"""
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

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-turncompact-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18897

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import context, run_context, runner  # noqa: E402
from wp.agents import turn_compact as tc  # noqa: E402
from wp.connect import ai_client, claude_code, tool_relay  # noqa: E402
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


# ───────── 1. 压缩本身（不连网：整理摘要的请求换成假的） ─────────

def call(i):
    return {"role": "assistant", "content": f"第 {i} 步",
            "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": f"f{i}.txt"})}}]}


def result(i, text):
    return {"role": "tool", "tool_call_id": f"c{i}", "content": text, "is_error": False}


asked = []


def fake_chat(k_, ai_, messages, system="", tools=None, on_text=None, on_thinking=None, cancel=None):
    prompt = messages[-1]["content"]
    asked.append((ai_, system, prompt))
    if "BROKEN" in prompt:
        raise ai_client.AiError("HTTP 500 服务器出错：down")
    before, _, steps = prompt.partition("【这之后的工作过程】")
    old = re.findall(r"STEPS=(\d+)", before)
    total = steps.count("它调用 ") + (int(old[-1]) if old else 0)
    return {"text": f"SUM STEPS={total} " + " ".join(dict.fromkeys(re.findall(r"FACT-\w+", prompt))),
            "usage": {"Input": 1000, "Cached": 0, "Output": 50}, "tool_calls": [], "stop_reason": "end_turn", "raw": {}}


real_chat = ai_client.chat
ai_client.chat = fake_chat
try:
    plain = {"Protocol": "openai", "Model": "deepseek-flash", "BaseUrl": "https://api.deepseek.com"}
    msgs = [{"role": "user", "content": "以前的一轮"}, {"role": "assistant", "content": "好的"},
            {"role": "user", "content": "FACT-TASK 做这件事"}]
    sq = tc.Squeeze(msgs, "SYSTEM " * 100, [{"name": "read_file"}])
    check(sq.base == 3 and sq.size(msgs) < 2000, f"start: earlier rounds and this turn's request are the fixed part ({sq.size(msgs)})")
    msgs += [call(1), result(1, "x" * 50000 + " FACT-R1"), {"role": "user", "content": "插话：USER-SAYS-X"},
             call(2), result(2, "y" * 20000), call(3), result(3, "最近一步的结果 FACT-R3")]
    est = sq.size(msgs)
    check(est > 18000 and sq.due(10000, msgs) and not sq.due(est + 1, msgs) and not sq.due(0, msgs),
          f"size: without usage reported it estimates from the text ({est}); over the size it is due, 0 = never")
    sq.note_usage({"Input": 90000, "Output": 100}, msgs[:-1])
    check(sq.size(msgs) >= 90100 and sq.size(msgs) < 90100 + 200, f"size: with usage reported it adds only what came after ({sq.size(msgs)})")
    notes = []
    ok = sq.compact(None, {"Name": "甲"}, plain, msgs, 10000, say=notes.append)
    head = msgs[2]["content"]
    check(ok and len(msgs) == 5 and msgs[:2] == [{"role": "user", "content": "以前的一轮"}, {"role": "assistant", "content": "好的"}]
          and msgs[3]["tool_calls"][0]["id"] == "c3" and msgs[4]["tool_call_id"] == "c3",
          "compact: earlier rounds untouched, the steps before the last one are gone, the last step stays as it was")
    check(head.startswith("FACT-TASK 做这件事") and tc.HEADER in head and "SUM STEPS=2" in head and "USER-SAYS-X" in head.split(tc.VOICES)[1],
          "compact: the work summary follows this turn's request; what the user said in between stays word for word")
    prompt = asked[-1][2]
    check("FACT-TASK" in prompt and "FACT-R1" in prompt and "中间略" in prompt and "它调用 read_file" in prompt and "x" * 2000 not in prompt
          and asked[-1][1] == context.SUMMARY_SYSTEM,
          "compact: the summary request gets the task, the calls and clipped results (head and tail of long ones)")
    check(len(notes) == 1 and "超过了定的 1 万" in notes[0] and "整理成了工作摘要" in notes[0] and "压缩后约" in notes[0],
          f"compact: one line in the chat says what happened ({notes[0][:60]})")
    om = ai_client._openai_messages(msgs)
    check(om[3].get("tool_calls") and om[4]["role"] == "tool" and om[4]["tool_call_id"] == om[3]["tool_calls"][0]["id"],
          "openai: the request is still well formed (the call and its result go together)")
    cm, _ = ai_client._claude_messages(msgs)
    roles = [m["role"] for m in cm]
    uses = [b["id"] for b in cm[-2]["content"] if isinstance(b, dict) and b.get("type") == "tool_use"]
    results_ = [b["tool_use_id"] for b in cm[-1]["content"] if isinstance(b, dict) and b.get("type") == "tool_result"]
    check(roles == ["user", "assistant", "user", "assistant", "user"] and uses == results_ == ["c3"],
          f"claude: the request is still well formed ({roles})")
    check(not sq.compact(None, {"Name": "甲"}, plain, msgs, 10000) and len(msgs) == 5, "compact: with only the last step left there is nothing to fold")
    msgs += [call(4), result(4, "z"), call(5), result(5, "w")]
    ok = sq.compact(None, {"Name": "甲"}, plain, msgs, 10000, say=notes.append)
    head = msgs[2]["content"]
    check(ok and "SUM STEPS=2" in asked[-1][2].split("【这之后的工作过程】")[0] and "SUM STEPS=4" in head and "SUM STEPS=2" not in head
          and head.count(tc.HEADER) == 1 and "USER-SAYS-X" in head and len(msgs) == 5 and msgs[3]["tool_calls"][0]["id"] == "c5",
          "again: the old summary and the later steps make one new summary; still one summary in the request")
    before = [dict(m) for m in msgs]
    msgs += [call(6), result(6, "BROKEN " * 10), call(7), result(7, "v")]
    n_before = len(msgs)
    ok = sq.compact(None, {"Name": "甲"}, plain, msgs, 10000, say=notes.append)
    check(not ok and len(msgs) == n_before and msgs[:5] == before and "没有成功" in notes[-1] and sq.floor > sq.size(msgs) - 1,
          f"failure: nothing changes, it says so, and waits until the context grew by a quarter ({notes[-1][:50]})")
    check(not sq.due(10000, msgs), "failure: so it does not retry on the very next step")
finally:
    ai_client.chat = real_chat

E = ai_client.AiError
check(tc.too_long(E("HTTP 400 请求参数有误：This model's maximum context length is 131072 tokens. However, you requested 140000 tokens"))
      and tc.too_long(E("HTTP 400 请求参数有误：prompt is too long: 210000 tokens > 200000 maximum"))
      and tc.too_long(E("HTTP 413 请求太大：Request Entity Too Large"))
      and tc.too_long(E("HTTP 400 请求参数有误：输入内容过长，请缩短后重试"))
      and not tc.too_long(E("HTTP 400 请求参数有误：invalid tool schema"))
      and not tc.too_long(E("HTTP 401 密钥不对：bad key")) and not tc.too_long(RuntimeError("context length")),
      "too long: the usual ways models say the request is over their context are recognised, other errors are not")

# ───────── 2. 大小谁说了算 ─────────
cc = {"Protocol": "claude-code"}
check(context.supports_compact(plain) and context.compact_window(context.for_turn(plain, {})) == 100000
      and context.compact_window(context.for_turn(dict(plain, CompactAt=50000), {})) == 50000
      and context.compact_window(context.for_turn(plain, {"CompactAt": 30000})) == 30000
      and context.compact_window(context.for_turn(plain, {"CompactAt": 300000}, 50000)) == 50000
      and context.compact_window(context.for_turn(dict(plain, CompactAt=0), {})) is None
      and context.compact_window(context.for_turn(plain, {"CompactAt": 5000})) == 20000,
      "size: AI access (默认 10 万) < the agent's own < the boss's for this job; 0 = only when the model says too long; at least 2 万")
check(context.compact_window(context.for_turn(cc, {"CompactAt": 50000})) == 100000 and not context.supports_compact({"Protocol": "acp"}),
      "size: Claude Code still has its own minimum of 10 万; external agents have no such thing")
check(context.parse_compact("5万", context.minimum(plain)) == (50000, True) and context.parse_compact("5万") == (100000, True)
      and context.for_task(cc, 50000) == (100000, "它最少 10 万，按 10 万算") and context.for_task(plain, 50000) == (50000, "")
      and context.for_task({"Protocol": "acp"}, 50000)[0] is None,
      "boss: 5万 is fine for a model connected directly; for Claude Code it becomes 10 万 and the boss is told")
check(context.compact_text(0, plain) == "等模型说太长了才压缩" and context.compact_text(0, cc) == "快到上限才压缩",
      "words: 0 reads right for each kind")

# ───────── 3. 派活等待超时：原因写准 ─────────
calls = {json.dumps(7): threading.Event()}
tool_relay._handle(None, {"jsonrpc": "2.0", "method": "notifications/cancelled",
                          "params": {"requestId": 7, "reason": "McpError: MCP error -32001: Request timed out"}}, None, calls)
check(not calls and tool_relay.timed_out("McpError: MCP error -32001: Request timed out") and not tool_relay.timed_out("AbortError: aborted")
      and "等了 1 小时" in tool_relay.waited_text(3600) and "不是用户打断的" in tool_relay.waited_text(3600),
      "relay: the reason Claude Code gives when it stops waiting is kept, and a timeout reads as one")
check(claude_code.TOOL_WAIT_MS == 24 * 3600 * 1000 and claude_code.TOOL_WAIT_MS < 2 ** 31,
      "claude code: it waits up to 24 hours for a panel tool (a subordinate's job), still within its timer's range")

mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(work / "ai.log")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)
try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    fat = model.new_ai("fat")
    fat.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock-fat"})
    small = model.new_ai("small")
    small.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock-small"})
    for x in (fat, small):
        secret.put(x, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [fat, small]
    boss = model.new_agent("总管", AiId=fat["Id"])
    writer = model.new_agent("写手", AiId=fat["Id"], ParentId=boss["Id"])
    tiny = model.new_agent("小模型", AiId=small["Id"])
    c["Agents"][:] = [boss, writer, tiny]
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

    answer = lambda ms: next((m.get("Content") or "" for m in reversed(ms) if m.get("Role") == "assistant" and m.get("Content")), "")      # noqa: E731
    squeezed = lambda ms: [m["Content"] for m in ms if m.get("Role") == "tool" and "整理成了工作摘要" in (m.get("Content") or "")]      # noqa: E731
    used = lambda ms: sum(1 for m in ms if m.get("Role") == "tool" and (m.get("Content") or "").startswith("🔧"))      # noqa: E731

    def requests(marker):
        """模拟服务收到的、这件事的正式请求（不算整理摘要的）。"""
        out = []
        for line in (work / "ai.log").read_text(encoding="utf-8").splitlines():
            body = json.loads(line).get("body") or {}
            ms = body.get("messages") or []
            dump = json.dumps(ms, ensure_ascii=False)
            if marker in dump and "【这之后的工作过程】" not in dump:
                out.append(ms)
        return out

    # ───────── 4. 按对方报的用量压缩 ─────────
    writer["CompactAt"] = 50000
    new = say(writer, "CMD-FATLOOP:6 FACT-TASK7")
    folds = squeezed(new)
    last = next((m for m in reversed(new) if m.get("Usage")), {})
    check("FATLOOP-DONE total=6" in answer(new) and used(new) == 6 and len(folds) >= 2,
          f"usage: past 5 万 it folds the earlier steps and still finishes the whole job ({len(folds)} folds, {used(new)} tool calls)")
    check("超过了定的 5 万" in folds[0] and not any(m.get("IsError") for m in new if m.get("Role") == "assistant"),
          f"usage: the line says the size it was over ({folds[0][:50]})")
    sent = requests("CMD-FATLOOP:6 FACT-TASK7")
    final = sent[-1]
    task_msg = next(m for m in final if m.get("role") == "user" and "CMD-FATLOOP:6" in (m.get("content") if isinstance(m.get("content"), str) else ""))
    check(sum(1 for m in final if m.get("role") == "tool") <= 2 and tc.HEADER in task_msg["content"]
          and "STEPS-SO-FAR=4" in task_msg["content"] and "FACT-TASK7" in task_msg["content"],
          "usage: what goes out afterwards is the task, the work summary and the last steps, not every old result")
    check((last.get("Usage") or {}).get("Requests") == 6 + 1 + len(folds),
          f"usage: the summary requests count in this turn's usage ({(last.get('Usage') or {}).get('Requests')} requests)")

    writer.pop("CompactAt")
    new = say(writer, "CMD-FATLOOP:6 FACT-TASK8")
    check("FATLOOP-DONE total=6" in answer(new) and 1 <= len(squeezed(new)) < len(folds) and "超过了定的 10 万" in squeezed(new)[0],
          f"default: by default it folds past 10 万, so fewer times than at 5 万 ({len(squeezed(new))})")
    writer["CompactAt"] = 0
    new = say(writer, "CMD-FATLOOP:4 FACT-TASK9")
    check("FATLOOP-DONE total=4" in answer(new) and not squeezed(new), "0: with 等模型说太长了才压缩 nothing is folded while the model copes")
    writer.pop("CompactAt")

    # ───────── 5. 上级给这件事定 ─────────
    mark = len(writer["Messages"])
    new_boss = say(boss, "CMD-TELL-COMPACT:5万:写手:CMD-FATLOOP:6 FACT-TASKB")
    mine = writer["Messages"][mark:]
    first = next(m for m in mine if m.get("Role") == "user")
    check(first.get("CompactAt") == 50000 and len(squeezed(mine)) >= 2 and "FATLOOP-DONE total=6" in answer(mine)
          and any("超过 5 万 tokens 就压缩" in (m.get("Content") or "") for m in new_boss),
          f"boss: the size it gives for this job is used for the subordinate's turn ({len(squeezed(mine))} folds)")

    # ───────── 6. 模型说太长了 ─────────
    new = say(tiny, "CMD-FATLOOP:6 FACT-TASKS")
    lines = [m["Content"] for m in new if m.get("Role") == "tool" and "模型说这一轮的上下文太长了" in (m.get("Content") or "")]
    check("FATLOOP-DONE total=6" in answer(new) and len(lines) >= 1 and not any("HTTP 400" in (m.get("Content") or "") for m in new),
          f"too long: when the model says the request is over its context, it folds right away and sends again ({len(lines)} times)")

    # ───────── 7. 整理失败 ─────────
    writer["CompactAt"] = 50000
    new = say(writer, "CMD-FATLOOP:5 SUMMARY-FAILS")
    bad = [m["Content"] for m in new if m.get("Role") == "tool" and "没有成功" in (m.get("Content") or "")]
    check("FATLOOP-DONE total=5" in answer(new) and bad and not squeezed(new),
          f"failure: when the summary cannot be written it sends everything as before and the job still finishes ({len(bad)} tries)")
    writer.pop("CompactAt")

    # ───────── 8. 上级等超时：下级停下时写明 ─────────
    def stop_sub(why):
        boss_ctx = run_context.RunContext(k)
        step = boss_ctx.step()
        box = {}

        def run():
            try:
                box["r"] = runner.run_and_wait(k, writer["Id"], "SLOW-REPLY-6 慢慢回", from_agent=boss, ctx=step)
            except Exception as e:      # noqa: BLE001
                box["e"] = e
        t = threading.Thread(target=run, daemon=True)
        t.start()
        end = time.time() + 10
        while time.time() < end and not model.is_busy(k, writer["Id"]):
            pump(0.05)
        pump(1.0)
        if why:
            step.cancel.why = why
        step.cancel.set()
        end = time.time() + 20
        while time.time() < end and t.is_alive():
            pump(0.05)
        return next((m.get("Content") or "" for m in reversed(writer["Messages"]) if (m.get("Content") or "").startswith("（已停止")), "")
    said = stop_sub(tool_relay.waited_text(3600))
    check("上级那边等了 1 小时" in said and "不是用户打断的" in said and "被用户打断" not in said,
          f"timeout: the subordinate's chat says its boss stopped waiting, not that the user interrupted ({said[:60]})")
    said = stop_sub(None)
    check("被用户打断了" in said, f"interrupt: when the user cut the boss short it still says so ({said[:40]})")

    # ───────── 9. 设置页 ─────────
    from wp.ui.settings import ais  # noqa: E402
    deep = model.new_ai("深")
    deep.update({"BaseUrl": "https://api.deepseek.com", "Model": "deepseek-flash"})
    cc_s = {"Id": "s2", "Name": "乙", "Protocol": "claude-code", "Enabled": True}
    cx_s = {"Id": "s4", "Name": "戊", "Protocol": "codex", "Enabled": True}
    c["Ais"][:] = [deep, cc_s, cx_s]
    view = ais.AisView(k)
    view.resize(1100, 900)
    view.show()
    pump(0.3)
    box, row, note = view.turn_compact_box, view.turn_compact_row, view.turn_compact_note
    view.select(deep)
    pump(0.2)
    check(not row.isHidden() and box.currentData() == "" and "超过 10 万 tokens" in box.itemText(0)
          and [box.itemData(i) for i in range(box.count())] == ["", "30000", "50000", "100000", "150000", "300000", "0"]
          and "工作摘要" in note.text(),
          "settings: a model connected directly has 一轮之内什么时候压缩, on 默认 (10 万)")
    box.setCurrentIndex(box.findData("50000"))
    pump(0.3)
    check(deep.get("CompactAt") == 50000 and context.compact_window(context.for_turn(deep, {})) == 50000, "settings: choosing 5 万 saves it")
    box.setCurrentIndex(box.findData(""))
    pump(0.3)
    check("CompactAt" not in deep, "settings: back to 默认 removes it")
    for other in (cc_s, cx_s):
        view.select(other)
        pump(0.2)
        check(row.isHidden(), f"settings: {other['Protocol']} has no such row (it compacts by itself)")
    view.close()
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
