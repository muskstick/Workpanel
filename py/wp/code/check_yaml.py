"""
YAML 的检查（同 C# CodeCheck.Yaml.cs 的意思）。C# 用 YamlDotNet；这里没有现成的 YAML 解析器，照 libyaml（YamlDotNet、PyYAML 都是照它写的）
的扫描和解析规则自己写了一份：只认结构（缩进、冒号、- 、引号、括号、锚点、标签、多行文字），不生成数据。
- 扫描、解析出错的说法和标红的位置跟 C# 版一样（换成中文）；
- 几处比 libyaml 宽松（宁可漏报，和 YamlDotNet 一样）：- ? : 后面的 Tab 不算错；... 后面可以直接接一个不带 --- 的文档；
  锚点名字允许 YAML 1.2 的字符；标签后面可以直接跟 , ] }；
- 同 C#：模板文件（{{ }}、{% %}）不查；同一个映射里键写了两次只说“可能有错”；*名字 引用了没定义的锚点算错。
"""
import re

from wp.code import issues

TEMPLATE_MARKS = re.compile(r"(?:^|\n)[ \t-]*\{\{|\{%|\{\{-")
# Go 模板（Helm）：{{ .Values.x }}、{{ $x }}、{{ include … }}。前面带 $ 的 ${{ }} 是 GitHub Actions 的写法，不算
GO_TEMPLATE = re.compile(r"(?<!\$)\{\{-?\s*(?:[.$]|/\*|(?:include|template|tpl|toYaml|if|else|end|range|with|define)\b)")
TEMPLATE_NOTE = "这是模板文件（里面有 {{ }} 或 {% %}），渲染之前不是合法的 YAML，所以不检查"
# YAML 1.1 把这三个字符当成换行；编辑器里它们不换行，YAML 1.2 也只当普通字符
ODD_BREAKS = "\u0085  "
MAX_FLOW_DEPTH = 1000

ESCAPES = set("0abt\tnvfre \"/\\N_LP")
ESCAPE_CODES = {"x": 2, "u": 4, "U": 8}
FLOW_INDICATORS = ",[]{}"


class _YamlError(Exception):
    """一处错：kind 是出错的种类（决定说法），at 是标红的位置。"""

    def __init__(self, kind, at, detail="", sure=True):
        super().__init__(kind)
        self.kind = kind
        self.at = at
        self.detail = detail
        self.sure = sure


# ───────────────────────── 记号（扫描出来的） ─────────────────────────
# (种类, 开始, 结束, 值)
STREAM_START, STREAM_END = "STREAM-START", "STREAM-END"
DIRECTIVE, DOC_START, DOC_END = "DIRECTIVE", "DOCUMENT-START", "DOCUMENT-END"
BSEQ_START, BMAP_START, BLOCK_END = "BLOCK-SEQUENCE-START", "BLOCK-MAPPING-START", "BLOCK-END"
FSEQ_START, FMAP_START, FSEQ_END, FMAP_END = "[", "{", "]", "}"
KEY, VALUE, BLOCK_ENTRY, FLOW_ENTRY = "KEY", "VALUE", "BLOCK-ENTRY", "FLOW-ENTRY"
ALIAS, ANCHOR, TAG, SCALAR = "ALIAS", "ANCHOR", "TAG", "SCALAR"


