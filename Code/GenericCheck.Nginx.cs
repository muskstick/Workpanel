namespace Workpanel;

sealed partial class GenericCheck
{
    // ───────────────────────── Nginx ─────────────────────────

    /// <summary>
    /// Nginx：照 nginx 自己读配置的规则走一步。引号只在一个词的开头才算；${name} 是变量；
    /// 一条指令要以 ; 结束（块的 { 前面除外）。*_by_lua_block { … } 里面是 Lua。
    /// </summary>
    int NginxStep(int i)
    {
        var c = s[i];
        var prev = At(i - 1);
        if (char.IsWhiteSpace(c)) return i + 1;
        var tokenStart = i == 0 || prev is ' ' or '\t' or '\n' or '\r' or ';' or '{' or '}';
        if (c == ';') { nginxPending = false; nginxSemicolons++; return i + 1; }
        if ((c == '"' || c == '\'') && (tokenStart || prev == '('))
        {
            if (!nginxPending) nginxDirective = i;
            var end = Quoted(i, c, multiline: true);
            if (Failed) return n;
            // 引号后面只能是空白、;、{、)：跨了行又紧跟着别的字，多半是这一行少了右引号
            if (nginxLaterAt < 0 && s.IndexOf('\n', i, end - i) >= 0 && At(end) is not (' ' or '\t' or '\n' or '\r' or ';' or '{' or '}' or ')' or '\0'))
                NginxLater(i, $"这个引号一直到第 {LineOf(end - 1)} 行才关上，可能是这一行少了右边的 {c}");
            nginxPending = true;
            nginxTokenEnd = end;
            return end;
        }
        if (c == '{')
        {
            if (prev == '$')
            {
                // ${name}：变量
                var k = i + 1;
                while (k < n && (char.IsLetterOrDigit(s[k]) || s[k] == '_')) k++;
                if (At(k) == '}') { nginxPending = true; nginxTokenEnd = k + 1; return k + 1; }
            }
            var quantifier = tokenStart ? -1 : RegexQuantifier(i);
            if (quantifier > i)
            {
                // ^/img/\d{3}\.png$：nginx 读到词中间的 { 就当成块的开头
                NginxLater(i, "nginx 会把这个 { 当成一块的开头：正则里有 { } 时要给整个正则加上引号");
                nginxTokenEnd = quantifier;
                return quantifier;
            }
            nginxPending = false;
            if (NginxWord(nginxDirective).EndsWith("_by_lua_block", StringComparison.Ordinal)) return LuaBlock(i);
            br.Open('{', i);
            return i + 1;
        }
        if (c == '}')
        {
            if (nginxPending) NginxLater(nginxTokenEnd - 1, "这条指令后面少了分号 ;");
            nginxPending = false;
            if (!br.Close('}', i)) { error = br.Error; return n; }
            return i + 1;
        }
        // 指令名或参数里的字符
        if (!nginxPending) { nginxPending = true; nginxDirective = i; }
        nginxTokenEnd = i + 1;
        return i + 1;
    }

    /// <summary>
    /// 只有 nginx 才算错的地方（少了 ;、引号后面紧跟着字、没加引号的正则里的 {3}）：先记下第一处，查完再报。
    /// 文件里一个当结尾用的 ; 都没有的话，多半不是 nginx 的配置（比如 logstash 的 http { … }），就不报这些。
    /// </summary>
    void NginxLater(int at, string message)
    {
        if (nginxLaterAt >= 0) return;
        nginxLaterAt = at;
        nginxLaterMessage = message;
    }

    string NginxWord(int i)
    {
        var k = i;
        while (k < n && (char.IsLetterOrDigit(s[k]) || s[k] == '_')) k++;
        return s[i..k];
    }

    /// <summary>{ 后面是 3}、2,5}、3,} 这样的（正则里的次数）的话，返回 } 后面的位置；不是返回 -1。</summary>
    int RegexQuantifier(int i)
    {
        var k = i + 1;
        var digits = k;
        while (char.IsAsciiDigit(At(k))) k++;
        if (k == digits) return -1;
        if (At(k) == ',') { k++; while (char.IsAsciiDigit(At(k))) k++; }
        return At(k) == '}' ? k + 1 : -1;
    }

    /// <summary>content_by_lua_block { … }：按 Lua 的规则查到配对的 }（Lua 的表也用 { }）。</summary>
    int LuaBlock(int open)
    {
        var saved = kind;
        kind = CodeChecker.Lua;
        var back = Code(open + 1, braceEnds: true, formatColon: false);
        kind = saved;
        if (Failed) return n;
        if (!closedByBrace) { Fail(open, 1, "这个 { 一直到最后都没有对应的 }"); return n; }
        return back;
    }
}
