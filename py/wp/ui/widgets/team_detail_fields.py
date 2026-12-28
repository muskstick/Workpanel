"""
「AI 明细」：把显示的主体的每一项填进框里（和 C# 版 Views/OrgDetailView.Fields.cs 一样）。
正在打字的框（名称、职责、工作目录）不去动它，免得把正在打的字冲掉。
"""
from PySide6 import QtWidgets

from wp.agents import org, projects
from wp.core import model
from wp.ui import theme
from wp.ui.team import access, ui
from wp.ui.widgets import team_summaries as summaries



def _giver(k, a, server):
    """这台服务器的权限是哪位上级 AI 分给它的（还算数的话）；用户亲自设的返回 None。"""
    try:
        from wp.agents import server_tools
        return server_tools.given_by(k, a, server)
    except Exception:
        return None

def _clear(holder):
    lay = holder.layout()
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.hide()
            w.setObjectName("")         # 等着删掉的旧部件：按名字找时不会再找到它
            w.deleteLater()


def _empty(holder, text):
    lab = QtWidgets.QLabel(text)
    lab.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
    holder.layout().addWidget(lab)


def refresh_pick(view):
    """最上面的下拉框：这个团队（画布上画着的）所有主体。"""
    boxes = view.focus.scene().boxes
    items = [(a["Id"], a.get("Name") or "") for a in boxes]
    shown = view.shown
    current = shown["Id"] if shown is not None and any(a is shown for a in boxes) else None
    ui.fill(view.pick, items, current)
    if current is None:
        view.pick.setCurrentIndex(-1)
    view.pick.setEnabled(bool(items))


def refresh(view):
    k = view.k
    was = view.loading
    view.loading = True
    try:
        _refresh(view, k)
    finally:
        view.loading = was


