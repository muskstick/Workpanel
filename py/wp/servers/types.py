"""
服务器（SSH）这一块共用的小东西（和 C# 版 Servers/ServerTypes.cs、Core/ServerProfile.cs 一样）：
- 出错时给用户看的中文说明（ServerError）、服务器身份指纹没确认 / 对不上（UnknownHostKey）；
- 服务器上的路径（Linux 写法）：normalize / combine / parent / name_of / quote；
- 把文件的字节认成文字（decode / encode），认不出来的当作二进制；
- 字节数写成人看的样子（byte_text / gb）、数字按 C# 的四舍五入写（num）；
- 一台服务器的设置还缺什么（problem）、user@host 的写法（summary）、AI 主体对服务器的权限档位。

数据都是普通 dict：
- 列目录的一项：{"name", "path", "is_dir", "is_link", "size", "modified"(时间戳)}
- 读回来的文件：{"path", "data"(bytes), "size", "modified", "truncated"}
- 命令的结果：{"exit_code", "output", "error", "timed_out", "cancelled"}
- 用量：见 link.Link.stats
"""
import time
from decimal import Decimal, ROUND_HALF_UP

from wp.core import secret


# ───────────────────────── 出错 ─────────────────────────

class ServerError(Exception):
    """连接或操作服务器失败，str(ex) 是给用户看的中文说明。"""
    is_server_error = True


class UnknownHostKey(ServerError):
    """
    服务器出示的身份指纹还没有被用户确认过（changed=False），或者和以前确认的不一样了（changed=True）。
    连接已经中止；由界面把指纹给用户看，用户确认后记到 server["HostKey"] 再重连。
    """

    def __init__(self, fingerprint, key_type, changed):
        super().__init__("服务器的身份指纹和上次不一样了。" if changed else "第一次连接这台服务器，需要先确认它的身份指纹。")
        self.fingerprint = fingerprint
        self.key_type = key_type
        self.changed = changed


# 代码重新载入后类是新的、异常对象可能还是旧类造的：判断时看属性，不用 isinstance
def is_server_error(ex) -> bool:
    return bool(getattr(ex, "is_server_error", False))


def is_unknown_host_key(ex) -> bool:
    return is_server_error(ex) and getattr(ex, "fingerprint", None) is not None


# ───────────────────────── 路径（Linux 写法） ─────────────────────────

def normalize(path) -> str:
    path = (path or "").strip().replace("\\", "/")
    if not path:
        return "/"
    parts = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def combine(folder, name) -> str:
    return normalize((folder or "").rstrip("/") + "/" + (name or ""))


def parent(path) -> str:
    path = normalize(path)
    at = path.rfind("/")
    return "/" if at <= 0 else path[:at]


def name_of(path) -> str:
    path = normalize(path)
    return "/" if path == "/" else path[path.rfind("/") + 1:]


def is_under(path, folder) -> bool:
    """path 就是 folder，或者在 folder 里面。"""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def quote(text) -> str:
    """把一段文字原样放进 Linux 命令里（整个用单引号包住），里面有什么符号都不会被当成命令的一部分。"""
    return "'" + (text or "").replace("'", "'\\''") + "'"


# ───────────────────────── 数字、大小、时间 ─────────────────────────

def num(x, places=0, trim=False) -> str:
    """按 C# 的写法写数字：四舍五入（.5 进位）。places=小数位数；trim=True 时去掉末尾的 0（C# 的 "0.#"）。"""
    try:
        d = Decimal(repr(float(x)))
    except Exception:
        return "0"
    d = d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    s = f"{d:f}"
    if trim and "." in s:
        s = s.rstrip("0").rstrip(".")
    if s.startswith("-") and s.strip("-0.") == "":
        s = s[1:]
    return s


def byte_text(n) -> str:
    """820 B、1.2 KB、3.4 MB、8 GB。"""
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{num(n / 1024.0, 1, True)} KB"
    if n < 1024 * 1024 * 1024:
        return f"{num(n / 1048576.0, 1, True)} MB"
    return f"{num(n / 1073741824.0, 1, True)} GB"


def gb(n) -> str:
    return num((n or 0) / 1073741824.0, 1, True)


def when(timestamp) -> str:
    """修改时间写成 2026-12-02 12:30。"""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(timestamp or 0)))
    except Exception:
        return ""


def percent(stats, what) -> float:
    """用量里的百分比：mem / disk / load（负载按核数折算：1 分钟平均负载等于核数时算 100%）。"""
    if what == "mem":
        return stats["mem_used"] * 100.0 / stats["mem_total"] if stats.get("mem_total") else 0.0
    if what == "disk":
        return stats["disk_used"] * 100.0 / stats["disk_total"] if stats.get("disk_total") else 0.0
    if what == "load":
        return min(100.0, stats["load1"] * 100.0 / stats["cores"]) if stats.get("cores") else 0.0
    return 0.0


