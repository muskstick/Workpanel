"""
面板工具：架构图（2026-12-02 加的，C# 版没有）。只有打开了“修改面板的权限”（PanelAccess）的主体才有。
- arch_read：看图（方框、连线和关系）和挂的资料（笔记全文、文件路径、网址），也能搜。只读，不弹框。
- arch_change：加 / 改 / 删方框，加 / 改 / 删连线，挂资料 / 拿掉资料。每一次都走 panel_tools.change：先弹框问用户，
  用户同意后先 store.backup_panel、再在界面线程上改、存盘，最后发 "arch-changed"（方框编号）让正开着的画布重画。
  （每次调用由 tools.execute_full 统一记进 audit.log。）

数据格式见 py/ARCHITECTURE.md 的“架构图”，读写数据的小工具在 wp.ui.widgets.arch_scan（那个文件里没有 Qt）。
「项目架构图」方框（ProjectArch，每个 AI 项目一张图）也用这两个工具：多给一个 project 参数说是哪个项目的图，
不给就是那个方框现在显示的项目（见 _find）。
"""
import os

from wp.agents import panel_tools as pt
from wp.agents import projects, tools_files
from wp.core import model
from wp.ui.widgets import arch_scan

fail = tools_files.fail
NAMES = ("arch_read", "arch_change")
ACTIONS = ("add_node", "update_node", "remove_node", "add_link", "update_link", "remove_link", "attach_item", "remove_item")
MAX_LIST = 20000


def is_arch_tool(name):
    return name in NAMES


def definitions(k, a):
    if not a.get("PanelAccess"):
        return []
    from wp.agents import tools_team
    define, P = tools_team.define, pt._p
    widget = P("widget", "string", "架构图方框的编号（panel_overview 里 # 后面那几位）或标题。面板上只有一张架构图时可以不填")
    project = P("project", "string", "「项目架构图」方框（每个 AI 项目一张图）里看 / 改哪个项目的图：项目名称或编号；"
                                     "不填就是那个方框现在显示的项目。普通的架构图方框不用填")
    return [
        define("arch_read",
               "查看“架构图”方框：有哪些方框（模块）、它们之间的连线和关系、每个方框的说明和挂的资料（笔记、本机文件的路径、网址）。"
               "给 node 看一个方框的全部内容（笔记全文、进出的连线）；给 query 在方框和资料里搜。只是看，不用用户确认。",
               widget, project,
               P("node", "string", "只看这一个方框：编号（arch_read 列出的 [ ] 里那几位）或名称"),
               P("query", "string", "搜索：在方框的名称、说明和资料里找这些字（空格隔开的几个词都要对上）")),
        define("arch_change",
               "修改“架构图”：加、改、删方框，加、改、删连线，给方框挂资料（笔记 / 文件路径 / 网址）或拿掉资料。"
               "每一次都会先弹框让用户确认，改之前整份面板数据会先备份；被拒绝时不要重试。",
               P("action", "string", "add_node = 加方框；update_node = 改方框；remove_node = 删方框（连到它的连线一起删）；"
                                     "add_link = 加连线；update_link = 改连线的关系或方向；remove_link = 删连线；"
                                     "attach_item = 给方框挂一份资料；remove_item = 拿掉一份资料", True),
               widget, project,
               P("node", "string", "方框：编号或名称（update_node、remove_node、attach_item、remove_item 必填；连线的操作里是起点那一头）"),
               P("to", "string", "连线的终点方框：编号或名称（add_link 必填；update_link、remove_link 可以用 node + to 说明是哪条线）"),
               P("link", "string", "连线的编号（update_link、remove_link 可以用它代替 node + to）"),
               P("title", "string", "add_node / update_node：方框的名称（add_node 必填）；attach_item：资料的标题（不填就自动起一个）"),
               P("kind", "string", "方框的种类：" + "、".join(arch_scan.KINDS)),
               P("text", "string", "方框的说明（update_node 时整个替换原来的说明）"),
               P("color", "string", "方框的颜色：#RRGGBB；写 default 表示按种类的默认颜色"),
               P("x", "integer", "方框左上角在画布上的位置（像素）；不填就自动找一块空地"),
               P("y", "integer", "同上"),
               P("label", "string", "连线的关系：调用、依赖、包含、读写、引用，或者自己写（add_link 不填就是“依赖”）"),
               P("reverse", "boolean", "update_link：true 表示把箭头换个方向"),
               P("type", "string", "attach_item：资料的种类：note = 笔记；file = 本机文件的完整路径；url = 网址"),
               P("value", "string", "attach_item：笔记的内容 / 文件的完整路径 / 网址"),
               P("item", "string", "remove_item：资料的编号或标题")),
    ]


