"""
架构图的数据（这个文件里不用 Qt，AI 工具也用它）：
- 新建方框 / 连线 / 资料，按编号找、删；搜索方框和资料（资料库、arch_read 用）；
- 自动排列：按连线分层（被依赖的在下面），一层太宽就折成几行，200 个方框也看得清；
- 从代码生成：只读用户选的那个文件夹，认出模块（按文件夹或按文件）和它们之间的引用；
  Python（ast）、JavaScript / TypeScript（import / require / export from，相对路径和 index 文件）、
  C#（namespace + using，再看用到了哪些类型）、Go（go.mod 的模块路径 + import）、Java / Kotlin（package + import）；
  别的语言的源文件只算进方框，不出连线；
- 重新扫描：合并进已有的图，只动 Auto 的方框和连线；用户的说明、资料、位置、手画的都不动；
- 后台扫描：线程，状态放在 k.runtime["arch_scans"][方框编号]（改了代码重新载入也不丢），界面用定时器取结果。

数据格式见 py/ARCHITECTURE.md 的“架构图”。这里的函数只改传进来的 dict，存盘、发事件由调用的人负责。
"""
import ast
import math
import os
import posixpath
import re
import sys
import threading
import time
import traceback
from collections import Counter, defaultdict

from wp.core import model

KINDS = ["模块", "服务", "界面", "数据库", "外部", "文件夹", "文件", "概念", "其他"]
KIND_COLORS = {"模块": "#3D6BF2", "服务": "#1E8E4E", "界面": "#8E44AD", "数据库": "#D35400", "外部": "#7B8494",
               "文件夹": "#2E86AB", "文件": "#5B6476", "概念": "#B7950B", "其他": "#95A5A6"}
