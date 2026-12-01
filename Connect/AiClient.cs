using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

public record ChatTurn(string Role, string Content);

/// <summary>提供给模型的一个工具：名字、说明、参数的 JSON Schema。</summary>
public class ToolDef
{
    public string Name { get; init; }
    public string Description { get; init; }
    public JsonObject Parameters { get; init; }
}

/// <summary>模型发起的一次工具调用。</summary>
public class ToolCall
{
    public string Id { get; set; }
    public string Name { get; set; }
    public string RawArgs { get; set; } = "";
    /// <summary>解析好的参数；模型给的 JSON 不合法时为 null，原因在 ParseError 里。</summary>
    public JsonObject Args { get; set; }
    public string ParseError { get; set; }

    public string Str(string key) =>
        Args != null && Args[key] is JsonValue v && v.TryGetValue<string>(out var s) ? s : null;

    public int? Int(string key)
    {
        if (Args == null || Args[key] is not JsonValue v) return null;
        if (v.TryGetValue<int>(out var i)) return i;
        if (v.TryGetValue<double>(out var d)) return (int)d;
        return v.TryGetValue<string>(out var s) && int.TryParse(s, out var p) ? p : null;
    }
}

/// <summary>模型说完一轮的结果：文字、工具调用，以及要原样放回对话历史的那条助手消息。</summary>
public class ModelTurn
{
    public string Text { get; set; } = "";
    public List<ToolCall> Calls { get; } = new();
    /// <summary>end_turn / tool_use / max_tokens / refusal / 其他。</summary>
    public string StopReason { get; set; } = "";
    public JsonObject Raw { get; set; }
}

/// <summary>
/// 统一的 AI 调用入口。用户可以绑定任意厂商，所以这里按“接口协议”适配，而不是绑死某一家的 SDK：
/// OpenAI 兼容协议（/chat/completions）与 Claude 原生协议（/v1/messages）。
/// 两种协议都用流式（SSE）返回，边生成边显示，并且都支持工具调用。
///
/// 带工具的多轮循环里，调用方维护一个 messages 数组，只往后追加、不改前面的内容：
/// StartMessages 建立开头，每轮之后用 AppendAssistant / AppendToolResults 追加。
/// （Claude 的思考内容与它之前的对话绑定，改动历史会让后续请求被拒绝。）
/// </summary>
public static class AiClient
{
    // ───────────────────────── 对外接口 ─────────────────────────

    /// <summary>最简单的用法：发一段对话，拿回一段文字。</summary>
    public static async Task<string> SendAsync(
        AiProfile ai, IEnumerable<ChatTurn> turns, Action<string> onDelta, CancellationToken ct, string extraSystem = null)
    {
        var turn = await CompleteAsync(ai, extraSystem, StartMessages(turns), null, onDelta, ct);
        var note = turn.StopReason switch
        {
            "refusal" => "\n\n（模型拒绝了这次请求）",
            "max_tokens" => "\n\n（已达到最大输出长度，回答被截断。可在设置里调大“最大输出长度”）",
            _ => null
        };
        if (note != null) { onDelta?.Invoke(note); turn.Text += note; }
        return turn.Text;
    }

    /// <summary>把纯文字的对话历史变成可以发送的 messages 数组（相邻的同角色消息会合并）。</summary>
    public static JsonArray StartMessages(IEnumerable<ChatTurn> turns)
    {
        var merged = new List<ChatTurn>();
        foreach (var t in turns)
        {
            if (string.IsNullOrWhiteSpace(t.Content)) continue;
            if (merged.Count > 0 && merged[^1].Role == t.Role)
                merged[^1] = new ChatTurn(t.Role, merged[^1].Content + "\n\n" + t.Content);
            else
                merged.Add(t);
        }
        while (merged.Count > 0 && merged[0].Role != "user") merged.RemoveAt(0);

        var array = new JsonArray();
        foreach (var t in merged) array.Add(new JsonObject { ["role"] = t.Role, ["content"] = t.Content });
        return array;
    }

