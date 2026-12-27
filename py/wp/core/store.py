"""
设置和数据的读写。数据文件夹里的 config.json，格式和 C# 版工作台一样（字段名、加密方式都一样）。

数据文件夹：源代码最外层的 py-data（和 C# 版的 dist\\data 分开，用户选的“新版单独一份”）。
第一次打开时，把 C# 版现在的数据（dist\\data）整份复制过来，之后两边各改各的。
环境变量 WORKPANEL_PY_DATA 可以指到别的文件夹（测试用）。
"""
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from wp.core import model, templates

PY_ROOT = Path(__file__).resolve().parents[2]       # py/
REPO = PY_ROOT.parent                               # 源代码最外层
CURRENT_VERSION = 2


def data_dir() -> Path:
    custom = os.environ.get("WORKPANEL_PY_DATA")
    return Path(custom) if custom else REPO / "py-data"


def config_path() -> Path:
    return data_dir() / "config.json"


def old_data_dir() -> Path:
    """C# 版工作台的数据（第一次打开时从这里复制一份）。"""
    return REPO / "dist" / "data"


# ───────────────────────── 读 ─────────────────────────

def load(k):
    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = config_path()
    moved = False
    if not path.exists() and not os.environ.get("WORKPANEL_PY_DATA") and (old_data_dir() / "config.json").exists():
        _copy_in(old_data_dir(), folder)
        moved = True
    c = {}
    if path.exists():
        try:
            c = json.loads(path.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            # 设置文件坏了：留一份备份，用全新的设置启动（和 C# 版一样）
            try:
                shutil.copyfile(path, str(path) + ".broken")
            except OSError:
                pass
            k.report(sys.exc_info(), "读取设置（已另存为 config.json.broken，用全新的设置启动）")
            c = {}
    k.state["config"] = c
    k.state["copied_from_old"] = str(old_data_dir()) if moved else ""
    ensure(k)


def _copy_in(src: Path, dst: Path):
    """把 C# 版的数据整份复制过来（不复制它的更新包、临时文件和它自带的 Claude Code）。config.json 最后复制。"""
    skip = {"updates", "tmp", "claude-code", "config.json"}
    for item in src.iterdir():
        if item.name.lower() in skip or item.name.endswith(".part"):
            continue
        target = dst / item.name
        try:
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)
        except OSError:
            pass
    shutil.copy2(src / "config.json", dst / "config.json")
    try:
        (dst / "从C#版复制过来.txt").write_text(
            f"{time.strftime('%Y-%m-%d %H:%M')} 从 {src} 复制了一份。之后新版（Python）和旧版（C#）各用各的，互不影响。\n",
            encoding="utf-8-sig")
    except OSError:
        pass


