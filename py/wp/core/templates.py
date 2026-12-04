"""新建栏目时可选的现成布局（和 C# 版 Templates 一样）。"""
from wp.core import model


def _box(kind, col, row, w, h, title=None):
    return model.new_widget(kind, col, row, w, h, title)


def overview(name="总览"):
    s = model.new_section(name, "🏠")
    s["Widgets"] += [_box("Sticky", 0, 0, 7, 8), _box("Note", 0, 8, 7, 8), _box("Chat", 7, 0, 17, 16)]
    return s


def team(name="AI 团队"):
    s = model.new_section(name, "👥")
    add_team(s, model.LABELS["Org"])
    return s


def add_team(s, title):
    """AI 团队的三个方框并排：左边项目表，中间层级画布，右边明细。"""
    s["Widgets"] += [_box("OrgProjects", 0, 0, 5, 16), _box("Org", 5, 0, 13, 16, title), _box("OrgDetail", 18, 0, 6, 16)]


def workflow(name, sample=False):
    s = model.new_section(name, "⚡")
    w = _box("Workflow", 0, 0, 24, 16)
    if sample:
        w["WorkflowInput"] = "在这里写下主题，例如：远程办公如何保持高效"
        w["Steps"] = [
            model.new_step("列提纲", "请围绕下面的主题列出一份 5 点以内的文章提纲：\n\n{{input}}"),
            model.new_step("扩写成文", "请按照下面的提纲写一篇 600 字左右的文章，主题是「{{input}}」：\n\n{{prev}}"),
            model.new_step("起标题", "请为下面这篇文章起 5 个吸引人的标题：\n\n{{prev}}"),
        ]
    s["Widgets"].append(w)
    return s


def todo(name):
    s = model.new_section(name, "✅")
    s["Widgets"] += [_box("Todo", 0, 0, 14, 16), _box("Note", 14, 0, 10, 16)]
    return s


def servers(name):
    s = model.new_section(name, "🖥")
    s["Widgets"] += [_box("Server", 0, 0, 16, 16), _box("Chat", 16, 0, 8, 16)]
    return s


def schedules(name):
    s = model.new_section(name, "⏰")
    s["Widgets"] += [_box("Schedule", 0, 0, 15, 16), _box("Chat", 15, 0, 9, 16)]
    return s


def arch(name="架构图"):
    """「架构图」栏目：一整块架构图（方框、连线、资料库都在里面）。"""
    s = model.new_section(name, "🗺")
    s["Widgets"].append(_box("Arch", 0, 0, 24, 16))
    return s


def project_arch(name="项目架构图"):
    """「项目架构图」栏目：跟着「AI 团队」里的项目走，每个项目一张架构图；右边一个只能选这个项目的 AI 的聊天方框。"""
    s = model.new_section(name, "🧭")
    s["Widgets"].append(_box("ProjectArch", 0, 0, 16, 16))
    s["Widgets"].append(project_chat(16, 0, 8, 16))
    return s


def project_chat(col, row, w, h):
    """只能选某个项目的 AI 的聊天方框（跟着同一个栏目里的项目架构图）。"""
    chat = _box("Chat", col, row, w, h)
    chat["ProjectOnly"] = True
    chat["Title"] = "项目 AI 聊天"
    return chat


def single_note(name, icon, text):
    s = model.new_section(name, icon or "📝")
    w = _box("Note", 0, 0, 24, 16)
    w["Text"] = text
    s["Widgets"].append(w)
    return s


def blank(name):
    return model.new_section(name, "📁")


# 「添加栏目」对话框里列出的布局：(图标, 名字, 说明, 建栏目的函数)
LAYOUTS = [
    ("📁", "空白", "一张空面板，自己往里加方框", blank),
    ("🏠", "总览式", "时间便签 + 随手记 + AI 聊天", overview),
    ("⚡", "工作流", "多个 AI 步骤按顺序自动执行", lambda name: workflow(name, sample=False)),
    ("✅", "待办", "待办清单 + 一块随手记", todo),
    ("👥", "AI 团队", "规划 AI 主体的上下级与权限", team),
    ("🖥", "服务器", "服务器的用量、文件 + AI 聊天", servers),
    ("⏰", "定时任务", "到点把任务交给 AI 主体 + AI 聊天", schedules),
    ("🗺", "架构图", "画项目架构、给方框挂资料（笔记、文件、网址），也能从代码自动生成", arch),
    ("🧭", "项目架构图", "跟着「AI 团队」里的项目：每个项目一张架构图，用项目文件夹自动生成", project_arch),
]


def try_place(section, w, cols=model.COLS, rows=model.ROWS) -> bool:
    """找一块没被占用的位置放下 w；找不到返回 False（位置不动）。"""
    w["W"] = min(w["W"], cols)
    w["H"] = min(w["H"], rows)
    others = [o for o in section["Widgets"] if o is not w]
    for row in range(0, rows - w["H"] + 1):
        for col in range(0, cols - w["W"] + 1):
            if all(col + w["W"] <= o["Col"] or o["Col"] + o["W"] <= col or row + w["H"] <= o["Row"] or o["Row"] + o["H"] <= row
                   for o in others):
                w["Col"], w["Row"] = col, row
                return True
    return False


def place_new(section, w):
    if not try_place(section, w):
        w["Col"], w["Row"] = 0, 0


def _relabel(w, kind):
    """旧版本存成普通团队方框的项目表 / 明细：换回原来的种类；标题还是默认名字时也换成新的默认名字。"""
    default_title = (w.get("Title") or "") in ("", model.LABELS["Org"], "项目团队")
    model.set_kind(w, kind)
    if default_title:
        w["Title"] = model.LABELS[kind]


def split_team(section):
    """
    很旧的设置里 AI 团队是一个大方框：原地按比例切成三块（左项目表、中画布、右明细），和 C# 版 Templates.SplitTeam 一样。
    已经有项目表或明细的不动；三个同一行、挨着的团队方框（拆过又被旧版本存回去的）只换回种类；太窄切不开就另找空地放。
    """
    widgets = section.get("Widgets") or []
    if any(model.kind_of(w) in ("OrgProjects", "OrgDetail") for w in widgets):
        return
    teams = sorted([w for w in widgets if model.kind_of(w) == "Org"], key=lambda w: w["Col"])
    if (len(teams) == 3 and all(w["Row"] == teams[0]["Row"] and w["H"] == teams[0]["H"] for w in teams)
            and teams[0]["Col"] + teams[0]["W"] == teams[1]["Col"] and teams[1]["Col"] + teams[1]["W"] == teams[2]["Col"]):
        _relabel(teams[0], "OrgProjects")
        _relabel(teams[2], "OrgDetail")
        return
    if not teams:
        return
    org = max(teams, key=lambda w: w["W"] * w["H"])
    if org["W"] >= 12:
        left = max(3, int(org["W"] * 5 / 24 + 0.5))
        right = max(4, int(org["W"] * 6 / 24 + 0.5))
        widgets.append(_box("OrgProjects", org["Col"], org["Row"], left, org["H"]))
        widgets.append(_box("OrgDetail", org["Col"] + org["W"] - right, org["Row"], right, org["H"]))
        org["Col"] += left
        org["W"] -= left + right
        return
    for kind in ("OrgProjects", "OrgDetail"):
        w, h = model.DEFAULT_SIZE[kind]
        box = _box(kind, 0, 0, w, h)
        if try_place(section, box):
            widgets.append(box)
