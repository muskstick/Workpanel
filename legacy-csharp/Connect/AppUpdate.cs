using System.IO.Compression;
using System.Net;
using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;

namespace Workpanel;

/// <summary>
/// 从 GitHub 上的更新仓库检查、下载新版本（「设置 → 程序」里的“检查更新”）。
/// 更新仓库里每个版本是一次发布（Release），带两个文件：latest.json（版本号、日期、更新内容、程序包的文件名、大小、SHA-256）
/// 和程序包 zip（里面是 Workpanel 文件夹：程序文件，不含任何人的数据，也不含 Claude Code）。
/// 只有用户点按钮才会检查和下载。下载完核对大小和 SHA-256，解开放进 updates\new，检查新程序能启动，
/// 然后和“编译并换上”一样交给独立的小程序换上：现在的程序先备份，可以退回。
/// </summary>
public static class AppUpdate
{
    /// <summary>这个版本的版本号（Workpanel.csproj 里的 Version）。</summary>
    public static Version Current { get; } = Normalize(typeof(AppUpdate).Assembly.GetName().Version);

    /// <summary>更新仓库，“账号/仓库名”（Workpanel.csproj 里的 UpdateRepo）；空 = 没有设置。</summary>
    public static string Repo { get; } =
        typeof(AppUpdate).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>().FirstOrDefault(a => a.Key == "UpdateRepo")?.Value ?? "";

    /// <summary>latest.json 的地址：最新那次发布里的文件。测试时用环境变量 WORKPANEL_UPDATE_FEED 换成别的地址。</summary>
    public static string Feed =>
        Environment.GetEnvironmentVariable("WORKPANEL_UPDATE_FEED") is { Length: > 0 } test ? test
        : Repo.Length > 0 ? $"https://github.com/{Repo}/releases/latest/download/latest.json" : null;

    /// <summary>一个版本：程序包的地址和 latest.json 在同一个地方。</summary>
    public sealed record Release(Version Version, string Date, string Notes, string File, long Size, string Sha256, Uri Url);

    static readonly HttpClient Http = CreateHttp();

    static HttpClient CreateHttp()
    {
        var http = new HttpClient(new HttpClientHandler { AllowAutoRedirect = true }) { Timeout = Timeout.InfiniteTimeSpan };
        http.DefaultRequestHeaders.UserAgent.ParseAdd("Workpanel-updater");
        return http;
    }

    static Version Normalize(Version v) => v == null ? new Version(0, 0, 0) : new Version(v.Major, v.Minor, Math.Max(0, v.Build));

    public static bool IsNewer(Release release) => release.Version > Current;

    const string NetworkHint = "请检查网络；GitHub 在国内有时连不上，可以开代理或 VPN 再试。";

    /// <summary>读最新版本的说明。连不上、还没有发布过、格式不对时抛出给人看的说明。</summary>
    public static async Task<Release> CheckAsync(CancellationToken ct)
    {
        var feed = Feed ?? throw new InvalidOperationException("这个版本没有设置更新仓库，没法检查更新。");
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(ct);
        limit.CancelAfter(TimeSpan.FromSeconds(30));
        string json;
        try
        {
            using var response = await Http.GetAsync(feed, limit.Token);
            if (response.StatusCode == HttpStatusCode.NotFound) throw new InvalidOperationException("更新仓库里还没有发布过版本。");
            if (!response.IsSuccessStatusCode) throw new InvalidOperationException($"GitHub 返回了 {(int)response.StatusCode} {response.ReasonPhrase}。");
            json = await response.Content.ReadAsStringAsync(limit.Token);
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new TimeoutException("连接 GitHub 超时（30 秒）。" + NetworkHint);
        }
        catch (HttpRequestException ex)
        {
            throw new InvalidOperationException("连不上 GitHub：" + ex.Message + " " + NetworkHint);
        }
        return Parse(json, new Uri(feed));
    }

