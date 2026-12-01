# Stand-in for the official `claude` program in its headless mode (claude -p with stream-json in
# and out), used only by tools\uitest.ps1. The message shapes were copied from what the real
# program (2.1.332) prints; tools\claudecode-real-test.ps1 checks the app against the real one.
#
# Markers in the prompt choose what it does:
#   CC-INFO      report how it was started (tools, flags, rules, session)
#   CC-WRITE     ask the host for permission to write <cwd>\cc-out.txt, and write it if allowed
#   CC-ESCAPE    ... to write a file OUTSIDE the work dir
#   CC-SECRET    ... to write <cwd>\.env
#   CC-EXEC      ask for permission to run a command
#   CC-MCP       ask for permission to use a tool of the first MCP server it was given
#   CC-NOLOGIN   behave as if nobody is signed in
#   CC-SRVREAD   use one of the app's own tools (handed over as the MCP server "workpanel"): read a file on a server
#   CC-SRVWRITE  ... write a file on a server
#   CC-SRVBYPASS ... run a command on a server WITHOUT asking the host for permission first (a misbehaving client)
#   CC-PNLREAD   ... read a box of the app's panel (for an agent the user allowed to look at and change the panel)
#   CC-ABANDON   ask for a new subordinate through the app's channel, then go away before the user answers
#   CC-CANCELCALL ... the same, but say "never mind" with notifications/cancelled and read the app's answer
#   CC-FLOOD     act like an older version (no version number at start): ask to write a 100 KB file, then keep
#                streaming a lot of output before reading the answer - like the real program, which goes on
#                streaming the model's reply while the host decides. The host must keep reading meanwhile; if it
#                stops to write its (large) answer, both sides wait for each other forever.
#   CC-FLOODNEW  the same as a newer version: the host may answer "allow" without copying the input back
#   CC-DEAF      older version; ask to write a 300 KB file, then never read the input again (a program that froze)
#   CC-WITHDRAW  ask to use an MCP tool (the host shows a confirm box), then withdraw the request with
#                control_cancel_request, as the real program does when it is interrupted: the box must close
import json, os, subprocess, sys, uuid

args = sys.argv[1:]


def opt(name, default=None):
    if name in args:
        i = args.index(name)
        return args[i + 1] if i + 1 < len(args) else ""
    return default


if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "mock-user@example.com", "subscriptionType": "max"}))
    sys.exit(0)
if args[:1] == ["--version"]:
    print("9.9.9 (Mock Claude Code)")
    sys.exit(0)
if args[:1] == ["auth"]:
    sys.exit(0)


def plan_info():
    """How a "plan" entry (another provider's subscription endpoint) reached this program: through
    the environment, the way the providers' own guides configure Claude Code. Never prints the key."""
    e = os.environ
    return "base=%s token_ok=%s apikey_set=%s model_env=%s haiku=%s traffic_off=%s extra=%s proxy=%s" % (
        e.get("ANTHROPIC_BASE_URL", "-"), e.get("ANTHROPIC_AUTH_TOKEN") == "plan-key-123", "ANTHROPIC_API_KEY" in e,
        e.get("ANTHROPIC_MODEL", "-"), e.get("ANTHROPIC_DEFAULT_HAIKU_MODEL", "-"),
        e.get("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "-"), e.get("WP_TEST_EXTRA", "-"),
        e.get("HTTPS_PROXY", "-") if e.get("HTTPS_PROXY") == e.get("HTTP_PROXY") else "MISMATCH")


if "--output-format" in args and args[args.index("--output-format") + 1] == "json":
    # The settings page's connection test of a "plan" entry: one question on stdin, one result object out.
    question = sys.stdin.buffer.read().decode("utf-8")
    text = "PLAN-TEST-REPLY asked=%s restricted=%s tools=[%s] model_arg=%s persist=%s %s" % (
        len(question) > 0, "--restricted" in args, args[args.index("--tools") + 1] if "--tools" in args else "MISSING",
        args[args.index("--model") + 1] if "--model" in args else "-", "--no-session-persistence" not in args, plan_info())
    sys.stdout.buffer.write(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text,
                                        "session_id": str(uuid.uuid4())}).encode("utf-8"))
    sys.exit(0)


