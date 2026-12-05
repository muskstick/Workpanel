"""
项目：每个项目是一个独立的 AI 团队（一位总管 + 成员），项目里还能放小项目（和 C# 版 Agents/Projects.cs 差不多）。
「AI 项目表」里全是普通项目，都能新建、改名、挪动、删除；没有特殊的「最上层的团队」（旧设置由 upgrade_top 变成普通项目），
也不再能选总监（旧设置里的总监变成那个项目的总管）。没放进任何项目的主体（ProjectId 为空）不算一个团队。

这里的每个改动都只由用户在界面上发起：AI 的工具（文件 / 命令 / 团队 / 面板工具）一律碰不到项目、成员和上下级。
规矩（每个改动都守住）：
· 成员只属于一个项目；项目里的上下级只连同一个项目的人；
· 总管一般住在自己的项目里，上级跟着项目走：大项目的总管；最外层的项目直接对用户负责（旧设置里还留着总监时由总监管）；
· 用户让项目所在那一层的某个主体「接管」了项目时（项目记着 LeadOutside），总管住在外面那一层：它是那一层的普通成员，
  上级照常在那一层里选，同时是这个项目的总管——两张画布上都有它，项目的成员可以直接归它管（见 outside_lead、boss_ok）；
· 项目套项目不能套成圈；总监不属于任何项目，也不当哪个项目的总管。
放进项目、当上总管都不会多给任何权限。

不行的时候抛出 ValueError（带 refused=True），消息就是给用户看的原因，见 refuse() / attempt()。
改完：记操作记录、存盘、发 "projects-changed" 和 "agents-changed"。
"""
import shutil

from wp.agents import org
from wp.core import model, store


# ───────────────────────── 不行的时候 ─────────────────────────

def refuse(text):
    """改不了：抛出一个给用户看原因的错误。"""
    e = ValueError(text)
    e.refused = True
    raise e


def attempt(apply, prefix="没有改："):
    """执行一个结构改动，返回给用户看的一句话；改不了时返回“没有改：原因”。别的错误照常抛出。"""
    try:
        return apply()
    except ValueError as e:
        if not getattr(e, "refused", False):
            raise
        return prefix + str(e)


# ───────────────────────── 查找 ─────────────────────────

def _c(k):
    return model.cfg(k)


def all_projects(k):
    return _c(k)["Projects"]


def _id(x):
    return (x or {}).get("Id") or ""


def find(k, id_):
    return model.find_project(k, id_)


def of(k, a):
    return find(k, (a or {}).get("ProjectId"))


def led_by(k, a):
    if a is None or not _id(a):
        return None
    for p in all_projects(k):
        if p.get("LeadId") == a["Id"]:
            return p
    return None


def lead(k, p):
    return org.find(k, p.get("LeadId")) if p else None


def director(k):
    return org.find(k, _c(k).get("DirectorId"))


def is_director(k, a) -> bool:
    d = _c(k).get("DirectorId") or ""
    return a is not None and d != "" and _id(a) == d


def parent(k, p):
    return find(k, p.get("ParentProjectId")) if p else None


def children(k, p):
    """直接放在 p 里的小项目；p 为 None 时是最上层的项目。"""
    pid = _id(p) if p else ""
    return [x for x in all_projects(k) if (x.get("ParentProjectId") or "") == pid and x is not p]


def descendants(k, p):
    result, seen = [], set()
    queue = list(children(k, p))
    limit = len(all_projects(k))
    while queue and len(result) <= limit:
        nxt = queue.pop(0)
        if nxt is p or id(nxt) in seen:
            continue
        seen.add(id(nxt))
        result.append(nxt)
        queue.extend(children(k, nxt))
    return result


def depth(k, p) -> int:
    """从最上层往下数，p 在第几层（最上层的项目是 0）。"""
    n, seen = 0, set()
    up = parent(k, p)
    while up is not None and id(up) not in seen and n < 50:
        seen.add(id(up))
        n += 1
        up = parent(k, up)
    return n


def path_name(k, p) -> str:
    """“大项目 › 小项目”这样的全名。"""
    if p is None:
        return "最外层"
    names, seen = [p.get("Name") or ""], {id(p)}
    up = parent(k, p)
    while up is not None and id(up) not in seen and len(names) < 50:
        seen.add(id(up))
        names.insert(0, up.get("Name") or "")
        up = parent(k, up)
    return " › ".join(names)


def tree_order(k):
    """所有项目，大项目在前、小项目紧跟在它后面（给下拉框用）。"""
    out, seen = [], set()

    def walk(p):
        if id(p) in seen:
            return
        seen.add(id(p))
        out.append(p)
        for c in children(k, p):
            walk(c)
    for top in children(k, None):
        walk(top)
    for p in all_projects(k):           # 数据里万一有圈：照样列出来
        if id(p) not in seen:
            seen.add(id(p))
            out.append(p)
    return out


def outside_lead(k, p):
    """
    项目 p 的总管住在 p 外面、p 所在的那一层（大项目里，或者项目外面）：用户让它「接管」了 p（p 记着 LeadOutside）。
    它是那一层的普通成员（上级照常在那一层里选），同时是 p 的总管：两张画布上都有它，p 的成员归它管。不是这样时为 None。
    """
    if not (p or {}).get("LeadOutside"):
        return None
    ld = lead(k, p)
    if ld is None or (ld.get("ProjectId") or "") != (p.get("ParentProjectId") or ""):
        return None
    return ld


def inside_led(k, a):
    """a 是某个项目的总管、而且就在那个项目里面（它的上级跟着项目走）：返回那个项目；否则 None。"""
    p = led_by(k, a)
    return p if p is not None and (a.get("ProjectId") or "") == p["Id"] else None


