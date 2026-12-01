using Workpanel.Views;

namespace Workpanel;

public static partial class PanelTools
{
    // ───────────────────────── 随手记、便签、待办 ─────────────────────────

    static ToolOutcome Note(Agent a, ToolCall call)
    {
        var (section, w, error) = FindWidget(call.Str("widget"), WidgetType.Note);
        if (w == null) return ToolOutcome.Fail(error, "没找到随手记");
        var text = call.Str("text") ?? "";
        var append = (call.Str("mode") ?? "").Trim().ToLowerInvariant() == "append";
        var old = w.Text ?? "";
        var updated = !append ? text : old.Length == 0 || old.EndsWith("\n") ? old + text : old + "\n" + text;

        var detail = $"位置：{Named(section, w)}\n" +
                     (append
                         ? $"在原来的 {old.Length} 字后面追加：\n\n──── 要追加的内容 ────\n{text}"
                         : $"整个替换（原来有 {old.Length} 字）：\n\n──── 原来 ────\n{Clip(old, 3000, keepLines: true)}\n\n──── 改成 ────\n{text}");
        return Change(a, append ? $"想往随手记「{w.Title}」里追加内容" : $"想修改随手记「{w.Title}」", detail,
            () => w.Text = updated,
            $"已{(append ? "追加到" : "修改")}{Named(section, w)}，现在共 {updated.Length} 字。", append ? "已追加" : "已修改");
    }

    static T Pick<T>(IList<T> list, ToolCall call, string what, out string error) where T : class
    {
        error = null;
        var index = call.Int("index");
        if (index == null) { error = $"请用 index 参数说明是第几条{what}（从 1 开始，顺序见 panel_read）。"; return null; }
        if (index < 1 || index > list.Count) { error = $"没有第 {index} 条{what}：现在一共 {list.Count} 条。"; return null; }
        return list[index.Value - 1];
    }

    static ToolOutcome Sticky(Agent a, ToolCall call)
    {
        var (section, w, error) = FindWidget(call.Str("widget"), WidgetType.Sticky);
        if (w == null) return ToolOutcome.Fail(error, "没找到时间便签");
        var where = $"位置：{Named(section, w)}\n";
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var text = (call.Str("text") ?? "").Trim();
        var timeText = (call.Str("time") ?? "").Trim();

        DateTime? time = null;
        var clearTime = timeText.ToLowerInvariant() is "none" or "无" or "没有";
        if (timeText.Length > 0 && !clearTime)
        {
            time = StickyView.ParseTime(timeText);
            if (time == null)
                return ToolOutcome.Fail($"时间「{timeText}」没看懂。可以写：15:30、明天 9:00、11-27 14:00，或者不填。", "时间没看懂");
        }
        static string When(DateTime? t) => t is { } d ? d.ToString("yyyy-MM-dd HH:mm") : "没有时间";

        if (action == "add")
        {
            if (text.Length == 0) return ToolOutcome.Fail("add 需要 text：便签的内容。", "参数不完整");
            return Change(a, $"想在便签「{w.Title}」里加一条", $"{where}\n──── 新便签 ────\n{text}\n提醒时间：{When(time)}",
                () =>
                {
                    var note = new StickyNote { Text = text, Due = time };
                    StickyView.Insert(w.Stickies, note);
                    note.Refresh(DateTime.Now);
                }, $"已在{Named(section, w)}里加了一条便签。", "已添加");
        }

        var target = Pick(w.Stickies, call, "便签", out error);
        if (target == null) return ToolOutcome.Fail(error, "没说清是哪一条");
        var shown = $"{Tick(target.Done)} {target.Text}（{When(target.Due)}）";
        switch (action)
        {
            case "edit":
                if (text.Length == 0 && timeText.Length == 0) return ToolOutcome.Fail("edit 至少要给 text 或 time 中的一个。", "参数不完整");
                var newText = text.Length > 0 ? text : target.Text;
                var newTime = clearTime ? null : time ?? target.Due;
                return Change(a, $"想修改便签「{w.Title}」里的一条", $"{where}\n──── 原来 ────\n{shown}\n\n──── 改成 ────\n{Tick(target.Done)} {newText}（{When(newTime)}）",
                    () =>
                    {
                        target.Text = newText;
                        if (target.Due != newTime)
                        {
                            // 时间变了：按时间先后重新排到该在的位置
                            w.Stickies.Remove(target);
                            target.Due = newTime;
                            StickyView.Insert(w.Stickies, target);
                        }
                        target.Refresh(DateTime.Now);
                    }, "便签已修改。", "已修改");
            case "remove":
                return Change(a, $"想删除便签「{w.Title}」里的一条", $"{where}\n──── 要删除的便签 ────\n{shown}",
                    () => w.Stickies.Remove(target), "便签已删除。", "已删除");
            case "done":
            case "undone":
                var on = action == "done";
                return Change(a, $"想把便签「{w.Title}」里的一条{(on ? "勾上" : "取消勾选")}", $"{where}\n──── 便签 ────\n{shown}",
                    () => { target.Done = on; target.Refresh(DateTime.Now); }, on ? "便签已勾上。" : "便签已取消勾选。", on ? "已勾上" : "已取消勾选");
            default:
                return ToolOutcome.Fail("action 只能是 add、edit、remove、done、undone。", "参数不对");
        }
    }

