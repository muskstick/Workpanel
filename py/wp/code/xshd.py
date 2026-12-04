"""
读 AvalonEdit 的 .xshd 上色规则（Highlighting 文件夹，运行时读），按 AvalonEdit 的 HighlightingEngine 的办法一行一行地上色
（同 C# CodeTheme.cs 里的 CodeHighlighting；规则文件是给 AvalonEdit 写的，这里尽量照它的规矩来，颜色才会一样）：

- 规则集（RuleSet）里有 Span（begin … end，中间可以换一套规则）、Rule（一个正则）、Keywords（一组词）、Import（引进别的规则集）；
  ruleSet="名字"、"语言/名字"、"语言/"（那种语言的主规则集）、""（自己的主规则集）；
- 每个位置先找最早开始的 Span 的 begin（同样早的取写在前面的）或者当前 Span 的 end（end 要更早才算）；Span 之间的空隙才用 Rule；
- Rule 只看得见“上一个记号后面到下一个 Span 前面”这一段（^ 和后顾只到这一段的开头，同 .NET 的 Regex.Match(文字, 开始, 长度)）；
  Span 的 begin / end 看得见整行（同 Regex.Match(文字, 开始)，\\G 是开始的位置）；
- multiline 不是 true 的 Span 到行末就结束（end 变成 ($|end)）；<Begin>/<End>/<Rule> 里的正则按“忽略空白”的写法读；
- 颜色只看名字：名字归到配色里的一类（theme.category_of），粗体、斜体照规则里写的；没写颜色名的 Span 算字符串，
  没写颜色名的 <Begin>/<End> 算符号，没写颜色名的 Keywords 算关键字（同 C# 的 Painter）。

正则用第三方的 regex 模块（支持 .NET 的 \\G、不定长的后顾、\\p{L}）；没有它就退回 Python 自带的 re，编不过的规则跳过。
找不到文件的几种（XML、HTML、PHP、Patch、VB、XmlDoc：C# 用的是 AvalonEdit 自带的）用 builtin_xshd 里自己写的简化版。

结果（一行）：[(开始, 结束, (类, 粗体, 斜体)), ...]，后面的盖住前面的；粗体、斜体为 None 表示不改。
"""
import re as _re
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    import regex as _rx
except ImportError:         # 没有 regex 模块：用自带的 re，\G、不定长后顾这类规则会被跳过
    _rx = None

from wp.code import builtin_xshd, theme

HL_DIR = Path(__file__).resolve().parents[3] / "Highlighting"
NS = "{http://icsharpcode.net/sharpdevelop/syntaxdefinition/2008}"
FILE_NAMES = {"C#": "CSharp", "C++": "Cpp"}         # 名字里有 # 和 + 的，规则文件换个文件名
LONG_LINE = 20000                                   # 比这还长的行不上色（太慢）

# 没写颜色名的 <Begin>/<End> 算“符号”（同 C#）。但 C# 版把整段匹配都涂成符号色：规则里把整个记号写在 <Begin> 里的
# （YAML 的键、INI 的 [section] 和键名、SQL 字符串的 <End> 连内容一起吃掉），整个记号就成了灰色的符号色，
# 不是规则作者写的 Attribute / Tag / String（「配色和显示」里的例子也对不上）。这里只给其中的符号（不是字母、数字、_ 的字）
# 涂符号色，字母数字保留 Span 自己的颜色。highlight_line(..., delimiters_only=False) 就和 C# 版一模一样（比较两边的结果时用）。
DELIMITERS_ONLY = True

_CACHE = {}         # 名字 → (文件的修改时间, 规则)；可以丢的缓存（重新载入后重新读）


# ───────────────────────── 读规则 ─────────────────────────

class RuleSet:
    __slots__ = ("name", "spans", "rules", "ignore_case")

    def __init__(self, name):
        self.name = name
        self.spans = []
        self.rules = []
        self.ignore_case = None


class Span:
    __slots__ = ("begin", "end", "ruleset", "color", "begin_color", "end_color", "begin_inline", "end_inline")


class Rule:
    __slots__ = ("regex", "color")


