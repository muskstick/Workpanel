using System.Text.RegularExpressions;
using Acornima;
using YamlDotNet.Core;
using YamlParser = YamlDotNet.Core.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

public static partial class CodeCheck
{
    // ───────────────────────── YAML ─────────────────────────

    static readonly Regex TemplateMarks = new(@"(?:^|\n)[ \t-]*\{\{|\{%|\{\{-", RegexOptions.CultureInvariant);
    // Go 模板（Helm）：{{ .Values.x }}、{{ $x }}、{{ include … }}。前面带 $ 的 ${{ }} 是 GitHub Actions 的写法，不算
    static readonly Regex GoTemplate = new(@"(?<!\$)\{\{-?\s*(?:[.$]|/\*|(?:include|template|tpl|toYaml|if|else|end|range|with|define)\b)", RegexOptions.CultureInvariant);
    const string TemplateNote = "这是模板文件（里面有 {{ }} 或 {% %}），渲染之前不是合法的 YAML，所以不检查";
    // YamlDotNet、PyYAML、go-yaml 都把这三个字符当成换行（YAML 1.1 的规矩）；编辑器里它们不换行，YAML 1.2 也只当普通字符
    static readonly char[] OddBreaks = { '\u0085', '\u2028', '\u2029' };

    /// <summary>解析时跟踪的一层 [ ]、{ } 或缩进写的列表、映射。</summary>
    sealed class YamlFrame
    {
        public YamlEvents.ParsingEvent Start;
        public bool Mapping, Flow;
        public bool ExpectKey = true;                   // 映射里：下一个节点是键
        public Dictionary<string, int> Keys;            // 映射里已经有的键 → 位置
    }

    /// <summary>[ ] 和 { } 最多嵌套这么多层：YamlDotNet 嵌套越深越慢（上万层要几十秒），再深就不查。</summary>
    const int MaxYamlFlowDepth = 1000;

    static CodeCheckResult Yaml(string text, CancellationToken cancel)
    {
        if (TemplateMarks.IsMatch(text)) return CodeCheckResult.Skipped(TemplateNote);
        if (FlowDepth(text) > MaxYamlFlowDepth) return CodeCheckResult.Skipped($"[ ] 或 {{ }} 嵌套太深（超过 {MaxYamlFlowDepth} 层），没有检查语法");
        var odd = text.IndexOfAny(OddBreaks) >= 0;
        // 有那三个字符时，换成同样长的普通字符再解析（位置和编辑器里的行对得上）
        var result = YamlParse(text, odd ? string.Create(text.Length, text, (span, t) =>
        {
            t.AsSpan().CopyTo(span);
            foreach (ref var c in span)
                if (Array.IndexOf(OddBreaks, c) >= 0) c = '_';
        }) : text, cancel);
        // 换掉以后不过、原样（当换行）却能过：PyYAML、go-yaml 也是这么读的，不算错
        if (result.Issues.Count > 0 && odd && ParsesAsIs(text, cancel)) return CodeCheckResult.Clean;
        // 只在行中间用了 {{ .Values.x }} 的 Helm 模板：解析不过时才当模板跳过（Prometheus 规则里带引号的 "{{ $labels.x }}" 照常检查）
        if (result.Issues.Count > 0 && GoTemplate.IsMatch(text)) return CodeCheckResult.Skipped(TemplateNote);
        return result;
    }

    static bool ParsesAsIs(string text, CancellationToken cancel)
    {
        try { return YamlParse(text, text, cancel).Issues.Count == 0; }
        catch (Exception ex) when (ex is not OperationCanceledException) { return false; }
    }

    /// <summary>[ ] 和 { } 最深嵌套了几层。</summary>
    static int FlowDepth(string text)
    {
        var max = 0;
        ScanFlow(text, 0, depth =>
        {
            if (depth > max) max = depth;
            return true;
        });
        return max;
    }

    /// <summary>从 at 的 [ 或 { 往后，能不能找到和它配对的右括号。</summary>
    static bool FlowCloses(string text, int at)
    {
        var closes = false;
        ScanFlow(text, at, depth => !(closes = depth == 0));
        return closes;
    }

