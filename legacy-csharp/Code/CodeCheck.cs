using System.Text.RegularExpressions;
using Acornima;
using YamlDotNet.Core;
using JsParser = Acornima.Parser;
using YamlParser = YamlDotNet.Core.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

/// <summary>查代码的语法错误。只读文字、不运行任何东西，也不连网。</summary>
public static partial class CodeCheck
{
    /// <summary>超过这么长的文字不检查（查一遍会太慢）。</summary>
    public const int MaxLength = 4 * 1024 * 1024;

    /// <summary>一次检查最多等这么久；超过就不等了，当作“没有检查”（检查线程收到取消，在下一个检查点自己停下）。</summary>
    public static TimeSpan Budget = TimeSpan.FromSeconds(6);

    /// <summary>同时最多有几个检查线程（包括超时了还没停下来的）；再多就这次先不查，免得越积越多占满 CPU。</summary>
    public static int MaxRunning = 3;

    static int running;

    /// <summary>
    /// 查一段文字。在后台线程上调用；用一个栈很大的线程跑，嵌套太深时报“嵌套太深”而不是把程序撑垮。
    /// 查不了（出了意外、太慢、取消了）时返回 Note 说明，不抛出来。
    /// </summary>
    public static CodeCheckResult Run(CodeLanguage language, string text, CancellationToken cancel = default)
    {
        if (language == null || language.Checker == CodeChecker.None) return CodeCheckResult.Clean;
        text ??= "";
        if (text.Length > MaxLength) return CodeCheckResult.Skipped("文件太大，没有检查语法");
        // 开头的 BOM（可能不止一个）去掉再查，位置再挪回来
        var bom = 0;
        while (bom < text.Length && text[bom] == '﻿') bom++;
        if (bom == 0) return RunOnce(language, text, cancel);
        var original = text;
        var inner = RunOnce(language, text[bom..], cancel);
        return inner with
        {
            Issues = inner.Issues.Select(x => CodeIssue.At(original, x.Offset + bom, x.Length, x.Message, x.Sure)).ToArray()
        };
    }

    static CodeCheckResult RunOnce(CodeLanguage language, string text, CancellationToken cancel)
    {
        if (cancel.IsCancellationRequested) return CodeCheckResult.Clean;
        if (Interlocked.Increment(ref running) > MaxRunning)
        {
            Interlocked.Decrement(ref running);
            return CodeCheckResult.Skipped("前面的检查还没结束，这次先不检查语法");
        }
        var stop = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        var token = stop.Token;
        CodeCheckResult result = null;
        Exception failure = null;
        Thread worker;
        try
        {
            worker = new Thread(() =>
            {
                try { result = RunHere(language, text, token); }
                catch (OperationCanceledException) { result = CodeCheckResult.Clean; }
                catch (Exception ex) { failure = ex; }
                finally
                {
                    Interlocked.Decrement(ref running);
                    stop.Dispose();
                }
            }, 64 * 1024 * 1024) { IsBackground = true, Name = "code-check" };
            worker.Start();
        }
        catch
        {
            Interlocked.Decrement(ref running);
            stop.Dispose();
            throw;
        }

        var clock = System.Diagnostics.Stopwatch.StartNew();
        while (!worker.Join(40))
        {
            var late = Budget != Timeout.InfiniteTimeSpan && clock.Elapsed > Budget;
            if (!cancel.IsCancellationRequested && !late) continue;
            try { stop.Cancel(); } catch (ObjectDisposedException) { }
            if (worker.Join(0)) break;      // 刚好查完了
            return cancel.IsCancellationRequested ? CodeCheckResult.Clean
                : CodeCheckResult.Skipped($"这个文件查起来太慢（超过 {Budget.TotalSeconds:0} 秒），这次没有检查语法");
        }
        if (failure is InsufficientExecutionStackException) return CodeCheckResult.Skipped("嵌套太深，没有检查语法");
        if (failure is RegexMatchTimeoutException) return CodeCheckResult.Skipped("这个文件查起来太慢，这次没有检查语法");
        if (failure != null) return CodeCheckResult.Skipped("这次没能检查语法（" + failure.GetType().Name + "）");
        return result ?? CodeCheckResult.Clean;
    }

    /// <summary>
    /// 递归的检查函数每进一层先调这个：栈快用完时抛 InsufficientExecutionStackException（能接住，报“嵌套太深”），
    /// 而不是 StackOverflow（接不住，整个程序会被系统关掉）。
    /// </summary>
    internal static void Deeper() => System.Runtime.CompilerServices.RuntimeHelpers.EnsureSufficientExecutionStack();

