"""
会话里发给 AI 的附件（2026-12-04 加的，C# 版没有）。

用户在会话框里点 📎、把文件拖进来、或者粘贴截图，都先变成一个“附件”（dict，跟着那条消息存在它的 Attachments 里）：
    {"Name": 显示的名字, "Kind": "image" | "text" | "file", "Path": 本机文件, "Mime": 类型, "Size": 字节数, "Source": 原来在哪}
· image：缩到长边不超过 IMAGE_SIDE 像素、不超过约 IMAGE_BYTES，另存一份到数据文件夹的 attachments 里（Path 指向这份），
  发给 AI 时原样附上让它看（模型本身要能看图）；
· text：代码、文本、表格这类文字文件，也另存一份，发的时候把内容附在话后面（太长的只带前 TEXT_CHARS 个字）；
· file：PDF、Word、压缩包这类 AI 看不了内容的，不复制，只告诉它文件在哪里（它有读文件权限时可以自己处理）。
消息的 Content 只是用户打的字；附件的内容在发给 AI 时才由 parts() 拼进去（会话里存的是路径，不是图片本身）。

parts(atts, images=True) 返回一串“中性”的片段：{"type": "text", "text"} 和 {"type": "image", "media_type", "data"(base64)}，
由 wp.connect.ai_client 换成 OpenAI / Claude 接口各自的写法，由 claude_code / acp 换成它们的写法。
from_file / from_image 要在界面线程里调用（用 Qt 读写图片）；parts 在哪个线程都行。
from_file(k, path, keep=False)：只是临时给 AI 看一眼的图片（读文件看图、汇报里带的图）不另存，缩好的图片放在 "Data"（base64）里，
"Path" 是空的——不会每看一次就在数据文件夹里多一份。
"""
import base64
import datetime
import os
import uuid
from pathlib import Path

from wp.core import store

IMAGE_SIDE = 1568           # 长边超过这么多像素的图片先缩小（Claude 建议的大小；再大模型也是先缩小再看）
IMAGE_BYTES = 3_500_000     # 存下来的图片最多这么大（Claude 接口每张图 5 MB 以内，base64 以后会大三分之一）
TEXT_BYTES = 5_000_000      # 文字文件超过这么大就不复制、不附内容，只告诉 AI 在哪里
TEXT_CHARS = 100_000        # 附在话后面的文字最多这么多个字
HISTORY_IMAGES = 6          # 以前的消息里的图片，只给 AI 带最近的这么多张（每一轮都要重发一遍，太多了又慢又贵）

SENDABLE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
CONVERTIBLE = (".bmp", ".tif", ".tiff", ".ico", ".jfif")       # 能打开、但 AI 接口不收的图片：转成 PNG 再发
TEXT_HINT = (".txt", ".md", ".csv", ".tsv", ".json", ".log", ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css",
             ".xml", ".yaml", ".yml", ".ini", ".cfg", ".toml", ".sql", ".sh", ".ps1", ".bat", ".cmd", ".c", ".h", ".cpp",
             ".hpp", ".cs", ".java", ".kt", ".go", ".rs", ".rb", ".php", ".swift", ".lua", ".r", ".vue", ".svg")


def folder() -> Path:
    """附件存在数据文件夹的 attachments\\年-月 里。"""
    return store.data_dir() / "attachments" / datetime.date.today().strftime("%Y-%m")


def _target(name, suffix=None):
    base = Path(name).stem or "附件"
    ext = suffix if suffix is not None else Path(name).suffix
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{uuid.uuid4().hex[:8]}-{base[:60]}{ext}"


def _att(name, kind, path, mime, source=""):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return {"Name": name, "Kind": kind, "Path": str(path), "Mime": mime, "Size": size, "Source": str(source or "")}


def _looks_text(path) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(8192)
    except OSError:
        return False
    if b"\0" in head:
        return False
    if path.lower().endswith(TEXT_HINT):
        return True
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as e:
        return e.start > len(head) - 4          # 只是最后一个字被截断了
    except Exception:
        return False


