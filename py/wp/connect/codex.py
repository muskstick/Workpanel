"""
用 OpenAI 官方的 Codex 程序驱动一个主体（2026-12-06 加的）：用 ChatGPT 账号登录，花的是 Codex 的额度，不需要 API 密钥。

做法：每轮对话启动一次未经改动的官方程序（codex app-server），用它公开的 JSON-RPC 接口（标准输入输出，一行一条）和它对话。
Codex 在这里只负责“想”：它自带的动手能力（运行命令、改文件的 apply_patch、看图、浏览器、操作电脑、插件、记忆、子智能体……）
全部关掉或拒绝，交给它的工具就是工作台自己的那一套（和普通接口的模型一模一样：读写文件、运行命令、派活、服务器、面板、
外部服务）。它要用工具时把调用交回工作台（item/tool/call），工作台走和别的 AI 完全一样的闸门——
工作目录、禁区、密钥文件、确认框、备份、记录——再把结果（文字和图片）交回去。

三层把关，都不靠提示词：
 - 启动参数关掉它自带的功能（DISABLED），网页搜索关掉；
 - 会话设成只读沙箱、从不请求批准（approvalPolicy=never）：剩下关不掉的 apply_patch 在它那边就被拒绝，什么都写不了；
   万一有别的批准请求过来，工作台一律拒绝；
 - 真正干活的工具由工作台执行，权限照主体的设置，和普通 AI 一样。

记忆：每轮开一个新的、不存盘的会话（ephemeral），把工作台里的聊天记录（文字和最近的图片）原样放进去，再交这一轮的话——
它记得的就是会话框里看得到的，和普通接口的模型一样；工具清单、权限每轮都是最新的。

账号：用工作台自己的一个文件夹当它的设置文件夹（CODEX_HOME = 数据文件夹\\codex-home），不读、不改你自己 Codex 的设置、
插件、记忆和会话。第一次要在那里登录一次 ChatGPT 账号（登录由 Codex 自己打开浏览器完成，工作台看不到、也不保存账号和密码）。

正在跑的程序放在 k.runtime["codex"]["alive"]，工作台退出时 kill_all 一并结束。
"""
import importlib
import json
import os
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import CancelledError
from pathlib import Path

from wp.connect import effort, fence, proxy_env, steering, stdio_pipe
from wp.core import model, secret, store

NOT_FOUND = ("在这台电脑上没有找到 Codex 程序。请先安装 OpenAI 的 Codex（桌面版或命令行版都行），"
             "或者到「设置 → AI 接入」选中这个条目，填上 codex.exe 的位置。")
NOT_LOGGED_IN = ("工作台里的 Codex 还没有登录 ChatGPT 账号。请到「设置 → AI 接入」选中它，点“登录 ChatGPT 账号…”，"
                 "在打开的浏览器里登录后再试。（工作台用自己的一份 Codex 设置，和你平时用的 Codex 分开，所以要单独登录一次。）")
# 它自带的、会自己动手（或者绕过工作台把关）的功能：全部关掉
DISABLED = ("shell_tool", "unified_exec", "view_image", "apps", "plugins", "remote_plugin", "memories", "multi_agent",
            "multi_agent_v2", "goals", "computer_use", "browser_use", "browser_use_external", "browser_use_full_cdp_access",
            "in_app_browser", "image_generation", "hooks", "tool_suggest", "skill_search", "skill_mcp_dependency_install",
            "workspace_dependencies", "worktrees", "realtime_conversation", "shell_snapshot", "sleep_tool")
# agents.enabled=false：新版 Codex 自己的子智能体（spawn_agent 那一组“协作”工具）关掉——派活用工作台自己的 delegate_task。
# include_permissions_instructions=false：它自己会在每次请求里加一段“sandbox_mode 是 read-only，只能读文件”。那只管它自带的工具（这里都关了，
# 开会话时 sandbox 也故意是 read-only，免得它自带的改文件功能绕过工作台），可模型会当成自己什么都改不了，明明有工作台的 write_file 也不用。
CONFIG = ('web_search="disabled"', 'history.persistence="none"', "check_for_update_on_startup=false", "agents.enabled=false",
          "include_permissions_instructions=false")
# 新版 Codex（0.17x 起）给模型列表里的模型都用“代码模式”（Code Mode）：工具不再一个一个交给模型，模型写一小段 JavaScript，
# 在单独的 codex-code-mode-host 里运行（全新的 V8 隔离环境：没有 Node、不能读写文件、不能联网），程序里只能通过 tools.xxx(...)
# 调用工具——也就是工作台交给它的那些（照样走 item/tool/call、照样把关），外加被拒绝的 apply_patch 和查时间之类无害的几个。
# 所以 code_mode_host 不关；关了的话这些模型一个工具都用不了（Codex 会“关上门”，不会绕过去）。
PARALLEL = {"delegate_task", "send_back", "ask_peer"}      # 几件互不相干的事交给几位下级、同时找几个人商量：可以同时进行
STARTUP_TIMEOUT = 90         # 启动、登录检查、开会话：这么久没回应就算它卡住了
KILL_AFTER = 3               # 用户点“停止”：先请它停，这么多秒还没停就强制结束
CODEX_NOTE = ("【工作台说明】你在这里能用的只有工作台交给你的这些工具（见工具清单）。Codex 自带的运行命令、apply_patch 改文件等功能"
              "在这里都关掉了，调用会被拒绝：要改文件请用 edit_file 或 write_file，要运行命令请用 run_command（清单里有它们时）。"
              "工具清单里没有的事就是用户没有给你这项权限，请直接告诉用户。"
              "Codex 自己的沙箱（sandbox_mode）是只读的：那只管 Codex 自带的那些功能，工作台的工具不受它限制。"
              "你能不能改文件、能不能运行命令，只看上面工作台说的和工具清单：清单里有 write_file / edit_file / run_command，就是可以用，"
              "不用等用户“开放写入权限”。以前的对话或摘要里说过“工作区只读、要开放写入权限”的，是把 Codex 的沙箱当成了工作台的权限，不用再管。"
              "如果你是在 exec 的程序里用 tools.xxx(...) 调用这些工具：读图片文件、下级汇报里附的图片，结果里会有单独一行以 "
              "data:image/ 开头的图片地址——要看这张图，就把那一行交给 image(...)；不要用 text(...) 把它输出，那样只会得到一长串字符。")


