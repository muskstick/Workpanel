using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>
/// 按括号、引号、注释查的通用检查（C、C++、C#、Java、Go、Rust、TypeScript、CSS、SQL、PHP、Nginx、Lua）。
/// 不是真正的编译器：只查括号配不配对、字符串和注释有没有结束这几类最常见的错。只报第一处，免得一个错引出一串假的错。
/// </summary>
sealed partial class GenericCheck : TextCheck
{
    CodeChecker kind;           // nginx 的 *_by_lua_block { … } 里临时换成 Lua
    readonly bool luaFile;      // 整个文件是 Lua：还要配对 function / if / do … end
    readonly bool mysql;        // SQL：按 MySQL 的规则（\ 是转义、# 是注释、"…" 是字符串）；否则按标准 SQL（PostgreSQL、SQLite）
    readonly bool tsql;         // SQL：文件像 SQL Server 的（[dbo]、单独一行的 GO）：[…] 是带括号的名字
    Brackets br;
    bool closedByBrace;         // 上一次 Code(braceEnds: true) 是不是遇到 } 结束的（而不是到了文件末尾）

    // 文件末尾有引号没配上时，多半是前面某个字符串少了右引号、后面的引号全错开了一个：
    // 记下第一个跨了行、里面有“; 换行”（像是吞进了下一条语句）的字符串，报在它那里
    int hintAt = -1, hintEnd;
    string hintWhat;
    int tailAt = -1;             // 查函数体时“一直到哪里”：函数体结尾的位置（-1 = 文件最后）
    string tailTag;
    string Tail => tailAt < 0 ? "最后" : $"函数体结束（第 {LineOf(tailAt)} 行的 {tailTag}）";

    readonly List<int> ifs = new();             // C / C#：还没遇到 #endif 的 #if
    readonly List<int> regions = new();         // C#：还没遇到 #endregion 的 #region
    int templateHole = -1;                      // TypeScript：最外面那个还没关上的 ${
    readonly List<bool> tsParens = new();       // TypeScript：每个开着的 ( 是不是 if / while / for 的条件（它后面的 / 是正则）
    bool nginxPending;                          // Nginx：一条指令开始了、还没遇到 ; { }
    int nginxDirective, nginxTokenEnd, nginxSemicolons;
    int nginxLaterAt = -1;                      // Nginx：第一处只有 nginx 才算错的地方（见 NginxLater）
    string nginxLaterMessage;
    int sqlStatement;                           // SQL：这条语句从哪里开始
    bool dollarDelimiter;                       // MySQL 的 DELIMITER $$：这时 $$ 是语句的结尾，不是 PostgreSQL 的 $$…$$
    bool halted;                                // PHP 的 __halt_compiler(); 后面不是代码
    readonly List<(string word, int at)> phpAlt = new();       // PHP 的 if (…): … endif; 这种写法
    int phpAltState, phpAltAt, phpAltDepth;     // 1：等 (；2：在 ( ) 里；3：等 :
    string phpAltWord;
    readonly List<(string word, int at, int indentAt, int cond)> luaBlocks = new();   // Lua：等 end（repeat 等 until）；cond ≥ 0：if 还没遇到 then
    int luaLoop = -1;                           // Lua：for / while 的位置（它的块从后面的 do 开始）
    int luaDedentAt = -1, luaDedentClose;
    string luaDedentWord;

    GenericCheck(CodeChecker kind, string text, CancellationToken cancel, bool mysql = false) : base(text, cancel)
    {
        this.kind = kind;
        this.mysql = mysql;
        luaFile = kind == CodeChecker.Lua;
        tsql = kind == CodeChecker.Sql && !mysql && TsqlMarker.IsMatch(text);
        br = NewBrackets();
    }

    Brackets NewBrackets() => new(s, kind == CodeChecker.Sql ? "({" : "{", blocks: true);

