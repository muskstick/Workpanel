"""
文件工具和它们背后的“围栏”（和 C# 版 AgentTools.Files.cs 一样）：
- 文件只能在主体自己的工作目录内访问，路径先解析成绝对路径（把 Windows 的短文件名别名换回真名）再比对；
- 经过链接（可能指向外面）的路径、通常存密钥的文件（按名字、按内容）一律拒绝；
- 工作台自己的东西不管工作目录怎么设都碰不到（禁区）：数据文件夹、正在运行的 Python 代码文件夹（改了马上生效）、
  各个主体的专属文件夹、工作台自带的 Claude Code、旧版（C#）的程序和数据文件夹；服务器登录用的密钥文件、打开工作台用的 bat。
- 改文件要用户点头（除非“可以直接修改”或“完全放开”），改之前自动备份。
"""
import ctypes
import datetime
import importlib
import os
import re
import shutil
import stat
from pathlib import Path

from wp.core import model, store

MAX_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_READ_LINES = 400
MAX_LIST_ENTRIES = 500
MAX_SEARCH_HITS = 100

SKIP_DIRS = {".git", "node_modules", "bin", "obj", ".vs", ".idea", "dist", "__pycache__"}

# 这些文件通常存的是密钥，即使在工作目录里也不让 AI 读写。
SECRET_NAMES = (".env", "id_rsa", "id_ed25519", "id_ecdsa", "credentials.json")
SECRET_EXTENSIONS = (".pem", ".key", ".pfx", ".p12", ".kdbx")
# 私钥文件常见的名字：带前缀后缀的也算（比如 C1_id_ed25519、id_rsa_backup）
KEY_NAME_PARTS = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")

PRIVATE_WHY = "这是工作台给各个主体准备的专属文件夹，不允许 AI 访问。"


# ───────────────────────── 结果 ─────────────────────────

def ok(text, brief="完成"):
    return {"text": text, "is_error": False, "brief": brief}


def fail(text, brief=None):
    return {"text": text, "is_error": True, "brief": brief if brief is not None else text}


def abandoned():
    """发起请求的那一轮已经结束或被停止：确认框已经自己关掉，这个操作作废，什么都没做。"""
    return fail("这次请求已经作废：发起它的那一轮对话已经结束或被停止，确认框自动关掉了，什么都没有做。", "已作废（这一轮已结束）")


def stopped():
    """同上，用在没有弹确认框（完全放开），或者用户已经允许、之后才停下的地方。"""
    return fail("这次请求已经作废：发起它的那一轮对话已经结束或被停止，什么都没有做。", "已作废（这一轮已结束）")


def write_denied():
    return fail("用户拒绝了这次修改。请不要重试同样的修改，先问问用户想怎么做。", "用户已拒绝")


def clip(s, n):
    s = (s or "").replace("\r", "").replace("\n", " ")
    return s[:n] + "…" if len(s) > n else s


def show(path):
    return "（工作目录）" if not (path or "").strip() or path == "." else path


# ───────────────────────── 路径 ─────────────────────────

def long_path(full):
    """
    Windows 上一个文件可能还有一个“短文件名”别名（比如 .env 的别名是 ENV~1）。按名字做的检查会被别名绕过，
    所以先把路径里的别名都换回真实名字。还不存在的那几级（比如正要新建的文件）保持原样。
    """
    if os.name != "nt" or not full:
        return (full or "").rstrip("\\")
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
        missing.insert(0, os.path.basename(head))
        head = parent
    result = os.path.join(head, *missing) if missing else head
    stripped = result.rstrip("\\")
    return stripped if not stripped.endswith(":") else stripped + "\\"


def is_under(path, root):
    if not path or not root:
        return False
    p, r = path.lower(), root.lower().rstrip("\\")
    return p == r or p.startswith(r + "\\")


def canonical(path):
    try:
        p = os.path.expandvars(str(path).strip().strip('"'))
        return long_path(os.path.abspath(p).rstrip("\\"))
    except (OSError, ValueError):
        return None