def boss_ok(k, boss, a) -> bool:
    """boss 能不能当 a 的上级（只看项目这一条）：同一个项目里的人，或者 a 所在项目的总管（可能住在项目外面）。"""
    if (boss.get("ProjectId") or "") == (a.get("ProjectId") or ""):
        return True
    return org.same(boss, lead(k, of(k, a)))


def root_of(k, a):
    """a 所在的大项目（最外层的那个项目，a 在它下面的小项目里也算）；不在任何项目里为 None。"""
    p, hops = of(k, a), 0
    while p is not None and p.get("ParentProjectId") and hops < 100:
        up = parent(k, p)
        if up is None:
            break
        p, hops = up, hops + 1
    return p


def same_team(k, a, b) -> bool:
    """
    a 和 b 在同一个大项目里（包括它下面的小项目），或者都不在任何项目里。大项目之间互相隔离：
    只有这样才能额外授权查看对方的会话、直接找对方商量。
    """
    ra, rb = root_of(k, a), root_of(k, b)
    return (ra is None and rb is None) or (ra is not None and rb is not None and ra.get("Id") == rb.get("Id"))


def prune_grants(k) -> int:
    """去掉跨大项目的额外授权（查看会话 ExtraViewIds、找同事商量 TalkIds）。读设置时、项目结构改完都走一遍。返回去掉了几条。"""
    removed = 0
    for a in _c(k).get("Agents") or []:
        for key in ("ExtraViewIds", "TalkIds"):
            ids = a.get(key)
            if not isinstance(ids, list) or not ids:
                continue
            keep = []
            for x in ids:
                other = org.find(k, x)
                if other is None or same_team(k, a, other):     # 找不到的编号留着不管（删主体时已经清过）
                    keep.append(x)
            if len(keep) != len(ids):
                removed += len(ids) - len(keep)
                a[key] = keep
    return removed


def outer_boss(k, p):
    """项目里面的总管的上级应该是谁：大项目的总管；最上层的项目由总监管（没有总监就是 None，直接对用户负责）。"""
    up = parent(k, p)
    return lead(k, up) if up is not None else director(k)


def head_of(k, scope):
    """scope（"" = 最上层）这一层的“头”：项目的总管，最上层是总监。"""
    return director(k) if not scope else lead(k, find(k, scope))


def label(k, a) -> str:
    if is_director(k, a):
        return "总监"
    p = led_by(k, a)
    q = of(k, a)
    if p is not None and p is not q:        # 住在项目外面的总管：它也是所在那一层的成员
        return f"项目「{p.get('Name')}」的总管" + (f"，也是项目「{q.get('Name')}」的成员" if q is not None else "")
    if p is not None:
        return f"项目「{p.get('Name')}」的总管"
    return f"项目「{q.get('Name')}」的成员" if q is not None else ""


# ───────────────────────── 上下级能不能这样连 ─────────────────────────

def link_problem(k, boss, sub):
    """用户想让 boss 当 sub 的上级：可以返回 None，不行返回原因。画布连线、「上级」下拉框、撤销都走这里。"""
    if org.same(boss, sub):
        return "不能当自己的上级"
    if sub.get("ParentId") and sub.get("ParentId") == _id(boss):
        return f"「{boss.get('Name')}」本来就是「{sub.get('Name')}」的上级"
    if org.contains(org.descendants(k, sub), boss):
        return f"「{boss.get('Name')}」在「{sub.get('Name')}」下面，这样会连成一个圈"
    if is_director(k, sub):
        return f"「{sub.get('Name')}」是总监，在最上面，没有上级"
    led = inside_led(k, sub)
    if led is not None:
        return (f"「{sub.get('Name')}」是项目「{led.get('Name')}」的总管，它的上级跟着项目走"
                "（要让别人管这个项目：从那个主体的圆点拖到项目的方框上，选「接管」）")
    if not boss_ok(k, boss, sub):
        return f"「{boss.get('Name')}」和「{sub.get('Name')}」不在同一个项目里"
    return None


def clean_name(name) -> str:
    return (name or "").strip().strip("「」\"'")


def name_problem(k, a, name):
    """主体改名能不能用这个名字：空的、太长、和别的主体重名都不行（派活、看会话都按名字找人）。"""
    clean = clean_name(name)
    if not clean:
        return "名称不能为空"
    if len(clean) > 40:
        return "名称太长了，请控制在 40 个字以内"
    low = clean.lower()
    for x in _c(k)["Agents"]:
        if a is not None and x is a:
            continue
        if (x.get("Name") or "").strip().lower() == low or x.get("Id") == clean:
            return f"已经有一个叫「{x.get('Name')}」的主体了（派活和查看会话都按名字找人，不能重名）"
    return None


def _busy_in(k, agents):
    for a in agents:
        if a is not None and model.is_busy(k, _id(a)):
            return f"「{a.get('Name')}」正在处理任务，等它做完再改"
    return None


# ───────────────────────── 读进来时整理一遍 ─────────────────────────