    /// <summary>
    /// 从 from 往后扫 [ ] { }，跳过引号里的字（" 里可以用 \ 转义，' 里 '' 表示一个 '）和 # 后面的注释：
    /// 每遇到一个括号，把变化后的深度交给 onDepth，它返回 false 就停。
    /// </summary>
    static void ScanFlow(string text, int from, Func<int, bool> onDepth)
    {
        var depth = 0;
        for (var i = from; i < text.Length; i++)
        {
            var c = text[i];
            var before = i > 0 ? text[i - 1] : '\n';
            if (c is '[' or '{')
            {
                if (!onDepth(++depth)) return;
            }
            else if (c is ']' or '}')
            {
                if (depth > 0) depth--;
                if (!onDepth(depth)) return;
            }
            else if (c == '#' && char.IsWhiteSpace(before))
            {
                while (i + 1 < text.Length && text[i + 1] != '\n') i++;
            }
            else if (c is '"' or '\'' && (char.IsWhiteSpace(before) || before is '[' or '{' or ',' or ':'))
            {
                for (i++; i < text.Length; i++)
                {
                    if (c == '"' && text[i] == '\\') i++;
                    else if (text[i] == c && c == '\'' && i + 1 < text.Length && text[i + 1] == '\'') i++;
                    else if (text[i] == c) break;
                }
            }
        }
    }

    /// <summary>解析 source（和 text 一样长，只换了几个字符），报出来的位置算在 text 上。</summary>
    static CodeCheckResult YamlParse(string text, string source, CancellationToken cancel)
    {
        var parser = new YamlParser(new StringReader(source));
        var stack = new List<YamlFrame>();
        var anchors = new HashSet<string>(StringComparer.Ordinal);
        CodeIssue found = null;         // 第一处重复的键、找不到的锚点：没有语法错误时才报
        while (true)
        {
            cancel.ThrowIfCancellationRequested();
            try
            {
                if (!parser.MoveNext()) break;
            }
            catch (YamlException ex)
            {
                return CodeCheckResult.One(YamlError(text, ex));
            }
            catch (Exception ex) when (ex is not (OperationCanceledException or InsufficientExecutionStackException))
            {
                // YamlDotNet 的毛病：[ 或 { 没有关上、后面又是缩进写的“键: 值”时，抛的是 InvalidOperationException 这类。
                // 这时还开着的 [ 或 { 往后确实找不到右括号，就是它没关上
                var open = stack.LastOrDefault(f => f.Flow);
                if (open == null)
                {
                    // 别的情况说不清是什么错（YamlDotNet 自己出了意外）：标在最后读通的地方后面，算“可能有错”
                    var after = parser.Current is { } last ? Offset(text, last.End) : 0;
                    var (where, size) = Mark(text, after);
                    return CodeCheckResult.One(CodeIssue.At(text, where, size, "YAML 格式不对（大概在这里附近）", false));
                }
                var from = Offset(text, open.Start.Start);
                // 右括号在后面：多半是换行后的内容没有缩进（PyYAML、go-yaml 都接受，YamlDotNet 读不了）
                if (FlowCloses(text, from)) return CodeCheckResult.Skipped("这次没能检查语法（[ ] 或 { } 里换行后的内容是不是没有缩进？）");
                var (c, close) = open.Mapping ? ('{', '}') : ('[', ']');
                var (at, length) = Mark(text, from);
                return CodeCheckResult.One(CodeIssue.At(text, at, length, $"这个 {c} 一直没有关上（少了 {close}，或者里面少了逗号）", true));
            }
            var current = parser.Current;
            if (current is YamlEvents.DocumentStart) anchors.Clear();
            else if (current is YamlEvents.SequenceEnd or YamlEvents.MappingEnd)
            {
                if (stack.Count > 0) stack.RemoveAt(stack.Count - 1);
            }
            else if (current is YamlEvents.NodeEvent or YamlEvents.AnchorAlias)
            {
                // 映射里的节点：键、值、键、值……轮流
                var parent = stack.Count > 0 ? stack[^1] : null;
                if (parent is { Mapping: true })
                {
                    // 同一个映射里键写了两次（<< 是合并别的映射，可以有多个）
                    if (parent.ExpectKey && current is YamlEvents.Scalar key && !(key.Value == "<<" && key.Style == ScalarStyle.Plain))
                    {
                        // 标签可能被 %TAG 展开得很长：太长时只记它的长度和哈希，免得每个键都存一份长字符串
                        var tag = key.Tag.ToString();
                        if (tag.Length > 200) tag = $"#{tag.Length}:{string.GetHashCode(tag.AsSpan())}";
                        var id = (key.Style == ScalarStyle.Plain ? "p" : "q") + tag + "\n" + key.Value;
                        if (parent.Keys.TryGetValue(id, out var first))
                            found ??= CodeIssue.At(text, Offset(text, key.Start), Math.Max(1, key.Value.Length),
                                $"键 {Cut(key.Value)} 写了两次（第 {LineColumn(text, first).line} 行已经有了），多数工具会报错", false);
                        else parent.Keys[id] = Offset(text, key.Start);
                    }
                    parent.ExpectKey = !parent.ExpectKey;
                }
                if (current is YamlEvents.AnchorAlias alias)
                {
                    // *名字 要引用同一个文档里、前面用 &名字 定义过的锚点
                    var name = alias.Value.ToString();
                    if (!anchors.Contains(name))
                        found ??= CodeIssue.At(text, Offset(text, alias.Start), 1 + name.Length,
                            $"引用了一个没有定义过的锚点 *{Cut(name)}（锚点要先在同一个文档里用 &名字 定义；如果这是普通文字，请加上引号）", true);
                }
                else if (current is YamlEvents.NodeEvent { Anchor.IsEmpty: false } node) anchors.Add(node.Anchor.ToString());
                if (current is YamlEvents.SequenceStart sequence)
                    stack.Add(new YamlFrame { Start = sequence, Flow = sequence.Style == YamlEvents.SequenceStyle.Flow });
                else if (current is YamlEvents.MappingStart mapping)
                    stack.Add(new YamlFrame { Start = mapping, Mapping = true, Flow = mapping.Style == YamlEvents.MappingStyle.Flow, Keys = new() });
            }
        }
        return CodeCheckResult.One(found);
    }