def work_dir_of(a):
    """主体的工作目录（绝对路径）；没设置或不存在时返回 None，等同于没有文件权限。"""
    wd = ((a or {}).get("WorkDir") or "").strip()
    if not wd:
        return None
    try:
        full = os.path.abspath(wd)
        return long_path(full.rstrip("\\/")) if os.path.isdir(full) else None
    except (OSError, ValueError):
        return None


def external_work_dir(a):
    """外部智能体（ACP）用的工作目录：按项目文件夹自动填的不算，没有就是 None。"""
    return None if (a or {}).get("WorkDirFromProject") else work_dir_of(a)


def rel(a, full):
    root = work_dir_of(a)
    return "." if root is None or len(full) <= len(root) else full[len(root) + 1:]


def looks_like_key_name(file_name):
    """按名字看，这个文件是不是通常用来存密钥的。"""
    name = (file_name or "").lower()
    return (any(name == s or name.startswith(s + ".") for s in SECRET_NAMES)
            or any(part in name for part in KEY_NAME_PARTS)
            or os.path.splitext(name)[1] in SECRET_EXTENSIONS)


def looks_like_private_key(path):
    """文件开头就是一把私钥（不管它叫什么名字）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        return b"PRIVATE KEY-----" in head
    except OSError:
        return False


def looks_binary(path):
    with open(path, "rb") as f:
        return b"\0" in f.read(8192)


def has_utf8_bom(path):
    try:
        with open(path, "rb") as f:
            return f.read(3) == b"\xef\xbb\xbf"
    except OSError:
        return False


def read_text(path):
    """读一个文本文件（UTF-8，有 BOM 的去掉 BOM；读不懂的字节换成 �）。"""
    data = Path(path).read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8", errors="replace")


def split_lines(text):
    """按 \\r\\n、\\n、\\r 分行（最后一个换行后面没有空行），和 C# 的 ReadAllLines 一样。"""
    if not text:
        return []
    lines = re.split(r"\r\n|\n|\r", text)
    if lines and lines[-1] == "" and re.search(r"(\r\n|\n|\r)$", text):
        lines.pop()
    return lines


