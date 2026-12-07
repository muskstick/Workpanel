using System.Xml;
using Acornima;
using YamlDotNet.Core;
using JsParser = Acornima.Parser;
using YamlParser = YamlDotNet.Core.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

/// <summary>按 JSON 标准逐个字符查（comments = true 时允许 // 和 /* */ 注释、允许最后一项后面的逗号，像 tsconfig.json 那样）。</summary>
sealed class JsonScan
{
    readonly string s;
    readonly int end;
    readonly bool comments;
    readonly bool oneLine;      // JSON Lines 里的一行
    int i;
    CodeIssue error;
    bool tooDeep;               // 嵌套太深，没有查完（不算错）

    JsonScan(string text, int start, int end, bool comments, bool oneLine)
    {
        s = text;
        i = start;
        this.end = end;
        this.comments = comments;
        this.oneLine = oneLine;
    }

    /// <summary>查 text 里 [start, end) 这一段，没错返回 null。空白（或者只有注释）也算没错。</summary>
    public static CodeIssue Check(string text, int start, int end, bool comments) => Check(text, start, end, comments, out _);

    /// <summary>同上；tooDeep：嵌套超过 1000 层，没有查完（这时返回的不是语法错误，不要报出来）。oneLine：查的是 JSON Lines 的一行。</summary>
    public static CodeIssue Check(string text, int start, int end, bool comments, out bool tooDeep, bool oneLine = false)
    {
        var scan = new JsonScan(text, start, end, comments, oneLine);
        scan.Top();
        tooDeep = scan.tooDeep;
        return scan.error;
    }

    bool Fail(int at, string message)
    {
        if (error == null)
        {
            var (offset, length) = CodeCheck.Mark(s, Math.Min(at, end));
            error = CodeIssue.At(s, offset, length, message, true);
        }
        return false;
    }

    void Top()
    {
        if (!Ws()) return;
        if (i >= end) return;
        var isObject = s[i] == '{';
        if (!Value(0)) return;
        var closer = i - 1;     // 最外层是 { } 时：它的 }
        if (!Ws()) return;
        if (i < end)
        {
            var c = s[i];
            // {"a": {"b": 1}}, "c": 2 } 这类：逗号后面还是“键: 值”，是前面多了一个 }，整个 JSON 提前结束了
            if (c == ',' && isObject && KeyAt(i + 1))
            {
                Fail(closer, "JSON 到这个 } 就已经结束了，后面的内容多出来了（是不是多了一个 }？）");
                return;
            }
            Fail(i, c is '}' or ']' ? $"多了一个 {c}" :
                c == ',' ? "最外层的值后面多了一个逗号" :
                "后面多出了内容：JSON 只能有一个最外层的值（是不是少了逗号，或者多了一个括号？）");
        }
    }

    /// <summary>k 往后（跳过空白）是不是 "键名": 这样的写法。</summary>
    bool KeyAt(int k)
    {
        while (k < end && s[k] is ' ' or '\t' or '\r' or '\n') k++;
        if (k >= end || s[k] != '"') return false;
        for (k++; k < end && s[k] != '"' && s[k] != '\n'; k++)
            if (s[k] == '\\') k++;
        for (k++; k < end && s[k] is ' ' or '\t'; k++) { }
        return k < end && s[k] == ':';
    }

    bool Unclosed(int openAt, char open, char close) => Fail(openAt, oneLine
        ? $"这一行结束时这个 {open} 还没有关上（JSON Lines 每个值必须写在一行里）"
        : $"这个 {open} 一直到最后都没有对应的 {close}");

    /// <summary>跳过空白和（允许时的）注释。注释没有结束时返回 false。</summary>
    bool Ws()
    {
        while (i < end)
        {
            var c = s[i];
            if (c is ' ' or '\t' or '\r' or '\n') { i++; continue; }
            if (c == '/' && i + 1 < end && (s[i + 1] == '/' || s[i + 1] == '*'))
            {
                if (!comments) return Fail(i, "JSON 里不能写注释（如果这个文件允许注释，在上面的“语言”里选“JSON（允许注释）”）");
                if (s[i + 1] == '/')
                {
                    while (i < end && s[i] != '\n') i++;
                    continue;
                }
                var close = s.IndexOf("*/", i + 2, end - i - 2, StringComparison.Ordinal);
                if (close < 0) return Fail(i, "注释没有结束：缺少 */");
                i = close + 2;
                continue;
            }
            break;
        }
        return true;
    }

    bool Value(int depth)
    {
        if (depth > 1000) { tooDeep = true; return Fail(i, "嵌套太深了（超过 1000 层）"); }
        if (i >= end) return Fail(end, "这里少了一个值");
        var c = s[i];
        switch (c)
        {
            case '{': return Container(depth, '{', '}');
            case '[': return Container(depth, '[', ']');
            case '"': return String();
            case '\'': return Fail(i, "JSON 的字符串要用双引号 \"，不能用单引号 '");
            case '-':
            case >= '0' and <= '9':
                return Number();
            case ']' or '}':
                return Fail(i, $"这里少了一个值（{c} 前面不能是空的，或者是多了一个逗号）");
            case ',':
                return Fail(i, "这里多了一个逗号（或者逗号前面少了一个值）");
        }
        if (char.IsLetter(c) || c == '_' || c == '$')
        {
            var start = i;
            while (i < end && (char.IsLetterOrDigit(s[i]) || s[i] == '_' || s[i] == '$')) i++;
            var word = s[start..i];
            if (word is "true" or "false" or "null") return true;
            i = start;
            if (word.Equals("true", StringComparison.OrdinalIgnoreCase) || word.Equals("false", StringComparison.OrdinalIgnoreCase)
                || word.Equals("null", StringComparison.OrdinalIgnoreCase))
                return Fail(start, $"要写成小写的 {word.ToLowerInvariant()}");
            if (word is "NaN" or "Infinity" or "undefined") return Fail(start, $"JSON 里没有 {word}");
            return Fail(start, $"“{Cut(word)}”要用双引号括起来（JSON 里的文字都是字符串）");
        }
        return Fail(i, $"这里不该是 {CodeCheck.Show(c)}，应该是一个值（字符串、数字、对象、数组、true、false 或 null）");
    }

