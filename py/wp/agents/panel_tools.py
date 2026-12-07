"""
让 AI 主体查看和修改面板上的内容（和 C# 版 PanelTools.cs 一样）。只有用户在「AI 团队」里给它打开了“修改面板的权限”
（PanelAccess）才有这些工具——项目架构图例外：在项目里的主体没开这个权限也能看、改自己大项目里各个项目的图（见 panel_tools_arch）。

能碰的只有这些：便签、随手记、待办、工作流的步骤、栏目和方框的布局、定时任务，以及服务器的名称、地址、端口、用户名、起始目录。
每一次修改都先弹确认框（没有“本轮都允许”），改之前整份面板数据先备份一份。架构图例外：改动直接生效（见 panel_tools_arch._direct）。

这里没有、以后也不要加的：改任何主体的权限（包括它自己的）、看或改密码和密钥、改 AI 接入、读别的主体的会话。
道理很简单：权限本身就存在面板数据里，AI 要是能改权限，用户设的其他限制就都不算数了。

具体的修改分在 panel_tools_widgets（随手记、便签、待办、工作流、布局）、panel_tools_schedules、panel_tools_servers。
"""
from wp.agents import schedule, team_util, tools_files
from wp.core import model, secret, store

COLS, ROWS = model.COLS, model.ROWS
MAX_TEXT = 20000
DENIED = "用户拒绝了这次修改。请不要重试，先问问用户想怎么做。"

# 这些参数名一出现就拒绝：登录信息只能由用户自己填，免得模型以为“改成功了”
SECRET_ARGS = ("password", "pass", "passwd", "key", "key_path", "private_key", "passphrase", "host_key", "hostkey",
               "fingerprint", "auth", "token", "secret")


def is_panel_tool(name):
    return bool(name) and (name.startswith("panel_") or name in ("arch_read", "arch_change"))     # 架构图的两个见 panel_tools_arch


def _p(name, type_, description, required=False):
    return name, type_, description, required