def write_text(path, text, bom):
    with open(path, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        f.write(text)


# ───────────────────────── 禁区 ─────────────────────────

def _claude_code_dir(k):
    """工作台自带的 Claude Code 在哪个文件夹（外部智能体那一块提供；还没有就是 None）。"""
    try:
        cc = importlib.import_module("wp.connect.claude_code")
    except ModuleNotFoundError as e:
        if e.name == "wp.connect.claude_code":
            return None
        raise
    except Exception:
        return None
    for name in ("own_exe", "own_path"):
        fn = getattr(cc, name, None)
        if fn is not None:
            try:
                exe = fn(k)
            except TypeError:
                exe = fn()
            except Exception:
                exe = None
            if exe:
                return os.path.dirname(str(exe))
    return None


def private_root(k=None):
    """
    各个主体的专属空文件夹都放在这里：外部智能体、Claude Code 主体没有工作目录可用时，就在自己那一格里干活。
    放在数据文件夹旁边（平常是 源代码\\py-agent-workspaces；测试时用 WORKPANEL_PY_DATA 另指了数据文件夹，就在它旁边）；
    和数据文件夹、代码文件夹重叠时放在本机的应用数据文件夹里。它本身也是禁区：别的 AI 碰不到，各个主体只在自己那一格里干活。
    """
    data = canonical(store.data_dir())
    program = canonical(store.PY_ROOT)
    candidate = os.path.join(os.path.dirname(data), "py-agent-workspaces") if data else None

    def clear(p):
        return p and os.path.isdir(os.path.dirname(p)) and all(
            f is None or not (is_under(p, f) or is_under(f, p)) for f in (data, program))
    if clear(candidate):
        return canonical(candidate)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return canonical(os.path.join(base, "Workpanel", "py-agent-workspaces"))


def private_folder_path(k, a):
    return os.path.join(private_root(k), (a or {}).get("Id") or "")


def private_folder(k, a):
    """这个主体的专属空文件夹，还没有就建一个。"""
    aid = (a or {}).get("Id") or ""
    if not aid.strip(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', aid):
        raise ValueError("这个主体的编号不能用作文件夹名，没法给它准备专属文件夹。")
    path = private_folder_path(k, a)
    os.makedirs(path, exist_ok=True)
    return path


def fenced_folders(k=None):
    """工作台自己的、任何 AI 都不许碰的文件夹：[(路径, 原因)]。工作目录可以把它们包在里面，但里面的东西照样碰不到。"""
    result = []

    def add(path, why):
        full = canonical(path) if path else None
        if full and all(full.lower() != f.lower() for f, _ in result):
            result.append((full, why))
    add(store.data_dir(), "这是工作台自己的数据文件夹（里面有所有主体的会话、权限设置和加密的密码），不允许 AI 访问。")
    add(store.PY_ROOT, "这是正在运行的工作台（Python 版）自己的代码文件夹：改了马上生效，所以不允许 AI 访问。")
    add(store.old_data_dir().parent, "这是旧版（C#）工作台的程序和数据文件夹（里面有所有主体的会话、权限设置和加密的密码），不允许 AI 访问。")
    cc = _claude_code_dir(k)
    if cc:
        add(cc, "这是工作台自带的 Claude Code 程序，不允许 AI 访问。")
    add(private_root(k), PRIVATE_WHY)
    return result


def is_private_fence(fence):
    return fence[1] == PRIVATE_WHY


def fence_clash(k, a, cwd):
    """
    外部智能体在 cwd 里干活会不会碰到禁区：它自己读写文件、不来逐个请求许可，重叠了就只能整个拒绝。
    返回重叠的那个禁区 (路径, 原因)，没有就是 None。它自己的专属文件夹在“专属文件夹”那个禁区里面，这一项对它不算。
    """
    cwd = canonical(cwd)
    mine = cwd is not None and cwd.lower() == canonical(private_folder_path(k, a)).lower()
    for f in fenced_folders(k):
        if mine and is_private_fence(f):
            continue
        if is_under(f[0], cwd) or is_under(cwd, f[0]):
            return f
    return None


def launcher_files():
    """打开工作台用的程序（被改掉就等于改了工作台本身）。"""
    return [store.REPO / "打开工作台.bat", store.REPO / "打开新版工作台.bat", store.REPO / "打开工作台.exe"]     # 后两个是以前的名字、C# 版的


def fenced_files(k):
    """单个的禁区文件：服务器设置里用到的私钥文件（不管叫什么名字、放在哪里），还有打开工作台用的程序。"""
    result = []
    for s in model.cfg(k).get("Servers", []):
        if (s.get("KeyPath") or "").strip():
            p = canonical(s["KeyPath"])
            if p:
                result.append(p)
    for f in launcher_files():
        p = canonical(f)
        if p:
            result.append(p)
    seen, unique = set(), []
    for p in result:
        if p.lower() not in seen:
            seen.add(p.lower())
            unique.append(p)
    return unique


def fence_of(k, full):
    """这个位置（绝对路径，已换成长文件名）是否在禁区里；是的话返回给 AI 看的原因。"""
    for path, why in fenced_folders(k):
        if is_under(full, path):
            return why
    low = full.lower()
    for f in launcher_files():
        p = canonical(f)
        if p and p.lower() == low:
            return "这是打开工作台用的程序本身，不允许 AI 读写。"
    if any(f.lower() == low for f in fenced_files(k)):
        return "这是服务器登录用的密钥文件，不允许 AI 读写。"
    return None


def resolve(k, a, relative):
    """
    把模型给的路径解析成工作目录内的绝对路径。返回 (路径, 出错原因)：
    出了工作目录、经过链接、碰到密钥文件或禁区，都返回 (None, 原因)。
    """
    root = work_dir_of(a)
    if root is None:
        return None, "还没有设置可用的工作目录。"
    try:
        joined = os.path.join(root, (relative or "").strip().replace("/", "\\"))
        full = long_path(os.path.abspath(joined).rstrip("\\"))
    except (OSError, ValueError):
        return None, "路径格式不正确。"
    if not is_under(full, root):
        return None, "这个路径在工作目录之外，不允许访问。"
    fence = fence_of(k, full)
    if fence:
        return None, fence
    # 工作目录里的“快捷方式文件夹”（链接）可能指向外面，逐级检查，遇到就拒绝。
    p = full
    while p and len(p) > len(root):
        try:
            if os.path.lexists(p):
                attrs = getattr(os.lstat(p), "st_file_attributes", 0)
                if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT or os.path.islink(p):
                    return None, "路径经过了一个链接，可能指向工作目录之外，已拒绝。"
        except OSError:
            pass
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    if looks_like_key_name(os.path.basename(full)):
        return None, "这类文件通常保存密钥，不允许 AI 读写。"
    return full, None


def inside(k, a, absolute):
    """
    别的程序（比如 Claude Code）报上来的绝对路径 → 相对工作目录的路径。出了工作目录、经过链接或属于密钥文件时返回 None：
    它们要碰哪个文件不由工作台决定，所以报来的每一个路径都要过和读文件一样的检查。
    """
    root = work_dir_of(a)
    if root is None or not (absolute or "").strip():
        return None
    try:
        full = long_path(os.path.abspath(absolute).rstrip("\\"))
    except (OSError, ValueError):
        return None
    if len(full) <= len(root) or not is_under(full, root):
        return None
    relative = full[len(root) + 1:]
    return relative if resolve(k, a, relative)[0] is not None else None


# ───────────────────────── 确认框 ─────────────────────────

def ask(k, a, what, detail, offer_all=False, all_text="本轮的文件修改都允许", cancel=None, hint=None):
    """
    AI 想动手时问用户。返回 "allow"（允许这一次）、"all"（本轮都允许）或 "deny"（拒绝、关掉框、这一轮已经不要结果了）。
    在哪个线程里调用都行（框在界面线程上弹）。
    """
    if cancel is not None and cancel.is_set():
        return "deny"
    from wp.ui import dialogs
    allow, deny = "允许这一次", "拒绝"
    buttons = (allow, all_text, deny) if offer_all else (allow, deny)
    heading = f"「{(a or {}).get('Name', '')}」{what}"
    body = detail or ""
    shown = body if len(body) <= 3000 else body[:3000] + "\n……（内容太长，完整的见“详细信息”）"
    text = heading + "\n\n" + shown + ("\n\n" + hint if hint else "")
    kwargs = {"default": deny, "danger": True, "detail": body if len(body) > 3000 else None}
    try:
        import inspect
        params = inspect.signature(dialogs.ask).parameters
        if cancel is not None and "cancel" in params:
            kwargs["cancel"] = cancel       # 这一轮结束了，确认框自己关掉、按拒绝算
        if "attention" in params:
            kwargs["attention"] = True      # AI 在等你点头：把工作台叫到前面、任务栏闪烁
    except (TypeError, ValueError):
        pass
    answer = dialogs.ask(k, "需要你的确认", text, buttons, **kwargs)
    if cancel is not None and cancel.is_set():
        return "deny"
    if answer == allow:
        return "allow"
    if offer_all and answer == all_text:
        return "all"
    return "deny"


def confirm(k, a, title, detail, cancel=None, hint=None):
    """弹确认框问用户“允许 / 拒绝”，没有“本轮都允许”——给每一次都必须单独过目的操作用（服务器、面板、新建下级）。"""
    return ask(k, a, title, detail, offer_all=False, cancel=cancel, hint=hint) != "deny"


def approve_write(k, a, ctx, title, detail):
    """改文件前需要用户点头时弹框。返回 None 表示可以改；否则返回要交回给 AI 的结果（拒绝，或这一轮已作废）。"""
    if ctx.cancel.is_set():
        return abandoned()
    if files_level(a) == "WriteAuto" or ctx.approve_all_writes:
        return None
    answer = ask(k, a, title, detail, offer_all=True, cancel=ctx.cancel)
    if ctx.cancel.is_set():
        return abandoned()
    if answer == "deny":
        return write_denied()
    if answer == "all":
        ctx.approve_all_writes = True
    return None


# ───────────────────────── 权限 ─────────────────────────

LEVELS = ("None", "ReadOnly", "WriteConfirm", "WriteAuto")


def files_level(a):
    """实际生效的文件权限：完全放开时就是“可以直接修改”。"""
    if (a or {}).get("FullLocal"):
        return "WriteAuto"
    level = (a or {}).get("CodeAccess") or "None"
    if isinstance(level, int):
        level = LEVELS[level] if 0 <= level < len(LEVELS) else "None"
    return level if level in LEVELS else "None"


def at_least(a, level):
    return LEVELS.index(files_level(a)) >= LEVELS.index(level)


def commands_allowed(a):
    return bool((a or {}).get("FullLocal") or (a or {}).get("AllowCommands"))


def commands_unconfirmed(a):
    return bool((a or {}).get("FullLocal"))


def server_unconfirmed(k, a, server):
    """用户对这台服务器“完全放开”了这个主体（改文件、运行命令都不再问）。"""
    try:
        st = importlib.import_module("wp.agents.server_tools")
    except ModuleNotFoundError as e:
        if e.name != "wp.agents.server_tools":
            raise
        st = None
    fn = getattr(st, "unconfirmed", None) if st is not None else None
    if fn is not None:
        # 服务器那一块的写法可能是 (k, agent, server) 或 (agent, server)：按它现在的参数个数调用
        try:
            import inspect
            params = [p for p in inspect.signature(fn).parameters.values()
                      if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD) and p.default is p.empty]
            return bool(fn(a, server) if len(params) == 2 else fn(k, a, server))
        except (TypeError, ValueError):
            pass            # 对不上就按下面的规矩自己算
    for g in (a or {}).get("Servers") or []:
        if g.get("ServerId") == server.get("Id"):
            access = g.get("Access")
            return (access == "EditAndRun" or access == 3) and bool(g.get("NoConfirm"))
    return False


def fully_open(k, a):
    """用户对这个主体“完全放开”了哪些地方（本机、哪几台服务器）。一个都没有就返回空列表。"""
    places = []
    if not a:
        return places
    if a.get("FullLocal"):
        places.append("本机")
    for s in model.cfg(k).get("Servers", []):
        if server_unconfirmed(k, a, s):
            places.append(f"服务器「{s.get('Name', '')}」")
    return places


def backup(k, a, path):
    """修改前把原文件存一份到 数据文件夹\\backups\\时间\\主体名\\相对路径，返回备份位置。"""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (a or {}).get("Name") or "主体").strip(" .") or "主体"
    target = store.data_dir() / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S") / name / rel(a, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    return str(target)