    /// <summary>把模型刚说的这一轮原样追加到历史里（包含它的工具调用和思考内容）。</summary>
    public static void AppendAssistant(JsonArray messages, ModelTurn turn) => messages.Add(turn.Raw);

    /// <summary>
    /// 在历史末尾加一段用户的话（用户在它干活时插话）。末尾已经是用户的消息（比如刚交回的工具结果）就并进去，
    /// 免得出现两条相邻的用户消息。
    /// </summary>
    public static void AppendUserText(JsonArray messages, string text)
    {
        if (messages.Count > 0 && messages[messages.Count - 1] is JsonObject last && last["role"]?.GetValue<string>() == "user")
        {
            switch (last["content"])
            {
                case JsonValue value when value.TryGetValue<string>(out var s):
                    last["content"] = s + "\n\n" + text;
                    return;
                case JsonArray blocks:
                    blocks.Add(new JsonObject { ["type"] = "text", ["text"] = text });
                    return;
            }
        }
        messages.Add(new JsonObject { ["role"] = "user", ["content"] = text });
    }

    /// <summary>把工具的执行结果追加到历史里。一轮里的所有结果必须一起交回。</summary>
    public static void AppendToolResults(AiProfile ai, JsonArray messages,
        IEnumerable<(ToolCall call, string result, bool isError)> results)
    {
        if (IsClaude(ai))
        {
            var content = new JsonArray();
            foreach (var (call, result, isError) in results)
            {
                var block = new JsonObject
                {
                    ["type"] = "tool_result",
                    ["tool_use_id"] = call.Id,
                    ["content"] = string.IsNullOrEmpty(result) ? "（无输出）" : result
                };
                if (isError) block["is_error"] = true;
                content.Add(block);
            }
            messages.Add(new JsonObject { ["role"] = "user", ["content"] = content });
        }
        else
        {
            foreach (var (call, result, _) in results)
                messages.Add(new JsonObject
                {
                    ["role"] = "tool",
                    ["tool_call_id"] = call.Id,
                    ["content"] = string.IsNullOrEmpty(result) ? "（无输出）" : result
                });
        }
    }