def ensure(k):
    """读进来的设置可能是旧的、缺东西的：补齐（和 C# 版 Store.Load 一样）。"""
    c = k.state["config"]
    c.setdefault("Version", CURRENT_VERSION)
    for key, default in (("DefaultAiId", ""), ("ViewAllDescendants", True), ("ShowThinking", True), ("DirectorId", ""),
                         ("RequireReview", True), ("SendBackLimit", 10), ("SendBackUnlimited", False), ("MaxSteps", 200),
                         ("ServersSectionAdded", False), ("SchedulesSectionAdded", False), ("TeamSplit", False),
                         ("SourceDir", "")):
        if c.get(key) is None:
            c[key] = default
    for key in ("Projects", "Schedules", "Ais", "Agents", "McpServers", "Servers", "Sections"):
        if not isinstance(c.get(key), list):
            c[key] = []
    if not isinstance(c.get("Window"), dict):
        c["Window"] = {}
    if not isinstance(c.get("CodeEditor"), dict):
        c["CodeEditor"] = {}
    ce = c["CodeEditor"]
    for key, default in (("Theme", "浅色"), ("Colors", {}), ("FontSize", 13), ("LineNumbers", True), ("WordWrap", False),
                         ("HighlightLine", True), ("CheckSyntax", True), ("AskBeforeSaveWithErrors", True)):
        if ce.get(key) is None:
            ce[key] = default
    c["SendBackLimit"] = max(0, min(1000, int(c.get("SendBackLimit") or 0)))
    try:
        c["MaxSteps"] = max(0, min(100000, int(c.get("MaxSteps"))))        # 一轮最多连续用几次工具，0 = 不限（见 runner.max_steps）
    except (TypeError, ValueError):
        c["MaxSteps"] = 200
    for t in c["Schedules"]:
        t.setdefault("Days", [])
    for s in c["Sections"]:
        if not isinstance(s.get("Widgets"), list):
            s["Widgets"] = []
        s.setdefault("Id", model.new_id())
        for w in s["Widgets"]:
            w.setdefault("Id", model.new_id())
            for key in ("Stickies", "Todos", "Steps"):
                if not isinstance(w.get(key), list):
                    w[key] = []
            for key in ("Title", "Text", "AgentId", "ServerId", "AiId", "WorkflowInput"):
                if w.get(key) is None:
                    w[key] = ""
    for a in c["Agents"]:
        for key in ("Messages", "ExtraViewIds", "TalkIds", "McpServerIds", "Servers"):
            if not isinstance(a.get(key), list):
                a[key] = []
        for key in ("Name", "Role", "AiId", "ParentId", "ProjectId", "WorkDir", "AcpSessionId", "AcpSessionAi"):
            if a.get(key) is None:
                a[key] = ""
        a.setdefault("CodeAccess", "None")

    if not c["Agents"]:
        _seed_agents(c)
    if not c["Sections"]:
        c["Sections"] += [templates.overview(), templates.team(), templates.workflow("写作工作流", sample=True), templates.todo("待办")]
    kinds = lambda: {model.kind_of(w) for s in c["Sections"] for w in s["Widgets"]}
    if not c["ServersSectionAdded"]:
        if "Server" not in kinds():
            c["Sections"].append(templates.servers("服务器"))
        c["ServersSectionAdded"] = True
    if not c["SchedulesSectionAdded"]:
        if "Schedule" not in kinds():
            c["Sections"].append(templates.schedules("定时任务"))
        c["SchedulesSectionAdded"] = True
    if not c["TeamSplit"]:      # 很旧的设置：AI 团队还是一个大方框，拆成三个（只拆一次）
        for s in c["Sections"]:
            templates.split_team(s)
        c["TeamSplit"] = True
    # 以前的版本里“每个项目一个栏目”：只有团队方框的去掉，放了别的方框的变回普通栏目（和 C# 版 Projects.Repair 一样）
    for s in list(c["Sections"]):
        if s.get("ProjectId"):
            if all(model.is_team(model.kind_of(w)) for w in s["Widgets"]):
                c["Sections"].remove(s)
            else:
                s["ProjectId"] = ""
    # 项目：清掉指向不存在的东西的编号（由「AI 团队」那一块负责；还没搬过来时跳过）
    try:
        from wp.agents import projects
        projects.repair(k)
    except ImportError:
        pass
    upgrade(k)                  # 放在整理编号之后：旧的「最上层的团队」变成普通项目时，看到的已经是干净的数据
    _refresh_default(c)


