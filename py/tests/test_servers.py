"""
自测：服务器（SSH）这一块——连接和身份指纹、用量、文件、备份、AI 的服务器工具（各档权限、确认框、禁止碰的文件、安全巡检）、
「服务器」方框（文件树、右键菜单、查看区、保存）、「设置 → 服务器」页。

不开窗口（Qt 的 offscreen），不连真的服务器：用源代码最外层 tools/mock_sshd.py（假的 SSH 服务器，端口 18870-18879），
数据放临时文件夹（WORKPANEL_PY_DATA），所有确认框由 k.runtime["auto_answer"] 代答，剪贴板由 k.runtime["clipboard_hook"] 接走。

    python py/tests/test_servers.py
"""
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]          # py/
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

work = Path(tempfile.mkdtemp(prefix="wp-servers-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.core import model, secret, store  # noqa: E402
from wp.servers import link, types  # noqa: E402
from wp.agents import server_tools  # noqa: E402
from wp.ui import widgets as kinds  # noqa: E402
from wp.ui.widgets import server as server_box, server_tree, server_viewer  # noqa: E402
from wp.ui.settings import servers as servers_page  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait(cond, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.02)
    app.processEvents()
    return bool(cond())


# ───────────────────────── 假的服务器 ─────────────────────────

root = work / "srv"


def put(rel, data):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))


put("www/index.html", "<h1>hi</h1>\n")
put("www/app.conf", b"a = 1\r\nb = 2\r\n")
put("www/b.txt", "bbb\n")
put("www/Notes.txt", "notes\n")
put("www/sub/inner.txt", "inner\n")
put("etc/nginx/nginx.conf", "worker_processes 1;\n")
put("logs/huge.log", "".join(f"line {i:07d} of the big log file\n" for i in range(70000)))      # 约 2.4 MB
put("bin/tool.bin", b"\x7fELF\x00\x00\x01\x02" * 64)
put("gbk.txt", "中文内容，旧编码\n".encode("gb18030"))
put("home/tester/.ssh/id_rsa", "PRIVATE KEY")
put("data/.env", "SECRET=1\n")
put("data/server.pem", "PEM")
put("shortcut.txt", "looks harmless")         # 假服务器说它其实是指向 /home/tester/.ssh/id_rsa 的链接
put("twice.txt", "x\nx\n")
picture = QtGui.QImage(40, 30, QtGui.QImage.Format.Format_RGB32)
picture.fill(QtGui.QColor("#3D6BF2"))
(root / "img").mkdir(parents=True, exist_ok=True)
picture.save(str(root / "img" / "pic.png"), "PNG")


def free_port():
    for port in range(18870, 18880):
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
        finally:
            s.close()
    raise SystemExit("ports 18870-18879 are all busy")


import paramiko  # noqa: E402

KEYS = work / "keys"            # 自己造的一把测试密钥（带口令），公钥交给假服务器
KEYS.mkdir()
test_key = paramiko.RSAKey.generate(2048)
test_key.write_private_key_file(str(KEYS / "test_key"), password="key-pass")
(KEYS / "authorized").write_text(f"ssh-rsa {test_key.get_base64()} test\n", encoding="utf-8")

PORT = free_port()
LOG = work / "sshd.log"
proc = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_sshd.py"), str(PORT), str(root), str(LOG), str(KEYS / "authorized")],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)


def log_events(kind=None):
    try:
        lines = [json.loads(x) for x in LOG.read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError:
        return []
    return [x for x in lines if kind is None or x.get("event") == kind]


wait(lambda: Path(str(LOG) + ".hostkey").exists() and log_events("listening"), 30)
FP = Path(str(LOG) + ".hostkey").read_text(encoding="ascii").strip()

# ───────────────────────── 内核、设置 ─────────────────────────

k = kernel.Kernel(app)
store.load(k)
cfg = model.cfg(k)
asked = []          # 弹过的框：(标题, 正文, 按钮)
answers = []        # 接下来要怎么答（不给就点第一个按钮）


def auto(title, text, buttons):
    asked.append((title, text, list(buttons)))
    if answers:
        a = answers.pop(0)
        return a(list(buttons)) if callable(a) else a
    return buttons[0]


k.runtime["auto_answer"] = auto
clipboard = []
k.runtime["clipboard_hook"] = clipboard.append


def new_server(name, host_key="", password="server-pass-123", **extra):
    s = model.new_server(name)
    s.update(Host="127.0.0.1", Port=PORT, User="tester", StartDir="/www", HostKey=host_key)
    s.update(extra)
    secret.put(s, "Password", password)
    cfg["Servers"].append(s)
    return s


srv = new_server("测试服务器")


def agent(name, *grants, **extra):
    a = model.new_agent(name, **extra)
    a["Servers"] = [{"ServerId": s["Id"], "Access": access, "NoConfirm": no_confirm} for s, access, no_confirm in grants]
    cfg["Agents"].append(a)
    return a


def tool(a, name, args=None, ctx=None):
    return server_tools.execute_outcome(k, a, name, args or {}, ctx)


def disk(rel):
    return (root / rel).read_bytes()


def backups():
    folder = Path(os.environ["WORKPANEL_PY_DATA"]) / "server-backups"
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "来源.txt") if folder.exists() else []


