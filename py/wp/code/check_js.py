"""
JavaScript 的检查。C# 版用的是真正的 JavaScript 解析器（Acornima）；Python 这边没有，所以按括号、引号、模板字符串、正则、注释推断
（和 TypeScript 用同一套，见 check_generic），查到的只说“可能有错”。
- 开头的 #!/usr/bin/env node 那一行不查；
- 看起来里面有 JSX（<标签> 写在代码里）：查出错时不报，说明不检查（JSX 里的文字常有单个的引号）。
"""
import re

from wp.code import check_generic, issues

JSX_LIKE = re.compile(r"(?:return|=>|[=(,:?&|])\s*<\s*(?:[A-Za-z][\w.:-]*|>)")


def max_depth(text):
    depth = best = 0
    for c in text:
        if c in "([{":
            depth += 1
            if depth > best:
                best = depth
        elif c in ")]}":
            depth = max(0, depth - 1)
    return best


def check(text, cancel=None):
    if not text.strip():
        return issues.clean()
    if max_depth(text) > 1500:
        return issues.skipped("嵌套太深，没有检查语法")
    source = text
    if text.startswith("#!"):
        end = text.find("\n")
        end = len(text) if end < 0 else end
        source = " " * end + text[end:]        # 同样长的空格：位置不变
    result = check_generic.run("TypeScript", source, cancel)
    if result["issues"]:
        if JSX_LIKE.search(text):
            return issues.skipped("看起来里面有 JSX（<标签> 写在代码里），这里不检查语法")
        result = {"issues": [issues.make(text, x["offset"], x["length"], x["message"], False) for x in result["issues"]],
                  "note": result["note"]}
    return result