# ───────────────────────── 把字节认成文字 ─────────────────────────

_BOMS = {"utf-8": b"\xef\xbb\xbf", "utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}


def _whole_utf8(d: bytes) -> int:
    """只读了文件开头一段时，末尾可能正好切在一个汉字中间：算出不含那半个字的长度。"""
    i = len(d) - 1
    back = 0
    while i >= 0 and back < 3 and (d[i] & 0xC0) == 0x80:
        i -= 1
        back += 1
    if i < 0:
        return len(d)
    need = 4 if d[i] >= 0xF0 else 3 if d[i] >= 0xE0 else 2 if d[i] >= 0xC0 else 1
    return i if len(d) - i < need else len(d)


def decode(data: bytes, truncated=False):
    """
    认不出来（二进制文件）返回 None；否则返回 {"text", "encoding", "bom", "label", "exact"}。
    exact：按认出来的编码写回去，能和原文件一个字节都不差。只有这样才允许修改，免得把文件存坏。
    truncated：只读了开头一段，末尾可能切在半个字上。
    """
    data = bytes(data or b"")
    if len(data) >= 2 and data[:2] == b"\xff\xfe":
        body = data[2:2 + ((len(data) - 2) & ~1)]
        return {"text": body.decode("utf-16-le", "surrogatepass"), "encoding": "utf-16-le", "bom": True,
                "label": "UTF-16", "exact": len(data) % 2 == 0}
    if len(data) >= 2 and data[:2] == b"\xfe\xff":
        body = data[2:2 + ((len(data) - 2) & ~1)]
        return {"text": body.decode("utf-16-be", "surrogatepass"), "encoding": "utf-16-be", "bom": True,
                "label": "UTF-16（大端）", "exact": len(data) % 2 == 0}

    start = 3 if data[:3] == b"\xef\xbb\xbf" else 0
    if b"\x00" in data[:8000]:
        return None
    length = _whole_utf8(data) if truncated else len(data)
    try:
        text = data[start:length].decode("utf-8")
        return {"text": text, "encoding": "utf-8", "bom": start > 0,
                "label": "UTF-8（带 BOM）" if start > 0 else "UTF-8", "exact": True}
    except UnicodeDecodeError:
        pass

    # 不是 UTF-8：按中文系统常见的旧编码读。读出来再写回去和原文件对不上的话，只给看、不给改
    try:
        text = data.decode("gb18030")
        exact = text.encode("gb18030") == data
    except (UnicodeDecodeError, UnicodeEncodeError):
        text = data.decode("gb18030", "replace")
        exact = False
    return {"text": text, "encoding": "gb18030", "bom": False, "label": "GB18030（中文旧编码）", "exact": exact}


def encode(text, encoding="utf-8", bom=False) -> bytes:
    """把文字按原来的编码变回字节（原来带 BOM 的还带上）。"""
    errors = "surrogatepass" if encoding.startswith("utf-16") else "strict"
    body = (text or "").encode(encoding, errors)
    return (_BOMS.get(encoding, b"") + body) if bom else body


# ───────────────────────── 一台服务器的设置 ─────────────────────────

def uses_key(server) -> bool:
    return (server or {}).get("Auth") == "key"


def port_of(server) -> int:
    try:
        return int((server or {}).get("Port") or 22)
    except (TypeError, ValueError):
        return 22


def summary(server) -> str:
    s = server or {}
    port = port_of(s)
    return f"{s.get('User') or ''}@{s.get('Host') or ''}" + ("" if port == 22 else f":{port}")


def problem(server) -> str:
    """还缺什么才能连；空字符串表示填全了。"""
    s = server or {}
    if not (s.get("Host") or "").strip():
        return "还没填地址"
    if not (s.get("User") or "").strip():
        return "还没填用户名"
    if s.get("Auth") == "key":
        return "还没选密钥文件" if not (s.get("KeyPath") or "").strip() else ""
    return "还没填密码" if not secret.get(s, "Password") else ""


def start_dir(server) -> str:
    return normalize((server or {}).get("StartDir") or "/")


# ───────────────────────── AI 主体对服务器的权限 ─────────────────────────

# 级别越往后权限越大；没有分配就是完全不能碰（和 C# 的 ServerAccess 一样，存盘写名字）
ACCESS = ["None", "ReadOnly", "Edit", "EditAndRun"]


def access_level(value) -> int:
    """把存盘的 Access（名字，或者旧数据里的数字）变成 0..3。"""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if 0 <= value < len(ACCESS) else 0
    text = str(value or "").strip()
    if text.isdigit():
        n = int(text)
        return n if 0 <= n < len(ACCESS) else 0
    for i, name in enumerate(ACCESS):
        if name.lower() == text.lower():
            return i
    return 0
