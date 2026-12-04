"""
按括号、引号、注释查的通用检查（同 C# GenericCheck.cs 和 GenericCheck.Strings / Sql / Lua / Nginx / Php.cs）：
C、C++、C#、Java、Go、Rust、TypeScript（JavaScript 也用它）、CSS、SCSS、SQL、PHP、Nginx、Lua。
不是真正的编译器：只查括号配不配对、字符串和注释有没有结束这几类最常见的错。只报第一处，免得一个错引出一串假的错。
"""
import re

from wp.code import brackets, issues

TSQL_MARKER = re.compile(r"\[dbo\]|^[ \t]*GO[ \t]*\r?$", re.IGNORECASE | re.MULTILINE)
BODY_LANGUAGE = re.compile(r"\bLANGUAGE\s+'?(?:plpgsql|sql)\b", re.IGNORECASE)
FROM_STDIN = re.compile(r"\bFROM\s+STDIN\b", re.IGNORECASE)
TS_REGEX_WORDS = {"return", "typeof", "instanceof", "in", "of", "new", "delete", "void", "throw", "case", "do", "else",
                  "yield", "await", "default"}


def _is_word(c):
    return c.isalnum() or c == "_" or c == "$"


def _is_digit(c):
    return "0" <= c <= "9"


def _is_hex(c):
    return c in "0123456789abcdefABCDEF"


def _looks_mysql(text):
    low = text.lower()
    return "`" in text or "/*!" in text or "engine=" in low or "auto_increment" in low or "delimiter" in low


def _looks_standard_sql(text):
    low = text.lower()
    return ("standard_conforming_strings" in low or "$$" in text or "::" in text or "plpgsql" in low
            or "pg_catalog" in low or "begin transaction" in low)


def run(kind, text, cancel=None):
    """查 text（kind 是 CodeChecker 的名字），返回检查结果 dict。"""
    if kind != "Sql":
        check = GenericCheck(kind, text, cancel)
        check.go()
        return issues.one(check.error)
    # SQL 分两派：MySQL（\ 是转义、# 是注释、"…" 是字符串）和标准 SQL（PostgreSQL、SQLite：\ 是普通字符、"…" 是名字）。
    # 两种规则都查出错才算错；报哪一种的，看文件里的特征
    my = GenericCheck(kind, text, cancel, mysql=True)
    my.go()
    if my.error is None:
        return issues.clean()
    std = GenericCheck(kind, text, cancel, mysql=False)
    std.go()
    if std.error is None:
        return issues.clean()
    return issues.one(std.error if _looks_standard_sql(text) and not _looks_mysql(text) else my.error)


