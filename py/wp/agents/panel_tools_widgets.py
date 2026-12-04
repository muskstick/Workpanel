"""面板工具：随手记、便签、待办、工作流，以及栏目和方框的布局（和 C# 版 PanelTools.Widgets.cs 一样）。"""
from wp.agents import panel_tools as pt
from wp.agents import schedule, tools_files
from wp.core import model, templates

fail = tools_files.fail


def _widget_event(section):
    return ("widgets-changed", section.get("Id"))


# ───────────────────────── 随手记、便签、待办 ─────────────────────────

def note(k, a, args, ctx):
    section, w, error = pt.find_widget(k, pt.s(args, "widget"), "Note")
    if w is None:
        return fail(error, "没找到随手记")
    text = pt.s(args, "text") or ""
    append = (pt.s(args, "mode") or "").strip().lower() == "append"
    old = w.get("Text") or ""
    updated = text if not append else (old + text if not old or old.endswith("\n") else old + "\n" + text)
    detail = f"位置：{pt.named(section, w)}\n" + (
        f"在原来的 {len(old)} 字后面追加：\n\n──── 要追加的内容 ────\n{text}" if append
        else f"整个替换（原来有 {len(old)} 字）：\n\n──── 原来 ────\n{pt.clip(old, 3000, keep_lines=True)}\n\n──── 改成 ────\n{text}")

    def apply():
        w["Text"] = updated
    return pt.change(k, a, ctx, f"想往随手记「{w.get('Title', '')}」里追加内容" if append else f"想修改随手记「{w.get('Title', '')}」",
                     detail, apply, f"已{'追加到' if append else '修改'}{pt.named(section, w)}，现在共 {len(updated)} 字。",
                     "已追加" if append else "已修改", [_widget_event(section)])


def _pick(items, args, what):
    index = pt.i(args, "index")
    if index is None:
        return None, f"请用 index 参数说明是第几条{what}（从 1 开始，顺序见 panel_read）。"
    if index < 1 or index > len(items):
        return None, f"没有第 {index} 条{what}：现在一共 {len(items)} 条。"
    return items[index - 1], None


def _insert_sticky(stickies, item):
    """有时间的排前面并按时间先后，没时间的跟在后面。"""
    index = len(stickies)
    due = model.parse_time(item.get("Due"))
    if due is not None:
        index = 0
        while index < len(stickies):
            other = model.parse_time(stickies[index].get("Due"))
            if other is None or other > due:
                break
            index += 1
    stickies.insert(index, item)


def _when(t):
    return f"{t:%Y-%m-%d %H:%M}" if t else "没有时间"


def sticky(k, a, args, ctx):
    section, w, error = pt.find_widget(k, pt.s(args, "widget"), "Sticky")
    if w is None:
        return fail(error, "没找到时间便签")
    where = f"位置：{pt.named(section, w)}\n"
    action = (pt.s(args, "action") or "").strip().lower()
    text = (pt.s(args, "text") or "").strip()
    time_text = (pt.s(args, "time") or "").strip()
    title = w.get("Title", "")
    clear_time = time_text.lower() in ("none", "无", "没有")
    when = None
    if time_text and not clear_time:
        when = schedule.parse_time(time_text)
        if when is None:
            return fail(f"时间「{time_text}」没看懂。可以写：15:30、明天 9:00、11-27 14:00，或者不填。", "时间没看懂")
    stickies = w.setdefault("Stickies", [])
    events = [_widget_event(section)]

    if action == "add":
        if not text:
            return fail("add 需要 text：便签的内容。", "参数不完整")

        def add():
            _insert_sticky(stickies, {"Text": text, "Due": model.to_text(when), "Done": False, "Created": model.now_text()})
        return pt.change(k, a, ctx, f"想在便签「{title}」里加一条", f"{where}\n──── 新便签 ────\n{text}\n提醒时间：{_when(when)}",
                         add, f"已在{pt.named(section, w)}里加了一条便签。", "已添加", events)

    target, error = _pick(stickies, args, "便签")
    if target is None:
        return fail(error, "没说清是哪一条")
    target_due = model.parse_time(target.get("Due"))
    shown = f"{pt.tick(target.get('Done'))} {target.get('Text', '')}（{_when(target_due)}）"
    if action == "edit":
        if not text and not time_text:
            return fail("edit 至少要给 text 或 time 中的一个。", "参数不完整")
        new_text = text or target.get("Text", "")
        new_time = None if clear_time else (when or target_due)

        def edit():
            target["Text"] = new_text
            if target_due != new_time:
                # 时间变了：按时间先后重新排到该在的位置
                stickies.remove(target)
                target["Due"] = model.to_text(new_time)
                _insert_sticky(stickies, target)
        return pt.change(k, a, ctx, f"想修改便签「{title}」里的一条",
                         f"{where}\n──── 原来 ────\n{shown}\n\n──── 改成 ────\n{pt.tick(target.get('Done'))} {new_text}（{_when(new_time)}）",
                         edit, "便签已修改。", "已修改", events)
    if action == "remove":
        return pt.change(k, a, ctx, f"想删除便签「{title}」里的一条", f"{where}\n──── 要删除的便签 ────\n{shown}",
                         lambda: stickies.remove(target), "便签已删除。", "已删除", events)
    if action in ("done", "undone"):
        on = action == "done"
        return pt.change(k, a, ctx, f"想把便签「{title}」里的一条{'勾上' if on else '取消勾选'}", f"{where}\n──── 便签 ────\n{shown}",
                         lambda: target.__setitem__("Done", on), "便签已勾上。" if on else "便签已取消勾选。",
                         "已勾上" if on else "已取消勾选", events)
    return fail("action 只能是 add、edit、remove、done、undone。", "参数不对")


