"""
「AI 明细」里各项权限下面的说明文字，和打开“完全放开”之前的警告（和 C# 版 Views/OrgDetailView.Summaries.cs 一样）。
都是只读的小函数：给一个主体，返回一段话。权限的事实（工作目录、禁区、服务器权限……）见 wp.ui.team.access。
"""
from wp.agents import org
from wp.core import model
from wp.ui.team import access

FULL_LEVEL = 4          # 服务器下拉框里“完全放开”是第几项（排在四档权限后面）

SERVER_CHOICES = ["不能用", "只能查看（用量、目录、文件内容、安全巡检）", "可以改文件（每次都先问我）", "可以改文件、运行命令（每次都先问我）",
                  "完全放开：改文件、运行命令都直接做，不再问我"]


# 外部智能体（ACP）用派活、服务器、面板这些工作台工具时的说明（2026-12-29 起经工具通道交给它们）
EXTERNAL_NOTE = ("它由外部智能体「{name}」驱动：这些工具经工作台的工具通道（一个叫 workpanel 的 MCP 服务）交给它，"
                 "由工作台执行、照上面的规矩把关。要它那边支持 MCP 服务才用得上。")


# 2026-12-29 用真的 Grok Build 2.0.31 测出来的（它的“读本机文件也要问”、沙箱开关在 Windows 上都没起作用）
GROK_NOTE = (" Grok Build 实测：读文件、搜索，以及它认为只读的命令（cat、echo、type 这类）它不来问就直接做，工作目录以外的文件也能读到；"
             "写文件、删文件和会改东西的命令会来问，按上面的设置回答。")


def _program(ai):
    import os
    return os.path.splitext(os.path.basename((ai or {}).get("Command") or ""))[0].lower()


def external_clash(k, a):
    """外部智能体为什么会拒绝开工，半句话（接在“不过”之类的词后面）；不会拒绝时是 None。"""
    if not access.is_external(k, a):
        return None
    d = access.external_work_dir(k, a)
    fence = access.fence_clash(k, a, d or access.private_folder_path(k, a))
    if fence is None:
        return None
    if d is None:
        return "工作台给它准备的专属文件夹落在了工作台自己的数据或程序文件夹里"
    if access.is_private_fence(fence):
        return "它的工作目录和工作台给各个主体准备的专属文件夹重叠"
    return "它的工作目录和工作台自己的数据或程序文件夹重叠"


def local_open_now(k, a) -> bool:
    """
    本机的完全放开此刻真的起作用：直接接入的模型和 Claude Code 要有工作目录才有文件和命令工具（直接接入的模型还要开了“工具调用”）；
    外部智能体不需要工作目录，但工作目录和工作台自己的文件夹重叠时它根本不开工。
    """
    if not a.get("FullLocal"):
        return False
    if access.is_external(k, a):
        return external_clash(k, a) is None
    ai = access.ai_of(k, a)
    return access.work_dir_of(k, a) is not None and not (not model.is_claude_code(ai) and not access.supports_tools(ai))


def view_summary(k, a) -> str:
    by_rank = [x for x in model.cfg(k)["Agents"] if org.sees_by_rank(k, a, x)]
    others = ("查看会话的工具读不到上级和同级的会话。⚠ 但它对本机完全放开了，它的命令能读到工作台的设置文件，里面有所有主体的会话。"
              if local_open_now(k, a) else "上级和同级的会话看不到。")
    if by_rank:
        return f"它能看自己的会话，以及下级的会话：{'、'.join(x.get('Name') or '' for x in by_rank)}。" + others
    return "它只能看自己的会话。" + others


def team_summary(k, a) -> str:
    """它能不能派活、能不能新建下级：一句话说清楚。"""
    kids = org.children(k, a)
    ai = access.ai_of(k, a)
    parts = []
    if kids:
        parts.append(f"它可以把任务交给直接下级：{'、'.join('「' + (x.get('Name') or '') + '」' for x in kids)}，下级还能再往下交，最多 {access.max_depth()} 层。")
    if a.get("CanCreateSubordinates"):
        parts.append("它可以申请新建自己的下级，每次都会先问你；新下级一开始没有任何权限，要由你来开。")
    if a.get("CanAssignServers"):
        parts.append("它可以把任何一台服务器（包括以后新加的）分给直接下级，不用每次问你：最高到“改文件、运行命令”（改动照样每次问你），"
                     "不能给“完全放开”，你亲自设的它改不了；关掉这个开关，它分出去的就全部失效。" + ("" if kids else "（它现在还没有下级。）"))
    if access.is_external(k, a) and (kids or a.get("CanCreateSubordinates")):
        parts.append(EXTERNAL_NOTE.format(name=(ai or {}).get("Name")))
    return " ".join(parts)