class _Scanner:
    """照 libyaml / PyYAML 的扫描器写的：把文字切成记号；简单键（key: value）要等看到冒号才知道，所以记号会先攒着。"""

    def __init__(self, text, odd_breaks, cancel):
        self.s = text
        self.n = len(text)
        self.breaks = "\r\n" + (ODD_BREAKS if odd_breaks else "")
        self.blankz = " \t\0" + self.breaks
        self._plain_run = re.compile("[^" + re.escape(self.breaks) + "﻿]*")      # 一段没有换行、没有 BOM 的字
        self.cancel = cancel
        self.steps = 0
        self.i = 0
        self.line = 0
        self.col = 0
        self.done = False
        self.flow_level = 0
        self.flow_opens = []            # 还没关上的 [ { 的位置
        self.tokens = []
        self.tokens_taken = 0
        self.indent = -1
        self.indents = []
        self.allow_simple_key = True
        self.possible = {}              # flow_level → (记号序号, 必须是键, 位置, 行, 列)
        self.last_plain = None          # 刚扫完的普通（不带引号）值：(开始, 结束, 开始的行, 结束的行)
        self.tokens.append((STREAM_START, 0, 0, None))

    # ───── 读字符 ─────

    def peek(self, k=0):
        j = self.i + k
        return self.s[j] if j < self.n else "\0"

    def forward(self, length=1):
        s = self.s
        end = min(self.n, self.i + length)
        if end - self.i > 1 and self._plain_run.match(s, self.i, end).end() == end:
            # 一段里没有换行、没有 BOM：直接跳过去（逐个字符走太慢）
            self.col += end - self.i
            self.i = end
            return
        while length and self.i < self.n:
            ch = s[self.i]
            self.i += 1
            if ch == "\n" or (ch == "\r" and (self.i >= self.n or s[self.i] != "\n")) or (ch in ODD_BREAKS and ch in self.breaks):
                self.line += 1
                self.col = 0
            elif ch != "\ufeff":
                self.col += 1
            length -= 1

    def is_break(self, ch):
        return ch != "\0" and ch in self.breaks

    def is_blankz(self, ch):
        return ch in self.blankz

    def scan_line_break(self):
        ch = self.peek()
        if ch == "\r" and self.peek(1) == "\n":
            self.forward(2)
            return True
        if self.is_break(ch):
            self.forward()
            return True
        return False

    def in_indent(self):
        """现在的位置前面、同一行里只有空白（在缩进里）。"""
        s = self.s
        k = self.i - 1
        while k >= 0 and s[k] not in self.breaks:
            if s[k] not in " \t\ufeff":
                return False
            k -= 1
        return True

    # ───── 记号的进出 ─────

    def check(self, *kinds):
        tokens = self.tokens
        if not tokens or self.possible:         # 没有攒着的记号，或者有可能是键的：要往下看（大多数时候不用）
            while self.need_more():
                self.fetch_more()
        return bool(tokens) and (not kinds or tokens[0][0] in kinds)

    def peek_token(self):
        while self.need_more():
            self.fetch_more()
        return self.tokens[0] if self.tokens else (STREAM_END, self.n, self.n, None)

    def get_token(self):
        while self.need_more():
            self.fetch_more()
        if self.tokens:
            self.tokens_taken += 1
            return self.tokens.pop(0)
        return (STREAM_END, self.n, self.n, None)

    def need_more(self):
        # 过期的“可能是键”在 fetch_more 里清（扫描的位置只在那里变），这里不用每次都清
        if self.done:
            return False
        if not self.tokens:
            return True
        return bool(self.possible) and self.next_possible() == self.tokens_taken

    def next_possible(self):
        best = None
        for key in self.possible.values():
            if best is None or key[0] < best:
                best = key[0]
        return best

    def stale_possible(self):
        for level in list(self.possible):
            key = self.possible[level]
            if key[3] != self.line or self.i - key[2] > 1024:
                if key[1]:
                    raise _YamlError("simple-key", key[2])
                del self.possible[level]

    def save_possible(self):
        required = self.flow_level == 0 and self.indent == self.col
        if self.allow_simple_key:
            self.remove_possible()
            self.possible[self.flow_level] = (self.tokens_taken + len(self.tokens), required, self.i, self.line, self.col)

    def remove_possible(self):
        key = self.possible.pop(self.flow_level, None)
        if key is not None and key[1]:
            raise _YamlError("simple-key", key[2])

    def unwind_indent(self, column):
        if self.flow_level:
            return      # [ ] { } 里不管缩进（PyYAML、libyaml 都这样）
        while self.indent > column:
            self.indent = self.indents.pop()
            self.tokens.append((BLOCK_END, self.i, self.i, None))

    def add_indent(self, column):
        if self.indent < column:
            self.indents.append(self.indent)
            self.indent = column
            return True
        return False

    # ───── 取下一个记号 ─────

    def fetch_more(self):
        self.steps += 1
        if (self.steps & 0xFF) == 0 and self.cancel is not None:
            self.cancel.check()
        self.scan_to_next_token()
        self.stale_possible()
        self.unwind_indent(self.col)
        ch = self.peek()
        if self.i >= self.n:
            return self.fetch_stream_end()
        if ch == "%" and self.col == 0:
            return self.fetch_directive()
        if ch == "-" and self.check_document_marker("-"):
            return self.fetch_document_indicator(DOC_START)
        if ch == "." and self.check_document_marker("."):
            return self.fetch_document_indicator(DOC_END)
        if ch == "[":
            return self.fetch_flow_start(FSEQ_START)
        if ch == "{":
            return self.fetch_flow_start(FMAP_START)
        if ch == "]":
            return self.fetch_flow_end(FSEQ_END)
        if ch == "}":
            return self.fetch_flow_end(FMAP_END)
        if ch == ",":
            return self.fetch_flow_entry()
        if ch == "-" and self.is_blankz(self.peek(1)):
            return self.fetch_block_entry()
        if ch == "?" and (self.flow_level or self.is_blankz(self.peek(1))):
            return self.fetch_key()
        if ch == ":" and (self.flow_level or self.is_blankz(self.peek(1))):
            return self.fetch_value()
        if ch == "*":
            return self.fetch_anchor(ALIAS)
        if ch == "&":
            return self.fetch_anchor(ANCHOR)
        if ch == "!":
            return self.fetch_tag()
        if ch == "|" and not self.flow_level:
            return self.fetch_block_scalar("|")
        if ch == ">" and not self.flow_level:
            return self.fetch_block_scalar(">")
        if ch == "'":
            return self.fetch_flow_scalar("'")
        if ch == '"':
            return self.fetch_flow_scalar('"')
        if self.check_plain():
            return self.fetch_plain()
        raise _YamlError("cannot-start", self.i)

    def scan_to_next_token(self):
        # Tab 可以出现在 [ ] { } 里，或者块里不在缩进里的地方（- ? : 后面也行，同 YamlDotNet）；
        # 缩进里的 Tab 是错（libyaml、PyYAML、YamlDotNet 都不认，只有空白的行也一样）
        while True:
            if self.col == 0 and self.peek() == "\ufeff":
                self.forward()
            while True:
                ch = self.peek()
                if ch == " ":
                    self.forward()
                elif ch == "\t" and self.i < self.n:
                    if not (self.flow_level or not self.allow_simple_key or not self.in_indent()):
                        raise _YamlError("tab-indent", self.i)
                    self.forward()
                else:
                    break
            if self.peek() == "#":
                while self.i < self.n and not self.is_break(self.peek()):
                    self.forward()
            if self.scan_line_break():
                if not self.flow_level:
                    self.allow_simple_key = True
            else:
                break

    def check_document_marker(self, ch):
        return self.col == 0 and self.peek(1) == ch and self.peek(2) == ch and self.is_blankz(self.peek(3))

    def check_plain(self):
        ch = self.peek()
        if ch in "\0 \t-?:,[]{}#&*!|>'\"%@`" or self.is_break(ch):
            nxt = self.peek(1)
            return (ch == "-" and nxt not in " \t" and not self.is_blankz(nxt)) or \
                   (not self.flow_level and ch in "?:" and not self.is_blankz(nxt))
        return True

    def fetch_stream_end(self):
        self.unwind_indent(-1)
        self.remove_possible()
        self.allow_simple_key = False
        self.possible = {}
        self.tokens.append((STREAM_END, self.i, self.i, None))
        self.done = True

    def fetch_directive(self):
        self.unwind_indent(-1)
        self.remove_possible()
        self.allow_simple_key = False
        self.tokens.append(self.scan_directive())

    def fetch_document_indicator(self, kind):
        self.unwind_indent(-1)
        self.remove_possible()
        self.allow_simple_key = False
        start = self.i
        self.forward(3)
        self.tokens.append((kind, start, self.i, None))

    def fetch_flow_start(self, kind):
        self.save_possible()
        self.flow_level += 1
        self.flow_opens.append(self.i)
        self.allow_simple_key = True
        start = self.i
        self.forward()
        self.tokens.append((kind, start, self.i, None))

    def fetch_flow_end(self, kind):
        self.remove_possible()
        if self.flow_level:
            self.flow_level -= 1
            self.flow_opens.pop()
        self.allow_simple_key = False
        start = self.i
        self.forward()
        self.tokens.append((kind, start, self.i, None))

    def fetch_flow_entry(self):
        self.allow_simple_key = True
        self.remove_possible()
        start = self.i
        self.forward()
        self.tokens.append((FLOW_ENTRY, start, self.i, None))

    def fetch_block_entry(self):
        if not self.flow_level:
            if not self.allow_simple_key:
                raise _YamlError("seq-not-allowed", self.i)
            if self.add_indent(self.col):
                self.tokens.append((BSEQ_START, self.i, self.i, None))
        self.allow_simple_key = True
        self.remove_possible()
        start = self.i
        self.forward()
        self.tokens.append((BLOCK_ENTRY, start, self.i, None))

    def fetch_key(self):
        if not self.flow_level:
            if not self.allow_simple_key:
                raise _YamlError("key-not-allowed", self.i)
            if self.add_indent(self.col):
                self.tokens.append((BMAP_START, self.i, self.i, None))
        self.allow_simple_key = not self.flow_level
        self.remove_possible()
        start = self.i
        self.forward()
        self.tokens.append((KEY, start, self.i, None))

    def fetch_value(self):
        key = self.possible.pop(self.flow_level, None)
        if key is not None:
            number, _, at, _, column = key
            self.tokens.insert(number - self.tokens_taken, (KEY, at, at, None))
            if not self.flow_level and self.add_indent(column):
                self.tokens.insert(number - self.tokens_taken, (BMAP_START, at, at, None))
            self.allow_simple_key = False       # 两个简单键不能一个挨一个
        else:
            if not self.flow_level:
                if not self.allow_simple_key:
                    raise _YamlError("value-not-allowed", self.i)
                if self.add_indent(self.col):
                    self.tokens.append((BMAP_START, self.i, self.i, None))
            self.allow_simple_key = not self.flow_level
            self.remove_possible()
        start = self.i
        self.forward()
        self.tokens.append((VALUE, start, self.i, None))

    def fetch_anchor(self, kind):
        self.save_possible()
        self.allow_simple_key = False
        start = self.i
        self.forward()
        k = self.i
        s = self.s
        # YAML 1.2：锚点名字是不含空白和 , [ ] { } 的一串字符（libyaml 只认字母数字，这里宽松一些）
        while k < self.n and s[k] not in " \t,[]{}" and s[k] not in self.breaks and s[k] != "\ufeff":
            k += 1
        if k == self.i:
            raise _YamlError("anchor-name", start)
        name = s[self.i:k]
        self.forward(k - self.i)
        self.tokens.append((kind, start, self.i, name))

    def fetch_tag(self):
        self.save_possible()
        self.allow_simple_key = False
        self.tokens.append(self.scan_tag())

    def fetch_block_scalar(self, style):
        self.allow_simple_key = True
        self.remove_possible()
        self.tokens.append(self.scan_block_scalar(style))

    def fetch_flow_scalar(self, style):
        self.save_possible()
        self.allow_simple_key = False
        self.tokens.append(self.scan_flow_scalar(style))

    def fetch_plain(self):
        as_value = not self.allow_simple_key        # 这里不能是键（比如在“键: ”后面同一行）：是一个值
        self.save_possible()
        self.allow_simple_key = False
        self.tokens.append(self.scan_plain(as_value))

    # ───── 各种记号 ─────

    def scan_directive(self):
        start = self.i
        self.forward()
        k = self.i
        s = self.s
        while k < self.n and (s[k].isalnum() or s[k] in "-_"):
            k += 1
        name = s[self.i:k]
        if not name or (k < self.n and not self.is_blankz(s[k])):
            raise _YamlError("directive", start)
        self.forward(k - self.i)
        while self.peek() in " \t" and self.peek() != "\0":
            self.forward()
        if name == "YAML":
            m = re.match(r"(\d+)\.(\d+)", s[self.i:self.i + 20])
            if not m:
                raise _YamlError("directive", start)
            self.forward(len(m.group(0)))
            value = (int(m.group(1)), int(m.group(2)))
        elif name == "TAG":
            m = re.match(r"(![\w-]*!|!)[ \t]+(\S+)", s[self.i:self.i + 2000])
            if not m:
                raise _YamlError("directive", start)
            self.forward(len(m.group(0)))
            value = (m.group(1), m.group(2))
        else:
            # 不认得的指令：跳到行末（libyaml 也是忽略）
            while self.i < self.n and not self.is_break(self.peek()):
                self.forward()
            value = None
        while self.peek() in " \t" and self.peek() != "\0":
            self.forward()
        if self.peek() == "#":
            while self.i < self.n and not self.is_break(self.peek()):
                self.forward()
        if self.i < self.n and not self.is_break(self.peek()):
            raise _YamlError("directive", start)
        return (DIRECTIVE, start, self.i, (name, value))

    def scan_tag(self):
        start = self.i
        s = self.s
        nxt = self.peek(1)
        if nxt == "<":
            close = s.find(">", self.i + 2)
            nl = min([x for x in (s.find("\n", self.i), s.find("\r", self.i)) if x >= 0] or [self.n])
            if close < 0 or close > nl or close == self.i + 2:
                raise _YamlError("tag", start)
            self.forward(close + 1 - self.i)
            handle, suffix = None, s[start + 2:close]
        elif self.is_blankz(nxt) or (self.flow_level and nxt in FLOW_INDICATORS):
            self.forward()
            handle, suffix = None, "!"
        else:
            k = self.i + 1
            while k < self.n and not self.is_blankz(s[k]) and not (self.flow_level and s[k] in FLOW_INDICATORS):
                k += 1
            body = s[self.i:k]
            second = body.find("!", 1)
            if second > 0 and re.fullmatch(r"![\w-]*!", body[:second + 1]):
                handle, suffix = body[:second + 1], body[second + 1:]
                if not suffix:
                    raise _YamlError("tag", start)
            else:
                handle, suffix = "!", body[1:]
            self.forward(k - self.i)
        ch = self.peek()
        if not self.is_blankz(ch) and not (self.flow_level and ch in FLOW_INDICATORS):
            raise _YamlError("tag", start)
        return (TAG, start, self.i, (handle, suffix))

    def scan_block_scalar(self, style):
        start = self.i
        s = self.s
        self.forward()
        # 头：+ - 和 1~9（顺序随意），后面只能是空白或注释
        increment = None
        ch = self.peek()
        if ch in "+-" and ch != "\0":
            self.forward()
            ch = self.peek()
            if ch.isdigit() and ch != "\0":
                if ch == "0":
                    raise _YamlError("block-scalar", self.i)
                increment = int(ch)
                self.forward()
        elif ch.isdigit() and ch != "\0" and "0" <= ch <= "9":
            if ch == "0":
                raise _YamlError("block-scalar", self.i)
            increment = int(ch)
            self.forward()
            ch = self.peek()
            if ch in "+-" and ch != "\0":
                self.forward()
        if not self.is_blankz(self.peek()):
            raise _YamlError("block-scalar", self.i)
        while self.peek() in " \t" and self.peek() != "\0":
            self.forward()
        if self.peek() == "#":
            while self.i < self.n and not self.is_break(self.peek()):
                self.forward()
        if self.i < self.n and not self.is_break(self.peek()):
            raise _YamlError("block-scalar", self.i)
        self.scan_line_break()
        # 定缩进：没给数字时，看第一行有内容的行
        min_indent = max(1, self.indent + 1)
        if increment is None:
            indent = self.block_breaks(0, start)
            indent = max(indent, min_indent)
        else:
            indent = min_indent + increment - 1
            self.block_breaks(indent, start)
        while self.col == indent and self.i < self.n:
            # 一行内容
            while self.i < self.n and not self.is_break(self.peek()):
                self.forward()
            if not self.scan_line_break():
                break
            self.block_breaks(indent, start)
        return (SCALAR, start, self.i, (False, ""))

    def block_breaks(self, indent, start):
        """多行文字里：跳过缩进和空行。indent 为 0 时顺便量出第一行有内容的行缩进了多少。"""
        max_indent = 0
        while True:
            while (not indent or self.col < indent) and self.peek() == " ":
                self.forward()
            if self.col > max_indent:
                max_indent = self.col
            if (not indent or self.col < indent) and self.peek() == "\t" and self.i < self.n:
                raise _YamlError("tab-indent", self.i)
            if not self.is_break(self.peek()):
                break
            self.scan_line_break()
        return max_indent

    def scan_flow_scalar(self, style):
        start = self.i
        double = style == '"'
        s = self.s
        quote = s[start]
        start_line = self.line
        self.forward()
        chunks = []
        while True:
            # 一段非空白
            while True:
                k = self.i
                while k < self.n and s[k] not in "'\"\\ \t" and s[k] not in self.breaks:
                    k += 1
                if k > self.i:
                    chunks.append(s[self.i:k])
                    self.forward(k - self.i)
                ch = self.peek()
                if self.i >= self.n:
                    raise _YamlError("quote-eof", start)
                if not double and ch == "'" and self.peek(1) == "'":
                    chunks.append("'")
                    self.forward(2)
                elif (double and ch == "'") or (not double and ch in "\"\\"):
                    chunks.append(ch)
                    self.forward()
                elif double and ch == "\\":
                    self.forward()
                    e = self.peek()
                    if self.i >= self.n:
                        raise _YamlError("quote-eof", start)
                    if e in ESCAPES:
                        chunks.append("\\" + e)
                        self.forward()
                    elif e in ESCAPE_CODES:
                        length = ESCAPE_CODES[e]
                        for j in range(1, length + 1):
                            if self.peek(j) not in "0123456789abcdefABCDEF" or self.peek(j) == "\0":
                                raise _YamlError("escape-hex", self.i - 1, e)
                        chunks.append(s[self.i - 1:self.i + 1 + length])
                        self.forward(1 + length)
                    elif self.is_break(e):
                        self.scan_line_break()
                        self.flow_scalar_breaks(start, double, start_line)
                    else:
                        raise _YamlError("escape", self.i - 1, e)
                else:
                    break
            if self.peek() == quote:
                break
            # 空白、换行
            while self.peek() in " \t" and self.i < self.n:
                self.forward()
            if self.i >= self.n:
                raise _YamlError("quote-eof", start)
            if self.is_break(self.peek()):
                self.scan_line_break()
                self.flow_scalar_breaks(start, double, start_line)
                chunks.append(" ")
            else:
                chunks.append(" ")
        self.forward()
        return (SCALAR, start, self.i, (False, "".join(chunks)))

    def flow_scalar_breaks(self, start, double, start_line):
        """引号里换了行：下一行不能是文档分隔线；块里的下一行要比键名缩进得更多（YamlDotNet 也这样查）。"""
        while True:
            if self.col == 0 and (self.s.startswith("---", self.i) or self.s.startswith("...", self.i)) and self.is_blankz(self.peek(3)):
                raise _YamlError("quote-document", self.i)
            while self.peek() in " \t" and self.i < self.n:
                self.forward()
            if self.is_break(self.peek()):
                self.scan_line_break()
                continue
            if self.i < self.n and not self.flow_level and self.col <= self.indent:
                raise _YamlError("quote-indent-double" if double else "quote-indent-single", start)
            return

    def scan_plain(self, as_value=False):
        start = self.i
        s = self.s
        start_line = end_line = self.line
        indent = self.indent + 1
        leading = False         # 刚跨过换行（同 libyaml 的 leading_blanks）
        end = self.i
        while True:
            if self.col == 0 and (s.startswith("---", self.i) or s.startswith("...", self.i)) and self.is_blankz(self.peek(3)):
                break
            if self.peek() == "#":
                break
            k = self.i
            while k < self.n:
                ch = s[k]
                if ch in " \t" or ch in self.breaks:
                    break
                nxt = s[k + 1] if k + 1 < self.n else "\0"
                if ch == ":" and (self.is_blankz(nxt) or (self.flow_level and nxt in FLOW_INDICATORS)):
                    break
                if self.flow_level and ch in ",[]{}":
                    break
                k += 1
            if k == self.i:
                break
            self.forward(k - self.i)
            end = self.i
            end_line = self.line
            leading = False
            # 空白、换行
            if not (self.peek() in " \t" and self.i < self.n) and not self.is_break(self.peek()):
                break
            while self.i < self.n and (self.peek() in " \t" or self.is_break(self.peek())):
                if self.peek() in " \t":
                    if leading and self.col < indent and self.peek() == "\t":
                        raise _YamlError("tab-indent", self.i)
                    self.forward()
                else:
                    leading = True
                    self.scan_line_break()
            if not self.flow_level and self.col < indent:
                break
        if end == start:
            raise _YamlError("cannot-start", start)
        if leading:
            self.allow_simple_key = True
        self.last_plain = (start, end, start_line, end_line)
        # 多行的普通文字后面紧跟着“: ”：多行的文字不能当键（YamlDotNet 说 found invalid mapping）。
        # 它本来就是一个值（“键: ”后面同一行开始的）时，YamlDotNet 说的是值里有“: ”
        if not self.flow_level and end_line > start_line and self.peek() == ":" and self.is_blankz(self.peek(1)) and self.i == end:
            raise _YamlError("value-in-value" if as_value else "multiline-mapping", self.i)
        return (SCALAR, start, end, (True, " ".join(s[start:end].split())))


