"""
AI 主体对服务器能用的工具，以及每个工具背后的权限检查（和 C# 版 Agents/ServerTools.cs 一样）。和电脑上的文件工具是同一套规矩：

 - 用户在「AI 团队」里把哪台服务器分配给了这个主体（agent["Servers"] 里的 {ServerId, Access, NoConfirm}）、给到哪一档，
   它才能用到哪一档；没分配的服务器连名字都看不到。
   只能查看（ReadOnly）→ 用量、目录、文件内容、固定的只读安全巡检；可以改文件（Edit）→ 再加新建和修改文件；
   可以运行命令（EditAndRun）→ 再加运行命令。
 - 每一次改文件、每一条命令都要用户在确认框里点“允许”，没有“本轮都允许”；改之前原文件先备份到这台电脑上。
   只有用户对这台服务器“完全放开”（EditAndRun + NoConfirm）时才不问（改文件前照样备份）。
 - 服务器的身份指纹必须是用户亲自确认过的。AI 的工具永远不会替用户确认指纹，没确认过、对不上都不连。
 - 服务器的密码、密钥从不出现在给 AI 的任何内容里；保存登录密钥、账号密码的文件（.ssh、.env、*.pem、/etc/shadow…）不让读写，
   而且先把路径里的链接解开再检查，免得换个名字绕过去。
 - 每一次调用都记进 audit.log（store.audit）。

接口：definitions(k, agent) -> list；execute(k, agent, name, args, ctx) -> str。
另外：execute_outcome(...) -> {"text", "is_error", "brief"}（AI 引擎要区分成败、自己记审计时用，audit=False 就不在这里记）、
brief(k, agent, prefix) 系统提示里的那段说明、describe(name, args) 一句话描述、
is_server_tool / granted / access_of / unconfirmed / access_text（「AI 团队」明细、面板工具也用）。

ctx：AI 引擎传进来的这一轮的状态。这里只看它的 "cancel"（dict 的键或对象的属性）：threading.Event 或返回真假的函数，
为真表示这一轮已经结束或被停止，要做的事作废。
"""
import json
import os
import sys

from wp.core import model, store
from wp.servers import link, types

MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_READ_LINES = 400
MAX_READ_LINES = 2000
MAX_LIST_ENTRIES = 500
MAX_COMMAND_OUTPUT = 20000
COMMAND_TIMEOUT = 120
MAX_AUDIT_OUTPUT = 60000

NONE, READ_ONLY, EDIT, EDIT_AND_RUN = 0, 1, 2, 3

FULL_TEXT = "完全放开（改文件、运行命令都直接执行，不再经过用户确认；改文件前仍会备份）"
DENIED = "用户拒绝了这次操作。请不要重试，先问问用户想怎么做。"
ALLOW, REFUSE = "允许这一次", "拒绝"

# 保存密钥的文件常见的名字和后缀（和 C# 版 AgentTools 一样）
SECRET_NAMES = (".env", "id_rsa", "id_ed25519", "id_ecdsa", "credentials.json")
SECRET_EXTENSIONS = (".pem", ".key", ".pfx", ".p12", ".kdbx")
KEY_NAME_PARTS = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")

# 安全巡检要运行的命令。由工作台写死、全部只读，AI 只能决定“对哪台服务器做一次”，改不了内容，所以不用用户逐条确认。
# 有意不看的：/etc/shadow、私钥、进程的完整命令行和环境变量（里面常有密码），登录公钥只看指纹。
# 有些项要 root 才看得全；不同的 Linux 发行版缺某个命令时，那一项会报错，其他项照常。
AUDIT_SCRIPT = r"""export LC_ALL=C
sec() { printf '\n=== %s ===\n' "$1"; }
logs() { (tail -q -n 20000 /var/log/auth.log /var/log/secure 2>/dev/null || journalctl -u ssh -u sshd --no-pager -n 5000 2>/dev/null); }
sec 'system'; uname -a 2>&1; uptime 2>&1; date 2>&1; id 2>&1
sec 'logged in now'; who 2>&1 | head -n 30
sec 'recent logins'; (last -a -n 30 2>/dev/null || last -n 30 2>&1) | head -n 35
sec 'recent failed logins'; lastb -a -n 20 2>&1 | head -n 25
sec 'ssh log: accepted and failed logins'; logs | grep -E 'Accepted|Failed password|Invalid user' | tail -n 40
sec 'failed ssh logins by source address'; logs | grep -E 'Failed password|Invalid user' | grep -oE 'from [0-9a-fA-F:.]+' | sort | uniq -c | sort -rn | head -n 15
sec 'accounts that can log in'; awk -F: '$7 !~ /(nologin|false|sync|shutdown|halt)$/ {print $1":"$3":"$6":"$7}' /etc/passwd 2>&1
sec 'accounts with uid 0'; awk -F: '$3 == 0 {print $1}' /etc/passwd 2>&1
sec 'account and sudo files'; ls -la /etc/passwd /etc/shadow /etc/group /etc/sudoers /etc/sudoers.d 2>&1
sec 'login keys (fingerprints only)'; for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do [ -f "$f" ] && { ls -la "$f"; ssh-keygen -lf "$f" 2>&1; }; done
sec 'listening ports'; (ss -tulpn 2>/dev/null || netstat -tulpn 2>&1) | head -n 60
sec 'established connections'; (ss -tnp state established 2>/dev/null || netstat -tnp 2>/dev/null | grep ESTAB) | head -n 40
sec 'busiest processes'; ps -eo pid,user,pcpu,pmem,etime,comm --sort=-pcpu 2>&1 | head -n 15
sec 'programs running from temporary folders or deleted files'; ls -l /proc/[0-9]*/exe 2>/dev/null | grep -E '/tmp/|/dev/shm/|/var/tmp/|\(deleted\)' | head -n 20
sec 'scheduled jobs'; grep -vhE '^[[:space:]]*(#|$)' /etc/crontab 2>/dev/null; ls -la /etc/cron.d 2>&1; for u in $(cut -d: -f1 /etc/passwd); do crontab -l -u "$u" 2>/dev/null | grep -vE '^[[:space:]]*(#|$)' | sed "s/^/$u: /"; done
sec 'enabled services'; systemctl list-unit-files --type=service --state=enabled --no-pager 2>&1 | head -n 60
sec 'system files changed in the last 3 days'; find /etc /bin /sbin /usr/bin /usr/sbin /usr/local/bin /lib/systemd /usr/lib/systemd -xdev -type f -mtime -3 2>/dev/null | head -n 40
sec 'executable files in temporary folders'; find /tmp /var/tmp /dev/shm -xdev -type f -perm -u+x 2>/dev/null | head -n 30
sec 'preloaded libraries'; cat /etc/ld.so.preload 2>&1
sec 'disk'; df -h 2>&1"""