def panel_summary(k, a) -> str:
    ai = access.ai_of(k, a)
    open_now = local_open_now(k, a)
    if not a.get("PanelAccess"):
        return ("没有允许它用面板工具。⚠ 但它对本机完全放开了，它的命令能读、能改工作台自己的设置文件（里面有面板上的全部内容，也包括权限）。"
                if open_now else "默认不允许：它看不到也改不了面板上的任何内容。")
    return (("⚠ 它对本机完全放开了：它的命令能读、能改工作台自己的设置文件（包括权限）和保存的密码，不会先问你。以下只是它用面板工具时的情况：" if open_now else "") +
            "它能看到并修改：便签、随手记、待办、工作流的步骤、栏目和方框的布局、架构图（方框、连线和挂的资料），以及服务器的名称、地址、端口、用户名。"
            "除了架构图，每一次修改都会先弹出来让你确认；架构图的改动直接生效（挂程序、脚本文件除外），画布上能一次撤销它这一轮的改动。"
            "改之前整份面板数据会自动备份。"
            "它始终改不了：任何主体的权限（包括它自己的）、密码和密钥、AI 接入、别的主体的会话。" +
            (" " + EXTERNAL_NOTE.format(name=ai.get("Name")) if access.is_external(k, a) else
             " 注意：它绑定的模型没有开“工具调用”，所以实际上用不了。" if ai is not None and not model.is_claude_code(ai) and not access.supports_tools(ai) else ""))


def server_summary(k, a) -> str:
    granted = access.granted(k, a)
    ai = access.ai_of(k, a)
    open_now = local_open_now(k, a)
    if not model.cfg(k)["Servers"]:
        return ""
    if not granted:
        return ("没有给它分配服务器，它用不了服务器工具。⚠ 但它对本机完全放开了，它的命令能读到工作台保存的服务器密码和密钥，可以自己连上去。"
                if open_now else "它现在碰不到任何服务器。")
    full = ["「" + (s.get("Name") or "") + "」" for s, _lv in granted if access.unconfirmed(a, s)]
    text = ("⚠ 它对本机完全放开了：它的命令能读到工作台保存的服务器密码和密钥，可以自己连上这些服务器，不经过下面的任何确认。以下只是它用服务器工具时的情况："
            if open_now else "")
    text += f"已分配 {len(granted)} 台。它可以对这些服务器做安全巡检（工作台写死的一组只读命令，不用你逐条确认，适合放进定时任务）。"
    if not full:
        text += "改文件和运行别的命令每一次都会先弹出来让你确认，改之前原文件会备份到这台电脑上；"
    else:
        text += (f"⚠ {'、'.join(full)}已完全放开：在上面改文件、运行命令都不会再问你，直接执行（改之前原文件仍会备份到这台电脑上）。" +
                 ("其余的改文件和运行别的命令每一次都会先弹出来让你确认；" if len(full) < len(granted) else ""))
    if not full and not open_now:      # 什么都没放开时，这一句和以前一字不差
        text += "服务器的密码、密钥和存密钥的文件（.ssh、.env、*.pem 等）它始终看不到。"
    else:
        text += (("工作台不会把服务器的密码、密钥交给它；" if open_now else "服务器的密码、密钥它看不到；") +
                 "它的文件工具读写不了存密钥的文件（.ssh、.env、*.pem 等）" + ("，但完全放开的服务器上它的命令拦不住。" if full else "。"))
    if any(not (s.get("HostKey") or "") for s, _lv in granted):
        text += " 其中有还没连接过的服务器：要先到「服务器」栏目里点一次“连接”，由你确认它的身份，AI 才能用。"
    if access.is_external(k, a):
        text += " " + EXTERNAL_NOTE.format(name=(ai or {}).get("Name"))
    elif ai is not None and not model.is_claude_code(ai) and not access.supports_tools(ai):
        text += " 注意：它绑定的模型没有开“工具调用”，所以实际上用不了。"
    return text


