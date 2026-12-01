using System.Net;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>模型列表里的一项。</summary>
public record ModelInfo(string Id, DateTime? Created = null, string Label = null)
{
    /// <summary>看名字像不像对话用的模型（向量、语音、绘图一类的默认不显示）。</summary>
    public bool IsChat => ModelCatalog.LooksLikeChat(Id);

    public string Display => Id.Length == 0 ? "（留空 = 用 Claude Code 的默认模型）" : Id;

    /// <summary>右边灰色的小字：服务给的显示名和发布日期，有什么显示什么。</summary>
    public string Hint => string.Join(" · ",
        new[] { Label, Created?.ToString("yyyy-MM-dd") }.Where(s => !string.IsNullOrWhiteSpace(s)));

    public override string ToString() => Display;
}

/// <param name="FromService">true = 刚从服务那边取到的；false = 取不到，用的是文档里列出的或内置的。</param>
public record ModelListing(List<ModelInfo> Models, string Note, bool FromService);

/// <summary>
/// 「获取最新模型」：向 AI 服务要它现在提供的模型列表，省得照着文档手抄模型名。
/// OpenAI 兼容接口是 GET {地址}/models，Claude 原生接口是 GET {地址}/v1/models，这两个都是各家通用的做法。
/// 不是每家都提供（比如有的套餐接口没有），取不到时说明原因，模型名称仍然可以手动填。
/// </summary>
public static class ModelCatalog
{
    sealed class NoList : Exception
    {
        public NoList(int status) : base($"这个地址没有提供模型列表（HTTP {status}）。") { }
    }

    static readonly Regex NotChat = new(
        "embed|rerank|bge-|tts|whisper|asr|speech|audio|voice|dall-e|image|imagen|sora|video|veo-|wan\\d|cogview|cogvideo|kling|flux|" +
        "stable-diffusion|sdxl|seedream|seedance|moderation|guard|ocr|realtime|transcri|music|t2v|i2v|t2i|paraformer|sensevoice|cosyvoice",
        RegexOptions.IgnoreCase | RegexOptions.Compiled);

    public static bool LooksLikeChat(string id) => !NotChat.IsMatch(id ?? "");

    public static async Task<ModelListing> FetchAsync(AiProfile ai, CancellationToken ct)
    {
        if (ai.IsClaudeCode && !ai.IsPlan)
            return new ModelListing(new List<ModelInfo>
            {
                new(""), new("fable", null, "最强的一档"), new("opus"), new("sonnet"), new("haiku", null, "最快的一档")
            }, "用 Claude 账号登录时，Claude Code 没有“列出模型”的功能。下面是它认识的简称，每个简称总是指向那一档里最新的模型；你的订阅能用哪几档，以 Claude 那边为准。", false);

        if (ai.IsAgent && !ai.IsPlan)
            throw new InvalidOperationException("外部智能体用哪个模型由它自己的设置决定，这里取不到列表。");

        var baseUrl = (ai.BaseUrl ?? "").Trim().TrimEnd('/');
        if (!Uri.TryCreate(baseUrl, UriKind.Absolute, out var uri) || uri.Scheme is not ("http" or "https"))
            throw new InvalidOperationException("请先填好接口地址。");

        var key = KeyOf(ai);
        var claude = ai.Protocol == "anthropic" || ai.IsPlan;
        var proxy = ai.Proxy;                       // 这个 AI 单独设了代理的话，查模型列表也从那里走
        List<ModelInfo> models;
        try
        {
            models = claude ? await ListClaude(proxy, baseUrl, uri, key, ct) : await ListOpenAi(proxy, baseUrl, key, ct);
        }
        catch (NoList ex)
        {
            // 这家不提供列表：如果是认得的套餐，就拿它文档里列出的模型当候选
            var known = AiPresets.Recognize(baseUrl, ai.IsPlan);
            if (known is { Models.Length: > 0 })
                return new ModelListing(known.Models.Select(m => new ModelInfo(m)).ToList(),
                    $"{uri.Host} 没有提供模型列表。下面是「{known.Family}」官方文档里列出的模型（2026-11 核对），可能不全，以它的文档为准。", false);
            throw new InvalidOperationException(ex.Message + "模型名称请照服务商的文档手动填写。");
        }
        catch (HttpRequestException ex)
        {
            throw new InvalidOperationException($"连不上 {uri.Host}：{Net.ExplainFailure(ai.Proxy, ex)}");
        }

        models = models.Where(m => m.Id.Length > 0).GroupBy(m => m.Id).Select(g => g.First()).ToList();
        if (models.Count == 0) throw new InvalidOperationException("服务返回的模型列表是空的。模型名称请照服务商的文档手动填写。");

        // 服务给了发布时间就按从新到旧排；没给（或全都一样）就保持它返回的顺序
        var dated = models.Where(m => m.Created != null).Select(m => m.Created.Value).Distinct().Count() >= 2;
        if (dated) models = models.OrderByDescending(m => m.Created ?? DateTime.MinValue).ToList();
        return new ModelListing(models,
            $"从 {uri.Host} 取到 {models.Count} 个模型，" + (dated ? "已按发布时间从新到旧排列。" : "按它返回的顺序排列（它没有给出发布时间）。"), true);
    }