    static CodeCheckResult RunHere(CodeLanguage language, string text, CancellationToken cancel) => language.Checker switch
    {
        CodeChecker.Json => JsonFile(text, comments: false),
        CodeChecker.JsonComments => JsonFile(text, comments: true),
        CodeChecker.JsonLines => JsonLines(text, cancel),
        CodeChecker.Xml => Xml(text),
        CodeChecker.Yaml => Yaml(text, cancel),
        CodeChecker.JavaScript => JavaScript(text),
        CodeChecker.Python => CodeCheckResult.One(PythonCheck.Check(text, cancel)),
        CodeChecker.Shell => Shell(language, text, cancel),
        _ => GenericCheck.Run(language.Checker, text, cancel),
    };

    /// <summary>整段文字是不是一份合法的 JSON（comments = true 时允许注释和最后的逗号）。用来认没有扩展名的文件。</summary>
    public static bool LooksLikeJson(string text, bool comments = true)
    {
        if (string.IsNullOrWhiteSpace(text) || text.Length > MaxLength) return false;
        try { return JsonScan.Check(text, 0, text.Length, comments) == null; }
        catch { return false; }
    }

    // ───────────────────────── Shell 的几种变体 ─────────────────────────

    // crontab 一行开头的时间：5 段（分 时 日 月 周），或者 @reboot、@daily 这样的一段
    static readonly Regex CronTime = new(@"^[ \t]*(?:@[A-Za-z]+|[\d*][^\s]*(?:[ \t]+\S+){4})(?=[ \t])", RegexOptions.CultureInvariant);
    // 时间后面的第一个词（系统 crontab 里是用户名）和它后面的词
    static readonly Regex CronUser = new(@"\G[ \t]+([A-Za-z_][\w.-]*)[ \t]+(\S+)", RegexOptions.CultureInvariant);
    static readonly HashSet<string> ShellWords = new(StringComparer.Ordinal)
    {
        "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "select", "function", "time", "in", "coproc",
    };
    static readonly HashSet<string> ShellClosers = new(StringComparer.Ordinal) { "then", "else", "elif", "fi", "do", "done", "esac", "in", "}", "]]", ";;" };
    static readonly Regex UnescapedPercent = new(@"(?<!\\)%", RegexOptions.CultureInvariant);

    static CodeCheckResult Shell(CodeLanguage language, string text, CancellationToken cancel)
    {
        var issue = ShellCheck.Check(ShellText(language, text), cancel);
        if (issue != null && language.Id == "crontab")
        {
            // 这一行里有没加 \ 的 %：cron 在那里就把命令截断了，多半就是出错的原因
            var start = issue.Offset <= 0 ? 0 : text.LastIndexOf('\n', Math.Min(issue.Offset, text.Length) - 1) + 1;
            var end = text.IndexOf('\n', start);
            if (UnescapedPercent.IsMatch(end < 0 ? text[start..] : text[start..end]))
                issue = issue with { Message = issue.Message + "（crontab 里没加 \\ 的 % 会被当成换行，命令到那里就断了，要写成 \\%）" };
        }
        return CodeCheckResult.One(issue);
    }

    /// <summary>
    /// 交给 Shell 检查之前，把不是 shell 语法的部分换成同样长的空白（位置不变）：
    /// Bats 的 @test "名字" { 换成 f() {；crontab 每行的时间、用户名、% 后面的输入换成空格，只留下命令。
    /// </summary>
    static string ShellText(CodeLanguage language, string text)
    {
        if (text.Contains("@test", StringComparison.Ordinal)) text = BatsTests(text);
        if (language.Id != "crontab") return text;
        var chars = text.ToCharArray();
        for (var start = 0; start < text.Length;)
        {
            var end = text.IndexOf('\n', start);
            if (end < 0) end = text.Length;
            var line = text[start..end];
            var time = CronTime.Match(line);
            if (time.Success)
            {
                var command = time.Length;
                // 时间后面跟着用户名（/etc/crontab、/etc/cron.d 的写法）时也去掉。
                // 第一个词是 if、for 这类，或者第二个词是 then、done、|、; 这类时，第一个词只能是命令，不去掉
                var user = CronUser.Match(line, command);
                if (user.Success && !ShellWords.Contains(user.Groups[1].Value) && !ShellClosers.Contains(user.Groups[2].Value)
                    && "|&;)".IndexOf(user.Groups[2].Value[0]) < 0)
                    command = user.Groups[1].Index + user.Groups[1].Length;
                // 命令里第一个没有 \ 的 % 后面是给命令的输入（cron 自己处理，不交给 shell）
                var percent = command;
                while ((percent = line.IndexOf('%', percent)) > 0 && line[percent - 1] == '\\') percent++;
                var stop = percent > 0 ? percent : line.Length;
                for (var k = 0; k < line.Length; k++)
                    if ((k < command || k >= stop) && line[k] != '\r') chars[start + k] = ' ';
            }
            start = end + 1;
        }
        return new string(chars);
    }

