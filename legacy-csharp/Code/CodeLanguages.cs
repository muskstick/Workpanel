using System.Text.RegularExpressions;

namespace Workpanel;

/// <summary>代码怎么检查语法。Exact 的几种是真正的解析器（说有错就一定有错）；其余是按括号、引号、缩进、配对的关键字来查，只能查出常见的错。</summary>
public enum CodeChecker
{
    None,
    Json, JsonComments, JsonLines, Xml, Yaml, JavaScript,      // 真正的解析器
    Python, Shell, TypeScript, CLike, CSharp, Java, Go, Rust, Css, Scss, Sql, Php, Nginx, Lua,
}

/// <summary>一种代码。Highlight 是上色规则的名字（见 CodeHighlighting），空 = 不上色。</summary>
public sealed record CodeLanguage(string Id, string Name, string Highlight, CodeChecker Checker)
{
    /// <summary>这种语言的检查是不是真正的解析器：是的话说“有错”，不是的话只说“可能有错”。</summary>
    public bool ExactCheck => Checker is CodeChecker.Json or CodeChecker.JsonComments or CodeChecker.JsonLines
        or CodeChecker.Xml or CodeChecker.Yaml or CodeChecker.JavaScript;

    public override string ToString() => Name;
}

/// <summary>认得的语言，以及按文件名、开头一行（#!）和内容认出一个文件是哪种语言。</summary>
public static class CodeLanguages
{
    public static readonly CodeLanguage Text = new("text", "纯文字（不上色）", "", CodeChecker.None);

    /// <summary>界面上“语言”下拉框里的顺序：服务器上常见的排前面。</summary>
    public static readonly IReadOnlyList<CodeLanguage> All = new List<CodeLanguage>
    {
        Text,
        new("shell", "Shell 脚本（bash / sh）", "Shell", CodeChecker.Shell),
        new("crontab", "Crontab 定时任务", "Shell", CodeChecker.Shell),
        new("python", "Python", "Python", CodeChecker.Python),
        new("json", "JSON", "Json", CodeChecker.Json),
        new("jsonc", "JSON（允许注释）", "Json", CodeChecker.JsonComments),
        new("jsonl", "JSON Lines（一行一个）", "Json", CodeChecker.JsonLines),
        new("yaml", "YAML", "Yaml", CodeChecker.Yaml),
        new("nginx", "Nginx 配置", "Nginx", CodeChecker.Nginx),
        new("ini", "配置文件（INI / conf / env / systemd）", "Ini", CodeChecker.None),
        new("toml", "TOML", "Toml", CodeChecker.None),
        new("xml", "XML", "XML", CodeChecker.Xml),
        new("html", "HTML", "HTML", CodeChecker.None),
        new("css", "CSS", "CSS", CodeChecker.Css),
        new("scss", "SCSS / Less", "CSS", CodeChecker.Scss),
        new("javascript", "JavaScript", "JavaScript", CodeChecker.JavaScript),
        new("typescript", "TypeScript", "TypeScript", CodeChecker.TypeScript),
        new("jsx", "JSX / TSX", "TypeScript", CodeChecker.None),
        new("php", "PHP", "PHP", CodeChecker.Php),
        new("sql", "SQL", "Sql", CodeChecker.Sql),
        new("dockerfile", "Dockerfile", "Dockerfile", CodeChecker.None),
        new("makefile", "Makefile", "Makefile", CodeChecker.None),
        new("log", "日志", "Log", CodeChecker.None),
        new("markdown", "Markdown", "MarkDown", CodeChecker.None),
        new("diff", "Diff / Patch", "Patch", CodeChecker.None),
        new("go", "Go", "Go", CodeChecker.Go),
        new("rust", "Rust", "Rust", CodeChecker.Rust),
        new("c", "C / C++", "C++", CodeChecker.CLike),
        new("csharp", "C#", "C#", CodeChecker.CSharp),
        new("java", "Java", "Java", CodeChecker.Java),
        new("kotlin", "Kotlin / Scala / Groovy", "Java", CodeChecker.None),
        new("ruby", "Ruby", "Ruby", CodeChecker.None),
        new("lua", "Lua", "Lua", CodeChecker.Lua),
        new("zsh", "Zsh 脚本", "Shell", CodeChecker.None),
        new("powershell", "PowerShell", "PowerShell", CodeChecker.None),
        new("vb", "Visual Basic", "VB", CodeChecker.None),
    };