    static ToolOutcome Todo(Agent a, ToolCall call)
    {
        var (section, w, error) = FindWidget(call.Str("widget"), WidgetType.Todo);
        if (w == null) return ToolOutcome.Fail(error, "没找到待办清单");
        var where = $"位置：{Named(section, w)}\n";
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var text = (call.Str("text") ?? "").Trim();

        if (action == "add")
        {
            var lines = text.Replace("\r", "").Split('\n').Select(l => l.Trim()).Where(l => l.Length > 0).ToList();
            if (lines.Count == 0) return ToolOutcome.Fail("add 需要 text：待办的内容，一行一条。", "参数不完整");
            return Change(a, $"想在待办「{w.Title}」里加 {lines.Count} 条", $"{where}\n──── 要添加的待办 ────\n{string.Join("\n", lines.Select(l => "[ ] " + l))}",
                () => { foreach (var line in lines) w.Todos.Add(new TodoItem { Text = line }); },
                $"已在{Named(section, w)}里加了 {lines.Count} 条待办，现在共 {w.Todos.Count + lines.Count} 条。", $"已添加 {lines.Count} 条");
        }

        var target = Pick(w.Todos, call, "待办", out error);
        if (target == null) return ToolOutcome.Fail(error, "没说清是哪一条");
        var shown = $"{Tick(target.Done)} {target.Text}";
        switch (action)
        {
            case "edit":
                if (text.Length == 0) return ToolOutcome.Fail("edit 需要 text：改成什么内容。", "参数不完整");
                return Change(a, $"想修改待办「{w.Title}」里的一条", $"{where}\n──── 原来 ────\n{shown}\n\n──── 改成 ────\n{Tick(target.Done)} {text}",
                    () => target.Text = text, "待办已修改。", "已修改");
            case "remove":
                return Change(a, $"想删除待办「{w.Title}」里的一条", $"{where}\n──── 要删除的待办 ────\n{shown}",
                    () => w.Todos.Remove(target), "待办已删除。", "已删除");
            case "done":
            case "undone":
                var on = action == "done";
                return Change(a, $"想把待办「{w.Title}」里的一条{(on ? "勾上" : "取消勾选")}", $"{where}\n──── 待办 ────\n{shown}",
                    () => target.Done = on, on ? "待办已勾上。" : "待办已取消勾选。", on ? "已勾上" : "已取消勾选");
            default:
                return ToolOutcome.Fail("action 只能是 add、edit、remove、done、undone。", "参数不对");
        }
    }

    // ───────────────────────── 工作流 ─────────────────────────

