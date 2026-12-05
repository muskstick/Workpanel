"""
AI 团队层级的右键菜单（和 C# 版 Views/OrgView.Menu.cs 一样）。

对着一个方框点右键：添加（下级、同级、复制）、归类到项目（连同下级 / 只挪它自己）、归纳（以它为总管建项目、把同级或散着的收到它下面）、
转移（换上级、把下级转给别人、挪整个项目）、设为总管 / 总监、接管小项目（小项目的总管改向它汇报，它留在原地）、删除（只删它 / 连同全部下级）。
从圆点拖到代表小项目的方框上时，连线菜单的第一项是“接管这个项目”。
改项目结构、一次改好几个人的上级、删除，都先弹框说清楚后果，点了“确定”才改；改上下级可以「撤销」。

每一项的 objectName 和 C# 版的 AutomationId 一样（MenuTitle、MenuAdd ▸ MenuAddSub ……）。菜单开着时是 view.menu。
"""
from PySide6 import QtGui, QtWidgets

from wp.agents import org, projects
from wp.core import model, store
from wp.ui.team import focus as focuses
from wp.ui.team import project_dialog


# ───────────────────────── 做菜单 ─────────────────────────

def item(menu, header, click, id_, enabled=True, tip=None, checked=None):
    """菜单项。标题里的 & 要写两遍，不然会被当成快捷键的记号吃掉（名字里可能有 &）。"""
    act = QtGui.QAction(header.replace("&", "&&"), menu)
    act.setObjectName(id_)
    act.setEnabled(enabled)
    if tip:
        act.setToolTip(tip)
    if checked is not None:
        act.setCheckable(True)
        act.setChecked(checked)
    if click is not None:
        act.triggered.connect(lambda _=False: click())
    menu.addAction(act)
    return act


def sub(menu, header, id_, enabled=True, tip=None):
    """子菜单（只套一层：层数多了用鼠标和读屏软件都不好点）。"""
    m = QtWidgets.QMenu(header.replace("&", "&&"), menu)
    m.setObjectName(id_)
    m.setToolTipsVisible(True)
    m.menuAction().setObjectName(id_)
    m.setEnabled(enabled)
    m.menuAction().setEnabled(enabled)
    if tip:
        m.menuAction().setToolTip(tip)
        m.setToolTip(tip)
    menu.addMenu(m)
    return m


def new_menu(view, name):
    old = view.menu
    if old is not None:
        try:
            old.hide()
            old.deleteLater()
        except RuntimeError:
            pass
    menu = QtWidgets.QMenu(view)
    menu.setObjectName(name)
    menu.setToolTipsVisible(True)
    view.menu = menu
    return menu


def popup(menu, global_pos=None):
    menu.popup(global_pos if global_pos is not None else QtGui.QCursor.pos())
    return menu


def later(view, fn):
    """等菜单关掉再做（弹确认框、换栏目都不在菜单自己的事件里做）。"""
    view.k.later(fn)


def ask_then(view, title, question, apply):
    """问一句，用户点了“确定”才改；改完把结果写在画布下面。"""
    def run():
        if not focuses.ask_ok(view.k, title, question):
            return
        view.set_tip(projects.attempt(apply))
    later(view, run)


# ───────────────────────── 方框的右键菜单 ─────────────────────────

