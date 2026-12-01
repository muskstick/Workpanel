namespace Workpanel;

/// <summary>启动外部程序时的小工具。</summary>
public static class Proc
{
    /// <summary>
    /// 像命令行那样找程序：命令里带路径就直接用，否则到工作目录和 PATH 里按 .exe/.cmd/.bat 等后缀找。
    /// 找不到返回 null。（npx、dsh 这类用 npm 装的命令在 Windows 上其实是 .cmd 文件，必须这样找。）
    /// </summary>
    public static string Resolve(string command, string workDir)
    {
        command = (command ?? "").Trim().Trim('"');
        if (command.Length == 0) return null;

        var extensions = Path.HasExtension(command)
            ? new[] { "" }
            : (Environment.GetEnvironmentVariable("PATHEXT") ?? ".COM;.EXE;.BAT;.CMD").Split(';', StringSplitOptions.RemoveEmptyEntries);

        IEnumerable<string> folders;
        if (Path.IsPathRooted(command) || command.Contains('\\') || command.Contains('/'))
            folders = new[] { "" };
        else
            folders = new[] { workDir }.Concat((Environment.GetEnvironmentVariable("PATH") ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries));

        foreach (var folder in folders)
        foreach (var ext in extensions)
        {
            try
            {
                var candidate = Path.GetFullPath(Path.Combine((folder ?? "").Trim().Trim('"'), command + ext), workDir);
                if (File.Exists(candidate)) return candidate;
            }
            catch { }
        }
        return null;
    }
}
