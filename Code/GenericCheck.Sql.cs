using System.Text.RegularExpressions;

namespace Workpanel;

sealed partial class GenericCheck
{
    // ───────────────────────── SQL ─────────────────────────

    int SqlLiteral(int i)
    {
        var c = s[i];
        var prev = At(i - 1);
        if (c == '\'')
        {
            // MySQL 里 \ 是转义；标准 SQL（PostgreSQL、SQLite）里 \ 是普通字符，只有 E'…' 里才是转义
            var escapes = mysql || prev is 'E' or 'e' && !IsWord(At(i - 2));
            var k = i + 1;
            while (k < n)
            {
                if (escapes && s[k] == '\\') { k += 2; continue; }
                if (s[k] == '\'')
                {
                    if (At(k + 1) == '\'') { k += 2; continue; }
                    NoteString(i, k, "字符串");
                    return k + 1;
                }
                k++;
            }
            FailUnclosed(i, $"字符串没有结束：这个 ' 一直到{Tail}都没有对应的 '");
            return n;
        }
        if (c == '"' && mysql)
        {
            // MySQL："…" 是字符串，\ 转义，"" 是一个引号
            var k = i + 1;
            while (k < n)
            {
                if (s[k] == '\\') { k += 2; continue; }
                if (s[k] == '"')
                {
                    if (At(k + 1) == '"') { k += 2; continue; }
                    NoteString(i, k, "字符串");
                    return k + 1;
                }
                k++;
            }
            FailUnclosed(i, "字符串没有结束：这个 \" 一直到最后都没有对应的 \"");
            return n;
        }
        if (c == '"' || c == '`')
        {
            // 带引号的名字："…"、`…`，两个引号连写是一个引号
            var k = i + 1;
            while (k < n)
            {
                if (s[k] == c)
                {
                    if (At(k + 1) == c) { k += 2; continue; }
                    NoteString(i, k, "名字", anyNewline: true);
                    return k + 1;
                }
                k++;
            }
            FailUnclosed(i, $"名字的引号没有结束：这个 {c} 一直到最后都没有对应的 {c}");
            return n;
        }
        if (c == '[' && tsql)
        {
            // SQL Server 的 [名字]，]] 是一个 ]
            var k = i + 1;
            while (k < n)
            {
                if (s[k] == ']')
                {
                    if (At(k + 1) == ']') { k += 2; continue; }
                    return k + 1;
                }
                k++;
            }
            Fail(i, 1, "名字的括号没有结束：这个 [ 一直到最后都没有对应的 ]");
            return n;
        }
        if (c is 'q' or 'Q' && At(i + 1) == '\'' && (!IsWord(prev) || prev is 'n' or 'N' && !IsWord(At(i - 2))))
        {
            // Oracle 的 q'[…]'、q'{…}'、q'!…!'
            var open = At(i + 2);
            if (open != '\0' && !char.IsWhiteSpace(open))
            {
                var closer = open switch { '[' => ']', '(' => ')', '{' => '}', '<' => '>', _ => open };
                var found = s.IndexOf(closer + "'", i + 3, StringComparison.Ordinal);
                if (found >= 0) return found + 2;
            }
            return i;
        }
        if (c == '$' && !IsWord(prev) && !dollarDelimiter)
        {
            // PostgreSQL 的 $$…$$ 和 $标记$…$标记$
            var k = i + 1;
            if (k < n && (char.IsLetter(s[k]) || s[k] == '_'))
                while (k < n && (char.IsLetterOrDigit(s[k]) || s[k] == '_')) k++;
            if (At(k) != '$') return i;
            var tag = s[i..(k + 1)];
            var found = s.IndexOf(tag, k + 1, StringComparison.Ordinal);
            if (found < 0 || found >= n) { Fail(i, tag.Length, $"{tag} 开始的一段一直到最后都没有对应的 {tag}"); return n; }
            if (SqlBody(i, found + tag.Length)) CheckBody(k + 1, found, tag);
            return found + tag.Length;
        }
        return i;
    }

