"""
没有第三方 regex 模块时，.xshd 规则里的 .NET 正则怎么跑（xshd.compile_regex 用）。

规则是照 .NET 的 Regex 写的，Python 自带的 re 有几样做不到：
- \\G（“从这里开始找”的那个位置）；
- 不定长的后顾 (?<=…) / (?<!…)（re 只认定长的）；
- 字符集里的 \\p{L}（re 没有 \\p）；字符集里的 [ 和 -- && ~~ ||（re 会出 FutureWarning：以后可能当成嵌套的字符集）。

做法：先照 .NET 的语法把正则读成一棵树，再
1. 整个能写成 re 的 → 直接用 re（大多数规则）；
2. 每条路都以 \\G 开头、其余能写成 re 的 → 用 re 的 match(文字, 开始)（\\G 就是开始的位置）；
3. 其余的用这里的一个小回溯匹配器，规矩照 .NET：选择从左往右试，贪婪 / 懒惰，原子组，前瞻、后顾，反向引用。
   - 能写成 re 的部分（单个字、整个的前瞻 / 后顾 / 原子组）照样交给 re，匹配器只管剩下的骨架；
   - 后顾照 .NET 的办法从右往左匹配：把后顾里的正则整个倒过来（前后顺序、前瞻和后顾、开头和结尾都对调），
     在倒过来的文字上往前匹配，所以不定长的、里面还有 \\G 的后顾都没问题；
   - 找下一个匹配时先用一个“放宽了的” re（做不到的断言当成成立，后顾换成一个定长的必要条件）找可能的开头，
     匹配器只在这些位置上确认（见 _Engine）；断言后面紧跟着定长的字时，先匹配字再判断断言（见 _hoist）。

compile(正则, verbose, ignore_case) 的结果有 search(文字, 开始=0)，找到的结果有 start()、end()（xshd 只用这些）。
写错了、或者用了这里不支持的写法（条件分组、字符集相减），抛 re.error。
"""
import re
import sys
from collections import namedtuple

error = re.error

_ATOMIC_OK = sys.version_info >= (3, 11)        # re 从 3.11 起才认 (?>…)

# ───────────────────────── 树 ─────────────────────────
# ("set", 源码, 忽略大小写)        一个字；源码是只匹配一个字的 re 写法
# ("str", 文字, 忽略大小写)
# ("cat", [节点…])                 一个接一个
# ("alt", [节点…])                 选一个（从左往右试）
# ("rep", 节点, 最少, 最多, 懒惰)   最多为 None：不限
# ("group", 组号, 节点)            捕获组（组号从 0 数）
# ("atomic", 节点)
# ("look", 后顾, 否定, 节点)
# ("ref", 组号, 忽略大小写)        反向引用
# ("anchor", 种类)
# ("shift", 退回几个字, [断言…])     只在匹配器里有：退回去判断这些断言再回来（见 _hoist）

START, END, END_NL, START_NL, LINE_START, LINE_END, AT_G, WORD_B, NOT_WORD_B = range(9)
_MIRROR = {START: END, END: START, END_NL: START_NL, START_NL: END_NL, LINE_START: LINE_END, LINE_END: LINE_START,
           AT_G: AT_G, WORD_B: WORD_B, NOT_WORD_B: NOT_WORD_B}
_ANCHOR_RE = {START: r"\A", END: r"\Z", END_NL: "$", START_NL: r"(?:\A|(?<=\A\n))", LINE_START: "(?m:^)",
              LINE_END: "(?m:$)", WORD_B: r"\b", NOT_WORD_B: r"\B"}

_CLASS_ESC = {"d": r"\d", "D": r"\D", "w": r"\w", "W": r"\W", "s": r"\s", "S": r"\S"}
_CHAR_ESC = {"t": "\t", "n": "\n", "r": "\r", "f": "\f", "v": "\v", "e": "\x1b", "a": "\x07"}
# \p{…} / \P{…}：只匹配一个字的 re 写法（re 没有 \p，L 用“是单词字、不是数字、不是 _”来凑，同 xshd 以前的翻译）
_CATEGORY = {"L": r"[^\W\d_]", "Lu": "[A-Z]", "Ll": "[a-z]", "N": r"\d", "Nd": r"\d"}
_NOT_CATEGORY = {"L": r"[\W\d_]", "Lu": "[^A-Z]", "Ll": "[^a-z]", "N": r"\D", "Nd": r"\D"}
_QUANT = re.compile(r"\{(\d+)(,(\d*))?\}")
_OPTIONS = re.compile(r"([imnsx]*)(?:-([imnsx]*))?([:)])")
_NAME = re.compile(r"\w+")
_MAX_COPIES = 2000          # {m,n} 里不是单个字的部分要展开 n 份，太多就不做了
_LOOSE_LIMIT = 500          # 剩下的文字不超过这么长时，用放宽的整个正则找可能的开头（见 _Engine）

_Flags = namedtuple("_Flags", "i x m s n")


def _class_char(c):
    """一个字在 re 字符集里的写法（标点都加反斜杠，免得 re 当成嵌套字符集或者范围）。"""
    o = ord(c)
    if o < 128:
        if c.isalnum() or c == "_":
            return c
        return "\\" + c if 32 < o < 127 else "\\x%02x" % o
    return "\\u%04x" % o if o < 0x10000 else "\\U%08x" % o


