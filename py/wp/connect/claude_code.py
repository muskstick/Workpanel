"""
用官方的 Claude Code 程序驱动一个主体（同 C# ClaudeCode）。两种用法：
 - 用 Claude 账号（订阅）登录，不需要 API 密钥；
 - “套餐模式”：让同一个官方程序连到别家的套餐接口（Coding Plan 一类），见 apply_plan。

做法：每轮对话启动一次未经改动的官方程序（claude -p，不带界面），用它公开的“流式 JSON”输入输出和它对话；
它那边的会话编号存在主体上（AcpSessionId / AcpSessionAi），下一轮用 --resume 接着聊。

账号这一块工作台完全不经手：登录由 Claude Code 自己打开浏览器完成，凭据由它自己保存，工作台不读、不存、不转发。

权限分两层，都不靠提示词：
 - 启动参数：只给它主体权限允许的那几种工具；--restricted 把文件操作限制在工作目录内，并且不读用户和项目里的设置文件；
   密钥类文件、工作台自己的文件夹用拒绝规则挡住（settings.json）；
 - 它来请求许可时（改文件、运行命令、用外部服务）由工作台回答：再查一遍路径，需要时弹窗问用户（见 claude_permissions）。

两条从 C# 版吸取的教训：
 - 读它输出的循环绝不等着往它的输入里写（读在自己的线程上、写在自己的线程上；许可请求在第三个线程上答）；
 - 子进程不开黑窗口，停止、退出时连同它启动的程序一起结束。

正在跑的程序放在 k.runtime["claude_code"]["alive"]，工作台退出时 kill_all 一并结束。
"""
import importlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import CancelledError
from pathlib import Path
from urllib.parse import urlparse

from wp.connect import claude_turn, confirm, effort, fence, mcp, proxy_env, steering, stdio_pipe, tool_relay
from wp.core import model, secret, store

NOT_FOUND = ("在这台电脑上没有找到 Claude Code 程序。请到「设置 → AI 接入」选中这个条目，点“下载到工作台里”，"
             "工作台会从 Anthropic 官方下载一份放进自己的文件夹。")
NOT_LOGGED_IN = "Claude Code 还没有登录。请到「设置 → AI 接入」选中它，点“登录 Claude 账号”，在弹出的窗口里完成登录后再试。"
BATCH_UNSAFE = set('&|<>^%!"\r\n')
SLOW_WRITE = 30         # 往它的输入里写一句话，这么久还没写进去，就在对话里说一声
KEY_VARIABLES = ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY")
MODEL_VARIABLES = ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
                   "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_FABLE_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL")
FULL_LOCAL_NOTE = ("用户对你完全放开了本机权限：改工作目录里的文件、运行命令都会直接执行，不再经过用户确认（改文件前仍会自动备份）。"
                   "没有人替你逐条把关，所以动手前先想清楚影响；删除数据、卸载软件这类无法撤销的操作，只在用户明确要求时才做。")


class SessionLost(RuntimeError):
    session_lost = True


def _rt(k):
    return k.runtime.setdefault("claude_code", {"alive": set(), "located": {}, "lock": threading.Lock()})


def kill_all(k):
    """工作台要退出了：结束所有还在跑的 Claude Code 程序（交过去还没处理的插话也就不会再被处理）。"""
    rt = _rt(k)
    with rt["lock"]:
        alive = list(rt["alive"])
    for p in alive:
        stdio_pipe.kill_tree(p)


# ───────────────────────── 找程序 ─────────────────────────

def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def own_folders(k):
    """
    工作台自己的那一份放在哪：平时放本机的应用数据文件夹 %LOCALAPPDATA%\\Workpanel\\claude-code（不放进源代码文件夹，也不放进 dist）；
    数据文件夹被指定到别处时（测试），只用数据文件夹里的 claude-code——测试绝不碰用户真正在用的那一份。
    """
    data = Path(store.data_dir()) / "claude-code"
    if os.environ.get("WORKPANEL_PY_DATA"):
        return [data]
    local = Path(os.environ.get("LOCALAPPDATA") or (_home() / "AppData" / "Local")) / "Workpanel" / "claude-code"
    return [local, data]


def own_exe(k):
    """工作台自己的那一份（如果有）。"""
    for folder in own_folders(k):
        exe = folder / "claude.exe"
        if exe.is_file():
            return str(exe)
    return None


def own_target(k) -> str:
    """新放一份、或者更新时放在哪个文件夹：已经有一份就原地换；没有就放第一个能写的。"""
    existing = own_exe(k)
    if existing:
        return os.path.dirname(existing)
    for folder in own_folders(k):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write-test"
            probe.write_text("")
            probe.unlink()
            return str(folder)
        except OSError:
            continue        # 比如不能写，就换下一个
    raise RuntimeError("工作台的文件夹都不能写入，没法把 Claude Code 放进来。")


def is_own(k, exe) -> bool:
    try:
        full = os.path.abspath(exe)
    except (OSError, ValueError):
        return False
    return any(fence.is_under(full, os.path.abspath(str(f))) for f in own_folders(k))


def forget(k):
    """程序的位置变了（比如刚放进来一份），下次用到时重新找。"""
    _rt(k)["located"].clear()


def _vscode_copies():
    found = []
    for editor in (".vscode", ".vscode-insiders"):
        root = _home() / editor / "extensions"
        if not root.is_dir():
            continue
        try:
            bundled = [d / "resources" / "native-binary" / "claude.exe" for d in root.glob("anthropic.claude-code-*")]
        except OSError:
            continue
        bundled = [b for b in bundled if b.is_file()]
        bundled.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        found += [str(b) for b in bundled]
    return found