# ───────────────────────── 结果 ─────────────────────────

def _ok(text, brief="完成"):
    return {"text": text, "is_error": False, "brief": brief}


def _fail(text, brief=None):
    return {"text": text, "is_error": True, "brief": brief if brief is not None else text}


def _refuse(text, brief=None):
    return _fail(text, brief if brief is not None else "已拒绝：" + text)


def _abandoned():
    return _fail("这次请求已经作废：发起它的那一轮对话已经结束或被停止，确认框自动关掉了，什么都没有做。", "已作废（这一轮已结束）")


def _stopped():
    return _fail("这次请求已经作废：发起它的那一轮对话已经结束或被停止，什么都没有做。", "已作废（这一轮已结束）")


def _cancelled(ctx) -> bool:
    if ctx is None:
        return False
    c = ctx.get("cancel") if isinstance(ctx, dict) else getattr(ctx, "cancel", None)
    if c is None:
        return False
    try:
        if hasattr(c, "is_set"):
            return c.is_set()
        if callable(c):
            return bool(c())
        return bool(c)
    except Exception:
        return False


def _cancel_of(ctx):
    if ctx is None:
        return None
    return ctx.get("cancel") if isinstance(ctx, dict) else getattr(ctx, "cancel", None)


# ───────────────────────── 权限 ─────────────────────────

def is_server_tool(name) -> bool:
    return bool(name) and str(name).startswith("server_")


def _grant(agent, server):
    for g in (agent or {}).get("Servers") or []:
        if isinstance(g, dict) and g.get("ServerId") == server.get("Id"):
            return g
    return None


def access_of(k, agent, server) -> int:
    """0 不能用、1 只能查看、2 可以改文件、3 可以改文件和运行命令。
    上级 AI 分的（grant 里有 By）跟着那位上级走：它不在了、不再是直接上级、用户关了它“分服务器”的开关，就不算数。"""
    g = _grant(agent, server)
    if not g:
        return NONE
    level = types.access_level(g.get("Access"))
    by = g.get("By")
    if not by:
        return level                    # 用户亲自设的
    giver = model.find_agent(k, by) if k is not None else None
    if giver is None or (agent.get("ParentId") or "") != giver.get("Id") or not giver.get("CanAssignServers"):
        return NONE
    return level


def given_by(k, agent, server):
    """这台服务器是哪位上级 AI 分给它的（还算数的话）；用户亲自设的、或者已经失效了，返回 None。"""
    g = _grant(agent, server)
    if not g or not g.get("By") or access_of(k, agent, server) <= NONE:
        return None
    return model.find_agent(k, g.get("By"))


def granted(k, agent):
    """用户分配给这个主体的服务器（已经删掉的服务器不算）：[(server, 档位)]。"""
    return [(s, access_of(k, agent, s)) for s in model.cfg(k)["Servers"] if access_of(k, agent, s) > NONE]


def unconfirmed(k, agent, server) -> bool:
    """用户对这台服务器“完全放开”了：改文件、运行命令都直接执行，不弹确认框。只在“可以改文件、运行命令”这一档上才算数。"""
    g = _grant(agent, server)
    # “完全放开”只能是用户亲自开的：上级 AI 分的永远不算
    return bool(g) and not g.get("By") and types.access_level(g.get("Access")) == EDIT_AND_RUN and bool(g.get("NoConfirm"))


def access_name_text(level) -> str:
    return {READ_ONLY: "只能查看（含固定的只读安全巡检）",
            EDIT: "可以改文件（每次修改要用户确认）",
            EDIT_AND_RUN: "可以改文件、运行命令（每次都要用户确认）"}.get(level, "不能用")


def access_text(k, agent, server) -> str:
    """给 AI 和审计记录看的一句话：它对这台服务器能做到哪一步。"""
    return FULL_TEXT if unconfirmed(k, agent, server) else access_name_text(access_of(k, agent, server))


def fully_open(k, agent):
    """用户对这个主体完全放开了哪几台服务器（给界面上的标记、定时任务的确认框用）。"""
    return [f"服务器「{s.get('Name')}」" for s in model.cfg(k)["Servers"] if unconfirmed(k, agent, s)]