# ───────────────────────── 解析（照 libyaml / PyYAML 的 parser） ─────────────────────────

class _Parser:
    DEFAULT_TAGS = {"!": "!", "!!": "tag:yaml.org,2002:"}

    def __init__(self, scanner):
        self.sc = scanner
        self.check = scanner.check          # 解析时最常调用的：直接用扫描器的
        self.states = []
        self.marks = []
        self.state = self.parse_stream_start
        self.tag_handles = dict(self.DEFAULT_TAGS)
        self.explicit_end = False       # 上一个文档是用 ... 结束的

    def next_event(self):
        if self.state is None:
            return None
        return self.state()

    def parse_stream_start(self):
        self.sc.get_token()
        self.state = self.parse_implicit_document_start
        return ("StreamStart",)

    def parse_implicit_document_start(self):
        if not self.check(DIRECTIVE, DOC_START, STREAM_END):
            self.tag_handles = dict(self.DEFAULT_TAGS)
            self.states.append(self.parse_document_end)
            self.state = self.parse_block_node
            return ("DocumentStart",)
        return self.parse_document_start()

    def parse_document_start(self):
        ended = self.explicit_end
        self.explicit_end = False
        while self.check(DOC_END):
            self.sc.get_token()
            ended = True
        if ended and not self.check(DIRECTIVE, DOC_START, STREAM_END):
            # ... 后面直接接着内容：不带 --- 的新文档（YAML 1.2 允许，YamlDotNet 也认）
            return self.parse_implicit_document_start()
        if not self.check(STREAM_END):
            self.process_directives()
            if self.check(STREAM_END):
                return self.parse_document_start()      # 文件最后只有指令：不算错（YamlDotNet 也不报）
            if not self.check(DOC_START):
                raise _YamlError("document-start", self.sc.peek_token()[1])
            self.sc.get_token()
            self.states.append(self.parse_document_end)
            self.state = self.parse_document_content
            return ("DocumentStart",)
        self.sc.get_token()
        self.state = None
        return ("StreamEnd",)

    def parse_document_end(self):
        if self.check(DOC_END):
            self.sc.get_token()
            self.explicit_end = True
        self.state = self.parse_document_start
        return ("DocumentEnd",)

    def parse_document_content(self):
        if self.check(DIRECTIVE, DOC_START, DOC_END, STREAM_END):
            self.state = self.states.pop()
            return ("Scalar", self.sc.peek_token()[1], "", True, "", None)
        return self.parse_block_node()

    def process_directives(self):
        self.tag_handles = {}
        version = None
        while self.check(DIRECTIVE):
            token = self.sc.get_token()
            name, value = token[3]
            if name == "YAML":
                if version is not None or value[0] != 1:
                    raise _YamlError("directive", token[1])
                version = value
            elif name == "TAG":
                handle, prefix = value
                if handle in self.tag_handles:
                    raise _YamlError("directive", token[1])
                self.tag_handles[handle] = prefix
        for key, value in self.DEFAULT_TAGS.items():
            self.tag_handles.setdefault(key, value)

    def parse_block_node(self):
        return self.parse_node(block=True)

    def parse_flow_node(self):
        return self.parse_node()

    def parse_block_node_or_indentless_sequence(self):
        return self.parse_node(block=True, indentless=True)

    def parse_node(self, block=False, indentless=False):
        sc = self.sc
        if self.check(ALIAS):
            token = sc.get_token()
            self.state = self.states.pop()
            return ("Alias", token[1], token[3])
        anchor = tag = None
        start = None
        anchors = tags = 0
        while self.check(ANCHOR, TAG):
            token = sc.get_token()
            if start is None:
                start = token[1]
            if token[0] == ANCHOR:
                anchors += 1
                if anchors > 1:
                    raise _YamlError("two-anchors", token[1])
                anchor = token[3]
            else:
                tags += 1
                if tags > 1:
                    raise _YamlError("tag", token[1])
                handle, suffix = token[3]
                if handle is not None and handle not in self.tag_handles:
                    raise _YamlError("tag-handle", token[1], handle)
                tag = (self.tag_handles.get(handle, "") if handle else "") + suffix
        if start is None:
            start = sc.peek_token()[1]
        if indentless and self.check(BLOCK_ENTRY):
            self.state = self.parse_indentless_sequence_entry
            return ("SequenceStart", start, False, anchor)
        if self.check(SCALAR):
            token = sc.get_token()
            self.state = self.states.pop()
            plain, value = token[3]
            return ("Scalar", token[1], value, plain, tag or "", anchor)
        if self.check(FSEQ_START):
            self.state = self.parse_flow_sequence_first_entry
            return ("SequenceStart", start, True, anchor)
        if self.check(FMAP_START):
            self.state = self.parse_flow_mapping_first_key
            return ("MappingStart", start, True, anchor)
        if block and self.check(BSEQ_START):
            self.state = self.parse_block_sequence_first_entry
            return ("SequenceStart", start, False, anchor)
        if block and self.check(BMAP_START):
            self.state = self.parse_block_mapping_first_key
            return ("MappingStart", start, False, anchor)
        if anchor is not None or tag is not None:
            # 只有锚点或标签、没有内容：空值
            self.state = self.states.pop()
            return ("Scalar", start, "", False, tag or "", anchor)
        raise _YamlError("node-content", sc.peek_token()[1])

    def parse_block_sequence_first_entry(self):
        token = self.sc.get_token()
        self.marks.append(token[1])
        return self.parse_block_sequence_entry()

    def parse_block_sequence_entry(self):
        if self.check(BLOCK_ENTRY):
            token = self.sc.get_token()
            if not self.check(BLOCK_ENTRY, BLOCK_END):
                self.states.append(self.parse_block_sequence_entry)
                return self.parse_block_node()
            self.state = self.parse_block_sequence_entry
            return ("Scalar", token[2], "", True, "", None)
        if not self.check(BLOCK_END):
            raise _YamlError("expected-dash", self.sc.peek_token()[1])
        self.sc.get_token()
        self.state = self.states.pop()
        self.marks.pop()
        return ("SequenceEnd",)

    def parse_indentless_sequence_entry(self):
        if self.check(BLOCK_ENTRY):
            token = self.sc.get_token()
            if not self.check(BLOCK_ENTRY, KEY, VALUE, BLOCK_END):
                self.states.append(self.parse_indentless_sequence_entry)
                return self.parse_block_node()
            self.state = self.parse_indentless_sequence_entry
            return ("Scalar", token[2], "", True, "", None)
        self.state = self.states.pop()
        return ("SequenceEnd",)

    def parse_block_mapping_first_key(self):
        token = self.sc.get_token()
        self.marks.append(token[1])
        return self.parse_block_mapping_key()

    def parse_block_mapping_key(self):
        if self.check(KEY):
            token = self.sc.get_token()
            if not self.check(KEY, VALUE, BLOCK_END):
                self.states.append(self.parse_block_mapping_value)
                return self.parse_block_node_or_indentless_sequence()
            self.state = self.parse_block_mapping_value
            return ("Scalar", token[2], "", True, "", None)
        if not self.check(BLOCK_END):
            raise _YamlError("expected-key", self.sc.peek_token()[1])
        self.sc.get_token()
        self.state = self.states.pop()
        self.marks.pop()
        return ("MappingEnd",)

    def parse_block_mapping_value(self):
        if self.check(VALUE):
            token = self.sc.get_token()
            if not self.check(KEY, VALUE, BLOCK_END):
                self.states.append(self.parse_block_mapping_key)
                return self.parse_block_node_or_indentless_sequence()
            self.state = self.parse_block_mapping_key
            return ("Scalar", token[2], "", True, "", None)
        self.state = self.parse_block_mapping_key
        return ("Scalar", self.sc.peek_token()[1], "", True, "", None)

    def parse_flow_sequence_first_entry(self):
        token = self.sc.get_token()
        self.marks.append(token[1])
        return self.parse_flow_sequence_entry(first=True)

    def parse_flow_sequence_entry(self, first=False):
        if not self.check(FSEQ_END):
            if not first:
                if self.check(FLOW_ENTRY):
                    self.sc.get_token()
                else:
                    raise _YamlError("flow-seq", self.sc.peek_token()[1])
            if self.check(KEY):
                token = self.sc.peek_token()
                self.state = self.parse_flow_sequence_entry_mapping_key
                return ("MappingStart", token[1], True, None)
            if not self.check(FSEQ_END):
                self.states.append(self.parse_flow_sequence_entry)
                return self.parse_flow_node()
        self.sc.get_token()
        self.state = self.states.pop()
        self.marks.pop()
        return ("SequenceEnd",)

    def parse_flow_sequence_entry_mapping_key(self):
        token = self.sc.get_token()
        if not self.check(VALUE, FLOW_ENTRY, FSEQ_END):
            self.states.append(self.parse_flow_sequence_entry_mapping_value)
            return self.parse_flow_node()
        self.state = self.parse_flow_sequence_entry_mapping_value
        return ("Scalar", token[2], "", True, "", None)

    def parse_flow_sequence_entry_mapping_value(self):
        if self.check(VALUE):
            token = self.sc.get_token()
            if not self.check(FLOW_ENTRY, FSEQ_END):
                self.states.append(self.parse_flow_sequence_entry_mapping_end)
                return self.parse_flow_node()
            self.state = self.parse_flow_sequence_entry_mapping_end
            return ("Scalar", token[2], "", True, "", None)
        self.state = self.parse_flow_sequence_entry_mapping_end
        return ("Scalar", self.sc.peek_token()[1], "", True, "", None)

    def parse_flow_sequence_entry_mapping_end(self):
        self.state = self.parse_flow_sequence_entry
        return ("MappingEnd",)

    def parse_flow_mapping_first_key(self):
        token = self.sc.get_token()
        self.marks.append(token[1])
        return self.parse_flow_mapping_key(first=True)

    def parse_flow_mapping_key(self, first=False):
        if not self.check(FMAP_END):
            if not first:
                if self.check(FLOW_ENTRY):
                    self.sc.get_token()
                else:
                    raise _YamlError("flow-map", self.sc.peek_token()[1])
            if self.check(KEY):
                token = self.sc.get_token()
                if not self.check(VALUE, FLOW_ENTRY, FMAP_END):
                    self.states.append(self.parse_flow_mapping_value)
                    return self.parse_flow_node()
                self.state = self.parse_flow_mapping_value
                return ("Scalar", token[2], "", True, "", None)
            if not self.check(FMAP_END):
                self.states.append(self.parse_flow_mapping_empty_value)
                return self.parse_flow_node()
        self.sc.get_token()
        self.state = self.states.pop()
        self.marks.pop()
        return ("MappingEnd",)

    def parse_flow_mapping_value(self):
        if self.check(VALUE):
            token = self.sc.get_token()
            if not self.check(FLOW_ENTRY, FMAP_END):
                self.states.append(self.parse_flow_mapping_key)
                return self.parse_flow_node()
            self.state = self.parse_flow_mapping_key
            return ("Scalar", token[2], "", True, "", None)
        self.state = self.parse_flow_mapping_key
        return ("Scalar", self.sc.peek_token()[1], "", True, "", None)

    def parse_flow_mapping_empty_value(self):
        self.state = self.parse_flow_mapping_key
        return ("Scalar", self.sc.peek_token()[1], "", True, "", None)


