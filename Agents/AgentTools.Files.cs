using System.Text;
using Workpanel.Views;

namespace Workpanel;

public static partial class AgentTools
{
    // ───────────────────────── 文件 ─────────────────────────

    /// <summary>主体的工作目录（绝对路径）；没设置或不存在时返回 null，等同于没有文件权限。</summary>
    /// <summary>外部智能体（ACP）用的工作目录：按项目文件夹自动填的不算（见 Agent.WorkDirFromProject），没有就是 null。</summary>
    public static string ExternalWorkDir(Agent a) => a.WorkDirFromProject ? null : WorkDirOf(a);

    public static string WorkDirOf(Agent a)
    {
        if (string.IsNullOrWhiteSpace(a.WorkDir)) return null;
        try
        {
            var full = Path.GetFullPath(a.WorkDir.Trim());
            return Directory.Exists(full) ? LongPath(full.TrimEnd('\\', '/')) : null;
        }
        catch { return null; }
    }

    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
    static extern uint GetLongPathName(string path, StringBuilder buffer, uint size);

    /// <summary>
    /// Windows 上一个文件可能还有一个“短文件名”别名（比如 .env 的别名是 ENV~1）。按名字做的检查会被别名绕过，
    /// 所以先把路径里的别名都换回真实名字。还不存在的那几级（比如正要新建的文件）保持原样。
    /// </summary>
    internal static string LongPath(string full)
    {
        var missing = new Stack<string>();
        var head = full;
        while (!string.IsNullOrEmpty(head))
        {
            var buffer = new StringBuilder(1024);
            var length = GetLongPathName(head, buffer, (uint)buffer.Capacity);
            if (length > 0 && length < buffer.Capacity) { head = buffer.ToString(); break; }

            var parent = Path.GetDirectoryName(head);
            if (parent == null) break;
            missing.Push(Path.GetFileName(head));
            head = parent;
        }
        return missing.Aggregate(head, Path.Combine).TrimEnd('\\');
    }

    internal static bool IsUnder(string path, string root) =>
        path.Equals(root, StringComparison.OrdinalIgnoreCase) ||
        path.StartsWith(root + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);

    /// <summary>
    /// 把模型给的路径解析成工作目录内的绝对路径。出了工作目录、经过链接、碰到密钥文件或
    /// 工作台自己的数据目录，都返回 null 并说明原因。
    /// </summary>
    public static string Resolve(Agent a, string relative, out string error)
    {
        error = null;
        var root = WorkDirOf(a);
        if (root == null) { error = "还没有设置可用的工作目录。"; return null; }

        string full;
        try
        {
            full = LongPath(Path.GetFullPath(Path.Combine(root, (relative ?? "").Trim().Replace('/', '\\'))).TrimEnd('\\'));
        }
        catch { error = "路径格式不正确。"; return null; }

        if (!IsUnder(full, root)) { error = "这个路径在工作目录之外，不允许访问。"; return null; }

        if (FenceOf(full) is { } fence) { error = fence; return null; }

        // 工作目录里的“快捷方式文件夹”（链接）可能指向外面，逐级检查，遇到就拒绝。
        for (var p = full; p != null && p.Length > root.Length; p = Path.GetDirectoryName(p))
        {
            try
            {
                if ((File.Exists(p) || Directory.Exists(p)) &&
                    File.GetAttributes(p).HasFlag(FileAttributes.ReparsePoint))
                { error = "路径经过了一个链接，可能指向工作目录之外，已拒绝。"; return null; }
            }
            catch { }
        }

        if (LooksLikeKeyName(Path.GetFileName(full)))
        { error = "这类文件通常保存密钥，不允许 AI 读写。"; return null; }

        return full;
    }

    // 私钥文件常见的名字：带前缀后缀的也算（比如 C1_id_ed25519、id_rsa_backup）
    static readonly string[] KeyNameParts = { "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519" };

    /// <summary>按名字看，这个文件是不是通常用来存密钥的。</summary>
    internal static bool LooksLikeKeyName(string fileName)
    {
        var name = (fileName ?? "").ToLowerInvariant();
        return SecretNames.Any(s => name == s || name.StartsWith(s + ".")) ||
               KeyNameParts.Any(name.Contains) ||
               SecretExtensions.Contains(Path.GetExtension(name));
    }