def _tools_files():
    """AI 引擎那一块的文件工具模块（共用的确认框、工作目录）；还没有时返回 None。"""
    try:
        from wp.agents import tools_files
        return tools_files
    except Exception:
        return None


def _work_dir(k, agent):
    """主体在本机的工作目录（有这个文件夹才算）。AI 引擎那一块有自己的算法时用它的。"""
    tf = _tools_files()
    fn = getattr(tf, "work_dir_of", None) if tf is not None else None
    if fn is not None:
        try:
            return fn(agent)
        except Exception:
            pass
    wd = ((agent or {}).get("WorkDir") or "").strip()
    return os.path.abspath(wd) if wd and os.path.isdir(wd) else None


def _project_of(k, agent):
    pid = (agent or {}).get("ProjectId")
    if not pid:
        return None
    try:
        from wp.agents import projects
        return projects.find(k, pid)
    except (ImportError, AttributeError):
        return model.find_project(k, pid)


# ───────────────────────── 工具清单 ─────────────────────────

def _p(name, type_, description, required):
    return (name, type_, description, required)


def _def(name, description, *params):
    props, required = {}, []
    for pname, ptype, pdesc, preq in params:
        props[pname] = {"type": ptype, "description": pdesc}
        if preq:
            required.append(pname)
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": props, "required": required}}


def definitions(k, agent):
    tools = []
    got = granted(k, agent)
    if not got:
        return tools
    most = max(level for _, level in got)
    which = _p("server", "string", "服务器的名称（用 server_list 查看）。只分配给你一台时可以不填", False)

    tools.append(_def("server_list", "列出用户分配给你的服务器、你对每台的权限，以及用户此刻在「服务器」栏目里正在看哪台服务器的哪个文件。"))
    tools.append(_def("server_status", "查看一台服务器此刻的 CPU、负载、内存、硬盘使用情况。", which))
    tools.append(_def("server_list_files", "列出服务器上某个文件夹里的文件和子文件夹。",
                      which, _p("path", "string", "文件夹的完整路径，比如 /var/www；留空表示这台服务器设置的起始目录", False)))
    tools.append(_def("server_read_file",
                      "读取服务器上的一个文本文件，返回带行号的内容。大文件请分段读；看日志这类只关心结尾的文件，用 tail_lines。",
                      which,
                      _p("path", "string", "文件的完整路径，比如 /etc/nginx/nginx.conf", True),
                      _p("start_line", "integer", "从第几行开始，默认 1", False),
                      _p("max_lines", "integer", f"最多读多少行，默认 {DEFAULT_READ_LINES}", False),
                      _p("tail_lines", "integer", "只看文件最后多少行（填了它就忽略 start_line 和 max_lines）", False)))
    tools.append(_def("server_security_check",
                      "对一台服务器做一次安全巡检，看有没有被入侵的痕迹：最近的登录和失败的登录、能登录的账号和 uid 为 0 的账号、登录公钥（只看指纹）、"
                      "监听的端口和已建立的连接、最忙的进程、从临时目录或已删除文件运行的程序、定时任务、开机启动的服务、最近三天被改过的系统文件、"
                      "临时目录里的可执行文件、预加载库。要运行的命令由工作台写死、全部只读，所以不用用户逐条确认；结果是原始输出，交给你分析。"
                      "发现可疑的要明确指出、说明依据，不要自己动手修改服务器。",
                      which))

    # 只有用户对其中某台完全放开了，才在说明里提这一句；没有的话说明和以前一字不差
    any_full = any(unconfirmed(k, agent, s) for s, _ in got)
    if most >= EDIT:
        tools.append(_def("server_write_file",
                          "在服务器上新建文件，或用给定内容整个覆盖已有文件。只改一小处时请用 server_edit_file。"
                          "用户会先看到内容并决定是否允许" + ("（用户对这台服务器完全放开时直接写入）" if any_full else "") + "；覆盖前原文件会自动备份。",
                          which,
                          _p("path", "string", "文件的完整路径", True),
                          _p("content", "string", "文件的完整内容", True)))
        tools.append(_def("server_edit_file",
                          "把服务器上某个文件里的一段文字替换成另一段。old_text 必须和文件里的内容完全一致，且只出现一次。"
                          "用户会先看到改动并决定是否允许" + ("（用户对这台服务器完全放开时直接修改）" if any_full else "") + "；修改前原文件会自动备份。",
                          which,
                          _p("path", "string", "文件的完整路径", True),
                          _p("old_text", "string", "要被替换的原文", True),
                          _p("new_text", "string", "替换成的新内容", True)))
    if most >= EDIT_AND_RUN:
        tools.append(_def("server_run_command",
                          "在服务器上运行一条 Linux 命令（比如重启服务、看进程）。每一条都要用户点头才会执行" +
                          ("（用户对这台服务器完全放开时直接执行）" if any_full else "") + "，" +
                          f"最长运行 {COMMAND_TIMEOUT} 秒；不要运行需要中途输入的命令。",
                          which,
                          _p("command", "string", "要运行的命令", True),
                          _p("folder", "string", "在哪个文件夹里运行，留空表示登录后的主目录", False)))
    return tools


def _str(args, key):
    v = (args or {}).get(key)
    return v if isinstance(v, str) else None


def _int(args, key):
    v = (args or {}).get(key)
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            return None
    return None


def _clip(s, limit):
    s = (s or "").replace("\r", "").replace("\n", " ")
    return s[:limit] + "…" if len(s) > limit else s