def _refresh(view, k):
    if view.shown_id and view.shown is None:
        view.shown_id = ""
    a = view.shown
    view.detail.setVisible(a is not None)
    view.none_label.setVisible(a is None)
    view.delete_btn.setToolTip("删除它，它的下级交给它的上级。要连同下级一起删，在「AI 团队层级」里右键它。"
                               if a is not None and org.children(k, a) else "")
    refresh_pick(view)
    if a is None:
        return
    if view.name_for != a["Id"]:            # 同一个主体刷新时不动：正在改的名字还要能退回去
        view.name_for = a["Id"]
        view.name_before = a.get("Name") or ""
        view.dir_before = a.get("WorkDir") or ""
    if view.name_box.text() != (a.get("Name") or ""):     # 正在打字时两边本来就一样，不会去动它
        view.name_box.setText(a.get("Name") or "")
    if view.role_box.toPlainText() != (a.get("Role") or ""):
        view.role_box.setPlainText(a.get("Role") or "")
    if view.dir_box.text() != (a.get("WorkDir") or ""):
        view.dir_box.setText(a.get("WorkDir") or "")
    if not view.dir_box.hasFocus():
        view.dir_before = a.get("WorkDir") or ""
    dir_warn = getattr(view, "dir_warn", None)          # 代码刚重新载入、方框还是旧的时没有这一行
    if dir_warn is not None:
        warn, detail = access.setup_warning(k, a)
        dir_warn.setText(detail)
        dir_warn.setVisible(bool(warn))

    ais = [("", "跟随默认 AI")] + [(x["Id"], x.get("Name") or "") for x in model.cfg(k)["Ais"]]
    ui.fill(view.ai_box, ais, a.get("AiId") or "")
    if a.get("AiId") and not any(x[0] == a["AiId"] for x in ais):
        view.ai_box.setCurrentIndex(-1)          # 驱动它的 AI 已经删掉了：空着，等你重新选
    refresh_effort(view)
    refresh_compact(view)

    # 所属项目：总监和项目总管不能在这里挪（总管跟着整个项目走）
    choices = [("", "（不放进任何项目）")] + [(p["Id"], projects.path_name(k, p)) for p in projects.tree_order(k)]
    ui.fill(view.project_box, choices, a.get("ProjectId") or "")
    led = projects.led_by(k, a)
    inside = projects.inside_led(k, a)          # 住在项目里面的总管：上级跟着项目走；住在外面的那种上级照常选
    is_dir = projects.is_director(k, a)
    view.project_box.setEnabled(led is None and not is_dir and bool(projects.all_projects(k)))
    home = projects.of(k, a)
    note = ("它是总监，在最上层，不属于任何项目。" if is_dir else
            f"它是项目「{led.get('Name')}」的总管：要挪就挪整个项目（在「AI 项目表」里改那个项目「放在哪里」，或者右键它选「转移」）。" if inside is not None else
            (f"它在{'项目「' + (home.get('Name') or '') + '」里' if home is not None else '项目外面'}，同时是下面的项目「{led.get('Name')}」的总管"
             "（两张画布上都有它）。要挪它，先让那个项目里的成员当总管。") if led is not None else
            "还没有项目。在「AI 项目表」里点「＋ 新建项目…」就能建一个。" if not projects.all_projects(k) else "")
    view.project_note.setText(note)
    view.project_note.setVisible(bool(note))

    # 上级的候选：不能选自己，也不能选自己的下级（否则会形成循环）；只能选同一个项目里的人。项目总管的上级跟着项目走
    parents = [("", "（没有上级，直接对我负责）")] + [
        (x["Id"], x.get("Name") or "") for x in model.cfg(k)["Agents"]
        if (x.get("Id") and x["Id"] == a.get("ParentId")) or projects.link_problem(k, x, a) is None]
    ui.fill(view.parent_box, parents, a.get("ParentId") or "")
    view.parent_box.setEnabled(inside is None and not is_dir)

    # 完全放开时，文件和命令两项按最高一档显示并锁住；关掉后回到原来选的（存着的值没动过）
    full = bool(a.get("FullLocal"))
    view.code_box.setCurrentIndex(access.files(a))
    view.code_box.setEnabled(not full)
    view.cmd_box.setChecked(access.commands(a))
    view.cmd_box.setEnabled(not full)
    view.cmd_box.text_label.setText("允许它运行命令（已完全放开本机：直接执行，不再问我）" if full else "允许它请求运行命令（每条都要我确认）")
    view.full_local_box.setChecked(full)

    # 额外允许它查看：同一个大项目里、上下级之外的每一位（大项目之间互相隔离）
    _clear(view.grant_list)
    others = [x for x in model.cfg(k)["Agents"] if x is not a and not org.sees_by_rank(k, a, x) and projects.same_team(k, a, x)]
    if not others:
        _empty(view.grant_list, "（同一个大项目里没有别的主体）")
    for other in others:
        op = projects.of(k, other)
        box = QtWidgets.QCheckBox((other.get("Name") or "") + (f"（{op.get('Name')}）" if op is not None else ""))
        box.setObjectName("Grant_" + other["Id"])
        box.setChecked(other["Id"] in (a.get("ExtraViewIds") or []))
        box.clicked.connect(lambda on, other=other: view.grant_view(a, other, bool(on)))
        view.grant_list.layout().addWidget(box)

    # 交流：上下级默认就能直接沟通（写明是谁，不用勾）；下面只列另外要勾的同事
    talk_default = getattr(view, "talk_default", None)
    boss, kids = org.parent(k, a), org.children(k, a)
    if talk_default is not None:
        who = ([f"上级「{boss.get('Name')}」"] if boss is not None else []) + \
              (["直接下级" + "、".join(f"「{x.get('Name')}」" for x in kids)] if kids else [])
        talk_default.setText(("上下级之间默认可以直接沟通，不用勾：" + "，".join(who) + "。" if who else
                              "上下级之间默认可以直接沟通，不用勾。它现在没有上级，也没有下级。") +
                             ("给下级派正式任务（要它交回、再验收）还是用派活。" if kids else ""))
    # 另外允许它直接找的同事：同一个大项目里、上下级之外的每一位（代码刚重新载入、方框还是旧的时没有这一栏）
    talk_list = getattr(view, "talk_list", None)
    hier = ([boss] if boss is not None else []) + kids
    peers = [x for x in model.cfg(k)["Agents"] if x is not a and projects.same_team(k, a, x) and not org.contains(hier, x)] \
        if talk_list is not None else []
    if talk_list is not None:
        _clear(talk_list)
        if not peers:
            _empty(talk_list, "（同一个大项目里，上下级之外没有别的主体）")
    for other in peers:
        op = projects.of(k, other)
        box = QtWidgets.QCheckBox((other.get("Name") or "") + (f"（{op.get('Name')}）" if op is not None else ""))
        box.setObjectName("Talk_" + other["Id"])
        box.setChecked(other["Id"] in (a.get("TalkIds") or []))
        box.clicked.connect(lambda on, other=other: view.grant_talk(a, other, bool(on)))
        talk_list.layout().addWidget(box)

    # MCP 服务
    _clear(view.mcp_list)
    mcps = model.cfg(k)["McpServers"]
    if not mcps:
        _empty(view.mcp_list, "（还没有添加任何 MCP 服务）")
    for server in mcps:
        box = QtWidgets.QCheckBox((server.get("Name") or "") + ("" if server.get("Enabled", True) else "（已停用）") +
                                  ("" if server.get("AutoApprove") else " · 每次调用都会问你"))
        box.setObjectName("Mcp_" + server["Id"])
        box.setChecked(server["Id"] in (a.get("McpServerIds") or []))
        summary = server.get("Url") if server.get("Transport") == "http" else (
            (server.get("Command") or "") + " " + " ".join(server.get("Args") or [])).strip()
        box.setToolTip(summary or "")
        box.clicked.connect(lambda on, server=server: view.grant_mcp(a, server, bool(on)))
        view.mcp_list.layout().addWidget(box)

    # 分配给它的服务器：每台一个下拉框，选它能做到哪一步
    _clear(view.server_list)
    servers = model.cfg(k)["Servers"]
    if not servers:
        _empty(view.server_list, "（还没有添加服务器）")
    for row, server in enumerate(servers):
        summary = f"{server.get('User') or ''}@{server.get('Host') or ''}" + ("" if int(server.get("Port") or 22) == 22 else f":{server.get('Port')}")
        giver = _giver(k, a, server)
        name = QtWidgets.QLabel((server.get("Name") or "") + (f"　（上级「{giver.get('Name')}」分的）" if giver is not None else ""))
        name.setToolTip(summary + (f"\n这一档是上级「{giver.get('Name')}」分给它的；你在这里改了，就变成你亲自设的。" if giver is not None else ""))
        box = ui.combo("SrvGrant" + str(row), summary)
        box.setAccessibleName(server.get("Name") or "")
        box.addItems(summaries.SERVER_CHOICES)
        box.setCurrentIndex(summaries.FULL_LEVEL if access.unconfirmed(a, server) else access.access_of(a, server))
        box.currentIndexChanged.connect(lambda _i, server=server, box=box: view.server_level_changed(a, server, box))
        view.server_list.layout().addWidget(name)
        view.server_list.layout().addWidget(box)

    view.panel_box.setChecked(bool(a.get("PanelAccess")))
    view.create_sub_box.setChecked(bool(a.get("CanCreateSubordinates")))
    box = getattr(view, "assign_servers_box", None)        # 代码刚重新载入、方框还是旧的时没有这一栏
    if box is not None:
        box.setChecked(bool(a.get("CanAssignServers")))
    refresh_summaries(view)