def s(args, key):
    return pt.s(args, key)


def _short(id_):
    return (id_ or "")[:8]


def _q(name):
    return f"「{name}」" if (name or "").strip() else ""


def describe(name, args):
    widget = _q(s(args, "widget"))
    if name == "arch_read":
        node, query = s(args, "node"), s(args, "query")
        return ("查看架构图" + widget + (f"里的方框「{node}」" if (node or "").strip() else "") +
                (f"，搜“{tools_files.clip(query, 30)}”" if (query or "").strip() else ""))
    action = (s(args, "action") or "").strip().lower()
    node, to, title = s(args, "node") or "", s(args, "to") or "", s(args, "title") or ""
    return {"add_node": f"在架构图{widget}里加方框「{title}」",
            "update_node": f"修改架构图{widget}里的方框「{node}」",
            "remove_node": f"删除架构图{widget}里的方框「{node}」",
            "add_link": f"在架构图{widget}里连线「{node}」→「{to}」",
            "update_link": f"修改架构图{widget}里的一条连线",
            "remove_link": f"删除架构图{widget}里的一条连线",
            "attach_item": f"给架构图{widget}里的方框「{node}」挂资料",
            "remove_item": f"从架构图{widget}里的方框「{node}」上拿掉资料"}.get(action, "修改架构图" + widget)


# ───────────────────────── 找方框、连线、资料 ─────────────────────────

def find_node(a, ref):
    ref = (ref or "").strip().strip("[]#").strip()
    if not ref:
        return None, "请用 node 参数说明是哪个方框（编号或名称，见 arch_read）。"
    nodes = a["Nodes"]
    by_id = [n for n in nodes if n["Id"] == ref.lower()]
    if not by_id and len(ref) >= 4:
        by_id = [n for n in nodes if n["Id"].startswith(ref.lower())]
    if len(by_id) == 1:
        return by_id[0], None
    by_title = [n for n in nodes if (n.get("Title") or "").strip() == ref]          # 先按大小写完全一样的找
    if len(by_title) != 1:
        by_title = [n for n in nodes if (n.get("Title") or "").strip().lower() == ref.lower()]
    if len(by_title) == 1:
        return by_title[0], None
    if len(by_title) > 1 or len(by_id) > 1:
        return None, f"对得上「{ref}」的方框不止一个，请改用编号（见 arch_read）。"
    return None, f"没有找到方框「{ref}」。编号和名称见 arch_read。"


def find_link(a, args):
    ref = (s(args, "link") or "").strip().strip("[]#").strip()
    if ref:
        hits = [l for l in a["Links"] if l["Id"] == ref.lower() or (len(ref) >= 4 and l["Id"].startswith(ref.lower()))]
        if len(hits) == 1:
            return hits[0], None
        return None, (f"编号「{ref}」对得上的连线不止一条，请多写几位。" if hits else f"没有找到编号是「{ref}」的连线（见 arch_read）。")
    if not (s(args, "node") or "").strip() or not (s(args, "to") or "").strip():
        return None, "请用 link（连线的编号）或者 node + to（起点和终点的方框）说明是哪条连线。"
    frm, error = find_node(a, s(args, "node"))
    if frm is None:
        return None, error
    to, error = find_node(a, s(args, "to"))
    if to is None:
        return None, error
    l = arch_scan.link_between(a, frm["Id"], to["Id"])
    if l is None:
        back = arch_scan.link_between(a, to["Id"], frm["Id"])
        return None, (f"「{frm.get('Title')}」→「{to.get('Title')}」之间没有连线" +
                      ("（反方向倒是有一条）。" if back is not None else "。"))
    return l, None


