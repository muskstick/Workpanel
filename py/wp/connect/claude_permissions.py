"""
Claude Code 来请求许可时工作台怎么答（同 C# ClaudeTurn.Permissions），以及把它的操作翻译成人话。

即使 Claude Code 自己也会拦，这里仍然独立再查一遍：文件必须在工作目录内、不是密钥类文件、不在工作台的禁区里；
改文件和运行命令要有对应的权限，需要时弹窗问用户。每一次都记进 audit.log。
"""
import json
import os

from wp.connect import confirm, fence, tool_relay
from wp.core import store

UNASKED = "完全放开，没有询问"     # 允许时带上的说明：用户完全放开了，所以没有弹框问


def s_(v) -> str:
    return v if isinstance(v, str) else ""


def clip(s, limit):
    s = (s or "").replace("\r", "").replace("\n", " ").strip()
    return s[:limit] + "…" if len(s) > limit else s


def at_least(version, *minimum) -> bool:
    """“2.1.332”这样的版本号是不是不低于给定的版本。认不出来的算低。"""
    import re
    parts = re.split(r"[.\- +]", (version or "").strip())
    for i, need in enumerate(minimum):
        if i >= len(parts) or not parts[i].isdigit():
            return False
        n = int(parts[i])
        if n != need:
            return n > need
    return True


def on_control(turn, m, withdrawn):
    """回答一个许可请求（在答许可请求的线程上，不在读消息的线程上）。"""
    request_id = s_(m.get("request_id"))
    request = m.get("request") if isinstance(m.get("request"), dict) else {}

    def reply(subtype, body=None, error=None):
        response = {"subtype": subtype, "request_id": request_id}
        if body is not None:
            response["response"] = body
        if error is not None:
            response["error"] = error
        return {"type": "control_response", "response": response}

    if s_(request.get("subtype")) != "can_use_tool":
        turn.send(reply("error", error="not supported by this host"))
        return

    tool = s_(request.get("tool_name"))
    tool_input = request.get("input") if isinstance(request.get("input"), dict) else {}
    try:
        allow, reason = decide(turn, tool, tool_input, request, withdrawn)
    except Exception as ex:
        allow, reason = False, "工作台检查这次操作时出错：" + str(ex)

    what = describe(turn, tool, tool_input)
    if withdrawn.is_set() or turn.gone.is_set():
        # 这一轮已经结束、被停止，或者它自己撤回了这个请求：不用再答了（它的输入可能也已经关了）
        store.audit(turn.k, turn.agent, "Claude Code 请求许可：" + what,
                    "作废：" + ("这一轮已经结束" if turn.gone.is_set() else "Claude Code 撤回了这个请求"))
        return
    store.audit(turn.k, turn.agent, "Claude Code 请求许可：" + what,
                ("允许（" + reason + "）" if reason else "允许") if allow else "拒绝：" + reason)

    use_id = s_(request.get("tool_use_id"))
    if not allow:
        turn.settle(use_id, f"已拒绝（{reason}）", True)
        body = {"behavior": "deny", "message": f"工作台没有允许这次操作：{reason}。请不要重试，直接告诉用户。"}
    elif at_least(turn.version, 2, 1, 332):
        # 新一点的版本不用把操作的内容原样抄回去（实测 2.1.332 照原样执行）：写大文件时回复就只有一百来字节
        body = {"behavior": "allow"}
    else:
        body = {"behavior": "allow", "updatedInput": tool_input}
    turn.send(reply("success", body))       # 只排进写的队里，不等写完


def _cancelled(turn, cancel):
    return cancel.is_set() or turn.gone.is_set()


