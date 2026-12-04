"""
引擎这一块要用的上下级、项目小工具。优先用「AI 团队」那一块写的 wp.agents.org / wp.agents.projects
（接口见 ARCHITECTURE.md）；那两块还没搬过来、或者少了某个函数时，按 C# 版 Org.cs / Projects.cs 的规矩自己算。
"""
import importlib

from wp.core import model


def _mod(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as e:
        if e.name == name:
            return None
        raise


def _fn(module_name, fn_name):
    m = _mod(module_name)
    return getattr(m, fn_name, None) if m is not None else None


# ───────────────────────── 上下级（Org） ─────────────────────────

def by_name(k, name):
    """按名字找主体（不分大小写，去掉「」和引号）；找不到再按编号找。"""
    fn = _fn("wp.agents.org", "by_name")
    if fn:
        return fn(k, name)
    name = (name or "").strip().strip("「」\"'")
    low = name.lower()
    for a in model.agents(k):
        if (a.get("Name") or "").strip().lower() == low:
            return a
    return model.find_agent(k, name)


def parent(k, a):
    fn = _fn("wp.agents.org", "parent")
    if fn:
        return fn(k, a)
    return model.find_agent(k, (a or {}).get("ParentId"))


def children(k, a):
    fn = _fn("wp.agents.org", "children")
    if fn:
        return fn(k, a)
    aid = (a or {}).get("Id")
    return [x for x in model.agents(k) if aid and x.get("ParentId") == aid]


def descendants(k, a):
    fn = _fn("wp.agents.org", "descendants")
    if fn:
        return fn(k, a)
    result, queue = [], list(children(k, a))
    while queue and len(result) <= len(model.agents(k)):
        nxt = queue.pop(0)
        if nxt is a or any(x is nxt for x in result):
            continue
        result.append(nxt)
        queue.extend(children(k, nxt))
    return result


def is_in(a, lst):
    aid = (a or {}).get("Id")
    return any(x is a or (aid and x.get("Id") == aid) for x in lst)


def sees_by_rank(k, viewer, target):
    """按上下级关系，viewer 能不能看 target 的会话（不含用户的额外授权）。"""
    fn = _fn("wp.agents.org", "sees_by_rank")
    if fn:
        return fn(k, viewer, target)
    if viewer is None or target is None or viewer is target:
        return False
    if model.cfg(k).get("ViewAllDescendants", True):
        return is_in(target, descendants(k, viewer))
    return target.get("ParentId") == viewer.get("Id")


def can_view(k, viewer, target):
    fn = _fn("wp.agents.org", "can_view")
    if fn:
        return fn(k, viewer, target)
    if viewer is None or target is None:
        return False
    if viewer is target:
        return True
    return sees_by_rank(k, viewer, target) or target.get("Id") in (viewer.get("ExtraViewIds") or [])


def viewable(k, viewer):
    fn = _fn("wp.agents.org", "viewable")
    if fn:
        return fn(k, viewer)
    return [a for a in model.agents(k) if a is not viewer and can_view(k, viewer, a)]


def spot_for_new_child(k, boss):
    """新下级在层级画布上放在哪：上级下面一层；已经有下级就接在最右边那个的右边（和上级在同一个项目里，不压住别的方框）。"""
    org = _mod("wp.agents.org")
    if org is not None and hasattr(org, "Scene") and hasattr(org, "spot_for_new_child"):
        scene = org.Scene(k, boss.get("ProjectId") or "")
        if scene.has(boss):
            return org.spot_for_new_child(scene, boss)
        if hasattr(org, "free_spot"):
            margin = getattr(org, "MARGIN", 40.0)
            return org.free_spot(scene, margin, margin)
    kids = children(k, boss)
    if not kids:
        return float(boss.get("X") or 0), float(boss.get("Y") or 0) + 130
    return max(float(c.get("X") or 0) for c in kids) + 170 + 40, min(float(c.get("Y") or 0) for c in kids)


# ───────────────────────── 项目（Projects） ─────────────────────────

def project_of(k, a):
    fn = _fn("wp.agents.projects", "of")
    if fn:
        return fn(k, a)
    return model.find_project(k, (a or {}).get("ProjectId"))


def led_by(k, a):
    """a 是哪个项目的总管；不是就是 None。"""
    fn = _fn("wp.agents.projects", "led_by")
    if fn:
        return fn(k, a)
    aid = (a or {}).get("Id")
    if not aid:
        return None
    for p in model.cfg(k).get("Projects", []):
        if p.get("LeadId") == aid:
            return p
    return None


def is_director(k, a):
    fn = _fn("wp.agents.projects", "is_director")
    if fn:
        return fn(k, a)
    d = model.cfg(k).get("DirectorId")
    return bool(a) and bool(d) and a.get("Id") == d


def path_name(k, p):
    """“大项目 › 小项目”这样的全名。"""
    fn = _fn("wp.agents.projects", "path_name")
    if fn:
        return fn(k, p)
    if p is None:
        return "最上层"
    names, seen, up = [p.get("Name", "")], {id(p)}, model.find_project(k, p.get("ParentProjectId"))
    while up is not None and id(up) not in seen and len(names) < 50:
        seen.add(id(up))
        names.insert(0, up.get("Name", ""))
        up = model.find_project(k, up.get("ParentProjectId"))
    return " › ".join(names)


def default_work_dir(k, p, ai_id):
    """在项目里新建主体时，工作目录默认填项目文件夹（外部智能体除外，留空由用户决定）。"""
    fn = _fn("wp.agents.projects", "default_work_dir")
    if fn:
        return fn(k, p, ai_id) or ""
    if p is None or not p.get("Folder"):
        return ""
    ai = model.find_ai(k, ai_id)
    return "" if ai is not None and ai.get("Protocol") == "acp" else p["Folder"]