def find_item(n, ref):
    ref = (ref or "").strip().strip("[]#").strip()
    if not ref:
        return None, "请用 item 参数说明是哪一份资料（编号或标题，见 arch_read 加 node）。"
    items = n.get("Items") or []
    hits = [it for it in items if it["Id"] == ref.lower() or (len(ref) >= 4 and it["Id"].startswith(ref.lower()))]
    if len(hits) != 1:
        hits = [it for it in items if (it.get("Title") or "").strip() == ref]
    if len(hits) != 1:
        hits = [it for it in items if (it.get("Title") or "").strip().lower() == ref.lower()]
    if len(hits) == 1:
        return hits[0], None
    return None, (f"「{n.get('Title')}」上对得上「{ref}」的资料不止一份，请改用编号。" if hits
                  else f"「{n.get('Title')}」上没有找到资料「{ref}」。")


def _title(a, node_id):
    n = arch_scan.find_node(a, node_id)
    return (n or {}).get("Title") or "（没有名称）"


# ───────────────────────── 查看 ─────────────────────────

def _node_line(n):
    extra = [n.get("Kind") or ""]
    if n.get("Auto"):
        extra.append("自动生成" + (f"，代码位置 {n['Path']}" if n.get("Path") else ""))
    if n.get("Items"):
        extra.append(f"{len(n['Items'])} 份资料")
    line = f"- [{_short(n['Id'])}] {n.get('Title') or '（没有名称）'}（{'，'.join(x for x in extra if x)}）"
    if (n.get("Text") or "").strip():
        line += "：" + tools_files.clip(n["Text"], 160)
    return line


def _link_line(a, l):
    text = f"- [{_short(l['Id'])}] {_title(a, l['From'])} → {_title(a, l['To'])}：{l.get('Label') or '（没写关系）'}"
    if l.get("Auto"):
        text += f"（自动生成，代码里 {l.get('Count') or 0} 处引用）"
    return text


def _item_lines(n, full=True):
    out = []
    for i, it in enumerate(n.get("Items") or [], 1):
        kind = arch_scan.ITEM_TYPES.get(it.get("Type"), "资料")
        value = it.get("Value") or ""
        if it.get("Type") == "note" and not full:
            value = tools_files.clip(value, 200)
        out.append(f"{i}. [{_short(it['Id'])}] {kind}「{it.get('Title') or ''}」：{value}")
    return out


def _read_text(k, section, w, args):
    a = arch_scan.arch_of(w)
    nodes, links = a["Nodes"], a["Links"]
    out = [f"{pt.named(section, w)}（#{pt.short_id(w)}）：{len(nodes)} 个方框，{len(links)} 条连线。"]
    src = a["Source"]
    if src.get("Folder"):
        when = src.get("Scanned")
        out.append(f"其中一部分是从代码生成的：项目文件夹 {src['Folder']}（{'按文件' if src.get('Detail') == 'file' else '按文件夹'}"
                   + (f"，上次扫描 {str(when)[:16].replace('T', ' ')}" if when else "") + "）。用户重新扫描时只更新标着“自动生成”的方框和连线。")
    node_ref, query = (s(args, "node") or "").strip(), (s(args, "query") or "").strip()
    if node_ref:
        n, error = find_node(a, node_ref)
        if n is None:
            return None, error
        out.append(f"\n方框 [{_short(n['Id'])}]「{n.get('Title') or ''}」")
        out.append(f"种类：{n.get('Kind')}；颜色：{n.get('Color') or '按种类'}；位置 {n.get('X')},{n.get('Y')}，大小 {n.get('W')}×{n.get('H')}")
        if n.get("Auto"):
            out.append(f"从代码生成，对应 {n.get('Path') or '（没记位置）'}")
        out.append("说明：" + (n.get("Text") or "（没写）"))
        items = _item_lines(n)
        out.append(f"挂的资料（{len(items)} 份）：" if items else "没有挂资料。")
        out += items
        outs = [l for l in links if l["From"] == n["Id"]]
        ins = [l for l in links if l["To"] == n["Id"]]
        out.append(f"它连出去的线（{len(outs)} 条）：" if outs else "没有连出去的线。")
        out += [_link_line(a, l) for l in outs]
        out.append(f"连到它的线（{len(ins)} 条）：" if ins else "没有连到它的线。")
        out += [_link_line(a, l) for l in ins]
    elif query:
        hits = arch_scan.search(a, query)
        out.append(f"\n搜“{query}”：" + (f"{len(hits)} 个方框对得上。" if hits else "没找到。"))
        for n, items, _node_hit in hits:
            out.append(_node_line(n))
            for it in items:
                kind = arch_scan.ITEM_TYPES.get(it.get("Type"), "资料")
                out.append(f"    · [{_short(it['Id'])}] {kind}「{it.get('Title') or ''}」：{tools_files.clip(it.get('Value'), 300)}")
    else:
        out.append("\n方框（[编号] 名称（种类…）：说明）：" if nodes else "\n图还是空的。")
        out += [_node_line(n) for n in nodes]
        out.append("\n连线（箭头从“用别人的”指向“被用的”）：" if links else "\n还没有连线。")
        out += [_link_line(a, l) for l in links]
        if any(n.get("Items") for n in nodes):
            out.append("\n要看某个方框挂的资料全文，请用 node 参数。")
    text = "\n".join(out)
    if len(text) > MAX_LIST:
        text = text[:MAX_LIST] + f"\n……（太长，只列出前 {MAX_LIST} 字；请用 node 或 query 看具体的部分）"
    return text, None