try:
    # ───────────────────────── 0. 小工具 ─────────────────────────
    check(types.normalize("a/../b//./c\\d") == "/b/c/d" and types.normalize("") == "/" and types.normalize("/..") == "/",
          "types: paths are normalized the Linux way")
    check(types.combine("/www/", "x") == "/www/x" and types.parent("/www/x") == "/www" and types.parent("/x") == "/"
          and types.name_of("/www/x.txt") == "x.txt" and types.name_of("/") == "/", "types: combine / parent / name_of")
    check(types.quote("it's") == "'it'\\''s'", "types: quote keeps any text out of the command")
    check(types.num(2.5) == "3" and types.num(0.125, 2) == "0.13" and types.byte_text(1536) == "1.5 KB"
          and types.byte_text(6 * 1024 ** 3) == "6 GB" and types.byte_text(820) == "820 B" and types.gb(6 * 1024 ** 3) == "6",
          "types: numbers and sizes are written like the C# version")
    d = types.decode("中文".encode("utf-8")[:-1], truncated=True)
    check(d is not None and d["text"] == "中" and d["exact"], "types: a UTF-8 text cut in the middle of a character still decodes")
    check(types.decode(b"ab\x00cd") is None, "types: a zero byte means binary")
    d = types.decode("中文内容".encode("gb18030"))
    check(d["encoding"] == "gb18030" and d["exact"] and d["label"].startswith("GB18030"), "types: old Chinese encoding is recognized")
    d = types.decode(b"\xef\xbb\xbfhello")
    check(d["bom"] and types.encode(d["text"], d["encoding"], d["bom"]) == b"\xef\xbb\xbfhello", "types: UTF-8 with BOM round-trips exactly")
    d = types.decode("hi".encode("utf-16-le").join([b"\xff\xfe", b""]))
    check(d["encoding"] == "utf-16-le" and d["text"] == "hi" and types.encode(d["text"], d["encoding"], True) == b"\xff\xfeh\x00i\x00",
          "types: UTF-16 round-trips exactly")
    check(types.problem({"Host": "", "User": "x"}) == "还没填地址" and types.problem({"Host": "h", "User": "u", "Auth": "key"}) == "还没选密钥文件"
          and types.problem({"Host": "h", "User": "u"}) == "还没填密码" and types.problem(srv) == "", "types: what is missing before connecting")
    check(types.summary(srv) == f"tester@127.0.0.1:{PORT}", "types: user@host:port summary")

    # ───────────────────────── 1. 身份指纹 ─────────────────────────
    reader = agent("只读助手", (srv, "ReadOnly", False))
    out = tool(reader, "server_status")
    check(out["is_error"] and "身份指纹需要用户亲自确认" in out["text"], "fingerprint: an AI tool refuses a server whose fingerprint the user never confirmed")
    check(not log_events("login") and not log_events("status"), "fingerprint: the AI tool did not even log in")

    try:
        link.get(k, srv).connect()
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and types.is_unknown_host_key(got) and got.fingerprint == FP and not got.changed,
          "fingerprint: a plain connect stops at the unknown fingerprint (SHA256 matches the server's)")
    check(not log_events("login"), "fingerprint: the password was not sent before the fingerprint was confirmed")
    check(link.status(k, srv) == "等待确认服务器身份" and not link.connected(k, srv), "fingerprint: status says it waits for confirmation")

    answers.append("取消")
    try:
        link.connect_confirming(k, srv)
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and "没有确认" in str(got) and srv["HostKey"] == "", "fingerprint: declining keeps it unconnected and remembers nothing")
    check(asked and asked[-1][0] == "确认服务器的身份" and FP in asked[-1][1], "fingerprint: the user is shown the SHA256 fingerprint")

    seen_changes = []
    k.bus.on("servers-changed", lambda: seen_changes.append(1))
    link.connect_confirming(k, srv)
    check(srv["HostKey"] == FP and link.connected(k, srv) and link.status(k, srv) == "已连接",
          "fingerprint: accepting stores HostKey and connects")
    check(bool(seen_changes), "fingerprint: status changes are announced as servers-changed")
    check(any(x.get("ok") for x in log_events("login")), "fingerprint: password login worked after confirmation")
    saved = json.loads(store.config_path().read_text(encoding="utf-8"))
    check(any(s.get("HostKey") == FP for s in saved["Servers"]) and "server-pass-123" not in store.config_path().read_text(encoding="utf-8"),
          "fingerprint: saved to config.json; the password is stored encrypted only")

    impostor = new_server("冒充的", host_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    logins = len(log_events("login"))
    try:
        link.get(k, impostor).connect()
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and types.is_unknown_host_key(got) and got.changed, "fingerprint: a different fingerprint refuses to connect")
    check(len(log_events("login")) == logins, "fingerprint: no login attempt is made to a server with the wrong fingerprint")
    reader["Servers"].append({"ServerId": impostor["Id"], "Access": "ReadOnly", "NoConfirm": False})
    out = tool(reader, "server_status", {"server": "冒充的"})
    check(out["is_error"] and "身份指纹和用户确认过的不一样" in out["text"], "fingerprint: AI tools refuse on a mismatch and never re-trust")
    check(impostor["HostKey"].startswith("AAAA"), "fingerprint: the AI tool did not replace the stored fingerprint")
    answers.append("取消")
    try:
        link.connect_confirming(k, impostor)
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and asked[-1][0] == "服务器的身份变了" and impostor["HostKey"].startswith("AAAA"),
          "fingerprint: the UI warns about a changed fingerprint; declining keeps the old one")
    reader["Servers"].pop()

    wrong = new_server("密码不对", host_key=FP, password="nope")
    try:
        link.get(k, wrong).connect()
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and "用户名或密码不对" in str(got) and link.status(k, wrong) == "没有连上", "connect: a wrong password gives a clear message")
    blank = new_server("没填地址", host_key=FP)
    blank["Host"] = ""
    try:
        link.get(k, blank).connect()
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and "还没填地址" in str(got), "connect: a half-filled server says what is missing")
    keyed = new_server("用密钥", host_key=FP, password="")
    keyed.update(Auth="key", KeyPath=str(KEYS / "test_key"))
    check(types.problem(keyed) == "", "key: a key login does not need a password")

    def key_connect():
        try:
            link.get(k, keyed).connect()
            return None
        except Exception as ex:
            return ex
    got = key_connect()
    check(got is not None and "密钥文件读不了" in str(got) and "请把口令也填上" in str(got), "key: a protected key without passphrase says so")
    secret.put(keyed, "KeyPassphrase", "nope")
    got = key_connect()
    check(got is not None and "请检查口令" in str(got), "key: a wrong passphrase says so")
    secret.put(keyed, "KeyPassphrase", "key-pass")
    got = key_connect()
    check(got is None and link.connected(k, keyed) and any(x.get("how") == "key" and x.get("ok") for x in log_events("login")),
          "key: key file + passphrase logs in")
    keyed["KeyPath"] = str(KEYS / "missing_key")
    got = key_connect()
    check(got is not None and "找不到密钥文件" in str(got), "key: a missing key file says so")
    for s in (impostor, wrong, blank, keyed):
        link.drop(k, s)
        cfg["Servers"].remove(s)

    # ───────────────────────── 2. 用量 ─────────────────────────
    lk = link.get(k, srv)
    st = lk.stats()
    check(st["cpu"] is not None and abs(st["cpu"] - 25) < 0.01 and st["load1"] == 0.5 and st["cores"] == 4,
          f"stats: CPU 25 %, load 0.50, 4 cores ({st['cpu']}, {st['load1']}, {st['cores']})")
    check(abs(st["mem_percent"] - 75) < 0.01 and abs(st["disk_percent"] - 25) < 0.01 and st["mem_total"] == 8 * 1024 ** 3,
          "stats: memory 75 % of 8 GB, disk 25 %")
    check(st["hostname"] == "mock-server" and st["system"] == "Linux 6.1.0-mock" and abs(st["load_percent"] - 12.5) < 0.01,
          "stats: host name, system, load as percent of cores")
    st = lk.stats()
    check(st["cpu"] is not None and abs(st["cpu"] - 25) < 0.01, "stats: later readings compare with the previous one")

    # ───────────────────────── 3. 文件 ─────────────────────────
    names = [e["name"] for e in lk.listdir("/www")]
    check(names == ["sub", "app.conf", "b.txt", "index.html", "Notes.txt"], f"files: folders first, then names ignoring case ({names})")
    check(lk.listdir("/www")[0]["is_dir"] and not lk.listdir("/www")[1]["is_dir"], "files: folders are marked")
    f = lk.read("/www/index.html", 1024 * 1024)
    check(f["data"] == b"<h1>hi</h1>\n" and not f["truncated"] and f["size"] == 12, "files: read a whole file")
    f = lk.read("/logs/huge.log", 1000)
    check(len(f["data"]) == 1000 and f["truncated"] and f["data"].startswith(b"line 0000000"), "files: a big file is read up to the limit")
    f = lk.read("/logs/huge.log", 1000, from_end=True)
    check(f["data"].endswith(b"line 0069999 of the big log file\n"), "files: from_end reads the tail (for logs)")
    check(lk.exists("/www/index.html") and not lk.exists("/www/nothing.txt"), "files: exists")
    try:
        lk.read("/www", 100)
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and "文件夹" in str(got), "files: reading a folder says so")
    try:
        lk.read("/www/nothing.txt", 100)
        got = None
    except Exception as ex:
        got = ex
    check(got is not None and "没有这个文件" in str(got), "files: a missing file gives a clear message")
    check(lk.real_path("/shortcut.txt") == "/home/tester/.ssh/id_rsa" and lk.real_path("/www/x") == "/www/x", "files: links are resolved")

    before = disk("www/index.html")
    local = link.save_backup(k, srv, "/www/index.html")
    check(local and Path(local).read_bytes() == before and (Path(local).parent / "来源.txt").exists()
          and "server-backups" in local and srv["Id"][:6] in local, "backup: a copy of the original goes to data/server-backups")
    check("/www/index.html" in (Path(local).parent / "来源.txt").read_text(encoding="utf-8"), "backup: it notes where the file came from")
    check(link.save_backup(k, srv, "/www/not-yet.txt") is None, "backup: nothing to back up for a new file")
    changed_paths = []
    k.bus.on("server-file-changed", lambda sid, path: changed_paths.append(path))
    lk.write("/www/written.txt", "写入\n".encode("utf-8"))
    check(disk("www/written.txt") == "写入\n".encode("utf-8") and "/www/written.txt" in changed_paths,
          "write: content arrives on the server and the change is announced")
    out = lk.run("echo hello; echo oops 1>&2; exit 3")
    check(out["exit_code"] == 3 and "hello" in out["output"] and "oops" in out["error"], "run: exit code, output and errors")
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    started = time.time()
    out = lk.run("sleep 5; echo late", 60, cancel)
    check(out["cancelled"] and time.time() - started < 4, "run: a command can be stopped")
    started = time.time()
    out = lk.run("sleep 5", 1)
    check(out["timed_out"] and time.time() - started < 4, "run: a command that runs too long is stopped at the timeout")

    # ───────────────────────── 4. AI 的服务器工具 ─────────────────────────
    nobody = agent("没分配")
    check(server_tools.definitions(k, nobody) == [] and server_tools.brief(k, nobody) == "", "tools: no server granted, no server tools")
    out = tool(nobody, "server_list")
    check(out["is_error"] and "没有授权使用" in out["text"], "tools: calls without a grant are refused")

    names = {d["name"] for d in server_tools.definitions(k, reader)}
    check(names == {"server_list", "server_status", "server_list_files", "server_read_file", "server_security_check"},
          "tools: read-only access gets only the read-only tools (incl. security check)")
    out = tool(reader, "server_list")
    check(not out["is_error"] and "「测试服务器」" in out["text"] and "只能查看" in out["text"] and "已连接" in out["text"],
          "tools: server_list shows the granted server, access and state")
    link.watching(k, srv["Id"], "/www", "/www/index.html")
    out = tool(reader, "server_list")
    check("打开着「测试服务器」上的文件 /www/index.html" in out["text"], "tools: the AI is told which file the user is looking at")
    k.bus.emit("server-view", srv["Id"], "/etc", "")
    check(link.viewing(k)["Folder"] == "/etc" and "文件夹 /etc" in tool(reader, "server_list")["text"],
          "tools: the latest server-view event is kept in k.runtime")
    check("server_list" in server_tools.brief(k, reader) and "只能查看" in server_tools.brief(k, reader), "tools: brief for the system prompt")
    out = tool(reader, "server_status")
    check(not out["is_error"] and "CPU：25%" in out["text"] and "已用 6 GB，共 8 GB（75%）" in out["text"], "tools: server_status")
    out = tool(reader, "server_list_files")
    check(not out["is_error"] and out["text"].startswith("/www 下共 6 项：") and "sub/" in out["text"] and "written.txt  （" in out["text"],
          f"tools: list files of the start folder ({out['text'][:40]!r})")
    out = tool(reader, "server_read_file", {"path": "/www/index.html"})
    check(not out["is_error"] and "共 1 行" in out["text"] and "1\t<h1>hi</h1>" in out["text"], "tools: read a file with line numbers")
    out = tool(reader, "server_read_file", {"path": "/logs/huge.log", "tail_lines": 3})
    check(not out["is_error"] and "最后 3 行" in out["text"] and "line 0069999" in out["text"] and "line 0069996" not in out["text"],
          "tools: tail_lines reads the end of a big log")
    out = tool(reader, "server_read_file", {"path": "/logs/huge.log", "start_line": 10, "max_lines": 2})
    check("太大了" in out["text"] and "第 10–11 行" in out["text"] and "10\tline 0000009" in out["text"], "tools: big files are read in parts")
    out = tool(reader, "server_read_file", {"path": "/bin/tool.bin"})
    check(out["is_error"] and "不是文本文件" in out["text"], "tools: binary files are not read")
    out = tool(reader, "server_read_file", {"path": "www/index.html"})
    check(out["is_error"] and "完整路径" in out["text"], "tools: paths must be absolute")
    out = tool(reader, "server_read_file", {})
    check(out["is_error"] and "缺少必填参数 path" in out["text"], "tools: required parameters are checked")
    for path, why in (("/home/tester/.ssh/id_rsa", "存放登录密钥"), ("/data/.env", "通常保存密钥"), ("/data/server.pem", "通常保存密钥"),
                      ("/etc/shadow", "账号密码"), ("/etc/ssh/ssh_host_rsa_key", "身份密钥"), ("/root/.git-credentials", "登录凭据")):
        out = tool(reader, "server_read_file", {"path": path})
        check(out["is_error"] and why in out["text"] and "不允许 AI 读写" in out["text"], f"tools: blocked path {path}")
    out = tool(reader, "server_read_file", {"path": "/shortcut.txt"})
    check(out["is_error"] and "是一个链接，实际指向 /home/tester/.ssh/id_rsa" in out["text"], "tools: a link to a key file is blocked after resolving it")
    out = tool(reader, "server_write_file", {"path": "/www/x.txt", "content": "x"})
    check(out["is_error"] and "没有授权使用 server_write_file" in out["text"], "tools: read-only cannot write")

    before = len(asked)
    out = tool(reader, "server_security_check")
    check(not out["is_error"] and "安全巡检结果" in out["text"] and "=== system ===" in out["text"] and "=== disk ===" in out["text"],
          "tools: the security check runs the fixed script and returns its output")
    check(len(asked) == before, "tools: the security check needs no confirmation (read-only, fixed commands)")
    check(any(e["command"].startswith("export LC_ALL=C") and "sec 'preloaded libraries'" in e["command"] for e in log_events("exec")),
          "tools: exactly the built-in audit script was sent")

    editor = agent("改文件助手", (srv, "Edit", False))
    names = {d["name"] for d in server_tools.definitions(k, editor)}
    check("server_write_file" in names and "server_edit_file" in names and "server_run_command" not in names, "tools: Edit adds write/edit, not run")
    before = len(asked)
    out = tool(editor, "server_write_file", {"path": "/www/new.txt", "content": "新文件\n"})
    check(not out["is_error"] and "已新建" in out["text"] and disk("www/new.txt") == "新文件\n".encode("utf-8"), "tools: write a new file")
    check(len(asked) == before + 1 and "新建文件 /www/new.txt" in asked[-1][1] and "新文件" in asked[-1][1],
          "tools: the user saw the content and allowed it")
    answers.append(lambda b: b[-1])
    out = tool(editor, "server_write_file", {"path": "/www/new.txt", "content": "不要\n"})
    check(out["is_error"] and "用户拒绝了这次操作" in out["text"] and disk("www/new.txt") == "新文件\n".encode("utf-8"),
          "tools: a denied write changes nothing")
    n_backups = len(backups())
    out = tool(editor, "server_write_file", {"path": "/www/app.conf", "content": "a = 9\nb = 2\n"})
    check(not out["is_error"] and "原文件备份在" in out["text"] and disk("www/app.conf") == b"a = 9\r\nb = 2\r\n",
          "tools: overwriting keeps the file's Windows line endings")
    check(len(backups()) == n_backups + 1 and backups() and any(p.read_bytes() == b"a = 1\r\nb = 2\r\n" for p in backups()),
          "tools: the original was backed up before overwriting")
    out = tool(editor, "server_edit_file", {"path": "/www/app.conf", "old_text": "a = 9\n", "new_text": "a = 10\n"})
    check(not out["is_error"] and disk("www/app.conf") == b"a = 10\r\nb = 2\r\n" and "已修改" in out["text"], "tools: edit one place, line endings kept")
    out = tool(editor, "server_edit_file", {"path": "/www/app.conf", "old_text": "zzz", "new_text": "y"})
    check(out["is_error"] and "没有找到 old_text" in out["text"], "tools: edit with text that is not there")
    out = tool(editor, "server_edit_file", {"path": "/twice.txt", "old_text": "x", "new_text": "y"})
    check(out["is_error"] and "不止一次" in out["text"] and disk("twice.txt") == b"x\nx\n", "tools: edit with text that is not unique")
    out = tool(editor, "server_edit_file", {"path": "/www/none.txt", "old_text": "x", "new_text": "y"})
    check(out["is_error"] and "没有这个文件" in out["text"], "tools: edit of a missing file")
    out = tool(editor, "server_write_file", {"path": "/data/server.pem", "content": "x"})
    check(out["is_error"] and "不允许 AI 读写" in out["text"] and disk("data/server.pem") == b"PEM", "tools: key files cannot be written")
    out = tool(editor, "server_run_command", {"command": "echo hi"})
    check(out["is_error"] and "没有授权使用" in out["text"], "tools: Edit cannot run commands")
    stop = threading.Event()
    stop.set()
    out = tool(editor, "server_write_file", {"path": "/www/new.txt", "content": "late\n"}, {"cancel": stop})
    check(out["is_error"] and "已经作废" in out["text"] and out["brief"].startswith("已作废") and disk("www/new.txt") == "新文件\n".encode("utf-8"),
          f"tools: a request from a finished turn does nothing ({out['text'][:60]!r})")

    class Ctx:          # 和 AI 引擎的 RunContext 一样：有一个 cancel（threading.Event）
        def __init__(self):
            self.cancel = threading.Event()
    run_ctx = Ctx()
    run_ctx.cancel.set()
    out = tool(editor, "server_edit_file", {"path": "/www/app.conf", "old_text": "b = 2", "new_text": "b = 3"}, run_ctx)
    check(out["is_error"] and "已经作废" in out["text"] and disk("www/app.conf") == b"a = 10\r\nb = 2\r\n",
          "tools: ctx.cancel (RunContext style) is honoured too")

    runner = agent("运维助手", (srv, "EditAndRun", False))
    before = len(asked)
    out = tool(runner, "server_run_command", {"command": "echo hello-from-ai"})
    check(not out["is_error"] and "退出码 0" in out["text"] and "hello-from-ai" in out["text"] and len(asked) == before + 1,
          "tools: EditAndRun runs a command after the user allows it")
    check("echo hello-from-ai" in asked[-1][1] and "tester" in asked[-1][1], "tools: the confirmation shows the command and the account")
    answers.append(lambda b: b[-1])
    out = tool(runner, "server_run_command", {"command": "echo nope"})
    check(out["is_error"] and "用户拒绝运行这条命令" in out["text"] and not any("echo nope" in e["command"] for e in log_events("exec")),
          "tools: a denied command is never sent")
    out = tool(runner, "server_run_command", {"command": "ls", "folder": "/www"})
    ok = not out["is_error"] and "index.html" in out["text"]
    check(ok, "tools: a command can run in a given folder" + ("" if ok else " -> " + out["text"][:300].replace("\n", " | ")))
    out = tool(runner, "server_run_command", {"command": "ls", "folder": "www"})
    check(out["is_error"] and "完整路径" in out["text"], "tools: the folder must be absolute")
    out = tool(runner, "server_run_command", {"command": "exit 4"})
    check(out["is_error"] and "退出码 4" in out["text"], "tools: a failing command is reported as failed")

    full = agent("完全放开", (srv, "EditAndRun", True))
    before = len(asked)
    out = tool(full, "server_run_command", {"command": "echo unasked"})
    check(not out["is_error"] and "unasked" in out["text"] and len(asked) == before, "tools: fully open (EditAndRun + NoConfirm) runs without asking")
    n_backups = len(backups())
    out = tool(full, "server_write_file", {"path": "/www/b.txt", "content": "changed\n"})
    check(not out["is_error"] and len(asked) == before and len(backups()) == n_backups + 1, "tools: fully open still backs up before writing")
    check("完全放开了" in server_tools.brief(k, full) and "完全放开时直接写入" in json.dumps(server_tools.definitions(k, full), ensure_ascii=False),
          "tools: the brief and descriptions say it is fully open")
    check(server_tools.unconfirmed(k, full, srv) and not server_tools.unconfirmed(k, runner, srv), "tools: unconfirmed(k, agent, server)")
    run_ctx = Ctx()
    threading.Timer(0.4, run_ctx.cancel.set).start()
    started = time.time()
    out = tool(full, "server_run_command", {"command": "sleep 6; echo done"}, run_ctx)
    check(out["is_error"] and "已经作废" in out["text"] and time.time() - started < 5, "tools: stopping the turn stops a running command")
    half = agent("改文件也不问？", (srv, "Edit", True))
    before = len(asked)
    tool(half, "server_write_file", {"path": "/www/b.txt", "content": "again\n"})
    check(len(asked) == before + 1, "tools: NoConfirm only counts at EditAndRun; Edit still asks")
    local = agent("本机放开", (srv, "Edit", False), FullLocal=True)
    tool(local, "server_write_file", {"path": "/www/b.txt", "content": "again2\n"})
    check("完全放开本机」只放开这台电脑" in asked[-1][1], "tools: the confirmation explains that full local access does not cover servers")

    srv_b = new_server("第二台", host_key=FP)
    both = agent("两台", (srv, "Edit", False), (srv_b, "ReadOnly", False))
    out = tool(both, "server_write_file", {"path": "/www/x.txt", "content": "x"})
    check(out["is_error"] and "不止一台" in out["text"], "tools: with two servers the AI must say which one")
    out = tool(both, "server_write_file", {"server": "第二台", "path": "/www/x.txt", "content": "x"})
    check(out["is_error"] and "不能修改文件" in out["text"] and not (root / "www" / "x.txt").exists(),
          "tools: access is checked per server (read-only server cannot be written)")
    out = tool(both, "server_status", {"server": "别的"})
    check(out["is_error"] and "没有分配给你名叫「别的」" in out["text"], "tools: servers not granted are not reachable")
    out = tool(both, "server_status", {"server": "第二台"})
    check(not out["is_error"], "tools: the granted read-only server works")
    audit = (Path(os.environ["WORKPANEL_PY_DATA"]) / "audit.log").read_text(encoding="utf-8")
    check("写入服务器上的文件 /www/new.txt" in audit and "失败/拒绝" in audit and "在服务器上运行命令：echo hello-from-ai" in audit,
          "tools: every call is written to audit.log")

    # ───────────────────────── 5. 「服务器」方框 ─────────────────────────
    link.drop(k, srv)           # 方框自己连（指纹已经确认过：自动连）
    section = model.new_section("服务器")
    box_data = model.new_widget("Server")
    box_data["ServerId"] = srv["Id"]
    section["Widgets"].append(box_data)
    cfg["Sections"].append(section)
    ctx = kinds.Ctx(k, section, box_data)
    box = kinds.create(ctx)
    ctx.root = box
    box.resize(1100, 700)
    views = []
    k.bus.on("server-view", lambda sid, folder, file: views.append((sid, folder, file)))
    check(box.objectName() == "ServerWidget" and box.findChild(QtWidgets.QComboBox, "SrvPicker").currentData() == srv["Id"],
          "box: the picker shows the box's server")
    check(wait(lambda: box.tree.topLevelItemCount() > 0 and box.findChild(QtWidgets.QLabel, "CpuText").text() == "25%"),
          "box: connects by itself (fingerprint already confirmed) and loads the tree and usage")
    text = {n: box.findChild(QtWidgets.QLabel, n).text() for n in ("CpuText", "CpuDetail", "LoadText", "LoadDetail", "MemText", "MemDetail", "DiskText", "DiskDetail")}
    check(text == {"CpuText": "25%", "CpuDetail": "4 核", "LoadText": "0.50", "LoadDetail": "1.00 / 1.50", "MemText": "75%",
                   "MemDetail": "6 / 8 GB", "DiskText": "25%", "DiskDetail": "10 / 40 GB"}, f"box: usage gauges ({text})")
    check(box.status.text().startswith("已连接 · mock-server") and box.connect_btn.text() == "断开", "box: status line and connect button")
    nodes = [server_tree.real(box.tree.topLevelItem(i)) for i in range(box.tree.topLevelItemCount())]
    check([n.name for n in nodes if n is not None][:5] == ["sub", "app.conf", "b.txt", "index.html", "new.txt"],
          "box: tree lists /www, folders first")
    sub = server_tree.find(box, "/www/sub")
    sub.setExpanded(True)
    check(wait(lambda: sub.childCount() and getattr(sub.child(0), "name", "") == "inner.txt" and sub.detail == "1 个文件"),
          "box: a folder is read when expanded (lazy)")
    box.tree.setCurrentItem(sub)
    check(views and views[-1] == (srv["Id"], "/www/sub", ""), "box: selecting a folder announces server-view")

    index = server_tree.find(box, "/www/index.html")
    box.tree.setCurrentItem(index)
    check(wait(lambda: box.opened is not None and box.opened["path"] == "/www/index.html" and box.pane == "text"), "box: clicking a file opens it")
    check(server_viewer.get_text(box) == "<h1>hi</h1>\n" and "UTF-8" in box.info_label.text() and box.path_label.text() == "/www/index.html",
          "box: the viewer shows its text, size and encoding")
    check(views[-1] == (srv["Id"], "/www", "/www/index.html") and link.viewing(k)["File"] == "/www/index.html",
          "box: opening a file announces server-view (the AI is told)")
    check(not box.edit_btn.isHidden() and box.save_btn.isHidden(), "box: the edit button is offered")

    server_viewer.edit(box)
    check(not box.save_btn.isHidden() and not box.cancel_btn.isHidden(), "box: editing shows save / cancel")
    server_viewer._set_text(box, "<h1>edited</h1>\n", "index.html")
    n_backups = len(backups())
    server_viewer.save(box)
    check(wait(lambda: not box.saving and not box.editing and box.info_label.text().startswith("已保存到服务器")),
          "box: save writes to the server and reopens the file")
    check(disk("www/index.html") == b"<h1>edited</h1>\n" and len(backups()) == n_backups + 1, "box: the original is backed up before saving")

    conf = server_tree.find(box, "/www/app.conf")
    box.tree.setCurrentItem(conf)
    wait(lambda: box.opened is not None and box.opened["path"] == "/www/app.conf")
    server_viewer.edit(box)
    server_viewer._set_text(box, "a = 11\nb = 2\n", "app.conf")
    server_viewer.save(box)
    wait(lambda: not box.saving and not box.editing and box.info_label.text().startswith("已保存"))
    check(disk("www/app.conf") == b"a = 11\r\nb = 2\r\n", "box: saving keeps Windows line endings of the original")

    server_viewer.open_file(box, "/www/app.conf", ask=False)
    wait(lambda: box.opened is not None and box.pane == "text")
    server_viewer.edit(box)
    server_viewer._set_text(box, "a = 12\nb = 2\n", "app.conf")
    (root / "www" / "app.conf").write_bytes(b"someone else\r\n")     # 打开之后，服务器上的文件被别人改了
    answers.append("取消")
    server_viewer.save(box)
    wait(lambda: not box.saving)
    check(disk("www/app.conf") == b"someone else\r\n" and box.editing and asked[-1][0] == "文件已经变了",
          "box: saving over a file changed meanwhile asks first; declining keeps editing")
    server_viewer.cancel(box)

    server_viewer.open_file(box, "/www/index.html", ask=False)
    wait(lambda: box.opened is not None and box.opened["path"] == "/www/index.html" and box.pane == "text")
    tool(full, "server_write_file", {"path": "/www/index.html", "content": "<p>by ai</p>\n"})
    check(wait(lambda: server_viewer.get_text(box) == "<p>by ai</p>\n"), "box: a file changed by an AI is re-read in the viewer")

    server_viewer.open_file(box, "/img/pic.png", ask=False)
    check(wait(lambda: box.pane == "image" and "40 × 30 像素" in box.info_label.text()), "box: images are shown as images")
    server_viewer.open_file(box, "/bin/tool.bin", ask=False)
    check(wait(lambda: box.pane == "note" and "不是文字文件" in box.note_label.text()), "box: binary files are not shown as text")
    server_viewer.open_file(box, "/gbk.txt", ask=False)
    check(wait(lambda: box.pane == "text" and "GB18030" in box.info_label.text() and "中文内容" in server_viewer.get_text(box)),
          "box: old Chinese encoding is shown correctly")
    server_viewer.open_file(box, "/logs/huge.log", ask=False)
    check(wait(lambda: box.pane == "text" and "只显示了开头" in box.info_label.text()) and box.edit_btn.isHidden(),
          "box: a huge file is shown in part and cannot be edited")

    # 正在编辑、还没保存
    server_viewer.open_file(box, "/www/b.txt", ask=False)
    wait(lambda: box.opened is not None and box.opened["path"] == "/www/b.txt" and box.pane == "text")
    server_viewer.edit(box)
    server_viewer._set_text(box, "unsaved change\n", "b.txt")
    check(server_viewer.unsaved(box), "box: unsaved edits are noticed")
    answers.append("取消")
    server_viewer.open_file(box, "/www/index.html", ask=True)
    check(asked[-1][0] == "还没保存" and box.opened["path"] == "/www/b.txt" and box.editing,
          "box: opening another file with unsaved edits asks first; declining keeps them")
    before = len(asked)
    server_tree.rename(box, server_tree.find(box, "/www/b.txt"))
    check(len(asked) == before + 1 and asked[-1][0] == "还没保存" and (root / "www" / "b.txt").exists(),
          "box: a file with unsaved edits cannot be renamed / moved / deleted")
    server_viewer.cancel(box)
    check(not box.editing and not server_viewer.unsaved(box), "box: cancel drops the edits")

    # 右键菜单
    box.tree.setCurrentItem(server_tree.find(box, "/www/index.html"))
    box.actions_btn.click()
    acts = {a.objectName() for a in box.menu.actions()}
    check("SrvMenuDelete" in acts and "SrvMenuRename" in acts and box.menu.isVisible(), "menu: the “⋯” button opens the same menu for the selected item")
    box.menu.close()
    wait(lambda: box.pending == 0)

    def menu_for(path):
        node = server_tree.find(box, path) if path else None
        return {a.objectName(): a for a in server_tree.build_menu(box, node).actions() if a.objectName()}

    def run_menu(path, name):
        acts = menu_for(path)
        acts[name].trigger()
        pump(0.1)
        wait(lambda: not box.working and box.pending == 0)

    acts = menu_for("/www/index.html")
    check({"SrvMenuCopyPath", "SrvMenuCopyName", "SrvMenuCopy", "SrvMenuCut", "SrvMenuPaste", "SrvMenuRename", "SrvMenuNewFolder",
           "SrvMenuNewFile", "SrvMenuDelete", "SrvMenuRefresh"} <= set(acts) and not acts["SrvMenuPaste"].isEnabled(),
          "menu: all items (paste disabled while nothing was copied)")
    check("SrvMenuDelete" not in menu_for(None) and "在 /www 里新建文件夹…" == menu_for(None)["SrvMenuNewFolder"].text(),
          "menu: on empty space it acts on the shown folder")
    run_menu("/www/index.html", "SrvMenuCopyPath")
    check(clipboard == ["/www/index.html"] and box.status.text() == "已复制：/www/index.html", "menu: copy path uses the clipboard (hooked in tests)")
    run_menu("/www/index.html", "SrvMenuCopyName")
    check(clipboard[-1] == "index.html", "menu: copy name")

    answers.append("新目录")
    run_menu(None, "SrvMenuNewFolder")
    check((root / "www" / "新目录").is_dir() and wait(lambda: server_tree.find(box, "/www/新目录") is not None),
          "menu: new folder (tree refreshed)")
    answers.append("a.txt")
    run_menu(None, "SrvMenuNewFile")
    check((root / "www" / "a.txt").is_file() and wait(lambda: box.opened is not None and box.opened["path"] == "/www/a.txt"),
          "menu: new file is created empty and opened")
    answers.append("index.html")
    before = len(asked)
    run_menu(None, "SrvMenuNewFile")
    check(any(t == "没有成功" and "已经有「index.html」" in x for t, x, _ in asked[before:]), "menu: new file never overwrites")
    answers.append("a/b")
    answers.append("取消")
    before = len(asked)
    run_menu("/www/a.txt", "SrvMenuRename")
    check(any("不能有 /" in x for _, x, _ in asked[before:]) and (root / "www" / "a.txt").exists(), "menu: bad names are refused")
    wait(lambda: server_tree.find(box, "/www/a.txt") is not None)
    answers.append("b2.txt")
    run_menu("/www/a.txt", "SrvMenuRename")
    check((root / "www" / "b2.txt").exists() and not (root / "www" / "a.txt").exists(), "menu: rename")
    check(wait(lambda: box.viewing == "/www/b2.txt"), "menu: the viewer follows a renamed file")
    wait(lambda: server_tree.find(box, "/www/b2.txt") is not None)
    answers.append("index.html")
    before = len(asked)
    run_menu("/www/b2.txt", "SrvMenuRename")
    check(any(t == "没有成功" and "已经存在" in x for t, x, _ in asked[before:]) and (root / "www" / "b2.txt").exists()
          and disk("www/index.html") == b"<p>by ai</p>\n", "menu: rename never overwrites")

    run_menu("/www/index.html", "SrvMenuCopy")
    check(box.clip is not None and not box.clip["cut"] and menu_for(None)["SrvMenuPaste"].isEnabled(), "menu: copy remembers the item (not the clipboard)")
    check(clipboard[-1] == "index.html", "menu: copy does not touch the clipboard")
    run_menu(None, "SrvMenuPaste")
    check((root / "www" / "index - 副本.html").exists(), "menu: paste into the same folder makes “- 副本”")
    run_menu(None, "SrvMenuPaste")
    check((root / "www" / "index - 副本 (2).html").exists(), "menu: and “- 副本 (2)” the next time")
    wait(lambda: server_tree.find(box, "/www/b2.txt") is not None)
    run_menu("/www/b2.txt", "SrvMenuCut")
    run_menu("/www/sub", "SrvMenuPaste")
    check((root / "www" / "sub" / "b2.txt").exists() and not (root / "www" / "b2.txt").exists() and box.clip is None,
          "menu: cut + paste moves into the folder")
    run_menu("/www/sub", "SrvMenuCopy")
    before = len(asked)
    run_menu("/www/sub", "SrvMenuPaste")
    check(any("不能把文件夹放到它自己里面" in x for _, x, _ in asked[before:]), "menu: a folder cannot be pasted into itself")
    box.clip = None

    wait(lambda: server_tree.find(box, "/www/index - 副本.html") is not None)
    n_backups = len(backups())
    run_menu("/www/index - 副本.html", "SrvMenuDelete")
    check(not (root / "www" / "index - 副本.html").exists() and len(backups()) == n_backups + 1 and box.status.text().startswith("已删除，备份在"),
          "menu: delete a file (backed up first)")
    wait(lambda: server_tree.find(box, "/www/index - 副本 (2).html") is not None)
    answers.append("取消")
    run_menu("/www/index - 副本 (2).html", "SrvMenuDelete")
    check((root / "www" / "index - 副本 (2).html").exists(), "menu: declining keeps the file")
    before = len(asked)
    run_menu("/www/sub", "SrvMenuDelete")
    check((root / "www" / "sub").is_dir() and any(t == "没有删除" for t, _, _ in asked[before:]), "menu: a folder that is not empty is not deleted")
    wait(lambda: server_tree.find(box, "/www/新目录") is not None)
    run_menu("/www/新目录", "SrvMenuDelete")
    check(not (root / "www" / "新目录").exists(), "menu: an empty folder is deleted")

    box.path_box.setText("/www/sub")
    server_tree.go(box)
    check(wait(lambda: server_tree.find(box, "/www/sub/inner.txt") is not None) and srv["StartDir"] == "/www/sub",
          "box: go to another folder; it becomes the start folder")
    server_tree.up(box)
    check(wait(lambda: server_tree.find(box, "/www/index.html") is not None) and box.root == "/www", "box: up one folder")

    manage = []
    k.bus.on("manage-servers", lambda: manage.append(1))
    box.findChild(QtWidgets.QPushButton, "SrvManageBtn").click()
    check(manage == [1], "box: “管理服务器” asks for the settings page")
    box.connect_btn.click()
    check(not link.connected(k, srv) and box.status.text() == "已断开" and box.tree.topLevelItemCount() == 0, "box: disconnect")
    box.connect_btn.click()
    check(wait(lambda: box.tree.topLevelItemCount() > 0 and link.connected(k, srv)), "box: connect again")

    box.deleteLater()
    app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    pump(0.2)
    check(link.viewing(k)["ServerId"] == "", "box: when the box goes away the AI is no longer told the user is looking")

    # ───────────────────────── 6. 「设置 → 服务器」 ─────────────────────────
    page = servers_page.build(k)
    lst = page.findChild(QtWidgets.QListWidget, "SrvList")
    check(lst.count() == len(cfg["Servers"]) and page.selected is cfg["Servers"][0], "settings: lists the servers, first selected")
    page.findChild(QtWidgets.QPushButton, "AddSrvBtn").click()
    fresh = cfg["Servers"][-1]
    check(lst.count() == len(cfg["Servers"]) and page.selected is fresh and "还没填地址" in lst.currentItem().text(),
          "settings: add a server; the list says what is missing")
    page.name_box.setText("新加的")
    page.host_box.setText("127.0.0.1")
    page.port_box.setText(str(PORT))
    page.user_box.setText("tester")
    page.password_box.setText("server-pass-123")
    check(fresh["Name"] == "新加的" and fresh["Host"] == "127.0.0.1" and fresh["Port"] == PORT and fresh["User"] == "tester",
          "settings: fields edit the server")
    check(secret.get(fresh, "Password") == "server-pass-123" and "server-pass-123" not in fresh["PasswordProtected"],
          "settings: the password is stored encrypted")
    check(lst.currentItem().text() == f"新加的\ntester@127.0.0.1:{PORT}", "settings: the list follows the edits")
    page.auth_key.setChecked(True)
    check(fresh["Auth"] == "key" and not page.key_panel.isHidden() and page.password_panel.isHidden(), "settings: key login shows the key fields")
    page.auth_password.setChecked(True)
    check(fresh["Auth"] == "password", "settings: back to password login")
    check(page.fingerprint.text() == "（还没连接过，第一次连接时确认）" and page.forget_btn.isHidden(), "settings: no fingerprint yet")
    page.test()
    check(wait(lambda: page.pending == 0) and "连接成功：mock-server" in page.result.text() and fresh["HostKey"] == FP,
          "settings: test connection asks for the fingerprint, then connects")
    check(page.fingerprint.text() == "SHA256:" + FP and not page.forget_btn.isHidden(), "settings: the confirmed fingerprint is shown")
    page.forget()
    check(fresh["HostKey"] == "" and not link.connected(k, fresh), "settings: forget the fingerprint (and disconnect)")
    page.password_box.setText("wrong")
    answers.append("确定")
    page.test()
    check(wait(lambda: page.pending == 0) and page.result.text().startswith("连接失败：") and "密码不对" in page.result.text(),
          "settings: a failed test says why")
    holder = agent("用它的", (fresh, "ReadOnly", False))
    page.delete()
    check(fresh not in cfg["Servers"] and holder["Servers"] == [] and lst.count() == len(cfg["Servers"]),
          "settings: delete removes the server and its grants")

    # ───────────────────────── 7. 改了代码（重新载入）以后 ─────────────────────────
    lk = link.get(k, srv)
    old_class = type(lk)
    importlib.reload(types)
    importlib.reload(link)
    lk2 = link.get(k, srv)
    check(lk2 is lk and type(lk2) is link.Link and type(lk2) is not old_class and lk2.is_connected(),
          "reload: the live connection is kept and gets the new code")
    check(lk2.listdir("/www") and not tool(reader, "server_status")["is_error"], "reload: it still works after the reload")
    secret.put(srv, "Password", "server-pass-123")      # 同样的密码，换了一份加密结果：签名照旧，不重连
    logins = len(log_events("login"))
    lk2.connect()
    check(len(log_events("login")) == logins, "connect: connecting again with unchanged settings keeps the connection")
    srv["User"] = "tester "
    lk2.connect()
    check(len(log_events("login")) == logins + 1 and lk2.is_connected(), "connect: changed settings make connect() log in again")

    link.dispose_all(k)
    check(not k.runtime["server_links"] and not lk2.is_connected(), "dispose_all: every connection is closed")
finally:
    k.runtime["closing"] = True
    try:
        link.dispose_all(k)
    except Exception:
        pass
    proc.terminate()
    try:
        proc.wait(5)
    except Exception:
        proc.kill()

print(f"passed: {passed}  failed: {failed}")
# 先把部件都销毁（设置页关掉时会存盘），再删临时文件夹，免得退出时又写回去
for timer in k.runtime.get("save_timer", []):
    timer.stop()
for top in QtWidgets.QApplication.topLevelWidgets():
    top.deleteLater()
app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
app.processEvents()
for _ in range(20):
    shutil.rmtree(work, ignore_errors=True)
    if not work.exists():
        break
    time.sleep(0.25)
sys.exit(1 if failed else 0)
