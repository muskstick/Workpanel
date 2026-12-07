"""
聊天气泡里 AI 回答的排版：把 Markdown 的符号变成对应的样式，不再把符号原样摆出来。
认的写法：**粗体**、*斜体*、~~删除线~~、`代码`、[文字](https://…) 链接、![说明](图片路径) 图片；# 标题；
- / * / • 列表、1. / 1、 编号列表、- [ ] 待办；| 表格 |；``` 代码块 ```；> 引用；--- 分隔线。认不出的照原样显示。

图片：本机上找得到的图片文件显示成一张小图（最大 THUMB_W × THUMB_H），点一下用系统默认的看图程序打开原图；
相对路径按 base（这位 AI 的工作目录）找。小图做一次就记住（按路径、修改时间、大小），流式输出时不会反复读大图。

输出的是 Qt 富文本（QLabel 能显示的那部分 HTML，样式只用 Qt 支持的写法）。流式输出时每来一段字都会重新排一次：
没写完的符号（比如只有开头的 **）先照原样显示，写完了自然就变成样式；代码块没写完时，后面的都先当代码显示。
"""
import base64
import html
import os
import re

from PySide6 import QtCore, QtGui

from wp.ui import theme

LIMIT = 40000           # 再长就不排版了，照原样显示（流式输出时每一段都要重新排，太长会卡）
CODE_BG = "#F1F3F7"     # 代码块的底色
INLINE_BG = "#EBEEF4"   # 行内代码的底色
HEAD_BG = "#F3F5F9"     # 表头的底色
MONO = "Consolas, 'Cascadia Mono', 'Courier New', monospace"
THUMB_W, THUMB_H = 220, 160     # 回答里的图片显示成这么大的小图（和用户附上的图片一样）
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
MAX_IMAGE_BYTES = 40 * 1024 * 1024     # 再大的图不读（只显示文字）
_THUMBS = {}                    # (路径, 修改时间, 大小) → (data: 地址, 宽, 高)
_ctx = {"base": None}           # 这次排版的相对路径从哪里找

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)\s*$")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_HR = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")
_BULLET = re.compile(r"^(\s*)([-*+•·])\s+(.*)$")
_NUMBER = re.compile(r"^(\s*)(\d{1,3})(?:[.)]\s+|、\s*)(.*)$")       # “1.5 倍”不算；“1、”后面可以不空格
_QUOTE = re.compile(r"^\s{0,3}>\s?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_TASK = re.compile(r"^\[([ xX])\]\s+(.*)$")
# 有这些写法才排版；一句普通的话照原样显示（和以前完全一样）
_MARKUP = re.compile(r"(\*\*|__|~~|`|\[[^\]]+\]\(https?://|!\[[^\]\n]*\]\([^)\n]+\))"
                     r"|^\s{0,3}(#{1,6}\s|>|[-*+•·]\s|\d{1,3}(?:[.)]\s|、)|\|.*\||:?-{2,}:?\s*\||([-*_])(\s*\3){2,}\s*$)",
                     re.MULTILINE)


def has_markup(text) -> bool:
    """这段字里有没有要排版的 Markdown 写法。"""
    return bool(text) and len(text) <= LIMIT and _MARKUP.search(text) is not None


# ───────────────────────── 一行里面：粗体、斜体、代码、链接 ─────────────────────────

def _code_span(code):
    return (f'<span style="font-family:{MONO}; background-color:{INLINE_BG}; font-size:9pt;">'
            f"&nbsp;{html.escape(code, quote=False)}&nbsp;</span>")


# ![说明](路径)：路径可以用 <> 括起来（里面有空格时）
IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)<>\n]+?)>?\s*\)")


def image_file(path_text, base=None):
    """![说明](路径) 里的路径 → 本机上真有的图片文件的完整路径；找不到、不是图片就是 None。"""
    p = (path_text or "").strip().strip('"').strip("'")
    if p.lower().startswith("file:"):
        p = QtCore.QUrl(p).toLocalFile() or p[5:].lstrip("/")
    if not p or re.match(r"^[a-z][a-z0-9+.-]*://", p, re.I):
        return None
    p = os.path.expanduser(p)
    if not os.path.isabs(p):
        if not base:
            return None
        p = os.path.join(base, p)
    p = os.path.normpath(p)
    if os.path.splitext(p)[1].lower() not in IMAGE_EXTS or not os.path.isfile(p):
        return None
    return p