    static string Cut(string word) => word.Length > 20 ? word[..20] + "…" : word;

    bool Container(int depth, char open, char close)
    {
        var openAt = i;
        var isObject = open == '{';
        i++;
        if (!Ws()) return false;
        if (i < end && s[i] == close) { i++; return true; }
        while (true)
        {
            if (!Ws()) return false;
            if (i >= end) return Unclosed(openAt, open, close);
            if (isObject)
            {
                var c = s[i];
                if (c != '"')
                {
                    if (c == '\'') return Fail(i, "键名要用双引号 \"，不能用单引号 '");
                    if (char.IsLetter(c) || c == '_' || c == '$') return Fail(i, "键名要用双引号括起来");
                    if (c == close) return Fail(i, $"这里少了键名（或者 {close} 前面多了一个逗号）");
                    return Fail(i, $"这里应该是用双引号括起来的键名，不该是 {CodeCheck.Show(c)}");
                }
                if (!String()) return false;
                if (!Ws()) return false;
                if (i >= end) return Unclosed(openAt, open, close);
                if (s[i] != ':') return Fail(i, "键名后面少了冒号 :");
                i++;
                if (!Ws()) return false;
            }
            if (!Value(depth + 1)) return false;
            var valueEnd = i;
            if (!Ws()) return false;
            if (i >= end) return Unclosed(openAt, open, close);
            var next = s[i];
            if (next == close) { i++; return true; }
            if (next == ',')
            {
                var comma = i;
                i++;
                if (!Ws()) return false;
                if (i < end && s[i] == close)
                {
                    if (comments) { i++; return true; }
                    return Fail(comma, "最后一项后面多了一个逗号（JSON 不允许）");
                }
                continue;
            }
            if (next is ']' or '}') return Fail(i, $"这里的 {next} 和第 {CodeCheck.LineColumn(s, openAt).line} 行的 {open} 对不上（应该是 {close}）");
            if (isObject && next == ':') return Fail(i, "多了一个冒号（或者前面少了逗号）");
            return Fail(valueEnd, $"这里少了逗号 ,（或者少了 {close}）");
        }
    }

    bool String()
    {
        var start = i;
        i++;
        while (true)
        {
            if (i >= end) return Fail(start, "字符串没有结束：缺少右边的双引号 \"");
            var c = s[i];
            if (c == '"') { i++; return true; }
            if (c == '\\')
            {
                if (i + 1 >= end) return Fail(start, "字符串没有结束：缺少右边的双引号 \"");
                var e = s[i + 1];
                if (e == 'u')
                {
                    for (var k = 2; k < 6; k++)
                        if (i + k >= end || !Uri.IsHexDigit(s[i + k])) return Fail(i, "\\u 后面要跟 4 位十六进制数字");
                    i += 6;
                    continue;
                }
                if ("\"\\/bfnrt".IndexOf(e) < 0)
                    return Fail(i, e is '\n' or '\r' ? "字符串里不能用 \\ 换行" : $"\\{e} 不是 JSON 认得的转义（要写反斜杠本身，请写 \\\\）");
                i += 2;
                continue;
            }
            if (c is '\n' or '\r') return Fail(start, "字符串没有结束：这一行里缺少右边的双引号（JSON 的字符串不能换行）");
            if (c < ' ') return Fail(i, $"字符串里不能直接放{CodeCheck.Show(c)}（Tab 要写成 \\t）");
            i++;
        }
    }

    bool Number()
    {
        var start = i;
        if (s[i] == '-') i++;
        if (i >= end || !char.IsAsciiDigit(s[i]))
        {
            if (i < end && s[i] == 'I') return Fail(start, "JSON 里没有 Infinity");
            return Fail(start, "负号后面要跟数字");
        }
        if (s[i] == '0')
        {
            i++;
            if (i < end && char.IsAsciiDigit(s[i])) return Fail(start, "数字不能用 0 开头（比如 07 要写成 7；要保留 0 请写成字符串 \"07\"）");
            if (i < end && (s[i] == 'x' || s[i] == 'X')) return Fail(start, "JSON 里不能写十六进制数");
        }
        else while (i < end && char.IsAsciiDigit(s[i])) i++;
        if (i < end && s[i] == '.')
        {
            i++;
            if (i >= end || !char.IsAsciiDigit(s[i])) return Fail(start, "小数点后面要有数字");
            while (i < end && char.IsAsciiDigit(s[i])) i++;
        }
        if (i < end && (s[i] == 'e' || s[i] == 'E'))
        {
            i++;
            if (i < end && (s[i] == '+' || s[i] == '-')) i++;
            if (i >= end || !char.IsAsciiDigit(s[i])) return Fail(start, "e 后面要有数字");
            while (i < end && char.IsAsciiDigit(s[i])) i++;
        }
        if (i < end && (char.IsLetterOrDigit(s[i]) || s[i] == '.' || s[i] == '_'))
            return Fail(start, "数字的写法不对");
        return true;
    }
}
