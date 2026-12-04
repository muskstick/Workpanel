"""
查代码的语法错误（同 C# CodeCheck.cs）：入口是 run(语言, 文字)。只读文字、不运行任何东西，也不连网。

- 在后台线程上调用（CodeView 会开一个线程）；查不了（出了意外、太慢、取消了）时返回结果里的 note 说明，不抛出来；
- 最多查 BUDGET 秒，超过就不查了（检查器每走一千来步看一眼）；嵌套太深时报“嵌套太深”，不会把程序撑垮；
- 结果：{"issues": [...], "note": ""}，一处错的样子见 issues.py。
"""
import re
import sys

from wp.code import check_generic, check_js, check_json, check_python, check_shell, check_xml, check_yaml, issues

MAX_LENGTH = 4 * 1024 * 1024        # 超过这么长的文字不检查（查一遍会太慢）
BUDGET = 6.0                        # 一次检查最多查这么多秒

# crontab 一行开头的时间：5 段（分 时 日 月 周），或者 @reboot、@daily 这样的一段
CRON_TIME = re.compile(r"^[ \t]*(?:@[A-Za-z]+|[\d*][^\s]*(?:[ \t]+\S+){4})(?=[ \t])")
# 时间后面的第一个词（系统 crontab 里是用户名）和它后面的词
CRON_USER = re.compile(r"[ \t]+([A-Za-z_][\w.-]*)[ \t]+(\S+)")
SHELL_WORDS = {"if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "select", "function",
               "time", "in", "coproc"}
SHELL_CLOSERS = {"then", "else", "elif", "fi", "do", "done", "esac", "in", "}", "]]", ";;"}
UNESCAPED_PERCENT = re.compile(r"(?<!\\)%")


def run(language, text, cancel=None, budget=BUDGET, event=None):
    """
    查一段文字。language：languages 里的一种（dict）；cancel：issues.Cancel（不给就按 budget 秒和 event 新建一个）。
    返回 {"issues": [...], "note": "..."}。
    """
    if not language or language.get("checker", "None") == "None":
        return issues.clean()
    text = text or ""
    if len(text) > MAX_LENGTH:
        return issues.skipped("文件太大，没有检查语法")
    if cancel is None:
        cancel = issues.Cancel(event, budget)
    # 手写的检查器是递归的：Python 默认只能套 1000 层，太浅（C# 版给检查线程开了 64MB 的栈）。
    # 3.11 起 Python 函数互相调用不占系统栈，放宽到 6000 层是安全的
    if sys.getrecursionlimit() < 6000:
        sys.setrecursionlimit(6000)
    # 开头的 BOM（可能不止一个）去掉再查，位置再挪回来
    bom = 0
    while bom < len(text) and text[bom] == "\ufeff":
        bom += 1
    try:
        if bom == 0:
            return _run_here(language, text, cancel)
        inner = _run_here(language, text[bom:], cancel)
        return {"issues": [issues.make(text, x["offset"] + bom, x["length"], x["message"], x["sure"]) for x in inner["issues"]],
                "note": inner["note"]}
    except InterruptedError:
        return issues.clean()
    except TimeoutError:
        return issues.skipped(f"这个文件查起来太慢（超过 {cancel.seconds or budget:.0f} 秒），这次没有检查语法")
    except RecursionError:
        return issues.skipped("嵌套太深，没有检查语法")
    except MemoryError:
        return issues.skipped("这个文件太大，没有检查语法")
    except Exception as ex:      # 检查器自己出了意外：不能让程序出错，说明一下就好
        return issues.skipped(f"这次没能检查语法（{type(ex).__name__}）")


def _run_here(language, text, cancel):
    kind = language["checker"]
    if kind == "Json":
        return check_json.check_file(text, False, cancel)
    if kind == "JsonComments":
        return check_json.check_file(text, True, cancel)
    if kind == "JsonLines":
        return check_json.check_lines(text, cancel)
    if kind == "Xml":
        return check_xml.check(text, cancel)
    if kind == "Yaml":
        return check_yaml.check(text, cancel)
    if kind == "JavaScript":
        return check_js.check(text, cancel)
    if kind == "Python":
        return issues.one(check_python.check(text, cancel))
    if kind == "Shell":
        return _shell(language, text, cancel)
    return check_generic.run(kind, text, cancel)