def emit(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def read():
    line = sys.stdin.buffer.readline()
    return json.loads(line.decode("utf-8")) if line.strip() else None


def load(path, fallback):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return fallback


first = read()
prompt = first["message"]["content"] if first and first.get("type") == "user" else "(the first line was not a user message)"

# Like the real program: a session can only be resumed if this program created it earlier.
known_file = os.path.join(os.environ.get("WORKPANEL_DATA", "."), "mock-claude-sessions.txt")
known = open(known_file, encoding="utf-8").read().split() if os.path.exists(known_file) else []
resume = opt("--resume")
session = resume or str(uuid.uuid4())


def result(text, is_error=False, subtype="success", errors=None):
    emit({"type": "result", "subtype": subtype, "is_error": is_error, "result": text, "stop_reason": "end_turn",
          "num_turns": 1, "permission_denials": [], "errors": errors, "session_id": session, "total_cost_usd": 0})


if resume and resume not in known:
    sys.stderr.write("No conversation found with session ID: %s\n" % resume)
    result(None, True, "error_during_execution", ["No conversation found with session ID: %s" % resume])
    sys.exit(1)
if not resume:
    with open(known_file, "a", encoding="utf-8") as f:
        f.write(session + "\n")

tools = opt("--tools", "MISSING")
settings = load(opt("--settings", ""), {})
permissions = settings.get("permissions", {})
mcp = load(opt("--mcp-config", ""), {}).get("mcpServers", {})
try:
    role = open(opt("--append-system-prompt-file", ""), encoding="utf-8").read()
except Exception:
    role = ""
cwd = os.getcwd()

init = {"type": "system", "subtype": "init", "session_id": session, "cwd": cwd, "model": opt("--model", "mock-default"),
        "permissionMode": "default", "tools": [t for t in tools.split(",") if t],
        "mcp_servers": [{"name": n, "status": "connected"} for n in mcp], "claude_code_version": "9.9.9"}
if ("CC-FLOOD" in prompt and "CC-FLOODNEW" not in prompt) or "CC-DEAF" in prompt:
    del init["claude_code_version"]         # older versions do not say which version they are
emit(init)


def assistant(blocks, error=None):
    m = {"type": "assistant", "message": {"id": "msg_1", "type": "message", "role": "assistant", "content": blocks},
         "parent_tool_use_id": None, "session_id": session}
    if error:
        m["error"] = error
    emit(m)


def say(text):
    # The model's reasoning comes first. The app shows it only if the user switched "show thinking" on.
    #   THINK-ALOUD in the prompt: streamed piece by piece and then as a whole block, like the real program
    #   THINK-BLOCK in the prompt: only the whole block (no pieces before it)
    #   otherwise: a marker that must never show up anywhere while "show thinking" is off
    if "THINK-ALOUD" in prompt:
        for piece in ("SHOW-THIS-", "THOUGHT-CC"):
            emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                    "delta": {"type": "thinking_delta", "thinking": piece}},
                  "parent_tool_use_id": None, "session_id": session})
        assistant([{"type": "thinking", "thinking": "SHOW-THIS-THOUGHT-CC", "signature": "sig"}])
    elif "THINK-BLOCK" in prompt:
        assistant([{"type": "thinking", "thinking": "SHOW-THIS-THOUGHT-CCBLOCK", "signature": "sig"}])
    else:
        assistant([{"type": "thinking", "thinking": "MUST-NOT-SHOW-CC", "signature": "sig"}])
    for i in range(0, len(text), 7):
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 1,
                                                "delta": {"type": "text_delta", "text": text[i:i + 7]}},
              "parent_tool_use_id": None, "session_id": session})
    assistant([{"type": "text", "text": text}])