LABELS = ["调用", "依赖", "包含", "读写", "引用"]
DEFAULT_LABEL = "依赖"
ITEM_TYPES = {"note": "笔记", "file": "文件", "url": "网址"}
ITEM_ICONS = {"note": "📝", "file": "📄", "url": "🔗"}
# 打开就是运行的文件：挂上去、打开之前都先提醒一句
RUNNABLE = (".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".lnk", ".scr", ".pif", ".reg", ".hta")
NODE_W, NODE_H = 160, 60
GRID = 10
ROOT_TITLE = "(根目录)"

# 扫描：跳过的文件夹（不分大小写）、最多看多少个文件、太大的文件、最多画多少个方框
SKIP_DIRS = {".git", ".svn", ".hg", "node_modules", "bin", "obj", "dist", "build", "out", "__pycache__", ".venv", "venv", "env",
             ".idea", ".vs", "target", "py-data", "data", ".mypy_cache", ".pytest_cache", ".tox", ".gradle"}
MAX_FILES = 20000
MAX_BYTES = 1024 * 1024
MAX_NODES = 1500

LANGS = {".py": "Python", ".pyw": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
         ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
         ".cs": "C#", ".go": "Go", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin"}
OTHER = {".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".rs": "Rust",
         ".rb": "Ruby", ".php": "PHP", ".swift": "Swift", ".scala": "Scala", ".lua": "Lua", ".vb": "VB", ".fs": "F#",
         ".dart": "Dart", ".vue": "Vue", ".svelte": "Svelte", ".ps1": "PowerShell", ".sh": "Shell"}
STDLIB = getattr(sys, "stdlib_module_names", frozenset())

# 生成的说明长这样（重新扫描时只有还是这个样子的说明才会被换掉，用户写过的不动）
_LANG_RE = "(?:" + "|".join(re.escape(x) for x in sorted(set(LANGS.values()) | set(OTHER.values()), key=len, reverse=True)) + ")"
_GEN_FOLDER = re.compile(rf"^{_LANG_RE} \d+ 个文件(?:、{_LANG_RE} \d+ 个文件)*$")
_GEN_FILE = re.compile(rf"^{_LANG_RE} 文件，\d+ 行$")


# ───────────────────────── 数据 ─────────────────────────

def arch_of(widget) -> dict:
    """方框里的图；没有或缺字段时补齐（旧数据、AI 改坏的也能读）。"""
    a = widget.get("Arch")
    if not isinstance(a, dict):
        a = widget["Arch"] = model.new_arch()
    return normalize(a)


def project_sheet(widget, project_id) -> dict:
    """
    「项目架构图」方框（ProjectArch）里某个 AI 项目的那张图：{"Id": "方框编号:项目编号", "Arch": 图, "AutoScanned": 用项目文件夹自动生成过没有}。
    放在方框的 ProjectArchs[项目编号] 里；没有就新建一张空的。ArchView 拿它当一个普通的架构图方框用（只用 Id 和 Arch）。
    """
    sheets = widget.get("ProjectArchs")
    if not isinstance(sheets, dict):
        sheets = widget["ProjectArchs"] = {}
    sheet = sheets.get(project_id)
    if not isinstance(sheet, dict):
        sheet = sheets[project_id] = {}
    sheet["Id"] = f"{widget.get('Id') or ''}:{project_id}"
    arch_of(sheet)
    return sheet


def normalize(a) -> dict:
    if not isinstance(a.get("Nodes"), list):
        a["Nodes"] = []
    if not isinstance(a.get("Links"), list):
        a["Links"] = []
    src = a.get("Source")
    if not isinstance(src, dict):
        src = a["Source"] = {"Folder": "", "Detail": "folder", "Scanned": None}
    src.setdefault("Folder", "")
    src.setdefault("Detail", "folder")
    src.setdefault("Scanned", None)
    z = a.get("Zoom")
    if isinstance(z, bool) or not isinstance(z, (int, float)) or not 0.05 <= z <= 10:
        a["Zoom"] = 1.0
    a["Nodes"] = [n for n in a["Nodes"] if isinstance(n, dict)]
    for n in a["Nodes"]:
        _fix_node(n)
    ids = {n["Id"] for n in a["Nodes"]}
    a["Links"] = [l for l in a["Links"] if isinstance(l, dict) and l.get("From") in ids and l.get("To") in ids]
    for l in a["Links"]:
        _fix_link(l)
    return a


def _fix_node(n):
    n.setdefault("Id", model.new_id())
    for key, default in (("Title", ""), ("Kind", "模块"), ("Text", ""), ("Color", ""), ("Path", "")):
        if not isinstance(n.get(key), str):
            n[key] = default
    for key, default in (("X", 0), ("Y", 0), ("W", NODE_W), ("H", NODE_H)):
        v = n.get(key)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            n[key] = default
    n["W"] = max(80, min(600, n["W"]))
    n["H"] = max(36, min(400, n["H"]))
    n["Auto"] = bool(n.get("Auto"))
    if not isinstance(n.get("Items"), list):
        n["Items"] = []
    n["Items"] = [it for it in n["Items"] if isinstance(it, dict)]
    for it in n["Items"]:
        it.setdefault("Id", model.new_id())
        if it.get("Type") not in ITEM_TYPES:
            it["Type"] = "note"
        for key in ("Title", "Value"):
            if not isinstance(it.get(key), str):
                it[key] = ""


def _fix_link(l):
    l.setdefault("Id", model.new_id())
    if not isinstance(l.get("Label"), str):
        l["Label"] = DEFAULT_LABEL
    l["Auto"] = bool(l.get("Auto"))
    c = l.get("Count")
    l["Count"] = int(c) if isinstance(c, (int, float)) and not isinstance(c, bool) and c > 0 else 0


def snap(v) -> int:
    return int(round(float(v) / GRID) * GRID)


def new_node(title="新方框", kind="模块", x=0, y=0, **extra) -> dict:
    n = {"Id": model.new_id(), "Title": title, "Kind": kind, "Text": "", "X": snap(x), "Y": snap(y), "W": NODE_W, "H": NODE_H,
         "Color": "", "Items": [], "Path": "", "Auto": False}
    n.update(extra)
    return n


def new_link(frm, to, label=DEFAULT_LABEL, auto=False, count=0) -> dict:
    return {"Id": model.new_id(), "From": frm, "To": to, "Label": label, "Auto": bool(auto), "Count": int(count or 0)}


def new_item(type_, title, value) -> dict:
    return {"Id": model.new_id(), "Type": type_ if type_ in ITEM_TYPES else "note", "Title": title or "", "Value": value or ""}


def find_node(a, node_id):
    for n in a.get("Nodes", []):
        if n.get("Id") == node_id:
            return n
    return None


def find_link(a, link_id):
    for l in a.get("Links", []):
        if l.get("Id") == link_id:
            return l
    return None


def find_item(node, item_id):
    for it in (node or {}).get("Items", []):
        if it.get("Id") == item_id:
            return it
    return None


def links_of(a, node_id):
    return [l for l in a.get("Links", []) if l.get("From") == node_id or l.get("To") == node_id]


def link_between(a, frm, to):
    for l in a.get("Links", []):
        if l.get("From") == frm and l.get("To") == to:
            return l
    return None


def remove_node(a, node_id) -> int:
    """删掉一个方框和连到它的连线，返回一起删掉的连线条数。"""
    gone = len(links_of(a, node_id))
    a["Nodes"] = [n for n in a["Nodes"] if n.get("Id") != node_id]
    a["Links"] = [l for l in a["Links"] if l.get("From") != node_id and l.get("To") != node_id]
    return gone


def remove_link(a, link_id):
    a["Links"] = [l for l in a["Links"] if l.get("Id") != link_id]


def color_of(node) -> str:
    c = (node or {}).get("Color") or ""
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", c):
        return c
    return KIND_COLORS.get((node or {}).get("Kind"), KIND_COLORS["其他"])


def is_color(text) -> bool:
    return bool(re.fullmatch(r"#[0-9A-Fa-f]{6}", text or ""))


def is_generated_text(text) -> bool:
    """说明还是扫描时自动写的那一句（没被用户改过）。"""
    t = (text or "").strip()
    return bool(t) and bool(_GEN_FOLDER.match(t) or _GEN_FILE.match(t))


def item_title(type_, value) -> str:
    """资料没写标题时给它起一个：文件取文件名，网址取域名和路径，笔记取第一行。"""
    value = (value or "").strip()
    if type_ == "file":
        return os.path.basename(value.rstrip("\\/")) or value
    if type_ == "url":
        m = re.match(r"^[a-zA-Z][\w+.-]*://([^/?#]+)([^?#]*)", value)
        if m:
            path = m.group(2).rstrip("/")
            short = m.group(1) + (path if len(path) <= 30 else "/…" + path[-28:])
            return short
        return value[:40]
    first = value.splitlines()[0] if value else ""
    return first[:40] + ("…" if len(first) > 40 else "")


def normalize_url(text):
    """用户 / AI 填的网址：没写 http(s):// 的补上 https://；明显不是网址的返回 None。"""
    t = (text or "").strip()
    if not t or any(ch.isspace() for ch in t):
        return None
    if re.match(r"^https?://\S+$", t, re.I):
        return t
    if re.match(r"^[a-zA-Z][\w+.-]*://", t):        # 别的协议（file://、javascript: 之类）不收
        return None
    if re.match(r"^[\w-]+(\.[\w-]+)+(:\d+)?(/\S*)?$", t) or t.lower().startswith("localhost"):
        return "https://" + t
    return None


def item_label(it) -> str:
    return f"{ITEM_ICONS.get(it.get('Type'), '•')} {it.get('Title') or item_title(it.get('Type'), it.get('Value')) or '（没有标题）'}"


def _hay(*parts) -> str:
    return " ".join(p or "" for p in parts).lower()


def search(a, query):
    """
    在方框的名称、种类、说明、代码位置和挂的资料（标题和内容）里找。几个词用空格隔开时每个词都要对上。
    返回 [(方框, [对上的资料], 方框本身对上了吗)]，按名称排。没有 query 时列出全部。
    """
    words = [w for w in (query or "").lower().split() if w]
    out = []
    for n in a.get("Nodes", []):
        head = _hay(n.get("Title"), n.get("Kind"), n.get("Text"), n.get("Path"))
        node_hit = all(w in head for w in words)
        items = [it for it in n.get("Items", []) if all(w in head + " " + _hay(it.get("Title"), it.get("Value")) for w in words)]
        if node_hit or items:
            out.append((n, items, node_hit))
    out.sort(key=lambda x: ((x[0].get("Title") or "").lower(), x[0].get("Id")))
    return out


def snippet(text, query, width=40) -> str:
    """说明里对上的那一小段（资料库里显示）。"""
    text = (text or "").replace("\r", "").replace("\n", " ")
    words = [w for w in (query or "").lower().split() if w]
    low = text.lower()
    at = min((low.find(w) for w in words if low.find(w) >= 0), default=-1)
    if at < 0:
        return text[:width] + ("…" if len(text) > width else "")
    start = max(0, at - width // 3)
    part = text[start:start + width]
    return ("…" if start else "") + part + ("…" if start + width < len(text) else "")


# ───────────────────────── 自动排列 ─────────────────────────

def layered_positions(nodes, links, left=40, top=40, gap_x=40, gap_y=80):
    """
    按连线分层：箭头从“用别人的”指向“被用的”，被用的排在下面；同一层里左右顺序先按原来的位置，再按上下的连线调整（重心法），
    交叉少一些。一层的方框太多就折成几行。没有任何连线的方框另外排在最下面。返回 {编号: (x, y)}。
    """
    if not nodes:
        return {}
    ids = [n["Id"] for n in nodes]
    by = {n["Id"]: n for n in nodes}
    succ = {i: [] for i in ids}
    for l in links:
        f, t = l.get("From"), l.get("To")
        if f in by and t in by and f != t and t not in succ[f]:
            succ[f].append(t)
    linked = {i for i in ids if succ[i]} | {t for i in ids for t in succ[i]}
    # 打断环：按现在的位置（从上到下、从左到右）做深度优先，指回正在走的那条路上的边不算（不用递归，几千个也不会出错）
    order = sorted(ids, key=lambda i: (by[i].get("Y", 0), by[i].get("X", 0)))
    color = dict.fromkeys(ids, 0)
    dag = {i: [] for i in ids}
    for s in order:
        if color[s] or s not in linked:
            continue
        color[s] = 1
        stack = [(s, iter(succ[s]))]
        while stack:
            v, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[v] = 2
                stack.pop()
                continue
            if color[nxt] == 1:
                continue
            dag[v].append(nxt)
            if color[nxt] == 0:
                color[nxt] = 1
                stack.append((nxt, iter(succ[nxt])))
    pred = {i: [] for i in ids}
    for v in ids:
        for t in dag[v]:
            pred[t].append(v)
    # 最长路径分层
    indeg = {i: len(pred[i]) for i in ids if i in linked}
    queue = [i for i in order if i in linked and indeg[i] == 0]
    layer = {}
    for i in queue:
        layer[i] = 0
    q = 0
    while q < len(queue):
        v = queue[q]
        q += 1
        for t in dag[v]:
            layer[t] = max(layer.get(t, 0), layer[v] + 1)
            indeg[t] -= 1
            if indeg[t] == 0:
                queue.append(t)
    for i in linked:
        layer.setdefault(i, 0)
    rows = defaultdict(list)
    for i in sorted(linked, key=lambda i: (by[i].get("X", 0), by[i].get("Y", 0))):
        rows[layer[i]].append(i)
    depth = max(rows) + 1 if rows else 0
    # 重心法：来回调几遍左右顺序
    for _ in range(4):
        pos = {i: idx / max(1, len(rows[L])) for L in rows for idx, i in enumerate(rows[L])}
        for L in range(1, depth):
            rows[L].sort(key=lambda i: sum(pos[p] for p in pred[i]) / len(pred[i]) if pred[i] else pos[i])
            pos.update({i: idx / max(1, len(rows[L])) for idx, i in enumerate(rows[L])})
        for L in range(depth - 2, -1, -1):
            rows[L].sort(key=lambda i: sum(pos[s] for s in dag[i]) / len(dag[i]) if dag[i] else pos[i])
            pos.update({i: idx / max(1, len(rows[L])) for idx, i in enumerate(rows[L])})
    total = len(ids)
    wrap = max(8, int(math.ceil(math.sqrt(total) * 1.5)))
    cell_w = max(n.get("W", NODE_W) for n in nodes) + gap_x
    cell_h = max(n.get("H", NODE_H) for n in nodes)
    lines = []          # [(ids, 是不是这一层的第一行)]
    for L in range(depth):
        row = rows[L]
        for start in range(0, len(row), wrap):
            lines.append((row[start:start + wrap], start == 0))
    loose = [i for i in order if i not in linked]
    loose.sort(key=lambda i: ((by[i].get("Title") or "").lower()))
    widest = max([len(r) for r, _ in lines] + [min(len(loose), wrap)] + [1])
    out = {}
    y = top
    for k_, (row, first) in enumerate(lines):
        if k_ and first:
            y += gap_y - 30
        x = left + (widest - len(row)) * cell_w / 2
        for i in row:
            out[i] = (snap(x), snap(y))
            x += cell_w
        y += cell_h + 30
    if loose:
        y += (gap_y if lines else 0)
        for start in range(0, len(loose), wrap):
            x = left
            for i in loose[start:start + wrap]:
                out[i] = (snap(x), snap(y))
                x += cell_w
            y += cell_h + 30
    return out


def arrange(a):
    """把整张图按分层排好。"""
    pos = layered_positions(a["Nodes"], a["Links"])
    for n in a["Nodes"]:
        if n["Id"] in pos:
            n["X"], n["Y"] = pos[n["Id"]]


def _overlaps(others, x, y, w, h, margin=20):
    for o in others:
        if (x < o["X"] + o["W"] + margin and o["X"] < x + w + margin and
                y < o["Y"] + o["H"] + margin and o["Y"] < y + h + margin):
            return True
    return False


def free_spot(others, x, y, w=NODE_W, h=NODE_H):
    """(x, y) 附近一块不压住别的方框的地方（一圈圈往外找）。"""
    x, y = max(0, snap(x)), max(0, snap(y))
    if not _overlaps(others, x, y, w, h):
        return x, y
    sx, sy = w + 40, h + 40
    for r in range(1, 40):
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if max(abs(dx), abs(dy)) != r:
                    continue
                cx, cy = x + dx * sx, y + dy * sy
                if cx < 0 or cy < 0:
                    continue
                if not _overlaps(others, cx, cy, w, h):
                    return snap(cx), snap(cy)
    bottom = max((o["Y"] + o["H"] for o in others), default=0)
    return x, snap(bottom + 60)


def place_new(a, added):
    """
    新加进来的方框放在哪里：图原来是空的就整张排好；一次来了很多个就按分层排好、整块放在原来的图下面；
    只有几个就放在和它有连线的方框旁边（被用的放下面、用别人的放上面），没有连线的放在最下面。
    """
    added_ids = {n["Id"] for n in added}
    placed = [n for n in a["Nodes"] if n["Id"] not in added_ids]
    if not added:
        return
    if not placed:
        arrange(a)
        return
    if len(added) > 12:
        pos = layered_positions(added, a["Links"])
        top = max(n["Y"] + n["H"] for n in placed) + 100
        left = min(n["X"] for n in placed)
        min_x = min(p[0] for p in pos.values())
        min_y = min(p[1] for p in pos.values())
        for n in added:
            x, y = pos[n["Id"]]
            n["X"], n["Y"] = snap(x - min_x + left), snap(y - min_y + top)
        return
    for n in added:
        here = {o["Id"]: o for o in placed}
        users = [here[l["From"]] for l in a["Links"] if l.get("To") == n["Id"] and l.get("From") in here]
        used = [here[l["To"]] for l in a["Links"] if l.get("From") == n["Id"] and l.get("To") in here]
        rel = users + used
        if rel:
            x = sum(o["X"] for o in rel) / len(rel)
            if users:
                y = max(o["Y"] + o["H"] for o in users) + 80
            else:
                y = min(o["Y"] for o in used) - n["H"] - 80
                if y < 0:
                    y = max(o["Y"] + o["H"] for o in used) + 80
        else:
            x = min(o["X"] for o in placed)
            y = max(o["Y"] + o["H"] for o in placed) + 80
        n["X"], n["Y"] = free_spot(placed, x, y, n["W"], n["H"])
        placed.append(n)


# ───────────────────────── 从代码生成：找文件 ─────────────────────────

def lang_of(name):
    ext = os.path.splitext(name)[1].lower()
    return LANGS.get(ext) or OTHER.get(ext)


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("已取消")


def _is_link(path):
    try:
        return os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path))
    except OSError:
        return True


def _dir(rel):
    return posixpath.dirname(rel) or "."


def _parent(d):
    if d == ".":
        return None
    return posixpath.dirname(d) or "."


def _join(d, *parts):
    p = posixpath.join("" if d == "." else d, *parts) if parts else d
    return p or "."


def _under(base, d):
    return base == "." or d == base or d.startswith(base + "/")


def _depth(d):
    return 0 if d == "." else d.count("/") + 1


def _walk(root, cancel, say, max_files):
    """只在 root 里面找：跳过 SKIP_DIRS、链接和联接点（不会走到别的文件夹去）、超过 1 MB 的文件；最多看 max_files 个文件。"""
    files, gomods = {}, []
    seen = big = 0
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root):
        _check(cancel)
        keep = []
        for d in sorted(dirnames, key=str.lower):
            if d.lower() in SKIP_DIRS or _is_link(os.path.join(dirpath, d)):
                continue
            keep.append(d)
        dirnames[:] = keep
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        rel_dir = "." if rel_dir in (".", "") else rel_dir
        for name in sorted(filenames, key=str.lower):
            seen += 1
            if seen > max_files:
                truncated = True
                break
            full = os.path.join(dirpath, name)
            if name == "go.mod":
                gomods.append(rel_dir)
                continue
            lang = lang_of(name)
            if lang is None or _is_link(full):
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                continue
            if size > MAX_BYTES:
                big += 1
                continue
            files[_join(rel_dir, name)] = lang
        if truncated:
            dirnames[:] = []
            break
        say(f"正在找源代码文件……已看了 {seen} 个文件")
    return {"files": files, "gomods": gomods, "seen": min(seen, max_files), "big": big, "truncated": truncated}


