"""
「AI 明细」的说明文字要用到的权限事实（和 C# 版 AgentTools / ServerTools / ClaudeCode 里同名的几个函数一样）：
工作目录、工作台自己的禁区、给每个主体的专属文件夹、哪里完全放开了、对每台服务器的权限。

真正把关的是 AI 引擎那一块（wp.agents.tools_files、wp.agents.tools_team、wp.agents.server_tools、wp.connect.claude_code）。
它们有同名函数时用它们的，免得两边说法不一样；还没搬过来、或者调用出错时，用这里照 C# 版写的。这里只读，不改任何东西。
"""
import importlib
import os
from pathlib import Path

from wp.core import model, store

MAX_DEPTH = 4                           # 派活最多往下转几层（C# AgentTools.MaxDepth）
CODE_LEVELS = ["None", "ReadOnly", "WriteConfirm", "WriteAuto"]
SERVER_LEVELS = ["None", "ReadOnly", "Edit", "EditAndRun"]

DATA_WHY = "这是工作台自己的数据文件夹（里面有所有主体的会话、权限设置和加密的密码），不允许 AI 访问。"
PROGRAM_WHY = "这是工作台程序所在的文件夹，不允许 AI 访问。工作台的源代码在别处，改源代码不需要碰这里。"
PRIVATE_WHY = "这是工作台给各个主体准备的专属文件夹，不允许 AI 访问。"

_MISSING = object()


FILES = "wp.agents.tools_files"
SERVERS = "wp.agents.server_tools"


def _delegate(module, name, *args):
    """别的块里有这个函数就用它的；没有或出错返回 _MISSING。"""
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError:
        return _MISSING
    except Exception:
        return _MISSING
    fn = getattr(mod, name, None)
    if not callable(fn):
        return _MISSING
    try:
        return fn(*args)
    except Exception:
        return _MISSING


def max_depth():
    try:
        mod = importlib.import_module("wp.agents.tools_team")
        value = getattr(mod, "MAX_DEPTH", None)
        if isinstance(value, int) and value > 0:
            return value
    except Exception:
        pass
    return MAX_DEPTH


# ───────────────────────── 主体自己的几项 ─────────────────────────

def level_index(value, levels):
    """枚举存成字符串（"WriteAuto"）；旧的设置里万一是数字也认。"""
    if isinstance(value, int):
        return max(0, min(len(levels) - 1, value))
    try:
        return levels.index(str(value or "None"))
    except ValueError:
        return 0


def code_level(a) -> int:
    """用户在下拉框里选的文件权限（0..3）。"""
    return level_index((a or {}).get("CodeAccess"), CODE_LEVELS)


def files(a) -> int:
    """实际生效的文件权限：完全放开时就是“可以直接修改”。"""
    return 3 if (a or {}).get("FullLocal") else code_level(a)


def commands(a) -> bool:
    return bool((a or {}).get("FullLocal") or (a or {}).get("AllowCommands"))


def commands_unconfirmed(a) -> bool:
    return bool((a or {}).get("FullLocal"))


def ai_of(k, a):
    return model.find_ai(k, (a or {}).get("AiId"))


def is_external(k, a) -> bool:
    """由外部智能体（DSH 这类 ACP 程序）驱动：用的是对方自己的工具，工作台只能在它来请求许可时回答。"""
    ai = ai_of(k, a)
    return model.is_external(ai) and not model.is_claude_code(ai)


def is_claude_code(k, a) -> bool:
    return model.is_claude_code(ai_of(k, a))


def supports_tools(ai) -> bool:
    return bool((ai or {}).get("SupportsTools", True))


# ───────────────────────── 文件夹 ─────────────────────────

def _canonical(path):
    try:
        text = os.path.expandvars(str(path).strip().strip('"'))
        return os.path.abspath(text).rstrip("\\/") or None
    except Exception:
        return None


def is_under(path, root) -> bool:
    if not path or not root:
        return False
    p, r = os.path.normcase(str(path)), os.path.normcase(str(root))
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def work_dir_of(k, a):
    """主体的工作目录（绝对路径）；没设置或不存在时返回 None，等同于没有文件权限。"""
    got = _delegate(FILES, "work_dir_of", a)
    if got is not _MISSING:
        return got
    text = ((a or {}).get("WorkDir") or "").strip()
    if not text:
        return None
    full = _canonical(text)
    return full if full and os.path.isdir(full) else None


