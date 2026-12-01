using System.Globalization;
using System.Net.Sockets;
using Renci.SshNet;
using Renci.SshNet.Common;

namespace Workpanel;

/// <summary>
/// 和一台服务器的连接（SSH）。每台服务器一个，连上之后一直留着，栏目里的用量、文件树和 AI 的工具共用它。
///
/// 安全上的两条规矩：
///  - 服务器的身份指纹必须是用户确认过的那个，否则不连（防止连到冒充的机器、把密码交出去）；
///  - 这里只管“能不能连、怎么读写”，谁可以用哪台服务器、能做到哪一步，由调用的地方按主体的权限检查（见 AgentTools）。
/// </summary>
public sealed class ServerLink
{
    static readonly Dictionary<string, ServerLink> links = new();

    public static ServerLink For(ServerProfile server)
    {
        lock (links)
        {
            if (!links.TryGetValue(server.Id, out var link)) links[server.Id] = link = new ServerLink(server);
            return link;
        }
    }

    /// <summary>断开并忘掉某台服务器的连接（改了地址、账号，或者删掉它的时候）。</summary>
    public static void Drop(ServerProfile server)
    {
        ServerLink link;
        lock (links)
        {
            if (!links.Remove(server.Id, out link)) return;
        }
        link.Close("已断开");
    }

    public static void DisposeAll()
    {
        List<ServerLink> all;
        lock (links)
        {
            all = links.Values.ToList();
            links.Clear();
        }
        foreach (var link in all) link.Close("已断开");
    }

    /// <summary>服务器上的某个文件被改了（AI 改的，或用户在查看区里保存的）：正开着它的查看区要刷新。</summary>
    public static event Action<ServerProfile, string> FileChanged;

    readonly ServerProfile server;
    readonly SemaphoreSlim connecting = new(1, 1);
    SshClient ssh;
    SftpClient sftp;
    string signature = "";
    (long total, long idle)? lastCpu;

    ServerLink(ServerProfile server) => this.server = server;

    public bool IsConnected => ssh is { IsConnected: true } && sftp is { IsConnected: true };

    string Signature => $"{server.Host}\n{server.Port}\n{server.User}\n{server.Auth}\n{server.Password}\n{server.KeyPath}\n{server.KeyPassphrase}\n{server.HostKey}";

    // ───────────────────────── 连接 ─────────────────────────

    ConnectionInfo Info()
    {
        var host = server.Host.Trim();
        var user = server.User.Trim();
        AuthenticationMethod[] methods;
        if (server.UsesKey)
        {
            var path = Environment.ExpandEnvironmentVariables(server.KeyPath.Trim().Trim('"'));
            if (!File.Exists(path)) throw new ServerException($"找不到密钥文件：{path}");
            PrivateKeyFile key;
            try
            {
                key = server.KeyPassphrase.Length > 0 ? new PrivateKeyFile(path, server.KeyPassphrase) : new PrivateKeyFile(path);
            }
            catch (Exception ex)
            {
                throw new ServerException("密钥文件读不了：" + ex.Message +
                                          (server.KeyPassphrase.Length == 0 ? "（如果这把密钥设了口令，请把口令也填上）" : "（请检查口令）"));
            }
            methods = new AuthenticationMethod[] { new PrivateKeyAuthenticationMethod(user, key) };
        }
        else
        {
            // 有的服务器不开“密码”这种登录方式，而是用“键盘交互”来问密码：两种都准备着
            var interactive = new KeyboardInteractiveAuthenticationMethod(user);
            interactive.AuthenticationPrompt += (_, e) =>
            {
                foreach (var prompt in e.Prompts) prompt.Response = server.Password;
            };
            methods = new AuthenticationMethod[] { new PasswordAuthenticationMethod(user, server.Password), interactive };
        }
        return new ConnectionInfo(host, server.Port, user, methods) { Timeout = TimeSpan.FromSeconds(15) };
    }

