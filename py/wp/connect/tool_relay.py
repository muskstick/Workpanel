"""
让 Claude Code 这类“自己带工具”的外部智能体，也能用上工作台自己的工具（团队、服务器、面板工具），同 C# ToolRelay。

外部智能体只会通过 MCP 找工具，而且是自己启动一个程序、用标准输入输出和它说话。所以：
 - 这一轮对话开始时，告诉它“工具在这个程序里”：就是工作台自己（python main.py --tool-relay，见 relay_client）；
 - 那个被启动的小进程什么都不懂、也不读任何设置，只把话原样经一条命名管道传给正开着的工作台；
 - 真正干活的是正开着的工作台：每一次调用都走和别的 AI 完全一样的闸门（wp.agents.tools.execute）——权限、确认框、备份、记录一样不少。

管道：每一轮一条（\\\\.\\pipe\\workpanel-tools-进程号-随机），只有本机当前用户能打开（Windows 命名管道默认的权限），
两头还要用这一轮的随机口令互相验证（multiprocessing 的 HMAC 握手，口令本身不在管道里传）。这一轮结束，管道关掉、口令作废。
口令只对应“这个主体本来就有的权限”，拿到它也多不出任何权限。不走网络，所以不经过任何代理。

外部智能体（ACP，比如 Grok Build、DSH）在开会话时就把 MCP 服务启动好、整个会话一直用同一个，所以给它的口子按会话开（lasting），
每一段对话开始时 bind（这一段的 RunContext 和它的“不要结果了”开关），结束时 unbind；两段之间来的调用一律不做。

正在开着的口子放在 k.runtime["tool_relay"]["sessions"]（口令 → Session）。
"""
import json
import os
import secrets
import sys
import threading
import time
from collections import deque
from concurrent.futures import CancelledError
from multiprocessing import connection as mpc
from pathlib import Path

SWITCH = "--tool-relay"
SERVER_NAME = "workpanel"
TOOL_PREFIX = "mcp__" + SERVER_NAME + "__"
PIPE_VAR, TOKEN_VAR = "WORKPANEL_RELAY_PIPE", "WORKPANEL_RELAY_TOKEN"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAIN_PY = Path(__file__).resolve().parents[2] / "main.py"
# 碰用户文件的工具不走这里——那些由 Claude Code 自己的工具在工作目录里做
FILE_TOOLS = {"list_files", "read_file", "search_text", "write_file", "edit_file", "run_command"}
PARALLEL = {"delegate_task", "send_back", "ask_peer"}      # 几件互不相干的事交给几位下级、同时找几个人商量，可以同时进行


def content_of(outcome):
    """
    一次调用的结果 → MCP 的 content：文字一块；结果带图片（下级汇报里附的图）时，每张图一块
    {"type": "image", "data": base64, "mimeType"}——Claude Code 会把它们交给模型看。
    """
    blocks = [{"type": "text", "text": outcome.get("text") or ""}]
    if outcome.get("images"):
        from wp.agents import attachments as attaching
        for p in attaching.parts(outcome["images"]):
            if p.get("type") == "image":
                blocks.append({"type": "image", "data": p["data"], "mimeType": p.get("media_type") or "image/png"})
    return blocks


def listing(defs):
    """
    tools/list 的回答。能同时进行的几个（PARALLEL：派活、打回、找人商量）标上 readOnlyHint——
    Claude Code 只会同时执行标了它的外接工具（它的规矩：isConcurrencySafe = annotations.readOnlyHint），
    不标的话，模型在一条消息里交出的几件事也会一件做完才开始下一件。
    这几个工具真正的把关都在工作台里（只能派给直接下级、对方正忙就不派、该问用户的照样问，见 tools.execute），
    这个标记只影响 Claude Code 排不排队。
    """
    out = []
    for d in defs:
        t = {"name": d["name"], "description": d.get("description") or "",
             "inputSchema": d.get("parameters") or {"type": "object", "properties": {}}}
        if d["name"] in PARALLEL:
            t["annotations"] = {"readOnlyHint": True}
        out.append(t)
    return out


def _rt(k):
    return k.runtime.setdefault("tool_relay", {"sessions": {}, "lock": threading.Lock()})


def _tools():
    try:
        from wp.agents import tools
        return tools
    except ModuleNotFoundError as e:
        if e.name in ("wp.agents", "wp.agents.tools"):
            return None
        raise


