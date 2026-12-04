using System.Diagnostics;
using System.Text;

namespace Workpanel;

/// <summary>
/// 「设置 → 程序」里的“编译并换上新版本”：AI（或用户自己）改了工作台的源代码之后，由这里重新编译，
/// 用户同意后关掉工作台、换上新编译的程序、再打开。换之前把现在的程序备份一份，随时可以退回。
///
/// 编译和中间文件都放在数据文件夹的 updates 里：那里任何 AI 都碰不到，编译好的程序在换上之前不会被偷偷改掉。
/// 只有用户点按钮才会编译和替换，AI 没有这样的工具。
/// </summary>
public static class SourceCode
{
    public const string Project = "Workpanel.csproj";

    static string Full(string path)
    {
        try { return Path.GetFullPath(Environment.ExpandEnvironmentVariables(path.Trim().Trim('"'))).TrimEnd('\\'); }
        catch { return null; }
    }

    static bool HasProject(string dir) => dir != null && File.Exists(Path.Combine(dir, Project));

    /// <summary>源代码所在的文件夹：设置里填了就用它（里面要真有 Workpanel.csproj），否则从程序所在的位置往上找。找不到返回 null。</summary>
    public static string Dir()
    {
        var set = Store.Config.SourceDir ?? "";
        if (set.Trim().Length > 0) return HasProject(Full(set)) ? Full(set) : null;
        return Detect();
    }

    /// <summary>从程序所在的位置往上找源代码（发布到 源代码\dist 时，上一级就是）。</summary>
    public static string Detect()
    {
        for (var d = new DirectoryInfo(AppContext.BaseDirectory); d != null; d = d.Parent)
            if (HasProject(d.FullName)) return d.FullName.TrimEnd('\\');
        return null;
    }

    public static string ProgramDir => AppContext.BaseDirectory.TrimEnd('\\');
    static string Updates => Path.Combine(Path.GetFullPath(Store.Dir), "updates");
    /// <summary>编译、下载新版本用的文件夹（在数据文件夹里，AI 碰不到）。</summary>
    public static string UpdatesDir => Updates;
    public static string Staged => Path.Combine(Updates, "new");
    public static string Previous => Path.Combine(Updates, "previous");
    static string BuildDir => Path.Combine(Updates, "build");
    public static string ApplyLog => Path.Combine(Updates, "apply.log");

    public static bool HasPrevious => File.Exists(Path.Combine(Previous, "Workpanel.dll"));

    /// <summary>
    /// 程序文件夹里没有 Workpanel.exe：本机的放法是 dist 里只有程序文件，没有 exe，
    /// 由源代码最外层的「打开工作台.exe」直接加载 dist 里的程序。
    /// 换程序时就不往程序文件夹里放 exe，换完从外面那个 exe 重新打开。
    /// </summary>
    public static bool ExeOutside => !File.Exists(Path.Combine(ProgramDir, "Workpanel.exe"));

    /// <summary>打开工作台用的那个 exe 在程序文件夹外面时，返回它的位置（它本身也是 AI 的禁区）；否则返回 null。</summary>
    public static string OutsideExe =>
        Environment.ProcessPath is { } exe && !string.Equals(Path.GetDirectoryName(exe)?.TrimEnd('\\'), ProgramDir, StringComparison.OrdinalIgnoreCase) &&
        !string.Equals(Path.GetFileName(exe), "dotnet.exe", StringComparison.OrdinalIgnoreCase)
            ? exe
            : null;

