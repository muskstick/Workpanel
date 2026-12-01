using System.Windows.Media;
using System.Xml;
using ICSharpCode.AvalonEdit.Highlighting;
using ICSharpCode.AvalonEdit.Highlighting.Xshd;

namespace Workpanel;

/// <summary>
/// 代码配色：一套颜色就是“每一类文字（关键字、字符串、注释…）是什么颜色”，再加上背景、行号、当前行、选中、错误标记的颜色。
/// 自带三套（浅色、深色、护眼）；用户改过的颜色另外记在 CodeEditorSettings.Colors 里，盖在选的那一套上面。
/// </summary>
public static class CodeTheme
{
    /// <summary>一类颜色。Token：是代码里某一类文字的颜色；不是的话是编辑框本身的颜色（背景、行号…）。</summary>
    public sealed record Item(string Key, string Label, bool Token, string Example);

    public static readonly IReadOnlyList<Item> Items = new List<Item>
    {
        new("Background", "背景", false, ""),
        new("Text", "普通文字", false, "x = y"),
        new("Keyword", "关键字", true, "if、for、return"),
        new("String", "字符串", true, "\"hello\""),
        new("Comment", "注释", true, "# 说明"),
        new("Number", "数字", true, "42、3.14"),
        new("Constant", "常量", true, "true、null、None"),
        new("Type", "类型、类名", true, "int、String"),
        new("Function", "函数、命令", true, "print()、echo"),
        new("Variable", "变量", true, "$HOME、$name"),
        new("Attribute", "属性、键名", true, "name: 、\"key\":"),
        new("Tag", "标签", true, "<div>、[section]"),
        new("Punctuation", "符号、括号", true, "{ } ( ) ; ,"),
        new("Preprocessor", "指令、装饰器", true, "#include、@app"),
        new("Heading", "标题、分节", true, "# 标题"),
        new("Bad", "错误、删掉的行", true, "ERROR、- 删掉"),
        new("Warn", "警告", true, "WARN"),
        new("LineNumber", "行号", false, ""),
        new("CurrentLine", "当前行的底色", false, ""),
        new("Selection", "选中的底色", false, ""),
        new("Error", "语法错误的标记", false, ""),
    };

    public const string DefaultPreset = "浅色";

    public static readonly IReadOnlyList<string> PresetNames = new[] { "浅色", "深色", "护眼" };

    static readonly Dictionary<string, Dictionary<string, string>> Presets = new()
    {
        ["浅色"] = new()
        {
            ["Background"] = "#FFFFFF", ["Text"] = "#1E2330", ["Keyword"] = "#AF00DB", ["String"] = "#A31515",
            ["Comment"] = "#008000", ["Number"] = "#098658", ["Constant"] = "#0000FF", ["Type"] = "#267F99",
            ["Function"] = "#795E26", ["Variable"] = "#001080", ["Attribute"] = "#0451A5", ["Tag"] = "#800000",
            ["Punctuation"] = "#4B5563", ["Preprocessor"] = "#A0570D", ["Heading"] = "#1F4FB8", ["Bad"] = "#CD3131",
            ["Warn"] = "#B8860B", ["LineNumber"] = "#9AA1AD", ["CurrentLine"] = "#F3F6FC", ["Selection"] = "#CCE0FF",
            ["Error"] = "#E5484D",
        },
        ["深色"] = new()
        {
            ["Background"] = "#1E1E1E", ["Text"] = "#D4D4D4", ["Keyword"] = "#C586C0", ["String"] = "#CE9178",
            ["Comment"] = "#6A9955", ["Number"] = "#B5CEA8", ["Constant"] = "#569CD6", ["Type"] = "#4EC9B0",
            ["Function"] = "#DCDCAA", ["Variable"] = "#9CDCFE", ["Attribute"] = "#9CDCFE", ["Tag"] = "#569CD6",
            ["Punctuation"] = "#BBBBBB", ["Preprocessor"] = "#D7BA7D", ["Heading"] = "#569CD6", ["Bad"] = "#F48771",
            ["Warn"] = "#CCA700", ["LineNumber"] = "#858585", ["CurrentLine"] = "#2A2D2E", ["Selection"] = "#264F78",
            ["Error"] = "#F14C4C",
        },
        ["护眼"] = new()
        {
            ["Background"] = "#FDF6E3", ["Text"] = "#4A5A60", ["Keyword"] = "#859900", ["String"] = "#2AA198",
            ["Comment"] = "#93A1A1", ["Number"] = "#D33682", ["Constant"] = "#CB4B16", ["Type"] = "#B58900",
            ["Function"] = "#268BD2", ["Variable"] = "#6C71C4", ["Attribute"] = "#2E7DB5", ["Tag"] = "#268BD2",
            ["Punctuation"] = "#657B83", ["Preprocessor"] = "#CB4B16", ["Heading"] = "#268BD2", ["Bad"] = "#DC322F",
            ["Warn"] = "#B58900", ["LineNumber"] = "#93A1A1", ["CurrentLine"] = "#EEE8D5", ["Selection"] = "#DCD3B6",
            ["Error"] = "#DC322F",
        },
    };

