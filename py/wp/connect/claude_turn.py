"""
一轮 Claude Code 对话进行中的状态（同 C# ClaudeTurn）：把它吐出来的消息变成界面上的回答、思考、操作行，并回答它的许可请求。

handle(消息) 由读消息的循环调用，**不等任何东西**：许可请求交给另一个线程一个一个地答（要弹确认框、要写回复），
否则它的输出没人读、塞满了管道，它就停下来，也不再收工作台写过去的回复，两边互相等着谁也动不了。
"""
import queue
import sys
import threading

from wp.connect import claude_permissions, tool_relay
from wp.core import model, store


def s_(v) -> str:
    return v if isinstance(v, str) else ""


class Turn:
    def __init__(self, k, agent, ctx, cwd, mcp_by_name, service, relay_entry, gone, emit, send):
        self.k = k
        self.agent = agent
        self.ctx = ctx
        self.cwd = cwd
        self.mcp = mcp_by_name              # 交给它的外部服务：名字 → 服务设置
        self.service = service              # 模型是谁家的：Claude，或套餐接口的主机名
        self.relay = relay_entry            # 工作台自带的工具通道（这一轮开着的话）
        self.gone = gone                    # 这一轮不再要结果了：开着的确认框作废
        self.emit = emit
        self.send = send
        self.lines = {}                     # 每个操作在界面上的那一行：tool_use_id → 文字
        self.settled = set()                # 已经写过结果的操作
        self.relayed = {}                   # 走工作台自带通道的操作：tool_use_id → (工具名, 参数)
        self.streamed = False
        self.streamed_thinking = False
        self.reply_open = False             # 现在有一个正在写的回答气泡
        self.retry_shown = False
        self.version = ""                   # 它启动时报告的版本号（旧版本不报告）
        self.last_text = ""
        self.auth_failed = False
        self.error_kind = ""
        self.error_text = ""
        # 用户“打断并发送”，这一段已经请它停下了：这时没做完的操作标成“被打断”，不算失败
        self.cutting = False
        self.asking = {}                    # 还没答的许可请求：request_id → 作废开关
        self.asking_lock = threading.Lock()
        self.requests = queue.Queue()
        self.answerer = None

    # ───────── 一段结束，后面还有一段 ─────────

    def next_segment(self, cut):
        """接下来的回答另起一个气泡，上一段的报错不再算数。cut：这一段是用户打断停下的，还没有结果的操作标成“被打断”。"""
        self._break()
        self.streamed = self.streamed_thinking = False
        self.retry_shown = False
        self.error_kind = self.error_text = ""
        if cut:
            for use_id in list(self.lines):
                if use_id not in self.settled:
                    self.settle(use_id, "被打断", False)

    def _break(self):
        if self.reply_open:
            self.reply_open = False
            self.emit("break", None)

    # ───────── 处理一条消息 ─────────

    def handle(self, m):
        """处理一条消息；收到最终结果时把它返回，其余情况返回 None。"""
        nested = m.get("parent_tool_use_id") is not None       # 它派出去的子任务的消息，不单独显示
        kind = s_(m.get("type"))
        if kind == "result":
            return m
        if kind == "stream_event":
            ev = m.get("event") if isinstance(m.get("event"), dict) else {}
            delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else None
            if not nested and s_(ev.get("type")) == "content_block_delta" and delta is not None:
                if s_(delta.get("type")) == "text_delta":
                    self._append(s_(delta.get("text")))
                    self.streamed = True
                elif s_(delta.get("type")) == "thinking_delta":
                    self._think(s_(delta.get("thinking")))
                    self.streamed_thinking = True
        elif kind == "assistant":
            if not nested:
                self._on_assistant(m)
        elif kind == "user":
            if not nested:
                self._on_tool_results(m)
        elif kind == "system":
            self._on_system(m)
        elif kind == "control_request":
            # 每个请求一个“作废”开关：这一轮结束了、或者它自己撤回了这个请求，就不再答
            withdrawn = threading.Event()
            if self.gone.is_set():
                withdrawn.set()
            with self.asking_lock:
                self.asking[s_(m.get("request_id"))] = withdrawn
            self.requests.put((m, withdrawn))
            if self.answerer is None:
                self.answerer = threading.Thread(target=self._answer_loop, name="claude-permissions", daemon=True)
                self.answerer.start()
        elif kind == "control_cancel_request":
            # 它不要这个请求的答复了（被打断、重试时丢掉了那次调用之类）
            with self.asking_lock:
                w = self.asking.get(s_(m.get("request_id")))
            if w is not None:
                w.set()
        return None

    def abandon_all(self):
        """这一轮结束了：还没答的许可请求全部作废。"""
        with self.asking_lock:
            items = list(self.asking.values())
        for w in items:
            w.set()

    def _answer_loop(self):
        """一次只答一个（确认框不叠着弹、“本轮都允许”照样对后面的请求生效）；回复按请求编号对应，先后不要紧。"""
        while True:
            try:
                m, withdrawn = self.requests.get(timeout=1.0)
            except queue.Empty:
                if self.gone.is_set():
                    break
                continue
            try:
                claude_permissions.on_control(self, m, withdrawn)
            except Exception as ex:
                if not withdrawn.is_set():
                    self.emit("status", "（工作台没能回答 Claude Code 的许可请求：" + str(ex)[:200] + "）")
                    self.k.report(sys.exc_info(), "回答 Claude Code 的许可请求")
            finally:
                with self.asking_lock:
                    self.asking.pop(s_(m.get("request_id")), None)

    # ───────── 回答、思考 ─────────

    def _append(self, text):
        if not text:
            return
        self.reply_open = True
        self.emit("text", text)

    def _think(self, text):
        """思考过程：放在接下来那条回答的气泡里。用户没开“显示思考过程”时不收集。"""
        if not text or not model.cfg(self.k).get("ShowThinking", True):
            return
        self.reply_open = True
        self.emit("thinking", text)

    def _on_assistant(self, m):
        message = m.get("message") if isinstance(m.get("message"), dict) else {}
        blocks = [b for b in (message.get("content") or []) if isinstance(b, dict)]
        # 出错时它会用一条“假的回复”来报错（比如没登录）。不当成回答显示，留给调用方统一报错。
        error = s_(m.get("error"))
        if error:
            self.error_kind = error
            self.error_text = "\n".join(s_(b.get("text")) for b in blocks if s_(b.get("type")) == "text")
            if error == "authentication_failed":
                self.auth_failed = True
            return
        for block in blocks:
            t = s_(block.get("type"))
            if t == "thinking":
                # 前面已经一段一段收到过就不重复；没收到过就整块补上。不结束当前气泡：紧跟着的回答要和它放在一起。
                if not self.streamed_thinking:
                    self._think(s_(block.get("thinking")))
                self.streamed_thinking = False
            elif t == "text":
                text = s_(block.get("text"))
                if not self.streamed:
                    self._append(text)          # 没收到逐字的输出时，整段补上
                if text.strip():
                    self.last_text = text
                self._break()
                self.streamed = False
            elif t == "tool_use":
                name = s_(block.get("name"))
                tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                what = claude_permissions.describe(self, name, tool_input)
                use_id = s_(block.get("id"))
                self._break()
                line = "🔧 " + what
                self.lines[use_id] = line
                self.emit("tool", line)
                if name.startswith(tool_relay.TOOL_PREFIX):
                    self.relayed[use_id] = (name[len(tool_relay.TOOL_PREFIX):], tool_input)
                self.streamed = False

    def settle(self, use_id, result, is_error, audit=None):
        """给某个操作那一行写上结果（只写一次）。audit：要记进 audit.log 的结果（None 不记）。"""
        if use_id not in self.lines or use_id in self.settled:
            return False
        self.settled.add(use_id)
        line = self.lines[use_id]
        full = line + "  →  " + result
        self.emit("tool_result", {"id": use_id, "tool": line, "line": full, "result": result, "is_error": bool(is_error)})
        if audit is not None:
            store.audit(self.k, self.agent, "Claude Code：" + full[2:].strip(), audit)
        return True

    def _on_tool_results(self, m):
        message = m.get("message") if isinstance(m.get("message"), dict) else {}
        blocks = message.get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict) or s_(block.get("type")) != "tool_result":
                continue
            use_id = s_(block.get("tool_use_id"))
            if use_id not in self.lines or use_id in self.settled:
                continue
            # 工作台自己执行的操作（团队、服务器、面板工具）：结果是什么工作台最清楚，直接写上；记录在执行时已经记过
            own = self.relayed.get(use_id)
            if own is not None and self.relay is not None:
                done = tool_relay.take(self.k, self.relay, own[0], own[1])
                if done is not None:
                    brief, failed = done
                    cut = failed and self.cutting
                    self.settle(use_id, "被打断" if cut else brief, failed and not cut)
                    continue
            if block.get("is_error") is not True:
                self.settle(use_id, "完成", False, "完成")
                continue
            content = block.get("content")
            detail = " ".join(s_(p.get("text")) for p in content if isinstance(p, dict)) if isinstance(content, list) else s_(content)
            # 用户“打断”时它正做着的操作：是用户叫停的，不是失败
            if self.cutting:
                self.settle(use_id, "被打断", False, "被打断")
                continue
            why = ("已拒绝（密钥类文件或工作台自己的文件，不允许读写）" if "denied by your permission settings" in detail
                   else "已拒绝（在工作目录之外）" if "--restricted" in detail else "没有成功")
            self.settle(use_id, why, True, "失败/拒绝")

    def _on_system(self, m):
        sub = s_(m.get("subtype"))
        if sub == "init":
            self.version = s_(m.get("claude_code_version"))
        elif sub == "permission_denied":
            # 它自己按启动参数里的规则拒绝的（没有来问工作台）
            use_id = s_(m.get("tool_use_id"))
            reason = s_(m.get("decision_reason")) + " " + s_(m.get("message"))
            self.settle(use_id, "已拒绝（在工作目录之外）" if "--restricted" in reason else "已拒绝（权限规则不允许）", True, "拒绝")
        elif sub == "compact_boundary":
            # 它自己的上下文快满了，把前面的内容压缩成了摘要（auto：自动的；manual：有人让它压缩的）
            meta = m.get("compact_metadata") if isinstance(m.get("compact_metadata"), dict) else {}
            before = meta.get("pre_tokens")
            size = f"（压缩前约 {before / 10000:.1f} 万 tokens）" if isinstance(before, (int, float)) and before > 0 else ""
            self.emit("status", f"（Claude Code 的上下文到了该压缩的大小，它自己把前面的内容压缩成了摘要{size}，接着往下做。"
                                "以后每一步带的上下文小多了；很早以前的细节它可能只记得个大概。）")
        elif sub == "api_retry":
            attempt = m.get("attempt")
            self.emit("status", f"（{self.service} 的服务暂时没有回应，正在重试，第 {attempt if attempt is not None else ''} 次…）")