def decide(turn, tool, tool_input, request, cancel):
    """按主体的权限回答：(允许不允许, 说明)。"""
    agent, k = turn.agent, turn.k
    root = fence.work_dir_of(agent)
    level = fence.files_level(agent)
    if tool in ("Read", "Glob", "Grep"):
        if level < 1 or root is None:
            return False, "这个主体没有查看文件的权限"
        target = s_(tool_input.get("file_path")) or s_(tool_input.get("path"))
        if not target or _is_work_dir(target, root, turn.cwd) or fence.inside(k, agent, _absolute(turn, target)) is not None:
            return True, ""
        return False, "在工作目录之外，或属于密钥类文件"

    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        if level < 2 or root is None:
            return False, "这个主体没有修改文件的权限"
        path = s_(tool_input.get("file_path")) or s_(tool_input.get("notebook_path"))
        relative = fence.inside(k, agent, _absolute(turn, path)) if path else None
        if relative is None:
            return False, "在工作目录之外，或属于密钥类文件"
        full = os.path.join(root, relative)
        # 这一轮已经结束或被停止（停止后 Claude Code 还会再跑几秒）：不管是不是完全放开，都不再放行
        if _cancelled(turn, cancel):
            return False, "这一轮已经结束，请求作废"
        if level != 3 and not confirm.all_writes(turn.ctx):
            answer = confirm.ask(k, agent, ("想写入文件 " if tool == "Write" else "想修改文件 ") + relative,
                                 write_detail(tool, tool_input, full), offer_all=True, cancel=_either(turn, cancel))
            if _cancelled(turn, cancel):
                return False, "这一轮已经结束，请求作废"
            if answer == confirm.DENY:
                return False, "用户拒绝了"
            if answer == confirm.ALL:
                confirm.set_all_writes(turn.ctx)
        if os.path.isfile(full):
            fence.backup(k, agent, full)        # 和工作台自己改文件一样，先备份
        return True, ""

    if tool in ("Bash", "PowerShell"):
        if not fence.commands(agent) or root is None:
            return False, "这个主体没有运行命令的权限"
        if _cancelled(turn, cancel):
            return False, "这一轮已经结束，请求作废"
        if fence.commands_unconfirmed(agent):
            return True, UNASKED        # 用户对它完全放开了：不再逐条问（照样记进 audit.log）
        command = s_(tool_input.get("command"))
        note = s_(tool_input.get("description"))
        detail = (f"运行位置：{turn.cwd}\n由谁执行：Claude Code（{tool}）\n" + (f"它的说明：{note}\n" if note else "") +
                  f"\n──── 命令 ────\n{command}\n\n命令能做的事不受工作目录限制，请确认看得懂再允许。")
        answer = confirm.ask(k, agent, "想运行一条命令", detail, offer_all=False, cancel=_either(turn, cancel))
        if _cancelled(turn, cancel):
            return False, "这一轮已经结束，请求作废"
        return (False, "用户拒绝了") if answer == confirm.DENY else (True, "")

    # 工作台自己的工具（团队、服务器、面板）：这里只确认它确实给了这个主体。
    # 真正的把关——哪一档权限、弹确认框、先备份——在工具执行时由工作台自己做，不在这里重复问一遍。
    if tool.startswith(tool_relay.TOOL_PREFIX):
        name = tool[len(tool_relay.TOOL_PREFIX):]
        offered = turn.relay is not None and any(t.get("name") == name for t in tool_relay.tools_for(k, agent, turn.ctx))
        return (True, "") if offered else (False, "用户没有给这个主体这项权限")

    if tool.startswith("mcp__"):
        parts = tool.split("__", 2)
        server_info = request.get("mcp_server") if isinstance(request.get("mcp_server"), dict) else {}
        server_name = s_(server_info.get("name")) or (parts[1] if len(parts) >= 2 else "")
        server = next((v for n, v in turn.mcp.items() if n.lower() == server_name.lower()), None)
        if server is None or not server.get("Enabled", True) or server.get("Id") not in (agent.get("McpServerIds") or []):
            return False, "没有授权使用这个外部服务"
        if _cancelled(turn, cancel):
            return False, "这一轮已经结束，请求作废"
        approved = confirm.approved_mcp(turn.ctx)
        if server.get("AutoApprove") or server.get("Id") in approved:
            return True, ""
        tool_name = parts[2] if len(parts) == 3 else tool
        detail = (f"外部服务：{server.get('Name')}\n工具：{tool_name}\n\n──── 它要传过去的内容 ────\n"
                  f"{json.dumps(tool_input, ensure_ascii=False, indent=2)}\n\n这个工具由外部服务执行，实际会做什么取决于该服务。")
        answer = confirm.ask(k, agent, f"想使用外部服务「{server.get('Name')}」的工具 {tool_name}", detail,
                             offer_all=True, all_text="本轮这个服务都允许", cancel=_either(turn, cancel))
        if _cancelled(turn, cancel):
            return False, "这一轮已经结束，请求作废"
        if answer == confirm.DENY:
            return False, "用户拒绝了"
        if answer == confirm.ALL:
            approved.add(server.get("Id"))
        return True, ""

    return False, "工作台没有给这类操作开放权限"