    public static CodeCheckResult Run(CodeChecker kind, string text, CancellationToken cancel)
    {
        if (kind != CodeChecker.Sql)
        {
            var check = new GenericCheck(kind, text, cancel);
            check.Go();
            return CodeCheckResult.One(check.error);
        }
        // SQL 分两派：MySQL（\ 是转义、# 是注释、"…" 是字符串）和标准 SQL（PostgreSQL、SQLite：\ 是普通字符、"…" 是名字）。
        // 两种规则都查出错才算错；报哪一种的，看文件里的特征
        var my = new GenericCheck(kind, text, cancel, mysql: true);
        my.Go();
        if (my.error == null) return CodeCheckResult.Clean;
        var std = new GenericCheck(kind, text, cancel, mysql: false);
        std.Go();
        if (std.error == null) return CodeCheckResult.Clean;
        return CodeCheckResult.One(LooksStandardSql(text) && !LooksMySql(text) ? std.error : my.error);
    }

    static readonly Regex TsqlMarker = new(@"\[dbo\]|^[ \t]*GO[ \t]*\r?$", RegexOptions.IgnoreCase | RegexOptions.Multiline | RegexOptions.CultureInvariant);

    static bool LooksMySql(string text) =>
        text.Contains('`') || text.Contains("/*!", StringComparison.Ordinal) || text.Contains("ENGINE=", StringComparison.OrdinalIgnoreCase)
        || text.Contains("AUTO_INCREMENT", StringComparison.OrdinalIgnoreCase) || text.Contains("DELIMITER", StringComparison.OrdinalIgnoreCase);

    static bool LooksStandardSql(string text) =>
        text.Contains("standard_conforming_strings", StringComparison.OrdinalIgnoreCase) || text.Contains("$$", StringComparison.Ordinal)
        || text.Contains("::", StringComparison.Ordinal) || text.Contains("plpgsql", StringComparison.OrdinalIgnoreCase)
        || text.Contains("pg_catalog", StringComparison.OrdinalIgnoreCase) || text.Contains("BEGIN TRANSACTION", StringComparison.OrdinalIgnoreCase);

    bool Has(int i, string word) => i + word.Length <= n && string.CompareOrdinal(s, i, word, 0, word.Length) == 0;

    bool HasIgnoreCase(int i, string word) => i + word.Length <= n && string.Compare(s, i, word, 0, word.Length, StringComparison.OrdinalIgnoreCase) == 0;

    static bool IsWord(char c) => char.IsLetterOrDigit(c) || c == '_' || c == '$';

    void Go()
    {
        Scan();
        if (kind == CodeChecker.Nginx && nginxLaterAt >= 0 && nginxSemicolons > 0 && (error == null || error.Offset > nginxLaterAt))
            error = CodeIssue.At(s, nginxLaterAt, 1, nginxLaterMessage, false);
    }

    void Scan()
    {
        if (kind == CodeChecker.Php)
        {
            Php();
        }
        else
        {
            var i = Code(0, braceEnds: false, formatColon: false);
            if (Failed) return;
            if (i < n) return;
        }
        if (Failed) return;
        if (nginxPending) NginxLater(nginxTokenEnd - 1, "这条指令后面少了分号 ;");
        if (ifs.Count > 0)
        {
            var at = ifs[^1];
            var word = DirectiveWord(at);
            Fail(at, word.Length + 1, $"这个 #{word} 一直到最后都没有对应的 #endif");
            return;
        }
        if (regions.Count > 0) { Fail(regions[^1], 7, "这个 #region 一直到最后都没有对应的 #endregion"); return; }
        var end = br.AtEnd();
        if (end != null) { error = end; return; }
        if (luaBlocks.Count > 0) { LuaAtEnd(); return; }
        if (phpAlt.Count > 0)
        {
            var (word, at) = phpAlt[^1];
            Fail(at, word.Length, $"这个 {s.Substring(at, word.Length)} (…): 一直到最后都没有对应的 end{word};");
        }
    }

    // ───────────────────────── 代码 ─────────────────────────