def tools_for(k, agent, ctx=None):
    """这个主体有哪些工具要通过这条通道交给外部智能体：团队、分配给它的服务器、（用户允许时）面板内容。"""
    tools = _tools()
    if tools is None:
        return []
    fn = getattr(tools, "relay_definitions", None)
    if fn is not None:
        return list(fn(k, agent, ctx) or [])
    defs = tools.definitions(k, agent, ctx) or []
    return [d for d in defs if d.get("name") not in FILE_TOOLS and not str(d.get("name") or "").startswith("mcp__")]


def describe(k, name, args):
    """把一次调用翻译成一句人话（由工具那一块负责；没有时退回“调用 名字”）。"""
    tools = _tools()
    fn = getattr(tools, "describe", None) if tools is not None else None
    if fn is not None:
        for call in ((k, name, args), (name, args)):
            try:
                text = fn(*call)
                if text:
                    return str(text)
            except TypeError:
                continue
            except Exception:
                break
    return f"调用 {name}"


# ───────────────────────── 一轮对话期间开着的口子 ─────────────────────────

class Session:
    def __init__(self, k, agent, ctx, token, pipe_name, listener, gone):
        self.k = k
        self.agent = agent
        self.ctx = ctx
        self.token = token
        self.pipe_name = pipe_name
        self.listener = listener
        self.gone = gone                        # 这一轮不再要结果了（结束、被停止、Claude Code 退出）
        self.one_at_a_time = threading.Lock()   # 一次只做一件，确认框不会叠在一起弹
        self.gate = threading.Lock()
        self.briefs = {}                        # “工具 + 参数” → 一句话结果的队列，等对话里那一行来取
        self.calling = {}                       # 正在执行的，按开始的先后
        self.connections = []
        self.writers = {}                       # 连接 → 它的写锁（主动发“工具清单变了”时用）
        self.lasting = False                    # 外部智能体（ACP）的：整个会话一个口子，每一段对话 bind 一次
        self.step = None                        # lasting 时这一段的“不要结果了”开关；两段之间是 None
        self.listed = None                      # 对方上次取到的工具清单（名字），只在它真来取时更新
        self.notified = None                    # 上次通知它“清单变了”时的清单（同样的变化不重复通知）

    @staticmethod
    def key(tool, args):
        return tool + "\n" + json.dumps(args or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def begin(self, tool, args):
        """开始执行一次调用，返回它的票。之后一定要拿这张票调一次 remember。"""
        ticket = {"orphan": False}
        with self.gate:
            self.calling.setdefault(self.key(tool, args), []).append(ticket)
        return ticket

    def remember(self, ticket, tool, args, outcome):
        key = self.key(tool, args)
        with self.gate:
            lst = self.calling.get(key)
            if lst is not None and ticket in lst:
                lst.remove(ticket)
                if not lst:
                    del self.calling[key]
            if ticket["orphan"]:
                return          # 对方已经放弃了这一次：结果丢掉，免得安到下一次同样的调用头上
            self.briefs.setdefault(key, deque()).append((outcome["brief"], outcome["is_error"]))

    def take(self, tool, args):
        """某次调用的一句话结果 (brief, failed)；没有就返回 None，并把还在执行的最早那一次标成“对方已放弃”。"""
        key = self.key(tool, args)
        with self.gate:
            q = self.briefs.get(key)
            if q:
                return q.popleft()
            for ticket in self.calling.get(key, []):
                if not ticket["orphan"]:
                    ticket["orphan"] = True
                    break
            return None

    def current(self):
        """(这一轮的 RunContext, 这一段的开关)。lasting 时两段之间是 (None, None)。"""
        with self.gate:
            return self.ctx, self.step

    def bind(self, ctx, step):
        """外部智能体（ACP）的一段对话开始：之后来的调用都算在这一段里（权限、确认框、停止都跟着它）。"""
        with self.gate:
            self.ctx, self.step = ctx, step
        self.refresh_list()

    def unbind(self, step):
        """这一段结束了：之后来的调用不做；没人来取的一句话结果也丢掉（口子要开很久，别越攒越多）。"""
        with self.gate:
            if self.step is step:
                self.ctx, self.step = None, None
                self.briefs.clear()

    def busy(self):
        """还有调用正在执行吗。"""
        with self.gate:
            return any(self.calling.values())

    def offered(self):
        """现在交给它的工具的名字。"""
        return [d.get("name") for d in tools_for(self.k, self.agent, self.current()[0])] if self.alive() else []

    def up_to_date(self, wait=0.0):
        """对方手里的工具清单是不是最新的（还没取过也算：到时取的就是新的）。不是的话最多等 wait 秒，看它听到通知后会不会重新取。"""
        end = time.monotonic() + wait
        while True:
            listed = self.listed
            if listed is None or listed == self.offered():
                return True
            if time.monotonic() >= end or self.gone.is_set():
                return False
            time.sleep(0.05)

    def refresh_list(self):
        """工具清单变了（比如用户刚给它分了服务器、开了面板权限）：告诉对方重新取一次（MCP 的 list_changed）。"""
        if self.listed is None:
            return                              # 对方还没取过，到时候取的就是新的
        names = self.offered()
        if names == self.listed or names == self.notified:
            return
        self.notified = names
        data = json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}).encode("utf-8")
        for conn, lock in list(self.writers.items()):
            with lock:
                try:
                    conn.send_bytes(data)
                except Exception:
                    pass

    def alive(self):
        return not self.gone.is_set() and _rt(self.k)["sessions"].get(self.token) is self

    def close(self):
        self.gone.set()
        try:
            self.listener.close()
        except Exception:
            pass
        # 等在 accept 上的那个线程：连一下把它叫醒（它看到已经关了就退出）。在另一个线程上连，不让调用的人等
        def wake():
            try:
                c = mpc.Client(self.pipe_name, family="AF_PIPE")
                c.close()
            except Exception:
                pass
        threading.Thread(target=wake, name="tool-relay-wake", daemon=True).start()
        for c in list(self.connections):
            try:
                c.close()
            except Exception:
                pass


