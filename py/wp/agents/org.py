"""
AI 主体之间的上下级关系，以及由此决定的“谁能看谁的会话、谁能给谁派活”（和 C# 版 Core/Org.cs 一样）。
还有 AI 团队画布要用的东西：一张画布上画哪些方框（Scene）、自动排列、找空位。

主体都是普通 dict（设置里 Agents 的一项），比较“是不是同一个主体”一律用编号或 is，不用 ==。
"""
from collections import deque

from wp.core import model

# 画布上方框的尺寸和排列用的间距：AI 团队画布、自动排列、AI 新建的下级共用这一份
NODE_W, NODE_H = 170.0, 62.0
MARGIN = 40.0
CANVAS_W, CANVAS_H = 2400.0, 1600.0      # 画布最小尺寸，放不下时画布自己撑大
TREE_GAP = 90.0                          # 互不相干的两棵树之间


def _agents(k):
    return model.cfg(k)["Agents"]


def _id(a):
    return (a or {}).get("Id") or ""


def same(a, b) -> bool:
    """是不是同一个主体（都为空也算不是）。"""
    return a is not None and b is not None and (a is b or (_id(a) != "" and _id(a) == _id(b)))


def contains(items, a) -> bool:
    return a is not None and any(same(x, a) for x in items)


def exists(k, a) -> bool:
    """这个主体还在设置里（没被删掉）。"""
    return a is not None and any(x is a for x in _agents(k))


# ───────────────────────── 查找 ─────────────────────────

def find(k, id_):
    return model.find_agent(k, id_)


def by_name(k, name):
    """按名字找主体（不分大小写，去掉「」和引号）；找不到再按编号找。"""
    name = (name or "").strip().strip("「」\"'")
    low = name.lower()
    for a in _agents(k):
        if (a.get("Name") or "").strip().lower() == low:
            return a
    for a in _agents(k):
        if a.get("Id") == name:
            return a
    return None


def parent(k, a):
    return find(k, (a or {}).get("ParentId")) if a else None


def children(k, a):
    if not a or not _id(a):
        return []
    return [x for x in _agents(k) if x.get("ParentId") == a["Id"]]


def descendants(k, a):
    """a 下面所有层级的主体（不含自己）。数据里万一有圈也不会卡住。"""
    result, seen = [], set()
    if not a:
        return result
    queue = deque(children(k, a))
    limit = len(_agents(k))
    while queue and len(result) <= limit:
        nxt = queue.popleft()
        if same(nxt, a) or id(nxt) in seen:
            continue
        seen.add(id(nxt))
        result.append(nxt)
        queue.extend(children(k, nxt))
    return result


def ancestors(k, a):
    """a 的上级、上级的上级……（从近到远，不含自己）。"""
    result, seen = [], {id(a)} if a else set()
    up = parent(k, a)
    while up is not None and id(up) not in seen and len(result) < 1000:
        seen.add(id(up))
        result.append(up)
        up = parent(k, up)
    return result


# ───────────────────────── 会话可见、派活 ─────────────────────────

def sees_by_rank(k, viewer, target) -> bool:
    """按上下级关系，viewer 能不能看 target 的会话（不含用户的额外授权）。"""
    if viewer is None or target is None or same(viewer, target):
        return False
    if model.cfg(k).get("ViewAllDescendants", True):
        return contains(descendants(k, viewer), target)
    return bool(_id(viewer)) and target.get("ParentId") == viewer["Id"]


def can_view(k, viewer, target) -> bool:
    """
    会话可见规则：自己的永远可见；下级的可见；其余（上级、同级、别的分支）一律不可见，
    除非用户明确给过授权（ExtraViewIds）——而且只在同一个大项目里算数（大项目之间互相隔离，见 projects.same_team）。
    """
    if viewer is None or target is None:
        return False
    if same(viewer, target):
        return True
    if sees_by_rank(k, viewer, target):
        return True
    if _id(target) not in (viewer.get("ExtraViewIds") or []):
        return False
    from wp.agents import projects
    return projects.same_team(k, viewer, target)


def viewable(k, viewer):
    return [a for a in _agents(k) if not same(a, viewer) and can_view(k, viewer, a)]


def can_assign(k, boss, sub) -> bool:
    """boss 能不能给 sub 派活：只能派给直接下级。"""
    if boss is None or sub is None or same(boss, sub) or not _id(boss):
        return False
    return sub.get("ParentId") == boss["Id"]


# ───────────────────────── 改上下级、删除 ─────────────────────────

def set_parent(k, child, boss) -> bool:
    """把 boss 设为 child 的上级（boss 为 None = 没有上级）。会形成“循环领导”时拒绝并返回 False。"""
    if child is None:
        return False
    if boss is None:
        child["ParentId"] = ""
        return True
    if same(boss, child) or contains(descendants(k, child), boss):
        return False
    child["ParentId"] = boss["Id"]
    return True