def external_work_dir(k, a):
    """外部智能体（ACP）用的工作目录：按项目文件夹自动填的不算，没有就是 None。"""
    return None if (a or {}).get("WorkDirFromProject") else work_dir_of(k, a)


def private_root(k):
    got = _delegate(FILES, "private_root", k)
    if got is not _MISSING and got:
        return str(got)
    data = _canonical(store.data_dir())
    program = _canonical(store.PY_ROOT)
    candidate = str(Path(data).parent / "agent-workspaces") if data else None

    def clear(p):
        return p and os.path.isdir(os.path.dirname(p)) and all(
            f is None or not (is_under(p, f) or is_under(f, p)) for f in (data, program))
    if clear(candidate):
        return _canonical(candidate)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return _canonical(os.path.join(base, "Workpanel", "agent-workspaces"))


def private_folder_path(k, a) -> str:
    """这个主体的专属空文件夹（只算出路径，不创建）。"""
    got = _delegate(FILES, "private_folder_path", k, a)
    if got is not _MISSING and got:
        return str(got)
    return os.path.join(private_root(k), (a or {}).get("Id") or "")


def fenced_folders(k):
    """工作台自己的、任何 AI 都不许碰的文件夹：[(路径, 原因)]。"""
    got = _delegate(FILES, "fenced_folders", k)
    if got is not _MISSING and isinstance(got, list):
        return got
    out = []

    def add(path, why):
        full = _canonical(path) if path else None
        if full and all(os.path.normcase(f[0]) != os.path.normcase(full) for f in out):
            out.append((full, why))
    add(store.data_dir(), DATA_WHY)
    add(store.PY_ROOT, PROGRAM_WHY)
    add(private_root(k), PRIVATE_WHY)
    return out


def is_private_fence(fence) -> bool:
    if not fence:
        return False
    got = _delegate(FILES, "is_private_fence", fence)
    return bool(got) if got is not _MISSING else fence[1] == PRIVATE_WHY


def fence_clash(k, a, cwd):
    """外部智能体在 cwd 里干活会不会碰到禁区；返回重叠的那个禁区 (路径, 原因)，没有就是 None。"""
    if not cwd:
        return None
    got = _delegate(FILES, "fence_clash", k, a, cwd)
    if got is not _MISSING:
        return got
    mine = os.path.normcase(cwd) == os.path.normcase(private_folder_path(k, a))
    for f in fenced_folders(k):
        if mine and is_private_fence(f):
            continue
        if is_under(f[0], cwd) or is_under(cwd, f[0]):
            return f
    return None


def fence_of(k, full):
    """这个位置是否在工作台的禁区里；是的话返回原因。"""
    got = _delegate(FILES, "fence_of", k, full)
    if got is not _MISSING:
        return got
    for path, why in fenced_folders(k):
        if is_under(full, path):
            return why
    return None


def source_dir(k):
    """工作台源代码所在的文件夹（设置里指定的，或者自己找到的）；找不到是 None。"""
    def has_project(d):
        try:
            return d and (Path(d) / "Workpanel.csproj").exists()
        except OSError:
            return False
    chosen = (model.cfg(k).get("SourceDir") or "").strip()
    if chosen:
        full = _canonical(chosen)
        return full if has_project(full) else None
    repo = _canonical(store.REPO)
    return repo if has_project(repo) else None


# ───────────────────────── 服务器 ─────────────────────────

def _grant(a, server):
    for g in (a or {}).get("Servers") or []:
        if g.get("ServerId") == (server or {}).get("Id"):
            return g
    return None


def access_of(a, server) -> int:
    """它对这台服务器的权限（0..3：不能用 / 只能看 / 改文件 / 改文件和运行命令）。"""
    got = _delegate(SERVERS, "access_of", a, server)
    if isinstance(got, int):
        return got
    g = _grant(a, server)
    if g and g.get("By"):
        # 上级 AI 分的：跟着那位上级走（见 wp.agents.server_tools.access_of）
        try:
            from wp import kernel
            return int(importlib.import_module(SERVERS).access_of(kernel.current(), a, server))
        except Exception:
            return 0
    return level_index(g.get("Access"), SERVER_LEVELS) if g else 0


