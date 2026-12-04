"""
查出来的一处语法错误、一次检查的结果，以及各个手写检查器共用的部分（同 C# CodeIssue.cs、TextCheck.cs 和 CodeCheck 里算位置的几个函数）。

一处错是普通 dict（不用自己的类：代码重新载入后也能照常用）：
    {"offset": 在整段文字里的位置（标红用）, "length": 标红的长度,
     "line": 第几行（从 1 数）, "column": 第几列（从 1 数）, "message": 说明,
     "sure": 是不是一定有错（真正的解析器查出来的为 True；按括号、引号、缩进推断的为 False）}
一次检查的结果：{"issues": [一处错, ...], "note": 没有检查（或者只查了一部分）的原因，给人看；空 = 照常查完了}

取消和超时用 Python 自带的异常：取消了抛 InterruptedError，查得太久抛 TimeoutError（见 Cancel）。
"""
import time

MAX_MESSAGE = 300       # 消息最长这么多字（有的消息里带着文件里的名字，可能很长）


# ───────────────────────── 一处错、结果 ─────────────────────────

def make(text, offset, length, message, sure):
    """在 text 的 offset 处、长 length 的一处错（同 C# CodeIssue.At：位置先收拾到文字范围里）。"""
    n = len(text)
    offset = max(0, min(int(offset), n))
    length = max(0, min(int(length), n - offset))
    line, column = line_column(text, offset)
    message = message or ""
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE] + "…"
    return {"offset": offset, "length": length, "line": line, "column": column, "message": message, "sure": bool(sure)}


def where(issue) -> str:
    return f"第 {issue['line']} 行，第 {issue['column']} 列"


def describe(issue) -> str:
    """“第 3 行，第 5 列：说明”。"""
    return f"{where(issue)}：{issue['message']}"


def clean():
    return {"issues": [], "note": ""}


def skipped(why):
    return {"issues": [], "note": why}


def one(issue):
    return {"issues": [issue], "note": ""} if issue else clean()


# ───────────────────────── 位置 ─────────────────────────
# 换行：\n、\r\n，还有单独的 \r（老式 Mac 的写法；编辑框和 XML 解析器都把它当换行）

def line_column(text, offset):
    """offset 在第几行、第几列（都从 1 数）。"""
    offset = max(0, min(offset, len(text)))
    newlines = text.count("\n", 0, offset)
    start = text.rfind("\n", 0, offset) + 1
    if "\r" in text:
        crs = text.count("\r", 0, offset)
        if crs:
            pairs = text.count("\r\n", 0, min(len(text), offset + 1))
            lone = crs - pairs
            newlines += lone
            if lone:
                k = offset
                while True:
                    r = text.rfind("\r", 0, k)
                    if r < start - 1 or r < 0:
                        break
                    if r + 1 >= len(text) or text[r + 1] != "\n":
                        start = max(start, r + 1)
                        break
                    k = r
    return newlines + 1, offset - start + 1


def offset_of(text, line, column):
    """第 line 行（从 1 数）第 column 列（从 1 数）在文字里的位置。"""
    offset = 0
    n = len(text)
    for _ in range(1, int(line)):
        if offset >= n:
            break
        a = text.find("\n", offset)
        b = text.find("\r", offset)
        nxt = a if b < 0 else b if a < 0 else min(a, b)
        if nxt < 0:
            return n
        offset = nxt + 2 if text[nxt] == "\r" and nxt + 1 < n and text[nxt + 1] == "\n" else nxt + 1
    a = text.find("\n", offset)
    b = text.find("\r", offset)
    end = a if b < 0 else b if a < 0 else min(a, b)
    if end < 0:
        end = n
    return max(offset, min(offset + max(0, int(column) - 1), end))


def mark(text, offset):
    """标红的位置和长度：一个字符；在行尾或文件末尾时标前面那个字符，免得什么都看不见。"""
    offset = max(0, min(offset, len(text)))
    if offset < len(text) and text[offset] not in "\r\n":
        return offset, 1
    back = offset
    while back > 0 and text[back - 1].isspace():
        back -= 1
    return (back - 1, 1) if back > 0 else (offset, 0)


def show(c):
    """给人看的一个字符：Tab、换行、空格、控制字符写成文字，别的加上引号。"""
    if c == "\t":
        return "Tab"
    if c in "\r\n":
        return "换行"
    if c == " ":
        return "空格"
    if c and (ord(c) < 32 or 0x7F <= ord(c) < 0xA0):
        return f"控制字符 U+{ord(c):04X}"
    return f"“{c}”"


def first_on_line(s, at):
    """at 前面、同一行里只有空格和 Tab。"""
    k = at - 1
    while k >= 0 and s[k] != "\n":
        if s[k] != " " and s[k] != "\t":
            return False
        k -= 1
    return True


def cut(word, size=30):
    return word[:size] + "…" if len(word) > size else word


# ───────────────────────── 取消、超时 ─────────────────────────

class Cancel:
    """
    一次检查的“该停了没有”：event（threading.Event，可以不给）被设置了就是取消了；过了 seconds 秒就是太慢了。
    检查器隔一千来步调一次 check()。
    """

    def __init__(self, event=None, seconds=None):
        self.event = event
        self.seconds = seconds
        self.deadline = None if seconds is None else time.monotonic() + seconds

    def check(self):
        if self.event is not None and self.event.is_set():
            raise InterruptedError("检查被取消了")
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise TimeoutError("检查太慢")


# ───────────────────────── 手写检查器共用的部分 ─────────────────────────

class TextCheck:
    """
    手写的语法检查（Python、Shell、C 一类……）共用的部分：要查的文字、记第一处错、取字符、算行号、隔一会儿看看要不要停。
    它们都是按括号、引号、缩进推断的：查到的算“可能有错”，只记第一处。
    """

    def __init__(self, text, cancel=None):
        self.s = text
        self.n = len(text)          # 查到哪里为止：一般是文字的长度（查 PostgreSQL 的函数体时临时改成函数体的结尾）
        self.cancel = cancel
        self.error = None
        self._steps = 0

    @property
    def failed(self):
        return self.error is not None

    def fail(self, at, length, message):
        if self.error is None:
            self.error = make(self.s, at, max(1, length), message, False)

    def at(self, i):
        return self.s[i] if 0 <= i < self.n else "\0"

    def line_of(self, at):
        return line_column(self.s, at)[0]

    def tick(self):
        """每走一步调一次：隔一千来步看看该不该停了（文字又改了、查得太久）。"""
        self._steps += 1
        if (self._steps & 0x3FF) == 0 and self.cancel is not None:
            self.cancel.check()

    def first_on_line(self, at):
        return first_on_line(self.s, at)