def detect(k):
    # 0. 工作台自己文件夹里的那一份
    own = own_exe(k)
    if own:
        return own
    # 1. 单独安装的 Claude Code（在 PATH 上，或官方安装器的默认位置）
    on_path = stdio_pipe.resolve("claude", _system_dir())
    if on_path:
        return on_path
    native = _home() / ".local" / "bin" / "claude.exe"
    if native.is_file():
        return str(native)
    # 2. VS Code 的 Claude Code 扩展里自带的那一份（有多个版本时取最新的）
    copies = _vscode_copies()
    return copies[0] if copies else None


def _system_dir():
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32")


def locate(k, ai, refresh=False):
    """这个接入要启动的程序的完整路径；填了 Command 就用填的，没填就自动找。找不到返回 None。"""
    command = (ai.get("Command") or "").strip().strip('"')
    cache = _rt(k)["located"]
    if not refresh and command in cache:
        known = cache[command]
        if known is None or os.path.isfile(known):
            return known
    try:
        found = stdio_pipe.resolve(command, _system_dir()) if command else detect(k)
    except Exception:
        found = None
    cache[command] = found
    return found


def where(k, ai):
    """现在会用哪一份程序："own" 工作台自己的、"standalone" 单独安装的、"vscode" VS Code 扩展里的、"custom" 自己填的、None 没找到。"""
    path = locate(k, ai)
    if path is None:
        return None
    if (ai.get("Command") or "").strip():
        return "custom"
    if is_own(k, path):
        return "own"
    low = path.lower()
    return "vscode" if "\\.vscode\\extensions\\" in low or "\\.vscode-insiders\\extensions\\" in low else "standalone"


def elsewhere(k):
    """这台电脑上装在别处的官方程序（单独安装的、VS Code 扩展里自带的），新的在前。"""
    found = []
    native = _home() / ".local" / "bin" / "claude.exe"
    if native.is_file():
        found.append(str(native))
    return found + _vscode_copies()


# ───────────────────────── 启动 ─────────────────────────

def is_plan(ai) -> bool:
    return (ai or {}).get("Protocol") == "claude-code" and bool((ai or {}).get("PlanMode"))


