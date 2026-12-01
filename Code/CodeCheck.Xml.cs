using System.Text.RegularExpressions;
using System.Xml;
using YamlDotNet.Core;
using JsParser = Acornima.Parser;
using YamlParser = YamlDotNet.Core.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

public static partial class CodeCheck
{
    // ───────────────────────── XML ─────────────────────────

    static CodeCheckResult Xml(string text)
    {
        if (string.IsNullOrWhiteSpace(text)) return CodeCheckResult.Clean;
        var settings = new XmlReaderSettings
        {
            // 读 DOCTYPE 里自己声明的实体（Illustrator 导出的 SVG、XSLT 里的 &nbsp; 这类）。
            // XmlResolver = null：外部 DTD、外部实体（SYSTEM "file:…"、"http:…"）一概不去读，不碰文件也不连网
            DtdProcessing = DtdProcessing.Parse,
            XmlResolver = null,
            // 实体展开出来的字符最多 1000 万个：挡住“十亿笑”这类实体炸弹，超了就不查
            MaxCharactersFromEntities = 10_000_000,
            CheckCharacters = true,
            IgnoreComments = true,
            IgnoreWhitespace = true,
        };
        var open = new List<(string name, int line, int column)>();     // 还没关上的标签
        var externalDtd = false;        // DOCTYPE 引用了外部 DTD（实体可能定义在那里）
        try
        {
            using var reader = XmlReader.Create(new StringReader(BlankLongElementDecls(text)), settings);
            var info = (IXmlLineInfo)reader;
            while (reader.Read())
            {
                if (reader.NodeType == XmlNodeType.DocumentType)
                    externalDtd = !string.IsNullOrEmpty(reader.GetAttribute("PUBLIC")) || !string.IsNullOrEmpty(reader.GetAttribute("SYSTEM"))
                                  || ParameterEntity.IsMatch(reader.Value ?? "");
                else if (reader.NodeType == XmlNodeType.Element && !reader.IsEmptyElement)
                    open.Add((reader.Name, info.LineNumber, info.LinePosition));
                else if (reader.NodeType == XmlNodeType.EndElement && open.Count > 0)
                    open.RemoveAt(open.Count - 1);
            }
            return CodeCheckResult.Clean;
        }
        catch (XmlException ex)
        {
            var message = Regex.Replace(ex.Message ?? "", @"\s*Line \d+, position \d+\.?\s*$", "").Trim();
            if (message.Contains("MaxCharactersFromEntities", StringComparison.Ordinal))
                return CodeCheckResult.Skipped("实体展开后的内容太多（可能是“实体炸弹”），没有检查语法");
            var undeclared = Regex.Match(message, @"^Reference to undeclared entity '(.+?)'");
            if (undeclared.Success && externalDtd)
                return CodeCheckResult.Skipped($"&{Cut(undeclared.Groups[1].Value)}; 可能定义在外部 DTD 里（不会去读它），从这里往后没有检查语法");
            var offset = ex.LineNumber > 0 ? OffsetOf(text, ex.LineNumber, ex.LinePosition) : text.Length;
            var (chinese, moved) = XmlSpecial(text, message, offset, open);
            var (at, length) = Mark(text, moved);
            return CodeCheckResult.One(CodeIssue.At(text, at, length, chinese ?? XmlMessage(message), true));
        }
    }

    static readonly Regex ParameterEntity = new(@"%[\w.:-]+;", RegexOptions.CultureInvariant);

    /// <summary>DOCTYPE 里超过这么长的 &lt;!ELEMENT …&gt; 声明不交给 XmlReader。</summary>
    const int LongElementDecl = 2000;

    /// <summary>
    /// DOCTYPE 里很长的 &lt;!ELEMENT …&gt; 声明换成同样长的空格（换行留着，行号不变）。
    /// XmlReader 会把它的内容模型编译成状态表：几万个名字时要几分钟、几百 MB 内存；查格式用不着它（只是这条声明本身写错了就查不出来）。
    /// </summary>
    static string BlankLongElementDecls(string text)
    {
        var doctype = text.IndexOf("<!DOCTYPE", StringComparison.Ordinal);
        if (doctype < 0) return text;
        // 找到 DOCTYPE 里的 [（跳过引号里的 SYSTEM / PUBLIC 地址）
        var i = doctype + 9;
        for (; i < text.Length; i++)
        {
            var c = text[i];
            if (c is '"' or '\'')
            {
                var close = text.IndexOf(c, i + 1);
                if (close < 0) return text;
                i = close;
            }
            else if (c == '>') return text;
            else if (c == '[') break;
        }
        char[] chars = null;
        for (i++; i < text.Length; i++)
        {
            if (text[i] == ']') break;
            if (text[i] != '<') continue;
            if (string.CompareOrdinal(text, i, "<!--", 0, 4) == 0)
            {
                var end = text.IndexOf("-->", i + 4, StringComparison.Ordinal);
                if (end < 0) break;
                i = end + 2;
                continue;
            }
            if (string.CompareOrdinal(text, i, "<?", 0, 2) == 0)
            {
                var end = text.IndexOf("?>", i + 2, StringComparison.Ordinal);
                if (end < 0) break;
                i = end + 1;
                continue;
            }
            // 别的声明：走到它的 >（跳过引号里的字）
            var element = string.CompareOrdinal(text, i, "<!ELEMENT", 0, 9) == 0;
            var j = i + 1;
            for (; j < text.Length && text[j] != '>'; j++)
            {
                if (text[j] is not ('"' or '\'')) continue;
                var close = text.IndexOf(text[j], j + 1);
                if (close < 0) { j = text.Length; break; }
                j = close;
            }
            if (j >= text.Length) break;
            if (element && j - i > LongElementDecl)
            {
                chars ??= text.ToCharArray();
                for (var k = i; k <= j; k++)
                    if (chars[k] is not ('\n' or '\r')) chars[k] = ' ';
            }
            i = j;
        }
        return chars == null ? text : new string(chars);
    }

