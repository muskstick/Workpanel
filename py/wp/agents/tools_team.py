"""
团队里的工具（和 C# 版 AgentTools.Team.cs 一样）：查看会话、把任务交给直接下级、验收 / 打回下级的汇报、申请新建下级；
再加上 C# 版没有的：找用户允许它找的同事商量（ask_peer）。
这几样不碰用户的文件，所以 Claude Code 驱动的主体也通过工作台自带的通道拿到它们。
"""
import importlib
import os
import re

from wp.agents import background, team_util, tools_files
from wp.core import model, store

MAX_DEPTH = 4
MAX_IMAGES = 6          # 派活、打回、找人商量一次最多附这么多张图片；汇报里也最多交回这么多张
IMAGES_HELP = ("要给对方看的图片：图片文件的路径（可以写相对你工作目录的路径），一次最多 6 张。"
               "只能是你工作目录里的图片；工作台会把图真正附给对方，它能直接看到。")


def _p(name, type_, description, required):
    return name, type_, description, required


EFFORT_HELP = ("这件事要对方想多深，按难易来定：low = 简单、照着做的活；medium = 一般的活；high = 要动脑的活（写代码、分析、设计）；"
               "xhigh / max = 很难、做错了代价又大的才用。越高越慢、越费用户的额度。拿不准就不填，用它平时的。"
               "只管这一件事；用户自己给它定过档位的，以用户定的为准。")


HISTORY_HELP = ("这件事要不要带上对方以前的对话。all（默认）= 照它平时的；summary = 以前的对话只给它一份摘要（省 token，"
                "以前的细节它只记得个大概）；none = 以前的对话都不带，它只看这件事（和以前做过的事无关时最省）。"
                "这件事本身的来回（任务、汇报、打回）总是带上，它的知识点和规范也照常带。对外部智能体不起作用。")
COMPACT_HELP = ("这件事里对方的上下文超过多少 tokens 就把前面的内容压缩成摘要接着干：3万 / 5万 / 10万 / 15万 / 30万 / 50万，"
                "或者“上限”（不主动压）。它每用一次工具都要把整段上下文再发一遍，压得早省额度，压得晚前后细节记得清。不填就照它自己的。"
                "Claude Code、Codex 驱动的最少 10 万，直接接入的模型最少 2 万；外部智能体不起作用。")


def _steps_help(k):
    from wp.agents import runner
    limit, cap = runner.max_steps(k), runner.boss_steps_cap(k)
    return ("这件事最多让对方连续用几次工具（读一个文件、改一处、跑一条命令各算一次），到了它会被拦下、把没做完的情况告诉你。"
            + (f"不填就是用户定的 {limit} 次；活很大时可以多给，最多 {cap}；小事可以给少一点。" if limit else "用户没有限制次数；想让小事别拖太久可以定一个。")
            + "只对直接接入的模型和 Codex 起作用（Claude Code、外部智能体用自己的循环，工作台不数）。")


def define(name, description, *params):
    props, required = {}, []
    for pname, ptype, pdesc, preq in params:
        props[pname] = {"type": ptype, "description": pdesc}
        if ptype == "array":                    # 目前只用到“一串文字”（图片路径）
            props[pname]["items"] = {"type": "string"}
        if preq:
            required.append(pname)
    return {"name": name, "description": description, "parameters": {"type": "object", "properties": props, "required": required}}