def read_text(path) -> str:
    """读一个文字文件：UTF-8（有没有 BOM 都行），不是的话按 GB18030（中文 Windows 上常见）读。"""
    data = Path(path).read_bytes()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode("gb18030")
        except UnicodeDecodeError:
            return data.decode("utf-8", errors="replace")


# ───────────────────────── 做成附件（界面线程） ─────────────────────────

def from_file(k, path, keep=True):
    """把一个本机文件做成附件。不行的时候抛出 ValueError，消息就是给用户看的原因。keep=False：图片不另存（见文件开头）。"""
    path = os.path.abspath(os.path.expandvars(os.path.expanduser(str(path).strip().strip('"'))))
    name = os.path.basename(path)
    if os.path.isdir(path):
        raise ValueError(f"「{name}」是一个文件夹。文件夹不能直接发，可以把里面的文件拖进来，或者在话里写上文件夹的位置。")
    if not os.path.isfile(path):
        raise ValueError(f"找不到这个文件：{path}")
    ext = os.path.splitext(path)[1].lower()
    if ext in SENDABLE or ext in CONVERTIBLE:
        from PySide6 import QtGui
        img = QtGui.QImage(path)
        if not img.isNull():
            return _save_image(img, name, path, ext) if keep else _image_in_memory(img, name, path, ext)
    size = os.path.getsize(path)
    if size <= TEXT_BYTES and _looks_text(path):
        target = _target(name)
        target.write_bytes(Path(path).read_bytes())
        return _att(name, "text", target, "text/plain", path)
    # 别的文件：AI 看不了内容，只告诉它在哪里
    return _att(name, "file", path, "", path)


def from_image(k, img, name="截图.png"):
    """把一张图片（QImage，比如粘贴的截图）做成附件。"""
    if img is None or img.isNull():
        raise ValueError("剪贴板里的图片是空的。")
    return _save_image(img, name, "", "")


def _save_image(img, name, source, ext):
    """缩到合适的大小另存一份。原图本来就合适（格式对、不太大）就原样复制，GIF 的动画也留着。"""
    from PySide6 import QtCore, QtGui
    w, h = img.width(), img.height()
    small_enough = max(w, h) <= IMAGE_SIDE
    if source and ext in SENDABLE and small_enough and os.path.getsize(source) <= IMAGE_BYTES:
        target = _target(name)
        target.write_bytes(Path(source).read_bytes())
        return _att(name, "image", target, SENDABLE[ext], source)
    if not small_enough:
        img = img.scaled(IMAGE_SIDE, IMAGE_SIDE, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                         QtCore.Qt.TransformationMode.SmoothTransformation)
    # 有透明的存 PNG；照片一类存 JPEG（小得多）。PNG 还是太大就改存 JPEG
    if img.hasAlphaChannel():
        target = _target(name, ".png")
        img.save(str(target), "PNG")
        if os.path.getsize(target) <= IMAGE_BYTES:
            return _att(_shown_name(name, ".png"), "image", target, "image/png", source)
        target.unlink()
        flat = QtGui.QImage(img.size(), QtGui.QImage.Format.Format_RGB32)
        flat.fill(QtGui.QColor("white"))
        p = QtGui.QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        img = flat
    for quality in (90, 80, 65, 50):
        target = _target(name, ".jpg")
        img.save(str(target), "JPEG", quality)
        if os.path.getsize(target) <= IMAGE_BYTES or quality == 50:
            return _att(_shown_name(name, ".jpg"), "image", target, "image/jpeg", source)
        target.unlink()