    static ToolOutcome Workflow(Agent a, ToolCall call)
    {
        var (section, w, error) = FindWidget(call.Str("widget"), WidgetType.Workflow);
        if (w == null) return ToolOutcome.Fail(error, "没找到工作流");
        var where = $"位置：{Named(section, w)}\n";
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var name = (call.Str("name") ?? "").Trim();
        var prompt = call.Str("prompt") ?? "";

        switch (action)
        {
            case "set_input":
                var input = call.Str("input") ?? "";
                return Change(a, $"想修改工作流「{w.Title}」的输入内容",
                    $"{where}\n──── 原来 ────\n{Clip(w.WorkflowInput, 3000, keepLines: true)}\n\n──── 改成 ────\n{input}",
                    () => w.WorkflowInput = input, "工作流的输入内容已修改。", "已修改");

            case "add_step":
                if (prompt.Trim().Length == 0) return ToolOutcome.Fail("add_step 需要 prompt：这一步的提示词。", "参数不完整");
                var at = Math.Clamp(call.Int("index") ?? w.Steps.Count + 1, 1, w.Steps.Count + 1);
                if (name.Length == 0) name = $"第 {at} 步";
                return Change(a, $"想给工作流「{w.Title}」加一个步骤",
                    $"{where}加在第 {at} 步的位置（现在有 {w.Steps.Count} 步）。\n\n──── 新步骤「{name}」的提示词 ────\n{prompt}",
                    () => w.Steps.Insert(at - 1, new WorkflowStep { Name = name, Prompt = prompt }),
                    $"已给{Named(section, w)}加了第 {at} 步「{name}」。", "已添加步骤");
        }

        var step = Pick(w.Steps, call, "步骤", out error);
        if (step == null) return ToolOutcome.Fail(action is "edit_step" or "remove_step" ? error : "action 只能是 add_step、edit_step、remove_step、set_input。",
            action is "edit_step" or "remove_step" ? "没说清是哪一步" : "参数不对");
        var number = w.Steps.IndexOf(step) + 1;
        switch (action)
        {
            case "edit_step":
                if (name.Length == 0 && prompt.Trim().Length == 0) return ToolOutcome.Fail("edit_step 至少要给 name 或 prompt 中的一个。", "参数不完整");
                var newName = name.Length > 0 ? name : step.Name;
                var newPrompt = prompt.Trim().Length > 0 ? prompt : step.Prompt;
                return Change(a, $"想修改工作流「{w.Title}」的第 {number} 步",
                    $"{where}\n──── 原来：「{step.Name}」 ────\n{step.Prompt}\n\n──── 改成：「{newName}」 ────\n{newPrompt}",
                    () => { step.Name = newName; step.Prompt = newPrompt; }, $"第 {number} 步已修改。", "已修改步骤");
            case "remove_step":
                return Change(a, $"想删除工作流「{w.Title}」的第 {number} 步",
                    $"{where}\n──── 要删除的步骤「{step.Name}」 ────\n{step.Prompt}",
                    () => w.Steps.Remove(step), $"第 {number} 步已删除。", "已删除步骤");
            default:
                return ToolOutcome.Fail("action 只能是 add_step、edit_step、remove_step、set_input。", "参数不对");
        }
    }

    // ───────────────────────── 栏目和方框的布局 ─────────────────────────

    static WidgetType? ParseKind(string text) => (text ?? "").Trim().ToLowerInvariant() switch
    {
        "sticky" or "时间便签" or "便签" => WidgetType.Sticky,
        "note" or "随手记" => WidgetType.Note,
        "todo" or "待办清单" or "待办" => WidgetType.Todo,
        "workflow" or "工作流" => WidgetType.Workflow,
        "chat" or "ai 聊天" or "聊天" => WidgetType.Chat,
        "team" or "org" or "ai 团队层级" or "ai 团队" => WidgetType.Org,
        "server" or "服务器" => WidgetType.Server,
        "schedule" or "定时任务" => WidgetType.Schedule,
        _ => null
    };

    /// <summary>把模型给的位置和大小收到网格以内、不小于这种方框的最小尺寸。</summary>
    static (int col, int row, int w, int h) Fit(WidgetType type, int col, int row, int w, int h)
    {
        var (minW, minH) = WidgetKinds.MinSize(type);
        w = Math.Clamp(w, Math.Min(minW, Cols), Cols);
        h = Math.Clamp(h, Math.Min(minH, Rows), Rows);
        col = Math.Clamp(col, 0, Cols - w);
        row = Math.Clamp(row, 0, Rows - h);
        return (col, row, w, h);
    }

    static string Contents(IEnumerable<Widget> widgets)
    {
        var lines = widgets.Select(w => $"- {Kind(w)}「{w.Title}」" + (Summary(w) is { Length: > 0 } s ? "：" + s : "")).ToList();
        return lines.Count == 0 ? "（里面没有方框）" : string.Join("\n", lines);
    }