def full_local_server_note(k, a) -> str:
    """
    本机「完全放开」下面的一句：这个勾不放开服务器工具，哪几台服务器上它用服务器工具改东西还会先问你、去哪里改。
    只在本机放开了、又有还会先问的服务器时显示。
    """
    if a is None or not a.get("FullLocal"):
        return ""
    asking = [(s, lv) for s, lv in access.granted(k, a) if lv >= 2 and not access.unconfirmed(a, s)]
    if not asking:
        return ""

    def names(lst):
        return "、".join("「" + (s.get("Name") or "") + "」" for s, _lv in lst)
    parts = []
    run = [(s, lv) for s, lv in asking if lv == 3]
    edit = [(s, lv) for s, lv in asking if lv == 2]
    if run:
        parts.append(f"在服务器{names(run)}上改文件、运行命令")
    if edit:
        parts.append(f"在服务器{names(edit)}上改文件")
    return ("这个勾只放开这台电脑，不放开服务器工具：它用服务器工具" + "，".join(parts) + "，还是每次都会先问你" +
            ("（不过它在本机的命令能读到工作台保存的服务器密码和密钥、自己连上去，那样就不经过这些确认，见下面服务器的说明）" if local_open_now(k, a) else "") +
            "；要它用服务器工具时也不再问，到下面「可以使用的服务器」里逐台选最后一项「完全放开」。")


def code_labels(k, a):
    """完全放开时，固定的几句标签也要跟着改，免得和下面的说明打架：(第四档的文字, 工作目录的标题)。"""
    ext = access.is_external(k, a)
    if not a.get("FullLocal"):
        return "可以直接修改（自动备份原文件）", "工作目录（它只能碰这个文件夹里的东西）"
    if ext:
        return "可以直接修改（已完全放开：不限位置，不备份原文件）", "工作目录（已完全放开：它来请求的操作不限于这个文件夹）"
    return "可以直接修改（已完全放开：不再问我，仍自动备份原文件）", "工作目录（它的文件工具只能碰这个文件夹；已完全放开，命令不受这个限制）"


