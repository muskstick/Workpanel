"""
和一台服务器的连接（SSH，用 paramiko）。每台服务器一个，连上之后一直留着（放在 k.runtime["server_links"]），
「服务器」方框里的用量、文件树和 AI 的工具共用它。和 C# 版 Servers/ServerLink.cs 一样。

安全上的两条规矩：
 - 服务器的身份指纹必须是用户确认过的那个（server["HostKey"]），否则不连——在交出密码之前就核对，
   防止连到冒充的机器、把密码交出去；
 - 这里只管“能不能连、怎么读写”，谁可以用哪台服务器、能做到哪一步，由调用的地方按主体的权限检查（见 wp.agents.server_tools）。

所有操作都是“阻塞”的（要等网络）：界面上要放到后台线程里做，结果用 k.ui(...) 送回界面线程。
连接状态（正在连接 / 已连接 / 没有连上……）不存盘，放在 Link 上，用 status(k, server) / connected(k, server) 读；变了就发 k.bus "servers-changed"。
服务器上的文件被工作台改了（写、新建、删、挪、复制）：发 k.bus "server-file-changed"(server_id, path)，正开着它的查看区会刷新。
"""
import base64
import datetime
import hashlib
import os
import socket
import stat as stat_mod
import sys
import threading
import time

from wp.core import model, secret, store
from wp.servers import types

MARK = "@@"
MAX_BACKUP = 64 * 1024 * 1024       # 超过这个大小的文件不备份，也就不允许在工作台里改


# ───────────────────────── 每台服务器一个连接 ─────────────────────────

def _links(k) -> dict:
    return k.runtime.setdefault("server_links", {})


def get(k, server) -> "Link":
    """这台服务器的连接（同一台服务器共用一个；还没连上也会返回，用到时自动连）。"""
    links = _links(k)
    link = links.get(server["Id"])
    if link is None:
        link = links.setdefault(server["Id"], Link(k, server))
    if type(link) is not Link:
        link.__class__ = Link        # 代码重新载入过：旧的连接对象换上新的代码（连接本身不断）
    link.server = server
    return link


def find(k, server_id):
    """已经建立过的连接（没有返回 None，不新建）。"""
    return _links(k).get(server_id)


def drop(k, server):
    """断开并忘掉某台服务器的连接（改了地址、账号，或者删掉它的时候）。"""
    sid = server["Id"] if isinstance(server, dict) else server
    link = _links(k).pop(sid, None)
    if link is not None:
        link.close("已断开")


def dispose_all(k):
    """工作台关闭时：断开所有服务器（wp/app.py 调用）。"""
    links = _links(k)
    all_links = list(links.values())
    links.clear()
    for link in all_links:
        try:
            link.close("已断开")
        except Exception:
            pass


def status(k, server) -> str:
    link = find(k, server["Id"])
    return link.status if link is not None else ""


def connected(k, server) -> bool:
    link = find(k, server["Id"])
    return link is not None and link.is_connected()


def fingerprint(key) -> str:
    """服务器身份指纹（SHA256，Base64 去掉末尾的 =，和 OpenSSH、C# 版写法一样）。"""
    return base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode("ascii").rstrip("=")


# ───────────────────────── 用户在看什么（给 AI 的提示） ─────────────────────────

def watching(k, server_id, folder, file, owner=""):
    """
    记下用户此刻在「服务器」方框里看什么（AI 干活时会被告知，只是提示，不是权限），并通知 k.bus "server-view"。
    server_id 为空表示没在看。owner：是哪个方框记的（方框没了时只清掉自己记的那条）。
    """
    view = {"ServerId": server_id or "", "Folder": folder or "", "File": file or "", "Owner": owner or ""}
    k.runtime["server_view"] = view
    k.bus.emit("server-view", view["ServerId"], view["Folder"], view["File"])
    k.runtime["server_view"] = view         # 上面的通知是同步的：别处订阅的记录不带 owner，这里再记一次