def _image_in_memory(img, name, source, ext):
    """和 _save_image 一样缩小、挑格式，只是不存文件：图片放在 "Data"（base64）里。"""
    from PySide6 import QtCore, QtGui

    def encode(image, fmt, quality=-1):
        data = QtCore.QByteArray()
        buf = QtCore.QBuffer(data)
        buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
        image.save(buf, fmt, quality)
        buf.close()
        return bytes(data)

    def made(shown, mime, data):
        return {"Name": shown, "Kind": "image", "Path": "", "Mime": mime, "Size": len(data), "Source": str(source or ""),
                "Data": base64.b64encode(data).decode("ascii")}
    w, h = img.width(), img.height()
    small_enough = max(w, h) <= IMAGE_SIDE
    if source and ext in SENDABLE and small_enough and os.path.getsize(source) <= IMAGE_BYTES:
        return made(name, SENDABLE[ext], Path(source).read_bytes())
    if not small_enough:
        img = img.scaled(IMAGE_SIDE, IMAGE_SIDE, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                         QtCore.Qt.TransformationMode.SmoothTransformation)
    if img.hasAlphaChannel():
        data = encode(img, "PNG")
        if len(data) <= IMAGE_BYTES:
            return made(_shown_name(name, ".png"), "image/png", data)
        flat = QtGui.QImage(img.size(), QtGui.QImage.Format.Format_RGB32)
        flat.fill(QtGui.QColor("white"))
        p = QtGui.QPainter(flat)
        p.drawImage(0, 0, img)
        p.end()
        img = flat
    for quality in (90, 80, 65, 50):
        data = encode(img, "JPEG", quality)
        if len(data) <= IMAGE_BYTES or quality == 50:
            return made(_shown_name(name, ".jpg"), "image/jpeg", data)


def _shown_name(name, ext):
    stem = Path(name).stem or "图片"
    return name if name.lower().endswith(ext) else stem + ext


# ───────────────────────── 发给 AI 的样子（哪个线程都行） ─────────────────────────

def label(att) -> str:
    """附件在会话框里显示的一小段字。"""
    kind = att.get("Kind")
    icon = "🖼" if kind == "image" else "📄" if kind == "text" else "📎"
    return f"{icon} {att.get('Name') or '附件'}" + ("（只发位置）" if kind == "file" else "")


def has_images(atts) -> bool:
    return any((a or {}).get("Kind") == "image" for a in atts or [])


def parts(atts, images=True):
    """附件发给 AI 的样子：中性的片段列表（见文件开头）。images=False：图片只写一句“之前发过”，不带图片本身。"""
    out = []
    for a in atts or []:
        if not isinstance(a, dict):
            continue
        name, kind, path = a.get("Name") or "附件", a.get("Kind"), a.get("Path") or ""
        if kind == "image":
            if not images:
                out.append({"type": "text", "text": f"[附件：图片「{name}」（之前发过，这里不再附上）]"})
                continue
            try:
                data = a.get("Data") or base64.b64encode(Path(path).read_bytes()).decode("ascii")
            except OSError:
                out.append({"type": "text", "text": f"[附件：图片「{name}」——这张图片的文件已经找不到了]"})
                continue
            out.append({"type": "text", "text": f"[附件：图片「{name}」]"})
            out.append({"type": "image", "media_type": a.get("Mime") or "image/png", "data": data})
        elif kind == "text":
            try:
                text = read_text(path)
            except OSError:
                out.append({"type": "text", "text": f"[附件：文件「{name}」——文件已经找不到了]"})
                continue
            cut = len(text) > TEXT_CHARS
            if cut:
                text = text[:TEXT_CHARS]
            out.append({"type": "text", "text": f"[附件：文件「{name}」的内容{'（太长，只附了开头 ' + str(TEXT_CHARS) + ' 个字）' if cut else ''}]\n"
                                                f"{text}\n[附件「{name}」到此为止]"})
        else:
            out.append({"type": "text", "text": f"[附件：文件「{name}」，在 {a.get('Source') or path}。这种文件不能直接发给你看；"
                                                "你有读文件、运行命令的权限时，可以自己去处理它，没有的话请告诉用户。]"})
    return out


def as_text(atts) -> str:
    """只能发文字的地方（比如不收图片的外部智能体）：附件写成一段字，图片只说它存在哪里。"""
    lines = []
    for a in atts or []:
        if isinstance(a, dict) and a.get("Kind") == "image":
            lines.append(f"[附件：图片「{a.get('Name') or '图片'}」，存在 {a.get('Path') or a.get('Source')}。这里没法把图片直接交给你看；"
                         "你能读图片文件的话可以自己打开它。]")
        else:
            lines += [p["text"] for p in parts([a]) if p["type"] == "text"]
    return "\n\n".join(lines)