    /// <summary>
    /// 连上服务器（已经连着、设置也没变就什么都不做）。
    /// 指纹没确认过或变了：抛 UnknownHostKey。别的失败：抛 ServerException。
    /// </summary>
    public async Task ConnectAsync()
    {
        await connecting.WaitAsync();
        try
        {
            if (IsConnected && signature == Signature) return;
            Close("");
            if (server.Problem.Length > 0) throw new ServerException($"「{server.Name}」{server.Problem}。请到「设置 → 服务器」里补上。");

            server.Status = "正在连接…";
            string seen = null, keyType = null;
            void CheckKey(object sender, HostKeyEventArgs e)
            {
                seen = e.FingerPrintSHA256;
                keyType = e.HostKeyName;
                e.CanTrust = server.HostKey.Length > 0 && seen == server.HostKey;
            }

            SshClient shell = null;
            SftpClient files = null;
            try
            {
                shell = new SshClient(Info()) { KeepAliveInterval = TimeSpan.FromSeconds(30) };
                shell.HostKeyReceived += CheckKey;
                await Task.Run(() => shell.Connect());

                files = new SftpClient(Info()) { KeepAliveInterval = TimeSpan.FromSeconds(30), OperationTimeout = TimeSpan.FromSeconds(60) };
                files.HostKeyReceived += CheckKey;
                await Task.Run(() => files.Connect());
            }
            catch (Exception ex)
            {
                try { shell?.Dispose(); } catch { }
                try { files?.Dispose(); } catch { }
                server.Connected = false;
                if (seen != null && seen != server.HostKey)
                {
                    server.Status = "等待确认服务器身份";
                    throw new UnknownHostKey(seen, keyType ?? "", changed: server.HostKey.Length > 0);
                }
                var friendly = Friendly(ex);
                server.Status = "没有连上";
                throw friendly;
            }

            ssh = shell;
            sftp = files;
            signature = Signature;
            lastCpu = null;
            server.Connected = true;
            server.Status = "已连接";
        }
        finally
        {
            connecting.Release();
        }
    }

    void Close(string status)
    {
        var a = ssh;
        var b = sftp;
        ssh = null;
        sftp = null;
        signature = "";
        try { a?.Dispose(); } catch { }
        try { b?.Dispose(); } catch { }
        server.Connected = false;
        if (status.Length > 0) server.Status = status;
    }

    public void Disconnect() => Close("已断开");

    ServerException Friendly(Exception ex)
    {
        var where = $"{server.Host.Trim()}:{server.Port}";
        return ex switch
        {
            ServerException known => known,
            SshAuthenticationException => new ServerException(
                server.UsesKey ? $"服务器没有接受这把密钥（{where}，用户 {server.User}）。请确认公钥已经加到服务器上、用户名没写错。"
                               : $"用户名或密码不对，服务器拒绝了登录（{where}，用户 {server.User}）。"),
            SshOperationTimeoutException => new ServerException($"连接 {where} 超时。请检查地址、端口和网络。"),
            SocketException socket => new ServerException($"连不上 {where}：{socket.Message}"),
            SshConnectionException connection => new ServerException($"和 {where} 的连接断了：{connection.Message}"),
            _ => new ServerException($"{where}：{ex.Message}")
        };
    }

    /// <summary>在后台线程上做一件事；没连着就先连，连接中途断了就说清楚。</summary>
    async Task<T> Do<T>(Func<T> work)
    {
        if (!IsConnected) await ConnectAsync();
        try
        {
            return await Task.Run(work);
        }
        catch (Exception ex) when (ex is not ServerException and not OperationCanceledException)
        {
            if (!IsConnected)
            {
                server.Connected = false;
                server.Status = "连接断了";
            }
            throw ex switch
            {
                SftpPathNotFoundException => new ServerException("服务器上没有这个文件或文件夹。"),
                SftpPermissionDeniedException => new ServerException("服务器不允许这个账号这样做（权限不足）。"),
                _ => Friendly(ex)
            };
        }
    }