def upgrade(k) -> bool:
    """
    后来加的功能给每份设置补一次（加过就记下来，用户删掉了也不再加回来）。读设置时、以及代码重新载入后画界面时都会调用，
    所以正开着的工作台改了代码也能马上补上。补了东西返回 True（调用方负责存盘）。
    """
    c = k.state["config"]
    changed = False
    for s in c.get("Sections", []):
        for w in s.get("Widgets", []):
            if model.kind_of(w) == "Arch" and not isinstance(w.get("Arch"), dict):
                w["Arch"] = model.new_arch()
                changed = True
    if not c.get("ArchSectionAdded"):        # 2026-12-02：「架构图」栏目
        if not any(model.kind_of(w) == "Arch" for s in c.get("Sections", []) for w in s.get("Widgets", [])):
            c.setdefault("Sections", []).append(templates.arch("架构图"))
        c["ArchSectionAdded"] = True
        changed = True
    if not c.get("ProjectArchSectionAdded"):     # 2026-12-05：用户要的「栏目架构图」，每个 AI 项目一张架构图
        if not any(model.kind_of(w) == "ProjectArch" for s in c.get("Sections", []) for w in s.get("Widgets", [])):
            c.setdefault("Sections", []).append(templates.project_arch("栏目架构图"))
        c["ProjectArchSectionAdded"] = True
        changed = True
    if not c.get("ProjectArchChatAdded"):        # 2026-12-05：「栏目架构图」右边加一个只能选这个项目的 AI 的聊天方框
        for s in c.get("Sections", []):
            ws = s.get("Widgets") or []
            pa = next((w for w in ws if model.kind_of(w) == "ProjectArch"), None)
            if pa is None or any(model.kind_of(w) == "Chat" and w.get("ProjectOnly") for w in ws):
                continue
            if len(ws) == 1 and int(pa.get("W") or 0) >= 20:
                pa["W"] = 16                   # 只有架构图、占满整行：让出右边 8 格
                ws.append(templates.project_chat(16, int(pa.get("Row") or 0), 8, int(pa.get("H") or 16)))
            else:
                chat = templates.project_chat(0, 0, 8, 16)
                if templates.try_place(s, chat):
                    ws.append(chat)
        c["ProjectArchChatAdded"] = True
        changed = True
    if not c.get("SingleArchSection"):           # 2026-12-05：用户只要一个架构图栏目——跟着 AI 项目的那个
        if any(model.kind_of(w) == "ProjectArch" for s in c.get("Sections", []) for w in s.get("Widgets", [])):
            for s in list(c.get("Sections", [])):
                ws = s.get("Widgets") or []
                # 只去掉“只放着空的普通架构图”的栏目；画过东西的一律不动
                if ws and all(model.kind_of(w) == "Arch" and _blank_arch(w) for w in ws):
                    c["Sections"].remove(s)
        c["SingleArchSection"] = True
        changed = True
    try:                                    # 2026-12-04：旧的「最上层的团队」变成一个普通项目（只做一次）
        from wp.agents import projects
        if projects.upgrade_top(k):
            changed = True
    except ImportError:
        pass
    return changed


def _blank_arch(w) -> bool:
    """普通的架构图方框里什么都没画（没有方框、没有连线）。"""
    a = w.get("Arch")
    return not isinstance(a, dict) or (not a.get("Nodes") and not a.get("Links"))


def _seed_agents(c):
    lead = model.new_agent("总管", X=230.0, Y=40.0, Role="负责理解我的需求、安排分工、把关结果。复杂的事先拆开，再交给合适的下级去做。")
    writer = model.new_agent("写作助手", ParentId=lead["Id"], X=70.0, Y=190.0, Role="负责写作、润色、整理资料。")
    coder = model.new_agent("编程助手", ParentId=lead["Id"], X=390.0, Y=190.0, Role="负责阅读、优化和修改代码。动手修改前先说明打算改什么。")
    c["Agents"] += [lead, writer, coder]


def _refresh_default(c):
    ais = c["Ais"]
    if ais and all(a.get("Id") != c.get("DefaultAiId") for a in ais):
        c["DefaultAiId"] = ais[0]["Id"]


# ───────────────────────── 写 ─────────────────────────

_save_lock = threading.Lock()
_encode = json.JSONEncoder(ensure_ascii=False).encode
WRITE_DEPTH = 4             # 这几层以内一项一行地写（设置 → Agents → 每个主体 → Messages），再往里每一项整个编成一行
RETRY_MS = 5000             # 存失败了过多久再试