def todo(k, a, args, ctx):
    section, w, error = pt.find_widget(k, pt.s(args, "widget"), "Todo")
    if w is None:
        return fail(error, "没找到待办清单")
    where = f"位置：{pt.named(section, w)}\n"
    action = (pt.s(args, "action") or "").strip().lower()
    text = (pt.s(args, "text") or "").strip()
    title = w.get("Title", "")
    todos = w.setdefault("Todos", [])
    events = [_widget_event(section)]

    if action == "add":
        lines = [l.strip() for l in text.replace("\r", "").split("\n") if l.strip()]
        if not lines:
            return fail("add 需要 text：待办的内容，一行一条。", "参数不完整")

        def add():
            for line in lines:
                todos.append({"Text": line, "Done": False})
        return pt.change(k, a, ctx, f"想在待办「{title}」里加 {len(lines)} 条",
                         f"{where}\n──── 要添加的待办 ────\n" + "\n".join("[ ] " + l for l in lines), add,
                         f"已在{pt.named(section, w)}里加了 {len(lines)} 条待办，现在共 {len(todos) + len(lines)} 条。",
                         f"已添加 {len(lines)} 条", events)

    target, error = _pick(todos, args, "待办")
    if target is None:
        return fail(error, "没说清是哪一条")
    shown = f"{pt.tick(target.get('Done'))} {target.get('Text', '')}"
    if action == "edit":
        if not text:
            return fail("edit 需要 text：改成什么内容。", "参数不完整")
        return pt.change(k, a, ctx, f"想修改待办「{title}」里的一条",
                         f"{where}\n──── 原来 ────\n{shown}\n\n──── 改成 ────\n{pt.tick(target.get('Done'))} {text}",
                         lambda: target.__setitem__("Text", text), "待办已修改。", "已修改", events)
    if action == "remove":
        return pt.change(k, a, ctx, f"想删除待办「{title}」里的一条", f"{where}\n──── 要删除的待办 ────\n{shown}",
                         lambda: todos.remove(target), "待办已删除。", "已删除", events)
    if action in ("done", "undone"):
        on = action == "done"
        return pt.change(k, a, ctx, f"想把待办「{title}」里的一条{'勾上' if on else '取消勾选'}", f"{where}\n──── 待办 ────\n{shown}",
                         lambda: target.__setitem__("Done", on), "待办已勾上。" if on else "待办已取消勾选。",
                         "已勾上" if on else "已取消勾选", events)
    return fail("action 只能是 add、edit、remove、done、undone。", "参数不对")


# ───────────────────────── 工作流 ─────────────────────────