class _Parser:
    """照 .NET 的语法读正则（RegexOptions：IgnoreCase、IgnorePatternWhitespace，加上写在正则里的 (?imnsx)）。"""

    def __init__(self, pattern):
        self.p = pattern
        self.n = len(pattern)
        self.i = 0
        self.groups = 0             # 捕获组的个数
        self.numbered = []          # 没名字的组（照出现的先后，.NET 的 1、2、3…）
        self.named = {}             # 名字 → 组号（同名的是同一个组）
        self.named_order = []

    def fail(self, message):
        raise error(message, self.p, self.i)

    def parse(self, flags):
        node = self.alternation(flags)
        if self.i < self.n:
            self.fail("unbalanced parenthesis")
        return self.resolve(node)

    def resolve(self, node):
        """反向引用换成组号（组可以写在引用后面）。"""
        kind = node[0]
        if kind == "ref":
            key = node[1]
            gid = self.named.get(str(key))
            if gid is None and isinstance(key, int):
                if 1 <= key <= len(self.numbered):
                    gid = self.numbered[key - 1]
                elif len(self.numbered) < key <= len(self.numbered) + len(self.named_order):
                    gid = self.named[self.named_order[key - len(self.numbered) - 1]]
            if gid is None:
                raise error("unknown group %s" % key, self.p)
            return ("ref", gid, node[2])
        if kind in ("cat", "alt"):
            return (kind, [self.resolve(c) for c in node[1]])
        if kind == "rep":
            return ("rep", self.resolve(node[1]), node[2], node[3], node[4])
        if kind == "group":
            return ("group", node[1], self.resolve(node[2]))
        if kind == "atomic":
            return ("atomic", self.resolve(node[1]))
        if kind == "look":
            return ("look", node[1], node[2], self.resolve(node[3]))
        return node

    def skip(self, flags):
        """忽略空白的写法（x）：跳过空白和 # 注释。"""
        if not flags.x:
            return
        p, n = self.p, self.n
        while self.i < n:
            c = p[self.i]
            if c in " \t\r\n\f\v":
                self.i += 1
            elif c == "#":
                k = p.find("\n", self.i)
                self.i = n if k < 0 else k + 1
            else:
                break

    def alternation(self, flags):
        branches = []
        while True:
            node, flags = self.sequence(flags)
            branches.append(node)
            if self.i < self.n and self.p[self.i] == "|":
                self.i += 1
                continue
            return branches[0] if len(branches) == 1 else ("alt", branches)

    def sequence(self, flags):
        items = []
        while True:
            self.skip(flags)
            if self.i >= self.n or self.p[self.i] in "|)":
                return _cat(items), flags
            atom, flags = self.atom(flags)
            if atom is not None:
                items.append(self.quantifier(atom, flags))

    def atom(self, flags):
        c = self.p[self.i]
        self.i += 1
        if c == "(":
            return self.group(flags)
        if c == "[":
            return self.charclass(flags), flags
        if c == ".":
            return ("set", r"[\s\S]" if flags.s else ".", False), flags
        if c == "^":
            return ("anchor", LINE_START if flags.m else START), flags
        if c == "$":
            return ("anchor", LINE_END if flags.m else END_NL), flags
        if c == "\\":
            return self.escape(flags), flags
        if c in "*+?":
            self.i -= 1
            self.fail("nothing to repeat")
        return ("str", c, flags.i), flags

    def quantifier(self, atom, flags):
        p = self.p
        self.skip(flags)
        if self.i >= self.n:
            return atom
        c = p[self.i]
        if c in "*+?":
            lo, hi = {"*": (0, None), "+": (1, None), "?": (0, 1)}[c]
            self.i += 1
        elif c == "{" and _QUANT.match(p, self.i):
            m = _QUANT.match(p, self.i)
            lo = int(m.group(1))
            hi = lo if m.group(2) is None else (int(m.group(3)) if m.group(3) else None)
            if hi is not None and hi < lo:
                self.fail("min repeat greater than max repeat")
            self.i = m.end()
        else:
            return atom
        lazy = self.i < self.n and p[self.i] == "?"
        if lazy:
            self.i += 1
        self.skip(flags)
        if self.i < self.n and (p[self.i] in "*+?" or _QUANT.match(p, self.i)):
            self.fail("multiple repeat")
        return ("rep", atom, lo, hi, lazy)

    def group(self, flags):
        p, n = self.p, self.n
        kind = "capture"
        name = None
        inner = flags
        if self.i < n and p[self.i] == "?":
            self.i += 1
            c = p[self.i] if self.i < n else ""
            two = p[self.i:self.i + 2]
            if c == ":":
                kind = None
                self.i += 1
            elif c in "=!":
                kind = ("look", False, c == "!")
                self.i += 1
            elif two in ("<=", "<!"):
                kind = ("look", True, two == "<!")
                self.i += 2
            elif c == ">":
                kind = "atomic"
                self.i += 1
            elif c == "#":
                k = p.find(")", self.i)
                if k < 0:
                    self.fail("missing ), unterminated comment")
                self.i = k + 1
                return None, flags
            elif c in "<'":
                close = ">" if c == "<" else "'"
                m = _NAME.match(p, self.i + 1)
                if not m or not p.startswith(close, m.end()):
                    self.fail("bad group name")
                name = m.group()
                self.i = m.end() + 1
            else:
                m = _OPTIONS.match(p, self.i)
                if not m or not (m.group(1) or m.group(2) is not None):
                    self.fail("unknown extension ?" + c)
                change = {k: True for k in m.group(1)}
                change.update({k: False for k in m.group(2) or ""})
                new = flags._replace(**change)
                self.i = m.end()
                if m.group(3) == ")":
                    return None, new            # (?i) 这种：管到这一组结束
                kind, inner = None, new
        elif flags.n:
            kind = None                         # (?n)：没名字的组不捕获
        if kind == "capture":
            gid = self.new_group(name)
        body = self.alternation(inner)
        if self.i >= n or p[self.i] != ")":
            self.fail("missing ), unterminated subpattern")
        self.i += 1
        if kind is None:
            return body, flags
        if kind == "capture":
            return ("group", gid, body), flags
        if kind == "atomic":
            return ("atomic", body), flags
        return ("look", kind[1], kind[2], body), flags

    def new_group(self, name):
        if name is None:
            gid = self.groups
            self.groups += 1
            self.numbered.append(gid)
            return gid
        if name not in self.named:
            self.named[name] = self.groups
            self.named_order.append(name)
            self.groups += 1
        return self.named[name]

    def escape(self, flags):
        p = self.p
        if self.i >= self.n:
            self.fail("bad escape (end of pattern)")
        c = p[self.i]
        self.i += 1
        if c in _CLASS_ESC:
            return ("set", _CLASS_ESC[c], flags.i)
        if c in "pP":
            return ("set", self.category(c == "P"), flags.i)
        anchor = {"b": WORD_B, "B": NOT_WORD_B, "A": START, "z": END, "Z": END_NL, "G": AT_G}.get(c)
        if anchor is not None:
            return ("anchor", anchor)
        if c == "k":
            close = {"<": ">", "'": "'"}.get(p[self.i:self.i + 1])
            m = _NAME.match(p, self.i + 1) if close else None
            if not m or not p.startswith(close, m.end()):
                self.fail("bad backreference")
            self.i = m.end() + 1
            name = m.group()
            return ("ref", int(name) if name.isdigit() else name, flags.i)
        if c in "123456789":
            k = self.i
            while k < self.n and p[k].isdigit():
                k += 1
            number = int(p[self.i - 1:k])
            self.i = k
            return ("ref", number, flags.i)
        return ("str", self.char_escape(c), flags.i)

    def char_escape(self, c):
        """\\ 后面是 c（已经读过）的一个字。"""
        p = self.p
        if c in _CHAR_ESC:
            return _CHAR_ESC[c]
        if c in "xu":
            size = 2 if c == "x" else 4
            digits = p[self.i:self.i + size]
            if len(digits) != size or any(d not in "0123456789abcdefABCDEF" for d in digits):
                self.fail("bad escape \\" + c)
            self.i += size
            return chr(int(digits, 16))
        if c == "c":
            if self.i >= self.n or not p[self.i].isalpha() or ord(p[self.i]) > 127:
                self.fail("bad escape \\c")
            self.i += 1
            return chr(ord(p[self.i - 1].upper()) - 64)
        if c == "0":
            k = self.i
            while k < self.n and k < self.i + 2 and p[k] in "01234567":
                k += 1
            value = int("0" + p[self.i:k], 8)
            self.i = k
            return chr(value)
        if c.isalnum() and ord(c) < 128:
            self.fail("bad escape \\" + c)
        return c

    def category(self, negated):
        m = re.compile(r"\{(\w+)\}").match(self.p, self.i)
        table = _NOT_CATEGORY if negated else _CATEGORY
        if not m or m.group(1) not in table:
            self.fail("unknown Unicode category")
        self.i = m.end()
        return table[m.group(1)]

    def charclass(self, flags):
        p, n = self.p, self.n
        negated = self.i < n and p[self.i] == "^"
        if negated:
            self.i += 1
        items = []          # 能放进 re 字符集 [] 里的
        cats = []           # 放不进去的（\p{L} 这种），在外面用“或”接上
        first = True
        while True:
            if self.i >= n:
                self.fail("unterminated character set")
            if p[self.i] == "]" and not first:
                self.i += 1
                break
            first = False
            kind, value = self.class_atom()
            if kind == "char" and self.i + 1 < n and p[self.i] == "-" and p[self.i + 1] != "]":
                if p[self.i + 1] == "[":
                    self.fail("character class subtraction is not supported")
                self.i += 1
                kind2, value2 = self.class_atom()
                if kind2 != "char" or ord(value2) < ord(value):
                    self.fail("bad character range")
                items.append(_class_char(value) + "-" + _class_char(value2))
            elif kind == "char":
                items.append(_class_char(value))
            elif kind == "src":
                items.append(value)
            else:
                cats.append(value)
        inner = "".join(items)
        if not negated:
            alts = cats + (["[" + inner + "]"] if items else [])
            src = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        else:
            body = "[^" + inner + "]" if items else r"[\s\S]"
            src = "(?!" + "|".join(cats) + ")" + body if cats else body
        return ("set", src, flags.i)

    def class_atom(self):
        p = self.p
        c = p[self.i]
        self.i += 1
        if c != "\\":
            return "char", c
        if self.i >= self.n:
            self.fail("bad escape (end of pattern)")
        c = p[self.i]
        self.i += 1
        if c in _CLASS_ESC:
            return "src", _CLASS_ESC[c]
        if c in "pP":
            return "cat", self.category(c == "P")
        if c == "b":
            return "char", "\b"
        return "char", self.char_escape(c)


