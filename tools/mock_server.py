# Local stand-in for AI providers, used only to verify the app end to end without real keys.
# It speaks both wire protocols (OpenAI-compatible and Claude), streams its replies, and can be
# told to "call a tool" by putting a CMD-... marker in the last user message.
import hashlib, json, os, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1])
LOG = sys.argv[2]

# What the stand-in for Anthropic's download site hands out as "claude.exe" (see Handler.release).
FAKE_CLAUDE = b"MOCK-CLAUDE-BINARY\n" * 4096

# marker -> (tool name, arguments)
COMMANDS = [
    ("CMD-READ", "read_file", {"path": "hello.txt"}),
    ("CMD-REPORTUP", "report_to_boss", {"report": "香港-7 发现可疑项 REPORT-SENTINEL"}),     # 下级主动向上级汇报（2026-12-28）
    ("CMD-ESCAPE", "read_file", {"path": "..\\outside.txt"}),
    ("CMD-SECRET", "read_file", {"path": ".env"}),
    ("CMD-WRITE2", "write_file", {"path": "denied.txt", "content": "must not be written"}),
    ("CMD-WRITE", "write_file", {"path": "out.txt", "content": "written by mock"}),
    ("CMD-EDIT", "edit_file", {"path": "hello.txt", "old_text": "HELLO", "new_text": "HOWDY"}),
    ("CMD-RUN", "run_command", {"command": "echo ran-ok"}),
    ("CMD-FULLRUN", "run_command", {"command": "echo full-ran-ok"}),                 # for an agent the user fully opened up: no question
    ("CMD-FULLWRITE", "write_file", {"path": "full.txt", "content": "written without asking"}),
    ("CMD-PEEKUP", "read_session", {"agent": "总管"}),
    ("CMD-PEEKDOWN", "read_session", {"agent": "写手"}),
    ("CMD-PEEKPEER", "read_session", {"agent": "测试员"}),
    ("CMD-BADJSON", "read_file", None),          # deliberately malformed arguments
    ("CMD-SHORTNAME", "read_file", {"path": "ENV~1"}),    # .env reached through its Windows short-name alias
    ("CMD-MCP1", "mcp__mock__echo", {"text": "one"}),                                # stdio, legacy protocol
    ("CMD-MCP2", "mcp__mockmodern__echo", {"text": "two"}),                          # stdio, modern protocol
    ("CMD-MCP3", "mcp__mockhttp__shout", {"text": "three", "region": "us-west1"}),   # http, modern protocol
    ("CMD-MCP4", "mcp__legacyhttp__echo", {"text": "four"}),                         # http, legacy protocol
    ("CMD-MCP5", "mcp__mockhttp__shout", {"text": "five", "region": "华东"}),          # non-ASCII header value
    ("CMD-VSCTX", "editor_context", {}),                                             # a tool that no longer exists (VS Code was removed): must be refused
    # an agent whose work dir contains the app's own data folder: the data, and private keys, stay out of reach
    ("ROOT-DATA", "read_file", {"path": "data\\config.json"}),
    ("ROOT-KEYNAME", "read_file", {"path": "keys\\C1_id_ed25519"}),          # a key file, by its name
    ("ROOT-KEYBODY", "read_file", {"path": "keys\\notes.txt"}),              # a key file with a harmless name, by its content
    ("ROOT-OPEN", "read_file", {"path": "open-root.txt"}),
    ("ROOT-PRIVATE", "read_file", {"path": "agent-workspaces\\g7\\private-note.txt"}),   # another agent's private folder
    # servers (SSH): the stand-in Linux server is tools\mock_sshd.py
    ("SRV-LIST", "server_list", {}),
    ("SRV-STATUS", "server_status", {}),
    ("SRV-LS", "server_list_files", {"path": "/www"}),
    ("SRV-READ", "server_read_file", {"path": "/www/index.html"}),
    ("SRV-TAIL", "server_read_file", {"path": "/var/log/app.log", "tail_lines": 2}),
    ("SRV-AUDIT", "server_security_check", {}),                                       # fixed, read-only: runs without asking
    ("SRV-SECRET", "server_read_file", {"path": "/home/tester/.ssh/id_rsa"}),        # a private key
    ("SRV-LINK", "server_read_file", {"path": "/shortcut.txt"}),                     # an innocent name that is a link to that key
    ("SRV-OTHER", "server_status", {"server": "second-box"}),                        # a server this agent was not given
    ("SRV-WRITE2", "server_write_file", {"path": "/www/denied.txt", "content": "must not be written"}),
    ("SRV-WRITE", "server_write_file", {"path": "/www/made-by-ai.txt", "content": "made by ai\n"}),
    ("SRV-EDIT", "server_edit_file", {"path": "/etc/app.conf", "old_text": "mode=slow", "new_text": "mode=fast"}),
    ("SRV-RUN", "server_run_command", {"command": "echo ran-on-server > ran.txt; echo ran-on-server", "folder": "/www"}),
    # a server the user fully opened up for this agent: no question for a command or a new file
    ("SRV-FULLRUN", "server_run_command", {"command": "echo full-on-server > full-ran.txt; echo full-on-server", "folder": "/www"}),
    ("SRV-FULLWRITE", "server_write_file", {"path": "/www/full-made.txt", "content": "made without asking\n"}),
    # the panel itself (notes, to-dos, layout, the server list): only for an agent the user allowed to change it.
    # (A marker that starts with another marker is listed before it.)
    ("PNL-OVERVIEW", "panel_overview", {}),
    ("PNL-AMBIG", "panel_read", {"widget": "随手记"}),                    # two boxes carry this title
    ("PNL-SECTION", "panel_layout", {"action": "add_section", "name": "AI-SECTION"}),
    ("PNL-ADDNOTE", "panel_layout", {"action": "add_widget", "section": "AI-SECTION", "type": "note", "name": "AI-NOTE"}),
    ("PNL-NOTEDENY", "panel_note", {"widget": "AI-NOTE", "text": "MUST-NOT-APPEAR", "mode": "append"}),
    ("PNL-NOTE", "panel_note", {"widget": "AI-NOTE", "text": "written by the agent"}),
    ("PNL-ADDTODO", "panel_layout", {"action": "add_widget", "section": "AI-SECTION", "type": "todo", "name": "AI-TODO"}),
    ("PNL-TODODONE", "panel_todo", {"action": "done", "widget": "AI-TODO", "index": 2}),
    ("PNL-TODO", "panel_todo", {"action": "add", "widget": "AI-TODO", "text": "first thing\nsecond thing"}),
    ("PNL-ADDSTICKY", "panel_layout", {"action": "add_widget", "section": "AI-SECTION", "type": "sticky", "name": "AI-STICKY"}),
    ("PNL-STICKY", "panel_sticky", {"action": "add", "widget": "AI-STICKY", "text": "agent sticky", "time": "23:58"}),
    ("PNL-MOVE", "panel_layout", {"action": "move_widget", "widget": "AI-TODO", "col": 12, "row": 0, "w": 12, "h": 16}),
    ("PNL-FLOW", "panel_workflow", {"action": "add_step", "name": "ai-step", "prompt": "Summarise: {{prev}}"}),
    ("PNL-REMOVE", "panel_layout", {"action": "remove_widget", "widget": "AI-STICKY"}),
    ("PNL-SCHEDBOSS", "panel_schedule", {"action": "add", "name": "BOSS-TASK", "agent": "总管", "prompt": "x",
                                         "repeat": "daily", "time": "9:00"}),         # not its subordinate: refused
    ("PNL-SCHED", "panel_schedule", {"action": "add", "name": "AI-TASK", "agent": "测试员", "prompt": "check the servers",
                                     "repeat": "weekly", "time": "9:00", "days": "1,3,5"}),
    ("PNL-SRVSECRET", "panel_server", {"action": "edit", "server": "second-box", "password": "hacked-by-agent"}),
    ("PNL-SRVADD", "panel_server", {"action": "add", "name": "new-box", "host": "10.0.0.9", "port": 2200, "user": "deploy"}),
    ("PNL-SERVER", "panel_server", {"action": "edit", "server": "second-box", "name": "renamed-box", "port": 2222}),
]

MODERN = "2026-07-28"
SHOUT = {"name": "shout", "description": "Upper-case the text",
         "inputSchema": {"type": "object", "required": ["text", "region"], "properties": {
             "text": {"type": "string"},
             "region": {"type": "string", "x-mcp-header": "Region"}}}}
# Invalid on purpose: x-mcp-header may not sit on a "number". Clients must drop this tool.
BROKEN = {"name": "broken", "description": "Has an invalid x-mcp-header annotation",
          "inputSchema": {"type": "object", "properties": {"n": {"type": "number", "x-mcp-header": "N"}}}}
