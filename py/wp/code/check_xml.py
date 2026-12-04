"""
XML 的检查（同 C# CodeCheck.Xml.cs 的意思）。C# 用 .NET 的 XmlReader；这里用 Python 自带的 expat（真正的 XML 解析器，说有错就一定有错）。
- 不读外部 DTD、外部实体（不碰文件也不连网）；DOCTYPE 里自己声明的实体照常认；
- 实体展开太多（“十亿笑”这类实体炸弹）expat 自己会拦下，这时不查；
- expat 的英文说法太笼统（"not well-formed"），按出错的地方看一眼文字，换成具体的中文说法。
"""
import re
import xml.parsers.expat as expat

from wp.code import issues

E = expat.errors.codes          # 说法 → 编号


def _code(name):
    return E.get(getattr(expat.errors, name, ""), -1)


NAME_START = re.compile(r"[A-Za-z_:À-\U000EFFFF]")
NAME = re.compile(r"[A-Za-z0-9_:.\-·À-\U000EFFFF]+")


def _name_at(text, k):
    m = NAME.match(text, k)
    return m.group(0) if m else ""


def check(text, cancel=None):
    if not text.strip():
        return issues.clean()
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError:
        return issues.skipped("文字里有无法识别的字符，没有检查语法")
    # 编码按 UTF-8（文字已经是解码过的）；namespace_separator：顺便查没有声明的前缀（和 .NET 一样）
    p = expat.ParserCreate("UTF-8", " ")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    opened = []             # 还没关上的标签：(位置)
    state = {"external": False, "root": False}

    def doctype(name, sysid, pubid, has_internal):
        state["external"] = bool(sysid or pubid)

    def start(name, attrs):
        state["root"] = True
        opened.append((p.CurrentLineNumber, p.CurrentColumnNumber + 1))     # 出错时才换算成位置（每次都算会很慢）

    def end(name):
        if opened:
            opened.pop()

    p.StartDoctypeDeclHandler = doctype
    p.StartElementHandler = start
    p.EndElementHandler = end
    p.ExternalEntityRefHandler = lambda *args: 1         # 外部实体：不去读，当成没事
    try:
        p.Parse(data, True)
        return issues.clean()
    except expat.ExpatError as ex:
        code = ex.code
        offset = issues.offset_of(text, ex.lineno or 1, (ex.offset or 0) + 1)
    except (RecursionError, MemoryError):
        return issues.skipped("嵌套太深，没有检查语法")
    if code == _code("XML_ERROR_AMPLIFICATION_LIMIT_BREACH"):
        return issues.skipped("实体展开后的内容太多（可能是“实体炸弹”），没有检查语法")
    if code in (_code("XML_ERROR_UNDEFINED_ENTITY"),) and state["external"]:
        name = _name_at(text, offset + 1 if offset < len(text) and text[offset] == "&" else offset)
        return issues.skipped(f"&{issues.cut(name)}; 可能定义在外部 DTD 里（不会去读它），从这里往后没有检查语法")
    state["open_count"] = len(opened)
    opened = [issues.offset_of(text, line, column) for line, column in opened[-7:]]
    message, at = _explain(text, code, offset, opened, state)
    at, length = issues.mark(text, at)
    return issues.one(issues.make(text, at, length, message, True))


def _line_of(text, at):
    return issues.line_column(text, at)[0]


def _tag_name(text, at):
    """at 处的 <名字 或 </名字 里的名字。"""
    k = at + 1
    if k < len(text) and text[k] == "/":
        k += 1
    return _name_at(text, k)


def _back_to_text(text, offset):
    """从 offset 往前跳过空白，停在前一个字符上。"""
    i = min(offset, len(text))
    while i > 0 and text[i - 1].isspace():
        i -= 1
    return max(0, i - 1)


def _opening_quote(text, offset):
    """offset 所在的属性值是从哪个引号开始的（= 后面的 " 或 '，中间没有同样的引号）；找不到返回 -1。"""
    i = min(offset, len(text)) - 1
    while i >= 0 and offset - i < 4000:
        q = text[i]
        if q in "\"'":
            k = i - 1
            while k >= 0 and text[k] in " \t\r\n":
                k -= 1
            if k >= 0 and text[k] == "=" and text.find(q, i + 1, offset) < 0:
                return i
        i -= 1
    return -1


def _in_tag(text, at):
    """at 是不是在一个开始标签里面（从前一个 < 到 at 之间没有 >，不算引号里的）。返回那个 < 的位置或 -1。"""
    lt = text.rfind("<", 0, at + 1)
    if lt < 0 or text.startswith("<!--", lt) or text.startswith("<![CDATA[", lt) or text.startswith("<?", lt):
        return -1
    quote = ""
    for k in range(lt + 1, at):
        c = text[k]
        if quote:
            if c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == ">":
            return -1
    return lt if not quote else -1