def show_menu(view, a, global_pos=None):
    k = view.k
    if not org.exists(k, a):
        return None
    scene = view.surface.scene
    focus = view.focus
    menu = new_menu(view, "AgentMenu")
    led = projects.led_by(k, a)
    inside = projects.inside_led(k, a)         # 住在项目里面的总管：上级跟着项目走
    director = projects.is_director(k, a)
    via = scene.via(a)
    lead_in = scene.lead_in(a)                 # 住在上一层、画进这个项目里的总管
    kids = org.children(k, a)
    all_ = org.descendants(k, a)
    # 跟着它挪、跟着它进新项目的只有同一个项目里的人：它负责的小项目里的人留在原地（那个小项目改回由大项目的总管管）
    branch = [d for d in all_ if (d.get("ProjectId") or "") == (a.get("ProjectId") or "")]
    label = projects.label(k, a)
    item(menu, f"「{a.get('Name')}」" + ("　" + label if label else ""), None, "MenuTitle", enabled=False)

    if via is not None:
        item(menu, f"打开项目「{via.get('Name')}」的团队", lambda: later(view, lambda: view.show_team(via["Id"])), "MenuOpenProject")
    elif led is not None and inside is None and lead_in is None:
        item(menu, f"打开它当总管的项目「{led.get('Name')}」", lambda: later(view, lambda: view.show_team(led["Id"])), "MenuOpenProject")
    item(menu, "和它聊天", lambda: k.bus.emit("chat-with", a["Id"]), "MenuChat")
    if not focus.has_detail:
        item(menu, "查看明细（职责、上级、权限）", lambda: later(view, lambda: show_detail_elsewhere(view, a)), "MenuDetail")
    menu.addSeparator()

    # 添加
    add = sub(menu, "添加", "MenuAdd")
    item(add, "添加下级", lambda: add_sub(view, a), "MenuAddSub",
         tip=f"新下级放进项目「{via.get('Name')}」里，在那个项目的团队里能看到" if via is not None else None)
    sibling_problem = ("总监在最上面，没有同级" if director else "项目总管的上级跟着项目走，在这里加不了同级" if inside is not None
                       else "它住在上一层：到那一层的画布上给它加同级" if lead_in is not None else None)
    item(add, "添加同级（同一个上级）", lambda: add_sibling(view, a), "MenuAddSibling", sibling_problem is None, sibling_problem)
    item(add, "复制一个（只复制名称、职责和驱动它的 AI；权限不复制）", lambda: copy(view, a), "MenuCopy")

    # 归类到项目
    if director or led is not None:
        sub(menu, "归类到项目", "MenuClassify", False,
            "总监在最上层，不属于任何项目" if director else
            f"它是项目「{led.get('Name')}」的总管，要挪就挪整个项目（见「转移」）" if inside is not None else
            f"它是项目「{led.get('Name')}」的总管，挪走了那个项目就没人管了：先让项目里的成员当总管")
    elif not branch:
        projects_menu(view, menu, "归类到项目", "MenuClassify", a, True)
    else:
        projects_menu(view, menu, f"归类到项目（连同下面的 {len(branch)} 个主体）", "MenuClassify", a, True)
        projects_menu(view, menu, "归类到项目（只挪它自己，下级留在原地）", "MenuClassifyAlone", a, False)

    # 归纳
    gather = sub(menu, "归纳", "MenuGather")
    can_lead = any(x is a for x in projects.lead_candidates(k, a.get("ProjectId") or ""))
    item(gather, f"以它为总管新建项目（带上它下面的 {len(branch)} 个主体）…" if branch else "以它为总管新建项目…",
         lambda: later(view, lambda: new_project(view, a.get("ProjectId") or "", a)), "MenuGatherProject", can_lead,
         None if can_lead else "总监不能当项目的总管" if director else "它已经是一个项目的总管了")
    pid = a.get("ParentId") or ""
    siblings = gatherable(k, a, [x for x in scene.boxes if x is not a and (x.get("ParentId") or "") == pid])
    item(gather, f"把它的同级都归到它下面（{len(siblings)} 个）", lambda: gather_under(view, a, siblings, "同级"), "MenuGatherSiblings",
         bool(siblings), None if siblings else "没有可以归到它下面的同级")
    loose = gatherable(k, a, [x for x in scene.boxes if x is not a and org.parent(k, x) is None])
    item(gather, f"把没有上级的都归到它下面（{len(loose)} 个）", lambda: gather_under(view, a, loose, "没有上级的主体"), "MenuGatherLoose",
         bool(loose), None if loose else "这个团队里没有可以归到它下面、又没有上级的主体")

    # 转移（只套一层子菜单）
    if inside is not None:
        move_project_menu(view, menu, inside)
    boss_problem = ("总监在最上面，没有上级" if director else "项目总管的上级跟着项目走：挪整个项目才会换" if inside is not None
                    else "它住在上一层：到那一层的画布上给它换上级" if lead_in is not None else None)
    if boss_problem is not None:
        sub(menu, "转移：换上级", "MenuBoss", False, boss_problem)
    else:
        boss_menu(view, menu, a)
    if kids:
        hand_over_menu(view, menu, a, kids)

    # 设为总管（没有总监了：要谁管几个项目，就建一个项目把它们放进去，让它当那个项目的总管）
    own = projects.of(k, a)
    if own is not None and led is None:
        item(menu, f"设为项目「{own.get('Name')}」的总管",
             lambda: ask_then(view, "换总管", focuses.lead_question(k, own, a), lambda: projects.set_lead(k, own, a)), "MenuMakeLead")
    elif director:          # 旧设置里留下来的总监（读设置时一般已经变成项目总管了）
        item(menu, "取消它的总监", lambda: ask_then(view, "选总监", focuses.director_question(k, None), lambda: projects.set_director(k, None)),
             "MenuMakeDirector")
    # 接管：这张画布上的小项目——让它当那个项目的总管，它自己留在原地（两张画布上都有它）。总管、总监不显示：一个主体只当一个项目的总管。
    takeable = [] if director or led is not None else projects.children(k, own)
    if takeable:
        take = sub(menu, "接管小项目" if own is not None else "接管项目", "MenuTakeOver")
        for p in takeable:
            problem = projects.take_over_problem(k, a, p)
            item(take, f"📂 {p.get('Name')}" + ("" if problem is None else f"（不行：{problem}）"),
                 lambda p=p: ask_then(view, "接管项目", focuses.take_over_question(k, a, p), lambda: projects.take_over(k, a, p)),
                 "MenuTakeOver_" + p["Id"], problem is None)
    menu.addSeparator()

    # 删除
    item(menu, "删除它（下级交给它的上级）…" if kids else "删除…", lambda: later(view, lambda: delete(view, a, False)), "MenuDelete")
    if all_:
        item(menu, f"删除它和下面的 {len(all_)} 个主体…", lambda: later(view, lambda: delete(view, a, True)), "MenuDeleteAll")
    return popup(menu, global_pos)