    /// <summary>
    /// 向模型发一次请求并读完它的流式回复。messages 不会被修改。
    /// onThinking：想把模型的思考过程显示出来时传进来，思考内容会一段一段交给它；不传就不收集。
    /// 思考内容只用来给人看，从不放回对话历史发给模型（Claude 在带工具的一轮里要求原样带回的那部分另有处理，见 ClaudeStream）。
    /// </summary>
    public static async Task<ModelTurn> CompleteAsync(
        AiProfile ai, string system, JsonArray messages, IReadOnlyList<ToolDef> tools,
        Action<string> onText, CancellationToken ct, Action<string> onThinking = null)
    {
        if (ai == null) throw new InvalidOperationException("还没有可用的 AI，请先到「设置」中绑定。");
        if (ai.IsAgent)
            throw new InvalidOperationException($"「{ai.Name}」是外部智能体，只能通过「AI 聊天」里的 AI 主体来使用，这里请换一个普通的 AI。");
        // 缺地址、缺模型或缺密钥时不发请求，直接告诉用户去哪里补，比服务器返回的英文/代码报错好懂。
        if (ai.Problem.Length > 0)
            throw new InvalidOperationException($"「{ai.Name}」{ai.Problem}。请点左下角「设置」，选中它补上，再点「测试连接」确认。");
        if (messages.Count == 0) throw new InvalidOperationException("没有要发送的内容。");

        system = string.Join("\n\n", new[] { ai.SystemPrompt, system }.Where(s => !string.IsNullOrWhiteSpace(s)));
        var baseUrl = ai.BaseUrl.Trim().TrimEnd('/');
        var isClaude = IsClaude(ai);

        // 这个 AI 单独设了代理的话，从那个代理走。请求可能要造两遍：用的是代理 API、
        // 而取来的代理已经失效时，会换一个新代理重发。
        HttpResponseMessage sent;
        try
        {
            sent = await Net.SendAsync(ai.Proxy,
                () => isClaude
                    ? BuildClaude(ai, baseUrl, system, messages, tools, onThinking != null)
                    : BuildOpenAi(ai, baseUrl, system, messages, tools),
                HttpCompletionOption.ResponseHeadersRead, ct);
        }
        catch (HttpRequestException ex)
        {
            throw new Exception(Net.ExplainFailure(ai.Proxy, ex));
        }
        using var resp = sent;
        if (!resp.IsSuccessStatusCode)
        {
            var err = await resp.Content.ReadAsStringAsync(ct);
            var status = (int)resp.StatusCode;
            // 分“国内版 / 国际版”的服务，密钥被拒绝最常见的原因是版本没对上
            var region = status is 401 or 403 ? AiPresets.WrongRegionHint(baseUrl) : "";
            throw new Exception($"HTTP {status} {Describe(status)}：{Shorten(ExtractError(err))}{region}");
        }

        using var stream = await resp.Content.ReadAsStreamAsync(ct);
        using var reader = new StreamReader(stream, Encoding.UTF8);

        var claude = new ClaudeStream();
        var openAi = new OpenAiStream();

        string line;
        while ((line = await reader.ReadLineAsync(ct)) != null)
        {
            if (!line.StartsWith("data:")) continue;
            var data = line.Substring(5).Trim();
            if (data.Length == 0) continue;
            if (data == "[DONE]") break;

            JsonDocument doc;
            try { doc = JsonDocument.Parse(data); } catch { continue; }
            using (doc)
            {
                var root = doc.RootElement;
                if (root.ValueKind != JsonValueKind.Object) continue;
                if (isClaude) claude.Feed(root, onText, onThinking); else openAi.Feed(root, onText, onThinking);
            }
        }

        return isClaude ? claude.Finish() : openAi.Finish(onText, onThinking);
    }

    static bool IsClaude(AiProfile ai) => ai.Protocol == "anthropic";

    // ───────────────────────── OpenAI 兼容协议 ─────────────────────────

    static HttpRequestMessage BuildOpenAi(AiProfile ai, string baseUrl, string system, JsonArray messages, IReadOnlyList<ToolDef> tools)
    {
        var url = baseUrl.EndsWith("/chat/completions") ? baseUrl : baseUrl + "/chat/completions";

        var list = new JsonArray();
        if (system.Length > 0) list.Add(new JsonObject { ["role"] = "system", ["content"] = system });
        foreach (var m in messages) list.Add(m.DeepClone());

        var body = new JsonObject { ["model"] = ai.Model.Trim(), ["stream"] = true, ["messages"] = list };
        if (ai.Temperature.HasValue) body["temperature"] = ai.Temperature.Value;
        if (ai.MaxTokens > 0) body["max_tokens"] = ai.MaxTokens;
        if (tools is { Count: > 0 })
        {
            var array = new JsonArray();
            foreach (var t in tools)
                array.Add(new JsonObject
                {
                    ["type"] = "function",
                    ["function"] = new JsonObject
                    {
                        ["name"] = t.Name,
                        ["description"] = t.Description,
                        ["parameters"] = t.Parameters.DeepClone()
                    }
                });
            body["tools"] = array;
        }

        var req = new HttpRequestMessage(HttpMethod.Post, url) { Content = Json(body) };
        if (!string.IsNullOrWhiteSpace(ai.ApiKey))
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", ai.ApiKey.Trim());
        return req;
    }

    sealed class OpenAiStream
    {
        readonly StringBuilder text = new();
        readonly SortedDictionary<int, (string id, string name, StringBuilder args)> calls = new();
        string finish = "";

