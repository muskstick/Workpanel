"""
认得的语言，以及按文件名、开头一行（#!）和内容认出一个文件是哪种语言（同 C# CodeLanguages.cs）。

一种语言是普通 dict：{"id", "name"（界面上的名字）, "highlight"（上色规则的名字，空 = 不上色）, "checker"（怎么查语法，"None" = 不查）}。
checker 的取值和 C# 的 CodeChecker 一样：Json、JsonComments、JsonLines、Xml、Yaml、JavaScript、Python、Shell、TypeScript、
CLike、CSharp、Java、Go、Rust、Css、Scss、Sql、Php、Nginx、Lua。
"""
import re


def _lang(id_, name, highlight, checker):
    return {"id": id_, "name": name, "highlight": highlight, "checker": checker}


TEXT = _lang("text", "纯文字（不上色）", "", "None")

# 界面上“语言”下拉框里的顺序：服务器上常见的排前面
ALL = [
    TEXT,
    _lang("shell", "Shell 脚本（bash / sh）", "Shell", "Shell"),
    _lang("crontab", "Crontab 定时任务", "Shell", "Shell"),
    _lang("python", "Python", "Python", "Python"),
    _lang("json", "JSON", "Json", "Json"),
    _lang("jsonc", "JSON（允许注释）", "Json", "JsonComments"),
    _lang("jsonl", "JSON Lines（一行一个）", "Json", "JsonLines"),
    _lang("yaml", "YAML", "Yaml", "Yaml"),
    _lang("nginx", "Nginx 配置", "Nginx", "Nginx"),
    _lang("ini", "配置文件（INI / conf / env / systemd）", "Ini", "None"),
    _lang("toml", "TOML", "Toml", "None"),
    _lang("xml", "XML", "XML", "Xml"),
    _lang("html", "HTML", "HTML", "None"),
    _lang("css", "CSS", "CSS", "Css"),
    _lang("scss", "SCSS / Less", "CSS", "Scss"),
    _lang("javascript", "JavaScript", "JavaScript", "JavaScript"),
    _lang("typescript", "TypeScript", "TypeScript", "TypeScript"),
    _lang("jsx", "JSX / TSX", "TypeScript", "None"),
    _lang("php", "PHP", "PHP", "Php"),
    _lang("sql", "SQL", "Sql", "Sql"),
    _lang("dockerfile", "Dockerfile", "Dockerfile", "None"),
    _lang("makefile", "Makefile", "Makefile", "None"),
    _lang("log", "日志", "Log", "None"),
    _lang("markdown", "Markdown", "MarkDown", "None"),
    _lang("diff", "Diff / Patch", "Patch", "None"),
    _lang("go", "Go", "Go", "Go"),
    _lang("rust", "Rust", "Rust", "Rust"),
    _lang("c", "C / C++", "C++", "CLike"),
    _lang("csharp", "C#", "C#", "CSharp"),
    _lang("java", "Java", "Java", "Java"),
    _lang("kotlin", "Kotlin / Scala / Groovy", "Java", "None"),
    _lang("ruby", "Ruby", "Ruby", "None"),
    _lang("lua", "Lua", "Lua", "Lua"),
    _lang("zsh", "Zsh 脚本", "Shell", "None"),
    _lang("powershell", "PowerShell", "PowerShell", "None"),
    _lang("vb", "Visual Basic", "VB", "None"),
]

# 这几种是完整的语法解析（说“有错”就一定有错）；别的只按括号、引号、缩进、配对的关键字推断，只说“可能有错”。
# C# 版的 YAML、JavaScript 用的是真正的解析器（YamlDotNet、Acornima）；这里没有，YAML 是自己写的扫描器（大部分错误能确定），
# JavaScript 按括号、引号、模板字符串推断，所以都不算“完整”。
EXACT = ("Json", "JsonComments", "JsonLines", "Xml")


def by_id(id_):
    for lang in ALL:
        if lang["id"] == id_:
            return lang
    return TEXT


def exact(lang) -> bool:
    return (lang or TEXT)["checker"] in EXACT