    static string Cut(string word) => word.Length > 30 ? word[..30] + "…" : word;


    /// <summary>YamlDotNet 的位置换成文字里的位置：用它数的字符位置（Index）；不对劲时再按行、列算。</summary>
    static int Offset(string text, YamlDotNet.Core.Mark mark) =>
        mark.Index >= 0 && mark.Index <= text.Length ? (int)mark.Index
        : mark.Line > 0 ? OffsetOf(text, mark.Line, mark.Column) : text.Length;

    static CodeIssue YamlError(string text, YamlException ex)
    {
        // YamlDotNet 的消息前面带着位置：“(Line: 3, Col: 5, Idx: 20) - (Line: …): While scanning …”
        var message = Regex.Replace(ex.Message ?? "", @"^\(Line: \d+, Col: \d+, Idx: \d+\) - \(Line: \d+, Col: \d+, Idx: \d+\):\s*", "").Trim();
        // 一般标在 End（发现不对的地方）；这几种 Start 才是真正出错的地方（没关上的引号、不能开头的字符、少了冒号的键）
        var useStart = message.StartsWith("While scanning a simple key", StringComparison.Ordinal)
                       || message.StartsWith("While scanning for the next token, found character that cannot start any token", StringComparison.Ordinal)
                       || message.StartsWith("While scanning a multi-line double-quoted scalar", StringComparison.Ordinal)
                       || message.StartsWith("While scanning a multi-line single-quoted scalar", StringComparison.Ordinal)
                       || message.StartsWith("While scanning a quoted scalar, found unexpected end of stream", StringComparison.Ordinal);
        var mark = useStart && ex.Start.Line > 0 || ex.End.Line <= 0 ? ex.Start : ex.End;
        var offset = mark.Line > 0 ? Offset(text, mark) : text.Length;
        string chinese = null;
        if (message.Contains("invalid tab as indentation", StringComparison.Ordinal))
        {
            // 这种错 YamlDotNet 给的位置是文件开头：自己找第一处用了 Tab 缩进的行
            var tab = TabIndent(text);
            if (tab >= 0) offset = tab;
            chinese = "缩进里不能用 Tab，要用空格";
        }
        else if (message.StartsWith("While scanning a multiline plain scalar, found invalid mapping", StringComparison.Ordinal))
        {
            // 报在后面一行的冒号上；多行文字是从上一行开始的，多半是上一行少了冒号
            offset = LineAbove(text, offset);
            chinese = "这一行是不是少了冒号 :（或者下一行缩进多了）";
        }
        var (at, length) = Mark(text, offset);
        var c = at < text.Length ? text[at] : '\0';
        chinese ??= YamlMessage(message, c);
        // Ansible 里没加引号的 {{ 变量 }}
        if (UnquotedTemplate(text, at)) chinese = "以 {{ 开头的值要用引号括起来，比如 \"{{ x }}/app\"";
        return CodeIssue.At(text, at, length, chinese, true);
    }

    /// <summary>第一处行首缩进里有 Tab 的行（空行、注释行不算），返回那个 Tab 的位置；没有返回 -1。</summary>
    static int TabIndent(string text)
    {
        for (var start = 0; start < text.Length;)
        {
            var end = text.IndexOf('\n', start);
            if (end < 0) end = text.Length;
            int i = start, tab = -1;
            for (; i < end && text[i] is ' ' or '\t'; i++)
                if (text[i] == '\t' && tab < 0) tab = i;
            if (tab >= 0 && i < end && text[i] is not ('#' or '\r')) return tab;
            start = end + 1;
        }
        return -1;
    }