        // 有些模型不用单独的字段，而是把思考过程写在回答开头的 <think>…</think> 里。
        // 这里把它从正文里分出来：null = 还没看出开头是不是 <think>；true = 正在思考那一段里；false = 正文。
        const string Open = "<think>", Close = "</think>";
        bool? thinking;
        string pending = "";

        void Text(string piece, Action<string> emit)
        {
            if (piece.Length == 0) return;
            text.Append(piece);
            emit?.Invoke(piece);
        }

        /// <summary>把一段正文按“思考 / 回答”分流。标签可能被切在两段之间，所以拿不准的尾巴先留着。</summary>
        void Content(string piece, Action<string> emit, Action<string> think)
        {
            if (thinking == false) { Text(piece, emit); return; }
            pending += piece;

            if (thinking == null)
            {
                var head = pending.TrimStart();
                if (head.Length < Open.Length && Open.StartsWith(head, StringComparison.Ordinal)) return;      // 还可能是 <think> 的前半截，再等等
                if (!head.StartsWith(Open, StringComparison.Ordinal))
                {
                    thinking = false;
                    var all = pending;
                    pending = "";
                    Text(all, emit);
                    return;
                }
                thinking = true;
                pending = head.Substring(Open.Length);
            }

            var end = pending.IndexOf(Close, StringComparison.Ordinal);
            if (end >= 0)
            {
                think?.Invoke(pending.Substring(0, end));
                var rest = pending.Substring(end + Close.Length).TrimStart('\r', '\n');
                thinking = false;
                pending = "";
                Text(rest, emit);
                return;
            }
            // 末尾可能是 </think> 的前半截：留着，其余的先交出去
            var keep = 0;
            for (var n = Math.Min(Close.Length - 1, pending.Length); n > 0; n--)
                if (pending.EndsWith(Close.Substring(0, n), StringComparison.Ordinal)) { keep = n; break; }
            think?.Invoke(pending.Substring(0, pending.Length - keep));
            pending = pending.Substring(pending.Length - keep);
        }

        public void Feed(JsonElement root, Action<string> emit, Action<string> think)
        {
            if (root.TryGetProperty("error", out var error) && error.ValueKind == JsonValueKind.Object)
                throw new Exception(error.TryGetProperty("message", out var m) ? m.ToString() : error.ToString());

            if (!root.TryGetProperty("choices", out var choices) || choices.ValueKind != JsonValueKind.Array) return;
            foreach (var choice in choices.EnumerateArray())
            {
                if (choice.TryGetProperty("finish_reason", out var fr) && fr.ValueKind == JsonValueKind.String)
                    finish = fr.GetString();
                if (!choice.TryGetProperty("delta", out var delta) || delta.ValueKind != JsonValueKind.Object) continue;

                // 思考过程：多数服务放在 reasoning_content 里，也有叫 reasoning 的
                foreach (var name in new[] { "reasoning_content", "reasoning" })
                    if (delta.TryGetProperty(name, out var reasoning) && reasoning.ValueKind == JsonValueKind.String &&
                        reasoning.GetString() is { Length: > 0 } thought)
                    {
                        think?.Invoke(thought);
                        break;
                    }

                if (delta.TryGetProperty("content", out var content) && content.ValueKind == JsonValueKind.String)
                {
                    var piece = content.GetString();
                    if (!string.IsNullOrEmpty(piece)) Content(piece, emit, think);
                }

                if (!delta.TryGetProperty("tool_calls", out var tcs) || tcs.ValueKind != JsonValueKind.Array) continue;
                var position = 0;
                foreach (var tc in tcs.EnumerateArray())
                {
                    // 工具调用是一小段一小段到的：先到 id 和名字，参数分多次拼起来。
                    var index = tc.TryGetProperty("index", out var ix) && ix.TryGetInt32(out var n) ? n : position;
                    position++;
                    var entry = calls.TryGetValue(index, out var e) ? e : (null, null, new StringBuilder());
                    if (tc.TryGetProperty("id", out var id) && id.ValueKind == JsonValueKind.String && id.GetString().Length > 0)
                        entry.Item1 = id.GetString();
                    if (tc.TryGetProperty("function", out var fn) && fn.ValueKind == JsonValueKind.Object)
                    {
                        if (fn.TryGetProperty("name", out var name) && name.ValueKind == JsonValueKind.String && name.GetString().Length > 0)
                            entry.Item2 = name.GetString();
                        if (fn.TryGetProperty("arguments", out var args) && args.ValueKind == JsonValueKind.String)
                            entry.Item3.Append(args.GetString());
                    }
                    calls[index] = entry;
                }
            }
        }

