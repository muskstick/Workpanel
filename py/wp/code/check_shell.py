"""
Shell 脚本（bash / sh）的检查（同 C# ShellCheck.cs、ShellCheck.Words.cs、ShellCheck.Heredoc.cs）：
引号、$( )、${ }、反引号有没有配对；if/fi、for/while/until…do/done、case/esac、{ }、( ) 配不配对；
here-document（<<EOF）有没有结尾。不是真正的 bash，只报第一处错。
"""
from wp.code import issues

META = set(" \t\n\r;&|()<>\0")

# 结构的种类和阶段
IF, LOOP, CASE, BRACE, PAREN = "If", "Loop", "Case", "Brace", "Paren"
IF_COND, IF_BODY, IF_ELSE = "IfCond", "IfBody", "IfElse"
FOR_HEADER, WAIT_DO, LOOP_COND, LOOP_BODY = "ForHeader", "WaitDo", "LoopCond", "LoopBody"
CASE_SUBJECT, CASE_IN, CASE_PATTERN, CASE_BODY = "CaseSubject", "CaseIn", "CasePattern", "CaseBody"
OPEN = "Open"


def _is_meta(c):
    return c in META


class _Frame:
    __slots__ = ("kind", "stage", "at", "word", "words", "elif_at")

    def __init__(self, kind, stage, at, word):
        self.kind = kind
        self.stage = stage
        self.at = at            # 开头那个关键字（或括号）的位置
        self.word = word        # 开头的关键字（for、while、until、select、if、case、{、(）
        self.words = 0          # for 后面已经读了几个词（第一个是变量名）
        self.elif_at = -1       # 最近一个 elif 的位置（if 在等 then 的时候，缺的是它的 then）


def _is_assignment(word):
    """NAME=… 或 NAME+=… 或 NAME[…]=…：赋值后面还是命令的位置。"""
    eq = word.find("=")
    if eq <= 0:
        return False
    name = word[:eq].rstrip("+")
    bracket = name.find("[")
    if bracket > 0:
        name = name[:bracket]
    if not name or not (name[0].isalpha() or name[0] == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in name)


def _cond_at(f):
    """if 在等 then 的时候，等的是 if 自己的 then 还是后面 elif 的 then。"""
    return f.elif_at if f.stage == IF_COND and f.elif_at >= 0 else f.at


def _cond_word(f):
    return "elif" if f.stage == IF_COND and f.elif_at >= 0 else f.word


def _ender(f):
    if f.kind == IF:
        return "then" if f.stage == IF_COND else "fi"
    if f.kind == LOOP:
        return "done" if f.stage == LOOP_BODY else "do"
    if f.kind == CASE:
        return "esac"
    if f.kind == BRACE:
        return "}"
    return ")"


def _unclosed(f):
    if f.kind == IF:
        return "这个 if 一直到最后都没有对应的 fi"
    if f.kind == LOOP:
        return f"这个 {f.word} 一直到最后都没有对应的 done"
    if f.kind == CASE:
        return "这个 case 一直到最后都没有对应的 esac"
    if f.kind == BRACE:
        return "这个 { 一直到最后都没有对应的 }"
    return "这个 ( 一直到最后都没有对应的 )"


