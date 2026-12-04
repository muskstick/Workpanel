"""面板工具：定时任务（和 C# 版 PanelTools.Schedules.cs 一样）。只能交给自己或自己的下级，每次改动都要用户确认。"""
import datetime

from wp.agents import panel_tools as pt
from wp.agents import schedule, team_util, tools_files
from wp.core import model

fail = tools_files.fail

DAY_NAMES = ("日", "一", "二", "三", "四", "五", "六")


def schedules_text(k, with_prompts=False):
    every = model.cfg(k).get("Schedules", [])
    if not every:
        return "还没有定时任务。\n"
    lines = [f"定时任务（{len(every)} 个）："]
    for t in every:
        last = schedule.last_text(t)
        lines.append(f"- 「{t.get('Name', '')}」{'' if t.get('Enabled', True) else '（已关闭）'}：{schedule.summary(k, t)}；{schedule.next_text(t)}"
                     + (f"；{last}" if last else ""))
        if with_prompts:
            lines.append("  到点时发给它的话：" + pt.clip(t.get("Prompt"), 600))
    return "\n".join(lines) + "\n"


def unasked_warning(k, target):
    """
    定时任务交给的主体被用户“完全放开”了，或者它能把活派给完全放开的下级：到点后没人在电脑前，
    那些地方改文件、运行命令也不会再问。确认框里要把这一点说出来。都没有就返回 None。
    """
    from wp.agents import tools_team
    if target is None:
        return None
    lines = []
    places = tools_files.fully_open(k, target)
    if places:
        lines.append(f"⚠ 你对「{target.get('Name', '')}」完全放开了{'、'.join(places)}：到点后它在那里改文件、运行命令都不会再问你，直接执行。")
    # 派活不用问用户，最多往下 MAX_DEPTH 层；外部智能体（ACP）没有派活的工具，到它那里就停
    opened, seen, level = [], {id(target)}, [target]
    for _ in range(tools_team.MAX_DEPTH):
        if not level:
            break
        nxt = []
        for x in level:
            ai = model.find_ai(k, x.get("AiId"))
            if ai is not None and ai.get("Protocol") == "acp":
                continue
            for c in team_util.children(k, x):
                if id(c) not in seen:
                    seen.add(id(c))
                    nxt.append(c)
        level = nxt
        for d in level:
            p = tools_files.fully_open(k, d)
            if p:
                opened.append(f"「{d.get('Name', '')}」（{'、'.join(p)}）")
    if opened:
        lines.append(f"⚠ 它可能把活派给下级{'、'.join(opened)}，你对它们完全放开了括号里的地方：派下去的活，它们在那里改文件、运行命令也不会再问你。")
    return "\n".join(lines) if lines else None


def timing(task, args, required):
    """把 repeat、time、days、every_minutes 填进 task。没问题返回 None，否则返回原因。required：新建时这几项必须给全。"""
    repeat_text = (pt.s(args, "repeat") or "").strip().lower()
    time_text = (pt.s(args, "time") or "").strip()
    days_text = (pt.s(args, "days") or "").strip()
    every = pt.i(args, "every_minutes")
    if not required and not repeat_text and not time_text and not days_text and every is None:
        return None
    repeat = repeat_text or task.get("Repeat") or "daily"
    if repeat not in ("once", "daily", "weekly", "interval"):
        return "repeat 只能是 once、daily、weekly、interval。"
    if required and not repeat_text:
        return "新建定时任务要说明 repeat：once、daily、weekly 或 interval。"
    now = datetime.datetime.now()
    if repeat != "interval":
        if not time_text and (required or repeat != task.get("Repeat")):
            return "要说明 time：几点（once 还要写哪天）。"
        if time_text:
            parsed = schedule.parse_time(time_text)
            if parsed is None:
                return f"时间「{time_text}」没看懂。可以写：9:00、明天 9:00、11-28 14:30。"
            if repeat == "once" and parsed <= now:
                return f"{parsed.year}-{parsed.month}-{parsed.day} {parsed:%H:%M} 已经过去了，请给一个以后的时间。"
            task["At"] = model.to_text(parsed)
        elif repeat == "once" and schedule.at(task) <= now:
            return "原来定的时间已经过去了，请用 time 给一个以后的时间。"
    if repeat == "weekly":
        if days_text:
            days = []
            for part in [x for x in days_text.replace("，", ",").replace("、", ",").replace(" ", ",").split(",") if x.strip()]:
                p = part.strip().replace("星期", "").replace("周", "")
                if p.isdigit() and 1 <= int(p) <= 7:
                    day = int(p) % 7
                elif p in DAY_NAMES:
                    day = DAY_NAMES.index(p)
                elif p == "天":
                    day = 0
                else:
                    return f"days 里的「{part}」没看懂。请写 1 到 7（1 = 星期一，7 = 星期日），比如 1,3,5。"
                if day not in days:
                    days.append(day)
            task["Days"] = days
        if not task.get("Days"):
            return "每周的任务要用 days 说明哪几天，比如 1,3,5。"
    if repeat == "interval":
        if every is None and (required or repeat != task.get("Repeat")):
            return "每隔一段时间的任务要用 every_minutes 说明隔多少分钟。"
        if every is not None:
            if every < 5:
                return "最短每隔 5 分钟。"
            if every > 60 * 24 * 31:
                return "间隔太长了，最长 31 天。"
            task["EveryMinutes"] = every
    task["Repeat"] = repeat
    return None