def show_canvas_menu(view, at, global_pos=None):
    """空白处的右键菜单：在点的地方新建主体、自动排列、新建项目。at：画布上的坐标。"""
    k = view.k
    menu = new_menu(view, "CanvasMenu")

    def here():
        sc = org.Scene(k, view.scope)
        x, y = org.free_spot(sc, max(10.0, at.x() - org.NODE_W / 2), max(10.0, at.y() - org.NODE_H / 2))
        view.add_agent(x, y, view.scope, projects.lead(k, view.proj))
    item(menu, "在这里新建主体", here, "CanvasNewAgent")
    item(menu, "自动排列", view.arrange, "CanvasArrange")
    item(menu, "新建小项目…" if view.proj is not None else "新建项目…", lambda: later(view, lambda: new_project(view, view.scope, None)),
         "CanvasNewProject")
    return popup(menu, global_pos)


def ask_link(view, frm, other, global_pos=None):
    """
    从 frm 的圆点拖到了 other 上：弹出菜单问清楚谁当谁的上级，写明名字，不让方向弄反。
    人一般是从下级往上拖到上级身上，所以“让对方当上级”放在第一项。
    """
    k = view.k
    menu = new_menu(view, "LinkMenu")
    item(menu, "要怎么连？", None, "LinkTitle", enabled=False)

    # 拖到了代表小项目的方框上：多半是想让它去管那个小项目——第一项就是“接管”（当项目的总管，它自己留在原地）
    scene = view.surface.scene
    is_project = scene.is_project(other)
    target = other if is_project else scene.via(other)
    if target is not None:
        problem = projects.take_over_problem(k, frm, target)
        item(menu, f"让「{frm.get('Name')}」接管项目「{target.get('Name')}」（当它的总管，自己留在这里）" +
             ("" if problem is None else f"（不行：{problem}）"),
             lambda: ask_then(view, "接管项目", focuses.take_over_question(k, frm, target),
                              lambda: projects.take_over(k, frm, target)),
             "LinkTakeOver", problem is None)

    def option(id_, boss, s):
        problem = projects.link_problem(k, boss, s)
        item(menu, f"让「{boss.get('Name')}」当「{s.get('Name')}」的上级" + ("" if problem is None else f"（不行：{problem}）"),
             lambda: view.set_tip(view.focus.change_parent(s, boss)), id_, problem is None)
    if not is_project:                  # 项目方框不是主体：没有谁当谁上级的问题
        option("LinkOtherAsBoss", other, frm)
        option("LinkFromAsBoss", frm, other)
    menu.addSeparator()
    item(menu, "取消", lambda: None, "LinkCancel")
    return popup(menu, global_pos)