        public ModelTurn Finish(Action<string> emit, Action<string> think)
        {
            // 流结束时还留着没分流的尾巴：没等到 <think> 的算正文，思考段没闭合的算思考
            if (pending.Length > 0)
            {
                var rest = pending;
                pending = "";
                if (thinking == true) think?.Invoke(rest);
                else Text(rest, emit);
            }

            var turn = new ModelTurn
            {
                Text = text.ToString(),
                StopReason = finish switch
                {
                    "tool_calls" or "function_call" => "tool_use",
                    "length" => "max_tokens",
                    "content_filter" => "refusal",
                    "stop" => "end_turn",
                    _ => finish
                }
            };

            var raw = new JsonObject { ["role"] = "assistant", ["content"] = turn.Text };
            var array = new JsonArray();
            foreach (var (_, (id, name, args)) in calls)
            {
                if (string.IsNullOrEmpty(name)) continue;
                var call = new ToolCall
                {
                    Id = string.IsNullOrEmpty(id) ? "call_" + Guid.NewGuid().ToString("N") : id,
                    Name = name,
                    RawArgs = args.ToString()
                };
                ParseArgs(call);
                turn.Calls.Add(call);
                array.Add(new JsonObject
                {
                    ["id"] = call.Id,
                    ["type"] = "function",
                    ["function"] = new JsonObject
                    {
                        ["name"] = call.Name,
                        // 参数不合法时放回一个空对象，否则下一次请求会因为历史里有坏 JSON 而失败。
                        ["arguments"] = call.Args != null ? call.RawArgs : "{}"
                    }
                });
            }
            if (array.Count > 0)
            {
                raw["tool_calls"] = array;
                if (turn.StopReason is "" or "end_turn") turn.StopReason = "tool_use";
            }
            turn.Raw = raw;
            return turn;
        }
    }

    // ───────────────────────── Claude 原生协议 ─────────────────────────

    /// <summary>
    /// 支持“自适应思考”的 Claude 模型（取自官方文档列出的那几代）。要显示思考过程时，对这些模型请求
    /// “思考摘要”；别的模型不加这个参数（加了可能被拒绝），它们如果自己会返回思考内容，照样会显示。
    /// </summary>
    static bool SupportsAdaptiveThinking(string model) =>
        new[] { "claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-4-6" }
            .Any(prefix => model.StartsWith(prefix, StringComparison.OrdinalIgnoreCase));

