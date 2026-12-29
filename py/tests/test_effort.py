"""
自测：「思考程度」（2026-12-16 加的）：Claude Code、Codex，和各家普通 API。

用真的 claude.exe、codex.exe 连到本机的模拟模型（tools\\mock_server.py，只用 18888 端口），不用登录、不花额度，
直接看它们发出去的请求里带的是哪一档：
· 没选：工作台什么都不加（Claude Code 的“环境变量”里自己写了的照用）；选了：就是选的那一档，盖过环境变量里写的；
· 普通 API：每个模型只给它真正有的档位，参数按那一家的写法发；没有档位的什么都不发；对方不认时说清楚去哪里改；
· 主体自己调自己的档位（set_effort）：记在主体身上，不动 AI 接入；直接接入的模型下一步就生效，Codex、Claude Code 下一次开口生效；
  上级给那一件事定的优先；用户在 AI 接入里固定了就没有这个工具；「AI 明细」里看得到、改得回去；
· 上级派活、打回时给这一件事定思考程度：只管这一件事；用户自己定过档位的以用户的为准；写错了不派；看得见；
· DeepSeek：带工具的请求要把思考内容带回去（这里有一个照它官方文档来的小假服务：缺了就回 400。真的服务 2026-12-16 实测没这么严）；
· 设置页：只列这个模型有的档位，没有的说明原因；选了就存、列表第二行写出来；写错的值当没选。
找不到哪个程序就跳过哪一段（WORKPANEL_CLAUDE_EXE、WORKPANEL_CODEX_EXE 可以指定）。

    python py/tests/test_effort.py
"""
import json
import os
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
work = Path(tempfile.mkdtemp(prefix="wp-effort-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18888

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import runner  # noqa: E402
from wp.connect import ai_client, codex, effort as efforts, model_catalog  # noqa: E402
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


def first_file(*cands):
    return next((str(x) for x in cands if x and Path(x).is_file()), "")


log = work / "ai.log"
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)


def bodies():
    if not log.exists():
        return []
    return [json.loads(x).get("body") or {} for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]

    # ───────── 1. 档位的取法 ─────────
    val = efforts.value
    check(val({"Protocol": "codex", "Effort": "high"}) == "high" and val({"Protocol": "claude-code", "Effort": "MAX"}) == "max",
          "effort: Codex and Claude Code have all five")
    check(val({"Protocol": "acp", "Effort": "high"}) == "" and val({"Protocol": "codex", "Effort": "ultra"}) == ""
          and val({"Protocol": "codex"}) == "" and val(None) == "", "effort: external agents, unknown levels and no choice mean “leave it alone”")

    def api(url, name, protocol="openai", **more):
        return dict({"Protocol": protocol, "BaseUrl": url, "Model": name}, **more)
    DS, ZAI, KIMI, ARK = "https://api.deepseek.com", "https://api.z.ai/api/paas/v4", "https://api.moonshot.cn/v1", "https://ark.cn-beijing.volces.com/api/v3"
    QWEN, SF, OAI = "https://dashscope.aliyuncs.com/compatible-mode/v1", "https://api.siliconflow.cn/v1", "https://api.openai.com/v1"
    three, five = ("low", "high", "max"), ("low", "medium", "high", "xhigh", "max")
    expected = [(DS, "deepseek-flash", three), (DS, "deepseek-v4-pro", three), (ZAI, "glm-5.4", three), (ZAI, "glm-5.3-flash", three), (ZAI, "glm-5.2", ("high", "max")),
                (ZAI, "glm-5.1", ()), (ZAI, "glm-4.7", ()), (KIMI, "kimi-k3.1-pro", three), (KIMI, "kimi-k2.6", ()),
                (ARK, "doubao-seed-2-1-pro-260915", ("low", "medium", "high")), (ARK, "dola-seed-2-1-turbo-260628", ("low", "medium", "high")),
                (ARK, "doubao-seed-2-2-turbo-261215", three), (ARK, "doubao-seed-1-6-250615", ()), ("https://api.minimax.cn/v1", "MiniMax-M3", ()),
                ("https://api.minimax.cn/v1", "MiniMax-M3.1-Flash", five), (QWEN, "qwen4-max", ("low", "high", "xhigh")),
                (QWEN, "qwen3.8-max", ("low", "medium", "xhigh")), (QWEN, "qwen3.7-plus", ()), (QWEN, "kimi/kimi-k3.1-pro", ()),
                (SF, "Pro/deepseek-ai/DeepSeek-R1", ()), (SF, "deepseek-ai/DeepSeek-V4-Flash", ("high", "max")), (OAI, "gpt-6.2-astra", five),
                (OAI, "gpt-5.4", ("low", "medium", "high", "xhigh")), (OAI, "gpt-4.1", ()), (OAI, "o3", ("low", "medium", "high")),
                ("http://127.0.0.1:11434/v1", "somebody-else-7b", five)]
    wrong = [(n, efforts.rule(api(u, n)).levels) for u, n, want in expected if efforts.rule(api(u, n)).levels != want]
    check(not wrong, f"api: each model offers just the levels it really has ({len(expected)} checked; wrong: {wrong})")
    check(all(efforts.rule(api(u, n)).why for u, n, want in expected if not want), "api: a model without levels says why")
    claude = lambda n: efforts.rule(api("https://api.anthropic.com", n, "anthropic")).levels      # noqa: E731
    check(claude("claude-opus-5-5") == five and claude("claude-opus-4-6") == ("low", "medium", "high", "max") and claude("claude-haiku-4-5") == ()
          and claude("claude-haiku-5-5") == five and claude("claude-opus-4-5") == ("low", "medium", "high"), "api: Claude's levels follow the model too")
    GROK = "https://api.grok.com/v1"
    grok = [(GROK, "grok-4.7", ("low", "medium", "high", "xhigh")), (GROK, "grok-4.6", ("low", "medium", "high", "xhigh")),
            (GROK, "grok-4.5", ("low", "medium", "high")), (GROK, "grok-4.3", ("low", "medium")),
            (GROK, "grok-4.20-0309-non-reasoning", ()), ("https://api.x.ai/v1", "grok-4.7", ("low", "medium", "high", "xhigh")),
            (GROK, "grok-4.20-0309-reasoning", five)]
    wrong = [(n, efforts.rule(api(u, n)).levels) for u, n, want in grok if efforts.rule(api(u, n)).levels != want]
    check(not wrong and efforts.rule(api(GROK, "grok-4.20-0309-non-reasoning")).why and efforts.rule(api(GROK, "grok-4.7")).default == "high",
          f"api: Grok's levels follow docs.grok.com (4.20 is older than 4.3, not newer; wrong: {wrong})")
    check(val(api(GROK, "grok-4.3", Effort="high")) == "medium" and val(api(GROK, "grok-4.7", Effort="max")) == "xhigh",
          "api: Grok — a level the model lacks becomes the nearest one it has")
    one = [{"role": "user", "content": "hi"}]
    body = ai_client._build_openai(api(GROK, "grok-4.7", MaxTokens=8000), GROK, "", one, None)[2]
    other = ai_client._build_openai(api(DS, "deepseek-flash", MaxTokens=8000), DS, "", one, None)[2]
    check(body.get("max_completion_tokens") == 8000 and "max_tokens" not in body and other.get("max_tokens") == 8000
          and "max_completion_tokens" not in other, "api: Grok gets max_completion_tokens (max_tokens is deprecated there), others as before")
    check(val(api(ZAI, "glm-5.4", Effort="medium")) == "high" and val(api(ZAI, "glm-5.4", Effort="xhigh")) == "max"
          and val(api(QWEN, "qwen4-max", Effort="max")) == "xhigh" and val(api(ZAI, "glm-5.1", Effort="high")) == "",
          "api: a level the model lacks becomes the next one up; none at all sends nothing")

    # 请求里怎么写
    one = [{"role": "user", "content": "hi"}]
    body = ai_client._build_openai(api(DS, "deepseek-flash", Effort="max"), DS, "", one, None)[2]
    check(body.get("reasoning_effort") == "max" and "output_config" not in body, "api: OpenAI-style services get reasoning_effort")
    check("reasoning_effort" not in ai_client._build_openai(api(DS, "deepseek-flash"), DS, "", one, None)[2], "api: nothing chosen, nothing sent")
    AN = "https://api.anthropic.com"
    body = ai_client._build_claude(api(AN, "claude-opus-4-8", "anthropic", Effort="xhigh"), AN, "", one, None)[2]
    check(body.get("output_config") == {"effort": "xhigh"} and body.get("thinking") == {"type": "adaptive"} and "reasoning_effort" not in body,
          "api: Claude gets output_config.effort, with thinking on (4.8 does not think unless told to)")
    body = ai_client._build_claude(api(AN, "claude-opus-5-5", "anthropic"), AN, "", one, None)[2]
    check("output_config" not in body and "thinking" not in body, "api: …and an untouched Claude request is as before")
    said = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"},
            {"role": "assistant", "content": "d", "reasoning": "why d"}, {"role": "user", "content": "e"}]
    tool = [{"name": "t", "description": "", "parameters": {"type": "object", "properties": {}}}]
    replayed = lambda url, name, tools_: [m.get("reasoning_content", "-") for m in        # noqa: E731
                                          ai_client._build_openai(api(url, name), url, "", said, tools_)[2]["messages"] if m["role"] == "assistant"]
    check(replayed(DS, "deepseek-flash", tool) == ["", "why d"] and replayed(DS, "deepseek-flash", None) == ["-", "-"],
          "api: DeepSeek with tools gets the thinking back on every answer (empty where there is none)")
    check(replayed(KIMI, "kimi-k3.1-pro", tool) == ["-", "why d"] and replayed(ZAI, "glm-5.4", tool) == ["-", "why d"]
          and replayed(OAI, "gpt-6.2-astra", tool) == ["-", "-"] and replayed("http://127.0.0.1:1/v1", "x", tool) == ["-", "-"],
          "api: Kimi and GLM get what there is; services that never asked for it get nothing")
    check(not any("reasoning" in m for m in ai_client._build_openai(api(OAI, "x"), OAI, "", said, tool)[2]["messages"]), "api: the internal field never leaves the app")

    def ask(agent, text):
        """让它回一句，返回这一句引出的请求。"""
        before = len(bodies())
        runner.send(k, agent["Id"], text)
        end = time.time() + 120
        pump(0.5)
        while time.time() < end and model.is_busy(k, agent["Id"]):
            pump(0.1)
        pump(0.3)
        return [b for b in bodies()[before:] if text in json.dumps(b, ensure_ascii=False)]

    # ───────── 上级给这一件事定思考程度 ─────────
    from wp.agents import run_context, tools as agent_tools
    mock_ai = lambda i, **more: dict({"Id": i, "Name": i, "Protocol": "openai", "BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock",      # noqa: E731
                                      "Enabled": True, "SupportsTools": True}, **more)
    c["Ais"] += [mock_ai("m-boss"), mock_ai("m-free"), mock_ai("m-fixed", Effort="low"), mock_ai("m-three", Model="glm-5.4"), mock_ai("m-none", Model="glm-5.1")]
    boss = model.new_agent("老板", AiId="m-boss")
    free, pinned, three_, none_ = (model.new_agent(n, AiId=i, ParentId=boss["Id"]) for n, i in
                                   (("自由的", "m-free"), ("定死的", "m-fixed"), ("三档的", "m-three"), ("没档的", "m-none")))
    c["Agents"] += [boss, free, pinned, three_, none_]
    c["RequireReview"] = False

    def tell(level, sub, task):
        """老板派一件活；返回 (下级那边的请求里的档位, 老板自己的请求里的档位, 交回老板的话)。"""
        n = len(bodies())
        ask(boss, f"CMD-TELL-EFFORT:{level}:{sub['Name']}:{task}")
        mine, theirs = [], []
        for b in bodies()[n:]:
            (theirs if b["messages"][-1]["role"] == "user" and "交给你的任务】" in json.dumps(b["messages"][-1], ensure_ascii=False) else mine).append(b.get("reasoning_effort"))
        return theirs, mine, next((json.dumps(m, ensure_ascii=False) for b in reversed(bodies()[n:]) for m in b["messages"] if m.get("role") == "tool"), "")
    theirs, mine, back = tell("high", free, "动脑的活")
    check(theirs == ["high"] and set(mine) == {None} and "思考程度" not in back, f"boss: the subordinate thinks as hard as the boss said, the boss itself does not change ({theirs} / {mine})")
    first = next(m for m in free["Messages"] if m.get("Role") == "user")
    check(first.get("Effort") == "high" and "Effort" not in next(m for m in boss["Messages"] if m.get("Role") == "user"), "boss: the task message remembers the level")
    check(any("把任务交给「自由的」（思考：高）" in (m.get("Content") or "") for m in boss["Messages"]), "boss: the boss's line says which level it chose")
    got = [b.get("reasoning_effort") for b in ask(free, "直接跟它说话")]
    check(got == [None] and not next(a for a in c["Ais"] if a["Id"] == "m-free").get("Effort"), f"boss: it was for that task only ({got})")
    theirs, _, back = tell("max", pinned, "用户定死的")
    check(theirs == ["low"] and "用户已经把它的思考程度定成「低」" in back, f"boss: a level the user fixed always wins, and the boss is told ({theirs})")
    theirs, _, back = tell("medium", three_, "没有中档")
    check(theirs == ["high"] and "没有「中」这一档" in back and "「高」" in back, f"boss: a level the model lacks becomes the nearest one, and the boss is told ({theirs})")
    theirs, _, back = tell("high", none_, "没有档位")
    check(theirs == [None] and "没有思考档位" in back, f"boss: a model without levels just works as usual ({theirs})")
    n = len(none_["Messages"])
    theirs, _, back = tell("turbo", none_, "写错了")
    check(theirs == [] and len(none_["Messages"]) == n and "effort 只能是" in back, "boss: a level that does not exist is refused, the task is not sent")
    prompt = runner.system_prompt(k, boss, agent_tools.definitions(k, boss))
    check("「自由的」（思考程度你派活时可以定：low / medium / high / xhigh / max）" in prompt and "「定死的」（思考程度用户定成「低」）" in prompt
          and "「三档的」（思考程度你派活时可以定：low / high / max）" in prompt and "「没档的」\n" in prompt, "boss: it knows whose level it may choose, and from which")
    kimi = {"Id": "kk", "Protocol": "claude-code", "PlanMode": True, "Model": "k3.1-pro"}
    secret.put(kimi, "Env", "CLAUDE_CODE_EFFORT_LEVEL=high")
    check(efforts.for_task(kimi, "low")[0] == "" and efforts.for_task({"Protocol": "claude-code"}, "low") == ("low", "")
          and efforts.for_task({"Protocol": "acp"}, "low")[0] == "" and efforts.parse("最高") == ("max", True), "boss: Claude Code's environment box counts as fixed by the user")

    # ───────── 主体自己调自己的档位 ─────────
    names_of = lambda a_: {t["name"] for t in agent_tools.definitions(k, a_)}      # noqa: E731
    check("set_effort" in names_of(free) and "set_effort" in names_of(three_) and "set_effort" not in names_of(pinned)
          and "set_effort" not in names_of(none_), "self: the tool is there unless the user fixed the level or the model has none")
    got = [b.get("reasoning_effort") for b in ask(free, "CMD-SET-EFFORT:high")]
    free_ai = next(a for a in c["Ais"] if a["Id"] == "m-free")
    check(got == [None, "high"] and free.get("Effort") == "high" and not free_ai.get("Effort"),
          f"self: an API agent raises its own level and its very next step uses it; the AI access is untouched ({got})")
    check(any("调自己的思考程度：高" in (m.get("Content") or "") and "把自己的思考程度调成「高」" in (m.get("Content") or "") for m in free["Messages"]),
          "self: its chat shows what it did")
    got = [b.get("reasoning_effort") for b in ask(free, "下一句")]
    check(got == ["high"], f"self: it stays that way on the next turn ({got})")
    theirs, _, back = tell("low", free, "上级定了低")
    check(theirs == ["low"] and free.get("Effort") == "high", f"self: what the boss sets for a task wins for that task ({theirs})")
    free_ai["Effort"] = "low"
    got = [b.get("reasoning_effort") for b in ask(free, "用户定死了")]
    check(got == ["low"] and "set_effort" not in names_of(free), f"self: once the user fixes the level, that is what counts and the tool is gone ({got})")
    free_ai["Effort"] = ""
    got = [b.get("reasoning_effort") for b in ask(free, "CMD-SET-EFFORT:default")]
    check(got == ["high", None] and "Effort" not in free, f"self: “default” takes it back to the model's own ({got})")
    out = agent_tools.execute_full(k, three_, "set_effort", {"level": "medium"}, run_context.RunContext(k))
    check(not out["is_error"] and three_.get("Effort") == "high" and "没有「中」这一档" in out["text"], f"self: a level the model lacks becomes the nearest one ({out['text'][:50]})")
    out = agent_tools.execute_full(k, three_, "set_effort", {"level": "turbo"}, run_context.RunContext(k))
    check(out["is_error"] and three_.get("Effort") == "high", "self: a level that does not exist changes nothing")
    out = agent_tools.execute_full(k, pinned, "set_effort", {"level": "high"}, run_context.RunContext(k))
    check(out["is_error"] and "Effort" not in pinned, "self: an agent whose level the user fixed cannot change it even by guessing the tool")
    three_.pop("Effort", None)

    # 打回重做：不另外定就还用那一档，也可以调高
    c["RequireReview"] = True
    ctx = run_context.RunContext(k)
    done = {}

    def review():
        for key, name_, args in (("a", "delegate_task", {"agent": "自由的", "task": "要验收的活", "effort": "low"}), ("b", "send_back", {"agent": "自由的", "problems": "再改改"}),
                                 ("c", "send_back", {"agent": "自由的", "problems": "想深一点", "effort": "max"})):
            n_ = len(bodies())
            out = agent_tools.execute_full(k, boss, name_, args, ctx)
            done[key] = (out["is_error"], [b.get("reasoning_effort") for b in bodies()[n_:]      # 整理进展摘要的请求另算（见 test_context）
                                           if "【要整理进去的对话】" not in json.dumps(b, ensure_ascii=False)])
    t = threading.Thread(target=review)
    t.start()
    while t.is_alive():
        pump(0.05)
    check(done == {"a": (False, ["low"]), "b": (False, ["low"]), "c": (False, ["max"])}, f"boss: sent back, it keeps the level unless the boss raises it ({done})")
    c["RequireReview"] = False

    # ───────── 照 DeepSeek 官方规矩来的小假服务：真的跑一轮“想 → 用工具 → 再想 → 回答”，再聊一轮 ─────────
    import http.server
    seen, refuse = [], []

    class DeepSeek(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            missing = body.get("tools") and [m for m in body["messages"] if m["role"] == "assistant" and "reasoning_content" not in m]
            if missing or refuse:
                text = "The `reasoning_content` in the thinking mode must be passed back to the API." if missing else "unknown variant for reasoning_effort"
                data = json.dumps({"error": {"message": text}}).encode()
                self.send_response(400)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                return self.wfile.write(data)
            fresh = body["messages"][-1]["role"] == "user" and "USE-TOOL" in json.dumps(body["messages"][-1])
            deltas = [{"reasoning_content": "想了" + ("要查" if fresh else "好了")}]
            deltas.append({"tool_calls": [{"index": 0, "id": "c1", "type": "function", "function": {"name": "knowledge_read", "arguments": "{}"}}]}
                          if fresh else {"content": "答完了"})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for d in deltas:
                self.wfile.write(("data: " + json.dumps({"choices": [{"index": 0, "delta": d}]}) + "\n\n").encode())
            self.wfile.write(("data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if fresh else "stop"}]})
                              + "\n\ndata: [DONE]\n\n").encode())

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), DeepSeek)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real_host = efforts.host_of
    efforts.host_of = lambda ai_: "api.deepseek.com"
    try:
        ai = model.new_ai("DeepSeek")
        ai.update({"BaseUrl": f"http://127.0.0.1:{server.server_port}", "Model": "deepseek-flash", "Effort": "max"})
        secret.put(ai, "ApiKey", "sk-test-not-real")
        ds = model.new_agent("深度", AiId=ai["Id"])
        c["Ais"].append(ai)
        c["Agents"].append(ds)

        def say(text):
            runner.send(k, ds["Id"], text)
            end = time.time() + 30
            pump(0.3)
            while time.time() < end and model.is_busy(k, ds["Id"]):
                pump(0.05)
            pump(0.2)
            return ds["Messages"][-1]
        first, second = say("USE-TOOL 查一下"), say("再说一句")
        check(first.get("Content") == "答完了" and second.get("Content") == "答完了" and not any(m.get("IsError") for m in ds["Messages"]),
              f"deepseek: thinking, using a tool and talking on works by its own rules ({second.get('Content')!r})")
        check(len(seen) == 3 and all(b.get("reasoning_effort") == "max" for b in seen), f"deepseek: every request of the turn carries the level ({len(seen)} requests)")
        check([m.get("reasoning_content") for m in seen[1]["messages"] if m["role"] == "assistant"] == ["想了要查"], "deepseek: the thinking before the tool call goes back word for word")
        refuse.append(1)
        bad = say("这次它不认")
        check("思考程度" in bad.get("Content", "") and "改回「默认」" in bad.get("Content", ""), f"api: when a service rejects the level, the error says what to change ({bad.get('Content', '')[-60:]!r})")
    finally:
        efforts.host_of = real_host
        server.shutdown()

    # ───────── 2. 真的 Codex ─────────
    exe = first_file(os.environ.get("WORKPANEL_CODEX_EXE"), codex.locate(k, {"Protocol": "codex"}))
    if not exe:
        print("SKIP  找不到 codex.exe")
    else:
        provider = (f'model_providers.mock={{name="mock",base_url="http://127.0.0.1:{PORT}/v1",'
                    'wire_api="responses",requires_openai_auth=false}')
        ai = {"Id": "cx", "Name": "Codex", "Protocol": "codex", "Command": exe, "Enabled": True, "SupportsTools": True,
              "Model": os.environ.get("WORKPANEL_CODEX_TEST_MODEL") or "gpt-6.2-sol", "Args": ["-c", 'model_provider="mock"', "-c", provider]}
        agent = model.new_agent("扣得克斯", AiId="cx")
        c["Ais"].append(ai)
        c["Agents"].append(agent)
        effort = lambda found: [(b.get("reasoning") or {}).get("effort") for b in found]      # noqa: E731
        base = effort(ask(agent, "EFFORT-CX-NONE"))
        print("      codex, nothing chosen:", base)
        check(base and "xhigh" not in base, f"codex: nothing chosen → the model's own default ({base})")
        for level in ("xhigh", "low", "max"):
            ai["Effort"] = level
            got = effort(ask(agent, f"EFFORT-CX-{level}"))
            check(got and all(x == level for x in got), f"codex: “{level}” is what it asks the model for ({got})")
        ai["Effort"] = ""
        got = effort(ask(agent, "CMD-SET-EFFORT:xhigh"))
        said = next((m.get("Content") or "" for m in reversed(agent["Messages"]) if "调自己的思考程度" in (m.get("Content") or "")), "")
        check(agent.get("Effort") == "xhigh" and got and "xhigh" not in got, f"self: a Codex agent can set its level; this turn keeps the old one ({got} | {said[:40]})")
        got = effort(ask(agent, "EFFORT-CX-OWN"))
        check(got and all(x == "xhigh" for x in got), f"self: …and from its next turn Codex really thinks at that level ({got})")
        agent.pop("Effort", None)
        before = len(bodies())
        bossy = model.new_agent("派活给扣得克斯的", AiId="api-boss")
        c["Ais"].append({"Id": "api-boss", "Name": "接口", "Protocol": "openai", "BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock", "Enabled": True, "SupportsTools": True})
        c["Agents"].append(bossy)
        agent["ParentId"] = bossy["Id"]
        ask(bossy, "CMD-TELL-EFFORT:high:扣得克斯:CX-BY-BOSS")
        got = [(b.get("reasoning") or {}).get("effort") for b in bodies()[before:] if b.get("input") and "CX-BY-BOSS" in json.dumps(b["input"], ensure_ascii=False)]
        check(got and all(x == "high" for x in got) and ai["Effort"] == "", f"boss: a Codex subordinate thinks as hard as its boss said for this task ({got})")
        got = effort(ask(agent, "EFFORT-CX-BACK"))
        check(got == base, f"codex: back to nothing chosen → the default again ({got})")

    # ───────── 3. 真的 Claude Code ─────────
    exe = first_file(os.environ.get("WORKPANEL_CLAUDE_EXE"), REPO / "py-data" / "claude-code" / "claude.exe", shutil.which("claude"))
    if not exe:
        print("SKIP  找不到 claude.exe")
    else:
        base_env = f"CLAUDE_CONFIG_DIR={work / 'cc-config'}\nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1"
        ai = {"Id": "cc", "Name": "Claude Code", "Protocol": "claude-code", "PlanMode": True, "Command": exe, "Enabled": True,
              "SupportsTools": True, "BaseUrl": f"http://127.0.0.1:{PORT}", "Model": "claude-opus-5-5"}
        secret.put(ai, "Env", base_env)
        secret.put(ai, "ApiKey", "sk-test-not-real")
        agent = model.new_agent("克劳德", AiId="cc")
        c["Ais"].append(ai)
        c["Agents"].append(agent)
        effort = lambda found: [(b.get("output_config") or {}).get("effort") for b in found]      # noqa: E731
        base = effort(ask(agent, "EFFORT-CC-NONE"))
        print("      claude code, nothing chosen:", base)
        check(bool(base), f"claude code: it answers with nothing chosen ({base})")
        agent["Effort"] = "max"
        got = effort(ask(agent, "EFFORT-CC-OWN"))
        check(got and all(x == "max" for x in got), f"self: a Claude Code agent with its own level really uses it ({got})")
        agent.pop("Effort", None)
        agent["ParentId"] = boss["Id"]
        before = len(bodies())
        ask(boss, "CMD-TELL-EFFORT:xhigh:克劳德:CC-BY-BOSS")
        got = [(b.get("output_config") or {}).get("effort") for b in bodies()[before:] if "system" in b and "CC-BY-BOSS" in json.dumps(b["messages"], ensure_ascii=False)]
        check(got and all(x == "xhigh" for x in got) and not ai.get("Effort"), f"boss: a Claude Code subordinate thinks as hard as its boss said for this task ({got})")
        for level in ("low", "xhigh", "max"):
            ai["Effort"] = level
            got = effort(ask(agent, f"EFFORT-CC-{level}"))
            check(got and all(x == level for x in got), f"claude code: “{level}” is what it asks the model for ({got})")
        ai["Effort"] = ""
        secret.put(ai, "Env", base_env + "\nCLAUDE_CODE_EFFORT_LEVEL=high")
        got = effort(ask(agent, "EFFORT-CC-ENV"))
        check(got and all(x == "high" for x in got) and got != base, f"claude code: nothing chosen → the level in its environment box still counts ({got})")
        ai["Effort"] = "low"
        got = effort(ask(agent, "EFFORT-CC-OVER"))
        check(got and all(x == "low" for x in got), f"claude code: a chosen level wins over the environment box ({got})")

    # ───────── 4. 设置页 ─────────
    from wp.ui.settings import ais  # noqa: E402
    cx = {"Id": "s1", "Name": "甲", "Protocol": "codex", "Model": "gpt-6.2-sol", "Enabled": True}
    cc = {"Id": "s2", "Name": "乙", "Protocol": "claude-code", "Enabled": True, "Effort": "high"}
    plain = model.new_ai("丙")
    plain.update({"BaseUrl": "https://api.deepseek.com", "Model": "deepseek-flash"})
    c["Ais"][:] = [cx, cc, plain]
    view = ais.AisView(k)
    view.resize(1100, 900)
    view.show()
    pump(0.3)
    box, row, note = view.effort_box, view.effort_row, view.effort_note
    view.select(cx)
    check(not row.isHidden() and box.currentData() == "" and [box.itemData(i) for i in range(box.count())] == ["", "low", "medium", "high", "xhigh", "max"],
          "settings: Codex has 思考程度, on 默认 until you choose")
    check("默认不一样" in note.text(), "settings: the note says the models' defaults differ")
    box.setCurrentIndex(box.findData("xhigh"))
    pump(0.5)
    check(cx.get("Effort") == "xhigh" and "思考：很高" in ais.summary(cx) and "gpt-6.2-sol" in ais.summary(cx), f"settings: choosing one saves it and the list shows it ({ais.summary(cx)})")
    view.select(cc)
    check(not row.isHidden() and box.currentData() == "high" and cx.get("Effort") == "xhigh", "settings: each AI has its own; switching does not mix them up")
    view.claude_env.setPlainText("CLAUDE_CODE_EFFORT_LEVEL=low")
    box.setCurrentIndex(0)
    pump(0.2)
    check(cc.get("Effort") == "" and "CLAUDE_CODE_EFFORT_LEVEL=low" in note.text(), "settings: with 默认, the note points at the level in the environment box")
    view.select(plain)
    listed = lambda: [box.itemData(i) for i in range(box.count())]      # noqa: E731
    check(not row.isHidden() and not box.isHidden() and listed() == ["", "low", "high", "max"] and "用的是「高」" in note.text(),
          f"settings: DeepSeek lists just its three, and says what 默认 is ({listed()})")
    box.setCurrentIndex(box.findData("max"))
    pump(0.2)
    check(plain.get("Effort") == "max" and ais.summary(plain) == "deepseek-flash · 思考：最高", f"settings: …and the list shows the choice ({ais.summary(plain)})")
    view.model_box.setText("glm-5.1")
    check(box.isHidden() and not row.isHidden() and "没有档位" in note.text() and ais.summary(plain) == "glm-5.1", "settings: a model without levels says so instead")
    view.model_box.setText("qwen4-max")
    check(listed() == ["", "low", "high", "xhigh"] and box.currentData() == "xhigh", "settings: another model, another list; the choice moves to its nearest level")
    glm = {"Id": "s4", "Name": "丁", "Protocol": "claude-code", "PlanMode": True, "BaseUrl": "https://api.z.ai/api/anthropic", "Model": "glm-5.4[1m]", "Enabled": True}
    c["Ais"].append(glm)
    view.select(glm)
    check(listed() == ["", "low", "high", "max"] and "智谱对写代码推荐「最高」" in note.text(), "settings: GLM through Claude Code shows GLM's three and what it recommends")
    ext = {"Id": "s5", "Name": "戊", "Protocol": "acp", "Command": "x", "Enabled": True}
    c["Ais"].append(ext)
    view.select(ext)
    check(row.isHidden(), "settings: an external agent has no such row")
    # 「AI 明细」里的那一栏、聊天框抬头
    from wp.ui import board as boards  # noqa: E402
    from wp.ui.team import focus as focuses  # noqa: E402
    team_sec = next(s for s in c["Sections"] if any(model.kind_of(w) == "Org" for w in s["Widgets"]))
    c["Ais"].append(mock_ai("m-free"))
    c["Ais"].append(mock_ai("m-fixed", Effort="low"))
    c["Agents"] += [free, pinned]
    tb = boards.Board(k, team_sec)
    tb.resize(1500, 950)
    tb.show()
    pump(0.4)
    focuses.get(k, team_sec).select(free)
    pump(0.3)
    ebox = tb.findChild(QtWidgets.QComboBox, "AgentEffortBox")
    enote = tb.findChild(QtWidgets.QLabel, "AgentEffortNote")
    check(ebox is not None and not ebox.isHidden() and ebox.count() == 6 and ebox.currentData() in ("", None),
          "detail: an agent has its own 思考程度 row, on “不另外定” to begin with")
    agent_tools.execute_full(k, free, "set_effort", {"level": "xhigh"}, run_context.RunContext(k))
    pump(0.4)
    check(ebox.currentText().startswith("很高"), f"detail: when the agent changes its own level, the row follows ({ebox.currentText()})")
    ebox.setCurrentIndex(0)
    pump(0.4)
    check("Effort" not in free and "不另外定" in (Path(store.data_dir()) / "audit.log").read_text(encoding="utf-8"), "detail: the user can put it back, and that is in audit.log")
    ebox.setCurrentIndex(ebox.findText("高（high）"))
    pump(0.3)
    check(free.get("Effort") == "high", "detail: …or give the agent a level of its own")
    focuses.get(k, team_sec).select(pinned)
    pump(0.3)
    check(ebox.isHidden() and "固定成了「低」" in enote.text(), f"detail: fixed in the AI access → the row is replaced by the reason ({enote.text()[:40]})")
    from wp.ui.widgets import chat as chats  # noqa: E402
    chat_sec = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    cb = boards.Board(k, chat_sec)
    cb.show()
    pump(0.3)
    cview = cb.findChild(QtWidgets.QWidget, "ChatWidget")
    cview.show_agent(free)
    check("思考：高（它自己的档位）" in cview.info._full, f"chat: the header says how hard it thinks now ({cview.info._full})")
    cview.show_agent(pinned)
    check("思考：低" in cview.info._full and "它自己的档位" not in cview.info._full, "chat: …a fixed level is shown without that remark")
    free.pop("Effort", None)

    saved = json.loads((Path(store.data_dir()) / "config.json").read_text(encoding="utf-8")) if not store.save(k) else {}
    check(next(a for a in saved["Ais"] if a["Id"] == "s1").get("Effort") == "xhigh", "settings: it is in config.json")

    real = codex.models
    codex.models = lambda k_, ai_, cancel=None: [{"id": "m1", "name": "M One", "description": "", "default": True, "effort": "low"},
                                                 {"id": "m2", "name": "m2", "description": "", "default": False, "effort": ""}]
    try:
        found = model_catalog.fetch(k, cx)["models"]
    finally:
        codex.models = real
    check(found[0]["Label"] == "M One（默认） · 不选思考程度时是「低」" and found[1]["Label"] == "", f"settings: the model list says each model's own default ({found[0]['Label']})")

    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    mock.kill()
    mock.wait(5)
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