def team_tools(k, a):
    tools = []
    c = model.cfg(k)
    if len(c.get("Agents", [])) > 1:
        tools.append(define("list_sessions", "列出你有权查看的其他主体的会话（你的下级，以及用户额外授权给你的）。"))
        tools.append(define("read_session", "读取另一个主体的会话记录。只能读你的下级和用户授权给你的主体；上级、同级和其他人的会话读不到。",
                            _p("agent", "string", "对方的名称", True),
                            _p("last", "integer", "只取最近多少条，默认 40，最多 200", False)))
    # 能新建下级的主体，一开始可能还没有下级：先把“派活”也给它，新建之后这一轮里就能直接用
    if team_util.children(k, a) or a.get("CanCreateSubordinates"):
        tools.append(define("delegate_task",
                            "把一项任务交给你的一位直接下级去做，并拿回它的结果。对方看不到你和用户的对话，所以任务描述要写完整。"
                            "几件互不相干的事可以同时交给几位下级。下级还可以把任务再交给它自己的下级，最多往下传 " + str(MAX_DEPTH) + " 层。",
                            _p("agent", "string", "直接下级的名称", True),
                            _p("task", "string", "任务的完整描述：要做什么、背景、期望的结果", True),
                            _p("effort", "string", EFFORT_HELP, False),
                            _p("max_steps", "integer", _steps_help(k), False),
                            _p("history", "string", HISTORY_HELP, False),
                            _p("compact_at", "string", COMPACT_HELP, False),
                            _p("images", "array", IMAGES_HELP, False),
                            _p("server", "string", SERVER_HELP, False)))
    # 用户允许它分服务器（AI 明细里的开关）：可以把任何一台服务器（包括以后新加的）分给直接下级
    if a.get("CanAssignServers") and team_util.children(k, a) and model.cfg(k).get("Servers"):
        all_names = "、".join(f"「{s.get('Name')}」" for s in model.cfg(k)["Servers"] if s.get("Name"))
        tools.append(define("assign_server",
                            "把一台服务器分给一位直接下级，或者改 / 收回你以前分给它的。现在有的服务器：" + all_names + "。"
                            "最高到“可以改文件、运行命令”（每次改动都要用户确认）；不能给“完全放开”（只有用户能开）；用户亲自给它设的你改不了。"
                            "只给够用的那一档：只读的检查就给“只能查看”。",
                            _p("agent", "string", "直接下级的名称", True),
                            _p("server", "string", "服务器的名称", True),
                            _p("access", "string", "给到哪一档：none = 收回；read = 只能查看；edit = 可以改文件；run = 可以改文件、运行命令"
                                                   "（改文件、运行命令每次都要用户确认）", True)))
    # 上级验收（用户在「团队设置」里打开的）：能派活的上级，还要能验收、打回下级的汇报
    if c.get("RequireReview") and any(t["name"] == "delegate_task" for t in tools):
        tools.append(define("accept_report", "验收通过一位直接下级的汇报：你检查过了，它做的这件事合格。",
                            _p("agent", "string", "直接下级的名称", True),
                            _p("note", "string", "给它的一句话（可以不写）", False)))
        tools.append(define("send_back",
                            "打回一位直接下级的汇报：它做的不合格。写清楚哪里不行、要怎么改，它会接着改（之前做过的它都记得），改完再汇报给你。"
                            "同一件事打回的次数有上限，到了上限整件事会停下来交给用户。",
                            _p("agent", "string", "直接下级的名称", True),
                            _p("problems", "string", "哪里不行、要怎么改，写具体", True),
                            _p("effort", "string", EFFORT_HELP + "打回时不填就和上次派这件事时一样；上次是想得不够才没做好的，可以调高一档。", False),
                            _p("max_steps", "integer", _steps_help(k) + "打回时不填就和上次一样。", False),
                            _p("history", "string", HISTORY_HELP + "打回时不填就和上次一样（这件事前面的来回总是带上）。", False),
                            _p("compact_at", "string", COMPACT_HELP + "打回时不填就和上次一样。", False),
                            _p("images", "array", IMAGES_HELP, False)))
    # 用户允许它直接找的同事（「AI 明细」里勾的）：不经过上级，直接把话发给对方、拿回对方的回复
    allowed = peers(k, a)
    if allowed:
        names = "、".join(f"「{x.get('Name', '')}」" for x in allowed)
        tools.append(define("ask_peer",
                            f"直接找人商量：把话发给对方，等它回复（你能直接找的：{names}；上级和直接下级默认就能找）。"
                            "这不是派活：给下级派正式任务（要它交回、你验收）用 delegate_task。对方看不到你和用户的对话，所以背景要写清楚。",
                            _p("agent", "string", "对方的名称", True),
                            _p("message", "string", "要对它说的话：想问什么、请它看什么、背景是什么", True),
                            _p("images", "array", IMAGES_HELP, False)))
    # 有上级的主体：随时可以主动向上级汇报（不等回复；上级忙就排队，见 wp.agents.reports）
    boss = team_util.parent(k, a)
    if boss is not None:
        tools.append(define("report_to_boss",
                            f"主动向你的上级「{boss.get('Name', '')}」汇报，交了就接着做你的事，不用等它回复（它正忙就排队，忙完马上看）。"
                            "在这些时候用：发现异常或可疑的情况、出了你处理不了或者要上级拿主意的事、用户让你向上级汇报。"
                            "一切正常、没有新情况就不要报。正在做上级交下来的事时不用这个：结果写进你交回的汇报里。",
                            _p("report", "string", "汇报的内容：发现了什么、证据、你已经做了什么、建议上级做什么。写完整，上级看不到你的会话", True)))
    if a.get("CanCreateSubordinates"):
        tools.append(define("create_subordinate",
                            "申请新建一个你的直接下级，用来分担任务。用户会先看到并决定是否同意。"
                            "新下级一开始没有任何权限（只能对话、出主意）；要让它碰文件、服务器或面板，需要用户自己在「AI 团队」里给。",
                            _p("name", "string", "下级的名称（不能和已有的主体重名）", True),
                            _p("role", "string", "它的职责：负责什么、该怎么做事", True),
                            _p("ai", "string", "用哪个 AI 驱动它：填「设置 → AI 接入」里已有的名称。留空就和你用同一个", False)))
    return tools


def _s(args, key):
    v = (args or {}).get(key)
    return v if isinstance(v, str) else None


def _time(m):
    t = model.parse_time(m.get("Time"))
    return f"{t.month}-{t.day} {t:%H:%M}" if t else ""


# ───────────────────────── 会话查看 ─────────────────────────

def _relation(k, viewer, target):
    if target.get("ParentId") == viewer.get("Id"):
        return "直接下级"
    return "下级" if team_util.sees_by_rank(k, viewer, target) else "用户授权"


def list_sessions(k, a, args, ctx):
    lst = team_util.viewable(k, a)
    if not lst:
        return tools_files.ok("除了你自己的会话，目前没有你可以查看的会话。", "没有可看的会话")
    lines = ["你可以查看这些主体的会话："]
    for t in lst:
        msgs = t.get("Messages") or []
        last = msgs[-1] if msgs else None
        lines.append(f"- {t.get('Name', '')}（{_relation(k, a, t)}）：{len(msgs)} 条消息" + (f"，最近一条在 {_time(last)}" if last else ""))
    return tools_files.ok("\n".join(lines) + "\n", f"{len(lst)} 个")


