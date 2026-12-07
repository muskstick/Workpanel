using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>
/// 括号配对。记下每个左括号在哪；配错时，借缩进猜最可能写错的那一处
/// （比如少了一个 }：后面的 } 都会“错位”地关到更里面的那个 { 上，第一次错位的那个 { 就是最可能缺 } 的）。
/// </summary>
sealed class Brackets
{
    readonly string s;
    readonly string tracked;        // 哪几种左括号按缩进推断（C 一类语言只看 {，SQL 看 ( 和 {，Python 三种都看）
    readonly bool blocks;           // C 一类语言（GenericCheck 用）：缩进从语句开头那一行算；配错时尽量标在真正出错的那个括号上
    readonly List<(char c, int at, int line)> stack = new();      // line：左括号所在那一行的开头（blocks 时才记，否则是 -1）
    int dedentOpen = -1, dedentClose = -1;      // 第一次：右括号比它的左括号那一行缩进得少（中间可能少了一个右括号）
    int indentClose = -1;                       // 第一次：右括号比它的左括号那一行缩进得多（这个右括号可能是多余的）
    int sameOpen = -1, sameAt = -1;             // blocks：第一次在一个还没关上的 { 里面、和它同样缩进的地方又开了一个 {（外面那个可能少了 }）
    int cachePos, cacheLine;                    // LineStartOf 的缓存：左括号的位置基本是往后走的

    public CodeIssue Error;
    public int Depth => stack.Count;

    /// <summary>最里面还没关上的左括号；没有时 c 是 '\0'。</summary>
    public (char c, int at) Top => stack.Count > 0 ? (stack[^1].c, stack[^1].at) : ('\0', -1);

    public Brackets(string text, string tracked, bool blocks = false)
    {
        s = text;
        this.tracked = tracked;
        this.blocks = blocks;
    }

    public static char CloserOf(char open) => open switch { '(' => ')', '[' => ']', '{' => '}', _ => '\0' };
    public static char OpenerOf(char close) => close switch { ')' => '(', ']' => '[', '}' => '{', _ => '\0' };

    public void Open(char c, int at)
    {
        var line = -1;
        if (blocks)
        {
            line = LineStartOf(at);
            if (c == '{' && sameOpen < 0) SameIndent(at, line);
        }
        stack.Add((c, at, line));
    }

    /// <summary>关一个括号。配不上时记下错误并返回 false。</summary>
    public bool Close(char c, int at)
    {
        if (Error != null) return false;
        if (stack.Count == 0)
        {
            if (indentClose >= 0 && s[indentClose] == c)
                Error = CodeIssue.At(s, indentClose, 1, $"这个 {c} 可能是多余的：整个文件里 {c} 比 {OpenerOf(c)} 多，按缩进看多出来的是这一个", false);
            else
                Error = CodeIssue.At(s, at, 1, $"多了一个 {c}：前面没有和它配对的 {OpenerOf(c)}", false);
            return false;
        }
        var (open, openAt, line) = stack[^1];
        if (CloserOf(open) != c)
        {
            if (blocks && c == '}' && open is '(' or '[' && LineOf(at) - LineOf(openAt) >= 2)
                // if (a && b {：错在没关上的 ( 那一行，不在后面好几行的 } 那里（紧挨着的话照旧标在 } 上）
                Error = CodeIssue.At(s, openAt, 1, $"这个 {open} 没有关上：到第 {LineOf(at)} 行的 }} 时还没有对应的 {CloserOf(open)}", false);
            else if (blocks && open == '{' && !stack.Exists(x => x.c == OpenerOf(c)))
                // if (x == 0)) {：前面根本没有开着的 (，是这个 ) 多了
                Error = CodeIssue.At(s, at, 1, $"多了一个 {c}：前面没有和它配对的 {OpenerOf(c)}", false);
            else
                Error = CodeIssue.At(s, at, 1,
                    $"这里的 {c} 和第 {LineOf(openAt)} 行的 {open} 对不上：那个 {open} 还没关上（是不是少了 {CloserOf(open)}？）", false);
            return false;
        }
        stack.RemoveAt(stack.Count - 1);
        if (tracked.IndexOf(open) >= 0 && FirstOnLine(at))
        {
            int a = blocks ? IndentAt(line) : Indent(openAt), b = Indent(at);
            if (b < a && dedentOpen < 0 && (!blocks || open != '{' || b < StatementIndent(openAt))) { dedentOpen = openAt; dedentClose = at; }
            else if (b > a && indentClose < 0) indentClose = at;
        }
        return true;
    }

    /// <summary>文件到头了：还有没关上的左括号就是错。</summary>
    public CodeIssue AtEnd()
    {
        if (Error != null || stack.Count == 0) return Error;
        var (open, openAt, line) = stack[^1];
        if (dedentOpen >= 0)
        {
            var d = s[dedentOpen];
            if ((blocks ? tracked.IndexOf(d) >= 0 : d == '{') && stack.Exists(x => x.c == d))
                return Error = CodeIssue.At(s, dedentOpen, 1,
                    $"这个 {d} 可能少了对应的 {CloserOf(d)}：按缩进看，它应该在第 {LineOf(dedentClose)} 行之前就关上", false);
        }
        // namespace app { 里面不缩进：前一个函数少了 }，后面的 } 都错开一个，最后剩下的是 namespace 的 {
        if (blocks && sameOpen >= 0 && open == '{' && Container(line, openAt))
            return Error = CodeIssue.At(s, sameOpen, 1,
                $"这个 {{ 可能少了对应的 }}：按缩进看，它应该在第 {LineOf(sameAt)} 行之前就关上", false);
        return Error = CodeIssue.At(s, openAt, 1, $"这个 {open} 一直到最后都没有对应的 {CloserOf(open)}", false);
    }

