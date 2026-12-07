namespace Workpanel;

sealed partial class GenericCheck
{
    // ───────────────────────── 字符串 ─────────────────────────

    /// <summary>i 处是字符串（或字符、正则表达式）的话，返回它后面的位置；不是返回 i。</summary>
    int Literal(int i, ref bool regexOk)
    {
        var c = s[i];
        var prev = At(i - 1);
        switch (kind)
        {
            case CodeChecker.CLike:
                // R"(…)"、LR"(…)"、u8R"(…)"；CLR"…" 里的 R 是名字的一部分
                if (c == 'R' && At(i + 1) == '"' && (!IsWord(prev) || RawPrefix(i)))
                    return CppRaw(i);
                if (c == '"') return Quoted(i, '"', multiline: false);
                if (c == '\'') return DigitSeparator(i) ? i + 1 : Quoted(i, '\'', multiline: false, what: "字符");
                return i;
            case CodeChecker.CSharp:
                return CSharpLiteral(i);
            case CodeChecker.Java:
                if (Has(i, "\"\"\"")) return Until(i, 3, "\"\"\"", "文本块");
                if (c == '"') return Quoted(i, '"', multiline: false);
                if (c == '\'') return Quoted(i, '\'', multiline: false, what: "字符");
                return i;
            case CodeChecker.Go:
                if (c == '`') return UntilRaw(i, 1, "`", "原样字符串（`）");
                if (c == '"') return Quoted(i, '"', multiline: false);
                if (c == '\'') return Quoted(i, '\'', multiline: false, what: "字符");
                return i;
            case CodeChecker.Rust:
                return RustLiteral(i);
            case CodeChecker.TypeScript:
                if (c == '"' || c == '\'') return Quoted(i, c, multiline: false);
                if (c == '`') return Template(i);
                if (c == '/' && regexOk && At(i + 1) is not ('/' or '*')) return RegexLiteral(i);
                return i;
            case CodeChecker.Css:
            case CodeChecker.Scss:
                if (c == '"' || c == '\'') return Quoted(i, c, multiline: false);
                if ((c == 'u' || c == 'U') && HasIgnoreCase(i, "url(") && !IsWord(prev) && prev != '-') return Url(i);
                return i;
            case CodeChecker.Sql:
                return SqlLiteral(i);
            case CodeChecker.Php:
                return PhpLiteral(i);
            case CodeChecker.Lua:
                if (c == '"' || c == '\'') return LuaQuoted(i, c);
                if (c == '[')
                {
                    var level = LongBracket(i);
                    if (level >= 0) return LongClose(i, i + level + 2, level, "多行字符串");
                }
                return i;
        }
        return i;
    }

    bool RawPrefix(int i) =>
        At(i - 1) is 'u' or 'U' or 'L' && !IsWord(At(i - 2)) || At(i - 1) == '8' && At(i - 2) == 'u' && !IsWord(At(i - 3));

    /// <summary>普通的带引号字符串：\ 转义；multiline 为 false 时遇到换行就是没结束（行末的 \ 续行除外）。</summary>
    int Quoted(int i, char quote, bool multiline, string what = "字符串")
    {
        var k = i + 1;
        while (k < n)
        {
            var c = s[k];
            if (c == '\\') { k += At(k + 1) == '\r' && At(k + 2) == '\n' ? 3 : 2; continue; }
            if (c == quote)
            {
                if (multiline && kind != CodeChecker.Nginx) NoteString(i, k, what);
                return k + 1;
            }
            if (!multiline && (c == '\n' || c == '\r'))
            {
                Fail(i, 1, $"{what}没有结束：这一行里缺少右边的 {quote}");
                return n;
            }
            k++;
        }
        FailUnclosed(i, $"{what}没有结束：这个 {quote} 一直到最后都没有对应的 {quote}");
        return n;
    }

    /// <summary>记下第一个跨了行、里面有“; 换行”的字符串（anyNewline：名字的引号，跨行就算）。</summary>
    void NoteString(int open, int close, string what, bool anyNewline = false)
    {
        if (hintAt >= 0 || close <= open) return;
        var nl = s.IndexOf('\n', open, close - open);
        while (nl >= 0)
        {
            var k = nl - 1;
            while (k > open && s[k] is '\r' or ' ' or '\t') k--;
            if (anyNewline || s[k] == ';')
            {
                hintAt = open;
                hintEnd = close;
                hintWhat = what;
                return;
            }
            nl = nl + 1 < close ? s.IndexOf('\n', nl + 1, close - nl - 1) : -1;
        }
    }

    /// <summary>引号一直到最后都没配上：前面有可疑的跨行字符串的话，报在那个字符串上。</summary>
    void FailUnclosed(int at, string message)
    {
        if (hintAt >= 0 && hintAt < at)
            Fail(hintAt, 1, $"这个{hintWhat}可能少了右边的 {s[hintAt]}：它一直延续到了第 {LineOf(hintEnd)} 行");
        else
            Fail(at, 1, message);
    }