def read_session(k, a, args, ctx):
    target = team_util.by_name(k, _s(args, "agent"))
    if target is None:
        return tools_files.fail(f"没有名叫「{_s(args, 'agent')}」的主体。", "找不到这个主体")
    if target is a:
        return tools_files.fail("这是你自己的会话，内容已经在当前对话里了。", "是自己的会话")
    if not team_util.can_view(k, a, target):
        if team_util.parent(k, a) is target or team_util.is_in(a, team_util.descendants(k, target)):
            why = "它是你的上级"
        elif target.get("ParentId") == a.get("ParentId"):
            why = "它和你是同级"
        else:
            why = "它不是你的下级"
        return tools_files.fail(f"无权查看「{target.get('Name', '')}」的会话：{why}，用户也没有额外授权。如果确实需要，请告诉用户到「AI 团队」里给你授权。",
                                "无权查看，已拒绝")
    last = tools_files._int(args, "last")
    count = max(1, min(200, last if last is not None else 40))
    every = [m for m in target.get("Messages") or [] if (m.get("Content") or "").strip()]
    shown = every[max(0, len(every) - count):]
    name = target.get("Name", "")
    if not shown:
        return tools_files.ok(f"「{name}」的会话还是空的。", "会话为空")
    lines = [f"「{name}」的会话，共 {len(every)} 条，下面是最近的 {len(shown)} 条："]
    for m in shown:
        role = m.get("Role")
        who = (("用户" if not m.get("From") else f"{m['From']}（找它商量）" if m.get("Peer") else f"上级 {m['From']}") if role == "user"
               else "（操作）" if role == "tool" else name)
        lines.append(f"[{_time(m)}] {who}：{m.get('Content', '')}")
    return tools_files.ok("\n".join(lines) + "\n", f"读到 {len(shown)} 条")


# ───────────────────────── 图片：派活、打回、找人商量时附上；汇报里交回 ─────────────────────────

_MD_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)<>\n]+?)>?\s*\)")


def _as_image(k, a, path_text, keep=True):
    """
    a 工作目录里的一张图片 → 附件（dict）。不行时返回 (None, 原因)。和读文件一样的检查：出了工作目录、密钥、禁区都不行。
    keep=False：只是临时给对方看（汇报里带的图），不在数据文件夹里另存一份（见 wp.agents.attachments.from_file）。
    """
    from wp.agents import attachments as attaching
    from wp.agents import tools
    if tools_files.files_level(a) == "None":
        return None, "你没有看文件的权限"
    full, error = tools_files.resolve(k, a, path_text)
    if full is None:
        return None, error
    if not os.path.isfile(full):
        return None, "没有这个文件"
    ext = os.path.splitext(full)[1].lower()
    if ext not in attaching.SENDABLE and ext not in attaching.CONVERTIBLE:
        return None, "不是图片（只认 png、jpg、gif、webp 这类）"
    try:
        att = tools.on_ui(k, lambda: attaching.from_file(k, full, keep=keep))        # 读写图片要在界面线程
    except ValueError as e:
        return None, str(e)
    if (att or {}).get("Kind") != "image":
        return None, "这张图片打不开"
    return att, None


def _sender_images(k, a, args):
    """派活、打回、找人商量时附的图片（args["images"]：一串路径，也认用换行或分号隔开的一段字）。返回 (附件列表, 出错原因)。"""
    raw = (args or {}).get("images")
    if raw in (None, "", []):
        return [], None
    items = raw if isinstance(raw, list) else re.split(r"[\n;；]+", str(raw))
    paths = [str(x).strip().strip('"') for x in items if str(x).strip()]
    if len(paths) > MAX_IMAGES:
        return None, f"一次最多附 {MAX_IMAGES} 张图片"
    atts = []
    for path_text in paths:
        att, error = _as_image(k, a, path_text)
        if att is None:
            return None, f"图片「{path_text}」附不上：{error}"
        atts.append(att)
    return atts, None


def _report_images(k, sub, text):
    """
    汇报（或回复）里用 ![说明](路径) 写上的图片：在它（sub）的工作目录里的，做成附件交给上级看。
    返回 (附件列表, 附不上的说明)。最多 MAX_IMAGES 张。
    """
    atts, skipped, seen = [], [], set()
    for _alt, path_text in _MD_IMAGE.findall(text or ""):
        key = os.path.normcase(os.path.normpath(path_text.strip().strip('"')))
        if key in seen:                 # 同一张图写了好几次：只附一次
            continue
        seen.add(key)
        if len(atts) >= MAX_IMAGES:
            skipped.append(f"「{path_text}」（超过 {MAX_IMAGES} 张）")
            continue
        att, error = _as_image(k, sub, path_text.strip(), keep=False)
        if att is None:
            skipped.append(f"「{path_text}」（{error}）")
        else:
            atts.append(att)
    return atts, skipped


def _with_report_images(k, sub, outcome, reply):
    """把对方回复里的图片附进结果（outcome["images"]），并在文字后面说一句附了几张、哪几张没附上。"""
    atts, skipped = _report_images(k, sub, reply)
    if atts:
        outcome["images"] = atts
        outcome["text"] += f"\n\n（「{sub.get('Name', '')}」在里面附了 {len(atts)} 张图片，已经附在下面给你看。）"
    if skipped:
        outcome["text"] += "\n（这些图片没能附上：" + "、".join(skipped) + "。）"
    return outcome


def _sent_note(atts):
    return f"（附了 {len(atts)} 张图片）" if atts else ""


# ───────────────────────── 派活 ─────────────────────────

def _not_child(k, a, wanted):
    names = "、".join(c.get("Name", "") for c in team_util.children(k, a))
    return tools_files.fail(f"「{wanted}」不是你的直接下级。你的直接下级有：{names}。", "不是直接下级")


def review_footer(k, item):
    """下级汇报后面跟着的那句话：请上级验收，写明打回了几次、最多几次。"""
    c = model.cfg(k)
    sub = model.find_agent(k, item["sub"]) or {}
    return (f"\n\n【请验收】以上是「{sub.get('Name', '')}」的汇报。请认真检查：合格就用 accept_report 验收通过；"
            f"不合格就用 send_back 打回，写清楚哪里不行、要怎么改。"
            + ("" if c.get("SendBackUnlimited") else f"（这件事已经打回 {item['send_backs']} 次，最多 {c.get('SendBackLimit', 10)} 次。）"))


