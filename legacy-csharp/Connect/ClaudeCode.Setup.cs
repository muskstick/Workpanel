using System.Diagnostics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Workpanel;

public static partial class ClaudeCode
{
    // ───────────────────────── 设置页用：检查与登录 ─────────────────────────

    /// <summary>不发任何消息、不花用量：只看程序在不在、是什么版本、登录了没有。</summary>
    public static async Task<(bool loggedIn, string summary)> TestAsync(AiProfile ai)
    {
        var exe = Locate(ai, refresh: true) ?? throw new InvalidOperationException(NotFound);

        var (_, version) = await Quick(ai, exe, "--version");
        if (ai.IsPlan) return await TestPlan(ai, exe, version);
        var (_, status) = await Quick(ai, exe, "auth", "status", "--json");

        var loggedIn = false;
        var who = "";
        try
        {
            if (JsonNode.Parse(status) is JsonObject info)
            {
                loggedIn = info["loggedIn"] is JsonValue v && v.TryGetValue<bool>(out var yes) && yes;
                var parts = new[] { Str(info["email"]), Str(info["subscriptionType"]), Str(info["orgName"]) }.Where(s => s.Length > 0);
                who = string.Join("，", parts);
                var method = Str(info["authMethod"]);
                if (who.Length == 0 && method.Length > 0 && method != "none") who = "登录方式：" + method;
            }
        }
        catch { }

        var sb = new StringBuilder();
        sb.AppendLine($"找到了 Claude Code {Clip(version, 60)}");
        sb.AppendLine($"位置：{exe}");
        sb.Append(loggedIn
            ? "已登录" + (who.Length > 0 ? $"（{who}）" : "") + "。接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。"
            : "还没有登录。点“登录 Claude 账号”，在弹出的窗口里按提示完成登录（会打开浏览器），然后再点一次“测试连接”。");
        return (loggedIn, sb.ToString());
    }

    /// <summary>
    /// 套餐模式的测试：账号登录那一套在这里不适用，所以真的让 Claude Code 向套餐接口问一句“你好”。
    /// 会消耗一点点套餐额度（和普通 AI 的“测试连接”一样），但能一次确认地址、密钥、模型三样都对。
    /// </summary>
    static async Task<(bool ok, string summary)> TestPlan(AiProfile ai, string exe, string version)
    {
        var host = PlanHost(ai);
        var head = $"找到了 Claude Code {Clip(version, 60)}\n位置：{exe}\n";
        var folder = Path.Combine(Path.GetFullPath(Store.Dir), "tmp", "cc-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(folder);
        try
        {
            // 和正式对话一样锁住：不给任何工具，不读用户自己的 Claude Code 设置（那里面可能写着别的地址）
            var args = new List<string>
            {
                "-p", "--output-format", "json", "--restricted", "--strict-mcp-config", "--tools", "", "--no-session-persistence"
            };
            if (!string.IsNullOrWhiteSpace(ai.Model)) { args.Add("--model"); args.Add(ai.Model.Trim()); }

            await Net.ReadyAsync(ai);
            using var process = Process.Start(Prepare(ai, exe, folder, args, piped: true));
            await process.StandardInput.WriteAsync("你好，请用一句话介绍你自己。");
            process.StandardInput.Close();
            var stdout = process.StandardOutput.ReadToEndAsync();
            var stderr = process.StandardError.ReadToEndAsync();
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(75));
            try
            {
                await process.WaitForExitAsync(timeout.Token);
            }
            catch (OperationCanceledException)
            {
                try { process.Kill(entireProcessTree: true); } catch { }
                return (false, head + $"一分多钟内没有连上 {host}。请检查套餐的接口地址和网络（需要代理的话，在“环境变量”里填 HTTPS_PROXY=…）。");
            }

            var output = (await stdout).Trim();
            var result = FindResult(output);
            if (result == null)
            {
                var error = (await stderr).Trim();
                return (false, head + Friendly(error.Length > 0 ? error : output.Length > 0 ? output : "Claude Code 没有给出结果就退出了。"));
            }

            var text = Str(result["result"]).Trim();
            if (Flag(result["is_error"]) || text.Length == 0)
            {
                var errors = (result["errors"] as JsonArray)?.Select(Str).Where(s => s.Length > 0).ToList() ?? new();
                var detail = text.Length > 0 ? text : errors.Count > 0 ? string.Join("；", errors) : "没有收到回复";
                return (false, head + $"通过 Claude Code 调用 {host} 没有成功：{Clip(detail, 500)}\n" + PlanAdvice(ai, detail));
            }

            var model = string.IsNullOrWhiteSpace(ai.Model) ? "" : $"，模型 {ai.Model.Trim()}";
            var via = Net.Describe(ai.Proxy);
            if (via.Length > 0) model += $"，{via}";
            return (true, head + $"连接成功：已通过 Claude Code 调用 {host}{model}。它的回复：\n{Clip(text, 400)}\n" +
                          "接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。");
        }
        finally
        {
            try { Directory.Delete(folder, true); } catch { }
        }
    }

    /// <summary>从“单个结果”格式的输出里找出结果那一条（不同版本可能是一个对象，也可能是一组消息）。</summary>
    static JsonObject FindResult(string output)
    {
        static bool IsResult(JsonNode n) => n is JsonObject o && Str(o["type"]) == "result";
        try
        {
            var node = JsonNode.Parse(output);
            if (IsResult(node)) return (JsonObject)node;
            if (node is JsonArray array) return array.LastOrDefault(IsResult) as JsonObject;
        }
        catch { }
        foreach (var line in output.Split('\n').Reverse())
        {
            try { if (JsonNode.Parse(line.Trim()) is { } n && IsResult(n)) return (JsonObject)n; }
            catch { }
        }
        return null;
    }

    /// <summary>套餐接口报错时，按报错内容给一句该怎么办。</summary>
    static string PlanAdvice(AiProfile ai, string detail)
    {
        var d = detail.ToLowerInvariant();
        if (d.Contains("401") || d.Contains("403") || d.Contains("invalid") && d.Contains("key") || d.Contains("unauthorized") ||
            d.Contains("authenticat") || d.Contains("not logged in") || d.Contains("/login"))
            return "多半是密钥不对：套餐有专用的密钥，和同一家按量计费的密钥不通用；国内版和国际版的密钥也不通用。" +
                   AiPresets.WrongRegionHint(ai.BaseUrl, plan: true).Trim();
        if (d.Contains("404") || d.Contains("model"))
            return "多半是模型名称不对，或者你的套餐档位用不了这个模型。可以点“获取最新模型”看看有哪些，或照服务商的文档填。";
        if (d.Contains("429") || d.Contains("quota") || d.Contains("limit"))
            return "多半是套餐额度用完了，或请求太频繁，过一会儿再试。";
        return "请对照服务商文档里“在 Claude Code 中使用”那一页，检查接口地址、密钥和模型名称。";
    }

    /// <summary>
    /// 打开 Claude Code 自己的登录窗口。整个登录在它和浏览器之间完成，工作台看不到账号和密码。
    /// </summary>
    public static async Task LoginAsync(AiProfile ai)
    {
        if (ai.IsPlan) throw new InvalidOperationException("套餐方式不需要登录 Claude 账号，填好套餐的接口地址和密钥就可以了。");
        var exe = Locate(ai, refresh: true) ?? throw new InvalidOperationException(NotFound);
        await Net.ReadyAsync(ai);       // 登录也要联网：这个 AI 设了代理的话一并带上
        using var process = Process.Start(Prepare(ai, exe, null, new[] { "auth", "login" }, piped: false));
    }
}
