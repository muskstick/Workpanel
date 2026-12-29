# A tiny ACP (Agent Client Protocol v1) agent over stdio, used only by tools\uitest.ps1 and py/tests/test_external.py.
# It stands in for an external agent such as `dsh --profile acp` or `grok agent stdio`.
# Like a real agent it starts the MCP server called "workpanel" that the client hands over in session/new
# (the app's tool relay) and can call its tools: ACP-TOOLS, ACP-RELAY <tool> <json args>, ACP-RELAY-NOASK <tool> <json args>.
# MOCK_ACP_AUTH="id=ok;id2=fail" makes it advertise those login methods, in that order; ACP-AUTHLOG says which were tried.
# MOCK_ACP_DEFAULT_AUTH names the method it says it would use (_meta.defaultAuthMethodId, as Grok Build does).
# MOCK_ACP_DEAF=1: like Grok Build 2.0.31 it ignores "tools changed" and reports app tools the way Grok does
# (title use_tool, then workpanel__<tool>, raw input {"tool_name", "tool_input"}); otherwise it lists them again at once.
import json, os, queue, subprocess, sys, threading, time

# Input is read on a thread of its own, so a slow task can notice a session/cancel while it works.
incoming = queue.Queue()
backlog = []


def pump():
    for line in sys.stdin:
        line = line.strip()
        if line:
            incoming.put(json.loads(line))
    incoming.put(None)


threading.Thread(target=pump, daemon=True).start()


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def read(timeout=None):
    """The next message; None when nothing came within the timeout. Exits when the input closes."""
    try:
        msg = incoming.get(timeout=timeout)
    except queue.Empty:
        return None
    if msg is None:
        sys.exit(0)
    return msg


sessions = {}
closed = []
counter = 0
ask_id = 9000
AUTH = [part.split("=", 1) for part in os.environ.get("MOCK_ACP_AUTH", "").split(";") if "=" in part]
DEFAULT_AUTH = os.environ.get("MOCK_ACP_DEFAULT_AUTH") or None
DEAF = os.environ.get("MOCK_ACP_DEAF") == "1"
auth_log = []


class Relay:
    """The MCP server named "workpanel" from session/new, started and spoken to over stdio like a real agent would."""

    def __init__(self, server):
        env = dict(os.environ)
        env.update({e["name"]: e["value"] for e in server.get("env") or []})
        self.proc = subprocess.Popen([server["command"]] + list(server.get("args") or []), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.replies = queue.Queue()
        self.changed = False
        self.next = 0
        self.lock = threading.Lock()
        threading.Thread(target=self.read, daemon=True).start()
        self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "mock-acp"}})
        self.write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.listed = self.tools()                      # like real agents, it fetches the tool list when it starts

    def read(self):
        for line in self.proc.stdout:
            if not line.strip():
                continue
            msg = json.loads(line.decode("utf-8"))
            if msg.get("method") == "notifications/tools/list_changed":
                self.changed = True
                if not DEAF:
                    threading.Thread(target=self.tools, daemon=True).start()     # a well-behaved client lists them again
            elif "id" in msg:
                self.replies.put(msg)

    def write(self, msg):
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def call(self, method, params):
        with self.lock:
            self.next += 1
            mine = self.next
            self.write({"jsonrpc": "2.0", "id": mine, "method": method, "params": params})
        while True:
            msg = self.replies.get(timeout=60)
            if msg.get("id") == mine:
                return msg
            self.replies.put(msg)
            time.sleep(0.01)

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(5)
        except Exception:
            self.proc.kill()

    def tools(self):
        return [t["name"] for t in self.call("tools/list", {})["result"]["tools"]]


def update(sid, body):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": body}})