def is_local_service(base_url) -> bool:
    """跑在本机或局域网里的服务（比如模拟服务）通常不需要密钥。"""
    try:
        host = (urlparse((base_url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "::1") or host.endswith(".local"):
        return True
    parts = host.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    b = [int(p) for p in parts]
    return b[0] in (127, 10) or (b[0] == 192 and b[1] == 168) or (b[0] == 172 and 16 <= b[1] <= 31)


def _env_pairs(ai):
    return mcp.parse_pairs(secret.get(ai, "Env"), "=")


def env_has_key(ai) -> bool:
    """用户有没有在“环境变量”里自己写密钥（那样就以用户写的为准，不用“密钥”那一栏）。"""
    return any(key.upper() in KEY_VARIABLES and value for key, value in _env_pairs(ai).items())


def has_plan_key(ai) -> bool:
    """套餐模式下密钥是不是齐了。本机地址（测试用的模拟服务）可以没有密钥。"""
    return bool(secret.get(ai, "ApiKey").strip()) or is_local_service(ai.get("BaseUrl")) or env_has_key(ai)


def plan_host(ai) -> str:
    try:
        return urlparse((ai.get("BaseUrl") or "").strip()).hostname or "套餐接口"
    except ValueError:
        return "套餐接口"


def key_variable(base_url) -> str:
    """套餐的密钥通过哪个环境变量交给 Claude Code。各家文档大多用 ANTHROPIC_AUTH_TOKEN，Kimi 的文档用的是 ANTHROPIC_API_KEY。"""
    try:
        from wp.connect import presets
        fn = getattr(presets, "key_variable", None)
        if fn is not None:
            return fn(base_url)
    except ModuleNotFoundError as e:
        if e.name not in ("wp.connect.presets", "wp.connect"):
            raise
    try:
        host = (urlparse((base_url or "").strip()).hostname or "").lower()
    except ValueError:
        host = ""
    return "ANTHROPIC_API_KEY" if host in ("api.kimi.com", "api.kimi.ai") else "ANTHROPIC_AUTH_TOKEN"


def apply_plan(ai, env):
    """套餐模式：让 Claude Code 连到别家的套餐接口。先把继承来的同类变量清掉，免得系统里设过的别的地址、别的密钥混进来。"""
    base_url = (ai.get("BaseUrl") or "").strip()
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RuntimeError(f"「{ai.get('Name')}」的套餐接口地址不对（要以 https:// 开头）。请到「设置 → AI 接入」里检查。")
    # 没有密钥时绝不启动：否则 Claude Code 可能把你登录 Claude 账号的凭据发给这个第三方地址。
    if not has_plan_key(ai):
        raise RuntimeError(f"「{ai.get('Name')}」还没填套餐的密钥。请到「设置 → AI 接入」里填上。")
    for key in [x for x in env if x.upper().startswith("ANTHROPIC_") or x.upper().startswith("CLAUDE_CODE_USE_")
                or x.upper() == "CLAUDE_CODE_OAUTH_TOKEN"]:
        del env[key]
    env["ANTHROPIC_BASE_URL"] = base_url
    if not env_has_key(ai):
        key = secret.get(ai, "ApiKey").strip()
        env[key_variable(base_url)] = key or "local"
    # Claude Code 内部会按“大、中、小”几档去要模型；没有单独指定的档位都用这个条目的模型
    m = (ai.get("Model") or "").strip()
    if m:
        for name in MODEL_VARIABLES:
            env[name] = m
    # 不让它把统计之类的附带请求也发到套餐接口去（那会白白消耗套餐额度）
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"


COMPACT_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"     # 上下文到多大就自己压缩（tokens，它认的最小是 10 万）
EFFORT_ENV = "CLAUDE_CODE_EFFORT_LEVEL"         # 用环境变量、不用 --effort：旧一点的版本不认识那个参数会直接退出


def prepare_env(k, ai, exe, args):
    """启动它要用的环境变量（同 C# Prepare）。启动器是 .cmd/.bat 时先查参数里有没有会被 cmd.exe 再解释一遍的字符。"""
    if stdio_pipe.is_batch(exe) and any(ch in BATCH_UNSAFE for a in args for ch in str(a)):
        raise RuntimeError("路径里有特殊字符（& | < > ^ % ! 或引号），无法安全地传给这个启动脚本。请把 Claude Code 的位置改成 claude.exe 本身。")
    env = dict(os.environ)
    # 工作台如果是从另一个 Claude 会话里被启动的，会继承到那个会话专用的变量。它们不属于用户的配置，不能再往下传
    if stdio_pipe.env_has(env, "CLAUDECODE"):
        for key in [x for x in env if x.upper().startswith("CLAUDE") or x.upper().startswith("ANTHROPIC_")]:
            del env[key]
    # 工作台自己文件夹里的那一份由工作台负责更新，不让它自己在后台更新、也不让它因为“没装在标准位置”而报警
    if is_own(k, exe):
        env["DISABLE_AUTOUPDATER"] = "1"
        env["DISABLE_INSTALLATION_CHECKS"] = "1"
    # 派活给下级要等下级做完才返回，确认框也可能要等用户一会儿：两道时限都放宽到 24 小时（用户另设了的话按用户的）。
    # 这是死时限，中途报进度也续不了；以前是 1 小时，下级做满 1 小时就被停掉、上级只好重派一次（2026-12-19 改）。
    # 等的时候不发请求、不花 token，所以放宽没有额外花费。
    env["MCP_TOOL_TIMEOUT"] = str(TOOL_WAIT_MS)
    env["CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT"] = str(TOOL_WAIT_MS)
    if is_plan(ai):
        apply_plan(ai, env)
    proxy_env.apply(k, ai, env, claude_code=True)     # 这个 AI 单独设了代理的话，交给 Claude Code
    for key, value in _env_pairs(ai).items():
        stdio_pipe.env_set(env, key, value)
    if effort.value(ai):            # 选了思考程度就按选的（盖过“环境变量”里写的）；没选就按环境变量，再没有就是模型的默认
        stdio_pipe.env_set(env, EFFORT_ENV, effort.value(ai))
    # 上下文超过多少就让它自己压缩（AI 接入的「上下文」，见 wp.agents.context.compact_window）。“环境变量”一栏里也写了的
    # （套餐预设常带一行 =1000000，意思只是“用满上限”）：取两个里小的那个。选了“快到上限才压缩”时只按环境变量里写的
    window = _call_optional("context", "compact_window", ai, default=None)
    if window:
        written = next((v for key, v in _env_pairs(ai).items() if key.upper() == COMPACT_ENV), "")
        try:
            written = int(str(written).strip())
        except ValueError:
            written = 0
        stdio_pipe.env_set(env, COMPACT_ENV, str(min(window, written) if written > 0 else window))
    return env


TOOL_WAIT_MS = 24 * 3600 * 1000      # Claude Code 调工作台工具（派活、确认框）最多等多久；比 2^31 毫秒小，它的计时器才不会溢出


def quick(k, ai, exe, *args, timeout=30):
    """运行一条很快就结束的命令（看版本、看登录状态），拿回 (退出码, 输出)。"""
    proxy_env.ready(k, ai)
    env = prepare_env(k, ai, exe, args)
    try:
        done = subprocess.run([exe] + list(args), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, creationflags=stdio_pipe.no_window_flags())
    except subprocess.TimeoutExpired:
        raise RuntimeError("Claude Code 半分钟内没有回应。")
    out = done.stdout.decode("utf-8", errors="replace").strip()
    return done.returncode, out or done.stderr.decode("utf-8", errors="replace").strip()


# ───────────────────────── 一轮对话的准备 ─────────────────────────

def tools_for(agent):
    """按主体的权限，决定交给它哪些内置工具。没有权限的工具根本不出现。"""
    tools = []
    if fence.work_dir_of(agent) is None:
        return tools
    level = fence.files_level(agent)
    if level >= 1:
        tools += ["Read", "Glob", "Grep"]
    if level >= 2:
        tools += ["Edit", "Write", "NotebookEdit"]
    if fence.commands(agent):
        tools += ["Bash", "PowerShell"]
    return tools


def workspace(k, agent):
    """它干活的文件夹：有看文件的权限就是主体的工作目录，否则给一个专属的空文件夹（禁区，见 settings）。"""
    wd = fence.work_dir_of(agent)
    return wd if fence.files_level(agent) >= 1 and wd else fence.private_folder(k, agent)


def posix(path) -> str:
    r"""C:\work\x → //c/work/x：Claude Code 权限规则里写绝对路径的方式。"""
    path = str(path)
    if len(path) >= 2 and path[1] == ":":
        return "//" + path[0].lower() + path[2:].replace("\\", "/")
    return path.replace("\\", "/")


def settings(k):
    deny = []

    def block(pattern):
        deny.append(f"Read({pattern})")
        deny.append(f"Edit({pattern})")
    for name in fence.SECRET_NAMES:
        block(f"**/{name}")
        block(f"**/{name}.*")
    for ext in fence.SECRET_EXTENSIONS:
        block(f"**/*{ext}")
    for part in fence.KEY_NAME_PARTS:
        block(f"**/*{part}*")
    # Windows 的“短文件名”别名（.env 的别名是 ENV~1）能绕过上面按名字写的规则，所以带 ~数字 的名字一并拒绝。
    block("**/*~[0-9]*")
    # 工作台自己的禁区和服务器的密钥文件：工作目录把它们包在里面时，里面的东西照样碰不到
    for path, _ in fence.fenced_folders(k):
        block(posix(path) + "/**")
    for file in fence.fenced_files(k):
        block(posix(file))
    # 每一条命令都要来问，包括它自认为“只读”的命令
    return {"permissions": {"deny": deny, "ask": ["Bash", "PowerShell"]}}


def mcp_config(k, agent, cwd):
    """交给它的外部服务（MCP）：({"mcpServers": {...}}, {名字: 服务})。"""
    out, by_name = {}, {}
    for index, s in enumerate(mcp.servers_for(k, agent), 1):
        name = "".join(ch for ch in (s.get("Name") or "") if ord(ch) < 128 and (ch.isalnum() or ch in "-_"))
        # “workpanel” 这个名字留给工作台自己的工具通道（见 tool_relay），用户的服务不能占用
        if not name or name.lower() in (n.lower() for n in by_name) or name.lower() == tool_relay.SERVER_NAME:
            name = f"server{index}"
        if s.get("Transport") == "http":
            entry = {"type": "http", "url": (s.get("Url") or "").strip()}
            headers = mcp.parse_pairs(secret.get(s, "Headers"), ":")
            if headers:
                entry["headers"] = headers
        else:
            # npx 这类命令在 Windows 上其实是 .cmd 脚本，要经 cmd 启动
            program = stdio_pipe.resolve(s.get("Command"), cwd) or (s.get("Command") or "").strip()
            args = list(s.get("Args") or [])
            if stdio_pipe.is_batch(program):
                args = ["/c", program] + args
                program = "cmd"
            entry = {"command": program, "args": args}
            env = mcp.parse_pairs(secret.get(s, "Env"), "=")
            if env:
                entry["env"] = env
        out[name] = entry
        by_name[name] = s
    return {"mcpServers": out}, by_name


def _optional(module, name):
    """另一块（AI 引擎、团队、服务器）里的函数；那一块还没有、或没有这个函数时返回 None。"""
    try:
        mod = importlib.import_module("wp.agents." + module)
    except ModuleNotFoundError as e:
        if e.name in ("wp.agents", "wp.agents." + module):
            return None
        raise
    return getattr(mod, name, None)


def _call_optional(module, name, *args, default=""):
    fn = _optional(module, name)
    if fn is None:
        return default
    try:
        return fn(*args)
    except Exception:       # 别人那一块的函数调法对不上、或者出错：这一段说明不写，不耽误这一轮
        return default


def unreviewed(k, agent, ctx):
    """上级验收打开时，它还没验收的下级（“「甲」、「乙」”）；没有就是空字符串。"""
    fn = _optional("runner", "unreviewed")
    if fn is not None:
        try:
            return fn(k, agent, ctx) or ""
        except TypeError:
            pass
    job = getattr(ctx, "job", None)
    if job is None or not hasattr(job, "unreviewed"):
        return ""
    names = []
    for item in job.unreviewed(agent) or []:
        sub = model.find_agent(k, item.get("sub")) if isinstance(item, dict) else None
        if sub is not None and f"「{sub.get('Name')}」" not in names:
            names.append(f"「{sub.get('Name')}」")
    return "、".join(names)


def role_text(k, agent, tools, cwd):
    prefix = tool_relay.TOOL_PREFIX
    lines = [f"你现在接入了用户的个人 AI 工作台，在这里的名字是「{agent.get('Name')}」。"]
    if (agent.get("Role") or "").strip():
        lines.append("用户给你的职责是：" + agent["Role"].strip())
    boss = _call_optional("org", "parent", k, agent, default=None)
    if boss:
        lines.append(f"你的上级是「{boss.get('Name')}」，它或用户都可能给你布置任务。")
    rules = _call_optional("knowledge", "rules_brief", k, agent, prefix) or ""      # 用户定的规范：放在最前面
    if rules.strip():
        lines.append(rules.strip())
    team = _call_optional("runner", "team_note", k, agent, prefix) or ""
    if team.strip():
        lines.append(team.rstrip())
    servers = _call_optional("server_tools", "brief", k, agent, prefix) or ""
    panel = _call_optional("panel_tools", "brief", k, agent, prefix) or ""
    know = _call_optional("knowledge", "brief", k, agent, prefix) or ""         # 它自己的知识点框架（工具经自带通道给它）
    if not tools:
        lines.append("在这里你只能对话，不能读写文件或运行命令。" if not (servers + panel + know).strip()
                     else "在这里你不能读写用户电脑上的文件，也不能在用户电脑上运行命令。")
        if fence.work_dir_of(agent) is None and (fence.files_level(agent) >= 1 or fence.commands(agent)):
            # 权限开了、工作目录没选：说清楚缺的是哪一样，免得它（和用户）以为是权限没生效
            lines.append("原因：用户已经给你开了" + ("操作文件" if fence.files_level(agent) >= 1 else "") +
                         ("和" if fence.files_level(agent) >= 1 and fence.commands(agent) else "") +
                         ("运行命令" if fence.commands(agent) else "") +
                         "的权限，但还没有给你选工作目录（或者选的文件夹已经不在了），没有工作目录时这些工具都不会给你。"
                         "需要这些工具时，请直接告诉用户：到「AI 团队」→「AI 明细」→「工作目录」给你选一个文件夹，改好后重新交代一次就行。")
    elif agent.get("FullLocal"):
        lines.append(f"工作台的限制：你的文件工具（Read、Edit 等）只能访问工作目录 {cwd} 里的文件，密钥类文件（.env、.pem 等）除外；"
                     "命令不受这个限制。" + FULL_LOCAL_NOTE)
    else:
        lines.append(f"工作台的限制：你只能访问工作目录 {cwd} 里的文件，密钥类文件（.env、.pem 等）除外。"
                     "修改文件、运行命令、使用外部服务前，用户可能需要先确认；被拒绝后不要重复尝试，直接告诉用户。")
    if tools:
        source = _call_optional("runner", "source_note", k, agent, cwd) or ""
        if source.strip():
            lines.append(source.strip())
    if servers.strip():
        lines.append(servers.strip())
    if panel.strip():
        lines.append(panel.strip())
    arch = _call_optional("panel_tools_arch", "project_brief", k, agent, prefix) or ""     # 它所在项目的架构图和挂的资料
    if arch.strip():
        lines.append(arch.strip())
    if know.strip():
        lines.append(know.strip())
    summary = _call_optional("context", "summary_section", k, agent, model.find_ai(k, agent.get("AiId")))     # 省 token 时：更早的对话的摘要
    if summary.strip():
        lines.append(summary.strip())
    lines.append("请用用户使用的语言回答。")
    return "\n".join(lines)


def user_message(content):
    """每条消息带上编号：新一点的版本会报告这条消息排队了、开始处理了、处理完了（command_lifecycle）。"""
    return {"type": "user", "uuid": str(uuid.uuid4()), "message": {"role": "user", "content": content},
            "parent_tool_use_id": None, "session_id": ""}


def with_attachments(text, atts):
    """
    用户附上的文件、图片（wp.agents.attachments 做好的）：图片作为图片块（和 Claude 接口的写法一样），
    文字文件的内容、别的文件的位置接在话后面。没有附件就还是原来那段文字。
    """
    if not atts:
        return text
    attaching = importlib.import_module("wp.agents.attachments")
    blocks = [{"type": "text", "text": text}] if (text or "").strip() else []
    for p in attaching.parts(atts):
        if p.get("type") == "image":
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": p.get("media_type") or "image/png", "data": p["data"]}})
        else:
            blocks.append({"type": "text", "text": p.get("text") or ""})
    return blocks


def interrupt_message():
    return {"type": "control_request", "request_id": uuid.uuid4().hex, "request": {"subtype": "interrupt"}}


def friendly(detail, kind="", plan=None):
    """把它的报错变成用户能看懂的话。plan：套餐模式下是套餐接口的主机名，否则为 None（用的是 Claude 账号）。"""
    detail = (detail or "").strip()
    if "unknown option" in detail.lower():
        return "这台电脑上的 Claude Code 版本太旧，不认识工作台需要的启动参数。请把 Claude Code 升级到最新版再试。\n" + clip(detail, 300)
    who = plan or "Claude"
    if kind == "rate_limit":
        return (f"已达到 {who} 套餐的用量上限，或请求太频繁：" if plan else "已达到 Claude 的用量上限，或请求太频繁：") + clip(detail, 400)
    if kind in ("billing_error", "account_on_hold"):
        return (f"{who} 的套餐或账号状态有问题：" if plan else "Claude 账号的付费或状态有问题：") + clip(detail, 400)
    if kind in ("overloaded", "server_error"):
        return f"{who} 的服务暂时不可用：" + clip(detail, 400)
    return (f"Claude Code 报告（接口：{who}）：" if plan else "Claude Code 报告：") + clip(detail, 600)


def clip(s, limit):
    s = (s or "").replace("\r", "").replace("\n", " ").strip()
    return s[:limit] + "…" if len(s) > limit else s


def _task_mode(ctx):
    """上级给这件事定了只带之前的摘要（summary）或不带之前的内容（none）。"""
    live = getattr(ctx, "live", None)
    return getattr(live, "history", "") in ("summary", "none")


def ai_client_usage(u):
    """它结果里的 usage（Claude 的写法）→ {"Input", "Cached", "Output", "Reasoning"}，见 wp.agents.usage。"""
    return importlib.import_module("wp.connect.ai_client").claude_usage(u)


def s_(v) -> str:
    return v if isinstance(v, str) else ""


# ───────────────────────── 一轮对话 ─────────────────────────

def _safe(k, on_event):
    def emit(kind, data=None):
        if on_event is None:
            return
        try:
            on_event(kind, data)
        except Exception:
            import sys
            k.report(sys.exc_info(), "显示 Claude Code 的进展")
    return emit


def run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=None):
    """
    把一条消息交给由 Claude Code 驱动的主体，等它干完。返回 {"text": 它最后说的话, "error": 出错的说明（没出错是空的）}，
    被用户停止时还有 "cancelled": True。进展通过 on_event(种类, 内容) 报告：
        "text" 一段回答（逐字）、"thinking" 一段思考、"tool" 一个操作（一行字）、"status" 一行说明、
        "tool_result" {"tool": 那一行, "line": 加上结果后的一行, "result", "is_error"}、"break" 接下来的回答另起一个气泡。
    from_agent：上级派活时的上级（会在话前面写清楚是谁交代的）。
    """
    emit = _safe(k, on_event)
    if from_agent is None:
        from_agent = getattr(ctx, "from_agent", None)       # 引擎的 RunContext：把这件事交下来的上级
    # 省 token（AI 接入里选的，见 wp.agents.context）：不接着它自己的会话，每次开新的，最近几轮原话写在话前面
    lean = bool(_call_optional("context", "lean", ai, default=False))
    # 上级让它这件事只带之前的摘要 / 不带之前的内容：这件事单独开新会话做，它原来的会话不动（见 wp.agents.context）
    lean = lean or _task_mode(ctx)
    resume = (agent.get("AcpSessionId") or "") if agent.get("AcpSessionAi") == ai.get("Id") and not lean else ""
    try:
        try:
            return _turn(k, agent, ai, prompt, ctx, emit, from_agent, resume)
        except Exception as e:
            if not getattr(e, "session_lost", False) or not resume:
                raise
            agent["AcpSessionId"] = ""
            emit("status", "（Claude Code 那边找不到之前的会话了，这次从头开始，它不记得之前聊过的内容。）")
            return _turn(k, agent, ai, prompt, ctx, emit, from_agent, "")
    except CancelledError:
        return {"text": "", "error": "已停止", "cancelled": True}
    except Exception as e:
        if getattr(e, "session_lost", False):
            return {"text": "", "error": "Claude Code 找不到之前的会话了。"}
        return {"text": "", "error": str(e) or type(e).__name__}


def _turn(k, agent, ai, prompt, ctx, emit, from_agent, resume):
    cancel = confirm.cancel_of(ctx) or threading.Event()
    exe = locate(k, ai) or locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    cwd = workspace(k, agent)
    lead = ""
    if not resume and (_call_optional("context", "lean", ai, default=False) or _task_mode(ctx)):
        # 要在写它的说明（role.txt，里面有进展摘要）之前：到了该整理的时候，先把更早的对话整理进摘要
        lead = importlib.import_module("wp.agents.context").prompt_prefix(k, agent, ai, cancel, getattr(ctx, "live", None))
    own = fence.work_dir_of(agent)
    # 工作目录本身就在禁区里面的话，它什么都碰不了，干脆说清楚（给没有文件权限的主体准备的那个空文件夹除外）
    if own and own.lower() == cwd.lower() and fence.fence_of(k, cwd):
        raise RuntimeError("这个主体的工作目录在工作台自己的程序或数据文件夹里，那里的东西 AI 一律不能碰。"
                           "请到「AI 团队」里给它换一个工作目录（可以是包含它们的上一级文件夹）。")

    # 长内容都写进临时文件再把文件名传过去：不受命令行长度和转义的限制，令牌也不会出现在进程的命令行里
    temp = Path(store.data_dir()) / "tmp" / ("cc-" + uuid.uuid4().hex)
    temp.mkdir(parents=True, exist_ok=True)
    rt = _rt(k)
    process = None
    pipe = None
    relay_entry = None
    turn_gone = threading.Event()        # 这一轮不再要结果了（结束、被停止、Claude Code 退出）：开着的确认框作废
    waiting = {}                         # 交过去了、它还没开始看的插话：uuid → note
    held = []                            # 从引擎那里取来了、还没交过去的插话
    turn = None
    try:
        tools = tools_for(agent)
        mcp_cfg, by_name = mcp_config(k, agent, cwd)
        # 工作台自己的工具（团队、服务器、面板）：通过工作台自带的通道交给它，这一轮结束通道就关
        if tool_relay.tools_for(k, agent, ctx):
            relay_entry = tool_relay.open_session(k, agent, ctx, gone=turn_gone)
            mcp_cfg["mcpServers"][tool_relay.SERVER_NAME] = {key: relay_entry[key] for key in ("command", "args", "env")}
        (temp / "settings.json").write_text(json.dumps(settings(k), ensure_ascii=False), encoding="utf-8")
        (temp / "role.txt").write_text(role_text(k, agent, tools, cwd), encoding="utf-8")
        args = ["-p", "--output-format", "stream-json", "--input-format", "stream-json", "--verbose", "--include-partial-messages",
                "--permission-prompt-tool", "stdio",        # 需要许可的操作都来问工作台
                "--restricted", "--strict-mcp-config",      # 文件操作限制在工作目录内；不读用户和项目里的设置文件
                "--settings", str(temp / "settings.json"),
                "--append-system-prompt-file", str(temp / "role.txt"),
                "--tools", ",".join(tools)]
        if by_name or relay_entry:
            (temp / "mcp.json").write_text(json.dumps(mcp_cfg, ensure_ascii=False), encoding="utf-8")
            args += ["--mcp-config", str(temp / "mcp.json")]
        if (ai.get("Model") or "").strip():
            args += ["--model", ai["Model"].strip()]
        if resume:
            args += ["--resume", resume]

        proxy_env.ready(k, ai)
        env = prepare_env(k, ai, exe, args)
        if cancel.is_set():
            raise CancelledError()
        try:
            process = subprocess.Popen([exe] + args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, creationflags=stdio_pipe.no_window_flags())
        except OSError as e:
            raise RuntimeError(f"启动 Claude Code 失败：{e.strerror or e}") from e
        with rt["lock"]:
            rt["alive"].add(process)
        pipe = stdio_pipe.Pipe(process, "claude-code", tail_limit=6000)
        inbox = queue.Queue()
        pipe.listen(inbox.put, lambda reason: inbox.put(None))

        def send(message):
            """往它的输入里写：只排进写的队里，不等写完（读它输出的这头绝不能等写）。"""
            return pipe.send(message)

        # 第一条也不等它写完就开始读：交下来的任务可能很长，它一启动就往外输出的话，同样会互相等着。
        first = f"【上级「{from_agent.get('Name')}」交给你的任务】\n{prompt}" if from_agent else prompt
        first = lead + first
        send(user_message(with_attachments(first, getattr(ctx, "attachments", None))))

        service = plan_host(ai) if is_plan(ai) else "Claude"
        turn = claude_turn.Turn(k, agent, ctx, cwd, by_name, service, relay_entry, turn_gone, emit, send)

        progress = False       # 它会报告处理进度（command_lifecycle）
        busy = True            # 它正在处理某一段（第一条消息一发出去就算）
        asked = set()          # 已经为它请过“停下”的打断
        result = None
        cut_last = False       # 最后那一段是被用户打断的
        reminders = 0
        stop_asked = False
        kill_at = None
        slow_noted = False

        def stop_for(note):
            """请它停下：只是排进写的队里，不等写完。"""
            if not note["interrupt"] or id(note) in asked:
                return
            asked.add(id(note))
            turn.cutting = True
            send(interrupt_message())

        def pass_notes():
            # 用户已经点了停止：攒着的不再交过去（它会马上接着处理），留着，最后说清楚没送到
            if cancel.is_set() or not held:
                return
            batch = list(held)
            held.clear()
            for note in batch:
                message = user_message(note["text"])
                waiting[message["uuid"]] = note
                stop_for(note)
                send(message)

        def arrived():
            if progress:
                pass_notes()
            else:
                for note in held:
                    stop_for(note)

        def done():
            return not busy and not waiting and not held

        while True:
            try:
                message = inbox.get(timeout=0.2)
            except queue.Empty:
                message = ""
            # 用户点“停止”：先请它自己收尾，三秒后还没停就强制结束。交过去的插话还排着队时直接结束（“停下”会让它马上接着处理那句话）
            if cancel.is_set() and not stop_asked:
                stop_asked = True
                turn_gone.set()
                turn.abandon_all()
                if waiting:
                    stdio_pipe.kill_tree(process)
                else:
                    send(interrupt_message())
                    kill_at = time.monotonic() + 3
            if kill_at is not None and time.monotonic() > kill_at:
                kill_at = None
                stdio_pipe.kill_tree(process)
            if not slow_noted and pipe.writer.stuck_for() > SLOW_WRITE and not turn_gone.is_set():
                slow_noted = True
                emit("status", f"（工作台要交给 Claude Code 的话，{SLOW_WRITE} 秒了还没送进去：它那边可能卡住了。可以再等一会儿，或者按「停止」。）")
            if not cancel.is_set():
                fresh = steering.take(ctx)
                if fresh:
                    held.extend(fresh)
                    arrived()
            if message == "":
                continue
            if message is None:
                break               # 它退出了

            if s_(message.get("type")) == "command_lifecycle":
                progress = True
                state = s_(message.get("state"))
                if state == "started":
                    if not busy:
                        turn.cutting = False       # 新的一段开始了：之前那个“停下”落了空
                    busy = True
                if state != "queued":
                    seen = waiting.pop(s_(message.get("command_uuid")), None)
                    if seen is not None:
                        if state == "cancelled":
                            steering.lost(ctx, [seen], "Claude Code 把它取消了", emit)
                        else:
                            steering.delivered(ctx, [seen], emit)
                if held:
                    pass_notes()
                # 交过去的话被它取消了、又没有别的事：不等了（它闲着，不会再有结果）
                if result is not None and done():
                    break
                continue

            r = turn.handle(message)
            if r is None:
                continue
            result = r
            # 这一段真实用了多少（插过话时只算最后一段）：见 wp.agents.usage
            used = ai_client_usage(r.get("usage"))
            if used:
                if isinstance(r.get("num_turns"), int):
                    used["Requests"] = r["num_turns"]       # 它这一段发了几次请求
                emit("usage", used)
            busy = False
            cut_last = turn.cutting and s_(r.get("subtype")) == "error_during_execution"
            turn.cutting = False
            if not cancel.is_set():
                fresh = steering.take(ctx)
                if fresh:
                    held.extend(fresh)
                    arrived()
            # 上级验收：交下去的事还有汇报没验收就要结束了，提醒它（最多三次，再不验收就照实说明）
            names = ""
            if done() and not cancel.is_set() and r.get("is_error") is not True:
                names = unreviewed(k, agent, ctx)
            if names:
                if reminders < 3:
                    reminders += 1
                    emit("status", f"（工作台提醒它：{names}的汇报还没有验收）")
                    turn.next_segment(False)
                    busy = True
                    reminder = _call_optional("runner", "reminder", names, tool_relay.TOOL_PREFIX) or (
                        f"【工作台提醒】{names}已经把交给它的事汇报给你了，你还没有验收。请逐个认真检查：合格就用 "
                        f"{tool_relay.TOOL_PREFIX}accept_report 验收通过，不合格就用 {tool_relay.TOOL_PREFIX}send_back 打回并写清楚哪里不行。"
                        "都验收了，再给出你的最终答复。")
                    send(user_message(reminder))
                    continue
                emit("status", f"（提醒了 3 次，它还是没有验收{names}的汇报就结束了。需要的话请让它接着检查。）")
            # 没有要接着处理的插话，或者用户点了“停止”：这一轮完了
            if done() or cancel.is_set():
                break
            # 还有：这一段到此为止，接下来的回答另起一个气泡
            if r.get("is_error") is True and not cut_last:
                detail = turn.error_text or s_(r.get("result")) or "；".join(
                    e for e in (r.get("errors") or []) if isinstance(e, str) and e)
                emit("status", "（这一段没有做完：" + clip(detail or "Claude Code 没有说原因", 300) + "。接着处理你插的话。）")
            turn.next_segment(cut_last)
            if not progress and held:
                notes = list(held)
                held.clear()
                # 这里可以等写完：一段刚结束，它闲着在读输入（读的线程也一直在读，不会互相卡住）
                try:
                    if not send(user_message("\n\n".join(n["text"] for n in notes))).wait(SLOW_WRITE):
                        raise TimeoutError()
                except Exception:
                    held[:0] = notes
                    break
                busy = True
                steering.delivered(ctx, notes, emit)

        # 这一轮到此为止：还开着的确认框作废，晚到的许可请求不再答（它的输入马上就关了）
        turn_gone.set()
        turn.abandon_all()
        pipe.writer.close()
        try:
            process.wait(5)
        except subprocess.TimeoutExpired:
            stdio_pipe.kill_tree(process)
        if cancel.is_set():
            raise CancelledError()

        error_text = pipe.stderr_text()
        if result is None:
            raise RuntimeError(friendly(error_text or "Claude Code 没有给出结果就退出了。"))
        errors = [e for e in (result.get("errors") or []) if isinstance(e, str) and e]
        if any("no conversation found" in e.lower() for e in errors):
            raise SessionLost("Claude Code 找不到之前的会话了。")
        result_text = s_(result.get("result"))
        if turn.auth_failed or result_text.lower().startswith("not logged in"):
            raise RuntimeError(
                f"{plan_host(ai)} 没有接受这个套餐密钥。请到「设置 → AI 接入」选中「{ai.get('Name')}」检查：套餐有专用的密钥，"
                "和按量计费的密钥不通用，国内版和国际版也不通用。" if is_plan(ai) else NOT_LOGGED_IN)

        # 记下它那边的会话编号，下一轮接着聊
        session = s_(result.get("session_id"))
        if session and not _task_mode(ctx):         # 单独开的新会话只管这件事，不顶替它原来的会话
            agent["AcpSessionId"] = session
            agent["AcpSessionAi"] = ai.get("Id")
            store.save(k)

        # 最后那一段是用户“打断”停下的（它的插话没能接着处理）：不当成出错
        if result.get("is_error") is True and not cut_last:
            detail = turn.error_text or result_text or "；".join(errors) or error_text
            raise RuntimeError(friendly(detail, turn.error_kind, plan_host(ai) if is_plan(ai) else None))

        subtype = s_(result.get("subtype"))
        note = ("（Claude Code 这一轮已经连续操作了太多步，先停下了。需要的话请让它继续。）" if subtype == "error_max_turns"
                else "（达到了设定的花费上限，Claude Code 停下了。）" if subtype == "error_max_budget_usd"
                else "（模型拒绝了这次请求）" if s_(result.get("stop_reason")) == "refusal" else None)
        if note:
            emit("status", note)
        final = turn.last_text or result_text
        if not final and note is None and not cut_last:
            emit("status", "（Claude Code 没有返回文字）")
        return {"text": final, "error": ""}
    finally:
        leftovers = list(waiting.values()) + held
        waiting.clear()
        held.clear()
        steering.back(ctx, leftovers, emit)
        turn_gone.set()
        if turn is not None:
            turn.abandon_all()
        if relay_entry is not None:
            tool_relay.close_session(k, relay_entry)       # 这一轮的口令作废
        if process is not None:
            if process.poll() is None:
                stdio_pipe.kill_tree(process)
            with rt["lock"]:
                rt["alive"].discard(process)
        shutil.rmtree(temp, ignore_errors=True)


# ───────────────────────── 设置页用（实现在 claude_setup） ─────────────────────────

def simple(k, ai, prompt, system="", cancel=None, agent=None, timeout=600):
    """
    发一段话、拿回一段文字（整理进展摘要用，见 wp.agents.context）：不给任何工具，不接着谁的会话。
    在这个主体的专属空文件夹里开。出错抛 RuntimeError，停下抛 CancelledError。
    """
    exe = locate(k, ai) or locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    cancel = cancel or threading.Event()
    temp = Path(store.data_dir()) / "tmp" / ("cc-" + uuid.uuid4().hex)
    temp.mkdir(parents=True, exist_ok=True)
    rt = _rt(k)
    process = None
    try:
        (temp / "settings.json").write_text(json.dumps(settings(k), ensure_ascii=False), encoding="utf-8")
        (temp / "role.txt").write_text(system or "", encoding="utf-8")
        args = ["-p", "--output-format", "json", "--strict-mcp-config", "--settings", str(temp / "settings.json"),
                "--append-system-prompt-file", str(temp / "role.txt"), "--tools", ""]
        if (ai.get("Model") or "").strip():
            args += ["--model", ai["Model"].strip()]
        proxy_env.ready(k, ai)
        env = prepare_env(k, ai, exe, args)
        cwd = fence.private_folder(k, agent) if agent else str(temp)
        try:
            process = subprocess.Popen([exe] + args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, creationflags=stdio_pipe.no_window_flags())
        except OSError as e:
            raise RuntimeError(f"启动 Claude Code 失败：{e.strerror or e}") from e
        with rt["lock"]:
            rt["alive"].add(process)
        box = {}

        def talk():
            try:
                box["out"] = process.communicate(prompt.encode("utf-8"))
            except Exception as e:      # 被停下时管道断了
                box["error"] = e
        worker = threading.Thread(target=talk, name="claude-simple", daemon=True)
        worker.start()
        end = time.monotonic() + timeout
        while worker.is_alive():
            worker.join(0.2)
            if cancel.is_set() or time.monotonic() > end:
                stdio_pipe.kill_tree(process)
                worker.join(5)
                if cancel.is_set():
                    raise CancelledError()
                raise RuntimeError("Claude Code 太久没有回应。")
        out, err = box.get("out") or (b"", b"")
        result = None
        for line in out.decode("utf-8", errors="replace").splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("type") == "result":
                result = m
        if result is None:
            raise RuntimeError("Claude Code 没有给出结果：" + clip(err.decode("utf-8", errors="replace") or out.decode("utf-8", errors="replace"), 300))
        text = s_(result.get("result"))
        if result.get("is_error"):
            raise RuntimeError(clip(text or s_(result.get("subtype")) or "出错了", 300))
        return text
    finally:
        if process is not None:
            with rt["lock"]:
                rt["alive"].discard(process)
        shutil.rmtree(temp, ignore_errors=True)


def test(k, ai):
    """不发任何消息、不花用量：只看程序在不在、是什么版本、登录了没有。返回 (ok, 说明)。套餐模式会真的问一句。"""
    from wp.connect import claude_setup
    return claude_setup.test(k, ai)


def login(k, ai):
    """打开 Claude Code 自己的登录窗口。整个登录在它和浏览器之间完成，工作台看不到账号和密码。"""
    from wp.connect import claude_setup
    return claude_setup.login(k, ai)


def install(k, report, cancel=None, proxy=""):
    """让工作台自己的文件夹里有一份最新的官方程序（见 installer）。返回 {"changed", "path", "summary"}。"""
    from wp.connect import installer
    return installer.install(k, report, cancel, proxy)