def definitions(k, a):
    from wp.agents import panel_tools_arch, tools_team
    define = tools_team.define
    if not a.get("PanelAccess"):
        # 没开面板权限：别的面板工具都没有，只有项目架构图（限它所在大项目里的项目，改动直接生效）
        return panel_tools_arch.definitions(k, a)
    widget = _p("widget", "string", "方框的编号（panel_overview 里 # 后面那几位）或标题。面板上这种方框只有一个时可以不填")
    index = _p("index", "integer", "第几条（从 1 开始，顺序以 panel_read 列出的为准）")
    return [
        define("panel_overview", "查看工作台面板上有什么：有哪些栏目，每个栏目里有哪些方框（编号、位置、大小、内容概况），以及已添加的服务器。"),
        define("panel_read", "读取面板上一个方框的完整内容：随手记的文字、便签、待办、工作流的步骤。", widget),
        define("panel_note", "修改一个“随手记”方框里的文字。用户会先看到改动并决定是否允许。",
               widget, _p("text", "string", "新的文字", True),
               _p("mode", "string", "replace = 整个替换（默认）；append = 接在原来的后面")),
        define("panel_sticky", "在一个“时间便签”方框里加、改、删便签，或者勾上、取消勾选。用户会先确认。",
               _p("action", "string", "add = 加一条；edit = 改一条；remove = 删一条；done = 勾上；undone = 取消勾选", True),
               widget, index,
               _p("text", "string", "便签的内容（add 必填，edit 可选）"),
               _p("time", "string", "提醒时间，比如 15:30、明天 9:00、11-27 14:00；不要时间就不填。edit 时填 none 表示去掉时间")),
        define("panel_todo", "在一个“待办清单”方框里加、改、删待办，或者勾上、取消勾选。用户会先确认。",
               _p("action", "string", "add = 添加（text 里一行一条，可以一次加多条）；edit = 改一条；remove = 删一条；done = 勾上；undone = 取消勾选", True),
               widget, index,
               _p("text", "string", "待办的内容（add、edit 必填）")),
        define("panel_workflow", "修改一个“工作流”方框：加、改、删步骤，或者改它的输入内容。用户会先确认。",
               _p("action", "string", "add_step = 加一个步骤；edit_step = 改一个步骤；remove_step = 删一个步骤；set_input = 改工作流的输入内容", True),
               widget, index,
               _p("name", "string", "步骤的名称"),
               _p("prompt", "string", "步骤的提示词。里面可以写 {{input}}（工作流的输入）和 {{prev}}（上一步的结果）"),
               _p("input", "string", "工作流的输入内容（set_input 用）")),
        define("panel_layout",
               f"调整栏目和方框的布局。每个栏目是 {COLS} 列 × {ROWS} 行的网格，方框的位置和大小都用格子数。用户会先确认；删除栏目或方框会连里面的内容一起删。",
               _p("action", "string",
                  "add_section = 新建栏目；rename_section = 给栏目改名或换图标；remove_section = 删除栏目；"
                  "add_widget = 在栏目里加一个方框；rename_widget = 给方框改标题；move_widget = 移动方框、改大小，或挪到另一个栏目；remove_widget = 删除方框", True),
               _p("section", "string", "栏目的名称或序号（从 1 开始）"),
               widget,
               _p("name", "string", "新的名称或标题"),
               _p("icon", "string", "栏目的图标（一个表情符号）"),
               _p("type", "string", "方框的种类（add_widget 用）：sticky 时间便签、note 随手记、todo 待办清单、workflow 工作流、chat AI 聊天、"
                                    "projects AI 项目表、team AI 团队层级、details AI 明细、server 服务器、schedule 定时任务、arch 架构图"),
               _p("col", "integer", f"左边从第几列开始（0 到 {COLS - 1}）"),
               _p("row", "integer", f"上边从第几行开始（0 到 {ROWS - 1}）"),
               _p("w", "integer", "宽几列"),
               _p("h", "integer", "高几行")),
        define("panel_schedule",
               "安排定时任务：到点把一段话交给某个主体去做，就像用户到点在聊天框里发给它一样（权限、确认框都照旧）。"
               "只能交给你自己或你的下级。用户会先确认。只在工作台开着时运行。",
               _p("action", "string", "add = 新建；edit = 修改；remove = 删除；enable = 打开；disable = 关闭", True),
               _p("task", "string", "要修改、删除、打开或关闭的定时任务现在的名称"),
               _p("name", "string", "名称（add 必填；edit 时表示改成的新名称）"),
               _p("agent", "string", "交给哪个主体去做（名称），默认是你自己"),
               _p("prompt", "string", "到点时发给它的话：要做什么，写完整（add 必填）"),
               _p("repeat", "string", "once = 只一次；daily = 每天；weekly = 每周；interval = 每隔一段时间（add 必填）"),
               _p("time", "string", "once 写日期和时间（比如 明天 9:00、11-28 14:30）；daily、weekly 写几点（比如 9:00）"),
               _p("days", "string", "weekly 用：每周哪几天，写 1 到 7（1 = 星期一，7 = 星期日），用逗号隔开，比如 1,3,5"),
               _p("every_minutes", "integer", "interval 用：每隔多少分钟（最少 5）")),
        define("panel_server",
               "添加一台服务器，或者修改已有服务器的名称、地址、端口、用户名、起始目录。用户会先确认。"
               "登录密码和密钥只能由用户自己到「设置 → 服务器」里填，这里看不到也改不了；删除服务器、给主体分配服务器也只能由用户来做。",
               _p("action", "string", "add = 添加；edit = 修改", True),
               _p("server", "string", "要修改的服务器现在的名称（edit 必填）"),
               _p("name", "string", "名称（add 必填；edit 时表示改成的新名称）"),
               _p("host", "string", "地址：IP 或域名（add 必填）"),
               _p("port", "integer", "SSH 端口，默认 22"),
               _p("user", "string", "登录用的用户名，默认 root"),
               _p("start_dir", "string", "文件树从哪个目录开始显示，默认 /")),
    ] + panel_tools_arch.definitions(k, a)


def s(args, key):
    v = (args or {}).get(key)
    return v if isinstance(v, str) else None


def i(args, key):
    return tools_files._int(args, key)


def _ref(args):
    w = s(args, "widget")
    return f"「{w}」" if (w or "").strip() else ""