    static string Canonical(string path)
    {
        try { return LongPath(Path.GetFullPath(Environment.ExpandEnvironmentVariables(path.Trim().Trim('"'))).TrimEnd('\\')); }
        catch { return null; }
    }

    /// <summary>
    /// 工作台自己的、任何 AI 都不许碰的文件夹：数据文件夹（所有会话、权限、加密的密码）、
    /// 程序所在的文件夹（工作台本身、自带的 Claude Code）。工作目录可以把它们包在里面，但里面的东西照样碰不到。
    /// </summary>
    internal static List<(string path, string why)> FencedFolders()
    {
        var list = new List<(string path, string why)>();
        void Add(string path, string why)
        {
            var full = path == null ? null : Canonical(path);
            if (full != null && list.All(f => !f.path.Equals(full, StringComparison.OrdinalIgnoreCase))) list.Add((full, why));
        }
        Add(Store.Dir, "这是工作台自己的数据文件夹（里面有所有主体的会话、权限设置和加密的密码），不允许 AI 访问。");
        Add(AppContext.BaseDirectory, "这是工作台程序所在的文件夹，不允许 AI 访问。工作台的源代码在别处，改源代码不需要碰这里。");
        if (ClaudeCode.OwnExe() is { } own) Add(Path.GetDirectoryName(own), "这是工作台自带的 Claude Code 程序，不允许 AI 访问。");
        Add(PrivateRoot, PrivateWhy);
        return list;
    }

    const string PrivateWhy = "这是工作台给各个主体准备的专属文件夹，不允许 AI 访问。";

    /// <summary>
    /// 各个主体的专属空文件夹都放在这里：外部智能体、Claude Code 主体没有工作目录可用时，就在自己那一格里干活。
    /// 不能放进数据文件夹或程序文件夹：外部智能体自己读文件、不来请求许可，放在那里它一开工就挨着所有会话和加密的密钥。
    /// 平常（数据在程序文件夹的 data 里）放在程序文件夹旁边，比如 源代码\dist 旁边的 源代码\agent-workspaces；
    /// 用 WORKPANEL_DATA 另指了数据文件夹时放在数据文件夹旁边（每次测试各用各的）；都不合适时放在本机的应用数据文件夹里。
    /// 它本身也是禁区（见 FencedFolders）：别的 AI 碰不到，各个主体只在自己那一格里干活。
    /// </summary>
    internal static string PrivateRoot => privateRoot.Value;
    static readonly Lazy<string> privateRoot = new(FindPrivateRoot);