def repair(k):
    """
    读设置文件时调用（store.ensure）：只清掉指向不存在的东西的编号，不弹任何框，也不存盘。
    上下级（ParentId）一律不动：改了就等于让别的主体能派活给它、看它的会话。不合规矩的地方列在「AI 项目表」里，由用户处理。
    （以前版本留下的项目栏目由 store.ensure 去掉。）
    """
    c = _c(k)
    if not isinstance(c.get("Projects"), list):
        c["Projects"] = []
    c["Projects"] = [p for p in c["Projects"] if isinstance(p, dict) and p.get("Id")]
    if c.get("DirectorId") is None:
        c["DirectorId"] = ""
    for p in all_projects(k):
        for key in ("Name", "Folder", "LeadId", "ParentProjectId"):
            if p.get(key) is None:
                p[key] = ""
        p.setdefault("X", 0.0)
        p.setdefault("Y", 0.0)
        p["LeadOutside"] = bool(p.get("LeadOutside"))
    for p in all_projects(k):
        if p["ParentProjectId"] and (p["ParentProjectId"] == p["Id"] or find(k, p["ParentProjectId"]) is None):
            p["ParentProjectId"] = ""
        if p["LeadId"] and org.find(k, p["LeadId"]) is None:
            p["LeadId"] = ""
        # 之前一版的“负责人”（OwnerId）：负责人还在大项目那一层、又不是别的项目的总管，就改成住在外面的总管
        # （原来的总管本来就归它管，现在变成普通成员）；不然就去掉。上下级都不动。
        oid = p.pop("OwnerId", "") or ""
        o = org.find(k, oid) if oid else None
        if (o is not None and (o.get("ProjectId") or "") == (p["ParentProjectId"] or "") and led_by(k, o) is None
                and not is_director(k, o)):
            was = lead(k, p)
            p["LeadId"], p["LeadOutside"] = o["Id"], True
            if was is not None and (was.get("ProjectId") or "") == p["Id"]:
                # 在项目自己的画布上，它站到原来总管的位置，原来的总管往下挪一行（只是位置）
                p["LeadX"], p["LeadY"] = float(was.get("X") or org.MARGIN), float(was.get("Y") or org.MARGIN)
                was["Y"] = float(was.get("Y") or 0) + 130.0
    # 项目套成了圈：圈上的一个改成放在最上层
    for p in all_projects(k):
        seen = {id(p)}
        up = parent(k, p)
        while up is not None:
            if id(up) in seen:
                p["ParentProjectId"] = ""
                break
            seen.add(id(up))
            up = parent(k, up)
    # 一位主体只当一个项目的总管；总管属于自己的项目
    leads = set()
    for p in all_projects(k):
        if not p["LeadId"]:
            continue
        if p["LeadId"] in leads:
            p["LeadId"] = ""
            continue
        leads.add(p["LeadId"])
        ld = lead(k, p)
        # 总管属于自己的项目；用户让它「接管」的（LeadOutside）可以住在项目所在的那一层
        if ld is not None and not (p["LeadOutside"] and (ld.get("ProjectId") or "") == (p["ParentProjectId"] or "")):
            ld["ProjectId"] = p["Id"]
        if ld is None or (ld.get("ProjectId") or "") == p["Id"]:
            p["LeadOutside"] = False
    for a in c["Agents"]:
        if a.get("ProjectId") and find(k, a["ProjectId"]) is None:
            a["ProjectId"] = ""
    d = director(k)
    if c["DirectorId"] and (d is None or d.get("ProjectId") or led_by(k, d) is not None):
        c["DirectorId"] = ""
    # 大项目之间互相隔离：以前留下的跨大项目的额外授权（查看会话、找同事商量）去掉
    prune_grants(k)


def problems(k):
    """不合规矩、但读进来时没有自动改的地方（给用户看）。"""
    out = []
    agents = _c(k)["Agents"]
    for a in agents:
        boss = org.parent(k, a)
        led = inside_led(k, a)
        if led is not None:
            want = outer_boss(k, led)
            if not (boss is want or org.same(boss, want)):
                want_text = "空的（直接对你负责）" if want is None else f"「{want.get('Name')}」"
                now_text = "空的" if boss is None else f"「{boss.get('Name')}」"
                out.append(f"「{a.get('Name')}」是项目「{led.get('Name')}」的总管，它的上级应该是{want_text}，现在是{now_text}。")
        elif boss is not None and not boss_ok(k, boss, a):
            out.append(f"「{a.get('Name')}」和它的上级「{boss.get('Name')}」不在同一个项目里。")
    d = director(k)
    if d is not None and org.parent(k, d) is not None:
        out.append(f"总监「{d.get('Name')}」有上级「{org.parent(k, d).get('Name')}」。")
    groups = {}
    for a in agents:
        groups.setdefault((a.get("Name") or "").strip().lower(), []).append(a)
    for g in groups.values():
        if len(g) > 1:
            out.append(f"有 {len(g)} 个主体都叫「{g[0].get('Name')}」：派活和查看会话时会认错人，请改成不同的名字。")
    return out


# ───────────────────────── 结构改动（只从界面上调用） ─────────────────────────

def _done(k, who, what):
    """改好了：记下来、让「撤销」作废、存盘、通知各个方框。挪到别的大项目以后，跨大项目的额外授权一并去掉。"""
    prune_grants(k)
    store.audit(k, who, what, "已生效")
    org.structure_changed(k)
    store.save(k)
    k.bus.emit("projects-changed")
    k.bus.emit("agents-changed")


def _keep_copy(k):
    """第一次有项目之前，把设置文件原样留一份：万一换回不认识项目的旧版本，项目的信息还找得回来。"""
    try:
        path = store.config_path()
        target = store.data_dir() / "config.before-projects.json"
        if not all_projects(k) and path.exists() and not target.exists():
            shutil.copyfile(path, target)
    except OSError:
        pass


def lead_candidates(k, scope):
    """scope 里可以当新项目总管的主体：这一层的主体，不是总监、不是别的项目的总管。"""
    scope = scope or ""
    return [a for a in _c(k)["Agents"]
            if (a.get("ProjectId") or "") == scope and not is_director(k, a) and led_by(k, a) is None]