def _named(args):
    name = _str(args, "server")
    return "服务器" if not (name or "").strip() else f"服务器「{name}」"


def describe(name, args=None) -> str:
    """一句话说清楚这次调用要做什么（对话里、审计记录里用）。"""
    a = args or {}
    path = _str(a, "path") or ""
    return {
        "server_list": "查看分配给它的服务器",
        "server_status": f"查看{_named(a)}的用量",
        "server_list_files": f"列出{_named(a)}上的文件夹 {'（起始目录）' if not path.strip() else path}",
        "server_read_file": f"读取{_named(a)}上的文件 {path}",
        "server_security_check": f"对{_named(a)}做安全巡检（固定的只读检查）",
        "server_write_file": f"写入{_named(a)}上的文件 {path}",
        "server_edit_file": f"修改{_named(a)}上的文件 {path}",
        "server_run_command": f"在{_named(a)}上运行命令：{_clip(_str(a, 'command'), 80)}",
    }.get(name, f"调用 {name}")


def brief(k, agent, prefix="") -> str:
    """
    写进系统提示里的几句说明：有哪些服务器、各是什么权限、用户正在看什么。只是说明，限制由下面的代码强制执行。
    prefix：工具名前面多出来的一段（经工作台自带通道交给 Claude Code 时，名字前会多 mcp__workpanel__）。
    """
    got = granted(k, agent)
    if not got:
        return ""
    lines = [f"用户把这些服务器（Linux，通过 SSH 连接）分配给了你，用名字以 {prefix}server_ 开头的工具操作（先用 {prefix}server_list 看一眼）："]
    for s, _ in got:
        lines.append(f"- 「{s.get('Name')}」：{access_text(k, agent, s)}")
    full = ["「" + (s.get("Name") or "") + "」" for s, _ in got if unconfirmed(k, agent, s)]
    lines.append("服务器上的路径都写完整路径（以 / 开头）。" +
                 ("" if len(full) == len(got) else ("除了下面说的完全放开的服务器，" if full else "") + "修改文件和运行命令每次都要用户确认，被拒绝时不要重复尝试；") +
                 ("工作台不会把服务器的密码和密钥交给你，也不要向用户索要，或用命令去本机读取。"
                  if (agent or {}).get("FullLocal") and _work_dir(k, agent) is not None
                  else "服务器的密码和密钥你看不到，也不要向用户索要。"))
    if full:
        lines.append(f"用户对{'、'.join(full)}完全放开了：在上面改文件、运行命令都会直接执行，没有人替你逐条把关。"
                     "动手前先想清楚影响；删除数据、停掉正在用的服务、改登录和防火墙设置这类不好撤销的操作，只在用户明确要求时才做。")
    lines.append(f"检查服务器有没有被入侵、做日常安全巡检时，先用 {prefix}server_security_check：它只读、不需要用户逐条确认，"
                 "定时任务里用户不在电脑前也能做完。确实需要更多信息时，再用读文件的工具；尽量不要为巡检去运行别的命令。")
    seen = _viewing(k, agent)
    if seen:
        lines.append(seen)
    return "\n".join(lines).rstrip()


def _viewing(k, agent) -> str:
    """用户此刻在「服务器」栏目里看的东西（只有那台服务器分配给了这个主体才说）。"""
    link.listen(k)
    view = link.viewing(k)
    server = model.find_server(k, view.get("ServerId"))
    if server is None or access_of(k, agent, server) == NONE:
        return ""
    if view.get("File"):
        return f"用户此刻在「服务器」栏目里打开着「{server.get('Name')}」上的文件 {view['File']}。他说“这个文件”时多半指它。"
    if view.get("Folder"):
        return f"用户此刻在「服务器」栏目里看着「{server.get('Name')}」上的文件夹 {view['Folder']}。"
    return f"用户此刻在「服务器」栏目里看着「{server.get('Name')}」。"


# ───────────────────────── 执行 ─────────────────────────

def execute(k, agent, name, args, ctx=None) -> str:
    """执行一个服务器工具，返回给模型看的文字（成败见 execute_outcome）。每次都记进 audit.log。"""
    return execute_outcome(k, agent, name, args, ctx)["text"]


def execute_outcome(k, agent, name, args, ctx=None, audit=True) -> dict:
    try:
        outcome = _dispatch(k, agent, name, args, ctx)
    except Exception as ex:
        outcome = _fail("执行出错：" + str(ex))
        try:
            k.report(sys.exc_info(), "服务器工具")
        except Exception:
            pass
    if audit:
        parsed = args if isinstance(args, dict) else {}
        store.audit(k, agent, describe(name, parsed), ("失败/拒绝：" + outcome["brief"]) if outcome["is_error"] else outcome["brief"])
    return outcome


