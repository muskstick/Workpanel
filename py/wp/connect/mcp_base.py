"""
MCP 连接（两种方式共用的部分，同 C# McpConnection）：协议的新旧两代、读工具清单、调用工具、出错的样子。

协议有新旧两代，连接时自动判断：
 - 新版（2026-07-28 起）：没有握手，每个请求自带版本信息；先发 server/discover 探测。
 - 旧版（2025-11-25 及更早）：先 initialize 握手，之后才能用。目前绝大多数现成的服务属于这一类。
"""
import json
import re
import threading
import time
from concurrent.futures import CancelledError

MODERN_VERSION = "2026-07-28"
LEGACY_VERSION = "2025-11-25"
HEADER_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


class McpError(RuntimeError):
    """MCP 服务返回的错误（带 JSON-RPC 错误码；HTTP 连接时还带状态码）。认它时看 mcp_code 属性，不用 isinstance（代码重新载入后类是新的）。"""

    def __init__(self, code, message, details=None, http_status=0):
        super().__init__(message)
        self.mcp_code = code
        self.details = details
        self.http_status = http_status


def is_mcp_error(e) -> bool:
    return getattr(e, "mcp_code", None) is not None


def is_modern_error(e) -> bool:
    """只有新版协议的服务才会返回的错误码，用来判断对方是新版还是旧版。"""
    return getattr(e, "mcp_code", None) in (-32020, -32021, -32022)


class Waiter:
    """等一个答复。"""

    def __init__(self):
        self.event = threading.Event()
        self.value = None
        self.error = None

    def set(self, value):
        if not self.event.is_set():
            self.value = value
            self.event.set()

    def fail(self, error):
        if not self.event.is_set():
            self.error = error
            self.event.set()

    @property
    def done(self):
        return self.event.is_set()

    @property
    def ok(self):
        return self.event.is_set() and self.error is None

    def result(self):
        if self.error is not None:
            raise self.error
        return self.value


def wait_any(waiters, timeout, cancel=None):
    """等到其中一个有了结果（按列表顺序返回第一个）；超时返回 None；cancel 设上了抛 CancelledError。"""
    end = time.monotonic() + timeout
    while True:
        for w in waiters:
            if w.done:
                return w
        if cancel is not None and cancel.is_set():
            raise CancelledError()
        left = end - time.monotonic()
        if left <= 0:
            return None
        waiters[0].event.wait(min(0.1, left))


