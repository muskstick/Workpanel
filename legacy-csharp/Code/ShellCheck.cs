namespace Workpanel;

/// <summary>
/// Shell 脚本（bash / sh）的检查：引号、$( )、${ }、反引号有没有配对；if/fi、for/while/until…do/done、case/esac、{ }、( ) 配不配对；
/// here-document（&lt;&lt;EOF）有没有结尾。不是真正的 bash，只报第一处错。
/// </summary>
sealed partial class ShellCheck : TextCheck
{
    enum Kind { If, Loop, Case, Brace, Paren }

    enum Stage
    {
        IfCond, IfBody, IfElse,                 // if … then … elif … else … fi
        ForHeader, WaitDo, LoopCond, LoopBody,  // for x in …; do … done / while …; do … done
        CaseSubject, CaseIn, CasePattern, CaseBody,
        Open,                                   // { 和 (
    }

    sealed class Frame
    {
        public Kind Kind;
        public Stage Stage;
        public int At;          // 开头那个关键字（或括号）的位置
        public string Word;     // 开头的关键字（for、while、until、select、if、case、{、(）
        public int Words;       // for 后面已经读了几个词（第一个是变量名）
        public int ElifAt = -1; // 最近一个 elif 的位置（if 在等 then 的时候，缺的是它的 then）
    }

    bool closedByParen;         // 上一次 Commands(untilParen: true) 是遇到 ) 结束的
    readonly List<(string tag, bool tabs, int at)> heredocs = new();      // 这一行里出现过、还没跳过内容的 here-document
    readonly List<(int open, int close)> dedents = new();   // fi / done / esac / } 比它的开头缩进得少的地方
    int suspectDouble = -1, suspectSingle = -1;     // 第一个可疑的跨行引号：结尾的引号后面紧跟着字（多半是前面少了引号，后面的都错开了）

    ShellCheck(string text, CancellationToken cancel) : base(text, cancel) { }

    public static CodeIssue Check(string text, CancellationToken cancel)
    {
        var check = new ShellCheck(text, cancel);
        check.Commands(0, untilParen: false);
        return check.error;
    }

    static bool IsMeta(char c) => c is ' ' or '\t' or '\n' or '\r' or ';' or '&' or '|' or '(' or ')' or '<' or '>' or '\0';

    // ───────────────────────── 命令 ─────────────────────────