def refresh_effort(view):
    """「思考程度」那一栏：列出驱动它的模型有的档位；AI 接入里固定了、模型没有档位时说明原因。"""
    box = getattr(view, "effort_box", None)         # 代码刚重新载入、方框还是旧的时没有这一栏
    a = view.shown
    if box is None or a is None:
        return
    from wp.connect import effort
    k = view.k
    ai = model.find_ai(k, a.get("AiId"))
    levels = effort.rule(ai).levels if ai is not None else ()
    fixed = effort.fixed(ai) if ai is not None else ""
    usable = bool(levels) and not fixed
    for w in (view.effort_label, box):
        w.setVisible(usable)
    if usable:
        ui.fill(box, [("", "不另外定（用模型的默认）")] + [(v, f"{model.effort_label(v)}（{v}）") for v in levels], effort.own(ai, a))
        view.effort_note.setText("上级派活时给某一件事定了档位的，那件事照上级的来。它自己调了，这里会跟着变；你随时可以改回去。")
    else:
        view.effort_note.setText("" if ai is None else
                                 f"思考程度：「{(ai.get('Name') or '')}」在「设置 → AI 接入」里固定成了「{model.effort_label(fixed)}」，这里改不了，"
                                 "它自己和上级也调不了。想让它们来定，就把那里改成「不固定」。" if fixed else
                                 "思考程度：" + (effort.rule(ai).why or "这个 AI 没有档位。"))
    view.effort_note.setVisible(ai is not None)


