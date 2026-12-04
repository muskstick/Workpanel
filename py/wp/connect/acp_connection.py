"""
和一个外部智能体程序的连接（ACP v1：JSON-RPC，一行一条，经它的标准输入输出），同 C# AcpConnection。

- 读的线程只做快的事：对我们请求的答复交给等的人、进展（session/update）交给这一轮；
- 对方反过来的请求（主要是“请求许可”，要弹确认框）放到另一个线程上一个一个地答，读的线程从不等；
- 写都是“不等的写”（排进写的队里）。
"""
import json
import queue
import threading
from pathlib import Path

from wp.connect import confirm, fence, mcp, mcp_base, proxy_env, stdio_pipe
from wp.core import model, secret, store

UNASKED = "完全放开，没有询问"
KIND_TEXT = {"read": "查看文件", "search": "搜索文件", "edit": "修改文件", "delete": "删除文件", "move": "移动或重命名文件",
             "execute": "运行命令", "fetch": "访问网络", "think": "思考", "switch_mode": "切换工作模式"}


class AcpError(RuntimeError):
    """对方返回的错误（带错误码）。认它时看 acp_code 属性。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.acp_code = code


def signature_of(ai) -> str:
    """启动时用的命令、参数、环境变量。之后设置变了，就知道该重新启动了。"""
    return (ai.get("Command") or "") + "\n" + "\n".join(ai.get("Args") or []) + "\n\n" + secret.get(ai, "Env")


def kind_text(kind) -> str:
    return KIND_TEXT.get(kind, "执行一个操作")


def s_(v) -> str:
    return v if isinstance(v, str) else ""


class Turn:
    """一轮（的一段）对话进行中的状态：正在写的那条回复、各个操作在界面上的那一行。"""

    def __init__(self, k, agent, ctx, cancel, emit):
        self.k = k
        self.agent = agent
        self.ctx = ctx
        self.cancel = cancel        # 这一段不要结果了（结束、停止、用户插话）：开着的确认框作废
        self.emit = emit
        self.reply_id = None
        self.reply_text = ""        # 现在这个气泡里的回答
        self.reply_open = False     # 有一个气泡（可能只有思考，还没有正文）
        self.last_text = ""
        self.tools = {}             # toolCallId → {"line", "kind", "title", "settled"}

    def settle(self, call_id, result, is_error):
        entry = self.tools.get(call_id)
        if entry is None or entry["settled"]:
            return
        entry["settled"] = True
        self.emit("tool_result", {"id": call_id, "tool": entry["line"], "line": entry["line"] + "  →  " + result,
                                  "result": result, "is_error": bool(is_error)})

    def new_bubble(self):
        if self.reply_open:
            self.emit("break", None)
        self.reply_open = False
        self.reply_text = ""
        self.reply_id = None


class Connection:
    OPEN_TIMEOUT = 120

    def __init__(self, k, ai):
        self.k = k
        self.ai = ai
        self.signature = signature_of(ai)
        self.pending = {}
        self.lock = threading.Lock()
        self.pipe = None
        self.next_id = 0
        self.disposed = False
        self.capabilities = {}
        self.turns = {}                 # sessionId → 正在进行的那一轮
        self.agent_name = ""
        self.on_closed = None
        self.sessions_open_here = set()
        self.incoming = queue.Queue()   # 对方发来的请求：在自己的线程上一个一个地答
        self.closed = threading.Event()

    @property
    def can_resume(self):
        caps = self.capabilities.get("sessionCapabilities")
        return isinstance(caps, dict) and caps.get("resume") is not None

    @property
    def can_http_mcp(self):
        caps = self.capabilities.get("mcpCapabilities")
        return isinstance(caps, dict) and caps.get("http") is True

    # ───────── 启动与握手 ─────────

    def open(self):
        ai = self.ai
        work_dir = str(Path.home())
        command = ai.get("Command") or ""
        file = stdio_pipe.resolve(command, work_dir)
        if file is None:
            raise RuntimeError(f"找不到命令「{command}」。请确认对应的程序已经安装（DSH 的安装方法：npm install -g @deepseek-ai/dsh），或者填写完整路径。")
        proxy_env.ready(self.k, ai)        # 用的是代理 API 时，先把代理取好，再交给外部程序
        pairs = mcp.parse_pairs(secret.get(ai, "Env"), "=")

        def configure(env):
            proxy_env.apply(self.k, ai, env)
            for key, value in pairs.items():
                stdio_pipe.env_set(env, key, value)
        self.pipe = stdio_pipe.Pipe.start(file, ai.get("Args") or [], work_dir, command, configure)
        threading.Thread(target=self._answer_loop, name="acp-requests", daemon=True).start()
        self.pipe.listen(self._on_message, self._on_closed)

        # 握手：报上协议版本和我们支持什么。文件读写、终端这些“让对方借用工作台的手”的能力暂不提供，对方会用它自己的工具。
        init = self.request("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                           "clientInfo": {"name": "workpanel", "title": "Workpanel 工作台", "version": "1.0.0"}})
        if mcp_base.wait_any([init], self.OPEN_TIMEOUT) is None:
            raise TimeoutError("等了两分钟，对方的程序没有响应。" + self.pipe.tail())
        result = init.result()
        version = result.get("protocolVersion")
        version = version if isinstance(version, int) and not isinstance(version, bool) else 0
        if version != 1:
            raise RuntimeError(f"对方使用的是 ACP 协议第 {version} 版，工作台目前只支持第 1 版。")
        self.capabilities = result.get("agentCapabilities") if isinstance(result.get("agentCapabilities"), dict) else {}
        info = result.get("agentInfo") if isinstance(result.get("agentInfo"), dict) else {}
        self.agent_name = (s_(info.get("title")) or s_(info.get("name")) or ai.get("Name") or "") + \
            (f" {info.get('version')}" if info.get("version") is not None else "")
        # 对方要求登录时，这里无法代办（需要它自己的登录流程）
        methods = result.get("authMethods")
        if isinstance(methods, list) and methods:
            first = methods[0] if isinstance(methods[0], dict) else {}
            auth = self.request("authenticate", {"methodId": first.get("id")})
            try:
                if mcp_base.wait_any([auth], self.OPEN_TIMEOUT) is None:
                    raise TimeoutError("没有回应")
                auth.result()
            except Exception as ex:
                raise RuntimeError("对方要求先登录，工作台代办不了：" + str(ex) +
                                   " 请先在命令行里单独运行一次这个程序完成登录，或在“环境变量”里提供它需要的密钥。")

    # ───────── 会话 ─────────

    def ensure_session(self, agent, cwd):
        """主体在对方那边对应一个会话。能接着旧的就接着，否则新开一个。返回 (会话编号, 是不是新开的)。"""
        servers = self._mcp_servers_for(agent)
        ai_id = self.ai.get("Id")
        sid = agent.get("AcpSessionId") or ""
        if agent.get("AcpSessionAi") == ai_id and sid:
            if sid in self.sessions_open_here:
                return sid, False
            if self.can_resume:
                w = self.request("session/resume", {"sessionId": sid, "cwd": cwd, "mcpServers": servers})
                try:
                    if mcp_base.wait_any([w], self.OPEN_TIMEOUT) is not None:
                        w.result()
                        self.sessions_open_here.add(sid)
                        return sid, False
                except Exception as ex:
                    if getattr(ex, "acp_code", None) is None:
                        raise
                    # 旧会话在对方那边已经不存在了（比如被清理），那就新开
        w = self.request("session/new", {"cwd": cwd, "mcpServers": servers})
        if mcp_base.wait_any([w], self.OPEN_TIMEOUT) is None:
            raise TimeoutError("对方没有回应新开会话的请求。" + self.pipe.tail())
        created = w.result()
        new_id = created.get("sessionId")
        if not isinstance(new_id, str) or not new_id:
            raise RuntimeError("对方没有返回会话编号。")
        agent["AcpSessionId"] = new_id
        agent["AcpSessionAi"] = ai_id
        self.sessions_open_here.add(new_id)
        store.save(self.k)
        return new_id, True

    def _mcp_servers_for(self, agent):
        """把用户授权给这个主体的 MCP 服务转交给对方，由对方自己去连接和使用。"""
        def pairs(d):
            return [{"name": a, "value": b} for a, b in d.items()]
        out = []
        for s in mcp.servers_for(self.k, agent):
            if s.get("Transport") == "http":
                if not self.can_http_mcp:
                    continue        # 对方没声明支持网址型的 MCP 服务
                out.append({"type": "http", "name": s.get("Name"), "url": s.get("Url"),
                            "headers": pairs(mcp.parse_pairs(secret.get(s, "Headers"), ":"))})
            else:
                folder = (s.get("WorkDir") or "").strip() or str(Path.home())
                file = stdio_pipe.resolve(s.get("Command"), folder)
                if file is None:
                    continue        # 规范要求给绝对路径，找不到就不转交
                out.append({"name": s.get("Name"), "command": file, "args": list(s.get("Args") or []),
                            "env": pairs(mcp.parse_pairs(secret.get(s, "Env"), "="))})
        return out

    # ───────── 收消息（在读的线程上，不能等） ─────────

    def _on_message(self, message):
        method = message.get("method")
        mid = message.get("id")
        if method is None:
            # 对我们之前请求的答复
            with self.lock:
                w = self.pending.pop(mid, None) if isinstance(mid, int) else None
            if w is not None:
                error = message.get("error")
                if isinstance(error, dict):
                    w.fail(AcpError(error.get("code") if isinstance(error.get("code"), int) else 0,
                                    s_(error.get("message")) or "对方返回了错误"))
                else:
                    w.set(message.get("result") if isinstance(message.get("result"), dict) else {})
            return
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if mid is None:
            if method == "session/update":
                try:
                    self._on_update(params)
                except Exception:
                    pass
            return
        self.incoming.put((mid, method, params))       # 对方向我们发起的请求，必须答复（在另一个线程上）

    def _on_closed(self, detail):
        with self.lock:
            waiting = list(self.pending.values())
            self.pending.clear()
        for w in waiting:
            w.fail(RuntimeError("和外部智能体的连接断了：" + detail))
        self.closed.set()
        self.incoming.put(None)
        if not self.disposed and self.on_closed is not None:
            try:
                self.on_closed()
            except Exception:
                pass

    def _on_update(self, p):
        sid = p.get("sessionId")
        turn = self.turns.get(sid) if isinstance(sid, str) else None
        update = p.get("update") if isinstance(p.get("update"), dict) else None
        if turn is None or update is None:
            return
        kind = update.get("sessionUpdate")
        if kind == "agent_thought_chunk":
            # 对方的思考过程：显示在接下来那条回答的气泡里（用户关掉了显示时不收集）
            thought = _text_of(update.get("content"))
            if thought and model.cfg(self.k).get("ShowThinking", True):
                turn.reply_open = True
                turn.emit("thinking", thought)
        elif kind == "agent_message_chunk":
            text = _text_of(update.get("content"))
            if not text:
                return
            message_id = update.get("messageId")
            message_id = None if message_id is None else str(message_id)
            # 换了一条消息（或中间插了操作）就另起一个气泡。只有思考、还没有正文的气泡不算“上一条消息”：正文接着放进去。
            if message_id is not None and message_id != turn.reply_id and turn.reply_text:
                turn.new_bubble()
            if message_id is not None:
                turn.reply_id = message_id
            turn.reply_open = True
            turn.reply_text += text
            turn.last_text = turn.reply_text
            turn.emit("text", text)
        elif kind == "tool_call":
            call_id = "" if update.get("toolCallId") is None else str(update.get("toolCallId"))
            title = s_(update.get("title")) or s_(update.get("name")) or "执行操作"
            tool_kind = s_(update.get("kind")) or "other"
            turn.new_bubble()
            line = "🔧 " + title
            turn.tools[call_id] = {"line": line, "kind": tool_kind, "title": title, "settled": False}
            turn.emit("tool", line)
            self._apply_status(turn, call_id, update.get("status"))
        elif kind == "tool_call_update":
            call_id = "" if update.get("toolCallId") is None else str(update.get("toolCallId"))
            entry = turn.tools.get(call_id)
            if entry is None:
                return
            if isinstance(update.get("kind"), str):
                entry["kind"] = update["kind"]
            if isinstance(update.get("title"), str) and update["title"] != entry["title"]:
                entry["title"] = update["title"]
            self._apply_status(turn, call_id, update.get("status"))
        # 计划、用量等其余更新目前不显示

    @staticmethod
    def _apply_status(turn, call_id, status):
        if status == "completed":
            turn.settle(call_id, "完成", False)
        elif status == "failed":
            turn.settle(call_id, "失败", True)

    # ───────── 对方请求许可（在答请求的线程上） ─────────

    def _answer_loop(self):
        while True:
            item = self.incoming.get()
            if item is None:
                break
            mid, method, params = item
            reply = {"jsonrpc": "2.0", "id": mid}
            try:
                reply["result"] = self._on_request(method, params)
            except Exception as e:
                code = getattr(e, "acp_code", None)
                reply["error"] = {"code": code if code is not None else -32603, "message": str(e)}
            if self.pipe is not None:
                self.pipe.send(reply)

    def _on_request(self, method, p):
        """
        对方在动手前来问“可以吗”。按主体的权限设置回答：
          看文件 → 至少要有“只能查看”；改文件 → 要有修改权限（“每次先问我”时弹窗）；
          运行命令 → 要开了“允许运行命令”，且每次都弹窗；其他说不清的操作 → 一律弹窗问用户。
        用户对这个主体打开了“本机完全放开”时，改文件、运行命令和其他说不清的操作都直接允许，不弹窗。
        """
        if method != "session/request_permission":
            raise AcpError(-32601, "Method not found")
        sid = s_(p.get("sessionId"))
        tool_call = p.get("toolCall") if isinstance(p.get("toolCall"), dict) else {}
        options = [o for o in (p.get("options") or []) if isinstance(o, dict)]
        turn = self.turns.get(sid)
        if turn is None:
            return _outcome(None)       # 没有进行中的任务：按“已取消”回答
        agent = turn.agent
        call_id = "" if tool_call.get("toolCallId") is None else str(tool_call.get("toolCallId"))
        known = turn.tools.get(call_id) or {}
        kind = s_(tool_call.get("kind")) or known.get("kind") or "other"
        title = s_(tool_call.get("title")) or known.get("title") or "执行一个操作"
        cancel = turn.cancel
        level = fence.files_level(agent)
        if kind == "think":
            allow, reason = True, ""
        elif kind in ("read", "search"):
            allow, reason = level >= 1, "这个主体没有查看文件的权限"
        elif kind in ("edit", "delete", "move"):
            if level < 2:
                allow, reason = False, "这个主体没有修改文件的权限"
            elif level == 3 or confirm.all_writes(turn.ctx):
                allow, reason = True, (UNASKED if agent.get("FullLocal") else "")
            else:
                answer = confirm.ask(self.k, agent, "想" + kind_text(kind), _detail(title, kind, tool_call), offer_all=True, cancel=cancel)
                if answer == confirm.ALL:
                    confirm.set_all_writes(turn.ctx)
                allow, reason = answer != confirm.DENY, "用户拒绝了"
        elif kind == "execute":
            if not fence.commands(agent):
                allow, reason = False, "这个主体没有运行命令的权限"
            elif fence.commands_unconfirmed(agent):
                allow, reason = True, UNASKED     # 用户对它完全放开了
            else:
                answer = confirm.ask(self.k, agent, "想运行一条命令", _detail(title, kind, tool_call), offer_all=False, cancel=cancel)
                allow, reason = answer != confirm.DENY, "用户拒绝了"
        else:
            # 联网、切换模式，以及对方没说清类别的操作：不猜，直接问用户（完全放开了就不问）
            if agent.get("FullLocal"):
                allow, reason = True, UNASKED
            else:
                answer = confirm.ask(self.k, agent, "想执行一个操作", _detail(title, kind, tool_call), offer_all=False, cancel=cancel)
                allow, reason = answer != confirm.DENY, "用户拒绝了"

        # 确认框开着的时候这一轮已经结束（或被停止、换成了新的一轮）：按“已取消”回答，不把迟到的“允许”交出去
        if cancel.is_set() or self.turns.get(sid) is not turn:
            store.audit(self.k, agent, f"外部智能体请求许可：{kind_text(kind)} · {title}", "作废：这一轮已经结束")
            return _outcome(None)
        if known and not allow:
            turn.settle(call_id, f"已拒绝（{reason}）", True)
        store.audit(self.k, agent, f"外部智能体请求许可：{kind_text(kind)} · {title}",
                    ("允许（" + UNASKED + "）" if reason == UNASKED else "允许") if allow else "拒绝：" + reason)
        # 只选“这一次”的选项。“以后都允许”由对方记住且范围由对方决定，工作台不替用户做这种承诺。
        wanted, fallback = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
        option = next((o for o in options if o.get("kind") == wanted), None)
        if option is None and not allow:
            option = next((o for o in options if o.get("kind") == fallback), None)
        return _outcome(s_(option.get("optionId")) if option else None)

    # ───────── 发消息 ─────────

    def request(self, method, params):
        """发一个请求，返回等答复的 Waiter（mcp_base.Waiter：result() 拿结果，对方报错时抛 AcpError）。"""
        with self.lock:
            self.next_id += 1
            rid = self.next_id
            w = mcp_base.Waiter()
            self.pending[rid] = w
        if self.pipe is None or self.closed.is_set():
            with self.lock:
                self.pending.pop(rid, None)
            w.fail(RuntimeError("和外部智能体的连接已经断了。"))
            return w

        def written(error):
            if error is None:
                return
            with self.lock:
                got = self.pending.pop(rid, None)
            if got is not None:
                got.fail(RuntimeError("无法把消息发给外部智能体：" + str(error) + self.pipe.tail()))
        self.pipe.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}).then(written)
        return w

    def notify(self, method, params):
        """不等的通知，返回 Pending（看是不是写进去了）。"""
        return self.pipe.send({"jsonrpc": "2.0", "method": method, "params": params})

    def dispose(self):
        if self.disposed:
            return
        self.disposed = True
        if self.pipe is not None:
            self.pipe.close(2000)


def _outcome(option_id):
    return {"outcome": {"outcome": "cancelled"} if option_id is None else {"outcome": "selected", "optionId": option_id}}


def _text_of(content):
    return s_(content.get("text")) if isinstance(content, dict) and content.get("type") == "text" else ""


def _detail(title, kind, tool_call):
    """确认框里显示的内容：对方自己的说法只作参考，涉及的路径和原始参数原样完整列出。"""
    lines = ["类别：" + kind_text(kind), "对方的描述：" + title]
    locations = tool_call.get("locations")
    if isinstance(locations, list) and locations:
        lines += ["", "──── 涉及的位置 ────"] + [str(l.get("path")) for l in locations if isinstance(l, dict)]
    if "rawInput" in tool_call:
        lines += ["", "──── 它要执行的具体内容 ────", json.dumps(tool_call["rawInput"], ensure_ascii=False, indent=2)]
    lines += ["", "这个操作由外部智能体自己执行，工作台无法限制它的实际范围。"]
    return "\n".join(lines)
