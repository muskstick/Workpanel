"""
MCP 连接方式一：在本机启动一个程序，用它的标准输入输出说 JSON-RPC（同 C# StdioMcpConnection）。
读的线程从不等写：服务反过来发来的请求（ping 等）用“不等的写”回答。
"""
import os
import threading
from pathlib import Path

from wp.connect import mcp_base, stdio_pipe


class StdioConnection(mcp_base.Connection):
    def __init__(self, server, env_text=""):
        super().__init__(server)
        self.env_text = env_text or ""
        self.pending = {}
        self.lock = threading.Lock()
        self.pipe = None
        self.disposed = False

    def open(self, cancel):
        self._start()
        # 先用新版的 server/discover 探测。旧版服务会报错或不理会，那就改用 initialize 握手。
        probe = self._post("server/discover", {"_meta": self.modern_meta(mcp_base.MODERN_VERSION)})
        first = mcp_base.wait_any([probe], self.PROBE_TIMEOUT, cancel)
        if first is probe and probe.ok:
            try:
                self.accept_discover(self.read_response(probe.value))
                return
            except Exception as e:
                if mcp_base.is_modern_error(e):
                    raise self.unsupported_version(e)
                if not mcp_base.is_mcp_error(e):
                    raise
                # 其他错误 = 旧版服务，往下走握手

        init = self._post("initialize", self.initialize_params())
        winner = mcp_base.wait_any([init, probe], self.OPEN_TIMEOUT, cancel)
        # 程序启动得慢（比如 npx 第一次要下载），新版服务对探测的答复可能这时才到。
        if winner is probe and probe.ok:
            try:
                self.accept_discover(self.read_response(probe.value))
                return
            except Exception as e:
                if mcp_base.is_modern_error(e):
                    raise self.unsupported_version(e)
                if not mcp_base.is_mcp_error(e):
                    raise
                winner = mcp_base.wait_any([init], self.OPEN_TIMEOUT, cancel)
        if winner is not init:
            if probe.done and probe.error is not None:
                raise probe.error          # 进程已经退出：把真正的原因抛出来
            raise TimeoutError("等了很久服务也没有响应。" + self.pipe.tail())
        self.accept_initialize(self.read_response(init.result()))
        self.pipe.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _start(self):
        s = self.server
        command = (s.get("Command") or "").strip()
        if not command:
            raise RuntimeError("还没有填写启动命令。")
        work_dir = (s.get("WorkDir") or "").strip() or str(Path.home())
        if not os.path.isdir(work_dir):
            raise RuntimeError(f"工作目录不存在：{work_dir}")
        file = stdio_pipe.resolve(command, work_dir)
        if file is None:
            raise RuntimeError(f"找不到命令「{command}」。请确认对应的程序已经安装（例如 npx 需要先装 Node.js，uvx 需要先装 uv），或者填写完整路径。")
        pairs = parse_pairs(self.env_text, "=")

        def configure(env):
            for key, value in pairs.items():
                stdio_pipe.env_set(env, key, value)
        self.pipe = stdio_pipe.Pipe.start(file, s.get("Args") or [], work_dir, command, configure)
        self.pipe.listen(self._on_message, self._on_closed)

    def _on_closed(self, detail):
        with self.lock:
            waiting = list(self.pending.values())
            self.pending.clear()
        for w in waiting:
            w.fail(RuntimeError(detail))
        if not self.disposed:
            self.raise_closed(detail)

    def _on_message(self, message):
        """读到的一条消息（在读的线程上，不能等写）。"""
        has_id = isinstance(message.get("id"), (int, str)) and not isinstance(message.get("id"), bool)
        is_call = message.get("method") is not None
        if has_id and not is_call:
            with self.lock:
                w = self.pending.pop(message["id"], None)
            if w is not None:
                w.set(message)
        elif has_id and not self.modern:
            # 旧版服务可能反过来向客户端发请求（ping、要目录列表等）。ping 要答，其余一律说“不支持”。
            reply = {"jsonrpc": "2.0", "id": message["id"]}
            if message.get("method") == "ping":
                reply["result"] = {}
            else:
                reply["error"] = {"code": -32601, "message": "Method not supported by this client"}
            self.pipe.send(reply)
        # 其余是通知（进度、日志等），目前不需要处理

    def _post(self, method, params):
        """发出请求，返回等答复的 Waiter（不带超时，超时由调用方决定）。"""
        rid = self.new_id()
        w = mcp_base.Waiter()
        with self.lock:
            self.pending[rid] = w
        w.request_id = rid

        def written(error):
            if error is None:
                return
            with self.lock:
                got = self.pending.pop(rid, None)
            if got is not None:
                got.fail(RuntimeError("无法把请求发给程序：" + str(error) + self.pipe.tail()))
        self.pipe.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).then(written)
        return w

    def request(self, method, params, timeout, cancel=None, tool=None):
        w = self._post(method, params)
        try:
            done = mcp_base.wait_any([w], timeout, cancel)
        except mcp_base.CancelledError:
            done = None
        if done is None:
            with self.lock:
                self.pending.pop(w.request_id, None)
            # 这条线上所有请求共用一个通道，所以要明确告诉对方“这个请求不要了”。不等它写完
            stopped = cancel is not None and cancel.is_set()
            self.pipe.send({"jsonrpc": "2.0", "method": "notifications/cancelled",
                            "params": {"requestId": w.request_id, "reason": "cancelled by user" if stopped else "timeout"}})
            if stopped:
                raise mcp_base.CancelledError()
            raise TimeoutError(f"等了 {timeout:.0f} 秒，服务没有答复。")
        return self.read_response(w.result())

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        if self.pipe is not None:
            self.pipe.close(1500)


def parse_pairs(text, separator):
    """把“一行一个 名称=值”或“名称: 值”的文字拆成键值对（名字不分大小写，后写的算数）。"""
    result = {}
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        i = line.find(separator)
        if not line or line.startswith("#") or i <= 0:
            continue
        key = line[:i].strip()
        for old in [k for k in result if k.lower() == key.lower()]:
            del result[old]
        result[key] = line[i + 1:].strip()
    return result
