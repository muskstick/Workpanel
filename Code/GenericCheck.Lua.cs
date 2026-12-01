namespace Workpanel;

sealed partial class GenericCheck
{
    // ───────────────────────── Lua ─────────────────────────

    /// <summary>i 处是 [[、[=[、[==[ … 的话返回等号的个数，不是返回 -1。</summary>
    int LongBracket(int i)
    {
        if (At(i) != '[') return -1;
        var k = i + 1;
        while (At(k) == '=') k++;
        return At(k) == '[' ? k - i - 1 : -1;
    }

    int LongClose(int start, int from, int level, string what)
    {
        var close = "]" + new string('=', level) + "]";
        var found = s.IndexOf(close, from, StringComparison.Ordinal);
        if (found < 0) { Fail(start, 2, $"{what}没有结束：一直到最后都没有对应的 {close}"); return n; }
        return found + close.Length;
    }

    int LuaQuoted(int i, char quote)
    {
        var k = i + 1;
        while (k < n)
        {
            var c = s[k];
            if (c == '\\')
            {
                if (At(k + 1) == 'z')
                {
                    k += 2;
                    while (k < n && char.IsWhiteSpace(s[k])) k++;
                    continue;
                }
                k += At(k + 1) == '\r' && At(k + 2) == '\n' ? 3 : 2;
                continue;
            }
            if (c == quote) return k + 1;
            if (c is '\n' or '\r') { Fail(i, 1, $"字符串没有结束：这一行里缺少右边的 {quote}"); return n; }
            k++;
        }
        Fail(i, 1, $"字符串没有结束：这个 {quote} 一直到最后都没有对应的 {quote}");
        return n;
    }

    /// <summary>Lua 的关键字配对：function / if / do 等 end，repeat 等 until；if、elseif 后面先要有 then。</summary>
    void LuaWord(int at, int end)
    {
        var w = s.AsSpan(at, end - at);
        if (luaBlocks.Count > 0 && luaBlocks[^1].cond >= 0)
        {
            // if 的条件还没写完：这里只能是表达式（里面可以有 function … end）
            if (w is "then")
            {
                var t = luaBlocks[^1];
                luaBlocks[^1] = (t.word, t.at, t.indentAt, -1);
                return;
            }
            if (w is "local" or "return" or "if" or "while" or "for" or "repeat" or "until" or "do" or "end" or "else" or "elseif" or "break" or "goto")
            {
                var cond = luaBlocks[^1].cond;
                var name = s[cond] == 'e' ? "elseif" : "if";
                Fail(cond, name.Length, $"这个 {name} 的条件后面少了 then");
                return;
            }
        }
        switch (w)
        {
            case "for" or "while":
                luaLoop = at;
                return;
            case "function" or "repeat":
                luaBlocks.Add((w.ToString(), at, at, -1));
                return;
            case "do":
                luaBlocks.Add(("do", at, luaLoop >= 0 ? luaLoop : at, -1));
                luaLoop = -1;
                return;
            case "if":
                if (!LuaExpressionIf(at)) luaBlocks.Add(("if", at, at, at));
                return;
            case "elseif":
                if (luaBlocks.Count > 0 && luaBlocks[^1].word == "if")
                {
                    var t = luaBlocks[^1];
                    luaBlocks[^1] = (t.word, t.at, t.indentAt, at);
                }
                return;
            case "end":
            {
                if (luaBlocks.Count == 0) { Fail(at, 3, "多了一个 end：前面没有和它配对的 function、if、for、while 或 do"); return; }
                var top = luaBlocks[^1];
                if (top.word == "repeat") { Fail(top.at, 6, $"这个 repeat 要用 until 结束（第 {LineOf(at)} 行遇到的是 end）"); return; }
                luaBlocks.RemoveAt(luaBlocks.Count - 1);
                LuaDedent(top.word, top.at, top.indentAt, at);
                return;
            }
            case "until":
            {
                if (luaBlocks.Count == 0 || !luaBlocks.Exists(x => x.word == "repeat")) { Fail(at, 5, "多了一个 until：前面没有和它配对的 repeat"); return; }
                var top = luaBlocks[^1];
                if (top.word != "repeat") { Fail(top.at, top.word.Length, $"这个 {top.word} 少了对应的 end：到第 {LineOf(at)} 行的 until 时还没有结束"); return; }
                luaBlocks.RemoveAt(luaBlocks.Count - 1);
                LuaDedent(top.word, top.at, top.indentAt, at);
                return;
            }
        }
    }

    /// <summary>x = if a then b else c 这种（Luau 的表达式，没有 end）：同一行里前面是 = ( , 运算符或 return / and / or / not。</summary>
    bool LuaExpressionIf(int at)
    {
        var k = at - 1;
        while (k >= 0 && s[k] is ' ' or '\t') k--;
        if (k < 0 || s[k] is '\n' or '\r') return false;
        if (s[k] is '=' or '(' or ',' or '{' or '[' or '+' or '-' or '*' or '/' or '%' or '^' or '<' or '>' or '~' or '.') return true;
        var end = k + 1;
        while (k >= 0 && (char.IsLetter(s[k]) || s[k] == '_')) k--;
        return s.AsSpan(k + 1, end - k - 1) is "return" or "and" or "or" or "not";
    }

    void LuaDedent(string word, int at, int indentAt, int close)
    {
        if (luaDedentAt >= 0 || !LineStart(close)) return;
        if (IndentOf(close) < IndentOf(indentAt))
        {
            luaDedentAt = at;
            luaDedentWord = word;
            luaDedentClose = close;
        }
    }

    void LuaAtEnd()
    {
        if (luaDedentAt >= 0)
        {
            Fail(luaDedentAt, luaDedentWord.Length, $"这个 {luaDedentWord} 可能少了对应的 end：按缩进看，它应该在第 {LineOf(luaDedentClose)} 行之前就结束");
            return;
        }
        var top = luaBlocks[^1];
        Fail(top.at, top.word.Length, $"这个 {top.word} 一直到最后都没有对应的 {(top.word == "repeat" ? "until" : "end")}");
    }
}
