using System.Net.Sockets;
using System.Text;
using Renci.SshNet.Common;

namespace Workpanel;

/// <summary>服务器上的一个文件或文件夹。</summary>
public record ServerEntry(string Name, string Path, bool IsDir, bool IsLink, long Size, DateTime Modified);

/// <summary>读回来的一个文件。Truncated：文件比读取上限大，这里只有开头一段。</summary>
public record ServerFile(string Path, byte[] Data, long Size, DateTime Modified, bool Truncated);

/// <summary>一条命令的结果。</summary>
public record CommandResult(int ExitCode, string Output, string Error, bool TimedOut);

/// <summary>服务器此刻的四项用量。Cpu 在刚连上、还没有两次读数时为 null。</summary>
public record ServerStats(double? Cpu, double Load1, double Load5, double Load15, int Cores,
    long MemTotal, long MemUsed, long DiskTotal, long DiskUsed, string System, string HostName)
{
    public double MemPercent => MemTotal > 0 ? MemUsed * 100.0 / MemTotal : 0;
    public double DiskPercent => DiskTotal > 0 ? DiskUsed * 100.0 / DiskTotal : 0;
    /// <summary>负载按核数折成百分比：1 分钟平均负载等于核数时算 100%。</summary>
    public double LoadPercent => Cores > 0 ? Math.Min(100, Load1 * 100.0 / Cores) : 0;
}

/// <summary>连接或操作服务器失败，Message 是给用户看的中文说明。</summary>
public class ServerException : Exception
{
    public ServerException(string message) : base(message) { }
}

/// <summary>
/// 服务器出示的身份指纹还没有被用户确认过（Changed = false），或者和以前确认的不一样了（Changed = true）。
/// 连接已经中止；由界面把指纹给用户看，用户确认后记到 ServerProfile.HostKey 再重连。
/// </summary>
public sealed class UnknownHostKey : ServerException
{
    public string Fingerprint { get; }
    public string KeyType { get; }
    public bool Changed { get; }

    public UnknownHostKey(string fingerprint, string keyType, bool changed)
        : base(changed ? "服务器的身份指纹和上次不一样了。" : "第一次连接这台服务器，需要先确认它的身份指纹。")
    {
        Fingerprint = fingerprint;
        KeyType = keyType;
        Changed = changed;
    }
}

/// <summary>服务器上的路径（Linux 写法）。</summary>
public static class ServerPath
{
    public static string Normalize(string path)
    {
        path = (path ?? "").Trim().Replace('\\', '/');
        if (path.Length == 0) return "/";
        var parts = new List<string>();
        foreach (var part in path.Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            if (part == ".") continue;
            if (part == "..") { if (parts.Count > 0) parts.RemoveAt(parts.Count - 1); continue; }
            parts.Add(part);
        }
        return "/" + string.Join("/", parts);
    }

    public static string Combine(string dir, string name) => Normalize(dir.TrimEnd('/') + "/" + name);

    public static string Parent(string path)
    {
        path = Normalize(path);
        var at = path.LastIndexOf('/');
        return at <= 0 ? "/" : path.Substring(0, at);
    }

    public static string NameOf(string path)
    {
        path = Normalize(path);
        return path == "/" ? "/" : path.Substring(path.LastIndexOf('/') + 1);
    }

    /// <summary>把一段文字原样放进 Linux 命令里（整个用单引号包住），里面有什么符号都不会被当成命令的一部分。</summary>
    public static string Quote(string text) => "'" + (text ?? "").Replace("'", "'\\''") + "'";
}