    static HttpRequestMessage BuildClaude(AiProfile ai, string baseUrl, string system, JsonArray messages,
        IReadOnlyList<ToolDef> tools, bool wantThinking = false)
    {
        var url = baseUrl.EndsWith("/messages") ? baseUrl
                : baseUrl.EndsWith("/v1") ? baseUrl + "/messages"
                : baseUrl + "/v1/messages";

        // 第三方中转地址不一定认识较新的参数，所以这些只对官方地址开启。
        var official = Uri.TryCreate(url, UriKind.Absolute, out var uri) &&
                       uri.Host.Equals("api.anthropic.com", StringComparison.OrdinalIgnoreCase);

        // 当前版本的 Claude 接口不接受 temperature 等采样参数，所以这里不发送；
        // max_tokens 是必填项（且包含模型思考用掉的部分），未设置时给足余量，避免回答被截断。
        var model = ai.Model.Trim();
        var body = new JsonObject
        {
            ["model"] = model,
            ["max_tokens"] = ai.MaxTokens > 0 ? ai.MaxTokens : 64000,
            ["stream"] = true,
            ["messages"] = messages.DeepClone()
        };
        if (system.Length > 0) body["system"] = system;

        // 用户想看思考过程：请模型把思考的摘要也发回来（只对官方地址和支持的模型这样做）
        if (wantThinking && official && SupportsAdaptiveThinking(model))
            body["thinking"] = new JsonObject { ["type"] = "adaptive", ["display"] = "summarized" };

        if (tools is { Count: > 0 })
        {
            var array = new JsonArray();
            foreach (var t in tools)
            {
                var tool = new JsonObject
                {
                    ["name"] = t.Name,
                    ["description"] = t.Description,
                    ["input_schema"] = t.Parameters.DeepClone()
                };
                // 让大段的工具参数（比如整份文件内容）边生成边传回来，而不是憋到最后一起到。
                // 代价是服务端不再替我们校验参数，所以执行前会自己严格解析并检查（见 ParseArgs 和 AgentTools）。
                if (official) tool["eager_input_streaming"] = true;
                array.Add(tool);
            }
            body["tools"] = array;
        }

        var req = new HttpRequestMessage(HttpMethod.Post, url);
        req.Headers.TryAddWithoutValidation("x-api-key", (ai.ApiKey ?? "").Trim());
        req.Headers.TryAddWithoutValidation("anthropic-version", "2026-10-21");

        // 这些模型的安全分类器偶尔会拒绝一次请求。直连官方接口时开启“服务端回退”：
        // 被拒绝时由服务端在同一次调用里换用备用模型重试，而不是直接返回空结果。
        if (official && FallbackModels.Contains(model))
        {
            body["fallbacks"] = "default";
            req.Headers.TryAddWithoutValidation("anthropic-beta", "server-side-fallback-2026-07-01");
        }

        req.Content = Json(body);
        return req;
    }

    static readonly HashSet<string> FallbackModels = new(StringComparer.OrdinalIgnoreCase)
    {
        "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"
    };

    sealed class ClaudeStream
    {
        // 模型的回复由若干“内容块”组成（思考、文字、工具调用……）。这里把每一块按原样拼回去，
        // 因为下一次请求必须把它们原封不动地放回历史里。
        readonly SortedDictionary<int, JsonObject> blocks = new();
        readonly Dictionary<int, StringBuilder> partialInput = new();
        string stop = "";

        public void Feed(JsonElement root, Action<string> emit, Action<string> think)
        {
            var type = root.TryGetProperty("type", out var t) ? t.GetString() : "";
            switch (type)
            {
                case "content_block_start":
                {
                    if (!root.TryGetProperty("index", out var ix) || !root.TryGetProperty("content_block", out var cb)) break;
                    if (JsonNode.Parse(cb.GetRawText()) is not JsonObject block) break;
                    blocks[ix.GetInt32()] = block;
                    if (TypeOf(block) == "tool_use") partialInput[ix.GetInt32()] = new StringBuilder();
                    break;
                }

                case "content_block_delta":
                {
                    if (!root.TryGetProperty("index", out var ix) || !root.TryGetProperty("delta", out var delta)) break;
                    if (!blocks.TryGetValue(ix.GetInt32(), out var block)) break;
                    var kind = delta.TryGetProperty("type", out var dt) ? dt.GetString() : "";
                    if (kind == "text_delta" && delta.TryGetProperty("text", out var text))
                    {
                        Append(block, "text", text.GetString());
                        if (!string.IsNullOrEmpty(text.GetString())) emit?.Invoke(text.GetString());
                    }
                    else if (kind == "thinking_delta" && delta.TryGetProperty("thinking", out var thinking))
                    {
                        Append(block, "thinking", thinking.GetString());
                        if (!string.IsNullOrEmpty(thinking.GetString())) think?.Invoke(thinking.GetString());
                    }
                    else if (kind == "signature_delta" && delta.TryGetProperty("signature", out var signature))
                        block["signature"] = signature.GetString();
                    else if (kind == "input_json_delta" && delta.TryGetProperty("partial_json", out var json) &&
                             partialInput.TryGetValue(ix.GetInt32(), out var sb))
                        sb.Append(json.GetString());
                    break;
                }

                case "message_delta":
                    if (root.TryGetProperty("delta", out var md) &&
                        md.TryGetProperty("stop_reason", out var sr) && sr.ValueKind == JsonValueKind.String)
                        stop = sr.GetString();
                    break;

                case "error":
                    throw new Exception(root.TryGetProperty("error", out var e) && e.TryGetProperty("message", out var em)
                        ? em.ToString() : root.ToString());
            }
        }