def show_project_menu(view, p, global_pos=None):
    """项目方框（总管住在这一层的小项目）的右键菜单：打开项目、和总管聊天、怎么换总管。"""
    k = view.k
    if p is None:
        return None
    ld = projects.lead(k, p)
    menu = new_menu(view, "ProjectMenu")
    item(menu, f"📂 项目「{p.get('Name')}」" + (f"　总管「{ld.get('Name')}」" if ld is not None else ""), None, "MenuTitle", enabled=False)
    item(menu, f"打开项目「{p.get('Name')}」的团队", lambda: later(view, lambda: view.show_team(p["Id"])), "MenuOpenProject")
    if ld is not None:
        item(menu, f"和总管「{ld.get('Name')}」聊天", lambda: k.bus.emit("chat-with", ld["Id"]), "MenuChat")
    item(menu, "换总管：把别的主体的蓝色圆点拖到这个方框上选「接管」，或者打开项目、右键里面的成员选「设为总管」", None, "MenuHowTo", enabled=False)
    return popup(menu, global_pos)


# ───────────────────────── 添加 ─────────────────────────

def add_sub(view, a):
    k = view.k
    # 代表小项目的方框：新下级放进那个项目；住在上一层、画进项目里的总管：在项目画布上加的下级也放进这个项目
    scope = (view.surface.scene.lead_in(a) or {}).get("Id") or (a.get("ProjectId") or "")
    sc = org.Scene(k, scope)
    x, y = org.spot_for_new_child(sc, a) if sc.has(a) else org.free_spot(sc, org.MARGIN, org.MARGIN)
    kid = view.add_agent(x, y, scope, a)
    p = projects.of(k, kid)
    if not org.Scene(k, view.scope).has(kid) and p is not None:
        view.set_tip(view.focus.tip + f"它在项目「{p.get('Name')}」的团队里（双击「{a.get('Name')}」打开）。")
    return kid


def add_sibling(view, a):
    k = view.k
    sc = org.Scene(k, a.get("ProjectId") or "")
    x, y = org.free_spot(sc, sc.x(a) + org.NODE_W + 30, sc.y(a), a)
    return view.add_agent(x, y, a.get("ProjectId") or "", org.parent(k, a))


def copy(view, a):
    """复制一个：名称、职责、驱动它的 AI、工作目录照抄；权限、会话、服务器、MCP 一个都不带（新主体一律从没有权限开始）。"""
    k = view.k
    name0 = a.get("Name") or ""
    stem = name0[:34] + " 副本"
    name, i = stem, 2
    while org.by_name(k, name) is not None:
        name, i = f"{stem} {i}", i + 1
    # 总管的复制品是它项目里的成员，归它管；别的和原来的上级一样
    boss = a if projects.led_by(k, a) is not None else org.parent(k, a)
    if boss is not None and boss is not a and (boss.get("ProjectId") or "") != (a.get("ProjectId") or ""):
        boss = None
    sc = org.Scene(k, a.get("ProjectId") or "")
    x, y = org.free_spot(sc, sc.x(a) + org.NODE_W + 30, sc.y(a), a) if sc.has(a) else org.free_spot(sc, org.MARGIN, org.MARGIN)
    dup = model.new_agent(name, Role=a.get("Role") or "", AiId=a.get("AiId") or "", ProjectId=a.get("ProjectId") or "",
                          ParentId=(boss or {}).get("Id") or "", WorkDir=a.get("WorkDir") or "", X=float(x), Y=float(y))
    if a.get("WorkDirFromProject"):
        dup["WorkDirFromProject"] = True
    model.cfg(k)["Agents"].append(dup)
    store.audit(k, dup, f"用户复制了「{name0}」（只复制名称、职责和驱动它的 AI，权限没有复制）", "已生效")
    store.save(k)
    k.bus.emit("agents-changed")
    view.set_tip(f"复制了「{name0}」，新的叫「{name}」" + (f"，上级是「{boss.get('Name')}」" if boss is not None else "") +
                 "。只复制了职责、驱动它的 AI 和工作目录；权限一个都没开，会话也是空的。")
    if org.Scene(k, view.scope).has(dup):
        view.select(dup)
        view.focus.request_rename(dup)
    return dup