def _cat(items):
    """一串节点接起来：里面的 cat 摊平，挨着的文字合并。"""
    out = []
    for item in items:
        for node in (item[1] if item[0] == "cat" else [item]):
            if node[0] == "str" and out and out[-1][0] == "str" and out[-1][2] == node[2]:
                out[-1] = ("str", out[-1][1] + node[1], node[2])
            else:
                out.append(node)
    return out[0] if len(out) == 1 else ("cat", out)


def _parse(pattern, verbose, ignore_case):
    parser = _Parser(pattern)
    tree = parser.parse(_Flags(i=bool(ignore_case), x=bool(verbose), m=False, s=False, n=False))
    return tree, parser.groups


# ───────────────────────── 写成 re ─────────────────────────

class _NotRe(Exception):
    """这一段 re 写不出来（\\G、不定长的后顾）。"""


def _width(node):
    """(最少几个字, 最多几个字)，最多为 None：不限。"""
    kind = node[0]
    if kind == "set":
        return 1, 1
    if kind == "str":
        return len(node[1]), len(node[1])
    if kind == "cat":
        lo, hi = 0, 0
        for c in node[1]:
            a, b = _width(c)
            lo += a
            hi = None if hi is None or b is None else hi + b
        return lo, hi
    if kind == "alt":
        widths = [_width(c) for c in node[1]]
        his = [b for a, b in widths]
        return min(a for a, b in widths), None if None in his else max(his)
    if kind == "rep":
        a, b = _width(node[1])
        return a * node[2], None if node[3] is None or b is None else b * node[3]
    if kind == "group":
        return _width(node[2])
    if kind == "atomic":
        return _width(node[1])
    if kind == "ref":
        return 0, None
    return 0, 0         # look、anchor


