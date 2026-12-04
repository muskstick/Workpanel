"""
JSON 的检查（同 C# JsonScan.cs）：按 JSON 标准逐个字符查。comments = True 时允许 // 和 /* */ 注释、允许最后一项后面的逗号
（像 tsconfig.json 那样）。是完整的检查：说有错就一定有错。
"""
from wp.code import issues

WS = " \t\r\n"


def _cut(word):
    return word[:20] + "…" if len(word) > 20 else word


def _is_word_char(c):
    return c.isalnum() or c in "_$"


class _JsonScan:
    def __init__(self, text, start, end, comments, one_line, cancel):
        self.s = text
        self.i = start
        self.end = end
        self.comments = comments
        self.one_line = one_line       # JSON Lines 里的一行
        self.error = None
        self.too_deep = False           # 嵌套太深，没有查完（不算错）
        self.cancel = cancel
        self.steps = 0

    def fail(self, at, message):
        if self.error is None:
            offset, length = issues.mark(self.s, min(at, self.end))
            self.error = issues.make(self.s, offset, length, message, True)
        return False

    def top(self):
        s = self.s
        if not self.ws():
            return
        if self.i >= self.end:
            return
        is_object = s[self.i] == "{"
        if not self.value(0):
            return
        closer = self.i - 1     # 最外层是 { } 时：它的 }
        if not self.ws():
            return
        if self.i < self.end:
            c = s[self.i]
            # {"a": {"b": 1}}, "c": 2 } 这类：逗号后面还是“键: 值”，是前面多了一个 }，整个 JSON 提前结束了
            if c == "," and is_object and self.key_at(self.i + 1):
                self.fail(closer, "JSON 到这个 } 就已经结束了，后面的内容多出来了（是不是多了一个 }？）")
                return
            self.fail(self.i, f"多了一个 {c}" if c in "}]" else
                      "最外层的值后面多了一个逗号" if c == "," else
                      "后面多出了内容：JSON 只能有一个最外层的值（是不是少了逗号，或者多了一个括号？）")

    def key_at(self, k):
        """k 往后（跳过空白）是不是 "键名": 这样的写法。"""
        s, end = self.s, self.end
        while k < end and s[k] in WS:
            k += 1
        if k >= end or s[k] != '"':
            return False
        k += 1
        while k < end and s[k] != '"' and s[k] != "\n":
            if s[k] == "\\":
                k += 1
            k += 1
        k += 1
        while k < end and s[k] in " \t":
            k += 1
        return k < end and s[k] == ":"

    def unclosed(self, open_at, open_, close):
        return self.fail(open_at, f"这一行结束时这个 {open_} 还没有关上（JSON Lines 每个值必须写在一行里）" if self.one_line
                         else f"这个 {open_} 一直到最后都没有对应的 {close}")

    def ws(self):
        """跳过空白和（允许时的）注释。注释没有结束时返回 False。"""
        s, end = self.s, self.end
        while self.i < end:
            c = s[self.i]
            if c in WS:
                self.i += 1
                continue
            if c == "/" and self.i + 1 < end and s[self.i + 1] in "/*":
                if not self.comments:
                    return self.fail(self.i, "JSON 里不能写注释（如果这个文件允许注释，在上面的“语言”里选“JSON（允许注释）”）")
                if s[self.i + 1] == "/":
                    nl = s.find("\n", self.i, end)
                    self.i = end if nl < 0 else nl
                    continue
                close = s.find("*/", self.i + 2, end)
                if close < 0:
                    return self.fail(self.i, "注释没有结束：缺少 */")
                self.i = close + 2
                continue
            break
        return True

    def value(self, depth):
        s = self.s
        self.steps += 1
        if (self.steps & 0x3FF) == 0 and self.cancel is not None:
            self.cancel.check()
        if depth > 1000:
            self.too_deep = True
            return self.fail(self.i, "嵌套太深了（超过 1000 层）")
        if self.i >= self.end:
            return self.fail(self.end, "这里少了一个值")
        c = s[self.i]
        if c == "{":
            return self.container(depth, "{", "}")
        if c == "[":
            return self.container(depth, "[", "]")
        if c == '"':
            return self.string()
        if c == "'":
            return self.fail(self.i, "JSON 的字符串要用双引号 \"，不能用单引号 '")
        if c == "-" or "0" <= c <= "9":
            return self.number()
        if c in "]}":
            return self.fail(self.i, f"这里少了一个值（{c} 前面不能是空的，或者是多了一个逗号）")
        if c == ",":
            return self.fail(self.i, "这里多了一个逗号（或者逗号前面少了一个值）")
        if c.isalpha() or c in "_$":
            start = self.i
            i = start
            while i < self.end and _is_word_char(s[i]):
                i += 1
            word = s[start:i]
            if word in ("true", "false", "null"):
                self.i = i
                return True
            low = word.lower()
            if low in ("true", "false", "null"):
                return self.fail(start, f"要写成小写的 {low}")
            if word in ("NaN", "Infinity", "undefined"):
                return self.fail(start, f"JSON 里没有 {word}")
            return self.fail(start, f"“{_cut(word)}”要用双引号括起来（JSON 里的文字都是字符串）")
        return self.fail(self.i, f"这里不该是 {issues.show(c)}，应该是一个值（字符串、数字、对象、数组、true、false 或 null）")

    def container(self, depth, open_, close):
        s = self.s
        open_at = self.i
        is_object = open_ == "{"
        self.i += 1
        if not self.ws():
            return False
        if self.i < self.end and s[self.i] == close:
            self.i += 1
            return True
        while True:
            if not self.ws():
                return False
            if self.i >= self.end:
                return self.unclosed(open_at, open_, close)
            if is_object:
                c = s[self.i]
                if c != '"':
                    if c == "'":
                        return self.fail(self.i, "键名要用双引号 \"，不能用单引号 '")
                    if c.isalpha() or c in "_$":
                        return self.fail(self.i, "键名要用双引号括起来")
                    if c == close:
                        return self.fail(self.i, f"这里少了键名（或者 {close} 前面多了一个逗号）")
                    return self.fail(self.i, f"这里应该是用双引号括起来的键名，不该是 {issues.show(c)}")
                if not self.string():
                    return False
                if not self.ws():
                    return False
                if self.i >= self.end:
                    return self.unclosed(open_at, open_, close)
                if s[self.i] != ":":
                    return self.fail(self.i, "键名后面少了冒号 :")
                self.i += 1
                if not self.ws():
                    return False
            if not self.value(depth + 1):
                return False
            value_end = self.i
            if not self.ws():
                return False
            if self.i >= self.end:
                return self.unclosed(open_at, open_, close)
            nxt = s[self.i]
            if nxt == close:
                self.i += 1
                return True
            if nxt == ",":
                comma = self.i
                self.i += 1
                if not self.ws():
                    return False
                if self.i < self.end and s[self.i] == close:
                    if self.comments:
                        self.i += 1
                        return True
                    return self.fail(comma, "最后一项后面多了一个逗号（JSON 不允许）")
                continue
            if nxt in "]}":
                return self.fail(self.i, f"这里的 {nxt} 和第 {issues.line_column(s, open_at)[0]} 行的 {open_} 对不上（应该是 {close}）")
            if is_object and nxt == ":":
                return self.fail(self.i, "多了一个冒号（或者前面少了逗号）")
            return self.fail(value_end, f"这里少了逗号 ,（或者少了 {close}）")

    def string(self):
        s, end = self.s, self.end
        start = self.i
        i = start + 1
        while True:
            # 一口气跳过普通字符
            j = i
            while j < end:
                c = s[j]
                if c == '"' or c == "\\" or c < " ":
                    break
                j += 1
            i = j
            if i >= end:
                self.i = i
                return self.fail(start, "字符串没有结束：缺少右边的双引号 \"")
            c = s[i]
            if c == '"':
                self.i = i + 1
                return True
            if c == "\\":
                if i + 1 >= end:
                    self.i = i
                    return self.fail(start, "字符串没有结束：缺少右边的双引号 \"")
                e = s[i + 1]
                if e == "u":
                    for k in range(2, 6):
                        if i + k >= end or s[i + k] not in "0123456789abcdefABCDEF":
                            self.i = i
                            return self.fail(i, "\\u 后面要跟 4 位十六进制数字")
                    i += 6
                    continue
                if e not in "\"\\/bfnrt":
                    self.i = i
                    return self.fail(i, "字符串里不能用 \\ 换行" if e in "\r\n"
                                     else f"\\{e} 不是 JSON 认得的转义（要写反斜杠本身，请写 \\\\）")
                i += 2
                continue
            if c in "\r\n":
                self.i = i
                return self.fail(start, "字符串没有结束：这一行里缺少右边的双引号（JSON 的字符串不能换行）")
            self.i = i
            return self.fail(i, f"字符串里不能直接放{issues.show(c)}（Tab 要写成 \\t）")

    def number(self):
        s, end = self.s, self.end
        start = self.i
        i = start
        if s[i] == "-":
            i += 1
        if i >= end or not ("0" <= s[i] <= "9"):
            if i < end and s[i] == "I":
                return self.fail(start, "JSON 里没有 Infinity")
            return self.fail(start, "负号后面要跟数字")
        if s[i] == "0":
            i += 1
            if i < end and "0" <= s[i] <= "9":
                return self.fail(start, "数字不能用 0 开头（比如 07 要写成 7；要保留 0 请写成字符串 \"07\"）")
            if i < end and s[i] in "xX":
                return self.fail(start, "JSON 里不能写十六进制数")
        else:
            while i < end and "0" <= s[i] <= "9":
                i += 1
        if i < end and s[i] == ".":
            i += 1
            if i >= end or not ("0" <= s[i] <= "9"):
                return self.fail(start, "小数点后面要有数字")
            while i < end and "0" <= s[i] <= "9":
                i += 1
        if i < end and s[i] in "eE":
            i += 1
            if i < end and s[i] in "+-":
                i += 1
            if i >= end or not ("0" <= s[i] <= "9"):
                return self.fail(start, "e 后面要有数字")
            while i < end and "0" <= s[i] <= "9":
                i += 1
        if i < end and (s[i].isalnum() or s[i] in "._"):
            return self.fail(start, "数字的写法不对")
        self.i = i
        return True