    /// <summary>
    /// Bats 测试文件里的 @test "名字" {：bats 运行前会把它改写成函数。
    /// 一行（前面可以有空白）以“@test 空白”开头、以“空白 {”结尾时，把 @test 到 { 前面那段空白之前的部分换成同样长的 f()。
    /// </summary>
    static string BatsTests(string text)
    {
        char[] chars = null;
        for (var start = 0; start < text.Length;)
        {
            var end = text.IndexOf('\n', start);
            if (end < 0) end = text.Length;
            var i = start;
            while (i < end && text[i] is ' ' or '\t') i++;
            if (i + 5 < end && string.CompareOrdinal(text, i, "@test", 0, 5) == 0 && text[i + 5] is ' ' or '\t')
            {
                var last = end;
                if (last > i && text[last - 1] == '\r') last--;
                while (last > i && text[last - 1] is ' ' or '\t') last--;
                if (last > i && text[last - 1] == '{')
                {
                    var stop = last - 1;
                    while (stop > i && text[stop - 1] is ' ' or '\t') stop--;
                    if (stop < last - 1 && stop >= i + 6)
                    {
                        chars ??= text.ToCharArray();
                        for (var k = i; k < stop; k++) chars[k] = k - i < 3 ? "f()"[k - i] : ' ';
                    }
                }
            }
            start = end + 1;
        }
        return chars == null ? text : new string(chars);
    }

    // ───────────────────────── 位置 ─────────────────────────

    // 换行：\n、\r\n，还有单独的 \r（老式 Mac 的写法；编辑器和 XML 解析器都把它当换行）
    static readonly char[] Breaks = { '\n', '\r' };

    public static (int line, int column) LineColumn(string text, int offset)
    {
        int line = 1, start = 0;
        for (var i = 0; i < offset && i < text.Length; i++)
        {
            var c = text[i];
            if (c == '\n' || c == '\r' && (i + 1 >= text.Length || text[i + 1] != '\n')) { line++; start = i + 1; }
        }
        return (line, offset - start + 1);
    }

    /// <summary>第 line 行（从 1 数）第 column 列（从 1 数）在文字里的位置。</summary>
    public static int OffsetOf(string text, long line, long column)
    {
        var offset = 0;
        for (var l = 1; l < line && offset < text.Length; l++)
        {
            var next = text.IndexOfAny(Breaks, offset);
            if (next < 0) return text.Length;
            offset = text[next] == '\r' && next + 1 < text.Length && text[next + 1] == '\n' ? next + 2 : next + 1;
        }
        var lineEnd = text.IndexOfAny(Breaks, offset);
        if (lineEnd < 0) lineEnd = text.Length;
        return (int)Math.Clamp(offset + Math.Max(0, column - 1), offset, lineEnd);
    }

    /// <summary>标红的长度：一个字符；在行尾或文件末尾时标前面那个字符，免得什么都看不见。</summary>
    internal static (int offset, int length) Mark(string text, int offset)
    {
        offset = Math.Clamp(offset, 0, text.Length);
        if (offset < text.Length && text[offset] != '\n' && text[offset] != '\r') return (offset, 1);
        var back = offset;
        while (back > 0 && char.IsWhiteSpace(text[back - 1])) back--;
        return back > 0 ? (back - 1, 1) : (offset, 0);
    }

    internal static string Show(char c) => c switch
    {
        '\t' => "Tab",
        '\n' or '\r' => "换行",
        ' ' => "空格",
        _ when char.IsControl(c) => $"控制字符 U+{(int)c:X4}",
        _ => $"“{c}”",
    };

    // ───────────────────────── JSON Lines ─────────────────────────

    static CodeCheckResult JsonFile(string text, bool comments)
    {
        var issue = JsonScan.Check(text, 0, text.Length, comments, out var tooDeep);
        return tooDeep ? CodeCheckResult.Skipped("嵌套太深（超过 1000 层），没有检查语法") : CodeCheckResult.One(issue);
    }

    static CodeCheckResult JsonLines(string text, CancellationToken cancel)
    {
        var issues = new List<CodeIssue>();
        var deep = false;
        var start = 0;
        while (start <= text.Length && issues.Count < 20)
        {
            cancel.ThrowIfCancellationRequested();
            var end = text.IndexOf('\n', start);
            if (end < 0) end = text.Length;
            var issue = JsonScan.Check(text, start, end, comments: false, out var tooDeep, oneLine: true);
            if (tooDeep) deep = true;
            else if (issue != null) issues.Add(issue);
            start = end + 1;
        }
        return new CodeCheckResult(issues, issues.Count >= 20 ? "错误太多，只列出前 20 行" : deep ? "有的行嵌套太深（超过 1000 层），那几行没有检查" : "");
    }
}