def _reader(root):
    def read(rel):
        try:
            with open(os.path.join(root, *rel.split("/")), "rb") as f:
                data = f.read(MAX_BYTES + 1)
        except OSError:
            return ""
        return data.decode("utf-8-sig", errors="replace")
    return read


_COMMENT_OR_STRING = re.compile(r'''@"(?:[^"]|"")*"|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n]){0,4}'|`[^`]*`|/\*.*?\*/|//[^\n]*''', re.S)


def _strip(text, keep_strings=False):
    """去掉注释（和字符串）：注释掉的 using / import 不算，字符串里的字不当成用到的名字。"""
    def repl(m):
        s = m.group(0)
        if s.startswith(("/*", "//")):
            return " " if "\n" not in s else "\n" * s.count("\n")        # 留着换行：按行找的正则还对得上
        return s if keep_strings else '""'
    return _COMMENT_OR_STRING.sub(repl, text)


_IDENT = re.compile(r"\b[A-Za-z_]\w*\b")


# ───────────────────────── 从代码生成：各种语言 ─────────────────────────

def _py_imports(src):
    """[(level, 模块名, [导入的名字])]。语法不对（比如 Python 2 的文件）时退回用正则找。"""
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _py_imports_regex(src)
    out = []
    for node in ast.walk(tree):
        if type(node).__name__ == "Import":
            for alias in node.names:
                out.append((0, alias.name, []))
        elif type(node).__name__ == "ImportFrom":
            out.append((node.level or 0, node.module or "", [x.name for x in node.names if x.name != "*"]))
    return out


