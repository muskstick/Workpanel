using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

// ───────────────────────── 服务器（SSH） ─────────────────────────

/// <summary>一个 AI 主体对某台服务器能做什么。级别越往后权限越大；没有分配就是完全不能碰。</summary>
public enum ServerAccess
{
    None,           // 没有分配这台服务器
    ReadOnly,       // 只能看：用量、目录、文件内容
    Edit,           // 还能改文件：每次修改都要用户点“允许”，改之前自动把原文件备份到本机
    EditAndRun      // 还能请求运行命令：每一条都要用户确认
}

/// <summary>把一台服务器分配给一个主体，以及给到什么权限。</summary>
public class ServerGrant
{
    public string ServerId { get; set; } = "";
    public ServerAccess Access { get; set; } = ServerAccess.ReadOnly;

    /// <summary>
    /// 完全放开：改文件、运行命令都直接执行，不再弹确认框（改文件前仍会备份）。只在 Access 是 EditAndRun 时才算数，只能由用户在「AI 团队」里打开。
    /// 单独存成一项，而不是给 Access 加一档：旧版本的工作台读到不认识的档位会读坏整份设置；读到不认识的这一项只会忽略它，照旧每次都问。
    /// </summary>
    public bool NoConfirm { get; set; }
}

/// <summary>
/// 一台用 SSH 连接的 Linux 服务器。密码和密钥口令落盘时加密；服务器的身份指纹在第一次连接、
/// 用户确认后记下来，以后对不上就拒绝连接（防止连到冒充的机器上）。
/// </summary>
public class ServerProfile : Observable
{
    string name = "新的服务器", host = "", user = "root", auth = "password", password = "", keyPath = "", keyPassphrase = "";
    string hostKey = "", startDir = "/", status = "";
    int port = 22;
    bool connected;

    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string Name { get => name; set => Set(ref name, value); }
    public string Host { get => host; set { Set(ref host, value ?? ""); Raise(nameof(Summary)); Raise(nameof(Problem)); } }
    public int Port { get => port; set { Set(ref port, value); Raise(nameof(Summary)); } }
    public string User { get => user; set { Set(ref user, value ?? ""); Raise(nameof(Summary)); Raise(nameof(Problem)); } }

    /// <summary>"password"（密码登录）或 "key"（密钥文件登录）。</summary>
    public string Auth { get => auth; set { Set(ref auth, value ?? "password"); Raise(nameof(Problem)); Raise(nameof(UsesKey)); } }
    [JsonIgnore] public bool UsesKey => auth == "key";

    [JsonIgnore] public string Password { get => password; set { Set(ref password, value ?? ""); Raise(nameof(Problem)); } }
    public string PasswordProtected { get => Secret.Protect(password); set => password = Secret.Unprotect(value); }

    /// <summary>私钥文件在本机的位置（比如 C:\Users\你\.ssh\id_ed25519）。文件本身不复制、不保存。</summary>
    public string KeyPath { get => keyPath; set { Set(ref keyPath, value ?? ""); Raise(nameof(Problem)); } }
    [JsonIgnore] public string KeyPassphrase { get => keyPassphrase; set => Set(ref keyPassphrase, value ?? ""); }
    public string KeyPassphraseProtected { get => Secret.Protect(keyPassphrase); set => keyPassphrase = Secret.Unprotect(value); }

    /// <summary>用户确认过的服务器身份指纹（SHA256）。空 = 还没连过。</summary>
    public string HostKey { get => hostKey; set => Set(ref hostKey, value ?? ""); }

    /// <summary>文件树从哪个目录开始显示。</summary>
    public string StartDir { get => startDir; set => Set(ref startDir, string.IsNullOrWhiteSpace(value) ? "/" : value.Trim()); }

    [JsonIgnore] public string Summary => $"{user}@{host}" + (port == 22 ? "" : ":" + port);
    [JsonIgnore] public string Status { get => status; set => Set(ref status, value ?? ""); }
    [JsonIgnore] public bool Connected { get => connected; set => Set(ref connected, value); }

    /// <summary>还缺什么才能连；空字符串表示填全了。</summary>
    [JsonIgnore]
    public string Problem =>
        string.IsNullOrWhiteSpace(host) ? "还没填地址"
        : string.IsNullOrWhiteSpace(user) ? "还没填用户名"
        : auth == "key" ? (string.IsNullOrWhiteSpace(keyPath) ? "还没选密钥文件" : "")
        : password.Length == 0 ? "还没填密码"
        : "";
}