def _with_case(src, ic, global_ic):
    if ic == global_ic:
        return src
    return ("(?i:" if ic else "(?-i:") + src + ")"


def _emit(node, ic, relaxed=False):
    """
    树写成 re 的写法（ic：整个正则编的时候带不带 IGNORECASE）。写不出来抛 _NotRe。
    relaxed：放宽（找可能的开头用）——写不出来的断言当成成立，写不出来的原子组当成普通的组；这样能匹配的只多不少。
    """
    kind = node[0]
    if kind == "set":
        return _with_case(node[1], node[2], ic)
    if kind == "str":
        return _with_case(re.escape(node[1]), node[2], ic)
    if kind == "cat":
        return "".join("(?:" + _emit(c, ic, relaxed) + ")" if c[0] == "alt" else _emit(c, ic, relaxed) for c in node[1])
    if kind == "alt":
        return "|".join(_emit(c, ic, relaxed) for c in node[1])
    if kind == "rep":
        _, child, lo, hi, lazy = node
        q = {(0, None): "*", (1, None): "+", (0, 1): "?"}.get((lo, hi))
        if q is None:
            q = "{%d}" % lo if lo == hi else "{%d,}" % lo if hi is None else "{%d,%d}" % (lo, hi)
        return _emit_atom(child, ic, relaxed) + q + ("?" if lazy else "")
    if kind == "group":
        return "(?P<_g%d>%s)" % (node[1], _emit(node[2], ic, relaxed))
    if kind == "atomic":
        try:
            if not _ATOMIC_OK:
                raise _NotRe
            return "(?>" + _emit(node[1], ic) + ")"
        except _NotRe:
            if not relaxed:
                raise
            return "(?:" + _emit(node[1], ic, True) + ")"
    if kind == "look":
        _, behind, neg, child = node
        try:
            inner = _emit(child, ic)
            if behind:
                lo, hi = _width(child)
                if lo != hi:
                    raise _NotRe
            return "(?" + ("<" if behind else "") + ("!" if neg else "=") + inner + ")"
        except _NotRe:
            if not relaxed:
                raise
            return _behind_hint(child, ic) if behind and not neg else "(?:)"
    if kind == "ref":
        return _with_case("(?P=_g%d)" % node[1], node[2], ic)
    if kind == "shift":
        if not relaxed:
            raise _NotRe
        return "(?:)"
    if node[1] == AT_G:
        if not relaxed:
            raise _NotRe
        return "(?:)"
    return _ANCHOR_RE[node[1]]


_HINT_CHARS = 4         # 后顾的提示最多看前面几个字
_HINT_WAYS = 24         # 提示最多分几种情况


def _behind_hint(child, ic):
    """
    re 写不出来的后顾 (?<=child)，放宽时不整个去掉，换成一个定长的必要条件：前面紧挨着的几个字得是 child 结尾可能的样子。
    比如 (?<=(?<!\\w)def[ \\t]+) → 前面是“3 个空白”“f 加 2 个空白”或“ef 加 1 个空白”之一；这样 def 后面的名字才会被拿去确认，
    不是每个单词都要用匹配器试一遍。算不出来（child 能什么都不匹配、情况太多）就当成成立。
    """
    try:
        ways = _heads(_reverse(child), _HINT_CHARS, ic)
    except error:
        return "(?:)"
    if not ways or any(not chars for chars, done in ways):
        return "(?:)"
    return "(?:" + "|".join("(?<=" + "".join(reversed(chars)) + ")" for chars, done in ways) + ")"