class GenericCheck(issues.TextCheck):
    def __init__(self, kind, text, cancel=None, mysql=False):
        super().__init__(text, cancel)
        self.kind = kind                    # nginx 的 *_by_lua_block { … } 里临时换成 Lua
        self.mysql = mysql                  # SQL：按 MySQL 的规则；否则按标准 SQL
        self.lua_file = kind == "Lua"       # 整个文件是 Lua：还要配对 function / if / do … end
        self.tsql = kind == "Sql" and not mysql and TSQL_MARKER.search(text) is not None   # [dbo]、单独一行的 GO
        self.br = self.new_brackets()
        self.closed_by_brace = False        # 上一次 code(brace_ends=True) 是不是遇到 } 结束的
        # 文件末尾有引号没配上时，多半是前面某个字符串少了右引号：记下第一个跨了行、里面有“; 换行”的字符串，报在它那里
        self.hint_at = -1
        self.hint_end = 0
        self.hint_what = ""
        self.tail_at = -1                   # 查函数体时“一直到哪里”：函数体结尾的位置（-1 = 文件最后）
        self.tail_tag = ""
        self.ifs = []                       # C / C#：还没遇到 #endif 的 #if
        self.regions = []                   # C#：还没遇到 #endregion 的 #region
        self.template_hole = -1             # TypeScript：最外面那个还没关上的 ${
        self.ts_parens = []                 # TypeScript：每个开着的 ( 是不是 if / while / for 的条件
        self.nginx_pending = False          # Nginx：一条指令开始了、还没遇到 ; { }
        self.nginx_directive = 0
        self.nginx_token_end = 0
        self.nginx_semicolons = 0
        self.nginx_later_at = -1            # Nginx：第一处只有 nginx 才算错的地方
        self.nginx_later_message = ""
        self.sql_statement = 0              # SQL：这条语句从哪里开始
        self.dollar_delimiter = False       # MySQL 的 DELIMITER $$
        self.halted = False                 # PHP 的 __halt_compiler(); 后面不是代码
        self.php_alt = []                   # PHP 的 if (…): … endif; 这种写法：(词, 位置)
        self.php_alt_state = 0              # 1：等 (；2：在 ( ) 里；3：等 :
        self.php_alt_at = 0
        self.php_alt_depth = 0
        self.php_alt_word = ""
        self.lua_blocks = []                # Lua：等 end（repeat 等 until）：[词, 位置, 算缩进的位置, cond]；cond ≥ 0：if 还没遇到 then
        self.lua_loop = -1                  # Lua：for / while 的位置（它的块从后面的 do 开始）
        self.lua_dedent_at = -1
        self.lua_dedent_close = 0
        self.lua_dedent_word = ""

    def new_brackets(self):
        return brackets.Brackets(self.s, "({" if self.kind == "Sql" else "{", blocks=True)

    @property
    def tail(self):
        return "最后" if self.tail_at < 0 else f"函数体结束（第 {self.line_of(self.tail_at)} 行的 {self.tail_tag}）"

    def has(self, i, word):
        return i + len(word) <= self.n and self.s.startswith(word, i)

    def has_ignore_case(self, i, word):
        return i + len(word) <= self.n and self.s[i:i + len(word)].lower() == word.lower()

    def go(self):
        self.scan()
        if (self.kind == "Nginx" and self.nginx_later_at >= 0 and self.nginx_semicolons > 0
                and (self.error is None or self.error["offset"] > self.nginx_later_at)):
            self.error = issues.make(self.s, self.nginx_later_at, 1, self.nginx_later_message, False)

    def scan(self):
        if self.kind == "Php":
            self.php()
        else:
            i = self.code(0, False, False)
            if self.failed:
                return
            if i < self.n:
                return
        if self.failed:
            return
        if self.nginx_pending:
            self.nginx_later(self.nginx_token_end - 1, "这条指令后面少了分号 ;")
        if self.ifs:
            at = self.ifs[-1]
            word = self.directive_word(at)
            self.fail(at, len(word) + 1, f"这个 #{word} 一直到最后都没有对应的 #endif")
            return
        if self.regions:
            self.fail(self.regions[-1], 7, "这个 #region 一直到最后都没有对应的 #endregion")
            return
        end = self.br.at_end()
        if end is not None:
            self.error = end
            return
        if self.lua_blocks:
            self.lua_at_end()
            return
        if self.php_alt:
            word, at = self.php_alt[-1]
            self.fail(at, len(word), f"这个 {self.s[at:at + len(word)]} (…): 一直到最后都没有对应的 end{word};")

    # ───────────────────────── 代码 ─────────────────────────

    def code(self, i, brace_ends, format_colon, stop_quote="\0", verbatim=False):
        """
        从 i 开始扫代码。brace_ends：这段代码在字符串的插值里（${…}、{…}），遇到和开头同一层的 } 就结束，返回 } 后面的位置。
        format_colon：C# 插值里同一层的 : 后面是格式（{x:N2}）。stop_quote：PHP 的 "{$a…}" 里，同一层遇到外面那个字符串的引号，说明 { 没关上。
        """
        s = self.s
        self.closed_by_brace = False
        base_depth = self.br.depth
        regex_ok = True         # TypeScript：这里的 / 是正则表达式的开头，还是除号
        kind = self.kind
        while i < self.n:
            self.tick()
            if self.error is not None or self.halted:
                return self.n
            c = s[i]

            if brace_ends and self.br.depth == base_depth:
                if c == "}":
                    self.closed_by_brace = True
                    return i + 1
                if format_colon and c == ":":
                    return self.format_clause(i, verbatim)
                if stop_quote != "\0" and c == stop_quote:
                    self.closed_by_brace = False
                    return i

            # CSS 的 \ 转义：.md\:w-1\/2 这种类名
            if c == "\\" and kind in ("Css", "Scss"):
                i += 3 if self.at(i + 1) == "\r" and self.at(i + 2) == "\n" else 2
                continue

            # 注释
            skip = self.comment(i)
            if self.failed:
                return self.n
            if skip > i:
                i = skip
                continue

            if kind == "Nginx":
                i = self.nginx_step(i)
                continue

            # 预处理指令（C、C++、C# 的 # 开头的行）
            if c == "#" and kind in ("CLike", "CSharp") and self.line_start(i):
                i = self.directive(i)
                continue

            if kind == "Sql":
                if c in "Dd":
                    ok, nxt = self.delimiter(i)
                    if ok:
                        i = nxt
                        continue
                if c == ";":
                    i = self.sql_statement_end(i)
                    continue

            if kind == "Php":
                if self.php_alt_state in (1, 3) and not c.isspace():
                    if self.php_alt_state == 1 and c == "(":
                        self.php_alt_state = 2
                        self.php_alt_depth = self.br.depth
                    elif self.php_alt_state == 3 and c == ":" and self.at(i + 1) != ":":
                        self.php_alt.append((self.php_alt_word, self.php_alt_at))
                        self.php_alt_state = 0
                        i += 1
                        continue
                    else:
                        self.php_alt_state = 0
                if (c.isalpha() or c == "_") and not _is_word(self.at(i - 1)):
                    start = i
                    while i < self.n and (s[i].isalnum() or s[i] == "_"):
                        i += 1
                    self.php_word(start, i)
                    continue

            if self.lua_file and kind == "Lua" and (c.isalpha() or c == "_") and not _is_word(self.at(i - 1)):
                start = i
                while i < self.n and (s[i].isalnum() or s[i] == "_"):
                    i += 1
                before = self.at(start - 1)
                # t.end、obj:end() 这种是名字
                if not (before == "." and self.at(start - 2) != ".") and not (before == ":" and self.at(start - 2) != ":"):
                    self.lua_word(start, i)
                continue

            # TypeScript：} 后面换了行再出现的 / 是新的一句的开头，是正则
            if kind == "TypeScript" and c == "/" and not regex_ok and self.after_block_end(i):
                regex_ok = True

            # 字符串、字符
            skip, regex_ok = self.literal(i, regex_ok)
            if self.failed:
                return self.n
            if skip > i:
                i = skip
                regex_ok = False
                continue

            if kind == "Php" and c == "?" and self.at(i + 1) == ">":
                # ?> 相当于一个分号：( 和 [ 不能跨到下一段 <?php 里（只有 { 可以）
                top, top_at = self.br.top
                if top in "([" and top != "\0":
                    self.fail(top_at, 1, f"这个 {top} 没有关上：到 ?> 时还没有对应的 {brackets.closer_of(top)}")
                    return self.n
                self.closed_by_brace = False
                return i        # 回到 HTML

            if c in "([{":
                if kind == "TypeScript" and c == "(":
                    self.ts_parens.append(self.keyword_before(i))
                self.br.open(c, i)
                i += 1
                regex_ok = True
                continue
            if c in ")]}":
                if not self.br.close(c, i):
                    self.error = self.br.error
                    return self.n
                i += 1
                regex_ok = False
                if kind == "TypeScript" and c == ")" and self.ts_parens:
                    # if (…) /re/.test(x)：条件后面的 / 是正则
                    regex_ok = self.ts_parens.pop()
                if kind == "Php" and c == ")" and self.php_alt_state == 2 and self.br.depth == self.php_alt_depth:
                    self.php_alt_state = 3
                continue

            if kind == "TypeScript":
                if _is_word(c):
                    start = i
                    while i < self.n and _is_word(s[i]):
                        i += 1
                    # net.in / 2、stats.new / 3：点后面的是属性名，不是关键字
                    regex_ok = self.prev_non_space(start) != "." and s[start:i] in TS_REGEX_WORDS
                    continue
                if c in "+-" and self.at(i + 1) == c:
                    # a++ / 2：++ 后面的 / 是除号
                    i += 2
                    regex_ok = False
                    continue
                if c == "!" and (_is_word(self.at(i - 1)) or self.at(i - 1) in ")]") and self.at(i + 1) != "=":
                    # this.width! / 2：紧跟在名字后面的 ! 是“不会是 null”，后面的 / 是除号
                    i += 1
                    regex_ok = False
                    continue
                if not c.isspace():
                    regex_ok = c not in ".'\"`"
            i += 1
        self.closed_by_brace = False
        return self.n

    def line_start(self, i):
        s = self.s
        k = i - 1
        while k >= 0 and s[k] != "\n":
            if s[k] != " " and s[k] != "\t":
                return False
            k -= 1
        return True

    def indent_of(self, at):
        """这一行的缩进宽度（Tab 算 4 格）。"""
        s = self.s
        k = at
        while k > 0 and s[k - 1] != "\n":
            k -= 1
        width = 0
        while k < self.n and s[k] in " \t":
            width = (width // 4 + 1) * 4 if s[k] == "\t" else width + 1
            k += 1
        return width

    def prev_non_space(self, i):
        """i 前面第一个不是空白的字符（没有时是 '\\0'）。"""
        s = self.s
        k = i - 1
        while k >= 0 and s[k].isspace():
            k -= 1
        return s[k] if k >= 0 else "\0"

    def format_clause(self, i, verbatim):
        """C# 插值的格式部分 {x:N2}：一直到 }。字符串先结束了（或者换行了）就是少了 }，返回那里、closed_by_brace 为 False。"""
        s = self.s
        self.closed_by_brace = False
        k = i + 1
        while k < self.n:
            ch = s[k]
            if ch == "}":
                self.closed_by_brace = True
                return k + 1
            if ch == '"':
                if verbatim and self.at(k + 1) == '"':
                    k += 2
                    continue
                return k
            if not verbatim and ch == "\\":
                k += 2
                continue
            if not verbatim and ch in "\n\r":
                return k
            k += 1
        return self.n

    def comment(self, i):
        """i 处是注释的话，返回注释后面的位置；不是返回 i。注释没结束时记错。"""
        s = self.s
        c = s[i]
        nxt = self.at(i + 1)
        kind = self.kind
        if kind == "Sql":
            if c == "-" and nxt == "-":
                return self.line_end(i)
            # MySQL：# 到行末都是注释；PostgreSQL 的 #>、#>>、#- 是运算符
            if c == "#" and (self.mysql or (self.line_start(i) and nxt not in (">", "-"))):
                return self.line_end(i)
        elif kind == "Lua":
            if c == "-" and nxt == "-":
                level = self.long_bracket(i + 2)
                if level >= 0:
                    return self.long_close(i, i + 2 + level + 2, level, "注释")
                return self.line_end(i)
            return i
        elif kind == "Nginx":
            if c == "#" and (i == 0 or s[i - 1] in " \t\n\r;{}"):
                return self.line_end(i)
            return i
        elif kind == "Php":
            if (c == "#" and nxt != "[") or (c == "/" and nxt == "/"):
                # PHP 的单行注释在 ?> 处就结束了
                k = i
                while k < self.n and s[k] != "\n" and not (s[k] == "?" and self.at(k + 1) == ">"):
                    k += 1
                return k
        elif kind == "Css":
            # CSS 没有 // 注释：这种行里的引号配不上时，直接说是 // 的问题
            if c == "/" and nxt == "/" and self.line_start(i) and not self.quotes_closed_on_line(i + 2):
                self.fail(i, 2, "CSS 不支持 // 注释（要写成 /* … */）")
                return self.n
        elif kind == "Scss":
            if c == "/" and nxt == "/" and (i == 0 or s[i - 1] != ":"):
                return self.line_end(i)
        else:
            if c == "/" and nxt == "/":
                end = self.line_end(i)
                # C / C++ 先接续行再去注释：// 注释的行末有 \，下一行也成了注释
                if kind == "CLike":
                    slash = self.splice_before(end)
                    if slash > i + 1 and self.next_line_has_code(end):
                        self.fail(slash, 1, "这行注释末尾的 \\ 会把下一行也接进注释里（下一行的代码不会生效）")
                        return self.n
                return end
        if c == "/" and nxt == "*":
            # Rust 和 PostgreSQL 的 /* */ 可以套着写
            if kind == "Rust" or (kind == "Sql" and not self.mysql):
                depth = 0
                k = i
                while k < self.n - 1:
                    if s[k] == "/" and s[k + 1] == "*":
                        depth += 1
                        k += 1
                    elif s[k] == "*" and s[k + 1] == "/":
                        depth -= 1
                        if depth == 0:
                            return k + 2
                        k += 1
                    k += 1
                self.fail(i, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */")
                return self.n
            close = s.find("*/", i + 2)
            if close < 0:
                self.fail(i, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */")
                return self.n
            return close + 2
        return i

    def line_end(self, i):
        if i >= self.n:
            return self.n
        k = self.s.find("\n", i, self.n)
        return self.n if k < 0 else k

    def splice_before(self, end):
        """这一行（end 是行末的换行）以 \\ 结尾（后面可以有空格）的话返回 \\ 的位置，否则 -1。"""
        if end >= self.n:
            return -1
        s = self.s
        k = end - 1
        while k >= 0 and s[k] in "\r \t":
            k -= 1
        return k if k >= 0 and s[k] == "\\" else -1

    def next_line_has_code(self, end):
        s = self.s
        k = end + 1
        while k < self.n and s[k] in " \t":
            k += 1
        if k >= self.n or s[k] in "\n\r":
            return False
        return not (s[k] == "/" and self.at(k + 1) in "/*")

    def quotes_closed_on_line(self, k):
        """从 k 到行末，引号都配得上（单引号、双引号，\\ 转义）。"""
        s = self.s
        end = self.line_end(k)
        while k < end:
            if s[k] in "\"'":
                close = self.quote_end_on_line(k)
                if close < 0:
                    return False
                k = close
                continue
            k += 1
        return True

    def quote_end_on_line(self, k):
        """k 处的引号在这一行里的另一半后面的位置；这一行里找不到返回 -1。"""
        s = self.s
        quote = s[k]
        p = k + 1
        while p < self.n and s[p] not in "\n\r":
            if s[p] == "\\":
                p += 2
                continue
            if s[p] == quote:
                return p + 1
            p += 1
        return -1

    def directive(self, i):
        """C / C++ / C# 的 # 指令行。#if 0 那一段跳过；#if 的 #else / #elif 分支也跳过。"""
        end = self.directive_end(i)
        if self.failed:
            return self.n
        word = self.directive_word(i)
        if word in ("if", "ifdef", "ifndef"):
            self.ifs.append(i)
            if word == "if" and self.is_zero(i):
                return self.skip_branch(end, True)
            return end
        if word in ("else", "elif", "elifdef", "elifndef"):
            if not self.ifs:
                self.fail(i, len(word) + 1, f"这个 #{word} 前面没有对应的 #if")
                return self.n
            return self.skip_branch(end, False)
        if word == "endif":
            if not self.ifs:
                self.fail(i, 6, "多了一个 #endif：前面没有对应的 #if")
                return self.n
            self.ifs.pop()
            return end
        if word == "region" and self.kind == "CSharp":
            self.regions.append(i)
            return end
        if word == "endregion" and self.kind == "CSharp":
            if not self.regions:
                self.fail(i, 10, "多了一个 #endregion：前面没有对应的 #region")
                return self.n
            self.regions.pop()
            return end
        return end

    def directive_end(self, i):
        """指令行到哪里结束：行末的 \\ 接着下一行。C / C++ 的指令行里也可以有注释。"""
        s = self.s
        c99 = self.kind == "CLike"
        k = i
        rest = False        # 这一行剩下的不用看了（// 注释，或者配不上的引号）
        while k < self.n and s[k] != "\n":
            c = s[k]
            if c == "\\":
                p = k + 1
                if c99:
                    while p < self.n and s[p] in " \t":
                        p += 1
                if self.at(p) == "\n":
                    k = p + 1
                    continue
                if self.at(p) == "\r" and self.at(p + 1) == "\n":
                    k = p + 2
                    continue
            if c99 and not rest:
                if c == "/" and self.at(k + 1) == "/":
                    rest = True
                    k += 2
                    continue
                if c == "/" and self.at(k + 1) == "*":
                    close = s.find("*/", k + 2)
                    if close < 0:
                        self.fail(k, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */")
                        return self.n
                    k = close + 2
                    continue
                if c in "\"'":
                    # #error don't …：这一行里配不上的引号当普通字符，后面也不再找注释
                    close = self.quote_end_on_line(k)
                    if close < 0:
                        rest = True
                    else:
                        k = close
                        continue
            k += 1
        return k

    def directive_word(self, i):
        s = self.s
        k = i + 1
        while k < self.n and s[k] in " \t":
            k += 1
        start = k
        while k < self.n and s[k].isalpha():
            k += 1
        return s[start:k]

    def is_zero(self, i):
        """#if 0、#if (0)、#if false、#elif 0：这一段不会编译。"""
        s = self.s
        k = i + 1
        while k < self.n and s[k] in " \t":
            k += 1
        while k < self.n and s[k].isalpha():
            k += 1
        while k < self.n and s[k] in " \t(":
            k += 1
        return (self.at(k) == "0" and not _is_word(self.at(k + 1))) or (self.has(k, "false") and not _is_word(self.at(k + 5)))

    def skip_branch(self, i, stop_at_else):
        """跳过一个 #if 分支：到同一层的 #endif（stop_at_else 时也停在 #else 和条件不是 0 的 #elif）。"""
        s = self.s
        depth = 0
        while i < self.n:
            self.tick()
            line_end = self.line_end(i)
            k = i
            while k < line_end and s[k] in " \t\n\r":
                k += 1
            if k < line_end and s[k] == "#":
                word = self.directive_word(k)
                if word in ("if", "ifdef", "ifndef"):
                    depth += 1
                elif word == "endif":
                    if depth == 0:
                        if self.ifs:
                            self.ifs.pop()
                        return self.directive_end(k)
                    depth -= 1
                elif depth == 0 and stop_at_else and (word == "else" or (word == "elif" and not self.is_zero(k))):
                    return self.directive_end(k)
            i = line_end + 1
        return self.n

    # ───────────────────────── 字符串 ─────────────────────────

    def literal(self, i, regex_ok):
        """i 处是字符串（或字符、正则表达式）的话，返回 (它后面的位置, regex_ok)；不是返回 (i, regex_ok)。"""
        s = self.s
        c = s[i]
        prev = self.at(i - 1)
        kind = self.kind
        if kind == "CLike":
            # R"(…)"、LR"(…)"、u8R"(…)"；CLR"…" 里的 R 是名字的一部分
            if c == "R" and self.at(i + 1) == '"' and (not _is_word(prev) or self.raw_prefix(i)):
                return self.cpp_raw(i), regex_ok
            if c == '"':
                return self.quoted(i, '"', False), regex_ok
            if c == "'":
                return (i + 1 if self.digit_separator(i) else self.quoted(i, "'", False, what="字符")), regex_ok
            return i, regex_ok
        if kind == "CSharp":
            return self.csharp_literal(i), regex_ok
        if kind == "Java":
            if self.has(i, '"""'):
                return self.until(i, 3, '"""', "文本块"), regex_ok
            if c == '"':
                return self.quoted(i, '"', False), regex_ok
            if c == "'":
                return self.quoted(i, "'", False, what="字符"), regex_ok
            return i, regex_ok
        if kind == "Go":
            if c == "`":
                return self.until_raw(i, 1, "`", "原样字符串（`）"), regex_ok
            if c == '"':
                return self.quoted(i, '"', False), regex_ok
            if c == "'":
                return self.quoted(i, "'", False, what="字符"), regex_ok
            return i, regex_ok
        if kind == "Rust":
            return self.rust_literal(i), regex_ok
        if kind == "TypeScript":
            if c in "\"'":
                return self.quoted(i, c, False), regex_ok
            if c == "`":
                return self.template(i), regex_ok
            if c == "/" and regex_ok and self.at(i + 1) not in "/*":
                return self.regex_literal(i), regex_ok
            return i, regex_ok
        if kind in ("Css", "Scss"):
            if c in "\"'":
                return self.quoted(i, c, False), regex_ok
            if c in "uU" and self.has_ignore_case(i, "url(") and not _is_word(prev) and prev != "-":
                return self.url(i), regex_ok
            return i, regex_ok
        if kind == "Sql":
            return self.sql_literal(i), regex_ok
        if kind == "Php":
            return self.php_literal(i), regex_ok
        if kind == "Lua":
            if c in "\"'":
                return self.lua_quoted(i, c), regex_ok
            if c == "[":
                level = self.long_bracket(i)
                if level >= 0:
                    return self.long_close(i, i + level + 2, level, "多行字符串"), regex_ok
            return i, regex_ok
        return i, regex_ok

    def raw_prefix(self, i):
        a1, a2 = self.at(i - 1), self.at(i - 2)
        return (a1 in "uUL" and a1 != "\0" and not _is_word(a2)) or (a1 == "8" and a2 == "u" and not _is_word(self.at(i - 3)))

    def quoted(self, i, quote, multiline, what="字符串"):
        """普通的带引号字符串：\\ 转义；multiline 为 False 时遇到换行就是没结束（行末的 \\ 续行除外）。"""
        s = self.s
        k = i + 1
        while k < self.n:
            c = s[k]
            if c == "\\":
                k += 3 if self.at(k + 1) == "\r" and self.at(k + 2) == "\n" else 2
                continue
            if c == quote:
                if multiline and self.kind != "Nginx":
                    self.note_string(i, k, what)
                return k + 1
            if not multiline and c in "\n\r":
                self.fail(i, 1, f"{what}没有结束：这一行里缺少右边的 {quote}")
                return self.n
            k += 1
        self.fail_unclosed(i, f"{what}没有结束：这个 {quote} 一直到最后都没有对应的 {quote}")
        return self.n

    def note_string(self, open_, close, what, any_newline=False):
        """记下第一个跨了行、里面有“; 换行”的字符串（any_newline：名字的引号，跨行就算）。"""
        if self.hint_at >= 0 or close <= open_:
            return
        s = self.s
        nl = s.find("\n", open_, close)
        while nl >= 0:
            k = nl - 1
            while k > open_ and s[k] in "\r \t":
                k -= 1
            if any_newline or s[k] == ";":
                self.hint_at = open_
                self.hint_end = close
                self.hint_what = what
                return
            nl = s.find("\n", nl + 1, close) if nl + 1 < close else -1

    def fail_unclosed(self, at, message):
        """引号一直到最后都没配上：前面有可疑的跨行字符串的话，报在那个字符串上。"""
        if 0 <= self.hint_at < at:
            self.fail(self.hint_at, 1, f"这个{self.hint_what}可能少了右边的 {self.s[self.hint_at]}：它一直延续到了第 {self.line_of(self.hint_end)} 行")
        else:
            self.fail(at, 1, message)

    def until(self, i, open_, close, what):
        """从 i 开始、开头占 open_ 个字符，一直到 close（里面有 \\ 转义）。"""
        s = self.s
        k = i + open_
        while k < self.n:
            if s[k] == "\\":
                k += 2
                continue
            if self.has(k, close):
                return k + len(close)
            k += 1
        self.fail(i, open_, f"{what}没有结束：一直到最后都没有对应的 {close}")
        return self.n

    def until_raw(self, i, open_, close, what):
        """同上，但里面没有转义（Go 的 `…`）。"""
        k = self.s.find(close, i + open_)
        if k < 0:
            self.fail(i, open_, f"{what}没有结束：一直到最后都没有对应的 {close}")
            return self.n
        return k + len(close)

    def digit_separator(self, i):
        """C++14 的数字分隔符：1'000'000、.123'456 里的 '（这个 ' 所在的词是数字开头的）。"""
        s = self.s
        if not _is_hex(self.at(i - 1)) or not _is_hex(self.at(i + 1)):
            return False
        k = i - 1
        while k > 0 and i - k < 64 and (_is_word(s[k - 1]) or s[k - 1] in "'."):
            k -= 1
        return _is_digit(s[k]) or (s[k] == "." and _is_digit(self.at(k + 1)))

    def cpp_raw(self, i):
        s = self.s
        open_ = s.find("(", i + 2)
        nl = s.find("\n", i + 2)
        if open_ < 0 or (0 <= nl < open_) or open_ - (i + 2) > 16:
            return self.quoted(i + 1, '"', False)
        close = ")" + s[i + 2:open_] + '"'
        k = s.find(close, open_ + 1)
        if k < 0:
            self.fail(i, 2, f"原样字符串 R\"…\" 没有结束：一直到最后都没有对应的 {close}")
            return self.n
        return k + len(close)

    def csharp_literal(self, i):
        s = self.s
        c = s[i]
        if c == "'":
            return self.quoted(i, "'", False, what="字符")
        if c not in '"$@':
            return i
        if _is_word(self.at(i - 1)) and c != '"':
            return i

        # 前缀：$、@、$$…
        k = i
        dollars = 0
        verbatim = False
        while k < self.n and s[k] in "$@":
            if s[k] == "$":
                dollars += 1
            else:
                verbatim = True
            k += 1
        if self.at(k) != '"':
            return self.quoted(i, '"', False) if c == '"' else i

        # 原样字符串字面量 """…"""（C# 11）：里面什么都不查。前面有 @ 的不是
        quotes = 0
        while self.at(k + quotes) == '"':
            quotes += 1
        if quotes >= 3 and not verbatim:
            close = '"' * quotes
            at = k + quotes
            while True:
                found = s.find(close, at)
                if found < 0:
                    self.fail(i, k - i + quotes, f"原样字符串没有结束：一直到最后都没有对应的 {close}")
                    return self.n
                end = found + quotes
                while self.at(end) == '"':
                    end += 1
                if end - found == quotes:
                    return end
                at = end

        interpolated = dollars > 0
        p = k + 1
        while p < self.n:
            self.tick()
            ch = s[p]
            if verbatim:
                if ch == '"':
                    if self.at(p + 1) == '"':
                        p += 2
                        continue
                    return p + 1
            else:
                if ch == "\\":
                    p += 2
                    continue
                if ch == '"':
                    return p + 1
                if ch in "\n\r":
                    self.fail(i, 1, "字符串没有结束：这一行里缺少右边的 \"")
                    return self.n
            if interpolated and ch == "{":
                if self.at(p + 1) == "{":
                    p += 2
                    continue
                back = self.code(p + 1, True, True, verbatim=verbatim)
                if self.failed:
                    return self.n
                if not self.closed_by_brace:
                    self.fail(p, 1, "字符串里的 { 没有对应的 }")
                    return self.n
                p = back
                continue
            if interpolated and ch == "}":
                if self.at(p + 1) == "}":
                    p += 2
                    continue
                self.fail(p, 1, "插值字符串里单独的 } 要写成 }}")
                return self.n
            p += 1
        self.fail(i, 1, "字符串没有结束：一直到最后都没有对应的 \"")
        return self.n

    def rust_literal(self, i):
        s = self.s
        c = s[i]
        prev = self.at(i - 1)
        # 原样字符串 r"…"、r#"…"#、br"…"、cr"…"
        if (c == "r" or (c in "bc" and self.at(i + 1) == "r")) and not _is_word(prev):
            k = i + (1 if c == "r" else 2)
            hashes = 0
            while self.at(k) == "#":
                hashes += 1
                k += 1
            if self.at(k) == '"':
                close = '"' + "#" * hashes
                found = s.find(close, k + 1)
                if found < 0:
                    self.fail(i, k - i + 1, f"原样字符串没有结束：一直到最后都没有对应的 {close}")
                    return self.n
                return found + len(close)
            return i
        if c == "b" and self.at(i + 1) == '"' and not _is_word(prev):
            return self.quoted(i + 1, '"', True)
        if c == '"':
            return self.quoted(i, '"', True)
        if c == "'":
            # 字符 'a'、'\n'、'\u{1F600}'；不是的话就是生命周期 'a，只跳过这个引号
            if self.at(i + 1) == "\\":
                close = s.find("'", i + 3) if i + 3 <= self.n else -1
                if close > 0 and close - i <= 12 and s.find("\n", i, close) < 0:
                    return close + 1
                self.fail(i, 1, "字符没有结束：缺少右边的 '")
                return self.n
            if self.at(i + 2) == "'" and self.at(i + 1) != "'":
                return i + 3
            return i + 1
        return i

    def template(self, i):
        """TypeScript 的模板字符串：`…${表达式}…`，可以跨行。"""
        s = self.s
        k = i + 1
        while k < self.n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "`":
                return k + 1
            if c == "$" and self.at(k + 1) == "{":
                outer = self.template_hole
                if outer < 0:
                    self.template_hole = k
                back = self.code(k + 2, True, False)
                self.template_hole = outer
                if self.failed:
                    return self.n
                if not self.closed_by_brace:
                    self.fail(k, 2, "模板字符串里的 ${ 没有对应的 }")
                    return self.n
                k = back
                continue
            k += 1
        # `${b + c`：本来要结束模板的 ` 被当成了 ${ 里面一个新模板的开头，一直到最后。错在 ${ 少了 }
        if self.template_hole >= 0:
            self.fail(self.template_hole, 2, "模板字符串里的 ${ 没有对应的 }")
            return self.n
        self.fail(i, 1, "模板字符串没有结束：这个 ` 一直到最后都没有对应的 `")
        return self.n

    def regex_literal(self, i):
        """正则表达式 /…/flags。在这一行里找不到结尾、或者里面的 ( ) 配不上，就当它是除号。"""
        s = self.s
        k = i + 1
        in_class = False
        depth = 0
        while k < self.n:
            c = s[k]
            if c in "\n\r":
                return i
            if c == "\\":
                k += 2
                continue
            if in_class:
                if c == "]":
                    in_class = False
            elif c == "[":
                in_class = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth < 0:
                    return i
            elif c == "/":
                if depth != 0:
                    return i
                k += 1
                while k < self.n and s[k].isalpha():
                    k += 1
                return k
            k += 1
        return i

    def keyword_before(self, i):
        """( 前面是 if / while / for / with：它的条件结束后的 / 是正则。"""
        s = self.s
        k = i - 1
        while k >= 0 and s[k] in " \t\r\n":
            k -= 1
        end = k + 1
        while k >= 0 and _is_word(s[k]):
            k -= 1
        if k >= 0 and s[k] == ".":
            return False
        return s[k + 1:end] in ("if", "while", "for", "with")

    def after_block_end(self, i):
        """i 前面隔着换行是一个 }（上一个块刚结束）。"""
        s = self.s
        k = i - 1
        newline = False
        while k >= 0 and s[k].isspace():
            if s[k] == "\n":
                newline = True
            k -= 1
        return newline and k >= 0 and s[k] == "}"

    def url(self, i):
        """CSS 的 url(…)：不带引号时里面可以有 // 之类，原样跳到配对的 )（里面可以套括号、引号、\\ 转义）。"""
        s = self.s
        k = i + 4
        while k < self.n and s[k] in " \t":
            k += 1
        if self.at(k) in "\"'" and self.at(k) != "\0":
            return i        # 带引号的：照常按字符串和括号查
        depth = 1
        while k < self.n:
            c = s[k]
            if c in "\n\r":
                return i
            if c == "\\":
                k += 2
                continue
            if c in "\"'":
                close = self.quote_end_on_line(k)
                if close < 0:
                    return i
                k = close
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return k + 1
            k += 1
        return i

    # ───────────────────────── SQL ─────────────────────────

    def sql_literal(self, i):
        s = self.s
        c = s[i]
        prev = self.at(i - 1)
        if c == "'":
            # MySQL 里 \ 是转义；标准 SQL 里 \ 是普通字符，只有 E'…' 里才是转义
            escapes = self.mysql or (prev in "Ee" and prev != "\0" and not _is_word(self.at(i - 2)))
            k = i + 1
            while k < self.n:
                if escapes and s[k] == "\\":
                    k += 2
                    continue
                if s[k] == "'":
                    if self.at(k + 1) == "'":
                        k += 2
                        continue
                    self.note_string(i, k, "字符串")
                    return k + 1
                k += 1
            self.fail_unclosed(i, f"字符串没有结束：这个 ' 一直到{self.tail}都没有对应的 '")
            return self.n
        if c == '"' and self.mysql:
            # MySQL："…" 是字符串，\ 转义，"" 是一个引号
            k = i + 1
            while k < self.n:
                if s[k] == "\\":
                    k += 2
                    continue
                if s[k] == '"':
                    if self.at(k + 1) == '"':
                        k += 2
                        continue
                    self.note_string(i, k, "字符串")
                    return k + 1
                k += 1
            self.fail_unclosed(i, "字符串没有结束：这个 \" 一直到最后都没有对应的 \"")
            return self.n
        if c in "\"`":
            # 带引号的名字："…"、`…`，两个引号连写是一个引号
            k = i + 1
            while k < self.n:
                if s[k] == c:
                    if self.at(k + 1) == c:
                        k += 2
                        continue
                    self.note_string(i, k, "名字", any_newline=True)
                    return k + 1
                k += 1
            self.fail_unclosed(i, f"名字的引号没有结束：这个 {c} 一直到最后都没有对应的 {c}")
            return self.n
        if c == "[" and self.tsql:
            # SQL Server 的 [名字]，]] 是一个 ]
            k = i + 1
            while k < self.n:
                if s[k] == "]":
                    if self.at(k + 1) == "]":
                        k += 2
                        continue
                    return k + 1
                k += 1
            self.fail(i, 1, "名字的括号没有结束：这个 [ 一直到最后都没有对应的 ]")
            return self.n
        if c in "qQ" and self.at(i + 1) == "'" and (not _is_word(prev) or (prev in "nN" and not _is_word(self.at(i - 2)))):
            # Oracle 的 q'[…]'、q'{…}'、q'!…!'
            open_ = self.at(i + 2)
            if open_ != "\0" and not open_.isspace():
                closer = {"[": "]", "(": ")", "{": "}", "<": ">"}.get(open_, open_)
                found = s.find(closer + "'", i + 3)
                if found >= 0:
                    return found + 2
            return i
        if c == "$" and not _is_word(prev) and not self.dollar_delimiter:
            # PostgreSQL 的 $$…$$ 和 $标记$…$标记$
            k = i + 1
            if k < self.n and (s[k].isalpha() or s[k] == "_"):
                while k < self.n and (s[k].isalnum() or s[k] == "_"):
                    k += 1
            if self.at(k) != "$":
                return i
            tag = s[i:k + 1]
            found = s.find(tag, k + 1)
            if found < 0 or found >= self.n:
                self.fail(i, len(tag), f"{tag} 开始的一段一直到最后都没有对应的 {tag}")
                return self.n
            if self.sql_body(i, found + len(tag)):
                self.check_body(k + 1, found, tag)
            return found + len(tag)
        return i

    def sql_body(self, open_, after):
        """这段 $$…$$ 是 LANGUAGE plpgsql / sql 的函数体（写在 $$ 前面这条语句里，或者 $$ 后面到 ; 之间）。"""
        s = self.s
        start = max(self.sql_statement, open_ - 2000)
        if start < open_ and BODY_LANGUAGE.search(s, start, open_):
            return True
        semi = s.find(";", after, after + min(self.n - after, 300))
        to = min(self.n, after + 300) if semi < 0 else semi
        return to > after and BODY_LANGUAGE.search(s, after, to) is not None

    def check_body(self, start, to, tag):
        """查 PostgreSQL 函数体里面的引号和注释（plpgsql 和 sql 的函数体也是 SQL）。括号不查：函数体常常只是片段。"""
        saved = (self.n, self.br, self.sql_statement, self.tail_at, self.tail_tag, self.hint_at, self.hint_end, self.hint_what)
        self.n = to
        self.br = self.new_brackets()
        self.sql_statement = start
        self.tail_at, self.tail_tag = to, tag
        self.hint_at = -1
        self.code(start, False, False)
        if self.error is not None and self.error is self.br.error:
            self.error = None
        (self.n, self.br, self.sql_statement, self.tail_at, self.tail_tag, self.hint_at, self.hint_end, self.hint_what) = saved

    def delimiter(self, i):
        """MySQL 客户端的 DELIMITER 命令（一整行）：DELIMITER $$ 之后 $$ 是语句的结尾，不是 $$…$$ 字符串。"""
        s = self.s
        if not self.has_ignore_case(i, "delimiter") or self.at(i + 9) not in " \t" or self.at(i + 9) == "\0" or not self.line_start(i):
            return False, i
        k = i + 9
        while k < self.n and s[k] in " \t":
            k += 1
        start = k
        while k < self.n and not s[k].isspace():
            k += 1
        self.dollar_delimiter = s.find("$", start, k) >= 0
        return True, self.line_end(k)

    def sql_statement_end(self, i):
        """一条 SQL 语句在 i 处的 ; 结束。pg_dump 的 COPY … FROM stdin; 后面是原样的数据（一直到单独一行的 \\.），不是 SQL。"""
        s = self.s
        k = self.sql_statement
        self.sql_statement = i + 1
        while k < i:
            if s[k].isspace():
                k += 1
                continue
            if s[k] == "-" and self.at(k + 1) == "-":
                k = self.line_end(k)
                continue
            break
        if not self.has_ignore_case(k, "copy") or _is_word(self.at(k + 4)) or not FROM_STDIN.search(s, k, k + min(i - k, 4000)):
            return i + 1
        line = self.line_end(i)
        while line < self.n:
            start = line + 1
            end = self.line_end(start)
            length = end - start
            if length > 0 and s[end - 1] == "\r":
                length -= 1
            if length == 2 and s[start] == "\\" and s[start + 1] == ".":
                self.sql_statement = end
                return end
            line = end
        return self.n

    # ───────────────────────── Lua ─────────────────────────

    def long_bracket(self, i):
        """i 处是 [[、[=[、[==[ … 的话返回等号的个数，不是返回 -1。"""
        if self.at(i) != "[":
            return -1
        k = i + 1
        while self.at(k) == "=":
            k += 1
        return k - i - 1 if self.at(k) == "[" else -1

    def long_close(self, start, frm, level, what):
        close = "]" + "=" * level + "]"
        found = self.s.find(close, frm)
        if found < 0:
            self.fail(start, 2, f"{what}没有结束：一直到最后都没有对应的 {close}")
            return self.n
        return found + len(close)

    def lua_quoted(self, i, quote):
        s = self.s
        k = i + 1
        while k < self.n:
            c = s[k]
            if c == "\\":
                if self.at(k + 1) == "z":
                    k += 2
                    while k < self.n and s[k].isspace():
                        k += 1
                    continue
                k += 3 if self.at(k + 1) == "\r" and self.at(k + 2) == "\n" else 2
                continue
            if c == quote:
                return k + 1
            if c in "\n\r":
                self.fail(i, 1, f"字符串没有结束：这一行里缺少右边的 {quote}")
                return self.n
            k += 1
        self.fail(i, 1, f"字符串没有结束：这个 {quote} 一直到最后都没有对应的 {quote}")
        return self.n

    def lua_word(self, at, end):
        """Lua 的关键字配对：function / if / do 等 end，repeat 等 until；if、elseif 后面先要有 then。"""
        s = self.s
        w = s[at:end]
        blocks = self.lua_blocks
        if blocks and blocks[-1][3] >= 0:
            # if 的条件还没写完：这里只能是表达式（里面可以有 function … end）
            if w == "then":
                blocks[-1][3] = -1
                return
            if w in ("local", "return", "if", "while", "for", "repeat", "until", "do", "end", "else", "elseif", "break", "goto"):
                cond = blocks[-1][3]
                name = "elseif" if s[cond] == "e" else "if"
                self.fail(cond, len(name), f"这个 {name} 的条件后面少了 then")
                return
        if w in ("for", "while"):
            self.lua_loop = at
            return
        if w in ("function", "repeat"):
            blocks.append([w, at, at, -1])
            return
        if w == "do":
            blocks.append(["do", at, self.lua_loop if self.lua_loop >= 0 else at, -1])
            self.lua_loop = -1
            return
        if w == "if":
            if not self.lua_expression_if(at):
                blocks.append(["if", at, at, at])
            return
        if w == "elseif":
            if blocks and blocks[-1][0] == "if":
                blocks[-1][3] = at
            return
        if w == "end":
            if not blocks:
                self.fail(at, 3, "多了一个 end：前面没有和它配对的 function、if、for、while 或 do")
                return
            top = blocks[-1]
            if top[0] == "repeat":
                self.fail(top[1], 6, f"这个 repeat 要用 until 结束（第 {self.line_of(at)} 行遇到的是 end）")
                return
            blocks.pop()
            self.lua_dedent(top[0], top[1], top[2], at)
            return
        if w == "until":
            if not blocks or not any(x[0] == "repeat" for x in blocks):
                self.fail(at, 5, "多了一个 until：前面没有和它配对的 repeat")
                return
            top = blocks[-1]
            if top[0] != "repeat":
                self.fail(top[1], len(top[0]), f"这个 {top[0]} 少了对应的 end：到第 {self.line_of(at)} 行的 until 时还没有结束")
                return
            blocks.pop()
            self.lua_dedent(top[0], top[1], top[2], at)

    def lua_expression_if(self, at):
        """x = if a then b else c 这种（Luau 的表达式，没有 end）：同一行里前面是 = ( , 运算符或 return / and / or / not。"""
        s = self.s
        k = at - 1
        while k >= 0 and s[k] in " \t":
            k -= 1
        if k < 0 or s[k] in "\n\r":
            return False
        if s[k] in "=(,{[+-*/%^<>~.":
            return True
        end = k + 1
        while k >= 0 and (s[k].isalpha() or s[k] == "_"):
            k -= 1
        return s[k + 1:end] in ("return", "and", "or", "not")

    def lua_dedent(self, word, at, indent_at, close):
        if self.lua_dedent_at >= 0 or not self.line_start(close):
            return
        if self.indent_of(close) < self.indent_of(indent_at):
            self.lua_dedent_at = at
            self.lua_dedent_word = word
            self.lua_dedent_close = close

    def lua_at_end(self):
        if self.lua_dedent_at >= 0:
            self.fail(self.lua_dedent_at, len(self.lua_dedent_word),
                      f"这个 {self.lua_dedent_word} 可能少了对应的 end：按缩进看，它应该在第 {self.line_of(self.lua_dedent_close)} 行之前就结束")
            return
        top = self.lua_blocks[-1]
        self.fail(top[1], len(top[0]), f"这个 {top[0]} 一直到最后都没有对应的 {'until' if top[0] == 'repeat' else 'end'}")

    # ───────────────────────── Nginx ─────────────────────────

    def nginx_step(self, i):
        """Nginx：照 nginx 自己读配置的规则走一步。引号只在一个词的开头才算；${name} 是变量；一条指令要以 ; 结束。"""
        s = self.s
        c = s[i]
        prev = self.at(i - 1)
        if c.isspace():
            return i + 1
        token_start = i == 0 or prev in " \t\n\r;{}"
        if c == ";":
            self.nginx_pending = False
            self.nginx_semicolons += 1
            return i + 1
        if c in "\"'" and (token_start or prev == "("):
            if not self.nginx_pending:
                self.nginx_directive = i
            end = self.quoted(i, c, True)
            if self.failed:
                return self.n
            # 引号后面只能是空白、;、{、)：跨了行又紧跟着别的字，多半是这一行少了右引号
            if self.nginx_later_at < 0 and s.find("\n", i, end) >= 0 and self.at(end) not in " \t\n\r;{})\0":
                self.nginx_later(i, f"这个引号一直到第 {self.line_of(end - 1)} 行才关上，可能是这一行少了右边的 {c}")
            self.nginx_pending = True
            self.nginx_token_end = end
            return end
        if c == "{":
            if prev == "$":
                # ${name}：变量
                k = i + 1
                while k < self.n and (s[k].isalnum() or s[k] == "_"):
                    k += 1
                if self.at(k) == "}":
                    self.nginx_pending = True
                    self.nginx_token_end = k + 1
                    return k + 1
            quantifier = -1 if token_start else self.regex_quantifier(i)
            if quantifier > i:
                # ^/img/\d{3}\.png$：nginx 读到词中间的 { 就当成块的开头
                self.nginx_later(i, "nginx 会把这个 { 当成一块的开头：正则里有 { } 时要给整个正则加上引号")
                self.nginx_token_end = quantifier
                return quantifier
            self.nginx_pending = False
            if self.nginx_word(self.nginx_directive).endswith("_by_lua_block"):
                return self.lua_block(i)
            self.br.open("{", i)
            return i + 1
        if c == "}":
            if self.nginx_pending:
                self.nginx_later(self.nginx_token_end - 1, "这条指令后面少了分号 ;")
            self.nginx_pending = False
            if not self.br.close("}", i):
                self.error = self.br.error
                return self.n
            return i + 1
        # 指令名或参数里的字符
        if not self.nginx_pending:
            self.nginx_pending = True
            self.nginx_directive = i
        self.nginx_token_end = i + 1
        return i + 1

    def nginx_later(self, at, message):
        """只有 nginx 才算错的地方：先记下第一处，查完再报（文件里一个 ; 都没有的话多半不是 nginx 的配置，就不报这些）。"""
        if self.nginx_later_at >= 0:
            return
        self.nginx_later_at = at
        self.nginx_later_message = message

    def nginx_word(self, i):
        s = self.s
        k = i
        while k < self.n and (s[k].isalnum() or s[k] == "_"):
            k += 1
        return s[i:k]

    def regex_quantifier(self, i):
        """{ 后面是 3}、2,5}、3,} 这样的（正则里的次数）的话，返回 } 后面的位置；不是返回 -1。"""
        k = i + 1
        digits = k
        while _is_digit(self.at(k)):
            k += 1
        if k == digits:
            return -1
        if self.at(k) == ",":
            k += 1
            while _is_digit(self.at(k)):
                k += 1
        return k + 1 if self.at(k) == "}" else -1

    def lua_block(self, open_):
        """content_by_lua_block { … }：按 Lua 的规则查到配对的 }（Lua 的表也用 { }）。"""
        saved = self.kind
        self.kind = "Lua"
        back = self.code(open_ + 1, True, False)
        self.kind = saved
        if self.failed:
            return self.n
        if not self.closed_by_brace:
            self.fail(open_, 1, "这个 { 一直到最后都没有对应的 }")
            return self.n
        return back

    # ───────────────────────── PHP ─────────────────────────

    def php(self):
        s = self.s
        i = 0
        while i < self.n and not self.failed and not self.halted:
            open_ = s.find("<?", i)
            if open_ < 0:
                return
            k = open_ + 2
            if self.has_ignore_case(k, "php"):
                k += 3
            elif self.at(k) == "=":
                k += 1
            elif self.has_ignore_case(k, "xml"):
                i = k
                continue
            i = self.code(k, False, False)
            if self.failed:
                return
            if i < self.n:
                i += 2      # 跳过 ?>

    def php_word(self, start, end):
        """PHP 代码里的一个词：__halt_compiler、if (…): … endif; 这种写法的开头和结尾。"""
        s = self.s
        length = end - start
        if length < 2 or length > 15:
            return
        prev = self.at(start - 1)
        # $a->if、A::if、\Foo\if 是名字
        if (prev == ">" and self.at(start - 2) == "-") or (prev == ":" and self.at(start - 2) == ":") or prev == "\\":
            return
        word = s[start:end].lower()
        if word == "__halt_compiler":
            self.halted = True      # 后面是原样的数据，不是 PHP
            return
        if word in ("if", "foreach", "for", "while", "switch", "declare"):
            if self.prev_word(start) == "function":
                return      # function if()：方法名
            self.php_alt_state = 1
            self.php_alt_word = word
            self.php_alt_at = start
            return
        if word in ("endif", "endforeach", "endfor", "endwhile", "endswitch", "enddeclare"):
            want = word[3:]
            text = s[start:end]
            if not self.php_alt:
                self.fail(start, length, f"多了一个 {text}：前面没有对应的 {want} (…):")
                return
            top, at = self.php_alt[-1]
            if top != want:
                self.fail(at, len(top), f"这个 {s[at:at + len(top)]} (…): 没有对应的 end{top};（第 {self.line_of(start)} 行遇到的是 {text}）")
                return
            self.php_alt.pop()

    def prev_word(self, i):
        s = self.s
        k = i - 1
        while k >= 0 and s[k] in " \t\r\n&":
            k -= 1
        end = k + 1
        while k >= 0 and (s[k].isalnum() or s[k] == "_"):
            k -= 1
        return s[k + 1:end].lower()

    def php_literal(self, i):
        s = self.s
        c = s[i]
        if c == "'":
            k = i + 1
            while k < self.n:
                if s[k] == "\\":
                    k += 2
                    continue
                if s[k] == "'":
                    self.note_string(i, k, "字符串")
                    return k + 1
                k += 1
            self.fail_unclosed(i, "字符串没有结束：这个 ' 一直到最后都没有对应的 '")
            return self.n
        if c in "\"`":
            return self.php_double(i, c)
        if c == "<" and self.has(i, "<<<"):
            return self.heredoc(i)
        return i

    def php_double(self, i, quote):
        """"…"：里面的 {$…} 和 ${…} 是代码，可以再套引号。"""
        s = self.s
        k = i + 1
        while k < self.n:
            self.tick()
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == quote:
                self.note_string(i, k, "字符串")
                return k + 1
            if (c == "{" and self.at(k + 1) == "$") or (c == "$" and self.at(k + 1) == "{"):
                # {$…} 里只能写变量（$a['k']、$o->f()），外面这个字符串的引号只会出现在更深的括号里
                start = k + 1 if c == "{" else k + 2
                back = self.code(start, True, False, stop_quote=quote if c == "{" else "\0")
                if self.failed:
                    return self.n
                if not self.closed_by_brace:
                    self.fail(k, 2, "字符串里的 { 没有对应的 }")
                    return self.n
                k = back
                continue
            k += 1
        self.fail_unclosed(i, f"字符串没有结束：这个 {quote} 一直到最后都没有对应的 {quote}")
        return self.n

    def heredoc(self, i):
        """<<<标记 … 标记（heredoc / nowdoc）。PHP 7.3 起结尾的标记前面可以有空格、后面可以跟别的符号。"""
        s = self.s
        k = i + 3
        while k < self.n and s[k] in " \t":
            k += 1
        quoted = self.at(k) in "'\"" and self.at(k) != "\0"
        if quoted:
            k += 1
        start = k
        while k < self.n and (s[k].isalnum() or s[k] == "_"):
            k += 1
        if k == start:
            return i
        tag = s[start:k]
        if quoted and k < self.n:
            k += 1
        line = s.find("\n", k) if k < self.n else -1
        if line < 0:
            self.fail(i, 3, f"heredoc 没有结束：一直到最后都没有结尾的 {tag}")
            return self.n
        p = line + 1
        while p < self.n:
            q = p
            while q < self.n and s[q] in " \t":
                q += 1
            if self.has(q, tag) and not _is_word(self.at(q + len(tag))):
                return q + len(tag)
            nxt = s.find("\n", p)
            if nxt < 0:
                break
            p = nxt + 1
        self.fail(i, 3, f"heredoc 没有结束：一直到最后都没有结尾的 {tag}")
        return self.n