    /// <summary>
    /// 扫一串命令。untilParen：在 $( … )、&lt;( … ) 里，遇到这一层的 ) 就结束，返回 ) 后面的位置。
    /// </summary>
    int Commands(int i, bool untilParen)
    {
        CodeCheck.Deeper();
        closedByParen = false;
        var stack = new List<Frame>();
        var cmdStart = true;        // 下一个词是不是在命令的位置（只有在这个位置上 if、then、{ 这些才是关键字）
        var functionName = false;   // 刚读到 function，下一个词是函数名
        var afterCompound = false;  // 刚结束一个复合命令（]]、))、)、}、fi、done、esac）：后面可以直接跟 then、do、fi 这些，不用分号
        var afterTime = false;      // 刚读到 time（或它的 -p）：后面的 -p、-- 是它的选项，再后面还是命令的位置

        while (i < n)
        {
            Tick();
            if (Failed) return n;
            var c = s[i];
            var top = stack.Count > 0 ? stack[^1] : null;

            if (c is ' ' or '\t' or '\r') { i++; continue; }
            if (c == '\\' && At(i + 1) == '\n') { i += 2; continue; }
            if (c == '\\' && At(i + 1) == '\r' && At(i + 2) == '\n') { i += 3; continue; }
            var compoundBefore = afterCompound;
            var timeBefore = afterTime;
            afterCompound = afterTime = false;
            if (c == '\n')
            {
                i++;
                if (heredocs.Count > 0) { i = SkipHeredocs(i); if (Failed) return n; }
                // for 名字 换行 in …：名字和 in 之间可以换行
                if (top?.Stage == Stage.ForHeader && top.Words != 1) top.Stage = Stage.WaitDo;
                cmdStart = true;
                continue;
            }
            if (c == '#') { i = LineEnd(i); continue; }

            // case 的分支：a|b) …
            if (top?.Stage == Stage.CasePattern)
            {
                if (IsWordAt(i, "esac"))
                {
                    Pop(stack, i);
                    i += 4;
                    cmdStart = false;
                    afterCompound = true;
                    continue;
                }
                i = Pattern(i, top);
                if (Failed) return n;
                top.Stage = Stage.CaseBody;
                cmdStart = true;
                continue;
            }

            if (c == ';')
            {
                if (At(i + 1) == ';' || At(i + 1) == '&')
                {
                    // ;;  ;&  ;;&：case 的一个分支结束
                    var length = At(i + 1) == ';' && At(i + 2) == '&' ? 3 : 2;
                    if (top?.Stage != Stage.CaseBody) { Fail(i, length, $"{s.Substring(i, length)} 只能用在 case 的分支末尾"); return n; }
                    top.Stage = Stage.CasePattern;
                    i += length;
                    continue;
                }
                if (top?.Stage == Stage.ForHeader) top.Stage = Stage.WaitDo;
                i++;
                cmdStart = true;
                continue;
            }
            if (c == '&')
            {
                if (At(i + 1) == '>') { i = Redirect(i + (At(i + 2) == '>' ? 3 : 2)); continue; }        // &>file  &>>file
                i += At(i + 1) == '&' ? 2 : 1;
                cmdStart = true;
                continue;
            }
            if (c == '|')
            {
                i += At(i + 1) is '|' or '&' ? 2 : 1;
                cmdStart = true;
                continue;
            }
            if (c is '<' or '>')
            {
                if (At(i + 1) == '(')
                {
                    // 进程替换 <( … )、>( … )
                    var back = Commands(i + 2, untilParen: true);
                    if (Failed) return n;
                    if (!closedByParen) { Fail(i, 2, $"这个 {c}( 一直到最后都没有对应的 )"); return n; }
                    i = back;
                    cmdStart = false;
                    continue;
                }
                if (c == '<' && At(i + 1) == '<' && At(i + 2) != '<')
                {
                    i = Heredoc(i);
                    if (Failed) return n;
                    continue;
                }
                var k = i + 1;
                while (k < n && s[k] is '<' or '>' or '&' or '|') k++;
                i = Redirect(k);
                continue;
            }
            if (c == '(')
            {
                if (At(i + 1) == '(' && (cmdStart || top?.Stage == Stage.ForHeader))
                {
                    var after = Arithmetic(i, 2);       // (( … )) 和 for (( … ))
                    if (Failed) return n;
                    if (after >= 0)
                    {
                        i = after;
                        if (top?.Stage == Stage.ForHeader && top.Words == 0)
                        {
                            // for (( … )) 后面直接是 do 或 { …; }，分号可写可不写
                            top.Stage = Stage.WaitDo;
                            cmdStart = true;
                            continue;
                        }
                        cmdStart = false;
                        afterCompound = true;
                        continue;
                    }
                    // 不是算术，是套在一起的两层子 shell：( (命令) … )。先当成一层，下一个 ( 再来一次
                    stack.Add(new Frame { Kind = Kind.Paren, Stage = Stage.Open, At = i, Word = "(" });
                    i++;
                    cmdStart = true;
                    continue;
                }
                if (i > 0 && s[i - 1] == '=')
                {
                    i = Array(i);               // 数组 a=( … )
                    if (Failed) return n;
                    cmdStart = true;
                    continue;
                }
                if (cmdStart)
                {
                    stack.Add(new Frame { Kind = Kind.Paren, Stage = Stage.Open, At = i, Word = "(" });
                    i++;
                    continue;
                }
                // 函数定义 name ( )
                var p = i + 1;
                while (p < n && s[p] is ' ' or '\t') p++;
                if (At(p) == ')')
                {
                    i = p + 1;
                    cmdStart = true;
                    continue;
                }
                Fail(i, 1, "这里不该出现 (（要当普通字符请加引号，或者写成 \\(）");
                return n;
            }
            if (c == ')')
            {
                if (top?.Kind == Kind.Paren)
                {
                    Pop(stack, i);
                    i++;
                    cmdStart = false;
                    afterCompound = true;
                    continue;
                }
                if (untilParen && stack.Count == 0)
                {
                    closedByParen = true;
                    return i + 1;
                }
                if (top?.Kind == Kind.Case && top.Stage == Stage.CaseBody)
                {
                    // case 的分支里冒出一个 )：多半是下一个分支的模式，上一个分支忘了写 ;;
                    var w = i;
                    while (w > 0 && s[w - 1] is not (' ' or '\t' or '\r' or '\n' or ';' or '&')) w--;
                    var b = w - 1;
                    while (b >= 0 && s[b] is ' ' or '\t' or '\r') b--;
                    if (At(b) is '\n' or ';' or '\0') Fail(w, i + 1 - w, $"上一个分支是不是少了 ;;？（第 {LineOf(top.At)} 行的 case 里，每个分支要用 ;; 结束）");
                    else Fail(i, 1, "这里不该出现 )（要当普通字符请加引号，或者写成 \\)）");
                    return n;
                }
                if (top != null) { Mismatch(top, ")", i); return n; }
                Fail(i, 1, "多了一个 )：前面没有和它配对的 (");
                return n;
            }

            // 一个词
            var start = i;
            var (end, word, plain) = Word(i);
            if (Failed) return n;
            i = end;
            if (end == start) { i++; continue; }

            if (functionName)
            {
                // function 名字 ( )：跳过名字后面的 ( )
                functionName = false;
                cmdStart = true;
                var p = i;
                while (p < n && s[p] is ' ' or '\t') p++;
                if (At(p) == '(')
                {
                    var q = p + 1;
                    while (q < n && s[q] is ' ' or '\t') q++;
                    if (At(q) == ')') i = q + 1;
                }
                continue;
            }

            if (top?.Stage == Stage.ForHeader)
            {
                // for 名字 do …（不写 in，也不写分号，POSIX 允许）
                if (++top.Words == 2 && plain && word == "do") { top.Stage = Stage.LoopBody; cmdStart = true; }
                else if (top.Words == 2 && !(plain && word == "in"))
                {
                    Fail(start, end - start, $"第 {LineOf(top.At)} 行的 {top.Word} 少了 in（写法是：{top.Word} 变量 in 列表; do … done）");
                    return n;
                }
                continue;
            }
            if (top?.Stage == Stage.CaseSubject) { top.Stage = Stage.CaseIn; continue; }
            if (top?.Stage == Stage.CaseIn)
            {
                if (plain && word == "in") { top.Stage = Stage.CasePattern; continue; }
                Fail(start, end - start, $"第 {LineOf(top.At)} 行的 case 后面少了 in（写法是：case 词 in）");
                return n;
            }
            if (top?.Stage == Stage.WaitDo && plain && word == "{" && cmdStart)
            {
                // for … ; { …; }：bash 也接受用 { } 当循环体，} 就是这个循环的结尾
                top.Kind = Kind.Brace;
                top.Stage = Stage.Open;
                top.At = start;
                top.Word = "{";
                continue;
            }
            if (top?.Stage == Stage.WaitDo && !(plain && word == "do") && cmdStart)
            {
                Fail(start, end - start, $"第 {LineOf(top.At)} 行的 {top.Word} 少了 do（写法是：{top.Word} … ; do … done）");
                return n;
            }

            // 复合命令刚结束（比如 if [[ … ]] then、while (( … )) do）：then、do、fi 这些前面可以不写分号
            if (compoundBefore && plain && word is "then" or "do" or "else" or "elif" or "fi" or "done" or "esac" or "}") cmdStart = true;
            // time -p、time --：选项后面还是命令
            if (timeBefore && cmdStart && plain && word is "-p" or "--") { afterTime = true; continue; }

            if (!cmdStart || !plain)
            {
                if (cmdStart && !IsAssignment(word)) cmdStart = false;
                continue;
            }

            switch (word)
            {
                case "if":
                    stack.Add(new Frame { Kind = Kind.If, Stage = Stage.IfCond, At = start, Word = "if" });
                    continue;
                case "then":
                    if (top?.Kind == Kind.If && top.Stage == Stage.IfCond) { top.Stage = Stage.IfBody; continue; }
                    Fail(start, 4, top?.Kind == Kind.If ? "这里多了一个 then" : "then 前面没有对应的 if 或 elif");
                    return n;
                case "elif":
                    if (top?.Kind == Kind.If && top.Stage == Stage.IfBody) { top.Stage = Stage.IfCond; top.ElifAt = start; continue; }
                    Fail(start, 4, top?.Kind == Kind.If && top.Stage == Stage.IfElse ? "else 后面不能再有 elif"
                        : top?.Kind == Kind.If ? $"第 {LineOf(CondAt(top))} 行的 {CondWord(top)} 还没有 then，就出现了 elif" : "elif 前面没有对应的 if");
                    return n;
                case "else":
                    if (top?.Kind == Kind.If && top.Stage == Stage.IfBody) { top.Stage = Stage.IfElse; continue; }
                    Fail(start, 4, top?.Kind == Kind.If && top.Stage == Stage.IfElse ? "多了一个 else"
                        : top?.Kind == Kind.If ? $"第 {LineOf(CondAt(top))} 行的 {CondWord(top)} 还没有 then，就出现了 else" : "else 前面没有对应的 if");
                    return n;
                case "fi":
                    if (top?.Kind == Kind.If && top.Stage is Stage.IfBody or Stage.IfElse) { Pop(stack, start); cmdStart = false; afterCompound = true; continue; }
                    if (top != null && top.Kind != Kind.If) { Mismatch(top, "fi", start); return n; }
                    if (top?.Kind == Kind.If && top.ElifAt >= 0)
                    {
                        // 缺的是 elif 的 then：标在 elif 上
                        Fail(top.ElifAt, 4, "这个 elif 少了 then（写法是：elif 条件; then …）");
                        return n;
                    }
                    Fail(start, 2, top?.Kind == Kind.If ? $"第 {LineOf(top.At)} 行的 if 少了 then（写法是：if 条件; then … fi）" : "fi 前面没有对应的 if");
                    return n;
                case "for":
                case "select":
                    stack.Add(new Frame { Kind = Kind.Loop, Stage = Stage.ForHeader, At = start, Word = word });
                    cmdStart = false;
                    continue;
                case "while":
                case "until":
                    stack.Add(new Frame { Kind = Kind.Loop, Stage = Stage.LoopCond, At = start, Word = word });
                    continue;
                case "do":
                    if (top?.Kind == Kind.Loop && top.Stage is Stage.LoopCond or Stage.WaitDo or Stage.ForHeader) { top.Stage = Stage.LoopBody; continue; }
                    Fail(start, 2, top?.Kind == Kind.Loop ? "这里多了一个 do" : "do 前面没有对应的 for、while 或 until");
                    return n;
                case "done":
                    if (top?.Kind == Kind.Loop && top.Stage == Stage.LoopBody) { Pop(stack, start); cmdStart = false; afterCompound = true; continue; }
                    if (top != null && top.Kind != Kind.Loop) { Mismatch(top, "done", start); return n; }
                    Fail(start, 4, top?.Kind == Kind.Loop ? $"第 {LineOf(top.At)} 行的 {top.Word} 少了 do" : "done 前面没有对应的 for、while 或 until");
                    return n;
                case "case":
                    stack.Add(new Frame { Kind = Kind.Case, Stage = Stage.CaseSubject, At = start, Word = "case" });
                    cmdStart = false;
                    continue;
                case "esac":
                    if (top?.Kind == Kind.Case && top.Stage == Stage.CaseBody) { Pop(stack, start); cmdStart = false; afterCompound = true; continue; }
                    if (top != null) { Mismatch(top, "esac", start); return n; }
                    Fail(start, 4, "esac 前面没有对应的 case");
                    return n;
                case "{":
                    stack.Add(new Frame { Kind = Kind.Brace, Stage = Stage.Open, At = start, Word = "{" });
                    continue;
                case "}":
                    if (top?.Kind == Kind.Brace) { Pop(stack, start); cmdStart = false; afterCompound = true; continue; }
                    if (top != null) { Mismatch(top, "}", start); return n; }
                    Fail(start, 1, "多了一个 }：前面没有和它配对的 {");
                    return n;
                case "[[":
                    i = DoubleBracket(start, end);
                    if (Failed) return n;
                    cmdStart = false;
                    afterCompound = true;
                    continue;
                case "function":
                    functionName = true;
                    cmdStart = false;
                    continue;
                case "time":
                    afterTime = true;
                    continue;
                case "coproc":
                    i = CoprocName(i);
                    continue;
                case "!":
                    continue;
                default:
                    if (!IsAssignment(word)) cmdStart = false;
                    continue;
            }
        }

        if (Failed) return n;
        if (!untilParen && heredocs.Count > 0)
        {
            // 文件在 <<EOF 那一行就结束了，here-document 的内容和结尾都没有
            SkipHeredocs(n);
            return n;
        }
        if (stack.Count > 0)
        {
            var open = stack[^1];
            // 这个结构里面有一个结尾缩进得比开头还少、而且不比这个结构的开头更靠右：多半是那里的结构少了结尾，后面的结尾都错开了一层
            foreach (var (dedentOpen, dedentClose) in dedents)
            {
                if (dedentOpen <= open.At || Indent(dedentClose) > Indent(open.At)) continue;
                Fail(dedentOpen, WordLength(dedentOpen), $"这个 {WordAt(dedentOpen)} 可能少了结尾：按缩进看，它应该在第 {LineOf(dedentClose)} 行之前结束");
                return n;
            }
            Fail(open.At, open.Word.Length, Unclosed(open) + (open.Kind == Kind.Brace ? "（注意：} 前面要有 ; 或换行）" : ""));
            return n;
        }
        closedByParen = false;
        return n;
    }

