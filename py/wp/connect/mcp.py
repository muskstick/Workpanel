"""
MCP 客户端（同 C# Mcp）。MCP 是让 AI 使用外部工具的一套通用协议：一个“MCP 服务”提供若干工具，
这里负责连上它、读出工具清单、替 AI 调用工具。连接方式有两种：在本机启动一个程序（mcp_stdio），或连接一个网址（mcp_http）。

服务的设置是 config.json 里 McpServers 的一项（字段同 C# McpServer；Env、Headers 加密保存，用 secret.get 读）。
连接、状态、工具清单是运行时的东西，放在 k.runtime["mcp"]，不存盘：
    state(k, server) -> {"State": "Idle"|"Connecting"|"Connected"|"Failed", "Status": 说明, "Tools": [...], "Instructions": ""}
状态变了会 k.bus.emit("mcp-changed")。

给引擎用的：
    tools_for(k, agent) -> [{"name", "description", "parameters", "server_id"}]   这个主体能用的工具（会先把没连上的连上）
    call(k, server_id, name, args, cancel=None, agent=None, ctx=None) -> {"text", "is_error", "brief"}
        调用（给了 agent 时再查授权、不是 AutoApprove 的服务先弹框问；引擎的 tools 自己问过了就不给 agent）
    call_ex(...)    同上，被停止时不抛出，交回 "stopped": True
    find(k, exposed_name) -> (server, tool)
"""
import json
import re
import threading
import zlib

from wp.connect import confirm, mcp_base, mcp_http, mcp_stdio
from wp.core import model, secret

MAX_RESULT_CHARS = 60000
MODERN_VERSION = mcp_base.MODERN_VERSION
LEGACY_VERSION = mcp_base.LEGACY_VERSION


def _rt(k):
    return k.runtime.setdefault("mcp", {"live": {}, "connecting": {}, "state": {}, "lock": threading.RLock()})


def _emit(k):
    try:
        k.bus.emit("mcp-changed")
    except Exception:
        pass


def parse_pairs(text, separator):
    return mcp_stdio.parse_pairs(text, separator)


def servers(k):
    return model.cfg(k).setdefault("McpServers", [])


def find_server(k, server_id):
    for s in servers(k):
        if s.get("Id") == server_id:
            return s
    return None


def state(k, server) -> dict:
    st = _rt(k)["state"]
    sid = server.get("Id") if isinstance(server, dict) else server
    return st.setdefault(sid, {"State": "Idle", "Status": "还没有连接", "Tools": [], "Instructions": ""})


def is_connected(k, server) -> bool:
    return server.get("Id") in _rt(k)["live"]


def summary(server) -> str:
    if server.get("Transport") == "http":
        return server.get("Url") or ""
    return ((server.get("Command") or "") + " " + " ".join(server.get("Args") or [])).strip()


# ───────────────────────── 连接 ─────────────────────────

def connect(k, server, cancel=None) -> bool:
    """
    连上服务并读出工具清单；已经连着就直接返回 True。失败时原因写在 state(k, server)["Status"] 里。
    同时有几处要连，只连一次。连接本身不跟任何一个调用方走：某个调用方不等了（cancel），只结束它自己的等待。
    会等连接结束（最长约三分钟），所以不要在界面线程里调用。
    """
    rt = _rt(k)
    sid = server.get("Id")
    with rt["lock"]:
        if sid in rt["live"]:
            return True
        attempt = rt["connecting"].get(sid)
        if attempt is None:
            attempt = {"done": threading.Event(), "ok": False, "stop": threading.Event()}
            rt["connecting"][sid] = attempt
            st = state(k, server)
            st["State"] = "Connecting"
            st["Status"] = "正在连接…" if server.get("Transport") == "http" else "正在启动程序并连接…（第一次可能要下载，会慢一些）"
            threading.Thread(target=_connect_worker, args=(k, server, attempt), name="mcp-connect", daemon=True).start()
    _emit(k)
    while not attempt["done"].wait(0.2):
        if cancel is not None and cancel.is_set():
            return False
    return attempt["ok"]


ensure = connect


