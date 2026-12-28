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


def _self_tools(k, a):
    """它调自己的东西：思考程度（这个模型没有档位、或者用户在「AI 接入」里定死了，就没有这个工具）；
    什么时候压缩上下文（外部智能体没有：上下文由它自己管）。"""
    from wp.agents import context
    ai = model.find_ai(k, a.get("AiId"))
    out = _effort_tool(ai, a)
    if context.supports_compact(ai):
        now = context.own_compact(ai, a)
        choices = " / ".join(context.window_text(n) for n in context.choices(ai))
        who = "工作台就把这一轮前面的工具往来整理成工作摘要，原文不再发送" if context.direct(ai) else "你就自己把前面的内容压缩成摘要接着干"
        out.append(tools_team.define(
            "set_compact",
            "调你自己什么时候压缩上下文。你一轮里每用一次工具，都要把到现在为止的整段上下文再发一遍，上下文越长每一步越贵、越慢；"
            f"超过这个大小，{who}（很早以前的细节会只剩个大概）。现在是：" + context.compact_text(now, ai) + "。"
            "要连续做一件很长、前后细节都要记清的事时可以调大；活零碎、前面的细节用不上时调小，省用户的额度。不要每句话都调。"
            "调了从你下一次开口起生效。上级派活时给那件事定了的，那件事照上级的来。用户看得到你调成了什么，也可以改回去。",
            tools_team._p("at", "string", f"调成多大：{choices}（tokens，最少 {context.window_text(context.minimum(ai))}）；"
                                          f"上限 = {context.never_text(ai)}；default = 回到用户在「AI 接入」里定的", True)))
    return out


def _effort_tool(ai, a):
    from wp.connect import effort
    if not effort.can_adjust(ai):
        return []
    now = effort.own(ai, a)
    later = "" if not (model.is_external(ai) or model.is_codex(ai)) else "这一轮改不了：调了以后从你下一次开口起生效。"
    return [tools_team.define(
        "set_effort",
        "调你自己平时的思考程度（想多深）。现在是：" + (f"「{model.effort_label(now)}」" if now else "模型的默认") + "。"
        "只在接下来的活明显比现在难（要反复推敲、错不起）或者明显简单（照着做就行）时才调，不要每句话都调；越高越慢、越费用户的额度。"
        + later + "上级派活时给那一件事定了档位的，那件事照上级的来。用户看得到你调成了什么，也可以改回去。",
        tools_team._p("level", "string", "调成哪一档：" + " / ".join(effort.rule(ai).levels) + "；default = 回到模型的默认", True))]


def set_effort(k, a, args, ctx):
    from wp.connect import effort
    ai = model.find_ai(k, a.get("AiId"))
    if not effort.can_adjust(ai):
        return tools_files.fail("你的思考程度现在调不了（用户定死了，或者这个模型没有档位）。", "调不了")
    text = args.get("level") if isinstance(args.get("level"), str) else ""
    want, ok = effort.parse(text)
    if not ok:
        return tools_files.fail(f"level 只能是 {'、'.join(effort.rule(ai).levels)} 之一，或者 default。不认识「{tools_files.clip(text, 20)}」。", "档位写得不对")
    level, said = effort.for_task(ai, want)
    said = said.replace("它的模型", "你的模型").replace("这次用的", "用的")      # for_task 的话是说给上级听的，这里是说给它自己
    before = effort.own(ai, a)

    def apply():
        if level:
            a["Effort"] = level
        else:
            a.pop("Effort", None)
    on_ui(k, apply)
    store.save(k)
    k.bus.emit("agent-changed", a.get("Id") or "")
    name = f"「{model.effort_label(level)}」" if level else "模型的默认"
    if level == before:
        return tools_files.ok(f"你的思考程度本来就是{name}，没有变。", f"思考程度还是{name}")
    live = getattr(ctx, "live", None)
    by_boss = getattr(live, "effort", "") if live is not None else ""
    when = (f"不过这一件事上级定的是「{model.effort_label(by_boss)}」，照上级的来；你调的从别的事开始生效。" if by_boss else
            "这一轮已经开始了，还是原来的；从你下一次开口起生效。" if model.is_external(ai) or model.is_codex(ai) else "从你下一步开始生效。")
    return tools_files.ok(f"已经把你平时的思考程度调成{name}。" + (said + "。" if said else "") + when, f"把自己的思考程度调成{name}")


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
    tools += _self_tools(k, agent)                 # 调它自己的思考程度（模型有档位、用户没定死时才有）
    tools += mcp_definitions(k, agent)
    return tools


def for_model(tools):
    """交给模型的那部分（去掉内部用的字段）。"""
    return [{"name": t["name"], "description": t.get("description") or "", "parameters": t.get("parameters") or {}} for t in tools]


# ───────────────────────── 一句人话 ─────────────────────────