def _find(k, args):
    """
    要看 / 改的那张图。返回 (栏目, 图, 出错原因)：图是一个有 Id、Title、Arch 的 dict——
    普通的架构图方框就是方框本身；「项目架构图」方框是那个项目的那一份（Arch 和方框里存的是同一个，改它就是改那张图，
    Id 是“方框编号:项目编号”，和画布对得上，发 arch-changed 时它会重画）。
    """
    from wp.agents import tools
    ref = (s(args, "widget") or "").strip()
    both = ("Arch", "ProjectArch")
    if not ref:
        # 没说是哪一张：给了 project 就找项目架构图，没给就找普通的架构图；那一种只有一张时就是它
        want = "ProjectArch" if (s(args, "project") or "").strip() else "Arch"
        every = [(sec, w) for sec in model.cfg(k)["Sections"] for w in sec.get("Widgets", []) if model.kind_of(w) in both]
        same = [x for x in every if model.kind_of(x[1]) == want]
        pick = same if len(same) == 1 else every if len(every) == 1 else []
        if not pick:
            return None, None, ("面板上没有架构图。" if not every
                                else "面板上的架构图不止一张，请用 widget 参数说明是哪一张（编号或标题见 panel_overview，也可以写栏目名）。")
        section, w = pick[0]
    else:
        section, w, error = pt.find_widget(k, ref)
        if w is None:
            # 也认栏目的名字：那个栏目里只有一张架构图时就是它（用户常说“栏目架构图”这种栏目名）
            sec = next((x for x in model.cfg(k)["Sections"] if (x.get("Name") or "").strip() == ref), None)
            boxes = [x for x in (sec or {}).get("Widgets", []) if model.kind_of(x) in both]
            if len(boxes) != 1:
                return None, None, error
            section, w = sec, boxes[0]
        if model.kind_of(w) not in both:
            return None, None, f"{pt.named(section, w)}不是架构图。"
    if model.kind_of(w) == "Arch":
        return section, w, None
    order = projects.tree_order(k)
    if not order:
        return None, None, f"{pt.named(section, w)}跟着「AI 团队」里的项目走，现在还没有项目。"
    pref = (s(args, "project") or "").strip()
    if pref:
        p = next((x for x in order if (x.get("Name") or "").strip() == pref), None) or \
            next((x for x in order if x["Id"].lower().startswith(pref.lower())), None)
        if p is None:
            return None, None, f"没有找到项目「{pref}」。现有的项目：" + "、".join(f"「{x.get('Name')}」" for x in order) + "。"
    else:
        p = projects.find(k, w.get("ProjectId")) or order[0]

    def sheet():
        sh = arch_scan.project_sheet(w, p["Id"])
        return {"Id": sh["Id"], "Title": f"{w.get('Title') or '项目架构图'}·项目「{p.get('Name')}」", "Type": "Note", "Part": "Arch",
                "Arch": sh["Arch"]}
    return section, tools.on_ui(k, sheet), None