class Connection:
    PROBE_TIMEOUT = 10
    OPEN_TIMEOUT = 180
    LIST_TIMEOUT = 60
    CALL_TIMEOUT = 300

    def __init__(self, server):
        self.server = server
        self.modern = False
        self.version = ""
        self.instructions = None
        self.on_closed = None           # 连接断了时调用（参数是原因）
        self._next = 0
        self._id_lock = threading.Lock()

    def new_id(self):
        with self._id_lock:
            self._next += 1
            return self._next

    def raise_closed(self, reason):
        cb = self.on_closed
        if cb is not None:
            try:
                cb(reason)
            except Exception:
                pass

    # 各自实现
    def open(self, cancel):
        raise NotImplementedError

    def request(self, method, params, timeout, cancel=None, tool=None):
        raise NotImplementedError

    def dispose(self):
        pass

    # ───────── 共用 ─────────

    @staticmethod
    def client_info():
        return {"name": "Workpanel", "version": "1.0.0"}

    @classmethod
    def modern_meta(cls, version):
        return {"io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientInfo": cls.client_info(),
                "io.modelcontextprotocol/clientCapabilities": {}}

    def with_meta(self, params):
        """新版协议：每个请求都要带上版本、客户端信息和能力声明。"""
        params = dict(params or {})
        if self.modern:
            params["_meta"] = self.modern_meta(self.version)
        return params

    def accept_discover(self, result):
        """看 server/discover 的结果，确认对方支持我们会说的新版协议。"""
        versions = [v for v in (result.get("supportedVersions") or []) if isinstance(v, str)]
        if MODERN_VERSION not in versions:
            raise RuntimeError(f"这个服务只支持协议版本 {'、'.join(versions)}，工作台目前支持的是 {MODERN_VERSION} 和旧版。")
        self.modern = True
        self.version = MODERN_VERSION
        self.instructions = result.get("instructions") if isinstance(result.get("instructions"), str) else None

    def accept_initialize(self, result):
        self.modern = False
        v = result.get("protocolVersion")
        self.version = v if isinstance(v, str) and v else LEGACY_VERSION
        self.instructions = result.get("instructions") if isinstance(result.get("instructions"), str) else None

    @classmethod
    def initialize_params(cls):
        return {"protocolVersion": LEGACY_VERSION, "capabilities": {}, "clientInfo": cls.client_info()}

    @staticmethod
    def unsupported_version(e):
        supported = (e.details or {}).get("supported") if isinstance(e.details, dict) else None
        return RuntimeError(f"这个服务不支持协议版本 {MODERN_VERSION}（它支持：{json.dumps(supported, ensure_ascii=False)}）。")

    def list_tools(self, cancel=None):
        """读出工具清单（可能分页）。返回 (工具列表, 不合规被忽略的个数)。每个工具是 dict：Name、Title、Description、Schema、ParamHeaders。"""
        tools, skipped = [], 0
        cursor = None
        for _ in range(50):
            params = {"cursor": cursor} if cursor else {}
            result = self.request("tools/list", self.with_meta(params), self.LIST_TIMEOUT, cancel)
            for item in result.get("tools") or []:
                if not isinstance(item, dict):
                    continue
                name = item.get("name")
                if not isinstance(name, str) or not name.strip():
                    skipped += 1
                    continue
                schema = item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {}
                schema = json.loads(json.dumps(schema))
                schema.setdefault("type", "object")
                info = {"Name": name, "name": name, "Title": item.get("title") if isinstance(item.get("title"), str) else None,
                        "Description": item.get("description") if isinstance(item.get("description"), str) else "",
                        "Schema": schema, "ParamHeaders": [], "ExposedName": ""}
                if not self.collect_param_headers(info):
                    skipped += 1
                    continue
                tools.append(info)
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
        return tools, skipped

    def call_tool(self, tool, args, cancel=None):
        params = {"name": tool["Name"], "arguments": json.loads(json.dumps(args or {}))}
        return self.request("tools/call", self.with_meta(params), self.CALL_TIMEOUT, cancel, tool)

    @staticmethod
    def collect_param_headers(tool) -> bool:
        """新版协议允许服务指定“某个参数的值要同时放进 HTTP 请求头”（x-mcp-header）。标注不合规的工具必须整个忽略：返回 False。"""
        state = {"valid": 0, "ok": True}
        seen = set()

        def walk(schema, path):
            props = schema.get("properties")
            if not isinstance(props, dict):
                return
            for key, prop in props.items():
                if not isinstance(prop, dict):
                    continue
                here = path + [key]
                if "x-mcp-header" in prop:
                    state["valid"] += 1
                    header = prop["x-mcp-header"] if isinstance(prop["x-mcp-header"], str) else None
                    kind = prop.get("type") if isinstance(prop.get("type"), str) else None
                    if not header or not HEADER_TOKEN.match(header) or kind not in ("string", "integer", "boolean") \
                            or header.lower() in seen:
                        state["ok"] = False
                    else:
                        seen.add(header.lower())
                        tool["ParamHeaders"].append((here, header))
                walk(prop, here)

        walk(tool["Schema"], [])
        total = len(re.findall(r'"x-mcp-header"\s*:', json.dumps(tool["Schema"], ensure_ascii=False)))
        return state["ok"] and total == state["valid"]

    @staticmethod
    def read_response(message):
        error = message.get("error")
        if isinstance(error, dict):
            code = error.get("code") if isinstance(error.get("code"), int) else 0
            raise McpError(code, error.get("message") if isinstance(error.get("message"), str) else "服务返回了错误",
                           error.get("data"))
        result = message.get("result")
        return result if isinstance(result, dict) else {}


__all__ = ["CancelledError", "McpError", "Connection", "Waiter", "wait_any", "is_mcp_error", "is_modern_error",
           "MODERN_VERSION", "LEGACY_VERSION"]
