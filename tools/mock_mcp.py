# A tiny MCP server over stdio, used only by tools\uitest.ps1.
#   python mock_mcp.py           -> legacy protocol (initialize handshake, 2025-11-25 and earlier)
#   python mock_mcp.py modern    -> modern protocol (2026-07-28: no handshake, per-request _meta)
import json, sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "legacy"
MODERN = "2026-07-28"
ECHO = {"name": "echo", "description": "Echo the text back",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}}
SECOND = {"name": "second.page-tool", "description": "Only here to prove pagination works",
          "inputSchema": {"type": "object"}}


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


initialized = False
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:
        continue                                    # a notification: nothing to answer

    def ok(result):
        send({"jsonrpc": "2.0", "id": mid, "result": result})

    def err(code, message, data=None):
        e = {"code": code, "message": message}
        if data is not None:
            e["data"] = data
        send({"jsonrpc": "2.0", "id": mid, "error": e})

    args = params.get("arguments") or {}

    if MODE == "modern":
        meta = params.get("_meta") or {}
        if method == "initialize":
            err(-32601, "Method not found. This server supports protocol versions: " + MODERN)
            continue
        version = meta.get("io.modelcontextprotocol/protocolVersion")
        if version != MODERN or "io.modelcontextprotocol/clientCapabilities" not in meta:
            err(-32022, "Unsupported protocol version", {"supported": [MODERN], "requested": version})
            continue
        if method == "server/discover":
            ok({"resultType": "complete", "supportedVersions": [MODERN], "capabilities": {"tools": {}},
                "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "mock-modern", "version": "1"}},
                "instructions": "modern mock"})
        elif method == "tools/list":
            ok({"resultType": "complete", "tools": [ECHO]})
        elif method == "tools/call" and params.get("name") == "echo":
            ok({"resultType": "complete", "content": [{"type": "text", "text": "modern-echo: " + str(args.get("text"))}],
                "isError": False})
        else:
            err(-32601, "Method not found")
    else:
        if method == "initialize":
            initialized = True
            ok({"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                "serverInfo": {"name": "mock-legacy", "version": "1"}, "instructions": "legacy mock"})
        elif not initialized:
            err(-32601, "Method not found")          # e.g. the client's server/discover probe
        elif method == "tools/list":
            if params.get("cursor") == "p2":
                ok({"tools": [SECOND]})
            else:
                ok({"tools": [ECHO], "nextCursor": "p2"})
        elif method == "tools/call" and params.get("name") == "echo":
            ok({"content": [{"type": "text", "text": "echo: " + str(args.get("text"))}]})
        elif method == "ping":
            ok({})
        else:
            err(-32601, "Method not found")