    /// <summary>coproc 名字 { …; }：名字后面跟着复合命令时，跳过名字（i 在 coproc 后面）。别的写法（coproc 命令 …）原样返回 i。</summary>
    int CoprocName(int i)
    {
        var k = i;
        while (k < n && s[k] is ' ' or '\t') k++;
        if (!(char.IsLetter(At(k)) || At(k) == '_')) return i;
        var nameEnd = k;
        while (nameEnd < n && (char.IsLetterOrDigit(s[nameEnd]) || s[nameEnd] == '_')) nameEnd++;
        var p = nameEnd;
        while (p < n && s[p] is ' ' or '\t') p++;
        if (p == nameEnd) return i;
        if (At(p) == '(') return nameEnd;
        foreach (var keyword in new[] { "{", "[[", "if", "for", "while", "until", "case", "select" })
            if (IsWordAt(p, keyword)) return nameEnd;
        return i;
    }

    string WordAt(int at)
    {
        var k = at;
        while (k < n && !IsMeta(s[k])) k++;
        return s[at..k];
    }

    int WordLength(int at) => Math.Max(1, WordAt(at).Length);

    /// <summary>这个结构还没结束，就出现了别的结构的结尾（比如 if 还没有 fi 就出现了 done）。标在开头那个关键字上：缺的结尾应该在它和 closer 之间。</summary>
    void Mismatch(Frame top, string closer, int closerAt)
    {
        var ender = Ender(top);
        var at = top.Kind == Kind.If ? CondAt(top) : top.At;
        var word = top.Kind == Kind.If ? CondWord(top) : top.Word;
        Fail(at, word.Length, $"这个 {word} 还没有 {ender}，第 {LineOf(closerAt)} 行就出现了 {closer}（是不是少了 {ender}？）");
    }