# ───────────────────────── 归类到项目 ─────────────────────────

def projects_menu(view, menu, header, id_, a, with_subs):
    """“项目外面”加上每个项目（小项目缩进），点一个就问清楚再挪。with_subs：连同它下面的人。"""
    k = view.k
    m = sub(menu, header, id_)

    def option(scope, text, option_id):
        here = (a.get("ProjectId") or "") == scope
        item(m, text, lambda: ask_then(view, "挪到别的项目", focuses.move_question(k, a, scope, with_subs),
                                       lambda: projects.move_agent(k, a, scope, with_subs)),
             option_id, not here, "它现在就在这里" if here else None, checked=here)
    option("", "项目外面（不属于任何项目）", id_ + "_top")
    for p in projects.tree_order(k):
        option(p["Id"], "　" * (projects.depth(k, p) * 2) + "📂 " + (p.get("Name") or ""), id_ + "_" + p["Id"])
    if not projects.all_projects(k):
        item(m, "还没有项目：先「归纳」里以它为总管新建一个，或在「AI 项目表」里新建", None, id_ + "_none", False)
    return m


# ───────────────────────── 归纳 ─────────────────────────

def gatherable(k, a, candidates):
    """可以归到 a 下面的主体：和它在同一个项目，不是总监、不是项目总管，也不是它的上级（不然会连成圈）。"""
    return [x for x in candidates if projects.link_problem(k, a, x) is None]


def gather_under(view, a, subs, what):
    def run():
        k = view.k
        names = "、".join(x.get("Name") or "" for x in subs[:12]) + (" 等" if len(subs) > 12 else "")
        if not focuses.ask_ok(k, "归纳",
                              f"确定把{what}（{names}，共 {len(subs)} 个）都归到「{a.get('Name')}」下面吗？\n\n"
                              f"归过去以后「{a.get('Name')}」可以把任务派给它们、看它们的会话；它们下面的人跟着一起过去。权限都不变。\n\n改错了可以点「撤销」一次改回来。"):
            return
        view.set_tip(view.focus.reparent(subs, a, f"把{len(subs)} 个{what}归到「{a.get('Name')}」下面"))
    later(view, run)


# ───────────────────────── 转移 ─────────────────────────

def boss_menu(view, menu, a):
    """换上级：这张画布上能当它上级的每一位，加上“没有上级”。"""
    k = view.k
    m = sub(menu, "转移：换上级", "MenuBoss")
    if a.get("ParentId"):
        item(m, "没有上级（直接对我负责）", lambda: view.set_tip(view.focus.change_parent(a, None)), "MenuBoss_none")
    any_ = False
    for b in view.surface.scene.boxes:
        if projects.link_problem(k, b, a) is None:
            item(m, f"让「{b.get('Name')}」当它的上级", lambda b=b: view.set_tip(view.focus.change_parent(a, b)), "MenuBoss_" + b["Id"])
            any_ = True
    if not any_ and not m.actions():
        item(m, "这个团队里没有能当它上级的主体", None, "MenuBoss_empty", False)
    return m


