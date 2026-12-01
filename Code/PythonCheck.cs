namespace Workpanel;

/// <summary>
/// Python 的检查：括号、字符串（包括三引号和 f-string）、缩进（和 Python 自己一样按 Tab=8 / Tab=1 两种算法比，混用就报错）、
/// def / if / for 这些行末尾的冒号。不是真正的 Python 解析器，只报第一处错。
/// </summary>
sealed class PythonCheck : TextCheck
{
    readonly Brackets br;

    // 缩进栈：每一层的（Tab 当 8 格的宽度, Tab 当 1 格的宽度）
    readonly List<(int col, int alt)> indents = new() { (0, 0) };
    bool expectIndent;      // 上一个逻辑行以 : 结尾（要开始一个新的代码块）
    int expectAt;           // 那个冒号在哪
    int lineStart;          // 当前逻辑行从哪开始（用来查冒号）
    bool atLineStart = true;
    int prevStart = -1, prevLast = -1;      // 上一个有代码的逻辑行：从哪开始、最后一个有意义的字符在哪
    // 当前逻辑行里每个字符串：引号的位置 → 字符串后面的位置。找冒号时直接跳过，
    // 不再自己重扫（重扫不懂 f-string 里套的同样引号，也容易被 \r\n 绊倒）
    readonly Dictionary<int, int> stringEnds = new();

    static readonly HashSet<string> BlockWords = new() { "def", "class", "if", "elif", "else", "for", "while", "try", "except", "finally", "with", "async" };

    PythonCheck(string text, CancellationToken cancel) : base(text, cancel)
    {
        br = new Brackets(text, "([{");
    }

    public static CodeIssue Check(string text, CancellationToken cancel)
    {
        var check = new PythonCheck(text, cancel);
        check.Go();
        return check.error;
    }

    static bool IsName(char c) => char.IsLetterOrDigit(c) || c == '_';

    void Go()
    {
        var i = 0;
        while (i < n && error == null)
        {
            Tick();
            if (atLineStart && br.Depth == 0)
            {
                i = LineBegin(i);
                if (error != null || i >= n) break;
                continue;
            }
            var c = s[i];
            if (c == '#') { i = LineEnd(i); continue; }
            if (c == '\\')
            {
                if (At(i + 1) == '\n' || At(i + 1) == '\r' && At(i + 2) == '\n')
                {
                    i += At(i + 1) == '\n' ? 2 : 3;         // 续行：下一行还是这个逻辑行
                    continue;
                }
                if (At(i + 1) == '\r' || i + 1 >= n) { i++; continue; }        // 只有 \r 的换行、文件末尾：不管
                // 字符串、注释外面的反斜杠只能是行尾的续行符；后面跟了空格（编辑器里看不出来）是最常见的写法错误
                var k = i + 1;
                while (k < n && s[k] is ' ' or '\t' or '\f') k++;
                Fail(i, 1, k > i + 1 && (k >= n || s[k] is '\n' or '\r')
                    ? "行尾的 \\ 后面多了空格：续行用的 \\ 必须是这一行的最后一个字符"
                    : "反斜杠 \\ 只能放在行尾，表示下一行接着写；这里它后面还有别的内容");
                return;
            }
            if (c == '\n')
            {
                // 括号里的换行不结束这个逻辑行，下一行也不算新的一行（不看缩进）
                if (br.Depth == 0) EndLogicalLine(i);
                i++;
                atLineStart = br.Depth == 0;
                continue;
            }
            if (c is '"' or '\'')
            {
                i = stringEnds[i] = String(i, i);
                continue;
            }
            if (IsName(c))
            {
                var start = i;
                while (i < n && IsName(s[i])) i++;
                // 字符串前缀：r"…"、b'…'、f"…"、rb"…"、Rb'…' 等
                if (i < n && s[i] is '"' or '\'' && i - start <= 2 && IsPrefix(s[start..i])) { i = stringEnds[i] = String(i, start); continue; }
                continue;
            }
            if (c is '(' or '[' or '{') { br.Open(c, i); i++; continue; }
            if (c is ')' or ']' or '}')
            {
                // 多出来的右括号就报在它自己身上（和 Python 一样）。不用 Brackets 按缩进猜的那一套：
                // PEP 8 允许右括号和里面的内容对齐，按缩进猜会把一个正确的右括号当成多余的
                if (br.Depth == 0) { Fail(i, 1, $"多了一个 {c}：前面没有和它配对的 {Brackets.OpenerOf(c)}"); return; }
                if (!br.Close(c, i)) { error = br.Error; return; }
                i++;
                continue;
            }
            i++;
        }
        if (error != null) return;
        if (br.Depth == 0) EndLogicalLine(n);
        if (error != null) return;
        var end = br.AtEnd();
        if (end != null) { error = end; return; }
        if (expectIndent) Fail(expectAt, 1, "这一行以冒号结尾，但下面没有缩进的代码块（是不是忘了写内容？可以先写 pass）");
    }