# ───────────────────────── 入口 ─────────────────────────

MESSAGES = {
    "simple-key": "这里少了冒号 :（或者上面的引号、括号没有关上）",
    "expected-key": "这里的缩进不对，或者少了键名（键: 值）",
    "expected-dash": "列表这里的缩进不对，或者少了 -",
    "value-not-allowed": "这里不能写“键: 值”（是不是缩进不对，或者值里有冒号要加引号？）",
    "value-in-value": "值里有“: ”（冒号加空格）时，整个值要用引号括起来",
    "multiline-mapping": "这一行是不是少了冒号 :（或者下一行缩进多了）",
    "quote-indent-double": "引号没有关上（找不到右边的 \"）；如果是有意换行，下一行要比键名缩进得更多",
    "quote-indent-single": "引号没有关上（找不到右边的 '）；如果是有意换行，下一行要比键名缩进得更多",
    "quote-eof": "引号没有关上",
    "quote-document": "引号没有关上：右边的引号还没出现，就遇到了文档分隔线 --- 或 ...",
    "two-anchors": "一个值只能有一个锚点（& 写了两次）",
    "flow-seq": "方括号 [ ] 里少了逗号，或者少了右边的 ]",
    "flow-map": "花括号 { } 里少了逗号，或者少了右边的 }",
    "anchor-name": "& 或 * 后面要跟名字（如果这是普通文字，请加上引号）",
    "node-content": "这里少了内容（是不是多了一个符号？）",
    "document-start": "这里的内容放错了地方（是不是缩进不对？）",
    "block-scalar": "多行文字（| 或 >）的写法不对",
    "tab-indent": "缩进里不能用 Tab，要用空格",
    "tag": "! 开头的标签写法不对（如果这是普通文字，请加上引号）",
    "tag-handle": "! 开头的标签写法不对（如果这是普通文字，请加上引号）",
    "directive": "% 开头的指令写法不对",
    "seq-not-allowed": "这里不能写“- 列表项”（是不是缩进不对？）",
    "key-not-allowed": "这里不能写“? 键”（是不是缩进不对？）",
}