        public ModelTurn Finish()
        {
            var turn = new ModelTurn { StopReason = stop };
            var content = new JsonArray();
            foreach (var (index, block) in blocks)
            {
                var type = TypeOf(block);
                if (type == "text")
                {
                    var text = block["text"]?.GetValue<string>() ?? "";
                    if (text.Length == 0) continue;     // 空的文字块放回历史会被接口拒绝
                    turn.Text += text;
                }
                else if (type == "tool_use")
                {
                    var call = new ToolCall
                    {
                        Id = block["id"]?.GetValue<string>(),
                        Name = block["name"]?.GetValue<string>(),
                        RawArgs = partialInput.TryGetValue(index, out var sb) ? sb.ToString() : ""
                    };
                    ParseArgs(call);
                    block["input"] = call.Args != null ? call.Args.DeepClone() : new JsonObject();
                    turn.Calls.Add(call);
                }
                content.Add(block);
            }
            turn.Raw = new JsonObject { ["role"] = "assistant", ["content"] = content };
            return turn;
        }

        static string TypeOf(JsonObject block) =>
            block["type"] is JsonValue v && v.TryGetValue<string>(out var s) ? s : "";

        static void Append(JsonObject block, string key, string add)
        {
            var current = block[key] is JsonValue v && v.TryGetValue<string>(out var s) ? s : "";
            block[key] = current + add;
        }
    }

    // ───────────────────────── 工具 ─────────────────────────

    /// <summary>严格解析模型给的工具参数。必须是一个完整的 JSON 对象，否则记下原因、不执行。</summary>
    static void ParseArgs(ToolCall call)
    {
        var raw = string.IsNullOrWhiteSpace(call.RawArgs) ? "{}" : call.RawArgs;
        try
        {
            if (JsonNode.Parse(raw) is JsonObject obj) call.Args = obj;
            else call.ParseError = "参数不是一个 JSON 对象";
        }
        catch (JsonException ex)
        {
            call.ParseError = "参数不是合法的 JSON：" + ex.Message;
        }
    }

    static StringContent Json(JsonNode body) =>
        new(body.ToJsonString(), Encoding.UTF8, "application/json");

    static string ExtractError(string raw)
    {
        try
        {
            using var doc = JsonDocument.Parse(raw);
            if (doc.RootElement.TryGetProperty("error", out var e))
            {
                if (e.ValueKind == JsonValueKind.Object && e.TryGetProperty("message", out var m)) return m.ToString();
                return e.ToString();
            }
        }
        catch { }
        return raw;
    }

    static string Describe(int status) => status switch
    {
        400 => "请求参数有误",
        401 => "密钥不对或已失效（请到「设置」里检查这个 AI 的 API 密钥）",
        403 => "没有权限",
        404 => "地址或模型不存在",
        407 => "代理不接受这个用户名或密码（请检查“代理”一栏里的账号）",
        429 => "请求过于频繁或额度不足",
        >= 500 => "服务端出错",
        _ => ""
    };

    static string Shorten(string s)
    {
        s = (s ?? "").Trim();
        return s.Length > 400 ? s.Substring(0, 400) + "…" : s;
    }
}
