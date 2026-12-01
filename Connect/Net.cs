using System.Net;
using System.Net.Sockets;
using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>
/// 每个 AI 可以单独设一个代理，只影响这一个 AI。“代理”一栏可以填：
///  - 留空：跟随系统的代理设置（和以前一样）；
///  - 一个固定的代理。代理服务商给的几种写法都认：
///        主机:端口            主机:端口:用户名:密码      用户名:密码:主机:端口
///        用户名:密码@主机:端口                           主机:端口@用户名:密码
///    前面可以带 http:// 、socks5:// 之类的协议，不带就当成 HTTP 代理；
///  - 代理 API（提取链接）：http 开头、带路径或参数的地址。需要代理时访问它取一个来用；
///    取到的代理能用就一直用，连不上了再取新的（每取一次通常都要消耗服务商那边的次数）；
///  - direct：这个 AI 不走任何代理，连系统代理也不走。
///
/// 普通 AI 的请求是工作台自己发的，在这里按代理挑一个对应的连接；
/// 外部程序（Claude Code、DSH）自己联网，所以把代理通过标准的环境变量交给它们。
/// 这一栏里可能有用户名、密码或提取链接里的密钥，所以保存时和 API 密钥一样加密（AiProfile.ProxyProtected）。
/// </summary>
public static class Net
{
    public enum ProxyKind { System, Direct, Custom, Api, Invalid }

    static readonly string[] Schemes = { "http", "https", "socks4", "socks4a", "socks5", "socks5h" };

    static readonly string[] ProxyVariables = { "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY" };

    // ───────────────────────── 看懂用户填的东西 ─────────────────────────

    /// <summary>
    /// 看懂“代理”一栏。Custom：uri 是整理好的代理地址（带用户名密码）；Api：uri 是提取链接。
    /// </summary>
    public static ProxyKind Parse(string text, out Uri uri)
    {
        uri = null;
        var t = (text ?? "").Trim();
        if (t.Length == 0) return ProxyKind.System;
        if (t.Equals("direct", StringComparison.OrdinalIgnoreCase) || t is "直连" or "不用代理" or "不走代理") return ProxyKind.Direct;

        // 提取链接：是个网址，而且带路径或参数（代理本身的地址不会带这些）
        if ((t.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || t.StartsWith("https://", StringComparison.OrdinalIgnoreCase)) &&
            Uri.TryCreate(t, UriKind.Absolute, out var link) && link.UserInfo.Length == 0 &&
            (link.AbsolutePath.Trim('/').Length > 0 || link.Query.Length > 1))
        {
            uri = link;
            return ProxyKind.Api;
        }

        uri = Fixed(t);
        return uri != null ? ProxyKind.Custom : ProxyKind.Invalid;
    }

    static bool IsPort(string s) => int.TryParse(s, out var n) && n is > 0 and <= 65535 && s.All(char.IsDigit);

    static bool IsHost(string s) =>
        s.Length > 0 && Regex.IsMatch(s, @"^[A-Za-z0-9.\-]+$") && (s.Contains('.') || s.Equals("localhost", StringComparison.OrdinalIgnoreCase));

    static bool IsHostPort(string s, out string host, out string port)
    {
        var at = s.LastIndexOf(':');
        host = at > 0 ? s.Substring(0, at) : "";
        port = at > 0 ? s.Substring(at + 1) : "";
        return IsHost(host) && IsPort(port);
    }

