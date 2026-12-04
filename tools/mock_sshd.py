# Stand-in for a Linux server reachable over SSH, used only by the tests (needs the paramiko package).
#
#   python mock_sshd.py <port> <root folder> <log file> [authorized public key file]
#
# - Login: user "tester", password "server-pass-123", or the key whose public half is in the given file.
# - Files (SFTP): the server's "/" is <root folder>; nothing outside it can be reached.
# - Commands: the handful of commands the app uses to read CPU, load, memory and disk are answered with
#   FIXED numbers (so a test can check what the app shows); "sleep" really sleeps; anything else is run
#   by bash inside <root folder> (bash from Git for Windows), like a command an AI asks to run.
# - Its host key is new on every start; the SHA256 fingerprint is written to <log file>.hostkey.
# - Every login attempt and every command is appended to <log file>, one JSON object per line.
import base64, hashlib, json, os, re, shutil, socket, stat, subprocess, sys, threading, time

import paramiko
from paramiko import (AUTH_FAILED, AUTH_SUCCESSFUL, OPEN_SUCCEEDED, SFTP_OK, SFTP_NO_SUCH_FILE, SFTP_PERMISSION_DENIED,
                      ServerInterface, SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface)

PORT = int(sys.argv[1])
ROOT = os.path.abspath(sys.argv[2])
LOG = sys.argv[3]
AUTHORIZED = sys.argv[4] if len(sys.argv) > 4 else None
USER, PASSWORD = "tester", "server-pass-123"

BASH = next((p for p in (r"C:\Program Files\Git\usr\bin\bash.exe", r"C:\Program Files\Git\bin\bash.exe") if os.path.exists(p)),
            shutil.which("bash") or "bash")

# A harmless-looking name that is really a link to a private key (creating real links on Windows needs
# special rights, so the "link" only exists in what the server answers when asked where a path really is).
LINKS = {"/shortcut.txt": "/home/tester/.ssh/id_rsa"}

lock = threading.Lock()
cpu_samples = [0]

# Bash from Git for Windows maps /tmp to the real Windows temp folder of whoever runs the test (and shares
# that mapping between all its processes, so changing TEMP does not help). A command that looks there - the
# security check searches /tmp, /var/tmp and /dev/shm - would walk that whole folder: slow, and none of the
# test's business. Those paths are pointed inside <root folder> instead (where they do not exist, so the
# search simply finds nothing, and the server's own folder listing stays as the tests expect it).
ROOT_POSIX = "/" + ROOT[0].lower() + ROOT[2:].replace("\\", "/") if ROOT[1:2] == ":" else ROOT.replace("\\", "/")
TEMP_DIRS = ("tmp", "var/tmp", "dev/shm")


def keep_inside(script):
    for d in TEMP_DIRS:
        script = re.sub(r"(?<![\w./-])/" + re.escape(d) + r"(?![\w.-])", ROOT_POSIX + "/" + d, script)
    return script


def note(**entry):
    with lock:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def authorized_key():
    if not AUTHORIZED or not os.path.exists(AUTHORIZED):
        return None
    parts = open(AUTHORIZED, encoding="utf-8").read().split()
    return parts[1] if len(parts) > 1 else None