    static bool IsPrefix(string p)
    {
        p = p.ToLowerInvariant();
        return p is "r" or "u" or "b" or "f" or "br" or "rb" or "fr" or "rf" or "t" or "tr" or "rt";
    }

    int LineEnd(int i)
    {
        var k = s.IndexOf('\n', i);
        return k < 0 ? n : k;
    }

    /// <summary>一行的开头（不在括号里）：算缩进。空行、只有注释的行不算。</summary>
    int LineBegin(int i)
    {
        atLineStart = false;
        int col = 0, alt = 0, k = i;
        while (k < n)
        {
            var c = s[k];
            if (c == ' ') { col++; alt++; }
            else if (c == '\t') { col = (col / 8 + 1) * 8; alt++; }
            else if (c == '\f') { col = alt = 0; }
            else break;
            k++;
        }
        if (k >= n) return n;
        var first = s[k];
        if (first is '\n' or '#' || first == '\r' && At(k + 1) == '\n') { atLineStart = first != '#'; return first == '#' ? k : k + (first == '\r' ? 2 : 1); }
        if (first == '\\' && (At(k + 1) == '\n' || At(k + 1) == '\r')) return k;

        var (topCol, topAlt) = indents[^1];
        if (col > topCol)
        {
            if (alt <= topAlt) { Fail(k, 1, "缩进里 Tab 和空格混着用，Python 会报 TabError（建议全部用空格）"); return n; }
            if (!expectIndent)
            {
                if (!SoftHeaderWithoutColon()) Fail(k, 1, "这一行多缩进了（上一行不是以冒号结尾，这里不该开始新的代码块）");
                return n;
            }
            indents.Add((col, alt));
            expectIndent = false;
        }
        else
        {
            if (expectIndent) { Fail(expectAt, 1, "这一行以冒号结尾，但下一行没有缩进（下面的代码要往里缩进一层）"); return n; }
            while (col < indents[^1].col) indents.RemoveAt(indents.Count - 1);
            if (col != indents[^1].col) { Fail(k, 1, "这一行的缩进和上面任何一层都对不上（往回缩的时候要缩到和某一层一样）"); return n; }
            if (alt != indents[^1].alt) { Fail(k, 1, "缩进里 Tab 和空格混着用，Python 会报 TabError（建议全部用空格）"); return n; }
        }
        if (stringEnds.Count > 0) stringEnds.Clear();
        lineStart = k;
        return k;
    }

    /// <summary>
    /// 上一行以 match / case 开头、没有冒号，这一行又多缩进了：多半是那一行忘了冒号（和 Python 报的一样）。
    /// match / case 也能当变量名，所以平时不查它们的冒号，只在这里（反正已经有错了）换一个更准的说法。
    /// </summary>
    bool SoftHeaderWithoutColon()
    {
        if (prevStart < 0 || s[prevLast] == ':') return false;
        var (word, wordEnd) = FirstWord(prevStart, prevLast + 1);
        if (word is not ("match" or "case") || wordEnd > prevLast || s[wordEnd] is not (' ' or '\t')) return false;
        var k = wordEnd;
        while (s[k] is ' ' or '\t') k++;
        // match x、case "a"、case [a, b]、case -1 这样：后面紧跟的是要匹配的东西，不是 = . , 这类（那是变量名）
        if (!(IsName(s[k]) || s[k] is '"' or '\'' or '(' or '[' or '{' or '-' or '*')) return false;
        if (HasColonAtTop(prevStart, prevLast + 1)) return false;
        Fail(prevLast, 1, $"{word} 这一行末尾少了冒号 :");
        return true;
    }