def default_work_dir(k, p, ai_id) -> str:
    """
    在项目里新建主体时，工作目录默认填什么：项目文件夹（p 为 None，也就是不放进任何项目时，不填）。
    外部智能体（ACP）除外——它的工作目录就是它开工的地方，不看文件权限，填上就等于给了它，所以留空，由用户自己决定。
    """
    folder = (p.get("Folder") or "") if p is not None else ""
    if not folder:
        return ""
    ai = model.find_ai(k, ai_id)
    if model.is_external(ai) and not model.is_claude_code(ai):
        return ""
    return folder


# ───────────────────────── 没放进项目的主体；旧的「最上层的团队」变成普通项目 ─────────────────────────
# 2026-12-04 用户要的：「AI 项目表」里全是普通的项目，都能新建、改名、挪动、删除——包括以前那个特殊的「最上层的团队」。
# 没放进任何项目的主体（ProjectId 为空）不算一个团队：项目表里只在真有这种主体时多一行「没放进项目的主体」。

TOP_DEFAULT = "最上层的团队"
LOOSE_NAME = "没放进项目的主体"


def loose(k):
    """没放进任何项目的主体。"""
    return [a for a in _c(k)["Agents"] if not a.get("ProjectId")]


def upgrade_top(k) -> bool:
    """
    把以前特殊的「最上层的团队」变成一个普通项目（每份设置只做一次，记在 TopIsProject）。改了返回 True（调用方负责存盘）。
    · 有项目时才做：没放进项目的主体都放进新项目（名字、文件夹沿用以前给最上层起的，默认「最上层的团队」），
      原来最外层的项目都挪进它里面——项目表看起来和以前一样，只是这一行成了能改名、挪动、删除的普通项目；
    · 原来的总监当它的总管，没有总监就先不设总管。所有主体的上级都不变：不多给、也不少给任何权限；
    · 空白的工作台（没有项目）只清掉旧的设置项。改之前把设置文件原样留一份 config.before-top-project.json。
    """
    c = _c(k)
    if c.get("TopIsProject"):
        return False
    c["TopIsProject"] = True
    name = clean_name(c.pop("TopTeamName", "") or "") or TOP_DEFAULT
    folder = (c.pop("TopFolder", "") or "").strip()
    tx, ty = c.pop("TopX", None), c.pop("TopY", None)
    d = director(k)
    members = loose(k)
    if not all_projects(k) or not members:
        if not all_projects(k):
            c["DirectorId"] = ""            # 没有项目时总监谁也不管，去掉不影响任何人
        return True
    try:
        path, target = store.config_path(), store.data_dir() / "config.before-top-project.json"
        if path.exists() and not target.exists():
            shutil.copyfile(path, target)
    except OSError:
        pass
    tops = children(k, None)
    p = model.new_project(name)
    p["Folder"] = folder
    p["LeadId"] = _id(d)
    p["X"], p["Y"] = (float(tx), float(ty)) if tx is not None and ty is not None else (float(org.MARGIN), float(org.MARGIN))
    for a in members:
        a["ProjectId"] = p["Id"]
    for q in tops:
        q["ParentProjectId"] = p["Id"]
    c["DirectorId"] = ""
    all_projects(k).insert(0, p)
    store.audit(k, d, f"「{name}」变成了一个普通项目：{len(members)} 个主体放进去，原来最外层的 {len(tops)} 个项目挪进它里面" +
                (f"，原来的总监「{d.get('Name')}」当它的总管" if d is not None else "") + "；所有主体的上级都没变", "已生效")
    return True


def new_request(name="", folder="", parent_id="", lead_agent=None, new_lead_name="", bring_subs=True) -> dict:
    """新建项目时用户在对话框里填的东西（C# 的 ProjectRequest）。Lead：选一位已有的主体当总管；None = 新建一位，名字是 NewLeadName。"""
    return {"Name": name, "Folder": folder, "ParentProjectId": parent_id or "", "Lead": lead_agent,
            "NewLeadName": new_lead_name, "BringSubs": bring_subs}


