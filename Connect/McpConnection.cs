using System.ComponentModel;
using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace Workpanel;

// ───────────────────────── 连接（两种方式共用的部分） ─────────────────────────

abstract class McpConnection : IDisposable
{
    protected static readonly TimeSpan ProbeTimeout = TimeSpan.FromSeconds(10);
    protected static readonly TimeSpan OpenTimeout = TimeSpan.FromSeconds(180);
    protected static readonly TimeSpan ListTimeout = TimeSpan.FromSeconds(60);
    protected static readonly TimeSpan CallTimeout = TimeSpan.FromSeconds(300);

    protected readonly McpServer Server;
    long nextId;

    public bool Modern { get; protected set; }
    public string Version { get; protected set; } = "";
    public string Instructions { get; protected set; }
    public event Action<string> Closed;

    protected McpConnection(McpServer server) => Server = server;

    protected long NewId() => Interlocked.Increment(ref nextId);
    protected void RaiseClosed(string reason) => Closed?.Invoke(reason);

    public abstract Task OpenAsync(CancellationToken ct);
    public abstract void Dispose();

    /// <summary>发一个请求并等结果。tool 只在调用工具时给，HTTP 连接要用它填请求头。</summary>
    protected abstract Task<JsonObject> RequestAsync(
        string method, JsonObject parameters, TimeSpan timeout, CancellationToken ct, McpToolInfo tool = null);

    /// <summary>新版协议：每个请求都要带上版本、客户端信息和能力声明。</summary>
    protected JsonObject WithMeta(JsonObject parameters)
    {
        parameters ??= new JsonObject();
        if (!Modern) return parameters;
        parameters["_meta"] = ModernMeta(Version);
        return parameters;
    }

    protected static JsonObject ModernMeta(string version) => new()
    {
        ["io.modelcontextprotocol/protocolVersion"] = version,
        ["io.modelcontextprotocol/clientInfo"] = ClientInfo(),
        ["io.modelcontextprotocol/clientCapabilities"] = new JsonObject()
    };

    protected static JsonObject ClientInfo() => new() { ["name"] = "Workpanel", ["version"] = "1.0.0" };

    /// <summary>看 server/discover 的结果，确认对方支持我们会说的新版协议。</summary>
    protected void AcceptDiscover(JsonObject result)
    {
        var versions = (result["supportedVersions"] as JsonArray)?.Select(v => v?.GetValue<string>()).ToList() ?? new();
        if (!versions.Contains(Mcp.ModernVersion))
            throw new InvalidOperationException($"这个服务只支持协议版本 {string.Join("、", versions)}，工作台目前支持的是 {Mcp.ModernVersion} 和旧版。");
        Modern = true;
        Version = Mcp.ModernVersion;
        Instructions = result["instructions"]?.GetValue<string>();
    }

    protected void AcceptInitialize(JsonObject result)
    {
        Modern = false;
        Version = result["protocolVersion"]?.GetValue<string>() ?? Mcp.LegacyVersion;
        Instructions = result["instructions"]?.GetValue<string>();
    }

    protected static JsonObject InitializeParams() => new()
    {
        ["protocolVersion"] = Mcp.LegacyVersion,
        ["capabilities"] = new JsonObject(),
        ["clientInfo"] = ClientInfo()
    };

    public async Task<(List<McpToolInfo> tools, int skipped)> ListToolsAsync(CancellationToken ct)
    {
        var tools = new List<McpToolInfo>();
        var skipped = 0;
        string cursor = null;
        for (var page = 0; page < 50; page++)     // 清单可能分页
        {
            var parameters = new JsonObject();
            if (cursor != null) parameters["cursor"] = cursor;
            var result = await RequestAsync("tools/list", WithMeta(parameters), ListTimeout, ct);

            foreach (var item in (result["tools"] as JsonArray)?.OfType<JsonObject>() ?? Enumerable.Empty<JsonObject>())
            {
                var name = item["name"]?.GetValue<string>();
                if (string.IsNullOrWhiteSpace(name)) { skipped++; continue; }
                var schema = (item["inputSchema"] as JsonObject)?.DeepClone() as JsonObject ?? new JsonObject();
                if (schema["type"] == null) schema["type"] = "object";

                var info = new McpToolInfo
                {
                    Name = name,
                    Title = item["title"]?.GetValue<string>(),
                    Description = item["description"]?.GetValue<string>() ?? "",
                    Schema = schema
                };
                if (!CollectParamHeaders(info)) { skipped++; continue; }
                tools.Add(info);
            }

            cursor = result["nextCursor"]?.GetValue<string>();
            if (string.IsNullOrEmpty(cursor)) break;
        }
        return (tools, skipped);
    }

    public Task<JsonObject> CallToolAsync(McpToolInfo tool, JsonObject args, CancellationToken ct)
    {
        var parameters = new JsonObject { ["name"] = tool.Name, ["arguments"] = args?.DeepClone() ?? new JsonObject() };
        return RequestAsync("tools/call", WithMeta(parameters), CallTimeout, ct, tool);
    }

    // 新版协议允许服务指定“某个参数的值要同时放进 HTTP 请求头”（x-mcp-header）。
    // 规范要求：标注不合规的工具必须整个忽略。返回 false 表示这个工具不合规。
    static bool CollectParamHeaders(McpToolInfo tool)
    {
        var valid = 0;
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var ok = true;

        void Walk(JsonObject schema, List<string> path)
        {
            if (schema["properties"] is not JsonObject props) return;
            foreach (var (key, value) in props)
            {
                if (value is not JsonObject prop) continue;
                var here = new List<string>(path) { key };
                if (prop["x-mcp-header"] is { } mark)
                {
                    valid++;
                    var header = mark is JsonValue hv && hv.TryGetValue<string>(out var h) ? h : null;
                    var type = prop["type"] is JsonValue tv && tv.TryGetValue<string>(out var t) ? t : null;
                    if (string.IsNullOrEmpty(header) || !Regex.IsMatch(header, @"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$") ||
                        type is not ("string" or "integer" or "boolean") || !seen.Add(header))
                        ok = false;
                    else
                        tool.ParamHeaders.Add((here.ToArray(), header));
                }
                Walk(prop, here);
            }
        }

        Walk(tool.Schema, new List<string>());
        // 出现在别处（数组元素、oneOf 等里面）的标注也算不合规
        var total = Regex.Matches(tool.Schema.ToJsonString(), "\"x-mcp-header\"\\s*:").Count;
        return ok && total == valid;
    }

    protected static JsonObject ReadResponse(JsonObject message)
    {
        if (message["error"] is JsonObject error)
            throw new McpError(
                error["code"] is JsonValue c && c.TryGetValue<int>(out var code) ? code : 0,
                error["message"]?.GetValue<string>() ?? "服务返回了错误",
                error["data"]?.DeepClone());
        return message["result"] as JsonObject ?? new JsonObject();
    }
}