def simple(command):
    """The app's status command is a list of small commands joined by ';'. Answers one of them with a
    fixed text, or returns None if it is not one of those."""
    c = " ".join(command.split())
    if c in ("LC_ALL=C", "export LC_ALL=C", ""):
        return ""
    if c == "echo @@":          # the separator the app puts between the parts of its status command
        return "@@\n"
    if c.startswith("sleep "):
        time.sleep(min(float(c.split()[1]), 2))
        return ""
    if c == "cat /proc/loadavg":
        return "0.50 1.00 1.50 2/300 4242\n"
    if c.startswith("head -n 1 /proc/stat") or c.startswith("head -n1 /proc/stat"):
        # each reading: 1000 more jiffies in total, 250 of them busy -> the app must show 25 % CPU
        with lock:
            cpu_samples[0] += 1
            n = cpu_samples[0]
        return "cpu  %d 0 %d %d 0 0 0 0 0 0\n" % (200 * n, 50 * n, 750 * n)
    if "/proc/meminfo" in c:
        # 8 GiB in total, 2 GiB available -> 75 % used
        return "MemTotal:        8388608 kB\nMemFree:          524288 kB\nMemAvailable:    2097152 kB\nBuffers:          262144 kB\nCached:          1310720 kB\n"
    if c.startswith("df "):
        # 40 GiB disk, 10 GiB used, 30 GiB free -> 25 %
        return "/dev/vda1       41943040 10485760  31457280      25% /\n"
    if c.startswith("nproc") or "/proc/cpuinfo" in c:
        return "4\n"
    if c.startswith("uname"):
        return "Linux 6.1.0-mock\n"
    if c == "hostname":
        return "mock-server\n"
    if c.startswith("readlink -f -- '") and c.endswith("'"):     # "where is this path really?"
        path = c[len("readlink -f -- '"):-1]
        return LINKS.get(path, path) + "\n"
    return None


def run(channel, command):
    text = command.decode("utf-8", "replace")
    parts = [p for p in text.split(";")]
    answers = [simple(p) for p in parts]
    try:
        if all(a is not None for a in answers):
            note(event="status", command=text)
            channel.sendall("".join(answers).encode("utf-8"))
            channel.send_exit_status(0)
        else:
            note(event="exec", command=text)
            # copying and moving inside the server: done here, with the paths mapped into the root folder
            # (bash from Git for Windows would look for "/www/..." on the C: drive)
            for prefix, move in (("cp -a -- '", False), ("mv -n -- '", True)):
                if text.startswith(prefix) and text.endswith("'") and "' '" in text and "\n" not in text:
                    source, target = text[len(prefix):-1].split("' '", 1)
                    try:
                        a, b = [os.path.join(ROOT, p.lstrip("/")) for p in (source, target)]
                        if os.path.exists(b):
                            raise OSError("target exists")
                        if move:
                            shutil.move(a, b)
                        elif os.path.isdir(a):
                            shutil.copytree(a, b, symlinks=True)
                        else:
                            shutil.copy2(a, b)
                        channel.send_exit_status(0)
                    except OSError as e:
                        channel.sendall_stderr(("cannot %s: %s\n" % ("move" if move else "copy", e)).encode("utf-8"))
                        channel.send_exit_status(1)
                    return
            # the app puts "cd -- '<folder>' || exit 1" in front when a command is to run in a given folder
            cwd, first, rest = ROOT, text.split("\n", 1)[0], text
            if first.startswith("cd -- '") and first.endswith("' || exit 1"):
                cwd = os.path.join(ROOT, first[len("cd -- '"):-len("' || exit 1")].lstrip("/"))
                rest = text.split("\n", 1)[1] if "\n" in text else ""
                if not os.path.isdir(cwd):
                    channel.sendall_stderr(b"cd: no such file or directory\n")
                    channel.send_exit_status(1)
                    return
            # bash 自己所在的文件夹放进 PATH：从 PowerShell 启动时 PATH 里没有 Git 的 usr\bin，ls 之类的命令会找不到
            p = subprocess.run([BASH, "-c", keep_inside(rest)], cwd=cwd, capture_output=True, timeout=60,
                               env=dict(os.environ, HOME=ROOT, PATH=os.path.dirname(BASH) + os.pathsep + os.environ.get("PATH", "")),
                               creationflags=0x08000000)
            if p.stdout:
                channel.sendall(p.stdout)
            if p.stderr:
                channel.sendall_stderr(p.stderr)
            channel.send_exit_status(p.returncode)
    except Exception as ex:  # the client went away, or bash is missing
        try:
            channel.sendall_stderr(("mock server: %s\n" % ex).encode("utf-8"))
            channel.send_exit_status(127)
        except Exception:
            pass
    finally:
        try:
            channel.shutdown_write()
            channel.close()
        except Exception:
            pass