def write_json(path, value):
    """
    把设置边编边写进文件（2026-12-23）。以前先 json.dumps 成一整段再写：聊天记录多了 config.json 有二十几 MB，
    里面有 emoji 时 Python 的字符串每个字占 4 字节，一次保存要临时占一百六七十 MB，电脑内存紧的时候就报 MemoryError
    （而且在界面线程上，一次卡半秒）。现在一项一项编、一项一项写，只占一两 MB，也快一倍；读回来和以前完全一样。
    外面几层照样缩进（每条聊天记录一行），所以还能看、能比较。
    """
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        _write(f.write, value, 0)


def _write(put, value, depth):
    pad = "\n" + "  " * (depth + 1)
    if depth < WRITE_DEPTH and isinstance(value, dict) and value and all(isinstance(x, str) for x in value):
        put("{")
        first = True
        for key, item in value.items():
            put(("" if first else ",") + pad + _encode(key) + ": ")
            _write(put, item, depth + 1)
            first = False
        put("\n" + "  " * depth + "}")
    elif depth < WRITE_DEPTH and isinstance(value, list) and value:
        put("[")
        first = True
        for item in value:
            put(("" if first else ",") + pad)
            _write(put, item, depth + 1)
            first = False
        put("\n" + "  " * depth + "]")
    else:
        put(_encode(value))


def save(k):
    """把设置写回 config.json（先写临时文件再替换，写到一半断电也不会坏）。可以在任何线程里调用：都转到界面线程去写，
    免得后台线程在写的时候，界面正好在改设置。
    存失败了（比如电脑内存不够）：过 RETRY_MS 再试一次；接连失败只报第一次，不每次都往「问题」栏和 errors.log 里加一条。"""
    if threading.get_ident() != k.main_thread:
        k.ui(lambda: save(k))
        return
    c = k.state.get("config")
    if c is None:
        return
    folder = data_dir()
    tmp = config_path().with_suffix(".json.tmp")
    with _save_lock:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            write_json(tmp, c)
            os.replace(tmp, config_path())
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            failing = k.runtime.get("save_failing")
            if not failing:
                k.runtime["save_failing"] = True
                k.report(sys.exc_info(), f"保存设置（没存上，{RETRY_MS // 1000} 秒后会自动再试；改动都还在，没有丢）")
            _retry(k)
            return
    if k.runtime.pop("save_failing", None):
        try:
            k.window.toast("设置又能保存了：刚才没存上的改动都已经存好。")
        except Exception:
            pass


def _retry(k):
    if k.runtime.get("save_retry"):
        return
    try:
        from PySide6 import QtCore
    except Exception:
        return
    k.runtime["save_retry"] = True

    def again():
        k.runtime.pop("save_retry", None)
        save(k)
    QtCore.QTimer.singleShot(RETRY_MS, again)


def save_soon(k, ms=800):
    """过一小会儿再存（打字这类一直在改的地方用，免得每按一个键都写一次盘）。"""
    timers = k.runtime.setdefault("save_timer", [])
    if timers:
        timers[0].start(ms)
        return
    from PySide6 import QtCore
    timer = QtCore.QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(lambda: save(k))
    timers.append(timer)
    timer.start(ms)


def backup_panel(k) -> str:
    """AI 改面板之前，把整份设置存一份到 panel-backups（保留最近 20 份），返回备份的位置。存不成会抛出来。"""
    folder = data_dir() / "panel-backups"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"config-{time.strftime('%Y%m%d-%H%M%S')}-{int(time.time() * 1000) % 1000:03d}.json"
    write_json(target, k.state["config"])
    for old in sorted(folder.glob("config-*.json"), reverse=True)[20:]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(target)


def audit(k, agent, action, outcome):
    """AI 每一次动用权限（看会话、读写文件、运行命令、派活）都记一行（和 C# 版同一个格式）。"""
    try:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        name = (agent or {}).get("Name", "") if isinstance(agent, dict) else (agent or "")
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{name}\t{str(action).replace(chr(10), ' ')}\t{str(outcome).replace(chr(10), ' ')}"
        with open(folder / "audit.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