def code_summary(k, a) -> str:
    ext = access.is_external(k, a)
    d = access.external_work_dir(k, a) if ext else access.work_dir_of(k, a)
    files = access.files(a)
    ai = access.ai_of(k, a)
    unconfirmed = access.commands_unconfirmed(a)
    cmds = access.commands(a)
    if model.is_claude_code(ai):
        # Claude Code：能用哪些工具在启动它时就定死了，改文件和运行命令再由工作台把关
        tools = access.claude_tools_for(k, a)
        text = f"它由「{ai.get('Name')}」（Claude Code）驱动，用 Claude Code 自己的工具干活。工作台启动它时就按上面的设置限定了范围："
        if not tools:
            text += ("还没有选工作目录，所以它只能对话，碰不到任何文件。" if d is None and (files != 0 or cmds) else "它只能对话，碰不到任何文件。")
        else:
            text += {1: "可以查看这个文件夹里的文件，不能修改",
                     2: "可以修改这个文件夹里的文件，每次修改你都会先看到内容，点了允许才生效，原文件会自动备份",
                     3: "可以直接修改这个文件夹里的文件，不再询问，原文件会自动备份"}.get(files, "不能读写文件")
            text += ("；运行命令直接执行，不再问你（命令能做的事不受这个文件夹限制）。" if unconfirmed else
                     "；可以请求运行命令，每一条都要你确认（命令能做的事不受这个文件夹限制）。" if cmds else "；不能运行命令。")
            text += (" 它的文件工具碰不到这个文件夹之外的东西和密钥类文件（.env、.pem 等），但它的命令不受这个限制。它启动时不会加载你和项目里的 Claude Code 设置文件（但它的命令能读、能改这些文件），也用不了 Claude Code 自带的联网搜索。"
                     if unconfirmed else
                     " 这个文件夹之外的东西和密钥类文件（.env、.pem 等）它始终碰不到。它不会读取你和项目里的 Claude Code 设置文件，也不能联网搜索。")
    elif ext:
        # 外部智能体自己动手，工作台只能在它来“请求许可”时把关
        text = (f"它由外部智能体「{ai.get('Name')}」驱动，用的是对方自己的工具。上面的设置决定它来请求许可时工作台怎么回答：" +
                {0: "看文件、改文件一律拒绝", 1: "看文件允许，改文件拒绝", 2: "看文件允许，改文件每次问你"}.get(files, "看文件、改文件都允许") +
                ("；运行命令和其他说不清类别的操作也直接允许。" if unconfirmed else "；运行命令每次问你。" if cmds else "；运行命令拒绝。") +
                (f" 它的工作目录是 {d}。" if d is not None else
                 f" 还没有给它选工作目录，它在工作台给它准备的专属空文件夹 {access.private_folder_path(k, a)} 里干活。") +
                "注意：对方不来请求许可就直接做的事，工作台拦不住，请在它自己的设置里也把权限收紧。" +
                (GROK_NOTE if _program(ai) == "grok" else ""))
    elif files == 0 and not cmds:
        text = "它现在碰不到你电脑上的任何文件。"
    elif d is None:
        text = "还没有选工作目录，所以它仍然碰不到任何文件。" if not (a.get("WorkDir") or "").strip() else "这个文件夹不存在，所以它仍然碰不到任何文件。"
    else:
        text = {1: "它可以查看这个文件夹里的文件，但不能修改。",
                2: "它可以修改这个文件夹里的文件；每次修改你都会先看到内容，点了允许才生效，原文件会自动备份。",
                3: "它可以直接修改这个文件夹里的文件，不再询问；原文件会自动备份到工作台的 backups 文件夹。"}.get(files, "它不能读写文件。")
        if unconfirmed:
            text += " 它运行命令也直接执行，不再问你。注意：命令能做的事不受这个文件夹限制。"
        elif cmds:
            text += " 它还可以请求运行命令，每一条都要你确认。注意：命令能做的事不受这个文件夹限制。"
        text += (" 它的文件工具碰不到密钥类文件（.env、.pem 等）和这个文件夹之外的东西，但它的命令不受这个限制。" if unconfirmed else
                 " 密钥类文件（.env、.pem 等）和这个文件夹之外的东西，它始终碰不到。")

    # 按项目文件夹自动填的工作目录：外部智能体不用它（填上就等于给了它），要用户自己选过才算
    if ext and a.get("WorkDirFromProject") and access.work_dir_of(k, a) is not None:
        text += " 这里的工作目录是新建它时按项目文件夹自动填的：它由外部智能体驱动，不会用这个文件夹，仍在给它的专属文件夹里干活。要让它在这个文件夹里干活，点「选择…」自己选一下。"
    fences = [f for f in access.fenced_folders(k) if not access.is_private_fence(f)]
    clash = external_clash(k, a) if ext else None
    if ext and clash is not None:
        # 外部智能体的工作目录（或给它的专属文件夹）和工作台自己的文件夹重叠：它会拒绝开工
        if d is not None and any(access.is_under(f[0], d) for f in fences):
            text += " ⚠ 这个文件夹里包含工作台自己的数据和程序文件夹。它由外部智能体驱动，工作台挡不住它读那里的文件，所以它会拒绝开工：请换一个文件夹。"
        else:
            text += f" ⚠ {clash}。它由外部智能体驱动，工作台挡不住它读那里的文件，所以它会拒绝开工：" + ("请给它选一个工作目录。" if d is None else "请换一个文件夹。")
    elif not ext and d is not None and files >= 1 and any(access.is_under(f[0], d) for f in fences):
        # 工作目录把工作台自己的文件夹也包了进去（比如选了工作台的根目录）
        text += (" 这个文件夹里包含工作台自己的数据文件夹和程序文件夹：它的文件工具碰不到那两处（还有服务器的密钥文件），但它的命令拦不住。" if unconfirmed else
                 " 这个文件夹里包含工作台自己的数据文件夹和程序文件夹，那两处（还有服务器的密钥文件）它照样碰不到。")
        src = access.source_dir(k)
        if src and access.is_under(src, d):
            text += " 工作台的源代码在里面，" + {1: "它能看，不能改。", 2: "它能看，改的话每次先问你"}.get(files, "它能看，也能直接改、不会先问你（包括检查权限的代码）")
            if files != 1:
                text += ("；它的命令还能自己编译、替换或运行改过的程序，不一定等你在「设置 → 程序」里点“编译并换上”。" if unconfirmed else
                         "；改完要你在「设置 → 程序」里点“编译并换上”才生效。")

    # 完全放开：放在最前面说，并且说清楚它的命令能碰到什么
    if a.get("FullLocal"):
        if ext:
            head = ("它由外部智能体驱动，它来请求的任何操作（看文件、改文件、删文件、运行命令、联网等）工作台都直接允许，不限位置，也不备份原文件；"
                    "它能做到你自己在这台电脑上能做的一切（包括工作台自己的设置和保存的密钥）。" if local_open_now(k, a) else
                    "它由外部智能体驱动，它来请求的任何操作工作台都会直接允许，不限位置，也不备份原文件。" +
                    f"不过{clash}，它会拒绝开工，所以现在什么也做不了；" + ("给它选一个工作目录后才生效。" if d is None else "换一个文件夹后才生效。"))
        elif not local_open_now(k, a):
            head = ("改文件、运行命令都不会再问你。" + ("不过还没有选好工作目录" if access.work_dir_of(k, a) is None else "不过它绑定的模型没有开“工具调用”") +
                    "，所以现在仍然碰不到文件、也运行不了命令。")
        else:
            head = "改文件、运行命令都不会再问你。它的命令能做到你自己在这台电脑上能做的一切（包括工作台自己的设置和保存的密钥），工作台只拦得住它的文件工具。"
        text = "⚠ 已完全放开本机权限：" + head + " " + text
    return text