class _Either:
    """两个“作废”开关合在一起：这个请求被撤回了，或者这一轮不要结果了。"""

    def __init__(self, a, b):
        self.a, self.b = a, b

    def is_set(self):
        return self.a.is_set() or self.b.is_set()

    def wait(self, timeout=None):
        import time
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if end is not None and time.monotonic() >= end:
                return False
            self.a.wait(0.1)
        return True


def _either(turn, cancel):
    return _Either(cancel, turn.gone)


def _absolute(turn, path):
    try:
        return os.path.abspath(os.path.join(turn.cwd, path))
    except (OSError, ValueError):
        return path


def _is_work_dir(path, root, cwd):
    try:
        return fence.long_path(os.path.abspath(os.path.join(root, path)).rstrip("\\")).lower() == root.lower()
    except (OSError, ValueError):
        return False


def write_detail(tool, tool_input, full):
    """确认框里显示的内容。"""
    exists = os.path.isfile(full)
    footer = "\n\n这次修改由 Claude Code 执行；允许后，原文件会先自动备份。"
    if tool == "Write":
        content = s_(tool_input.get("content"))
        head = f"覆盖已有文件（原文件 {os.path.getsize(full):,} 字节）" if exists else "新建文件"
        return f"{head}\n位置：{full}\n\n──── 新内容 ────\n{content}{footer}"
    if tool == "Edit":
        before, after = s_(tool_input.get("old_string")), s_(tool_input.get("new_string"))
        every = "\n（文件里每一处都替换）" if tool_input.get("replace_all") is True else ""
        return f"位置：{full}{every}\n\n──── 原来 ────\n{before}\n\n──── 改成 ────\n{after}{footer}"
    return f"位置：{full}\n\n──── 它要做的修改 ────\n{json.dumps(tool_input, ensure_ascii=False, indent=2)}{footer}"


# ───────────────────────── 把操作翻译成人话 ─────────────────────────

def describe(turn, tool, tool_input):
    cwd = turn.cwd

    def shown(key):
        path = s_(tool_input.get(key))
        if not path:
            return ""
        try:
            full = os.path.abspath(os.path.join(cwd, path))
            return full[len(cwd) + 1:] if fence.is_under(full, cwd) and len(full) > len(cwd) else path
        except (OSError, ValueError):
            return path

    if tool == "Read":
        return "读取文件 " + shown("file_path")
    if tool == "Glob":
        return "查找文件 " + clip(s_(tool_input.get("pattern")), 60)
    if tool == "Grep":
        return f"搜索“{clip(s_(tool_input.get('pattern')), 40)}”"
    if tool in ("Edit", "MultiEdit"):
        return "修改文件 " + shown("file_path")
    if tool == "Write":
        return "写入文件 " + shown("file_path")
    if tool == "NotebookEdit":
        return "修改笔记本 " + shown("notebook_path")
    if tool in ("Bash", "PowerShell"):
        return "运行命令：" + clip(s_(tool_input.get("command")), 80)
    if tool.startswith(tool_relay.TOOL_PREFIX):
        return tool_relay.describe(turn.k, tool[len(tool_relay.TOOL_PREFIX):], tool_input)
    if tool.startswith("mcp__"):
        parts = tool.split("__", 2)
        server = next((v for n, v in turn.mcp.items() if len(parts) >= 2 and n.lower() == parts[1].lower()), None)
        name = server.get("Name") if server else (parts[1] if len(parts) >= 2 else "")
        return f"使用外部服务「{name}」的工具 {parts[2] if len(parts) >= 3 else ''}"
    return "使用工具 " + tool