def describe(name, args):
    if name in ("arch_read", "arch_change"):
        from wp.agents import panel_tools_arch
        return panel_tools_arch.describe(name, args)
    action = s(args, "action")
    idx = i(args, "index")
    if name == "panel_overview":
        return "查看面板上有什么"
    if name == "panel_read":
        return f"查看面板上的方框{_ref(args)}"
    if name == "panel_note":
        return ("往随手记里追加内容" if s(args, "mode") == "append" else "修改随手记") + _ref(args)
    if name in ("panel_sticky", "panel_todo"):
        what = "便签" if name == "panel_sticky" else "待办"
        return {"add": f"添加{what}：" + tools_files.clip(s(args, "text"), 40), "edit": f"修改第 {idx} 条{what}",
                "remove": f"删除第 {idx} 条{what}", "done": f"勾上第 {idx} 条{what}",
                "undone": f"取消勾选第 {idx} 条{what}"}.get(action, f"修改{what}")
    if name == "panel_workflow":
        return {"add_step": "给工作流加一个步骤" + (f"「{s(args, 'name')}」" if (s(args, "name") or "").strip() else ""),
                "edit_step": f"修改工作流的第 {idx} 步", "remove_step": f"删除工作流的第 {idx} 步",
                "set_input": "修改工作流的输入内容"}.get(action, "修改工作流")
    if name == "panel_layout":
        return {"add_section": f"新建栏目「{s(args, 'name')}」", "rename_section": f"修改栏目「{s(args, 'section')}」的名称或图标",
                "remove_section": f"删除栏目「{s(args, 'section')}」", "add_widget": f"在栏目「{s(args, 'section')}」里加一个方框",
                "rename_widget": f"把方框{_ref(args)}的标题改成「{s(args, 'name')}」", "move_widget": f"移动方框{_ref(args)}",
                "remove_widget": f"删除方框{_ref(args)}"}.get(action, "调整面板布局")
    if name == "panel_server":
        return f"添加服务器「{s(args, 'name')}」" if action == "add" else f"修改服务器「{s(args, 'server')}」的设置"
    if name == "panel_schedule":
        return {"add": f"新建定时任务「{s(args, 'name')}」", "edit": f"修改定时任务「{s(args, 'task')}」",
                "remove": f"删除定时任务「{s(args, 'task')}」", "enable": f"打开定时任务「{s(args, 'task')}」",
                "disable": f"关闭定时任务「{s(args, 'task')}」"}.get(action, "安排定时任务")
    return f"调用 {name}"


def brief(k, a, prefix=""):
    """写进系统提示里的说明。只是说明，限制由下面的代码强制执行。prefix：工具名前面多出来的一段（Claude Code 是 mcp__workpanel__）。"""
    if not a.get("PanelAccess"):
        from wp.agents import panel_tools_arch
        return panel_tools_arch.limited_brief(k, a, prefix)
    head = ("用户允许你查看和修改工作台面板上的内容：便签、随手记、待办、工作流的步骤、栏目和方框的布局、定时任务、架构图（方框、连线和挂的资料），以及服务器的名称和地址。"
            f"用名字以 {prefix}panel_ 开头的工具操作，动手前先用 {prefix}panel_overview 看一眼；架构图用 {prefix}arch_read 查看、{prefix}arch_change 修改。"
            "除了架构图，每一次修改用户都会先确认，被拒绝时不要重复尝试；架构图的改动直接生效（挂程序、脚本文件除外）。")
    if tools_files.commands_unconfirmed(a) and tools_files.work_dir_of(a) is not None:
        return head + ("主体的权限、密码和密钥、AI 接入、别的主体的会话、项目和上下级都不在其中：面板工具改不了它们，"
                       "也不要试着通过改文件、运行命令等别的办法去改，需要时请用户自己到界面上操作。")
    return head + "主体的权限、密码和密钥、AI 接入、别的主体的会话、项目和上下级都不在其中：你改不了，也不要试着通过改文件等别的办法去改，需要时请用户自己到界面上操作。"


# ───────────────────────── 执行 ─────────────────────────