def create(k, request):
    """建一个项目（只在「AI 团队」里，不加左边栏的栏目）。不行时抛出 refused 的 ValueError。"""
    r = request
    name = (r.get("Name") or "").strip()
    if not name:
        refuse("请给项目起个名字。")
    if len(name) > 40:
        refuse("项目名字太长了，请控制在 40 个字以内。")
    parent_scope = r.get("ParentProjectId") or ""
    if parent_scope and find(k, parent_scope) is None:
        refuse("选的大项目已经不在了。")

    agents = _c(k)["Agents"]
    the_lead = r.get("Lead")
    bring = []
    if the_lead is not None:
        if not org.exists(k, the_lead):
            refuse("选的总管已经删掉了。")
        if not any(x is the_lead for x in lead_candidates(k, parent_scope)):
            refuse(f"「{the_lead.get('Name')}」不能当这个项目的总管：它要和项目在同一层，而且不是总监、也不是别的项目的总管。")
        if r.get("BringSubs", True):
            bring = [d for d in org.descendants(k, the_lead)
                     if (d.get("ProjectId") or "") == parent_scope and led_by(k, d) is None and not is_director(k, d)]
            stuck = [d for d in org.descendants(k, the_lead) if (d.get("ProjectId") or "") == parent_scope and led_by(k, d) is not None]
            if stuck:
                refuse(f"「{the_lead.get('Name')}」下面的「{stuck[0].get('Name')}」是项目「{led_by(k, stuck[0]).get('Name')}」的总管，"
                       "带不进新项目：先处理那个项目，或者选“不带下级”。")
        busy = _busy_in(k, [the_lead] + bring + org.children(k, the_lead))
        if busy:
            refuse(busy + "。")
    else:
        problem = name_problem(k, None, r.get("NewLeadName"))
        if problem:
            refuse("总管的名字不行：" + problem + "。")

    _keep_copy(k)
    parent_scene = org.Scene(k, parent_scope)
    p = model.new_project(name)
    p["Folder"] = (r.get("Folder") or "").strip()
    p["ParentProjectId"] = parent_scope
    all_projects(k).append(p)
    outer = outer_boss(k, p)
    if the_lead is not None:
        # 它在上一层画布上的位置，留给代表这个项目的方框；在项目自己的画布上，它和带进来的下级整体挪到左上角，相对位置不变
        p["X"], p["Y"] = parent_scene.x(the_lead), parent_scene.y(the_lead)
        group = bring + [the_lead]
        dx = org.MARGIN - min(float(a.get("X") or 0) for a in group)
        dy = org.MARGIN - min(float(a.get("Y") or 0) for a in group)
        if not r.get("BringSubs", True):
            for kid in org.children(k, the_lead):       # 留在原地的下级交给它原来的上级
                if (kid.get("ProjectId") or "") == parent_scope:
                    kid["ParentId"] = the_lead.get("ParentId") or ""
        for a in group:
            a["ProjectId"] = p["Id"]
            a["X"] = max(0.0, float(a.get("X") or 0) + dx)
            a["Y"] = max(0.0, float(a.get("Y") or 0) + dy)
        the_lead["ParentId"] = _id(outer)
        # 原来就压在一起的，挪到旁边空地
        placed = org.Scene(k, p["Id"])
        for a in bring:
            if not org.is_free(placed, a["X"], a["Y"], a):
                a["X"], a["Y"] = org.free_spot(placed, a["X"], a["Y"], a)
    else:
        the_lead = model.new_agent(
            (r.get("NewLeadName") or "").strip(), ProjectId=p["Id"], X=org.MARGIN, Y=org.MARGIN,
            Role=f"负责项目「{name}」：理解交下来的任务，拆开交给下级去做；下级汇报后认真检查，合格就验收通过，不合格就打回并写清楚哪里不行，直到都做好了再向上汇报。",
            ParentId=_id(outer), WorkDir=default_work_dir(k, p, None))
        if the_lead["WorkDir"]:
            the_lead["WorkDirFromProject"] = True
        if outer is not None and parent_scene.has(outer):
            p["X"], p["Y"] = org.spot_for_new_child(parent_scene, outer)
        else:
            p["X"], p["Y"] = org.free_spot(parent_scene, org.MARGIN, org.MARGIN)
        agents.append(the_lead)
    p["LeadId"] = the_lead["Id"]
    _done(k, the_lead, f"用户新建了项目「{path_name(k, p)}」，由它当总管" + (f"，带进来 {len(bring)} 个下级" if bring else ""))
    return p


def move_agent(k, a, target_scope, with_subs=True) -> str:
    """
    把一个主体挪到另一个项目（"" = 最上层）。挪过去以后它的上级是那个项目的总管（最上层就没有上级）。
    with_subs：它下面的人一起挪（默认）；False = 只挪它自己，它的直接下级留在原地，改归它原来的上级管。
    返回给用户看的一句话。不行时抛出 refused 的 ValueError。
    """
    target_scope = target_scope or ""
    name = a.get("Name")
    if is_director(k, a):
        refuse(f"「{name}」是总监，不属于任何项目。")
    led = led_by(k, a)
    if led is not None:
        refuse(f"「{name}」是项目「{led.get('Name')}」的总管，要挪就挪整个项目（在项目设置里改它属于哪个大项目）。"
               if inside_led(k, a) is not None else
               f"「{name}」是小项目「{led.get('Name')}」的总管，挪走了那个项目就没人管了：先让项目里的某个成员当总管，再挪它。")
    if (a.get("ProjectId") or "") == target_scope:
        refuse("它本来就在这里。")
    target = find(k, target_scope)
    if target_scope and target is None:
        refuse("那个项目已经不在了。")
    group = [a]
    left = [] if with_subs else org.children(k, a)       # 只挪它自己时，留在原地的直接下级
    mine = a.get("ProjectId") or ""
    if with_subs:
        for d in org.descendants(k, a):
            dl = led_by(k, d)
            if dl is not None:
                refuse(f"「{name}」下面的「{d.get('Name')}」是项目「{dl.get('Name')}」的总管，不能一起挪：先处理那个项目。")
            if (d.get("ProjectId") or "") != mine or is_director(k, d):
                refuse(f"「{name}」下面的「{d.get('Name')}」不在同一个项目里，先把上下级理顺再挪。")
            group.append(d)
    else:
        for kid in left:
            if (kid.get("ProjectId") or "") != mine or led_by(k, kid) is not None:
                refuse(f"「{name}」下面的「{kid.get('Name')}」不在同一个项目里，先把上下级理顺再挪。")
    busy = _busy_in(k, group + left)
    if busy:
        refuse(busy + "。")

    boss = lead(k, target) if target is not None else None
    scene = org.Scene(k, target_scope)
    if boss is not None and scene.has(boss):
        x, y = org.spot_for_new_child(scene, boss)
    else:
        x, y = org.free_spot(scene, org.MARGIN, org.MARGIN)
    dx = x - float(a.get("X") or 0)
    dy = y - float(a.get("Y") or 0)
    src = of(k, a)
    for kid in left:            # 留在原地的下级交给它原来的上级（同一个项目里的人，或者没有上级）
        kid["ParentId"] = a.get("ParentId") or ""
    for m in group:
        m["ProjectId"] = target_scope
        m["X"] = max(0.0, float(m.get("X") or 0) + dx)
        m["Y"] = max(0.0, float(m.get("Y") or 0) + dy)
    a["ParentId"] = _id(boss)
    placed = org.Scene(k, target_scope)
    for m in group[1:]:
        if not org.is_free(placed, m["X"], m["Y"], m):
            m["X"], m["Y"] = org.free_spot(placed, m["X"], m["Y"], m)
    where_from = "项目外面" if src is None else f"项目「{src.get('Name')}」"
    where_to = "项目外面" if target is None else f"项目「{target.get('Name')}」"
    _done(k, a, f"用户把它从{where_from}挪到了{where_to}" +
          (f"，下面的 {len(group) - 1} 个主体一起挪了过去" if len(group) > 1 else "") +
          (f"，它原来的 {len(left)} 个直接下级留在原地" if left else ""))
    old_boss = org.find(k, left[0].get("ParentId")) if left else None
    return (f"已把「{name}」" + (f"和它下面的 {len(group) - 1} 个主体" if len(group) > 1 else "") + f"挪到{where_to}。" +
            (f"它原来的下级（{'、'.join(x.get('Name') or '' for x in left)}）留在原地，改归{'你直接管' if old_boss is None else '「' + (old_boss.get('Name') or '') + '」管'}。" if left else "") +
            (f"它的上级现在是总管「{boss.get('Name')}」：总管可以派活给它、看它的会话。" if boss is not None else "它现在没有上级，直接对你负责。") +
            "权限都没有变。")