def looks_like_json(text, comments=True):
    """整段文字是不是一份合法的 JSON（comments = True 时允许注释和最后的逗号）。用来认没有扩展名的文件。"""
    if not text or not text.strip() or len(text) > MAX_LENGTH:
        return False
    try:
        issue, too_deep = check_json.scan(text, 0, len(text), comments)
        return issue is None and not too_deep
    except Exception:
        return False


# ───────────────────────── Shell 的几种变体 ─────────────────────────

def _shell(language, text, cancel):
    issue = check_shell.check(_shell_text(language, text), cancel)
    if issue is not None and language["id"] == "crontab":
        # 这一行里有没加 \ 的 %：cron 在那里就把命令截断了，多半就是出错的原因
        start = 0 if issue["offset"] <= 0 else text.rfind("\n", 0, min(issue["offset"], len(text))) + 1
        end = text.find("\n", start)
        if UNESCAPED_PERCENT.search(text[start:] if end < 0 else text[start:end]):
            issue = dict(issue, message=issue["message"] + "（crontab 里没加 \\ 的 % 会被当成换行，命令到那里就断了，要写成 \\%）")
    return issues.one(issue)


def _shell_text(language, text):
    """
    交给 Shell 检查之前，把不是 shell 语法的部分换成同样长的空白（位置不变）：
    Bats 的 @test "名字" { 换成 f() {；crontab 每行的时间、用户名、% 后面的输入换成空格，只留下命令。
    """
    if "@test" in text:
        text = _bats_tests(text)
    if language["id"] != "crontab":
        return text
    chars = list(text)
    start = 0
    n = len(text)
    while start < n:
        end = text.find("\n", start)
        if end < 0:
            end = n
        line = text[start:end]
        time = CRON_TIME.match(line)
        if time:
            command = time.end()
            # 时间后面跟着用户名（/etc/crontab、/etc/cron.d 的写法）时也去掉。
            # 第一个词是 if、for 这类，或者第二个词是 then、done、|、; 这类时，第一个词只能是命令，不去掉
            user = CRON_USER.match(line, command)
            if (user and user.group(1) not in SHELL_WORDS and user.group(2) not in SHELL_CLOSERS
                    and user.group(2)[0] not in "|&;)"):
                command = user.end(1)
            # 命令里第一个没有 \ 的 % 后面是给命令的输入（cron 自己处理，不交给 shell）
            percent = command
            while True:
                percent = line.find("%", percent)
                if percent > 0 and line[percent - 1] == "\\":
                    percent += 1
                    continue
                break
            stop = percent if percent > 0 else len(line)
            for k in range(len(line)):
                if (k < command or k >= stop) and line[k] != "\r":
                    chars[start + k] = " "
        start = end + 1
    return "".join(chars)


def _bats_tests(text):
    """Bats 测试文件里的 @test "名字" {：一行以“@test 空白”开头、以“空白 {”结尾时，把 @test 到 { 前面那段换成同样长的 f()。"""
    chars = None
    start = 0
    n = len(text)
    while start < n:
        end = text.find("\n", start)
        if end < 0:
            end = n
        i = start
        while i < end and text[i] in " \t":
            i += 1
        if i + 5 < end and text.startswith("@test", i) and text[i + 5] in " \t":
            last = end
            if last > i and text[last - 1] == "\r":
                last -= 1
            while last > i and text[last - 1] in " \t":
                last -= 1
            if last > i and text[last - 1] == "{":
                stop = last - 1
                while stop > i and text[stop - 1] in " \t":
                    stop -= 1
                if stop < last - 1 and stop >= i + 6:
                    if chars is None:
                        chars = list(text)
                    for k in range(i, stop):
                        chars[k] = "f()"[k - i] if k - i < 3 else " "
        start = end + 1
    return text if chars is None else "".join(chars)
