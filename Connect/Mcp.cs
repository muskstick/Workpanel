using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>MCP 服务返回的错误（带 JSON-RPC 错误码；HTTP 连接时还带状态码）。</summary>
public class McpError : Exception
{
    public int Code { get; }
    public int HttpStatus { get; }
    public JsonNode Details { get; }

    public McpError(int code, string message, JsonNode details = null, int httpStatus = 0) : base(message)
    {
        Code = code;
        Details = details;
        HttpStatus = httpStatus;
    }

    /// <summary>只有新版协议的服务才会返回的错误码，用来判断对方是新版还是旧版。</summary>
    public bool IsModernError => Code is -32020 or -32021 or -32022;
}

/// <summary>
/// MCP 客户端。MCP 是让 AI 使用外部工具的一套通用协议：一个“MCP 服务”提供若干工具，
/// 这里负责连上它、读出工具清单、替 AI 调用工具。
///
/// 协议有新旧两代，这里两代都支持，连接时自动判断：
///  - 新版（2026-07-28 起）：没有握手，每个请求自带版本信息；先发 server/discover 探测。
///  - 旧版（2025-11-25 及更早）：先 initialize 握手，之后才能用。目前绝大多数现成的服务属于这一类。
/// 连接方式也有两种：在本机启动一个程序（stdio），或连接一个网址（Streamable HTTP）。
/// </summary>
public static class Mcp
{
    public const string ModernVersion = "2026-07-28";
    public const string LegacyVersion = "2025-11-25";
    const int MaxResultChars = 60000;

    static readonly Dictionary<string, McpConnection> live = new();
    static readonly Dictionary<string, Task<bool>> connecting = new();
    static readonly Dictionary<string, CancellationTokenSource> connectStops = new();   // 只有“断开”和退出程序会停掉正在进行的连接

    public static bool IsConnected(McpServer s) => live.ContainsKey(s.Id);

    /// <summary>
    /// 连上服务并读出工具清单；已经连着就直接返回。失败时原因写在 s.Status 里。
    /// 同时有几处要连，只连一次。连接本身不跟任何一个调用方走：某个调用方不等了（它那一轮被停止了），
    /// 只结束它自己的等待，不会让一起在等的别人也变成“连接失败”。连接有自己的超时。
    /// </summary>
    public static Task<bool> EnsureAsync(McpServer s, CancellationToken ct = default)
    {
        if (live.ContainsKey(s.Id)) return Task.FromResult(true);
        if (!connecting.TryGetValue(s.Id, out var task))
        {
            var stop = new CancellationTokenSource();
            connectStops[s.Id] = stop;
            task = ConnectAsync(s, stop);
            if (!task.IsCompleted) connecting[s.Id] = task;     // 一下子就失败了的不留着，下次再要时重新连
        }
        return ct.CanBeCanceled ? task.WaitAsync(ct) : task;
    }