def read(k, a, args, ctx=None):
    from wp.agents import tools
    section, w, error = _find(k, args)
    if w is None:
        return fail(error, "没找到架构图")
    text, error = tools.on_ui(k, lambda: _read_text(k, section, w, args))       # 在界面线程上读，免得和画布同时改
    if text is None:
        return fail(error, "没找到方框")
    return tools_files.ok(text, "已读取架构图")


# ───────────────────────── 修改 ─────────────────────────

def _kind(args, default=None):
    kind = (s(args, "kind") or "").strip()
    if not kind:
        return default, None
    if kind not in arch_scan.KINDS:
        return None, f"kind 只能是：{'、'.join(arch_scan.KINDS)}。"
    return kind, None


def _color(args):
    color = (s(args, "color") or "").strip()
    if not color or color.lower() in ("default", "默认", "none"):
        return "", None
    if not arch_scan.is_color(color):
        return None, "color 要写成 #RRGGBB（比如 #3D6BF2），或者 default。"
    return color.upper(), None


def _place(a, node):
    """AI 没给位置：在现有的图下面找一块空地。"""
    nodes = a["Nodes"]
    x = min((n["X"] for n in nodes), default=40)
    y = max((n["Y"] + n["H"] for n in nodes), default=-40) + 80
    node["X"], node["Y"] = arch_scan.free_spot(nodes, x, y, node["W"], node["H"])