def execute(k, a, name, args, ctx=None):
    """执行一个面板工具，返回 {"text", "is_error", "brief"}。"""
    if not a.get("PanelAccess"):
        from wp.agents import panel_tools_arch
        # 项目架构图例外：没开面板权限也能看、改（只限它所在大项目里的项目，见 panel_tools_arch._find）
        if not (name in panel_tools_arch.NAMES and panel_tools_arch.allowed_without_panel(k, a)):
            return tools_files.fail("用户没有允许你查看或修改面板。如确实需要，请让用户在「AI 团队」里打开“修改面板的权限”。", "未授权")
    secret_arg = next((key.lower() for key in (args or {}) if key.lower() in SECRET_ARGS), None)
    if secret_arg:
        return tools_files.fail(f"参数 {secret_arg} 不被接受：登录密码、密钥和服务器的身份指纹只能由用户自己到「设置 → 服务器」里填，AI 改不了。"
                                "这次什么都没有修改。", "想改登录信息，已拒绝")
    from wp.agents import panel_tools_arch, panel_tools_schedules, panel_tools_servers, panel_tools_widgets
    handlers = {
        "arch_read": lambda: panel_tools_arch.read(k, a, args, ctx),
        "arch_change": lambda: panel_tools_arch.change(k, a, args, ctx),
        "panel_overview": lambda: overview(k),
        "panel_read": lambda: read(k, args),
        "panel_note": lambda: panel_tools_widgets.note(k, a, args, ctx),
        "panel_sticky": lambda: panel_tools_widgets.sticky(k, a, args, ctx),
        "panel_todo": lambda: panel_tools_widgets.todo(k, a, args, ctx),
        "panel_workflow": lambda: panel_tools_widgets.workflow(k, a, args, ctx),
        "panel_layout": lambda: panel_tools_widgets.layout(k, a, args, ctx),
        "panel_server": lambda: panel_tools_servers.server(k, a, args, ctx),
        "panel_schedule": lambda: panel_tools_schedules.schedule_task(k, a, args, ctx),
    }
    fn = handlers.get(name)
    return fn() if fn else tools_files.fail("没有这个工具。")


def change(k, a, ctx, title, detail, apply, done, brief_text, notify=()):
    """所有修改都走这里：先问用户，再备份整份面板数据，然后才改（在界面线程上改）、才保存。notify：改完要发的事件 [(主题, 参数...)]。"""
    from wp.agents import tools
    cancel = ctx.cancel if ctx is not None else None
    if not tools_files.confirm(k, a, title, detail + "\n\n允许后，修改前会先把整份面板数据备份一份。", cancel):
        return tools_files.abandoned() if cancel is not None and cancel.is_set() else tools_files.fail(DENIED, "用户已拒绝")
    try:
        tools.on_ui(k, lambda: store.backup_panel(k))
    except Exception as e:
        return tools_files.fail("没能先备份面板数据，所以没有修改：" + str(e), "备份失败，没有修改")
    tools.on_ui(k, apply)
    store.save(k)
    for event in notify:
        k.bus.emit(*event)
    return tools_files.ok(done, brief_text)


# ───────────────────────── 找栏目、找方框 ─────────────────────────

def short_id(w):
    wid = w.get("Id") or ""
    return wid[:6] if len(wid) > 6 else wid


def kind_label(kind):
    return model.LABELS.get(kind, kind)


def named(section, w):
    return f"栏目「{section.get('Name', '')}」里的{kind_label(model.kind_of(w))}「{w.get('Title', '')}」"


def find_section(k, reference):
    reference = (reference or "").strip()
    sections = model.cfg(k)["Sections"]
    if not reference:
        return None, "请用 section 参数说明是哪个栏目（名称或序号，见 panel_overview）。"
    by_name = [x for x in sections if (x.get("Name") or "").strip().lower() == reference.lower()]
    if len(by_name) == 1:
        return by_name[0], None
    if len(by_name) > 1:
        return None, f"名叫「{reference}」的栏目不止一个，请改用序号（见 panel_overview）。"
    if reference.isdigit() and 1 <= int(reference) <= len(sections):
        return sections[int(reference) - 1], None
    names = "、".join("「" + x.get("Name", "") + "」" for x in sections)
    return None, f"没有找到栏目「{reference}」。现有的栏目：{names}。"