    static string Dotnet()
    {
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries))
        {
            try
            {
                var candidate = Path.Combine(dir.Trim().Trim('"'), "dotnet.exe");
                if (File.Exists(candidate)) return candidate;
            }
            catch { }
        }
        var standard = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "dotnet", "dotnet.exe");
        return File.Exists(standard) ? standard : null;
    }

    /// <summary>
    /// 编译源代码，结果放到 updates\new。编译过程的输出一行一行交给 report（可能来自后台线程）。
    /// 成功（编译通过、新程序能启动）返回 null；否则返回给用户看的原因。
    /// </summary>
    public static async Task<string> BuildAsync(Action<string> report, CancellationToken ct)
    {
        var src = Dir();
        if (src == null) return "找不到工作台的源代码（Workpanel.csproj）。请在上面填好源代码所在的文件夹。";
        var dotnet = Dotnet();
        if (dotnet == null) return "这台电脑上没有找到 .NET SDK（dotnet），编译不了。请先安装 .NET 8 SDK。";

        try { if (Directory.Exists(Staged)) Directory.Delete(Staged, true); }
        catch (Exception ex) { return "清理上次编译的结果时出错：" + ex.Message; }
        Directory.CreateDirectory(Updates);

        var psi = new ProcessStartInfo(dotnet)
        {
            WorkingDirectory = src,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var arg in new[] { "publish", Path.Combine(src, Project), "-c", "Release", "-o", Staged, "--artifacts-path", BuildDir, "-nologo" })
            psi.ArgumentList.Add(arg);
        psi.Environment["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1";
        psi.Environment["DOTNET_NOLOGO"] = "1";
        report($"> dotnet publish {Project}（源代码：{src}）");

        using var process = Process.Start(psi);
        void Line(string s) { if (!string.IsNullOrWhiteSpace(s)) report(s); }
        process.OutputDataReceived += (_, e) => Line(e.Data);
        process.ErrorDataReceived += (_, e) => Line(e.Data);
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();
        using (var limit = CancellationTokenSource.CreateLinkedTokenSource(ct))
        {
            limit.CancelAfter(TimeSpan.FromMinutes(10));
            try { await process.WaitForExitAsync(limit.Token); }
            catch (OperationCanceledException)
            {
                try { process.Kill(entireProcessTree: true); } catch { }
                return ct.IsCancellationRequested ? "已停止编译。" : "编译超过 10 分钟还没完成，已经停下。";
            }
        }
        if (process.ExitCode != 0) return "编译没有通过，现在用的程序没有任何变化。上面是编译器给出的原因，可以把它交给 AI 去改。";

        if (!File.Exists(Path.Combine(Staged, "Workpanel.exe"))) return "编译结束了，但没有生成 Workpanel.exe。";
        if (CheckStaged(report) is { } problem) return problem;
        report("编译通过，新程序能正常启动。");
        return null;
    }

    /// <summary>
    /// updates\new 里的新程序至少要能启动：用“传话筒”方式启动它一下（不开窗口、不读写任何数据），没给通道它会马上以 2 退出。
    /// 能启动返回 null，否则返回给人看的原因。
    /// </summary>
    internal static string CheckStaged(Action<string> report)
    {
        var exe = Path.Combine(Staged, "Workpanel.exe");
        if (!File.Exists(exe)) return "新程序里没有 Workpanel.exe，没有换上。";
        report("> 检查新程序能不能启动");
        var check = new ProcessStartInfo(exe) { UseShellExecute = false, CreateNoWindow = true, ArgumentList = { ToolRelay.Switch } };
        check.Environment.Remove("WORKPANEL_RELAY_PIPE");
        check.Environment.Remove("WORKPANEL_RELAY_TOKEN");
        using var probe = Process.Start(check);
        if (!probe.WaitForExit(20000))
        {
            try { probe.Kill(); } catch { }
            return "新程序启动后没有反应，没有换上。";
        }
        if (probe.ExitCode != 2) return $"新程序启动不正常（退出码 {probe.ExitCode}），没有换上。";
        return null;
    }

    /// <summary>
    /// 开始换上 from 文件夹里的程序（编译好的新版本，或者退回时的旧版本）：交给一个独立的小程序去做，调用方随后要把工作台关掉。
    /// 那个小程序是现在这个版本的复制品（已知能正常运行），它等工作台关掉，把现在的程序备份到 previous，换上新的，再把工作台打开；
    /// 新版本启动不起来的话，自动退回原来的。
    /// </summary>
    public static void StartApply(string from)
    {
        // 每次用新的文件夹：上一次换程序的那个小程序可能还在收尾（它要看着新版本启动 20 秒），它的文件还被占着
        foreach (var old in Directory.Exists(Updates) ? Directory.GetDirectories(Updates, "run-*") : Array.Empty<string>())
            try { Directory.Delete(old, true); } catch { }
        var run = Path.Combine(Updates, "run-" + DateTime.Now.ToString("yyyyMMdd-HHmmss-fff"));
        var incoming = Path.Combine(run, "incoming");
        var applier = Path.Combine(run, "applier");
        CopyFiles(from, incoming);              // 先复制一份：退回时 from 就是 previous，下面会被覆盖
        CopyFiles(ProgramDir, applier);
        ProcessStartInfo psi;
        if (File.Exists(Path.Combine(applier, "Workpanel.exe")))
            psi = new ProcessStartInfo(Path.Combine(applier, "Workpanel.exe"));
        else
        {
            // 程序文件夹里没有 exe（本机的放法）：用 dotnet 直接运行那份复制品
            psi = new ProcessStartInfo(Dotnet() ?? throw new InvalidOperationException("找不到 dotnet.exe，没法启动换程序的小程序。"));
            psi.ArgumentList.Add(Path.Combine(applier, "Workpanel.dll"));
        }
        psi.UseShellExecute = false;
        foreach (var arg in new[] { Updater.Switch, incoming, ProgramDir, Previous, Environment.ProcessId.ToString(), ApplyLog })
            psi.ArgumentList.Add(arg);
        // 换完以后从哪里重新打开：exe 在程序文件夹外面时，就是外面那个
        if (OutsideExe is { } exe) psi.ArgumentList.Add(exe);
        Process.Start(psi);
    }

    /// <summary>只复制最上面一层的文件（程序文件都在这一层；data、claude-code 这些文件夹不动）。</summary>
    internal static void CopyFiles(string from, string to)
    {
        if (Directory.Exists(to)) Directory.Delete(to, true);
        Directory.CreateDirectory(to);
        foreach (var file in Directory.GetFiles(from))
            File.Copy(file, Path.Combine(to, Path.GetFileName(file)), true);
    }
}