    public static CodeLanguage ById(string id) => All.FirstOrDefault(l => l.Id == id) ?? Text;

    static readonly Dictionary<string, string> Extensions = new(StringComparer.OrdinalIgnoreCase)
    {
        [".sh"] = "shell", [".bash"] = "shell", [".ksh"] = "shell", [".dash"] = "shell", [".ash"] = "shell", [".bats"] = "shell",
        [".zsh"] = "zsh",
        [".py"] = "python", [".pyw"] = "python", [".pyi"] = "python", [".wsgi"] = "python",
        [".json"] = "json", [".geojson"] = "json", [".har"] = "json", [".webmanifest"] = "json", [".map"] = "json",
        [".jsonc"] = "jsonc", [".code-workspace"] = "jsonc", [".code-snippets"] = "jsonc",
        [".jsonl"] = "jsonl", [".ndjson"] = "jsonl",
        [".yaml"] = "yaml", [".yml"] = "yaml",
        [".ini"] = "ini", [".cfg"] = "ini", [".cnf"] = "ini", [".properties"] = "ini", [".env"] = "ini", [".prop"] = "ini",
        [".service"] = "ini", [".socket"] = "ini", [".timer"] = "ini", [".mount"] = "ini", [".target"] = "ini",
        [".path"] = "ini", [".slice"] = "ini", [".network"] = "ini", [".netdev"] = "ini", [".desktop"] = "ini",
        [".toml"] = "toml",
        [".xml"] = "xml", [".svg"] = "xml", [".xaml"] = "xml", [".xsd"] = "xml", [".xsl"] = "xml", [".xslt"] = "xml",
        [".plist"] = "xml", [".csproj"] = "xml", [".vbproj"] = "xml", [".fsproj"] = "xml", [".props"] = "xml",
        [".targets"] = "xml", [".nuspec"] = "xml", [".resx"] = "xml", [".config"] = "xml", [".wsdl"] = "xml",
        [".rss"] = "xml", [".atom"] = "xml", [".pom"] = "xml", [".kml"] = "xml", [".gpx"] = "xml",
        [".html"] = "html", [".htm"] = "html", [".xhtml"] = "html", [".shtml"] = "html", [".vue"] = "html",
        [".css"] = "css",
        [".scss"] = "scss", [".less"] = "scss", [".sass"] = "scss",
        [".js"] = "javascript", [".mjs"] = "javascript", [".cjs"] = "javascript",
        [".ts"] = "typescript", [".mts"] = "typescript", [".cts"] = "typescript",
        [".jsx"] = "jsx", [".tsx"] = "jsx",
        [".php"] = "php", [".phtml"] = "php", [".php5"] = "php", [".php7"] = "php", [".php8"] = "php", [".inc"] = "php",
        [".sql"] = "sql", [".mysql"] = "sql", [".pgsql"] = "sql", [".psql"] = "sql",
        [".dockerfile"] = "dockerfile",
        [".mk"] = "makefile", [".mak"] = "makefile",
        [".log"] = "log", [".out"] = "log",
        [".md"] = "markdown", [".markdown"] = "markdown", [".mdx"] = "markdown",
        [".diff"] = "diff", [".patch"] = "diff",
        [".go"] = "go",
        [".rs"] = "rust",
        [".c"] = "c", [".h"] = "c", [".cpp"] = "c", [".hpp"] = "c", [".cc"] = "c", [".hh"] = "c", [".cxx"] = "c",
        [".hxx"] = "c", [".ino"] = "c", [".cu"] = "c",
        [".cs"] = "csharp", [".csx"] = "csharp",
        [".java"] = "java",
        [".kt"] = "kotlin", [".kts"] = "kotlin", [".scala"] = "kotlin", [".groovy"] = "kotlin", [".gradle"] = "kotlin",
        [".rb"] = "ruby", [".rake"] = "ruby", [".gemspec"] = "ruby", [".ru"] = "ruby", [".erb"] = "ruby",
        [".lua"] = "lua",
        [".ps1"] = "powershell", [".psm1"] = "powershell", [".psd1"] = "powershell",
        [".vb"] = "vb", [".vbs"] = "vb",
    };