def viewing(k) -> dict:
    return k.runtime.get("server_view") or {"ServerId": "", "Folder": "", "File": ""}


def listen(k):
    """别处直接发的 "server-view" 也记下来（只订阅一次；处理函数每次现找模块，代码重新载入后用的是新的）。"""
    if k.runtime.get("server_view_listening"):
        return
    k.runtime["server_view_listening"] = True

    def remember(server_id="", folder="", file=""):
        old = k.runtime.get("server_view") or {}
        same = (old.get("ServerId"), old.get("Folder"), old.get("File")) == (server_id or "", folder or "", file or "")
        k.runtime["server_view"] = {"ServerId": server_id or "", "Folder": folder or "", "File": file or "",
                                    "Owner": old.get("Owner", "") if same else ""}
    k.bus.on("server-view", remember)


# ───────────────────────── 连接本身 ─────────────────────────

class Link:
    def __init__(self, k, server):
        self.k = k
        self.server = server
        self.id = server["Id"]
        self.transport = None
        self.sftp = None
        self.signature = ""
        self.last_cpu = None
        self.status = ""
        self.connected = False
        self.connecting_lock = threading.Lock()
        self.sftp_lock = threading.RLock()

    # ── 状态 ──

    def is_connected(self) -> bool:
        t, f = self.transport, self.sftp
        try:
            return (t is not None and t.is_active() and t.is_authenticated() and f is not None
                    and not f.get_channel().closed)
        except Exception:
            return False

    def _set(self, status=None, connected=None):
        changed = False
        if status is not None and status != self.status:
            self.status = status
            changed = True
        if connected is not None and connected != self.connected:
            self.connected = connected
            changed = True
        if changed:
            try:
                self.k.bus.emit("servers-changed")
            except Exception:
                pass

    def _changed(self, path):
        try:
            self.k.bus.emit("server-file-changed", self.id, path)
        except Exception:
            pass

    def _signature(self) -> str:
        s = self.server
        return "\n".join(str(x) for x in (s.get("Host"), s.get("Port"), s.get("User"), s.get("Auth"), secret.get(s, "Password"),
                                          s.get("KeyPath"), secret.get(s, "KeyPassphrase"), s.get("HostKey")))

    def _where(self) -> str:
        return f"{(self.server.get('Host') or '').strip()}:{types.port_of(self.server)}"

    # ── 连接 ──

    def connect(self):
        """
        连上服务器（已经连着、设置也没变就什么都不做）。
        指纹没确认过或变了：抛 UnknownHostKey（这时还没有登录，密码没有发出去）。别的失败：抛 ServerError。
        """
        with self.connecting_lock:
            if self.is_connected() and self.signature == self._signature():
                return
            self.close("")
            s = self.server
            problem = types.problem(s)
            if problem:
                raise types.ServerError(f"「{s.get('Name')}」{problem}。请到「设置 → 服务器」里补上。")

            self._set("正在连接…")
            known = s.get("HostKey") or ""
            seen = key_type = None
            sock = transport = sftp = None
            try:
                sock = socket.create_connection(((s.get("Host") or "").strip(), types.port_of(s)), timeout=15)
                import paramiko
                transport = paramiko.Transport(sock)
                transport.banner_timeout = 15
                transport.handshake_timeout = 15
                transport.auth_timeout = 15
                transport.start_client(timeout=15)
                key = transport.get_remote_server_key()
                seen, key_type = fingerprint(key), key.get_name()
                if not known or seen != known:
                    raise types.ServerError("服务器的身份指纹还没有确认")       # 下面换成 UnknownHostKey
                self._login(transport)
                transport.set_keepalive(30)
                sftp = paramiko.SFTPClient.from_transport(transport)
                sftp.get_channel().settimeout(60)
            except Exception as ex:
                for thing in (sftp, transport, sock):
                    try:
                        if thing is not None:
                            thing.close()
                    except Exception:
                        pass
                if seen is not None and seen != known:
                    self._set("等待确认服务器身份", False)
                    raise types.UnknownHostKey(seen, key_type or "", changed=bool(known)) from None
                friendly = self._friendly(ex)
                self._set("没有连上", False)
                raise friendly from ex

            self.transport = transport
            self.sftp = sftp
            self.signature = self._signature()
            self.last_cpu = None
            self._set("已连接", True)

    def _login(self, transport):
        s = self.server
        user = (s.get("User") or "").strip()
        if types.uses_key(s):
            import paramiko
            path = os.path.expandvars((s.get("KeyPath") or "").strip().strip('"'))
            if not os.path.isfile(path):
                raise types.ServerError(f"找不到密钥文件：{path}")
            passphrase = secret.get(s, "KeyPassphrase")
            try:
                key = paramiko.PKey.from_path(path, passphrase.encode("utf-8") if passphrase else None)
            except Exception as ex:
                raise types.ServerError("密钥文件读不了：" + str(ex) +
                                        ("（如果这把密钥设了口令，请把口令也填上）" if not passphrase else "（请检查口令）")) from None
            transport.auth_publickey(user, key)
        else:
            # 有的服务器不开“密码”这种登录方式，而是用“键盘交互”来问密码：fallback=True 两种都试
            transport.auth_password(user, secret.get(s, "Password"), fallback=True)

    def close(self, status=""):
        t, f = self.transport, self.sftp
        self.transport = None
        self.sftp = None
        self.signature = ""
        for thing in (f, t):
            try:
                if thing is not None:
                    thing.close()
            except Exception:
                pass
        if status:
            self._set(status, False)
        else:
            self._set(None, False)

    def disconnect(self):
        self.close("已断开")

    def _friendly(self, ex):
        import paramiko
        where = self._where()
        s = self.server
        if types.is_server_error(ex):
            return ex
        if isinstance(ex, paramiko.AuthenticationException):
            return types.ServerError(
                f"服务器没有接受这把密钥（{where}，用户 {s.get('User')}）。请确认公钥已经加到服务器上、用户名没写错。"
                if types.uses_key(s) else f"用户名或密码不对，服务器拒绝了登录（{where}，用户 {s.get('User')}）。")
        if isinstance(ex, (socket.timeout, TimeoutError)):
            return types.ServerError(f"连接 {where} 超时。请检查地址、端口和网络。")
        if isinstance(ex, paramiko.SSHException):
            return types.ServerError(f"和 {where} 的连接断了：{ex}")
        if isinstance(ex, OSError) and not isinstance(ex, (FileNotFoundError, PermissionError)):
            return types.ServerError(f"连不上 {where}：{getattr(ex, 'strerror', None) or ex}")
        return types.ServerError(f"{where}：{ex}")

    def _do(self, work):
        """做一件事；没连着就先连，连接中途断了就说清楚。"""
        if not self.is_connected():
            self.connect()
        try:
            return work()
        except Exception as ex:
            if types.is_server_error(ex):
                raise
            if not self.is_connected():
                self._set("连接断了", False)
            if isinstance(ex, FileNotFoundError):
                raise types.ServerError("服务器上没有这个文件或文件夹。") from None
            if isinstance(ex, PermissionError):
                raise types.ServerError("服务器不允许这个账号这样做（权限不足）。") from None
            raise self._friendly(ex) from ex

    # ───────────────────────── 文件 ─────────────────────────

    def listdir(self, path):
        """列出一个文件夹：文件夹在前，再按名字排。"""
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                found = []
                resolved = 0
                for a in self.sftp.listdir_attr(path):
                    if a.filename in (".", ".."):
                        continue
                    full = types.combine(path, a.filename)
                    mode = a.st_mode or 0
                    is_link = stat_mod.S_ISLNK(mode)
                    is_dir = stat_mod.S_ISDIR(mode)
                    # 链接（比如 /bin 指向 usr/bin）：看它指向的是不是文件夹，是的话在文件树里同样可以展开
                    if is_link and resolved < 200:
                        resolved += 1
                        try:
                            is_dir = stat_mod.S_ISDIR(self.sftp.stat(full).st_mode or 0)
                        except Exception:
                            pass
                    found.append({"name": a.filename, "path": full, "is_dir": is_dir, "is_link": is_link,
                                  "size": a.st_size or 0, "modified": a.st_mtime or 0})
            found.sort(key=lambda e: (not e["is_dir"], e["name"].upper()))
            return found
        return self._do(work)

    def read(self, path, limit, from_end=False):
        """读一个文件，最多读 limit 个字节。from_end：文件比 limit 大时读结尾那一段（看日志用），否则读开头那一段。"""
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                info = self.sftp.stat(path)
                if stat_mod.S_ISDIR(info.st_mode or 0):
                    raise types.ServerError("这是一个文件夹，不是文件。")
                size = info.st_size or 0
                want = max(0, min(size, int(limit)))
                data = b""
                if want > 0:
                    offset = size - want if from_end and size > want else 0
                    with self.sftp.open(path, "rb") as f:
                        data = b"".join(f.readv([(offset, want)]))
                return {"path": path, "data": data, "size": size, "modified": info.st_mtime or 0, "truncated": size > len(data)}
        return self._do(work)

    def real_path(self, path):
        """
        把路径里的链接都解开，得到文件真正的位置。AI 的工具用它来防止“给密钥文件起个别的名字（链接）绕过检查”。
        这台服务器不让运行命令、解不出来时，原样返回。
        """
        path = types.normalize(path)
        try:
            result = self.run("readlink -f -- " + types.quote(path), 15)
        except Exception as ex:
            if types.is_server_error(ex) and not types.is_unknown_host_key(ex) and self.is_connected():
                return path
            raise
        line = result["output"].replace("\r", "").split("\n")[0].strip()
        return types.normalize(line) if result["exit_code"] == 0 and line.startswith("/") else path

    def exists(self, path) -> bool:
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                try:
                    self.sftp.lstat(path)
                    return True
                except FileNotFoundError:
                    return False
        return self._do(work)

    def write(self, path, data: bytes):
        """写一个文件（整份覆盖，没有就新建）。调用之前该备份的要先备份（save_backup）。"""
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                with self.sftp.open(path, "wb") as f:
                    f.set_pipelined(True)
                    f.write(bytes(data or b""))
        self._do(work)
        self._changed(path)

    # ── 整理文件（用户在文件树上右键做的事） ──

    def mkdir(self, path):
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                self.sftp.mkdir(path)
        self._do(work)
        self._changed(path)

    def delete_file(self, path):
        """删除一个文件（或一个链接本身——它指向的东西不受影响）。"""
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                self.sftp.remove(path)
        self._do(work)
        self._changed(path)

    def delete_folder(self, path):
        """删除一个空文件夹。里面还有东西时服务器会拒绝。"""
        path = types.normalize(path)

        def work():
            with self.sftp_lock:
                self.sftp.rmdir(path)
        self._do(work)
        self._changed(path)

    def move(self, src, dst):
        """
        改名，或者挪到另一个文件夹。目标已经存在时不覆盖，直接失败。
        先用文件通道本身的“改名”；跨硬盘分区时它做不到，再让服务器用 mv 来挪。
        """
        src, dst = types.normalize(src), types.normalize(dst)
        if self.exists(dst):
            raise types.ServerError(f"{dst} 已经存在，没有覆盖它。")

        def work():
            with self.sftp_lock:
                self.sftp.rename(src, dst)
        try:
            self._do(work)
        except Exception as ex:
            if not (types.is_server_error(ex) and self.is_connected()):
                raise
            result = self.run(f"mv -n -- {types.quote(src)} {types.quote(dst)}", 600)
            if result["exit_code"] != 0:
                raise types.ServerError("没能移动：" + (result["error"].strip() or f"服务器返回了 {result['exit_code']}")) from None
        self._changed(src)
        self._changed(dst)

    def copy(self, src, dst):
        """在服务器上复制一个文件或整个文件夹（由服务器自己复制，权限和时间一并保留）。目标已经存在时不覆盖，直接失败。"""
        src, dst = types.normalize(src), types.normalize(dst)
        if self.exists(dst):
            raise types.ServerError(f"{dst} 已经存在，没有覆盖它。")
        result = self.run(f"cp -a -- {types.quote(src)} {types.quote(dst)}", 1800)
        if result["timed_out"]:
            raise types.ServerError("复制用了太长时间，已经停下。目标位置可能留下了只复制了一部分的内容，请检查。")
        if result["exit_code"] != 0:
            raise types.ServerError("没能复制：" + (result["error"].strip() or f"服务器返回了 {result['exit_code']}"))
        self._changed(dst)

    # ───────────────────────── 命令 ─────────────────────────

    def run(self, command, timeout=120, cancel=None):
        """
        运行一条命令，等它结束、超时，或者被叫停（cancel：threading.Event 或返回真假的函数）。
        超时和叫停时会让服务器把这条命令停掉。返回 {"exit_code", "output", "error", "timed_out", "cancelled"}。
        """
        timeout = max(1, min(1800, int(timeout or 120)))

        def stopped():
            if cancel is None:
                return False
            try:
                return cancel.is_set() if hasattr(cancel, "is_set") else bool(cancel())
            except Exception:
                return False

        def work():
            chan = self.transport.open_session(timeout=15)
            out, err = [], []
            timed_out = cancelled = False
            try:
                chan.exec_command(command)
                deadline = time.monotonic() + timeout
                exit_seen = None

                def drain():
                    got = False
                    while chan.recv_ready():
                        out.append(chan.recv(65536))
                        got = True
                    while chan.recv_stderr_ready():
                        err.append(chan.recv_stderr(65536))
                        got = True
                    return got

                while True:
                    got = drain()
                    if chan.exit_status_ready():
                        if chan.eof_received or chan.closed:
                            drain()
                            break
                        exit_seen = exit_seen or time.monotonic()
                        if time.monotonic() - exit_seen > 1.0:       # 服务器没发“输出结束”：不再等
                            drain()
                            break
                    elif chan.closed:
                        drain()
                        break
                    if stopped():
                        cancelled = True
                        break
                    if time.monotonic() > deadline:
                        timed_out = True
                        break
                    if not got:
                        time.sleep(0.01)
                if timed_out or cancelled:
                    _signal(chan, "KILL")
                code = chan.recv_exit_status() if chan.exit_status_ready() else -1
            finally:
                try:
                    chan.close()
                except Exception:
                    pass
            return {"exit_code": code, "output": b"".join(out).decode("utf-8", "replace"),
                    "error": b"".join(err).decode("utf-8", "replace"), "timed_out": timed_out, "cancelled": cancelled}
        return self._do(work)

    # ───────────────────────── 用量 ─────────────────────────

    def stats(self) -> dict:
        """
        读一次 CPU、负载、内存、硬盘。一条命令取回所有数字，都来自 Linux 自带的 /proc 和 df，不需要在服务器上装任何东西。
        CPU 用量要靠前后两次读数相减：刚连上时多读一次，之后和上一次比。
        返回 {"cpu"(None 表示还读不到), "load1", "load5", "load15", "cores", "mem_total", "mem_used", "disk_total",
              "disk_used", "system", "hostname", "mem_percent", "disk_percent", "load_percent"}。
        """
        first = self.last_cpu is None
        command = "; ".join([
            "LC_ALL=C",
            "cat /proc/loadavg", "echo " + MARK,
            "head -n 1 /proc/stat", "echo " + MARK,
            "grep -E '^(MemTotal|MemFree|MemAvailable|Buffers|Cached):' /proc/meminfo", "echo " + MARK,
            "df -P -k / | tail -n 1", "echo " + MARK,
            "nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo", "echo " + MARK,
            "uname -sr", "echo " + MARK,
            "hostname"]) + ("; echo " + MARK + "; sleep 0.5; head -n 1 /proc/stat" if first else "")

        result = self.run(command, 20)
        parts = [p.strip() for p in result["output"].replace("\r", "").split(MARK)]
        if len(parts) < 7:
            raise types.ServerError("读不到这台服务器的用量（它可能不是 Linux，或者这个账号看不了 /proc）。" +
                                    (" " + result["error"].strip() if result["error"].strip() else ""))

        def number(s):
            try:
                return float(s)
            except ValueError:
                return 0.0

        def whole(s):
            try:
                return int(s)
            except ValueError:
                return 0

        def cpu(line):
            f = line.split()
            if len(f) < 5 or f[0] != "cpu":
                return None
            values = [whole(x) for x in f[1:9]]        # user nice system idle iowait irq softirq steal
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            return sum(values), idle

        load = parts[0].split()
        before = cpu(parts[1]) if first else self.last_cpu
        now = cpu(parts[7]) if first and len(parts) > 7 else cpu(parts[1])
        usage = None
        if before and now and now[0] > before[0]:
            usage = max(0.0, min(100.0, 100.0 * (1 - (now[1] - before[1]) / (now[0] - before[0]))))
        if now:
            self.last_cpu = now

        memory = {}
        for line in parts[2].split("\n"):
            f = line.split()
            if len(f) >= 2:
                memory[f[0].rstrip(":")] = whole(f[1]) * 1024
        mem_total = memory.get("MemTotal", 0)
        if "MemAvailable" in memory:
            mem_used = mem_total - memory["MemAvailable"]
        else:
            mem_used = mem_total - memory.get("MemFree", 0) - memory.get("Buffers", 0) - memory.get("Cached", 0)

        disk = parts[3].split()        # 文件系统  总量  已用  可用  百分比  挂载点（单位 KB）
        disk_used = whole(disk[2]) * 1024 if len(disk) > 3 else 0
        disk_free = whole(disk[3]) * 1024 if len(disk) > 3 else 0

        stats = {"cpu": usage,
                 "load1": number(load[0]) if len(load) > 0 else 0.0,
                 "load5": number(load[1]) if len(load) > 1 else 0.0,
                 "load15": number(load[2]) if len(load) > 2 else 0.0,
                 "cores": max(1, whole(parts[4].split("\n")[0].strip())),
                 "mem_total": mem_total, "mem_used": max(0, mem_used),
                 "disk_total": disk_used + disk_free, "disk_used": disk_used,
                 "system": parts[5], "hostname": parts[6]}
        stats["mem_percent"] = types.percent(stats, "mem")
        stats["disk_percent"] = types.percent(stats, "disk")
        stats["load_percent"] = types.percent(stats, "load")
        return stats