def _heads(node, k, ic):
    """
    node 匹配的文字的头几个字（至多 k 个）可能是什么样：[(每个字的 re 写法…, 完了)]。完了：node 不到 k 个字就匹配完了
    （后面的接着往下算）；没完：到 k 个字截住了。断言当成不存在（只会多算，不会少算）。情况太多返回 None。
    """
    kind = node[0]
    if kind == "set":
        return [((_with_case(node[1], node[2], ic),), True)]
    if kind == "str":
        return [(tuple(_with_case(re.escape(c), node[2], ic) for c in node[1][:k]), len(node[1]) <= k)]
    if kind in ("look", "anchor"):
        return [((), True)]
    if kind in ("group", "atomic"):
        return _heads(node[-1], k, ic)
    if kind == "alt":
        ways = []
        for c in node[1]:
            more = _heads(c, k, ic)
            if more is None:
                return None
            ways += more
        return _unique(ways)
    if kind == "cat":
        ways = [((), True)]
        for c in node[1]:
            ways = _extend(ways, c, k, ic)
            if ways is None:
                return None
        return ways
    if kind == "rep":
        _, child, lo, hi, _lazy = node
        ways, now = [], [((), True)]
        count = 0
        while now:
            if count >= lo:
                ways += [w for w in now if w[1]]          # 到这里不再重复
            ways += [w for w in now if not w[1]]          # 已经够 k 个字
            if hi is not None and count >= hi or count > k + lo:
                break
            now = _extend([w for w in now if w[1]], child, k, ic)
            if now is None:
                return None
            count += 1
        return _unique(ways)
    return None         # 反向引用：不知道是什么字


def _extend(ways, node, k, ic):
    """已有的头几个字后面再接上 node。"""
    out = []
    for chars, done in ways:
        if not done or len(chars) >= k:
            out.append((chars, False))
            continue
        more = _heads(node, k - len(chars), ic)
        if more is None:
            return None
        out += [(chars + c, d) for c, d in more]
    return _unique(out)


def _unique(ways):
    seen = set()
    out = []
    for w in ways:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out if len(out) <= _HINT_WAYS else None


def _emit_atom(node, ic, relaxed):
    """量词前面的那一段：不是单个东西就用 (?:…) 包起来。"""
    src = _emit(node, ic, relaxed)
    kind = node[0]
    if kind == "group" or (kind == "set" or kind == "str" and len(node[1]) == 1) and not src.startswith("("):
        return src
    return "(?:" + src + ")"


def _re(src, ic):
    try:
        return re.compile(src, re.IGNORECASE if ic else 0)
    except (re.error, OverflowError, RecursionError):
        return None


def _strip_g(node):
    """每条路都以 \\G 开头时，返回去掉这些 \\G 的树（只能在开始的位置匹配）；不是返回 None。"""
    kind = node[0]
    if kind == "anchor" and node[1] == AT_G:
        return ("cat", [])
    if kind == "cat" and node[1]:
        first = _strip_g(node[1][0])
        return None if first is None else ("cat", [first] + node[1][1:])
    if kind == "alt":
        parts = [_strip_g(c) for c in node[1]]
        return None if None in parts else ("alt", parts)
    if kind == "group":
        inner = _strip_g(node[2])
        return None if inner is None else ("group", node[1], inner)
    return None


def _reverse(node):
    """
    倒过来的树：在倒过来的文字上往前匹配，和原来的树在原来的文字上往前匹配是一回事（.NET 的后顾就是这样从右往左匹配的）。
    前后顺序对调、前瞻和后顾对调、开头和结尾对调；选择的先后、贪婪 / 懒惰、原子组不变。后顾里的组不记（反向引用不支持）。
    """
    kind = node[0]
    if kind == "str":
        return ("str", node[1][::-1], node[2])
    if kind == "cat":
        return ("cat", [_reverse(c) for c in reversed(node[1])])
    if kind == "alt":
        return ("alt", [_reverse(c) for c in node[1]])
    if kind == "rep":
        return ("rep", _reverse(node[1]), node[2], node[3], node[4])
    if kind == "group":
        return _reverse(node[2])
    if kind == "atomic":
        return ("atomic", _reverse(node[1]))
    if kind == "look":
        return ("look", not node[1], node[2], _reverse(node[3]))
    if kind == "ref":
        raise error("backreference inside a lookbehind is not supported")
    if kind == "anchor":
        return ("anchor", _MIRROR[node[1]])
    return node         # set


def _has_refs(node):
    kind = node[0]
    if kind == "ref":
        return True
    if kind in ("cat", "alt"):
        return any(_has_refs(c) for c in node[1])
    if kind in ("rep", "atomic"):
        return _has_refs(node[1])
    if kind == "group":
        return _has_refs(node[2])
    if kind == "look":
        return _has_refs(node[3])
    if kind == "shift":
        return any(_has_refs(c) for c in node[2])
    return False


def _hard(node, ic):
    """re 写不出来的断言（不定长的后顾、\\G 之类），要匹配器自己判断，往往还慢。"""
    if node[0] not in ("look", "anchor"):
        return False
    try:
        _emit(node, ic)
        return False
    except _NotRe:
        return True


