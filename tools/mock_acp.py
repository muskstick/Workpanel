# A tiny ACP (Agent Client Protocol v1) agent over stdio, used only by tools\uitest.ps1.
# It stands in for an external agent such as `dsh --profile acp`.
import json, queue, sys, threading, time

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
counter = 0
ask_id = 9000


def update(sid, body):
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": body}})


def say(sid, text, mid):
    half = max(1, len(text) // 2)
    for piece in (text[:half], text[half:]):
        if piece:
            update(sid, {"sessionUpdate": "agent_message_chunk", "messageId": mid,
                         "content": {"type": "text", "text": piece}})


def ask_permission(sid, call_id, title, kind, cwd):
    """Reports a pending tool call, asks the client, returns True if it was allowed."""
    global ask_id
    ask_id += 1
    tool = {"toolCallId": call_id, "title": title, "kind": kind, "status": "pending",
            "locations": [{"path": cwd + "\\notes.txt"}], "rawInput": {"what": title}}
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
            update(sid, {"sessionUpdate": "tool_call_update", "toolCallId": call_id,
                         "status": "completed" if allowed else "failed"})
            return allowed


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
            "authMethods": []})
    elif method in ("session/new", "session/resume"):
        if method == "session/new":
            counter += 1
            sid = "sess-%d" % counter
        else:
            sid = params["sessionId"]
        sessions[sid] = {"cwd": params.get("cwd"), "mcp": len(params.get("mcpServers") or []),
                         "resumed": method == "session/resume", "turns": 0}
        ok({"sessionId": sid} if method == "session/new" else {})
    elif method == "session/prompt":
        sid = params["sessionId"]
        s = sessions[sid]
        s["turns"] += 1
        text = "".join(b.get("text", "") for b in params.get("prompt", []) if b.get("type") == "text")
        stop = "end_turn"
        if "ACP-EDIT" in text:
            allowed = ask_permission(sid, "t-edit-%d" % s["turns"], "Edit notes.txt", "edit", s["cwd"])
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
            say(sid, "INFO cwd=%s mcp=%d resumed=%s turns=%d" % (s["cwd"], s["mcp"], s["resumed"], s["turns"]),
                "m%d" % s["turns"])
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
    elif method == "authenticate":
        ok({})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}})