def find_widget(k, reference, kind=None):
    """按编号或标题找方框。kind：只接受这一种方框（没给 widget 参数、而面板上这种方框只有一个时，就是它）。返回 (栏目, 方框, 出错原因)。"""
    reference = (reference or "").strip().lstrip("#")
    every = [(sec, w) for sec in model.cfg(k)["Sections"] for w in sec.get("Widgets", [])]
    label = "方框" if kind is None else f"“{kind_label(kind)}”方框"
    if not reference:
        only = [x for x in every if kind is None or model.kind_of(x[1]) == kind]
        if len(only) == 1:
            return only[0][0], only[0][1], None
        return None, None, (f"面板上没有{label}。" if not only
                            else f"面板上的{label}不止一个，请用 widget 参数说明是哪一个（编号见 panel_overview）。")
    found = [x for x in every if (x[1].get("Id") or "").lower().startswith(reference.lower())]
    if len(found) != 1:
        by_title = [x for x in every if (x[1].get("Title") or "").strip().lower() == reference.lower()]
        # 标题重名时，只在要找的那一种里再挑一次
        if len(by_title) > 1 and kind is not None and sum(1 for x in by_title if model.kind_of(x[1]) == kind) == 1:
            by_title = [x for x in by_title if model.kind_of(x[1]) == kind]
        if len(by_title) > 1 or (not by_title and len(found) > 1):
            return None, None, f"对得上「{reference}」的方框不止一个，请改用编号（见 panel_overview）。"
        if not by_title:
            return None, None, f"没有找到方框「{reference}」。编号和标题见 panel_overview。"
        found = by_title
    section, w = found[0]
    if kind is not None and model.kind_of(w) != kind:
        return None, None, f"{named(section, w)}不是{label}。"
    return section, w, None


def summary(k, w):
    kind = model.kind_of(w)
    if kind == "Sticky":
        st = w.get("Stickies") or []
        return "没有便签" if not st else f"{len(st)} 条便签，{sum(1 for x in st if x.get('Done'))} 条已勾上"
    if kind == "Note":
        text = w.get("Text") or ""
        return "空的" if not text else f"{len(text)} 字"
    if kind == "Todo":
        td = w.get("Todos") or []
        return "没有待办" if not td else f"{len(td)} 条待办，{sum(1 for x in td if not x.get('Done'))} 条未完成"
    if kind == "Workflow":
        return f"{len(w.get('Steps') or [])} 个步骤"
    if kind == "Chat":
        agent = model.find_agent(k, w.get("AgentId"))
        return f"正在显示「{agent.get('Name', '')}」的会话" if agent else ""
    if kind == "Server":
        server = model.find_server(k, w.get("ServerId"))
        return f"正在看「{server.get('Name', '')}」" if server else ""
    if kind == "Arch":
        arch = w.get("Arch") if isinstance(w.get("Arch"), dict) else {}
        return f"{len(arch.get('Nodes') or [])} 个方框，{len(arch.get('Links') or [])} 条连线（用 arch_read 查看）"
    if kind == "ProjectArch":
        sheets = w.get("ProjectArchs") if isinstance(w.get("ProjectArchs"), dict) else {}
        names = []
        for p in model.cfg(k).get("Projects") or []:
            arch = (sheets.get(p.get("Id")) or {}).get("Arch") or {}
            names.append(f"「{p.get('Name')}」{len(arch.get('Nodes') or [])} 个方框")
        return ("每个 AI 项目一张架构图：" + "，".join(names) if names else "跟着 AI 项目走，现在还没有项目") + \
            "（用 arch_read 加 project 参数查看）"
    return ""


def tick(done):
    return "[x]" if done else "[ ]"


def clip(text, n, keep_lines=False):
    text = text or ""
    if not keep_lines:
        text = text.replace("\r", "").replace("\n", " ")
    return text[:n] + "…" if len(text) > n else text


def normalize_path(path):
    """服务器上的路径整理成 /a/b 的样子（同 C# ServerPath.Normalize）。"""
    path = (path or "").strip().replace("\\", "/")
    if not path:
        return "/"
    parts = []
    for part in path.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def server_summary(sv):
    port = sv.get("Port") or 22
    return f"{sv.get('User', '')}@{sv.get('Host', '')}" + ("" if port == 22 else f":{port}")


def server_problem(sv):
    if not (sv.get("Host") or "").strip():
        return "还没填地址"
    if not (sv.get("User") or "").strip():
        return "还没填用户名"
    if sv.get("Auth") == "key":
        return "还没选密钥文件" if not (sv.get("KeyPath") or "").strip() else ""
    return "还没填密码" if not secret.get(sv, "Password") else ""


# ───────────────────────── 查看 ─────────────────────────