# ───────────────────────── 工具 ─────────────────────────

def _int(args, key):
    v = (args or {}).get(key)
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            return None
    return None


def _str(args, key):
    v = (args or {}).get(key)
    return v if isinstance(v, str) else None


def list_files(k, a, args):
    folder, error = resolve(k, a, _str(args, "path"))
    if folder is None:
        return fail(error, "已拒绝：" + error)
    if not os.path.isdir(folder):
        return fail("没有这个文件夹。", "文件夹不存在")
    entries = []
    names = sorted(os.listdir(folder), key=str.lower)
    for n in names:
        if os.path.isdir(os.path.join(folder, n)):
            entries.append(n + "\\")
    for n in names:
        p = os.path.join(folder, n)
        if os.path.isfile(p):
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            entries.append(f"{n}  （{size:,} 字节）")
    head = f"{show(rel(a, folder))} 下共 {len(entries)} 项" + (f"，只列出前 {MAX_LIST_ENTRIES} 项" if len(entries) > MAX_LIST_ENTRIES else "") + "："
    return ok(head + "\n" + "\n".join(entries[:MAX_LIST_ENTRIES]) + "\n", f"{len(entries)} 项")


MAX_IMAGE_BYTES = 40 * 1024 * 1024     # 读图片文件：再大的不读