    static ToolOutcome Layout(Agent a, ToolCall call)
    {
        var action = (call.Str("action") ?? "").Trim().ToLowerInvariant();
        var name = (call.Str("name") ?? "").Trim();
        var icon = (call.Str("icon") ?? "").Trim();
        var sections = Store.Config.Sections;

        switch (action)
        {
            case "add_section":
            {
                if (name.Length == 0) return ToolOutcome.Fail("add_section 需要 name：栏目的名称。", "参数不完整");
                if (sections.Any(s => string.Equals(s.Name.Trim(), name, StringComparison.OrdinalIgnoreCase)))
                    return ToolOutcome.Fail($"已经有一个叫「{name}」的栏目了，请换个名称。", "栏目重名");
                return Change(a, $"想新建栏目「{name}」", $"在左边栏的最后加一个空的栏目：{(icon.Length > 0 ? icon + " " : "")}{name}",
                    () =>
                    {
                        var section = Templates.Blank(name);
                        if (icon.Length > 0) section.Icon = icon;
                        sections.Add(section);
                    }, $"已新建栏目「{name}」，现在是第 {sections.Count + 1} 个栏目，里面还是空的。", "已新建栏目");
            }

            case "rename_section":
            {
                var (section, error) = FindSection(call.Str("section"));
                if (section == null) return ToolOutcome.Fail(error, "没找到栏目");
                if (name.Length == 0 && icon.Length == 0) return ToolOutcome.Fail("rename_section 至少要给 name 或 icon 中的一个。", "参数不完整");
                if (section.IsProject && name.Length > 0 && name != section.Name)
                    return ToolOutcome.Fail($"「{section.Name}」是项目的栏目，栏目名就是项目名，只能由用户在左边栏里改。图标可以改。", "不能改项目名");
                var newName = name.Length > 0 ? name : section.Name;
                var newIcon = icon.Length > 0 ? icon : section.Icon;
                return Change(a, $"想修改栏目「{section.Name}」的名称或图标", $"原来：{section.Icon} {section.Name}\n改成：{newIcon} {newName}",
                    () => { section.Name = newName; section.Icon = newIcon; }, $"栏目已改成 {newIcon} {newName}。", "已修改栏目");
            }

            case "remove_section":
            {
                var (section, error) = FindSection(call.Str("section"));
                if (section == null) return ToolOutcome.Fail(error, "没找到栏目");
                if (section.IsProject)
                    return ToolOutcome.Fail($"「{section.Name}」是一个项目的栏目。项目、成员和上下级只能由用户在界面上改，这个栏目不能删。", "不能删项目");
                return Change(a, $"想删除栏目「{section.Name}」",
                    $"删除栏目 {section.Icon} {section.Name}。里面这些方框和它们的内容会一起删除：\n{Contents(section.Widgets)}\n\n（AI 主体和它们的会话不受影响。）",
                    () => sections.Remove(section), $"栏目「{section.Name}」已删除。", "已删除栏目");
            }

            case "add_widget":
            {
                var (section, error) = FindSection(call.Str("section"));
                if (section == null) return ToolOutcome.Fail(error, "没找到栏目");
                if (ParseKind(call.Str("type")) is not { } type)
                    return ToolOutcome.Fail("add_widget 需要 type：sticky、note、todo、workflow、chat、team、server 中的一个。", "参数不完整");
                var (defaultW, defaultH) = WidgetKinds.DefaultSize(type);
                var widget = new Widget
                {
                    Type = type, Title = name.Length > 0 ? name : WidgetKinds.Label(type),
                    W = call.Int("w") ?? defaultW, H = call.Int("h") ?? defaultH
                };
                if (type == WidgetType.Workflow)
                    widget.Steps.Add(new WorkflowStep { Name = "第 1 步", Prompt = "请处理下面的内容：\n\n{{input}}" });
                if (call.Int("col") != null || call.Int("row") != null)
                    (widget.Col, widget.Row, widget.W, widget.H) = Fit(type, call.Int("col") ?? 0, call.Int("row") ?? 0, widget.W, widget.H);
                else
                {
                    (_, _, widget.W, widget.H) = Fit(type, 0, 0, widget.W, widget.H);
                    Templates.PlaceNew(section, widget, Cols, Rows);       // 没指定位置：找一块空着的地方
                }
                return Change(a, $"想在栏目「{section.Name}」里加一个{Kind(widget)}",
                    $"栏目：{section.Icon} {section.Name}\n新方框：{Kind(widget)}「{widget.Title}」\n位置 {widget.Col},{widget.Row}，大小 {widget.W}×{widget.H}（格子）",
                    () => section.Widgets.Add(widget),
                    $"已在栏目「{section.Name}」里加了{Kind(widget)}「{widget.Title}」，编号 #{Id(widget)}，位置 {widget.Col},{widget.Row}，大小 {widget.W}×{widget.H}。", "已添加方框");
            }

            case "rename_widget":
            {
                var (section, widget, error) = FindWidget(call.Str("widget"));
                if (widget == null) return ToolOutcome.Fail(error, "没找到方框");
                if (name.Length == 0) return ToolOutcome.Fail("rename_widget 需要 name：新的标题。", "参数不完整");
                return Change(a, $"想把方框「{widget.Title}」的标题改成「{name}」", $"位置：{Named(section, widget)}\n新标题：{name}",
                    () => widget.Title = name, $"方框的标题已改成「{name}」。", "已改标题");
            }

            case "move_widget":
            {
                var (section, widget, error) = FindWidget(call.Str("widget"));
                if (widget == null) return ToolOutcome.Fail(error, "没找到方框");
                var target = section;
                if (!string.IsNullOrWhiteSpace(call.Str("section")))
                {
                    (target, error) = FindSection(call.Str("section"));
                    if (target == null) return ToolOutcome.Fail(error, "没找到栏目");
                }
                if (widget.Type == WidgetType.Org && target != section && (section.IsProject || target.IsProject))
                    return ToolOutcome.Fail("项目栏目里的团队方框不能挪出去，别的团队方框也不能挪进项目栏目（团队方框显示哪个团队，跟着它所在的栏目走）。", "不能挪");
                var (col, row, w, h) = Fit(widget.Type, call.Int("col") ?? widget.Col, call.Int("row") ?? widget.Row,
                    call.Int("w") ?? widget.W, call.Int("h") ?? widget.H);
                if (target == section && (col, row, w, h) == (widget.Col, widget.Row, widget.W, widget.H))
                    return ToolOutcome.Fail("位置和大小都没有变化。请给出 col、row、w、h 或另一个栏目。", "没有变化");
                return Change(a, $"想移动方框「{widget.Title}」",
                    $"方框：{Named(section, widget)}\n原来：位置 {widget.Col},{widget.Row}，大小 {widget.W}×{widget.H}\n" +
                    $"改成：{(target != section ? $"挪到栏目「{target.Name}」，" : "")}位置 {col},{row}，大小 {w}×{h}（格子）",
                    () =>
                    {
                        (widget.Col, widget.Row, widget.W, widget.H) = (col, row, w, h);
                        if (target != section)
                        {
                            section.Widgets.Remove(widget);
                            target.Widgets.Add(widget);
                        }
                    }, $"方框「{widget.Title}」现在在栏目「{target.Name}」，位置 {col},{row}，大小 {w}×{h}。", "已移动");
            }

            case "remove_widget":
            {
                var (section, widget, error) = FindWidget(call.Str("widget"));
                if (widget == null) return ToolOutcome.Fail(error, "没找到方框");
                if (widget.Type == WidgetType.Org && section.IsProject)
                    return ToolOutcome.Fail($"这是项目「{section.Name}」的团队方框，只能由用户删。", "不能删");
                return Change(a, $"想删除方框「{widget.Title}」",
                    $"删除{Named(section, widget)}。方框里的内容会一起删除：\n{Contents(new[] { widget })}" +
                    (widget.Type is WidgetType.Chat or WidgetType.Org or WidgetType.Server ? "\n\n（AI 主体、它们的会话和服务器设置不受影响，只是不在这里显示。）" : ""),
                    () => section.Widgets.Remove(widget), $"方框「{widget.Title}」已删除。", "已删除方框");
            }

            default:
                return ToolOutcome.Fail("action 只能是 add_section、rename_section、remove_section、add_widget、rename_widget、move_widget、remove_widget。", "参数不对");
        }
    }
}