def change(k, a, args, ctx=None):
    from wp.agents import tools
    section, w, error = _find(k, args)
    if w is None:
        return fail(error, "没找到架构图")
    arch = tools.on_ui(k, lambda: arch_scan.arch_of(w))
    action = (s(args, "action") or "").strip().lower()
    where = f"位置：{pt.named(section, w)}\n"
    title = w.get("Title") or "架构图"
    events = [("arch-changed", w["Id"])]

    def go(what, detail, apply, done, brief_text):
        return pt.change(k, a, ctx, f"想{what}（架构图「{title}」）", where + detail, apply, done, brief_text, events)

    if action == "add_node":
        name = (s(args, "title") or "").strip()
        if not name:
            return fail("add_node 需要 title：方框的名称。", "参数不完整")
        kind, error = _kind(args, "模块")
        color, error2 = _color(args)
        if error or error2:
            return fail(error or error2, "参数不对")
        text = s(args, "text") or ""
        if len(text) > pt.MAX_TEXT:
            return fail(f"说明太长了（最多 {pt.MAX_TEXT} 字）。", "参数不对")
        x, y = pt.i(args, "x"), pt.i(args, "y")
        node = arch_scan.new_node(name, kind, 0, 0, Text=text, Color=color)

        def apply():
            if x is not None and y is not None:
                node["X"], node["Y"] = arch_scan.snap(max(0, x)), arch_scan.snap(max(0, y))
            else:
                _place(arch, node)
            arch["Nodes"].append(node)
        return go(f"加一个方框「{name}」", f"新方框：「{name}」（{kind}）" + (f"，颜色 {color}" if color else "") +
                  (f"\n\n──── 说明 ────\n{text}" if text else ""), apply,
                  f"已加方框「{name}」，编号 [{_short(node['Id'])}]。", "已加方框")

    if action in ("update_node", "remove_node", "attach_item", "remove_item"):
        n, error = find_node(arch, s(args, "node"))
        if n is None:
            return fail(error, "没找到方框")
        nid, name = n["Id"], n.get("Title") or "（没有名称）"

        def current():
            return arch_scan.find_node(arch, nid)     # 弹框期间用户可能已经在画布上删掉了它

        if action == "update_node":
            changes = {}
            new_title = (s(args, "title") or "").strip()
            if new_title and new_title != n.get("Title"):
                changes["Title"] = new_title
            kind, error = _kind(args)
            if error:
                return fail(error, "参数不对")
            if kind and kind != n.get("Kind"):
                changes["Kind"] = kind
            if s(args, "text") is not None and s(args, "text") != (n.get("Text") or ""):
                if len(s(args, "text")) > pt.MAX_TEXT:
                    return fail(f"说明太长了（最多 {pt.MAX_TEXT} 字）。", "参数不对")
                changes["Text"] = s(args, "text")
            if (s(args, "color") or "").strip():
                color, error = _color(args)
                if error:
                    return fail(error, "参数不对")
                if color != (n.get("Color") or ""):
                    changes["Color"] = color
            x, y = pt.i(args, "x"), pt.i(args, "y")
            if x is not None and arch_scan.snap(max(0, x)) != n.get("X"):
                changes["X"] = arch_scan.snap(max(0, x))
            if y is not None and arch_scan.snap(max(0, y)) != n.get("Y"):
                changes["Y"] = arch_scan.snap(max(0, y))
            if not changes:
                return fail("update_node 至少要改 title、kind、text、color、x、y 中的一个（和原来一样的不算）。", "没有变化")
            names = {"Title": "名称", "Kind": "种类", "Text": "说明", "Color": "颜色", "X": "横向位置", "Y": "纵向位置"}
            lines = []
            for key, value in changes.items():
                old = n.get(key)
                if key == "Text":
                    lines.append(f"──── 原来的说明 ────\n{pt.clip(old, 3000, keep_lines=True) or '（空）'}\n──── 改成 ────\n{value or '（空）'}")
                else:
                    lines.append(f"{names[key]}：{old if old not in ('', None) else '（默认）'} → {value if value != '' else '（默认）'}")

            def apply():
                node = current()
                if node is not None:
                    node.update(changes)
            return go(f"修改方框「{name}」", "\n".join(lines), apply, f"方框「{changes.get('Title', name)}」已修改。", "已修改方框")

        if action == "remove_node":
            links = arch_scan.links_of(arch, nid)
            items = n.get("Items") or []
            detail = f"删除方框「{name}」（{n.get('Kind')}）。"
            if links:
                detail += f"\n连到它的 {len(links)} 条连线会一起删除：\n" + "\n".join(_link_line(arch, l) for l in links[:30])
            if items:
                detail += f"\n挂在它上面的 {len(items)} 份资料会一起删除：\n" + "\n".join(_item_lines(n, full=False)[:30])
            return go(f"删除方框「{name}」", detail, lambda: arch_scan.remove_node(arch, nid),
                      f"方框「{name}」已删除" + (f"，连带 {len(links)} 条连线" if links else "") + "。", "已删除方框")

        if action == "attach_item":
            type_ = (s(args, "type") or "").strip().lower()
            if type_ not in arch_scan.ITEM_TYPES:
                return fail("attach_item 需要 type：note（笔记）、file（文件路径）或 url（网址）。", "参数不完整")
            value = s(args, "value") or ""
            if not value.strip():
                return fail("attach_item 需要 value：笔记的内容 / 文件的完整路径 / 网址。", "参数不完整")
            if len(value) > pt.MAX_TEXT:
                return fail(f"内容太长了（最多 {pt.MAX_TEXT} 字）。", "参数不对")
            warn = ""
            if type_ == "url":
                value = arch_scan.normalize_url(value)
                if value is None:
                    return fail("这不像一个网址：要以 http:// 或 https:// 开头，中间不能有空格。", "网址不对")
            elif type_ == "file":
                value = value.strip().strip('"')
                if not os.path.isabs(value):
                    return fail("file 要给完整的路径（比如 C:\\docs\\设计说明.pdf）。", "路径不对")
                if value.lower().endswith(arch_scan.RUNNABLE):
                    warn = "\n\n⚠ 这是一个程序或脚本：以后在架构图里“打开”它，就是运行它。"
            item_name = (s(args, "title") or "").strip() or arch_scan.item_title(type_, value)
            item = arch_scan.new_item(type_, item_name, value)
            kind_name = arch_scan.ITEM_TYPES[type_]
            shown = value if type_ != "note" else pt.clip(value, 3000, keep_lines=True)
            note = "\n（只记下文件的位置，文件本身不动；以后你在架构图里点“打开”才会用默认程序打开它。）" if type_ == "file" else ""

            def apply():
                node = current()
                if node is not None:
                    node.setdefault("Items", []).append(item)
            return go(f"给方框「{name}」挂一份{kind_name}", f"{kind_name}「{item_name}」：\n{shown}{note}{warn}", apply,
                      f"已给「{name}」挂上{kind_name}「{item_name}」，编号 [{_short(item['Id'])}]。", f"已挂{kind_name}")

        it, error = find_item(n, s(args, "item"))
        if it is None:
            return fail(error, "没找到资料")
        iid = it["Id"]
        kind_name = arch_scan.ITEM_TYPES.get(it.get("Type"), "资料")

        def apply():
            node = current()
            if node is not None:
                node["Items"] = [x for x in node.get("Items") or [] if x.get("Id") != iid]
        return go(f"从方框「{name}」上拿掉一份{kind_name}",
                  f"拿掉{kind_name}「{it.get('Title')}」：\n{pt.clip(it.get('Value'), 1500, keep_lines=True)}" +
                  ("\n（只是从图上拿掉，文件本身不会删。）" if it.get("Type") == "file" else ""),
                  apply, f"已从「{name}」上拿掉「{it.get('Title')}」。", "已拿掉资料")

    if action == "add_link":
        frm, error = find_node(arch, s(args, "node"))
        if frm is None:
            return fail(error, "没找到方框")
        if not (s(args, "to") or "").strip():
            return fail("add_link 需要 to：连线的终点方框。", "参数不完整")
        to, error = find_node(arch, s(args, "to"))
        if to is None:
            return fail(error, "没找到方框")
        if frm is to:
            return fail("不能连到自己身上。", "参数不对")
        old = arch_scan.link_between(arch, frm["Id"], to["Id"])
        if old is not None:
            return fail(f"「{frm.get('Title')}」→「{to.get('Title')}」已经有一条连线了（关系：{old.get('Label') or '没写'}，编号 [{_short(old['Id'])}]）。"
                        "要改关系请用 update_link。", "已经有这条连线")
        label = (s(args, "label") or "").strip() or arch_scan.DEFAULT_LABEL
        link = arch_scan.new_link(frm["Id"], to["Id"], label)
        fid, tid = frm["Id"], to["Id"]

        def apply():
            if (arch_scan.find_node(arch, fid) is not None and arch_scan.find_node(arch, tid) is not None
                    and arch_scan.link_between(arch, fid, tid) is None):
                arch["Links"].append(link)
        return go(f"连一条线「{frm.get('Title')}」→「{to.get('Title')}」", f"新连线：「{frm.get('Title')}」→「{to.get('Title')}」，关系：{label}",
                  apply, f"已连上「{frm.get('Title')}」→「{to.get('Title')}」（{label}），编号 [{_short(link['Id'])}]。", "已加连线")

    if action in ("update_link", "remove_link"):
        l, error = find_link(arch, args)
        if l is None:
            return fail(error, "没找到连线")
        lid = l["Id"]
        shown = _link_line(arch, l)[2:]

        def current_link():
            return arch_scan.find_link(arch, lid)

        if action == "remove_link":
            extra = "\n（这是从代码生成的连线：用户重新扫描时，如果代码里还有这个引用，它会再出现。）" if l.get("Auto") else ""
            return go("删除一条连线", f"删除连线：{shown}{extra}", lambda: arch_scan.remove_link(arch, lid), "连线已删除。", "已删除连线")
        label = s(args, "label")
        reverse = args.get("reverse") in (True, "true", "True", "1", 1, "yes")
        if (label is None or label.strip() == (l.get("Label") or "")) and not reverse:
            return fail("update_link 至少要给 label（新的关系）或 reverse=true（换方向）。", "没有变化")
        if reverse and arch_scan.link_between(arch, l["To"], l["From"]) is not None:
            return fail("反方向已经有一条连线了，不能再换方向。", "已经有反方向的连线")
        new_label = label.strip() if label is not None else l.get("Label")
        lines = []
        if new_label != l.get("Label"):
            lines.append(f"关系：{l.get('Label') or '（没写）'} → {new_label or '（没写）'}")
        if reverse:
            lines.append(f"方向：{_title(arch, l['From'])} → {_title(arch, l['To'])} 改成 {_title(arch, l['To'])} → {_title(arch, l['From'])}")

        def apply():
            link = current_link()
            if link is None:
                return
            link["Label"] = new_label
            if reverse and arch_scan.link_between(arch, link["To"], link["From"]) is None:
                link["From"], link["To"] = link["To"], link["From"]
        return go("修改一条连线", f"连线：{shown}\n" + "\n".join(lines), apply, "连线已修改。", "已修改连线")

    return fail("action 只能是：" + "、".join(ACTIONS) + "。", "参数不对")