/// <summary>
/// 换程序的那个小程序（工作台带 --apply-update 参数启动时）。不开窗口、不读写工作台的设置，只管换文件。
/// 参数：要换上的文件夹、程序文件夹、旧版本备份到哪里、要等它关掉的工作台进程号、记录写到哪里，
/// 还可以再加一个：换完从哪个 exe 重新打开（exe 不在程序文件夹里的时候）。
/// </summary>
public static class Updater
{
    public const string Switch = "--apply-update";

    public static int Run(string[] args)
    {
        if (args.Length < 6) return 2;
        string incoming = args[1], target = args[2], previous = args[3], log = args[5];
        var opener = args.Length > 6 && File.Exists(args[6]) ? args[6] : Path.Combine(target, "Workpanel.exe");
        // 程序文件夹里本来没有 exe（本机的放法）：新程序里的 exe 不放进去，保持只有外面那一个
        var noExe = !File.Exists(Path.Combine(target, "Workpanel.exe"));
        int.TryParse(args[4], out var pid);
        void Note(string text)
        {
            try { File.AppendAllText(log, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss}  {text}{Environment.NewLine}", Encoding.UTF8); } catch { }
        }

        try
        {
            Note($"开始：把 {incoming} 换到 {target}");
            try
            {
                using var old = Process.GetProcessById(pid);
                if (!old.WaitForExit(60000)) { Note("工作台 60 秒内没有关掉，没有替换。"); return 1; }
            }
            catch (ArgumentException) { }       // 已经关掉了

            // 备份现在的程序
            SourceCode.CopyFiles(target, previous);
            Note($"现在的程序已备份到 {previous}");

            if (!Copy(incoming, target, noExe, Note))
            {
                Note("替换没有完成，退回原来的程序。");
                Copy(previous, target, noExe, Note);
                Start(opener, target, Note);
                return 1;
            }
            Note("新程序已换上，正在打开。");

            // 新版本启动不起来（很快就出错退出）：自动退回原来的
            var started = Start(opener, target, Note);
            if (started != null && started.WaitForExit(20000) && started.ExitCode != 0)
            {
                Note($"新程序启动后出错退出了（退出码 {started.ExitCode}），自动退回原来的程序。");
                Copy(previous, target, noExe, Note);
                Start(opener, target, Note);
                return 1;
            }
            Note("完成。");
            return 0;
        }
        catch (Exception ex)
        {
            Note("出错了：" + ex.Message);
            return 1;
        }
    }

    /// <summary>把 from 里的文件逐个复制过去（noExe：exe 不复制）；文件还被占用时多试几次。</summary>
    static bool Copy(string from, string to, bool noExe, Action<string> note)
    {
        foreach (var file in Directory.GetFiles(from))
        {
            if (noExe && Path.GetExtension(file).Equals(".exe", StringComparison.OrdinalIgnoreCase)) continue;
            var dest = Path.Combine(to, Path.GetFileName(file));
            var done = false;
            for (var attempt = 0; attempt < 20 && !done; attempt++)
            {
                try { File.Copy(file, dest, true); done = true; }
                catch (IOException) { Thread.Sleep(500); }
                catch (UnauthorizedAccessException) { Thread.Sleep(500); }
            }
            if (!done) { note($"没能写入 {dest}"); return false; }
        }
        return true;
    }

    static Process Start(string exe, string target, Action<string> note)
    {
        try
        {
            return Process.Start(new ProcessStartInfo(exe) { UseShellExecute = false, WorkingDirectory = target });
        }
        catch (Exception ex)
        {
            note("没能打开工作台：" + ex.Message);
            return null;
        }
    }
}
