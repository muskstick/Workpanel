"""
Python 的检查（同 C# PythonCheck.cs）：括号、字符串（包括三引号和 f-string）、缩进（和 Python 自己一样按 Tab=8 / Tab=1
两种算法比，混用就报错）、def / if / for 这些行末尾的冒号。不是真正的 Python 解析器，只报第一处错。

另外多一道保险（C# 版没有）：手写的检查说有错时，再让本机的 Python 编译一下（compile，只编译不运行）；
能编译通过就说明是误报，不报。编译不过时仍然用手写检查的说法和位置（中文、更准）。
"""
import warnings

from wp.code import brackets, issues

BLOCK_WORDS = {"def", "class", "if", "elif", "else", "for", "while", "try", "except", "finally", "with", "async"}
PREFIXES = {"r", "u", "b", "f", "br", "rb", "fr", "rf", "t", "tr", "rt"}


def _is_name(c):
    return c.isalnum() or c == "_"


def _is_prefix(p):
    return p.lower() in PREFIXES


class PythonCheck(issues.TextCheck):
    def __init__(self, text, cancel=None):
        super().__init__(text, cancel)
        self.br = brackets.Brackets(text, "([{")
        self.indents = [(0, 0)]         # 缩进栈：每一层的（Tab 当 8 格的宽度, Tab 当 1 格的宽度）
        self.expect_indent = False      # 上一个逻辑行以 : 结尾（要开始一个新的代码块）
        self.expect_at = 0              # 那个冒号在哪
        self.line_start = 0             # 当前逻辑行从哪开始（用来查冒号）
        self.at_line_start = True
        self.prev_start = -1            # 上一个有代码的逻辑行：从哪开始、最后一个有意义的字符在哪
        self.prev_last = -1
        # 当前逻辑行里每个字符串：引号的位置 → 字符串后面的位置。找冒号时直接跳过，不再自己重扫
        self.string_ends = {}

    def go(self):
        s, n = self.s, self.n
        i = 0
        while i < n and self.error is None:
            self.tick()
            if self.at_line_start and self.br.depth == 0:
                i = self.line_begin(i)
                if self.error is not None or i >= n:
                    break
                continue
            c = s[i]
            if c == "#":
                i = self.line_end(i)
                continue
            if c == "\\":
                nx = self.at(i + 1)
                if nx == "\n" or (nx == "\r" and self.at(i + 2) == "\n"):
                    i += 2 if nx == "\n" else 3         # 续行：下一行还是这个逻辑行
                    continue
                if nx == "\r" or i + 1 >= n:
                    i += 1                              # 只有 \r 的换行、文件末尾：不管
                    continue
                # 字符串、注释外面的反斜杠只能是行尾的续行符；后面跟了空格（编辑器里看不出来）是最常见的写法错误
                k = i + 1
                while k < n and s[k] in " \t\f":
                    k += 1
                self.fail(i, 1, "行尾的 \\ 后面多了空格：续行用的 \\ 必须是这一行的最后一个字符"
                          if k > i + 1 and (k >= n or s[k] in "\n\r")
                          else "反斜杠 \\ 只能放在行尾，表示下一行接着写；这里它后面还有别的内容")
                return
            if c == "\n":
                # 括号里的换行不结束这个逻辑行，下一行也不算新的一行（不看缩进）
                if self.br.depth == 0:
                    self.end_logical_line(i)
                i += 1
                self.at_line_start = self.br.depth == 0
                continue
            if c == '"' or c == "'":
                end = self.string(i, i)
                self.string_ends[i] = end
                i = end
                continue
            if _is_name(c):
                start = i
                while i < n and _is_name(s[i]):
                    i += 1
                # 字符串前缀：r"…"、b'…'、f"…"、rb"…"、Rb'…' 等
                if i < n and s[i] in "\"'" and i - start <= 2 and _is_prefix(s[start:i]):
                    end = self.string(i, start)
                    self.string_ends[i] = end
                    i = end
                continue
            if c in "([{":
                self.br.open(c, i)
                i += 1
                continue
            if c in ")]}":
                # 多出来的右括号就报在它自己身上（和 Python 一样）。不用 Brackets 按缩进猜的那一套：
                # PEP 8 允许右括号和里面的内容对齐，按缩进猜会把一个正确的右括号当成多余的
                if self.br.depth == 0:
                    self.fail(i, 1, f"多了一个 {c}：前面没有和它配对的 {brackets.opener_of(c)}")
                    return
                if not self.br.close(c, i):
                    self.error = self.br.error
                    return
                i += 1
                continue
            i += 1
        if self.error is not None:
            return
        if self.br.depth == 0:
            self.end_logical_line(n)
        if self.error is not None:
            return
        end = self.br.at_end()
        if end is not None:
            self.error = end
            return
        if self.expect_indent:
            self.fail(self.expect_at, 1, "这一行以冒号结尾，但下面没有缩进的代码块（是不是忘了写内容？可以先写 pass）")

    def line_end(self, i):
        k = self.s.find("\n", i)
        return self.n if k < 0 else k

    def line_begin(self, i):
        """一行的开头（不在括号里）：算缩进。空行、只有注释的行不算。"""
        s, n = self.s, self.n
        self.at_line_start = False
        col = alt = 0
        k = i
        while k < n:
            c = s[k]
            if c == " ":
                col += 1
                alt += 1
            elif c == "\t":
                col = (col // 8 + 1) * 8
                alt += 1
            elif c == "\f":
                col = alt = 0
            else:
                break
            k += 1
        if k >= n:
            return n
        first = s[k]
        if first == "\n" or first == "#" or (first == "\r" and self.at(k + 1) == "\n"):
            self.at_line_start = first != "#"
            return k if first == "#" else k + (2 if first == "\r" else 1)
        if first == "\\" and self.at(k + 1) in "\n\r":
            return k

        top_col, top_alt = self.indents[-1]
        if col > top_col:
            if alt <= top_alt:
                self.fail(k, 1, "缩进里 Tab 和空格混着用，Python 会报 TabError（建议全部用空格）")
                return n
            if not self.expect_indent:
                if not self.soft_header_without_colon():
                    self.fail(k, 1, "这一行多缩进了（上一行不是以冒号结尾，这里不该开始新的代码块）")
                return n
            self.indents.append((col, alt))
            self.expect_indent = False
        else:
            if self.expect_indent:
                self.fail(self.expect_at, 1, "这一行以冒号结尾，但下一行没有缩进（下面的代码要往里缩进一层）")
                return n
            while col < self.indents[-1][0]:
                self.indents.pop()
            if col != self.indents[-1][0]:
                self.fail(k, 1, "这一行的缩进和上面任何一层都对不上（往回缩的时候要缩到和某一层一样）")
                return n
            if alt != self.indents[-1][1]:
                self.fail(k, 1, "缩进里 Tab 和空格混着用，Python 会报 TabError（建议全部用空格）")
                return n
        if self.string_ends:
            self.string_ends.clear()
        self.line_start = k
        return k

    def soft_header_without_colon(self):
        """
        上一行以 match / case 开头、没有冒号，这一行又多缩进了：多半是那一行忘了冒号（和 Python 报的一样）。
        match / case 也能当变量名，所以平时不查它们的冒号，只在这里（反正已经有错了）换一个更准的说法。
        """
        s = self.s
        if self.prev_start < 0 or s[self.prev_last] == ":":
            return False
        word, word_end = self.first_word(self.prev_start, self.prev_last + 1)
        if word not in ("match", "case") or word_end > self.prev_last or s[word_end] not in " \t":
            return False
        k = word_end
        while s[k] in " \t":
            k += 1
        # match x、case "a"、case [a, b]、case -1 这样：后面紧跟的是要匹配的东西，不是 = . , 这类（那是变量名）
        if not (_is_name(s[k]) or s[k] in "\"'([{-*"):
            return False
        if self.has_colon_at_top(self.prev_start, self.prev_last + 1):
            return False
        self.fail(self.prev_last, 1, f"{word} 这一行末尾少了冒号 :")
        return True

    def end_logical_line(self, end):
        """一个逻辑行结束了：def / if / for … 开头的行，末尾要有冒号。以冒号结尾的，下一行要缩进。"""
        s = self.s
        if self.line_start >= end:
            return
        start = self.line_start
        self.line_start = end
        last = self.last_significant(start, end)
        if last < 0:
            return          # 空行、只有注释的行
        word, word_end = self.first_word(start, end)
        self.prev_start = start
        self.prev_last = last
        if word in ("else", "try", "finally"):
            # 这几个词后面只能直接跟冒号：else if x: 是从别的语言带过来的写法
            after = self.next_significant(word_end, end)
            if self.at(after) != ":" and (s[last] == ":" or self.has_colon_at_top(start, end)):
                self.fail(after, 1, "else 后面要直接跟冒号；还要再判断条件的话请写 elif" if word == "else"
                          else f"{word} 后面要直接跟冒号 :")
                return
        if word in ("if", "elif", "while"):
            equals = self.bare_equals(start, end)
            if equals >= 0:
                self.fail(equals, 1, f"{word} 后面判断相等要用 ==（一个 = 是赋值）")
                return
        if s[last] == ":":
            self.expect_indent = True
            self.expect_at = last
            return
        if word in BLOCK_WORDS and not self.is_assignment_or_call(word_end, end):
            real = word
            if word == "async":
                nxt, _ = self.first_word(word_end, end)
                if nxt not in ("def", "for", "with"):
                    return
                real = nxt
            if not self.has_colon_at_top(start, end):
                self.fail(last, 1, f"{real} 这一行末尾少了冒号 :")

    def next_significant(self, start, to):
        """start 之后第一个不是空白、不是续行符的位置（到 to 为止）。"""
        s = self.s
        k = start
        while k < to:
            if s[k] in " \t\f\r\n":
                k += 1
            elif s[k] == "\\" and self.at(k + 1) in "\n\r":
                k += 2
            else:
                break
        return k

    def bare_equals(self, start, to):
        """if / elif / while 的条件里（冒号前、括号外、字符串外）单独的 =，不算 == != <= >= := += 这些。有 lambda 的不查。"""
        s = self.s
        depth = 0
        k = start
        while k < to:
            c = s[k]
            if c == "#":
                k = self.line_end(k)
                continue
            if c in "\"'":
                k = self.skip_string(k)
                continue
            if _is_name(c):
                st = k
                while k < to and _is_name(s[k]):
                    k += 1
                if k - st == 6 and s.startswith("lambda", st):
                    return -1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif depth == 0:
                if c == ":" and self.at(k + 1) != "=":
                    return -1       # 到了这一行的冒号：后面是代码块的内容，不再查
                if c == "=" and self.at(k + 1) != "=" and self.at(k - 1) not in "=!<>:+-*/%&|^@":
                    return k
            k += 1
        return -1

    def first_word(self, start, to):
        """第一个词（关键字）和它后面的位置。"""
        s = self.s
        k = start
        while k < to and s[k] in " \t":
            k += 1
        st = k
        while k < to and _is_name(s[k]):
            k += 1
        return s[st:k], k

    def is_assignment_or_call(self, after, end):
        """if、else 之类其实是变量名的情况：match / type 这类软关键字会，这里只防等号赋值。"""
        s = self.s
        k = after
        while k < end and s[k] in " \t":
            k += 1
        return k < end and ((s[k] == "=" and self.at(k + 1) != "=") or s[k] in ".),")

    def last_significant(self, start, to):
        """最后一个不是空白、不是注释的字符。"""
        s = self.s
        last = -1
        k = start
        while k < to:
            c = s[k]
            if c == "#":
                k = self.line_end(k)
                continue
            if c in "\"'":
                e = self.skip_string(k)
                last = e - 1
                k = e
                continue
            if c == "\\" and self.at(k + 1) in "\n\r":
                k += 2
                continue
            if not c.isspace():
                last = k
            k += 1
        return last

    def has_colon_at_top(self, start, to):
        """在括号外面（第 0 层）有没有冒号（不算 := 和 lambda 后面那种在括号里的）。"""
        s = self.s
        depth = 0
        k = start
        while k < to:
            c = s[k]
            if c == "#":
                k = self.line_end(k)
                continue
            if c in "\"'":
                k = self.skip_string(k)
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
            elif c == ":" and depth == 0 and self.at(k + 1) != "=":
                return True
            k += 1
        return False

    def skip_string(self, i):
        """只为找位置用：跳过一个已经查过的字符串（这里不再报错）。"""
        if i in self.string_ends:
            return self.string_ends[i]
        s, n = self.s, self.n
        q = s[i]
        triple = self.at(i + 1) == q and self.at(i + 2) == q
        k = i + (3 if triple else 1)
        while k < n:
            if s[k] == "\\":
                k += 3 if self.at(k + 1) == "\r" and self.at(k + 2) == "\n" else 2
                continue
            if s[k] == q and (not triple or (self.at(k + 1) == q and self.at(k + 2) == q)):
                return k + (3 if triple else 1)
            if not triple and s[k] == "\n":
                return k
            k += 1
        return n

    def string(self, quote, start):
        """一个字符串。quote 是引号的位置，start 是前缀（r、f…）开头的位置。f-string 里的 {…} 是代码。"""
        s, n = self.s, self.n
        prefix = s[start:quote].lower()
        formatted = "f" in prefix or "t" in prefix
        raw = "r" in prefix
        q = s[quote]
        triple = self.at(quote + 1) == q and self.at(quote + 2) == q
        k = quote + (3 if triple else 1)
        while k < n:
            self.tick()
            c = s[k]
            if c == "\\":
                nx = self.at(k + 1)
                if formatted and nx in "{}":
                    k += 1          # f"\{x}"、fr"\{{"：反斜杠不管后面的括号
                    continue
                if formatted and not raw and nx == "N" and self.at(k + 2) == "{":     # f"\N{EM DASH}" 是转义
                    close = s.find("}", k + 3)
                    if close > 0 and s.find("\n", k, close) < 0:
                        k = close + 1
                        continue
                k += 3 if nx == "\r" and self.at(k + 2) == "\n" else 2
                continue
            if c == q:
                if not triple:
                    return k + 1
                if self.at(k + 1) == q and self.at(k + 2) == q:
                    return k + 3
                k += 1
                continue
            if not triple and (c == "\n" or (c == "\r" and self.at(k + 1) == "\n")):
                self.fail(start, quote - start + 1, f"字符串没有结束：这一行里缺少右边的 {q}（要跨行请用三引号 {q}{q}{q}）")
                return n
            if formatted and c == "{":
                if self.at(k + 1) == "{":
                    k += 2
                    continue
                k = self.replacement(k, q, triple)
                if self.error is not None:
                    return n
                continue
            if formatted and c == "}":
                # {表达式} 的 } 已经在 replacement 里吃掉了；剩下的 } 只能是 }}
                if self.at(k + 1) == "}":
                    k += 2
                    continue
                self.fail(k, 1, "f-string 里多了一个 }（要写一个普通的 } 请写成 }}）")
                return n
            k += 1
        self.fail(start, quote - start + (3 if triple else 1),
                  f"三引号字符串没有结束：这个 {q}{q}{q} 一直到最后都没有对应的 {q}{q}{q}" if triple
                  else f"字符串没有结束：缺少右边的 {q}")
        return n

    def replacement(self, open_, q, triple):
        """f-string 里的 {表达式!r:格式}。返回 } 后面的位置。q、triple：外面那个 f-string 的引号。"""
        s, n = self.s, self.n
        opened = []         # 表达式里还没关上的括号在哪

        def nested(quote, start):
            # 表达式里的字符串。单引号 f-string 最常见的错是少写了 }（或者 )）：这时 f-string 自己的右引号
            # 会被当成表达式里一个新字符串的开头，一直到行尾都没结束。这种情况报缺的那个括号，不说“字符串没有结束”。
            end = self.string(quote, start)
            if (self.error is None or triple or s[quote] != q or self.error["offset"] != start
                    or (self.at(quote + 1) == q and self.at(quote + 2) == q)):
                return end
            self.error = None
            if opened:
                at = opened[-1]
                self.fail(at, 1, f"f-string 里的这个 {s[at]} 没有对应的 {brackets.closer_of(s[at])}")
            else:
                self.fail(open_, 1, "f-string 里的 { 没有对应的 }（要写一个普通的 { 请写成 {{）")
            return n

        k = open_ + 1
        while k < n:
            self.tick()
            c = s[k]
            if c == "#":
                k = self.line_end(k)        # 注释，一直到行尾
                continue
            if c in "\"'":
                k = nested(k, self.start_of_prefix(k))
                if self.error is not None:
                    return n
                continue
            if _is_name(c):
                st = k
                while k < n and _is_name(s[k]):
                    k += 1
                if k < n and s[k] in "\"'" and k - st <= 2 and _is_prefix(s[st:k]):
                    k = nested(k, st)
                    if self.error is not None:
                        return n
                continue
            if c in "([{":
                opened.append(k)
            elif c in ")]}":
                if not opened:
                    if c == "}":
                        return k + 1
                    self.fail(k, 1, f"f-string 里多了一个 {c}：前面没有和它配对的 {brackets.opener_of(c)}")
                    return n
                at = opened[-1]
                if brackets.closer_of(s[at]) != c:
                    self.fail(k, 1, f"这里的 {c} 和第 {issues.line_column(s, at)[0]} 行的 {s[at]} 对不上："
                                    f"那个 {s[at]} 还没关上（是不是少了 {brackets.closer_of(s[at])}？）")
                    return n
                opened.pop()
            elif c == ":" and not opened:
                # 格式说明：一直到 }，里面还可以有 {嵌套}
                k += 1
                while k < n and s[k] != "}":
                    if s[k] == "{":
                        k = self.replacement(k, q, triple)
                        if self.error is not None:
                            return n
                        continue
                    if s[k] == "\n" and not triple:
                        break
                    k += 1
                if self.at(k) == "}":
                    return k + 1
                break
            k += 1
        self.fail(open_, 1, "f-string 里的 { 没有对应的 }（要写一个普通的 { 请写成 {{）")
        return n

    def start_of_prefix(self, quote):
        s = self.s
        k = quote
        while k > 0 and s[k - 1].isalpha() and quote - k < 2:
            k -= 1
        return k if k < quote and _is_prefix(s[k:quote]) and (k == 0 or not _is_name(s[k - 1])) else quote


def compiles(text):
    """本机的 Python 能不能把这段文字编译过去（只编译，不运行）。编译器自己出了意外（太深、太大）算“不知道”，返回 None。"""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            compile(text, "<code>", "exec", dont_inherit=True)
        return True
    except SyntaxError:
        return False
    except (RecursionError, MemoryError, ValueError, OverflowError):
        return None


def check(text, cancel=None):
    """查 Python，返回第一处错（dict）或 None。"""
    c = PythonCheck(text, cancel)
    c.go()
    if c.error is None:
        return None
    # 手写的检查是推断的：本机的 Python 能编译过去，就说明是误报（比如用了新版本才有的写法以外的情况），不报
    if compiles(text):
        return None
    return c.error