def workflow(k, a, args, ctx):
    section, w, error = pt.find_widget(k, pt.s(args, "widget"), "Workflow")
    if w is None:
        return fail(error, "没找到工作流")
    where = f"位置：{pt.named(section, w)}\n"
    action = (pt.s(args, "action") or "").strip().lower()
    name = (pt.s(args, "name") or "").strip()
    prompt = pt.s(args, "prompt") or ""
    title = w.get("Title", "")
    steps = w.setdefault("Steps", [])
    events = [_widget_event(section)]

    if action == "set_input":
        value = pt.s(args, "input") or ""
        return pt.change(k, a, ctx, f"想修改工作流「{title}」的输入内容",
                         f"{where}\n──── 原来 ────\n{pt.clip(w.get('WorkflowInput'), 3000, keep_lines=True)}\n\n──── 改成 ────\n{value}",
                         lambda: w.__setitem__("WorkflowInput", value), "工作流的输入内容已修改。", "已修改", events)
    if action == "add_step":
        if not prompt.strip():
            return fail("add_step 需要 prompt：这一步的提示词。", "参数不完整")
        idx = pt.i(args, "index")
        at = max(1, min(len(steps) + 1, idx if idx is not None else len(steps) + 1))
        step_name = name or f"第 {at} 步"
        return pt.change(k, a, ctx, f"想给工作流「{title}」加一个步骤",
                         f"{where}加在第 {at} 步的位置（现在有 {len(steps)} 步）。\n\n──── 新步骤「{step_name}」的提示词 ────\n{prompt}",
                         lambda: steps.insert(at - 1, model.new_step(step_name, prompt)),
                         f"已给{pt.named(section, w)}加了第 {at} 步「{step_name}」。", "已添加步骤", events)

    step, error = _pick(steps, args, "步骤")
    if step is None:
        known = action in ("edit_step", "remove_step")
        return fail(error if known else "action 只能是 add_step、edit_step、remove_step、set_input。",
                    "没说清是哪一步" if known else "参数不对")
    number = steps.index(step) + 1
    if action == "edit_step":
        if not name and not prompt.strip():
            return fail("edit_step 至少要给 name 或 prompt 中的一个。", "参数不完整")
        new_name = name or step.get("Name", "")
        new_prompt = prompt if prompt.strip() else step.get("Prompt", "")

        def edit():
            step["Name"] = new_name
            step["Prompt"] = new_prompt
        return pt.change(k, a, ctx, f"想修改工作流「{title}」的第 {number} 步",
                         f"{where}\n──── 原来：「{step.get('Name', '')}」 ────\n{step.get('Prompt', '')}\n\n──── 改成：「{new_name}」 ────\n{new_prompt}",
                         edit, f"第 {number} 步已修改。", "已修改步骤", events)
    if action == "remove_step":
        return pt.change(k, a, ctx, f"想删除工作流「{title}」的第 {number} 步",
                         f"{where}\n──── 要删除的步骤「{step.get('Name', '')}」 ────\n{step.get('Prompt', '')}",
                         lambda: steps.remove(step), f"第 {number} 步已删除。", "已删除步骤", events)
    return fail("action 只能是 add_step、edit_step、remove_step、set_input。", "参数不对")


# ───────────────────────── 栏目和方框的布局 ─────────────────────────

KINDS = {
    "sticky": "Sticky", "时间便签": "Sticky", "便签": "Sticky",
    "note": "Note", "随手记": "Note",
    "todo": "Todo", "待办清单": "Todo", "待办": "Todo",
    "workflow": "Workflow", "工作流": "Workflow",
    "chat": "Chat", "ai 聊天": "Chat", "聊天": "Chat",
    "team": "Org", "org": "Org", "ai 团队层级": "Org", "ai 团队": "Org", "团队层级": "Org",
    "projects": "OrgProjects", "team_projects": "OrgProjects", "ai 项目表": "OrgProjects", "项目表": "OrgProjects",
    "details": "OrgDetail", "team_details": "OrgDetail", "ai 明细": "OrgDetail", "明细": "OrgDetail",
    "server": "Server", "服务器": "Server",
    "schedule": "Schedule", "定时任务": "Schedule",
    "arch": "Arch", "架构图": "Arch", "architecture": "Arch",
    "project_arch": "ProjectArch", "项目架构图": "ProjectArch", "栏目架构图": "ProjectArch",
}


def parse_kind(text):
    return KINDS.get((text or "").strip().lower())