    /// <summary>几种常见的错：报错的地方不是真正出错的地方，或者英文原文说不清楚。换一个位置和说法；不是这几种时 chinese 为 null。</summary>
    static (string chinese, int offset) XmlSpecial(string text, string message, int offset, List<(string name, int line, int column)> open)
    {
        // 文件结束了还有标签没关上：标在最里面那个没关上的开始标签上
        if (message.StartsWith("Unexpected end of file has occurred.", StringComparison.Ordinal) && open.Count > 0)
        {
            var (name, line, column) = open[^1];
            var outer = open.SkipLast(1).Reverse().Take(5).Select(x => $"<{Cut(x.name)}>");
            var others = open.Count > 1 ? "；外面的 " + string.Join("、", outer) + (open.Count > 6 ? $" 等 {open.Count - 1} 个" : "") + " 也没有关上" : "";
            return ($"这个 <{Cut(name)}> 一直到文件结束都没有关上（少了 </{Cut(name)}>{others}）", Math.Max(0, OffsetOf(text, line, column) - 1));
        }
        // 注释、CDATA 没有结束：标在开头的 <!-- 或 <![CDATA[ 上
        var eof = Regex.Match(message, @"^Unexpected end of file while parsing (.+?) has occurred");
        if (eof.Success)
        {
            var what = eof.Groups[1].Value;
            if (what == "Name") return ("文件在标签名还没写完时就结束了", offset);
            if (what is not ("Comment" or "CDATA")) return (null, offset);
            var (begin, finish) = what == "Comment" ? ("<!--", "-->") : ("<![CDATA[", "]]>");
            // 最后一个结束符号之后的第一个开头：就是没有结束的那个
            var last = text.LastIndexOf(finish, StringComparison.Ordinal);
            var at = text.IndexOf(begin, last < 0 ? 0 : last + finish.Length, StringComparison.Ordinal);
            return (what == "Comment" ? "注释 <!-- 没有结束：缺少 -->" : "<![CDATA[ 没有结束：缺少 ]]>", at >= 0 ? at : offset);
        }
        var name1 = Regex.Match(message, @"^Name cannot begin with the '(.+?)' character");
        if (name1.Success)
        {
            // age < 18、a << b 这类：文字里的 <
            if (offset > 0 && text[offset - 1] == '<') return ("文字里的 < 要写成 &lt;（或者用 <![CDATA[ … ]]> 包起来）", offset - 1);
            // <b attr="1" 换行 <c/>：上一个标签没有写完，标在它的末尾
            if (name1.Groups[1].Value == "<") return ("这个标签没有写完：少了 > 或 />", BackToText(text, offset));
            return ("文字里的 < 要写成 &lt;（或者用 <![CDATA[ … ]]> 包起来）", offset);
        }
        // 属性值里有 <：如果属性值的引号在前面几行就开始了，多半是引号没有关上
        if (Regex.IsMatch(message, @"^'<', hexadecimal value .+?, is an invalid attribute character|^The '<' character, hexadecimal value .+?, is an invalid attribute character"))
        {
            var quote = OpeningQuote(text, offset);
            if (quote >= 0 && text.IndexOf('\n', quote, offset - quote) >= 0)
                return ($"这个属性值的引号没有关上（找不到右边的 {text[quote]}）", quote);
            return ("属性值里不能直接写 <（要写成 &lt;）", offset);
        }
        // href="?a=1&b=2" 这类：标在 & 上
        if (Regex.IsMatch(message, @"^'.+?' is an unexpected token\. The expected token is ';'"))
        {
            var amp = text.LastIndexOf('&', Math.Max(0, offset - 1), Math.Min(offset, 200));
            var sameLine = amp >= 0 && text.IndexOf('\n', amp, offset - amp) < 0;
            return ("& 后面的写法不对（单独的 & 要写成 &amp;）", sameLine ? amp : offset);
        }
        return (null, offset);
    }