def _hoist(node, ic):
    """
    断言后面紧跟着定长的字（文字、单个字的字符集）时，先匹配这些字，再回到原来的位置判断断言：
    (?<=[\\w$][ \\t]+)of → of，退回 2 个字判断后顾。断言不吃字、这些字也只有一种匹配法，所以结果一样，
    可是在一行空白上不用每个位置都往回量一遍空白。只动 re 写不出来的断言；前瞻、后顾里面的等编它们的时候再动。
    ("shift", 退回几个字, [断言…]) 放在那些字后面。
    """
    kind = node[0]
    if kind == "cat":
        items = [_hoist(c, ic) for c in node[1]]
        out = []
        k = 0
        while k < len(items):
            if items[k][0] not in ("look", "anchor"):
                out.append(items[k])
                k += 1
                continue
            asserts = []
            while k < len(items) and items[k][0] in ("look", "anchor"):
                asserts.append(items[k])
                k += 1
            chars = []
            while k < len(items) and items[k][0] in ("str", "set"):
                chars.append(items[k])
                k += 1
            if chars and any(_hard(a, ic) for a in asserts):
                out.extend(chars)
                out.append(("shift", sum(len(c[1]) if c[0] == "str" else 1 for c in chars), asserts))
            else:
                out.extend(asserts + chars)
        return ("cat", out)
    if kind == "alt":
        return ("alt", [_hoist(c, ic) for c in node[1]])
    if kind == "rep":
        return ("rep", _hoist(node[1], ic), node[2], node[3], node[4])
    if kind == "group":
        return ("group", node[1], _hoist(node[2], ic))
    return node


def _loose_safe(node, ic, dropped=False):
    """
    放宽的正则（_emit(…, relaxed=True)）在长的文字上安全吗：去掉的断言后面还有不限次数的重复，就可能比真的正则慢得多
    （去掉的断言本来能早早挡住那些回溯）。返回 (安全, 走到这里之前去掉过断言没有)。
    """
    kind = node[0]
    if kind == "cat":
        for c in node[1]:
            safe, dropped = _loose_safe(c, ic, dropped)
            if not safe:
                return False, True
        return True, dropped
    if kind == "alt":
        after = dropped
        for c in node[1]:
            safe, d = _loose_safe(c, ic, dropped)
            if not safe:
                return False, True
            after = after or d
        return True, after
    if kind == "rep":
        safe, d = _loose_safe(node[1], ic, dropped)
        if not safe or node[3] is None and (dropped or d):
            return False, True
        return True, d
    if kind == "group":
        return _loose_safe(node[2], ic, dropped)
    if kind == "atomic":
        try:
            _emit(node, ic)
            return True, dropped
        except _NotRe:
            return _loose_safe(node[1], ic, True)       # 放宽后成了普通的组，可以回溯进去
    if kind == "shift" or _hard(node, ic):
        return True, True
    return True, dropped


# ───────────────────────── 匹配器 ─────────────────────────
# 程序是一串指令（元组，第一项是种类）；回溯用一个栈，不用递归（长的行也不会太深）。

(_ONE, _STR, _RUN, _SPLIT, _JMP, _SAVE, _CHECK, _RE_LOOK, _RE_BEHIND, _VM_LOOK, _RE_ATOMIC, _VM_ATOMIC,
 _ANCHOR, _REF, _MOVE, _MATCH) = range(16)
_BT_BRANCH, _BT_SLOT, _BT_GREEDY, _BT_LAZY, _BT_CAPS = range(5)
_WORD_B = re.compile(r"\b")


class _Compiler:
    def __init__(self, ic, groups, keep_groups):
        self.ic = ic
        self.slots = 2 * groups         # 每个组两格（开始、结束），后面是循环用的格子
        self.keep_groups = keep_groups  # 有反向引用：组要自己记，含组的部分不能交给 re
        self.leaves = {}

    def leaf(self, src, ic):
        key = (src, ic)
        r = self.leaves.get(key)
        if r is None:
            r = self.leaves[key] = re.compile(src, re.IGNORECASE if ic else 0)
        return r

    def delegate(self, node):
        """这一段能整个交给 re 就返回编好的 re，不能返回 None。"""
        if self.keep_groups and _has_groups_or_refs(node):
            return None
        try:
            return _re(_emit(node, self.ic), self.ic)
        except _NotRe:
            return None

    def program(self, node):
        if not self.keep_groups:
            node = _hoist(node, self.ic)
        code = []
        self.compile(node, code)
        code.append((_MATCH,))
        return code

    def compile(self, node, code):
        kind = node[0]
        if kind == "set":
            code.append((_ONE, self.leaf(node[1], node[2])))
        elif kind == "str":
            if len(node[1]) == 1:
                code.append((_ONE, self.leaf(re.escape(node[1]), node[2])))
            elif node[1]:
                code.append((_STR, self.leaf(re.escape(node[1]), node[2]), len(node[1])))
        elif kind == "cat":
            for c in node[1]:
                self.compile(c, code)
        elif kind == "alt":
            jumps = []
            for k, branch in enumerate(node[1]):
                if k == len(node[1]) - 1:
                    self.compile(branch, code)
                    break
                split = len(code)
                code.append(None)
                self.compile(branch, code)
                jumps.append(len(code))
                code.append(None)
                code[split] = (_SPLIT, split + 1, len(code))
            for j in jumps:
                code[j] = (_JMP, len(code))
        elif kind == "rep":
            self.compile_rep(node, code)
        elif kind == "group":
            code.append((_SAVE, 2 * node[1]))
            self.compile(node[2], code)
            code.append((_SAVE, 2 * node[1] + 1))
        elif kind == "atomic":
            r = self.delegate(node[1])
            code.append((_RE_ATOMIC, r) if r is not None else (_VM_ATOMIC, self.program(node[1])))
        elif kind == "look":
            _, behind, neg, child = node
            r = self.delegate(node)             # 整个断言 re 写得出来（定长的后顾也行）：re 就地判断
            if r is not None:
                code.append((_RE_LOOK, r))
            elif behind:                        # 不定长的后顾：倒过来，在倒过来的文字上往前匹配
                back = _reverse(child)
                r = self.delegate(back)
                code.append((_RE_BEHIND, r, neg) if r is not None else (_VM_LOOK, True, neg, self.program(back)))
            else:
                code.append((_VM_LOOK, False, neg, self.program(child)))
        elif kind == "ref":
            code.append((_REF, 2 * node[1], node[2]))
        elif kind == "shift":
            code.append((_MOVE, -node[1]))
            for a in node[2]:
                self.compile(a, code)
            code.append((_MOVE, node[1]))
        else:
            code.append((_ANCHOR, node[1]))

    def compile_rep(self, node, code):
        _, child, lo, hi, lazy = node
        one = child[1] if child[0] == "set" else re.escape(child[1]) if child[0] == "str" and len(child[1]) == 1 else None
        if one is not None:                     # 单个字重复：re 一次量出能连着匹配几个
            run = self.leaf("(?:%s)*" % one if hi is None else "(?:%s){0,%d}" % (one, hi), child[2])
            code.append((_RUN, run, lo, hi, lazy))
            return
        if lo + (hi or 0) > _MAX_COPIES:
            raise error("repeat count too large for the fallback matcher")
        for _ in range(lo):
            self.compile(child, code)
        if hi is None:
            loop = len(code)
            code.append(None)
            mark = self.slots
            self.slots += 1
            code.append((_SAVE, mark))
            self.compile(child, code)
            code.append((_CHECK, mark))         # 这一圈一个字都没吃：不再转（不然会一直原地打转）
            code.append((_JMP, loop))
            end = len(code)
            code[loop] = (_SPLIT, end, loop + 1) if lazy else (_SPLIT, loop + 1, end)
        else:
            splits = []
            for _ in range(hi - lo):
                splits.append(len(code))
                code.append(None)
                self.compile(child, code)
            end = len(code)
            for s in splits:
                code[s] = (_SPLIT, end, s + 1) if lazy else (_SPLIT, s + 1, end)