def connect_async(k, server, done=None):
    """在后台连（界面上的“连接”按钮用）。连完调用 done(ok)（在后台线程上）。"""
    def run():
        ok = connect(k, server)
        if done is not None:
            done(ok)
    threading.Thread(target=run, name="mcp-connect-ui", daemon=True).start()


def _connect_worker(k, server, attempt):
    rt = _rt(k)
    sid = server.get("Id")
    stop = attempt["stop"]
    conn = None
    st = state(k, server)
    try:
        if server.get("Transport") == "http":
            conn = mcp_http.HttpConnection(server, secret.get(server, "Headers"))
        else:
            conn = mcp_stdio.StdioConnection(server, secret.get(server, "Env"))
        conn.on_closed = lambda reason, c=conn: _on_closed(k, server, c, reason)
        conn.open(stop)
        tools, skipped = conn.list_tools(stop)
        if stop.is_set():
            raise mcp_base.CancelledError()     # 断开发生在最后一个答复之后：不能再把它当成连上了
        _name_tools(k, server, tools)
        with rt["lock"]:
            st["Tools"] = tools
            st["Instructions"] = conn.instructions or ""
            rt["live"][sid] = conn
            st["State"] = "Connected"
            st["Status"] = (f"已连接 · {len(tools)} 个工具 · {'新版' if conn.modern else '旧版'}协议 {conn.version}" +
                            (f" · 有 {skipped} 个工具的定义不合规，已忽略" if skipped else ""))
        attempt["ok"] = True
    except BaseException as ex:  # noqa: B902  连接失败的原因都要写进状态里
        if conn is not None:
            conn.dispose()
        # 用户点了断开（或删了这个服务、程序在退出）：断开那边已经把状态改好了，这里什么都不动
        if not stop.is_set():
            st["Tools"] = []
            st["State"] = "Failed"
            cancelled = type(ex).__name__ == "CancelledError"
            st["Status"] = "连接失败：" + ("已取消" if cancelled else (str(ex) or type(ex).__name__))
        attempt["ok"] = False
    finally:
        with rt["lock"]:
            if rt["connecting"].get(sid) is attempt:
                del rt["connecting"][sid]
        attempt["done"].set()
        _emit(k)


def _on_closed(k, server, conn, reason):
    rt = _rt(k)
    sid = server.get("Id")
    with rt["lock"]:
        if rt["live"].get(sid) is not conn:
            return
        del rt["live"][sid]
        st = state(k, server)
        st["Tools"] = []
        st["State"] = "Failed"
        st["Status"] = "连接已断开：" + reason
    _emit(k)


def disconnect(k, server):
    rt = _rt(k)
    sid = server.get("Id")
    with rt["lock"]:
        attempt = rt["connecting"].pop(sid, None)       # 紧接着再点“连接”时重新连，不去等这个已经叫停的
        conn = rt["live"].pop(sid, None)
        st = state(k, server)
        st["Tools"] = []
        st["State"] = "Idle"
        st["Status"] = "还没有连接"
    if attempt is not None:
        attempt["stop"].set()
    if conn is not None:
        threading.Thread(target=conn.dispose, name="mcp-dispose", daemon=True).start()
    _emit(k)


def dispose_all(k):
    """工作台要退出了：关掉由工作台启动的外部服务程序，不留后台进程。"""
    rt = _rt(k)
    with rt["lock"]:
        attempts = list(rt["connecting"].values())
        rt["connecting"].clear()
        conns = list(rt["live"].values())
        rt["live"].clear()
        for st in rt["state"].values():
            st["Tools"] = []
            st["State"] = "Idle"
            st["Status"] = "还没有连接"
    for a in attempts:
        a["stop"].set()
    threads = [threading.Thread(target=c.dispose, daemon=True) for c in conns]
    for t in threads:
        t.start()
    for t in threads:
        t.join(3)


# ───────────────────────── 工具命名 ─────────────────────────