def _effort(k, target, text):
    """上级给这一件事定的思考程度：(它要的档位, 真正要用的档位, 要告诉它的话)。写得不对时第一个是 None。"""
    from wp.connect import effort
    want, ok = effort.parse(text)
    if not ok:
        return None, "", f"effort 只能是 {'、'.join(effort.ALL)} 之一（或者不填），不认识「{tools_files.clip(text, 20)}」。"
    level, said = effort.for_task(model.find_ai(k, target.get("AiId")), want)
    return want, level, said


def _steps(k, target, asked):
    """上级给这一件事定的工具次数：(它要的, 真正用的, 要告诉它的话)。写得不对时第一个是 None；没定是 (0, 0, "")。"""
    from wp.agents import runner
    if asked is None:
        return 0, 0, ""
    if asked < 1:
        return None, 0, "max_steps 要是一个大于 0 的整数（或者不填）。"
    ai = model.find_ai(k, target.get("AiId"))
    if model.is_external(ai):
        return asked, 0, ("它由 Claude Code 驱动" if model.is_claude_code(ai) else "它由外部智能体驱动") + "，用的是自己的循环，工作台不数它的工具次数，max_steps 对它不起作用"
    cap = runner.boss_steps_cap(k)
    if cap and asked > cap:
        return asked, cap, f"工具次数最多能给到 {cap}（用户定的 {runner.max_steps(k)} 次的 {runner.BOSS_STEPS_FACTOR} 倍），这次按 {cap} 来"
    return asked, asked, ""


def _context_choices(k, target, args, item=None):
    """上级给这件事定的 history、compact_at：(history, compact 的值, 记下来的原话, 要告诉上级的话)。写得不对时 history 是 None。"""
    from wp.agents import context
    ai = model.find_ai(k, target.get("AiId"))
    item = item or {}
    raw_history = _s(args, "history") or item.get("history") or ""
    mode, ok = context.parse_history(raw_history)
    if not ok:
        return None, None, {}, f"history 只能是 all、summary、none 之一（或者不填），不认识「{tools_files.clip(raw_history, 20)}」。"
    raw_compact = _s(args, "compact_at") or item.get("compact") or ""
    value, ok = context.parse_compact(raw_compact, context.DIRECT_MIN)
    if not ok:
        return None, None, {}, f"compact_at 写成 5万、10万、15万、30万 这样的大小，或者“上限”（或者不填）。不认识「{tools_files.clip(raw_compact, 20)}」。"
    notes = []
    if mode != "all" and ai is not None and ai.get("Protocol") == "acp":
        notes.append("它由外部智能体驱动，以前的对话由它自己管，history 对它不起作用")
        mode = "all"
    if value is not None:
        value, said = context.for_task(ai, value)
        if said:
            notes.append(said)
    return mode, value, {"history": mode if mode != "all" else "", "compact": raw_compact if value is not None else ""}, "；".join(notes)


ACCESS_WORDS = {"none": 0, "revoke": 0, "不能用": 0, "收回": 0, "read": 1, "view": 1, "readonly": 1, "只能查看": 1, "查看": 1,
                "edit": 2, "write": 2, "可以改文件": 2, "改文件": 2, "run": 3, "editandrun": 3, "可以改文件、运行命令": 3, "运行命令": 3}
ACCESS_NAMES = ["None", "ReadOnly", "Edit", "EditAndRun"]


def assign_server(k, a, args, ctx):
    """上级把服务器分给直接下级（用户在「AI 明细」里允许了才有这个工具）：任何一台都行，包括以后新加的；不能给“完全放开”。"""
    from wp.agents import server_tools
    if not a.get("CanAssignServers"):
        return tools_files.fail("用户没有允许你分配服务器。", "未授权")
    target = team_util.by_name(k, _s(args, "agent"))
    if target is None or target.get("ParentId") != a.get("Id"):
        return _not_child(k, a, _s(args, "agent"))
    wanted = (_s(args, "server") or "").strip()
    servers = model.cfg(k).get("Servers") or []
    server = next((s for s in servers if (s.get("Name") or "").strip().lower() == wanted.lower()), None)
    if server is None:
        all_names = "、".join(f"「{s.get('Name')}」" for s in servers if s.get("Name")) or "一台都没有"
        return tools_files.fail(f"没有名叫「{wanted}」的服务器。现在有的服务器：{all_names}。", "没有这台服务器")
    level = ACCESS_WORDS.get((_s(args, "access") or "").strip().lower().replace(" ", ""))
    if level is None:
        return tools_files.fail("access 只能是 none（收回）、read（只能查看）、edit（可以改文件）、run（可以改文件、运行命令）。", "档位写得不对")
    name, sname = target.get("Name", ""), server.get("Name", "")
    g = server_tools._grant(target, server)
    users = g is not None and not g.get("By")
    if users:
        return tools_files.fail(f"「{name}」对服务器「{sname}」的权限是用户亲自设的（{server_tools.access_text(k, target, server)}），你改不了；"
                                "要改请告诉用户。", "用户设的，不能改")

    def apply():
        rest = [x for x in target.get("Servers") or [] if not (isinstance(x, dict) and x.get("ServerId") == server.get("Id"))]
        if level > 0:
            rest.append({"ServerId": server["Id"], "Access": ACCESS_NAMES[level], "By": a["Id"], "Since": model.now_text()})
        target["Servers"] = rest
        what = (f"收回了服务器「{sname}」" if level == 0 else f"把服务器「{sname}」分给了它：{server_tools.access_name_text(level)}")
        target.setdefault("Messages", []).append(model.new_message(
            "tool", f"🔧 上级「{a.get('Name', '')}」{what}", AiName=name))
        store.audit(k, target, f"上级「{a.get('Name', '')}」{what}", "已生效")
        store.save(k)
        k.bus.emit("messages-changed", target.get("Id"))
        k.bus.emit("agents-changed")
    importlib.import_module("wp.agents.tools").on_ui(k, apply)       # 在界面线程上改，免得和界面、存盘同时改
    if level == 0:
        return tools_files.ok(f"已收回「{name}」对服务器「{sname}」的权限。", "已收回")
    return tools_files.ok(f"已把服务器「{sname}」分给「{name}」：{server_tools.access_name_text(level)}。"
                          f"派活时用 server 写明「{sname}」就行。它在服务器上改文件、运行命令仍然每次要用户确认。", "已分配")