    /// <summary>一套配色里每一类的颜色（#RRGGBB）。不认得的名字当成“浅色”。</summary>
    public static IReadOnlyDictionary<string, string> Preset(string name) =>
        Presets.TryGetValue(name ?? "", out var p) ? p : Presets[DefaultPreset];

    /// <summary>用户现在用的颜色：选的那一套，再盖上用户自己改过的。</summary>
    public static Dictionary<string, Color> Resolve(string preset, IReadOnlyDictionary<string, string> overrides)
    {
        var result = new Dictionary<string, Color>();
        var basis = Preset(preset);
        foreach (var item in Items)
        {
            var hex = overrides != null && overrides.TryGetValue(item.Key, out var mine) && TryParse(mine, out _) ? mine : basis[item.Key];
            result[item.Key] = TryParse(hex, out var color) ? color : Colors.Black;
        }
        return result;
    }

    /// <summary>认 #RGB、#RRGGBB（前面的 # 可以不写）。</summary>
    public static bool TryParse(string text, out Color color)
    {
        color = Colors.Black;
        if (string.IsNullOrWhiteSpace(text)) return false;
        var hex = text.Trim().TrimStart('#');
        if (hex.Length == 3) hex = string.Concat(hex.Select(c => $"{c}{c}"));
        if (hex.Length != 6 || !hex.All(Uri.IsHexDigit)) return false;
        color = Color.FromRgb(Convert.ToByte(hex[..2], 16), Convert.ToByte(hex[2..4], 16), Convert.ToByte(hex[4..], 16));
        return true;
    }

    public static string Hex(Color c) => $"#{c.R:X2}{c.G:X2}{c.B:X2}";

    /// <summary>
    /// 上色规则里一种颜色的名字 → 归到哪一类。自己写的规则（Highlighting 文件夹）直接用类名；
    /// AvalonEdit 自带的规则用它们自己的名字，这里逐个对上。
    /// </summary>
    public static string CategoryOf(string colorName)
    {
        if (string.IsNullOrEmpty(colorName)) return "Text";
        if (Items.Any(i => i.Token && i.Key == colorName) || colorName == "Text") return colorName;
        if (Known.TryGetValue(colorName, out var known)) return known;
        if (colorName.Contains("Comment")) return "Comment";
        if (colorName.Contains("String") || colorName.Contains("Char")) return "String";
        if (colorName.Contains("Number") || colorName.Contains("Digit")) return "Number";
        if (colorName.Contains("Type")) return "Type";
        if (colorName.Contains("Keyword") || colorName.Contains("Statement") || colorName.Contains("Modifier")) return "Keyword";
        if (colorName.Contains("Tag")) return "Tag";
        if (colorName.Contains("Attribute")) return "Attribute";
        return "Text";
    }