    /// <summary>从 i 开始、开头占 open 个字符，一直到 close（里面有 \ 转义）。</summary>
    int Until(int i, int open, string close, string what)
    {
        var k = i + open;
        while (k < n)
        {
            if (s[k] == '\\') { k += 2; continue; }
            if (Has(k, close)) return k + close.Length;
            k++;
        }
        Fail(i, open, $"{what}没有结束：一直到最后都没有对应的 {close}");
        return n;
    }

    /// <summary>同上，但里面没有转义（Go 的 `…`）。</summary>
    int UntilRaw(int i, int open, string close, string what)
    {
        var k = s.IndexOf(close, i + open, StringComparison.Ordinal);
        if (k < 0) { Fail(i, open, $"{what}没有结束：一直到最后都没有对应的 {close}"); return n; }
        return k + close.Length;
    }

    /// <summary>C++14 的数字分隔符：1'000'000、.123'456 里的 '（这个 ' 所在的词是数字开头的）。</summary>
    bool DigitSeparator(int i)
    {
        if (!char.IsAsciiHexDigit(At(i - 1)) || !char.IsAsciiHexDigit(At(i + 1))) return false;
        var k = i - 1;
        while (k > 0 && i - k < 64 && (IsWord(s[k - 1]) || s[k - 1] is '\'' or '.')) k--;
        return char.IsAsciiDigit(s[k]) || s[k] == '.' && char.IsAsciiDigit(At(k + 1));
    }

    int CppRaw(int i)
    {
        var open = s.IndexOf('(', i + 2);
        var nl = s.IndexOf('\n', i + 2);
        if (open < 0 || nl >= 0 && nl < open || open - (i + 2) > 16) return Quoted(i + 1, '"', multiline: false);
        var close = ")" + s[(i + 2)..open] + "\"";
        var k = s.IndexOf(close, open + 1, StringComparison.Ordinal);
        if (k < 0) { Fail(i, 2, $"原样字符串 R\"…\" 没有结束：一直到最后都没有对应的 {close}"); return n; }
        return k + close.Length;
    }

    int CSharpLiteral(int i)
    {
        CodeCheck.Deeper();
        var c = s[i];
        if (c == '\'') return Quoted(i, '\'', multiline: false, what: "字符");
        if (c != '"' && c != '$' && c != '@') return i;
        if (IsWord(At(i - 1)) && c != '"') return i;

        // 前缀：$、@、$$…
        var k = i;
        int dollars = 0;
        var verbatim = false;
        while (k < n && (s[k] == '$' || s[k] == '@'))
        {
            if (s[k] == '$') dollars++;
            else verbatim = true;
            k++;
        }
        if (At(k) != '"') return c == '"' ? Quoted(i, '"', multiline: false) : i;

        // 原样字符串字面量 """…"""（C# 11）：里面什么都不查。前面有 @ 的不是：@"""" 是只有一个引号的 @"…"
        var quotes = 0;
        while (At(k + quotes) == '"') quotes++;
        if (quotes >= 3 && !verbatim)
        {
            var close = new string('"', quotes);
            var at = k + quotes;
            while (true)
            {
                var found = s.IndexOf(close, at, StringComparison.Ordinal);
                if (found < 0) { Fail(i, k - i + quotes, $"原样字符串没有结束：一直到最后都没有对应的 {close}"); return n; }
                var end = found + quotes;
                while (At(end) == '"') end++;
                if (end - found == quotes) return end;
                at = end;
            }
        }

        var interpolated = dollars > 0;
        var p = k + 1;
        while (p < n)
        {
            Tick();
            var ch = s[p];
            if (verbatim)
            {
                if (ch == '"')
                {
                    if (At(p + 1) == '"') { p += 2; continue; }
                    return p + 1;
                }
            }
            else
            {
                if (ch == '\\') { p += 2; continue; }
                if (ch == '"') return p + 1;
                if (ch is '\n' or '\r') { Fail(i, 1, "字符串没有结束：这一行里缺少右边的 \""); return n; }
            }
            if (interpolated && ch == '{')
            {
                if (At(p + 1) == '{') { p += 2; continue; }
                var back = Code(p + 1, braceEnds: true, formatColon: true, verbatim: verbatim);
                if (Failed) return n;
                if (!closedByBrace) { Fail(p, 1, "字符串里的 { 没有对应的 }"); return n; }
                p = back;
                continue;
            }
            if (interpolated && ch == '}')
            {
                if (At(p + 1) == '}') { p += 2; continue; }
                Fail(p, 1, "插值字符串里单独的 } 要写成 }}");
                return n;
            }
            p++;
        }
        Fail(i, 1, "字符串没有结束：一直到最后都没有对应的 \"");
        return n;
    }