    /// <summary>
    /// 从 i 开始扫代码。braceEnds：这段代码在字符串的插值里（${…}、{…}），遇到和开头同一层的 } 就结束，返回 } 后面的位置。
    /// formatColon：C# 插值里同一层的 : 后面是格式（{x:N2}），一直到 } 都不是代码（verbatim：外面是 @"…"）。
    /// stopQuote：PHP 的 "{$a…}" 里，同一层遇到外面那个字符串的引号，说明 { 没关上。
    /// </summary>
    int Code(int i, bool braceEnds, bool formatColon, char stopQuote = '\0', bool verbatim = false)
    {
        CodeCheck.Deeper();
        closedByBrace = false;
        var baseDepth = br.Depth;
        var regexOk = true;         // TypeScript：这里的 / 是正则表达式的开头，还是除号
        while (i < n)
        {
            Tick();
            if (Failed || halted) return n;
            var c = s[i];

            if (braceEnds && br.Depth == baseDepth)
            {
                if (c == '}') { closedByBrace = true; return i + 1; }
                if (formatColon && c == ':') return FormatClause(i, verbatim);
                if (stopQuote != '\0' && c == stopQuote) { closedByBrace = false; return i; }
            }

            // CSS 的 \ 转义：.md\:w-1\/2、.after\:content-\[\'\'\] 这种类名
            if (c == '\\' && kind is CodeChecker.Css or CodeChecker.Scss) { i += At(i + 1) == '\r' && At(i + 2) == '\n' ? 3 : 2; continue; }

            // 注释
            var skip = Comment(i);
            if (Failed) return n;
            if (skip > i) { i = skip; continue; }

            if (kind == CodeChecker.Nginx) { i = NginxStep(i); continue; }

            // 预处理指令（C、C++、C# 的 # 开头的行）
            if (c == '#' && kind is CodeChecker.CLike or CodeChecker.CSharp && LineStart(i))
            {
                i = Directive(i);
                continue;
            }

            if (kind == CodeChecker.Sql)
            {
                if (c is 'D' or 'd' && Delimiter(i, out var next)) { i = next; continue; }
                if (c == ';') { i = SqlStatementEnd(i); continue; }
            }

            if (kind == CodeChecker.Php)
            {
                if (phpAltState is 1 or 3 && !char.IsWhiteSpace(c))
                {
                    if (phpAltState == 1 && c == '(') { phpAltState = 2; phpAltDepth = br.Depth; }
                    else if (phpAltState == 3 && c == ':' && At(i + 1) != ':')
                    {
                        phpAlt.Add((phpAltWord, phpAltAt));
                        phpAltState = 0;
                        i++;
                        continue;
                    }
                    else phpAltState = 0;
                }
                if ((char.IsLetter(c) || c == '_') && !IsWord(At(i - 1)))
                {
                    var start = i;
                    while (i < n && (char.IsLetterOrDigit(s[i]) || s[i] == '_')) i++;
                    PhpWord(start, i);
                    continue;
                }
            }

            if (luaFile && kind == CodeChecker.Lua && (char.IsLetter(c) || c == '_') && !IsWord(At(i - 1)))
            {
                var start = i;
                while (i < n && (char.IsLetterOrDigit(s[i]) || s[i] == '_')) i++;
                var before = At(start - 1);
                // t.end、obj:end() 这种是名字（Lua 里其实也不许，但别因此报错）
                if (!(before == '.' && At(start - 2) != '.') && !(before == ':' && At(start - 2) != ':')) LuaWord(start, i);
                continue;
            }

            // TypeScript：} 后面换了行再出现的 / 是新的一句的开头，是正则
            if (kind == CodeChecker.TypeScript && c == '/' && !regexOk && AfterBlockEnd(i)) regexOk = true;

            // 字符串、字符
            skip = Literal(i, ref regexOk);
            if (Failed) return n;
            if (skip > i) { i = skip; regexOk = false; continue; }

            if (kind == CodeChecker.Php && c == '?' && At(i + 1) == '>')
            {
                // ?> 相当于一个分号：( 和 [ 不能跨到下一段 <?php 里（只有 { 可以）
                var (top, topAt) = br.Top;
                if (top is '(' or '[')
                {
                    Fail(topAt, 1, $"这个 {top} 没有关上：到 ?> 时还没有对应的 {Brackets.CloserOf(top)}");
                    return n;
                }
                closedByBrace = false;
                return i;       // 回到 HTML
            }

            if (c is '(' or '[' or '{')
            {
                if (kind == CodeChecker.TypeScript && c == '(') tsParens.Add(KeywordBefore(i));
                br.Open(c, i);
                i++;
                regexOk = true;
                continue;
            }
            if (c is ')' or ']' or '}')
            {
                if (!br.Close(c, i)) { error = br.Error; return n; }
                i++;
                regexOk = false;
                if (kind == CodeChecker.TypeScript && c == ')' && tsParens.Count > 0)
                {
                    // if (…) /re/.test(x)：条件后面的 / 是正则
                    regexOk = tsParens[^1];
                    tsParens.RemoveAt(tsParens.Count - 1);
                }
                if (kind == CodeChecker.Php && c == ')' && phpAltState == 2 && br.Depth == phpAltDepth) phpAltState = 3;
                continue;
            }

            if (kind == CodeChecker.TypeScript)
            {
                if (IsWord(c))
                {
                    var start = i;
                    while (i < n && IsWord(s[i])) i++;
                    // net.in / 2、stats.new / 3：点后面的是属性名，不是关键字
                    regexOk = PrevNonSpace(start) != '.' && s.AsSpan(start, i - start) is "return" or "typeof" or "instanceof" or "in" or "of"
                        or "new" or "delete" or "void" or "throw" or "case" or "do" or "else" or "yield" or "await" or "default";
                    continue;
                }
                if ((c == '+' || c == '-') && At(i + 1) == c)
                {
                    // a++ / 2：++ 后面的 / 是除号
                    i += 2;
                    regexOk = false;
                    continue;
                }
                if (c == '!' && (IsWord(At(i - 1)) || At(i - 1) is ')' or ']') && At(i + 1) != '=')
                {
                    // this.width! / 2：紧跟在名字后面的 ! 是“不会是 null”，后面的 / 是除号
                    i++;
                    regexOk = false;
                    continue;
                }
                if (!char.IsWhiteSpace(c)) regexOk = c is not ('.' or '\'' or '"' or '`');
            }
            i++;
        }
        closedByBrace = false;
        return n;
    }