EXTENSIONS = {
    ".sh": "shell", ".bash": "shell", ".ksh": "shell", ".dash": "shell", ".ash": "shell", ".bats": "shell",
    ".zsh": "zsh",
    ".py": "python", ".pyw": "python", ".pyi": "python", ".wsgi": "python",
    ".json": "json", ".geojson": "json", ".har": "json", ".webmanifest": "json", ".map": "json",
    ".jsonc": "jsonc", ".code-workspace": "jsonc", ".code-snippets": "jsonc",
    ".jsonl": "jsonl", ".ndjson": "jsonl",
    ".yaml": "yaml", ".yml": "yaml",
    ".ini": "ini", ".cfg": "ini", ".cnf": "ini", ".properties": "ini", ".env": "ini", ".prop": "ini",
    ".service": "ini", ".socket": "ini", ".timer": "ini", ".mount": "ini", ".target": "ini",
    ".path": "ini", ".slice": "ini", ".network": "ini", ".netdev": "ini", ".desktop": "ini",
    ".toml": "toml",
    ".xml": "xml", ".svg": "xml", ".xaml": "xml", ".xsd": "xml", ".xsl": "xml", ".xslt": "xml",
    ".plist": "xml", ".csproj": "xml", ".vbproj": "xml", ".fsproj": "xml", ".props": "xml",
    ".targets": "xml", ".nuspec": "xml", ".resx": "xml", ".config": "xml", ".wsdl": "xml",
    ".rss": "xml", ".atom": "xml", ".pom": "xml", ".kml": "xml", ".gpx": "xml",
    ".html": "html", ".htm": "html", ".xhtml": "html", ".shtml": "html", ".vue": "html",
    ".css": "css",
    ".scss": "scss", ".less": "scss", ".sass": "scss",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".jsx": "jsx", ".tsx": "jsx",
    ".php": "php", ".phtml": "php", ".php5": "php", ".php7": "php", ".php8": "php", ".inc": "php",
    ".sql": "sql", ".mysql": "sql", ".pgsql": "sql", ".psql": "sql",
    ".dockerfile": "dockerfile",
    ".mk": "makefile", ".mak": "makefile",
    ".log": "log", ".out": "log",
    ".md": "markdown", ".markdown": "markdown", ".mdx": "markdown",
    ".diff": "diff", ".patch": "diff",
    ".go": "go",
    ".rs": "rust",
    ".c": "c", ".h": "c", ".cpp": "c", ".hpp": "c", ".cc": "c", ".hh": "c", ".cxx": "c",
    ".hxx": "c", ".ino": "c", ".cu": "c",
    ".cs": "csharp", ".csx": "csharp",
    ".java": "java",
    ".kt": "kotlin", ".kts": "kotlin", ".scala": "kotlin", ".groovy": "kotlin", ".gradle": "kotlin",
    ".rb": "ruby", ".rake": "ruby", ".gemspec": "ruby", ".ru": "ruby", ".erb": "ruby",
    ".lua": "lua",
    ".ps1": "powershell", ".psm1": "powershell", ".psd1": "powershell",
    ".vb": "vb", ".vbs": "vb",
}

NAMES = {
    "dockerfile": "dockerfile", "containerfile": "dockerfile",
    "makefile": "makefile", "gnumakefile": "makefile",
    "gemfile": "ruby", "rakefile": "ruby", "vagrantfile": "ruby", "podfile": "ruby", "guardfile": "ruby",
    ".bashrc": "shell", ".bash_profile": "shell", ".bash_login": "shell", ".bash_logout": "shell",
    ".bash_aliases": "shell", ".profile": "shell", ".kshrc": "shell", "profile": "shell", "bashrc": "shell",
    "bash.bashrc": "shell", "environment": "ini", "pkgbuild": "shell", "apkbuild": "shell",
    ".zshrc": "zsh", ".zprofile": "zsh", ".zshenv": "zsh", ".zlogin": "zsh", ".zlogout": "zsh",
    ".gitconfig": "ini", ".editorconfig": "ini", ".npmrc": "ini", ".gitmodules": "ini", ".pypirc": "ini",
    ".flake8": "ini", ".pylintrc": "ini", "setup.cfg": "ini", "tox.ini": "ini", ".coveragerc": "ini",
    "my.cnf": "ini", "php.ini": "ini", "php-fpm.conf": "ini", "www.conf": "ini", "supervisord.conf": "ini",
    "nginx.conf": "nginx", "mime.types": "nginx", "fastcgi_params": "nginx", "fastcgi.conf": "nginx",
    "proxy_params": "nginx", "uwsgi_params": "nginx", "scgi_params": "nginx",
    "tsconfig.json": "jsonc", "jsconfig.json": "jsonc", ".eslintrc.json": "jsonc", ".babelrc": "jsonc",
    ".jshintrc": "jsonc", "devcontainer.json": "jsonc", ".devcontainer.json": "jsonc",
    "settings.json": "jsonc", "launch.json": "jsonc", "tasks.json": "jsonc", "extensions.json": "jsonc",
    "keybindings.json": "jsonc", "argv.json": "jsonc", "tslint.json": "jsonc", "api-extractor.json": "jsonc",
    "cmakelists.txt": "text", "requirements.txt": "text", "pipfile": "toml", "cargo.lock": "toml",
    "poetry.lock": "toml", "go.mod": "text", "go.sum": "text",
    "syslog": "log", "messages": "log", "dmesg": "log", "kern.log": "log", "auth.log": "log",
    "secure": "log", "cron": "log", "maillog": "log", "daemon.log": "log", "error_log": "log",
    "access_log": "log",
}