    int RustLiteral(int i)
    {
        var c = s[i];
        var prev = At(i - 1);
        // 原样字符串 r"…"、r#"…"#、br"…"、cr"…"
        if ((c == 'r' || (c == 'b' || c == 'c') && At(i + 1) == 'r') && !IsWord(prev))
        {
            var k = i + (c == 'r' ? 1 : 2);
            var hashes = 0;
            while (At(k) == '#') { hashes++; k++; }
            if (At(k) == '"')
            {
                var close = "\"" + new string('#', hashes);
                var found = s.IndexOf(close, k + 1, StringComparison.Ordinal);
                if (found < 0) { Fail(i, k - i + 1, $"原样字符串没有结束：一直到最后都没有对应的 {close}"); return n; }
                return found + close.Length;
            }
            return i;
        }
        if (c == 'b' && At(i + 1) == '"' && !IsWord(prev)) return Quoted(i + 1, '"', multiline: true);
        if (c == '"') return Quoted(i, '"', multiline: true);
        if (c == '\'')
        {
            // 字符 'a'、'\n'、'\u{1F600}'；不是的话就是生命周期 'a，只跳过这个引号
            if (At(i + 1) == '\\')
            {
                var close = i + 3 <= n ? s.IndexOf('\'', i + 3) : -1;
                if (close > 0 && close - i <= 12 && s.IndexOf('\n', i, close - i) < 0) return close + 1;
                Fail(i, 1, "字符没有结束：缺少右边的 '");
                return n;
            }
            if (At(i + 2) == '\'' && At(i + 1) != '\'') return i + 3;
            if (char.IsHighSurrogate(At(i + 1)) && At(i + 3) == '\'') return i + 4;
            return i + 1;
        }
        return i;
    }

    /// <summary>TypeScript 的模板字符串：`…${表达式}…`，可以跨行。</summary>
    int Template(int i)
    {
        CodeCheck.Deeper();
        var k = i + 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '`') return k + 1;
            if (c == '$' && At(k + 1) == '{')
            {
                var outer = templateHole;
                if (outer < 0) templateHole = k;
                var back = Code(k + 2, braceEnds: true, formatColon: false);
                templateHole = outer;
                if (Failed) return n;
                if (!closedByBrace) { Fail(k, 2, "模板字符串里的 ${ 没有对应的 }"); return n; }
                k = back;
                continue;
            }
            k++;
        }
        // `${b + c`：本来要结束模板的 ` 被当成了 ${ 里面一个新模板的开头，一直到最后。错在 ${ 少了 }
        if (templateHole >= 0) { Fail(templateHole, 2, "模板字符串里的 ${ 没有对应的 }"); return n; }
        Fail(i, 1, "模板字符串没有结束：这个 ` 一直到最后都没有对应的 `");
        return n;
    }

    /// <summary>正则表达式 /…/flags。在这一行里找不到结尾、或者里面的 ( ) 配不上，就当它是除号。</summary>
    int RegexLiteral(int i)
    {
        var k = i + 1;
        var inClass = false;
        var depth = 0;
        while (k < n)
        {
            var c = s[k];
            if (c is '\n' or '\r') return i;
            if (c == '\\') { k += 2; continue; }
            if (inClass)
            {
                if (c == ']') inClass = false;
            }
            else if (c == '[') inClass = true;
            else if (c == '(') depth++;
            else if (c == ')') { if (--depth < 0) return i; }
            else if (c == '/')
            {
                if (depth != 0) return i;
                k++;
                while (k < n && char.IsLetter(s[k])) k++;
                return k;
            }
            k++;
        }
        return i;
    }

    /// <summary>( 前面是 if / while / for / with：它的条件结束后的 / 是正则。</summary>
    bool KeywordBefore(int i)
    {
        var k = i - 1;
        while (k >= 0 && s[k] is ' ' or '\t' or '\r' or '\n') k--;
        var end = k + 1;
        while (k >= 0 && IsWord(s[k])) k--;
        if (k >= 0 && s[k] == '.') return false;
        return s.AsSpan(k + 1, end - k - 1) is "if" or "while" or "for" or "with";
    }

    /// <summary>i 前面隔着换行是一个 }（上一个块刚结束）。</summary>
    bool AfterBlockEnd(int i)
    {
        var k = i - 1;
        var newline = false;
        while (k >= 0 && char.IsWhiteSpace(s[k])) { if (s[k] == '\n') newline = true; k--; }
        return newline && k >= 0 && s[k] == '}';
    }

    /// <summary>CSS 的 url(…)：不带引号时里面可以有 // 之类，原样跳到配对的 )（里面可以套括号、引号、\ 转义）。</summary>
    int Url(int i)
    {
        var k = i + 4;
        while (k < n && s[k] is ' ' or '\t') k++;
        if (At(k) is '"' or '\'') return i;        // 带引号的：照常按字符串和括号查
        var depth = 1;
        while (k < n)
        {
            var c = s[k];
            if (c is '\n' or '\r') return i;
            if (c == '\\') { k += 2; continue; }
            if (c is '"' or '\'')
            {
                var close = QuoteEndOnLine(k);
                if (close < 0) return i;
                k = close;
                continue;
            }
            if (c == '(') depth++;
            else if (c == ')' && --depth == 0) return k + 1;
            k++;
        }
        return i;
    }
}