/// <summary>把服务器上文件的字节认成文字。查看区和 AI 的工具共用。</summary>
public static class ServerText
{
    static ServerText() => Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);       // 为了能读 GB18030 的中文文件

    /// <summary>
    /// Exact：按认出来的编码写回去，能和原文件一个字节都不差。只有这样才允许修改，免得把文件存坏。
    /// </summary>
    public record Decoded(string Text, Encoding Encoding, bool Bom, string Label, bool Exact);

    /// <summary>认不出来（二进制文件）返回 null。truncated：只读了开头一段，末尾可能切在半个字上。</summary>
    public static Decoded Decode(byte[] data, bool truncated)
    {
        if (data.Length >= 2 && data[0] == 0xFF && data[1] == 0xFE)
            return new(Encoding.Unicode.GetString(data, 2, (data.Length - 2) & ~1), Encoding.Unicode, true, "UTF-16", data.Length % 2 == 0);
        if (data.Length >= 2 && data[0] == 0xFE && data[1] == 0xFF)
            return new(Encoding.BigEndianUnicode.GetString(data, 2, (data.Length - 2) & ~1), Encoding.BigEndianUnicode, true, "UTF-16（大端）", data.Length % 2 == 0);

        var start = data.Length >= 3 && data[0] == 0xEF && data[1] == 0xBB && data[2] == 0xBF ? 3 : 0;
        if (Array.IndexOf(data, (byte)0, 0, Math.Min(data.Length, 8000)) >= 0) return null;

        var length = truncated ? WholeUtf8(data) : data.Length;
        try
        {
            var strict = new UTF8Encoding(false, true);
            return new(strict.GetString(data, start, length - start), strict, start > 0, start > 0 ? "UTF-8（带 BOM）" : "UTF-8", true);
        }
        catch (DecoderFallbackException) { }

        // 不是 UTF-8：按中文系统常见的旧编码读。读出来再写回去和原文件对不上的话，只给看、不给改
        var gb = Encoding.GetEncoding("GB18030");
        var text = gb.GetString(data);
        return new(text, gb, false, "GB18030（中文旧编码）", gb.GetBytes(text).AsSpan().SequenceEqual(data));
    }

    /// <summary>把文字按原来的编码变回字节（原来带 BOM 的还带上）。</summary>
    public static byte[] Encode(string text, Encoding encoding, bool bom)
    {
        var body = encoding.GetBytes(text);
        return bom ? encoding.GetPreamble().Concat(body).ToArray() : body;
    }

    /// <summary>只读了文件开头一段时，末尾可能正好切在一个汉字中间：算出不含那半个字的长度。</summary>
    static int WholeUtf8(byte[] d)
    {
        var i = d.Length - 1;
        for (var back = 0; i >= 0 && back < 3 && (d[i] & 0xC0) == 0x80; back++) i--;
        if (i < 0) return d.Length;
        var need = d[i] >= 0xF0 ? 4 : d[i] >= 0xE0 ? 3 : d[i] >= 0xC0 ? 2 : 1;
        return d.Length - i < need ? i : d.Length;
    }
}

/// <summary>把字节数写成人看的样子：820 B、1.2 KB、3.4 MB、8 GB。</summary>
public static class ByteSize
{
    public static string Text(long n) =>
        n < 1024 ? $"{n} B"
        : n < 1024 * 1024 ? $"{n / 1024.0:0.#} KB"
        : n < 1024L * 1024 * 1024 ? $"{n / 1048576.0:0.#} MB"
        : $"{n / 1073741824.0:0.#} GB";

    public static string Gb(long n) => $"{n / 1073741824.0:0.#}";
}

/// <summary>
/// 改服务器上的文件之前，先把它现在的样子存一份到这台电脑上（工作台自己的数据文件夹里）。
/// 不管是用户在查看区里保存，还是 AI 改文件，都先走这里；备份不成，就不改。
/// </summary>
public static class ServerBackups
{
    /// <summary>超过这个大小的文件不备份，也就不允许在工作台里改。</summary>
    public const int MaxBytes = 64 * 1024 * 1024;

    public static string Root => Path.Combine(Store.Dir, "server-backups");

    static string Safe(string name)
    {
        var bad = Path.GetInvalidFileNameChars();
        var clean = new string((name ?? "").Select(c => bad.Contains(c) ? '_' : c).ToArray()).Trim().TrimEnd('.');
        return clean.Length == 0 ? "_" : clean.Length > 80 ? clean.Substring(0, 80) : clean;
    }

    /// <summary>备份一个文件，返回备份在本机的位置；服务器上原本没有这个文件（要新建）就返回 null。</summary>
    public static async Task<string> SaveAsync(ServerProfile server, string path)
    {
        path = ServerPath.Normalize(path);
        var link = ServerLink.For(server);
        if (!await link.ExistsAsync(path)) return null;
        var file = await link.ReadAsync(path, MaxBytes);
        if (file.Truncated)
            throw new ServerException($"这个文件有 {ByteSize.Text(file.Size)}，超过了能备份的大小（{ByteSize.Text(MaxBytes)}）。为了安全，没有改动它。");

        var id = server.Id.Length > 6 ? server.Id.Substring(0, 6) : server.Id;
        var folder = Path.Combine(Root, Safe(server.Name) + "-" + id, DateTime.Now.ToString("yyyyMMdd-HHmmss-fff"));
        Directory.CreateDirectory(folder);
        var local = Path.Combine(folder, Safe(ServerPath.NameOf(path)));
        await File.WriteAllBytesAsync(local, file.Data);
        await File.WriteAllTextAsync(Path.Combine(folder, "来源.txt"),
            $"服务器：{server.Name}（{server.Summary}）\r\n文件：{path}\r\n备份时间：{DateTime.Now:yyyy-MM-dd HH:mm:ss}\r\n");
        return local;
    }
}