def _flow_depth(text):
    """[ ] 和 { } 最深嵌套了几层（跳过引号里的字和注释）。"""
    best = 0
    for depth in _scan_flow(text, 0):
        if depth > best:
            best = depth
    return best


def _flow_closes(text, at):
    """从 at 的 [ 或 { 往后，能不能找到和它配对的右括号。"""
    for depth in _scan_flow(text, at):
        if depth == 0:
            return True
    return False


def _scan_flow(text, start):
    """从 start 往后扫 [ ] { }，跳过引号里的字（" 里可以用 \\ 转义，' 里 '' 表示一个 '）和 # 后面的注释：每遇到一个括号，给出变化后的深度。"""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        c = text[i]
        before = text[i - 1] if i > 0 else "\n"
        if c in "[{":
            depth += 1
            yield depth
        elif c in "]}":
            if depth > 0:
                depth -= 1
            yield depth
        elif c == "#" and before.isspace():
            nl = text.find("\n", i)
            i = n if nl < 0 else nl
            continue
        elif c in "\"'" and (before.isspace() or before in "[{,:"):
            i += 1
            while i < n:
                if c == '"' and text[i] == "\\":
                    i += 1
                elif text[i] == c and c == "'" and i + 1 < n and text[i + 1] == "'":
                    i += 1
                elif text[i] == c:
                    break
                i += 1
        i += 1


