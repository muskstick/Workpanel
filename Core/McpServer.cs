using System.Collections.ObjectModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

// ───────────────────────── MCP 服务（给 AI 提供额外工具的外部程序或网址） ─────────────────────────

/// <summary>MCP 服务提供的一个工具。</summary>
public class McpToolInfo
{
    public string Name { get; init; }
    public string Title { get; init; }
    public string Description { get; init; }
    public JsonObject Schema { get; init; }
    /// <summary>交给模型时用的名字（加了服务前缀，避免不同服务的工具重名）。</summary>
    public string ExposedName { get; set; }
    /// <summary>新版协议要求：这些参数的值要同时放进 HTTP 请求头。</summary>
    public List<(string[] Path, string Header)> ParamHeaders { get; } = new();

    public string Display => string.IsNullOrWhiteSpace(Title) || Title == Name ? Name : $"{Title}（{Name}）";
}

public enum McpState { Idle, Connecting, Connected, Failed }

public class McpServer : Observable
{
    string name = "新的 MCP 服务", transport = "stdio", command = "", workDir = "", url = "", env = "", headers = "", status = "还没有连接";
    List<string> args = new();
    bool enabled = true, autoApprove;
    McpState state;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value); }
    /// <summary>"stdio"（在本机启动一个程序）或 "http"（连接一个网址）。</summary>
    public string Transport { get => transport; set { Set(ref transport, value); Raise(nameof(Summary)); } }

    // 本机程序
    public string Command { get => command; set { Set(ref command, value ?? ""); Raise(nameof(Summary)); } }
    public List<string> Args { get => args; set { args = value ?? new(); Raise(nameof(ArgsText)); Raise(nameof(Summary)); } }
    public string WorkDir { get => workDir; set => Set(ref workDir, value ?? ""); }
    // 网址
    public string Url { get => url; set { Set(ref url, value ?? ""); Raise(nameof(Summary)); } }

    public bool Enabled { get => enabled; set => Set(ref enabled, value); }
    /// <summary>true = 调用它的工具前不询问用户。默认 false：每次都问。</summary>
    public bool AutoApprove { get => autoApprove; set => Set(ref autoApprove, value); }

    // 环境变量和请求头里常常有令牌，所以和 API 密钥一样加密保存。
    [JsonIgnore] public string Env { get => env; set => Set(ref env, value ?? ""); }
    [JsonIgnore] public string Headers { get => headers; set => Set(ref headers, value ?? ""); }
    public string EnvProtected { get => Secret.Protect(env); set => env = Secret.Unprotect(value); }
    public string HeadersProtected { get => Secret.Protect(headers); set => headers = Secret.Unprotect(value); }

    /// <summary>界面上参数是一行一个。</summary>
    [JsonIgnore]
    public string ArgsText
    {
        get => string.Join("\n", args);
        set
        {
            args = (value ?? "").Replace("\r", "").Split('\n').Select(l => l.Trim()).Where(l => l.Length > 0).ToList();
            Raise(nameof(ArgsText));
            Raise(nameof(Summary));
        }
    }

    [JsonIgnore] public string Summary => transport == "http" ? url : (command + " " + string.Join(" ", args)).Trim();

    // 以下是运行时状态，不保存
    [JsonIgnore] public McpState State { get => state; set => Set(ref state, value); }
    [JsonIgnore] public string Status { get => status; set => Set(ref status, value ?? ""); }
    [JsonIgnore] public ObservableCollection<McpToolInfo> Tools { get; } = new();
    /// <summary>服务自己提供的“怎么用我”的说明（给 AI 看的）。</summary>
    [JsonIgnore] public string Instructions { get; set; } = "";
}