    /// <summary>一个逻辑行结束了：def / if / for … 开头的行，末尾要有冒号。以冒号结尾的，下一行要缩进。</summary>
    void EndLogicalLine(int end)
    {
        if (lineStart >= end) return;
        var from = lineStart;
        lineStart = end;
        var last = LastSignificant(from, end);
        if (last < 0) return;           // 空行、只有注释的行（lineStart 也要往前挪，不然一长串注释行会被一遍遍重扫）
        var (word, wordEnd) = FirstWord(from, end);
        prevStart = from;
        prevLast = last;
        if (word is "else" or "try" or "finally")
        {
            // 这几个词后面只能直接跟冒号：else if x: 是从别的语言带过来的写法
            var after = NextSignificant(wordEnd, end);
            if (At(after) != ':' && (s[last] == ':' || HasColonAtTop(from, end)))
            {
                Fail(after, 1, word == "else" ? "else 后面要直接跟冒号；还要再判断条件的话请写 elif" : $"{word} 后面要直接跟冒号 :");
                return;
            }
        }
        if (word is "if" or "elif" or "while")
        {
            var equals = BareEquals(from, end);
            if (equals >= 0) { Fail(equals, 1, $"{word} 后面判断相等要用 ==（一个 = 是赋值）"); return; }
        }
        if (s[last] == ':')
        {
            expectIndent = true;
            expectAt = last;
            return;
        }
        if (BlockWords.Contains(word) && !IsAssignmentOrCall(wordEnd, end))
        {
            var real = word;
            if (word == "async")
            {
                var (next, _) = FirstWord(wordEnd, end);
                if (next is not ("def" or "for" or "with")) return;
                real = next;
            }
            if (!HasColonAtTop(from, end))
                Fail(last, 1, $"{real} 这一行末尾少了冒号 :");
        }
    }

    /// <summary>from 之后第一个不是空白、不是续行符的位置（到 to 为止）。</summary>
    int NextSignificant(int from, int to)
    {
        var k = from;
        while (k < to)
        {
            if (s[k] is ' ' or '\t' or '\f' or '\r' or '\n') k++;
            else if (s[k] == '\\' && At(k + 1) is '\n' or '\r') k += 2;
            else break;
        }
        return k;
    }

    /// <summary>if / elif / while 的条件里（冒号前、括号外、字符串外）单独的 =，不算 == != <= >= := += 这些。有 lambda 的不查（它的默认值可以写 =）。</summary>
    int BareEquals(int from, int to)
    {
        var depth = 0;
        var k = from;
        while (k < to)
        {
            var c = s[k];
            if (c == '#') { k = LineEnd(k); continue; }
            if (c is '"' or '\'') { k = SkipString(k); continue; }
            if (IsName(c))
            {
                var start = k;
                while (k < to && IsName(s[k])) k++;
                if (k - start == 6 && string.CompareOrdinal(s, start, "lambda", 0, 6) == 0) return -1;
                continue;
            }
            if (c is '(' or '[' or '{') depth++;
            else if (c is ')' or ']' or '}') depth--;
            else if (depth == 0)
            {
                if (c == ':' && At(k + 1) != '=') return -1;        // 到了这一行的冒号：后面是代码块的内容，不再查
                if (c == '=' && At(k + 1) != '=' && "=!<>:+-*/%&|^@".IndexOf(At(k - 1)) < 0) return k;
            }
            k++;
        }
        return -1;
    }

    /// <summary>第一个词（关键字）和它后面的位置。</summary>
    (string word, int end) FirstWord(int from, int to)
    {
        var k = from;
        while (k < to && s[k] is ' ' or '\t') k++;
        var start = k;
        while (k < to && IsName(s[k])) k++;
        return (s[start..k], k);
    }