# ───────────────────────── 打开“完全放开”之前的警告 ─────────────────────────

def full_local_warning(k, a) -> str:
    external = access.is_external(k, a)
    return (f"确定要对「{a.get('Name')}」完全放开本机权限吗？\n\n"
            "打开后：\n" +
            ("· 它由外部智能体驱动，用的是它自己的工具。它来请求许可时，看文件、改文件、删文件、运行命令，以及联网、切换模式这类说不清类别的操作，工作台一律直接允许，不再问你；不限于工作目录，也不会备份原文件。\n"
             if external else
             "· 它改工作目录里的文件不再问你，直接生效（改之前仍会自动备份）；\n"
             "· 它运行命令不再逐条问你，直接执行。\n") +
            ("· 「可以使用的服务器」里的设置对这类 AI 不起作用（它用不了工作台的服务器工具），但它能读到工作台保存的服务器密码和密钥，可以自己连上服务器，工作台拦不住。\n\n"
             if external else
             "· 这个勾不放开服务器工具：它用服务器工具在服务器上改文件、运行命令，仍按「可以使用的服务器」里逐台的设置先问你。"
             "但它的命令能读到工作台保存的服务器密码和密钥，可以自己连上服务器，不经过那些确认。\n\n") +
            "请先想清楚：\n"
            "· 命令不受工作目录限制。你自己在这台电脑上能做的事它都能做：删文件、装软件、读到电脑上保存的各种登录信息和密钥，甚至改工作台自己的设置和权限。" +
            ("工作台对它的任何操作都拦不住。\n" if external else "工作台只拦得住它的文件工具，拦不住命令。\n") +
            "· 它看到的内容会发给驱动它的 AI 服务。\n"
            "· 它读到的内容（文件、网页、外部服务的结果、下级的回复）里如果藏着别人写的指令，它可能照着去做，而且不会再有确认框让你拦下来。\n"
            "· 它的上级派给它的活、定时任务里的活，它也会不问你直接做。\n\n"
            "只给你信得过的主体、并且只在它不会读到来路不明的内容时打开，随时可以回到这里关掉。")


def full_server_warning(k, a, server) -> str:
    return (f"确定要对「{a.get('Name')}」完全放开服务器「{server.get('Name')}」吗？\n\n"
            "打开后它在这台服务器上改文件、运行命令都不再问你，直接执行（改文件前仍会把原文件备份到这台电脑上）。\n\n"
            "请先想清楚：\n"
            f"· 命令以账号 {server.get('User') or ''} 的身份执行，这个账号能做的事它都能做，包括删除数据、停掉服务、改防火墙和登录设置。\n"
            "· 它的文件工具仍然不读写 .ssh、.env、*.pem 这类文件，但命令拦不住。\n"
            "· 服务器的身份指纹仍然只能由你确认。\n"
            "· 它读到的服务器日志、文件内容里如果藏着别人写的指令，它可能照着去做，而且不会再有确认框让你拦下来。\n"
            "· 它的上级派给它的活、定时任务里的活，它也会不问你直接做。\n\n"
            "只给你信得过的主体、并且只在它不会读到来路不明的内容时打开，随时可以改回去。")


def confirm_full_local(k, a) -> bool:
    from wp.ui import dialogs
    return dialogs.confirm(k, "完全放开本机权限", full_local_warning(k, a), danger=True)


def confirm_full_server(k, a, server) -> bool:
    from wp.ui import dialogs
    return dialogs.confirm(k, "完全放开服务器", full_server_warning(k, a, server), danger=True)