def _signal(chan, name):
    """请服务器给这条命令发一个信号（SSH 的 "signal" 请求，尽力而为；之后反正会关掉通道）。"""
    try:
        import paramiko
        from paramiko.common import cMSG_CHANNEL_REQUEST
        m = paramiko.Message()
        m.add_byte(cMSG_CHANNEL_REQUEST)
        m.add_int(chan.remote_chanid)
        m.add_string("signal")
        m.add_boolean(False)
        m.add_string(name)
        chan.transport._send_user_message(m)
    except Exception:
        pass


# ───────────────────────── 界面连接：第一次要用户确认指纹 ─────────────────────────

def connect_confirming(k, server):
    """
    界面上连接服务器的统一入口（C# 的 ServerUi.ConnectAsync）。指纹没确认过就拿给用户看，用户确认后记下来再连；
    指纹变了要用户明确同意才换。用户不同意时抛 ServerError。会弹确认框（任何线程都能调用，会等用户点完）——
    AI 的工具不走这里，它们遇到没确认过的服务器直接拒绝。
    """
    from wp.ui import dialogs
    link = get(k, server)
    attempt = 0
    while True:
        try:
            link.connect()
            return link
        except Exception as ex:
            if not types.is_unknown_host_key(ex) or attempt >= 2:
                raise
            attempt += 1
            where = f"{(server.get('Host') or '').strip()}:{types.port_of(server)}"
            shown = f"SHA256:{ex.fingerprint}（{ex.key_type}）"
            if ex.changed:
                ok = dialogs.confirm(
                    k, "服务器的身份变了",
                    f"警告：「{server.get('Name')}」（{where}）出示的身份指纹和上次确认的不一样了。\n\n"
                    f"上次确认的：SHA256:{server.get('HostKey')}\n这次出示的：{shown}\n\n"
                    "如果你刚重装过这台服务器的系统，这是正常的。\n如果没有，可能是连到了别的机器上（有人在冒充它），这时登录会把密码交给对方。\n\n"
                    "确定这是你的服务器、要改用新的指纹吗？", danger=True)
            else:
                ok = dialogs.confirm(
                    k, "确认服务器的身份",
                    f"第一次连接「{server.get('Name')}」（{where}）。它出示的身份指纹是：\n\n    {shown}\n\n"
                    "如果能在服务商的后台或服务器上看到它的指纹，请核对一致再点“确定”。\n"
                    "确定后工作台会记住这个指纹，以后每次连接都核对，对不上就不连。")
            if not ok:
                raise types.ServerError("没有连接：你没有确认这台服务器的身份指纹。") from None
            server["HostKey"] = ex.fingerprint
            store.save(k)
            k.bus.emit("servers-changed")