    // ───────────────────────── 文件 ─────────────────────────

    /// <summary>列出一个文件夹：文件夹在前，再按名字排。</summary>
    public Task<List<ServerEntry>> ListAsync(string path)
    {
        path = ServerPath.Normalize(path);
        return Do(() =>
        {
            var resolved = 0;
            return sftp.ListDirectory(path)
                .Where(f => f.Name is not ("." or ".."))
                .Select(f =>
                {
                    var full = ServerPath.Combine(path, f.Name);
                    var isDir = f.IsDirectory;
                    // 链接（比如 /bin 指向 usr/bin）：看它指向的是不是文件夹，是的话在文件树里同样可以展开
                    if (f.IsSymbolicLink && resolved++ < 200)
                        try { isDir = sftp.GetAttributes(full).IsDirectory; } catch { }
                    return new ServerEntry(f.Name, full, isDir, f.IsSymbolicLink, f.Length, f.LastWriteTime);
                })
                .OrderByDescending(e => e.IsDir)
                .ThenBy(e => e.Name, StringComparer.OrdinalIgnoreCase)
                .ToList();
        });
    }

    /// <summary>
    /// 读一个文件，最多读 max 个字节。fromEnd：文件比 max 大时读结尾那一段（看日志用），否则读开头那一段。
    /// </summary>
    public Task<ServerFile> ReadAsync(string path, int max, bool fromEnd = false)
    {
        path = ServerPath.Normalize(path);
        return Do(() =>
        {
            var info = sftp.GetAttributes(path);
            if (info.IsDirectory) throw new ServerException("这是一个文件夹，不是文件。");
            var want = (int)Math.Min(info.Size, max);
            var data = new byte[want];
            var got = 0;
            using (var stream = sftp.OpenRead(path))
            {
                if (fromEnd && info.Size > want) stream.Seek(info.Size - want, SeekOrigin.Begin);
                while (got < want)
                {
                    var n = stream.Read(data, got, want - got);
                    if (n <= 0) break;
                    got += n;
                }
            }
            if (got < want) Array.Resize(ref data, got);
            return new ServerFile(path, data, info.Size, info.LastWriteTime, info.Size > got);
        });
    }

    /// <summary>
    /// 把路径里的链接都解开，得到文件真正的位置。AI 的工具用它来防止“给密钥文件起个别的名字（链接）绕过检查”。
    /// 这台服务器不让运行命令、解不出来时，原样返回。
    /// </summary>
    public async Task<string> RealPathAsync(string path)
    {
        path = ServerPath.Normalize(path);
        CommandResult result;
        try { result = await RunAsync("readlink -f -- " + ServerPath.Quote(path), 15); }
        catch (ServerException ex) when (ex is not UnknownHostKey && IsConnected) { return path; }
        var line = result.Output.Replace("\r", "").Split('\n')[0].Trim();
        return result.ExitCode == 0 && line.StartsWith("/") ? ServerPath.Normalize(line) : path;
    }

    public Task<bool> ExistsAsync(string path)
    {
        path = ServerPath.Normalize(path);
        return Do(() => sftp.Exists(path));
    }

    /// <summary>写一个文件（整份覆盖，没有就新建）。调用之前该备份的要先备份。</summary>
    public async Task WriteAsync(string path, byte[] data)
    {
        path = ServerPath.Normalize(path);
        await Do(() =>
        {
            using var stream = new MemoryStream(data);
            sftp.UploadFile(stream, path, true);
            return 0;
        });
        FileChanged?.Invoke(server, path);
    }

    // ───────────────────────── 整理文件（用户在文件树上右键做的事） ─────────────────────────

    public async Task CreateFolderAsync(string path)
    {
        path = ServerPath.Normalize(path);
        await Do(() => { sftp.CreateDirectory(path); return 0; });
        FileChanged?.Invoke(server, path);
    }

