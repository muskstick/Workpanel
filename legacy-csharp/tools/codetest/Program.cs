using System.Text;
using ICSharpCode.AvalonEdit.Document;
using ICSharpCode.AvalonEdit.Highlighting;

namespace Workpanel;

/// <summary>
/// codetest check &lt;文件…&gt; [--lang id]        查几个文件，打出每个文件的结果
/// codetest expect &lt;文件夹&gt;                    文件夹里每个文件名带 .ok. 的应当没错、带 .bad. 的应当有错（.bad.L7. 还要求错在第 7 行）
/// codetest scan &lt;文件夹&gt; [--ext .py,.sh] [--max N]   查一大批（应当都是好的）文件，列出报了错的
/// codetest mutate &lt;文件夹&gt; [--ext …] [--max N]      把好文件故意改坏一处，看查不查得出来
/// codetest tokens &lt;文件&gt; [--lang id | --xshd 规则文件]   每一行每个词上的是哪一类颜色
/// codetest rules                                检查所有上色规则能不能读、每种颜色归到了哪一类
/// </summary>
static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        Console.OutputEncoding = new UTF8Encoding(false);
        if (args.Length == 0) { Console.WriteLine("usage: check | expect | scan | mutate | tokens | rules"); return 2; }
        var rest = args.Skip(1).ToList();
        string Option(string name)
        {
            var at = rest.IndexOf(name);
            if (at < 0 || at + 1 >= rest.Count) return null;
            var value = rest[at + 1];
            rest.RemoveRange(at, 2);
            return value;
        }
        var lang = Option("--lang");
        var xshd = Option("--xshd");
        var ext = Option("--ext")?.Split(',', StringSplitOptions.RemoveEmptyEntries).Select(e => e.StartsWith('.') ? e : "." + e).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var max = int.TryParse(Option("--max"), out var m) ? m : int.MaxValue;
        // 量速度时不能让检查自己超时放弃（那样慢的文件就看不出来了）；--budget 秒数 可以试一下工作台里的超时
        CodeCheck.Budget = double.TryParse(Option("--budget"), out var budget) ? TimeSpan.FromSeconds(budget) : Timeout.InfiniteTimeSpan;
        CodeCheck.MaxRunning = int.MaxValue;
        return args[0] switch
        {
            "check" => Check(rest, lang),
            "expect" => Expect(rest[0], lang),
            "scan" => Scan(rest[0], ext, max, lang),
            "mutate" => Mutate(rest[0], ext, max, lang),
            "tokens" => Tokens(rest[0], lang, xshd),
            "tokendump" => TokenDump(rest, Option("--out")),
            "hlbench" => HlBench(rest[0], int.TryParse(Option("--n"), out var n) ? n : 20000,
                double.TryParse(Option("--cap"), out var cap) ? cap : 3, double.TryParse(Option("--report"), out var report) ? report : 0.2,
                int.TryParse(Option("--from"), out var from) ? from : 0),
            "hlexport" => HlExport(rest[0], rest[1]),
            "rules" => Rules(),
            "fuzz" => Fuzz(rest[0]),
            _ => 2,
        };
    }

    static string Read(string path) => File.ReadAllText(path, Encoding.UTF8).Replace("\r\n", "\n");

    static CodeLanguage LanguageOf(string path, string text, string lang) =>
        lang != null ? CodeLanguages.ById(lang) : CodeLanguages.Detect(path.Replace('\\', '/'), text);

    static int Check(List<string> files, string lang)
    {
        var bad = 0;
        foreach (var file in files)
        {
            var text = Read(file);
            var language = LanguageOf(file, text, lang);
            var result = CodeCheck.Run(language, text);
            if (result.Issues.Count == 0)
                Console.WriteLine($"{file} [{language.Id}] OK{(result.Note.Length > 0 ? " (" + result.Note + ")" : "")}");
            foreach (var issue in result.Issues)
            {
                bad++;
                Console.WriteLine($"{file} [{language.Id}] {issue.Line}:{issue.Column} {(issue.Sure ? "ERROR" : "MAYBE")} {issue.Message}");
            }
        }
        return bad > 0 ? 1 : 0;
    }

    /// <summary>名字里带 .ok. 的文件应当没错；带 .bad. 的应当有错，带 .bad.L数字. 的还要错在那一行。</summary>
    static int Expect(string folder, string lang)
    {
        int pass = 0, fail = 0;
        foreach (var file in Directory.EnumerateFiles(folder, "*", SearchOption.AllDirectories).OrderBy(f => f, StringComparer.Ordinal))
        {
            var name = Path.GetFileName(file);
            var ok = name.Contains(".ok.");
            var bad = name.Contains(".bad.");
            if (!ok && !bad) continue;
            var text = Read(file);
            // 名字里的 .ok. / .bad.L7. 不算扩展名：用去掉这些之后的名字认语言
            var clean = System.Text.RegularExpressions.Regex.Replace(name, @"\.(ok|bad(\.L\d+)?)(\.\d+)?(?=\.)", "");
            var language = LanguageOf(Path.Combine(Path.GetDirectoryName(file) ?? "", clean), text, lang);
            var line = System.Text.RegularExpressions.Regex.Match(name, @"\.bad\.L(\d+)\.");
            // 同一份文字用 Linux 换行（\n）和 Windows 换行（\r\n）各查一遍：编辑框里两种都会有
            string verdict = null;
            CodeCheckResult result = null;
            foreach (var (variant, body) in new[] { ("LF", text), ("CRLF", text.Replace("\n", "\r\n")) })
            {
                result = CodeCheck.Run(language, body);
                if (ok && result.Issues.Count > 0) verdict = $"expected no error, got {result.Issues[0]} ({variant})";
                else if (bad && result.Issues.Count == 0) verdict = $"expected an error, got none{(result.Note.Length > 0 ? " (" + result.Note + ")" : "")} ({variant})";
                else if (bad && line.Success && result.Issues[0].Line != int.Parse(line.Groups[1].Value))
                    verdict = $"expected the error on line {line.Groups[1].Value}, got {result.Issues[0]} ({variant})";
                if (verdict != null) break;
            }
            if (verdict == null)
            {
                pass++;
                Console.WriteLine($"PASS {name} [{language.Id}]{(result.Issues.Count > 0 ? " " + result.Issues[0] : "")}");
            }
            else
            {
                fail++;
                Console.WriteLine($"FAIL {name} [{language.Id}] {verdict}");
            }
        }
        Console.WriteLine($"expect: {pass} passed, {fail} failed");
        return fail > 0 ? 1 : 0;
    }

    static IEnumerable<string> Files(string folder, HashSet<string> ext) =>
        Directory.EnumerateFiles(folder, "*", new EnumerationOptions { RecurseSubdirectories = true, IgnoreInaccessible = true, AttributesToSkip = FileAttributes.ReparsePoint })
            .Where(f => ext == null || ext.Contains(Path.GetExtension(f)))
            .Where(f => new FileInfo(f).Length < 2_000_000);

    static int Scan(string folder, HashSet<string> ext, int max, string lang)
    {
        var counts = new Dictionary<string, (int files, int flagged)>();
        var shown = 0;
        foreach (var file in Files(folder, ext))
        {
            string text;
            try { text = Read(file); } catch { continue; }
            if (text.Contains('\0')) continue;
            var language = LanguageOf(file, text, lang);
            if (language.Checker == CodeChecker.None) continue;
            var result = CodeCheck.Run(language, text);
            var (files, flagged) = counts.GetValueOrDefault(language.Id);
            counts[language.Id] = (files + 1, flagged + (result.Issues.Count > 0 ? 1 : 0));
            if (result.Issues.Count > 0 && shown++ < max)
                Console.WriteLine($"{file} [{language.Id}] {result.Issues[0]}");
        }
        foreach (var (id, (files, flagged)) in counts.OrderBy(p => p.Key))
            Console.WriteLine($"summary {id}: {files} files, {flagged} flagged");
        return 0;
    }

    static int Mutate(string folder, HashSet<string> ext, int max, string lang)
    {
        int tried = 0, caught = 0, shown = 0;
        var perKind = new Dictionary<string, (int tried, int caught)>();
        var random = new Random(12345);
        foreach (var file in Files(folder, ext))
        {
            string text;
            try { text = Read(file); } catch { continue; }
            if (text.Contains('\0')) continue;
            var language = LanguageOf(file, text, lang);
            if (language.Checker == CodeChecker.None) continue;
            if (CodeCheck.Run(language, text).Issues.Count > 0) continue;       // 本来就报错的不算
            foreach (var (kind, mutant) in Mutants(text, language, random))
            {
                tried++;
                var found = CodeCheck.Run(language, mutant).Issues.Count > 0;
                if (found) caught++;
                var (t, c) = perKind.GetValueOrDefault(kind);
                perKind[kind] = (t + 1, c + (found ? 1 : 0));
                if (!found && shown++ < max) Console.WriteLine($"MISSED {kind} in {file}");
            }
        }
        foreach (var (kind, (t, c)) in perKind.OrderBy(p => p.Key)) Console.WriteLine($"kind {kind}: caught {c}/{t}");
        Console.WriteLine($"mutate: caught {caught}/{tried}");
        return 0;
    }

    /// <summary>每个文件改坏几处：删掉一个右括号、一个引号、一个 fi/done/esac、一个行末冒号。只挑在代码里（不在注释里）的位置——大致挑，挑错了算查不出来。</summary>
    static IEnumerable<(string kind, string text)> Mutants(string text, CodeLanguage language, Random random)
    {
        IEnumerable<(string, string)> Delete(string kind, Func<int, bool> where, int count)
        {
            var spots = Enumerable.Range(0, text.Length).Where(where).ToList();
            for (var k = 0; k < count && spots.Count > 0; k++)
            {
                var at = spots[random.Next(spots.Count)];
                spots.Remove(at);
                yield return (kind, text.Remove(at, 1));
            }
        }
        bool CodeLine(int at)
        {
            var start = text.LastIndexOf('\n', Math.Max(0, at - 1)) + 1;
            var line = text[start..at].TrimStart();
            return !(line.StartsWith('#') || line.StartsWith("//") || line.StartsWith('*') || line.StartsWith("--"));
        }
        foreach (var x in Delete("close-bracket", i => text[i] is ')' or ']' or '}' && CodeLine(i), 2)) yield return x;
        foreach (var x in Delete("quote", i => text[i] is '"' && CodeLine(i), 2)) yield return x;
        if (language.Checker == CodeChecker.Shell)
        {
            var words = System.Text.RegularExpressions.Regex.Matches(text, @"(?<=^|[\s;])(fi|done|esac)(?=$|[\s;)|&])", System.Text.RegularExpressions.RegexOptions.Multiline)
                .Where(w => CodeLine(w.Index)).ToList();
            for (var k = 0; k < 2 && words.Count > 0; k++)
            {
                var w = words[random.Next(words.Count)];
                words.Remove(w);
                yield return ("shell-ender", text.Remove(w.Index, w.Length));
            }
        }
        if (language.Checker == CodeChecker.Python)
        {
            var colons = System.Text.RegularExpressions.Regex.Matches(text, @"^[ \t]*(?:def|class|if|elif|else|for|while|try|except|finally|with)\b[^\n#]*?(:)[ \t]*$", System.Text.RegularExpressions.RegexOptions.Multiline).ToList();
            for (var k = 0; k < 2 && colons.Count > 0; k++)
            {
                var c = colons[random.Next(colons.Count)];
                colons.Remove(c);
                yield return ("python-colon", text.Remove(c.Groups[1].Index, 1));
            }
        }
    }

    static int Tokens(string file, string lang, string xshdPath)
    {
        var text = Read(file);
        var colors = CodeTheme.Resolve(CodeTheme.DefaultPreset, null);
        IHighlightingDefinition definition;
        if (xshdPath != null) definition = CodeHighlighting.FromFile(xshdPath, colors);
        else
        {
            var language = LanguageOf(file, text, lang);
            Console.WriteLine($"language: {language.Id} ({language.Highlight})");
            definition = CodeHighlighting.For(language.Highlight, colors);
        }
        if (definition == null) { Console.WriteLine("no highlighting"); return 1; }
        var document = new TextDocument(text);
        var highlighter = new DocumentHighlighter(document, definition);
        for (var number = 1; number <= document.LineCount; number++)
        {
            var line = highlighter.HighlightLine(number);
            var sb = new StringBuilder();
            foreach (var section in line.Sections.Where(x => x.Color?.Name != null && x.Length > 0))
            {
                var piece = document.GetText(section.Offset, section.Length).Replace("\t", "→");
                if (piece.Length > 40) piece = piece[..40] + "…";
                sb.Append($" [{CodeTheme.CategoryOf(section.Color.Name)}]{piece}");
            }
            Console.WriteLine($"{number,4}:{sb}");
        }
        return 0;
    }

    /// <summary>
    /// 把几个文件夹里每个文件按认出来的语言上色，每一行每个词的颜色类别写到一个文件里（改规则前后各跑一次，比较两个结果）。
    /// 只读给出的文件夹。
    /// </summary>
    static int TokenDump(List<string> folders, string outPath)
    {
        // 每一类一种独一无二的颜色：比的是真正画出来的颜色（没写颜色名的部分程序也会按类别上色，只看名字会漏掉）
        var categories = CodeTheme.Resolve(CodeTheme.DefaultPreset, null).Keys.OrderBy(k => k, StringComparer.Ordinal).ToList();
        var colors = categories.Select((k, i) => (k, c: System.Windows.Media.Color.FromRgb((byte)(i * 7 + 3), 0x5A, 0xA5)))
            .ToDictionary(p => p.k, p => p.c);
        var back = colors.ToDictionary(p => p.Value, p => p.Key);
        using var output = new StreamWriter(outPath ?? "tokens.txt", false, new UTF8Encoding(false));
        var files = folders.SelectMany(f => File.Exists(f) ? new[] { f } : Directory.EnumerateFiles(f, "*", SearchOption.AllDirectories))
            .Where(f => new FileInfo(f).Length <= 400_000).OrderBy(f => f, StringComparer.Ordinal).ToList();
        var count = 0;
        foreach (var file in files)
        {
            string text;
            try { text = Read(file); } catch { continue; }
            if (text.IndexOf('\0') >= 0) continue;          // 二进制文件
            var language = CodeLanguages.Detect(file.Replace('\\', '/'), text);
            if (language.Highlight.Length == 0) continue;
            var definition = CodeHighlighting.For(language.Highlight, colors);
            if (definition == null) continue;
            count++;
            output.WriteLine($"== {file} [{language.Id}]");
            var document = new TextDocument(text);
            var highlighter = new DocumentHighlighter(document, definition);
            for (var number = 1; number <= document.LineCount; number++)
            {
                var line = highlighter.HighlightLine(number);
                var sb = new StringBuilder();
                foreach (var section in line.Sections.Where(x => x.Length > 0))
                {
                    var foreground = section.Color?.Foreground?.GetColor(null);
                    if (foreground == null) continue;       // 不改文字颜色（只是粗体、斜体）
                    var name = back.TryGetValue(foreground.Value, out var category) ? category : foreground.Value.ToString();
                    sb.Append($" [{name}]{section.Offset - line.DocumentLine.Offset}+{section.Length}");
                }
                output.WriteLine($"{number}:{sb}");
            }
        }
        Console.WriteLine($"tokendump: {count} files");
        return 0;
    }

    /// <summary>
    /// 上色规则的速度：自己造很多种很长的一行（转义很多的字符串、一长串数字、空白、括号……），一行一行计时。
    /// 超过 cap 秒的算卡死：打出 HANG #序号 后退出（退出码 10），从 --from 序号+1 接着测。
    /// rules：.xshd 文件，或者规则的名字（用编进程序里的）。
    /// </summary>
    static int HlBench(string rules, int n, double cap, double report, int from)
    {
        var colors = CodeTheme.Resolve(CodeTheme.DefaultPreset, null);
        var definition = File.Exists(rules) ? CodeHighlighting.FromFile(rules, colors) : CodeHighlighting.For(rules, colors);
        if (definition == null) { Console.WriteLine("no such rules: " + rules); return 2; }
        var cases = BenchCases(n).ToList();
        var worst = 0.0;
        var worstName = "";
        for (var k = from; k < cases.Count; k++)
        {
            var (name, line) = cases[k];
            var clock = System.Diagnostics.Stopwatch.StartNew();
            var task = Task.Run(() =>
            {
                var document = new TextDocument(line);
                var highlighter = new DocumentHighlighter(document, definition);
                for (var i = 1; i <= document.LineCount; i++) highlighter.HighlightLine(i);
            });
            if (!task.Wait(TimeSpan.FromSeconds(cap)))
            {
                Console.WriteLine($"HANG #{k} {name} (over {cap} s)");
                Console.Out.Flush();
                Environment.Exit(10);
            }
            var seconds = clock.Elapsed.TotalSeconds;
            if (seconds > worst) (worst, worstName) = (seconds, name);
            if (seconds >= report) Console.WriteLine($"SLOW #{k} {seconds:0.000}s {name}");
        }
        Console.WriteLine($"hlbench: {cases.Count - from} cases, worst {worst:0.000}s {worstName}");
        return 0;
    }

    static IEnumerable<(string name, string line)> BenchCases(int n)
    {
        var units = new (string name, string start, string unit, string end)[]
        {
            ("dq_esc", "\"", "\\u4f60", "\""), ("dq_esc_open", "\"", "\\u4f60", ""), ("dq_hex", "\"", "\\x1f", "\""),
            ("sq_esc", "'", "\\x41", "'"), ("sq_esc_open", "'", "\\n", ""), ("bt_esc", "`", "\\n${a}", "`"),
            ("dq_quote_esc", "\"", "a\\\"b", "\""), ("dq_bs_end", "\"", "ab", "\\"), ("backslashes", "", "\\", ""),
            ("digits", "", "1", ""), ("digits_x", "", "1", "x"), ("hex", "0x", "a1", ""), ("num_e", "", "1e5", ""),
            ("digits_us", "", "1_", ""), ("digits_dot", "", "1.", ""), ("spaces", "a", " ", ""), ("spaces_x", "a", " ", "x"),
            ("tabs", "a", "\t", ""), ("ws_mix", "", " \t", "x"), ("words", "", "abc ", ""), ("dots", "", "a.", ""),
            ("lparen", "", "(", ""), ("lbrack", "", "[", ""), ("lbrace", "", "{", ""), ("dollar_brace", "", "${", ""),
            ("dollar_paren", "", "$(", ""), ("dollar_var", "", "$a ", ""), ("pct_paren", "", "%(", ""), ("lt", "", "<", ""),
            ("ltlt", "", "<<", ""), ("dq_run", "", "\"", ""), ("sq_run", "", "'", ""), ("bt_run", "", "`", ""),
            ("dq_pairs", "", "\"a\" ", ""), ("colon_sp", "", "a: ", ""), ("eq", "", "a=", ""), ("comma_dq", "", "\"a\",", ""),
            ("json_nested", "", "{\"a\":", ""), ("slash_brack", "", "/[", ""), ("slashes", "", "/a/ ", ""),
            ("line_comments", "", "// a", ""), ("block_open", "", "/*", ""), ("hashes", "", "# a", ""), ("md_link", "", "[a](", ""),
            ("md_emph", "", "**a", ""), ("html_comment", "", "<!--", ""), ("cdata", "", "<![CDATA[", ""), ("at", "", "@", ""),
            ("amp", "", "&a", ""), ("stars", "", "*", ""), ("dashes", "", "- ", ""), ("cjk", "", "你好", ""),
            ("fstring", "f\"", "{a}\\n", "\""), ("fstring_spec", "f\"", "{a:>10}", ""), ("raw", "r\"", "\\a", "\""),
            ("heredocs", "", "<<EOF ", ""), ("bangs", "", "!a", ""), ("dollar_dq", "", "\"$a", ""), ("semicolons", "", "a;", ""),
            ("equals_sp", "", "a = b ", ""), ("ampersands", "", "&&", ""), ("pipes", "", "| ", ""), ("tildes", "", "~", ""),
            ("percent", "", "%", ""), ("triple_dq", "", "\"\"\"", ""), ("cs_verbatim", "@\"", "a\"\"b", "\""), ("cs_interp", "$\"", "{a}\\n", "\""),
            ("cpp_raw", "R\"(", "a\\b", ")\""), ("ps_backtick", "\"", "`n", "\""), ("lua_long", "[[", "a]", "]]"), ("pct_q", "%q(", "a(", ")"),
        };
        var prefixes = new[] { "", "x = ", "key: ", "  - ", "echo ", "\"", "# ", "<a ", "\t", "{", "// " };
        foreach (var (name, start, unit, end) in units)
            foreach (var prefix in prefixes)
            {
                var sb = new StringBuilder(n + 32);
                sb.Append(prefix).Append(start);
                while (sb.Length + unit.Length + end.Length <= n) sb.Append(unit);
                sb.Append(end);
                yield return ($"{name} prefix=[{prefix.Replace("\t", "\\t")}]", sb.ToString());
            }
    }

    /// <summary>把 AvalonEdit 自带的一份规则原样写出来（改它之前留个底，比较用）。</summary>
    static int HlExport(string builtinResource, string outPath)
    {
        using var stream = typeof(HighlightingManager).Assembly.GetManifestResourceStream("ICSharpCode.AvalonEdit.Highlighting.Resources." + builtinResource + ".xshd");
        if (stream == null) { Console.WriteLine("no such built-in: " + builtinResource); return 2; }
        using var file = File.Create(outPath);
        stream.CopyTo(file);
        return 0;
    }

    /// <summary>
    /// 每个文件用每一种检查都跑一遍：检查器自己出了意外（结果里写着“这次没能检查语法”）、超过 2 秒、或者 10 秒还没完（卡死），都列出来。
    /// </summary>
    static int Fuzz(string folder)
    {
        var problems = 0;
        var checkers = CodeLanguages.All.Where(l => l.Checker != CodeChecker.None).GroupBy(l => l.Checker).Select(g => g.First()).ToList();
        foreach (var file in Directory.EnumerateFiles(folder, "*", SearchOption.AllDirectories).OrderBy(f => f, StringComparer.Ordinal))
        {
            var raw = File.ReadAllText(file, Encoding.UTF8);
            foreach (var text in new[] { raw, raw.Replace("\r\n", "\n").Replace("\n", "\r\n") })
            foreach (var language in checkers)
            {
                var clock = System.Diagnostics.Stopwatch.StartNew();
                var run = Task.Run(() => CodeCheck.Run(language, text));
                if (!run.Wait(TimeSpan.FromSeconds(10)))
                {
                    problems++;
                    Console.WriteLine($"HANG {Path.GetFileName(file)} [{language.Id}] still running after 10 s");
                    continue;
                }
                var result = run.Result;
                if (result.Note.StartsWith("这次没能检查语法", StringComparison.Ordinal))
                {
                    problems++;
                    Console.WriteLine($"CRASH {Path.GetFileName(file)} [{language.Id}] {result.Note}");
                }
                else if (clock.Elapsed.TotalSeconds > 2)
                {
                    problems++;
                    Console.WriteLine($"SLOW {Path.GetFileName(file)} [{language.Id}] {clock.Elapsed.TotalSeconds:0.0} s for {text.Length} chars");
                }
                foreach (var issue in result.Issues)
                    if (issue.Offset < 0 || issue.Offset > text.Length || issue.Offset + issue.Length > text.Length || issue.Line < 1 || issue.Column < 1)
                    {
                        problems++;
                        Console.WriteLine($"BADPOS {Path.GetFileName(file)} [{language.Id}] offset {issue.Offset} length {issue.Length} of {text.Length}");
                    }
            }
        }
        Console.WriteLine($"fuzz: {problems} problems");
        return problems > 0 ? 1 : 0;
    }

    static int Rules()
    {
        var colors = CodeTheme.Resolve(CodeTheme.DefaultPreset, null);
        var problems = 0;
        var names = CodeHighlighting.OwnNames().Concat(CodeLanguages.All.Select(l => l.Highlight)).Where(n => n.Length > 0).Distinct().OrderBy(n => n);
        foreach (var name in names)
        {
            try
            {
                var xshd = CodeHighlighting.Load(name);
                if (xshd == null) { Console.WriteLine($"MISSING {name}"); problems++; continue; }
                var expected = name switch { "CSharp" => "C#", "Cpp" => "C++", _ => name };     // 这两个的文件名和规则名不一样
                if (xshd.Name != expected) { Console.WriteLine($"NAME {name}: the file says name=\"{xshd.Name}\""); problems++; }
                var definition = CodeHighlighting.For(name, colors);
                var mapped = definition.NamedHighlightingColors.Select(c => $"{c.Name}->{CodeTheme.CategoryOf(c.Name)}");
                var unknown = definition.NamedHighlightingColors.Where(c => CodeTheme.CategoryOf(c.Name) == "Text" && c.Name != "Text"
                    && c.Name is not ("UnchangedText" or "Emphasis" or "StrongEmphasis")).Select(c => c.Name).ToList();
                var own = CodeHighlighting.OwnNames().Contains(name) ? "own" : "built-in";
                Console.WriteLine($"OK {name} ({own}): {string.Join(", ", mapped)}");
                if (unknown.Count > 0) { Console.WriteLine($"  UNMAPPED {name}: {string.Join(", ", unknown)}"); problems++; }
            }
            catch (Exception ex)
            {
                Console.WriteLine($"BROKEN {name}: {ex.GetType().Name}: {ex.Message}");
                problems++;
            }
        }
        Console.WriteLine($"rules: {problems} problems");
        return problems > 0 ? 1 : 0;
    }
}