def _line_above(text, offset):
    """offset 所在行上面最近的一行（空行、注释行不算）的最后一个字符；没有时原样返回。"""
    line_start = 0 if offset <= 0 else text.rfind("\n", 0, min(offset, len(text))) + 1
    while line_start > 0:
        end = line_start - 1
        start = 0 if end == 0 else text.rfind("\n", 0, end) + 1
        line = text[start:end].strip()
        if line and not line.startswith("#"):
            i = end
            while i > 0 and text[i - 1].isspace():
                i -= 1
            return max(0, i - 1)
        line_start = start
    return offset


def _unquoted_template(text, at):
    """at 所在的行里，值是不是以 {{ 开头（不是 GitHub Actions 的 ${{ }}）。"""
    start = 0 if at <= 0 else text.rfind("\n", 0, min(at, len(text))) + 1
    end = text.find("\n", start)
    line = text[start:] if end < 0 else text[start:end]
    brace = line.find("{{")
    if brace < 0 or (brace > 0 and line[brace - 1] == "$"):
        return False
    before = line[:brace].strip()
    return not before or before.endswith(":") or before == "-"


def _parse(text, source, cancel):
    """解析 source（和 text 一样长，只换了几个字符），报出来的位置算在 text 上。返回检查结果。"""
    sc = _Scanner(source, odd_breaks=source is text, cancel=cancel)
    parser = _Parser(sc)
    stack = []                  # 每一层：[是不是映射, 是不是 [ ] { }, 下一个是不是键, {键: 位置}]
    anchors = set()
    found = None                # 第一处重复的键、找不到的锚点：没有语法错误时才报
    try:
        while True:
            event = parser.next_event()
            if event is None:
                break
            kind = event[0]
            if kind == "DocumentStart":
                anchors.clear()
            elif kind in ("SequenceEnd", "MappingEnd"):
                if stack:
                    stack.pop()
            elif kind in ("Scalar", "SequenceStart", "MappingStart", "Alias"):
                parent = stack[-1] if stack else None
                if parent is not None and parent[0]:
                    # 同一个映射里键写了两次（<< 是合并别的映射，可以有多个）
                    if parent[2] and kind == "Scalar" and not (event[2] == "<<" and event[3]):
                        key_id = ("p" if event[3] else "q") + event[4] + "\n" + event[2]
                        if key_id in parent[3]:
                            if found is None:
                                found = issues.make(text, event[1], max(1, len(event[2])),
                                                    f"键 {issues.cut(event[2])} 写了两次（第 {issues.line_column(text, parent[3][key_id])[0]} 行已经有了），多数工具会报错",
                                                    False)
                        else:
                            parent[3][key_id] = event[1]
                    parent[2] = not parent[2]
                if kind == "Alias":
                    # *名字 要引用同一个文档里、前面用 &名字 定义过的锚点
                    name = event[2]
                    if name not in anchors and found is None:
                        found = issues.make(text, event[1], 1 + len(name),
                                            f"引用了一个没有定义过的锚点 *{issues.cut(name)}（锚点要先在同一个文档里用 &名字 定义；如果这是普通文字，请加上引号）",
                                            True)
                elif kind == "Scalar" and event[5]:
                    anchors.add(event[5])
                elif kind in ("SequenceStart", "MappingStart") and event[3]:
                    anchors.add(event[3])
                if kind == "SequenceStart":
                    stack.append([False, event[2], True, None])
                elif kind == "MappingStart":
                    stack.append([True, event[2], True, {}])
    except _YamlError as e:
        return _report(text, sc, e)
    return issues.one(found)