_PY_FROM = re.compile(r"^\s*from\s+(\.*)([\w.]*)\s+import\s+\(?([^)\n]*)", re.M)
_PY_IMPORT = re.compile(r"^\s*import\s+([\w.,\s]+?)\s*$", re.M)


def _py_imports_regex(src):
    out = []
    for m in _PY_FROM.finditer(src):
        names = [x.strip().split(" as ")[0].strip() for x in m.group(3).split(",")]
        out.append((len(m.group(1)), m.group(2), [x for x in names if x and x != "*" and re.fullmatch(r"\w+", x)]))
    for m in _PY_IMPORT.finditer(src):
        for part in m.group(1).split(","):
            name = part.strip().split(" as ")[0].strip()
            if re.fullmatch(r"[\w.]+", name or ""):
                out.append((0, name, []))
    return out


def _python(rels, read, add, tick, lines):
    pyset = set(rels)
    pkgs = {_dir(r) for r in rels if posixpath.basename(r) == "__init__.py"}
    pydirs = {_dir(r) for r in rels}
    index = defaultdict(list)       # 点分的模块名 -> [(从哪个文件夹算起, 目标)]

    def bases(d):
        """d 和它上面那些不是包（没有 __init__.py）的文件夹：模块名可以从这里算起。"""
        parts = [] if d == "." else d.split("/")
        for i in range(len(parts) + 1):
            b = "/".join(parts[:i]) or "."
            if b not in pkgs:
                yield b, parts[i:]

    for r in rels:
        name = posixpath.basename(r)
        init = name == "__init__.py"
        stem = os.path.splitext(name)[0]
        for b, rest in bases(_dir(r)):
            mod = rest if init else rest + [stem]
            if mod:
                index[".".join(mod)].append((b, ("f", r)))
    for d in pydirs:            # 没有 __init__.py 的文件夹（命名空间包）
        if d in pkgs or d == ".":
            continue
        for b, rest in bases(_parent(d)):
            index[".".join(rest + [posixpath.basename(d)])].append((b, ("d", d)))

    def under(base, parts):
        p = _join(base, *parts) if parts else base
        if parts and p + ".py" in pyset:
            return ("f", p + ".py")
        init = _join(p, "__init__.py")
        if init in pyset:
            return ("f", init)
        if p in pydirs and parts:
            return ("d", p)
        return None

    def absolute(name, d):
        parts = [x for x in name.split(".") if x]
        for n in range(len(parts), 0, -1):
            cands = index.get(".".join(parts[:n]))
            if not cands:
                continue
            near = [c for c in cands if _under(c[0], d)]
            if near:
                return max(near, key=lambda c: _depth(c[0]))[1]
            if parts[0] in STDLIB:
                return None
            return min(cands, key=lambda c: _depth(c[0]))[1]
        return None

    for i, r in enumerate(rels):
        tick(i, len(rels), "Python")
        src = read(r)
        lines[r] = len(src.splitlines())
        d = _dir(r)
        for level, module, names in _py_imports(src):
            found = set()
            if level == 0:
                for nm in (names or [None]):
                    t = absolute(module + "." + nm if nm else module, d)
                    if t:
                        found.add(t)
            else:
                base = d
                for _ in range(level - 1):
                    base = _parent(base) if base is not None else None
                if base is None:
                    continue
                mparts = [x for x in module.split(".") if x] if module else []
                for nm in (names or [None]):
                    t = under(base, mparts + [nm]) if nm else None
                    n = len(mparts)
                    while t is None and n >= 0:
                        t = under(base, mparts[:n])
                        n -= 1
                    if t:
                        found.add(t)
            for t in found:
                if t != ("f", r):
                    add(r, t)