def _thumb(path):
    """图片 → 缩小的小图（data: 地址, 宽, 高）。读不了就是 None。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime_ns, st.st_size)
    if key in _THUMBS:
        return _THUMBS[key]
    out = None
    if st.st_size <= MAX_IMAGE_BYTES:
        reader = QtGui.QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and size.width() > 0 and size.height() > 0:
            scale = min(1.0, THUMB_W / size.width(), THUMB_H / size.height())
            reader.setScaledSize(QtCore.QSize(max(1, round(size.width() * scale)), max(1, round(size.height() * scale))))
        img = reader.read()
        if not img.isNull():
            if img.width() > THUMB_W or img.height() > THUMB_H:
                img = img.scaled(THUMB_W, THUMB_H, QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                                 QtCore.Qt.TransformationMode.SmoothTransformation)
            data = QtCore.QByteArray()
            buf = QtCore.QBuffer(data)
            buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
            img.save(buf, "PNG")
            buf.close()
            out = ("data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii"), img.width(), img.height())
    if len(_THUMBS) > 200:
        _THUMBS.clear()
    _THUMBS[key] = out
    return out


def _image_html(alt, path_text) -> str:
    path = image_file(path_text, _ctx["base"])
    thumb = _thumb(path) if path else None
    if not thumb:
        what = html.escape(alt or path_text, quote=False)
        return f'<span style="color:{theme.SUB};">［图片：{what}（找不到或打不开）］</span>'
    uri, w, h = thumb
    url = QtCore.QUrl.fromLocalFile(path).toString(QtCore.QUrl.ComponentFormattingOption.FullyEncoded).replace('"', "%22")
    cap = f'<br><span style="color:{theme.SUB}; font-size:8pt;">{html.escape(alt, quote=False)}</span>' if alt.strip() else ""
    return f'<a href="{url}"><img src="{uri}" width="{w}" height="{h}"></a>{cap}'


def inline(s) -> str:
    """一行里的写法变成样式。先把 `代码`、图片收起来（里面的符号不算），再转义 HTML，最后换上粗体、斜体……"""
    codes = []

    def keep(m):
        codes.append(_code_span(m.group(2)))
        return f"\x00{len(codes) - 1}\x00"
    s = re.sub(r"(`+)(.+?)\1", keep, s)

    def picture(m):
        codes.append(_image_html(m.group(1), m.group(2)))
        return f"\x00{len(codes) - 1}\x00"
    s = IMAGE.sub(picture, s)
    s = html.escape(s, quote=False)

    def link(m):
        url = m.group(2).replace('"', "%22")
        return f'<a href="{url}" style="color:{theme.ACCENT}; text-decoration:none;">{m.group(1)}</a>'
    s = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", link, s)
    s = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r'<b>\1</b>', s)
    s = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r'<b>\1</b>', s)
    s = re.sub(r"(?<!\*)\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?!\*)", r"<i>\1</i>", s)     # 紧挨着汉字也算（和 Markdown 一样）
    s = re.sub(r"(?<!\w)_(?=[^\s_])([^_\n]+?)(?<=[^\s_])_(?!\w)", r"<i>\1</i>", s)
    s = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", s)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], s)


# ───────────────────────── 一块一块：标题、列表、表格、代码块、引用 ─────────────────────────

def _code_block(lines) -> str:
    body = html.escape("\n".join(lines), quote=False) or "&nbsp;"
    return (f'<table cellspacing="0" cellpadding="8" width="100%" style="background-color:{CODE_BG}; margin-top:2px; margin-bottom:8px;">'
            f'<tr><td><pre style="font-family:{MONO}; font-size:9pt; white-space:pre-wrap; margin:0;">{body}</pre></td></tr></table>')


def _heading(level, text) -> str:
    size = {1: 13, 2: 12, 3: 11}.get(level, 10)
    return f'<p style="margin-top:8px; margin-bottom:4px; font-size:{size}pt; font-weight:600;">{inline(text)}</p>'


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def _table(head, sep, rows) -> str:
    aligns = []
    for c in _cells(sep):
        c = c.strip()
        aligns.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "left")
    n = len(_cells(head))
    out = [f'<table cellspacing="0" cellpadding="5" border="1" style="border-collapse:collapse; border-color:{theme.LINE};'
           ' border-style:solid; margin-top:2px; margin-bottom:8px;">']

    def row(cells, tag):
        cells = (cells + [""] * n)[:n]
        bg = f' style="background-color:{HEAD_BG};"' if tag == "th" else ""
        out.append("<tr>" + "".join(f'<{tag} align="{aligns[i] if i < len(aligns) else "left"}"{bg}>{inline(c)}</{tag}>'
                                    for i, c in enumerate(cells)) + "</tr>")
    row(_cells(head), "th")
    for r in rows:
        row(_cells(r), "td")
    out.append("</table>")
    return "".join(out)


def _list(items) -> str:
    """items：[(缩进, 有序吗, 编号, 内容)]。缩进越多套得越深（Qt 用 -qt-list-indent 表示第几层）。"""
    out, levels = [], []            # levels：每一层的 (缩进, 有序吗)
    for indent, ordered, number, text in items:
        while levels and indent < levels[-1][0]:
            levels.pop()
        if not levels or indent > levels[-1][0] or levels[-1][1] != ordered:
            if levels and indent == levels[-1][0]:
                levels.pop()
            levels.append((indent, ordered))
        depth = len(levels)
        task = _TASK.match(text)
        if task:
            text = ("☑ " if task.group(1).strip() else "☐ ") + task.group(2)
        style = "decimal" if ordered else ("disc", "circle", "square")[(depth - 1) % 3]
        start = f' start="{number}"' if ordered else ""
        tag = "ol" if ordered else "ul"
        out.append(f'<{tag}{start} style="margin-top:0; margin-bottom:0; -qt-list-indent:{depth}; list-style-type:{style};">'
                   f"<li>{inline(text)}</li></{tag}>")
    return "".join(out) + '<p style="margin:0; font-size:3pt;">&nbsp;</p>'


def _quote(lines) -> str:
    return (f'<table cellspacing="0" cellpadding="0" style="margin-top:2px; margin-bottom:8px;"><tr>'
            f'<td width="3" style="background-color:{theme.LINE};"></td>'
            f'<td style="padding-left:10px; color:{theme.SUB};">{_to_html(chr(10).join(lines))}</td></tr></table>')


def to_html(text, base=None) -> str:
    """
    整段 Markdown → Qt 富文本。普通的几行字之间的换行照样保留（聊天里一行一行写的话不合并成一段）。
    base：图片的相对路径从这个文件夹找（这位 AI 的工作目录）；不给就只认完整路径。
    """
    if base is None:
        return _to_html(text)
    before = _ctx["base"]
    _ctx["base"] = base
    try:
        return _to_html(text)
    finally:
        _ctx["base"] = before


def _to_html(text) -> str:
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, para = [], []

    def flush():
        if para:
            out.append('<p style="margin-top:0; margin-bottom:6px;">' + "<br>".join(inline(x) for x in para) + "</p>")
            para.clear()

    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        fence = _FENCE.match(line)
        if fence:
            flush()
            mark = fence.group(1)
            close = re.compile(r"^\s{0,3}" + re.escape(mark[0]) + "{" + str(len(mark)) + r",}\s*$")
            body, i = [], i + 1
            while i < n and not close.match(lines[i]):
                body.append(lines[i])
                i += 1
            out.append(_code_block(body))
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        heading = _HEADING.match(line)
        if heading:
            flush()
            out.append(_heading(len(heading.group(1)), heading.group(2)))
            i += 1
            continue
        if _HR.match(line):
            flush()
            out.append("<hr>")
            i += 1
            continue
        if "|" in line and i + 1 < n and "-" in lines[i + 1] and _TABLE_SEP.match(lines[i + 1]):
            flush()
            head, sep, rows, i = line, lines[i + 1], [], i + 2
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(lines[i])
                i += 1
            out.append(_table(head, sep, rows))
            continue
        if _QUOTE.match(line):
            flush()
            quoted = []
            while i < n and _QUOTE.match(lines[i]):
                quoted.append(_QUOTE.match(lines[i]).group(1))
                i += 1
            out.append(_quote(quoted))
            continue
        if _BULLET.match(line) or _NUMBER.match(line):
            flush()
            items = []
            while i < n:
                cur = lines[i]
                b, num = _BULLET.match(cur), _NUMBER.match(cur)
                if b and not _HR.match(cur):
                    items.append((len(b.group(1).expandtabs(4)), False, 0, b.group(3)))
                elif num:
                    items.append((len(num.group(1).expandtabs(4)), True, int(num.group(2)), num.group(3)))
                elif cur.strip() and cur[:1] in (" ", "\t") and items:
                    ind, o, no, t = items[-1]           # 缩进的续行：接在上一项后面
                    items[-1] = (ind, o, no, t + "\n" + cur.strip())
                elif not cur.strip() and i + 1 < n and (_BULLET.match(lines[i + 1]) or _NUMBER.match(lines[i + 1])):
                    pass                                # 项之间的空行：列表还没完
                else:
                    break
                i += 1
            out.append(_list([(ind, o, no, t.replace("\n", "\x01")) for ind, o, no, t in items]).replace("\x01", "<br>"))
            continue
        para.append(line)
        i += 1
    flush()
    return "".join(out)