class ShellCheck(issues.TextCheck):
    def __init__(self, text, cancel=None):
        super().__init__(text, cancel)
        self.closed_by_paren = False        # 上一次 commands(until_paren=True) 是遇到 ) 结束的
        self.heredocs = []                  # 这一行里出现过、还没跳过内容的 here-document：(标记, 去 Tab, 位置)
        self.dedents = []                   # fi / done / esac / } 比它的开头缩进得少的地方
        self.suspect_double = -1            # 第一个可疑的跨行引号：结尾的引号后面紧跟着字
        self.suspect_single = -1

    # ───────────────────────── 命令 ─────────────────────────

    def commands(self, i, until_paren):
        """扫一串命令。until_paren：在 $( … )、<( … ) 里，遇到这一层的 ) 就结束，返回 ) 后面的位置。"""
        s, n = self.s, self.n
        self.closed_by_paren = False
        stack = []
        cmd_start = True        # 下一个词是不是在命令的位置（只有在这个位置上 if、then、{ 这些才是关键字）
        function_name = False   # 刚读到 function，下一个词是函数名
        after_compound = False  # 刚结束一个复合命令：后面可以直接跟 then、do、fi 这些，不用分号
        after_time = False      # 刚读到 time（或它的 -p）

        while i < n:
            self.tick()
            if self.error is not None:
                return n
            c = s[i]
            top = stack[-1] if stack else None

            if c in " \t\r":
                i += 1
                continue
            if c == "\\" and self.at(i + 1) == "\n":
                i += 2
                continue
            if c == "\\" and self.at(i + 1) == "\r" and self.at(i + 2) == "\n":
                i += 3
                continue
            compound_before = after_compound
            time_before = after_time
            after_compound = after_time = False
            if c == "\n":
                i += 1
                if self.heredocs:
                    i = self.skip_heredocs(i)
                    if self.error is not None:
                        return n
                # for 名字 换行 in …：名字和 in 之间可以换行
                if top is not None and top.stage == FOR_HEADER and top.words != 1:
                    top.stage = WAIT_DO
                cmd_start = True
                continue
            if c == "#":
                i = self.line_end(i)
                continue

            # case 的分支：a|b) …
            if top is not None and top.stage == CASE_PATTERN:
                if self.is_word_at(i, "esac"):
                    self.pop(stack, i)
                    i += 4
                    cmd_start = False
                    after_compound = True
                    continue
                i = self.pattern(i, top)
                if self.error is not None:
                    return n
                top.stage = CASE_BODY
                cmd_start = True
                continue

            if c == ";":
                if self.at(i + 1) in ";&":
                    # ;;  ;&  ;;&：case 的一个分支结束
                    length = 3 if self.at(i + 1) == ";" and self.at(i + 2) == "&" else 2
                    if top is None or top.stage != CASE_BODY:
                        self.fail(i, length, f"{s[i:i + length]} 只能用在 case 的分支末尾")
                        return n
                    top.stage = CASE_PATTERN
                    i += length
                    continue
                if top is not None and top.stage == FOR_HEADER:
                    top.stage = WAIT_DO
                i += 1
                cmd_start = True
                continue
            if c == "&":
                if self.at(i + 1) == ">":
                    i = self.redirect(i + (3 if self.at(i + 2) == ">" else 2))       # &>file  &>>file
                    continue
                i += 2 if self.at(i + 1) == "&" else 1
                cmd_start = True
                continue
            if c == "|":
                i += 2 if self.at(i + 1) in "|&" else 1
                cmd_start = True
                continue
            if c in "<>":
                if self.at(i + 1) == "(":
                    # 进程替换 <( … )、>( … )
                    back = self.commands(i + 2, True)
                    if self.error is not None:
                        return n
                    if not self.closed_by_paren:
                        self.fail(i, 2, f"这个 {c}( 一直到最后都没有对应的 )")
                        return n
                    i = back
                    cmd_start = False
                    continue
                if c == "<" and self.at(i + 1) == "<" and self.at(i + 2) != "<":
                    i = self.heredoc(i)
                    if self.error is not None:
                        return n
                    continue
                k = i + 1
                while k < n and s[k] in "<>&|":
                    k += 1
                i = self.redirect(k)
                continue
            if c == "(":
                if self.at(i + 1) == "(" and (cmd_start or (top is not None and top.stage == FOR_HEADER)):
                    after = self.arithmetic(i, 2)       # (( … )) 和 for (( … ))
                    if self.error is not None:
                        return n
                    if after >= 0:
                        i = after
                        if top is not None and top.stage == FOR_HEADER and top.words == 0:
                            # for (( … )) 后面直接是 do 或 { …; }，分号可写可不写
                            top.stage = WAIT_DO
                            cmd_start = True
                            continue
                        cmd_start = False
                        after_compound = True
                        continue
                    # 不是算术，是套在一起的两层子 shell：( (命令) … )。先当成一层，下一个 ( 再来一次
                    stack.append(_Frame(PAREN, OPEN, i, "("))
                    i += 1
                    cmd_start = True
                    continue
                if i > 0 and s[i - 1] == "=":
                    i = self.array(i)               # 数组 a=( … )
                    if self.error is not None:
                        return n
                    cmd_start = True
                    continue
                if cmd_start:
                    stack.append(_Frame(PAREN, OPEN, i, "("))
                    i += 1
                    continue
                # 函数定义 name ( )
                p = i + 1
                while p < n and s[p] in " \t":
                    p += 1
                if self.at(p) == ")":
                    i = p + 1
                    cmd_start = True
                    continue
                self.fail(i, 1, "这里不该出现 (（要当普通字符请加引号，或者写成 \\(）")
                return n
            if c == ")":
                if top is not None and top.kind == PAREN:
                    self.pop(stack, i)
                    i += 1
                    cmd_start = False
                    after_compound = True
                    continue
                if until_paren and not stack:
                    self.closed_by_paren = True
                    return i + 1
                if top is not None and top.kind == CASE and top.stage == CASE_BODY:
                    # case 的分支里冒出一个 )：多半是下一个分支的模式，上一个分支忘了写 ;;
                    w = i
                    while w > 0 and s[w - 1] not in " \t\r\n;&":
                        w -= 1
                    b = w - 1
                    while b >= 0 and s[b] in " \t\r":
                        b -= 1
                    if self.at(b) in "\n;\0":
                        self.fail(w, i + 1 - w, f"上一个分支是不是少了 ;;？（第 {self.line_of(top.at)} 行的 case 里，每个分支要用 ;; 结束）")
                    else:
                        self.fail(i, 1, "这里不该出现 )（要当普通字符请加引号，或者写成 \\)）")
                    return n
                if top is not None:
                    self.mismatch(top, ")", i)
                    return n
                self.fail(i, 1, "多了一个 )：前面没有和它配对的 (")
                return n

            # 一个词
            start = i
            end, word, plain = self.word(i)
            if self.error is not None:
                return n
            i = end
            if end == start:
                i += 1
                continue

            if function_name:
                # function 名字 ( )：跳过名字后面的 ( )
                function_name = False
                cmd_start = True
                p = i
                while p < n and s[p] in " \t":
                    p += 1
                if self.at(p) == "(":
                    q = p + 1
                    while q < n and s[q] in " \t":
                        q += 1
                    if self.at(q) == ")":
                        i = q + 1
                continue

            if top is not None and top.stage == FOR_HEADER:
                # for 名字 do …（不写 in，也不写分号，POSIX 允许）
                top.words += 1
                if top.words == 2 and plain and word == "do":
                    top.stage = LOOP_BODY
                    cmd_start = True
                elif top.words == 2 and not (plain and word == "in"):
                    self.fail(start, end - start, f"第 {self.line_of(top.at)} 行的 {top.word} 少了 in（写法是：{top.word} 变量 in 列表; do … done）")
                    return n
                continue
            if top is not None and top.stage == CASE_SUBJECT:
                top.stage = CASE_IN
                continue
            if top is not None and top.stage == CASE_IN:
                if plain and word == "in":
                    top.stage = CASE_PATTERN
                    continue
                self.fail(start, end - start, f"第 {self.line_of(top.at)} 行的 case 后面少了 in（写法是：case 词 in）")
                return n
            if top is not None and top.stage == WAIT_DO and plain and word == "{" and cmd_start:
                # for … ; { …; }：bash 也接受用 { } 当循环体，} 就是这个循环的结尾
                top.kind = BRACE
                top.stage = OPEN
                top.at = start
                top.word = "{"
                continue
            if top is not None and top.stage == WAIT_DO and not (plain and word == "do") and cmd_start:
                self.fail(start, end - start, f"第 {self.line_of(top.at)} 行的 {top.word} 少了 do（写法是：{top.word} … ; do … done）")
                return n

            # 复合命令刚结束（比如 if [[ … ]] then、while (( … )) do）：then、do、fi 这些前面可以不写分号
            if compound_before and plain and word in ("then", "do", "else", "elif", "fi", "done", "esac", "}"):
                cmd_start = True
            # time -p、time --：选项后面还是命令
            if time_before and cmd_start and plain and word in ("-p", "--"):
                after_time = True
                continue

            if not cmd_start or not plain:
                if cmd_start and not _is_assignment(word):
                    cmd_start = False
                continue

            if word == "if":
                stack.append(_Frame(IF, IF_COND, start, "if"))
                continue
            if word == "then":
                if top is not None and top.kind == IF and top.stage == IF_COND:
                    top.stage = IF_BODY
                    continue
                self.fail(start, 4, "这里多了一个 then" if top is not None and top.kind == IF else "then 前面没有对应的 if 或 elif")
                return n
            if word == "elif":
                if top is not None and top.kind == IF and top.stage == IF_BODY:
                    top.stage = IF_COND
                    top.elif_at = start
                    continue
                self.fail(start, 4, "else 后面不能再有 elif" if top is not None and top.kind == IF and top.stage == IF_ELSE
                          else f"第 {self.line_of(_cond_at(top))} 行的 {_cond_word(top)} 还没有 then，就出现了 elif"
                          if top is not None and top.kind == IF else "elif 前面没有对应的 if")
                return n
            if word == "else":
                if top is not None and top.kind == IF and top.stage == IF_BODY:
                    top.stage = IF_ELSE
                    continue
                self.fail(start, 4, "多了一个 else" if top is not None and top.kind == IF and top.stage == IF_ELSE
                          else f"第 {self.line_of(_cond_at(top))} 行的 {_cond_word(top)} 还没有 then，就出现了 else"
                          if top is not None and top.kind == IF else "else 前面没有对应的 if")
                return n
            if word == "fi":
                if top is not None and top.kind == IF and top.stage in (IF_BODY, IF_ELSE):
                    self.pop(stack, start)
                    cmd_start = False
                    after_compound = True
                    continue
                if top is not None and top.kind != IF:
                    self.mismatch(top, "fi", start)
                    return n
                if top is not None and top.kind == IF and top.elif_at >= 0:
                    # 缺的是 elif 的 then：标在 elif 上
                    self.fail(top.elif_at, 4, "这个 elif 少了 then（写法是：elif 条件; then …）")
                    return n
                self.fail(start, 2, f"第 {self.line_of(top.at)} 行的 if 少了 then（写法是：if 条件; then … fi）"
                          if top is not None and top.kind == IF else "fi 前面没有对应的 if")
                return n
            if word in ("for", "select"):
                stack.append(_Frame(LOOP, FOR_HEADER, start, word))
                cmd_start = False
                continue
            if word in ("while", "until"):
                stack.append(_Frame(LOOP, LOOP_COND, start, word))
                continue
            if word == "do":
                if top is not None and top.kind == LOOP and top.stage in (LOOP_COND, WAIT_DO, FOR_HEADER):
                    top.stage = LOOP_BODY
                    continue
                self.fail(start, 2, "这里多了一个 do" if top is not None and top.kind == LOOP else "do 前面没有对应的 for、while 或 until")
                return n
            if word == "done":
                if top is not None and top.kind == LOOP and top.stage == LOOP_BODY:
                    self.pop(stack, start)
                    cmd_start = False
                    after_compound = True
                    continue
                if top is not None and top.kind != LOOP:
                    self.mismatch(top, "done", start)
                    return n
                self.fail(start, 4, f"第 {self.line_of(top.at)} 行的 {top.word} 少了 do" if top is not None and top.kind == LOOP
                          else "done 前面没有对应的 for、while 或 until")
                return n
            if word == "case":
                stack.append(_Frame(CASE, CASE_SUBJECT, start, "case"))
                cmd_start = False
                continue
            if word == "esac":
                if top is not None and top.kind == CASE and top.stage == CASE_BODY:
                    self.pop(stack, start)
                    cmd_start = False
                    after_compound = True
                    continue
                if top is not None:
                    self.mismatch(top, "esac", start)
                    return n
                self.fail(start, 4, "esac 前面没有对应的 case")
                return n
            if word == "{":
                stack.append(_Frame(BRACE, OPEN, start, "{"))
                continue
            if word == "}":
                if top is not None and top.kind == BRACE:
                    self.pop(stack, start)
                    cmd_start = False
                    after_compound = True
                    continue
                if top is not None:
                    self.mismatch(top, "}", start)
                    return n
                self.fail(start, 1, "多了一个 }：前面没有和它配对的 {")
                return n
            if word == "[[":
                i = self.double_bracket(start, end)
                if self.error is not None:
                    return n
                cmd_start = False
                after_compound = True
                continue
            if word == "function":
                function_name = True
                cmd_start = False
                continue
            if word == "time":
                after_time = True
                continue
            if word == "coproc":
                i = self.coproc_name(i)
                continue
            if word == "!":
                continue
            if not _is_assignment(word):
                cmd_start = False

        if self.error is not None:
            return n
        if not until_paren and self.heredocs:
            # 文件在 <<EOF 那一行就结束了，here-document 的内容和结尾都没有
            self.skip_heredocs(n)
            return n
        if stack:
            open_ = stack[-1]
            # 这个结构里面有一个结尾缩进得比开头还少、而且不比这个结构的开头更靠右：多半是那里的结构少了结尾，后面的结尾都错开了一层
            for dedent_open, dedent_close in self.dedents:
                if dedent_open <= open_.at or self.indent(dedent_close) > self.indent(open_.at):
                    continue
                self.fail(dedent_open, self.word_length(dedent_open),
                          f"这个 {self.word_at(dedent_open)} 可能少了结尾：按缩进看，它应该在第 {self.line_of(dedent_close)} 行之前结束")
                return n
            self.fail(open_.at, len(open_.word), _unclosed(open_) + ("（注意：} 前面要有 ; 或换行）" if open_.kind == BRACE else ""))
            return n
        self.closed_by_paren = False
        return n

    def coproc_name(self, i):
        """coproc 名字 { …; }：名字后面跟着复合命令时，跳过名字（i 在 coproc 后面）。别的写法原样返回 i。"""
        s, n = self.s, self.n
        k = i
        while k < n and s[k] in " \t":
            k += 1
        ch = self.at(k)
        if not (ch.isalpha() or ch == "_"):
            return i
        name_end = k
        while name_end < n and (s[name_end].isalnum() or s[name_end] == "_"):
            name_end += 1
        p = name_end
        while p < n and s[p] in " \t":
            p += 1
        if p == name_end:
            return i
        if self.at(p) == "(":
            return name_end
        for keyword in ("{", "[[", "if", "for", "while", "until", "case", "select"):
            if self.is_word_at(p, keyword):
                return name_end
        return i

    def word_at(self, at):
        k = at
        while k < self.n and self.s[k] not in META:
            k += 1
        return self.s[at:k]

    def word_length(self, at):
        return max(1, len(self.word_at(at)))

    def mismatch(self, top, closer, closer_at):
        """这个结构还没结束，就出现了别的结构的结尾。标在开头那个关键字上：缺的结尾应该在它和 closer 之间。"""
        ender = _ender(top)
        at = _cond_at(top) if top.kind == IF else top.at
        word = _cond_word(top) if top.kind == IF else top.word
        self.fail(at, len(word), f"这个 {word} 还没有 {ender}，第 {self.line_of(closer_at)} 行就出现了 {closer}（是不是少了 {ender}？）")

    def pop(self, stack, close_at):
        """关掉栈顶，顺便按缩进记下“结尾比开头缩进得少”的地方（文件最后还有没关上的，它们最可疑）。"""
        f = stack.pop()
        if self.first_on_line(close_at) and self.first_on_line(f.at) and self.indent(close_at) < self.indent(f.at):
            self.dedents.append((f.at, close_at))

    def indent(self, at):
        s = self.s
        start = at
        while start > 0 and s[start - 1] != "\n":
            start -= 1
        width = 0
        k = start
        while k < self.n and s[k] in " \t":
            width = (width // 4 + 1) * 4 if s[k] == "\t" else width + 1
            k += 1
        return width

    def line_end(self, i):
        k = self.s.find("\n", i)
        return self.n if k < 0 else k

    def is_word_at(self, i, word):
        return i + len(word) <= self.n and self.s.startswith(word, i) and _is_meta(self.at(i + len(word)))

    def redirect(self, i):
        """重定向后面的文件名（不是命令）。"""
        s, n = self.s, self.n
        while i < n and s[i] in " \t":
            i += 1
        if i >= n or s[i] in META:
            return i
        end, _, _ = self.word(i)
        return end

    # ───────────────────────── 一个词 ─────────────────────────

    def word(self, i):
        """读一个词（到空格或 ; | & ( ) < > 为止）。返回 (结尾, 原样的字, plain)；plain：里面没有引号、转义和 $ 展开（只有这样才可能是关键字）。"""
        s, n = self.s, self.n
        start = i
        plain = True
        while i < n:
            self.tick()
            c = s[i]
            if c in META:
                break
            if c == "\\":
                plain = False
                i += 3 if self.at(i + 1) == "\r" and self.at(i + 2) == "\n" else 2
                continue
            if c == "'":
                plain = False
                i = self.single(i)
            elif c == '"':
                plain = False
                i = self.double(i)
            elif c == "`":
                plain = False
                i = self.backtick(i)
            elif c == "$":
                plain = False
                i = self.dollar(i)
            elif c in "@!*+?" and self.at(i + 1) == "(":
                plain = False
                i = self.extglob(i + 1)
            else:
                i += 1
                continue
            if self.error is not None:
                return n, "", False
        end = min(i, n)
        return end, s[start:end], plain

    def single(self, i):
        s = self.s
        close = s.find("'", i + 1)
        if close < 0:
            if 0 <= self.suspect_single < i:
                self.fail(self.suspect_single, 1, "单引号没有配对：可能是这一行的单引号多了或少了一个（从这里开始引号就错开了，最后剩下一个 ' 没有配对）")
            else:
                self.fail(i, 1, "单引号没有配对：这个 ' 一直到最后都没有对应的 '")
            return self.n
        if self.suspect_single < 0 and self.suspect_end(close) and s.find("\n", i + 1, close) >= 0:
            self.suspect_single = i
        return close + 1

    def double(self, i):
        s, n = self.s, self.n
        k = i + 1
        while k < n:
            self.tick()
            # 一口气跳过普通字符
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == '"':
                if self.suspect_double < 0 and self.suspect_end(k) and s.find("\n", i + 1, k) >= 0:
                    self.suspect_double = i
                return k + 1
            if c == "`":
                k = self.backtick(k)
                if self.error is not None:
                    return n
                continue
            if c == "$":
                k = self.dollar(k, quoted=True)
                if self.error is not None:
                    return n
                continue
            k += 1
        if 0 <= self.suspect_double < i:
            self.fail(self.suspect_double, 1, "双引号没有配对：可能是这一行的双引号多了或少了一个（从这里开始引号就错开了，最后剩下一个 \" 没有配对）")
        else:
            self.fail(i, 1, "双引号没有配对：这个 \" 一直到最后都没有对应的 \"")
        return n

    def suspect_end(self, close):
        """跨了好几行的引号，结尾的引号后面紧跟着字（比如 "found）：多半不是真的结尾，而是前面少了一个引号、后面都错开了。"""
        nxt = self.at(close + 1)
        return nxt not in META and nxt not in "\"'\\"

    def backtick(self, i):
        s, n = self.s, self.n
        k = i + 1
        while k < n:
            if s[k] == "\\":
                k += 2
                continue
            if s[k] == "`":
                return k + 1
            k += 1
        self.fail(i, 1, "反引号没有配对：这个 ` 一直到最后都没有对应的 `")
        return n

    def dollar(self, i, quoted=False):
        """$ 开头的：$'…'、$"…"、$(( … ))、$( … )、${ … }，别的（$x、$1、$?）原样跳过 $。"""
        s, n = self.s, self.n
        nxt = self.at(i + 1)
        if quoted and nxt in "'\"":
            return i + 1        # 双引号里的 "$" 和 "$'"：$ 只是一个普通字符
        if nxt == "'":
            k = i + 2
            while k < n:
                if s[k] == "\\":
                    k += 2
                    continue
                if s[k] == "'":
                    return k + 1
                k += 1
            self.fail(i, 2, "$'…' 没有配对：一直到最后都没有对应的 '")
            return n
        if nxt == '"':
            return self.double(i + 1)
        if nxt == "(":
            if self.at(i + 2) == "(":
                after = self.arithmetic(i, 3)
                if self.error is not None:
                    return n
                if after >= 0:
                    return after
                # $((命令) …)：不是算术，是 $( 里面一个子 shell
            back = self.commands(i + 2, True)
            if self.error is not None:
                return n
            if not self.closed_by_paren:
                self.fail(i, 2, "这个 $( 一直到最后都没有对应的 )")
                return n
            return back
        if nxt == "{":
            return self.parameter(i)
        if nxt == "[":
            return self.old_arithmetic(i)
        return i + 1

    def old_arithmetic(self, i):
        """老式算术 $[ … ]（bash 还认）：跳到配对的 ]。找不到就只跳过 $，不报错。"""
        s, n = self.s, self.n
        k = i + 2
        depth = 0
        while k < n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "[":
                depth += 1
                k += 1
                continue
            if c == "]":
                if depth == 0:
                    return k + 1
                depth -= 1
                k += 1
                continue
            if c == '"':
                k = self.double(k)
            elif c == "'":
                k = self.single(k)
            elif c == "`":
                k = self.backtick(k)
            elif c == "$" and self.at(k + 1) in "({[":
                k = self.dollar(k)
            else:
                k += 1
                continue
            if self.error is not None:
                return n
        return i + 1

    def parameter(self, i):
        """${ … }：可以嵌套 ${ }、$( )、引号。"""
        s, n = self.s, self.n
        k = i + 2
        depth = 1
        while k < n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "}":
                depth -= 1
                if depth == 0:
                    return k + 1
                k += 1
                continue
            if c == "$":
                if self.at(k + 1) == "{":
                    depth += 1
                    k += 2
                    continue
                k = self.dollar(k)
            elif c == '"':
                k = self.double(k)
            elif c == "'":
                k = self.single(k)
            elif c == "`":
                k = self.backtick(k)
            else:
                k += 1
                continue
            if self.error is not None:
                return n
        self.fail(i, 2, "这个 ${ 一直到最后都没有对应的 }")
        return n

    def arithmetic(self, i, skip):
        """
        (( … )) 和 $(( … ))：skip 是开头占几个字符（2 或 3）。返回 )) 后面的位置；
        不是算术（第一层的 ) 后面不是 )，或者一直没有结尾）返回 -1，让调用的地方当成子 shell 再查。
        """
        s, n = self.s, self.n
        k = i + skip
        depth = 0
        while k < n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "(":
                depth += 1
                k += 1
                continue
            if c == ")":
                if depth > 0:
                    depth -= 1
                    k += 1
                    continue
                return k + 2 if self.at(k + 1) == ")" else -1
            if c == '"':
                k = self.double(k)
            elif c == "'":
                k = self.single(k)
            elif c == "`":
                k = self.backtick(k)
            elif c == "$" and self.at(k + 1) in "({":
                k = self.dollar(k)
            else:
                k += 1
                continue
            if self.error is not None:
                return n
        return -1

    def extglob(self, i):
        """@( … )、!( … ) 这类扩展通配符。i 是 ( 的位置。"""
        s, n = self.s, self.n
        k = i + 1
        depth = 0
        while k < n:
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "\n":
                break
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    return k + 1
                depth -= 1
            elif c == "'":
                k = self.single(k)
                if self.error is not None:
                    return n
                continue
            elif c == '"':
                k = self.double(k)
                if self.error is not None:
                    return n
                continue
            k += 1
        self.fail(i - 1, 2, "这个通配符的 ( 没有对应的 )")
        return n

    def array(self, i):
        """数组 a=( … )：里面是一个个词，可以换行。"""
        s, n = self.s, self.n
        k = i + 1
        while k < n:
            self.tick()
            c = s[k]
            if c in " \t\n\r":
                k += 1
                continue
            if c == "#":
                k = self.line_end(k)
                continue
            if c == ")":
                return k + 1
            end, _, _ = self.word(k)
            if self.error is not None:
                return n
            k = end if end > k else k + 1
        self.fail(i, 1, "数组的 ( 一直到最后都没有对应的 )")
        return n

    def double_bracket(self, start, i):
        """[[ … ]]：里面的 ( ) < > && || 都是条件的一部分，一直到单独的 ]]。"""
        s, n = self.s, self.n
        while i < n:
            self.tick()
            c = s[i]
            if c in " \t\r\n":
                i += 1
                continue
            if c == "\\" and self.at(i + 1) == "\n":
                i += 2
                continue
            if c == "]" and self.at(i + 1) == "]" and _is_meta(self.at(i + 2)):
                return i + 2
            if c == "#" and self.at(i - 1) in " \t\n":
                i = self.line_end(i)        # [[ 里词开头的 # 也是注释
                continue
            if c in META:
                i += 1
                continue
            end, _, _ = self.word(i)
            if self.error is not None:
                return n
            i = end if end > i else i + 1
        self.fail(start, 2, "这个 [[ 一直到最后都没有对应的 ]]")
        return n

    def pattern(self, i, frame):
        """case 的一个分支的模式：(a|b) 或 a|b)，到这一层的 ) 为止。"""
        s, n = self.s, self.n
        k = i
        if self.at(k) == "(":
            k += 1
        depth = 0
        while k < n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "'":
                k = self.single(k)
            elif c == '"':
                k = self.double(k)
            elif c == "`":
                k = self.backtick(k)
            elif c == "$":
                k = self.dollar(k)
            elif c == "(":
                depth += 1
                k += 1
                continue
            elif c == ")":
                if depth == 0:
                    return k + 1
                depth -= 1
                k += 1
                continue
            elif c == "\n":
                # 这一行是 }、fi、done，或者缩进退回到了 case 那一层：多半是 case 少了 esac，不是分支少了 )
                first = self.word_at(i)
                if first in ("}", "fi", "done") or (self.first_on_line(i) and self.first_on_line(frame.at)
                                                     and self.indent(i) <= self.indent(frame.at)):
                    self.mismatch(frame, first if first else s[i], i)
                    return n
                self.fail(i, max(1, k - i), f"第 {self.line_of(frame.at)} 行的 case 里，这个分支少了 )（写法是：模式) 命令 ;;）")
                return n
            else:
                k += 1
                continue
            if self.error is not None:
                return n
        self.fail(frame.at, 4, _unclosed(frame))
        return n

    # ───────────────────────── here-document ─────────────────────────

    def heredoc(self, i):
        """<<EOF、<<-EOF、<<'EOF'、<<"EOF"、<<\\EOF：记下结尾的标记，到这一行末尾再跳过它的内容。"""
        s, n = self.s, self.n
        k = i + 2
        tabs = self.at(k) == "-"
        if tabs:
            k += 1
        while k < n and s[k] in " \t":
            k += 1
        tag = []
        while k < n and s[k] not in META:
            c = s[k]
            if c in "'\"":
                close = s.find(c, k + 1)
                if close < 0:
                    self.fail(k, 1, "here-document 的结尾标记引号没有配对")
                    return n
                tag.append(s[k + 1:close])
                k = close + 1
                continue
            if c == "\\":
                if k + 1 < n:
                    tag.append(s[k + 1])
                k += 2
                continue
            tag.append(c)
            k += 1
        tag = "".join(tag)
        if not tag:
            self.fail(i, 2, "<< 后面要写 here-document 的结尾标记（比如 <<EOF）")
            return n
        self.heredocs.append((tag, tabs, i))
        return k

    def skip_heredocs(self, i):
        """i 是 here-document 内容的第一行。按顺序跳过这一行里每个 here-document 的内容，返回后面的位置。"""
        s, n = self.s, self.n
        for tag, tabs, at in self.heredocs:
            found = False
            body = i
            while i < n:
                self.tick()
                end = self.line_end(i)
                line = s[i:end].rstrip("\r")
                if tabs:
                    line = line.lstrip("\t")
                i = min(n, end + 1)
                if line == tag:
                    found = True
                    break
            if not found:
                self.fail(at, 2 + (1 if tabs else 0) + len(tag), self.heredoc_missing(body, tag, tabs))
                return n
        self.heredocs.clear()
        return i

    def heredoc_missing(self, body, tag, tabs):
        """here-document 一直没有结尾：找找有没有“差一点”的结尾行（前后多了空格、大小写不对），说清楚是哪一行、错在哪。"""
        s, n = self.s, self.n
        head = f"here-document 没有结束：<<{'-' if tabs else ''}{tag} 一直到最后都没有单独一行的 {tag}"
        i = body
        while i < n:
            self.tick()
            end = self.line_end(i)
            raw = s[i:end].rstrip("\r")
            line = raw.lstrip("\t") if tabs else raw
            line_at = i
            i = end + 1
            trimmed = line.strip(" \t")
            if trimmed == tag:
                if line and line[0] in " \t":
                    return head + (f"（第 {self.line_of(line_at)} 行的 {tag} 前面有空格：<<- 只去掉 Tab，不去掉空格）" if tabs
                                   else f"（第 {self.line_of(line_at)} 行的 {tag} 前面有缩进：结尾标记要顶格写，要缩进请用 <<- 和 Tab）")
                return head + f"（第 {self.line_of(line_at)} 行的 {tag} 后面多了空格或 Tab）"
            if trimmed.lower() == tag.lower():
                return head + f"（第 {self.line_of(line_at)} 行写成了 {trimmed}，要和 <<{tag} 的大小写一样）"
        return head


def check(text, cancel=None):
    """查 shell 脚本，返回第一处错（dict）或 None。"""
    c = ShellCheck(text, cancel)
    c.commands(0, False)
    return c.error