def move_project(k, p, new_parent_id) -> str:
    """把项目 p（连同它的团队和小项目）放进另一个大项目（"" = 最上层）。返回给用户看的一句话。"""
    new_parent_id = new_parent_id or ""
    if (p.get("ParentProjectId") or "") == new_parent_id:
        refuse("它本来就在这里。")
    new_parent = find(k, new_parent_id)
    if new_parent_id and new_parent is None:
        refuse("那个大项目已经不在了。")
    if new_parent is p or any(x is new_parent for x in descendants(k, p)):
        refuse("不能把项目放进它自己或它下面的小项目里，那样会套成一个圈。")
    out = outside_lead(k, p)
    if out is not None:
        refuse(f"它的总管「{out.get('Name')}」住在项目外面那一层，跟不过去：先让项目里的某个成员当总管，再挪这个项目。")
    the_lead = lead(k, p)
    busy = _busy_in(k, [the_lead])
    if busy:
        refuse(busy + "。")

    old_parent = p.get("ParentProjectId") or ""
    p["ParentProjectId"] = new_parent_id
    outer = outer_boss(k, p)
    if the_lead is not None and not org.set_parent(k, the_lead, outer):
        p["ParentProjectId"] = old_parent
        refuse("这样会让上下级连成一个圈，没有挪。")
    scene = org.Scene(k, new_parent_id)
    if the_lead is not None:
        if outer is not None and scene.has(outer):
            p["X"], p["Y"] = org.spot_for_new_child(scene, outer, the_lead)
        else:
            p["X"], p["Y"] = org.free_spot(scene, org.MARGIN, org.MARGIN, the_lead)
    where = "最外层" if new_parent is None else f"项目「{new_parent.get('Name')}」里面"
    _done(k, the_lead, f"用户把项目「{p.get('Name')}」挪到了{where}")
    return (f"已把项目「{p.get('Name')}」挪到{'最外层' if new_parent is None else '「' + (new_parent.get('Name') or '') + '」里面'}。" +
            ("" if the_lead is None else
             f"它的总管「{the_lead.get('Name')}」现在向「{outer.get('Name')}」汇报。" if outer is not None else
             f"它的总管「{the_lead.get('Name')}」现在直接对你负责。"))


def _sub_leads(k, p):
    """p 里各个小项目住在里面的总管（它们向 p 的总管汇报）。住在外面的那种是 p 的成员，上级照常，不在这里。"""
    return [x for x in (lead(k, c) for c in children(k, p)) if x is not None and inside_led(k, x) is not None]


def set_lead(k, p, new_lead) -> str:
    """
    换项目的总管，新总管是这个项目里面的成员。原来的总管在项目里面的，留在项目里、归新总管管；
    原来是从外面接管的，只是不再管这个项目（它在外面那一层照旧），原来直接归它管的成员改归新总管。
    """
    old = lead(k, p)
    if new_lead is None or new_lead is old:
        refuse("没有换。")
    if (new_lead.get("ProjectId") or "") != p["Id"] or led_by(k, new_lead) is not None:
        refuse(f"「{new_lead.get('Name')}」不是这个项目的成员。")
    old_out = outside_lead(k, p) is not None
    sub_leads = _sub_leads(k, p)
    busy = _busy_in(k, [old, new_lead] + sub_leads)
    if busy:
        refuse(busy + "。")

    outer = outer_boss(k, p)
    new_lead["ParentId"] = _id(outer)
    p["LeadId"], p["LeadOutside"] = new_lead["Id"], False
    if old is not None and old_out:
        for m in _c(k)["Agents"]:
            if m is not new_lead and m.get("ProjectId") == p["Id"] and m.get("ParentId") == old["Id"]:
                m["ParentId"] = new_lead["Id"]
        new_lead["X"], new_lead["Y"] = float(p.get("LeadX", org.MARGIN)), float(p.get("LeadY", org.MARGIN))
    elif old is not None:
        old["ParentId"] = new_lead["Id"]
        old["X"], old["Y"], new_lead["X"], new_lead["Y"] = new_lead.get("X", 0.0), new_lead.get("Y", 0.0), old.get("X", 0.0), old.get("Y", 0.0)
    for x in sub_leads:
        x["ParentId"] = new_lead["Id"]
    _done(k, new_lead, f"用户让它当项目「{p.get('Name')}」的总管" + (f"（原来是「{old.get('Name')}」）" if old is not None else ""))
    return (f"项目「{p.get('Name')}」的总管换成了「{new_lead.get('Name')}」" +
            ("" if old is None else
             f"，「{old.get('Name')}」不再管这个项目（它在原来那一层照旧）" if old_out else
             f"，「{old.get('Name')}」留在项目里归它管") + "。权限都没有变。")