    /// <summary>一个固定代理的各种写法 → 统一的地址。看不懂返回 null。</summary>
    static Uri Fixed(string text)
    {
        var scheme = "http";
        var rest = text.Trim();
        var m = Regex.Match(rest, @"^([A-Za-z][A-Za-z0-9+.\-]*)://(.*)$");
        if (m.Success)
        {
            scheme = m.Groups[1].Value.ToLowerInvariant();
            rest = m.Groups[2].Value;
            if (!Schemes.Contains(scheme)) return null;
        }
        rest = rest.TrimEnd('/');
        if (rest.Length == 0 || rest.Any(char.IsWhiteSpace)) return null;

        string host, port, user = "", pass = "";
        if (rest.Contains('@'))
        {
            // 用户名:密码@主机:端口（密码里可能有 @，所以从最后一个 @ 切）；或者 主机:端口@用户名:密码
            var last = rest.LastIndexOf('@');
            var first = rest.IndexOf('@');
            string credentials;
            if (IsHostPort(rest.Substring(last + 1), out host, out port)) credentials = rest.Substring(0, last);
            else if (IsHostPort(rest.Substring(0, first), out host, out port)) credentials = rest.Substring(first + 1);
            else return null;
            var colon = credentials.IndexOf(':');
            user = colon < 0 ? credentials : credentials.Substring(0, colon);
            pass = colon < 0 ? "" : credentials.Substring(colon + 1);
        }
        else
        {
            var parts = rest.Split(':');
            if (parts.Length == 2 && IsHost(parts[0]) && IsPort(parts[1]))
            {
                host = parts[0];
                port = parts[1];
            }
            else if (parts.Length >= 3 && IsHost(parts[0]) && IsPort(parts[1]))
            {
                // 主机:端口:用户名:密码（密码里有冒号也没关系，后面的都算密码）
                host = parts[0];
                port = parts[1];
                user = parts[2];
                pass = string.Join(":", parts.Skip(3));
            }
            else if (parts.Length >= 4 && IsHost(parts[^2]) && IsPort(parts[^1]))
            {
                // 用户名:密码:主机:端口
                host = parts[^2];
                port = parts[^1];
                user = parts[0];
                pass = string.Join(":", parts.Skip(1).Take(parts.Length - 3));
            }
            else return null;
        }

        try
        {
            var builder = new UriBuilder(scheme, host, int.Parse(port));
            if (user.Length > 0)
            {
                builder.UserName = Uri.EscapeDataString(user);
                builder.Password = Uri.EscapeDataString(pass);
            }
            return builder.Uri;
        }
        catch { return null; }
    }

    public static bool IsSocks(Uri uri) => uri.Scheme.StartsWith("socks", StringComparison.OrdinalIgnoreCase);

    /// <summary>交给外部程序、或者显示给人看时用的写法：协议://用户名:密码@主机:端口。</summary>
    static string Address(Uri proxy) =>
        proxy.GetComponents(UriComponents.SchemeAndServer | UriComponents.UserInfo, UriFormat.UriEscaped);

    public const string InvalidText =
        "“代理”一栏里填的内容看不懂。可以填 主机:端口，或带账号的四种写法之一（比如 主机:端口:用户名:密码），或者代理 API 的提取链接；不想用代理就清空。";

    public const string NoSocksForClaudeCode =
        "Claude Code 不支持 SOCKS 代理。请改填 HTTP 代理（多数代理软件同时提供一个 HTTP 端口或“混合端口”；代理服务商一般也能选 HTTP 协议）。";

    /// <summary>这个 AI 的代理设置有没有问题；没问题返回空字符串。</summary>
    public static string Problem(AiProfile ai)
    {
        var kind = Parse(ai.Proxy, out var uri);
        return kind == ProxyKind.Invalid ? InvalidText
            : kind == ProxyKind.Custom && ai.IsClaudeCode && IsSocks(uri) ? NoSocksForClaudeCode
            : "";
    }

    /// <summary>给界面和报错用的一句话：走的是哪个代理（不带用户名密码）。没单独设置时返回空字符串。</summary>
    public static string Describe(string proxy)
    {
        switch (Parse(proxy, out var uri))
        {
            case ProxyKind.Custom: return $"经代理 {uri.Host}:{uri.Port}";
            case ProxyKind.Direct: return "不走代理";
            case ProxyKind.Api:
                var now = Current(uri);
                return now != null ? $"经代理 API 取到的代理 {now.Host}:{now.Port}" : "经代理 API 取到的代理";
            default: return "";
        }
    }

    // ───────────────────────── 代理 API（提取链接） ─────────────────────────

    static readonly Dictionary<string, Uri> current = new();        // 提取链接 → 眼下在用的那个代理

    static Uri Current(Uri api)
    {
        lock (current) return current.TryGetValue(api.AbsoluteUri, out var proxy) ? proxy : null;
    }