    static async Task<bool> ConnectAsync(McpServer s, CancellationTokenSource stop)
    {
        var ct = stop.Token;
        McpConnection conn = null;
        s.State = McpState.Connecting;
        s.Status = s.Transport == "http" ? "正在连接…" : "正在启动程序并连接…（第一次可能要下载，会慢一些）";
        try
        {
            conn = s.Transport == "http" ? new HttpMcpConnection(s) : new StdioMcpConnection(s);
            conn.Closed += reason => OnClosed(s, conn, reason);
            // 断开或退出程序时当场关掉这个还没连好的连接（结束它启动的程序），不等后面排队的步骤
            using var kill = ct.Register(() => conn.Dispose());
            await conn.OpenAsync(ct);
            var (tools, skipped) = await conn.ListToolsAsync(ct);
            ct.ThrowIfCancellationRequested();     // 断开发生在最后一个答复之后、这里接着跑之前：不能再把它当成连上了

            NameTools(s, tools);
            s.Tools.Clear();
            foreach (var t in tools) s.Tools.Add(t);
            s.Instructions = conn.Instructions ?? "";
            live[s.Id] = conn;
            s.State = McpState.Connected;
            s.Status = $"已连接 · {tools.Count} 个工具 · {(conn.Modern ? "新版" : "旧版")}协议 {conn.Version}" +
                       (skipped > 0 ? $" · 有 {skipped} 个工具的定义不合规，已忽略" : "");
            return true;
        }
        catch (Exception ex)
        {
            conn?.Dispose();
            // 用户点了断开（或删了这个服务、程序在退出）：断开那边已经把状态改好了，之后也可能已经开始了新的连接，这里什么都不动
            if (stop.IsCancellationRequested) return false;
            s.Tools.Clear();
            s.State = McpState.Failed;
            s.Status = "连接失败：" + (ex is OperationCanceledException ? "已取消" : ex.Message);
            return false;
        }
        finally
        {
            // 只清掉属于这一次连接的记录；被断开之后又开始的新连接不能被它清掉
            if (connectStops.TryGetValue(s.Id, out var current) && current == stop)
            {
                connectStops.Remove(s.Id);
                connecting.Remove(s.Id);
            }
            stop.Dispose();
        }
    }

    static void OnClosed(McpServer s, McpConnection conn, string reason)
    {
        if (!live.TryGetValue(s.Id, out var current) || current != conn) return;
        live.Remove(s.Id);
        s.Tools.Clear();
        s.State = McpState.Failed;
        s.Status = "连接已断开：" + reason;
    }

    public static void Disconnect(McpServer s)
    {
        if (connectStops.Remove(s.Id, out var stop))
        {
            connecting.Remove(s.Id);       // 紧接着再点“连接”时重新连，不去等这个已经叫停的
            stop.Cancel();
        }
        if (live.Remove(s.Id, out var conn)) conn.Dispose();
        s.Tools.Clear();
        s.State = McpState.Idle;
        s.Status = "还没有连接";
    }

    public static void DisposeAll()
    {
        var stops = connectStops.Values.ToList();
        connectStops.Clear();
        connecting.Clear();
        foreach (var stop in stops) stop.Cancel();
        foreach (var conn in live.Values.ToList()) conn.Dispose();
        live.Clear();
    }

    /// <summary>调用一个工具，把结果整理成一段文字。</summary>
    public static async Task<(string text, bool isError)> CallAsync(
        McpServer s, McpToolInfo tool, JsonObject args, CancellationToken ct)
    {
        if (!live.TryGetValue(s.Id, out var conn))
            throw new InvalidOperationException($"MCP 服务「{s.Name}」没有连接。");

        var result = await conn.CallToolAsync(tool, args, ct);

        if ((result["resultType"]?.GetValue<string>() ?? "complete") == "input_required")
            return ("这个工具需要用户再填写一些信息才能继续（MCP 的交互式输入），工作台目前还不支持，所以没有执行完。", true);

        var sb = new StringBuilder();
        if (result["content"] is JsonArray content)
            foreach (var item in content.OfType<JsonObject>())
            {
                var type = item["type"]?.GetValue<string>();
                if (sb.Length > 0) sb.AppendLine();
                switch (type)
                {
                    case "text":
                        sb.Append(item["text"]?.GetValue<string>());
                        break;
                    case "image":
                    case "audio":
                        sb.Append($"[{(type == "image" ? "图片" : "音频")}内容（{item["mimeType"]?.GetValue<string>()}），这里无法显示]");
                        break;
                    case "resource":
                        var res = item["resource"] as JsonObject;
                        sb.Append(res?["text"]?.GetValue<string>() ?? $"[附带的资源：{res?["uri"]?.GetValue<string>()}]");
                        break;
                    case "resource_link":
                        sb.Append($"[资源链接：{item["name"]?.GetValue<string>()} {item["uri"]?.GetValue<string>()}]");
                        break;
                    default:
                        sb.Append($"[无法显示的内容类型：{type}]");
                        break;
                }
            }
        if (sb.Length == 0 && result["structuredContent"] is { } structured)
            sb.Append(structured.ToJsonString(new JsonSerializerOptions
            {
                WriteIndented = true,
                Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping
            }));

        var text = sb.ToString();
        if (text.Length > MaxResultChars)
            text = text.Substring(0, MaxResultChars) + $"\n\n（结果共 {text.Length:N0} 字，只保留了前 {MaxResultChars:N0} 字）";
        var isError = result["isError"] is JsonValue v && v.TryGetValue<bool>(out var b) && b;
        return (text.Length == 0 ? "（工具没有返回内容）" : text, isError);
    }