    /// <summary>删除一个文件（或一个链接本身——它指向的东西不受影响）。</summary>
    public async Task DeleteFileAsync(string path)
    {
        path = ServerPath.Normalize(path);
        await Do(() => { sftp.DeleteFile(path); return 0; });
        FileChanged?.Invoke(server, path);
    }

    /// <summary>删除一个空文件夹。里面还有东西时服务器会拒绝。</summary>
    public async Task DeleteFolderAsync(string path)
    {
        path = ServerPath.Normalize(path);
        await Do(() => { sftp.DeleteDirectory(path); return 0; });
        FileChanged?.Invoke(server, path);
    }

    /// <summary>
    /// 改名，或者挪到另一个文件夹。目标已经存在时不覆盖，直接失败。
    /// 先用文件通道本身的“改名”；跨硬盘分区时它做不到，再让服务器用 mv 来挪。
    /// </summary>
    public async Task MoveAsync(string from, string to)
    {
        from = ServerPath.Normalize(from);
        to = ServerPath.Normalize(to);
        if (await ExistsAsync(to)) throw new ServerException($"{to} 已经存在，没有覆盖它。");
        try
        {
            await Do(() => { sftp.RenameFile(from, to); return 0; });
        }
        catch (ServerException) when (IsConnected)
        {
            var result = await RunAsync($"mv -n -- {ServerPath.Quote(from)} {ServerPath.Quote(to)}", 600);
            if (result.ExitCode != 0)
                throw new ServerException("没能移动：" + (result.Error.Trim().Length > 0 ? result.Error.Trim() : $"服务器返回了 {result.ExitCode}"));
        }
        FileChanged?.Invoke(server, from);
        FileChanged?.Invoke(server, to);
    }

    /// <summary>
    /// 在服务器上复制一个文件或整个文件夹（由服务器自己复制，内容不经过这台电脑；权限和时间一并保留）。
    /// 目标已经存在时不覆盖，直接失败。
    /// </summary>
    public async Task CopyAsync(string from, string to)
    {
        from = ServerPath.Normalize(from);
        to = ServerPath.Normalize(to);
        if (await ExistsAsync(to)) throw new ServerException($"{to} 已经存在，没有覆盖它。");
        var result = await RunAsync($"cp -a -- {ServerPath.Quote(from)} {ServerPath.Quote(to)}", 1800);
        if (result.TimedOut) throw new ServerException("复制用了太长时间，已经停下。目标位置可能留下了只复制了一部分的内容，请检查。");
        if (result.ExitCode != 0)
            throw new ServerException("没能复制：" + (result.Error.Trim().Length > 0 ? result.Error.Trim() : $"服务器返回了 {result.ExitCode}"));
        FileChanged?.Invoke(server, to);
    }

    // ───────────────────────── 命令 ─────────────────────────

    /// <summary>运行一条命令，等它结束、超时，或者被用户叫停（ct）。超时和叫停时会让服务器把这条命令停掉。</summary>
    public Task<CommandResult> RunAsync(string command, int timeoutSeconds = 120, CancellationToken ct = default) => Do(() =>
    {
        using var cmd = ssh.CreateCommand(command);
        cmd.CommandTimeout = TimeSpan.FromSeconds(Math.Clamp(timeoutSeconds, 1, 1800));
        var timedOut = false;
        try { cmd.ExecuteAsync(ct).GetAwaiter().GetResult(); }
        catch (SshOperationTimeoutException)
        {
            timedOut = true;
            try { cmd.CancelAsync(true, 2000); } catch { }
        }
        return new CommandResult(cmd.ExitStatus ?? -1, cmd.Result ?? "", cmd.Error ?? "", timedOut);
    });

    // ───────────────────────── 用量 ─────────────────────────

    const string Mark = "@@";