    int LineOf(int at) => CodeCheck.LineColumn(s, at).line;

    bool FirstOnLine(int at) => TextCheck.FirstOnLine(s, at);

    /// <summary>这个位置所在那一行的缩进宽度（Tab 算 4 格）。</summary>
    int Indent(int at)
    {
        var start = at;
        while (start > 0 && s[start - 1] != '\n') start--;
        return IndentAt(start);
    }

    /// <summary>从行首 start 开始的那一行的缩进宽度（Tab 算 4 格）。</summary>
    int IndentAt(int start)
    {
        var width = 0;
        for (var k = start; k < s.Length && (s[k] == ' ' || s[k] == '\t'); k++) width = s[k] == '\t' ? (width / 4 + 1) * 4 : width + 1;
        return width;
    }

    static int LineStart(string s, int at) => at <= 0 ? 0 : s.LastIndexOf('\n', at - 1) + 1;

    int LineStartOf(int at)
    {
        if (at < cachePos) return LineStart(s, at);
        if (at > cachePos)
        {
            var nl = s.LastIndexOf('\n', at - 1, at - cachePos);
            if (nl >= 0) cacheLine = nl + 1;
            cachePos = at;
        }
        return cacheLine;
    }

    /// <summary>新开的 { 和外面最近一个还没关上的 { 在不同的行、缩进却一样：记下外面那个（除非它是 namespace、class 这种里面常常不缩进的）。</summary>
    void SameIndent(int at, int line)
    {
        for (var k = stack.Count - 1; k >= 0; k--)
        {
            if (stack[k].c != '{') continue;
            var outer = stack[k];
            if (outer.line != line && IndentAt(outer.line) == IndentAt(line) && !Container(outer.line, outer.at)
                && !StartsWithWord(line, "case") && !StartsWithWord(line, "default"))
            {
                sameOpen = outer.at;
                sameAt = at;
            }
            return;
        }
    }

    static readonly Regex ContainerWord = new(@"\b(?:namespace|extern|class|struct|union|enum|interface|impl|mod|trait|module|object|record)\b", RegexOptions.CultureInvariant);

    /// <summary>从行首到这个 { 之间有 namespace、class、extern "C" 这类词（这种块里面常常不缩进）。</summary>
    bool Container(int line, int at)
    {
        if (line < 0) return false;
        var length = Math.Min(at - line, 300);
        return length > 0 && ContainerWord.IsMatch(s.AsSpan(line, length));
    }

    bool StartsWithWord(int line, string word)
    {
        var k = line;
        while (k < s.Length && s[k] is ' ' or '\t') k++;
        return string.CompareOrdinal(s, k, word, 0, word.Length) == 0 && (k + word.Length >= s.Length || !char.IsLetterOrDigit(s[k + word.Length]));
    }

    /// <summary>
    /// { 所在语句开头那一行的缩进。{ 常常在续行上（if (a &amp;&amp;⏎ b) {、多行的参数表），它的 } 却和语句开头对齐，
    /// 只看 { 那一行就会把对的 } 当成“缩进少了”。往上找：这一行在没关上的 ( 里，或者以 &amp;&amp; || . : 开头，或者上一行以 , ( [ = &amp;&amp; || 结尾，都算续行。
    /// </summary>
    int StatementIndent(int openAt)
    {
        var line = LineStart(s, openAt);
        var indent = IndentAt(line);
        var balance = ParenBalance(line, openAt);
        for (var guard = 0; guard < 30 && line > 0; guard++)
        {
            var prev = LineStart(s, line - 1);
            var last = LastChar(prev, line - 1);
            // 上一行以 { } ; 结尾（或者是空行）：这一行是新的一句（CSS 的 .nav { 不是 .then( 那种续行）
            var cont = balance < 0 || last is ',' or '(' or '[' or '=' or '&' or '|' or '+'
                || last is not ('{' or '}' or ';' or '\0') && ContinuesFromAbove(line);
            if (!cont) break;
            balance += ParenBalance(prev, line - 1);
            line = prev;
            indent = Math.Min(indent, IndentAt(line));
        }
        return indent;
    }

    int ParenBalance(int from, int to)
    {
        var balance = 0;
        for (var k = from; k < to && k < from + 2000; k++)
        {
            if (s[k] is '(' or '[') balance++;
            else if (s[k] is ')' or ']') balance--;
        }
        return balance;
    }

    bool ContinuesFromAbove(int line)
    {
        var k = line;
        while (k < s.Length && s[k] is ' ' or '\t') k++;
        if (k >= s.Length) return false;
        var c = s[k];
        var next = k + 1 < s.Length ? s[k + 1] : '\0';
        return c is '.' or '?' or ')' or ']' || c == ':' && next != ':' || c == '&' && next == '&' || c == '|' && next == '|';
    }

    /// <summary>[from, end) 这一行最后一个不是空白的字符；空行是 '\0'。</summary>
    char LastChar(int from, int end)
    {
        var k = end - 1;
        while (k >= from && s[k] is ' ' or '\t' or '\r') k--;
        return k >= from ? s[k] : '\0';
    }
}
