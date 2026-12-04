"""
MCP 连接方式二：连接一个网址（Streamable HTTP，同 C# HttpMcpConnection）。每条消息都是一次独立的 POST，
答复要么是一个 JSON，要么是一段事件流（最后一条是结果）。
"""
import base64
import json
import threading
from urllib.parse import urlparse

from wp.connect import mcp_base, mcp_stdio


class HttpConnection(mcp_base.Connection):
    def __init__(self, server, headers_text=""):
        super().__init__(server)
        url = (server.get("Url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RuntimeError("地址要以 http:// 或 https:// 开头。")
        self.endpoint = url
        self.user_headers = mcp_stdio.parse_pairs(headers_text, ":")
        self.session_id = None
        self.initialized = False
        self.disposed = False
        import requests
        self.http = requests.Session()

    def open(self, cancel):
        # 先按新版协议试一次；对方不认识（且不是新版特有的报错）就退回旧版握手。
        self.modern = True
        self.version = mcp_base.MODERN_VERSION
        try:
            self.accept_discover(self.request("server/discover", self.with_meta(None), self.PROBE_TIMEOUT * 2, cancel))
            return
        except mcp_base.CancelledError:
            raise
        except TimeoutError:
            pass
        except Exception as e:
            if mcp_base.is_modern_error(e):
                raise self.unsupported_version(e)
            if not mcp_base.is_mcp_error(e):
                raise
        self.modern = False
        self.version = ""
        try:
            self.accept_initialize(self.request("initialize", self.initialize_params(), self.OPEN_TIMEOUT, cancel))
        except Exception as e:
            if mcp_base.is_mcp_error(e) and getattr(e, "http_status", 0) in (404, 405):
                raise RuntimeError(f"这个地址没有按 MCP 的方式应答（HTTP {e.http_status}）。请确认地址正确；如果它是很早期的“SSE”型地址，目前不支持。")
            raise
        self.initialized = True
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"}, None, None, None, 30)

    def request(self, method, params, timeout, cancel=None, tool=None):
        rid = self.new_id()
        message = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        # 对网址连接来说，中途断开这次请求就等于取消，不需要另发通知。请求在另一个线程上发，这里等着看是不是被停止了
        box = mcp_base.Waiter()

        def run():
            try:
                box.set(self._send(message, rid, method, tool, timeout))
            except Exception as e:
                box.fail(e)
        threading.Thread(target=run, name="mcp-http", daemon=True).start()
        done = mcp_base.wait_any([box], timeout + 1, cancel)
        if done is None:
            raise TimeoutError(f"等了 {timeout:.0f} 秒，服务没有答复。")
        try:
            reply = box.result()
        except Exception as e:
            import requests
            if isinstance(e, requests.Timeout):
                raise TimeoutError(f"等了 {timeout:.0f} 秒，服务没有答复。")
            if isinstance(e, requests.RequestException):
                raise RuntimeError("连不上这个地址：" + str(e))
            raise
        if reply is None:
            raise mcp_base.McpError(0, "服务没有返回结果")
        return self.read_response(reply)

    def _send(self, message, rid, method, tool, timeout):
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        headers.update(self.user_headers)
        if self.modern:
            # 新版协议：把版本、方法名、工具名（以及服务指定的参数）同时写进请求头
            headers["MCP-Protocol-Version"] = self.version
            if method:
                headers["Mcp-Method"] = method
            if tool is not None:
                headers["Mcp-Name"] = header_value(tool["Name"])
                args = (message.get("params") or {}).get("arguments") or {}
                for path, header in tool.get("ParamHeaders") or []:
                    node = args
                    for key in path:
                        node = node.get(key) if isinstance(node, dict) else None
                    if isinstance(node, bool):
                        text = "true" if node else "false"
                    elif isinstance(node, int):
                        text = str(node)
                    elif isinstance(node, str):
                        text = node
                    else:
                        continue
                    headers["Mcp-Param-" + header] = header_value(text)
        else:
            # 旧版协议：握手时服务可能发一个会话号，之后每次都要带上
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id
            if self.initialized:
                headers["MCP-Protocol-Version"] = self.version
        body = json.dumps(message, ensure_ascii=False).encode("utf-8")
        resp = self.http.post(self.endpoint, data=body, headers=headers, stream=True, timeout=(15, timeout))
        try:
            if not self.modern and resp.headers.get("Mcp-Session-Id"):
                self.session_id = resp.headers.get("Mcp-Session-Id")
            media = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if resp.status_code >= 400:
                text = resp.content.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                error = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(error, dict):
                    raise mcp_base.McpError(error.get("code") if isinstance(error.get("code"), int) else 0,
                                            error.get("message") or f"HTTP {resp.status_code}", error.get("data"),
                                            resp.status_code)
                hint = "（需要身份验证：请在“请求头”里填写这个服务要求的令牌）" if resp.status_code in (401, 403) else ""
                raise mcp_base.McpError(0, f"HTTP {resp.status_code}{hint} {_clip(text)}", None, resp.status_code)
            if rid is None:
                return None         # 通知没有答复
            if media != "text/event-stream":
                text = resp.content.decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
                if not isinstance(parsed, dict):
                    raise mcp_base.McpError(0, "服务返回的不是合法的 JSON：" + _clip(text))
                return parsed
            data = []
            for raw in resp.iter_lines(decode_unicode=False):
                line = (raw or b"").decode("utf-8", errors="replace")
                if line.startswith(":"):
                    continue            # 注释行（保活用）
                if line.startswith("data:"):
                    data.append(line[5:].lstrip())
                    continue
                if line or not data:
                    continue            # 空行表示一条事件结束
                try:
                    evt = json.loads("\n".join(data))
                except ValueError:
                    evt = None
                data = []
                if isinstance(evt, dict) and evt.get("id") == rid and ("result" in evt or "error" in evt):
                    return evt
                # 其余是和这次请求相关的进度/日志通知，忽略
            raise mcp_base.McpError(0, "连接提前结束，没有收到结果。")
        finally:
            resp.close()

    def dispose(self):
        self.disposed = True
        try:
            self.http.close()
        except Exception:
            pass


def header_value(value: str) -> str:
    """请求头里只能放普通 ASCII 字符；放不下的值按规范写成 =?base64?…?=。"""
    plain = bool(value) and all(0x20 <= ord(ch) <= 0x7E for ch in value) and value == value.strip() and \
        not (value.startswith("=?base64?") and value.endswith("?="))
    return value if plain else "=?base64?" + base64.b64encode(value.encode("utf-8")).decode("ascii") + "?="


def _clip(s):
    s = (s or "").strip()
    return s[:300] + "…" if len(s) > 300 else s