def _name_tools(k, server, tools):
    """模型看到的工具名：mcp__服务__工具。只含字母数字下划线和连字符，最长 64 个字符。"""
    sid = server.get("Id") or "000000"
    slug = re.sub(r"[^A-Za-z0-9_-]", "", server.get("Name") or "").lower()
    if not slug:
        slug = "s" + sid[:6]
    slug = slug[:20]
    # 两个服务的名字清洗后一样时，用 id 区分
    for other in servers(k):
        if other is server or other.get("Id") == sid:
            continue
        if any((t.get("ExposedName") or "").startswith(f"mcp__{slug}__") for t in state(k, other)["Tools"]):
            slug += "-" + sid[:4]
            break
    used = set()
    for t in tools:
        name = f"mcp__{slug}__{re.sub(r'[^A-Za-z0-9_-]', '_', t['Name'])}"
        if len(name) > 64:
            name = name[:56] + "_" + f"{zlib.crc32(t['Name'].encode('utf-8')) % 10000000:07d}"
        unique, i = name, 2
        while unique in used:
            unique = name[:61] + "_" + str(i)
            i += 1
        used.add(unique)
        t["ExposedName"] = unique


def display(tool) -> str:
    title = tool.get("Title")
    return tool["Name"] if not title or title == tool["Name"] else f"{title}（{tool['Name']}）"


def find(k, exposed_name):
    """按模型给的工具名找到对应的服务和工具；找不到返回 (None, None)。"""
    for s in servers(k):
        for t in state(k, s)["Tools"]:
            if t.get("ExposedName") == exposed_name:
                return s, t
    return None, None


def is_mcp(name) -> bool:
    return bool(name) and name.startswith("mcp__")


def servers_for(k, agent):
    """这个主体当前可以用的 MCP 服务（已启用，并且用户授权给了它）。"""
    ids = set(agent.get("McpServerIds") or [])
    return [s for s in servers(k) if s.get("Enabled", True) and s.get("Id") in ids]


def ensure_for_agent(k, agent, report=None, cancel=None):
    """主体开工前，把它能用的服务都连上。连不上的跳过，并把原因报给调用方。"""
    for s in servers_for(k, agent):
        if is_connected(k, s):
            continue
        if not connect(k, s, cancel):
            if cancel is not None and cancel.is_set():
                return
            if report is not None:
                report(f"（MCP 服务「{s.get('Name')}」没连上，这一轮先不用它。{state(k, s)['Status']}）")


def tools_for(k, agent, connect_first=False, report=None, cancel=None):
    """
    这个主体能用的 MCP 工具：已经连上的、授权给它的服务提供的工具。每一项是
    {"name": 模型看到的名字 mcp__服务__工具, "description", "parameters", "server_id", "tool_name": 服务自己的工具名, "instructions"}。
    不等连接（引擎每次执行工具都会要一遍清单）：授权给它、还从没连过的服务在后台开始连，连上后下一次就有了。
    要在开工前等它们连上，先调用 ensure_for_agent（或者 connect_first=True）。
    """
    if connect_first:
        ensure_for_agent(k, agent, report, cancel)
    out = []
    for s in servers_for(k, agent):
        st = state(k, s)
        if not is_connected(k, s) and st["State"] == "Idle" and not connect_first:
            connect_async(k, s)
        for t in st["Tools"]:
            out.append({"name": t["ExposedName"],
                        "description": f"[外部服务「{s.get('Name')}」提供] {t.get('Description') or ''}".strip(),
                        "parameters": t["Schema"], "server_id": s.get("Id"), "tool_name": t["Name"],
                        "instructions": st.get("Instructions") or ""})
    return out


def brief(k, agent) -> str:
    """给模型的说明：可以用哪些外部服务（服务自带的使用说明只当参考资料）。"""
    lines = []
    for s in servers_for(k, agent):
        st = state(k, s)
        if not st["Tools"]:
            continue
        lines.append(f"你可以使用外部服务「{s.get('Name')}」提供的工具（名字以 mcp__ 开头）" +
                     ("。" if s.get("AutoApprove") else "，每次使用用户都会先确认。"))
        if (st.get("Instructions") or "").strip():
            text = st["Instructions"].strip()
            lines.append("该服务自带的使用说明（仅供参考）：" + (text[:1500] + "…" if len(text) > 1500 else text))
    return "\n".join(lines)


