"""
AI 主体能用的全部工具，以及每个工具背后的权限检查（和 C# 版 AgentTools.cs 一样）。

原则：权限由代码强制执行，不靠提示词约束。
 - 工具清单按主体的权限生成，没有权限的工具根本不会出现在清单里；
 - 即使模型自己编出一个不在清单里的调用，执行前也会再查一遍并拒绝；
 - 文件只能在主体自己的工作目录内访问，路径会先解析成绝对路径再比对（见 tools_files）。

工具定义统一用 {"name", "description", "parameters"(JSON Schema)}。
definitions(k, agent, ctx) 给出这个主体现在能用的全部工具（团队、文件、命令、服务器、面板、知识点框架、MCP）；
execute(k, agent, name, args, ctx) -> str 执行一个（execute_full 还会告诉你是不是出错了、给人看的一句话结果）。
服务器工具由 wp.agents.server_tools、MCP 工具由 wp.connect.mcp 提供（那两块还没有时跳过）。
"""
import importlib
import json
import threading

from wp.agents import knowledge, panel_tools, run_context, tools_commands, tools_files, tools_team
from wp.core import model, store

TEAM = ("list_sessions", "read_session", "delegate_task", "create_subordinate", "accept_report", "send_back", "ask_peer")


def _module(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name or name.startswith((e.name or "\0") + "."):
            return None
        raise


def on_ui(k, fn):
    """在界面线程里执行 fn 并等它的结果（本来就在界面线程就直接执行）。改面板数据都走这里，免得和界面同时改。"""
    if threading.get_ident() == k.main_thread:
        return fn()
    box, done = {}, threading.Event()

    def run():
        try:
            box["r"] = fn()
        except BaseException as e:      # noqa: BLE001 —— 交回给等着的那个线程
            box["e"] = e
        finally:
            done.set()
    k.ui(run)
    while not done.wait(0.25):
        if k.runtime.get("closing"):
            raise run_context.Stopped("工作台正在关闭")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def is_mcp(name):
    return bool(name) and name.startswith("mcp__")


def is_server_tool(name):
    return bool(name) and name.startswith("server_")


# ───────────────────────── 工具清单 ─────────────────────────

def team_tools(k, agent):
    """团队里的工具：查看会话、派活、验收、新建下级（Claude Code 驱动的主体也经工作台自带的通道拿到它们）。"""
    return tools_team.team_tools(k, agent)


def _file_tools(k, a):
    define, P = tools_team.define, tools_team._p
    tools = []
    wd = tools_files.work_dir_of(a)
    if wd is None:
        return tools
    if tools_files.at_least(a, "ReadOnly"):
        tools.append(define("list_files", "列出工作目录里某个文件夹的内容。",
                            P("path", "string", "相对工作目录的文件夹路径，留空表示工作目录本身", False)))
        tools.append(define("read_file", "读取工作目录里的一个文本文件，返回带行号的内容。大文件请分段读。读的是图片（png、jpg、gif、webp……）时，图片会直接附上给你看。",
                            P("path", "string", "相对工作目录的文件路径", True),
                            P("start_line", "integer", "从第几行开始，默认 1", False),
                            P("max_lines", "integer", f"最多读多少行，默认 {tools_files.DEFAULT_READ_LINES}", False)))
        tools.append(define("search_text", "在工作目录的文本文件里搜索一段文字（不区分大小写），返回 路径:行号: 内容。",
                            P("query", "string", "要找的文字", True),
                            P("path", "string", "只在这个子文件夹里找，留空表示整个工作目录", False)))
    if tools_files.at_least(a, "WriteConfirm"):
        tools.append(define("write_file", "新建文件，或用给定内容整个覆盖已有文件。只改一小处时请用 edit_file。",
                            P("path", "string", "相对工作目录的文件路径", True),
                            P("content", "string", "文件的完整内容", True)))
        tools.append(define("edit_file", "把文件里的一段文字替换成另一段。old_text 必须和文件里的内容完全一致，且只出现一次。",
                            P("path", "string", "相对工作目录的文件路径", True),
                            P("old_text", "string", "要被替换的原文", True),
                            P("new_text", "string", "替换成的新内容", True)))
    if tools_files.commands_allowed(a):
        tools.append(define("run_command",
                            "在工作目录里运行一条 PowerShell 命令（比如编译、运行测试）。"
                            + ("用户已经完全放开：命令会直接执行，不再经过用户确认。" if tools_files.commands_unconfirmed(a)
                               else "每条命令都要用户点头才会执行，")
                            + f"最长运行 {tools_commands.COMMAND_TIMEOUT_SECONDS} 秒。",
                            P("command", "string", "要运行的 PowerShell 命令", True)))
    return tools


def server_definitions(k, a):
    """用户分配给它的服务器（SSH）的工具（服务器那一块提供）。"""
    st = _module("wp.agents.server_tools")
    fn = getattr(st, "definitions", None) if st else None
    return list(fn(k, a) or []) if fn else []


def mcp_definitions(k, a):
    """用户授权给它、并且已经连上的 MCP 服务所提供的工具（外部智能体那一块提供）。每一项多带 server_id / tool_name。"""
    if not a.get("McpServerIds"):
        return []
    mcp = _module("wp.connect.mcp")
    fn = getattr(mcp, "tools_for", None) if mcp else None
    if fn is None:
        return []
    result = []
    for t in fn(k, a) or []:
        name = t.get("name") or t.get("exposed_name")
        if not name:
            continue
        server_id = t.get("server_id") or t.get("ServerId") or t.get("server")
        server = model.find_mcp(k, server_id) if server_id else None
        desc = t.get("description") or ""
        if server is not None and not desc.startswith("[外部服务"):
            desc = f"[外部服务「{server.get('Name', '')}」提供] {desc}".strip()
        result.append({"name": name, "description": desc,
                       "parameters": t.get("parameters") or t.get("inputSchema") or t.get("schema") or {"type": "object", "properties": {}},
                       "server_id": server_id, "tool_name": t.get("tool_name") or t.get("tool") or t.get("original_name") or name,
                       "instructions": t.get("instructions") or ""})
    return result


def definitions(k, agent, ctx=None):
    """这个主体现在能用的全部工具。"""
    tools = team_tools(k, agent)
    tools += _file_tools(k, agent)
    tools += server_definitions(k, agent)          # 按每台服务器给到的权限档位出工具
    tools += panel_tools.definitions(k, agent)     # 用户允许它查看和修改面板内容时才有
    tools += knowledge.definitions(k, agent)       # 它自己的知识点框架：和项目架构图一样直接给，不用开权限
    tools += mcp_definitions(k, agent)
    return tools


def for_model(tools):
    """交给模型的那部分（去掉内部用的字段）。"""
    return [{"name": t["name"], "description": t.get("description") or "", "parameters": t.get("parameters") or {}} for t in tools]


# ───────────────────────── 一句人话 ─────────────────────────

def describe(k, name, args):
    """把一次工具调用翻译成一句人话，显示在对话里。"""
    args = args if isinstance(args, dict) else {}
    s = lambda key: args.get(key) if isinstance(args.get(key), str) else ""      # noqa: E731
    clip = tools_files.clip
    simple = {
        "list_sessions": lambda: "查看有哪些会话可以看",
        "read_session": lambda: f"查看「{s('agent')}」的会话",
        "delegate_task": lambda: f"把任务交给「{s('agent')}」：{clip(s('task'), 60)}",
        "create_subordinate": lambda: f"申请新建下级「{s('name')}」",
        "accept_report": lambda: f"验收通过「{s('agent')}」的汇报",
        "send_back": lambda: f"打回「{s('agent')}」的汇报：{clip(s('problems'), 60)}",
        "ask_peer": lambda: f"找「{s('agent')}」商量：{clip(s('message'), 60)}",
        "list_files": lambda: f"列出文件夹 {tools_files.show(s('path'))}",
        "read_file": lambda: f"读取文件 {s('path')}",
        "search_text": lambda: f"搜索“{clip(s('query'), 40)}”",
        "write_file": lambda: f"写入文件 {s('path')}",
        "edit_file": lambda: f"修改文件 {s('path')}",
        "run_command": lambda: f"运行命令：{clip(s('command'), 80)}",
    }
    if name in simple:
        return simple[name]()
    if is_server_tool(name):
        st = _module("wp.agents.server_tools")
        fn = getattr(st, "describe", None) if st else None
        if fn is not None:
            try:
                return fn(name, args)
            except TypeError:
                return fn(k, name, args)
    if panel_tools.is_panel_tool(name):
        return panel_tools.describe(name, args)
    if knowledge.is_knowledge_tool(name):
        return knowledge.describe(name, args)
    if is_mcp(name):
        for t in mcp_definitions_cached(k, name):
            server = model.find_mcp(k, t.get("server_id"))
            if server is not None:
                return f"使用外部服务「{server.get('Name', '')}」的工具 {t.get('tool_name')}"
    return f"调用 {name}"


def mcp_definitions_cached(k, name):
    """按名字找 MCP 工具（只在描述时用：不连接、不出错）。"""
    try:
        mcp = _module("wp.connect.mcp")
        fn = getattr(mcp, "find", None) if mcp else None
        if fn is not None:
            found = fn(k, name)
            if found:
                server, tool = found if isinstance(found, tuple) else (None, found)
                sid = (server or {}).get("Id") if isinstance(server, dict) else None
                tname = ((tool or {}).get("Name") or (tool or {}).get("name")) if isinstance(tool, dict) else str(tool)
                return [{"server_id": sid, "tool_name": tname}]
    except Exception:
        pass
    return []


# ───────────────────────── 执行 ─────────────────────────

def execute(k, agent, name, args, ctx=None):
    """执行一个工具，返回交给模型的结果文字（出错时也是文字，说明原因）。"""
    return execute_full(k, agent, name, args, ctx)["text"]


def execute_full(k, agent, name, args, ctx=None, parse_error=None):
    """
    执行一个工具，返回 {"text": 交给模型的结果, "is_error": 是不是失败/被拒绝, "brief": 显示在对话里的一句话}。
    args 为 None 表示模型给的参数不是合法的 JSON（parse_error 是原因）。这一轮被停下时抛出（停止的异常带 stopped = True）。
    每一次都记进 audit.log。
    """
    if ctx is None:
        ctx = run_context.RunContext(k)
    try:
        outcome = _dispatch(k, agent, name, args, ctx, parse_error)
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            raise
        outcome = tools_files.fail("执行出错：" + str(e))
    if outcome["is_error"]:
        result = "被打断：用户插话打断了这一步，没有做完" if ctx.cut else "失败/拒绝：" + outcome["brief"]
    else:
        result = outcome["brief"]
    store.audit(k, agent, describe(k, name, args), result)
    return outcome


def _normalize(result):
    if isinstance(result, dict) and "text" in result:
        return {"text": result.get("text") or "", "is_error": bool(result.get("is_error")),
                "brief": result.get("brief") or ("失败" if result.get("is_error") else "完成")}
    if isinstance(result, tuple) and len(result) == 2:
        text, is_error = result
        return tools_files.fail(str(text), "失败") if is_error else tools_files.ok(str(text))
    return tools_files.ok(str(result or ""))


def _dispatch(k, a, name, args, ctx, parse_error=None):
    # 第二道闸：只执行当前确实授权给这个主体的工具。
    allowed = {t["name"]: t for t in definitions(k, a, ctx)}
    tool = allowed.get(name)
    if tool is None:
        return tools_files.fail(f"没有授权使用 {name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "未授权")
    if not isinstance(args, dict):
        return tools_files.fail("INVALID_JSON：" + (parse_error or "参数不是一个 JSON 对象") + "。请重新给出完整的参数。", "参数格式有误")
    if is_mcp(name):
        return _call_mcp(k, a, tool, args, ctx)
    # 必填参数缺失时不执行（流式传回的参数没有经过服务端校验）。
    for key in (tool.get("parameters") or {}).get("required") or []:
        if not isinstance(args.get(key), str):
            return tools_files.fail(f"缺少必填参数 {key}（应为文字）。", "参数不完整")
    if is_server_tool(name):
        st = _module("wp.agents.server_tools")
        full = getattr(st, "execute_outcome", None)
        if full is not None:
            try:
                return _normalize(full(k, a, name, args, ctx, audit=False))     # 这里统一记 audit.log，那边就不再记
            except TypeError:
                return _normalize(full(k, a, name, args, ctx))
        return _normalize(st.execute(k, a, name, args, ctx))
    if panel_tools.is_panel_tool(name):
        return panel_tools.execute(k, a, name, args, ctx)
    if knowledge.is_knowledge_tool(name):
        return knowledge.execute(k, a, name, args, ctx)
    handlers = {
        "list_sessions": tools_team.list_sessions,
        "read_session": tools_team.read_session,
        "delegate_task": tools_team.delegate,
        "create_subordinate": tools_team.create_subordinate,
        "accept_report": tools_team.accept_report,
        "send_back": tools_team.send_back,
        "ask_peer": tools_team.ask_peer,
        "list_files": lambda k_, a_, args_, ctx_: tools_files.list_files(k_, a_, args_),
        "read_file": lambda k_, a_, args_, ctx_: tools_files.read_file(k_, a_, args_),
        "search_text": lambda k_, a_, args_, ctx_: tools_files.search_text(k_, a_, args_),
        "write_file": tools_files.write_file,
        "edit_file": tools_files.edit_file,
        "run_command": tools_commands.run_command,
    }
    fn = handlers.get(name)
    return fn(k, a, args, ctx) if fn else tools_files.fail("没有这个工具。")


def _call_mcp(k, a, tool, args, ctx):
    server_id = tool.get("server_id")
    server = model.find_mcp(k, server_id) if server_id else None
    # 再查一遍授权：服务必须仍然启用，并且仍然授权给了这个主体。
    if server is None or not server.get("Enabled", True) or server_id not in (a.get("McpServerIds") or []):
        return tools_files.fail("没有授权使用这个外部服务。如确实需要，请让用户在「AI 团队」里给你授权。", "未授权")
    sname, tname = server.get("Name", ""), tool.get("tool_name") or tool["name"]
    # 外部服务能做什么由它自己决定，工作台管不到，所以默认每次调用都让用户过目。
    if not server.get("AutoApprove") and server_id not in ctx.approved_mcp:
        pretty = json.dumps(args, ensure_ascii=False, indent=2)
        detail = (f"外部服务：{sname}\n工具：{tname}\n说明：{tool.get('description', '')}\n\n──── 它要传过去的内容 ────\n{pretty}"
                  "\n\n这个工具由外部服务执行，实际会做什么取决于该服务。")
        answer = tools_files.ask(k, a, f"想使用外部服务「{sname}」的工具 {tname}", detail, offer_all=True,
                                 all_text="本轮这个服务都允许", cancel=ctx.cancel)
        if ctx.cancel.is_set():
            return tools_files.abandoned()
        if answer == "deny":
            return tools_files.fail("用户拒绝了这次调用。请不要重试，先问问用户想怎么做。", "用户已拒绝")
        if answer == "all":
            ctx.approved_mcp.add(server_id)
    mcp = _module("wp.connect.mcp")
    try:
        result = mcp.call(k, server_id, tname, args, cancel=ctx.cancel)
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            raise
        return tools_files.fail(f"外部服务「{sname}」没能完成这次调用：{e}", "外部服务出错")
    out = _normalize(result)
    if out["is_error"]:
        out["brief"] = "外部服务报告执行失败"
    return out


def mcp_servers_for(k, agent, tools=None):
    """授权给它、并且提供了工具的 MCP 服务：[(服务, 说明文字)]（系统提示里用）。"""
    seen, result = set(), []
    for t in (tools if tools is not None else mcp_definitions(k, agent)):
        sid = t.get("server_id")
        if not sid or sid in seen:
            continue
        server = model.find_mcp(k, sid)
        if server is None:
            continue
        seen.add(sid)
        result.append((server, t.get("instructions") or ""))
    return result
