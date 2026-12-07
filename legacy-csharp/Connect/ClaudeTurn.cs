using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

/// <summary>一轮对话进行中的状态：把 Claude Code 吐出来的消息变成界面上的气泡和进展行，并回答它的许可请求。</summary>
sealed partial class ClaudeTurn
{
    readonly Agent agent;
    readonly RunContext ctx;
    readonly string cwd;
    readonly Dictionary<string, McpServer> mcp;
    readonly Dictionary<string, ChatMessage> lines = new();     // 每个操作在界面上的那一行
    readonly HashSet<string> settled = new();                   // 已经写过结果的操作
    readonly Dictionary<string, (string tool, JsonObject input)> relayed = new();   // 走工作台自带通道的操作（服务器工具）
    readonly ToolRelay.Session relay;
    readonly CancellationToken gone;     // 这一轮不再要结果了（结束、被停止、Claude Code 退出）：确认框自己关掉
    ChatMessage reply, retryLine;
    bool streamed, streamedThinking;
    Task answering = Task.CompletedTask;    // 正在回答的许可请求（一个一个来）
    readonly Dictionary<string, CancellationTokenSource> asking = new();    // 还没答的许可请求：它撤回时用来作废
    string version = "";                    // 它启动时报告的版本号（旧版本不报告）

    public string LastText { get; private set; } = "";
    public bool AuthFailed { get; private set; }
    /// <summary>
    /// 用户“打断并发送”，这一段已经请它停下了：这时没做完的操作标成“被打断”，不算失败。
    /// （它对被打断的操作只回一句“用户不想继续”，和别的拒绝分不出来，所以靠这个判断；单纯点“停止”不算，照旧。）
    /// </summary>
    public bool Cutting { get; set; }

    /// <summary>
    /// 一段结束了，后面还有一段（用户插了话，它接着处理）：接下来的回答另起一个气泡，上一段的报错不再算数。
    /// cut：这一段是用户打断停下的，还没有结果的操作标成“被打断”。
    /// </summary>
    public void NextSegment(bool cut)
    {
        reply = retryLine = null;
        streamed = streamedThinking = false;
        ErrorKind = ErrorText = "";
        if (!cut) return;
        foreach (var (id, line) in lines)
            if (settled.Add(id)) line.Content += "  →  被打断";
    }
    public string ErrorKind { get; private set; } = "";
    public string ErrorText { get; private set; } = "";

    readonly string service;        // 模型是谁家的：用 Claude 账号时是“Claude”，套餐模式下是套餐接口的主机名

    public ClaudeTurn(Agent agent, RunContext ctx, string cwd, Dictionary<string, McpServer> mcp, string service = "Claude",
        ToolRelay.Session relay = null, CancellationToken gone = default)
    {
        this.agent = agent;
        this.ctx = ctx;
        this.cwd = cwd;
        this.mcp = mcp;
        this.service = service;
        this.relay = relay;
        this.gone = gone;
    }

    static string Str(JsonNode n) => ClaudeCode.Str(n);

    /// <summary>
    /// 处理一条消息；收到最终结果时把它返回，其余情况返回 null。
    /// 不等任何东西（写回复、确认框都不在这里等）：调用它的是读消息的循环，它停下来就会和 Claude Code 互相卡住。
    /// </summary>
    public JsonObject Handle(JsonObject m, Func<JsonObject, Task> send)
    {
        var nested = m["parent_tool_use_id"] is JsonValue;     // 它派出去的子任务的消息，不单独显示
        switch (Str(m["type"]))
        {
            case "result":
                return m;

            case "stream_event":
                if (!nested && m["event"] is JsonObject ev && Str(ev["type"]) == "content_block_delta" &&
                    ev["delta"] is JsonObject delta)
                {
                    if (Str(delta["type"]) == "text_delta")
                    {
                        Append(Str(delta["text"]));
                        streamed = true;
                    }
                    else if (Str(delta["type"]) == "thinking_delta")
                    {
                        // 模型的思考过程，一段一段到的：显示在这条回答上方（用户关掉了显示时不收集）
                        Think(Str(delta["thinking"]));
                        streamedThinking = true;
                    }
                }
                break;

            case "assistant":
                if (!nested) OnAssistant(m);
                break;

            case "user":
                if (!nested) OnToolResults(m);
                break;

            case "system":
                OnSystem(m);
                break;

            case "control_request":
                // 每个请求一个“作废”开关：这一轮结束了、或者它自己撤回了这个请求，开着的确认框就自己关掉
                var withdrawn = CancellationTokenSource.CreateLinkedTokenSource(gone);
                asking[Str(m["request_id"])] = withdrawn;
                answering = AnswerLater(answering, m, send, withdrawn);     // 不等：读消息的这头要接着读
                break;

            case "control_cancel_request":
                // 它不要这个请求的答复了（被打断、重试时丢掉了那次调用之类）
                if (asking.TryGetValue(Str(m["request_id"]), out var cancelled))
                    try { cancelled.Cancel(); } catch (ObjectDisposedException) { }
                break;
        }
        return null;
    }