def take_over_problem(k, a, p):
    """
    a 能不能接管项目 p：当 p 的总管，但自己留在原来那一层（和 p 的方框在同一张画布上），两张画布上都有它。
    可以返回 None，不行返回原因（不带句号）。
    """
    name = (a or {}).get("Name")
    if a is None or not _id(a):
        return "这个主体已经不在了"
    if p is None or find(k, _id(p)) is None:
        return "那个项目已经不在了"
    if is_director(k, a):
        return f"「{name}」是总监，最上层的项目本来就向它汇报"
    scope = p.get("ParentProjectId") or ""
    if (a.get("ProjectId") or "") != scope:
        up = find(k, scope)
        return (f"「{name}」不在{'项目外面' if up is None else '项目「' + (up.get('Name') or '') + '」里'}："
                "只有和这个项目的方框在同一张画布上的主体能接管它")
    led = led_by(k, a)
    if led is p:
        return f"「{name}」本来就是项目「{p.get('Name')}」的总管"
    if led is not None:
        return f"「{name}」已经是项目「{led.get('Name')}」的总管了，一个主体只当一个项目的总管"
    return _busy_in(k, [lead(k, p), a] + _sub_leads(k, p))


def take_over(k, a, p) -> str:
    """
    让 a 接管项目 p：a 当 p 的总管（p 记上 LeadOutside），自己留在原来那一层、上级不变。
    在大项目的画布上 a 还是它自己的方框，p 的方框挂在它下面；打开 p，最上面也是 a，p 的成员归它管。
    原来住在项目里面的总管变成普通成员、归 a 管；原来从外面接管的不再管这个项目，直接归它管的成员改归 a。
    返回给用户看的一句话。不行时抛出 refused 的 ValueError（什么都没改）。
    """
    problem = take_over_problem(k, a, p)
    if problem:
        refuse(problem + "。")
    name = a.get("Name")
    old = lead(k, p)
    old_out = outside_lead(k, p) is not None
    sub_leads = _sub_leads(k, p)
    p["LeadId"], p["LeadOutside"] = a["Id"], True
    if old is not None and old_out:
        for m in _c(k)["Agents"]:
            if m.get("ProjectId") == p["Id"] and m.get("ParentId") == old["Id"]:
                m["ParentId"] = a["Id"]
    elif old is not None:
        old["ParentId"] = a["Id"]
        # 在这个项目自己的画布上，a 站到原来总管的位置，原来的总管挪到它下面
        p["LeadX"], p["LeadY"] = float(old.get("X") or org.MARGIN), float(old.get("Y") or org.MARGIN)
        inner = org.Scene(k, p["Id"])
        old["X"], old["Y"] = org.spot_for_new_child(inner, a, old)
    else:
        p["LeadX"], p["LeadY"] = float(org.MARGIN), float(org.MARGIN)
    for x in sub_leads:
        x["ParentId"] = a["Id"]
    # 大项目的画布上：项目的方框挂到 a 下面
    outer = org.Scene(k, p.get("ParentProjectId") or "")
    if outer.has(a):
        p["X"], p["Y"] = org.spot_for_new_child(outer, a, p)
    _done(k, a, f"用户让它接管了项目「{p.get('Name')}」，当它的总管" + (f"（原来是「{old.get('Name')}」）" if old is not None else ""))
    return (f"「{name}」接管了项目「{p.get('Name')}」，现在是它的总管：它自己还在原来的位置，项目的方框挂在它下面；"
            f"打开这个项目，最上面也是它。" +
            ("" if old is None else
             f"「{old.get('Name')}」不再管这个项目。" if old_out else
             f"原来的总管「{old.get('Name')}」变成项目里的普通成员，归它管。") + "权限都没有变。")


def set_director(k, d) -> str:
    """选总监（None = 不要总监）。最上层项目的总管都向总监汇报。"""
    c = _c(k)
    old = director(k)
    if d is old or (d is not None and old is not None and org.same(d, old)):
        refuse("没有换。")
    if d is not None and (d.get("ProjectId") or led_by(k, d) is not None):
        refuse(f"「{d.get('Name')}」在项目里，或者是某个项目的总管：总监要在最上层，不属于任何项目。")
    leads = _sub_leads(k, None)         # 最上层项目住在里面的总管（住在外面的那种是项目外面的主体，上级照常）
    busy = _busy_in(k, leads + [d, old])
    if busy:
        refuse(busy + "。")

    if d is not None:
        d["ParentId"] = ""
    c["DirectorId"] = _id(d)
    for x in leads:
        x["ParentId"] = _id(d)
    _done(k, d if d is not None else old,
          "用户让它当总监，管所有最上层的项目" if d is not None else f"用户取消了总监（原来是「{(old or {}).get('Name')}」）")
    if d is None:
        return "已取消总监：最上层项目的总管直接对你负责。"
    return (f"「{d.get('Name')}」现在是总监：最上层的 {len(leads)} 个项目的总管都向它汇报，它可以派活给这些总管，" +
            ("也能看所有项目里每个主体的会话。" if c.get("ViewAllDescendants", True) else "也能看这些总管的会话。") + "它的权限没有变。")


