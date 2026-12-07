using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;

namespace Workpanel;

// ───────────────────────── 方式二：连接一个网址 ─────────────────────────

sealed class HttpMcpConnection : McpConnection
{
    static readonly HttpClient Http = new() { Timeout = Timeout.InfiniteTimeSpan };

    readonly Uri endpoint;
    readonly Dictionary<string, string> userHeaders;
    string sessionId;
    bool initialized;

    public HttpMcpConnection(McpServer server) : base(server)
    {
        if (!Uri.TryCreate((server.Url ?? "").Trim(), UriKind.Absolute, out endpoint) ||
            (endpoint.Scheme != "http" && endpoint.Scheme != "https"))
            throw new InvalidOperationException("地址要以 http:// 或 https:// 开头。");
        userHeaders = Mcp.ParsePairs(server.Headers, ':');
    }

    public override async Task OpenAsync(CancellationToken ct)
    {
        // 先按新版协议试一次；对方不认识（且不是新版特有的报错）就退回旧版握手。
        Modern = true;
        Version = Mcp.ModernVersion;
        try
        {
            AcceptDiscover(await RequestAsync("server/discover", WithMeta(null), ProbeTimeout + ProbeTimeout, ct));
            return;
        }
        catch (McpError e) when (e.IsModernError)
        {
            throw new InvalidOperationException($"这个服务不支持协议版本 {Mcp.ModernVersion}（它支持：{e.Details?["supported"]?.ToJsonString()}）。");
        }
        catch (McpError) { }
        catch (TimeoutException) { }

        Modern = false;
        Version = "";
        try
        {
            AcceptInitialize(await RequestAsync("initialize", InitializeParams(), OpenTimeout, ct));
        }
        catch (McpError e) when (e.HttpStatus is 404 or 405)
        {
            throw new InvalidOperationException(
                $"这个地址没有按 MCP 的方式应答（HTTP {e.HttpStatus}）。请确认地址正确；如果它是很早期的“SSE”型地址，目前不支持。");
        }
        initialized = true;
        await SendAsync(new JsonObject { ["jsonrpc"] = "2.0", ["method"] = "notifications/initialized" }, null, null, null, ct);
    }

    protected override async Task<JsonObject> RequestAsync(
        string method, JsonObject parameters, TimeSpan timeout, CancellationToken ct, McpToolInfo tool = null)
    {
        var id = NewId();
        var message = new JsonObject { ["jsonrpc"] = "2.0", ["id"] = id, ["method"] = method, ["params"] = parameters ?? new JsonObject() };

        using var limit = CancellationTokenSource.CreateLinkedTokenSource(ct);
        limit.CancelAfter(timeout);
        try
        {
            // 对网址连接来说，中途断开这次请求就等于取消，不需要另发通知。
            var reply = await SendAsync(message, id, method, tool, limit.Token);
            return ReadResponse(reply ?? throw new McpError(0, "服务没有返回结果"));
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new TimeoutException($"等了 {timeout.TotalSeconds:0} 秒，服务没有答复。");
        }
        catch (HttpRequestException ex)
        {
            throw new InvalidOperationException("连不上这个地址：" + ex.Message);
        }
    }

