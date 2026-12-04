"""
在本机启动一个程序，按“一行一条 JSON”跟它收发消息：本机的 MCP 服务、ACP 外部智能体、Claude Code 都是这样（同 C# StdioPipe）。

- 输出在后台线程一直读，每读到一条就交给调用方；**读的循环从不等写**：
  等写的话，对方正卡在往外写时两边会互相卡住（C# 版因此和 Claude Code 卡死过五十分钟）。
- 写也在自己的线程上：send() 只是排进队里马上返回（返回一个可以等的 Pending）；write() 才会等写完。
- 子进程一律不开黑窗口（CREATE_NO_WINDOW），关掉时连同它启动的程序一起结束。

这里只有类和函数，没有会变的全局状态（正在跑的管道由使用它的模块放进 k.runtime）。
"""
import json
import os
import queue
import subprocess
import threading
import time

CREATE_NO_WINDOW = 0x08000000


def no_window_flags() -> int:
    return CREATE_NO_WINDOW if os.name == "nt" else 0


# ───────────────────────── 找程序（同 C# Proc.Resolve；有 wp.connect.proc 就用它的） ─────────────────────────

def resolve(command, work_dir):
    """像命令行那样找程序：命令里带路径就直接用，否则到工作目录和 PATH 里按 .exe/.cmd/.bat 等后缀找。找不到返回 None。"""
    try:
        from wp.connect import proc
        fn = getattr(proc, "resolve", None)
        if fn is not None:
            return fn(command, work_dir)
    except ModuleNotFoundError as e:
        if e.name not in ("wp.connect.proc", "wp.connect"):
            raise
    return local_resolve(command, work_dir)


def local_resolve(command, work_dir):
    command = (command or "").strip().strip('"')
    if not command:
        return None
    if os.path.splitext(command)[1]:
        extensions = [""]
    else:
        extensions = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    if os.path.isabs(command) or "\\" in command or "/" in command:
        folders = [""]
    else:
        folders = [work_dir or ""] + [p for p in (os.environ.get("PATH") or "").split(";") if p]
    for folder in folders:
        for ext in extensions:
            try:
                base = (folder or "").strip().strip('"')
                candidate = os.path.join(base, command + ext)
                if not os.path.isabs(candidate):
                    candidate = os.path.join(work_dir or os.getcwd(), candidate)
                candidate = os.path.abspath(candidate)
                if os.path.isfile(candidate):
                    return candidate
            except (OSError, ValueError):
                pass
    return None


def is_batch(path) -> bool:
    return os.path.splitext(str(path or ""))[1].lower() in (".cmd", ".bat")


# ───────────────────────── 环境变量（Windows 上名字不分大小写） ─────────────────────────

def env_set(env: dict, name: str, value: str):
    for key in [k for k in env if k.upper() == name.upper() and k != name]:
        del env[key]
    env[name] = value


def env_remove(env: dict, name: str):
    for key in [k for k in env if k.upper() == name.upper()]:
        del env[key]


def env_has(env: dict, name: str) -> bool:
    return any(k.upper() == name.upper() for k in env)


def base_env() -> dict:
    env = dict(os.environ)
    # 让 Python 写的程序用 UTF-8 输出，否则中文会乱码
    env_set(env, "PYTHONUTF8", "1")
    env_set(env, "PYTHONIOENCODING", "utf-8")
    return env


# ───────────────────────── 结束程序 ─────────────────────────

def kill_tree(process):
    """连同它启动的程序一起结束（.cmd 启动的 python、npx 启动的 node……）。"""
    if process is None:
        return
    try:
        if process.poll() is not None:
            return
    except Exception:
        pass
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], creationflags=CREATE_NO_WINDOW,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        except Exception:
            pass
    try:
        if process.poll() is None:
            process.kill()
    except Exception:
        pass


# ───────────────────────── 写：排队、在自己的线程上写 ─────────────────────────

class Pending:
    """send() 交回来的“写这一条”的结果：wait(秒) 等它写完（写不进去会抛出原因）。"""

    def __init__(self):
        self.done = threading.Event()
        self.error = None
        self._then = []
        self._lock = threading.Lock()

    def finish(self, error=None):
        with self._lock:
            if self.done.is_set():
                return
            self.error = error
            self.done.set()
            then, self._then = self._then, []
        for fn in then:
            try:
                fn(error)
            except Exception:
                pass

    def then(self, fn):
        """写完（或写不进去）时调用 fn(错误或 None)：在写的线程上调用，里面不能等。已经有结果就马上调用。"""
        with self._lock:
            if not self.done.is_set():
                self._then.append(fn)
                return self
        try:
            fn(self.error)
        except Exception:
            pass
        return self

    def wait(self, timeout=None) -> bool:
        if not self.done.wait(timeout):
            return False
        if self.error is not None:
            raise self.error
        return True

    def ok(self) -> bool:
        return self.done.is_set() and self.error is None


