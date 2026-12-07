namespace Workpanel;

sealed partial class GenericCheck
{
    // ───────────────────────── PHP ─────────────────────────

    void Php()
    {
        var i = 0;
        while (i < n && !Failed && !halted)
        {
            var open = s.IndexOf("<?", i, StringComparison.Ordinal);
            if (open < 0) return;
            var k = open + 2;
            if (HasIgnoreCase(k, "php")) k += 3;
            else if (At(k) == '=') k++;
            else if (HasIgnoreCase(k, "xml")) { i = k; continue; }
            i = Code(k, braceEnds: false, formatColon: false);
            if (Failed) return;
            if (i < n) i += 2;       // 跳过 ?>
        }
    }

    /// <summary>PHP 代码里的一个词：__halt_compiler、if (…): … endif; 这种写法的开头和结尾。</summary>
    void PhpWord(int start, int end)
    {
        var length = end - start;
        if (length < 2 || length > 15) return;
        var prev = At(start - 1);
        // $a->if、A::if、\Foo\if 是名字
        if (prev == '>' && At(start - 2) == '-' || prev == ':' && At(start - 2) == ':' || prev == '\\') return;
        var word = s.Substring(start, length).ToLowerInvariant();
        switch (word)
        {
            case "__halt_compiler":
                halted = true;      // 后面是原样的数据，不是 PHP
                return;
            case "if" or "foreach" or "for" or "while" or "switch" or "declare":
                if (PrevWord(start) == "function") return;      // function if()：方法名
                phpAltState = 1;
                phpAltWord = word;
                phpAltAt = start;
                return;
            case "endif" or "endforeach" or "endfor" or "endwhile" or "endswitch" or "enddeclare":
                var want = word[3..];
                var text = s.Substring(start, length);
                if (phpAlt.Count == 0)
                {
                    Fail(start, length, $"多了一个 {text}：前面没有对应的 {want} (…):");
                    return;
                }
                var (top, at) = phpAlt[^1];
                if (top != want)
                {
                    Fail(at, top.Length, $"这个 {s.Substring(at, top.Length)} (…): 没有对应的 end{top};（第 {LineOf(start)} 行遇到的是 {text}）");
                    return;
                }
                phpAlt.RemoveAt(phpAlt.Count - 1);
                return;
        }
    }

    string PrevWord(int i)
    {
        var k = i - 1;
        while (k >= 0 && s[k] is ' ' or '\t' or '\r' or '\n' or '&') k--;
        var end = k + 1;
        while (k >= 0 && (char.IsLetterOrDigit(s[k]) || s[k] == '_')) k--;
        return s[(k + 1)..end].ToLowerInvariant();
    }

    int PhpLiteral(int i)
    {
        var c = s[i];
        if (c == '\'')
        {
            var k = i + 1;
            while (k < n)
            {
                if (s[k] == '\\') { k += 2; continue; }
                if (s[k] == '\'')
                {
                    NoteString(i, k, "字符串");
                    return k + 1;
                }
                k++;
            }
            FailUnclosed(i, "字符串没有结束：这个 ' 一直到最后都没有对应的 '");
            return n;
        }
        if (c == '"' || c == '`') return PhpDouble(i, c);
        if (c == '<' && Has(i, "<<<")) return Heredoc(i);
        return i;
    }

    /// <summary>"…"：里面的 {$…} 和 ${…} 是代码，可以再套引号。</summary>
    int PhpDouble(int i, char quote)
    {
        CodeCheck.Deeper();
        var k = i + 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == quote)
            {
                NoteString(i, k, "字符串");
                return k + 1;
            }
            if (c == '{' && At(k + 1) == '$' || c == '$' && At(k + 1) == '{')
            {
                // {$…} 里只能写变量（$a['k']、$o->f()），外面这个字符串的引号只会出现在更深的括号里
                var start = c == '{' ? k + 1 : k + 2;
                var back = Code(start, braceEnds: true, formatColon: false, stopQuote: c == '{' ? quote : '\0');
                if (Failed) return n;
                if (!closedByBrace) { Fail(k, 2, "字符串里的 { 没有对应的 }"); return n; }
                k = back;
                continue;
            }
            k++;
        }
        FailUnclosed(i, $"字符串没有结束：这个 {quote} 一直到最后都没有对应的 {quote}");
        return n;
    }

    /// <summary>&lt;&lt;&lt;标记 … 标记（heredoc / nowdoc）。PHP 7.3 起结尾的标记前面可以有空格、后面可以跟别的符号。</summary>
    int Heredoc(int i)
    {
        var k = i + 3;
        while (k < n && s[k] is ' ' or '\t') k++;
        var quoted = At(k) is '\'' or '"';
        if (quoted) k++;
        var start = k;
        while (k < n && (char.IsLetterOrDigit(s[k]) || s[k] == '_')) k++;
        if (k == start) return i;
        var tag = s[start..k];
        if (quoted && k < n) k++;
        var line = k < n ? s.IndexOf('\n', k) : -1;
        if (line < 0) { Fail(i, 3, $"heredoc 没有结束：一直到最后都没有结尾的 {tag}"); return n; }
        var p = line + 1;
        while (p < n)
        {
            var q = p;
            while (q < n && s[q] is ' ' or '\t') q++;
            if (Has(q, tag) && !IsWord(At(q + tag.Length))) return q + tag.Length;
            var next = s.IndexOf('\n', p);
            if (next < 0) break;
            p = next + 1;
        }
        Fail(i, 3, $"heredoc 没有结束：一直到最后都没有结尾的 {tag}");
        return n;
    }
}