def open_session(k, agent, ctx, gone=None, lasting=False):
    """
    为这一轮对话开一个口子，返回写进 Claude Code 的 MCP 设置里的那一项：
        {"command": python, "args": [main.py, "--tool-relay"], "env": {管道名, 口令}, "token": 口令}
    （写进设置时只用 command / args / env。）用完（这一轮结束）一定要 close_session，口令随之作废。
    gone：另一个“这一轮不要结果了”的信号（比如 Claude Code 退出），和这一轮被停止合在一起。
    lasting：给外部智能体（ACP）的整个会话开（ctx 传 None）：每一段对话用 Session.bind / unbind，会话没了再 close_session。
    """
    token = secrets.token_hex(24)
    name = rf"\\.\pipe\workpanel-tools-{os.getpid()}-{secrets.token_hex(8)}"
    listener = mpc.Listener(address=name, family="AF_PIPE")
    session_gone = threading.Event()
    session = Session(k, agent, ctx, token, name, listener, session_gone)
    session.lasting = bool(lasting)
    rt = _rt(k)
    with rt["lock"]:
        rt["sessions"][token] = session
    threading.Thread(target=_accept_loop, args=(session,), name="tool-relay-accept", daemon=True).start()
    # 这一轮被停止、或者外面说不要了：口子跟着作废
    parent_cancel = getattr(ctx, "cancel", None) if ctx is not None else None
    links = [e for e in (parent_cancel, gone) if e is not None]
    if links:
        def watch():
            while not session_gone.is_set():
                if any(e.is_set() for e in links):
                    session_gone.set()
                    break
                session_gone.wait(0.2)
        threading.Thread(target=watch, name="tool-relay-watch", daemon=True).start()
    return {"command": sys.executable, "args": [str(MAIN_PY), SWITCH], "env": {PIPE_VAR: name, TOKEN_VAR: token},
            "token": token}


def _token_of(entry_or_token):
    if isinstance(entry_or_token, dict):
        return entry_or_token.get("token") or (entry_or_token.get("env") or {}).get(TOKEN_VAR)
    return entry_or_token


def session_of(k, entry_or_token):
    return _rt(k)["sessions"].get(_token_of(entry_or_token))


def close_session(k, entry_or_token):
    rt = _rt(k)
    with rt["lock"]:
        session = rt["sessions"].pop(_token_of(entry_or_token), None)
    if session is not None:
        session.close()


def take(k, entry_or_token, tool, args):
    """某次经通道执行的调用的一句话结果 (brief, failed)，给对话里那一行用；没有返回 None。"""
    session = session_of(k, entry_or_token)
    return session.take(tool, args) if session is not None else None


def stop(k):
    """工作台要关了：所有口子作废。"""
    rt = _rt(k)
    with rt["lock"]:
        sessions = list(rt["sessions"].values())
        rt["sessions"].clear()
    for s in sessions:
        s.close()


# ───────────────────────── 管道那一头来的话 ─────────────────────────

def _accept_loop(session):
    while not session.gone.is_set():
        try:
            conn = session.listener.accept()
        except Exception:
            if session.gone.is_set():
                break
            time.sleep(0.05)
            continue
        if session.gone.is_set():
            try:
                conn.close()
            except Exception:
                pass
            break
        threading.Thread(target=_serve, args=(session, conn), name="tool-relay-conn", daemon=True).start()