def structure_changed(k):
    """有主体被删掉、项目的结构变了：各个栏目里 AI 团队的「撤销」作废（见 wp.ui.team.focus）。"""
    k.runtime["team_rev"] = k.runtime.get("team_rev", 0) + 1


def remove(k, a):
    """删除一个主体：它的下级改由它的上级接管，别人对它的授权一并清掉。"""
    for c in children(k, a):
        c["ParentId"] = a.get("ParentId") or ""
    for other in _agents(k):
        for key in ("ExtraViewIds", "TalkIds"):
            ids = other.get(key) or []
            if _id(a) in ids:
                other[key] = [x for x in ids if x != _id(a)]
    agents = _agents(k)
    for i, x in enumerate(agents):
        if x is a:
            del agents[i]
            break
    structure_changed(k)


# ───────────────────────── 一张画布上画哪些方框 ─────────────────────────

class Scene:
    """
    一张 AI 团队画布上画哪些方框、各自在哪。scope：画布属于哪个项目（"" = 没放进项目的主体和最外层的项目）。
    画布上有：
    · 属于这一层的主体；
    · 直接放在这一层里、总管住在里面的小项目：画它的总管，代表整个小项目（via；位置记在项目上，
      因为同一位总管在自己项目的画布上还有一个位置，两张画布各排各的，互不打乱）；
    · 直接放在这一层里、总管住在这一层的小项目（用户让这一层的某个主体「接管」的）：总管已经有它自己的方框，
      项目另画一个项目方框（self.projects，是项目本身、不是主体；位置记在项目的 X / Y），挂在总管下面；
    · 这一层本身是一个项目、它的总管住在外面时：那位总管也画在这里，在最上面（lead_in；位置记在项目的 LeadX / LeadY）。
    只是临时算出来的一张图（每次重画都重新算），不存任何东西（除了第一次补上 LeadX / LeadY）。
    """

    def __init__(self, k, scope=""):
        from wp.agents import projects
        self.k = k
        self.scope = scope or ""
        self.boxes = []
        self.projects = []
        self._via = {}
        self._lead_in = {}
        here = projects.find(k, self.scope) if self.scope else None
        out = projects.outside_lead(k, here) if here is not None else None
        placed = True
        if out is not None:
            placed = "LeadX" in here and "LeadY" in here
            here.setdefault("LeadX", float(MARGIN))
            here.setdefault("LeadY", float(MARGIN))
            self.boxes.append(out)
            self._lead_in[id(out)] = here
        for a in _agents(k):
            if a is out:
                continue
            if (a.get("ProjectId") or "") == self.scope:
                self.boxes.append(a)
                continue
            p = projects.led_by(k, a)
            if p is not None and (p.get("ParentProjectId") or "") == self.scope and p.get("Id") == a.get("ProjectId"):
                self.boxes.append(a)
                self._via[id(a)] = p
        self.projects = [p for p in projects.children(k, here) if projects.outside_lead(k, p) is not None]
        self._ids = {id(a) for a in self.boxes}
        self._pids = {id(p) for p in self.projects}
        # 住在外面的总管在这张画布上还没有位置：左上角被占了就找旁边的空地（不压住别的方框）
        if not placed and not is_free(self, MARGIN, MARGIN, out):
            here["LeadX"], here["LeadY"] = free_spot(self, MARGIN, MARGIN, out)

    def has(self, a) -> bool:
        return a is not None and id(a) in self._ids

    def is_project(self, x) -> bool:
        """x 是这张画布上的一个项目方框（项目本身，不是主体）。"""
        return x is not None and id(x) in self._pids

    def items(self):
        """画布上占地方的全部东西：主体的方框和项目方框（排列、找空位、算画布大小用）。"""
        return self.boxes + self.projects

    def via(self, a):
        """这个方框代表放在这一层里的一个小项目（它是那个项目的总管）；不是的话为 None。"""
        return self._via.get(id(a)) if a is not None else None

    def lead_in(self, a):
        """a 是这一层这个项目住在外面的总管（从外面画进来的）：返回这个项目；不是的话为 None。"""
        return self._lead_in.get(id(a)) if a is not None else None

    def _spot(self, a):
        """a 在这张画布上的位置记在哪个 dict 的哪两个键上。"""
        p = self.via(a)
        if p is not None:
            return p, "X", "Y"
        q = self.lead_in(a)
        if q is not None:
            return q, "LeadX", "LeadY"
        return a, "X", "Y"          # 主体自己，或者项目方框（项目自己的 X / Y）

    def x(self, a) -> float:
        d, kx, _ky = self._spot(a)
        return float(d.get(kx) or 0)

    def y(self, a) -> float:
        d, _kx, ky = self._spot(a)
        return float(d.get(ky) or 0)

    def move(self, a, x, y):
        d, kx, ky = self._spot(a)
        d[kx], d[ky] = float(x), float(y)

    def parent_in(self, a):
        """a 的上级在不在这张画布上；在的话返回它，不在（或没有上级）返回 None。项目方框的“上级”是它的总管。"""
        if self.is_project(a):
            from wp.agents import projects
            ld = projects.lead(self.k, a)
            return ld if self.has(ld) else None
        p = parent(self.k, a)
        return p if p is not None and self.has(p) and p is not a else None

    def positions(self) -> dict:
        return {a.get("Id") or "": (self.x(a), self.y(a)) for a in self.items()}