_JS_COMMENT = re.compile(r"/\*.*?\*/|^\s*//[^\n]*", re.S | re.M)
_JS_SPEC = re.compile(r"""(?:\bimport\s+(?:[\w*{}\s,$]+?\s+from\s+)?|\bexport\s+[\w*{}\s,$]*?\s*from\s+|\brequire\s*\(\s*|\bimport\s*\(\s*)(['"])([^'"\n]+)\1""")
JS_EXTS = [".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"]


def _js_resolve(fileset, d, spec):
    if not spec.startswith("."):
        return None         # 包名（react、lodash……）不在这个文件夹里
    p = posixpath.normpath(posixpath.join("" if d == "." else d, spec))
    if p == ".." or p.startswith("../"):
        return None
    prefix = "" if p == "." else p + "/"
    cands = [p]
    stem, ext = posixpath.splitext(p)
    if ext in (".js", ".jsx", ".mjs", ".cjs"):
        cands += [stem + e for e in (".ts", ".tsx", ".mts", ".cts")]
    cands += [p + e for e in JS_EXTS] + [prefix + "index" + e for e in JS_EXTS]
    for c in cands:
        if c in fileset:
            return c
    return None


def _javascript(rels, fileset, read, add, tick, lines):
    for i, r in enumerate(rels):
        tick(i, len(rels), "JavaScript / TypeScript")
        src = read(r)
        lines[r] = len(src.splitlines())
        text = _JS_COMMENT.sub(" ", src)
        d = _dir(r)
        found = Counter()
        for m in _JS_SPEC.finditer(text):
            t = _js_resolve(fileset, d, m.group(2).strip())
            if t and t != r:
                found[t] += 1
        for t, n in found.items():
            add(r, ("f", t), n)


_CS_NS = re.compile(r"\bnamespace\s+([A-Za-z_][\w.]*)")
_CS_TYPE = re.compile(r"\b(?:class|struct|interface|enum|record)\s+(?:(?:class|struct)\s+)?([A-Za-z_]\w*)")
_CS_USING = re.compile(r"^\s*(global\s+)?using\s+(static\s+)?(?:([A-Za-z_]\w*)\s*=\s*)?([A-Za-z_][\w.]*)\s*;", re.M)