    static string FindPrivateRoot()
    {
        var data = Canonical(Store.Dir);
        var program = Canonical(AppContext.BaseDirectory);
        string Beside(string folder) => folder != null && Path.GetDirectoryName(folder) is { } parent ? Path.Combine(parent, "agent-workspaces") : null;
        // 上一级要真的存在，并且和数据、程序文件夹互不包含
        bool Clear(string p) => p != null && Directory.Exists(Path.GetDirectoryName(p)) &&
                                new[] { data, program }.All(f => f == null || !(IsUnder(p, f) || IsUnder(f, p)));

        var candidate = data != null && data.Equals(Canonical(Path.Combine(AppContext.BaseDirectory, "data")), StringComparison.OrdinalIgnoreCase)
            ? Beside(program)
            : Environment.GetEnvironmentVariable("WORKPANEL_DATA") is { Length: > 0 } ? Beside(data) : null;
        if (Clear(candidate)) return Canonical(candidate);
        // 落到这里还和数据文件夹重叠的话（比如数据文件夹就设在这里），外部智能体开工前的检查会拒绝，见 FenceClash
        return Canonical(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Workpanel", "agent-workspaces"));
    }

    /// <summary>这个主体的专属空文件夹（只算出路径，不创建）。</summary>
    internal static string PrivateFolderPath(Agent a) => Path.Combine(PrivateRoot, a.Id ?? "");

    /// <summary>这个主体的专属空文件夹，还没有就建一个。</summary>
    internal static string PrivateFolder(Agent a)
    {
        var id = a.Id ?? "";
        if (id.Trim('.').Length == 0 || id.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
            throw new InvalidOperationException("这个主体的编号不能用作文件夹名，没法给它准备专属文件夹。");
        var dir = PrivateFolderPath(a);
        Directory.CreateDirectory(dir);
        return dir;
    }

    /// <summary>这个禁区是不是“各个主体的专属文件夹”那一项（按原因认，见 FenceClash）。</summary>
    internal static bool IsPrivateFence((string path, string why) fence) => fence.why == PrivateWhy;

    /// <summary>
    /// 外部智能体在 cwd 里干活会不会碰到禁区：它自己读写文件、不来逐个请求许可，工作台没法替它挡住，重叠了就只能整个拒绝。
    /// 返回重叠的那个禁区，没有就是 null。它自己的专属文件夹本来就在“专属文件夹”那个禁区里面，这一项对它不算；
    /// 其余的照样查（专属文件夹万一落进了数据或程序文件夹，同样拒绝）。
    /// </summary>
    internal static (string path, string why)? FenceClash(Agent a, string cwd)
    {
        var mine = cwd.Equals(PrivateFolderPath(a), StringComparison.OrdinalIgnoreCase);
        foreach (var f in FencedFolders())
        {
            // 按原因认出“专属文件夹”那一项：它万一和数据文件夹是同一处，列表里只留了数据文件夹那一项，那一项照样要查
            if (mine && IsPrivateFence(f)) continue;
            if (IsUnder(f.path, cwd) || IsUnder(cwd, f.path)) return f;
        }
        return null;
    }

    /// <summary>
    /// 单个的禁区文件：服务器设置里用到的私钥文件（不管叫什么名字、放在哪里），
    /// 还有放在程序文件夹外面、用来打开工作台的那个 exe（传话筒也是靠它启动的，被改掉就等于改了工作台本身）。
    /// </summary>
    internal static List<string> FencedFiles()
    {
        var list = Store.Config.Servers.Where(s => !string.IsNullOrWhiteSpace(s.KeyPath)).Select(s => Canonical(s.KeyPath)).Where(p => p != null).ToList();
        if (ProgramExe() is { } exe) list.Add(exe);
        return list.Distinct(StringComparer.OrdinalIgnoreCase).ToList();
    }

    static string ProgramExe() => SourceCode.OutsideExe is { } exe ? Canonical(exe) : null;

    /// <summary>这个位置（绝对路径，已换成长文件名）是否在上面那些禁区里；是的话返回给 AI 看的原因。</summary>
    internal static string FenceOf(string full)
    {
        foreach (var (path, why) in FencedFolders())
            if (IsUnder(full, path)) return why;
        if (ProgramExe() is { } exe && exe.Equals(full, StringComparison.OrdinalIgnoreCase))
            return "这是打开工作台用的程序本身，不允许 AI 读写。";
        return FencedFiles().Any(f => f.Equals(full, StringComparison.OrdinalIgnoreCase))
            ? "这是服务器登录用的密钥文件，不允许 AI 读写。"
            : null;
    }

    /// <summary>文件开头就是一把私钥（不管它叫什么名字）。</summary>
    internal static bool LooksLikePrivateKey(string path)
    {
        try
        {
            using var fs = File.OpenRead(path);
            var head = new byte[Math.Min(4096, (int)Math.Min(fs.Length, 4096))];
            var read = fs.Read(head, 0, head.Length);
            return Encoding.ASCII.GetString(head, 0, read).Contains("PRIVATE KEY-----");
        }
        catch { return false; }
    }

    static string Rel(Agent a, string full)
    {
        var root = WorkDirOf(a);
        return full.Length <= root.Length ? "." : full.Substring(root.Length + 1);
    }

    static bool LooksBinary(string path)
    {
        using var fs = File.OpenRead(path);
        var buffer = new byte[Math.Min(8192, (int)Math.Min(fs.Length, 8192))];
        var read = fs.Read(buffer, 0, buffer.Length);
        return Array.IndexOf(buffer, (byte)0, 0, read) >= 0;
    }

    static ToolOutcome ListFiles(Agent a, ToolCall call)
    {
        var dir = Resolve(a, call.Str("path"), out var error);
        if (dir == null) return ToolOutcome.Fail(error, "已拒绝：" + error);
        if (!Directory.Exists(dir)) return ToolOutcome.Fail("没有这个文件夹。", "文件夹不存在");

        var entries = new List<string>();
        foreach (var d in Directory.GetDirectories(dir).OrderBy(x => x))
            entries.Add(Path.GetFileName(d) + "\\");
        foreach (var f in Directory.GetFiles(dir).OrderBy(x => x))
            entries.Add($"{Path.GetFileName(f)}  （{new FileInfo(f).Length:N0} 字节）");

        var sb = new StringBuilder($"{Show(Rel(a, dir))} 下共 {entries.Count} 项");
        if (entries.Count > MaxListEntries) sb.Append($"，只列出前 {MaxListEntries} 项");
        sb.AppendLine("：");
        foreach (var e in entries.Take(MaxListEntries)) sb.AppendLine(e);
        return ToolOutcome.Ok(sb.ToString(), $"{entries.Count} 项");
    }

    static ToolOutcome ReadFile(Agent a, ToolCall call)
    {
        var path = Resolve(a, call.Str("path"), out var error);
        if (path == null) return ToolOutcome.Fail(error, "已拒绝：" + error);
        if (!File.Exists(path)) return ToolOutcome.Fail("没有这个文件。", "文件不存在");
        if (new FileInfo(path).Length > MaxFileBytes)
            return ToolOutcome.Fail($"文件超过 {MaxFileBytes / 1024 / 1024} MB，太大了，无法读取。", "文件太大");
        if (LooksBinary(path)) return ToolOutcome.Fail("这不是文本文件，无法读取。", "不是文本文件");
        if (LooksLikePrivateKey(path)) return ToolOutcome.Fail("这个文件里是一把私钥，不允许 AI 读取。", "已拒绝：是私钥");

        var lines = File.ReadAllLines(path);
        var start = Math.Max(1, call.Int("start_line") ?? 1);
        var max = Math.Clamp(call.Int("max_lines") ?? DefaultReadLines, 1, 2000);
        var end = Math.Min(lines.Length, start + max - 1);

        var sb = new StringBuilder();
        sb.AppendLine(end < lines.Length || start > 1
            ? $"{Rel(a, path)} 共 {lines.Length} 行，下面是第 {start}–{end} 行（其余部分用 start_line 继续读）："
            : $"{Rel(a, path)} 共 {lines.Length} 行：");
        for (var i = start; i <= end; i++) sb.Append(i).Append('\t').AppendLine(lines[i - 1]);
        return ToolOutcome.Ok(sb.ToString(), $"读了 {Math.Max(0, end - start + 1)} 行");
    }

    static ToolOutcome SearchText(Agent a, ToolCall call)
    {
        var dir = Resolve(a, call.Str("path"), out var error);
        if (dir == null) return ToolOutcome.Fail(error, "已拒绝：" + error);
        if (!Directory.Exists(dir)) return ToolOutcome.Fail("没有这个文件夹。", "文件夹不存在");
        var query = call.Str("query");

        var hits = new List<string>();
        var total = 0;
        var pending = new Stack<string>();
        pending.Push(dir);
        while (pending.Count > 0)
        {
            var current = pending.Pop();
            foreach (var d in Directory.GetDirectories(current))
            {
                if (SkipDirs.Contains(Path.GetFileName(d), StringComparer.OrdinalIgnoreCase)) continue;
                if (Resolve(a, Rel(a, d), out _) != null) pending.Push(d);
            }
            foreach (var f in Directory.GetFiles(current))
            {
                if (Resolve(a, Rel(a, f), out _) == null) continue;
                try
                {
                    if (new FileInfo(f).Length > MaxFileBytes / 2 || LooksBinary(f) || LooksLikePrivateKey(f)) continue;
                    var n = 0;
                    foreach (var line in File.ReadLines(f))
                    {
                        n++;
                        if (line.IndexOf(query, StringComparison.OrdinalIgnoreCase) < 0) continue;
                        total++;
                        if (hits.Count < MaxSearchHits) hits.Add($"{Rel(a, f)}:{n}: {Clip(line.Trim(), 200)}");
                    }
                }
                catch { }
            }
        }

        if (total == 0) return ToolOutcome.Ok("没有找到。", "0 处");
        var head = total > hits.Count ? $"共找到 {total} 处，只列出前 {hits.Count} 处：" : $"共找到 {total} 处：";
        return ToolOutcome.Ok(head + "\n" + string.Join("\n", hits), $"{total} 处");
    }

    /// <summary>
    /// 用户对这个主体“完全放开”了哪些地方（本机、哪几台服务器）：在这些地方它改文件、运行命令都不再弹确认框。
    /// 一个都没有就返回空列表。界面上的标记、定时任务的确认框都用它，免得各说各的。
    /// </summary>
    internal static List<string> FullyOpen(Agent a)
    {
        var places = new List<string>();
        if (a == null) return places;
        if (a.FullLocal) places.Add("本机");
        places.AddRange(Store.Config.Servers.Where(s => ServerTools.Unconfirmed(a, s)).Select(s => $"服务器「{s.Name}」"));
        return places;
    }

    /// <summary>修改前把原文件存一份到 备份文件夹\时间\相对路径，返回备份位置。</summary>
    internal static string Backup(Agent a, string path)
    {
        var target = Path.Combine(Store.Dir, "backups", DateTime.Now.ToString("yyyyMMdd-HHmmss"), a.Name, Rel(a, path));
        Directory.CreateDirectory(Path.GetDirectoryName(target));
        File.Copy(path, target, true);
        return target;
    }

    static readonly ToolOutcome WriteDenied = ToolOutcome.Fail("用户拒绝了这次修改。请不要重试同样的修改，先问问用户想怎么做。", "用户已拒绝");

    /// <summary>
    /// 需要用户点头时弹出确认框。返回 null 表示可以改；否则返回要交回给 AI 的结果：
    /// 用户拒绝了，或者这一轮对话已经结束、确认框自己关掉了（这种情况如实说“已作废”，不说成用户拒绝）。
    /// </summary>
    static ToolOutcome ApproveWrite(Agent a, RunContext ctx, string title, string detail)
    {
        if (ctx.Token.IsCancellationRequested) return Abandoned;
        if (a.Files == CodeAccess.WriteAuto || ctx.ApproveAllWrites) return null;
        var answer = ConfirmDialog.Ask(a.Name, title, detail, offerAll: true, cancel: ctx.Token);
        if (ctx.Token.IsCancellationRequested) return Abandoned;
        if (answer == ConfirmResult.Deny) return WriteDenied;
        if (answer == ConfirmResult.AllowAll) ctx.ApproveAllWrites = true;
        return null;
    }

    static ToolOutcome WriteFile(Agent a, ToolCall call, RunContext ctx)
    {
        var path = Resolve(a, call.Str("path"), out var error);
        if (path == null) return ToolOutcome.Fail(error, "已拒绝：" + error);
        if (Directory.Exists(path)) return ToolOutcome.Fail("这是一个文件夹，不能当文件写。", "目标是文件夹");
        var content = call.Str("content");
        var exists = File.Exists(path);

        var detail = (exists ? $"覆盖已有文件（原文件 {new FileInfo(path).Length:N0} 字节，会先自动备份）" : "新建文件") +
                     $"\n位置：{path}\n\n──── 新内容 ────\n{content}";
        var bom = exists && HasUtf8Bom(path);
        if (ApproveWrite(a, ctx, exists ? $"想覆盖文件 {Rel(a, path)}" : $"想新建文件 {Rel(a, path)}", detail) is { } refusedWrite)
            return refusedWrite;

        var backup = exists ? Backup(a, path) : null;
        Directory.CreateDirectory(Path.GetDirectoryName(path));
        File.WriteAllText(path, content, new UTF8Encoding(bom));
        return ToolOutcome.Ok(exists ? $"已覆盖 {Rel(a, path)}。原文件备份在：{backup}" : $"已新建 {Rel(a, path)}。",
            exists ? "已覆盖（原文件已备份）" : "已新建");
    }

    static ToolOutcome EditFile(Agent a, ToolCall call, RunContext ctx)
    {
        var path = Resolve(a, call.Str("path"), out var error);
        if (path == null) return ToolOutcome.Fail(error, "已拒绝：" + error);
        if (!File.Exists(path)) return ToolOutcome.Fail("没有这个文件。新建文件请用 write_file。", "文件不存在");
        if (new FileInfo(path).Length > MaxFileBytes || LooksBinary(path))
            return ToolOutcome.Fail("文件太大或不是文本文件，无法修改。", "无法修改");

        var text = File.ReadAllText(path);
        string oldText = call.Str("old_text"), newText = call.Str("new_text");
        if (oldText.Length == 0) return ToolOutcome.Fail("old_text 不能为空。", "参数不完整");

        // 模型给的换行通常是 \n，而 Windows 文件多半是 \r\n，先对齐再比对。
        if (text.Contains("\r\n") && !oldText.Contains("\r\n"))
        {
            oldText = oldText.Replace("\n", "\r\n");
            newText = newText.Replace("\r\n", "\n").Replace("\n", "\r\n");
        }

        var first = text.IndexOf(oldText, StringComparison.Ordinal);
        if (first < 0) return ToolOutcome.Fail("在文件里没有找到 old_text。请先 read_file 确认原文，要求一字不差。", "没找到要替换的原文");
        if (text.IndexOf(oldText, first + oldText.Length, StringComparison.Ordinal) >= 0)
            return ToolOutcome.Fail("old_text 在文件里出现了不止一次。请多带几行上下文，让它只匹配一处。", "原文不唯一");

        var detail = $"位置：{path}\n\n──── 原来 ────\n{call.Str("old_text")}\n\n──── 改成 ────\n{call.Str("new_text")}";
        var updated = text.Substring(0, first) + newText + text.Substring(first + oldText.Length);
        var bom = HasUtf8Bom(path);
        if (ApproveWrite(a, ctx, $"想修改文件 {Rel(a, path)}", detail) is { } refusedEdit)
            return refusedEdit;

        var backup = Backup(a, path);
        File.WriteAllText(path, updated, new UTF8Encoding(bom));
        return ToolOutcome.Ok($"已修改 {Rel(a, path)}。原文件备份在：{backup}", "已修改（原文件已备份）");
    }

    /// <summary>
    /// 弹确认框问用户“允许 / 拒绝”，没有“本轮都允许”——给每一次都必须单独过目的操作用（服务器上的改动、面板上的改动）。
    /// 不管从哪个线程调用，框都在界面线程上弹。返回 false 表示用户拒绝。
    /// </summary>
    /// <summary>发起请求的那一轮已经结束或被停止：确认框已经自己关掉，这个操作作废，什么都没做。</summary>
    internal static ToolOutcome Abandoned => ToolOutcome.Fail(
        "这次请求已经作废：发起它的那一轮对话已经结束或被停止，确认框自动关掉了，什么都没有做。", "已作废（这一轮已结束）");

    /// <summary>同上，用在没有弹确认框（完全放开），或者用户已经允许、之后才停下的地方。</summary>
    internal static ToolOutcome Stopped => ToolOutcome.Fail(
        "这次请求已经作废：发起它的那一轮对话已经结束或被停止，什么都没有做。", "已作废（这一轮已结束）");

    internal static bool Confirm(Agent a, string title, string detail, CancellationToken cancel = default, string hint = null)
    {
        ConfirmResult Ask() => ConfirmDialog.Ask(a.Name, title, detail, offerAll: false, cancel: cancel, hint: hint);
        var dispatcher = System.Windows.Application.Current?.Dispatcher;
        var answer = dispatcher == null || dispatcher.CheckAccess() ? Ask() : dispatcher.Invoke(Ask);
        return answer != ConfirmResult.Deny;
    }

    internal static bool HasUtf8Bom(string path)
    {
        using var fs = File.OpenRead(path);
        return fs.Length >= 3 && fs.ReadByte() == 0xEF && fs.ReadByte() == 0xBB && fs.ReadByte() == 0xBF;
    }
}
