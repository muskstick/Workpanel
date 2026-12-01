namespace Workpanel;

sealed partial class ShellCheck
{
    // ───────────────────────── 一个词 ─────────────────────────

    /// <summary>读一个词（到空格或 ; | &amp; ( ) &lt; &gt; 为止）。word：去掉引号前的样子；plain：里面没有引号、转义和 $ 展开（只有这样才可能是关键字）。</summary>
    (int end, string word, bool plain) Word(int i)
    {
        var start = i;
        var plain = true;
        while (i < n)
        {
            Tick();
            var c = s[i];
            if (IsMeta(c)) break;
            switch (c)
            {
                case '\\':
                    plain = false;
                    i += At(i + 1) == '\r' && At(i + 2) == '\n' ? 3 : 2;
                    continue;
                case '\'':
                    plain = false;
                    i = Single(i);
                    break;
                case '"':
                    plain = false;
                    i = Double(i);
                    break;
                case '`':
                    plain = false;
                    i = Backtick(i);
                    break;
                case '$':
                    plain = false;
                    i = Dollar(i);
                    break;
                case '@' or '!' or '*' or '+' or '?' when At(i + 1) == '(':
                    plain = false;
                    i = Extglob(i + 1);
                    break;
                default:
                    i++;
                    continue;
            }
            if (Failed) return (n, "", false);
        }
        return (Math.Min(i, n), s[start..Math.Min(i, n)], plain);
    }

    int Single(int i)
    {
        var close = s.IndexOf('\'', i + 1);
        if (close < 0)
        {
            if (suspectSingle >= 0 && suspectSingle < i)
                Fail(suspectSingle, 1, "单引号没有配对：可能是这一行的单引号多了或少了一个（从这里开始引号就错开了，最后剩下一个 ' 没有配对）");
            else Fail(i, 1, "单引号没有配对：这个 ' 一直到最后都没有对应的 '");
            return n;
        }
        if (suspectSingle < 0 && SuspectEnd(close) && s.IndexOf('\n', i + 1, close - i - 1) >= 0) suspectSingle = i;
        return close + 1;
    }