    // ───────────────────────── 工具命名 ─────────────────────────

    /// <summary>模型看到的工具名：mcp__服务__工具。只含字母数字下划线和连字符，最长 64 个字符。</summary>
    static void NameTools(McpServer s, List<McpToolInfo> tools)
    {
        var slug = Regex.Replace(s.Name ?? "", "[^A-Za-z0-9_-]", "").ToLowerInvariant();
        if (slug.Length == 0) slug = "s" + s.Id.Substring(0, 6);
        if (slug.Length > 20) slug = slug.Substring(0, 20);
        // 两个服务的名字清洗后一样时，用 id 区分
        if (Store.Config.McpServers.Any(o => o != s && o.Tools.Any(t => t.ExposedName.StartsWith($"mcp__{slug}__"))))
            slug += "-" + s.Id.Substring(0, 4);

        var used = new HashSet<string>(StringComparer.Ordinal);
        foreach (var t in tools)
        {
            var name = $"mcp__{slug}__{Regex.Replace(t.Name, "[^A-Za-z0-9_-]", "_")}";
            if (name.Length > 64) name = name.Substring(0, 56) + "_" + Math.Abs(t.Name.GetHashCode() % 10000000).ToString("D7");
            var unique = name;
            for (var i = 2; !used.Add(unique); i++) unique = name.Substring(0, Math.Min(name.Length, 61)) + "_" + i;
            t.ExposedName = unique;
        }
    }

    /// <summary>按模型给的工具名找到对应的服务和工具。</summary>
    public static (McpServer server, McpToolInfo tool) Find(string exposedName)
    {
        foreach (var s in Store.Config.McpServers)
        foreach (var t in s.Tools)
            if (t.ExposedName == exposedName) return (s, t);
        return (null, null);
    }

    /// <summary>这个主体当前可以用的 MCP 服务（已启用，并且用户授权给了它）。</summary>
    public static List<McpServer> ServersFor(Agent a) =>
        Store.Config.McpServers.Where(s => s.Enabled && a.McpServerIds.Contains(s.Id)).ToList();

    /// <summary>主体开工前，把它能用的服务都连上。连不上的跳过，并把原因报给调用方。</summary>
    public static async Task EnsureForAgentAsync(Agent a, Action<string> report, CancellationToken ct)
    {
        foreach (var s in ServersFor(a))
        {
            if (IsConnected(s)) continue;
            if (!await EnsureAsync(s, ct))
                report?.Invoke($"（MCP 服务「{s.Name}」没连上，这一轮先不用它。{s.Status}）");
            ct.ThrowIfCancellationRequested();
        }
    }

    /// <summary>把“一行一个 名称=值”或“名称: 值”的文字拆成键值对。</summary>
    public static Dictionary<string, string> ParsePairs(string text, char separator)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var raw in (text ?? "").Replace("\r", "").Split('\n'))
        {
            var line = raw.Trim();
            var i = line.IndexOf(separator);
            if (line.Length == 0 || line.StartsWith("#") || i <= 0) continue;
            result[line.Substring(0, i).Trim()] = line.Substring(i + 1).Trim();
        }
        return result;
    }
}