def _report(text, sc, e):
    kind = e.kind
    at = e.at
    # 还在 [ ] 或 { } 里出的错：这个括号往后一直找不到右括号，就是它没关上
    if sc.flow_opens and kind not in ("quote-eof", "quote-document", "escape", "escape-hex", "tab-indent"):
        open_at = sc.flow_opens[-1]
        if not _flow_closes(text, open_at):
            c = text[open_at]
            close = "}" if c == "{" else "]"
            at, length = issues.mark(text, open_at)
            return issues.one(issues.make(text, at, length, f"这个 {c} 一直没有关上（少了 {close}，或者里面少了逗号）", True))
    if kind == "value-not-allowed" and sc.last_plain is not None:
        start, end, first_line, last_line = sc.last_plain
        between = text[end:at]
        if between.strip() == "" and "\n" not in between and "\r" not in between:
            if last_line > first_line:
                kind = "multiline-mapping"
            else:
                kind = "value-in-value"
    if kind == "multiline-mapping":
        at = _line_above(text, at)
    if kind == "cannot-start":
        c = text[at] if at < len(text) else "\0"
        message = "YAML 的缩进不能用 Tab，要用空格" if c == "\t" else f"这里不能用 {issues.show(c)} 开头（如果这是普通文字，请加上引号）"
    elif kind == "escape":
        message = f"双引号里的 \\{e.detail} 不是 YAML 认得的转义（要写反斜杠本身，请写 \\\\，或者改用单引号）"
    elif kind == "escape-hex":
        length = ESCAPE_CODES.get(e.detail, 2)
        message = f"\\{e.detail} 后面要跟 {length} 位十六进制数字"
    else:
        message = MESSAGES.get(kind, "YAML 格式不对")
    mark_at, length = issues.mark(text, at)
    # Ansible 里没加引号的 {{ 变量 }}
    if _unquoted_template(text, mark_at):
        message = "以 {{ 开头的值要用引号括起来，比如 \"{{ x }}/app\""
    return issues.one(issues.make(text, mark_at, length, message, e.sure))


def check(text, cancel=None):
    if TEMPLATE_MARKS.search(text):
        return issues.skipped(TEMPLATE_NOTE)
    if _flow_depth(text) > MAX_FLOW_DEPTH:
        return issues.skipped(f"[ ] 或 {{ }} 嵌套太深（超过 {MAX_FLOW_DEPTH} 层），没有检查语法")
    odd = any(c in text for c in ODD_BREAKS)
    # 有那三个字符时，换成同样长的普通字符再解析（位置和编辑器里的行对得上）
    source = text.translate({ord(c): "_" for c in ODD_BREAKS}) if odd else text
    result = _parse(text, source, cancel)
    # 换掉以后不过、原样（当换行）却能过：PyYAML、go-yaml 也是这么读的，不算错
    if result["issues"] and odd and not _parse(text, text, cancel)["issues"]:
        return issues.clean()
    # 只在行中间用了 {{ .Values.x }} 的 Helm 模板：解析不过时才当模板跳过
    if result["issues"] and GO_TEMPLATE.search(text):
        return issues.skipped(TEMPLATE_NOTE)
    return result
