"""
括号配对（同 C# Brackets.cs）。记下每个左括号在哪；配错时，借缩进猜最可能写错的那一处
（比如少了一个 }：后面的 } 都会“错位”地关到更里面的那个 { 上，第一次错位的那个 { 就是最可能缺 } 的）。
"""
import re

from wp.code import issues

CLOSER = {"(": ")", "[": "]", "{": "}"}
OPENER = {")": "(", "]": "[", "}": "{"}

# 从行首到这个 { 之间有 namespace、class、extern "C" 这类词（这种块里面常常不缩进）
CONTAINER_WORD = re.compile(r"\b(?:namespace|extern|class|struct|union|enum|interface|impl|mod|trait|module|object|record)\b")


def closer_of(c):
    return CLOSER.get(c, "\0")


def opener_of(c):
    return OPENER.get(c, "\0")


def _line_start(s, at):
    return 0 if at <= 0 else s.rfind("\n", 0, at) + 1


class Brackets:
    """
    tracked：哪几种左括号按缩进推断（C 一类语言只看 {，SQL 看 ( 和 {，Python 三种都看）。
    blocks：C 一类语言（GenericCheck 用）：缩进从语句开头那一行算；配错时尽量标在真正出错的那个括号上。
    """

    def __init__(self, text, tracked, blocks=False):
        self.s = text
        self.tracked = tracked
        self.blocks = blocks
        self.stack = []                 # (括号, 位置, 所在行的开头)；行的开头只在 blocks 时才记，否则是 -1
        self.dedent_open = -1           # 第一次：右括号比它的左括号那一行缩进得少（中间可能少了一个右括号）
        self.dedent_close = -1
        self.indent_close = -1          # 第一次：右括号比它的左括号那一行缩进得多（这个右括号可能是多余的）
        self.same_open = -1             # blocks：第一次在一个还没关上的 { 里面、和它同样缩进的地方又开了一个 {（外面那个可能少了 }）
        self.same_at = -1
        self._cache_pos = 0
        self._cache_line = 0
        self.error = None

    @property
    def depth(self):
        return len(self.stack)

    @property
    def top(self):
        """最里面还没关上的左括号：(括号, 位置)；没有时括号是 '\\0'。"""
        return (self.stack[-1][0], self.stack[-1][1]) if self.stack else ("\0", -1)

    def open(self, c, at):
        line = -1
        if self.blocks:
            line = self._line_start_of(at)
            if c == "{" and self.same_open < 0:
                self._same_indent(at, line)
        self.stack.append((c, at, line))

    def close(self, c, at):
        """关一个括号。配不上时记下错误并返回 False。"""
        s = self.s
        if self.error is not None:
            return False
        if not self.stack:
            if self.indent_close >= 0 and s[self.indent_close] == c:
                self.error = issues.make(s, self.indent_close, 1,
                                         f"这个 {c} 可能是多余的：整个文件里 {c} 比 {opener_of(c)} 多，按缩进看多出来的是这一个", False)
            else:
                self.error = issues.make(s, at, 1, f"多了一个 {c}：前面没有和它配对的 {opener_of(c)}", False)
            return False
        open_, open_at, line = self.stack[-1]
        if closer_of(open_) != c:
            if self.blocks and c == "}" and open_ in "([" and self._line_of(at) - self._line_of(open_at) >= 2:
                # if (a && b {：错在没关上的 ( 那一行，不在后面好几行的 } 那里（紧挨着的话照旧标在 } 上）
                self.error = issues.make(s, open_at, 1,
                                         f"这个 {open_} 没有关上：到第 {self._line_of(at)} 行的 }} 时还没有对应的 {closer_of(open_)}", False)
            elif self.blocks and open_ == "{" and not any(x[0] == opener_of(c) for x in self.stack):
                # if (x == 0)) {：前面根本没有开着的 (，是这个 ) 多了
                self.error = issues.make(s, at, 1, f"多了一个 {c}：前面没有和它配对的 {opener_of(c)}", False)
            else:
                self.error = issues.make(s, at, 1,
                                         f"这里的 {c} 和第 {self._line_of(open_at)} 行的 {open_} 对不上：那个 {open_} 还没关上（是不是少了 {closer_of(open_)}？）",
                                         False)
            return False
        self.stack.pop()
        if open_ in self.tracked and issues.first_on_line(s, at):
            a = self._indent_at(line) if self.blocks else self._indent(open_at)
            b = self._indent(at)
            if b < a and self.dedent_open < 0 and (not self.blocks or open_ != "{" or b < self._statement_indent(open_at)):
                self.dedent_open = open_at
                self.dedent_close = at
            elif b > a and self.indent_close < 0:
                self.indent_close = at
        return True

    def at_end(self):
        """文件到头了：还有没关上的左括号就是错。"""
        s = self.s
        if self.error is not None or not self.stack:
            return self.error
        open_, open_at, line = self.stack[-1]
        if self.dedent_open >= 0:
            d = s[self.dedent_open]
            if (d in self.tracked if self.blocks else d == "{") and any(x[0] == d for x in self.stack):
                self.error = issues.make(s, self.dedent_open, 1,
                                         f"这个 {d} 可能少了对应的 {closer_of(d)}：按缩进看，它应该在第 {self._line_of(self.dedent_close)} 行之前就关上", False)
                return self.error
        # namespace app { 里面不缩进：前一个函数少了 }，后面的 } 都错开一个，最后剩下的是 namespace 的 {
        if self.blocks and self.same_open >= 0 and open_ == "{" and self._container(line, open_at):
            self.error = issues.make(s, self.same_open, 1,
                                     f"这个 {{ 可能少了对应的 }}：按缩进看，它应该在第 {self._line_of(self.same_at)} 行之前就关上", False)
            return self.error
        self.error = issues.make(s, open_at, 1, f"这个 {open_} 一直到最后都没有对应的 {closer_of(open_)}", False)
        return self.error

    # ───────────── 缩进 ─────────────

    def _line_of(self, at):
        return issues.line_column(self.s, at)[0]

    def _indent(self, at):
        return self._indent_at(_line_start(self.s, at))

    def _indent_at(self, start):
        """从行首 start 开始的那一行的缩进宽度（Tab 算 4 格）。"""
        s = self.s
        width = 0
        k = start
        while k < len(s) and s[k] in " \t":
            width = (width // 4 + 1) * 4 if s[k] == "\t" else width + 1
            k += 1
        return width

    def _line_start_of(self, at):
        if at < self._cache_pos:
            return _line_start(self.s, at)
        if at > self._cache_pos:
            nl = self.s.rfind("\n", self._cache_pos, at)
            if nl >= 0:
                self._cache_line = nl + 1
            self._cache_pos = at
        return self._cache_line

    def _same_indent(self, at, line):
        """新开的 { 和外面最近一个还没关上的 { 在不同的行、缩进却一样：记下外面那个（除非它是 namespace、class 这种里面常常不缩进的）。"""
        for k in range(len(self.stack) - 1, -1, -1):
            if self.stack[k][0] != "{":
                continue
            outer = self.stack[k]
            if (outer[2] != line and self._indent_at(outer[2]) == self._indent_at(line) and not self._container(outer[2], outer[1])
                    and not self._starts_with_word(line, "case") and not self._starts_with_word(line, "default")):
                self.same_open = outer[1]
                self.same_at = at
            return

    def _container(self, line, at):
        if line < 0:
            return False
        length = min(at - line, 300)
        return length > 0 and CONTAINER_WORD.search(self.s, line, line + length) is not None

    def _starts_with_word(self, line, word):
        s = self.s
        k = line
        while k < len(s) and s[k] in " \t":
            k += 1
        return s.startswith(word, k) and (k + len(word) >= len(s) or not s[k + len(word)].isalnum())

    def _statement_indent(self, open_at):
        """
        { 所在语句开头那一行的缩进。{ 常常在续行上（if (a &&⏎ b) {、多行的参数表），它的 } 却和语句开头对齐，
        只看 { 那一行就会把对的 } 当成“缩进少了”。往上找：这一行在没关上的 ( 里，或者以 && || . : 开头，或者上一行以 , ( [ = && || 结尾，都算续行。
        """
        s = self.s
        line = _line_start(s, open_at)
        indent = self._indent_at(line)
        balance = self._paren_balance(line, open_at)
        guard = 0
        while guard < 30 and line > 0:
            guard += 1
            prev = _line_start(s, line - 1)
            last = self._last_char(prev, line - 1)
            # 上一行以 { } ; 结尾（或者是空行）：这一行是新的一句（CSS 的 .nav { 不是 .then( 那种续行）
            cont = (balance < 0 or last in (",", "(", "[", "=", "&", "|", "+")
                    or (last not in ("{", "}", ";", "\0") and self._continues_from_above(line)))
            if not cont:
                break
            balance += self._paren_balance(prev, line - 1)
            line = prev
            indent = min(indent, self._indent_at(line))
        return indent

    def _paren_balance(self, start, to):
        s = self.s
        balance = 0
        k = start
        end = min(to, start + 2000)
        while k < end:
            c = s[k]
            if c in "([":
                balance += 1
            elif c in ")]":
                balance -= 1
            k += 1
        return balance

    def _continues_from_above(self, line):
        s = self.s
        k = line
        while k < len(s) and s[k] in " \t":
            k += 1
        if k >= len(s):
            return False
        c = s[k]
        nxt = s[k + 1] if k + 1 < len(s) else "\0"
        return c in ".?)]" or (c == ":" and nxt != ":") or (c == "&" and nxt == "&") or (c == "|" and nxt == "|")

    def _last_char(self, start, end):
        """[start, end) 这一行最后一个不是空白的字符；空行是 '\\0'。"""
        s = self.s
        k = end - 1
        while k >= start and s[k] in " \t\r":
            k -= 1
        return s[k] if k >= start else "\0"