SERVER_HELP = ("这件事要在哪台服务器上做（服务器的名称）：只能选这位下级能用的服务器——每位下级能用哪几台、能做到哪一步，"
               "见“你的直接下级”那一段。不涉及服务器就不填。")


def _server_choice(k, target, wanted):
    """
    上级派活时指定的服务器：只能是用户分配给这位下级的（不改任何权限，只是说清楚这件事去哪台做）。
    返回 (服务器的名称 或 ""、出错时给上级看的话)。
    """
    wanted = (wanted or "").strip()
    if not wanted:
        return "", None
    from wp.agents import server_tools
    servers = model.cfg(k).get("Servers") or []
    server = next((s for s in servers if (s.get("Name") or "").strip().lower() == wanted.lower()), None)
    name = target.get("Name", "")
    got = server_tools.granted(k, target)
    can = "、".join(f"「{s.get('Name')}」（{server_tools.access_text(k, target, s)}）" for s, _lv in got) or "一台都没有"
    if server is None:
        return None, (f"没有名叫「{wanted}」的服务器。「{name}」能用的服务器：{can}。")
    if server_tools.access_of(k, target, server) <= 0:
        boss = model.find_agent(k, target.get("ParentId"))
        hint = ("你可以先用 assign_server 把这台分给它，再交给它。" if boss is not None and boss.get("CanAssignServers") else
                "可以换一位能用这台服务器的下级；或者请用户到「AI 团队 → AI 明细」里给它开这台，"
                "或者选中你、在「🌐 服务器」那一段最下面勾上「允许它把服务器分给直接下级」，之后你就能自己分。")
        return None, (f"「{name}」现在不能用服务器「{server.get('Name')}」，这件事不能交给它在那台上做。它能用的服务器：{can}。" + hint)
    return server.get("Name") or wanted, None


def delegate(k, a, args, ctx):
    from wp.agents import run_context, runner
    target = team_util.by_name(k, _s(args, "agent"))
    if target is None or target.get("ParentId") != a.get("Id"):
        return _not_child(k, a, _s(args, "agent"))
    if ctx.depth >= MAX_DEPTH:
        return tools_files.fail("任务已经转了太多层，请自己完成或把结果报给上级。", "层级过深")
    name = target.get("Name", "")
    if model.is_busy(k, target.get("Id")):
        if background.boss_of(k, target.get("Id")) is not None:
            return tools_files.fail(f"「{name}」还在后台做你之前交给它的事，做完结果会自动交给你。新的事请换一位下级，或者等它交回。", "它在后台忙")
        return tools_files.fail(f"「{name}」正在处理别的任务，请稍后再交给它，或换一位下级。", "对方正忙")
    review = ctx.job.review
    last = ctx.job.last(a.get("Id"), target.get("Id"))
    if review and last is not None and last["awaiting"]:
        return tools_files.fail(f"「{name}」上一次的汇报你还没有验收：先用 accept_report 验收通过，或用 send_back 打回，再交新的任务给它。",
                                "上一次还没验收")
    want, level, said = _effort(k, target, _s(args, "effort"))
    if want is None:
        return tools_files.fail(said + "任务没有交出去。", "思考程度写得不对")
    asked, steps, said2 = _steps(k, target, tools_files._int(args, "max_steps"))
    if asked is None:
        return tools_files.fail(said2 + "任务没有交出去。", "工具次数写得不对")
    history, compact, keep, said3 = _context_choices(k, target, args)
    if history is None:
        return tools_files.fail(said3 + "任务没有交出去。", "写得不对")
    said = "；".join(x for x in (said, said2, said3) if x)
    atts, error = _sender_images(k, a, args)
    if atts is None:
        return tools_files.fail(error + "。任务没有交出去。", "图片附不上")
    server, error = _server_choice(k, target, _s(args, "server"))
    if server is None:
        return tools_files.fail(error + "任务没有交出去。", "这台服务器它用不了")
    task = (f"【这件事在服务器「{server}」上做】\n" if server else "") + (_s(args, "task") or "")
    since = model.now_text()            # 这件事从这一刻算起（打回时“这件事前面的来回”从这里开始）

    def record():
        item = {"boss": a["Id"], "sub": target["Id"], "task": task, "send_backs": 0, "awaiting": True,
                "server": server,       # 打回重做时还在这台服务器上做
                "effort": want,         # 打回重做时不另外定，就还用这一档
                "steps": asked, "since": since}
        item.update(keep)               # 带多少以前的内容、什么时候压缩：打回时不另外定就照这次的
        return item

    def later(reply, error):            # 转到后台的这件事做完了：结果排到上级那里（见 wp.agents.background）
        _hand_back(k, a, target, task, background.outcome_text(reply, error), said,
                   record() if error is None and model.cfg(k).get("RequireReview") else None)
    try:
        reply = background.run(k, a, target, task, ctx, later, from_agent=a, attachments=atts, effort=level, steps=steps,
                               history=history, since=since, compact=compact, server=server)
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            raise
        return tools_files.fail(f"「{name}」没能完成：{e}", "对方出错了")
    if reply is background.DETACHED:
        return tools_files.ok(background.MOVED_TEXT.format(name=name), f"「{name}」转到后台接着做")
    text = (reply if (reply or "").strip() else "（对方没有给出文字结果）") + (f"\n\n（工作台说明：{said}。）" if said else "")
    if not review:
        return _with_report_images(k, target, tools_files.ok(text, f"「{name}」已完成{_sent_note(atts)}"), reply)
    item = record()
    with ctx.job.lock:
        ctx.job.items.append(item)
    return _with_report_images(k, target, tools_files.ok(text + review_footer(k, item), f"「{name}」已汇报，等你验收"), reply)