def scan(text, start, end, comments, one_line=False, cancel=None):
    """查 text 里 [start, end) 这一段，返回 (第一处错或 None, 是否嵌套太深没查完)。空白（或者只有注释）也算没错。"""
    sc = _JsonScan(text, start, end, comments, one_line, cancel)
    sc.top()
    return sc.error, sc.too_deep


def check_file(text, comments, cancel=None):
    issue, too_deep = scan(text, 0, len(text), comments, cancel=cancel)
    return issues.skipped("嵌套太深（超过 1000 层），没有检查语法") if too_deep else issues.one(issue)


def check_lines(text, cancel=None):
    """JSON Lines：一行一个值，每行单独查，最多列出 20 行的错。"""
    found = []
    deep = False
    start = 0
    n = len(text)
    while start <= n and len(found) < 20:
        if cancel is not None:
            cancel.check()
        end = text.find("\n", start)
        if end < 0:
            end = n
        issue, too_deep = scan(text, start, end, False, one_line=True, cancel=cancel)
        if too_deep:
            deep = True
        elif issue is not None:
            found.append(issue)
        start = end + 1
    note = "错误太多，只列出前 20 行" if len(found) >= 20 else "有的行嵌套太深（超过 1000 层），那几行没有检查" if deep else ""
    return {"issues": found, "note": note}