    static readonly Dictionary<string, string> Known = new()
    {
        // 注释
        ["DocComment"] = "Comment", ["BlockQuote"] = "Comment",
        // 字符串
        ["Char"] = "String", ["Character"] = "String", ["Regex"] = "String", ["XmlString"] = "String",
        ["AttributeValue"] = "String", ["Code"] = "String", ["Value"] = "String", ["CData"] = "String", ["AddedText"] = "String",
        // 数字
        ["NumberLiteral"] = "Number", ["Digits"] = "Number", ["DateLiteral"] = "Number",
        // 常量
        ["TrueFalse"] = "Constant", ["NullOrValueKeywords"] = "Constant", ["Bool"] = "Constant", ["Null"] = "Constant",
        ["BooleanConstants"] = "Constant", ["Literals"] = "Constant", ["JavaScriptLiterals"] = "Constant", ["Constants"] = "Constant",
        ["ThisOrBaseReference"] = "Constant", ["This"] = "Constant", ["Entity"] = "Constant", ["EntityReference"] = "Constant",
        ["Entities"] = "Constant",
        // 类型
        ["ValueTypeKeywords"] = "Type", ["ReferenceTypeKeywords"] = "Type", ["TypeKeywords"] = "Type", ["ValueTypes"] = "Type",
        ["ReferenceTypes"] = "Type", ["DataTypes"] = "Type", ["OtherTypes"] = "Type", ["Void"] = "Type", ["Class"] = "Type",
        // 函数
        ["MethodCall"] = "Function", ["MethodName"] = "Function", ["FunctionCall"] = "Function",
        ["JavaScriptGlobalFunctions"] = "Function", ["JavaScriptIntrinsics"] = "Function", ["FunctionKeywords"] = "Function",
        ["Command"] = "Function",
        // 标签
        ["XmlTag"] = "Tag", ["HtmlTag"] = "Tag", ["Tags"] = "Tag", ["ScriptTag"] = "Tag", ["JavaScriptTag"] = "Tag",
        ["JScriptTag"] = "Tag", ["VBScriptTag"] = "Tag", ["UnknownScriptTag"] = "Tag", ["Selector"] = "Tag",
        ["KnownDocTags"] = "Tag", ["ASPSectionStartEndTags"] = "Tag", ["DocType"] = "Tag", ["XmlDeclaration"] = "Tag",
        // 属性、键名
        ["AttributeName"] = "Attribute", ["Attributes"] = "Attribute", ["UnknownAttribute"] = "Attribute", ["FieldName"] = "Attribute",
        ["Property"] = "Attribute", ["JavaDocTags"] = "Attribute", ["CommentTags"] = "Attribute", ["Link"] = "Attribute",
        ["Image"] = "Attribute", ["FileName"] = "Attribute",
        // 符号
        ["Punctuation"] = "Punctuation", ["Operators"] = "Punctuation", ["Slash"] = "Punctuation", ["Assignment"] = "Punctuation",
        ["CurlyBraces"] = "Punctuation", ["Colon"] = "Punctuation", ["XmlPunctuation"] = "Punctuation", ["LineBreak"] = "Punctuation",
        ["StringInterpolation"] = "Punctuation",
        // 指令
        ["Preprocessor"] = "Preprocessor", ["ASPSection"] = "Preprocessor",
        // 标题
        ["Heading"] = "Heading", ["Heading1"] = "Heading", ["Heading2"] = "Heading", ["Heading3"] = "Heading",
        ["Heading4"] = "Heading", ["Heading5"] = "Heading", ["Heading6"] = "Heading", ["Header"] = "Heading", ["Position"] = "Heading",
        // 错误
        ["RemovedText"] = "Bad", ["BrokenEntity"] = "Bad",
        // 普通文字
        ["UnchangedText"] = "Text", ["Emphasis"] = "Text", ["StrongEmphasis"] = "Text",
        // 关键字
        ["Keywords"] = "Keyword", ["GotoKeywords"] = "Keyword", ["ContextKeywords"] = "Keyword", ["ExceptionKeywords"] = "Keyword",
        ["CheckedKeyword"] = "Keyword", ["UnsafeKeywords"] = "Keyword", ["OperatorKeywords"] = "Keyword",
        ["ParameterModifiers"] = "Keyword", ["Modifiers"] = "Keyword", ["Visibility"] = "Keyword", ["NamespaceKeywords"] = "Keyword",
        ["GetSetAddRemove"] = "Keyword", ["SemanticKeywords"] = "Keyword", ["JavaScriptKeyWords"] = "Keyword",
        ["CompoundKeywords"] = "Keyword", ["Namespace"] = "Keyword", ["Friend"] = "Keyword", ["LoopKeywords"] = "Keyword",
        ["JumpKeywords"] = "Keyword", ["ExceptionHandling"] = "Keyword", ["ControlFlow"] = "Keyword", ["AccessKeywords"] = "Keyword",
        ["SelectionStatements"] = "Keyword", ["IterationStatements"] = "Keyword", ["ExceptionHandlingStatements"] = "Keyword",
        ["JumpStatements"] = "Keyword", ["AccessModifiers"] = "Keyword", ["Package"] = "Keyword", ["ControlStatements"] = "Keyword",
    };
}