def _hand_back(k, boss, sub, task, text, said, item):
    """（后台的线程里）转到后台的事做完了：把结果排到上级那里，上级闲着马上开一轮看，正忙就等它忙完（wp.agents.reports）。"""
    from wp.agents import reports
    footer = (f"\n\n（工作台说明：{said}。）" if said else "") + (review_footer(k, item) if item else "")
    importlib.import_module("wp.agents.tools").on_ui(k, lambda: reports.add_result(k, sub, boss, task, text, item, footer))


def _reviewable(k, a, args, ctx):
    """验收前的检查：对方是不是直接下级、有没有等着验收的汇报。返回 (下级, 那一项, 问题)。"""
    if not ctx.job.review:
        return None, None, tools_files.fail("这件事不要求上级验收（用户关掉了，或者是开始之后才打开的）。", "未打开")
    target = team_util.by_name(k, _s(args, "agent"))
    if target is None or target.get("ParentId") != a.get("Id"):
        return None, None, _not_child(k, a, _s(args, "agent"))
    item = ctx.job.last(a["Id"], target["Id"])
    if item is None or not item["awaiting"]:
        return target, None, tools_files.fail(
            f"「{target.get('Name', '')}」现在没有等你验收的汇报。验收、打回只能用在它交回来、你还没处理的汇报上；要交新的任务请用 delegate_task。",
            "没有待验收的汇报")
    return target, item, None


def accept_report(k, a, args, ctx):
    target, item, problem = _reviewable(k, a, args, ctx)
    if problem is not None:
        return problem
    item["awaiting"] = False
    note = (_s(args, "note") or "").strip()
    target.setdefault("Messages", []).append(model.new_message(
        "tool", AiName=target.get("Name", ""),
        Content=f"✓ 上级「{a.get('Name', '')}」验收通过了这件事" + ("：" + tools_files.clip(note, 200) if note else "")))
    k.bus.emit("messages-changed", target.get("Id"))
    return tools_files.ok(f"已验收通过「{target.get('Name', '')}」的汇报。", "已验收通过")


def send_back(k, a, args, ctx):
    """打回：下级带着问题接着改（它记得之前做过的），改完再汇报。打回的次数到了用户定的上限，整件事停下来交给用户。"""
    from wp.agents import run_context, runner
    target, item, problem = _reviewable(k, a, args, ctx)
    if problem is not None:
        return problem
    if ctx.depth >= MAX_DEPTH:
        return tools_files.fail("任务已经转了太多层，请自己完成或把结果报给上级。", "层级过深")
    name = target.get("Name", "")
    if model.is_busy(k, target.get("Id")):
        return tools_files.fail(f"「{name}」正在处理别的任务，请稍后再打回。", "对方正忙")
    c = model.cfg(k)
    limit = int(c.get("SendBackLimit") or 0)
    if not c.get("SendBackUnlimited") and item["send_backs"] >= limit:
        ctx.job.halt(f"「{a.get('Name', '')}」交给「{name}」的事" +
                     ("不合格，你定的是不合格就停下来问你" if item["send_backs"] == 0
                      else f"已经打回了 {item['send_backs']} 次还不合格，到了你定的上限（{limit} 次）"))
        return tools_files.fail("这件事打回的次数到了用户定的上限，工作台让整件事先停下来，交给用户决定。", "到了打回上限")

    want, level, said = _effort(k, target, _s(args, "effort") or item.get("effort") or "")
    if want is None:
        return tools_files.fail(said + "没有打回。", "思考程度写得不对")
    again = tools_files._int(args, "max_steps")
    asked, steps, said2 = _steps(k, target, again if again is not None else (item.get("steps") or None))
    if asked is None:
        return tools_files.fail(said2 + "没有打回。", "工具次数写得不对")
    history, compact, keep, said3 = _context_choices(k, target, args, item)
    if history is None:
        return tools_files.fail(said3 + "没有打回。", "写得不对")
    said = "；".join(x for x in (said, said2, said3) if x)
    atts, error = _sender_images(k, a, args)
    if atts is None:
        return tools_files.fail(error + "。没有打回。", "图片附不上")
    n = item["send_backs"] + 1
    text = (f"【打回重做，第 {n} 次】你上一次的汇报没有通过检查。问题：\n{(_s(args, 'problems') or '').strip()}\n\n"
            f"原来的任务：\n{tools_files.clip(item['task'], 1500)}\n\n请按上面的问题改好，再把结果汇报上来。")
    item["awaiting"] = False
    item["effort"] = want
    item["steps"] = asked
    item.update(keep)

    def later(reply, error):            # 转到后台改完了：结果排到上级那里，到时在新的一轮里验收（见 wp.agents.background）
        again_item = dict(item, send_backs=n, awaiting=True)
        _hand_back(k, a, target, text, background.outcome_text(reply, error), said, again_item)
    try:
        reply = background.run(k, a, target, text, ctx, later, from_agent=a, attachments=atts, effort=level, steps=steps,
                               history=history, since=item.get("since"), compact=compact, server=item.get("server") or "")
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            item["awaiting"] = True     # 改到一半被打断了：上一次的汇报照旧等着验收，不能就这么算了
            raise
        item["send_backs"] = n
        item["awaiting"] = True         # 上一次的汇报还在：可以再打回，也可以验收
        return tools_files.fail(f"「{name}」没能改完：{e}", "对方出错了")
    if reply is background.DETACHED:
        item["send_backs"] = n          # 这一轮里不再等它；改完的结果到时连同验收一起交回
        return tools_files.ok(background.MOVED_TEXT.format(name=name), f"「{name}」转到后台接着改")
    item["send_backs"] = n
    item["awaiting"] = True
    return _with_report_images(k, target, tools_files.ok((reply if (reply or "").strip() else "（对方没有给出文字结果）")
                                                         + (f"\n\n（工作台说明：{said}。）" if said else "") + review_footer(k, item),
                                                         f"「{name}」改好后又汇报了，等你验收"), reply)