class Writer:
    """往一个流里写的线程。几处同时要写时排队，写出去的先后就是 send 的先后。"""

    def __init__(self, stream, name="writer"):
        self.stream = stream
        self.items = queue.Queue()
        self.closed = False
        self.started_at = None          # 正在写的那一条是什么时候开始写的（看它是不是卡住了）
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)
        self.thread.start()

    def send(self, data: bytes) -> Pending:
        p = Pending()
        if self.closed:
            p.finish(OSError("输入已经关上了"))
            return p
        self.items.put((data, p))
        return p

    def _run(self):
        while True:
            item = self.items.get()
            if item is None:
                break
            data, p = item
            if self.closed:
                p.finish(OSError("输入已经关上了"))
                continue
            self.started_at = time.monotonic()
            error = None
            try:
                self.stream.write(data)
                self.stream.flush()
            except Exception as e:          # 对方已经退出：管道断了
                error = e
                self.closed = True
            finally:
                self.started_at = None
                p.finish(error)
        # 关掉：还排着的一律算没写进去
        while True:
            try:
                item = self.items.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                item[1].finish(OSError("输入已经关上了"))

    def close(self):
        """不再写了：排着的写完（或失败）后关掉流（这是让对方自行收尾退出的标准信号）。不等。"""
        if self.closed:
            return
        self.items.put(None)

        def finish():
            self.thread.join(5)
            self.closed = True
            try:
                self.stream.close()
            except Exception:
                pass
        threading.Thread(target=finish, name="writer-close", daemon=True).start()

    def stuck_for(self) -> float:
        """正在写的那一条已经写了多少秒（没在写就是 0）。"""
        t = self.started_at
        return 0.0 if t is None else time.monotonic() - t


# ───────────────────────── 一个跑着的程序 ─────────────────────────

class Pipe:
    def __init__(self, process, name, tail_limit=4000):
        self.process = process
        self.name = name
        self._tail = []
        self._tail_len = 0
        self._tail_limit = tail_limit
        self._tail_lock = threading.Lock()
        self.writer = Writer(process.stdin, name=f"{name}-stdin")
        self.closed = threading.Event()
        threading.Thread(target=self._read_stderr, name=f"{name}-stderr", daemon=True).start()

    @classmethod
    def start(cls, file, args, work_dir, name, configure=None, env=None, tail_limit=4000):
        """启动 file。configure(env) 再往环境变量里加东西（代理、用户填的变量）。启动不了时抛出说明，name 是给人看的命令。"""
        env = dict(env) if env is not None else base_env()
        if configure is not None:
            configure(env)
        try:
            process = subprocess.Popen([str(file)] + [str(a) for a in (args or [])], cwd=work_dir or None, env=env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       creationflags=no_window_flags())
        except OSError as e:
            raise RuntimeError(f"启动「{name}」失败：{e.strerror or e}") from e
        return cls(process, name, tail_limit)

    def _read_stderr(self):
        try:
            for raw in iter(self.process.stderr.readline, b""):
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                with self._tail_lock:
                    self._tail.append(text)
                    self._tail_len += len(text) + 1
                    while self._tail_len > self._tail_limit and len(self._tail) > 1:
                        self._tail_len -= len(self._tail.pop(0)) + 1
        except Exception:
            pass

    def listen(self, on_message, on_closed):
        """
        开始在后台读。每条消息（dict）交给 on_message（在读的线程上调用，里面不能等写）；
        读到头（程序退出）或读出错时调用一次 on_closed(原因 + 程序最后的输出)。
        """
        def run():
            reason = "程序已退出。"
            try:
                for raw in iter(self.process.stdout.readline, b""):
                    line = raw.strip()
                    if not line or line[:1] not in (b"{", b"["):
                        continue
                    try:
                        message = json.loads(line.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if isinstance(message, dict):
                        try:
                            on_message(message)
                        except Exception:
                            pass        # 处理一条消息出错不能停下读：停下就会和对方互相卡住
            except Exception as e:
                reason = str(e) or reason
            self.closed.set()
            time.sleep(0.05)            # 让错误输出的最后几行先读进来
            try:
                on_closed(reason + self.tail())
            except Exception:
                pass
        threading.Thread(target=run, name=f"{self.name}-stdout", daemon=True).start()

    @staticmethod
    def encode(message) -> bytes:
        return (json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    def send(self, message) -> Pending:
        """不等的写：排进队里马上返回。"""
        return self.writer.send(self.encode(message))

    def write(self, message, timeout=None):
        """等的写。写不进去（对方已经退出）抛出原因；timeout 秒还没写完抛 TimeoutError。"""
        p = self.send(message)
        if not p.wait(timeout):
            raise TimeoutError("写不进去：对方可能卡住了。")

    def tail(self) -> str:
        """程序最后写到错误输出的内容（加在出错说明后面）；没有时是空的。"""
        with self._tail_lock:
            text = "\n".join(self._tail).strip()
        if not text:
            return ""
        return " 程序的输出：" + ("…" + text[-600:] if len(text) > 600 else text)

    def stderr_text(self) -> str:
        with self._tail_lock:
            return "\n".join(self._tail).strip()

    def alive(self) -> bool:
        return self.process.poll() is None

    def close(self, wait_ms=2000):
        """关掉输入（让对方自行收尾退出），最多等 wait_ms 毫秒，还不退出就连同它启动的程序一起结束。不卡调用的线程太久。"""
        self.writer.close()
        try:
            self.process.wait(wait_ms / 1000.0)
        except Exception:
            kill_tree(self.process)
        # 输出不在这里关：读的线程正在读它，关会等那边读完；程序结束后读的线程读到头自己就停了

    def kill(self):
        kill_tree(self.process)