def fit(kind, col, row, w, h):
    """把模型给的位置和大小收到网格以内、不小于这种方框的最小尺寸。"""
    min_w, min_h = model.MIN_SIZE.get(kind, (1, 1))
    w = max(min(min_w, pt.COLS), min(pt.COLS, w))
    h = max(min(min_h, pt.ROWS), min(pt.ROWS, h))
    col = max(0, min(pt.COLS - w, col))
    row = max(0, min(pt.ROWS - h, row))
    return col, row, w, h


def contents(k, widgets):
    lines = []
    for w in widgets:
        sm = pt.summary(k, w)
        lines.append(f"- {pt.kind_label(model.kind_of(w))}「{w.get('Title', '')}」" + ("：" + sm if sm else ""))
    return "\n".join(lines) if lines else "（里面没有方框）"


def layout(k, a, args, ctx):
    action = (pt.s(args, "action") or "").strip().lower()
    name = (pt.s(args, "name") or "").strip()
    icon = (pt.s(args, "icon") or "").strip()
    sections = model.cfg(k)["Sections"]

    if action == "add_section":
        if not name:
            return fail("add_section 需要 name：栏目的名称。", "参数不完整")
        if any((x.get("Name") or "").strip().lower() == name.lower() for x in sections):
            return fail(f"已经有一个叫「{name}」的栏目了，请换个名称。", "栏目重名")
        section = templates.blank(name)
        if icon:
            section["Icon"] = icon
        return pt.change(k, a, ctx, f"想新建栏目「{name}」", f"在左边栏的最后加一个空的栏目：{(icon + ' ') if icon else ''}{name}",
                         lambda: sections.append(section), f"已新建栏目「{name}」，现在是第 {len(sections) + 1} 个栏目，里面还是空的。",
                         "已新建栏目", [("sections-changed",)])

    if action == "rename_section":
        section, error = pt.find_section(k, pt.s(args, "section"))
        if section is None:
            return fail(error, "没找到栏目")
        if not name and not icon:
            return fail("rename_section 至少要给 name 或 icon 中的一个。", "参数不完整")
        new_name = name or section.get("Name", "")
        new_icon = icon or section.get("Icon", "")

        def rename():
            section["Name"] = new_name
            section["Icon"] = new_icon
        return pt.change(k, a, ctx, f"想修改栏目「{section.get('Name', '')}」的名称或图标",
                         f"原来：{section.get('Icon', '')} {section.get('Name', '')}\n改成：{new_icon} {new_name}",
                         rename, f"栏目已改成 {new_icon} {new_name}。", "已修改栏目", [("sections-changed",)])

    if action == "remove_section":
        section, error = pt.find_section(k, pt.s(args, "section"))
        if section is None:
            return fail(error, "没找到栏目")
        return pt.change(k, a, ctx, f"想删除栏目「{section.get('Name', '')}」",
                         f"删除栏目 {section.get('Icon', '')} {section.get('Name', '')}。里面这些方框和它们的内容会一起删除：\n"
                         f"{contents(k, section.get('Widgets', []))}\n\n（AI 主体和它们的会话不受影响。）",
                         lambda: sections.remove(section), f"栏目「{section.get('Name', '')}」已删除。", "已删除栏目",
                         [("sections-changed",)])

    if action == "add_widget":
        section, error = pt.find_section(k, pt.s(args, "section"))
        if section is None:
            return fail(error, "没找到栏目")
        kind = parse_kind(pt.s(args, "type"))
        if kind is None:
            return fail("add_widget 需要 type：sticky、note、todo、workflow、chat、team、server 中的一个。", "参数不完整")
        dw, dh = model.DEFAULT_SIZE.get(kind, (8, 8))
        w_arg, h_arg = pt.i(args, "w"), pt.i(args, "h")
        widget = model.new_widget(kind, 0, 0, w_arg if w_arg is not None else dw, h_arg if h_arg is not None else dh,
                                  name or model.LABELS.get(kind, ""))
        col_arg, row_arg = pt.i(args, "col"), pt.i(args, "row")
        if col_arg is not None or row_arg is not None:
            widget["Col"], widget["Row"], widget["W"], widget["H"] = fit(kind, col_arg or 0, row_arg or 0, widget["W"], widget["H"])
        else:
            _, _, widget["W"], widget["H"] = fit(kind, 0, 0, widget["W"], widget["H"])
            templates.place_new(section, widget)        # 没指定位置：找一块空着的地方
        label = pt.kind_label(kind)
        return pt.change(k, a, ctx, f"想在栏目「{section.get('Name', '')}」里加一个{label}",
                         f"栏目：{section.get('Icon', '')} {section.get('Name', '')}\n新方框：{label}「{widget['Title']}」\n"
                         f"位置 {widget['Col']},{widget['Row']}，大小 {widget['W']}×{widget['H']}（格子）",
                         lambda: section["Widgets"].append(widget),
                         f"已在栏目「{section.get('Name', '')}」里加了{label}「{widget['Title']}」，编号 #{pt.short_id(widget)}，"
                         f"位置 {widget['Col']},{widget['Row']}，大小 {widget['W']}×{widget['H']}。", "已添加方框",
                         [_widget_event(section)])

    if action == "rename_widget":
        section, widget, error = pt.find_widget(k, pt.s(args, "widget"))
        if widget is None:
            return fail(error, "没找到方框")
        if not name:
            return fail("rename_widget 需要 name：新的标题。", "参数不完整")
        return pt.change(k, a, ctx, f"想把方框「{widget.get('Title', '')}」的标题改成「{name}」",
                         f"位置：{pt.named(section, widget)}\n新标题：{name}", lambda: widget.__setitem__("Title", name),
                         f"方框的标题已改成「{name}」。", "已改标题", [_widget_event(section)])

    if action == "move_widget":
        section, widget, error = pt.find_widget(k, pt.s(args, "widget"))
        if widget is None:
            return fail(error, "没找到方框")
        target = section
        if (pt.s(args, "section") or "").strip():
            target, error = pt.find_section(k, pt.s(args, "section"))
            if target is None:
                return fail(error, "没找到栏目")

        def pick(key):
            v = pt.i(args, key)
            return v if v is not None else widget.get({"col": "Col", "row": "Row", "w": "W", "h": "H"}[key], 0)
        col, row, w, h = fit(model.kind_of(widget), pick("col"), pick("row"), pick("w"), pick("h"))
        if target is section and (col, row, w, h) == (widget.get("Col"), widget.get("Row"), widget.get("W"), widget.get("H")):
            return fail("位置和大小都没有变化。请给出 col、row、w、h 或另一个栏目。", "没有变化")

        def move():
            widget["Col"], widget["Row"], widget["W"], widget["H"] = col, row, w, h
            if target is not section:
                section["Widgets"].remove(widget)
                target["Widgets"].append(widget)
        events = [_widget_event(section)] + ([_widget_event(target)] if target is not section else [])
        return pt.change(k, a, ctx, f"想移动方框「{widget.get('Title', '')}」",
                         f"方框：{pt.named(section, widget)}\n原来：位置 {widget.get('Col')},{widget.get('Row')}，大小 {widget.get('W')}×{widget.get('H')}\n"
                         f"改成：{('挪到栏目「' + target.get('Name', '') + '」，') if target is not section else ''}位置 {col},{row}，大小 {w}×{h}（格子）",
                         move, f"方框「{widget.get('Title', '')}」现在在栏目「{target.get('Name', '')}」，位置 {col},{row}，大小 {w}×{h}。",
                         "已移动", events)

    if action == "remove_widget":
        section, widget, error = pt.find_widget(k, pt.s(args, "widget"))
        if widget is None:
            return fail(error, "没找到方框")
        kind = model.kind_of(widget)
        extra = ("\n\n（AI 主体、它们的会话和服务器设置不受影响，只是不在这里显示。）"
                 if kind in ("Chat", "Server") or model.is_team(kind) else "")
        return pt.change(k, a, ctx, f"想删除方框「{widget.get('Title', '')}」",
                         f"删除{pt.named(section, widget)}。方框里的内容会一起删除：\n{contents(k, [widget])}{extra}",
                         lambda: section["Widgets"].remove(widget), f"方框「{widget.get('Title', '')}」已删除。", "已删除方框",
                         [_widget_event(section)])

    return fail("action 只能是 add_section、rename_section、remove_section、add_widget、rename_widget、move_widget、remove_widget。", "参数不对")