    /// <summary>
    /// 提取链接眼下对应的代理。已经取过、还没发现它失效，就接着用；否则访问链接取一个新的。
    /// fresh = true：现有的那个已经连不上了，必须取新的。
    /// </summary>
    static async Task<Uri> Extract(Uri api, bool fresh, CancellationToken ct)
    {
        var have = Current(api);
        if (have != null && !fresh) return have;

        string body;
        int status;
        using (var limit = CancellationTokenSource.CreateLinkedTokenSource(ct))
        {
            limit.CancelAfter(TimeSpan.FromSeconds(20));
            try
            {
                // 访问提取链接本身不经过它取出来的代理（服务商一般按来访的 IP 认人）
                using var resp = await SystemClient.GetAsync(api, limit.Token);
                status = (int)resp.StatusCode;
                body = await resp.Content.ReadAsStringAsync(limit.Token);
            }
            catch (HttpRequestException ex)
            {
                throw new InvalidOperationException($"访问代理 API（{api.Host}）没有成功：{ex.Message}");
            }
            catch (OperationCanceledException) when (!ct.IsCancellationRequested)
            {
                throw new InvalidOperationException($"代理 API（{api.Host}）20 秒内没有回应。");
            }
        }

        var proxy = FromAnswer(body);
        if (proxy == null)
        {
            // 没给出代理时，服务商的原话最有用（比如 IP 不在白名单、余额不足）
            var said = Regex.Replace(body ?? "", @"\s+", " ").Trim();
            if (said.Length > 200) said = said.Substring(0, 200) + "…";
            throw new InvalidOperationException(
                $"代理 API 没有给出代理（HTTP {status}）。它的回答是：{(said.Length > 0 ? said : "（空）")}");
        }
        lock (current) current[api.AbsoluteUri] = proxy;
        return proxy;
    }