def refresh_compact(view):
    """「什么时候压缩上下文」那一栏：只有 Claude Code、Codex 驱动的主体有（别的每次只带最近几轮和摘要）。"""
    box = getattr(view, "compact_box", None)         # 代码刚重新载入、方框还是旧的时没有这一栏
    a = view.shown
    if box is None or a is None:
        return
    from wp.agents import context
    ai = model.find_ai(view.k, a.get("AiId"))
    usable = context.supports_compact(ai)
    for w in (view.compact_label, box, view.compact_note):
        w.setVisible(usable)
    if not usable:
        return
    base = context.ai_compact(ai)
    never = ("不主动压缩，等模型说太长了才压（一轮长了最费）" if context.direct(ai) else "快到模型上限才压缩（会话长了最费）")
    items = ([("", f"不另外定（按「AI 接入」里的：{context.compact_text(base, ai)}）")]
             + [(str(n), context.compact_text(n, ai)) for n in context.choices(ai)] + [("0", never)])
    mine = a.get("CompactAt")
    if isinstance(mine, int) and not any(x[0] == str(mine) for x in items):
        items.insert(-1, (str(mine), context.compact_text(mine, ai)))
    ui.fill(box, items, str(mine) if isinstance(mine, int) else "")
    how = ("工作台把这一轮前面的工具往来整理成工作摘要，原文不再发送，最近一步原样留着。" if context.direct(ai)
           else "它自己把前面的内容压缩成摘要接着干。")
    view.compact_note.setText("它一轮里每用一次工具，都要把整段上下文再发一遍：压得早省额度，压得晚前后细节记得清。超过了就" + how
                              + "它自己也可以调（调了这里会跟着变），上级派活时也可以给某一件事另定；你随时可以改回去。")


def refresh_summaries(view):
    """只刷新说明文字（打字的时候用：工作目录、名字一变，几段说明跟着变）。"""
    k = view.k
    a = view.shown
    if a is None:
        return
    write_auto, dir_label = summaries.code_labels(k, a)
    view.code_box.setItemText(3, write_auto)
    view.dir_label.setText(dir_label)
    view.code_summary.setText(summaries.code_summary(k, a))
    view.view_summary.setText(summaries.view_summary(k, a))
    text = summaries.team_summary(k, a)
    view.team_summary.setText(text)
    view.team_summary.setVisible(bool(text))
    text = summaries.server_summary(k, a)
    view.server_summary.setText(text)
    view.server_summary.setVisible(bool(text))
    text = summaries.full_local_server_note(k, a)
    view.full_local_server_note.setText(text)
    view.full_local_server_note.setVisible(bool(text))
    view.panel_summary.setText(summaries.panel_summary(k, a))