    /// <summary>套餐模式下密钥也可能写在“环境变量”里。</summary>
    static string KeyOf(AiProfile ai)
    {
        var key = (ai.ApiKey ?? "").Trim();
        if (key.Length > 0 || !ai.IsPlan) return key;
        foreach (var (name, value) in Mcp.ParsePairs(ai.Env, '='))
            if (name.Equals("ANTHROPIC_AUTH_TOKEN", StringComparison.OrdinalIgnoreCase) ||
                name.Equals("ANTHROPIC_API_KEY", StringComparison.OrdinalIgnoreCase))
                return value.Trim();
        return "";
    }

    static async Task<List<ModelInfo>> ListOpenAi(string proxy, string baseUrl, string key, CancellationToken ct)
    {
        if (baseUrl.EndsWith("/chat/completions")) baseUrl = baseUrl.Substring(0, baseUrl.Length - "/chat/completions".Length);
        using var doc = await Send(proxy, () =>
        {
            var req = new HttpRequestMessage(HttpMethod.Get, baseUrl + "/models");
            if (key.Length > 0) req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", key);
            return req;
        }, baseUrl, key, plan: false, ct);
        return Parse(doc.RootElement);
    }

    static async Task<List<ModelInfo>> ListClaude(string proxy, string baseUrl, Uri uri, string key, CancellationToken ct)
    {
        var root = baseUrl.EndsWith("/v1") ? baseUrl : baseUrl + "/v1";
        var official = uri.Host.Equals("api.anthropic.com", StringComparison.OrdinalIgnoreCase);
        var all = new List<ModelInfo>();
        string after = null;
        for (var page = 0; page < 10; page++)
        {
            var url = root + "/models?limit=1000" + (after != null ? "&after_id=" + Uri.EscapeDataString(after) : "");
            using var doc = await Send(proxy, () =>
            {
                var req = new HttpRequestMessage(HttpMethod.Get, url);
                req.Headers.TryAddWithoutValidation("anthropic-version", "2026-10-21");
                if (key.Length > 0)
                {
                    req.Headers.TryAddWithoutValidation("x-api-key", key);
                    // 兼容 Claude 协议的第三方服务，有的认 x-api-key，有的认 Bearer，两样都带上
                    if (!official) req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", key);
                }
                return req;
            }, baseUrl, key, plan: !official, ct);
            all.AddRange(Parse(doc.RootElement));

            var body = doc.RootElement;
            var more = body.ValueKind == JsonValueKind.Object && body.TryGetProperty("has_more", out var hm) && hm.ValueKind == JsonValueKind.True;
            after = more && body.TryGetProperty("last_id", out var last) && last.ValueKind == JsonValueKind.String ? last.GetString() : null;
            if (string.IsNullOrEmpty(after)) break;
        }
        return all;
    }