def schedule_task(k, a, args, ctx):
    action = (pt.s(args, "action") or "").strip().lower()
    every = model.cfg(k)["Schedules"]
    events = [("schedules-changed",)]

    def target_of():
        # 只能交给自己或自己的下级：不能借定时任务去指挥上级、同级或别人
        wanted = (pt.s(args, "agent") or "").strip()
        if not wanted:
            return a, None
        found = team_util.by_name(k, wanted)
        if found is None:
            return None, f"没有名叫「{wanted}」的主体。"
        if found is not a and not team_util.is_in(found, team_util.descendants(k, a)):
            return None, (f"「{found.get('Name', '')}」不是你的下级，不能替它安排定时任务。只能交给你自己或你的下级；"
                          "要安排给别人，请用户自己在「定时任务」方框里建。")
        return found, None

    if action == "add":
        name = (pt.s(args, "name") or "").strip()
        prompt = (pt.s(args, "prompt") or "").strip()
        if not name or not prompt:
            return fail("add 需要 name（名称）和 prompt（到点时发给它的话）。", "参数不完整")
        if any((t.get("Name") or "").strip().lower() == name.lower() for t in every):
            return fail(f"已经有一个叫「{name}」的定时任务了，请换个名称，或者用 edit 修改它。", "定时任务重名")
        target, error = target_of()
        if target is None:
            return fail(error, "不能交给它")
        task = model.new_schedule(name)
        task.update({"AgentId": target["Id"], "Prompt": prompt, "CreatedBy": a.get("Name", "")})
        problem = timing(task, args, required=True)
        if problem:
            return fail(problem, "时间没说清")
        task["Since"] = model.now_text()
        warn = unasked_warning(k, target)
        detail = (f"名称：{name}\n什么时候：{schedule.describe(task)}（{schedule.next_text(task)}）\n交给：「{target.get('Name', '')}」\n\n"
                  f"──── 到点时发给它的话 ────\n{prompt}\n\n"
                  + ("到点后就像你在聊天框里发给它一样，按它自己的权限做。\n" + warn + "\n" if warn
                     else "到点后就像你在聊天框里发给它一样：它能做什么仍按它自己的权限，要确认的照样先问你。")
                  + "只在工作台开着时运行。")
        return pt.change(k, a, ctx, f"想新建定时任务「{name}」", detail, lambda: every.append(task),
                         f"已新建定时任务「{name}」：{schedule.describe(task)}，交给「{target.get('Name', '')}」，{schedule.next_text(task)}。",
                         "已新建定时任务", events)

    wanted_task = (pt.s(args, "task") or "").strip()
    existing = next((t for t in every if (t.get("Name") or "").strip().lower() == wanted_task.lower()), None) if wanted_task else None
    if existing is None:
        if not wanted_task:
            return fail("请用 task 参数说明是哪个定时任务。", "没找到定时任务")
        have = "现在还没有定时任务。" if not every else "现有的：" + "、".join("「" + t.get("Name", "") + "」" for t in every) + "。"
        return fail(f"没有名叫「{wanted_task}」的定时任务。{have}", "没找到定时任务")
    # 改、删别人的定时任务也一样：只能动交给自己或自己下级的那些
    owner = model.find_agent(k, existing.get("AgentId"))
    if owner is not None and owner is not a and not team_util.is_in(owner, team_util.descendants(k, a)):
        return fail(f"定时任务「{existing.get('Name', '')}」是交给「{owner.get('Name', '')}」的，它不是你的下级，你不能改动它。", "不能改动它")
    ename = existing.get("Name", "")

    if action == "remove":
        return pt.change(k, a, ctx, f"想删除定时任务「{ename}」", f"删除定时任务「{ename}」：{schedule.summary(k, existing)}",
                         lambda: every.remove(existing), f"定时任务「{ename}」已删除。", "已删除定时任务", events)
    if action in ("enable", "disable"):
        on = action == "enable"
        if bool(existing.get("Enabled", True)) == on:
            return fail(f"定时任务「{ename}」本来就是{'打开' if on else '关闭'}的。", "没有变化")
        warn = unasked_warning(k, owner) if on else None

        def toggle():
            existing["Enabled"] = on
            existing["Since"] = model.now_text()
        after = dict(existing, Enabled=on, Since=model.now_text())
        return pt.change(k, a, ctx, f"想{'打开' if on else '关闭'}定时任务「{ename}」",
                         f"{'打开' if on else '关闭'}定时任务「{ename}」：{schedule.summary(k, existing)}" + ("\n\n" + warn if warn else ""),
                         toggle, f"定时任务「{ename}」已{('打开，' + schedule.next_text(after)) if on else '关闭'}。",
                         "已打开" if on else "已关闭", events)
    if action == "edit":
        copy = {key: existing.get(key) for key in ("Name", "AgentId", "Prompt", "Repeat", "At", "EveryMinutes", "Enabled")}
        copy["Days"] = list(existing.get("Days") or [])
        new_name = (pt.s(args, "name") or "").strip()
        if new_name:
            if any(t is not existing and (t.get("Name") or "").strip().lower() == new_name.lower() for t in every):
                return fail(f"已经有一个叫「{new_name}」的定时任务了，请换个名称。", "定时任务重名")
            copy["Name"] = new_name
        if (pt.s(args, "agent") or "").strip():
            target, error = target_of()
            if target is None:
                return fail(error, "不能交给它")
            copy["AgentId"] = target["Id"]
        if (pt.s(args, "prompt") or "").strip():
            copy["Prompt"] = pt.s(args, "prompt").strip()
        problem = timing(copy, args, required=False)
        if problem:
            return fail(problem, "时间没说清")
        copy["Since"] = model.now_text()

        lines = []

        def compare(label, before, after):
            if before != after:
                lines.append(f"{label}：{before}  →  {after}")

        def agent_name(aid):
            x = model.find_agent(k, aid)
            return x.get("Name", "") if x else "（已删除）"
        compare("名称", existing.get("Name"), copy["Name"])
        compare("什么时候", schedule.describe(existing), schedule.describe(copy))
        compare("交给", agent_name(existing.get("AgentId")), agent_name(copy["AgentId"]))
        if existing.get("Prompt") != copy["Prompt"]:
            lines.append(f"到点时发给它的话改成：\n{copy['Prompt']}")
        if not lines:
            return fail("给的内容和现在的一样，没有要改的。", "没有变化")
        warn = unasked_warning(k, model.find_agent(k, copy["AgentId"]))

        def apply():
            for key in ("Name", "AgentId", "Prompt", "Repeat", "At", "Days", "EveryMinutes"):
                existing[key] = copy[key]
            existing["Since"] = model.now_text()
        return pt.change(k, a, ctx, f"想修改定时任务「{ename}」", "\n".join(lines) + ("\n\n" + warn if warn else ""), apply,
                         f"定时任务已修改：{'；'.join(l.split(chr(10))[0] for l in lines)}。{schedule.next_text(copy)}。",
                         "已修改定时任务", events)
    return fail("action 只能是 add、edit、remove、enable、disable。", "参数不对")
