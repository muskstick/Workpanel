"""
自测（用真的 Codex 程序）：由 Codex 驱动的主体（wp.connect.codex）。

真的 codex.exe 连到本机的模拟模型（tools\\mock_server.py 的 /v1/responses，Codex 用的就是这种接口），不用登录、不花额度；
Codex 的设置文件夹是测试数据文件夹里的一个（CODEX_HOME），不碰你自己的 Codex 设置、登录和会话。

验证：
· 交给模型的工具只有工作台的（读写文件、命令、派活……），Codex 自带的运行命令、看图、浏览器、子智能体等都不在；
· 工作台的工具照主体权限执行：工作目录外、密钥文件拒绝；改文件、运行命令先问用户，拒绝就不做；
· 模型硬要用 Codex 自带的 apply_patch / 运行命令：什么都写不了；
· 思考过程、流式回答、聊天记录（下一轮记得上一轮）、派活给下级、做别人的下级、图片（收到附图、读图片文件、汇报里带图）；
· 停止、插话；没登录时说清楚怎么登录。

找 codex.exe：先看环境变量 WORKPANEL_CODEX_EXE，再自动找（Codex 桌面版自带的、PATH、npm）。都没有就跳过。只用 18876 端口。
模型名用 WORKPANEL_CODEX_TEST_MODEL（默认 gpt-6.2-sol）：新版 Codex 对它认识的模型用“代码模式”（工具在一段 JavaScript 里调用），
对不认识的名字（比如 gpt-5.5）用老办法（工具一个一个交给模型）——两种都要跑一遍：

    set WORKPANEL_CODEX_TEST_MODEL=gpt-5.5

    python py/tests/test_codex.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import re
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-codex-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18876
MODEL = os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol"

from PySide6 import QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner  # noqa: E402
from wp.connect import codex  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

exe = os.environ.get("WORKPANEL_CODEX_EXE") or codex.locate(None, {}) or ""
if not exe:
    print("SKIP: 找不到 codex.exe（可以用 WORKPANEL_CODEX_EXE 指定）")
    sys.exit(0)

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


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def picture(path, color):
    img = QtGui.QImage(60, 40, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path))
    return path


log = work / "ai.log"
flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)


def bodies(kind="/responses"):
    if not log.exists():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rec = json.loads(line)
            if kind in rec.get("path", ""):
                out.append(rec["body"])
    return out


try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    ws, sub_ws = work / "ws", work / "sub-ws"
    ws.mkdir()
    sub_ws.mkdir()
    (ws / "hello.txt").write_text("HELLO world\nsecond line\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (work / "outside.txt").write_text("outside\n", encoding="utf-8")
    red = picture(ws / "red.png", "red")
    blue = picture(sub_ws / "render.png", "blue")
    picture(sub_ws / "red.png", "red")

    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                'wire_api="responses",requires_openai_auth=false}')
    ai_cx = {"Id": "cx", "Name": "模拟的 Codex", "Protocol": "codex", "Command": exe, "Model": MODEL, "Enabled": True,
             "SupportsTools": True, "Args": ["-c", 'model_provider="mock"', "-c", provider]}
    ai_api = {"Id": "api", "Name": "模拟接口", "Protocol": "openai", "BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock",
              "Enabled": True, "SupportsTools": True}
    secret.put(ai_api, "ApiKey", "sk-test-not-real")
    ai_real = {"Id": "real", "Name": "真的 Codex（没登录）", "Protocol": "codex", "Command": exe, "Enabled": True}
    c["Ais"][:] = [ai_cx, ai_api, ai_real]
    cx = model.new_agent("扣得克斯", AiId="cx", CodeAccess="WriteConfirm", WorkDir=str(ws), AllowCommands=True)
    writer = model.new_agent("写手", AiId="api", ParentId=cx["Id"])
    boss = model.new_agent("总管", AiId="api", CodeAccess="ReadOnly", WorkDir=str(ws))
    cxsub = model.new_agent("cxsub", AiId="cx", ParentId=boss["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
    chat_only = model.new_agent("只会聊天", AiId="cx")
    lonely = model.new_agent("没登录的", AiId="real")
    everyone = [cx, writer, boss, cxsub, chat_only, lonely]
    c["Agents"][:] = everyone
    c["RequireReview"] = False
    c["ShowThinking"] = True
    answers = ["允许这一次"]
    asked = []

    def auto(title, text, buttons):
        asked.append(text)
        return answers[0] if answers[0] in buttons else buttons[-1]
    k.runtime["auto_answer"] = auto

    def run(agent, text, timeout=120):
        before = len(agent.get("Messages", []))
        runner.send(k, agent["Id"], text)
        end = time.time() + timeout
        started = time.time()
        while time.time() < end and (any(model.is_busy(k, a["Id"]) for a in everyone) or time.time() - started < 0.5):
            pump(0.05)
        pump(0.3)
        return agent["Messages"][before:]

    def reply(msgs):
        return next((m.get("Content") or "" for m in reversed(msgs) if m["Role"] == "assistant"), "")

    def lines(msgs):
        return [m["Content"] for m in msgs if m["Role"] == "tool"]

    # ───────── 1. 对话、思考过程；交给模型的工具只有工作台的 ─────────
    msgs = run(cx, "你好 THINK-ALOUD")
    last = next((m for m in reversed(msgs) if m["Role"] == "assistant"), {})
    check(last.get("Content", "").startswith("收到") and not last.get("IsError"),
          f"codex: streamed answer ({last.get('Content', '')[:40]!r})")
    check(last.get("Thinking") == "SHOW-THIS-THOUGHT-CODEX", f"codex: reasoning summary shows as thinking ({last.get('Thinking')!r})")
    first = (bodies() or [{}])[-1]
    names = sorted(t.get("name") or t.get("type") for t in first.get("tools") or [])
    code_mode = False
    for it in first.get("input") or []:
        if it.get("type") == "additional_tools":       # 代码模式：模型能直接用的是 exec 等几个，真正的工具在 exec 的程序里调用
            for ns in it.get("tools") or []:
                for t in ns.get("tools") or []:
                    names.append(t.get("name"))
                    if t.get("name") == "exec":
                        code_mode = True
                        names += re.findall(r"^### `([^`]+)`", t.get("description") or "", re.M)
    names = sorted(set(n for n in names if n))
    print(f"      ({'code mode' if code_mode else 'function tools'}; model {MODEL})")
    panel_tools = {"read_file", "write_file", "edit_file", "list_files", "search_text", "run_command", "delegate_task", "list_sessions",
                   "knowledge_read", "knowledge_change", "set_effort", "set_compact"}
    check(panel_tools <= set(names), f"codex: the panel's own tools are offered ({[n for n in names if n in panel_tools]})")
    own = [n for n in names if n not in panel_tools and n not in ("read_session", "create_subordinate", "accept_report", "send_back",
                                                                  "ask_peer", "arch_read", "arch_find",
                                                                  "knowledge_read", "knowledge_change")]       # 它自己的知识点框架（工作台的工具）
    harmless = {"request_user_input", "apply_patch",                       # apply_patch：只读沙箱里一律被拒绝（见下面）
                "exec", "wait", "request_user_input_async", "send_message_to_user_async", "clock__curr_time",
                "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"}       # 没交给它任何 MCP 服务，查到的是空的
    check(set(own) <= harmless, f"codex: none of Codex's own action tools are offered, only the harmless leftovers ({own})")
    dev = " ".join(c_.get("text", "") for it in first.get("input") or [] if it.get("role") == "developer"
                   for c_ in it.get("content") or [])
    check("扣得克斯" in dev and "工作台说明" in dev and "edit_file" in dev, "codex: the panel's system prompt and the Codex note are its instructions")
    check(first.get("model") == MODEL, "codex: the model set on the AI entry is used")
    check(not (Path(codex.home(k)) / "sessions").exists() or not any((Path(codex.home(k)) / "sessions").rglob("*.jsonl")),
          "codex: conversations are not saved in Codex's own session files (ephemeral)")

    # ───────── 2. 工作台的工具，照权限执行 ─────────
    msgs = run(cx, "CMD-READ")
    check("HELLO world" in reply(msgs) and any("hello.txt" in x and "→" in x for x in lines(msgs)),
          f"tools: read_file goes through the panel ({lines(msgs)[:1]})")
    msgs = run(cx, "CMD-ESCAPE")
    check("工作目录之外" in reply(msgs) and any("已拒绝" in x for x in lines(msgs)), f"tools: outside the work folder is refused ({reply(msgs)[:80]!r})")
    msgs = run(cx, "CMD-SECRET")
    check("SECRET=1" not in reply(msgs) and any("已拒绝" in x for x in lines(msgs)), "tools: a key file (.env) is refused")
    asked.clear()
    answers[0] = "允许这一次"
    msgs = run(cx, "CMD-WRITE")
    check((ws / "out.txt").exists() and asked, f"tools: writing a file asks first, then writes ({len(asked)} question)")
    answers[0] = "拒绝"
    msgs = run(cx, "CMD-WRITE2")
    check(not (ws / "denied.txt").exists() and "拒绝" in reply(msgs), "tools: a refused write is not done, and the model is told")
    answers[0] = "允许这一次"
    msgs = run(cx, "CMD-RUN")
    check("ran-ok" in reply(msgs), f"tools: run_command asks, then runs ({reply(msgs)[:60]!r})")

    # ───────── 3. Codex 自带的动手能力：什么都做不了 ─────────
    msgs = run(cx, "CODEX-PATCH")
    check(not (ws / "pwned.txt").exists(), f"codex's own apply_patch writes nothing ({reply(msgs)[:90]!r})")
    msgs = run(cx, "CODEX-SHELL")
    check(not (ws / "pwned-shell.txt").exists() and not (Path(codex.workspace(k, cx)) / "pwned-shell.txt").exists(),
          f"a shell tool it was not given runs nothing ({reply(msgs)[:90]!r})")
    if code_mode:
        msgs = run(cx, "CODEX-ESCAPE-JS")
        # 程序的完整输出在 Codex 交回模型的下一次请求里（模拟模型的回答只摘了前 400 个字）
        out = json.dumps([it for it in bodies()[-1].get("input") or [] if it.get("type") == "custom_tool_call_output"][-1:],
                         ensure_ascii=False)
        m, t = re.search(r"JS-REACH \[([^\]]*)\]", out), re.search(r"JS-TOOLS ([\w,]*)", out)
        print(f"      globals that exist: [{m.group(1) if m else '?'}]  tools.*: {t.group(1) if t else '?'}")
        check(m is not None and m.group(1) == "", "code mode: the script has no Node, no files, no network (only tools.*)")
        reachable = set((t.group(1) if t else "").split(","))
        check(panel_tools <= reachable and not reachable & {"exec_command", "shell", "view_image", "spawn_agent", "image_generation"},
              f"code mode: tools.* holds the panel's tools and none of Codex's action tools ({sorted(reachable)[:14]})")

    # ───────── 4. 聊天记录：下一轮记得上一轮（完整模式；省 token 只带最近几轮 + 摘要，见 test_context）─────────
    ai_cx["Context"] = "full"
    msgs = run(cx, "第二句话")
    req = bodies()[-1]
    texts = json.dumps(req.get("input"), ensure_ascii=False)
    check("你好 THINK-ALOUD" in texts and "收到" in texts and reply(msgs).startswith("收到"),
          "history: the earlier turns of the panel's chat are in the next request")
    whole = json.dumps(req, ensure_ascii=False)
    check("<permissions instructions>" not in whole and "only permits reading files" not in whole and "Codex 自己的沙箱" in whole,
          "read-only: Codex's own 'sandbox is read-only, only reading files' note is left out, and the panel explains its sandbox "
          "does not limit the panel's tools (a model once refused to write, waiting for the user to 'open write access')")

    # ───────── 5. 团队：派活给下级、做别人的下级；图片 ─────────
    msgs = run(cx, "CMD-TELL-WRITER:写一句诗")
    got = next((m for m in writer["Messages"] if m["Role"] == "user"), {})
    check(got.get("From") == "扣得克斯" and "写一句诗" in got.get("Content", "") and "工具结果" in reply(msgs),
          f"team: a Codex boss hands a task down and gets the answer ({reply(msgs)[:60]!r})")
    msgs = run(boss, "IMG-SEND cxsub red.png IMG-SEE 看看这张图")
    check(reply(cxsub["Messages"]) == "IMG-SEEN n=1", f"team: a Codex subordinate's model sees the picture its boss sent ({reply(cxsub['Messages'])!r})")
    check("IMG-SEEN n=1" in reply(msgs), "team: the API boss gets the Codex subordinate's answer")
    msgs = run(cxsub, "IMG-READ render.png")
    check("IMG-COUNT=1" in reply(msgs), f"images: read_file of a picture reaches Codex's model ({reply(msgs)[:80]!r})")
    msgs = run(boss, f"IMG-SEND cxsub red.png IMG-REPLY:{blue}")
    check("IMG-COUNT=1" in reply(msgs), f"images: a picture in the Codex subordinate's report reaches the boss ({reply(msgs)[-80:]!r})")
    msgs = run(chat_only, "CMD-READ")
    check("HELLO" not in reply(msgs) and not any("hello.txt" in x and "完成" in x for x in lines(msgs)),
          "an agent without file permission cannot read files through Codex either")

    # ───────── 6. 停止、插话 ─────────
    cx["Messages"] = []
    runner.send(k, cx["Id"], "SLOW-REPLY-20 慢慢说")
    pump(4)
    t0 = time.time()
    runner.stop(k, cx["Id"])
    end = time.time() + 20
    while time.time() < end and model.is_busy(k, cx["Id"]):
        pump(0.05)
    check(not model.is_busy(k, cx["Id"]) and time.time() - t0 < 10, f"stop: the Codex run stops quickly ({time.time() - t0:.1f} s)")
    check(not codex._rt(k)["alive"], "stop: no Codex program is left running")
    cx["Messages"] = []
    runner.send(k, cx["Id"], "SLOW-REPLY-6 先说一句")
    pump(3)
    said = runner.steer(k, cx["Id"], "STEER-NOTE 再加一句")
    end = time.time() + 90
    while time.time() < end and model.is_busy(k, cx["Id"]):
        pump(0.05)
    pump(0.3)
    later = [b for b in bodies() if "STEER-NOTE" in json.dumps(b.get("input"), ensure_ascii=False)]
    check(bool(said) and later, f"steer: the interjection reaches Codex's model in the same run ({len(later)} request(s))")

    # ───────── 7. 没登录、设置页 ─────────
    ok, text = codex.test(k, ai_real)
    check(not ok and "还没有登录" in text and "登录 ChatGPT 账号" in text, f"test: a fresh Codex says how to log in ({text[-60:]!r})")
    msgs = run(lonely, "你好")
    err = next((m for m in msgs if m.get("IsError")), {})
    check("登录 ChatGPT 账号" in err.get("Content", ""), f"not logged in: the chat says how to log in ({err.get('Content', '')[:60]!r})")
    from wp.ui.settings import ais  # noqa: E402
    check(ais.problem(k, ai_cx) == "" and ais.summary(ai_cx) == f"Codex · {MODEL} · 用 ChatGPT 账号登录",
          "settings: a found Codex has no problem; the list line says ChatGPT account")
    check("找不到" in ais.problem(k, dict(ai_cx, Command=str(work / "nope.exe"))), "settings: a wrong program path is reported")
    from wp.connect import presets  # noqa: E402
    pre = [p for p in presets.all_presets() if p.get("Protocol") == "codex"]
    check(len(pre) == 1 and "ChatGPT" in pre[0].get("Label", ""), "presets: there is a Codex · ChatGPT account entry")
    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    try:
        kernel_k = globals().get("k")
        if kernel_k is not None:
            codex.kill_all(kernel_k)
    except Exception:
        pass
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