def _typed_links(info, types_by_ns, fqn, folder_mode, add, fallback_dirs):
    """C#、Java / Kotlin 共用：看得见的命名空间（包）里有哪些类型在这个文件里出现过，就连到声明它们的文件。"""
    for r, x in info.items():
        refs = defaultdict(set)
        own = x["own"]
        for name in x["explicit"]:
            for g in fqn.get(name, ()):
                if g != r:
                    refs[g].add(name)
        for ns in x["visible"]:
            for t, gs in types_by_ns.get(ns, {}).items():
                if t in own or t not in x["ids"]:
                    continue
                for g in gs:
                    if g != r:
                        refs[g].add(t)
        hit_dirs = {_dir(g) for g in refs}
        for g, ts in refs.items():
            add(r, ("f", g), len(ts))
        if folder_mode:
            for ns in x["fallback"]:
                for d in fallback_dirs.get(ns, ()):
                    if d != _dir(r) and d not in hit_dirs:
                        add(r, ("d", d), 1)


def _csharp(rels, read, add, tick, lines, folder_mode):
    info, types_by_ns, fqn, ns_dirs = {}, defaultdict(lambda: defaultdict(list)), defaultdict(list), defaultdict(set)
    global_usings = set()
    for i, r in enumerate(rels):
        tick(i, len(rels), "C#")
        src = read(r)
        lines[r] = len(src.splitlines())
        text = _strip(src)
        spaces = [(m.start(), m.group(1)) for m in _CS_NS.finditer(text)]
        own = set()
        for m in _CS_TYPE.finditer(text):
            ns = ""
            for at, name in spaces:
                if at < m.start():
                    ns = name
            t = m.group(1)
            own.add(t)
            types_by_ns[ns][t].append(r)
            fqn[(ns + "." if ns else "") + t].append(r)
        for _, name in spaces:
            ns_dirs[name].add(_dir(r))
        usings = []
        for m in _CS_USING.finditer(text):
            if m.group(1) and not m.group(2) and not m.group(3):
                global_usings.add(m.group(4))
            usings.append((bool(m.group(2) or m.group(3)), m.group(4)))
        info[r] = {"spaces": [n for _, n in spaces], "usings": usings, "own": own, "ids": set(_IDENT.findall(text))}
    for r, x in info.items():
        visible = {""} | set(global_usings)
        for ns in x["spaces"]:
            parts = ns.split(".")
            visible |= {".".join(parts[:n]) for n in range(1, len(parts) + 1)}
        explicit, fallback = [], []
        for typed, name in x["usings"]:
            if typed:
                explicit.append(name)
            elif name in ns_dirs:
                visible.add(name)
                fallback.append(name)
        x["visible"], x["explicit"], x["fallback"] = visible, explicit, fallback
    _typed_links(info, types_by_ns, fqn, folder_mode, add, ns_dirs)


_JV_PKG = re.compile(r"^\s*package\s+([\w.]+)", re.M)
_JV_IMPORT = re.compile(r"^\s*import\s+(static\s+)?([\w.]+?)(\.\*)?(?:\s+as\s+\w+)?\s*;?\s*$", re.M)
_JV_TYPE = re.compile(r"\b(?:class|interface|object|record|enum(?!\s+class\b))\s+([A-Za-z_]\w*)")
_KT_FUN = re.compile(r"^fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)", re.M)


def _jvm(rels, read, add, tick, lines, folder_mode):
    info, types_by_pkg, fqn, pkg_dirs = {}, defaultdict(lambda: defaultdict(list)), defaultdict(list), defaultdict(set)
    for i, r in enumerate(rels):
        tick(i, len(rels), "Java / Kotlin")
        src = read(r)
        lines[r] = len(src.splitlines())
        text = _strip(src)
        m = _JV_PKG.search(text)
        pkg = m.group(1) if m else ""
        own = set(_JV_TYPE.findall(text))
        if r.endswith((".kt", ".kts")):
            own |= set(_KT_FUN.findall(text))
        for t in own:
            types_by_pkg[pkg][t].append(r)
            fqn[(pkg + "." if pkg else "") + t].append(r)
        pkg_dirs[pkg].add(_dir(r))
        imports = [(bool(m.group(1)), m.group(2), bool(m.group(3))) for m in _JV_IMPORT.finditer(text)]
        info[r] = {"pkg": pkg, "imports": imports, "own": own, "ids": set(_IDENT.findall(text))}
    for r, x in info.items():
        visible, explicit, fallback = {x["pkg"]}, [], []
        for static, name, star in x["imports"]:
            if star:
                if name in pkg_dirs:
                    visible.add(name)
                    fallback.append(name)
                elif name in fqn:
                    explicit.append(name)
                continue
            if name in fqn:
                explicit.append(name)
            elif "." in name and name.rsplit(".", 1)[0] in fqn:
                explicit.append(name.rsplit(".", 1)[0])       # import static a.b.C.m / Kotlin 里导入一个成员
            elif "." in name and name.rsplit(".", 1)[0] in pkg_dirs:
                fallback.append(name.rsplit(".", 1)[0])
        x["visible"], x["explicit"], x["fallback"] = visible, explicit, fallback
    _typed_links(info, types_by_pkg, fqn, folder_mode, add, pkg_dirs)


_GO_MOD = re.compile(r"^\s*module\s+(\S+)", re.M)
_GO_PKG = re.compile(r"^\s*package\s+(\w+)", re.M)
_GO_IMPORT_ONE = re.compile(r'^\s*import\s+(?:(\w+|\.|_)\s+)?"([^"]+)"', re.M)
_GO_IMPORT_BLOCK = re.compile(r"^\s*import\s*\((.*?)\)", re.M | re.S)
_GO_IMPORT_LINE = re.compile(r'^\s*(?:(\w+|\.|_)\s+)?"([^"]+)"', re.M)
_GO_DECL = re.compile(r"^(?:func\s+(?:\([^)]*\)\s*)?|type\s+|var\s+|const\s+)([A-Z]\w*)", re.M)
_GO_GROUP = re.compile(r"^(?:var|const|type)\s*\((.*?)^\)", re.M | re.S)
_GO_GROUP_NAME = re.compile(r"^\s+([A-Z]\w*)", re.M)