# ───────────────────────── 找同事商量 ─────────────────────────

def hierarchy_peers(k, a):
    """上下级：它的上级和直接下级。上下级之间默认就能直接沟通，不用用户勾（这层关系是用户自己连的）。"""
    out = []
    boss = team_util.parent(k, a)
    if boss is not None and boss.get("Id") != (a or {}).get("Id"):
        out.append(boss)
    for kid in team_util.children(k, a):
        if all(x is not kid for x in out):
            out.append(kid)
    return out


def colleague_peers(k, a):
    """用户另外允许它直接找的同事（a 的 TalkIds，还在的；不含它自己和上下级；只算同一个大项目里的，大项目之间互相隔离）。"""
    from wp.agents import projects
    hier = hierarchy_peers(k, a)
    out = []
    for pid in (a or {}).get("TalkIds") or []:
        t = model.find_agent(k, pid)
        if (t is not None and t.get("Id") != a.get("Id") and all(x is not t for x in out + hier)
                and projects.same_team(k, a, t)):
            out.append(t)
    return out


def peers(k, a):
    """它能直接找的全部主体：上下级（默认就能）+ 用户允许的同事。"""
    return hierarchy_peers(k, a) + colleague_peers(k, a)


def _role(a, target):
    """a 对 target 来说是谁：上级 / 下级 / 同事。"""
    if target.get("ParentId") and target.get("ParentId") == a.get("Id"):
        return "上级"
    if a.get("ParentId") and a.get("ParentId") == target.get("Id"):
        return "下级"
    return "同事"


_TAILS = {
    "上级": "（这是你的上级找你商量，不是要你交回、验收的正式任务：直接回复它就行。）",
    "下级": "（这是你的下级找你商量：直接回复它就行。要它做正式的事，还是用派活。）",
    "同事": "（它不是你的上级：按你自己的职责和判断回复，你的回复会直接交给它。）",
}


def ask_peer(k, a, args, ctx):
    """
    直接找人商量：上下级默认就能找，别的同事要用户在「AI 明细」里允许。对方用自己的权限、按自己的职责做这一轮
    （改文件、运行命令照样按对方的设置问用户），回复交回来。对方正忙（包括正等着它这边回复）时不找，免得互相等成死结。
    """
    from wp.agents import run_context, runner
    wanted = _s(args, "agent") or ""
    target = team_util.by_name(k, wanted)
    allowed = peers(k, a)
    if target is None or not any(x is target for x in allowed):
        names = "、".join(f"「{x.get('Name', '')}」" for x in allowed) or "（没有）"
        return tools_files.fail(f"你不能直接找「{wanted}」。你能直接找的：{names}（上级和直接下级默认就能找；别的同事要用户在「AI 团队」里允许）。",
                                "未授权")
    message = (_s(args, "message") or "").strip()
    if not message:
        return tools_files.fail("需要 message（要对它说的话）。", "参数不完整")
    if ctx.depth >= MAX_DEPTH:
        return tools_files.fail("这件事已经转了太多层，请自己完成或把结果报给上级。", "层级过深")
    name = target.get("Name", "")
    if model.is_busy(k, target.get("Id")):
        waiting = getattr(ctx, "from_agent", None)
        if waiting is not None and waiting.get("Id") == target.get("Id"):
            # 上级把这件事交给它、正等着它交回：上级那一轮卡在“等你”上，回复不了
            return tools_files.fail(f"「{name}」是你的上级，正在等你交回这件事的结果，现在没法回复你。"
                                    "有问题就写进你的汇报里交回去，它看了会回复你（打回重做或者重新交代）。", "上级在等你交回")
        return tools_files.fail(f"「{name}」正在忙（在处理别的事，或者正等着你这边的回复），现在找不了它。可以稍后再找，或者先自己往下做。",
                                "对方正忙")
    atts, error = _sender_images(k, a, args)
    if atts is None:
        return tools_files.fail(error + "。话没有发出去。", "图片附不上")
    role = _role(a, target)
    text = f"【{role}「{a.get('Name', '')}」找你商量】\n{message}\n\n{_TAILS[role]}"
    try:
        reply = runner.run_and_wait(k, target["Id"], text, from_name=a.get("Name", ""), ctx=ctx, peer=True, attachments=atts)
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            raise
        return tools_files.fail(f"「{name}」没能回复：{e}", "对方出错了")
    return _with_report_images(k, target, tools_files.ok(reply if (reply or "").strip() else "（对方没有给出文字回复）",
                                                         f"「{name}」回复了{_sent_note(atts)}"), reply)


# ───────────────────────── 主动向上级汇报 ─────────────────────────