def set_compact(k, a, args, ctx):
    from wp.agents import context
    ai = model.find_ai(k, a.get("AiId"))
    if not context.supports_compact(ai):
        return tools_files.fail("你的上下文由你自己的程序管，没有这个设置。", "用不上")
    text = args.get("at") if isinstance(args.get("at"), (str, int)) else ""
    value, ok = context.parse_compact(text, context.minimum(ai))
    if not ok:
        sizes = "、".join(context.window_text(n) for n in context.choices(ai))
        return tools_files.fail(f"at 写成 {sizes} 这样的大小（最少 {context.window_text(context.minimum(ai))}），或者“上限”、default。"
                                f"不认识「{tools_files.clip(str(text), 20)}」。", "大小写得不对")
    before = context.own_compact(ai, a)

    def apply():
        if value is None:
            a.pop("CompactAt", None)
        else:
            a["CompactAt"] = value
    on_ui(k, apply)
    store.save(k)
    k.bus.emit("agent-changed", a.get("Id") or "")
    now = context.own_compact(ai, a)
    name = context.compact_text(now, ai) + ("（用户在「AI 接入」里定的）" if value is None else "")
    if now == before:
        return tools_files.ok(f"本来就是{name}，没有变。", "压缩大小没有变")
    live = getattr(ctx, "live", None)
    by_boss = getattr(live, "compact", None) if live is not None else None
    when = (f"不过这一件事上级定的是“{context.compact_text(by_boss, ai)}”，照上级的来；你调的从别的事开始生效。" if isinstance(by_boss, int)
            else "这一轮已经开始了，还是原来的；从你下一次开口起生效。")
    return tools_files.ok(f"已经调成{name}。" + when, f"把自己调成{context.compact_text(now, ai)}")


def _compact_name(text):
    from wp.agents import context
    value, ok = context.parse_compact(text, context.DIRECT_MIN)
    return ("回到 AI 接入里定的" if value is None else context.compact_text(value)) if ok else tools_files.clip(str(text), 20)


def _think(args):
    """派活时定了思考程度、工具次数：在那一行里写出来。"""
    from wp.connect import effort
    from wp.agents import context
    level = effort.parse(args.get("effort") if isinstance(args.get("effort"), str) else "")[0]
    steps = tools_files._int(args, "max_steps")
    parts = ([f"思考：{model.effort_label(level)}"] if level else []) + ([f"最多用 {steps} 次工具"] if steps and steps > 0 else [])
    mode, ok = context.parse_history(args.get("history") if isinstance(args.get("history"), str) else "")
    if ok and mode != "all":
        parts.append(context.HISTORY_MODES[mode])
    value, ok = context.parse_compact(args.get("compact_at") if isinstance(args.get("compact_at"), (str, int)) else "", context.DIRECT_MIN)
    if ok and value is not None:
        parts.append(context.compact_text(value))
    return f"（{'，'.join(parts)}）" if parts else ""


def _level_name(text):
    from wp.connect import effort
    level, ok = effort.parse(text)
    return (model.effort_label(level) if level else "回到默认") if ok else tools_files.clip(text, 20)


def describe(k, name, args):
    """把一次工具调用翻译成一句人话，显示在对话里。"""
    args = args if isinstance(args, dict) else {}
    s = lambda key: args.get(key) if isinstance(args.get(key), str) else ""      # noqa: E731
    clip = tools_files.clip
    simple = {
        "list_sessions": lambda: "查看有哪些会话可以看",
        "read_session": lambda: f"查看「{s('agent')}」的会话",
        "delegate_task": lambda: f"把任务交给「{s('agent')}」{_think(args)}：{clip(s('task'), 60)}",
        "create_subordinate": lambda: f"申请新建下级「{s('name')}」",
        "accept_report": lambda: f"验收通过「{s('agent')}」的汇报",
        "report_to_boss": lambda: f"主动向上级汇报：{clip(s('report'), 60)}",
        "assign_server": lambda: (f"收回「{s('agent')}」对服务器「{s('server')}」的权限" if s('access').strip().lower() in ("none", "revoke", "不能用", "收回")
                                  else f"把服务器「{s('server')}」分给「{s('agent')}」（{s('access')}）"),
        "send_back": lambda: f"打回「{s('agent')}」的汇报{_think(args)}：{clip(s('problems'), 60)}",
        "ask_peer": lambda: f"找「{s('agent')}」商量：{clip(s('message'), 60)}",
        "list_files": lambda: f"列出文件夹 {tools_files.show(s('path'))}",
        "read_file": lambda: f"读取文件 {s('path')}",
        "search_text": lambda: f"搜索“{clip(s('query'), 40)}”",
        "write_file": lambda: f"写入文件 {s('path')}",
        "edit_file": lambda: f"修改文件 {s('path')}",
        "run_command": lambda: f"运行命令：{clip(s('command'), 80)}",
        "set_effort": lambda: f"调自己的思考程度：{_level_name(s('level'))}",
        "set_compact": lambda: f"调自己什么时候压缩：{_compact_name(args.get('at'))}",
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
        "assign_server": tools_team.assign_server,
        "report_to_boss": tools_team.report_to_boss,
        "send_back": tools_team.send_back,
        "ask_peer": tools_team.ask_peer,
        "list_files": lambda k_, a_, args_, ctx_: tools_files.list_files(k_, a_, args_),
        "read_file": lambda k_, a_, args_, ctx_: tools_files.read_file(k_, a_, args_),
        "search_text": lambda k_, a_, args_, ctx_: tools_files.search_text(k_, a_, args_),
        "write_file": tools_files.write_file,
        "edit_file": tools_files.edit_file,
        "run_command": tools_commands.run_command,
        "set_effort": set_effort,
        "set_compact": set_compact,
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