class Definition:
    """一种语言的上色规则。problems：读的时候跳过的东西（正则编不过之类），给测试和排查看。"""

    def __init__(self, name):
        self.name = name
        self.main = RuleSet("")
        self.rulesets = {}
        self.colors = {}
        self.problems = []
        self.color_names = []


EMPTY = RuleSet("(空)")


def _source(name):
    """规则文件的内容和修改时间：先找 Highlighting 文件夹，再找自带的简化版。"""
    path = HL_DIR / (FILE_NAMES.get(name, name) + ".xshd")
    try:
        if path.exists():
            return path.read_text(encoding="utf-8-sig"), path.stat().st_mtime_ns
    except OSError:
        pass
    text = builtin_xshd.SOURCES.get(name)
    return (text, 0) if text else (None, None)


def own_names():
    """Highlighting 文件夹里有哪些规则（按规则的名字：CSharp.xshd 是 C#）。"""
    back = {v: k for k, v in FILE_NAMES.items()}
    try:
        return sorted(back.get(p.stem, p.stem) for p in HL_DIR.glob("*.xshd"))
    except OSError:
        return []


def get(name):
    """按名字取一种语言的上色规则（读过的记着，文件改了重新读）；没有这种规则返回 None。读坏了也返回 None。"""
    if not name:
        return None
    return _load(name, set())


def _load(name, loading):
    text, stamp = _source(name)
    if text is None:
        return None
    hit = _CACHE.get(name)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    if name in loading:
        return None         # 互相引用：不再往下套
    loading.add(name)
    try:
        definition = _Builder(name, text, loading).build()
    except Exception:
        definition = None
    finally:
        loading.discard(name)
    _CACHE[name] = (stamp, definition)
    return definition


def from_text(name, text):
    """直接用一份 .xshd 的文字（测试用）。"""
    return _Builder(name, text, set()).build()


def _tag(el):
    return el.tag.replace(NS, "") if isinstance(el.tag, str) else ""


def _bool_weight(value):
    if not value:
        return None
    return value.strip().lower() in ("bold", "semibold", "demibold", "extrabold", "ultrabold", "black", "heavy")


def _bool_style(value):
    if not value:
        return None
    return value.strip().lower() in ("italic", "oblique")


def _translate(pattern, for_rx):
    """.NET 正则里 Python 不认的写法换掉：(?'名字'…) → (?P<名字>…)，\\k'名字' / \\k<名字> → (?P=名字)。"""
    p = _re.sub(r"\(\?'([A-Za-z_]\w*)'", r"(?P<\1>", pattern)
    p = _re.sub(r"\\k['<]([A-Za-z_]\w*)['>]", r"(?P=\1)", p)
    if not for_rx:
        p = _re.sub(r"\(\?<([A-Za-z_]\w*)>", r"(?P<\1>", p)
        p = p.replace(r"\p{L}", r"[^\W\d_]").replace(r"\p{Lu}", r"[A-Z]").replace(r"\p{Ll}", r"[a-z]").replace(r"\p{N}", r"\d")
    return p


def compile_regex(pattern, verbose=False, ignore_case=False):
    """编一个规则里的正则；编不过抛异常。"""
    if _rx is not None:
        flags = _rx.V0 | (_rx.VERBOSE if verbose else 0) | (_rx.IGNORECASE if ignore_case else 0)
        return _rx.compile(_translate(pattern, True), flags)
    flags = (_re.VERBOSE if verbose else 0) | (_re.IGNORECASE if ignore_case else 0)
    return _re.compile(_translate(pattern, False), flags)