def overview(k):
    from wp.agents import panel_tools_schedules
    c = model.cfg(k)
    sections = c["Sections"]
    lines = [f"面板上有 {len(sections)} 个栏目（每个栏目是 {COLS} 列 × {ROWS} 行的网格；下面“位置”是 列,行，“大小”是 宽×高，单位都是格子）："]
    for n, sec in enumerate(sections, 1):
        widgets = sec.get("Widgets", [])
        lines.append(f"{n}. {sec.get('Icon', '')} {sec.get('Name', '')}" + ("（空的）" if not widgets else ""))
        for w in widgets:
            sm = summary(k, w)
            lines.append(f"   - #{short_id(w)} {kind_label(model.kind_of(w))}「{w.get('Title', '')}」 位置 {w.get('Col', 0)},{w.get('Row', 0)} "
                         f"大小 {w.get('W', 0)}×{w.get('H', 0)}" + ("：" + sm if sm else ""))
    text = "\n".join(lines) + "\n" + panel_tools_schedules.schedules_text(k)
    servers = c.get("Servers", [])
    lines = ["还没有添加服务器。" if not servers else "已添加的服务器（登录密码和密钥只有用户自己能看、能改）："]
    for sv in servers:
        p = server_problem(sv)
        lines.append(f"- 「{sv.get('Name', '')}」 {server_summary(sv)}，起始目录 {normalize_path(sv.get('StartDir'))}，"
                     + (p if p else "登录信息已填") + ("，身份已由用户确认" if sv.get("HostKey") else "，还没连接过"))
    text += "\n".join(lines)
    count = sum(len(sec.get("Widgets", [])) for sec in sections)
    return tools_files.ok(text.rstrip(), f"{len(sections)} 个栏目，{count} 个方框")


def read(k, args):
    from wp.agents import panel_tools_schedules
    section, w, error = find_widget(k, s(args, "widget"))
    if w is None:
        return tools_files.fail(error, "没找到方框")
    kind = model.kind_of(w)
    out = f"{named(section, w)}（#{short_id(w)}）"
    if kind == "Note":
        text = w.get("Text") or ""
        out += ("是空的。\n" if not text else f"，共 {len(text)} 字：\n")
        out += text[:MAX_TEXT] + f"\n（太长，只列出前 {MAX_TEXT} 字）" if len(text) > MAX_TEXT else text
    elif kind == "Sticky":
        st = w.get("Stickies") or []
        out += ("里没有便签。\n" if not st else f"里有 {len(st)} 条便签：\n")
        for n, x in enumerate(st, 1):
            due = model.parse_time(x.get("Due"))
            out += f"{n}. {tick(x.get('Done'))} {x.get('Text', '')}" + (f"（提醒时间 {due:%Y-%m-%d %H:%M}）" if due else "") + "\n"
    elif kind == "Todo":
        td = w.get("Todos") or []
        out += ("里没有待办。\n" if not td else f"里有 {len(td)} 条待办：\n")
        for n, x in enumerate(td, 1):
            out += f"{n}. {tick(x.get('Done'))} {x.get('Text', '')}\n"
    elif kind == "Workflow":
        steps = w.get("Steps") or []
        out += f"有 {len(steps)} 个步骤。输入内容：{w.get('WorkflowInput') or '（空）'}\n"
        for n, step in enumerate(steps, 1):
            out += f"第 {n} 步「{step.get('Name', '')}」\n  提示词：{step.get('Prompt', '')}\n"
            if (step.get("Output") or "").strip():
                out += "  上次的结果：" + clip(step["Output"], 1500) + "\n"
    elif kind == "Chat":
        out += "是一个 AI 聊天方框。里面显示的是某个主体的会话，会话不属于面板内容，在这里看不到。\n"
    elif kind == "Schedule":
        out += "是一个定时任务方框。\n" + panel_tools_schedules.schedules_text(k, with_prompts=True)
    elif kind == "Arch":
        out += f"是一张架构图（{summary(k, w)}）。请用 arch_read 看图和挂的资料，用 arch_change 修改。\n"
    elif kind == "ProjectArch":
        out += f"是项目架构图（{summary(k, w)}）。请用 arch_read / arch_change，并用 project 参数说明是哪个项目的图。\n"
    else:
        out += f"是一个“{kind_label(kind)}”方框，它显示的内容不存在面板里，这里只能调整它的位置、大小和标题。\n"
    return tools_files.ok(out.rstrip(), "已读取")