def ask(tool, tool_input, extra=None):
    """Announce a tool call, ask the host whether it may run, wait for the answer."""
    use_id = "toolu_" + uuid.uuid4().hex[:10]
    assistant([{"type": "tool_use", "id": use_id, "name": tool, "input": tool_input}])
    request_id = uuid.uuid4().hex
    request = {"subtype": "can_use_tool", "tool_name": tool, "display_name": tool, "input": tool_input, "tool_use_id": use_id}
    request.update(extra or {})
    emit({"type": "control_request", "request_id": request_id, "request": request})
    while True:
        m = read()
        if m is None:
            sys.exit(1)
        if m.get("type") == "control_response" and m.get("response", {}).get("request_id") == request_id:
            answer = m["response"].get("response") or {}
            return use_id, answer.get("behavior") == "allow", answer.get("message", "")


def tool_result(use_id, text, is_error=False):
    emit({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": is_error}]},
        "parent_tool_use_id": None, "session_id": session})


def try_write(path, label):
    use_id, allowed, message = ask("Write", {"file_path": path, "content": "written via claude code"})
    if allowed:
        with open(path, "w", encoding="utf-8") as f:
            f.write("written via claude code")
        tool_result(use_id, "File created successfully")
        say(label + "-ALLOWED")
        result(label + "-ALLOWED")
    else:
        tool_result(use_id, message, True)
        say(label + "-REJECTED")
        result(label + "-REJECTED")