    static readonly Dictionary<string, string> Names = new(StringComparer.OrdinalIgnoreCase)
    {
        ["dockerfile"] = "dockerfile", ["containerfile"] = "dockerfile",
        ["makefile"] = "makefile", ["gnumakefile"] = "makefile",
        ["gemfile"] = "ruby", ["rakefile"] = "ruby", ["vagrantfile"] = "ruby", ["podfile"] = "ruby", ["guardfile"] = "ruby",
        [".bashrc"] = "shell", [".bash_profile"] = "shell", [".bash_login"] = "shell", [".bash_logout"] = "shell",
        [".bash_aliases"] = "shell", [".profile"] = "shell", [".kshrc"] = "shell", ["profile"] = "shell", ["bashrc"] = "shell",
        ["bash.bashrc"] = "shell", ["environment"] = "ini", ["pkgbuild"] = "shell", ["apkbuild"] = "shell",
        [".zshrc"] = "zsh", [".zprofile"] = "zsh", [".zshenv"] = "zsh", [".zlogin"] = "zsh", [".zlogout"] = "zsh",
        [".gitconfig"] = "ini", [".editorconfig"] = "ini", [".npmrc"] = "ini", [".gitmodules"] = "ini", [".pypirc"] = "ini",
        [".flake8"] = "ini", [".pylintrc"] = "ini", ["setup.cfg"] = "ini", ["tox.ini"] = "ini", [".coveragerc"] = "ini",
        ["my.cnf"] = "ini", ["php.ini"] = "ini", ["php-fpm.conf"] = "ini", ["www.conf"] = "ini", ["supervisord.conf"] = "ini",
        ["nginx.conf"] = "nginx", ["mime.types"] = "nginx", ["fastcgi_params"] = "nginx", ["fastcgi.conf"] = "nginx",
        ["proxy_params"] = "nginx", ["uwsgi_params"] = "nginx", ["scgi_params"] = "nginx",
        ["tsconfig.json"] = "jsonc", ["jsconfig.json"] = "jsonc", [".eslintrc.json"] = "jsonc", [".babelrc"] = "jsonc",
        [".jshintrc"] = "jsonc", ["devcontainer.json"] = "jsonc", [".devcontainer.json"] = "jsonc",
        ["settings.json"] = "jsonc", ["launch.json"] = "jsonc", ["tasks.json"] = "jsonc", ["extensions.json"] = "jsonc",
        ["keybindings.json"] = "jsonc", ["argv.json"] = "jsonc", ["tslint.json"] = "jsonc", ["api-extractor.json"] = "jsonc",
        ["cmakelists.txt"] = "text", ["requirements.txt"] = "text", ["pipfile"] = "toml", ["cargo.lock"] = "toml",
        ["poetry.lock"] = "toml", ["go.mod"] = "text", ["go.sum"] = "text",
        ["syslog"] = "log", ["messages"] = "log", ["dmesg"] = "log", ["kern.log"] = "log", ["auth.log"] = "log",
        ["secure"] = "log", ["cron"] = "log", ["maillog"] = "log", ["daemon.log"] = "log", ["error_log"] = "log",
        ["access_log"] = "log",
    };