def say(sid, text, mid):
    half = max(1, len(text) // 2)
    for piece in (text[:half], text[half:]):
        if piece:
            update(sid, {"sessionUpdate": "agent_message_chunk", "messageId": mid,
                         "content": {"type": "text", "text": piece}})


def ask_permission(sid, call_id, title, kind, cwd, raw=None, settle=True, report=True):
    """Reports a pending tool call, asks the client, returns True if it was allowed."""
    global ask_id
    ask_id += 1
    tool = {"toolCallId": call_id, "title": title, "kind": kind, "status": "pending",
            "locations": [{"path": cwd + "\\notes.txt"}], "rawInput": raw if raw is not None else {"what": title}}
    if report:
        update(sid, dict(tool, sessionUpdate="tool_call"))
    send({"jsonrpc": "2.0", "id": ask_id, "method": "session/request_permission", "params": {
        "sessionId": sid, "toolCall": tool, "options": [
            {"optionId": "always", "name": "Always allow", "kind": "allow_always"},
            {"optionId": "yes", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "no", "name": "Reject", "kind": "reject_once"}]}})
    while True:
        msg = read()
        if msg.get("id") == ask_id and "method" not in msg:
            outcome = (msg.get("result") or {}).get("outcome") or {}
            allowed = outcome.get("outcome") == "selected" and outcome.get("optionId") == "yes"
            if settle or not allowed:
                update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                             "status": "completed" if allowed else "failed"})
            return allowed


def relay_call(sid, s, text, ask):
    """ACP-RELAY <tool> <json args>: call one of the app's tools through its relay, the way a real agent would."""
    rest = text.split(" ", 2)
    name = rest[1] if len(rest) > 1 else ""
    args = json.loads(rest[2]) if len(rest) > 2 and rest[2].strip() else {}
    relay = s.get("relay")
    if relay is None:
        return "RELAY-MISSING"
    call = "t-relay-%d" % s["turns"]
    title = "mcp__workpanel__" + name
    if DEAF:
        # the way Grok Build reports a call through its CallMcpTool
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": call, "title": "use_tool", "status": "pending",
                     "rawInput": {"tool_name": "workpanel__" + name, "tool_input": args}})
        title, args_shown = "workpanel__" + name, {"variant": "MCPTool", "tool_name": "workpanel__" + name, "tool_input": args}
        update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call, "title": title, "kind": "other", "rawInput": args_shown})
        if ask and not ask_permission(sid, call, title, "other", s["cwd"], raw=args_shown, settle=False, report=False):
            return "RELAY-REJECTED"
    elif ask:
        if not ask_permission(sid, call, title, "other", s["cwd"], raw=args, settle=False):
            return "RELAY-REJECTED"
    else:
        update(sid, {"sessionUpdate": "tool_call", "toolCallId": call, "title": title, "kind": "other",
                     "status": "in_progress", "rawInput": args})
    reply = relay.call("tools/call", {"name": name, "arguments": args})
    result = reply.get("result") or {}
    failed = bool(result.get("isError")) or "error" in reply
    update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call, "status": "failed" if failed else "completed"})
    body = "".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text")
    return ("RELAY-FAILED " if failed else "RELAY-RESULT ") + body