def _go(rels, gomods, read, add, tick, lines, folder_mode):
    mods = []
    for d in gomods:
        m = _GO_MOD.search(read(_join(d, "go.mod")))
        if m:
            mods.append((m.group(1).strip().strip('"'), d))
    by_dir, decls, pkg_name, texts = defaultdict(list), {}, {}, {}
    for i, r in enumerate(rels):
        tick(i, len(rels), "Go")
        src = read(r)
        lines[r] = len(src.splitlines())
        text = _strip(src, keep_strings=True)
        texts[r] = text
        d = _dir(r)
        by_dir[d].append(r)
        names = set(_GO_DECL.findall(text))
        for g in _GO_GROUP.findall(text):
            names |= set(_GO_GROUP_NAME.findall(g))
        decls[r] = names
        m = _GO_PKG.search(text)
        if m and not m.group(1).endswith("_test") and d not in pkg_name:
            pkg_name[d] = m.group(1)

    def target_dir(path):
        best = None
        for mp, md in mods:
            if (path == mp or path.startswith(mp + "/")) and (best is None or len(mp) > len(best[0])):
                best = (mp, md)
        if best is None:
            return None
        sub = path[len(best[0]):].strip("/")
        d = _join(best[1], *sub.split("/")) if sub else best[1]
        return d if d in by_dir else None

    for r, text in texts.items():
        imports = [(m.group(1), m.group(2)) for m in _GO_IMPORT_ONE.finditer(text)]
        for block in _GO_IMPORT_BLOCK.findall(text):
            imports += [(m.group(1), m.group(2)) for m in _GO_IMPORT_LINE.finditer(block)]
        for alias, path in imports:
            d = target_dir(path)
            if d is None or d == _dir(r):
                continue
            if folder_mode:
                add(r, ("d", d), 1)
                continue
            files = [g for g in by_dir[d] if not g.endswith("_test.go")] or by_dir[d]
            hits = []
            if alias not in (".", "_"):
                name = alias or pkg_name.get(d) or path.rsplit("/", 1)[-1]
                used = set(re.findall(r"\b" + re.escape(name) + r"\.([A-Z]\w*)", text))
                hits = [(g, len(decls[g] & used)) for g in files if decls[g] & used]
            for g, n in (hits or [(g, 1) for g in files]):
                add(r, ("f", g), max(1, n))
    return bool(mods)


# ───────────────────────── 从代码生成：整个流程 ─────────────────────────

def _say_throttled(progress):
    last = [0.0]

    def say(text, force=False):
        if progress is None:
            return
        now = time.time()
        if force or now - last[0] > 0.1:
            last[0] = now
            try:
                progress(text)
            except Exception:
                pass
    return say


def generated_text(langs: Counter) -> str:
    return "、".join(f"{lang} {n} 个文件" for lang, n in sorted(langs.items(), key=lambda x: (-x[1], x[0])))


def scan(folder, detail="folder", cancel=None, progress=None, max_files=MAX_FILES) -> dict:
    """
    读一个项目文件夹，认出模块和引用。detail："folder" 每个放了源代码的文件夹一个方框；"file" 每个源文件一个方框。
    返回 {"folder", "detail", "modules": [{"Path","Title","Kind","Text"}], "links": [{"From","To","Count"}]（都用 Path），
          "files", "seen", "langs", "note", "truncated", "too_many"}。cancel（threading.Event）被设上时抛 InterruptedError。
    """
    root = os.path.abspath(folder or "")
    if not folder or not os.path.isdir(root):
        raise ValueError(f"文件夹不存在：{folder}")
    detail = "file" if detail == "file" else "folder"
    folder_mode = detail == "folder"
    say = _say_throttled(progress)
    say("正在找源代码文件……", True)
    found = _walk(root, cancel, say, max_files)
    files = found["files"]
    read = _reader(root)
    edges = defaultdict(int)
    lines = {}

    def add(src, target, n=1):
        edges[(src, target)] += n

    def tick(i, total, lang):
        if i % 25 == 0:
            _check(cancel)
            say(f"正在读 {lang} 文件（{i + 1}/{total}）")

    by_lang = defaultdict(list)
    for rel, lang in sorted(files.items()):
        by_lang[lang].append(rel)
    fileset = set(files)
    _python(by_lang["Python"], read, add, tick, lines)
    _javascript(by_lang["JavaScript"] + by_lang["TypeScript"], fileset, read, add, tick, lines)
    _csharp(by_lang["C#"], read, add, tick, lines, folder_mode)
    _jvm(by_lang["Java"] + by_lang["Kotlin"], read, add, tick, lines, folder_mode)
    has_mod = _go(by_lang["Go"], found["gomods"], read, add, tick, lines, folder_mode)
    if not folder_mode:
        others = [r for r, lang in files.items() if r not in lines]
        for i, r in enumerate(others):
            tick(i, len(others), "其他")
            src = read(r)
            lines[r] = len(src.splitlines())
    _check(cancel)
    say("正在整理方框和连线……", True)

    modules, agg = [], defaultdict(int)
    if folder_mode:
        per = defaultdict(Counter)
        for rel, lang in files.items():
            per[_dir(rel)][lang] += 1
        for d in sorted(per):
            modules.append({"Path": d, "Title": ROOT_TITLE if d == "." else posixpath.basename(d), "Kind": "文件夹",
                            "Text": generated_text(per[d])})
        for (src, t), n in edges.items():
            a_, b_ = _dir(src), (t[1] if t[0] == "d" else _dir(t[1]))
            if a_ != b_ and b_ in per:
                agg[(a_, b_)] += n
    else:
        names = Counter(posixpath.basename(r).lower() for r in files)
        for rel in sorted(files):
            base = posixpath.basename(rel)
            title = base if names[base.lower()] == 1 or _dir(rel) == "." else posixpath.basename(_dir(rel)) + "/" + base
            modules.append({"Path": rel, "Title": title, "Kind": "文件", "Text": f"{files[rel]} 文件，{lines.get(rel, 0)} 行"})
        for (src, t), n in edges.items():
            if t[0] == "f" and t[1] != src and t[1] in files:
                agg[(src, t[1])] += n
    links = [{"From": f, "To": t, "Count": n} for (f, t), n in sorted(agg.items())]

    langs = Counter(files.values())
    note = [f"看了 {found['seen']} 个文件，其中源代码 {len(files)} 个" +
            (f"（{'、'.join(f'{k_} {v}' for k_, v in langs.most_common())}）" if langs else "") + "。"]
    if not files:
        note.append("这个文件夹里没找到源代码文件。")
    if found["big"]:
        note.append(f"跳过了 {found['big']} 个超过 1 MB 的文件。")
    if found["truncated"]:
        note.append(f"文件太多，只看了前 {max_files} 个。")
    if by_lang["Go"] and not has_mod:
        note.append("有 Go 文件但没找到 go.mod，Go 之间的引用认不出来。")
    too_many = len(modules) > MAX_NODES
    if too_many:
        note.append(f"会有 {len(modules)} 个方框，太多了（最多 {MAX_NODES} 个）：请改用「按文件夹」，或者选一个小一点的文件夹。")
    return {"folder": root, "detail": detail, "modules": modules, "links": links, "files": len(files), "seen": found["seen"],
            "langs": dict(langs), "note": "".join(note), "truncated": found["truncated"], "too_many": too_many}