def _has_groups_or_refs(node):
    kind = node[0]
    if kind in ("ref", "group"):
        return True
    if kind in ("cat", "alt"):
        return any(_has_groups_or_refs(c) for c in node[1])
    if kind in ("rep", "atomic"):
        return _has_groups_or_refs(node[1])
    if kind == "look":
        return _has_groups_or_refs(node[3])
    return False


def _anchor(kind, t, i, n, g):
    if kind == AT_G:
        return i == g
    if kind == START:
        return i == 0
    if kind == END:
        return i == n
    if kind == END_NL:
        return i == n or (i == n - 1 and t[i] == "\n")
    if kind == START_NL:
        return i == 0 or (i == 1 and t[0] == "\n")
    if kind == LINE_START:
        return i == 0 or t[i - 1] == "\n"
    if kind == LINE_END:
        return i == n or t[i] == "\n"
    at = _WORD_B.match(t, i) is not None
    return at if kind == WORD_B else not at


def _run(code, t, rt, i, g, caps):
    """
    从 i 开始照 code 匹配文字 t（rt 是倒过来的 t，后顾用；g 是 \\G 的位置；caps 是组和循环用的格子）。
    成功返回匹配结尾的位置，不成返回 -1。
    """
    n = len(t)
    stack = []
    pc = 0
    while True:
        op = code[pc]
        kind = op[0]
        if kind == _ONE:
            if i < n and op[1].match(t, i) is not None:
                i += 1
                pc += 1
                continue
        elif kind == _STR:
            if op[1].match(t, i) is not None:
                i += op[2]
                pc += 1
                continue
        elif kind == _RUN:
            _, r, lo, hi, lazy = op
            count = r.match(t, i).end() - i
            if count >= lo:
                if lazy:
                    if count > lo:
                        stack.append((_BT_LAZY, pc + 1, i, lo + 1, count))
                    i += lo
                else:
                    if count > lo:
                        stack.append((_BT_GREEDY, pc + 1, i, count - 1, lo))
                    i += count
                pc += 1
                continue
        elif kind == _SPLIT:
            stack.append((_BT_BRANCH, op[2], i))
            pc = op[1]
            continue
        elif kind == _JMP:
            pc = op[1]
            continue
        elif kind == _SAVE:
            s = op[1]
            stack.append((_BT_SLOT, s, caps[s]))
            caps[s] = i
            pc += 1
            continue
        elif kind == _CHECK:
            if caps[op[1]] != i:
                pc += 1
                continue
        elif kind == _ANCHOR:
            if _anchor(op[1], t, i, n, g):
                pc += 1
                continue
        elif kind == _RE_LOOK:
            if op[1].match(t, i) is not None:
                pc += 1
                continue
        elif kind == _RE_BEHIND:
            if (op[1].match(rt, n - i) is None) == op[2]:
                pc += 1
                continue
        elif kind == _VM_LOOK:
            _, behind, neg, sub = op
            if behind:
                found = _run(sub, rt, t, n - i, n - g, [None] * len(caps)) >= 0
            else:
                saved = caps[:]
                found = _run(sub, t, rt, i, g, caps) >= 0
                if found and not neg:
                    stack.append((_BT_CAPS, saved))
                else:
                    caps[:] = saved
            if found != neg:
                pc += 1
                continue
        elif kind == _RE_ATOMIC:
            m = op[1].match(t, i)
            if m is not None:
                i = m.end()
                pc += 1
                continue
        elif kind == _VM_ATOMIC:
            saved = caps[:]
            j = _run(op[1], t, rt, i, g, caps)
            if j >= 0:
                stack.append((_BT_CAPS, saved))
                i = j
                pc += 1
                continue
            caps[:] = saved
        elif kind == _REF:
            a, b = caps[op[1]], caps[op[1] + 1]
            if a is not None and b is not None:
                size = b - a
                piece = t[i:i + size]
                if piece == t[a:b] or op[2] and len(piece) == size and piece.lower() == t[a:b].lower():
                    i += size
                    pc += 1
                    continue
        elif kind == _MOVE:
            i += op[1]
            pc += 1
            continue
        else:
            return i            # _MATCH
        # 不成：退回最近的选择点
        while True:
            if not stack:
                return -1
            e = stack.pop()
            back = e[0]
            if back == _BT_BRANCH:
                pc, i = e[1], e[2]
                break
            if back == _BT_SLOT:
                caps[e[1]] = e[2]
            elif back == _BT_GREEDY:
                _, pc, start, count, lo = e
                if count > lo:
                    stack.append((_BT_GREEDY, pc, start, count - 1, lo))
                i = start + count
                break
            elif back == _BT_LAZY:
                _, pc, start, count, top = e
                if count < top:
                    stack.append((_BT_LAZY, pc, start, count + 1, top))
                i = start + count
                break
            else:
                caps[:] = e[1]