def _serve(session, conn):
    """一条连接：先互相验证口令（十秒内不完成就挂断），之后各问各答，一个耗时的调用不挡住别的。"""
    key = session.token.encode("ascii")
    authed = threading.Event()

    def hang_up_if_silent():
        if not authed.wait(10):
            try:
                conn.close()
            except Exception:
                pass
    threading.Thread(target=hang_up_if_silent, daemon=True).start()
    try:
        mpc.deliver_challenge(conn, key)
        mpc.answer_challenge(conn, key)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        return
    authed.set()
    if not session.alive():
        conn.close()
        return
    session.connections.append(conn)
    write_lock = threading.Lock()
    session.writers[conn] = write_lock
    conn_gone = threading.Event()        # 这根管道断了：正在等的调用一律作废
    calls = {}

    def answer(message):
        try:
            reply = _handle(session, message, conn_gone, calls)
        except Exception:
            reply = None
        if reply is None:
            return
        data = json.dumps(reply, ensure_ascii=False).encode("utf-8")
        with write_lock:
            try:
                conn.send_bytes(data)
            except Exception:
                pass

    try:
        while not session.gone.is_set():
            data = conn.recv_bytes()
            try:
                message = json.loads(data.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(message, dict):
                threading.Thread(target=answer, args=(message,), name="tool-relay-call", daemon=True).start()
    except Exception:
        pass
    finally:
        conn_gone.set()
        for ev in list(calls.values()):
            ev.set()
        try:
            conn.close()
        except Exception:
            pass
        if conn in session.connections:
            session.connections.remove(conn)
        session.writers.pop(conn, None)


def _outcome(result):
    """工具那一块交回来的结果 → {"text", "is_error", "brief"}（它可以交回一段文字、一个 dict，或带 text/is_error/brief 的对象）。"""
    if isinstance(result, dict):
        text = str(result.get("text") or result.get("Text") or "")
        is_error = bool(result.get("is_error") or result.get("IsError"))
        brief = str(result.get("brief") or result.get("Brief") or ("没有成功" if is_error else "完成"))
        out = {"text": text, "is_error": is_error, "brief": brief}
        if isinstance(result.get("images"), list) and result["images"]:
            out["images"] = result["images"]          # 下级汇报里附的图片：见 content_of
        return out
    if result is not None and not isinstance(result, str) and hasattr(result, "text"):
        is_error = bool(getattr(result, "is_error", False))
        return {"text": str(result.text), "is_error": is_error,
                "brief": str(getattr(result, "brief", "") or ("没有成功" if is_error else "完成"))}
    return {"text": "" if result is None else str(result), "is_error": False, "brief": "完成"}


def _fail(text, brief):
    return {"text": text, "is_error": True, "brief": brief}


def _handle(session, message, conn_gone, calls):
    mid = message.get("id")
    method = message.get("method") if isinstance(message.get("method"), str) else ""
    if mid is None:
        # 通知，不用回。对方说某次调用不要了（比如等太久放弃了）：那次调用作废
        if method == "notifications/cancelled":
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            ev = calls.pop(json.dumps(params.get("requestId")), None)
            if ev is not None:
                ev.reason = params.get("reason") if isinstance(params.get("reason"), str) else ""
                ev.set()
        return None

    def result(value):
        return {"jsonrpc": "2.0", "id": mid, "result": value}

    def error(code, text):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    try:
        if method == "initialize":
            wanted = params.get("protocolVersion")
            return result({"protocolVersion": wanted if wanted in VERSIONS else VERSIONS[0],
                           "capabilities": {"tools": {"listChanged": True}},
                           "serverInfo": {"name": SERVER_NAME, "title": "Workpanel", "version": "1.0.0"}})
        if method == "ping":
            return result({})
        if method == "tools/list":
            defs = tools_for(session.k, session.agent, session.current()[0]) if session.alive() else []
            session.listed = [d.get("name") for d in defs]
            return result({"tools": listing(defs)})
        if method == "tools/call":
            name = params.get("name") if isinstance(params.get("name"), str) else ""
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            key = json.dumps(mid)
            call_cancel = threading.Event()
            calls[key] = call_cancel
            ticket = session.begin(name, args)
            ctx, step = session.current()       # 这次调用算在哪一段里（外部智能体的口子两段之间是空的）
            alone = name not in PARALLEL
            got_lock = False
            try:
                if alone:
                    while not session.one_at_a_time.acquire(timeout=0.2):
                        if call_cancel.is_set() or conn_gone.is_set() or session.gone.is_set():
                            break
                    else:
                        got_lock = True
                if session.lasting and step is None:
                    outcome = _fail("现在没有正在进行的对话（上一段已经结束或被停止），这次请求没有执行。", "这一段已经结束")
                elif alone and not got_lock:
                    outcome = _fail("这次请求已经作废：发起它的那一轮对话已经结束或被停止，什么都没有做。", "已作废（这一轮已结束）")
                else:
                    outcome = _execute(session, name, args, call_cancel, conn_gone, ctx, step)
            except Exception as ex:
                session.remember(ticket, name, args, _fail("工作台执行时出错：" + str(ex), "出错"))     # 和 begin 配对
                raise
            finally:
                if got_lock:
                    session.one_at_a_time.release()
                calls.pop(key, None)
            session.remember(ticket, name, args, outcome)
            return result({"content": content_of(outcome), "isError": outcome["is_error"]})
        return error(-32601, "Method not found")
    except Exception as ex:
        return error(-32603, str(ex))


def timed_out(reason) -> bool:
    """对方放弃这次调用的原因是“等太久了”（MCP 的超时是 -32001 Request timed out）。用户打断时原因是别的。"""
    r = (reason or "").lower()
    return "timed out" in r or "timeout" in r or "-32001" in r


def waited_text(seconds) -> str:
    if seconds >= 3600:
        span = f"{seconds / 3600:.1f}".rstrip("0").rstrip(".") + " 小时"
    else:
        span = f"{max(1, round(seconds / 60))} 分钟"
    return f"交代这件事的上级那边等了 {span}，超过了它自己的等待时限，不再等这件事的结果（不是用户打断的）"


class _CallCtx:
    """一次调用自己的 RunContext：停止开关是这次调用的（这一轮没了或者对方放弃了就停），别的都照这一轮的。"""

    def __init__(self, parent, cancel):
        self._parent = parent
        self.cancel = cancel

    def __getattr__(self, name):
        if self._parent is None:
            raise AttributeError(name)
        return getattr(self._parent, name)


def _execute(session, name, args, call_cancel, conn_gone, ctx=None, step=None):
    """真正执行：走和别的 AI 完全一样的闸门（权限、确认框、备份、记录）。ctx、step：这次调用算在哪一轮、哪一段里。"""
    if not session.alive() or call_cancel.is_set() or (step is not None and step.is_set()):
        return _fail("这一轮对话已经结束或被停止了，没有执行。", "这一轮已经结束")
    # 这条通道只交出去 tools_for 里的工具；别的名字一律不认
    if all(d.get("name") != name for d in tools_for(session.k, session.agent, ctx)):
        return _fail(f"没有授权使用 {name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "未授权")
    tools = _tools()
    # 这次调用自己的“还要不要结果”：这一轮没了、管道断了、对方放弃了，它就取消——确认框作废，交下去的下级任务也跟着停。
    # 引擎的 RunContext 有 step()（同一轮里的一步：自己的停止开关挂在这一轮下面，“本轮都允许”、派活记录照旧共用）就用它
    parent = ctx
    make_step = getattr(parent, "step", None) if parent is not None else None
    call_ctx = make_step() if make_step is not None else _CallCtx(parent, threading.Event())
    cancel = call_ctx.cancel
    finished = threading.Event()
    started = time.monotonic()

    def watch():
        while not finished.is_set():
            if session.gone.is_set() or call_cancel.is_set() or conn_gone.is_set() or (step is not None and step.is_set()):
                if call_cancel.is_set() and not session.gone.is_set() and timed_out(getattr(call_cancel, "reason", "")):
                    cancel.why = waited_text(time.monotonic() - started)     # 下级停下时记的原因（见 runner）
                cancel.set()
                break
            finished.wait(0.2)
    threading.Thread(target=watch, name="tool-relay-call-watch", daemon=True).start()
    try:
        full = getattr(tools, "execute_full", None)
        if full is not None:
            return _outcome(full(session.k, session.agent, name, args, call_ctx))
        return _outcome(tools.execute(session.k, session.agent, name, args, call_ctx))
    except CancelledError:
        return _fail("用户停止了这一轮，操作没有完成。", "已停止")
    except Exception as e:
        if getattr(e, "stopped", False) or cancel.is_set():
            return _fail("用户停止了这一轮，操作没有完成。", "已停止")
        raise
    finally:
        finished.set()
        close = getattr(call_ctx, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                pass