def _read_image(k, a, path):
    """
    读的是一张图片（png、jpg、gif、webp、bmp……）：不再说“不是文本文件”，而是把图片（缩到合适的大小）附在结果里给模型看
    （见 wp.agents.runner：工具结果里的图片跟着交给模型；模型看不了图片时会去掉图片再试）。不是图片就返回 None。
    """
    attaching = importlib.import_module("wp.agents.attachments")
    ext = os.path.splitext(path)[1].lower()
    if ext not in attaching.SENDABLE and ext not in attaching.CONVERTIBLE:
        return None
    r = rel(a, path)
    if os.path.getsize(path) > MAX_IMAGE_BYTES:
        return fail(f"{r} 是一张图片，但文件超过 {MAX_IMAGE_BYTES // 1024 // 1024} MB，太大了，无法读取。", "图片太大")
    tools = importlib.import_module("wp.agents.tools")
    try:
        att = tools.on_ui(k, lambda: attaching.from_file(k, path, keep=False))     # 读图片要在界面线程（Qt）
    except (ValueError, OSError) as e:
        return fail(f"{r} 是一张图片，但打不开：{e}", "图片打不开")
    if (att or {}).get("Kind") != "image":
        return fail(f"{r} 是一张图片，但打不开（文件可能坏了）。", "图片打不开")
    out = ok(f"{r} 是一张图片，已经附在下面给你看。", "看了一张图片")
    out["images"] = [att]
    return out