class Server(ServerInterface):
    def check_auth_password(self, username, password):
        ok = username == USER and password == PASSWORD
        note(event="login", how="password", user=username, ok=ok)
        return AUTH_SUCCESSFUL if ok else AUTH_FAILED

    def check_auth_publickey(self, username, key):
        ok = username == USER and authorized_key() is not None and key.get_base64() == authorized_key()
        note(event="login", how="key", user=username, ok=ok)
        return AUTH_SUCCESSFUL if ok else AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password,publickey"

    def check_channel_request(self, kind, chanid):
        return OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        threading.Thread(target=run, args=(channel, command), daemon=True).start()
        return True


class Handle(SFTPHandle):
    def stat(self):
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def chattr(self, attr):
        return SFTP_OK


class Files(SFTPServerInterface):
    """The server's file system: everything lives under ROOT."""

    def real(self, path):
        full = os.path.abspath(os.path.join(ROOT, self.canonicalize(path).lstrip("/")))
        if full != ROOT and not full.startswith(ROOT + os.sep):
            raise PermissionError(path)
        return full

    def list_folder(self, path):
        try:
            full = self.real(path)
            out = []
            for name in sorted(os.listdir(full)):
                attr = SFTPAttributes.from_stat(os.lstat(os.path.join(full, name)))
                attr.filename = name
                out.append(attr)
            note(event="list", path=path)
            return out
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def stat(self, path):
        try:
            return SFTPAttributes.from_stat(os.stat(self.real(path)))
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    lstat = stat

    def open(self, path, flags, attr):
        try:
            full = self.real(path)
            binary = getattr(os, "O_BINARY", 0)
            fd = os.open(full, flags | binary, 0o644)
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR))
        note(event="write" if writing else "read", path=path)
        mode = "ab" if flags & os.O_APPEND else ("r+b" if flags & os.O_RDWR else ("wb" if flags & os.O_WRONLY else "rb"))
        f = os.fdopen(fd, mode)
        handle = Handle(flags)
        handle.filename = full
        handle.readfile = f
        handle.writefile = f
        return handle

    def remove(self, path):
        try:
            os.remove(self.real(path))
            note(event="remove", path=path)
            return SFTP_OK
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def rename(self, oldpath, newpath):
        try:
            os.replace(self.real(oldpath), self.real(newpath))
            note(event="rename", path=oldpath, to=newpath)
            return SFTP_OK
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    posix_rename = rename

    def mkdir(self, path, attr):
        try:
            os.mkdir(self.real(path))
            return SFTP_OK
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def rmdir(self, path):
        try:
            os.rmdir(self.real(path))
            return SFTP_OK
        except PermissionError:
            return SFTP_PERMISSION_DENIED
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def chattr(self, path, attr):
        return SFTP_OK


def serve(client):
    try:
        transport = paramiko.Transport(client)
        transport.add_server_key(HOST_KEY)
        transport.set_subsystem_handler("sftp", SFTPServer, Files)
        transport.start_server(server=Server())
        while transport.is_active():
            time.sleep(0.5)
    except Exception as ex:
        note(event="error", text=str(ex))


os.makedirs(ROOT, exist_ok=True)
HOST_KEY = paramiko.RSAKey.generate(2048)
fingerprint = base64.b64encode(hashlib.sha256(HOST_KEY.asbytes()).digest()).decode("ascii").rstrip("=")
with open(LOG + ".hostkey", "w", encoding="ascii") as f:
    f.write(fingerprint)

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", PORT))
listener.listen(20)
note(event="listening", port=PORT, root=ROOT, bash=BASH)
while True:
    connection, _ = listener.accept()
    threading.Thread(target=serve, args=(connection,), daemon=True).start()