    /// <summary>
    /// 回答它的许可请求，但不在读消息的这条路上答：答的时候要弹确认框、要把回复写过去，这期间还得接着读它的输出。
    /// 否则它的输出没人读、塞满了管道，它就停下来，也不再收工作台写过去的回复，两边互相等着谁也动不了
    /// （实测：一份长报告写文件时，工作台就这样和它卡死了五十分钟，直到用户点停止）。
    /// 一次只答一个（确认框不叠着弹、“本轮都允许”照样对后面的请求生效）；回复按请求编号对应，先后不要紧。
    /// </summary>
    async Task AnswerLater(Task before, JsonObject m, Func<JsonObject, Task> send, CancellationTokenSource withdrawn)
    {
        try { await before; } catch { }
        await Task.Yield();         // 先让读消息的那头回去接着读，确认框不压在它上面
        try { await OnControl(m, send, withdrawn.Token); }
        catch (Exception) when (withdrawn.IsCancellationRequested) { }      // 这一轮已经结束或请求作废了：回复送不进去是正常的
        catch (Exception ex)
        {
            ClaudeCode.Note(agent, "（工作台没能回答 Claude Code 的许可请求：" + ClaudeCode.Clip(ex.Message, 200) + "）");
        }
        finally
        {
            asking.Remove(Str(m["request_id"]));
            withdrawn.Dispose();
        }
    }

    void Append(string text)
    {
        if (text.Length == 0) return;
        if (reply == null)
        {
            reply = new ChatMessage { Role = "assistant", AiName = agent.Name, Content = "" };
            agent.Messages.Add(reply);
        }
        reply.Content += text;
        reply.ThinkingOpen = false;         // 开始回答了，思考过程收起来
    }

    /// <summary>收到一段思考内容：放在接下来那条回答的气泡里。用户没开“显示思考过程”时不建气泡、不收集。</summary>
    void Think(string text)
    {
        if (text.Length == 0 || !Store.Config.ShowThinking) return;
        if (reply == null)
        {
            reply = new ChatMessage { Role = "assistant", AiName = agent.Name, Content = "" };
            agent.Messages.Add(reply);
        }
        reply.AddThinking(text);
    }