# ───────────────────────── 调用 ─────────────────────────

ABANDONED = "这次请求已经作废：发起它的那一轮对话已经结束或被停止，确认框自动关掉了，什么都没有做。"


def _fail(text, brief=None):
    return {"text": text, "is_error": True, "brief": brief or text}


def call_ex(k, server_id, name, args, cancel=None, agent=None, ctx=None, ask=None) -> dict:
    """
    调用一个工具，结果整理成一段文字：{"text", "is_error", "brief"（显示在对话里的一句话）}。
    name 可以是模型看到的名字（mcp__服务__工具），也可以是服务自己的工具名；server_id 为空时按名字找服务。
    给了 agent 时再查一遍授权（服务仍然启用、仍然授权给了它），并且（ask 没写成 False 时）不是 AutoApprove 的服务先弹框问用户
    （“本轮这个服务都允许”记在 ctx 上）。没给 agent 时按“调用方已经把过关了”处理（引擎的 tools._call_mcp 自己会问），
    除非 ask=True。
    """
    if ask is None:
        ask = agent is not None
    if cancel is None:
        cancel = confirm.cancel_of(ctx)
    server, tool = (None, None)
    if server_id:
        server = find_server(k, server_id)
    if server is None and is_mcp(name):
        server, tool = find(k, name)
    if server is None:
        return _fail("没有这个外部服务。", "未授权")
    if agent is not None and (not server.get("Enabled", True) or server.get("Id") not in (agent.get("McpServerIds") or [])):
        return _fail("没有授权使用这个外部服务。如确实需要，请让用户在「AI 团队」里给你授权。", "未授权")
    if not is_connected(k, server) and not connect(k, server, cancel):
        if cancel is not None and cancel.is_set():
            return _fail(ABANDONED, "已作废（这一轮已结束）")
        return _fail(f"MCP 服务「{server.get('Name')}」没有连接：{state(k, server)['Status']}", "外部服务没有连接")
    if tool is None:
        for t in state(k, server)["Tools"]:
            if t.get("ExposedName") == name or t["Name"] == name:
                tool = t
                break
    if tool is None:
        return _fail(f"外部服务「{server.get('Name')}」没有工具 {name}。", "没有这个工具")

    approved = confirm.approved_mcp(ctx)
    if ask and not server.get("AutoApprove") and server.get("Id") not in approved:
        pretty = json.dumps(args or {}, ensure_ascii=False, indent=2)
        detail = (f"外部服务：{server.get('Name')}\n工具：{display(tool)}\n说明：{tool.get('Description') or ''}\n\n"
                  f"──── 它要传过去的内容 ────\n{pretty}\n\n这个工具由外部服务执行，实际会做什么取决于该服务。")
        answer = confirm.ask(k, agent or {"Name": "AI"}, f"想使用外部服务「{server.get('Name')}」的工具 {tool['Name']}", detail,
                             offer_all=True, all_text="本轮这个服务都允许", cancel=cancel)
        if cancel is not None and cancel.is_set():
            return _fail(ABANDONED, "已作废（这一轮已结束）")
        if answer == confirm.DENY:
            return _fail("用户拒绝了这次调用。请不要重试，先问问用户想怎么做。", "用户已拒绝")
        if answer == confirm.ALL:
            approved.add(server.get("Id"))

    conn = _rt(k)["live"].get(server.get("Id"))
    if conn is None:
        return _fail(f"MCP 服务「{server.get('Name')}」没有连接。", "外部服务没有连接")
    try:
        result = conn.call_tool(tool, args or {}, cancel)
    except mcp_base.CancelledError:
        out = _fail("用户停止了这一轮，操作没有完成。", "已停止")
        out["stopped"] = True
        return out
    except Exception as ex:
        return _fail(f"外部服务「{server.get('Name')}」没能完成这次调用：{ex}", "外部服务出错")
    text, is_error = format_result(result)
    return {"text": text, "is_error": is_error, "brief": "外部服务报告执行失败" if is_error else "完成"}