def read_file(k, a, args):
    path, error = resolve(k, a, _str(args, "path"))
    if path is None:
        return fail(error, "已拒绝：" + error)
    if not os.path.isfile(path):
        return fail("没有这个文件。", "文件不存在")
    picture = _read_image(k, a, path)
    if picture is not None:
        return picture
    if os.path.getsize(path) > MAX_FILE_BYTES:
        return fail(f"文件超过 {MAX_FILE_BYTES // 1024 // 1024} MB，太大了，无法读取。", "文件太大")
    if looks_binary(path):
        return fail("这不是文本文件，无法读取。", "不是文本文件")
    if looks_like_private_key(path):
        return fail("这个文件里是一把私钥，不允许 AI 读取。", "已拒绝：是私钥")
    lines = split_lines(read_text(path))
    start = max(1, _int(args, "start_line") or 1)
    count = _int(args, "max_lines")
    count = max(1, min(2000, count if count is not None else DEFAULT_READ_LINES))
    end = min(len(lines), start + count - 1)
    r = rel(a, path)
    head = (f"{r} 共 {len(lines)} 行，下面是第 {start}–{end} 行（其余部分用 start_line 继续读）："
            if end < len(lines) or start > 1 else f"{r} 共 {len(lines)} 行：")
    body = "".join(f"{i}\t{lines[i - 1]}\n" for i in range(start, end + 1))
    return ok(head + "\n" + body, f"读了 {max(0, end - start + 1)} 行")