def merge(a, result) -> dict:
    """
    把一次扫描的结果并进图里：
    - 自动方框按 Path 对上：用户改过的名称、种类、颜色、位置、说明、资料都不动；说明还是自动写的那句时才更新；
    - 新模块：加自动方框，放在和它有连线的方框旁边（图原来是空的就整张排好）；
    - 代码里没了的自动方框：不删，放进返回的 "missing" 里（调用的人问用户删不删）；
    - 自动连线按这次的结果重算（同一对方框的连线留着编号和用户改过的关系，只更新 Count）；用户画的连线不动，
      用户已经画了同一个方向的连线时不再另加一条自动的。
    返回 {"added", "updated", "missing": [编号], "links_added", "links_removed", "links"}。
    """
    normalize(a)
    auto = {}
    for n in a["Nodes"]:
        if n.get("Auto") and n.get("Path"):
            auto.setdefault(n["Path"], n)
    by_path, added, updated = {}, [], 0
    for m in result["modules"]:
        n = auto.get(m["Path"])
        if n is None:
            n = new_node(m["Title"], m["Kind"], 0, 0, Text=m["Text"], Path=m["Path"], Auto=True)
            a["Nodes"].append(n)
            added.append(n)
        elif is_generated_text(n.get("Text")) and n["Text"] != m["Text"]:
            n["Text"] = m["Text"]
            updated += 1
        by_path[m["Path"]] = n
    alive = {n["Id"] for n in by_path.values()}
    missing = [n["Id"] for n in a["Nodes"] if n.get("Auto") and n["Id"] not in alive]
    old = {(l["From"], l["To"]): l for l in a["Links"] if l.get("Auto")}
    manual = {(l["From"], l["To"]) for l in a["Links"] if not l.get("Auto")}
    new_links, kept = [], set()
    for e in result["links"]:
        f, t = by_path.get(e["From"]), by_path.get(e["To"])
        if f is None or t is None or f is t:
            continue
        key = (f["Id"], t["Id"])
        if key in manual or key in kept:
            continue
        kept.add(key)
        l = old.get(key)
        if l is None:
            new_links.append(new_link(f["Id"], t["Id"], DEFAULT_LABEL, auto=True, count=e["Count"]))
        else:
            l["Count"] = int(e["Count"])
    gone = {l["Id"] for key, l in old.items() if key not in kept}
    a["Links"] = [l for l in a["Links"] if l["Id"] not in gone] + new_links
    place_new(a, added)
    a["Source"] = {"Folder": result["folder"], "Detail": result["detail"], "Scanned": model.now_text()}
    return {"added": len(added), "updated": updated, "missing": missing, "links_added": len(new_links),
            "links_removed": len(gone), "links": len(kept)}


# ───────────────────────── 后台扫描（状态在 k.runtime["arch_scans"]） ─────────────────────────

def jobs(k):
    return k.runtime.setdefault("arch_scans", {})


def job(k, widget_id):
    return jobs(k).get(widget_id)


def start(k, widget_id, folder, detail):
    """在后台线程里扫描；进度文字、结果都写进 k.runtime["arch_scans"][方框编号]，界面自己来取（改了代码重新载入也接得上）。"""
    old = job(k, widget_id)
    if old is not None and not old.get("done"):
        return old
    entry = {"folder": folder, "detail": detail, "text": "准备扫描……", "done": False, "result": None, "error": None,
             "cancelled": False, "cancel": threading.Event(), "started": time.time()}

    def run():
        try:
            entry["result"] = scan(folder, detail, entry["cancel"], lambda t: entry.__setitem__("text", t))
        except InterruptedError:
            entry["cancelled"] = True
            entry["error"] = "已取消"
        except ValueError as e:
            entry["error"] = str(e)
        except Exception as e:
            entry["error"] = f"{type(e).__name__}：{e}"
            entry["trace"] = traceback.format_exc()
            k.report(sys.exc_info(), "从代码生成架构图")
        finally:
            entry["done"] = True
    jobs(k)[widget_id] = entry
    t = threading.Thread(target=run, name="arch-scan", daemon=True)
    entry["thread"] = t
    t.start()
    return entry


def cancel(k, widget_id):
    entry = job(k, widget_id)
    if entry is not None:
        entry["cancel"].set()


def take(k, widget_id):
    """扫完了就把结果拿走（只拿一次）；还在扫返回 None。"""
    entry = job(k, widget_id)
    if entry is None or not entry.get("done"):
        return None
    return jobs(k).pop(widget_id, None)
