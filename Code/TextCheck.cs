namespace Workpanel;

/// <summary>
/// 手写的语法检查（Python、Shell、C 一类……）共用的部分：要查的文字、记第一处错、取字符、算行号、隔一会儿看看要不要停。
/// 它们都是按括号、引号、缩进推断的：查到的算“可能有错”，只记第一处。
/// </summary>
abstract class TextCheck
{
    protected readonly string s;
    protected int n;                        // 查到哪里为止：一般是文字的长度（查 PostgreSQL 的函数体时临时改成函数体的结尾）
    protected readonly CancellationToken cancel;
    protected CodeIssue error;
    int steps;

    protected TextCheck(string text, CancellationToken cancel)
    {
        s = text;
        n = text.Length;
        this.cancel = cancel;
    }

    protected bool Failed => error != null;

    protected void Fail(int at, int length, string message)
    {
        if (error != null) return;
        error = CodeIssue.At(s, at, Math.Max(1, length), message, false);
    }

    protected char At(int i) => i >= 0 && i < n ? s[i] : '\0';

    protected int LineOf(int at) => CodeCheck.LineColumn(s, at).line;

    /// <summary>每走一步调一次：隔一千来步看看该不该停了（文字又改了、查得太久）。</summary>
    protected void Tick()
    {
        if ((++steps & 0x3FF) == 0) cancel.ThrowIfCancellationRequested();
    }

    protected bool FirstOnLine(int at) => FirstOnLine(s, at);

    /// <summary>at 前面、同一行里只有空格和 Tab。</summary>
    public static bool FirstOnLine(string s, int at)
    {
        for (var k = at - 1; k >= 0 && s[k] != '\n'; k--)
            if (s[k] != ' ' && s[k] != '\t') return false;
        return true;
    }
}