    // 认语言是在界面线程上做的：每个正则最多跑这么久，超时就当没认出来（免得一个故意写坏的文件让窗口卡住）
    static readonly TimeSpan RegexLimit = TimeSpan.FromMilliseconds(200);
    // 只拿 #! 那一行的前 256 个字符去比（这个正则对很长的一行会很慢）
    static readonly Regex Shebang = new(@"^#!\s*\S*?(?:/env(?:\s+-\S+)*\s+)?(?:\S*/)?(?<p>[A-Za-z]+)[\d.]*", RegexOptions.CultureInvariant, RegexLimit);
    // 行首的 server {、location /x {、upstream 名字 { 这类。(?>…) 不回头重试：一长串空白后面没有 { 时也不会慢
    static readonly Regex NginxLike = new(@"^[ \t]*(?:server|http|events|location[ \t](?>[^\n{]*)|upstream[ \t]+\S+|stream|map[ \t]+\S+[ \t]+\S+)(?>\s*)\{",
        RegexOptions.Multiline | RegexOptions.CultureInvariant, RegexLimit);
    static readonly Regex TsConfig = new(@"^(?:tsconfig|jsconfig)(?:\..+)?\.json$", RegexOptions.IgnoreCase | RegexOptions.CultureInvariant, RegexLimit);
    // sh 开头、实际交给 tclsh / wish / expect 去跑的脚本：注释行以 \ 结尾（Tcl 会把下一行也当注释），后面几行里 exec tclsh "$0"
    static readonly Regex TclRestart = new(@"^[ \t]*#[^\n]*\\\r?\n(?:[^\n]*\n){0,12}?[ \t]*exec[ \t]+['""]?(?:\S*/)?(?:tclsh|wish|expect|jimsh)[\d.]*['""]?(?=\s)",
        RegexOptions.Multiline | RegexOptions.CultureInvariant, RegexLimit);
    static readonly Regex RotatedLog = new(@"\.log(?:\.\d+)?(?:\.gz)?$|^(?:syslog|messages|secure|kern\.log|auth\.log)\.\d+$",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant, RegexLimit);

    static bool Matches(Regex regex, string text)
    {
        try { return regex.IsMatch(text); }
        catch (RegexMatchTimeoutException) { return false; }
    }

    /// <summary>认出一个文件是哪种语言。path 用 / 分隔（服务器上的路径）；text 是文件内容（可以只是开头一段）。</summary>
    public static CodeLanguage Detect(string path, string text)
    {
        path ??= "";
        text ??= "";
        var name = path.Replace('\\', '/');
        name = name[(name.LastIndexOf('/') + 1)..];
        var lowerPath = path.Replace('\\', '/').ToLowerInvariant();
        var ext = System.IO.Path.GetExtension(name);

        // 备份、示例文件（nginx.conf.bak、config.json.example）：按去掉这个后缀之后的名字认
        if (BackupSuffixes.Contains(ext) && name.Length > ext.Length && System.IO.Path.GetExtension(name[..^ext.Length]).Length > 0)
            return Detect(path[..^ext.Length], text);

        // .env.local、.env.production 这类
        if (name.Equals(".env", StringComparison.OrdinalIgnoreCase) || name.StartsWith(".env.", StringComparison.OrdinalIgnoreCase))
            return ById("ini");
        if (name.StartsWith("Dockerfile.", StringComparison.OrdinalIgnoreCase) || name.EndsWith(".Dockerfile", StringComparison.OrdinalIgnoreCase))
            return ById("dockerfile");
        if (name.StartsWith("docker-compose", StringComparison.OrdinalIgnoreCase) && ext.Length == 0) return ById("yaml");
        if (Names.TryGetValue(name, out var byName)) return ById(byName);
        // tsconfig.app.json、tsconfig.base.json 这类，和 .vscode 文件夹里的 json：都允许注释和最后的逗号
        if (Matches(TsConfig, name) || lowerPath.Contains("/.vscode/") && ext.Equals(".json", StringComparison.OrdinalIgnoreCase))
            return ById("jsonc");
        if (Matches(RotatedLog, name)) return ById("log");

        // 先看开头一行的 #!：没有扩展名的脚本很常见
        var fromShebang = FromShebang(text);

        if (ext.Equals(".conf", StringComparison.OrdinalIgnoreCase) || ext.Length == 0 && InNginxFolder(lowerPath))
        {
            if (InNginxFolder(lowerPath) || Matches(NginxLike, Head(text, 20000))) return ById("nginx");
            if (ext.Length > 0) return ById("ini");
        }
        if (ext.Length > 0 && Extensions.TryGetValue(ext, out var byExt))
        {
            // .inc 也可能不是 PHP；.config 也可能不是 XML：看一眼内容
            if (byExt == "php" && ext.Equals(".inc", StringComparison.OrdinalIgnoreCase) && !text.Contains("<?")) return Text;
            if (byExt == "xml" && ext.Equals(".config", StringComparison.OrdinalIgnoreCase) && !text.TrimStart().StartsWith('<')) return ById("ini");
            if (byExt == "json" && name.StartsWith(".eslintrc", StringComparison.OrdinalIgnoreCase)) return ById("jsonc");
            if (byExt == "shell" && TclScript(text)) return Text;
            return ById(byExt);
        }
        if (fromShebang != null) return fromShebang.Id == "shell" && TclScript(text) ? Text : fromShebang;
        if (lowerPath.StartsWith("/var/log/") || lowerPath.Contains("/log/") || lowerPath.Contains("/logs/")) return ById("log");
        if (lowerPath.Contains("/systemd/") && ext.Length == 0) return Text;

        // 没有扩展名：按内容猜几种一眼就能认出的。有扩展名但不认得的（.dtd、.tmpl…）不猜：猜错了会冤枉它有语法错误
        if (ext.Length == 0)
        {
            var head = Head(text, 4000).TrimStart('﻿', ' ', '\t', '\r', '\n');
            if (head.StartsWith("<?xml", StringComparison.Ordinal)) return ById("xml");
            if (head.StartsWith("<!DOCTYPE html", StringComparison.OrdinalIgnoreCase) || head.StartsWith("<html", StringComparison.OrdinalIgnoreCase))
                return ById("html");
            // 没有扩展名的 JSON（.eslintrc、.prettierrc 这类）：有注释或者最后多了逗号的，按“允许注释”的查
            if ((head.StartsWith('{') || head.StartsWith('[')) && CodeCheck.LooksLikeJson(text))
                return ById(CodeCheck.LooksLikeJson(text, comments: false) ? "json" : "jsonc");
        }
        if (name.Length > 0 && (lowerPath.Contains("/cron.d/") || lowerPath.Contains("/crontabs/") || lowerPath.Contains("/var/spool/cron/")
                                || name.Equals("crontab", StringComparison.OrdinalIgnoreCase)))
            return ById("crontab");
        return Text;
    }

