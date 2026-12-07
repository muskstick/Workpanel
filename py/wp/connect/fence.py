"""
外部智能体（Claude Code、ACP）用到的“文件夹规矩”：工作目录、专属空文件夹、工作台自己的禁区（同 C# AgentTools.Files 里的那几样）。

文件工具那一块（wp.agents.tools_files）也有同样的规矩；它在的时候，禁区清单、专属文件夹、备份都以它的为准，
这里的实现只在它还没搬过来时顶上（数据文件夹 + py 代码文件夹 + 自带的 Claude Code + 各主体的专属文件夹）。
"""
import ctypes
import datetime
import os
import shutil
from pathlib import Path

from wp.core import model, store

SECRET_NAMES = (".env", "id_rsa", "id_ed25519", "id_ecdsa", "credentials.json")
SECRET_EXTENSIONS = (".pem", ".key", ".pfx", ".p12", ".kdbx")
KEY_NAME_PARTS = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
PRIVATE_WHY = "这是工作台给各个主体准备的专属文件夹，不允许 AI 访问。"
LEVELS = {"None": 0, "ReadOnly": 1, "WriteConfirm": 2, "WriteAuto": 3}


def _tf():
    """文件工具那一块（另一个人写的）；还没有就是 None。"""
    try:
        from wp.agents import tools_files
        return tools_files
    except ModuleNotFoundError as e:
        if e.name in ("wp.agents", "wp.agents.tools_files"):
            return None
        raise


def _theirs(name, *args):
    """调用文件工具那一块的同名函数；没有这个函数（或调法对不上）返回 (False, None)。"""
    mod = _tf()
    fn = getattr(mod, name, None) if mod is not None else None
    if fn is None:
        return False, None
    try:
        return True, fn(*args)
    except TypeError:
        return False, None


# ───────────────────────── 主体的权限（同 C# Agent.Files / Commands / CommandsUnconfirmed） ─────────────────────────

def files_level(agent) -> int:
    """看文件、改文件的档位：0 没有，1 只能查看，2 改之前问，3 直接改。“本机完全放开”算 3。"""
    if agent.get("FullLocal"):
        return 3
    return LEVELS.get(agent.get("CodeAccess") or "None", 0)


def commands(agent) -> bool:
    return bool(agent.get("FullLocal") or agent.get("AllowCommands"))


def commands_unconfirmed(agent) -> bool:
    return bool(agent.get("FullLocal"))


# ───────────────────────── 路径 ─────────────────────────

def long_path(full: str) -> str:
    """把路径里的 Windows 短文件名别名（ENV~1 之类）换回真实名字；还不存在的那几级保持原样。"""
    full = str(full)
    if os.name != "nt":
        return full.rstrip("\\/") or full
    missing = []
    head = full
    get = ctypes.windll.kernel32.GetLongPathNameW
    while head:
        buf = ctypes.create_unicode_buffer(1024)
        n = get(head, buf, 1024)
        if 0 < n < 1024:
            head = buf.value
            break
        parent = os.path.dirname(head)
        if not parent or parent == head:
            break
        missing.append(os.path.basename(head))
        head = parent
    for part in reversed(missing):
        head = os.path.join(head, part)
    return head.rstrip("\\") if len(head) > 3 else head


def canonical(path):
    if not path:
        return None
    try:
        return long_path(os.path.abspath(os.path.expandvars(str(path).strip().strip('"'))).rstrip("\\"))
    except (OSError, ValueError):
        return None


def is_under(path, root) -> bool:
    if not path or not root:
        return False
    p, r = str(path).lower(), str(root).lower().rstrip("\\")
    return p == r or p.startswith(r + "\\")


def work_dir_of(agent):
    """主体的工作目录（绝对路径）；没设置或不存在时返回 None，等同于没有文件权限。"""
    ok, value = _theirs("work_dir_of", agent)
    if ok:
        return value
    wd = (agent.get("WorkDir") or "").strip()
    if not wd:
        return None
    try:
        full = os.path.abspath(wd)
        return long_path(full.rstrip("\\/")) if os.path.isdir(full) else None
    except (OSError, ValueError):
        return None