    static Release Parse(string json, Uri feed)
    {
        try
        {
            using var doc = JsonDocument.Parse(json);
            var root = doc.RootElement;
            string Text(string name) => root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : "";
            var file = Text("file");
            // 只接受普通的文件名：程序包和 latest.json 放在同一次发布里
            if (file.Length == 0 || file != Path.GetFileName(file) || !file.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
                throw new FormatException("程序包的文件名不对");
            var sha = Text("sha256").ToLowerInvariant();
            if (sha.Length != 64 || !sha.All(Uri.IsHexDigit)) throw new FormatException("没有正确的 SHA-256");
            return new Release(Normalize(Version.Parse(Text("version"))), Text("date"), Text("notes"), file,
                root.GetProperty("size").GetInt64(), sha, new Uri(feed, Uri.EscapeDataString(file)));
        }
        catch (Exception ex) when (ex is JsonException or FormatException or KeyNotFoundException or ArgumentException or InvalidOperationException)
        {
            throw new InvalidOperationException("更新仓库里的版本说明（latest.json）格式不对：" + ex.Message);
        }
    }

    /// <summary>
    /// 下载程序包，核对大小和 SHA-256，解开放进 updates\new，再检查新程序能启动。
    /// 成功返回 null，否则返回给人看的原因（这时现在用的程序没有任何变化）。progress：已下载、总共（字节）。
    /// </summary>
    public static async Task<string> DownloadAsync(Release release, Action<string> report, Action<long, long> progress, CancellationToken ct)
    {
        var folder = Path.Combine(SourceCode.UpdatesDir, "download");
        Directory.CreateDirectory(folder);
        var zip = Path.Combine(folder, release.File);
        var part = zip + ".part";
        report($"> 下载 {release.Url}");
        try
        {
            using var response = await Http.GetAsync(release.Url, HttpCompletionOption.ResponseHeadersRead, ct);
            if (!response.IsSuccessStatusCode) return $"下载失败：GitHub 返回了 {(int)response.StatusCode} {response.ReasonPhrase}。";
            await using (var input = await response.Content.ReadAsStreamAsync(ct))
            await using (var output = File.Create(part))
            {
                var buffer = new byte[81920];
                long done = 0;
                int read;
                while ((read = await input.ReadAsync(buffer, ct)) > 0)
                {
                    await output.WriteAsync(buffer.AsMemory(0, read), ct);
                    done += read;
                    if (done > release.Size) return "下载到的文件比说明里的大，已经停下，没有换上。";
                    progress(done, release.Size);
                }
            }
        }
        catch (OperationCanceledException) { return ct.IsCancellationRequested ? "已停止下载。" : "下载超时。" + NetworkHint; }
        catch (HttpRequestException ex) { return "下载失败：" + ex.Message + " " + NetworkHint; }
        catch (IOException ex) { return "下载失败：" + ex.Message; }

        // 核对：大小、SHA-256 都要和说明里的一样
        var size = new FileInfo(part).Length;
        if (size != release.Size) return $"下载到的文件大小不对（{size} 字节，应该是 {release.Size} 字节），没有换上。";
        string sha;
        await using (var read = File.OpenRead(part)) sha = Convert.ToHexString(await SHA256.HashDataAsync(read, ct)).ToLowerInvariant();
        if (sha != release.Sha256) return "下载到的文件和说明里的 SHA-256 对不上（可能下载坏了，或者被改过），没有换上。";
        File.Move(part, zip, overwrite: true);
        report("大小和 SHA-256 都对得上。");

        if (Unpack(zip) is { } problem) return problem;
        report("> 已解开到 " + SourceCode.Staged);
        if (SourceCode.CheckStaged(report) is { } startProblem) return startProblem;
        report("新程序能正常启动。");
        return null;
    }

    /// <summary>
    /// 把程序包里的程序文件解开到 updates\new。程序包里是 Workpanel 文件夹（或者直接是程序文件）；
    /// 只取那一层的文件（不会有数据文件夹），文件名里不许带路径。
    /// </summary>
    static string Unpack(string zip)
    {
        try
        {
            if (Directory.Exists(SourceCode.Staged)) Directory.Delete(SourceCode.Staged, true);
            Directory.CreateDirectory(SourceCode.Staged);
            using var archive = ZipFile.OpenRead(zip);
            var names = archive.Entries.Where(e => e.Name.Length > 0).Select(e => e.FullName.Replace('\\', '/')).ToList();
            var prefix = names.Count > 0 && names.All(n => n.StartsWith("Workpanel/", StringComparison.OrdinalIgnoreCase)) ? "Workpanel/" : "";
            foreach (var entry in archive.Entries)
            {
                var name = entry.FullName.Replace('\\', '/');
                if (entry.Name.Length == 0 || !name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) continue;
                var rest = name[prefix.Length..];
                if (rest.Contains('/') || rest != Path.GetFileName(rest)) continue;       // 只要最上面一层的程序文件
                entry.ExtractToFile(Path.Combine(SourceCode.Staged, rest), overwrite: true);
            }
            if (!File.Exists(Path.Combine(SourceCode.Staged, "Workpanel.exe")) || !File.Exists(Path.Combine(SourceCode.Staged, "Workpanel.dll")))
                return "程序包里没有 Workpanel.exe 和 Workpanel.dll，没有换上。";
            return null;
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException)
        {
            return "解开程序包时出错：" + ex.Message;
        }
    }
}