# ───────────────────────── 自动排列、找空位 ─────────────────────────

def auto_arrange(scene, view_w=0.0, view_h=0.0):
    """
    把一张画布（scene）上的方框自动排成整齐的树：上级在上、下级在下；每个主体占它整棵下级树的宽度，上级居中在直接下级上方，不会压在一起。
    同一上级下的左右顺序按现在摆的位置（手动调过的左右顺序会保留）；有下级的树并排放在上面，
    光杆的（没上级也没下级）在树的下面按看得见的宽度一行行排开，不会排成一长串跑到右边看不见的地方。
    只排这张画布上的方框；上级不在这张画布上的（项目的总管）当作树根。
    view_w / view_h：画布看得见的大小（不知道传 0）。放得下时整体居中；放不下时把间距收紧一些，尽量少滚动。
    """
    all_ = list(scene.items())
    if not all_:
        return
    order = {id(a): i for i, a in enumerate(all_)}

    def ltr(xs):
        return sorted(xs, key=lambda n: (scene.x(n), order[id(n)]))

    up = scene.parent_in

    # 1. 整理成森林。每个主体只挂一次；数据里万一有循环（正常不会有），也保证每个都排到
    kids = {}           # id(主体) -> 直接下级（排好左右顺序）
    roots = []

    def grow(root):
        if id(root) in kids:
            return      # 已经挂在别的树上了，不重复排
        roots.append(root)
        kids[id(root)] = []
        queue = deque([root])
        while queue:
            cur = queue.popleft()
            # 和 find / parent 同一个规矩：编号为空的主体不是任何人的上级
            cand = [n for n in all_ if cur.get("Id") and up(n) is cur and n is not cur and id(n) not in kids]
            for c in ltr(cand):
                kids[id(c)] = []
                kids[id(cur)].append(c)
                queue.append(c)

    for r in ltr([n for n in all_ if up(n) is None]):
        grow(r)
    for n in all_:
        if id(n) in kids:
            continue
        # 没排到的一定挂在一个圈上（或圈的下面）：先往上走到圈里的一个主体，从它长出来，挂在圈下面的也一起带上
        c, seen = n, set()
        while id(c) not in seen:
            seen.add(id(c))
            p = up(c)
            if p is None or p is c or id(p) in kids:
                break
            c = p
        grow(c)
    trees = [r for r in roots if kids[id(r)]]
    loose = [r for r in roots if not kids[id(r)]]

    def depth(n):
        return 1 if not kids[id(n)] else 1 + max(depth(c) for c in kids[id(n)])
    levels = max((depth(t) for t in trees), default=0)

    # 2. 间距：看得见的区域放得下就宽松些，放不下就收紧（最紧也不会压在一起）
    def width(n, gap):
        ks = kids[id(n)]
        if not ks:
            return NODE_W
        return max(NODE_W, sum(width(c, gap) for c in ks) + gap * (len(ks) - 1))

    def trees_width(gap, between):
        return 0.0 if not trees else sum(width(r, gap) for r in trees) + between * (len(trees) - 1)

    gap_x, tree_gap = 40.0, TREE_GAP
    for gap, between in ((40.0, TREE_GAP), (28.0, 60.0), (16.0, 40.0)):
        gap_x, tree_gap = gap, between
        if view_w <= 0 or trees_width(gap, between) + 2 * MARGIN <= view_w:
            break
    trees_w = trees_width(gap_x, tree_gap)

    # 光杆的一行放几个：按看得见的宽度；不知道宽度就按树的宽度，至少一行 6 个
    loose_gap = 30.0
    row_room = max(view_w - 2 * MARGIN, NODE_W) if view_w > 0 else max(trees_w, 6 * NODE_W + 5 * loose_gap)
    per_row = max(1, int((row_room + loose_gap) / (NODE_W + loose_gap)))
    if loose and trees:
        per_row = max(per_row, min(len(loose), int((trees_w + loose_gap) / (NODE_W + loose_gap))))
    loose_rows = (len(loose) + per_row - 1) // per_row
    loose_w = 0.0 if not loose else min(len(loose), per_row) * (NODE_W + loose_gap) - loose_gap

    step_y = 130.0
    rows = levels + loose_rows
    for step in (130.0, 110.0, 92.0):
        step_y = step
        if view_h <= 0 or MARGIN + (rows - 1) * step + NODE_H + 30 <= view_h:
            break

    # 3. 下级在自己那段宽度里从左到右排开；上级居中在第一个和最后一个直接下级之间
    at = {}

    def place(n, left, d):
        y = round(MARGIN + d * step_y)
        lst = kids[id(n)]
        w = width(n, gap_x)
        if not lst:
            at[id(n)] = (n, round(left + (w - NODE_W) / 2), y)
            return
        span = sum(width(c, gap_x) for c in lst) + gap_x * (len(lst) - 1)
        x = left + (w - span) / 2
        for c in lst:
            place(c, x, d + 1)
            x += width(c, gap_x) + gap_x
        at[id(n)] = (n, round((at[id(lst[0])][1] + at[id(lst[-1])][1]) / 2), y)

    block_w = max(trees_w, loose_w)
    left = round((view_w - block_w) / 2) if view_w > 0 and block_w + 2 * MARGIN < view_w else MARGIN
    cursor = left + round((block_w - trees_w) / 2)
    for r in trees:
        place(r, cursor, 0)
        cursor += width(r, gap_x) + tree_gap

    loose_left = left + round((block_w - loose_w) / 2)
    for i, n in enumerate(loose):
        at[id(n)] = (n, round(loose_left + i % per_row * (NODE_W + loose_gap)), round(MARGIN + (levels + i // per_row) * step_y))
    for n, x, y in at.values():
        scene.move(n, x, y)


def is_free(scene, x, y, except_=None, pad=16.0) -> bool:
    """在这张画布的 (x, y) 放一个方框会不会压到别的方框（四周至少留 pad）。"""
    if x < 0 or y < 0:
        return False
    for o in scene.items():
        if except_ is not None and o is except_:
            continue
        ox, oy = scene.x(o), scene.y(o)
        if x < ox + NODE_W + pad and ox < x + NODE_W + pad and y < oy + NODE_H + pad and oy < y + NODE_H + pad:
            return False
    return True


def free_spot(scene, want_x, want_y, except_=None, within=None):
    """
    这张画布上离 (want_x, want_y) 最近、不压任何方框的位置。
    within：(x, y, w, h)，先只在这块区域里找（比如画布上看得见的那一块），从上到下、从左到右；里面没空地了再往外找。
    往外找：先在这一行左右交替找，找不到就往下一行；到了所有方框下面一定是空的，所以一定找得到。
    """
    if within is not None:
        bx, by, bw, bh = within
        fine, dot = 20.0, 16.0          # dot：方框下面连线用的圆点，也要在看得见的区域里
        right = bx + max(bw, NODE_W) - NODE_W - 10
        lowest = by + max(bh, NODE_H + dot + 10) - NODE_H - dot - 10
        y = max(10.0, min(want_y, lowest))
        while y <= lowest:
            x = max(10.0, bx + 10)
            while x <= right:
                if is_free(scene, x, y, except_):
                    return float(round(x)), float(round(y))
                x += fine
            y += fine

    step_x, step_row = NODE_W + 30, 110.0
    others = scene.items()
    max_x = max(CANVAS_W, max((scene.x(o) + NODE_W for o in others), default=0)) - NODE_W - 10
    want_x = min(max(want_x, 10.0), max_x)
    want_y = max(10.0, want_y)
    bottom = max((scene.y(o) + NODE_H + 16 for o in others), default=0)     # 留出和 is_free 一样的间距，到这里一定是空的
    y = want_y
    while True:
        for i in range(40):
            offset = (i + 1) // 2 * (1 if i % 2 == 1 else -1)        # 0, +1, -1, +2, -2 ……
            x = want_x + offset * step_x
            if x < 10 or x > max_x:
                continue
            if is_free(scene, x, y, except_):
                return float(round(x)), float(round(y))
        if y > bottom:
            return float(round(want_x)), float(round(y))
        y += step_row


def spot_for_new_child(scene, boss, except_=None):
    """新下级在这张画布上放在哪：上级下面一层；已经有下级就接在最右边那个的右边；被占了就近找空位。"""
    lst = [a for a in scene.items() if a is not except_ and scene.parent_in(a) is boss]
    x = scene.x(boss) if not lst else max(scene.x(a) for a in lst) + NODE_W + 40
    y = scene.y(boss) + 130 if not lst else min(scene.y(a) for a in lst)
    return free_spot(scene, x, y, except_)