    void OnAssistant(JsonObject m)
    {
        var blocks = (m["message"]?["content"] as JsonArray)?.OfType<JsonObject>().ToList() ?? new();

        // 出错时它会用一条“假的回复”来报错（比如没登录）。不当成回答显示，留给调用方统一报错。
        var error = Str(m["error"]);
        if (error.Length > 0)
        {
            ErrorKind = error;
            ErrorText = string.Join("\n", blocks.Where(b => Str(b["type"]) == "text").Select(b => Str(b["text"])));
            if (error == "authentication_failed") AuthFailed = true;
            return;
        }

        foreach (var block in blocks)
        {
            switch (Str(block["type"]))
            {
                case "thinking":
                    // 思考过程的完整一块。前面已经一段一段收到过就不重复；没收到过（没开逐字输出的版本）就整块补上。
                    // 不结束当前气泡：紧跟着的回答要和它放在一起。
                    if (!streamedThinking) Think(Str(block["thinking"]));
                    streamedThinking = false;
                    break;

                case "text":
                    var text = Str(block["text"]);
                    if (!streamed) Append(text);        // 没收到逐字的输出时，整段补上
                    if (text.Trim().Length > 0) LastText = text;
                    reply = null;
                    streamed = false;
                    break;

                case "tool_use":
                    var name = Str(block["name"]);
                    var input = block["input"] as JsonObject ?? new JsonObject();
                    var what = Describe(name, input);
                    var line = new ChatMessage { Role = "tool", AiName = agent.Name, Content = "🔧 " + what };
                    agent.Messages.Add(line);
                    lines[Str(block["id"])] = line;
                    if (name.StartsWith(ToolRelay.ToolPrefix)) relayed[Str(block["id"])] = (name.Substring(ToolRelay.ToolPrefix.Length), input);
                    reply = null;
                    streamed = false;
                    break;
            }
        }
    }

    void OnToolResults(JsonObject m)
    {
        if (m["message"]?["content"] is not JsonArray blocks) return;
        foreach (var block in blocks.OfType<JsonObject>())
        {
            if (Str(block["type"]) != "tool_result") continue;
            var id = Str(block["tool_use_id"]);
            if (!lines.TryGetValue(id, out var line) || !settled.Add(id)) continue;

            // 工作台自己执行的操作（服务器工具）：结果是什么工作台最清楚，直接写上；记录在执行时已经记过
            if (relayed.TryGetValue(id, out var own) && relay?.Take(own.tool, own.input) is { } done)
            {
                var cut = done.failed && Cutting;
                line.Content += "  →  " + (cut ? "被打断" : done.brief);
                line.IsError = done.failed && !cut;
                continue;
            }

            if (!ClaudeCode.Flag(block["is_error"]))
            {
                line.Content += "  →  完成";
                Store.Audit(agent, "Claude Code：" + line.Content.Substring(2).Trim(), "完成");
                continue;
            }
            var detail = block["content"] is JsonArray parts
                ? string.Join(" ", parts.OfType<JsonObject>().Select(p => Str(p["text"])))
                : Str(block["content"]);
            // 用户“打断”时它正做着的操作：是用户叫停的，不是失败
            if (Cutting)
            {
                line.Content += "  →  被打断";
                Store.Audit(agent, "Claude Code：" + line.Content.Substring(2).Trim(), "被打断");
                continue;
            }
            var why = detail.Contains("denied by your permission settings") ? "已拒绝（密钥类文件或工作台自己的文件，不允许读写）"
                : detail.Contains("--restricted") ? "已拒绝（在工作目录之外）"
                : "没有成功";
            line.Content += "  →  " + why;
            line.IsError = true;
            Store.Audit(agent, "Claude Code：" + line.Content.Substring(2).Trim(), "失败/拒绝");
        }
    }

    void OnSystem(JsonObject m)
    {
        switch (Str(m["subtype"]))
        {
            case "init":
                version = Str(m["claude_code_version"]);
                break;

            case "permission_denied":
                // 它自己按启动参数里的规则拒绝的（没有来问工作台）
                var id = Str(m["tool_use_id"]);
                if (lines.TryGetValue(id, out var line) && settled.Add(id))
                {
                    var reason = Str(m["decision_reason"]) + " " + Str(m["message"]);
                    line.Content += reason.Contains("--restricted") ? "  →  已拒绝（在工作目录之外）" : "  →  已拒绝（权限规则不允许）";
                    line.IsError = true;
                    Store.Audit(agent, "Claude Code：" + line.Content.Substring(2).Trim(), "拒绝");
                }
                break;

            case "api_retry":
                var attempt = m["attempt"]?.ToString() ?? "";
                var text = $"（{service} 的服务暂时没有回应，正在重试，第 {attempt} 次…）";
                if (retryLine == null)
                {
                    retryLine = new ChatMessage { Role = "tool", AiName = agent.Name, Content = text };
                    agent.Messages.Add(retryLine);
                }
                else retryLine.Content = text;
                break;
        }
    }
}