def _dispatch(k, agent, name, args, ctx):
    link.listen(k)
    # 第二道闸：只执行当前确实授权给这个主体的工具
    allowed = {d["name"]: d for d in definitions(k, agent)}
    if name not in allowed:
        return _fail(f"没有授权使用 {name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "未授权")
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError as ex:
            return _fail(f"INVALID_JSON：{ex}。请重新给出完整的参数。", "参数格式有误")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _fail("INVALID_JSON：参数应该是一个 JSON 对象。请重新给出完整的参数。", "参数格式有误")
    for key in allowed[name]["parameters"].get("required", []):
        if not isinstance(args.get(key), str):
            return _fail(f"缺少必填参数 {key}（应为文字）。", "参数不完整")

    if name == "server_list":
        return _list(k, agent)

    # 是哪台服务器：只在分配给这个主体的服务器里找
    got = granted(k, agent)
    wanted = (_str(args, "server") or "").strip()
    names = "、".join("「" + (s.get("Name") or "") + "」" for s, _ in got)
    assigned = (getattr(getattr(ctx, "live", None), "server", "") or "").strip()     # 上级派活时指定的那台
    if not wanted and assigned:
        wanted = assigned
    if not wanted:
        if len(got) != 1:
            return _refuse(f"分配给你的服务器不止一台，请用 server 参数说明是哪一台：{names}。", "没说是哪台服务器")
        server, level = got[0]
    else:
        pick = next(((s, lv) for s, lv in got if (s.get("Name") or "").strip().lower() == wanted.lower()), None)
        if pick is None:
            return _refuse(f"没有分配给你名叫「{wanted}」的服务器。你能用的有：{names}。如确实需要别的服务器，请让用户在「AI 团队」里分配给你。",
                           "没有分配这台服务器")
        server, level = pick

    need = EDIT if name in ("server_write_file", "server_edit_file") else EDIT_AND_RUN if name == "server_run_command" else READ_ONLY
    if level < need:
        return _refuse(f"你对服务器「{server.get('Name')}」的权限是“{access_text(k, agent, server)}”，不能{'修改文件' if need == EDIT else '运行命令'}。"
                       "如确实需要，请让用户在「AI 团队」里调整。", "权限不够，已拒绝")

    # 服务器的身份只能由用户亲自确认：没确认过，或者和确认过的对不上，都不连
    problem = types.problem(server)
    if problem:
        return _refuse(f"服务器「{server.get('Name')}」{problem}。请告诉用户到「设置 → 服务器」里补上。", "服务器还没设置好")
    if not server.get("HostKey"):
        return _refuse(f"服务器「{server.get('Name')}」还没有连接过，它的身份指纹需要用户亲自确认。请告诉用户：到「服务器」栏目里选中它、点一次“连接”。",
                       "服务器身份还没确认")

    try:
        if name == "server_status":
            return _status(k, server)
        if name == "server_security_check":
            return _security_check(k, server, ctx)
        if name == "server_list_files":
            return _list_files(k, server, args)
        if name == "server_read_file":
            return _read_file(k, server, args)
        if name == "server_write_file":
            return _write_file(k, agent, server, args, ctx)
        if name == "server_edit_file":
            return _edit_file(k, agent, server, args, ctx)
        if name == "server_run_command":
            return _run_command(k, agent, server, args, ctx)
        return _fail("没有这个工具。")
    except Exception as ex:
        if types.is_unknown_host_key(ex):
            return _refuse(f"服务器「{server.get('Name')}」出示的身份指纹和用户确认过的不一样，为了安全没有连接。请告诉用户：到「服务器」栏目里点“连接”查看原因。",
                           "服务器身份对不上，没有连接")
        if types.is_server_error(ex):
            return _fail(f"服务器「{server.get('Name')}」：{ex}", str(ex))
        raise


def _list(k, agent):
    got = granted(k, agent)
    if not got:
        return _ok("用户还没有分配服务器给你。", "没有服务器")
    lines = ["分配给你的服务器："]
    for s, _ in got:
        state = ("已连接" if link.connected(k, s)
                 else "还没连接过（需要用户先在「服务器」栏目里点“连接”确认它的身份）" if not s.get("HostKey")
                 else "没有连着，用到时会自动连接")
        lines.append(f"- 「{s.get('Name')}」（{types.summary(s)}）：{access_text(k, agent, s)}；{state}；起始目录 {types.start_dir(s)}")
    seen = _viewing(k, agent)
    if seen:
        lines.append(seen)
    return _ok("\n".join(lines), f"{len(got)} 台")


def _status(k, s):
    st = link.get(k, s).stats()
    cpu = "暂时读不到" if st["cpu"] is None else f"{types.num(st['cpu'])}%"
    text = (f"服务器「{s.get('Name')}」（主机名 {st['hostname']}，{st['system']}，{st['cores']} 核）此刻：\n"
            f"- CPU：{cpu}\n"
            f"- 负载（1 / 5 / 15 分钟）：{types.num(st['load1'], 2)} / {types.num(st['load5'], 2)} / {types.num(st['load15'], 2)}\n"
            f"- 内存：已用 {types.byte_text(st['mem_used'])}，共 {types.byte_text(st['mem_total'])}（{types.num(st['mem_percent'])}%）\n"
            f"- 硬盘（根目录 /）：已用 {types.byte_text(st['disk_used'])}，共 {types.byte_text(st['disk_total'])}（{types.num(st['disk_percent'])}%）")
    return _ok(text, f"CPU {'—' if st['cpu'] is None else types.num(st['cpu']) + '%'}，内存 {types.num(st['mem_percent'])}%，"
                     f"硬盘 {types.num(st['disk_percent'])}%")


# ───────────────────────── 安全巡检 ─────────────────────────

def _security_check(k, s, ctx):
    result = link.get(k, s).run(AUDIT_SCRIPT.replace("\r\n", "\n"), 240, _cancel_of(ctx))
    if result.get("cancelled"):
        return _stopped()
    text = (result["output"] + ("\n" + result["error"] if result["error"].strip() else "")).replace("\r\n", "\n").strip()
    cut = len(text) > MAX_AUDIT_OUTPUT
    if cut:
        text = text[:MAX_AUDIT_OUTPUT]
    user = s.get("User") or ""
    head = (f"服务器「{s.get('Name')}」的安全巡检结果（命令由工作台固定、全部只读；登录账号是 {user}，" +
            ("能看到全部内容" if user == "root" else "不是 root，有些项可能看不全") + "）。" +
            ("巡检超过 4 分钟，被停下了，下面是已经拿到的部分。" if result["timed_out"] else "") +
            (f"输出太长，只保留了前 {MAX_AUDIT_OUTPUT:,} 字。" if cut else "") +
            "\n请逐项判断有没有入侵的迹象（陌生的登录来源、新增的账号或公钥、陌生的监听端口和连接、从临时目录运行的程序、可疑的定时任务、近期被改的系统文件等），"
            "说明依据；某一项报错或为空只说明这台服务器缺那个命令或没有那类记录。\n\n")
    return _ok(head + text, "巡检超时，只拿到一部分" if result["timed_out"] else "巡检完成")


# ───────────────────────── 文件 ─────────────────────────

def _extension(name) -> str:
    """和 .NET 的 Path.GetExtension 一样：最后一个点开始（".pem" 的后缀是 ".pem"）；点在最后时没有后缀。"""
    at = name.rfind(".")
    return "" if at < 0 or at == len(name) - 1 else name[at:]


def looks_like_key_name(file_name) -> bool:
    """按名字看，这个文件是不是通常用来存密钥的。"""
    name = (file_name or "").lower()
    return (any(name == s or name.startswith(s + ".") for s in SECRET_NAMES) or
            any(part in name for part in KEY_NAME_PARTS) or
            _extension(name) in SECRET_EXTENSIONS)


def secret_reason(path):
    """这个路径是不是通常保存登录密钥、账号密码的地方；是的话说明原因，不是返回 None。"""
    path = types.normalize(path)
    lower = path.lower()
    parts = [p for p in lower.split("/") if p]
    name = parts[-1] if parts else ""
    if ".ssh" in parts or ".gnupg" in parts:
        return "这是存放登录密钥的文件夹"
    if lower in ("/etc/shadow", "/etc/shadow-", "/etc/gshadow", "/etc/gshadow-") or lower.startswith("/etc/sudoers"):
        return "这是系统保存账号密码和管理员权限的文件"
    if name.startswith("ssh_host_") and name.endswith("_key"):
        return "这是服务器自己的身份密钥"
    if name in (".netrc", ".pgpass", ".git-credentials", "authorized_keys"):
        return "这类文件保存登录凭据"
    if looks_like_key_name(name):
        return "这类文件通常保存密钥"
    return None


def _safe(k, s, given):
    """
    把模型给的路径整理成完整路径，并做密钥检查——按它写的名字查一遍，再按解开链接后的真实位置查一遍。
    返回 (path, real, refused)；不允许时 refused 是给模型的回话。
    """
    if not (given or "").strip() or not given.strip().replace("\\", "/").startswith("/"):
        return None, None, _refuse("服务器上的路径要写完整路径（以 / 开头）。", "路径不完整")
    path = types.normalize(given)
    reason = secret_reason(path)
    real = path
    if reason is None:
        real = link.get(k, s).real_path(path)
        reason = secret_reason(real)
        if reason is not None:
            reason += f"（{path} 是一个链接，实际指向 {real}）"
    if reason is None:
        return path, real, None
    return None, None, _refuse(f"{reason}，不允许 AI 读写。需要的话请用户自己在「服务器」栏目里处理。", "密钥类文件，已拒绝")


def _where(path, real):
    return path if real == path else f"{path}（是一个链接，实际位置 {real}）"


def _list_files(k, s, args):
    given = _str(args, "path")
    path = types.normalize((s.get("StartDir") or "/") if not (given or "").strip() else given)
    entries = link.get(k, s).listdir(path)
    lines = [f"{path} 下共 {len(entries)} 项" + (f"，只列出前 {MAX_LIST_ENTRIES} 项" if len(entries) > MAX_LIST_ENTRIES else "") + "："]
    for e in entries[:MAX_LIST_ENTRIES]:
        if e["is_dir"]:
            lines.append(f"{e['name']}/" + ("  （链接）" if e["is_link"] else ""))
        else:
            lines.append(f"{e['name']}  （{types.byte_text(e['size'])}，{types.when(e['modified'])}" + ("，链接" if e["is_link"] else "") + "）")
    return _ok("\n".join(lines) + "\n", f"{len(entries)} 项")


def _read_file(k, s, args):
    path, _real, refused = _safe(k, s, _str(args, "path"))
    if refused:
        return refused
    tail = _int(args, "tail_lines")
    f = link.get(k, s).read(path, MAX_FILE_BYTES, from_end=tail is not None)
    data = f["data"]
    if tail is not None and f["truncated"]:
        # 从文件中间开始读的：第一行多半不完整，丢掉它
        at = data.find(b"\n")
        data = data[at + 1:] if at >= 0 else data
    decoded = types.decode(data, f["truncated"] and tail is None)
    if decoded is None:
        return _fail("这不是文本文件，无法读取。", "不是文本文件")
    lines = decoded["text"].replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()         # 文件以换行结尾时多出来的空行

    if tail is not None:
        count = max(1, min(MAX_READ_LINES, tail))
        shown = lines[max(0, len(lines) - count):]
        return _ok(f"{path}（共 {types.byte_text(f['size'])}）的最后 {len(shown)} 行：\n" + "".join(line + "\n" for line in shown),
                   f"读了最后 {len(shown)} 行")

    if f["truncated"] and lines:
        lines.pop()         # 只读到开头一段：最后一行可能不完整
    start = max(1, _int(args, "start_line") or 1)
    most = max(1, min(MAX_READ_LINES, _int(args, "max_lines") or DEFAULT_READ_LINES))
    end = min(len(lines), start + most - 1)
    total = (f"{path} 有 {types.byte_text(f['size'])}，太大了，只读到了开头的 {len(lines)} 行（结尾部分请用 tail_lines 看）"
             if f["truncated"] else f"{path} 共 {len(lines)} 行")
    head = f"{total}，下面是第 {start}–{end} 行（其余部分用 start_line 继续读）：" if end < len(lines) or start > 1 else f"{total}："
    body = "".join(f"{i}\t{lines[i - 1]}\n" for i in range(start, end + 1))
    return _ok(head + "\n" + body, f"读了 {max(0, end - start + 1)} 行")


def _local_only_hint(k, agent, s):
    """
    用户对它完全放开了本机、却还在服务器上被问：在确认框里说清楚本机那个勾不放开服务器工具，去哪里改。
    没放开本机时不说。它在本机的命令真能用时照实说：命令能自己连上服务器，不经过这个确认框。
    """
    if not (agent or {}).get("FullLocal"):
        return None
    what = "改文件、运行命令" if access_of(k, agent, s) == EDIT_AND_RUN else "改文件"
    ai = model.find_ai(k, agent.get("AiId"))
    commands_live = _work_dir(k, agent) is not None and (ai is None or model.is_claude_code(ai) or ai.get("SupportsTools", True))
    p = _project_of(k, agent)
    where = f"左边栏项目「{p.get('Name')}」的团队" if p else "「AI 团队」"
    name, sname = agent.get("Name"), s.get("Name")
    return (f"为什么还会问：「{name}」的「完全放开本机」只放开这台电脑，不放开服务器工具，所以它用服务器工具在「{sname}」上{what}还是每次都先问你。" +
            ("（不过它在本机的命令能读到工作台保存的服务器密码和密钥、自己连上去，那样不经过这个确认框。）" if commands_live else "") +
            f"要它用服务器工具时也不再问，到{where}里点「{name}」，在右边「可以使用的服务器」里把「{sname}」改成最后一项「完全放开」（会先提醒你后果）。")


def _approve(k, agent, s, title, detail, ctx) -> bool:
    """
    问用户“允许 / 拒绝”（任何线程都行，框在界面线程上弹）。服务器上的改动没有“本轮都允许”，每次都问；
    只有用户对这台服务器“完全放开”了才不问。这一轮已经结束的话照样不做。
    """
    if _cancelled(ctx):
        return False
    if unconfirmed(k, agent, s):
        return True
    hint = _local_only_hint(k, agent, s)
    # 和本机的文件工具用同一个确认框（AI 引擎那一块的 tools_files.confirm）；还没有时用这里的
    tf = _tools_files()
    fn = getattr(tf, "confirm", None) if tf is not None else None
    if fn is not None:
        try:
            return bool(fn(k, agent, title, detail, cancel=_cancel_of(ctx), hint=hint)) and not _cancelled(ctx)
        except TypeError:
            pass
    from wp.ui import dialogs
    shown = detail if len(detail) <= 4000 else detail[:4000] + "\n……（太长了，完整内容见“详细信息”）"
    text = (f"「{(agent or {}).get('Name')}」{title}\n\n请看清楚下面的内容再决定。拒绝不会有任何影响，AI 会被告知这次没有执行。\n\n{shown}" +
            (f"\n\n{hint}" if hint else ""))
    answer = dialogs.ask(k, "需要你的确认", text, buttons=(ALLOW, REFUSE), default=REFUSE, danger=True, detail=detail)
    return answer == ALLOW and not _cancelled(ctx)


def _not_approved(k, agent, s, ctx, denied):
    """没批准时该怎么回：这一轮已经结束（确认框是自己关掉的）就说作废，否则是用户拒绝。"""
    if _cancelled(ctx):
        return _stopped() if unconfirmed(k, agent, s) else _abandoned()
    return _fail(denied, "用户已拒绝")


def _write_file(k, agent, s, args, ctx):
    path, real, refused = _safe(k, s, _str(args, "path"))
    if refused:
        return refused
    lk = link.get(k, s)
    given = _str(args, "content") or ""
    content = given.replace("\r\n", "\n")

    # 覆盖已有文件时沿用它原来的编码和换行方式；新建的文件用 UTF-8 和 Linux 换行
    encoding, bom = "utf-8", False
    exists = lk.exists(path)
    old_size = 0
    if exists:
        old = lk.read(path, MAX_FILE_BYTES)
        old_size = old["size"]
        decoded = None if old["truncated"] else types.decode(old["data"], False)
        if decoded and decoded["exact"]:
            encoding, bom = decoded["encoding"], decoded["bom"]
            if "\r\n" in decoded["text"]:
                content = content.replace("\n", "\r\n")

    name = s.get("Name")
    detail = (f"服务器：{name}（{types.summary(s)}）\n文件：{_where(path, real)}\n" +
              (f"覆盖已有文件（原文件 {types.byte_text(old_size)}，会先备份到这台电脑上）" if exists else "新建文件") +
              f"\n\n──── 新内容 ────\n{given}")
    title = f"想覆盖服务器「{name}」上的文件 {path}" if exists else f"想在服务器「{name}」上新建文件 {path}"
    if not _approve(k, agent, s, title, detail, ctx):
        return _not_approved(k, agent, s, ctx, DENIED)

    backup = link.save_backup(k, s, path)        # 备份不成会抛出来，下面就不会写
    if _cancelled(ctx):
        return _stopped()                         # 备份的这会儿这一轮被停止了：不写
    lk.write(path, types.encode(content, encoding, bom))
    if backup:
        return _ok(f"已覆盖 {path}。原文件备份在用户电脑上：{backup}", "已覆盖（原文件已备份）")
    return _ok(f"已新建 {path}。", "已新建")


def _edit_file(k, agent, s, args, ctx):
    path, real, refused = _safe(k, s, _str(args, "path"))
    if refused:
        return refused
    lk = link.get(k, s)
    if not lk.exists(path):
        return _fail("没有这个文件。新建文件请用 server_write_file。", "文件不存在")

    f = lk.read(path, MAX_FILE_BYTES)
    decoded = None if f["truncated"] else types.decode(f["data"], False)
    if decoded is None:
        return _fail("文件太大或不是文本文件，无法修改。", "无法修改")
    if not decoded["exact"]:
        return _fail("这个文件的文字编码拿不准，改了可能把它存坏，所以没有修改。", "编码拿不准，没有修改")

    text = decoded["text"]
    old_text, new_text = _str(args, "old_text") or "", _str(args, "new_text") or ""
    if not old_text:
        return _fail("old_text 不能为空。", "参数不完整")
    # 模型给的换行和文件里的换行方式对齐之后再比对
    old_text, new_text = old_text.replace("\r\n", "\n"), new_text.replace("\r\n", "\n")
    if "\r\n" in text:
        old_text, new_text = old_text.replace("\n", "\r\n"), new_text.replace("\n", "\r\n")

    first = text.find(old_text)
    if first < 0:
        return _fail("在文件里没有找到 old_text。请先用 server_read_file 确认原文，要求一字不差。", "没找到要替换的原文")
    if text.find(old_text, first + len(old_text)) >= 0:
        return _fail("old_text 在文件里出现了不止一次。请多带几行上下文，让它只匹配一处。", "原文不唯一")

    name = s.get("Name")
    detail = (f"服务器：{name}（{types.summary(s)}）\n文件：{_where(path, real)}\n原文件会先备份到这台电脑上。"
              f"\n\n──── 原来 ────\n{_str(args, 'old_text')}\n\n──── 改成 ────\n{_str(args, 'new_text')}")
    if not _approve(k, agent, s, f"想修改服务器「{name}」上的文件 {path}", detail, ctx):
        return _not_approved(k, agent, s, ctx, DENIED)

    # 用户看确认框的这段时间里，文件要是被别人改了，就不能再按刚才读到的内容写回去
    now = lk.read(path, 0)
    if now["size"] != f["size"] or now["modified"] != f["modified"]:
        return _fail("这个文件刚刚被别处改动过，没有修改。请重新读取后再试。", "文件刚被改动，没有修改")

    backup = link.save_backup(k, s, path)
    updated = text[:first] + new_text + text[first + len(old_text):]
    if _cancelled(ctx):
        return _stopped()
    lk.write(path, types.encode(updated, decoded["encoding"], decoded["bom"]))
    return _ok(f"已修改 {path}。原文件备份在用户电脑上：{backup}", "已修改（原文件已备份）")


# ───────────────────────── 命令 ─────────────────────────

def _run_command(k, agent, s, args, ctx):
    command = _str(args, "command")
    if not (command or "").strip():
        return _fail("命令是空的。", "参数不完整")
    folder = (_str(args, "folder") or "").strip()
    if folder and not folder.startswith("/"):
        return _refuse("folder 要写完整路径（以 / 开头）。", "路径不完整")

    # 命令能做什么没法事先限定，所以逐条确认（用户完全放开了这台服务器时除外）
    name = s.get("Name")
    if not _approve(k, agent, s, f"想在服务器「{name}」上运行一条命令",
                    f"服务器：{name}（{types.summary(s)}）\n运行位置：{folder or '登录后的主目录'}\n\n──── 命令 ────\n{command}\n\n"
                    f"命令会以账号 {s.get('User')} 的身份在服务器上执行，这个账号能做的事它都能做。请确认看得懂再允许。", ctx):
        return _not_approved(k, agent, s, ctx, "用户拒绝运行这条命令。请不要重试，先问问用户想怎么做。")

    full = f"cd -- {types.quote(folder)} || exit 1\n{command}" if folder else command
    result = link.get(k, s).run(full, COMMAND_TIMEOUT, _cancel_of(ctx))
    if result.get("cancelled"):
        return _stopped()

    text = (result["output"].rstrip() + ("\n" + result["error"].rstrip() if result["error"].strip() else "")).strip().replace("\r\n", "\n")
    length = len(text)
    if length > MAX_COMMAND_OUTPUT:
        text = f"（输出共 {length:,} 字，只保留最后 {MAX_COMMAND_OUTPUT:,} 字）\n" + text[length - MAX_COMMAND_OUTPUT:]
    if result["timed_out"]:
        return _fail(f"命令运行超过 {COMMAND_TIMEOUT} 秒，已被终止。已有输出：\n{text}", "超时，已终止")
    body = f"退出码 {result['exit_code']}。\n{text or '（没有输出）'}"
    return _ok(body, "运行成功") if result["exit_code"] == 0 else _fail(body, f"运行失败（退出码 {result['exit_code']}）")
