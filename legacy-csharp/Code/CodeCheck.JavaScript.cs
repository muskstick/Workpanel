using System.Text.RegularExpressions;
using Acornima;
using JsParser = Acornima.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

public static partial class CodeCheck
{
    // ───────────────────────── JavaScript ─────────────────────────

    // 行首（前面只能有空格、Tab）的 import / export。不用 ^\s*：\s 会跨过换行，一长串空行时慢得要命
    static readonly Regex ModuleWords = new(@"^[ \t]*(?:import\s*[\w{*'""(]|export\s)", RegexOptions.Multiline | RegexOptions.CultureInvariant);
    static readonly Regex JsxLike = new(@"(?:return|=>|[=(,:?&|])\s*<\s*(?:[A-Za-z][\w.:-]*|>)", RegexOptions.CultureInvariant);

    static CodeCheckResult JavaScript(string text)
    {
        if (string.IsNullOrWhiteSpace(text)) return CodeCheckResult.Clean;
        if (MaxDepth(text) > 1500) return CodeCheckResult.Skipped("嵌套太深，没有检查语法");
        var options = new ParserOptions
        {
            EcmaVersion = EcmaVersion.Latest,
            AllowReturnOutsideFunction = true,          // Node.js 的 CommonJS 文件最外层可以 return
            AllowNewTargetOutsideFunction = true,       // 同样的道理（CommonJS 外面包着一层函数），最外层可以写 new.target
            AllowHashBang = true,                       // #!/usr/bin/env node
            Tolerant = false,
        };
        var moduleFirst = ModuleWords.IsMatch(text);
        ParseErrorException first, second;
        try
        {
            if (moduleFirst) new JsParser(options).ParseModule(text);
            else new JsParser(options).ParseScript(text);
            return CodeCheckResult.Clean;
        }
        catch (ParseErrorException ex) { first = ex; }
        try
        {
            if (moduleFirst) new JsParser(options).ParseScript(text);
            else new JsParser(options).ParseModule(text);
            return CodeCheckResult.Clean;
        }
        catch (ParseErrorException ex) { second = ex; }

        if (JsxLike.IsMatch(text)) return CodeCheckResult.Skipped("看起来里面有 JSX（<标签> 写在代码里），这里不检查语法");
        // 两种都不过：用走得更远的那一次（另一次可能卡在只是“模块 / 普通脚本”才有的规矩上，比如最外层的 await、0 开头的八进制数）
        var error = ErrorOffset(text, second) > ErrorOffset(text, first) ? second : first;
        var (at, length) = Mark(text, ErrorOffset(text, error));
        return CodeCheckResult.One(CodeIssue.At(text, at, length, JsMessage(error.Error?.Description ?? error.Message), true));
    }

    static int ErrorOffset(string text, ParseErrorException error) =>
        error.Error is { IsIndexDefined: true } e ? e.Index
        : error.LineNumber > 0 ? OffsetOf(text, error.LineNumber, error.Column + 1) : text.Length;

    static int MaxDepth(string text)
    {
        int depth = 0, max = 0;
        foreach (var c in text)
        {
            if (c is '(' or '[' or '{') { if (++depth > max) max = depth; }
            else if (c is ')' or ']' or '}') depth = Math.Max(0, depth - 1);
        }
        return max;
    }

    static readonly (Regex pattern, string chinese)[] JsWords =
    {
        (new(@"^Unexpected token '?(.+?)'?$"), "这里不该出现 $1"),
        (new(@"^Unexpected token$"), "这里有一个不该出现的符号"),
        (new(@"^Unexpected end of input$"), "代码没写完就结束了（是不是少了 }、) 或 ]？）"),
        (new(@"^Unterminated string constant$"), "字符串没有结束：缺少右边的引号"),
        (new(@"^Unterminated template.*$"), "模板字符串（`）没有结束"),
        (new(@"^Unterminated comment$"), "注释没有结束：缺少 */"),
        (new(@"^Unterminated regular expression$"), "正则表达式没有结束：缺少右边的 /"),
        (new(@"^Unexpected identifier '?(.+?)'?$"), "这里不该出现 $1（是不是前面少了逗号、运算符或者分号？）"),
        (new(@"^Unexpected identifier$"), "这里不该出现这个名字（是不是前面少了逗号、运算符或者分号？）"),
        (new(@"^Unexpected number$"), "这里不该出现数字"),
        (new(@"^Unexpected string$"), "这里不该出现字符串（是不是前面少了逗号？）"),
        (new(@"^Unexpected keyword '?(.+?)'?$"), "这里不该出现关键字 $1"),
        (new(@"^Unexpected reserved word$"), "这里不该出现保留字"),
        (new(@"^Invalid or unexpected token$"), "这里有一个无效的符号"),
        (new(@"^Identifier '(.+?)' has already been declared$"), "名字 $1 已经声明过了"),
        (new(@"^Missing initializer in const declaration$"), "const 声明的时候必须给值"),
        (new(@"^Invalid left-hand side in assignment$"), "等号左边不能被赋值"),
        (new(@"^Illegal return statement$"), "return 只能写在函数里"),
        (new(@"^Illegal break statement$"), "break 只能写在循环或 switch 里"),
        (new(@"^Illegal continue statement.*$"), "continue 只能写在循环里"),
        (new(@"^Octal literals are not allowed in strict mode\.?$"), "严格模式里不能写 0 开头的八进制数"),
        (new(@"^Unexpected strict mode reserved word$"), "严格模式里不能用这个保留字"),
        (new(@"^Cannot use import statement outside a module$"), "import 只能用在模块里"),
        (new(@"^Unexpected character '?(.+?)'?$"), "这里不该出现字符 $1"),
        (new(@"^'?await'? is only valid in async functions.*$"), "await 只能写在 async 函数里（或者模块的最外层）"),
        (new(@"^Invalid tagged template on optional chain$"), "?. 后面不能直接跟模板字符串（`…`）"),
    };

    static string JsMessage(string description)
    {
        description = (description ?? "").Trim();
        description = Regex.Replace(description, @"\s*\(\d+:\d+\)$", "");
        foreach (var (pattern, chinese) in JsWords)
            if (pattern.IsMatch(description)) return pattern.Replace(description, chinese);
        return "JavaScript 语法错误：" + description;
    }
}