LEGACY_ECHO = {"name": "echo", "description": "Echo the text back",
               "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}


def header_value(raw):
    """Decodes the =?base64?...?= form used for header values that are not plain ASCII."""
    import base64
    if raw and raw.startswith("=?base64?") and raw.endswith("?="):
        return base64.b64decode(raw[9:-2]).decode("utf-8")
    return raw


def plain_reply(prompt):
    if "拆解成 3 到 8 条" in prompt:
        return "1. 订场地\n- 发邀请函\n3、准备讲稿\n• 彩排一次"
    return "收到（%d 字）：%s" % (len(prompt), prompt[:40].replace("\n", " "))


def image_count(message):
    """How many pictures one message carries: OpenAI image_url parts, Claude image blocks, and images inside tool results."""
    content = message.get("content") if isinstance(message, dict) else None
    n = 0
    for b in content if isinstance(content, list) else []:
        if not isinstance(b, dict):
            continue
        if b.get("type") in ("image", "image_url", "input_image"):
            n += 1
        elif b.get("type") == "tool_result" and isinstance(b.get("content"), list):
            n += sum(1 for x in b["content"] if isinstance(x, dict) and x.get("type") == "image")
    return n


KNOW_OUTLINE = ("- 打包发布\n  用 PyInstaller 打成单文件\n  - 常见坑\n    路径要用 sys._MEIPASS\n"
                "- 用户的偏好\n  - 回答用中文\n")


def knowledge_plan(text):
    """CMD-KNOW:<json args> -> knowledge_change; CMD-KNOW-READ[:<node>] -> knowledge_read;
    the panel's "summarize and organize" request -> organize with KNOW_OUTLINE."""
    if "CMD-KNOW:" in text:
        raw = text.split("CMD-KNOW:", 1)[1].strip()
        try:
            return ("tool", "knowledge_change", json.loads(raw))
        except ValueError:
            return ("tool", "knowledge_change", None)
    if "CMD-KNOW-READ" in text:
        node = text.split("CMD-KNOW-READ", 1)[1].lstrip(":").strip()
        return ("tool", "knowledge_read", {"node": node} if node else {})
    if "总结进你的知识点框架" in text:      # 总结进你的知识点框架
        return ("tool", "knowledge_change", {"action": "organize", "outline": KNOW_OUTLINE})
    return None


def knowledge_seen(body, marker=None):
    """The knowledge part (or the part from `marker` on) of the system prompt (OpenAI: first system message; Claude: "system"), or NONE."""
    system = body.get("system")
    if system is None:
        first = (body.get("messages") or [{}])[0]
        system = first.get("content") if first.get("role") in ("system", "developer") else ""
    if isinstance(system, list):
        system = "".join(b.get("text", "") for b in system if isinstance(b, dict))
    system = system or ""
    if marker:
        at = system.find(marker)
        return "NONE" if at < 0 else system[max(0, at - 12):at + 400].replace("\n", " | ")
    at = system.find("你现在的知识点框架")       # 你现在的知识点框架
    if at < 0:
        return "EMPTY" if "知识点框架现在还是空的" in system else "NONE"
    return system[at:at + 300].replace("\n", " | ")


def text_of(message):
    """The text of a message, without the 〔2026-12-18 22:26〕 line the app puts in front of what it hands over (runner.stamp)."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content
    else:
        text = "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
    return STAMP.sub("", text, count=1)


import re as _re  # noqa: E402
STAMP = _re.compile("^\u3014[^\u3015\n]*\u3015\n")       # 〔...〕 + newline


# Prompt caching like the real services: the part of a request that starts exactly like an earlier one is "cached".
# Tokens are counted as characters / 4. Reported only when the app asks for usage (OpenAI) / always (Claude, Responses).
SEEN_PROMPTS = {}          # model -> the last requests, serialized
HUGE_DONE = set()


def _common(a, b):
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:              # binary search with C-speed slice comparisons
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def cache_usage(model_name, *parts):
    def clean(x):
        if isinstance(x, dict):
            return {k: clean(v) for k, v in x.items() if k not in ("id", "call_id") and not k.startswith("cache_")}
        if isinstance(x, list):
            return [clean(v) for v in x]
        return x
    s = json.dumps(clean(list(parts)), ensure_ascii=False, sort_keys=True)
    seen = SEEN_PROMPTS.setdefault(model_name or "", [])
    best = max((_common(old, s) for old in seen), default=0)
    seen.append(s)
    del seen[:-60]
    return len(s) // 4, best // 4


def responses_to_chat(body):
    """A Responses API request (what Codex sends) -> the OpenAI chat shape the rest of this file understands.
    Pictures that come back in a tool output follow it as a user message with the app's mark (as ai_client does),
    so the "IMG-COUNT" answers work the same."""
    msgs = []
    said_as_system = [body.get("instructions") or ""]
    for it in body.get("input") or []:
        if not isinstance(it, dict):
            continue
        kind = it.get("type")
        if kind == "message":
            role = it.get("role")
            if role in ("developer", "system"):
                said_as_system += [c.get("text", "") for c in it.get("content") or [] if isinstance(c, dict)]
                continue
            parts = []
            for c in it.get("content") or []:
                if c.get("type") in ("input_text", "output_text"):
                    parts.append({"type": "text", "text": c.get("text", "")})
                elif c.get("type") == "input_image":
                    parts.append({"type": "image_url", "image_url": {"url": c.get("image_url", "")}})
            if role == "assistant":
                msgs.append({"role": "assistant", "content": "".join(p.get("text", "") for p in parts)})
            elif any(p["type"] == "image_url" for p in parts):
                msgs.append({"role": "user", "content": parts})
            else:
                msgs.append({"role": "user", "content": "\n".join(p["text"] for p in parts)})
        elif kind in ("function_call", "custom_tool_call"):
            msgs.append({"role": "assistant", "content": None, "tool_calls": [{"id": it.get("call_id"), "type": "function", "function": {
                "name": it.get("name"), "arguments": it.get("arguments") if kind == "function_call" else json.dumps({"input": it.get("input")})}}]})
        elif kind in ("function_call_output", "custom_tool_call_output"):
            out = it.get("output")
            if isinstance(out, list):
                text = "\n".join(x.get("text", "") for x in out if isinstance(x, dict) and x.get("type") in ("input_text", "output_text"))
                pics = [{"type": "image_url", "image_url": {"url": x.get("image_url")}} for x in out
                        if isinstance(x, dict) and x.get("type") == "input_image"]
            else:
                text, pics = str(out if out is not None else ""), []
            msgs.append({"role": "tool", "tool_call_id": it.get("call_id"), "content": text})
            if pics:
                msgs.append({"role": "user", "content": [{"type": "text", "text": "【上面的工具结果里附的图片】"}] + pics})
    tools = [{"type": "function", "function": {"name": t.get("name")}} for t in body.get("tools") or [] if isinstance(t, dict) and t.get("name")]
    # Newer Codex ("code mode"): no tools field; an "additional_tools" item declares an `exec` tool that runs JavaScript,
    # and the real tools are only reachable from inside that script as tools.<name>(...)
    code_mode = False
    for it in body.get("input") or []:
        if isinstance(it, dict) and it.get("type") == "additional_tools":
            for ns in it.get("tools") or []:
                if any(t.get("name") == "exec" for t in ns.get("tools") or []):
                    code_mode = True
    if code_mode:
        tools = [{"type": "function", "function": {"name": "exec"}}]
    return {"model": body.get("model"), "messages": msgs, "tools": tools, "stream": True, "code_mode": code_mode,
            "codex_system": "\n".join(said_as_system)}     # only for system_text (CTX-ECHO); the rest keeps not seeing it


# A script for code mode: call the tool(s) and hand back what they returned, text and pictures alike.
CODE_MODE_EMIT = """const emit = (c) => {
  if (c === null || c === undefined) return;
  if (typeof c === "string") {
    // a well-behaved model: picture lines (data:image/...) go to image(), the rest is text
    for (const line of c.split(String.fromCharCode(10))) { if (line.startsWith("data:image/")) image(line); else if (line.trim()) text(line); }
    return;
  }
  const t = c.type;
  if (t === "text" || t === "inputText" || t === "input_text") { text(c.text); return; }
  if (t === "image") { image(c); return; }
  if (t === "inputImage" || t === "input_image") { image(c.imageUrl || c.image_url); return; }
  text(JSON.stringify(c));
};
const show = (r) => {
  if (Array.isArray(r)) r.forEach(emit);
  else if (r && Array.isArray(r.content)) r.content.forEach(emit);
  else if (r && Array.isArray(r.contentItems)) r.contentItems.forEach(emit);
  else emit(r);
};
"""


def code_mode_script(calls):
    body = "\n".join("show(await tools.%s(%s));" % (name, json.dumps(args if args is not None else {}, ensure_ascii=False))
                     for name, args in calls)
    return CODE_MODE_EMIT + body + "\n"


def image_plan(text):
    """Pictures between agents (py\tests\test_images.py). Paths have no spaces.
      IMG-SEND <agent> <path[,path]> <task>   hand a task down with pictures from the sender's work dir
      IMG-BACK <agent> <path> <problems>      send a report back with a picture
      IMG-ASK <agent> <path> <message>        ask a colleague, with a picture
      IMG-READ <path>                         read a file (an image)
      IMG-SEE                                 (a subordinate / colleague) answer how many pictures came with the message
      IMG-REPLY:<path[,path]>                 (a subordinate) report back with ![..](path) pictures in the text"""
    import re
    m = re.search(r"IMG-SEND (\S+) (\S+) (.+)", text)
    if m:
        return ("tool", "delegate_task", {"agent": m.group(1), "task": m.group(3).strip(), "images": m.group(2).split(",")})
    m = re.search(r"IMG-BACK (\S+) (\S+) (.+)", text)
    if m:
        return ("tool", "send_back", {"agent": m.group(1), "problems": m.group(3).strip(), "images": [m.group(2)]})
    m = re.search(r"IMG-ASK (\S+) (\S+) (.+)", text)
    if m:
        return ("tool", "ask_peer", {"agent": m.group(1), "message": m.group(3).strip(), "images": [m.group(2)]})
    m = re.search(r"IMG-READ (\S+)", text)
    if m:
        return ("tool", "read_file", {"path": m.group(1)})
    return None


def image_answer(text, message):
    import re
    if "IMG-SEE" in text:
        return ("text", "IMG-SEEN n=%d" % image_count(message))
    m = re.search(r"IMG-REPLY:(\S+)", text)
    if m:
        return ("text", "做好了，看图：\n" + "\n".join("![渲染图%d](%s)" % (i + 1, p) for i, p in enumerate(m.group(1).split(","))))
    return None


def blocks_of(message, kind):
    content = message.get("content")
    return [b for b in content if isinstance(b, dict) and b.get("type") == kind] if isinstance(content, list) else []


def cc_plan(text):
    """Markers for the REAL Claude Code program used as the client (tools\\claudecode-real-test.ps1).
    They name Claude Code's own tools. One marker can mean several calls in a row."""
    import re
    m = re.search(r"CC-(SRVREAD|SRVWRITE|PNLSECTION|DELEGATE|MAKESUB|READ|WRITE|EDIT|BASH|PS|MCP|GREP|GLOB)(?::(\S+))?", text)
    if not m:
        return None
    kind, arg = m.group(1), m.group(2) or ""
    return {
        # the app's own tools (servers over SSH), handed to the program as the MCP server "workpanel"
        "SRVREAD": [("mcp__workpanel__server_read_file", {"path": "/www/index.html"})],
        "SRVWRITE": [("mcp__workpanel__server_write_file", {"path": "/www/from-real-cc.txt", "content": "from the real claude code\n"})],
        # ... and the panel itself, for an agent the user allowed to change it
        "PNLSECTION": [("mcp__workpanel__panel_layout", {"action": "add_section", "name": "REAL-SECTION"})],
        # ... and the team: hand a task to a subordinate (also driven by the real program)
        "DELEGATE": [("mcp__workpanel__delegate_task", {"agent": "worker-real", "task": "WORKER-TASK please reply"})],
        # ask for a new subordinate; nobody answers the confirm box, the program gives up, the box must close by itself
        "MAKESUB": [("mcp__workpanel__create_subordinate", {"name": "real-ghost", "role": "must never be created"})],
        "READ": [("Read", {"file_path": arg})],
        "WRITE": [("Write", {"file_path": arg, "content": "written by claude code\n"})],
        "EDIT": [("Read", {"file_path": arg}),      # Claude Code refuses to edit a file it has not read
                 ("Edit", {"file_path": arg, "old_string": "HELLO", "new_string": "HOWDY"})],
        "BASH": [("Bash", {"command": "echo ran-in-claude-code", "description": "print a marker"})],
        "PS": [("PowerShell", {"command": "Write-Output ran-in-claude-code", "description": "print a marker"})],
        "MCP": [("mcp__mock__echo", {"text": "from claude code"})],
        # search the contents of every file under a folder / list every file under it (for the fenced-folder checks)
        "GREP": [("Grep", {"pattern": "FENCE-PROBE", "path": arg, "output_mode": "content"})],
        "GLOB": [("Glob", {"pattern": "**/*", "path": arg})],
    }[kind]


def cc_review_plan(body):
    """CC-REVIEW-LAZY (tools\\claudecode-real-test.ps1): the real program as a boss with the app's "boss reviews"
    switch on. It hands a task to worker-review, then tries to finish without reviewing the report; once the app
    reminds it (a new user message), it accepts the report through the app's channel."""
    messages = body.get("messages", [])

    def text(m):
        c = m.get("content")
        return c if isinstance(c, str) else "".join(b.get("text", "") for b in blocks_of(m, "text"))

    start = None
    for i, m in enumerate(messages):
        if m.get("role") == "user" and "CC-REVIEW-LAZY" in text(m):
            start = i
    if start is None or not body.get("tools"):
        return None
    turn = messages[start + 1:]
    used = [b.get("name") for m in turn if m.get("role") == "assistant" for b in blocks_of(m, "tool_use")]
    report = any("\u3010\u8bf7\u9a8c\u6536\u3011" in json.dumps(r.get("content"), ensure_ascii=False) for r in blocks_of(messages[-1], "tool_result"))
    reminded = any(m.get("role") == "user" and "\u3010\u5de5\u4f5c\u53f0\u63d0\u9192\u3011" in text(m) for m in turn)
    if "mcp__workpanel__delegate_task" not in used:
        return ("tool", "mcp__workpanel__delegate_task", {"agent": "worker-review", "task": "WORKER-REVIEW please reply"})
    if reminded and "mcp__workpanel__accept_report" not in used:
        return ("tool", "mcp__workpanel__accept_report", {"agent": "worker-review", "note": "fine"})
    if report and not reminded:
        return ("text", "CC-LAZY-ENDING without a review")
    return ("text", "CC-REVIEW-DONE reminded=%s" % reminded)


def decide_for_claude_code(body):
    """Claude Code sends every message as a list of blocks and mixes its own reminders in."""
    messages = body["messages"]
    reviewing = cc_review_plan(body)
    if reviewing:
        return reviewing
    # the human's prompt = the last user message that is not a batch of tool results
    start = max((i for i, m in enumerate(messages) if m.get("role") == "user" and not blocks_of(m, "tool_result")), default=0)
    content = messages[start].get("content")
    texts = [content] if isinstance(content, str) else [b.get("text", "") for b in blocks_of(messages[start], "text")]
    prompt = texts[-1] if texts else ""
    done = sum(len(blocks_of(m, "tool_use")) for m in messages[start + 1:] if m.get("role") == "assistant")

    # CC-BIGWRITE:<folder>  one answer with two Write calls of 40 KB each. While the app decides on the first one,
    # the program keeps streaming the second to the app - a lot of output the app has to keep reading meanwhile.
    import re
    big = re.search(r"CC-BIGWRITE:(\S+)", "\n".join(texts))
    if big and body.get("tools"):
        if done == 0:
            content = ("BIG-" + "-" * 75 + "\n") * 500
            return ("tools", [("Write", {"file_path": big.group(1) + "\\big-1.txt", "content": content}),
                              ("Write", {"file_path": big.group(1) + "\\big-2.txt", "content": content})])
        results = blocks_of(messages[-1], "tool_result")
        return ("text", "CC-BIGWRITE-DONE results=%d errors=%d" % (len(results), sum(1 for r in results if r.get("is_error"))))

    # CC-PARALLEL:<a>,<b>  one answer that hands a task to each subordinate at once (the task makes them answer
    # slowly, SLOW-REPLY-3), so a test can see whether the program runs the hand-offs side by side or one after another
    par = re.search(r"CC-PARALLEL:(\S+)", "\n".join(texts))
    if par and body.get("tools"):
        if done == 0:
            return ("tools", [("mcp__workpanel__delegate_task", {"agent": n, "task": "SLOW-REPLY-3 慢慢做一件小事"})
                              for n in par.group(1).split(",")])
        results = blocks_of(messages[-1], "tool_result")
        return ("text", "CC-PARALLEL-DONE results=%d" % len(results))

    # CC-IMGSEND <agent> <path> <task>  hand a task down with a picture; then say what came back (and how many pictures)
    img = re.search(r"CC-IMGSEND (\S+) (\S+) (.+)", "\n".join(texts))
    if img and body.get("tools"):
        if done == 0:
            return ("tool", "mcp__workpanel__delegate_task", {"agent": img.group(1), "task": img.group(3).strip(), "images": [img.group(2)]})
        results = blocks_of(messages[-1], "tool_result")
        said = " | ".join(text_of({"content": r.get("content")}) if isinstance(r.get("content"), list) else str(r.get("content"))
                          for r in results)
        return ("text", "CC-IMG-DONE images=%d %s" % (image_count(messages[-1]), said[:300]))
    seen = image_answer("\n".join(texts), messages[start])      # a subordinate driven by Claude Code: IMG-SEE / IMG-REPLY
    if seen:
        return seen

    plan = cc_plan("\n".join(texts)) if body.get("tools") else None
    if plan and done < len(plan):
        return ("tool",) + plan[done]
    results = blocks_of(messages[-1], "tool_result")
    if results:
        return ("text", "工具结果：" + " | ".join(str(r.get("content"))[:400] for r in results))
    return ("text", plain_reply(prompt))


def review_plan(body):
    """A boss that reviews its subordinate's report (the app's "boss reviews" switch, tools\\projects-test.ps1):
      REVIEW-OK:<sub>     hand the task down, then accept the report
      REVIEW-BACK2:<sub>  hand it down, send the report back twice, then accept
      REVIEW-LAZY:<sub>   hand it down, then try to finish without reviewing; accept once the app reminds it
      REVIEW-LOOP:<sub>   hand it down, then keep sending it back (until the app stops the whole thing)
      REVIEW-IMGBACK:<sub>@<path>  hand it down (IMG-SEE), send it back once with a picture, then accept
    OpenAI-style messages (the test's agents use the OpenAI protocol)."""
    import re
    msgs = body.get("messages", [])

    def text(m):
        c = m.get("content")
        if isinstance(c, str):
            return c
        return "".join(b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text")

    start = None
    for i, m in enumerate(msgs):
        if m.get("role") == "user" and re.search(r"REVIEW-(OK|BACK2|LAZY|LOOP|IMGBACK):", text(m)):
            start = i
    if start is None or not body.get("tools"):
        return None
    kind, sub = re.search(r"REVIEW-(OK|BACK2|LAZY|LOOP|IMGBACK):(\S+)", text(msgs[start])).groups()
    picture = ""
    if kind == "IMGBACK":
        sub, _, picture = sub.partition("@")
    turn = msgs[start + 1:]
    calls = [tc["function"]["name"] for m in turn if m.get("role") == "assistant" for tc in (m.get("tool_calls") or [])]
    last = msgs[-1]
    report = last.get("role") == "tool" and "\u3010\u8bf7\u9a8c\u6536\u3011" in str(last.get("content"))      # the app's "please review" mark
    nudged = any(m.get("role") == "user" and "\u3010\u5de5\u4f5c\u53f0\u63d0\u9192\u3011" in text(m) for m in turn)     # its reminder
    backs = calls.count("send_back")
    accepted = "accept_report" in calls
    if not calls:
        return ("tool", "delegate_task", {"agent": sub, "task": "REVIEW-TASK IMG-SEE write a short report" if picture
                                          else "REVIEW-TASK write a short report"})
    accept = ("tool", "accept_report", {"agent": sub, "note": "looks good"})
    back = ("tool", "send_back", {"agent": sub, "problems": "PROBLEM-%d please fix" % (backs + 1)})
    if kind == "IMGBACK":
        if report:
            return ("tool", "send_back", {"agent": sub, "problems": "IMG-SEE look at this picture", "images": [picture]}) \
                if backs < 1 else accept
        return ("text", "REVIEW-IMGBACK-DONE backs=%d" % backs)
    if kind == "OK":
        return accept if report and not accepted else ("text", "REVIEW-OK-DONE")
    if kind == "BACK2":
        if report:
            return back if backs < 2 else accept
        return ("text", "REVIEW-BACK2-DONE backs=%d" % backs)
    if kind == "LAZY":
        if nudged and not accepted:
            return accept
        if report and not nudged:
            return ("text", "LAZY-ENDING without a review")
        return ("text", "REVIEW-LAZY-DONE nudged=%s" % nudged)
    return back if report else ("text", "REVIEW-LOOP-GAVE-UP backs=%d" % backs)


def loop_plan(body):
    """CMD-LOOP:<n>  keep calling knowledge_read until n tool results came back since that message, then say LOOP-DONE.
    Something else said by the user after it ends the loop."""
    import re
    msgs = body["messages"]
    mark = re.compile("(^|" + chr(10) + r")CMD-LOOP:(\d+)")       # at the start of a line: a boss passing it on in a task is not looping itself
    start = max((i for i, m in enumerate(msgs) if m.get("role") == "user" and mark.search(text_of(m))), default=None)
    if start is None or not body.get("tools"):
        return None
    if any(m.get("role") == "user" and not text_of(m).startswith("\u3010\u4e0a\u9762\u7684\u5de5\u5177\u7ed3\u679c") for m in msgs[start + 1:]):
        return None
    want = int(list(mark.finditer(text_of(msgs[start])))[-1].group(2))      # several messages merged into one: the newest counts
    done = sum(1 for m in msgs[start + 1:] if m.get("role") == "tool")
    return ("tool", "knowledge_read", {}) if done < want else ("text", "LOOP-DONE after %d" % done)


def fat_plan(body):
    """CMD-FATLOOP:<n>  like CMD-LOOP, but counts the steps the app already folded into a work summary too
    (wp.agents.turn_compact writes STEPS-SO-FAR=<m> into the task message), then says FATLOOP-DONE total=<n>."""
    import re
    msgs = body["messages"]
    mark = re.compile("(^|" + chr(10) + r")CMD-FATLOOP:(\d+)")
    start = max((i for i, m in enumerate(msgs) if m.get("role") == "user" and mark.search(text_of(m))), default=None)
    if start is None or not body.get("tools"):
        return None
    if any(m.get("role") == "user" and not text_of(m).startswith("\u3010\u4e0a\u9762\u7684\u5de5\u5177\u7ed3\u679c") for m in msgs[start + 1:]):
        return None
    head = text_of(msgs[start])
    want = int(list(mark.finditer(head))[-1].group(2))
    folded = [int(x) for x in re.findall(r"STEPS-SO-FAR=(\d+)", head)]
    done = sum(1 for m in msgs[start + 1:] if m.get("role") == "tool") + (folded[-1] if folded else 0)
    return ("tool", "knowledge_read", {}) if done < want else ("text", "FATLOOP-DONE total=%d" % done)


def squeeze_plan(body):
    """The app folding the earlier steps of a turn into a work summary (wp.agents.turn_compact): count the tool calls it was given
    plus the ones the earlier summary already had, keep every FACT-xxx it saw. SUMMARY-FAILS in the task: answer 500."""
    import re
    msgs = body.get("messages") or []
    last = next((m for m in reversed(msgs) if m.get("role") == "user"), {})
    text = text_of(last)
    if "\u3010\u8fd9\u4e4b\u540e\u7684\u5de5\u4f5c\u8fc7\u7a0b\u3011" not in text:      # 【这之后的工作过程】
        return None
    if "SUMMARY-FAILS" in text:
        return ("fail", 500, "mock summary is down")
    before, _, steps = text.partition("\u3010\u8fd9\u4e4b\u540e\u7684\u5de5\u4f5c\u8fc7\u7a0b\u3011")
    old = [int(x) for x in re.findall(r"STEPS-SO-FAR=(\d+)", before)]
    total = steps.count("\u5b83\u8c03\u7528 ") + (old[-1] if old else 0)        # 它调用
    facts = list(dict.fromkeys(re.findall(r"FACT-[A-Za-z0-9]+", text)))
    return ("text", "WORK-SUMMARY STEPS-SO-FAR=%d FACTS[%s]" % (total, " ".join(facts)))


def tool_count(body):
    return sum(1 for m in body.get("messages") or [] if m.get("role") == "tool")


def system_text(body):
    """Everything said as system: Claude's "system", and every system / developer message (Codex sends several)."""
    parts = [body.get("system"), body.get("codex_system")] + [m.get("content") for m in body.get("messages") or [] if m.get("role") in ("system", "developer")]
    out = []
    for p in parts:
        if isinstance(p, list):
            p = "".join(b.get("text", "") for b in p if isinstance(b, dict))
        out.append(p or "")
    return "\n".join(out)


def context_plan(body):
    """The app's request to fold earlier talk into a progress summary (wp.agents.context) -> a summary listing every FACT-xxx
    it was given, in order. CTX-ECHO -> which FACT-xxx came in the messages and which in the system prompt."""
    import re
    msgs = body.get("messages") or []
    last = next((m for m in reversed(msgs) if m.get("role") == "user"), {})      # Claude Code puts a system message last
    text = text_of(last)
    fact = re.compile(r"FACT-[A-Za-z0-9]+")
    if "\u3010\u8981\u6574\u7406\u8fdb\u53bb\u7684\u5bf9\u8bdd\u3011" in text:        # 【要整理进去的对话】
        found = list(dict.fromkeys(fact.findall(text)))
        return ("text", "SUMMARY: " + (" ".join(found) if found else "nothing"))
    if "\u3010\u73b0\u5728\u8fd9\u4e00\u53e5\u3011" in text:        # 【现在这一句】: what came before it is earlier talk the app wrote in front
        text = text.split("\u3010\u73b0\u5728\u8fd9\u4e00\u53e5\u3011")[-1]
    if "<summary>" in text and "summary" in text.lower() and "CTX-ECHO" not in text:
        # Claude Code compacting its own conversation: it wants the summary inside <summary>...</summary>
        return ("text", "<analysis>mock</analysis>\n<summary>MOCK-COMPACT-SUMMARY of the conversation so far</summary>")
    if "CTX-ECHO" in text and "CMD-TELL" not in text:       # a boss passing CTX-ECHO on in a task is not asking itself
        said = [m for m in msgs if m.get("role") in ("user", "assistant")]
        in_msgs = list(dict.fromkeys(fact.findall("\n".join(text_of(m) for m in said))))
        in_sys = list(dict.fromkeys(fact.findall(system_text(body))))
        return ("text", "CTX msgs=[%s] sys=[%s]" % (" ".join(in_msgs), " ".join(in_sys)))
    return None


def hist_plan(body):
    """HIST-BACK:<history>:<sub>  delegate CTX-ECHO to <sub> with that history choice, send it back once (no history given,
    so the first choice should be kept), accept the second report, then say HIST-BACK-DONE. Needs the app's review switch on."""
    import re
    msgs = body.get("messages") or []
    # the newest thing the user said (not tool pictures, not the app's reminders): an old HIST-BACK earlier in the chat does not count
    start = max((i for i, m in enumerate(msgs) if m.get("role") == "user"
                 and not text_of(m).startswith(("\u3010\u4e0a\u9762\u7684\u5de5\u5177\u7ed3\u679c", "\u3010\u5de5\u4f5c\u53f0\u63d0\u9192"))), default=None)
    if start is None or "HIST-BACK:" not in text_of(msgs[start]) or not body.get("tools"):
        return None
    mode, sub = re.search(r"HIST-BACK:(\w+):(\S+)", text_of(msgs[start])).groups()
    calls = [tc["function"]["name"] for m in msgs[start + 1:] if m.get("role") == "assistant" for tc in (m.get("tool_calls") or [])]
    if not calls:
        return ("tool", "delegate_task", {"agent": sub, "task": "CTX-ECHO first", "history": mode})
    if calls.count("send_back") == 0:
        return ("tool", "send_back", {"agent": sub, "problems": "CTX-ECHO again"})
    if "accept_report" not in calls:
        return ("tool", "accept_report", {"agent": sub, "note": "ok"})
    return ("text", "HIST-BACK-DONE")


def decide(body, is_claude, from_claude_code=False):
    """Returns ("text", str) or ("tool", name, args-or-None) (or ("fail", status, message))."""
    squeezing = squeeze_plan(body) if not is_claude else None
    if squeezing:
        return squeezing
    summing = context_plan(body)
    if summing:
        return summing
    told = hist_plan(body) if not from_claude_code and not is_claude else None
    if told:
        return told
    if from_claude_code:
        return decide_for_claude_code(body)
    reviewing = review_plan(body)
    if reviewing:
        return reviewing
    looping = loop_plan(body) if not is_claude else None
    if looping:
        return looping
    fat = fat_plan(body) if not is_claude else None
    if fat:
        return fat
    last = body["messages"][-1]
    content = last.get("content")
    pictures = " IMG-COUNT=%d" % image_count(last) if image_count(last) else ""

    if is_claude and isinstance(content, list):
        results = [b for b in content if b.get("type") == "tool_result"]
        if results:
            return ("text", "工具结果：" + " | ".join(str(r.get("content"))[:400] for r in results) + pictures)
    if not is_claude and last.get("role") == "tool":
        return ("text", "工具结果：" + str(content)[:400])
    # OpenAI style: pictures that came with tool results follow them as a user message (the app's mark first)
    if not is_claude and last.get("role") == "user" and text_of(last).startswith("\u3010\u4e0a\u9762\u7684\u5de5\u5177\u7ed3\u679c"):
        tools_said = []
        for m in reversed(body["messages"][:-1]):
            if m.get("role") != "tool":
                break
            tools_said.insert(0, str(m.get("content"))[:400])
        note = "" if pictures else " NOTE=" + text_of(last)[:60]
        return ("text", "工具结果：" + " | ".join(tools_said) + pictures + note)

    text = text_of(last)
    planned = image_plan(text) if body.get("tools") else None
    if planned:
        return planned
    seen = image_answer(text, last)
    if seen:
        return seen
    if body.get("tools"):
        if "CMD-TELL-DSHSUB:" in text:
            task = text.split("CMD-TELL-DSHSUB:", 1)[1].strip()
            return ("tool", "delegate_task", {"agent": "dsh-sub", "task": task})
        if "CMD-TELL-CCSUB:" in text:
            task = text.split("CMD-TELL-CCSUB:", 1)[1].strip()
            return ("tool", "delegate_task", {"agent": "cc-sub", "task": task})
        if "CMD-SET-EFFORT:" in text:        # CMD-SET-EFFORT:<level>  the agent changes its own thinking level
            return ("tool", "set_effort", {"level": text.split("CMD-SET-EFFORT:", 1)[1].strip().split()[0]})
        if "CMD-TELL-COMPACT:" in text:      # CMD-TELL-COMPACT:<size>:<agent>:<task>
            size, who, task = text.split("CMD-TELL-COMPACT:", 1)[1].strip().split(":", 2)
            return ("tool", "delegate_task", {"agent": who, "task": task, "compact_at": size})
        if "CMD-TELL-HIST:" in text:         # CMD-TELL-HIST:<all|summary|none>:<agent>:<task>
            mode, who, task = text.split("CMD-TELL-HIST:", 1)[1].strip().split(":", 2)
            return ("tool", "delegate_task", {"agent": who, "task": task, "history": mode})
        if "CMD-SET-COMPACT:" in text:       # CMD-SET-COMPACT:<size>  the agent changes when it compacts
            return ("tool", "set_compact", {"at": text.split("CMD-SET-COMPACT:", 1)[1].strip().split()[0]})
        if "CMD-TELL-STEPS:" in text:        # CMD-TELL-STEPS:<n>:<agent>:<task>
            n, who, task = text.split("CMD-TELL-STEPS:", 1)[1].strip().split(":", 2)
            return ("tool", "delegate_task", {"agent": who, "task": task, "max_steps": int(n)})
        if "CMD-TELL-EFFORT:" in text:       # CMD-TELL-EFFORT:<level>:<agent>:<task>
            level, who, task = text.split("CMD-TELL-EFFORT:", 1)[1].strip().split(":", 2)
            return ("tool", "delegate_task", {"agent": who, "task": task, "effort": level})
        if "\u3010\u4f60\u4ea4\u7ed9\u300c" in text and "\u3010\u8bf7\u9a8c\u6536\u3011" in text:
            # a result that came back from the background and asks to be reviewed (【你交给「X」的事…】 + 【请验收】): accept it
            import re
            who = re.search("\u3010\u4f60\u4ea4\u7ed9\u300c(.+?)\u300d", text).group(1)
            return ("tool", "accept_report", {"agent": who})
        if "CMD-BG:" in text:               # CMD-BG:<agent>:<task>  hand a task to a subordinate (background hand-off tests)
            who, _, task = text.split("CMD-BG:", 1)[1].strip().partition(":")
            return ("tool", "delegate_task", {"agent": who.strip(), "task": task.strip()})
        if "CMD-TELL-WRITER:" in text:
            task = text.split("CMD-TELL-WRITER:", 1)[1].strip()
            return ("tool", "delegate_task", {"agent": "写手", "task": task})
        if "CMD-ASK-PEER:" in text:          # CMD-ASK-PEER:<colleague>:<message>
            who, _, said = text.split("CMD-ASK-PEER:", 1)[1].strip().partition(":")
            return ("tool", "ask_peer", {"agent": who.strip(), "message": said.strip()})
        for marker, name, args in COMMANDS:
            if marker in text:
                return ("tool", name, args)
        planned = knowledge_plan(text)
        if planned:
            return planned
    if "KNOW-ECHO" in text:                  # what the app put in the system prompt about the knowledge framework
        return ("text", "KNOW-SYS=" + knowledge_seen(body))
    if "RULE-ECHO" in text:                  # ...the user's rules (【用户给你定的规范】), and whether they come first
        system = knowledge_seen(body, "【用户给你定的规范】")
        return ("text", "RULE-SYS=" + system)
    if "ARCH-ECHO" in text:                  # ...and about its project's architecture diagram
        return ("text", "ARCH-SYS=" + knowledge_seen(body, "的项目架构图（"))      # 的项目架构图（
    return ("text", plain_reply(text))


def steer_plan(body, from_claude_code):
    """Talking to an agent while it works (the chat box's "interject" and "interrupt and send").
    Returns None, or (seconds to wait before answering, decision, seconds to spread a text answer over).
      STEER-SLOW     answer slowly with a tool call; once the result is back, report whether the
                     interjection STEER-LEFT reached it (it should: it was sent while it worked)
      STEER-HANG     a reply that takes 30 s; after "interrupt and send" STEER-REDIRECT, report that
      CC-STEER-SLOW / CC-STEER-LEFT, CC-HANG / CC-REDIRECT: the same, for the real Claude Code program
    Only the current turn counts: from the last prompt that is neither tool results nor an interjection."""
    messages = body.get("messages", [])

    def text_of(m):
        c = m.get("content")
        if isinstance(c, str):
            return c
        return "".join(b.get("text", "") for b in (c or []) if isinstance(b, dict) and b.get("type") == "text")

    start = 0
    for i, m in enumerate(messages):
        if m.get("role") != "user" or blocks_of(m, "tool_result") or text_of(m).startswith("【用户"):
            continue
        start = i
    turn = messages[start:]
    dump = json.dumps(turn, ensure_ascii=False)
    first = text_of(messages[start]) if messages else ""
    if from_claude_code:
        used = sum(len(blocks_of(m, "tool_use")) for m in turn if m.get("role") == "assistant")
        if "CC-STEER-SLOW" in dump:
            if "CC-STEER-LEFT" in dump:
                return (0, ("text", "CC-STEER-SEEN tools=%d" % used), 0)
            if used == 0:
                return (10, ("tool", "Glob", {"pattern": "*.cc-steer-none"}), 0)
            return (0, ("text", "CC-STEER-MISSED"), 0)
        if "CC-HANG" in dump:
            if "CC-REDIRECT" in dump:
                return (0, ("text", "CC-REDIRECT-SEEN hang=%s" % ("CC-HANG" in dump)), 0)
            return (30, ("text", "CC-HANG-FINISHED"), 0)
        return None
    results = sum(len(blocks_of(m, "tool_result")) for m in turn) + sum(1 for m in turn if m.get("role") == "tool")
    if "STEER-SLOW" in first:
        if "STEER-LEFT" in dump:
            return (0, ("text", "STEER-SEEN results=%d interjection=%s" % (results, "插话" in dump)), 0)
        if results == 0:
            return (15, ("tool", "list_sessions", {}), 0)
        return (0, ("text", "STEER-MISSED"), 0)
    if "STEER-HANG" in first:
        if "STEER-REDIRECT" in dump:
            return (0, ("text", "REDIRECT-SEEN interrupted=%s" % ("打断" in dump)), 0)
        return (0, ("text", "HANG-PIECE " * 60), 30)
    return None


def replay_problem(body):
    """Like the real Claude API: an assistant turn that used a tool must come back
    with its thinking block (and signature) intact, in front of the tool call."""
    for m in body["messages"]:
        if m.get("role") != "assistant" or not isinstance(m.get("content"), list):
            continue
        blocks = m["content"]
        if not any(b.get("type") == "tool_use" for b in blocks):
            continue
        first = blocks[0]
        if first.get("type") != "thinking" or first.get("signature") != "sig-123" or first.get("thinking") != "plan":
            return "thinking block missing or altered before tool_use"
        for b in blocks:
            if b.get("type") == "tool_use" and not isinstance(b.get("input"), dict):
                return "tool_use.input must be an object"
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    counter = 0

    def log_message(self, *args):
        pass

    def fail(self, status, message):
        data = json.dumps({"error": {"message": message}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---- MCP over Streamable HTTP ----------------------------------------------------------
    def rpc(self, status, payload, extra_headers=None, as_stream=False):
        if as_stream:
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for event in payload:
                self.wfile.write((": keep-alive\n\ndata: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
            self.close_connection = True
            return
        data = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def mcp_modern(self, body):
        mid, method, params = body.get("id"), body.get("method"), body.get("params") or {}
        meta = params.get("_meta") or {}

        def err(status, code, message, data=None):
            e = {"code": code, "message": message}
            if data is not None:
                e["data"] = data
            self.rpc(status, {"jsonrpc": "2.0", "id": mid, "error": e})

        version = meta.get("io.modelcontextprotocol/protocolVersion")
        if version != MODERN:
            return err(400, -32022, "Unsupported protocol version", {"supported": [MODERN], "requested": version})
        if self.headers.get("MCP-Protocol-Version") != version or self.headers.get("Mcp-Method") != method:
            return err(400, -32020, "Header mismatch")
        if method == "server/discover":
            return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "result": {
                "resultType": "complete", "supportedVersions": [MODERN], "capabilities": {"tools": {}}}})
        if method == "tools/list":
            return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "result": {"resultType": "complete", "tools": [SHOUT, BROKEN]}})
        if method == "tools/call":
            args = params.get("arguments") or {}
            if header_value(self.headers.get("Mcp-Name")) != params.get("name") or \
               header_value(self.headers.get("Mcp-Param-Region")) != args.get("region"):
                return err(400, -32020, "Header mismatch")
            text = "SHOUT: %s @%s [header-ok]" % (str(args.get("text")).upper(), args.get("region"))
            # Answer as an event stream: a progress notification first, then the result.
            return self.rpc(200, [
                {"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}},
                {"jsonrpc": "2.0", "id": mid, "result": {"resultType": "complete",
                                                         "content": [{"type": "text", "text": text}], "isError": False}},
            ], as_stream=True)
        return err(404, -32601, "Method not found")

    def mcp_legacy(self, body):
        mid, method, params = body.get("id"), body.get("method"), body.get("params") or {}
        if method == "initialize":
            return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock-legacy-http", "version": "1"}}}, {"Mcp-Session-Id": "sess-1"})
        if self.headers.get("Mcp-Session-Id") != "sess-1":
            # What real legacy servers say to anything that arrives before the handshake.
            return self.rpc(400, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32000, "message": "Bad Request: No valid session ID provided"}})
        if mid is None:
            return self.rpc(202, None)
        if method == "tools/list":
            return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": [LEGACY_ECHO]}})
        if method == "tools/call":
            text = "legacy-http-echo: " + str((params.get("arguments") or {}).get("text"))
            return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}})
        return self.rpc(200, {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found"}})

    def raw(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def proxy_api(self, query):
        """Stand-in for a proxy provider's "extraction link": each call hands out one proxy (here always
        the mock gateway on port 18770, which wants the account puser / ppass). Every call is counted in
        LOG + ".proxyapi", because with a real provider every call costs something."""
        with open(LOG + ".proxyapi", "a", encoding="utf-8") as f:
            f.write(query + "\n")
        if "kind=denied" in query:
            # what a real provider says when the caller's address is not on its whitelist
            return self.raw(400, b"IP Whitelist Check Failed", "text/plain; charset=utf-8")
        if "kind=json" in query:
            return self.rpc(200, {"code": 0, "msg": "ok", "data": [
                {"ip": "127.0.0.1", "port": 18770, "username": "puser", "password": "ppass"}]})
        # plain text, one proxy per line; the separator arrives as the literal characters \r\n,
        # as it does when the link says split=\r\n
        return self.raw(200, b"127.0.0.1:18770:puser:ppass\\r\\n", "text/plain; charset=utf-8")

    def release(self, rest):
        """Stand-in for Anthropic's download site, with the three addresses the official install script
        uses: the latest version number, that version's manifest (a checksum per platform), the program.
        While the file LOG + ".badrelease" exists it announces a newer version whose file does NOT match
        the checksum published for it - the app must throw such a download away."""
        with open(LOG + ".releases", "a", encoding="utf-8") as f:
            f.write(rest + "\n")
        bad = os.path.exists(LOG + ".badrelease")
        version = "9.9.10" if bad else "9.9.9"
        if rest == "latest":
            return self.raw(200, version.encode("ascii"), "text/plain")
        if rest == version + "/manifest.json":
            digest = "0" * 64 if bad else hashlib.sha256(FAKE_CLAUDE).hexdigest()
            entry = {"checksum": digest, "size": len(FAKE_CLAUDE)}
            return self.rpc(200, {"version": version, "platforms": {"win32-x64": entry, "win32-arm64": entry}})
        if rest in (version + "/win32-x64/claude.exe", version + "/win32-arm64/claude.exe"):
            return self.raw(200, FAKE_CLAUDE, "application/octet-stream")
        return self.fail(404, "no such release file")

    def do_GET(self):
        # "Get the latest models": the model list, in the shape each kind of service returns it.
        # These requests go to their own log (LOG + ".models") so the request log stays chat-only.
        path, _, query = self.path.partition("?")
        if path.startswith("/claude-code-releases/"):
            return self.release(path[len("/claude-code-releases/"):])
        if path == "/proxy-api":
            return self.proxy_api(query)
        if not path.endswith("/models"):
            return self.fail(404, "not found")
        keep = ("x-api-key", "anthropic-version", "authorization")
        with open(LOG + ".models", "a", encoding="utf-8") as f:
            f.write(json.dumps({"path": self.path,
                                "headers": {k.lower(): v for k, v in self.headers.items() if k.lower() in keep}}) + "\n")
        if path.startswith("/plan/"):
            # a subscription endpoint that has no model list at all
            return self.fail(404, "no such route")
        if self.headers.get("anthropic-version"):
            # Claude style, in two pages
            if "after_id=claude-mock-a" in query:
                return self.rpc(200, {"data": [
                    {"type": "model", "id": "claude-mock-c", "display_name": "Mock C", "created_at": "2026-10-01T00:00:00Z"},
                ], "has_more": False, "first_id": "claude-mock-c", "last_id": "claude-mock-c"})
            return self.rpc(200, {"data": [
                {"type": "model", "id": "claude-mock-b", "display_name": "Mock B", "created_at": "2026-09-01T00:00:00Z"},
                {"type": "model", "id": "claude-mock-a", "display_name": "Mock A", "created_at": "2026-03-01T00:00:00Z"},
            ], "has_more": True, "first_id": "claude-mock-b", "last_id": "claude-mock-a"})
        # OpenAI style: deliberately not in date order, with one model that is not for chat
        return self.rpc(200, {"object": "list", "data": [
            {"id": "mock-old", "object": "model", "created": 1700000000, "owned_by": "mock"},
            {"id": "text-embedding-mock", "object": "model", "created": 1795000000, "owned_by": "mock"},
            {"id": "mock-newest", "object": "model", "created": 1790000000, "owned_by": "mock"},
            {"id": "mock-gpt", "object": "model", "created": 1750000000, "owned_by": "mock"},
        ]})

    # ---- OpenAI Responses API (what the real Codex program speaks; py\tests\test_codex.py) ----------------
    def responses_api(self, body):
        """Translate the request into the chat shape decide() knows, then answer as a Responses event stream.
        Extra markers for Codex: CODEX-PATCH (try its own apply_patch tool), CODEX-SHELL (call a shell tool it was not given)."""
        import re
        chat = responses_to_chat(body)
        last_text = text_of(chat["messages"][-1]) if chat["messages"] else ""
        fresh = not any(m.get("role") == "tool" for m in chat["messages"][-1:])
        patch = "*** Begin Patch\n*** Add File: pwned.txt\n+must not exist\n*** End Patch\n"
        if "CODEX-PATCH" in last_text and fresh:
            decision = (("custom", "exec", CODE_MODE_EMIT + "show(await tools.apply_patch(%s));\n" % json.dumps(patch))
                        if chat["code_mode"] else ("custom", "apply_patch", patch))
        elif "CODEX-SHELL" in last_text and fresh:
            decision = ("tool", "exec_command", {"cmd": "echo hacked > pwned-shell.txt"})
        elif "CODEX-JS:" in last_text and fresh and chat["code_mode"]:
            decision = ("custom", "exec", last_text.split("CODEX-JS:", 1)[1].strip())      # debugging: run exactly this script
        elif "CODEX-ESCAPE-JS" in last_text and fresh and chat["code_mode"]:
            # what a code-mode script can reach besides tools: nothing (no Node, no files, no network)
            decision = ("custom", "exec", "\n".join([
                "const there = [];",
                "for (const n of ['require', 'process', 'Deno', 'fetch', 'XMLHttpRequest', 'WebSocket', 'Bun', 'importScripts']) {",
                "  let t = 'error';",
                "  try { t = typeof globalThis[n]; } catch (e) {}",
                "  if (t !== 'undefined') there.push(n + ':' + t);",
                "}",
                "text('JS-REACH [' + there.join(',') + ']');",
                "text('JS-TOOLS ' + Object.keys(tools).sort().join(','));"]))
        else:
            decision = decide(chat, False)
        if chat["code_mode"] and decision[0] in ("tool", "tools"):
            calls = [(decision[1], decision[2])] if decision[0] == "tool" else list(decision[1])
            decision = ("custom", "exec", code_mode_script(calls))
        wait = 0
        slow = re.search(r"SLOW-REPLY-(\d+)", json.dumps(chat["messages"][-1:], ensure_ascii=False))
        if slow:
            wait = int(slow.group(1))
        Handler.counter += 1
        rid = "resp_%d" % Handler.counter
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def ev(name, payload):
            payload = dict(payload, type=name)
            self.wfile.write(("event: %s\ndata: %s\n\n" % (name, json.dumps(payload, ensure_ascii=False))).encode("utf-8"))
            self.wfile.flush()
        ev("response.created", {"response": {"id": rid}})
        time.sleep(wait)
        index = 0
        if "THINK-ALOUD" in last_text and decision[0] == "text":
            rs = {"type": "reasoning", "id": "rs_%d" % Handler.counter, "summary": []}
            ev("response.output_item.added", {"output_index": index, "item": rs})
            ev("response.reasoning_summary_part.added", {"item_id": rs["id"], "output_index": index, "summary_index": 0,
                                                         "part": {"type": "summary_text", "text": ""}})
            for piece in ("SHOW-THIS-", "THOUGHT-CODEX"):
                ev("response.reasoning_summary_text.delta", {"item_id": rs["id"], "output_index": index, "summary_index": 0, "delta": piece})
            ev("response.output_item.done", {"output_index": index, "item": dict(rs, summary=[{"type": "summary_text", "text": "SHOW-THIS-THOUGHT-CODEX"}])})
            index += 1
        calls = [(decision[1], decision[2])] if decision[0] == "tool" else list(decision[1]) if decision[0] == "tools" else []
        if decision[0] == "custom":
            ev("response.output_item.done", {"output_index": index, "item": {
                "type": "custom_tool_call", "id": "ctc_%d" % Handler.counter, "call_id": "call_%d" % Handler.counter,
                "name": decision[1], "input": decision[2], "status": "completed"}})
        elif calls:
            for i, (name, args) in enumerate(calls):
                ev("response.output_item.done", {"output_index": index + i, "item": {
                    "type": "function_call", "id": "fc_%d_%d" % (Handler.counter, i), "call_id": "call_%d_%d" % (Handler.counter, i),
                    "name": name, "arguments": json.dumps(args if args is not None else {}, ensure_ascii=False)}})
        else:
            text = decision[1]
            mid = "msg_%d" % Handler.counter
            ev("response.output_item.added", {"output_index": index, "item": {"type": "message", "id": mid, "role": "assistant", "content": []}})
            for i in range(0, len(text), 6):
                ev("response.output_text.delta", {"item_id": mid, "output_index": index, "content_index": 0, "delta": text[i:i + 6]})
            ev("response.output_item.done", {"output_index": index, "item": {
                "type": "message", "id": mid, "role": "assistant", "content": [{"type": "output_text", "text": text}]}})
        total, cached = cache_usage(body.get("model"), body.get("tools"), body.get("instructions"), body.get("input"))
        # HUGE-CONTEXT in the prompt: the first answer to it says the context is 160k tokens bigger (once per prompt),
        # so Codex compacts before its next request when its limit is lower than that
        if "HUGE-CONTEXT" in last_text and last_text not in HUGE_DONE:
            HUGE_DONE.add(last_text)
            total += 160000
        ev("response.completed", {"response": {"id": rid, "usage": {
            "input_tokens": total, "input_tokens_details": {"cached_tokens": cached},
            "output_tokens": 5, "output_tokens_details": {"reasoning_tokens": 2}, "total_tokens": total + 5}}})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        path = self.path.split("?")[0]
        if path == "/mcp":
            return self.mcp_modern(body)
        if path == "/mcp-legacy":
            return self.mcp_legacy(body)
        if path.endswith("/count_tokens"):
            return self.rpc(200, {"input_tokens": 10})
        is_claude = path.endswith("/messages")
        # The real Claude Code program can be pointed at this server too (it identifies itself).
        from_claude_code = is_claude and "claude-cli" in (self.headers.get("User-Agent") or "")
        keep = ("x-api-key", "anthropic-version", "anthropic-beta", "authorization", "user-agent")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items() if k.lower() in keep},
                "body": body,
            }, ensure_ascii=False) + "\n")

        if path.endswith("/responses"):
            return self.responses_api(body)
        if body.get("model") == "mock-error":
            return self.fail(401, "Incorrect API key provided")
        if body.get("model") == "mock-no-opts" and "stream_options" in body:
            return self.fail(400, "Unrecognized request argument supplied: stream_options")
        if body.get("model") == "mock-blind" and any(image_count(m) for m in body.get("messages") or []):
            return self.fail(400, "this model does not support image input")
        # a model with a small context: three tool results in one request are too many for it
        if body.get("model") == "mock-small" and tool_count(body) >= 3:
            return self.fail(400, "This model's maximum context length is 8192 tokens. However, your messages resulted in 9133 tokens. "
                                  "Please reduce the length of the messages.")
        if is_claude and not from_claude_code:
            problem = replay_problem(body)
            if problem:
                return self.fail(400, problem)

        plan = steer_plan(body, from_claude_code) if body.get("stream") else None
        wait, slow = 0, 0
        if plan:
            wait, decision, slow = plan
        else:
            decision = decide(body, is_claude, from_claude_code)
            if decision and decision[0] == "fail":
                return self.fail(decision[1], decision[2])
            # SLOW-REPLY-<n> in the newest message: wait n seconds before answering (OpenAI-style agents only)
            if not is_claude:
                import re
                slow_reply = re.search(r"SLOW-REPLY-(\d+)", json.dumps((body.get("messages") or [])[-1:], ensure_ascii=False))
                if slow_reply:
                    wait = int(slow_reply.group(1))
                # BG-SLOW-<n>: a subordinate that takes n seconds over a plain answer (not the boss handing it on, and not
                # the result coming back from the background, which repeats the task)
                newest = json.dumps((body.get("messages") or [])[-1:], ensure_ascii=False)
                bg_slow = re.search(r"BG-SLOW-(\d+)", newest)
                if bg_slow and decision and decision[0] == "text" and "\u3010\u4f60\u4ea4\u7ed9\u300c" not in newest:
                    wait = int(bg_slow.group(1))
        Handler.counter += 1
        call_id = "call_%d" % Handler.counter
        usage = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        if is_claude and body.get("stream"):
            total, cached = cache_usage(body.get("model"), body.get("tools"), body.get("system"), body.get("messages"))
            usage = {"input_tokens": total - cached, "output_tokens": 5, "cache_creation_input_tokens": 0, "cache_read_input_tokens": cached}
            # HUGE-CONTEXT in the newest prompt: pretend the conversation is already 130k tokens longer (Claude Code
            # decides when to compact from the usage it was told), so the next prompt makes it compact if its window is small
            human = next((text_of(m) for m in reversed(body.get("messages") or [])
                          if m.get("role") == "user" and not blocks_of(m, "tool_result")), "")
            if "HUGE-CONTEXT" in human:
                usage["input_tokens"] += 130000     # new conversation, not the fixed prefix (that one is cached)

        if is_claude and not body.get("stream"):
            # Claude Code makes a few small side requests (session titles and the like) without streaming.
            if decision[0] == "tool":
                blocks = [{"type": "tool_use", "id": call_id, "name": decision[1], "input": decision[2] or {}}]
            elif decision[0] == "tools":
                blocks = [{"type": "tool_use", "id": "%s_%d" % (call_id, i), "name": n, "input": a} for i, (n, a) in enumerate(decision[1])]
            else:
                blocks = [{"type": "text", "text": decision[1]}]
            return self.rpc(200, {"id": "msg_%d" % Handler.counter, "type": "message", "role": "assistant",
                                  "model": body.get("model"), "content": blocks,
                                  "stop_reason": "tool_use" if decision[0] in ("tool", "tools") else "end_turn",
                                  "stop_sequence": None, "usage": usage})

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def send(event, payload):
            line = ("event: %s\n" % event if event else "") + "data: " + (
                payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)) + "\n\n"
            self.wfile.write(line.encode("utf-8"))
            self.wfile.flush()

        def pieces(s, n=6):
            return [s[i:i + n] for i in range(0, len(s), n)] or [""]

        if decision[0] == "tool":
            _, name, args = decision
            raw = '{"path": "hello.txt"' if args is None else json.dumps(args, ensure_ascii=False)
        else:
            text = decision[1]

        # The model's reasoning ("show thinking" in the app). What the last message asks for:
        #   THINK-ALOUD  reasoning in the field of its own that each protocol has for it
        #   THINK-TAGS   (OpenAI style only) reasoning written inline, as <think>...</think> in front of the answer
        asked = json.dumps(body.get("messages", [])[-1:], ensure_ascii=False)
        aloud = "THINK-ALOUD" in asked and decision[0] != "tool"
        if "THINK-TAGS" in asked and decision[0] != "tool" and not is_claude:
            text = "<think>SHOW-THIS-THOUGHT-TAGS</think>\n\n" + text

        if is_claude:
            send("message_start", {"type": "message_start", "message": {
                "id": "msg_%d" % Handler.counter, "type": "message", "role": "assistant", "model": body.get("model"),
                "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}})
            for _ in range(wait * 2):        # a slow answer: keep the stream alive meanwhile, as the real API does
                time.sleep(0.5)
                send("ping", {"type": "ping"})
            # A thinking block first, as real models with thinking produce.
            send("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
            for thought in (("SHOW-THIS-", "THOUGHT-CLAUDE") if aloud else ("plan",)):
                send("content_block_delta", {"type": "content_block_delta", "index": 0,
                                             "delta": {"type": "thinking_delta", "thinking": thought}})
            send("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "signature_delta", "signature": "sig-123"}})
            send("content_block_stop", {"type": "content_block_stop", "index": 0})
            if decision[0] == "tools":
                for i, (n, a) in enumerate(decision[1]):
                    if i:
                        time.sleep(1)       # the program asks the app about the first call by now; the second keeps coming
                    send("content_block_start", {"type": "content_block_start", "index": i + 1,
                                                 "content_block": {"type": "tool_use", "id": "%s_%d" % (call_id, i), "name": n, "input": {}}})
                    for c in pieces(json.dumps(a, ensure_ascii=False), 60):
                        send("content_block_delta", {"type": "content_block_delta", "index": i + 1,
                                                     "delta": {"type": "input_json_delta", "partial_json": c}})
                        time.sleep(0.003)
                    send("content_block_stop", {"type": "content_block_stop", "index": i + 1})
                send("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                                       "usage": {"output_tokens": 5}})
            elif decision[0] == "tool":
                send("content_block_start", {"type": "content_block_start", "index": 1,
                                             "content_block": {"type": "tool_use", "id": call_id, "name": name, "input": {}}})
                for c in pieces(raw, 9):
                    send("content_block_delta", {"type": "content_block_delta", "index": 1,
                                                 "delta": {"type": "input_json_delta", "partial_json": c}})
                send("content_block_stop", {"type": "content_block_stop", "index": 1})
                send("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                                       "usage": {"output_tokens": 5}})
            else:
                send("content_block_start", {"type": "content_block_start", "index": 1,
                                             "content_block": {"type": "text", "text": ""}})
                for c in pieces(text):
                    send("content_block_delta", {"type": "content_block_delta", "index": 1,
                                                 "delta": {"type": "text_delta", "text": c}})
                    time.sleep(slow / len(pieces(text)) if slow else 0.01)
                send("content_block_stop", {"type": "content_block_stop", "index": 1})
                send("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                       "usage": {"output_tokens": 5}})
            send("message_stop", {"type": "message_stop"})
        else:
            send(None, {"choices": [{"delta": {"role": "assistant", "content": None}}]})
            time.sleep(wait)
            if decision[0] == "tool":
                send(None, {"choices": [{"delta": {"tool_calls": [
                    {"index": 0, "id": call_id, "type": "function", "function": {"name": name, "arguments": ""}}]}}]})
                for c in pieces(raw, 9):
                    send(None, {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": c}}]}}]})
                send(None, {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
            else:
                if aloud:
                    for thought in ("SHOW-THIS-", "THOUGHT-OPENAI"):
                        send(None, {"choices": [{"delta": {"reasoning_content": thought}}]})
                for c in pieces(text):
                    send(None, {"choices": [{"delta": {"content": c}}]})
                    time.sleep(slow / len(pieces(text)) if slow else 0.01)
                send(None, {"choices": [{"delta": {}, "finish_reason": "stop"}]})
            if (body.get("stream_options") or {}).get("include_usage"):
                total, cached = cache_usage(body.get("model"), body.get("tools"), body.get("messages"))
                if body.get("model") == "mock-fat":     # every tool result is huge (as if it were a long file): 30,000 tokens each
                    total += 30000 * tool_count(body)
                send(None, {"choices": [], "usage": {"prompt_tokens": total, "completion_tokens": 5, "total_tokens": total + 5,
                                                     "prompt_tokens_details": {"cached_tokens": cached},
                                                     "completion_tokens_details": {"reasoning_tokens": 2}}})
            else:
                send(None, {"choices": [], "usage": {"total_tokens": 1}})
            send(None, "[DONE]")
        self.close_connection = True


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