class RpcError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _rt(k):
    return k.runtime.setdefault("codex", {"alive": set(), "lock": threading.Lock()})


def kill_all(k):
    """工作台要退出了：结束所有还在跑的 Codex 程序。"""
    rt = _rt(k)
    with rt["lock"]:
        alive = list(rt["alive"])
        rt["alive"].clear()
    for p in alive:
        stdio_pipe.kill_tree(p)


def s_(v) -> str:
    return v if isinstance(v, str) else ""


def clip(s, limit):
    s = (s or "").replace("\r", "").replace("\n", " ").strip()
    return s[:limit] + "…" if len(s) > limit else s


# ───────────────────────── 找程序、准备环境 ─────────────────────────

APP_FAMILY = "OpenAI.Codex_2p2nqsd0c76g0"     # Codex 桌面版（应用商店那种安装方式）的包名，换版本也不变


def app_exe():
    """
    Codex 桌面版里自带的 codex.exe。它随桌面版一起自动更新，通常是这台电脑上最新的一份——
    OpenAI 给 ChatGPT 账号开放哪些模型和程序的版本有关（旧版本拿不到新模型），所以优先用它。
    桌面版装在 C:\\Program Files\\WindowsApps 下一个带版本号的文件夹里，那个文件夹不让列目录、每次更新名字都变，
    所以直接问 Windows 它现在装在哪（GetPackagesByPackageFamily / GetPackagePathByFullName）。没装桌面版返回 None。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32")
        count, size = ctypes.c_uint32(0), ctypes.c_uint32(0)
        k32.GetPackagesByPackageFamily(APP_FAMILY, ctypes.byref(count), None, ctypes.byref(size), None)
        if count.value == 0:
            return None
        names = (wintypes.LPWSTR * count.value)()
        buffer = ctypes.create_unicode_buffer(max(1, size.value))
        if k32.GetPackagesByPackageFamily(APP_FAMILY, ctypes.byref(count), names, ctypes.byref(size), buffer) != 0:
            return None
        for i in range(count.value):
            length = ctypes.c_uint32(0)
            k32.GetPackagePathByFullName(names[i], ctypes.byref(length), None)
            path = ctypes.create_unicode_buffer(max(1, length.value))
            if k32.GetPackagePathByFullName(names[i], ctypes.byref(length), path) != 0:
                continue
            exe = os.path.join(path.value, "app", "resources", "codex.exe")
            if os.path.isfile(exe):
                return exe
    except Exception:
        return None
    return None


def _candidates():
    """自动查找的顺序：Codex 桌面版自带的（最新）→ PATH 里的 → 老的独立安装位置 → npm 装的命令行版。"""
    local = os.environ.get("LOCALAPPDATA") or ""
    roaming = os.environ.get("APPDATA") or ""
    found = [app_exe() or "", shutil.which("codex.exe") or "", shutil.which("codex") or ""]
    if local:
        found.append(os.path.join(local, "Programs", "OpenAI", "Codex", "bin", "codex.exe"))
    if roaming:
        found.append(os.path.join(roaming, "npm", "codex.cmd"))
    return [p for p in found if p]


def locate(k, ai, refresh=False):
    """codex 程序在哪里：用户填了位置就用填的（填的不对返回 None），否则自动找（见 _candidates；exe 优先于 npm 的 codex.cmd）。"""
    typed = ((ai or {}).get("Command") or "").strip().strip('"')
    if typed:
        full = stdio_pipe.resolve(typed, None) or typed
        return full if os.path.isfile(full) else None
    exes = [p for p in _candidates() if os.path.isfile(p)]
    exes.sort(key=lambda p: 0 if p.lower().endswith(".exe") else 1)        # 稳定排序：同是 exe 时保持上面的先后
    return exes[0] if exes else None


def where(k, ai):
    """现在用的是哪一份：“typed”你填的、“app”桌面版自带的、“other”别处装的；找不到 None。"""
    found = locate(k, ai)
    if not found:
        return None
    if ((ai or {}).get("Command") or "").strip():
        return "typed"
    app = app_exe()
    return "app" if app and os.path.normcase(app) == os.path.normcase(found) else "other"


def home(k) -> str:
    """工作台给 Codex 用的设置文件夹（登录信息由 Codex 自己存在这里）。在数据文件夹里，AI 的工具碰不到。"""
    path = Path(store.data_dir()) / "codex-home"
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def _env_pairs(ai):
    out = {}
    for line in (secret.get(ai, "Env") or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            if key.strip():
                out[key.strip()] = value.strip()
    return out


def prepare_env(k, ai):
    env = dict(os.environ)
    # 工作台如果是从别的 Codex / Claude 会话里启动的，会继承那边专用的变量；API 密钥变量会让它不用 ChatGPT 账号，一并去掉
    for key in [x for x in env if x.upper().startswith("CODEX_") or x.upper() in ("OPENAI_API_KEY", "OPENAI_BASE_URL")]:
        del env[key]
    env["CODEX_HOME"] = home(k)
    proxy_env.apply(k, ai, env)          # 这个 AI 单独设了代理的话，交给 Codex
    for key, value in _env_pairs(ai).items():
        if key.upper() != "CODEX_HOME":
            stdio_pipe.env_set(env, key, value)
    return env


def extra_args(ai):
    """用户（或测试）另加的启动参数：Args 是一串参数，或者一行字。"""
    raw = (ai or {}).get("Args") or []
    if isinstance(raw, str):
        return shlex.split(raw, posix=False)
    return [str(a) for a in raw if str(a).strip()]


def command(exe, args):
    """npm 装的 codex.cmd 要经 cmd 启动。"""
    if stdio_pipe.is_batch(exe):
        if any(ch in '&|<>^%!"\r\n' for a in args for ch in str(a)):
            raise RuntimeError("启动参数里有特殊字符，没法安全地交给 codex.cmd。请把 Codex 的位置改成 codex.exe 本身。")
        return ["cmd", "/c", exe] + list(args)
    return [exe] + list(args)


def server_args(ai):
    args = ["app-server"]
    for feature in DISABLED:
        args += ["--disable", feature]
    for kv in CONFIG:
        args += ["-c", kv]
    # 上下文超过多少就自己压缩（默认 15 万；主体自己、上级可以另定，见 wp.agents.context）。它一轮里每用一次工具都把整段再发一遍
    window = importlib.import_module("wp.agents.context").compact_window(ai)
    if window:
        args += ["-c", f"model_auto_compact_token_limit={window}"]
    return args + extra_args(ai)


def quick(k, ai, exe, *args, timeout=30):
    """运行一条很快就结束的命令（看版本、看登录状态），拿回 (退出码, 输出)。"""
    proxy_env.ready(k, ai)
    env = prepare_env(k, ai)
    try:
        done = subprocess.run(command(exe, list(args)), env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, creationflags=stdio_pipe.no_window_flags())
    except subprocess.TimeoutExpired:
        raise RuntimeError("Codex 半分钟内没有回应。")
    out = done.stdout.decode("utf-8", errors="replace").strip()
    err = done.stderr.decode("utf-8", errors="replace").strip()
    lines = [x for x in (out + "\n" + err).splitlines() if x.strip() and not x.startswith("WARNING:")]
    return done.returncode, "\n".join(lines).strip()


# ───────────────────────── 和它说话（JSON-RPC） ─────────────────────────

class Rpc:
    """一行一条的 JSON-RPC。读在 stdio_pipe 的线程上：回复交给等着的人，别的（通知、它来问的事）放进 inbox。"""

    def __init__(self, pipe):
        self.pipe = pipe
        self.inbox = queue.Queue()
        self._next = 0
        self._lock = threading.Lock()
        self._waiting = {}
        self.closed = threading.Event()
        pipe.listen(self._on_message, self._on_closed)

    def _on_message(self, m):
        if "method" not in m and "id" in m:
            with self._lock:
                slot = self._waiting.pop(m.get("id"), None)
            if slot is not None:
                slot["answer"] = m
                slot["event"].set()
            return
        self.inbox.put(m)

    def _on_closed(self, reason):
        self.closed.set()
        with self._lock:
            slots = list(self._waiting.values())
            self._waiting.clear()
        for slot in slots:
            slot["answer"] = {"error": {"message": "Codex 退出了：" + clip(reason, 600)}}
            slot["event"].set()
        self.inbox.put(None)

    def request(self, method, params=None):
        """发一个请求，不等回复。返回一个 slot：slot["event"] 设上时 slot["answer"] 就是回复。"""
        with self._lock:
            self._next += 1
            rid = self._next
            slot = {"event": threading.Event(), "answer": None, "id": rid, "method": method}
            self._waiting[rid] = slot
        message = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            message["params"] = params
        self.pipe.send(message)
        return slot

    @staticmethod
    def result(slot):
        answer = slot["answer"] or {}
        if "error" in answer:
            e = answer.get("error") or {}
            raise RpcError(s_(e.get("message")) or json.dumps(e, ensure_ascii=False), e.get("code"))
        return answer.get("result")

    def call(self, method, params=None, timeout=STARTUP_TIMEOUT, cancel=None):
        slot = self.request(method, params)
        end = time.monotonic() + timeout
        while not slot["event"].wait(0.1):
            if cancel is not None and cancel.is_set():
                raise CancelledError()
            if time.monotonic() > end:
                raise RpcError(f"Codex {timeout} 秒内没有回应（{method}）。")
        return self.result(slot)

    def notify(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.pipe.send(message)

    def respond(self, rid, result=None, error=None):
        message = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            message["error"] = {"code": -32000, "message": error}
        else:
            message["result"] = result if result is not None else {}
        self.pipe.send(message)


# ───────────────────────── 交给它的东西 ─────────────────────────

def _runner():
    return importlib.import_module("wp.agents.runner")


def _tools():
    return importlib.import_module("wp.agents.tools")


def tool_specs(defs):
    """工作台的工具 → Codex 的“客户端工具”（不藏起来，直接给模型看）。"""
    out = []
    for d in defs:
        schema = d.get("parameters") or {"type": "object", "properties": {}}
        out.append({"type": "function", "name": d["name"], "description": d.get("description") or "",
                    "inputSchema": schema, "deferLoading": False})
    return out


def _image_url(part):
    return f"data:{part.get('media_type') or 'image/png'};base64,{part.get('data') or ''}"


def user_input(content):
    """聊天记录里的一条用户消息（文字，或文字 + 图片的片段）→ 这一轮交给它的输入。"""
    if isinstance(content, list):
        out = []
        for p in content:
            if p.get("type") == "image":
                out.append({"type": "image", "url": _image_url(p)})
            elif (p.get("text") or "").strip():
                out.append({"type": "text", "text": p["text"]})
        return out or [{"type": "text", "text": "（空消息）"}]
    return [{"type": "text", "text": content or "（空消息）"}]


def history_items(turns):
    """以前的聊天记录 → Responses 的消息（放进新会话里，让它记得之前聊过什么）。"""
    items = []
    for role, content in turns:
        if role == "user":
            parts = []
            for p in (content if isinstance(content, list) else [{"type": "text", "text": content}]):
                if p.get("type") == "image":
                    parts.append({"type": "input_image", "image_url": _image_url(p)})
                elif (p.get("text") or "").strip():
                    parts.append({"type": "input_text", "text": p["text"]})
            if parts:
                items.append({"type": "message", "role": "user", "content": parts})
        elif role == "assistant":
            text = content if isinstance(content, str) else "\n".join(p.get("text", "") for p in content if p.get("type") == "text")
            if text.strip():
                items.append({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]})
    return items


def instructions(k, agent, defs):
    runner = _runner()
    text = runner.system_prompt(k, agent, defs)
    return text.rstrip() + "\n" + (CODEX_NOTE if defs else "你在这里只能对话，不能读写文件、运行命令或使用别的工具。")


def workspace(k, agent):
    """它的“当前文件夹”：主体的工作目录，没有的话给一个专属的空文件夹（它自己什么都不碰，只是要有一个）。"""
    return fence.work_dir_of(agent) or fence.private_folder(k, agent)


def friendly(error):
    """它报的错 → 用户能看懂的话。"""
    error = error or {}
    message = s_(error.get("message")) or "Codex 没有说原因"
    info = error.get("codexErrorInfo")
    kind = info if isinstance(info, str) else (next(iter(info)) if isinstance(info, dict) and info else "")
    if kind == "usageLimitExceeded":
        return "Codex 的额度用完了（你 ChatGPT 账号里的 Codex 用量到了上限），等额度重置后再试：" + clip(message, 300)
    if kind == "rateLimitExceeded":
        return "请求太频繁，Codex 让稍后再试：" + clip(message, 300)
    if kind == "unauthorized":
        return "ChatGPT 账号的登录失效了。请到「设置 → AI 接入」选中这个 Codex，点“登录 ChatGPT 账号…”重新登录。"
    if kind in ("serverOverloaded", "internalServerError"):
        return "Codex 的服务暂时不可用：" + clip(message, 300)
    if kind == "contextWindowExceeded":
        return "对话太长，超出了模型一次能看的长度。可以清空这个主体的会话，或者把要点重新交代一遍。"
    if kind in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected"):
        return "连不上 OpenAI 的服务（这台电脑可能需要代理，可以在这个 AI 的“代理”一栏里填）：" + clip(message, 300)
    return "Codex 报告：" + clip(message, 600)


# ───────────────────────── 一轮对话 ─────────────────────────

def _safe(k, on_event):
    def emit(kind, data=None):
        if on_event is None:
            return None
        try:
            return on_event(kind, data)
        except Exception:
            k.report(sys.exc_info(), "显示 Codex 的进展")
            return None
    return emit


def run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=None):
    """
    把一条消息交给由 Codex 驱动的主体，等它干完。返回 {"text": 它最后说的话, "error": 出错的说明（没出错是空的）}，
    被用户停止时还有 "cancelled": True。进展通过 on_event(种类, 内容) 报告（和 claude_code.run_turn 一样）。
    """
    emit = _safe(k, on_event)
    try:
        return _turn(k, agent, ai, prompt, ctx, emit)
    except CancelledError:
        return {"text": "", "error": "已停止", "cancelled": True}
    except Exception as e:
        if getattr(e, "stopped", False) or (getattr(ctx, "cancel", None) is not None and ctx.cancel.is_set()):
            return {"text": "", "error": "已停止", "cancelled": True}
        return {"text": "", "error": str(e) or type(e).__name__}


class _Turn:
    """一轮进行中的状态：它说的话、它要用的工具、插话、停止。"""

    def __init__(self, k, agent, ai, ctx, emit, rpc, thread_id, names):
        self.k, self.agent, self.ai, self.ctx, self.emit, self.rpc = k, agent, ai, ctx, emit, rpc
        self.thread_id = thread_id
        self.names = names                  # 这一轮交给它的工具（别的名字一律不认）
        self.turn_id = ""
        self.last_text = ""
        self.streamed = False
        self.error = None                   # 这一段出的错（turn/completed 里的，或不再重试的 error 通知）
        self.status = ""
        self.gone = threading.Event()       # 这一轮不再要结果了：还在执行的工具作废
        self.one_at_a_time = threading.Lock()
        self.steps = 0
        self.too_many = False
        self.compacted_at = -10.0
        self.requests = 0                   # 这一轮发了几次请求（见 wp.agents.usage）
        self.calls = {}                     # 正在执行的工具：id → 它这一步的停止开关
        self.calls_lock = threading.Lock()

    # ───── 它来问的事 ─────

    def on_request(self, m):
        rid, method = m.get("id"), s_(m.get("method"))
        params = m.get("params") if isinstance(m.get("params"), dict) else {}
        if method == "item/tool/call":
            threading.Thread(target=self._tool_call, args=(rid, params), name="codex-tool", daemon=True).start()
        elif method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            self.rpc.respond(rid, {"decision": "decline"})          # 它自带的动手能力在这里一律不批
        elif method in ("execCommandApproval", "applyPatchApproval"):
            self.rpc.respond(rid, {"decision": "denied"})
        elif method == "mcpServer/elicitation/request":
            self.rpc.respond(rid, {"action": "decline"})
        else:   # 问用户问题（只在它的计划模式里有）、要更多权限、换登录令牌……工作台都不经手
            self.rpc.respond(rid, error="工作台不支持这个请求。")

    def _tool_call(self, rid, params):
        """执行它要用的一个工具：和普通 AI 走同一个闸门（tools.execute_full），结果（文字 + 图片）交回去。"""
        tools = _tools()
        name = s_(params.get("tool"))
        args = params.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError:
                args = None
        if not isinstance(args, dict):
            args = {}
        try:
            line = "🔧 " + tools.describe(self.k, name, args)
        except Exception:
            line = "🔧 使用工具 " + name
        self.emit("tool", line)
        outcome = None
        step = None
        got_lock = False
        try:
            self.steps += 1
            runner = _runner()
            limit, by_boss = runner.steps_for(self.k, self.ctx)        # 0 = 不限；上级给这一件事另外定了就按上级的
            if self.gone.is_set():
                outcome = {"text": "这一轮已经结束或被停止了，没有执行。", "is_error": True, "brief": "已作废（这一轮已结束）"}
            elif name not in self.names:
                outcome = {"text": f"没有授权使用 {name}。如确实需要，请让用户在「AI 团队」里调整你的权限。", "is_error": True, "brief": "未授权"}
            elif limit and self.steps > limit:
                outcome = {"text": f"这一轮已经连续用了 {limit} 次工具，到了用户定的上限，工作台让它先停在这里。", "is_error": True,
                           "brief": "到了工具次数的上限，没有执行"}
                if not self.too_many:
                    self.too_many = (limit, by_boss)
                    self.emit("status", runner.steps_note(limit, by_boss))
                    self.interrupt()
            else:
                if name not in PARALLEL:
                    while not self.one_at_a_time.acquire(timeout=0.2):
                        if self.gone.is_set():
                            break
                    else:
                        got_lock = True
                if name not in PARALLEL and not got_lock:
                    outcome = {"text": "这一轮已经结束或被停止了，没有执行。", "is_error": True, "brief": "已作废（这一轮已结束）"}
                else:
                    step = self.ctx.step() if hasattr(self.ctx, "step") else self.ctx
                    with self.calls_lock:
                        self.calls[rid] = getattr(step, "cancel", None)
                    outcome = tools.execute_full(self.k, self.agent, name, args, step)
        except Exception as e:
            if getattr(e, "stopped", False) or self.gone.is_set() or (step is not None and step.cancel.is_set()):
                outcome = {"text": "用户停止或打断了这一步，操作没有做完（可能一点没做，也可能只做了一部分）。", "is_error": True, "brief": "被打断"}
            else:
                self.k.report(sys.exc_info(), "执行 Codex 要用的工具")
                outcome = {"text": "工作台执行时出错：" + str(e), "is_error": True, "brief": "出错"}
        finally:
            if got_lock:
                self.one_at_a_time.release()
            with self.calls_lock:
                self.calls.pop(rid, None)
            close = getattr(step, "close", None) if step is not None and step is not self.ctx else None
            if close is not None:
                try:
                    close()
                except Exception:
                    pass
        brief = outcome.get("brief") or ("没有成功" if outcome.get("is_error") else "完成")
        self.emit("tool_result", {"tool": line, "line": line + "  →  " + brief, "result": brief, "is_error": bool(outcome.get("is_error"))})
        items = [{"type": "inputText", "text": outcome.get("text") or "（无输出）"}]
        if outcome.get("images"):
            attaching = importlib.import_module("wp.agents.attachments")
            for p in attaching.parts(outcome["images"]):
                if p.get("type") == "image":
                    items.append({"type": "inputImage", "imageUrl": _image_url(p)})
        if not self.rpc.closed.is_set():
            self.rpc.respond(rid, {"contentItems": items, "success": not outcome.get("is_error")})

    def cut_calls(self):
        """用户“打断”：正在执行的工具（确认框、命令、交下去的任务）跟着停。"""
        with self.calls_lock:
            events = [e for e in self.calls.values() if e is not None]
        for e in events:
            e.set()

    # ───── 它说的话、它的进展 ─────

    def on_notification(self, m):
        method = s_(m.get("method"))
        params = m.get("params") if isinstance(m.get("params"), dict) else {}
        if params.get("threadId") not in (None, self.thread_id):
            return None
        if method == "item/agentMessage/delta":
            delta = s_(params.get("delta"))
            if delta:
                self.streamed = True
                self.emit("text", delta)
        elif method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
            if model.cfg(self.k).get("ShowThinking", True):
                self.emit("thinking", s_(params.get("delta")))
        elif method == "item/reasoning/summaryPartAdded":
            # 思考摘要的第二段起，和上一段之间空一行（第一段前面不空）
            if model.cfg(self.k).get("ShowThinking", True) and (params.get("summaryIndex") or 0) > 0:
                self.emit("thinking", "\n\n")
        elif method == "item/completed":
            item = params.get("item") if isinstance(params.get("item"), dict) else {}
            if s_(item.get("type")) == "contextCompaction":
                self.compacted()
            elif s_(item.get("type")) == "agentMessage":
                text = s_(item.get("text"))
                if not self.streamed and text:
                    self.emit("text", text)
                if text.strip():
                    self.last_text = text
                self.streamed = False
                self.emit("break", None)
        elif method == "error":
            error = params.get("error") if isinstance(params.get("error"), dict) else {}
            if params.get("willRetry"):
                self.emit("status", "（Codex 的服务暂时没有回应，正在重试…）")
            else:
                self.error = error
        elif method == "thread/compacted":        # 旧版 Codex 的说法（新版是上面的 contextCompaction）
            self.compacted()
        elif method == "thread/tokenUsage/updated":
            # 这个会话到现在一共用了多少（每一轮都是新开的会话，所以就是这一轮的）：见 wp.agents.usage
            total = (params.get("tokenUsage") or {}).get("total") if isinstance(params.get("tokenUsage"), dict) else None
            if isinstance(total, dict) and isinstance(total.get("inputTokens"), int):
                self.requests += 1              # 它每回一次（每次请求）报一次
                self.emit("usage", {"Input": total["inputTokens"], "Cached": total.get("cachedInputTokens"),
                                    "Output": total.get("outputTokens") or 0, "Reasoning": total.get("reasoningOutputTokens") or 0,
                                    "Requests": self.requests})
        elif method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            if turn.get("id"):
                self.turn_id = turn["id"]
        elif method == "turn/completed":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            if turn.get("id") and self.turn_id and turn["id"] != self.turn_id:
                return None
            self.status = s_(turn.get("status"))
            if turn.get("error"):
                self.error = turn["error"]
            return "completed"
        return None

    def compacted(self):
        """Codex 自己把这次的上下文压缩了一次（一轮里干得太久、装不下了）：会话里记一行。同一次的两种通知只记一次。"""
        now = time.monotonic()
        if now - self.compacted_at < 5:
            return
        self.compacted_at = now
        self.emit("status", "（Codex 的上下文快满了，它自己把这一轮前面的内容压缩成了摘要，接着往下做。之前的细节它可能只记得个大概。）")

    def start(self, items):
        """开始新的一段（这一轮的第一段，或插话 / 提醒之后的下一段）。"""
        self.status = ""
        self.error = None
        self.streamed = False
        self.too_many = False
        params = {"threadId": self.thread_id, "input": items}
        if effort.value(self.ai):
            params["effort"] = effort.value(self.ai)        # 用户在「AI 接入」里选的思考程度；没选就用模型自己的默认
        result = self.rpc.call("turn/start", params, cancel=None)
        turn = (result or {}).get("turn") or {}
        self.turn_id = s_(turn.get("id")) or self.turn_id

    def interrupt(self):
        if self.turn_id and not self.rpc.closed.is_set():
            self.rpc.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id})


def _turn(k, agent, ai, prompt, ctx, emit):
    cancel = getattr(ctx, "cancel", None) or threading.Event()
    exe = locate(k, ai)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    runner = _runner()
    tools = _tools()
    cwd = workspace(k, agent)
    # 授权给它的外部服务先连上，它们的工具才会出现在清单里（和普通 AI 一样）
    ensure = getattr(runner, "_ensure_mcp", None)
    if ensure is not None:
        ensure(k, agent, ctx)
    defs = tools.definitions(k, agent, ctx) or []
    names = {d["name"] for d in defs}
    # 省 token（AI 接入里选的，见 wp.agents.context）：只原样带最近几轮，更早的写成进展摘要放进它的说明里
    turns = runner._history(agent, importlib.import_module("wp.agents.context").prepare(k, agent, ai, cancel, getattr(ctx, "live", None)))
    if turns and turns[-1][0] == "user":
        earlier, current = turns[:-1], turns[-1][1]
    else:
        earlier, current = turns, prompt

    if cancel.is_set():
        raise CancelledError()
    process, pipe, rpc = _launch(k, ai, exe, cwd)
    turn = None
    held = []           # 用户插的话：这一段结束后交给它
    try:
        _hello(rpc, pipe, cancel)
        params = {"cwd": cwd, "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": True,
                  "developerInstructions": instructions(k, agent, defs), "dynamicTools": tool_specs(defs)}
        if (ai.get("Model") or "").strip():
            params["model"] = ai["Model"].strip()
        try:
            started = rpc.call("thread/start", params, cancel=cancel) or {}
        except RpcError as e:
            raise RuntimeError("Codex 没能开始对话（这台电脑上的 Codex 版本可能太旧或太新，和工作台对不上）：" + clip(str(e), 400)) from e
        thread_id = s_((started.get("thread") or {}).get("id"))
        if not thread_id:
            raise RuntimeError("Codex 没能开始对话（没有给出会话编号）。")
        items = history_items(earlier)
        if items:
            rpc.call("thread/inject_items", {"threadId": thread_id, "items": items}, cancel=cancel)

        turn = _Turn(k, agent, ai, ctx, emit, rpc, thread_id, names)
        turn.start(user_input(current))
        stop_asked_at = None
        reminders = 0
        while True:
            try:
                message = rpc.inbox.get(timeout=0.2)
            except queue.Empty:
                message = ""
            # 用户点“停止”：请它停下，几秒后还没停就强制结束
            if cancel.is_set():
                if stop_asked_at is None:
                    stop_asked_at = time.monotonic()
                    turn.gone.set()
                    turn.cut_calls()
                    turn.interrupt()
                elif time.monotonic() - stop_asked_at > KILL_AFTER:
                    stdio_pipe.kill_tree(process)
                    raise CancelledError()
            else:
                fresh = steering.take(ctx)
                if fresh:
                    _steer(turn, fresh, held, emit, ctx)
            if message == "":
                continue
            if message is None:
                if cancel.is_set():
                    raise CancelledError()
                raise RuntimeError("Codex 意外退出了：" + clip(pipe.tail(), 600))
            if "id" in message and "method" in message:
                turn.on_request(message)
                continue
            if turn.on_notification(message) != "completed":
                continue
            # 这一段结束了
            if cancel.is_set():
                raise CancelledError()
            if turn.status == "failed" or (turn.error and turn.status != "interrupted"):
                if not held:
                    raise RuntimeError(friendly(turn.error))
                emit("status", "（这一段没有做完：" + clip(friendly(turn.error), 300) + "。接着处理你插的话。）")
            fresh = steering.take(ctx)
            if fresh:
                held.extend(fresh)
            if held:
                notes = list(held)
                held.clear()
                emit("break", None)
                turn.steps = 0          # 用户插了话：方向变了，工具次数重新算（和直接接入的模型一样）
                turn.start([{"type": "text", "text": steering.wrap(notes, stopped=turn.status == "interrupted")}])
                steering.delivered(ctx, notes, emit)
                continue
            if turn.too_many:
                break
            # 上级验收：交下去的事还有汇报没验收就要结束了，提醒它（最多三次）
            names_left = runner.unreviewed(k, agent, ctx) if turn.status == "completed" else ""
            if names_left:
                if reminders < 3:
                    reminders += 1
                    emit("status", f"（工作台提醒它：{names_left}的汇报还没有验收）")
                    emit("break", None)
                    turn.start([{"type": "text", "text": runner.reminder(names_left, "")}])
                    continue
                emit("status", f"（提醒了 3 次，它还是没有验收{names_left}的汇报就结束了。需要的话请让它接着检查。）")
            break
        if not turn.last_text and turn.status == "completed":
            emit("status", "（Codex 没有返回文字）")
        text = turn.last_text
        if turn.too_many and getattr(ctx, "from_agent", None) is not None:
            text += runner.steps_report(k, *turn.too_many)      # 替上级干活时被拦下了：让上级知道没做完
        return {"text": text, "error": ""}
    finally:
        if turn is not None:
            turn.gone.set()
            turn.cut_calls()
        steering.back(ctx, held, emit)
        _close(k, process, pipe)


def simple(k, ai, prompt, system="", cancel=None, agent=None, timeout=600):
    """
    发一段话、拿回一段文字（整理进展摘要用，见 wp.agents.context）：不给工作台的工具，它自带的动手能力照样一律不批。
    在这个主体的专属空文件夹里开（没给主体就是工作台给 Codex 的设置文件夹，只读）。出错抛 RuntimeError，停下抛 CancelledError。
    """
    exe = locate(k, ai) or locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    cancel = cancel or threading.Event()
    cwd = fence.private_folder(k, agent) if agent else home(k)
    process, pipe, rpc = _launch(k, ai, exe, cwd)
    try:
        _hello(rpc, pipe, cancel)
        params = {"cwd": cwd, "approvalPolicy": "never", "sandbox": "read-only", "ephemeral": True,
                  "developerInstructions": system or ""}
        if (ai.get("Model") or "").strip():
            params["model"] = ai["Model"].strip()
        started = rpc.call("thread/start", params, cancel=cancel) or {}
        thread_id = s_((started.get("thread") or {}).get("id"))
        if not thread_id:
            raise RuntimeError("Codex 没能开始对话（没有给出会话编号）。")
        turn = _Turn(k, agent or {}, ai, None, lambda kind, data: None, rpc, thread_id, set())
        turn.start([{"type": "text", "text": prompt}])
        end = time.monotonic() + timeout
        while True:
            if cancel.is_set():
                raise CancelledError()
            if time.monotonic() > end:
                raise RuntimeError("Codex 太久没有回应。")
            try:
                message = rpc.inbox.get(timeout=0.2)
            except queue.Empty:
                continue
            if message is None:
                raise RuntimeError("Codex 意外退出了：" + clip(pipe.tail(), 600))
            if "id" in message and "method" in message:
                turn.on_request(message)
                continue
            if turn.on_notification(message) == "completed":
                break
        if turn.status == "failed" or (turn.error and turn.status != "completed"):
            raise RuntimeError(friendly(turn.error))
        return turn.last_text
    finally:
        _close(k, process, pipe)


def _launch(k, ai, exe, cwd):
    """启动 codex app-server，返回 (进程, 管道, Rpc)。"""
    proxy_env.ready(k, ai)
    env = prepare_env(k, ai)
    try:
        process = subprocess.Popen(command(exe, server_args(ai)), cwd=cwd, env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=stdio_pipe.no_window_flags())
    except OSError as e:
        raise RuntimeError(f"启动 Codex 失败：{e.strerror or e}") from e
    rt = _rt(k)
    with rt["lock"]:
        rt["alive"].add(process)
    pipe = stdio_pipe.Pipe(process, "codex", tail_limit=6000)
    return process, pipe, Rpc(pipe)


def _hello(rpc, pipe, cancel):
    """握手，并确认工作台这一份 Codex 登录了（用的是 ChatGPT 账号时）。"""
    try:
        rpc.call("initialize", {"clientInfo": {"name": "workpanel", "title": "Workpanel", "version": "1.0"},
                                "capabilities": {"experimentalApi": True}}, cancel=cancel)
    except RpcError as e:
        raise RuntimeError("Codex 没有正常启动：" + clip(str(e) + " " + pipe.tail(), 600)) from e
    rpc.notify("initialized")
    account = rpc.call("account/read", {"refreshToken": False}, cancel=cancel) or {}
    if account.get("requiresOpenaiAuth") and not account.get("account"):
        raise RuntimeError(NOT_LOGGED_IN)
    return account


def _close(k, process, pipe):
    try:
        pipe.writer.close()
    except Exception:
        pass
    if process.poll() is None:
        stdio_pipe.kill_tree(process)
    rt = _rt(k)
    with rt["lock"]:
        rt["alive"].discard(process)


def _steer(turn, notes, held, emit, ctx):
    """用户在它干活时插的话：普通插话直接交给正在进行的这一段（turn/steer）；“打断并发送”先请它停下，停了再交。"""
    if any(n["interrupt"] for n in notes):
        held.extend(notes)
        turn.cut_calls()
        turn.interrupt()
        return
    if not turn.turn_id:
        held.extend(notes)
        return
    slot = turn.rpc.request("turn/steer", {"threadId": turn.thread_id, "expectedTurnId": turn.turn_id,
                                           "input": [{"type": "text", "text": steering.wrap(notes)}]})

    def settle():
        if not slot["event"].wait(30):
            return
        try:
            turn.rpc.result(slot)
            turn.steps = 0              # 用户插了话：工具次数重新算
            steering.delivered(ctx, notes, emit)
        except Exception:
            held.extend(notes)          # 这一段刚好结束了：等下一段开始时交给它
    threading.Thread(target=settle, name="codex-steer", daemon=True).start()


# ───────────────────────── 设置页用 ─────────────────────────

def test(k, ai):
    """不发任何消息、不花额度：只看程序在不在、是什么版本、工作台这一份登录了没有。返回 (ok, 说明)。"""
    exe = locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    _, version = quick(k, ai, exe, "--version")
    _, status = quick(k, ai, exe, "login", "status")
    logged_in = "logged in" in status.lower() and "not logged in" not in status.lower()
    head = f"找到了 Codex（{clip(version, 60)}）\n位置：{exe}\n"
    if logged_in:
        how = "用 ChatGPT 账号" if "chatgpt" in status.lower() else clip(status, 80)
        return True, head + f"已登录（{how}）。接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。用的是你 ChatGPT 账号里的 Codex 额度。"
    return False, head + ("还没有登录。点“登录 ChatGPT 账号…”，在打开的窗口和浏览器里登录，然后再点一次“测试连接”。"
                          "（工作台用自己的一份 Codex 设置，和你平时用的 Codex 分开，所以要单独登录一次。）")


def models(k, ai, cancel=None):
    """
    问 Codex 这个账号能用哪些模型（只是查询，不花额度）。返回 [{"id", "name", "description", "default"}]。
    没登录时抛出 NOT_LOGGED_IN。
    """
    exe = locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    cancel = cancel or threading.Event()
    process, pipe, rpc = _launch(k, ai, exe, home(k))
    try:
        _hello(rpc, pipe, cancel)
        out, cursor = [], None
        for _ in range(10):
            page = rpc.call("model/list", {"limit": 100, "includeHidden": False, **({"cursor": cursor} if cursor else {})},
                            cancel=cancel) or {}
            for m in page.get("data") or []:
                if isinstance(m, dict) and not m.get("hidden"):
                    out.append({"id": s_(m.get("model")) or s_(m.get("id")), "name": s_(m.get("displayName")),
                                "description": s_(m.get("description")), "default": bool(m.get("isDefault")),
                                "effort": s_(m.get("defaultReasoningEffort"))})        # 不选思考程度时它用哪一档
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return out
    finally:
        _close(k, process, pipe)


def login(k, ai):
    """打开 Codex 自己的登录窗口（看得见的命令行窗口，它会打开浏览器）。整个登录在它和浏览器之间完成，工作台看不到账号和密码。"""
    exe = locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(NOT_FOUND)
    proxy_env.ready(k, ai)
    env = prepare_env(k, ai)
    subprocess.Popen(command(exe, ["login"]), env=env, cwd=home(k), creationflags=0x00000010)     # CREATE_NEW_CONSOLE