    /// <summary>从 offset 往前跳过空白，停在前一个字符上。</summary>
    static int BackToText(string text, int offset)
    {
        var i = Math.Min(offset, text.Length);
        while (i > 0 && char.IsWhiteSpace(text[i - 1])) i--;
        return Math.Max(0, i - 1);
    }

    /// <summary>offset 所在的属性值是从哪个引号开始的（= 后面的 " 或 '，中间没有同样的引号）；找不到返回 -1。</summary>
    static int OpeningQuote(string text, int offset)
    {
        for (var i = Math.Min(offset, text.Length) - 1; i >= 0 && offset - i < 4000; i--)
        {
            var q = text[i];
            if (q is not ('"' or '\'')) continue;
            var k = i - 1;
            while (k >= 0 && text[k] is ' ' or '\t' or '\r' or '\n') k--;
            if (k >= 0 && text[k] == '=' && text.IndexOf(q, i + 1, offset - i - 1) < 0) return i;
        }
        return -1;
    }

    static readonly (Regex pattern, string chinese)[] XmlWords =
    {
        (new(@"^Unexpected end of file has occurred\. The following elements are not closed: (.+?)\.?$"), "文件已经结束了，这些标签还没有关上：$1"),
        (new(@"^The '(.+?)' start tag on line (\d+) position \d+ does not match the end tag of '(.+?)'\.?$"), "第 $2 行的 <$1> 和这里的 </$3> 对不上"),
        (new(@"^Unexpected end tag\.?$"), "这里多了一个结束标签"),
        (new(@"^There are multiple root elements\.?$"), "XML 只能有一个最外层的标签，这里出现了第二个"),
        (new(@"^Data at the root level is invalid\.?$"), "最外层的标签外面不能直接放文字"),
        (new(@"^Root element is missing\.?$"), "缺少最外层的标签"),
        (new(@"^'(.+?)' is an unexpected token\. The expected token is '""' or '''\.?$"), "属性值要用引号括起来（比如 a=\"1\"）"),
        (new(@"^'(.+?)' is an unexpected token\. The expected token is '(.+?)'\.?$"), "这里不该是 $1，应该是 $2"),
        (new(@"^'(.+?)' is an unexpected token\. Expecting white space\.?$"), "这里不该是 $1，前面应该有一个空格"),
        (new(@"^Name cannot begin with the '(.+?)' character, hexadecimal value (.+?)\.?$"), "名字不能用 $1 开头"),
        (new(@"^The '(.+?)' character, hexadecimal value (.+?), cannot be included in a name\.?$"), "名字里不能有 $1"),
        (new(@"^'(.+?)' is a duplicate attribute name\.?$"), "属性 $1 写了两次"),
        (new(@"^Reference to undeclared entity '(.+?)'\.?$"), "&$1; 不是认得的写法（单独的 & 要写成 &amp;）"),
        (new(@"^An error occurred while parsing EntityName\.?$"), "& 后面的写法不对（单独的 & 要写成 &amp;）"),
        (new(@"^'(.+?)', hexadecimal value (.+?), is an invalid character\.?$"), "这里有一个 XML 不允许的字符（$2）"),
        (new(@"^Unexpected end of file while parsing (.+?) has occurred\.?$"), "文件在 $1 还没写完时就结束了"),
        (new(@"^'(.+?)', hexadecimal value (.+?), is an invalid attribute character\.?$"), "属性值里不能直接写 $1"),
        (new(@"^'(.+?)' is an invalid attribute character\.?$"), "属性值里不能直接写 $1"),
        (new(@"^The '(.+?)' character, hexadecimal value (.+?), is an invalid attribute character\.?$"), "属性值里不能直接写 $1"),
        (new(@"^Unexpected XML declaration\..*$"), "<?xml ... ?> 只能放在文件的最开头"),
        (new(@"^'(.+?)' is an invalid character in attribute.*$"), "属性里不能有 $1"),
        (new(@"^An XML comment cannot contain '--'.*$"), "注释里不能有 --（注释的内容也不能以 - 结尾）"),
        (new(@"^'(.+?)' is an undeclared prefix\.?$"), "前缀 $1: 没有声明（要在标签上写 xmlns:$1=\"…\"）"),
        (new(@"^Invalid namespace declaration\.?$"), "命名空间声明写得不对（比如 xmlns:前缀 的值不能是空的）"),
    };

    static string XmlMessage(string message)
    {
        foreach (var (pattern, chinese) in XmlWords)
            if (pattern.IsMatch(message)) return pattern.Replace(message, chinese);
        return "XML 格式不对：" + message;
    }
}