    /// <summary>
    /// 读一次 CPU、负载、内存、硬盘。一条命令取回所有数字，都来自 Linux 自带的 /proc 和 df，不需要在服务器上装任何东西。
    /// CPU 用量要靠前后两次读数相减：刚连上时多读一次，之后和上一次比。
    /// </summary>
    public async Task<ServerStats> StatsAsync()
    {
        var first = lastCpu == null;
        var command = string.Join("; ",
            "LC_ALL=C",
            "cat /proc/loadavg", "echo " + Mark,
            "head -n 1 /proc/stat", "echo " + Mark,
            "grep -E '^(MemTotal|MemFree|MemAvailable|Buffers|Cached):' /proc/meminfo", "echo " + Mark,
            "df -P -k / | tail -n 1", "echo " + Mark,
            "nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo", "echo " + Mark,
            "uname -sr", "echo " + Mark,
            "hostname") + (first ? "; echo " + Mark + "; sleep 0.5; head -n 1 /proc/stat" : "");

        var result = await RunAsync(command, 20);
        var parts = result.Output.Replace("\r", "").Split(Mark).Select(p => p.Trim()).ToArray();
        if (parts.Length < 7)
            throw new ServerException("读不到这台服务器的用量（它可能不是 Linux，或者这个账号看不了 /proc）。" +
                                      (result.Error.Trim().Length > 0 ? " " + result.Error.Trim() : ""));

        static double Num(string s) => double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out var v) ? v : 0;
        static long Whole(string s) => long.TryParse(s, NumberStyles.Integer, CultureInfo.InvariantCulture, out var v) ? v : 0;
        static string[] Fields(string s) => s.Split(new[] { ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries);

        static (long total, long idle)? Cpu(string line)
        {
            var f = Fields(line);
            if (f.Length < 5 || f[0] != "cpu") return null;
            var values = f.Skip(1).Take(8).Select(Whole).ToArray();      // user nice system idle iowait irq softirq steal
            var idle = values[3] + (values.Length > 4 ? values[4] : 0);
            return (values.Sum(), idle);
        }

        var load = Fields(parts[0]);
        var before = first ? Cpu(parts[1]) : lastCpu;
        var now = first && parts.Length > 7 ? Cpu(parts[7]) : Cpu(parts[1]);
        double? cpu = null;
        if (before != null && now != null && now.Value.total > before.Value.total)
            cpu = Math.Clamp(100.0 * (1 - (double)(now.Value.idle - before.Value.idle) / (now.Value.total - before.Value.total)), 0, 100);
        if (now != null) lastCpu = now;

        var memory = new Dictionary<string, long>();
        foreach (var line in parts[2].Split('\n'))
        {
            var f = Fields(line);
            if (f.Length >= 2) memory[f[0].TrimEnd(':')] = Whole(f[1]) * 1024;
        }
        memory.TryGetValue("MemTotal", out var memTotal);
        long memUsed;
        if (memory.TryGetValue("MemAvailable", out var available)) memUsed = memTotal - available;
        else
        {
            memory.TryGetValue("MemFree", out var free);
            memory.TryGetValue("Buffers", out var buffers);
            memory.TryGetValue("Cached", out var cached);
            memUsed = memTotal - free - buffers - cached;
        }

        var disk = Fields(parts[3]);       // 文件系统  总量  已用  可用  百分比  挂载点（单位 KB）
        long diskUsed = disk.Length > 3 ? Whole(disk[2]) * 1024 : 0;
        long diskFree = disk.Length > 3 ? Whole(disk[3]) * 1024 : 0;

        return new ServerStats(cpu,
            load.Length > 0 ? Num(load[0]) : 0, load.Length > 1 ? Num(load[1]) : 0, load.Length > 2 ? Num(load[2]) : 0,
            Math.Max(1, (int)Whole(parts[4].Split('\n')[0].Trim())),
            memTotal, Math.Max(0, memUsed), diskUsed + diskFree, diskUsed,
            parts[5], parts[6]);
    }
}