class _Builder:
    """照 AvalonEdit 的 XmlHighlightingDefinition 把 .xshd 变成能用的规则。"""

    def __init__(self, name, text, loading):
        self.name = name
        self.root = ET.fromstring(text)
        self.loading = loading
        self.d = Definition(self.root.get("name") or name)
        self.elements = {}          # 有名字的规则集：名字 → xml 元素
        self.processed = set()
        self.processing = set()
        self.ignore_case = False

    def build(self):
        d = self.d
        for el in self.root:
            t = _tag(el)
            if t == "Color" and el.get("name"):
                cname = el.get("name")
                d.colors[cname] = (theme.category_of(cname), _bool_weight(el.get("fontWeight")), _bool_style(el.get("fontStyle")))
                d.color_names.append(cname)
            elif t == "RuleSet":
                rs_name = el.get("name") or ""
                if rs_name:
                    d.rulesets[rs_name] = RuleSet(rs_name)
                    self.elements[rs_name] = el
                else:
                    self.elements[""] = el
        d.rulesets[""] = d.main
        for rs_name, el in self.elements.items():
            self.visit_ruleset(el, d.rulesets[rs_name])
        return d

    def visit_ruleset(self, el, rs):
        key = id(el)
        if key in self.processed:
            return rs
        if key in self.processing:
            self.d.problems.append(f"规则集 {rs.name} 引用了它自己")
            return rs
        self.processing.add(key)
        old = self.ignore_case
        if el.get("ignoreCase") is not None:
            self.ignore_case = el.get("ignoreCase").strip().lower() == "true"
        for child in el:
            t = _tag(child)
            try:
                if t == "Span":
                    span = self.visit_span(child)
                    if span is not None:
                        rs.spans.append(span)
                elif t == "Rule":
                    rule = self.visit_rule(child)
                    if rule is not None:
                        rs.rules.append(rule)
                elif t == "Keywords":
                    rule = self.visit_keywords(child)
                    if rule is not None:
                        rs.rules.append(rule)
                elif t == "Import":
                    other = self.ruleset_ref(child.get("ruleSet"), fill=True)
                    if other is not None and other is not rs:
                        rs.rules.extend(other.rules)
                        rs.spans.extend(other.spans)
            except Exception as ex:
                self.d.problems.append(f"{t}：{ex}")
        self.ignore_case = old
        self.processing.discard(key)
        self.processed.add(key)
        return rs

    def ruleset_ref(self, ref, fill=False):
        """
        ruleSet="名字" / "语言/名字" / "语言/" / ""：找到那个规则集。None = 没有写。
        fill：要用它里面的东西（Import），先把它读完；Span 只是指向它，不用（它可以指向自己所在的规则集）。
        """
        if ref is None:
            return None
        slash = ref.rfind("/")
        if slash >= 0:
            other_name, element = ref[:slash], ref[slash + 1:]
            if other_name and other_name != self.d.name and other_name != self.name:
                other = _load(other_name, self.loading)
                if other is None:
                    self.d.problems.append(f"找不到规则 {other_name}")
                    return EMPTY
                return other.main if not element else other.rulesets.get(element, EMPTY)
        else:
            element = ref
        if not element:
            return self.d.main
        rs = self.d.rulesets.get(element)
        if rs is None:
            self.d.problems.append(f"找不到规则集 {element}")
            return EMPTY
        el = self.elements.get(element)
        if fill and el is not None and id(el) not in self.processed:
            self.visit_ruleset(el, rs)
        return rs

    def color_ref(self, el, fallback, allow_inline=True):
        """一个元素的颜色：color="名字" 用那种颜色；没写就是“内嵌的”，按 fallback 那一类（粗体、斜体照这个元素上写的）。"""
        if el is None:
            return None
        ref = el.get("color")
        if ref is not None:
            slash = ref.rfind("/")
            if slash >= 0:
                other_name, cname = ref[:slash], ref[slash + 1:]
                other = _load(other_name, self.loading) if other_name and other_name != self.d.name else self.d
                hit = other.colors.get(cname) if other is not None else None
            else:
                cname = ref
                hit = self.d.colors.get(cname)
            return hit or (theme.category_of(cname), None, None)
        if not allow_inline:
            return None
        return (theme.category_of(fallback), _bool_weight(el.get("fontWeight")), _bool_style(el.get("fontStyle")))

    def visit_span(self, el):
        begin = el.get("begin")
        end = el.get("end")
        begin_verbose = end_verbose = False
        begin_el = end_el = None
        inline_rs = None
        for child in el:
            t = _tag(child)
            if t == "Begin":
                begin_el = child
                begin = child.text or ""
                begin_verbose = True
            elif t == "End":
                end_el = child
                end = child.text or ""
                end_verbose = True
            elif t == "RuleSet":
                inline_rs = child
        if begin is None:
            self.d.problems.append("Span 没有 begin")
            return None
        multiline = (el.get("multiline") or "").strip().lower() == "true"
        if not multiline:
            if end is None:
                end, end_verbose = "$", False
            elif end_verbose:
                end = "($|" + end + "\n)"
            else:
                end = "($|" + end + ")"
        elif end is None:
            end = "(?!)"        # AvalonEdit 会报错；这里当成一直不结束
        span = Span()
        span.begin = compile_regex(begin, begin_verbose, self.ignore_case)
        span.end = compile_regex(end, end_verbose, self.ignore_case)
        if inline_rs is not None:
            rs = RuleSet(inline_rs.get("name") or "")
            self.visit_ruleset(inline_rs, rs)
            span.ruleset = rs
        else:
            span.ruleset = self.ruleset_ref(el.get("ruleSet"))
        span.color = self.color_ref(el, "String")
        span.begin_color = self.color_ref(begin_el, "Punctuation")
        span.end_color = self.color_ref(end_el, "Punctuation")
        # 没写颜色名的 <Begin>/<End>：只给符号上色（见 DELIMITERS_ONLY）
        span.begin_inline = begin_el is not None and begin_el.get("color") is None
        span.end_inline = end_el is not None and end_el.get("color") is None
        return span

    def visit_rule(self, el):
        rule = Rule()
        rule.regex = compile_regex(el.text or "", True, self.ignore_case)
        rule.color = self.color_ref(el, "Text")
        return rule

    def visit_keywords(self, el):
        words = [(w.text or "") for w in el if _tag(w) == "Word"]
        words = [w for w in words if w]
        if not words:
            return None

        def simple(w):
            return w[0].isalnum() and w[-1].isalnum()

        if all(simple(w) for w in words):
            # (?> 原子组要求长词在前：\b(?>in|int)\b 认不出 int
            pattern = r"\b(?>" + "|".join(_re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")\b"
        else:
            parts = []
            for w in words:
                parts.append((r"\b" if w[0].isalnum() else "") + _re.escape(w) + (r"\b" if w[-1].isalnum() else ""))
            pattern = "(" + "|".join(parts) + ")"
        rule = Rule()
        rule.regex = compile_regex(pattern, False, self.ignore_case)
        rule.color = self.color_ref(el, "Keyword")
        return rule


# ───────────────────────── 上色（一行） ─────────────────────────

def ruleset_of(definition, stack):
    if not stack:
        return definition.main
    return stack[-1].ruleset or EMPTY


def highlight_line(definition, text, stack=(), delimiters_only=DELIMITERS_ONLY):
    """
    给一行（不含换行）上色。stack：上一行结束时还开着的 Span（元组）。
    返回 (片段列表, 这一行结束时还开着的 Span)。片段：(开始, 结束, (类, 粗体, 斜体))，按开始的先后，后面的盖住前面的。
    delimiters_only：没写颜色名的 <Begin>/<End> 只给其中的符号上色（见 DELIMITERS_ONLY）；False 时和 C# 版完全一样。
    """
    n = len(text)
    if n > LONG_LINE:
        return [], stack
    out = []
    effs = [None]       # 现在的颜色（叠加之后的）
    secs = []           # 每一层颜色对应的片段（-1：这一层没有颜色）

    def push(style, at):
        top = effs[-1]
        if style is None:
            effs.append(top)
            secs.append(-1)
            return
        if top is not None:
            style = (style[0], top[1] if style[1] is None else style[1], top[2] if style[2] is None else style[2])
        effs.append(style)
        secs.append(len(out))
        out.append([at, n, style])

    def pop(at):
        effs.pop()
        k = secs.pop()
        if k >= 0:
            out[k][1] = at

    def delims(style, inline, a, b):
        """Span 开头、结尾那一段的颜色。没写颜色名的（inline）只涂其中不是字母、数字、_ 的字。"""
        if style is None or a >= b:
            return
        if not inline or not delimiters_only:
            push(style, a)
            pop(b)
            return
        top = effs[-1]
        if top is not None:
            style = (style[0], top[1] if style[1] is None else style[1], top[2] if style[2] is None else style[2])
        k = a
        while k < b:
            ch = text[k]
            if ch.isalnum() or ch == "_":
                k += 1
                continue
            j = k + 1
            while j < b and not (text[j].isalnum() or text[j] == "_"):
                j += 1
            out.append([k, j, style])
            k = j

    for sp in stack:
        push(sp.color, 0)
    pos = 0
    rs = ruleset_of(definition, stack)
    stored = []         # 进 Span 之前那一层的 begin 搜索结果（出来时接着用）
    pushed = []         # 这一行里进的 Span 在它那一层规则集里是第几个
    matches = [None] * len(rs.spans)
    end_match = None
    guard = 0
    limit = 40 * (n + 20)

    def non_spans(until):
        nonlocal pos
        if pos >= until:
            pos = max(pos, until)
            return
        rules = rs.rules
        if rules:
            found = [None] * len(rules)
            while True:
                sub = None
                for k in range(len(rules)):
                    m = found[k]
                    if m is None or (m is not False and m[0] < pos):
                        if sub is None:
                            sub = text[pos:until]
                        hit = rules[k].regex.search(sub)
                        found[k] = (pos + hit.start(), pos + hit.end()) if hit else False
                best = -1
                for k in range(len(found)):
                    m = found[k]
                    if m and (best < 0 or m[0] < found[best][0]):
                        best = k
                if best < 0:
                    break
                start, stop = found[best]
                if stop == start:
                    found[best] = False         # 匹配了 0 个字符（AvalonEdit 会出错）：这条规则这一段不再用
                    continue
                pos = start
                push(rules[best].color, pos)
                pos = stop
                pop(pos)
        pos = until

    while True:
        guard += 1
        if guard > limit:
            break
        spans = rs.spans
        for k in range(len(spans)):
            m = matches[k]
            if m is None or (m is not False and m[0] < pos):
                hit = spans[k].begin.search(text, pos)
                matches[k] = (hit.start(), hit.end()) if hit else False
        if end_match is None and stack:
            hit = stack[-1].end.search(text, pos)
            end_match = (hit.start(), hit.end()) if hit else False
        best = -1
        for k in range(len(matches)):
            m = matches[k]
            if m and (best < 0 or m[0] < matches[best][0]):
                best = k
        use_end = bool(end_match) and (best < 0 or end_match[0] < matches[best][0])
        if best < 0 and not use_end:
            break
        first = end_match if use_end else matches[best]
        non_spans(first[0])
        if use_end:
            popped = stack[-1]
            delims(popped.end_color, popped.end_inline, pos, first[1])
            pos = first[1]
            pop(pos)        # Span 自己的颜色
            stack = stack[:-1]
            rs = ruleset_of(definition, stack)
            if stored:
                matches = stored.pop()
                index = pushed.pop()
                if index < len(matches) and matches[index] and matches[index][0] == pos:
                    break   # Span 的 begin 匹配了 0 个字符，会一直原地打转（AvalonEdit 会出错）：这一行剩下的不上色
            else:
                matches = [None] * len(rs.spans)
        else:
            span = rs.spans[best]
            stack = stack + (span,)
            stored.append(matches)
            pushed.append(best)
            rs = ruleset_of(definition, stack)
            matches = [None] * len(rs.spans)
            push(span.color, first[0])
            delims(span.begin_color, span.begin_inline, first[0], first[1])
            pos = first[1]
        end_match = None
    non_spans(n)
    while secs:
        pop(n)
    return [(a, b, c) for a, b, c in out if b > a], stack


def highlight_text(definition, text):
    """整段文字（\\n 分行）逐行上色，返回每一行的片段（测试、排查用）。"""
    result = []
    stack = ()
    for line in text.split("\n"):
        line = line.rstrip("\r")
        sections, stack = highlight_line(definition, line, stack)
        result.append(sections)
    return result


def flatten(sections, length):
    """片段 → 每个字符最后是哪一类（后面的盖住前面的）。测试用。"""
    cats = [None] * length
    for a, b, style in sections:
        for k in range(max(0, a), min(length, b)):
            cats[k] = style[0]
    return cats