def external_work_dir(agent):
    """外部智能体（ACP）用的工作目录：按项目文件夹自动填的不算（WorkDirFromProject），没有就是 None。"""
    ok, value = _theirs("external_work_dir", agent)
    if ok:
        return value
    return None if agent.get("WorkDirFromProject") else work_dir_of(agent)


def looks_like_key_name(file_name) -> bool:
    name = (file_name or "").lower()
    return (any(name == s or name.startswith(s + ".") for s in SECRET_NAMES)
            or any(p in name for p in KEY_NAME_PARTS)
            or os.path.splitext(name)[1] in SECRET_EXTENSIONS)


# ───────────────────────── 禁区 ─────────────────────────

def program_dir() -> str:
    return canonical(store.PY_ROOT)


def private_root(k) -> str:
    """各个主体的专属空文件夹都放在这里：数据文件夹旁边的 py-agent-workspaces（不在数据文件夹、程序文件夹里面）。"""
    ok, value = _theirs("private_root", k)
    if ok and value:
        return str(value)
    data = canonical(store.data_dir())
    program = program_dir()

    def clear(p):
        return p is not None and os.path.isdir(os.path.dirname(p)) and all(
            f is None or not (is_under(p, f) or is_under(f, p)) for f in (data, program))

    candidate = canonical(os.path.join(os.path.dirname(data), "py-agent-workspaces")) if data else None
    if not clear(candidate):
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        candidate = canonical(os.path.join(local, "Workpanel", "py-agent-workspaces"))
    return candidate


def private_folder_path(k, agent) -> str:
    ok, value = _theirs("private_folder_path", k, agent)
    if ok and value:
        return str(value)
    return os.path.join(private_root(k), agent.get("Id") or "")


def private_folder(k, agent) -> str:
    """这个主体的专属空文件夹，还没有就建一个。"""
    ok, value = _theirs("private_folder", k, agent)
    if ok and value:
        return str(value)
    aid = agent.get("Id") or ""
    if not aid.strip(".") or any(ch in aid for ch in '<>:"/\\|?*'):
        raise RuntimeError("这个主体的编号不能用作文件夹名，没法给它准备专属文件夹。")
    path = private_folder_path(k, agent)
    os.makedirs(path, exist_ok=True)
    return path


def fenced_folders(k):
    """工作台自己的、任何 AI 都不许碰的文件夹：[(路径, 原因)]。"""
    ok, value = _theirs("fenced_folders", k)
    if ok and value is not None:
        out = []
        for item in value:
            if isinstance(item, (tuple, list)):
                out.append((canonical(item[0]) or str(item[0]), item[1] if len(item) > 1 else ""))
            else:
                out.append((canonical(item) or str(item), ""))
        return out
    found = []

    def add(path, why):
        full = canonical(path) if path else None
        if full and all(f[0].lower() != full.lower() for f in found):
            found.append((full, why))

    add(store.data_dir(), "这是工作台自己的数据文件夹（里面有所有主体的会话、权限设置和加密的密码），不允许 AI 访问。")
    add(store.PY_ROOT, "这是工作台程序（Python 代码）所在的文件夹，不允许 AI 访问。")
    try:
        from wp.connect import claude_code
        own = claude_code.own_exe(k)
        if own:
            add(os.path.dirname(own), "这是工作台自带的 Claude Code 程序，不允许 AI 访问。")
    except Exception:
        pass
    add(private_root(k), PRIVATE_WHY)
    return found


LAUNCHERS = ("打开工作台.bat", "打开新版工作台.bat")      # 现在的名字（本机、分享包里都是它，见 wp/core/share.py）；以前的名字


def launcher_files():
    """打开工作台用的文件（被改掉就等于改了工作台本身）：存在的那几个。"""
    return [canonical(store.REPO / name) for name in LAUNCHERS if (store.REPO / name).exists()]


def launcher_file():
    files = launcher_files()
    return files[0] if files else None


def fenced_files(k):
    """单个的禁区文件：服务器设置里用到的私钥文件，还有打开工作台用的那个文件。"""
    ok, value = _theirs("fenced_files", k)
    if ok and value is not None:
        return [canonical(v) or str(v) for v in value]
    out = []
    for s in model.cfg(k).get("Servers") or []:
        p = canonical(s.get("KeyPath")) if (s.get("KeyPath") or "").strip() else None
        if p and p.lower() not in (x.lower() for x in out):
            out.append(p)
    for exe in launcher_files():
        if exe and exe.lower() not in (x.lower() for x in out):
            out.append(exe)
    return out