    static async Task<JsonDocument> Send(string proxy, Func<HttpRequestMessage> build, string baseUrl, string key, bool plan, CancellationToken ct)
    {
        using var resp = await Net.SendAsync(proxy, build, HttpCompletionOption.ResponseContentRead, ct);
        var text = await resp.Content.ReadAsStringAsync(ct);
        var status = (int)resp.StatusCode;
        if (resp.StatusCode is HttpStatusCode.NotFound or HttpStatusCode.MethodNotAllowed or HttpStatusCode.NotImplemented)
            throw new NoList(status);
        if (status is 401 or 403)
            throw new InvalidOperationException(key.Length == 0
                ? "这个服务要先填上密钥，才能看它的模型列表。"
                : $"密钥被拒绝了（HTTP {status}）。" + AiPresets.WrongRegionHint(baseUrl, plan).Trim());
        if (!resp.IsSuccessStatusCode)
            throw new InvalidOperationException($"服务返回了错误（HTTP {status}）：{Short(text)}");
        try { return JsonDocument.Parse(text); }
        catch (JsonException) { throw new InvalidOperationException("服务返回的内容不是模型列表：" + Short(text)); }
    }

    /// <summary>各家返回的样子略有不同：多数是 {"data":[{"id":…}]}，也有 {"models":[…]} 或者直接一个数组。</summary>
    static List<ModelInfo> Parse(JsonElement root)
    {
        var items = root;
        if (root.ValueKind == JsonValueKind.Object)
        {
            if (root.TryGetProperty("data", out var data) && data.ValueKind == JsonValueKind.Array) items = data;
            else if (root.TryGetProperty("models", out var models) && models.ValueKind == JsonValueKind.Array) items = models;
        }
        var list = new List<ModelInfo>();
        if (items.ValueKind != JsonValueKind.Array) return list;

        foreach (var item in items.EnumerateArray())
        {
            if (item.ValueKind == JsonValueKind.String) { list.Add(new ModelInfo(item.GetString() ?? "")); continue; }
            if (item.ValueKind != JsonValueKind.Object) continue;
            var id = Text(item, "id");
            if (id.Length == 0) id = Text(item, "name");
            if (id.Length == 0) id = Text(item, "model");
            if (id.StartsWith("models/")) id = id.Substring(7);
            var label = Text(item, "display_name");
            list.Add(new ModelInfo(id.Trim(), When(item), label.Length > 0 && label != id ? label : null));
        }
        return list;
    }

    static string Text(JsonElement o, string name) =>
        o.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";

    static DateTime? When(JsonElement o)
    {
        foreach (var name in new[] { "created", "created_at" })
        {
            if (!o.TryGetProperty(name, out var v)) continue;
            if (v.ValueKind == JsonValueKind.Number && v.TryGetInt64(out var n))
            {
                if (n >= 100_000_000_000) n /= 1000;                                    // 毫秒
                if (n > 946_684_800) return DateTimeOffset.FromUnixTimeSeconds(n).UtcDateTime;     // 2000 年以后才算数
            }
            else if (v.ValueKind == JsonValueKind.String &&
                     DateTimeOffset.TryParse(v.GetString(), System.Globalization.CultureInfo.InvariantCulture,
                         System.Globalization.DateTimeStyles.AssumeUniversal, out var t))
                return t.UtcDateTime;
        }
        return null;
    }

    static string Short(string s)
    {
        s = (s ?? "").Replace("\r", "").Replace("\n", " ").Trim();
        return s.Length > 200 ? s.Substring(0, 200) + "…" : s;
    }
}