    int Double(int i)
    {
        CodeCheck.Deeper();
        var k = i + 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '"')
            {
                if (suspectDouble < 0 && SuspectEnd(k) && s.IndexOf('\n', i + 1, k - i - 1) >= 0) suspectDouble = i;
                return k + 1;
            }
            if (c == '`') { k = Backtick(k); if (Failed) return n; continue; }
            if (c == '$') { k = Dollar(k, quoted: true); if (Failed) return n; continue; }
            k++;
        }
        if (suspectDouble >= 0 && suspectDouble < i)
            Fail(suspectDouble, 1, "双引号没有配对：可能是这一行的双引号多了或少了一个（从这里开始引号就错开了，最后剩下一个 \" 没有配对）");
        else Fail(i, 1, "双引号没有配对：这个 \" 一直到最后都没有对应的 \"");
        return n;
    }

    /// <summary>
    /// 跨了好几行的引号，结尾的引号后面紧跟着字（比如 "found）：多半不是真的结尾，而是前面少了一个引号、后面都错开了。
    /// 只用来在“引号没有配对”时把标记挪到更可能出错的地方，不会因此多报错。
    /// </summary>
    bool SuspectEnd(int close)
    {
        var next = At(close + 1);
        return !IsMeta(next) && next is not ('"' or '\'' or '\\');
    }

    int Backtick(int i)
    {
        var k = i + 1;
        while (k < n)
        {
            if (s[k] == '\\') { k += 2; continue; }
            if (s[k] == '`') return k + 1;
            k++;
        }
        Fail(i, 1, "反引号没有配对：这个 ` 一直到最后都没有对应的 `");
        return n;
    }

    /// <summary>$ 开头的：$'…'、$"…"、$(( … ))、$( … )、${ … }，别的（$x、$1、$?）原样跳过 $。</summary>
    int Dollar(int i, bool quoted = false)
    {
        CodeCheck.Deeper();
        var next = At(i + 1);
        if (quoted && next is '\'' or '"') return i + 1;        // 双引号里的 "$" 和 "$'"：$ 只是一个普通字符
        switch (next)
        {
            case '\'':
            {
                var k = i + 2;
                while (k < n)
                {
                    if (s[k] == '\\') { k += 2; continue; }
                    if (s[k] == '\'') return k + 1;
                    k++;
                }
                Fail(i, 2, "$'…' 没有配对：一直到最后都没有对应的 '");
                return n;
            }
            case '"':
                return Double(i + 1);
            case '(':
            {
                if (At(i + 2) == '(')
                {
                    var after = Arithmetic(i, 3);
                    if (Failed) return n;
                    if (after >= 0) return after;
                    // $((命令) …)：不是算术，是 $( 里面一个子 shell
                }
                var back = Commands(i + 2, untilParen: true);
                if (Failed) return n;
                if (!closedByParen) { Fail(i, 2, "这个 $( 一直到最后都没有对应的 )"); return n; }
                return back;
            }
            case '{':
                return Parameter(i);
            case '[':
                return OldArithmetic(i);
            default:
                return i + 1;
        }
    }

    /// <summary>老式算术 $[ … ]（bash 还认）：跳到配对的 ]。找不到就只跳过 $，不报错。</summary>
    int OldArithmetic(int i)
    {
        CodeCheck.Deeper();
        var k = i + 2;
        var depth = 0;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '[') { depth++; k++; continue; }
            if (c == ']')
            {
                if (depth == 0) return k + 1;
                depth--;
                k++;
                continue;
            }
            if (c == '"') { k = Double(k); if (Failed) return n; continue; }
            if (c == '\'') { k = Single(k); if (Failed) return n; continue; }
            if (c == '`') { k = Backtick(k); if (Failed) return n; continue; }
            if (c == '$' && At(k + 1) is '(' or '{' or '[') { k = Dollar(k); if (Failed) return n; continue; }
            k++;
        }
        return i + 1;
    }

    /// <summary>${ … }：可以嵌套 ${ }、$( )、引号。</summary>
    int Parameter(int i)
    {
        CodeCheck.Deeper();
        var k = i + 2;
        var depth = 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '}') { if (--depth == 0) return k + 1; k++; continue; }
            if (c == '$')
            {
                if (At(k + 1) == '{') { depth++; k += 2; continue; }
                k = Dollar(k);
                if (Failed) return n;
                continue;
            }
            if (c == '"') { k = Double(k); if (Failed) return n; continue; }
            if (c == '\'') { k = Single(k); if (Failed) return n; continue; }
            if (c == '`') { k = Backtick(k); if (Failed) return n; continue; }
            k++;
        }
        Fail(i, 2, "这个 ${ 一直到最后都没有对应的 }");
        return n;
    }

    /// <summary>
    /// (( … )) 和 $(( … ))：skip 是开头占几个字符（2 或 3）。返回 )) 后面的位置；
    /// 不是算术（第一层的 ) 后面不是 )，或者一直没有结尾）返回 -1，让调用的地方当成子 shell 再查（bash 自己也是这样退回去的）。
    /// </summary>
    int Arithmetic(int i, int skip)
    {
        CodeCheck.Deeper();
        var k = i + skip;
        var depth = 0;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '(') { depth++; k++; continue; }
            if (c == ')')
            {
                if (depth > 0) { depth--; k++; continue; }
                return At(k + 1) == ')' ? k + 2 : -1;
            }
            if (c == '"') { k = Double(k); if (Failed) return n; continue; }
            if (c == '\'') { k = Single(k); if (Failed) return n; continue; }
            if (c == '`') { k = Backtick(k); if (Failed) return n; continue; }
            if (c == '$' && At(k + 1) is '(' or '{') { k = Dollar(k); if (Failed) return n; continue; }
            k++;
        }
        return -1;
    }

    /// <summary>@( … )、!( … ) 这类扩展通配符。i 是 ( 的位置。</summary>
    int Extglob(int i)
    {
        var k = i + 1;
        var depth = 0;
        while (k < n)
        {
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '\n') break;
            if (c == '(') depth++;
            else if (c == ')') { if (depth == 0) return k + 1; depth--; }
            else if (c == '\'') { k = Single(k); if (Failed) return n; continue; }
            else if (c == '"') { k = Double(k); if (Failed) return n; continue; }
            k++;
        }
        Fail(i - 1, 2, "这个通配符的 ( 没有对应的 )");
        return n;
    }

    /// <summary>数组 a=( … )：里面是一个个词，可以换行。</summary>
    int Array(int i)
    {
        var k = i + 1;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c is ' ' or '\t' or '\n' or '\r') { k++; continue; }
            if (c == '#') { k = LineEnd(k); continue; }
            if (c == ')') return k + 1;
            var (end, _, _) = Word(k);
            if (Failed) return n;
            k = end > k ? end : k + 1;
        }
        Fail(i, 1, "数组的 ( 一直到最后都没有对应的 )");
        return n;
    }

    /// <summary>[[ … ]]：里面的 ( ) &lt; &gt; &amp;&amp; || 都是条件的一部分，一直到单独的 ]]。</summary>
    int DoubleBracket(int start, int i)
    {
        while (i < n)
        {
            Tick();
            var c = s[i];
            if (c is ' ' or '\t' or '\r' or '\n') { i++; continue; }
            if (c == '\\' && At(i + 1) == '\n') { i += 2; continue; }
            if (c == ']' && At(i + 1) == ']' && IsMeta(At(i + 2))) return i + 2;
            if (c == '#' && At(i - 1) is ' ' or '\t' or '\n') { i = LineEnd(i); continue; }    // [[ 里词开头的 # 也是注释
            if (IsMeta(c)) { i++; continue; }
            var (end, _, _) = Word(i);
            if (Failed) return n;
            i = end > i ? end : i + 1;
        }
        Fail(start, 2, "这个 [[ 一直到最后都没有对应的 ]]");
        return n;
    }

    /// <summary>case 的一个分支的模式：(a|b) 或 a|b)，到这一层的 ) 为止。</summary>
    int Pattern(int i, Frame frame)
    {
        var k = i;
        if (At(k) == '(') k++;
        var depth = 0;
        while (k < n)
        {
            Tick();
            var c = s[k];
            if (c == '\\') { k += 2; continue; }
            if (c == '\'') { k = Single(k); if (Failed) return n; continue; }
            if (c == '"') { k = Double(k); if (Failed) return n; continue; }
            if (c == '`') { k = Backtick(k); if (Failed) return n; continue; }
            if (c == '$') { k = Dollar(k); if (Failed) return n; continue; }
            if (c == '(') { depth++; k++; continue; }
            if (c == ')')
            {
                if (depth == 0) return k + 1;
                depth--;
                k++;
                continue;
            }
            if (c == '\n')
            {
                // 这一行是 }、fi、done，或者缩进退回到了 case 那一层：多半是 case 少了 esac，不是分支少了 )
                var first = WordAt(i);
                if (first is "}" or "fi" or "done" || FirstOnLine(i) && FirstOnLine(frame.At) && Indent(i) <= Indent(frame.At))
                {
                    Mismatch(frame, first.Length > 0 ? first : s[i].ToString(), i);
                    return n;
                }
                Fail(i, Math.Max(1, k - i), $"第 {LineOf(frame.At)} 行的 case 里，这个分支少了 )（写法是：模式) 命令 ;;）");
                return n;
            }
            k++;
        }
        Fail(frame.At, 4, Unclosed(frame));
        return n;
    }
}