    static readonly HashSet<string> BackupSuffixes = new(StringComparer.OrdinalIgnoreCase)
    {
        ".bak", ".orig", ".old", ".dist", ".sample", ".example", ".default", ".save", ".backup", ".swp~", ".rpmnew", ".rpmsave", ".dpkg-old", ".dpkg-dist",
    };

    static bool InNginxFolder(string lowerPath) =>
        lowerPath.Contains("/nginx/") || lowerPath.Contains("/openresty/") || lowerPath.Contains("/tengine/");

    static string Head(string text, int max) => text.Length <= max ? text : text[..max];

    /// <summary>开头是 #!/bin/sh，但第几行就 exec tclsh "$0" 换成 Tcl 去跑的脚本（git-gui、Tk 的例子这类）：sh 只读到 exec 那一行。</summary>
    static bool TclScript(string text) => Matches(TclRestart, Head(text, 2000));

    static CodeLanguage FromShebang(string text)
    {
        if (!text.StartsWith("#!", StringComparison.Ordinal)) return null;
        var end = text.IndexOf('\n');
        var line = end < 0 ? text : text[..end];
        if (line.Length > 256) line = line[..256];
        Match m;
        try { m = Shebang.Match(line); }
        catch (RegexMatchTimeoutException) { return null; }
        if (!m.Success) return null;
        return m.Groups["p"].Value.ToLowerInvariant() switch
        {
            "sh" or "bash" or "dash" or "ksh" or "ash" or "mksh" or "busybox" or "bats" => ById("shell"),
            "zsh" => ById("zsh"),
            "python" or "pypy" => ById("python"),
            "node" or "nodejs" or "deno" or "bun" => ById("javascript"),
            "ruby" => ById("ruby"),
            "php" => ById("php"),
            "lua" or "luajit" => ById("lua"),
            "pwsh" or "powershell" => ById("powershell"),
            _ => null,
        };
    }
}