class _Match:
    __slots__ = ("_start", "_end")

    def __init__(self, start, end):
        self._start = start
        self._end = end

    def start(self):
        return self._start

    def end(self):
        return self._end

    def span(self):
        return self._start, self._end


class _Anchored:
    """每条路都以 \\G 开头：只能在开始的位置匹配。"""
    __slots__ = ("pattern", "_core")

    def __init__(self, pattern, core):
        self.pattern = pattern
        self._core = core

    def search(self, string, pos=0):
        return self._core.match(string, max(0, pos))


class _Engine:
    """
    用上面的匹配器跑的正则。找可能的开头用两种 re（都只是“真的正则能在这里匹配，它们一定也能”）：
    - loose：整个正则放宽（做不到的断言当成成立）——筛得最干净，但去掉的断言本来能早早挡住的回溯，它挡不住，
      长的行上可能慢到平方级（YAML 的键：后顾去掉以后，一行 3000 个 1 要来回试几百万次）；
    - head：开头那一段能写成 re 的（到第一个做不到的地方为止）——筛得松一些，但它做的事真的正则也要做，不会更慢。
    去掉的断言后面没有不限次数的重复（_loose_safe）、或者剩下的文字不长时用 loose，不然用 head。
    """
    __slots__ = ("pattern", "_code", "_slots", "_loose", "_head", "_loose_safe", "_anchored")

    def __init__(self, pattern, code, slots, loose, head, loose_safe, anchored):
        self.pattern = pattern
        self._code = code
        self._slots = slots
        self._loose = loose
        self._head = head
        self._loose_safe = loose_safe
        self._anchored = anchored

    def search(self, string, pos=0):
        n = len(string)
        pos = max(0, pos)
        if pos > n:
            return None
        rt = string[::-1]
        if self._anchored:
            end = _run(self._code, string, rt, pos, pos, [None] * self._slots)
            return _Match(pos, end) if end >= 0 else None
        pre = self._loose if self._loose_safe or n - pos <= _LOOSE_LIMIT else self._head
        i = pos
        while i <= n:
            if pre is not None:
                m = pre.search(string, i)       # 放宽了的 re 都匹配不上的位置，真的正则更匹配不上
                if m is None:
                    return None
                i = m.start()
            end = _run(self._code, string, rt, i, pos, [None] * self._slots)
            if end >= 0:
                return _Match(i, end)
            i += 1
        return None


def compile(pattern, verbose=False, ignore_case=False):
    """编一个 .NET 写法的正则（verbose：忽略空白的写法）。结果有 search(文字, 开始=0)。"""
    tree, groups = _parse(pattern, verbose, ignore_case)
    ic = bool(ignore_case)
    try:
        r = _re(_emit(tree, ic), ic)
        if r is not None:
            return r
    except _NotRe:
        pass
    core = _strip_g(tree)
    if core is not None:
        try:
            r = _re(_emit(core, ic), ic)
            if r is not None:
                return _Anchored(pattern, r)
        except _NotRe:
            pass
    refs = _has_refs(tree)
    compiler = _Compiler(ic, groups, refs)
    code = compiler.program(tree)
    if core is not None:
        return _Engine(pattern, code, compiler.slots, None, None, False, True)
    loose = _re(_emit(tree, ic, relaxed=True), ic)
    head = _head(tree if refs else _hoist(tree, ic), ic)       # 挪过断言的树：head 能多带上先匹配的那些字
    return _Engine(pattern, code, compiler.slots, loose, _re(head, ic) if head else None, _loose_safe(tree, ic)[0], False)


def _head(tree, ic):
    """开头那一段能写成 re 的写法（到第一个写不出来的地方为止）；一段都没有返回 ""。"""
    parts = []
    for item in tree[1] if tree[0] == "cat" else [tree]:
        try:
            src = _emit(item, ic)
        except _NotRe:
            break
        parts.append("(?:" + src + ")" if item[0] == "alt" else src)
    return "".join(parts)