    /// <summary>if、else 之类其实是变量名的情况：else = 1、print(if) 不会出现，但 match / type 这类软关键字会，这里只防等号赋值。</summary>
    bool IsAssignmentOrCall(int after, int end)
    {
        var k = after;
        while (k < end && s[k] is ' ' or '\t') k++;
        return k < end && (s[k] == '=' && At(k + 1) != '=' || s[k] == '.' || s[k] == ')' || s[k] == ',');
    }

    /// <summary>最后一个不是空白、不是注释的字符。</summary>
    int LastSignificant(int from, int to)
    {
        var last = -1;
        var k = from;
        while (k < to)
        {
            var c = s[k];
            if (c == '#') { k = LineEnd(k); continue; }
            if (c is '"' or '\'') { var e = SkipString(k); last = e - 1; k = e; continue; }
            if (c == '\\' && At(k + 1) is '\n' or '\r') { k += 2; continue; }
            if (!char.IsWhiteSpace(c)) last = k;
            k++;
        }
        return last;
    }

    /// <summary>在括号外面（第 0 层）有没有冒号（不算 := 和 lambda 后面那种在括号里的）。</summary>
    bool HasColonAtTop(int from, int to)
    {
        var depth = 0;
        var k = from;
        while (k < to)
        {
            var c = s[k];
            if (c == '#') { k = LineEnd(k); continue; }
            if (c is '"' or '\'') { k = SkipString(k); continue; }
            if (c is '(' or '[' or '{') depth++;
            else if (c is ')' or ']' or '}') depth--;
            else if (c == ':' && depth == 0 && At(k + 1) != '=') return true;
            k++;
        }
        return false;
    }

    /// <summary>只为找位置用：跳过一个已经查过的字符串（这里不再报错）。</summary>
    int SkipString(int i)
    {
        if (stringEnds.TryGetValue(i, out var end)) return end;
        var q = s[i];
        var triple = At(i + 1) == q && At(i + 2) == q;
        var k = i + (triple ? 3 : 1);
        while (k < n)
        {
            if (s[k] == '\\') { k += At(k + 1) == '\r' && At(k + 2) == '\n' ? 3 : 2; continue; }
            if (s[k] == q && (!triple || At(k + 1) == q && At(k + 2) == q)) return k + (triple ? 3 : 1);
            if (!triple && s[k] == '\n') return k;
            k++;
        }
        return n;
    }