/// <summary>
/// 按一套颜色给每种语言准备上色规则。规则来自两处：工作台自己带的（Highlighting 文件夹里的 .xshd，编进程序里），
/// 和 AvalonEdit 自带的。同名的先用自己带的。规则里的颜色全部换成配色里对应那一类的颜色。
/// </summary>
public static class CodeHighlighting
{
    static readonly Dictionary<string, string> BuiltIn = new()
    {
        ["Json"] = "Json", ["XML"] = "XML-Mode", ["HTML"] = "HTML-Mode", ["CSS"] = "CSS-Mode", ["PHP"] = "PHP-Mode",
        ["MarkDown"] = "MarkDown-Mode", ["Patch"] = "Patch-Mode", ["C++"] = "CPP-Mode", ["C#"] = "CSharp-Mode",
        ["Java"] = "Java-Mode", ["PowerShell"] = "PowerShell", ["VB"] = "VB-Mode", ["XmlDoc"] = "XmlDoc",
        ["Python"] = "Python-Mode", ["JavaScript"] = "JavaScript-Mode", ["ASP/XHTML"] = "ASPX", ["TSQL"] = "TSQL-Mode",
    };

    static readonly Dictionary<string, IHighlightingDefinition> cache = new();
    static readonly HashSet<string> loading = new();
    static readonly object gate = new();

    /// <summary>工作台自己带的规则在程序里的名字：hl/名字.xshd。</summary>
    public static IEnumerable<string> OwnNames() =>
        typeof(CodeHighlighting).Assembly.GetManifestResourceNames()
            .Where(r => r.StartsWith("hl/", StringComparison.Ordinal) && r.EndsWith(".xshd", StringComparison.Ordinal))
            .Select(r => r[3..^5]);

    /// <summary>name 这种规则按 colors 上好色的样子；没有这种规则返回 null。</summary>
    public static IHighlightingDefinition For(string name, IReadOnlyDictionary<string, Color> colors)
    {
        if (string.IsNullOrEmpty(name)) return null;
        var key = name + "|" + Signature(colors);
        lock (gate)
        {
            if (cache.TryGetValue(key, out var done)) return done;
            if (!loading.Add(key)) return null;      // 互相引用：不再往下套
            try
            {
                var xshd = Load(name);
                if (xshd == null) return null;
                Paint(xshd, colors);
                var definition = HighlightingLoader.Load(xshd, new Resolver(colors));
                cache[key] = definition;
                return definition;
            }
            finally { loading.Remove(key); }
        }
    }

