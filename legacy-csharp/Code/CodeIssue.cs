using System.Xml;
using Acornima;
using YamlDotNet.Core;
using JsParser = Acornima.Parser;
using YamlParser = YamlDotNet.Core.Parser;
using YamlEvents = YamlDotNet.Core.Events;

namespace Workpanel;

/// <summary>
/// 一处语法错误。Offset/Length 是在整段文字里的位置（标红用）；Line/Column 从 1 数起（给人看）。
/// Sure：是真正的解析器查出来的（一定有错）；false 是按括号、引号、缩进推断的（很可能有错）。
/// </summary>
public sealed record CodeIssue(int Offset, int Length, int Line, int Column, string Message, bool Sure)
{
    /// <summary>消息最长这么多字（有的消息里带着文件里的名字，可能很长；太长的字摆到界面上会卡）。</summary>
    const int MaxMessage = 300;

    public static CodeIssue At(string text, int offset, int length, string message, bool sure)
    {
        offset = Math.Clamp(offset, 0, text.Length);
        length = Math.Clamp(length, 0, text.Length - offset);
        var (line, column) = CodeCheck.LineColumn(text, offset);
        message ??= "";
        if (message.Length > MaxMessage) message = message[..(char.IsHighSurrogate(message[MaxMessage - 1]) ? MaxMessage - 1 : MaxMessage)] + "…";
        return new CodeIssue(offset, length, line, column, message, sure);
    }

    public string Where => $"第 {Line} 行，第 {Column} 列";

    public override string ToString() => $"{Where}：{Message}";
}

/// <summary>检查的结果。Note：没有检查（或者只查了一部分）的原因，给人看；空 = 照常检查完了。</summary>
public sealed record CodeCheckResult(IReadOnlyList<CodeIssue> Issues, string Note)
{
    public static readonly CodeCheckResult Clean = new(Array.Empty<CodeIssue>(), "");
    public static CodeCheckResult Skipped(string why) => new(Array.Empty<CodeIssue>(), why);
    public static CodeCheckResult One(CodeIssue issue) => issue == null ? Clean : new(new[] { issue }, "");
}