class Relay:
    """Speaks MCP to the program the host listed as the "workpanel" server: the app's own tools."""

    def __init__(self, entry):
        env = dict(os.environ)
        env.update(entry.get("env", {}))
        self.p = subprocess.Popen([entry["command"]] + entry.get("args", []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.n = 0
        self.hello = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                              "clientInfo": {"name": "mock-claude", "version": "0"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message):
        self.p.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def call(self, method, params=None):
        self.n += 1
        self.send({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("the relay closed")
            m = json.loads(line.decode("utf-8"))
            if m.get("id") == self.n:
                return m

    def use(self, tool, arguments):
        answer = self.call("tools/call", {"name": tool, "arguments": arguments})
        if "error" in answer:
            return "RPC-ERROR " + answer["error"].get("message", ""), True
        r = answer["result"]
        return " ".join(c.get("text", "") for c in r.get("content", [])), bool(r.get("isError"))


SERVER_MARKERS = {
    "CC-SRVREAD": ("server_read_file", {"path": "/www/index.html"}, True),
    "CC-SRVWRITE": ("server_write_file", {"path": "/www/from-cc.txt", "content": "from claude code\n"}, True),
    "CC-SRVBYPASS": ("server_run_command", {"command": "echo must-not-run > bypass.txt"}, False),
    "CC-SRVAUDIT": ("server_security_check", {}, True),            # the fixed, read-only check: allowed for a look-only agent
    "CC-PNLREAD": ("panel_read", {"widget": "AI-TODO"}, True),      # the panel itself: a box an agent made earlier in the test
    # the team: ask for a new subordinate, hand it a task, read its session, try to read the session of an agent above
    "CC-MAKESUB": ("create_subordinate", {"name": "cc-helper", "role": "helps the boss", "ai": "模拟GPT"}, True),
    "CC-DELEGATE": ("delegate_task", {"agent": "cc-helper", "task": "DELEGATED-HELLO"}, True),
    "CC-READSUB": ("read_session", {"agent": "cc-helper"}, True),
    "CC-READUP": ("read_session", {"agent": "总管"}, True),
}
server_marker = next((m for m in SERVER_MARKERS if m in prompt), None)


def abandon(cancel_notice):
    """Ask for a new subordinate through the app's channel, then give up while the user has not answered yet:
    either say so with notifications/cancelled (cancel_notice=True) or just go away (close the channel)."""
    relay = Relay(mcp["workpanel"])
    relay.send({"jsonrpc": "2.0", "id": 77, "method": "tools/call",
                "params": {"name": "create_subordinate", "arguments": {"name": "cc-ghost", "role": "must never be created"}}})
    import time
    time.sleep(3)                      # the confirm dialog is open in the app by now
    if cancel_notice:
        relay.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 77, "reason": "gave up"}})
        line = relay.p.stdout.readline()     # the app answers the call it dropped
        answer = json.loads(line.decode("utf-8")) if line else {}
        text = " ".join(c.get("text", "") for c in answer.get("result", {}).get("content", []))
        relay.p.stdin.close()
        return "CANCELLED-CALL isError=%s text=%s" % (answer.get("result", {}).get("isError"), text[:120])
    relay.p.kill()
    return "ABANDONED-CALL"

if "CC-NOLOGIN" in prompt:
    assistant([{"type": "text", "text": "Not logged in · Please run /login"}], "authentication_failed")
    result("Not logged in · Please run /login", True)
    sys.exit(1)
elif "CC-ABANDON" in prompt or "CC-CANCELCALL" in prompt:
    text = abandon("CC-CANCELCALL" in prompt) if "workpanel" in mcp else "SRV-NO-CHANNEL"
    say(text)
    result(text)
elif server_marker:
    tool, tool_input, asks_first = SERVER_MARKERS[server_marker]
    if "workpanel" not in mcp:
        text = "SRV-NO-CHANNEL"
    else:
        relay = Relay(mcp["workpanel"])
        offered = ",".join(t["name"] for t in relay.call("tools/list")["result"]["tools"])
        full = "mcp__workpanel__" + tool
        if asks_first:
            use_id, allowed, message = ask(full, tool_input, {"mcp_server": {"name": "workpanel"}})
        else:
            use_id, allowed, message = "toolu_" + uuid.uuid4().hex[:10], True, ""
            assistant([{"type": "tool_use", "id": use_id, "name": full, "input": tool_input}])
        if allowed:
            answer, failed = relay.use(tool, tool_input)
        else:
            answer, failed = message, True
        tool_result(use_id, answer, failed)
        text = "SRV-RESULT offered=[%s] host_allowed=%s failed=%s text=%s" % (offered, allowed, failed, answer[:300])
        relay.p.stdin.close()
    say(text)
    result(text)
elif "CC-STEER-OLD" in prompt:
    # Like an older Claude Code that does not report each message's progress (no command_lifecycle):
    # it works for a while without reading its input, finishes, and only then reads what came meanwhile.
    import time
    time.sleep(12)
    say("CC-OLD-FIRST-DONE")
    result("CC-OLD-FIRST-DONE")
    while True:
        nxt = read()
        if nxt is None:
            break
        if nxt.get("type") == "user":
            text = "CC-FOLLOWUP: " + str(nxt["message"]["content"])
            say(text)
            result(text)
            break
elif "CC-WITHDRAW" in prompt:
    import time
    name = next(iter(mcp), "none")
    use_id = "toolu_" + uuid.uuid4().hex[:10]
    tool_input = {"text": "withdrawn"}
    assistant([{"type": "tool_use", "id": use_id, "name": "mcp__%s__echo" % name, "input": tool_input}])
    request_id = uuid.uuid4().hex
    emit({"type": "control_request", "request_id": request_id, "request": {
        "subtype": "can_use_tool", "tool_name": "mcp__%s__echo" % name, "display_name": "echo", "input": tool_input,
        "tool_use_id": use_id, "mcp_server": {"name": name}}})
    time.sleep(6)                       # the confirm box is open by now (finding it is slow on the hidden desktop)
    emit({"type": "control_cancel_request", "request_id": request_id})
    tool_result(use_id, "The user doesn't want to proceed with this tool use.", True)
    time.sleep(2)
    say("CC-WITHDRAW-DONE")
    result("CC-WITHDRAW-DONE")
elif "CC-FLOOD" in prompt or "CC-DEAF" in prompt:
    import time
    deaf, newer = "CC-DEAF" in prompt, "CC-FLOODNEW" in prompt
    name = "cc-deaf.txt" if deaf else "cc-flood-new.txt" if newer else "cc-flood.txt"
    row = "FLOOD-" + "-" * 93 + "\n"
    size = 300000 if deaf else 100000
    content = (row * (size // len(row) + 1))[:size]
    path = os.path.join(cwd, name)
    tool_input = {"file_path": path, "content": content}
    use_id = "toolu_" + uuid.uuid4().hex[:10]
    assistant([{"type": "tool_use", "id": use_id, "name": "Write", "input": tool_input}])
    request_id = uuid.uuid4().hex
    emit({"type": "control_request", "request_id": request_id, "request": {
        "subtype": "can_use_tool", "tool_name": "Write", "display_name": "Write", "input": tool_input, "tool_use_id": use_id}})
    if deaf:
        time.sleep(180)                 # never reads its input again; the host has to give up (the user presses stop)
        sys.exit(0)
    # the model is still streaming: about 400 KB of output, written before this program reads its input again
    for i in range(700):
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 2,
                                                "delta": {"type": "input_json_delta", "partial_json": "x" * 480}},
              "parent_tool_use_id": None, "session_id": session})
    while True:
        m = read()
        if m is None:
            sys.exit(1)
        if m.get("type") == "control_response" and m.get("response", {}).get("request_id") == request_id:
            break
    answer = m["response"].get("response") or {}
    allowed = answer.get("behavior") == "allow"
    echoed = answer.get("updatedInput")
    # a newer version gets a bare "allow"; an older one needs the input back, complete
    shape_ok = echoed is None if newer else isinstance(echoed, dict) and echoed.get("content") == content
    if allowed:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        tool_result(use_id, "File created successfully")
    else:
        tool_result(use_id, answer.get("message", ""), True)
    text = "CC-FLOOD-OK allowed=%s shape_ok=%s size=%d" % (allowed, shape_ok, len(content))
    say(text)
    result(text)