    bool LineStart(int i)
    {
        for (var k = i - 1; k >= 0 && s[k] != '\n'; k--)
            if (s[k] != ' ' && s[k] != '\t') return false;
        return true;
    }

    /// <summary>这一行的缩进宽度（Tab 算 4 格）。</summary>
    int IndentOf(int at)
    {
        var k = at;
        while (k > 0 && s[k - 1] != '\n') k--;
        var width = 0;
        for (; k < n && s[k] is ' ' or '\t'; k++) width = s[k] == '\t' ? (width / 4 + 1) * 4 : width + 1;
        return width;
    }

    /// <summary>i 前面第一个不是空白的字符（没有时是 '\0'）。</summary>
    char PrevNonSpace(int i)
    {
        var k = i - 1;
        while (k >= 0 && char.IsWhiteSpace(s[k])) k--;
        return k >= 0 ? s[k] : '\0';
    }

    /// <summary>C# 插值的格式部分 {x:N2}：一直到 }。字符串先结束了（或者换行了）就是少了 }，返回那里、closedByBrace 为 false。</summary>
    int FormatClause(int i, bool verbatim)
    {
        closedByBrace = false;
        for (var k = i + 1; k < n; k++)
        {
            var ch = s[k];
            if (ch == '}') { closedByBrace = true; return k + 1; }
            if (ch == '"')
            {
                if (verbatim && At(k + 1) == '"') { k++; continue; }
                return k;
            }
            if (!verbatim && ch == '\\') { k++; continue; }
            if (!verbatim && ch is '\n' or '\r') return k;
        }
        return n;
    }