    /// <summary>每条消息都是一次独立的 POST。答复要么是一个 JSON，要么是一段事件流（最后一条是结果）。</summary>
    async Task<JsonObject> SendAsync(JsonObject message, long? id, string method, McpToolInfo tool, CancellationToken ct)
    {
        using var req = new HttpRequestMessage(HttpMethod.Post, endpoint)
        {
            Content = new StringContent(message.ToJsonString(), Encoding.UTF8, "application/json")
        };
        req.Headers.TryAddWithoutValidation("Accept", "application/json, text/event-stream");
        foreach (var (key, value) in userHeaders) req.Headers.TryAddWithoutValidation(key, value);

        if (Modern)
        {
            // 新版协议：把版本、方法名、工具名（以及服务指定的参数）同时写进请求头
            req.Headers.TryAddWithoutValidation("MCP-Protocol-Version", Version);
            if (method != null) req.Headers.TryAddWithoutValidation("Mcp-Method", method);
            if (tool != null)
            {
                req.Headers.TryAddWithoutValidation("Mcp-Name", HeaderValue(tool.Name));
                var args = (message["params"] as JsonObject)?["arguments"] as JsonObject;
                foreach (var (path, header) in tool.ParamHeaders)
                {
                    JsonNode node = args;
                    foreach (var key in path) node = (node as JsonObject)?[key];
                    if (node is not JsonValue value) continue;
                    var text = value.TryGetValue<bool>(out var b) ? (b ? "true" : "false")
                             : value.TryGetValue<long>(out var n) ? n.ToString()
                             : value.TryGetValue<string>(out var s) ? s : null;
                    if (text != null) req.Headers.TryAddWithoutValidation("Mcp-Param-" + header, HeaderValue(text));
                }
            }
        }
        else
        {
            // 旧版协议：握手时服务可能发一个会话号，之后每次都要带上
            if (sessionId != null) req.Headers.TryAddWithoutValidation("Mcp-Session-Id", sessionId);
            if (initialized) req.Headers.TryAddWithoutValidation("MCP-Protocol-Version", Version);
        }

        using var resp = await Http.SendAsync(req, HttpCompletionOption.ResponseHeadersRead, ct);
        if (!Modern && resp.Headers.TryGetValues("Mcp-Session-Id", out var ids)) sessionId = ids.FirstOrDefault() ?? sessionId;

        var mediaType = resp.Content.Headers.ContentType?.MediaType ?? "";
        if (!resp.IsSuccessStatusCode)
        {
            var body = await resp.Content.ReadAsStringAsync(ct);
            JsonObject parsed = null;
            try { parsed = JsonNode.Parse(body) as JsonObject; } catch { }
            if (parsed?["error"] is JsonObject error)
                throw new McpError(
                    error["code"] is JsonValue c && c.TryGetValue<int>(out var code) ? code : 0,
                    error["message"]?.GetValue<string>() ?? $"HTTP {(int)resp.StatusCode}",
                    error["data"]?.DeepClone(), (int)resp.StatusCode);
            var hint = (int)resp.StatusCode is 401 or 403 ? "（需要身份验证：请在“请求头”里填写这个服务要求的令牌）" : "";
            throw new McpError(0, $"HTTP {(int)resp.StatusCode}{hint} {Clip(body)}", null, (int)resp.StatusCode);
        }

        if (id == null) return null;        // 通知没有答复

        if (mediaType != "text/event-stream")
        {
            var body = await resp.Content.ReadAsStringAsync(ct);
            return JsonNode.Parse(body) as JsonObject ?? throw new McpError(0, "服务返回的不是合法的 JSON：" + Clip(body));
        }

        using var stream = await resp.Content.ReadAsStreamAsync(ct);
        using var reader = new StreamReader(stream, Encoding.UTF8);
        var data = new StringBuilder();
        string line;
        while ((line = await reader.ReadLineAsync(ct)) != null)
        {
            if (line.StartsWith(":")) continue;                       // 注释行（保活用）
            if (line.StartsWith("data:"))
            {
                if (data.Length > 0) data.Append('\n');
                data.Append(line.Substring(5).TrimStart());
                continue;
            }
            if (line.Length != 0 || data.Length == 0) continue;       // 空行表示一条事件结束

            JsonObject evt = null;
            try { evt = JsonNode.Parse(data.ToString()) as JsonObject; } catch { }
            data.Clear();
            if (evt?["id"] is JsonValue v && v.TryGetValue<long>(out var got) && got == id.Value &&
                (evt["result"] != null || evt["error"] != null))
                return evt;
            // 其余是和这次请求相关的进度/日志通知，忽略
        }
        throw new McpError(0, "连接提前结束，没有收到结果。");
    }

    /// <summary>请求头里只能放普通 ASCII 字符；放不下的值按规范写成 =?base64?…?=。</summary>
    static string HeaderValue(string value)
    {
        var plain = value.Length > 0 && value.All(ch => ch is >= (char)0x20 and <= (char)0x7E) &&
                    value == value.Trim() && !(value.StartsWith("=?base64?") && value.EndsWith("?="));
        return plain ? value : "=?base64?" + Convert.ToBase64String(Encoding.UTF8.GetBytes(value)) + "?=";
    }

    static string Clip(string s)
    {
        s = (s ?? "").Trim();
        return s.Length > 300 ? s.Substring(0, 300) + "…" : s;
    }

    public override void Dispose() { }
}