# ───────────────────────── 改之前先备份 ─────────────────────────

_BAD = set('<>:"/\\|?*') | {chr(i) for i in range(32)}


def _safe(name) -> str:
    clean = "".join("_" if c in _BAD else c for c in (name or "")).strip().rstrip(".")
    return "_" if not clean else clean[:80]


def backup_root():
    return store.data_dir() / "server-backups"


def save_backup(k, server, path):
    """
    改服务器上的文件之前，先把它现在的样子存一份到这台电脑上（数据文件夹里的 server-backups）。
    不管是用户在查看区里保存，还是 AI 改文件，都先走这里；备份不成（抛 ServerError / OSError），就不改。
    返回备份在本机的位置；服务器上原本没有这个文件（要新建）就返回 None。
    """
    path = types.normalize(path)
    link = get(k, server)
    if not link.exists(path):
        return None
    f = link.read(path, MAX_BACKUP)
    if f["truncated"]:
        raise types.ServerError(f"这个文件有 {types.byte_text(f['size'])}，超过了能备份的大小（{types.byte_text(MAX_BACKUP)}）。为了安全，没有改动它。")
    sid = server["Id"][:6]
    now = datetime.datetime.now()
    folder = backup_root() / (_safe(server.get("Name")) + "-" + sid) / (now.strftime("%Y%m%d-%H%M%S-") + f"{now.microsecond // 1000:03d}")
    folder.mkdir(parents=True, exist_ok=True)
    local = folder / _safe(types.name_of(path))
    local.write_bytes(f["data"])
    (folder / "来源.txt").write_bytes(
        (f"服务器：{server.get('Name')}（{types.summary(server)}）\r\n文件：{path}\r\n备份时间：{now:%Y-%m-%d %H:%M:%S}\r\n").encode("utf-8"))
    return str(local)