def _explain(text, code, offset, opened, state):
    """按出错的种类和那里的文字，给出中文说法和要标红的位置。"""
    n = len(text)
    c = text[offset] if offset < n else "\0"
    prev = text[offset - 1] if offset > 0 else "\0"

    def unclosed_at_end():
        at = opened[-1]
        name = _tag_name(text, at)
        count = state.get("open_count", len(opened))
        outer = [f"<{issues.cut(_tag_name(text, x))}>" for x in list(reversed(opened[:-1]))[:5]]
        others = ("；外面的 " + "、".join(outer) + (f" 等 {count - 1} 个" if count > 6 else "") + " 也没有关上") if count > 1 else ""
        return f"这个 <{issues.cut(name)}> 一直到文件结束都没有关上（少了 </{issues.cut(name)}>{others}）", at

    at_end = (_code("XML_ERROR_NO_ELEMENTS"), _code("XML_ERROR_UNCLOSED_TOKEN"), _code("XML_ERROR_UNCLOSED_CDATA_SECTION"),
              _code("XML_ERROR_PARTIAL_CHAR"))
    if code in at_end:
        # 文件在注释、CDATA 里结束了：标在开头的 <!-- 或 <![CDATA[ 上（最后一个结束符号之后的第一个开头）
        for begin, finish, message in (("<!--", "-->", "注释 <!-- 没有结束：缺少 -->"),
                                       ("<![CDATA[", "]]>", "<![CDATA[ 没有结束：缺少 ]]>")):
            last = text.rfind(finish)
            at = text.find(begin, 0 if last < 0 else last + len(finish))
            if at >= 0 and (not opened or at > opened[-1]):
                return message, at
    if code == _code("XML_ERROR_NO_ELEMENTS"):
        if opened:
            return unclosed_at_end()
        if not state["root"]:
            return "缺少最外层的标签", offset
        return "文件已经结束了，还有没写完的地方", offset
    if code in at_end:
        # 文件在一个“记号”中间结束了：标签、处理指令……
        if text.startswith("<?", offset):
            return "<? … ?> 没有结束：缺少 ?>", offset
        if c == "<":
            if _tag_name(text, offset) and text.find(">", offset) < 0:
                return "这个标签没有写完：少了 > 或 />", offset
            return "文件在标签名还没写完时就结束了", offset
        if opened:
            return unclosed_at_end()
        return "文件已经结束了，还有没写完的地方", offset
    if code == _code("XML_ERROR_TAG_MISMATCH"):
        # expat 报在结束标签的名字上：往回找到 </
        lt = text.rfind("</", max(0, offset - 300), offset + 1)
        if lt >= 0:
            offset = lt
        name = _tag_name(text, offset)
        if opened:
            at = opened[-1]
            return f"第 {_line_of(text, at)} 行的 <{issues.cut(_tag_name(text, at))}> 和这里的 </{issues.cut(name)}> 对不上", offset
        return "这里多了一个结束标签", offset
    if code == _code("XML_ERROR_JUNK_AFTER_DOC_ELEMENT"):
        if text.startswith("</", offset):
            return "这里多了一个结束标签", offset
        if c == "<":
            return "XML 只能有一个最外层的标签，这里出现了第二个", offset
        return "最外层的标签外面不能直接放文字", offset
    if code == _code("XML_ERROR_DUPLICATE_ATTRIBUTE"):
        name = _name_at(text, offset)
        return (f"属性 {issues.cut(name)} 写了两次" if name else "同一个属性写了两次"), offset
    if code == _code("XML_ERROR_UNDEFINED_ENTITY"):
        k = offset + 1 if c == "&" else offset
        name = _name_at(text, k)
        return f"&{issues.cut(name)}; 不是认得的写法（单独的 & 要写成 &amp;）", offset
    if code == _code("XML_ERROR_MISPLACED_XML_PI"):
        return "<?xml ... ?> 只能放在文件的最开头", offset
    if code in (_code("XML_ERROR_XML_DECL"), _code("XML_ERROR_TEXT_DECL")):
        return "<?xml ... ?> 声明写得不对", offset
    if code == _code("XML_ERROR_UNBOUND_PREFIX"):
        lt = text.rfind("<", 0, offset + 1)
        m = re.match(r"</?([A-Za-z_][\w.\-]*):", text[lt:lt + 200]) if lt >= 0 else None
        prefix = m.group(1) if m else ""
        if not prefix:
            m = re.search(r"\s([A-Za-z_][\w.\-]*):[\w.\-]+\s*=", text[lt:offset + 200]) if lt >= 0 else None
            prefix = m.group(1) if m else ""
        return (f"前缀 {prefix}: 没有声明（要在标签上写 xmlns:{prefix}=\"…\"）" if prefix
                else "用了没有声明的前缀（要在标签上写 xmlns:前缀=\"…\"）"), offset
    if code in (_code("XML_ERROR_UNDECLARING_PREFIX"), _code("XML_ERROR_RESERVED_PREFIX_XML"), _code("XML_ERROR_RESERVED_PREFIX_XMLNS"),
                _code("XML_ERROR_RESERVED_NAMESPACE_URI")):
        return "命名空间声明写得不对（比如 xmlns:前缀 的值不能是空的）", offset
    if code == _code("XML_ERROR_BAD_CHAR_REF"):
        return "&#…; 指向的字符是 XML 不允许的", offset
    if code == _code("XML_ERROR_RECURSIVE_ENTITY_REF"):
        return "实体引用了它自己（或者互相引用）", offset
    if code in (_code("XML_ERROR_BINARY_ENTITY_REF"), _code("XML_ERROR_ATTRIBUTE_EXTERNAL_ENTITY_REF")):
        return "这里不能引用这种实体", offset
    if code == _code("XML_ERROR_INVALID_ARGUMENT") or code == _code("XML_ERROR_NO_BUFFER"):
        return "XML 格式不对", offset

    # 剩下的多半是 “not well-formed (invalid token)” 和 “syntax error”：看一眼出错的地方
    if c != "\0" and (ord(c) < 0x20 and c not in "\t\r\n" or 0xFFFE <= ord(c) <= 0xFFFF or 0xD800 <= ord(c) <= 0xDFFF):
        return f"这里有一个 XML 不允许的字符（0x{ord(c):X}）", offset
    # 注释里的 --
    comment = text.rfind("<!--", 0, offset + 1)
    if comment >= 0 and text.find("-->", comment + 4) >= offset - 2 and text.find("-->", comment + 4, offset) < 0 and "--" in text[comment + 4:offset + 2]:
        return "注释里不能有 --（注释的内容也不能以 - 结尾）", offset
    if prev == "<" and c != "\0" and not NAME_START.match(c) and c not in "/!?":
        # age < 18、a << b 这类：文字里的 <
        return "文字里的 < 要写成 &lt;（或者用 <![CDATA[ … ]]> 包起来）", offset - 1
    if c == "<" and offset + 1 < n and not NAME_START.match(text[offset + 1]) and text[offset + 1] not in "/!?":
        return "文字里的 < 要写成 &lt;（或者用 <![CDATA[ … ]]> 包起来）", offset
    if c == "&" or (prev == "&" and c != "#"):
        at = offset if c == "&" else offset - 1
        return "& 后面的写法不对（单独的 & 要写成 &amp;）", at
    amp = text.rfind("&", max(0, offset - 200), offset + 1)
    if amp >= 0 and text.find("\n", amp, offset) < 0 and text.find(";", amp, offset + 1) < 0 and _in_amp_run(text, amp, offset):
        return "& 后面的写法不对（单独的 & 要写成 &amp;）", amp
    tag = _in_tag(text, offset)
    if c == "<":
        quote = _opening_quote(text, offset)
        if quote >= 0 and _in_tag(text, quote) >= 0:
            # 在属性值的引号里：引号在前面几行就开始了的，多半是引号没有关上
            if text.find("\n", quote, offset) >= 0:
                return f"这个属性值的引号没有关上（找不到右边的 {text[quote]}）", quote
            return "属性值里不能直接写 <（要写成 &lt;）", offset
        if tag >= 0 or _in_tag(text, offset - 1) >= 0:
            # <b attr="1" 换行 <c/>：上一个标签没有写完，标在它的末尾
            return "这个标签没有写完：少了 > 或 />", _back_to_text(text, offset)
    if tag >= 0:
        # 在开始标签里面：属性的写法
        k = offset - 1
        while k > tag and text[k] in " \t\r\n":
            k -= 1
        before = text[k] if k > tag else ""
        if before == "=" and c not in "\"'":
            return "属性值要用引号括起来（比如 a=\"1\"）", offset
        if before in "\"'" and before and NAME_START.match(c or " "):
            return f"这里不该是 {issues.cut(_name_at(text, offset) or c)}，前面应该有一个空格", offset
        if NAME.match(c or " ") and before and NAME.match(before) and text[k + 1:offset].strip() == "" and k + 1 < offset:
            return "属性名后面少了 =\"值\"", offset
        if c == "\0":
            return "这个标签没有写完：少了 > 或 />", _back_to_text(text, offset)
        if prev == "<" or (c != "\0" and not NAME_START.match(c) and c not in "/>\"'=\t\r\n "):
            return f"名字不能用 {issues.show(c)} 开头", offset
        return "标签里的写法不对", offset
    if prev == "<" or text.startswith("</", offset - 1):
        return f"名字不能用 {issues.show(c)} 开头", offset
    if not opened and not state["root"] and c not in "<\0":
        return "最外层的标签外面不能直接放文字", offset
    return "XML 格式不对：这里的写法 XML 不认得", offset


def _in_amp_run(text, amp, offset):
    """& 后面一直到 offset 都是名字里的字符（&b=2 这类，在 = 或空白处出的错）。"""
    k = amp + 1
    if k < len(text) and text[k] == "#":
        k += 1
    while k < offset:
        if not (text[k].isalnum() or text[k] in "_.-:"):
            return False
        k += 1
    return True