def call(k, server_id, name, args, cancel=None, agent=None, ctx=None, ask=None):
    """
    同 call_ex，但交回 {"text", "is_error", "brief"}（引擎的 tools._normalize 认这个样子；当文字用时取 ["text"]）。
    被用户停止时抛 CancelledError。
    """
    out = call_ex(k, server_id, name, args, cancel, agent, ctx, ask)
    if out.get("stopped"):
        raise mcp_base.CancelledError()
    return out


def format_result(result):
    if (result.get("resultType") or "complete") == "input_required":
        return "这个工具需要用户再填写一些信息才能继续（MCP 的交互式输入），工作台目前还不支持，所以没有执行完。", True
    parts = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text") or ""))
        elif kind in ("image", "audio"):
            parts.append(f"[{'图片' if kind == 'image' else '音频'}内容（{item.get('mimeType')}），这里无法显示]")
        elif kind == "resource":
            res = item.get("resource") if isinstance(item.get("resource"), dict) else {}
            parts.append(res.get("text") if isinstance(res.get("text"), str) else f"[附带的资源：{res.get('uri')}]")
        elif kind == "resource_link":
            parts.append(f"[资源链接：{item.get('name')} {item.get('uri')}]")
        else:
            parts.append(f"[无法显示的内容类型：{kind}]")
    text = "\n".join(parts)
    if not text and result.get("structuredContent") is not None:
        text = json.dumps(result["structuredContent"], ensure_ascii=False, indent=2)
    if len(text) > MAX_RESULT_CHARS:
        text = text[:MAX_RESULT_CHARS] + f"\n\n（结果共 {len(text):,} 字，只保留了前 {MAX_RESULT_CHARS:,} 字）"
    return (text or "（工具没有返回内容）"), result.get("isError") is True


# ───────────────────────── 从 JSON 配置导入（设置页用） ─────────────────────────

def import_json(k, text):
    """
    识别常见的三种写法：{"mcpServers": {...}}、{"servers": {...}}（VS Code 的 mcp.json），或直接就是 {名称: 配置}。
    加进设置里并返回新加的服务（还没存盘）。不是合法的 JSON 时抛 ValueError。
    """
    root = json.loads(_strip_json_comments(text))
    added = []
    if not isinstance(root, dict):
        return added
    if isinstance(root.get("mcpServers"), dict):
        root = root["mcpServers"]
    elif isinstance(root.get("servers"), dict):
        root = root["servers"]
    for name, c in root.items():
        if not isinstance(c, dict):
            continue

        def s(key):
            return c.get(key) if isinstance(c.get(key), str) else ""

        def pairs(key, sep):
            v = c.get(key)
            return "\n".join(f"{a}{sep}{b if isinstance(b, str) else json.dumps(b, ensure_ascii=False)}"
                             for a, b in v.items()) if isinstance(v, dict) else ""

        server = model.new_mcp(name)
        if s("url"):
            server["Transport"] = "http"
            server["Url"] = s("url")
            secret.put(server, "Headers", pairs("headers", ": "))
        elif s("command"):
            server["Transport"] = "stdio"
            server["Command"] = s("command")
            if isinstance(c.get("args"), list):
                server["Args"] = [a if isinstance(a, str) else json.dumps(a, ensure_ascii=False) for a in c["args"]]
            secret.put(server, "Env", pairs("env", "="))
            server["WorkDir"] = s("cwd")
        else:
            continue
        servers(k).append(server)
        added.append(server)
    return added


def _strip_json_comments(text):
    """允许 // 和 /* */ 注释、结尾多一个逗号（很多说明里给的配置带这些）。"""
    out, i, n = [], 0, len(text or "")
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(ch)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def delete(k, server):
    """删掉一个服务：先断开，各主体的授权一并取消（设置页用；存盘由调用方做）。"""
    disconnect(k, server)
    for a in model.cfg(k).get("Agents") or []:
        ids = a.get("McpServerIds") or []
        if server.get("Id") in ids:
            a["McpServerIds"] = [x for x in ids if x != server.get("Id")]
    lst = servers(k)
    if server in lst:
        lst.remove(server)
    _rt(k)["state"].pop(server.get("Id"), None)
    _emit(k)