    /// <summary>i 处是注释的话，返回注释后面的位置；不是返回 i。注释没结束时记错。</summary>
    int Comment(int i)
    {
        var c = s[i];
        var next = At(i + 1);
        switch (kind)
        {
            case CodeChecker.Sql:
                if (c == '-' && next == '-') return LineEnd(i);
                // MySQL：# 到行末都是注释；PostgreSQL 的 #>、#>>、#- 是运算符
                if (c == '#' && (mysql || LineStart(i) && next is not ('>' or '-'))) return LineEnd(i);
                break;
            case CodeChecker.Lua:
                if (c == '-' && next == '-')
                {
                    var level = LongBracket(i + 2);
                    if (level >= 0) return LongClose(i, i + 2 + level + 2, level, "注释");
                    return LineEnd(i);
                }
                return i;
            case CodeChecker.Nginx:
                if (c == '#' && (i == 0 || s[i - 1] is ' ' or '\t' or '\n' or '\r' or ';' or '{' or '}')) return LineEnd(i);
                return i;
            case CodeChecker.Php:
                if (c == '#' && next != '[' || c == '/' && next == '/')
                {
                    // PHP 的单行注释在 ?> 处就结束了
                    var k = i;
                    while (k < n && s[k] != '\n' && !(s[k] == '?' && At(k + 1) == '>')) k++;
                    return k;
                }
                break;
            case CodeChecker.Css:
                // CSS 没有 // 注释：这种行里的引号配不上时，直接说是 // 的问题
                if (c == '/' && next == '/' && LineStart(i) && !QuotesClosedOnLine(i + 2))
                {
                    Fail(i, 2, "CSS 不支持 // 注释（要写成 /* … */）");
                    return n;
                }
                break;
            case CodeChecker.Scss:
                if (c == '/' && next == '/' && (i == 0 || s[i - 1] != ':')) return LineEnd(i);
                break;
            default:
                if (c == '/' && next == '/')
                {
                    var end = LineEnd(i);
                    // C / C++ 先接续行再去注释：// 注释的行末有 \，下一行也成了注释
                    if (kind == CodeChecker.CLike)
                    {
                        var slash = SpliceBefore(end);
                        if (slash > i + 1 && NextLineHasCode(end))
                        {
                            Fail(slash, 1, "这行注释末尾的 \\ 会把下一行也接进注释里（下一行的代码不会生效）");
                            return n;
                        }
                    }
                    return end;
                }
                break;
        }
        if (c == '/' && next == '*')
        {
            // Rust 和 PostgreSQL 的 /* */ 可以套着写
            if (kind == CodeChecker.Rust || kind == CodeChecker.Sql && !mysql)
            {
                var depth = 0;
                for (var k = i; k < n - 1; k++)
                {
                    if (s[k] == '/' && s[k + 1] == '*') { depth++; k++; }
                    else if (s[k] == '*' && s[k + 1] == '/') { if (--depth == 0) return k + 2; k++; }
                }
                Fail(i, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */");
                return n;
            }
            var close = s.IndexOf("*/", i + 2, StringComparison.Ordinal);
            if (close < 0) { Fail(i, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */"); return n; }
            return close + 2;
        }
        return i;
    }

    int LineEnd(int i)
    {
        if (i >= n) return n;
        var k = s.IndexOf('\n', i, n - i);
        return k < 0 ? n : k;
    }

    /// <summary>这一行（end 是行末的换行）以 \ 结尾（后面可以有空格）的话返回 \ 的位置，否则 -1。</summary>
    int SpliceBefore(int end)
    {
        if (end >= n) return -1;
        var k = end - 1;
        while (k >= 0 && s[k] is '\r' or ' ' or '\t') k--;
        return k >= 0 && s[k] == '\\' ? k : -1;
    }

    bool NextLineHasCode(int end)
    {
        var k = end + 1;
        while (k < n && s[k] is ' ' or '\t') k++;
        if (k >= n || s[k] is '\n' or '\r') return false;
        return !(s[k] == '/' && At(k + 1) is '/' or '*');
    }

    /// <summary>从 k 到行末，引号都配得上（单引号、双引号，\ 转义）。</summary>
    bool QuotesClosedOnLine(int k)
    {
        var end = LineEnd(k);
        while (k < end)
        {
            if (s[k] is '"' or '\'')
            {
                var close = QuoteEndOnLine(k);
                if (close < 0) return false;
                k = close;
                continue;
            }
            k++;
        }
        return true;
    }

    /// <summary>k 处的引号在这一行里的另一半后面的位置；这一行里找不到返回 -1。</summary>
    int QuoteEndOnLine(int k)
    {
        var quote = s[k];
        for (var p = k + 1; p < n && s[p] is not ('\n' or '\r'); p++)
        {
            if (s[p] == '\\') { p++; continue; }
            if (s[p] == quote) return p + 1;
        }
        return -1;
    }

    /// <summary>C / C++ / C# 的 # 指令行。#if 0 那一段跳过；#if 的 #else / #elif 分支也跳过（只看第一个分支，免得两个分支各开一个 { 被当成少了 }）。</summary>
    int Directive(int i)
    {
        var end = DirectiveEnd(i);
        if (Failed) return n;
        var word = DirectiveWord(i);
        switch (word)
        {
            case "if" or "ifdef" or "ifndef":
                ifs.Add(i);
                if (word == "if" && IsZero(i)) return SkipBranch(end, stopAtElse: true);
                return end;
            case "else" or "elif" or "elifdef" or "elifndef":
                if (ifs.Count == 0) { Fail(i, word.Length + 1, $"这个 #{word} 前面没有对应的 #if"); return n; }
                return SkipBranch(end, stopAtElse: false);
            case "endif":
                if (ifs.Count == 0) { Fail(i, 6, "多了一个 #endif：前面没有对应的 #if"); return n; }
                ifs.RemoveAt(ifs.Count - 1);
                return end;
            case "region" when kind == CodeChecker.CSharp:
                regions.Add(i);
                return end;
            case "endregion" when kind == CodeChecker.CSharp:
                if (regions.Count == 0) { Fail(i, 10, "多了一个 #endregion：前面没有对应的 #region"); return n; }
                regions.RemoveAt(regions.Count - 1);
                return end;
        }
        return end;
    }

    /// <summary>
    /// 指令行到哪里结束：行末的 \ 接着下一行（C / C++ 里 \ 和换行之间有空格也算，和 gcc 一样）。
    /// C / C++ 的指令行里也可以有注释：/* 可以一直到后面几行，// 到行末；引号里的 /* 不算。
    /// </summary>
    int DirectiveEnd(int i)
    {
        var c99 = kind == CodeChecker.CLike;
        var k = i;
        var rest = false;           // 这一行剩下的不用看了（// 注释，或者配不上的引号）
        while (k < n && s[k] != '\n')
        {
            var c = s[k];
            if (c == '\\')
            {
                var p = k + 1;
                if (c99) while (p < n && s[p] is ' ' or '\t') p++;
                if (At(p) == '\n') { k = p + 1; continue; }
                if (At(p) == '\r' && At(p + 1) == '\n') { k = p + 2; continue; }
            }
            if (c99 && !rest)
            {
                if (c == '/' && At(k + 1) == '/') { rest = true; k += 2; continue; }
                if (c == '/' && At(k + 1) == '*')
                {
                    var close = s.IndexOf("*/", k + 2, StringComparison.Ordinal);
                    if (close < 0) { Fail(k, 2, "注释没有结束：这个 /* 一直到最后都没有对应的 */"); return n; }
                    k = close + 2;
                    continue;
                }
                if (c is '"' or '\'')
                {
                    // #error don't …：这一行里配不上的引号当普通字符，后面也不再找注释
                    var close = QuoteEndOnLine(k);
                    if (close < 0) rest = true;
                    else { k = close; continue; }
                }
            }
            k++;
        }
        return k;
    }

    string DirectiveWord(int i)
    {
        var k = i + 1;
        while (k < n && s[k] is ' ' or '\t') k++;
        var start = k;
        while (k < n && char.IsLetter(s[k])) k++;
        return s[start..k];
    }

    /// <summary>#if 0、#if (0)、#if false、#elif 0：这一段不会编译。</summary>
    bool IsZero(int i)
    {
        var k = i + 1;
        while (k < n && s[k] is ' ' or '\t') k++;
        while (k < n && char.IsLetter(s[k])) k++;
        while (k < n && s[k] is ' ' or '\t' or '(') k++;
        return At(k) == '0' && !IsWord(At(k + 1)) || Has(k, "false") && !IsWord(At(k + 5));
    }

    /// <summary>跳过一个 #if 分支：到同一层的 #endif（stopAtElse 时也停在 #else 和条件不是 0 的 #elif，接着看那个分支）。</summary>
    int SkipBranch(int i, bool stopAtElse)
    {
        var depth = 0;
        while (i < n)
        {
            Tick();
            var lineEnd = LineEnd(i);
            var k = i;
            while (k < lineEnd && s[k] is ' ' or '\t' or '\n' or '\r') k++;
            if (k < lineEnd && s[k] == '#')
            {
                var word = DirectiveWord(k);
                if (word is "if" or "ifdef" or "ifndef") depth++;
                else if (word == "endif")
                {
                    if (depth == 0)
                    {
                        if (ifs.Count > 0) ifs.RemoveAt(ifs.Count - 1);
                        return DirectiveEnd(k);
                    }
                    depth--;
                }
                else if (depth == 0 && stopAtElse && (word == "else" || word == "elif" && !IsZero(k))) return DirectiveEnd(k);
            }
            i = lineEnd + 1;
        }
        return n;
    }
}