    /// <summary>直接用一份 .xshd 文件（检查规则文件写得对不对时用）。</summary>
    public static IHighlightingDefinition FromFile(string path, IReadOnlyDictionary<string, Color> colors)
    {
        XshdSyntaxDefinition xshd;
        using (var reader = XmlReader.Create(path)) xshd = HighlightingLoader.LoadXshd(reader);
        Paint(xshd, colors);
        return HighlightingLoader.Load(xshd, new Resolver(colors));
    }

    static string Signature(IReadOnlyDictionary<string, Color> colors) =>
        colors == null ? "" : string.Join(",", colors.OrderBy(p => p.Key, StringComparer.Ordinal).Select(p => p.Key + "=" + p.Value));

    /// <summary>读出一份规则（还没上色）。</summary>
    public static XshdSyntaxDefinition Load(string name)
    {
        // 名字里有 # 和 + 的，自带规则文件换个文件名（Highlighting/CSharp.xshd、Cpp.xshd）
        var file = name switch { "C#" => "CSharp", "C++" => "Cpp", _ => name };
        Stream stream = typeof(CodeHighlighting).Assembly.GetManifestResourceStream("hl/" + file + ".xshd");
        if (stream == null && BuiltIn.TryGetValue(name, out var builtin))
            stream = typeof(HighlightingManager).Assembly.GetManifestResourceStream("ICSharpCode.AvalonEdit.Highlighting.Resources." + builtin + ".xshd");
        if (stream == null) return null;
        using (stream)
        using (var reader = XmlReader.Create(stream))
            return HighlightingLoader.LoadXshd(reader);
    }

    /// <summary>把规则里的每一种颜色换成配色里那一类的颜色（只换文字颜色，底色去掉，粗体斜体照旧）。</summary>
    static void Paint(XshdSyntaxDefinition xshd, IReadOnlyDictionary<string, Color> colors)
    {
        if (colors == null) return;
        xshd.AcceptElements(new Painter(colors));
    }

    sealed class Painter : IXshdVisitor
    {
        readonly IReadOnlyDictionary<string, Color> colors;
        public Painter(IReadOnlyDictionary<string, Color> colors) => this.colors = colors;

        void Color(XshdColor color, string fallbackName)
        {
            if (color == null) return;
            var category = CodeTheme.CategoryOf(color.Name ?? fallbackName);
            if (!colors.TryGetValue(category, out var c) && !colors.TryGetValue("Text", out c)) return;
            color.Foreground = new SimpleHighlightingBrush(c);
            color.Background = null;
        }

        void Inline(XshdReference<XshdColor> reference, string fallbackName)
        {
            if (reference.InlineElement != null) Color(reference.InlineElement, fallbackName);
        }

        public object VisitRuleSet(XshdRuleSet ruleSet)
        {
            ruleSet.AcceptElements(this);
            return null;
        }

        public object VisitColor(XshdColor color)
        {
            Color(color, null);
            return null;
        }

        public object VisitKeywords(XshdKeywords keywords)
        {
            Inline(keywords.ColorReference, "Keyword");
            return null;
        }

        public object VisitSpan(XshdSpan span)
        {
            Inline(span.SpanColorReference, "String");
            Inline(span.BeginColorReference, "Punctuation");
            Inline(span.EndColorReference, "Punctuation");
            span.RuleSetReference.InlineElement?.AcceptElements(this);
            return null;
        }

        public object VisitImport(XshdImport import) => null;

        public object VisitRule(XshdRule rule)
        {
            Inline(rule.ColorReference, "Text");
            return null;
        }
    }

    /// <summary>规则里引用别的语言（HTML 里的 JavaScript、CSS）时，也给它上同一套颜色。</summary>
    sealed class Resolver : IHighlightingDefinitionReferenceResolver
    {
        readonly IReadOnlyDictionary<string, Color> colors;
        public Resolver(IReadOnlyDictionary<string, Color> colors) => this.colors = colors;
        public IHighlightingDefinition GetDefinition(string name) => For(name, colors) ?? HighlightingManager.Instance.GetDefinition(name);
    }
}
