"""
自测：AI 服务回的东西不对劲时，工作台要说清楚（wp.connect.ai_client / model_catalog / presets）。

2026-12-11 用户遇到：「OpenAI 兼容接口」配上套餐的 Claude 格式地址（…/api/anthropic），服务器回 200 和一段
{"code":500,"msg":"404 NOT_FOUND"}，工作台读不出东西，「测试连接」却显示“连接成功”、回复是空的。
这里在本机起一个小服务器，假装成各种不对劲的服务。不调用任何真的 AI。

    python py/tests/test_ai_replies.py
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["WORKPANEL_PY_DATA"] = tempfile.mkdtemp(prefix="wp-replies-")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


def sse(*events):
    return "".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events) + "data: [DONE]\n\n"


REGION = {"error": {"code": "unsupported_country_region_territory", "message": "Country, region, or territory not supported",
                    "type": "request_forbidden"}}
ROUTES = {
    # 套餐的 Claude 格式地址，被当成 OpenAI 兼容接口来调（z.ai 实际就是这样回的）
    "/api/anthropic/chat/completions": (200, "application/json", json.dumps({"code": 500, "msg": "404 NOT_FOUND", "success": False})),
    "/empty/chat/completions": (200, "text/event-stream", sse({"choices": [{"index": 0, "delta": {"content": ""}, "finish_reason": "stop"}]})),
    "/claudefmt/chat/completions": (200, "text/event-stream",
                                    "event: message_start\ndata: " + json.dumps({"type": "message_start", "message": {"id": "m"}}) + "\n\n"),
    "/openaifmt/v1/messages": (200, "text/event-stream", sse({"choices": [{"index": 0, "delta": {"content": "hi"}}]})),
    "/whole/chat/completions": (200, "application/json", json.dumps(
        {"choices": [{"index": 0, "message": {"role": "assistant", "content": "我是一个一次回完整段的服务。"}, "finish_reason": "stop"}]},
        ensure_ascii=False)),
    "/region/chat/completions": (403, "application/json", json.dumps(REGION)),
    "/region/models": (403, "application/json", json.dumps(REGION)),
    "/badkey/models": (401, "application/json", json.dumps({"error": {"message": "Incorrect API key provided: sk-te****real."}})),
    "/zai/v1/models": (200, "application/json", json.dumps({"code": 1001, "msg": "Authentication parameter not received in Header, unable to authenticate", "success": False})),
    "/nolist/v1/models": (200, "application/json", json.dumps({"code": 500, "msg": "404 NOT_FOUND", "success": False})),
    "/fine/chat/completions": (200, "text/event-stream", sse({"choices": [{"index": 0, "delta": {"content": "你好，我在。"}, "finish_reason": "stop"}]})),
}


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        status, kind, body = ROUTES.get(self.path.split("?")[0], (404, "text/plain", "no such path"))
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _answer

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}"

k = kernel.Kernel(app)
from wp.connect import ai_client, model_catalog, presets  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

store.load(k)


def make(protocol, path, model_name="m"):
    ai = model.new_ai("测试", protocol)
    ai.update({"BaseUrl": BASE + path, "Model": model_name})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    model.cfg(k)["Ais"].append(ai)
    return ai


# ───────────────────────── 1. 用户遇到的那种：200 + 一段报错 ─────────────────────────

ok, said = ai_client.test(k, make("openai", "/api/anthropic"))
check(not ok, "「OpenAI 兼容接口」+ Claude 格式的地址：测试连接不再显示“连接成功”")
check("404 NOT_FOUND" in said and "Claude 格式" in said, f"…it says what the server answered and that the address is Claude-format ({said[:80]}…)")
try:
    ai_client.simple(k, make("openai", "/api/anthropic"), "你好")
    check(False, "chatting raises an error")
except ai_client.AiError as e:
    check("接口类型" in str(e) or "Claude 格式" in str(e), "chatting with it raises a clear error instead of an empty answer")

# ───────────────────────── 2. 连上了但一个字都没回；格式对不上 ─────────────────────────

ok, said = ai_client.test(k, make("openai", "/empty"))
check(not ok and "一个字都没有回" in said, f"an empty answer is not “connected” ({said[:40]}…)")
try:
    ai_client.simple(k, make("openai", "/claudefmt"), "你好")
    check(False, "Claude-format stream raises")
except ai_client.AiError as e:
    check("Claude 接口的格式" in str(e), "an OpenAI-type AI getting a Claude-format stream says to switch the type")
try:
    ai_client.simple(k, make("anthropic", "/openaifmt"), "你好")
    check(False, "OpenAI-format stream raises")
except ai_client.AiError as e:
    check("OpenAI 兼容接口的格式" in str(e), "a Claude-type AI getting an OpenAI-format stream says to switch the type")

# ───────────────────────── 3. 一次回一整段的服务照样能用；正常的照旧 ─────────────────────────

check(ai_client.simple(k, make("openai", "/whole"), "你好").strip() == "我是一个一次回完整段的服务。",
      "a service that answers in one piece (not streaming) still works")
ok, said = ai_client.test(k, make("openai", "/fine"))
check(ok and "你好，我在。" in said, "a normal service is still “connected” with its answer")

# ───────────────────────── 4. 地区不支持、密钥被拒：写出真实原因 ─────────────────────────

try:
    ai_client.simple(k, make("openai", "/region"), "你好")
    check(False, "region refused raises")
except ai_client.AiError as e:
    check("不对你现在所在的地区提供服务" in str(e) and "代理" in str(e), "OpenAI refusing your region: it says so and suggests a proxy")
try:
    model_catalog.fetch(k, make("openai", "/region"))
    check(False, "model list refused raises")
except model_catalog.CatalogError as e:
    check("不对你现在所在的地区提供服务" in str(e), f"「获取最新模型」 refused for your region says so too ({str(e)[:50]}…)")
try:
    model_catalog.fetch(k, make("openai", "/badkey"))
    check(False, "bad key raises")
except model_catalog.CatalogError as e:
    check("Incorrect API key" in str(e), f"a refused key shows the service's own reason ({str(e)[:60]}…)")

# ───────────────────────── 5. 设置页的提示：接口类型和地址对不上 ─────────────────────────

hint = presets.format_hint("openai", "https://api.z.ai/api/anthropic")
check("智谱 GLM Coding Plan" in hint and "国际版" in hint and "Claude Code" in hint,
      f"the z.ai plan address with the OpenAI type: says it is the plan address and to use Claude Code ({hint[:50]}…)")
check("Claude 格式" in presets.format_hint("openai", "https://example.com/anthropic"), "any …/anthropic address with the OpenAI type is flagged")
check("OpenAI 兼容" in presets.format_hint("anthropic", "https://api.z.ai/api/paas/v4"), "an OpenAI-shaped address with the Claude type is flagged")
check(presets.format_hint("openai", "https://api.openai.com/v1") == "" and presets.format_hint("anthropic", "https://api.anthropic.com") == "",
      "matching type and address: no hint")
grok = [p for p in presets.all_presets() if p.get("Provider") == "xAI"]
check(len(grok) == 1 and grok[0]["Protocol"] == "openai" and grok[0]["BaseUrl"] == "https://api.grok.com/v1" and grok[0]["Model"] == "grok-4.7"
      and "按量付费" in grok[0]["Detail"] and presets.format_hint("openai", grok[0]["BaseUrl"]) == ""
      and presets.recognize(grok[0]["BaseUrl"]) is None and not presets.plan_only_name(grok[0]["BaseUrl"]),
      f"Grok preset: api.grok.com, OpenAI-compatible, grok-4.7, called by the workbench directly ({grok[:1]})")
build = [p for p in presets.all_presets() if p.get("Name") == "Grok Build"]
check(len(build) == 1 and build[0]["Protocol"] == "acp" and build[0]["BaseUrl"] == "grok" and build[0]["Model"] == "agent stdio"
      and "订阅额度" in build[0]["Detail"] and "grok login --device-auth" in build[0]["Note"] and "XAI_API_KEY" in build[0]["Note"],
      f"Grok Build preset: the official grok program as an ACP agent (grok agent stdio), logging in with the user's own account ({build[:1]})")

# ───────────────────────── 6. 获取最新模型：200 里写着的错误也认得出来 ─────────────────────────

try:
    model_catalog.fetch(k, make("openai", "/api/anthropic"))
    check(False, "model list with the wrong type raises")
except model_catalog.CatalogError as e:
    check("Claude 格式" in str(e), f"「获取最新模型」 with the OpenAI type on a Claude-format address says to fix the type ({str(e)[:40]}…)")
try:
    model_catalog.fetch(k, make("anthropic", "/zai"))
    check(False, "an error inside a 200 raises")
except model_catalog.CatalogError as e:
    check("密钥被拒绝" in str(e) and "Authentication" in str(e), f"an auth error inside an HTTP 200 is shown, not “the list is empty” ({str(e)[:50]}…)")
try:
    model_catalog.fetch(k, make("anthropic", "/nolist"))
    check(False, "a not-found inside a 200 raises")
except model_catalog.CatalogError as e:
    check("没有提供模型列表" in str(e), f"a “404” inside an HTTP 200 means the service has no list ({str(e)[:40]}…)")

# ───────────────────────── 7. 设置页：就是用户截图里那一条，地址下面是红字 ─────────────────────────

from wp.ui import theme  # noqa: E402
from wp.ui.settings import ais as ais_page  # noqa: E402
c = model.cfg(k)
user_like = model.new_ai("智谱 GLM Coding Plan（国际版）", "openai")
user_like.update({"BaseUrl": "https://api.z.ai/api/anthropic", "Model": "glm-5.4"})
c["Ais"][:] = [user_like]
view = ais_page.build(k)
view.resize(1200, 900)
view.show()
app.processEvents()
view.list.setCurrentRow(0)
app.processEvents()
note = view.findChild(QtWidgets.QLabel, "RegionNote")
check(note is not None and note.isVisible() and "套餐地址" in note.text() and "Claude Code" in note.text() and theme.DANGER in note.styleSheet(),
      f"the settings page shows a red note under the address for exactly that setup ({(note.text() if note else '')[:50]}…)")

server.shutdown()
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