while True:
    msg = backlog.pop(0) if backlog else read()
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:
        continue                                        # a notification (e.g. a late session/cancel)

    def ok(result):
        send({"jsonrpc": "2.0", "id": mid, "result": result})

    if method == "initialize":
        ok({"protocolVersion": 1,
            "agentCapabilities": {"sessionCapabilities": {"resume": {}, "close": {}},
                                  "mcpCapabilities": {"http": True}},
            "agentInfo": {"name": "mock-dsh", "title": "Mock DSH", "version": "0.0.1"},
            "authMethods": [{"id": a, "name": "Login " + a} for a, _ in AUTH],
            "_meta": {"defaultAuthMethodId": DEFAULT_AUTH}})
    elif method in ("session/new", "session/resume"):
        if method == "session/new":
            counter += 1
            sid = "sess-%d" % counter
        else:
            sid = params["sessionId"]
        old = sessions.get(params.get("sessionId") or "")
        if old and old.get("relay"):
            old["relay"].close()
        servers = params.get("mcpServers") or []
        relay = next((Relay(x) for x in servers if x.get("name") == "workpanel" and x.get("command")), None)
        sessions[sid] = {"cwd": params.get("cwd"), "mcp": len(servers), "resumed": method == "session/resume", "turns": 0,
                         "relay": relay}
        ok({"sessionId": sid} if method == "session/new" else {})
    elif method == "session/prompt":
        sid = params["sessionId"]
        s = sessions[sid]
        s["turns"] += 1
        text = "".join(b.get("text", "") for b in params.get("prompt", []) if b.get("type") == "text")
        stop = "end_turn"
        if "ACP-EDIT" in text:
            allowed = ask_permission(sid, "t-edit-%d" % s["turns"], "Edit notes.txt", "edit", s["cwd"])
            if not allowed and DEAF:
                stop = "cancelled"          # Grok Build ends the turn when a request is turned down
            else:
                say(sid, "EDIT-ALLOWED" if allowed else "EDIT-REJECTED", "m%d" % s["turns"])
        elif "ACP-EXEC" in text:
            allowed = ask_permission(sid, "t-exec-%d" % s["turns"], "Run: del /s *", "execute", s["cwd"])
            say(sid, "EXEC-ALLOWED" if allowed else "EXEC-REJECTED", "m%d" % s["turns"])
        elif "THINK-ALOUD" in text:
            # the agent's reasoning, in two chunks, then its answer: the app shows the reasoning with that answer
            for piece in ("SHOW-THIS-", "THOUGHT-ACP"):
                update(sid, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": piece}})
            say(sid, "ACP-ANSWER after thinking", "m%d" % s["turns"])
        elif "ACP-SLOW" in text:
            # works for up to 20 s; a session/cancel from the client stops it, as the protocol says
            call = "t-slow-%d" % s["turns"]
            update(sid, {"sessionUpdate": "tool_call", "toolCallId": call, "title": "Working slowly",
                         "kind": "read", "status": "in_progress"})
            deadline = time.time() + 20
            cancelled = False
            while time.time() < deadline:
                other = read(max(0.05, deadline - time.time()))
                if other is None:
                    continue
                if other.get("method") == "session/cancel":
                    cancelled = True
                    break
                backlog.append(other)
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call,
                         "status": "failed" if cancelled else "completed"})
            if cancelled:
                stop = "cancelled"
            else:
                say(sid, "ACP-SLOW-FINISHED", "m%d" % s["turns"])
        elif "ACP-INFO" in text:
            say(sid, "INFO cwd=%s mcp=%d resumed=%s turns=%d brief=%s closed=%d" % (s["cwd"], s["mcp"], s["resumed"], s["turns"],
                                                                                   "工作台里的情况" in text, len(closed)), "m%d" % s["turns"])
        elif "ACP-TOOLS" in text:
            relay = s.get("relay")
            changed = relay.changed if relay else False
            if relay:
                relay.changed = False
            say(sid, "TOOLS=%s changed=%s brief=%s" % (",".join(relay.tools()) if relay else "-", changed, "工作台里的情况" in text),
                "m%d" % s["turns"])
        elif "ACP-RELAY" in text:
            line = next(l for l in text.split("\n") if l.startswith("ACP-RELAY"))
            say(sid, relay_call(sid, s, line, ask=not line.startswith("ACP-RELAY-NOASK")), "m%d" % s["turns"])
        elif "ACP-AUTHLOG" in text:
            say(sid, "AUTH tried=%s" % ",".join(auth_log), "m%d" % s["turns"])
        else:
            call = "t-read-%d" % s["turns"]
            update(sid, {"sessionUpdate": "tool_call", "toolCallId": call, "title": "Reading workspace",
                         "kind": "read", "status": "in_progress"})
            update(sid, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "MUST-NOT-SHOW"}})
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call, "status": "completed"})
            # The first prompt of a new session carries a short preface about who the agent is.
            body = text.split("\n")[-1]
            say(sid, "ACP-REPLY: %s (preface=%s)" % (body, "背景" in text), "m%d" % s["turns"])
        ok({"stopReason": stop})
    elif method == "session/close":
        gone = sessions.pop(params.get("sessionId"), None)
        if gone and gone.get("relay"):
            gone["relay"].close()
        closed.append(params.get("sessionId"))
        ok({})
    elif method == "authenticate":
        method_id = params.get("methodId")
        auth_log.append("%s%s" % (method_id, "+headless" if (params.get("_meta") or {}).get("headless") else ""))
        if dict(AUTH).get(method_id) == "fail":
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": "Authentication required"}})
        else:
            ok({})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}})