def unconfirmed(a, server) -> bool:
    """对这台服务器“完全放开”了：只在“可以改文件、运行命令”这一档上才算数。"""
    got = _delegate(SERVERS, "unconfirmed", a, server)
    if isinstance(got, bool):
        return got
    g = _grant(a, server)
    return bool(g) and level_index(g.get("Access"), SERVER_LEVELS) == 3 and bool(g.get("NoConfirm"))


def granted(k, a):
    """分配给它的服务器（已经删掉的服务器不算）：[(服务器, 权限 0..3)]。"""
    return [(s, access_of(a, s)) for s in model.cfg(k)["Servers"] if access_of(a, s) > 0]


FULL_TEXT = "完全放开（改文件、运行命令都直接执行，不再经过用户确认；改文件前仍会备份）"
ACCESS_TEXTS = ["不能用", "只能查看（含固定的只读安全巡检）", "可以改文件（每次修改要用户确认）", "可以改文件、运行命令（每次都要用户确认）"]


def access_text(a, server) -> str:
    return FULL_TEXT if unconfirmed(a, server) else ACCESS_TEXTS[access_of(a, server)]


def fully_open(k, a):
    """用户对这个主体“完全放开”了哪些地方（本机、哪几台服务器）；一个都没有就是空列表。"""
    places = []
    if a is None:
        return places
    if a.get("FullLocal"):
        places.append("本机")
    places += [f"服务器「{s.get('Name')}」" for s in model.cfg(k)["Servers"] if unconfirmed(a, s)]
    return places


def full_text(k, a) -> str:
    """这个主体哪些地方完全放开了，一句话；都没有就是空字符串。"""
    places = fully_open(k, a)
    return "" if not places else f"对{'、'.join(places)}完全放开：改文件、运行命令都不会再问你。"


def setup_warning(k, a):
    """
    本机权限配得不对的地方：返回 (方框上的短字, 详细说明)，没有就是 ("", "")。
    - 开了改文件 / 运行命令（或完全放开）却没选工作目录，或者选的文件夹不在了：这些工具一样都不会给它，它只能聊天；
    - 工作目录是整个盘：它能碰这个盘上所有的文件。
    由外部智能体（ACP）驱动的不看这一条：它们用自己的工具，不靠工作目录。
    """
    if a is None or is_external(k, a) or not (files(a) >= 1 or commands(a)):
        return "", ""
    raw = (a.get("WorkDir") or "").strip()
    d = work_dir_of(k, a)
    if d is None:
        if raw:
            return "⚠ 目录不在了", (f"工作目录 {raw} 找不到了（被删了、改了名，或者那个盘没接上）：改文件、运行命令的工具一样都不会给它，"
                                  "它只能聊天。到「AI 明细」→「本机」里重新选一个文件夹。")
        return "⚠ 没选工作目录", ("开了改文件 / 运行命令的权限，但没选工作目录：这些工具一样都不会给它，它只能聊天。"
                                "到「AI 明细」→「本机」里选一个文件夹。")
    drive, rest = os.path.splitdrive(os.path.normpath(d))
    if drive and rest in ("\\", "/", ""):
        letter = drive.rstrip(":").upper()
        return f"⚠ 整个{letter}盘", (f"工作目录是整个 {letter} 盘：它能碰这个盘上所有的文件（工作台自己的文件夹除外）"
                                    + ("，而且已经完全放开，改动都不会先问你" if a.get("FullLocal") else "") +
                                    "。只给它项目所在的那个文件夹更稳妥。")
    return "", ""


def claude_tools_for(k, a):
    """Claude Code 驱动时交给它的内置工具（和 C# ClaudeCode.ToolsFor 一样）。"""
    got = _delegate("wp.connect.claude_code", "tools_for", a)
    if isinstance(got, list):
        return got
    tools = []
    if work_dir_of(k, a) is None:
        return tools
    if files(a) >= 1:
        tools += ["Read", "Glob", "Grep"]
    if files(a) >= 2:
        tools += ["Edit", "Write", "NotebookEdit"]
    if commands(a):
        tools += ["Bash", "PowerShell"]
    return tools