    /// <summary>if 在等 then 的时候，等的是 if 自己的 then 还是后面 elif 的 then。</summary>
    static int CondAt(Frame f) => f.Stage == Stage.IfCond && f.ElifAt >= 0 ? f.ElifAt : f.At;

    static string CondWord(Frame f) => f.Stage == Stage.IfCond && f.ElifAt >= 0 ? "elif" : f.Word;

    static string Ender(Frame f) => f.Kind switch
    {
        Kind.If => f.Stage == Stage.IfCond ? "then" : "fi",
        Kind.Loop => f.Stage == Stage.LoopBody ? "done" : "do",
        Kind.Case => "esac",
        Kind.Brace => "}",
        _ => ")",
    };

    static string Unclosed(Frame f) => f.Kind switch
    {
        Kind.If => "这个 if 一直到最后都没有对应的 fi",
        Kind.Loop => $"这个 {f.Word} 一直到最后都没有对应的 done",
        Kind.Case => "这个 case 一直到最后都没有对应的 esac",
        Kind.Brace => "这个 { 一直到最后都没有对应的 }",
        _ => "这个 ( 一直到最后都没有对应的 )",
    };

    /// <summary>关掉栈顶，顺便按缩进记下“结尾比开头缩进得少”的地方（文件最后还有没关上的，它们最可疑）。</summary>
    void Pop(List<Frame> stack, int closeAt)
    {
        var f = stack[^1];
        stack.RemoveAt(stack.Count - 1);
        if (FirstOnLine(closeAt) && FirstOnLine(f.At) && Indent(closeAt) < Indent(f.At)) dedents.Add((f.At, closeAt));
    }