def search_text(k, a, args):
    folder, error = resolve(k, a, _str(args, "path"))
    if folder is None:
        return fail(error, "已拒绝：" + error)
    if not os.path.isdir(folder):
        return fail("没有这个文件夹。", "文件夹不存在")
    query = (_str(args, "query") or "").lower()
    hits, total = [], 0
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            names = os.listdir(current)
        except OSError:
            continue
        for n in names:
            p = os.path.join(current, n)
            if os.path.isdir(p):
                if n.lower() in SKIP_DIRS:
                    continue
                if resolve(k, a, rel(a, p))[0] is not None:
                    pending.append(p)
        for n in names:
            p = os.path.join(current, n)
            if not os.path.isfile(p) or resolve(k, a, rel(a, p))[0] is None:
                continue
            try:
                if os.path.getsize(p) > MAX_FILE_BYTES // 2 or looks_binary(p) or looks_like_private_key(p):
                    continue
                for number, line in enumerate(split_lines(read_text(p)), 1):
                    if query not in line.lower():
                        continue
                    total += 1
                    if len(hits) < MAX_SEARCH_HITS:
                        hits.append(f"{rel(a, p)}:{number}: {clip(line.strip(), 200)}")
            except OSError:
                pass
    if total == 0:
        return ok("没有找到。", "0 处")
    head = f"共找到 {total} 处，只列出前 {len(hits)} 处：" if total > len(hits) else f"共找到 {total} 处："
    return ok(head + "\n" + "\n".join(hits), f"{total} 处")


def write_file(k, a, args, ctx):
    path, error = resolve(k, a, _str(args, "path"))
    if path is None:
        return fail(error, "已拒绝：" + error)
    if os.path.isdir(path):
        return fail("这是一个文件夹，不能当文件写。", "目标是文件夹")
    content = _str(args, "content") or ""
    exists = os.path.isfile(path)
    r = rel(a, path)
    detail = ((f"覆盖已有文件（原文件 {os.path.getsize(path):,} 字节，会先自动备份）" if exists else "新建文件")
              + f"\n位置：{path}\n\n──── 新内容 ────\n{content}")
    bom = exists and has_utf8_bom(path)
    refused = approve_write(k, a, ctx, f"想覆盖文件 {r}" if exists else f"想新建文件 {r}", detail)
    if refused is not None:
        return refused
    saved = backup(k, a, path) if exists else None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_text(path, content, bom)
    return ok(f"已覆盖 {r}。原文件备份在：{saved}" if exists else f"已新建 {r}。",
              "已覆盖（原文件已备份）" if exists else "已新建")


def edit_file(k, a, args, ctx):
    path, error = resolve(k, a, _str(args, "path"))
    if path is None:
        return fail(error, "已拒绝：" + error)
    if not os.path.isfile(path):
        return fail("没有这个文件。新建文件请用 write_file。", "文件不存在")
    if os.path.getsize(path) > MAX_FILE_BYTES or looks_binary(path):
        return fail("文件太大或不是文本文件，无法修改。", "无法修改")
    text = read_text(path)
    old_text, new_text = _str(args, "old_text") or "", _str(args, "new_text") or ""
    if not old_text:
        return fail("old_text 不能为空。", "参数不完整")
    # 模型给的换行通常是 \n，而 Windows 文件多半是 \r\n，先对齐再比对。
    if "\r\n" in text and "\r\n" not in old_text:
        old_text = old_text.replace("\n", "\r\n")
        new_text = new_text.replace("\r\n", "\n").replace("\n", "\r\n")
    first = text.find(old_text)
    if first < 0:
        return fail("在文件里没有找到 old_text。请先 read_file 确认原文，要求一字不差。", "没找到要替换的原文")
    if text.find(old_text, first + len(old_text)) >= 0:
        return fail("old_text 在文件里出现了不止一次。请多带几行上下文，让它只匹配一处。", "原文不唯一")
    r = rel(a, path)
    detail = f"位置：{path}\n\n──── 原来 ────\n{_str(args, 'old_text')}\n\n──── 改成 ────\n{_str(args, 'new_text')}"
    updated = text[:first] + new_text + text[first + len(old_text):]
    bom = has_utf8_bom(path)
    refused = approve_write(k, a, ctx, f"想修改文件 {r}", detail)
    if refused is not None:
        return refused
    saved = backup(k, a, path)
    write_text(path, updated, bom)
    return ok(f"已修改 {r}。原文件备份在：{saved}", "已修改（原文件已备份）")