    /// <summary>
    /// 从提取链接的回答里找出第一个代理。文本格式一行一个，写法和手填的那几种一样；
    /// 也认常见的 JSON（字段名 ip / host / port / username / password）。
    /// </summary>
    internal static Uri FromAnswer(string body)
    {
        if (string.IsNullOrWhiteSpace(body)) return null;
        // 有的服务把换行符按字面写成 \r\n 两个字符拼在结果里
        var text = body.Replace("\\r", "\n").Replace("\\n", "\n");

        if (!text.TrimStart().StartsWith("{") && !text.TrimStart().StartsWith("["))
            foreach (var line in text.Split(new[] { '\n', '\r', ',', ';', ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries))
            {
                var proxy = Fixed(line.Trim().Trim('"', '\''));
                if (proxy != null) return proxy;
            }

        string Field(params string[] names)
        {
            foreach (var name in names)
            {
                var m = Regex.Match(text, "\"" + name + "\"\\s*:\\s*\"?([^\",}\\s]+)", RegexOptions.IgnoreCase);
                if (m.Success) return m.Groups[1].Value;
            }
            return "";
        }
        var host = Field("ip", "host", "server", "proxy_ip");
        var port = Field("port", "proxy_port");
        if (host.Length == 0 || port.Length == 0) return null;
        string user = Field("username", "user", "account"), pass = Field("password", "pass", "pwd");
        return Fixed(user.Length > 0 ? $"{host}:{port}:{user}:{pass}" : $"{host}:{port}");
    }

    /// <summary>一个代理还连不连得上（只是试着连一下它的端口，不发请求，不花流量）。</summary>
    static async Task<bool> Alive(Uri proxy, CancellationToken ct)
    {
        try
        {
            using var limit = CancellationTokenSource.CreateLinkedTokenSource(ct);
            limit.CancelAfter(TimeSpan.FromSeconds(4));
            using var tcp = new TcpClient();
            await tcp.ConnectAsync(proxy.Host, proxy.Port, limit.Token);
            return true;
        }
        catch { return false; }
    }

    // ───────────────────────── 工作台自己发的请求 ─────────────────────────

    static readonly HttpClient SystemClient = new() { Timeout = Timeout.InfiniteTimeSpan };
    static readonly Dictionary<string, HttpClient> clients = new();

    /// <summary>经过某个代理（或者明确不经过任何代理）的连接。同一个代理共用一个，免得每次重新握手。</summary>
    static HttpClient Through(Uri proxy)
    {
        var key = proxy == null ? "direct" : proxy.AbsoluteUri;
        lock (clients)
        {
            if (clients.TryGetValue(key, out var existing)) return existing;
            var handler = new SocketsHttpHandler { UseProxy = proxy != null };
            if (proxy != null) handler.Proxy = Build(proxy);
            return clients[key] = new HttpClient(handler) { Timeout = Timeout.InfiniteTimeSpan };
        }
    }

    static IWebProxy Build(Uri uri)
    {
        // socks5h（“由代理解析域名”）在这里和 socks5 是一回事
        var scheme = uri.Scheme.Equals("socks5h", StringComparison.OrdinalIgnoreCase) ? "socks5" : uri.Scheme;
        var proxy = new WebProxy(new UriBuilder(scheme, uri.Host, uri.Port).Uri);
        if (uri.UserInfo.Length > 0)
        {
            var parts = uri.UserInfo.Split(':', 2);
            proxy.Credentials = new NetworkCredential(Uri.UnescapeDataString(parts[0]),
                parts.Length > 1 ? Uri.UnescapeDataString(parts[1]) : "");
        }
        return proxy;
    }

    /// <summary>
    /// 按这个 AI 的代理设置拿一个用来发请求的连接（都不设超时，由调用的地方用取消令牌控制）。
    /// 设的是提取链接时，可能要先去取一个代理。
    /// </summary>
    public static async Task<HttpClient> ClientAsync(string proxy, CancellationToken ct)
    {
        switch (Parse(proxy, out var uri))
        {
            case ProxyKind.System: return SystemClient;
            case ProxyKind.Direct: return Through(null);
            case ProxyKind.Custom: return Through(uri);
            case ProxyKind.Api: return Through(await Extract(uri, false, ct));
            default: throw new InvalidOperationException(InvalidText);
        }
    }

    /// <summary>
    /// 按代理设置发一个请求。请求要能重新造一遍：用的是提取链接、而取来的代理已经失效时，
    /// 会换一个新代理再发一次。
    /// </summary>
    public static async Task<HttpResponseMessage> SendAsync(string proxy, Func<HttpRequestMessage> build,
        HttpCompletionOption option, CancellationToken ct)
    {
        var http = await ClientAsync(proxy, ct);
        try
        {
            using var req = build();
            return await http.SendAsync(req, option, ct);
        }
        catch (HttpRequestException) when (Parse(proxy, out _) == ProxyKind.Api)
        {
            Parse(proxy, out var api);
            http = Through(await Extract(api, true, ct));
            using var again = build();
            return await http.SendAsync(again, option, ct);
        }
    }

    /// <summary>连不上时，如果这个 AI 设了代理，把“问题多半出在代理上”说出来。</summary>
    public static string ExplainFailure(string proxy, HttpRequestException ex)
    {
        var kind = Parse(proxy, out var uri);
        if (kind == ProxyKind.Api) uri = Current(uri);
        if (kind is not (ProxyKind.Custom or ProxyKind.Api) || uri == null) return ex.Message;
        return $"通过代理 {uri.Host}:{uri.Port} 没有连上（{ex.Message}）。请确认代理开着、地址和账号没填错；" +
               "不想让这个 AI 走代理，就把“代理”一栏清空。";
    }

    // ───────────────────────── 交给外部程序 ─────────────────────────

    /// <summary>
    /// 启动外部程序之前调用：用的是提取链接时，先确认手上的代理还连得上，连不上就取一个新的。
    /// （外部程序自己联网，工作台没法在它连不上的时候替它换代理，所以在启动前把这件事做好。）
    /// </summary>
    public static async Task ReadyAsync(AiProfile ai, CancellationToken ct = default)
    {
        if (Parse(ai.Proxy, out var api) != ProxyKind.Api) return;
        var have = Current(api);
        if (have != null && await Alive(have, ct)) return;
        await Extract(api, have != null, ct);
    }

    /// <summary>
    /// 把这个 AI 的代理设置交给由工作台启动的外部程序。它们认标准的环境变量
    /// HTTPS_PROXY / HTTP_PROXY（Windows 上环境变量名不分大小写，小写的写法是同一个变量）。
    /// 没单独设置时什么都不动，外部程序沿用用户系统里已有的设置。
    /// </summary>
    public static void ApplyProxyEnv(AiProfile ai, IDictionary<string, string> env)
    {
        var problem = Problem(ai);
        if (problem.Length > 0) throw new InvalidOperationException($"「{ai.Name}」：{problem}");

        var kind = Parse(ai.Proxy, out var uri);
        if (kind == ProxyKind.Direct)
        {
            foreach (var name in ProxyVariables) env.Remove(name);
            return;
        }
        if (kind == ProxyKind.Api)
        {
            // 正常情况下 ReadyAsync 已经取好了；万一没有，在这里补取（放到别的线程上等，不卡住界面线程的消息）
            uri = Current(uri) ?? Task.Run(() => Extract(uri, false, CancellationToken.None)).GetAwaiter().GetResult();
            if (ai.IsClaudeCode && IsSocks(uri)) throw new InvalidOperationException($"「{ai.Name}」：{NoSocksForClaudeCode}");
        }
        if (kind is not (ProxyKind.Custom or ProxyKind.Api)) return;

        var value = Address(uri);
        env["HTTPS_PROXY"] = value;
        env["HTTP_PROXY"] = value;
        if (IsSocks(uri)) env["ALL_PROXY"] = value;
        else env.Remove("ALL_PROXY");
    }
}