BACKUP_SUFFIXES = {
    ".bak", ".orig", ".old", ".dist", ".sample", ".example", ".default", ".save", ".backup", ".swp~", ".rpmnew",
    ".rpmsave", ".dpkg-old", ".dpkg-dist",
}

# #! 那一行：程序（可以带路径）和后面的参数
SHEBANG = re.compile(r"#!\s*(\S+)([^\r\n]*)")
# 行首的 server {、location /x {、upstream 名字 { 这类。(?>…) 不回头重试：一长串空白后面没有 { 时也不会慢
NGINX_LIKE = re.compile(r"^[ \t]*(?:server|http|events|location[ \t](?>[^\n{]*)|upstream[ \t]+\S+|stream|map[ \t]+\S+[ \t]+\S+)(?>\s*)\{",
                        re.MULTILINE)
TS_CONFIG = re.compile(r"^(?:tsconfig|jsconfig)(?:\..+)?\.json$", re.IGNORECASE)
# sh 开头、实际交给 tclsh / wish / expect 去跑的脚本：注释行以 \ 结尾（Tcl 会把下一行也当注释），后面几行里 exec tclsh "$0"
TCL_RESTART = re.compile(r"^[ \t]*#[^\n]*\\\r?\n(?:[^\n]*\n){0,12}?[ \t]*exec[ \t]+['\"]?(?:\S*/)?(?:tclsh|wish|expect|jimsh)[\d.]*['\"]?(?=\s)",
                         re.MULTILINE)
ROTATED_LOG = re.compile(r"\.log(?:\.\d+)?(?:\.gz)?$|^(?:syslog|messages|secure|kern\.log|auth\.log)\.\d+$", re.IGNORECASE)


def _ext(name):
    """
    扩展名：最后一个点开始的部分。和 C# 版（.NET 的 Path.GetExtension）不同的一处：只在开头有一个点的名字（.prettierrc、.htaccess）
    算没有扩展名——C# 版把整个名字当成扩展名，于是下面“按内容认没有扩展名的 JSON（.eslintrc、.prettierrc 这类）”那一段轮不到它们。
    """
    dot = name.rfind(".")
    return name[dot:] if 0 < dot < len(name) - 1 else ""


def _head(text, size):
    return text if len(text) <= size else text[:size]


def _in_nginx_folder(lower_path):
    return "/nginx/" in lower_path or "/openresty/" in lower_path or "/tengine/" in lower_path


def _tcl_script(text):
    """开头是 #!/bin/sh，但第几行就 exec tclsh "$0" 换成 Tcl 去跑的脚本（git-gui、Tk 的例子这类）。"""
    return TCL_RESTART.search(_head(text, 2000)) is not None


def shebang_program(line):
    """
    #! 那一行要运行的程序名（去掉路径和版本号）：#!/bin/bash → bash，#!/usr/bin/env -S python3 -u → python。
    C# 版用一个正则取，它会回溯到 env 本身（#!/usr/bin/env bash 认成 env，于是认不出来）；这里分两步取，修掉这个毛病。
    """
    m = SHEBANG.match(line)
    if not m:
        return ""
    program = m.group(1).rsplit("/", 1)[-1]
    if program == "env":
        args = [a for a in m.group(2).split() if not a.startswith("-") and "=" not in a]
        program = args[0].rsplit("/", 1)[-1] if args else ""
    name = re.match(r"[A-Za-z]+", program)
    return name.group(0) if name else ""