def report_to_boss(k, a, args, ctx):
    """下级主动把一份汇报交给直接上级：不等回复；上级正忙就排队（存在上级身上，工作台关了也不丢）。"""
    reports = importlib.import_module("wp.agents.reports")
    boss = team_util.parent(k, a)
    if boss is None:
        return tools_files.fail("你没有上级，有事直接在回复里告诉用户。", "没有上级")
    text = (_s(args, "report") or "").strip()
    if not text:
        return tools_files.fail("需要 report（汇报的内容）。", "参数不完整")
    if len(text) > reports.MAX_TEXT:
        return tools_files.fail(f"汇报太长了（{len(text)} 字），请精简到 {reports.MAX_TEXT} 字以内：写结论、关键证据和建议。", "太长")
    name = boss.get("Name", "")
    waiting = getattr(ctx, "from_agent", None)
    if waiting is not None and waiting.get("Id") == boss.get("Id"):
        return tools_files.fail(f"你正在做「{name}」交下来的事，它在等你交回结果：要汇报的写进你最后的回复里，就是交回给它的汇报。",
                                "上级在等你交回")
    if len([r for r in reports.pending(boss) if r.get("Kind") != "result"]) >= reports.MAX_PENDING:
        return tools_files.fail(f"「{name}」那边已经积了 {reports.MAX_PENDING} 份没看的汇报，先不收新的了。真的紧急，请在你的回复里写清楚告诉用户。",
                                "上级那边积压太多")
    count, busy = importlib.import_module("wp.agents.tools").on_ui(k, lambda: reports.add(k, a, boss, text))
    if busy:
        return tools_files.ok(f"已交给「{name}」。它正在忙，排在第 {count} 份，忙完马上看。你接着做你的事就行。", "已交出，排队中")
    return tools_files.ok(f"已交给「{name}」，它现在就看。你接着做你的事就行，不用等它回复。", "已交出")


# ───────────────────────── 新建下级 ─────────────────────────

def create_subordinate(k, a, args, ctx):
    """
    申请新建一个直接下级。用户同意了才建；新下级挂在申请者下面，一开始没有任何权限，
    也不会被授权再去新建下级——这些都只能由用户在「AI 团队」里给，主体没法借新建下级来给自己多开权限。
    """
    if not a.get("CanCreateSubordinates"):
        return tools_files.fail("用户没有允许你新建下级。如确实需要，请让用户在「AI 团队」里打开这一项。", "未授权")
    name = (_s(args, "name") or "").strip()
    role = (_s(args, "role") or "").strip()
    if not name or not role:
        return tools_files.fail("需要 name（名称）和 role（职责）。", "参数不完整")
    if len(name) > 40:
        return tools_files.fail("名称太长了，请控制在 40 个字以内。", "名称太长")
    if team_util.by_name(k, name) is not None:
        return tools_files.fail(f"已经有一个叫「{name}」的主体了，请换个名称。", "重名")

    ais = model.cfg(k).get("Ais", [])
    wanted = (_s(args, "ai") or "").strip()
    if wanted:
        ai = next((x for x in ais if (x.get("Name") or "").strip().lower() == wanted.lower()), None)
        if ai is None:
            have = "、".join("「" + x.get("Name", "") + "」" for x in ais)
            return tools_files.fail(f"「设置 → AI 接入」里没有叫「{wanted}」的 AI。已有的：{have}。", "没有这个 AI")
    else:
        ai = model.find_ai(k, a.get("AiId"))
    ai_text = "跟随默认 AI" if ai is None else ai.get("Name", "")
    ai_id = ai["Id"] if wanted else (a.get("AiId") or "")
    project = team_util.project_of(k, a)
    work_dir = team_util.default_work_dir(k, project, ai_id)
    detail = (f"名称：{name}\n职责：{role}\n由哪个 AI 驱动：{ai_text}（用它的额度）\n上级：「{a.get('Name', '')}」（就是提出申请的这个主体）\n"
              + (f"所属项目：「{team_util.path_name(k, project)}」" + (f"，工作目录先填项目文件夹 {work_dir}（还没有文件权限）" if work_dir else "") + "\n"
                 if project is not None else "")
              + "\n新下级一开始没有任何权限：不能碰文件、服务器和面板，也不能再新建下级，只能对话、出主意。"
              + f"「{a.get('Name', '')}」可以把任务交给它。要给它开权限，请到「AI 团队」里设置。")
    cancel = ctx.cancel if ctx is not None else None
    if not tools_files.confirm(k, a, f"想新建一个下级「{name}」", detail, cancel):
        if cancel is not None and cancel.is_set():
            return tools_files.abandoned()
        return tools_files.fail("用户没有同意新建这个下级。请不要重试，先问问用户想怎么安排。", "用户已拒绝")

    # 新下级和上级在同一个项目里，放在上级下面一块空地上
    x, y = team_util.spot_for_new_child(k, a)
    agent = model.new_agent(name, Role=role, AiId=ai_id, ParentId=a["Id"], X=float(x), Y=float(y),
                            ProjectId=a.get("ProjectId") or "", WorkDir=work_dir)
    if work_dir:
        agent["WorkDirFromProject"] = True

    def add():
        model.cfg(k)["Agents"].append(agent)
    _on_ui(k, add)
    store.audit(k, a, f"经用户同意新建了下级「{name}」（{ai_text}）", "已生效")
    store.save(k)
    k.bus.emit("agents-changed")
    return tools_files.ok(f"已新建你的下级「{name}」，由 {ai_text} 驱动。它现在只能对话；要它碰文件、服务器或面板，请告诉用户到「AI 团队」里给它开权限。"
                          "可以用 delegate_task 把任务交给它。", "已新建下级")


def _on_ui(k, fn):
    from wp.agents import tools
    return tools.on_ui(k, fn)