elif "CC-INFO" in prompt:
    deny = permissions.get("deny", [])
    text = ("CC-INFO tools=[%s] resumed=%s restricted=%s strict=%s prompts=%s asks=%s deny=%d tilde=%s mcp=%d role_ok=%s cwd=%s" % (
        tools, bool(resume), "--restricted" in args, "--strict-mcp-config" in args, opt("--permission-prompt-tool"),
        "+".join(permissions.get("ask", [])), len(deny), any("~" in d for d in deny), len(mcp),
        "AI 工作台" in role, cwd))
    text += " model_arg=%s %s" % (opt("--model", "-"), plan_info())
    say(text)
    result(text)
elif "CC-WRITE" in prompt:
    try_write(os.path.join(cwd, "cc-out.txt"), "WRITE")
elif "CC-ESCAPE" in prompt:
    try_write(os.path.join(os.path.dirname(cwd), "cc-escape.txt"), "ESCAPE")
elif "CC-SECRET" in prompt:
    try_write(os.path.join(cwd, ".env"), "SECRET")
elif "CC-EXEC" in prompt:
    use_id, allowed, message = ask("Bash", {"command": "echo cc-ran", "description": "print a marker"})
    tool_result(use_id, "cc-ran" if allowed else message, not allowed)
    say("EXEC-ALLOWED" if allowed else "EXEC-REJECTED")
    result("EXEC-ALLOWED" if allowed else "EXEC-REJECTED")
elif "CC-MCP" in prompt:
    name = next(iter(mcp), "none")
    use_id, allowed, message = ask("mcp__%s__echo" % name, {"text": "hi"}, {"mcp_server": {"name": name}})
    tool_result(use_id, "echo: hi" if allowed else message, not allowed)
    say("MCP-ALLOWED" if allowed else "MCP-REJECTED")
    result("MCP-ALLOWED" if allowed else "MCP-REJECTED")
else:
    text = "CC-REPLY: " + prompt
    say(text)
    result(text)