    /// <summary>
    /// 一个字符串。quote 是引号的位置，start 是前缀（r、f…）开头的位置。f-string 里的 {…} 是代码，里面可以再有字符串（Python 3.12 起连同样的引号也可以）。
    /// </summary>
    int String(int quote, int start)
    {
        CodeCheck.Deeper();
        var prefix = s[start..quote].ToLowerInvariant();
        var formatted = prefix.Contains('f') || prefix.Contains('t');
        var raw = prefix.Contains('r');
        var q = s[quote];
        var triple = At(quote + 1) == q && At(quote + 2) == q;
        var k = quote + (triple ? 3 : 1);
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\')
            {
                var next = At(k + 1);
                if (formatted && next is '{' or '}') { k++; continue; }            // f"\{x}"、fr"\{{"：反斜杠不管后面的括号
                if (formatted && !raw && next == 'N' && At(k + 2) == '{')           // f"\N{EM DASH}" 是转义，不是 {表达式}
                {
                    var close = s.IndexOf('}', k + 3);
                    if (close > 0 && s.IndexOf('\n', k, close - k) < 0) { k = close + 1; continue; }
                }
                k += next == '\r' && At(k + 2) == '\n' ? 3 : 2;
                continue;
            }
            if (c == q)
            {
                if (!triple) return k + 1;
                if (At(k + 1) == q && At(k + 2) == q) return k + 3;
                k++;
                continue;
            }
            if (!triple && (c == '\n' || c == '\r' && At(k + 1) == '\n'))
            {
                Fail(start, quote - start + 1, $"字符串没有结束：这一行里缺少右边的 {q}（要跨行请用三引号 {q}{q}{q}）");
                return n;
            }
            if (formatted && c == '{')
            {
                if (At(k + 1) == '{') { k += 2; continue; }
                k = Replacement(k, q, triple);
                if (error != null) return n;
                continue;
            }
            if (formatted && c == '}')
            {
                // {表达式} 的 } 已经在 Replacement 里吃掉了；剩下的 } 只能是 }}
                if (At(k + 1) == '}') { k += 2; continue; }
                Fail(k, 1, "f-string 里多了一个 }（要写一个普通的 } 请写成 }}）");
                return n;
            }
            k++;
        }
        Fail(start, quote - start + (triple ? 3 : 1),
            triple ? $"三引号字符串没有结束：这个 {q}{q}{q} 一直到最后都没有对应的 {q}{q}{q}" : $"字符串没有结束：缺少右边的 {q}");
        return n;
    }

    /// <summary>
    /// f-string 里的 {表达式!r:格式}。返回 } 后面的位置。q、triple：外面那个 f-string 的引号。
    /// 3.12 起表达式部分就像在括号里：不管是不是三引号，都可以换行、写注释；只有单引号 f-string 的格式部分不能换行。
    /// </summary>
    int Replacement(int open, char q, bool triple)
    {
        CodeCheck.Deeper();
        var opened = new List<int>();       // 表达式里还没关上的括号在哪
        var k = open + 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '#') { k = LineEnd(k); continue; }       // 注释，一直到行尾
            if (c is '"' or '\'') { k = Nested(k, StartOfPrefix(k)); if (error != null) return n; continue; }
            if (IsName(c))
            {
                var start = k;
                while (k < n && IsName(s[k])) k++;
                if (k < n && s[k] is '"' or '\'' && k - start <= 2 && IsPrefix(s[start..k])) { k = Nested(k, start); if (error != null) return n; }
                continue;
            }
            if (c is '(' or '[' or '{') opened.Add(k);
            else if (c is ')' or ']' or '}')
            {
                if (opened.Count == 0)
                {
                    if (c == '}') return k + 1;
                    Fail(k, 1, $"f-string 里多了一个 {c}：前面没有和它配对的 {Brackets.OpenerOf(c)}");
                    return n;
                }
                var at = opened[^1];
                if (Brackets.CloserOf(s[at]) != c)
                {
                    Fail(k, 1, $"这里的 {c} 和第 {CodeCheck.LineColumn(s, at).line} 行的 {s[at]} 对不上：那个 {s[at]} 还没关上（是不是少了 {Brackets.CloserOf(s[at])}？）");
                    return n;
                }
                opened.RemoveAt(opened.Count - 1);
            }
            else if (c == ':' && opened.Count == 0)
            {
                // 格式说明：一直到 }，里面还可以有 {嵌套}。括号外的冒号一定是它（:= 在 f-string 里要加括号，f"{x:=^10}" 是格式）
                k++;
                while (k < n && s[k] != '}')
                {
                    if (s[k] == '{') { k = Replacement(k, q, triple); if (error != null) return n; continue; }
                    if (s[k] == '\n' && !triple) break;
                    k++;
                }
                if (At(k) == '}') return k + 1;
                break;
            }
            k++;
        }
        Fail(open, 1, "f-string 里的 { 没有对应的 }（要写一个普通的 { 请写成 {{）");
        return n;

        // 表达式里的字符串。单引号 f-string 最常见的错是少写了 }（或者 )）：这时 f-string 自己的右引号
        // 会被当成表达式里一个新字符串的开头，一直到行尾都没结束。这种情况报缺的那个括号，不说“字符串没有结束”。
        int Nested(int quote, int start)
        {
            var end = String(quote, start);
            if (error == null || triple || s[quote] != q || error.Offset != start || At(quote + 1) == q && At(quote + 2) == q) return end;
            error = null;
            if (opened.Count > 0)
            {
                var at = opened[^1];
                Fail(at, 1, $"f-string 里的这个 {s[at]} 没有对应的 {Brackets.CloserOf(s[at])}");
            }
            else Fail(open, 1, "f-string 里的 { 没有对应的 }（要写一个普通的 { 请写成 {{）");
            return n;
        }
    }

    int StartOfPrefix(int quote)
    {
        var k = quote;
        while (k > 0 && char.IsLetter(s[k - 1]) && quote - k < 2) k--;
        return k < quote && IsPrefix(s[k..quote]) && (k == 0 || !IsName(s[k - 1])) ? k : quote;
    }
}