    int Indent(int at)
    {
        var start = at;
        while (start > 0 && s[start - 1] != '\n') start--;
        var width = 0;
        for (var k = start; k < n && (s[k] == ' ' || s[k] == '\t'); k++) width = s[k] == '\t' ? (width / 4 + 1) * 4 : width + 1;
        return width;
    }

    int LineEnd(int i)
    {
        var k = s.IndexOf('\n', i);
        return k < 0 ? n : k;
    }

    bool IsWordAt(int i, string word) =>
        i + word.Length <= n && string.CompareOrdinal(s, i, word, 0, word.Length) == 0 && IsMeta(At(i + word.Length));

    /// <summary>NAME=… 或 NAME+=… 或 NAME[…]=…：赋值后面还是命令的位置。</summary>
    static bool IsAssignment(string word)
    {
        var eq = word.IndexOf('=');
        if (eq <= 0) return false;
        var name = word[..eq].TrimEnd('+');
        var bracket = name.IndexOf('[');
        if (bracket > 0) name = name[..bracket];
        if (name.Length == 0 || !(char.IsLetter(name[0]) || name[0] == '_')) return false;
        return name.All(ch => char.IsLetterOrDigit(ch) || ch == '_');
    }

    /// <summary>重定向后面的文件名（不是命令）。</summary>
    int Redirect(int i)
    {
        while (i < n && s[i] is ' ' or '\t') i++;
        if (i >= n || IsMeta(s[i])) return i;
        var (end, _, _) = Word(i);
        return end;
    }
}
