namespace Workpanel;

sealed partial class ShellCheck
{
    // ───────────────────────── here-document ─────────────────────────

    /// <summary>&lt;&lt;EOF、&lt;&lt;-EOF、&lt;&lt;'EOF'、&lt;&lt;"EOF"、&lt;&lt;\EOF：记下结尾的标记，到这一行末尾再跳过它的内容。</summary>
    int Heredoc(int i)
    {
        var k = i + 2;
        var tabs = At(k) == '-';
        if (tabs) k++;
        while (k < n && s[k] is ' ' or '\t') k++;
        var tag = new System.Text.StringBuilder();
        while (k < n && !IsMeta(s[k]))
        {
            var c = s[k];
            if (c is '\'' or '"')
            {
                var close = s.IndexOf(c, k + 1);
                if (close < 0) { Fail(k, 1, "here-document 的结尾标记引号没有配对"); return n; }
                tag.Append(s, k + 1, close - k - 1);
                k = close + 1;
                continue;
            }
            if (c == '\\') { if (k + 1 < n) tag.Append(s[k + 1]); k += 2; continue; }
            tag.Append(c);
            k++;
        }
        if (tag.Length == 0) { Fail(i, 2, "<< 后面要写 here-document 的结尾标记（比如 <<EOF）"); return n; }
        heredocs.Add((tag.ToString(), tabs, i));
        return k;
    }

    /// <summary>i 是 here-document 内容的第一行。按顺序跳过这一行里每个 here-document 的内容，返回后面的位置。</summary>
    int SkipHeredocs(int i)
    {
        foreach (var (tag, tabs, at) in heredocs)
        {
            var found = false;
            var body = i;
            while (i < n)
            {
                Tick();
                var end = LineEnd(i);
                var line = s[i..end].TrimEnd('\r');
                if (tabs) line = line.TrimStart('\t');
                i = Math.Min(n, end + 1);
                if (line == tag) { found = true; break; }
            }
            if (!found)
            {
                Fail(at, 2 + (tabs ? 1 : 0) + tag.Length, HeredocMissing(body, tag, tabs));
                return n;
            }
        }
        heredocs.Clear();
        return i;
    }

    /// <summary>here-document 一直没有结尾：找找有没有“差一点”的结尾行（前后多了空格、大小写不对），说清楚是哪一行、错在哪。</summary>
    string HeredocMissing(int body, string tag, bool tabs)
    {
        var head = $"here-document 没有结束：<<{(tabs ? "-" : "")}{tag} 一直到最后都没有单独一行的 {tag}";
        for (var i = body; i < n;)
        {
            Tick();
            var end = LineEnd(i);
            var raw = s[i..end].TrimEnd('\r');
            var line = tabs ? raw.TrimStart('\t') : raw;
            var lineAt = i;
            i = end + 1;
            var trimmed = line.Trim(' ', '\t');
            if (trimmed == tag)
            {
                if (line.Length > 0 && line[0] is ' ' or '\t')
                    return head + (tabs ? $"（第 {LineOf(lineAt)} 行的 {tag} 前面有空格：<<- 只去掉 Tab，不去掉空格）"
                                        : $"（第 {LineOf(lineAt)} 行的 {tag} 前面有缩进：结尾标记要顶格写，要缩进请用 <<- 和 Tab）");
                return head + $"（第 {LineOf(lineAt)} 行的 {tag} 后面多了空格或 Tab）";
            }
            if (string.Equals(trimmed, tag, StringComparison.OrdinalIgnoreCase))
                return head + $"（第 {LineOf(lineAt)} 行写成了 {trimmed}，要和 <<{tag} 的大小写一样）";
        }
        return head;
    }
}