def hand_over_menu(view, menu, a, kids):
    """把它的直接下级（连同它们下面的人）都转给另一位，或者都改成没有上级。"""
    k = view.k
    m = sub(menu, f"转移：把它的 {len(kids)} 个直接下级转给", "MenuHandOver")

    def option(to, text, id_):
        def run():
            movable = [x for x in kids if (projects.inside_led(k, x) is None if to is None else projects.link_problem(k, to, x) is None)]
            names = "、".join(x.get("Name") or "" for x in kids)
            question = (f"确定把「{a.get('Name')}」的直接下级（{names}）都" +
                        ("改成没有上级、直接对你负责吗？" if to is None else
                         f"转给「{to.get('Name')}」吗？\n\n转过去以后「{to.get('Name')}」可以把任务派给它们、看它们的会话。") +
                        (f"\n\n其中 {len(kids) - len(movable)} 个转不了，会留在原地（原因见改完后的说明）。" if len(movable) < len(kids) else "") +
                        "\n\n它们下面的人跟着一起过去，权限都不变。改错了可以点「撤销」一次改回来。")
            if not focuses.ask_ok(k, "转移下级", question):
                return
            view.set_tip(view.focus.reparent(kids, to, f"「{a.get('Name')}」的下级改成没有上级" if to is None
                                             else f"把「{a.get('Name')}」的下级转给「{to.get('Name')}」"))
        item(m, text, lambda: later(view, run), id_)
    option(None, "没有上级（直接对我负责）", "MenuHandOver_none")
    under = org.descendants(k, a)
    team = (view.surface.scene.lead_in(a) or {}).get("Id") or (a.get("ProjectId") or "")
    for b in view.surface.scene.boxes:
        if b is not a and not org.contains(under, b) and (b.get("ProjectId") or "") == team \
                and projects.led_by(k, b) is None:
            option(b, f"「{b.get('Name')}」", "MenuHandOver_" + b["Id"])
    return m


def move_project_menu(view, menu, p):
    """项目总管：把整个项目（连同团队和小项目）放进别的大项目，或者放到最外层。"""
    k = view.k
    m = sub(menu, f"转移：把整个项目「{p.get('Name')}」放进", "MenuMoveProject")
    below = projects.descendants(k, p)

    def option(pid, text, item_id):
        here = (p.get("ParentProjectId") or "") == pid
        item(m, text, lambda: ask_then(view, "挪动项目", focuses.move_project_question(k, p, pid), lambda: projects.move_project(k, p, pid)),
             item_id, not here, "它现在就在这里" if here else None, checked=here)
    option("", "最外层（不放进别的项目）", "MenuMoveProject_top")
    for x in projects.tree_order(k):
        if x is not p and not any(x is y for y in below):
            option(x["Id"], "　" * (projects.depth(k, x) * 2) + "📂 " + (x.get("Name") or ""), "MenuMoveProject_" + x["Id"])
    return m


# ───────────────────────── 删除、新建项目、打开别的栏目 ─────────────────────────

def delete(view, a, with_subs):
    said = view.focus.delete(a, with_subs)
    if said is not None:
        view.set_tip(said)


def new_project(view, parent_id, lead):
    """新建项目（以 lead 为总管时就是“归纳”）：建好以后这几个方框换成新项目的团队。"""
    result = project_dialog.run(view.k, view.window(), parent_id, (lead.get("Name") or "") + "的项目" if lead is not None else "", lead)
    if result is not None:
        view.show_team(result["Id"])
    return result


def show_detail_elsewhere(view, a):
    """这个栏目里没有「AI 明细」：转到另一个放着「AI 明细」的栏目，换成这个团队，在那里选中它。"""
    k = view.k
    target = None
    for s in model.cfg(k)["Sections"]:
        if s is not view.section and any(model.kind_of(w) == "OrgDetail" for w in s.get("Widgets") or []):
            target = s
            break
    if target is None:
        view.set_tip("没有放着「AI 明细」方框的栏目。点右上角「＋ 添加方框」，加一个「AI 明细」，就能在这里改它的设置。")
        return
    there = focuses.get(k, target)
    there.show_team(view.scope if org.Scene(k, view.scope).has(a) else a.get("ProjectId") or "")
    there.select(a if there.scene().has(a) else None)
    k.bus.emit("show-section", target["Id"])