def delete_question(k, p) -> str:
    """删除项目之前问用户的话：成员回到哪里、小项目挪到哪里、小项目的总管改向谁汇报（新上级能派活、看会话）。"""
    members = sum(1 for a in _c(k)["Agents"] if a.get("ProjectId") == p["Id"])
    subs = children(k, p)
    up = parent(k, p)
    where = "项目外面（不属于任何项目）" if up is None else f"项目「{up.get('Name')}」"
    head = head_of(k, p.get("ParentProjectId") or "")
    lines = f"确定删除项目「{p.get('Name')}」吗？\n\n· 它的 {members} 个主体回到{where}，会话和权限都留着；\n"
    if subs:
        lines += f"· 它里面的 {len(subs)} 个小项目挪到{'最外层' if up is None else '「' + (up.get('Name') or '') + '」里面'}；\n"
        for q in subs:
            ld = lead(k, q)
            if ld is None:
                continue
            if outside_lead(k, q) is not None:      # 它的总管是这个项目的成员，跟着一起回到上一层，照旧管着那个小项目
                lines += f"· 小项目「{q.get('Name')}」照旧由「{ld.get('Name')}」当总管；\n"
            elif head is not None:
                lines += (f"· 小项目「{q.get('Name')}」的总管「{ld.get('Name')}」改向「{head.get('Name')}」汇报："
                          f"「{head.get('Name')}」可以把任务派给它、看它的会话；\n")
            else:
                lines += f"· 小项目「{q.get('Name')}」的总管「{ld.get('Name')}」改为直接对你负责；\n"
    return lines.rstrip("；\n") + "。"


def delete(k, p) -> str:
    """删除项目：成员回到上一层（总管照旧向原来的上级汇报），小项目也挪到上一层。主体和会话都留着。"""
    members = [a for a in _c(k)["Agents"] if a.get("ProjectId") == p["Id"]]
    subs = children(k, p)
    sub_leads = [x for x in (lead(k, q) for q in subs) if x is not None]
    busy = _busy_in(k, members + sub_leads)
    if busy:
        refuse(busy + "。")

    up = p.get("ParentProjectId") or ""
    the_lead = lead(k, p)
    moved_leads = _sub_leads(k, p)          # 住在小项目里面的总管改向上一层的头汇报；住在外面的那种是成员，上级照常
    # 成员回到上一层：整体平移到代表这个项目的方框那里，再把压在别人身上的挪开
    # （总管住在外面时，它在这个项目画布上的位置记在 LeadX / LeadY 上）
    lx, ly = ((p.get("LeadX", org.MARGIN), p.get("LeadY", org.MARGIN)) if outside_lead(k, p) is not None
              else ((the_lead or {}).get("X"), (the_lead or {}).get("Y")))
    dx = 0.0 if the_lead is None else float(p.get("X") or 0) - float(lx or 0)
    dy = 0.0 if the_lead is None else float(p.get("Y") or 0) - float(ly or 0)
    for m in members:
        m["ProjectId"] = up
        m["X"] = max(0.0, float(m.get("X") or 0) + dx)
        m["Y"] = max(0.0, float(m.get("Y") or 0) + dy)
    # 小项目也挪到上一层：代表它们的方框跟着成员一起平移
    for q in subs:
        q["ParentProjectId"] = up
        q["X"] = max(0.0, float(q.get("X") or 0) + dx)
        q["Y"] = max(0.0, float(q.get("Y") or 0) + dy)
    lst = all_projects(k)
    for i, x in enumerate(lst):
        if x is p:
            del lst[i]
            break
    new_outer = head_of(k, up)
    for x in moved_leads:
        x["ParentId"] = _id(new_outer)
    scene = org.Scene(k, up)
    for m in [m for m in members if m is not the_lead] + sub_leads:
        if scene.has(m) and not org.is_free(scene, scene.x(m), scene.y(m), m):
            x, y = org.free_spot(scene, scene.x(m), scene.y(m), m)
            scene.move(m, x, y)
    upper = find(k, up)
    where = f"项目「{upper.get('Name')}」" if upper is not None else "项目外面"
    _done(k, the_lead, f"用户删除了项目「{p.get('Name')}」，{len(members)} 个成员回到了{where}")
    return f"已删除项目「{p.get('Name')}」。{len(members)} 个成员回到了{where}，会话都还在。"


def rename(k, p, name):
    """项目改名（只在「AI 项目表」里改）。名字的长短由调用的地方先查好。"""
    name = (name or "").strip()
    if not name or p.get("Name") == name:
        return
    old = p.get("Name")
    p["Name"] = name
    store.audit(k, lead(k, p), f"用户把项目「{old}」改名为「{name}」", "已生效")
    org.structure_changed(k)
    store.save(k)
    k.bus.emit("projects-changed")


def set_folder(k, p, folder):
    folder = (folder or "").strip()
    if (p.get("Folder") or "") == folder:
        return
    p["Folder"] = folder
    store.audit(k, lead(k, p), f"用户把项目「{p.get('Name')}」的项目文件夹设为「{folder}」", "已生效")
    org.structure_changed(k)
    store.save(k)
    k.bus.emit("projects-changed")