    /// <summary>offset 所在行上面最近的一行（空行、注释行不算）的最后一个字符；没有时原样返回。</summary>
    static int LineAbove(string text, int offset)
    {
        var lineStart = offset <= 0 ? 0 : text.LastIndexOf('\n', Math.Min(offset, text.Length) - 1) + 1;
        while (lineStart > 0)
        {
            var end = lineStart - 1;                            // 上一行末尾的 \n
            var start = end == 0 ? 0 : text.LastIndexOf('\n', end - 1) + 1;
            var line = text[start..end].Trim();
            if (line.Length > 0 && !line.StartsWith('#')) return BackToText(text, end);
            lineStart = start;
        }
        return offset;
    }

    /// <summary>at 所在的行里，值是不是以 {{ 开头（不是 GitHub Actions 的 ${{ }}）。</summary>
    static bool UnquotedTemplate(string text, int at)
    {
        var start = at <= 0 ? 0 : text.LastIndexOf('\n', Math.Min(at, text.Length) - 1) + 1;
        var end = text.IndexOf('\n', start);
        var line = end < 0 ? text[start..] : text[start..end];
        var brace = line.IndexOf("{{", StringComparison.Ordinal);
        if (brace < 0 || brace > 0 && line[brace - 1] == '$') return false;
        var before = line[..brace].Trim();
        return before.Length == 0 || before.EndsWith(':') || before == "-";
    }

    static readonly (string start, string chinese)[] YamlWords =
    {
        ("While scanning a simple key, could not find expected ':'", "这里少了冒号 :（或者上面的引号、括号没有关上）"),
        ("While parsing a block mapping, did not find expected key", "这里的缩进不对，或者少了键名（键: 值）"),
        ("While parsing a block collection, did not find expected '-' indicator", "列表这里的缩进不对，或者少了 -"),
        ("Mapping values are not allowed in this context", "这里不能写“键: 值”（是不是缩进不对，或者值里有冒号要加引号？）"),
        ("While scanning a plain scalar value, found invalid mapping", "值里有“: ”（冒号加空格）时，整个值要用引号括起来"),
        ("While scanning a multi-line double-quoted scalar", "引号没有关上（找不到右边的 \"）；如果是有意换行，下一行要比键名缩进得更多"),
        ("While scanning a multi-line single-quoted scalar", "引号没有关上（找不到右边的 '）；如果是有意换行，下一行要比键名缩进得更多"),
        ("While scanning a quoted scalar, found unexpected end of stream", "引号没有关上"),
        ("While scanning a quoted scalar, found unexpected document indicator", "引号没有关上：右边的引号还没出现，就遇到了文档分隔线 --- 或 ..."),
        ("While parsing a node, found more than one anchor", "一个值只能有一个锚点（& 写了两次）"),
        ("While parsing a flow sequence, did not find expected ',' or ']'", "方括号 [ ] 里少了逗号，或者少了右边的 ]"),
        ("While parsing a flow mapping, did not find expected ',' or '}'", "花括号 { } 里少了逗号，或者少了右边的 }"),
        ("While scanning an anchor or alias, did not find expected alphabetic or numeric character", "& 或 * 后面要跟名字（如果这是普通文字，请加上引号）"),
        ("While scanning an alias, did not find expected alphabetic or numeric character", "* 后面要跟名字（如果这是普通文字，请加上引号）"),
        ("While parsing a node, did not find expected node content", "这里少了内容（是不是多了一个符号？）"),
        ("Did not find expected <document start>", "这里的内容放错了地方（是不是缩进不对？）"),
        ("While parsing a block node, did not find expected node content", "这里少了内容"),
        ("Found undefined alias", "引用了一个没有定义过的锚点（*名字）"),
        ("While scanning a block scalar", "多行文字（| 或 >）的写法不对"),
        ("While scanning a plain scalar, found a tab character that violate indentation", "缩进里不能用 Tab，要用空格"),
        ("While scanning a tag", "! 开头的标签写法不对（如果这是普通文字，请加上引号）"),
        ("While scanning a directive", "% 开头的指令写法不对"),
    };

    static string YamlMessage(string message, char at)
    {
        // YamlDotNet 的消息前面带着位置：“(Line: 3, Col: 5, Idx: 20) - (Line: …): While scanning …”
        message = Regex.Replace(message ?? "", @"^\(Line: \d+, Col: \d+, Idx: \d+\) - \(Line: \d+, Col: \d+, Idx: \d+\):\s*", "").Trim();
        if (message.StartsWith("While scanning for the next token, found character that cannot start any token", StringComparison.Ordinal))
            return at == '\t' ? "YAML 的缩进不能用 Tab，要用空格" : $"这里不能用 {Show(at)} 开头（如果这是普通文字，请加上引号）";
        foreach (var (start, chinese) in YamlWords)
            if (message.StartsWith(start, StringComparison.Ordinal)) return chinese;
        return "YAML 格式不对：" + message;
    }
}