def fence_of(k, full):
    """这个位置（绝对路径，已换成长文件名）是否在禁区里；是的话返回给 AI 看的原因。"""
    ok, value = _theirs("fence_of", k, full)
    if ok:
        return value
    for path, why in fenced_folders(k):
        if is_under(full, path):
            return why or "这是工作台自己的文件夹，不允许 AI 访问。"
    if any(exe and exe.lower() == str(full).lower() for exe in launcher_files()):
        return "这是打开工作台用的程序本身，不允许 AI 读写。"
    if any(f.lower() == str(full).lower() for f in fenced_files(k)):
        return "这是服务器登录用的密钥文件，不允许 AI 读写。"
    return None


def fence_clash(k, agent, cwd):
    """外部智能体在 cwd 里干活会不会碰到禁区：返回 (路径, 原因) 或 None。它自己的专属文件夹那一项对它不算。"""
    ok, value = _theirs("fence_clash", k, agent, cwd)
    if ok:
        return tuple(value) if value else None
    mine = str(cwd).lower() == private_folder_path(k, agent).lower()
    for path, why in fenced_folders(k):
        if mine and why == PRIVATE_WHY:
            continue
        if is_under(path, cwd) or is_under(cwd, path):
            return (path, why)
    return None


def is_private_fence(fence) -> bool:
    ok, value = _theirs("is_private_fence", fence)
    if ok:
        return bool(value)
    return bool(fence) and fence[1] == PRIVATE_WHY


# ───────────────────────── 别的程序报上来的路径 ─────────────────────────

def resolve(k, agent, relative):
    """相对工作目录的路径 → 绝对路径；出了工作目录、经过链接、碰到禁区或密钥文件返回 (None, 原因)。"""
    root = work_dir_of(agent)
    if root is None:
        return None, "还没有设置可用的工作目录。"
    try:
        full = long_path(os.path.abspath(os.path.join(root, (relative or "").strip().replace("/", "\\"))).rstrip("\\"))
    except (OSError, ValueError):
        return None, "路径格式不正确。"
    if not is_under(full, root):
        return None, "这个路径在工作目录之外，不允许访问。"
    why = fence_of(k, full)
    if why:
        return None, why
    p = full
    while p and len(p) > len(root):
        try:
            if os.path.lexists(p) and (os.path.islink(p) or _is_reparse(p)):
                return None, "路径经过了一个链接，可能指向工作目录之外，已拒绝。"
        except OSError:
            pass
        p = os.path.dirname(p)
    if looks_like_key_name(os.path.basename(full)):
        return None, "这类文件通常保存密钥，不允许 AI 读写。"
    return full, None


def _is_reparse(path) -> bool:
    try:
        return bool(os.lstat(path).st_file_attributes & 0x400)
    except (OSError, AttributeError):
        return False


def inside(k, agent, absolute):
    """别的程序报上来的绝对路径 → 相对工作目录的路径；出了工作目录、经过链接、属于禁区或密钥文件时返回 None。"""
    ok, value = _theirs("inside", k, agent, absolute)
    if ok:
        return value
    root = work_dir_of(agent)
    if root is None or not (absolute or "").strip():
        return None
    try:
        full = long_path(os.path.abspath(absolute).rstrip("\\"))
    except (OSError, ValueError):
        return None
    if len(full) <= len(root) or not is_under(full, root):
        return None
    relative = full[len(root) + 1:]
    got, _ = resolve(k, agent, relative)
    return relative if got else None


def backup(k, agent, path):
    """修改前把原文件存一份到 数据文件夹\\backups\\时间\\主体名\\相对路径，返回备份位置。"""
    ok, value = _theirs("backup", k, agent, path)
    if ok:
        return value
    root = work_dir_of(agent) or ""
    rel = path[len(root) + 1:] if root and is_under(path, root) and len(path) > len(root) else os.path.basename(path)
    target = Path(store.data_dir()) / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S") / \
        (agent.get("Name") or "AI") / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)
    return str(target)