    static readonly Regex BodyLanguage = new(@"\bLANGUAGE\s+'?(?:plpgsql|sql)\b", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// <summary>这段 $$…$$ 是 LANGUAGE plpgsql / sql 的函数体（写在 $$ 前面这条语句里，或者 $$ 后面到 ; 之间）。</summary>
    bool SqlBody(int open, int after)
    {
        var from = Math.Max(sqlStatement, open - 2000);
        if (from < open && BodyLanguage.IsMatch(s.AsSpan(from, open - from))) return true;
        var semi = s.IndexOf(';', after, Math.Min(n - after, 300));
        var to = semi < 0 ? Math.Min(n, after + 300) : semi;
        return to > after && BodyLanguage.IsMatch(s.AsSpan(after, to - after));
    }

    /// <summary>查 PostgreSQL 函数体里面的引号和注释（plpgsql 和 sql 的函数体也是 SQL）。括号不查：函数体常常只是片段。</summary>
    void CheckBody(int from, int to, string tag)
    {
        var (savedN, savedBr, savedStatement, savedTailAt, savedTailTag) = (n, br, sqlStatement, tailAt, tailTag);
        var (savedHint, savedHintEnd, savedHintWhat) = (hintAt, hintEnd, hintWhat);
        n = to;
        br = NewBrackets();
        sqlStatement = from;
        (tailAt, tailTag) = (to, tag);      // 行号用到时才算（算一次要从头数，函数多了会很慢）
        hintAt = -1;
        Code(from, braceEnds: false, formatColon: false);
        if (error != null && error == br.Error) error = null;
        (n, br, sqlStatement, tailAt, tailTag) = (savedN, savedBr, savedStatement, savedTailAt, savedTailTag);
        (hintAt, hintEnd, hintWhat) = (savedHint, savedHintEnd, savedHintWhat);
    }

    /// <summary>MySQL 客户端的 DELIMITER 命令（一整行）：DELIMITER $$ 之后 $$ 是语句的结尾，不是 $$…$$ 字符串。</summary>
    bool Delimiter(int i, out int next)
    {
        next = i;
        if (!HasIgnoreCase(i, "delimiter") || At(i + 9) is not (' ' or '\t') || !LineStart(i)) return false;
        var k = i + 9;
        while (k < n && s[k] is ' ' or '\t') k++;
        var start = k;
        while (k < n && !char.IsWhiteSpace(s[k])) k++;
        dollarDelimiter = s.IndexOf('$', start, k - start) >= 0;
        next = LineEnd(k);
        return true;
    }

    static readonly Regex FromStdin = new(@"\bFROM\s+STDIN\b", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    /// <summary>一条 SQL 语句在 i 处的 ; 结束。pg_dump 的 COPY … FROM stdin; 后面是原样的数据（一直到单独一行的 \.），不是 SQL。</summary>
    int SqlStatementEnd(int i)
    {
        var k = sqlStatement;
        sqlStatement = i + 1;
        while (k < i)
        {
            if (char.IsWhiteSpace(s[k])) { k++; continue; }
            if (s[k] == '-' && At(k + 1) == '-') { k = LineEnd(k); continue; }
            break;
        }
        if (!HasIgnoreCase(k, "copy") || IsWord(At(k + 4)) || !FromStdin.IsMatch(s.AsSpan(k, Math.Min(i - k, 4000)))) return i + 1;
        var line = LineEnd(i);
        while (line < n)
        {
            var start = line + 1;
            var end = LineEnd(start);
            var length = end - start;
            if (length > 0 && s[end - 1] == '\r') length--;
            if (length == 2 && s[start] == '\\' && s[start + 1] == '.')
            {
                sqlStatement = end;
                return end;
            }
            line = end;
        }
        return n;
    }
}