def from_shebang(text):
    if not text.startswith("#!"):
        return None
    end = text.find("\n")
    line = text if end < 0 else text[:end]
    p = shebang_program(line[:256]).lower()
    if not p:
        return None
    if p in ("sh", "bash", "dash", "ksh", "ash", "mksh", "busybox", "bats"):
        return by_id("shell")
    if p == "zsh":
        return by_id("zsh")
    if p in ("python", "pypy"):
        return by_id("python")
    if p in ("node", "nodejs", "deno", "bun"):
        return by_id("javascript")
    if p == "ruby":
        return by_id("ruby")
    if p == "php":
        return by_id("php")
    if p in ("lua", "luajit"):
        return by_id("lua")
    if p in ("pwsh", "powershell"):
        return by_id("powershell")
    return None


def detect(path, text):
    """认出一个文件是哪种语言。path 用 / 分隔（服务器上的路径，\\ 也行）；text 是文件内容（可以只是开头一段）。"""
    path = path or ""
    text = text or ""
    name = path.replace("\\", "/")
    name = name[name.rfind("/") + 1:]
    lower_path = path.replace("\\", "/").lower()
    lname = name.lower()
    ext = _ext(name)
    lext = ext.lower()

    # 备份、示例文件（nginx.conf.bak、config.json.example、.bashrc.bak）：按去掉这个后缀之后的名字认
    if lext in BACKUP_SUFFIXES and len(name) > len(ext) and "." in name[:-len(ext)]:
        return detect(path[:-len(ext)], text)

    # .env.local、.env.production 这类
    if lname == ".env" or lname.startswith(".env."):
        return by_id("ini")
    if lname.startswith("dockerfile.") or lname.endswith(".dockerfile"):
        return by_id("dockerfile")
    if lname.startswith("docker-compose") and not ext:
        return by_id("yaml")
    if lname in NAMES:
        return by_id(NAMES[lname])
    # tsconfig.app.json、tsconfig.base.json 这类，和 .vscode 文件夹里的 json：都允许注释和最后的逗号
    if TS_CONFIG.match(name) or ("/.vscode/" in lower_path and lext == ".json"):
        return by_id("jsonc")
    if ROTATED_LOG.search(name):
        return by_id("log")

    # 先看开头一行的 #!：没有扩展名的脚本很常见
    shebang = from_shebang(text)

    if lext == ".conf" or (not ext and _in_nginx_folder(lower_path)):
        if _in_nginx_folder(lower_path) or NGINX_LIKE.search(_head(text, 20000)):
            return by_id("nginx")
        if ext:
            return by_id("ini")
    if ext and lext in EXTENSIONS:
        by_ext = EXTENSIONS[lext]
        # .inc 也可能不是 PHP；.config 也可能不是 XML：看一眼内容
        if by_ext == "php" and lext == ".inc" and "<?" not in text:
            return TEXT
        if by_ext == "xml" and lext == ".config" and not text.lstrip().startswith("<"):
            return by_id("ini")
        if by_ext == "json" and lname.startswith(".eslintrc"):
            return by_id("jsonc")
        if by_ext == "shell" and _tcl_script(text):
            return TEXT
        return by_id(by_ext)
    if shebang is not None:
        return TEXT if shebang["id"] == "shell" and _tcl_script(text) else shebang
    if lower_path.startswith("/var/log/") or "/log/" in lower_path or "/logs/" in lower_path:
        return by_id("log")
    if "/systemd/" in lower_path and not ext:
        return TEXT

    # 没有扩展名：按内容猜几种一眼就能认出的。有扩展名但不认得的（.dtd、.tmpl…）不猜：猜错了会冤枉它有语法错误
    if not ext:
        head = _head(text, 4000).lstrip("\ufeff \t\r\n")
        if head.startswith("<?xml"):
            return by_id("xml")
        if head.lower().startswith("<!doctype html") or head.lower().startswith("<html"):
            return by_id("html")
        # 没有扩展名的 JSON（.eslintrc、.prettierrc 这类）：有注释或者最后多了逗号的，按“允许注释”的查
        if head.startswith("{") or head.startswith("["):
            from wp.code import checks
            if checks.looks_like_json(text):
                return by_id("json" if checks.looks_like_json(text, comments=False) else "jsonc")
    if name and ("/cron.d/" in lower_path or "/crontabs/" in lower_path or "/var/spool/cron/" in lower_path
                 or lname == "crontab"):
        return by_id("crontab")
    return TEXT
