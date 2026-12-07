"""
每个 AI 可以单独设一个代理，只影响这一个 AI（和 C# 版 Net.cs 一样）。“代理”一栏可以填：
 - 留空：跟随系统的代理设置；
 - 一个固定的代理。代理服务商给的几种写法都认：
       主机:端口            主机:端口:用户名:密码      用户名:密码:主机:端口
       用户名:密码@主机:端口                           主机:端口@用户名:密码
   前面可以带 http:// 、socks5:// 之类的协议，不带就当成 HTTP 代理；
 - 代理 API（提取链接）：http 开头、带路径或参数的地址。需要代理时访问它取一个来用；
   取到的代理能用就一直用，连不上了再取新的（每取一次通常都要消耗服务商那边的次数）；
 - direct：这个 AI 不走任何代理，连系统代理也不走。

普通 AI 的请求是工作台自己发的，在这里按代理挑一个对应的连接（requests.Session）；
外部程序（Claude Code、DSH）自己联网，所以把代理通过标准的环境变量交给它们（apply_proxy_env）。
这一栏里可能有用户名、密码或提取链接里的密钥，所以保存时和 API 密钥一样加密（secret.get(ai, "Proxy")）。

运行时的东西（取到的代理、连接）放在 k.runtime 里，代码重新载入时不丢。
"""
import re
import socket
import threading
from urllib.parse import quote, unquote, urlsplit

SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
PROXY_VARIABLES = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")

INVALID_TEXT = ("“代理”一栏里填的内容看不懂。可以填 主机:端口，或带账号的四种写法之一（比如 主机:端口:用户名:密码），"
                "或者代理 API 的提取链接；不想用代理就清空。")

NO_SOCKS_FOR_CLAUDE_CODE = ("Claude Code 不支持 SOCKS 代理。请改填 HTTP 代理（多数代理软件同时提供一个 HTTP 端口或“混合端口”；"
                            "代理服务商一般也能选 HTTP 协议）。")


class NetError(Exception):
    """给人看的网络问题（中文说明）。"""


# ───────────────────────── 看懂用户填的东西 ─────────────────────────

def parse_proxy(text):
    """
    看懂“代理”一栏。返回 (kind, value)：
      ("", "")                跟随系统
      ("direct", "")          不走代理
      ("http", 地址)          固定的 HTTP 代理，地址是整理好的 http://用户名:密码@主机:端口
      ("socks", 地址)         固定的 SOCKS 代理
      ("extract", 提取链接)   代理 API
      ("invalid", "")         看不懂
    """
    t = (text or "").strip()
    if not t:
        return "", ""
    if t.lower() == "direct" or t in ("直连", "不用代理", "不走代理"):
        return "direct", ""
    low = t.lower()
    if low.startswith("http://") or low.startswith("https://"):
        try:
            u = urlsplit(t)
            if u.hostname and "@" not in u.netloc and (u.path.strip("/") or u.query):
                return "extract", t
        except ValueError:
            pass
    url = fixed(t)
    if url is None:
        return "invalid", ""
    return ("socks" if url.startswith("socks") else "http"), url


def _is_port(s):
    return s.isdigit() and 0 < int(s) <= 65535


def _is_host(s):
    return bool(s) and re.fullmatch(r"[A-Za-z0-9.\-]+", s) is not None and ("." in s or s.lower() == "localhost")


def _host_port(s):
    at = s.rfind(":")
    host = s[:at] if at > 0 else ""
    port = s[at + 1:] if at > 0 else ""
    return (host, port) if _is_host(host) and _is_port(port) else None


def fixed(text):
    """一个固定代理的各种写法 → 统一的地址（协议://用户名:密码@主机:端口）。看不懂返回 None。"""
    scheme = "http"
    rest = (text or "").strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*)://(.*)$", rest)
    if m:
        scheme = m.group(1).lower()
        rest = m.group(2)
        if scheme not in SCHEMES:
            return None
    rest = rest.rstrip("/")
    if not rest or any(c.isspace() for c in rest):
        return None

    user = password = ""
    if "@" in rest:
        # 用户名:密码@主机:端口（密码里可能有 @，所以从最后一个 @ 切）；或者 主机:端口@用户名:密码
        last, first = rest.rfind("@"), rest.find("@")
        hp = _host_port(rest[last + 1:])
        if hp:
            credentials = rest[:last]
        else:
            hp = _host_port(rest[:first])
            if not hp:
                return None
            credentials = rest[first + 1:]
        host, port = hp
        user, _, password = credentials.partition(":")
    else:
        parts = rest.split(":")
        if len(parts) == 2 and _is_host(parts[0]) and _is_port(parts[1]):
            host, port = parts
        elif len(parts) >= 3 and _is_host(parts[0]) and _is_port(parts[1]):
            # 主机:端口:用户名:密码（密码里有冒号也没关系，后面的都算密码）
            host, port, user = parts[0], parts[1], parts[2]
            password = ":".join(parts[3:])
        elif len(parts) >= 4 and _is_host(parts[-2]) and _is_port(parts[-1]):
            # 用户名:密码:主机:端口
            host, port, user = parts[-2], parts[-1], parts[0]
            password = ":".join(parts[1:-2])
        else:
            return None
    auth = ""
    if user:
        auth = quote(user, safe="") + (":" + quote(password, safe="") if password else "") + "@"
    return f"{scheme}://{auth}{host.lower()}:{int(port)}"


def is_socks(url):
    return (url or "").lower().startswith("socks")


def host_port(url):
    """代理地址里的 主机:端口（不带用户名密码）。"""
    try:
        u = urlsplit(url)
        return f"{u.hostname}:{u.port}"
    except ValueError:
        return url


def proxy_of(ai):
    """这个 AI 的“代理”一栏（加密保存的）。"""
    from wp.core import secret
    return secret.get(ai or {}, "Proxy")


def problem(ai):
    """这个 AI 的代理设置有没有问题；没问题返回空字符串。"""
    kind, value = parse_proxy(proxy_of(ai))
    if kind == "invalid":
        return INVALID_TEXT
    if kind == "socks" and (ai or {}).get("Protocol") == "claude-code":
        return NO_SOCKS_FOR_CLAUDE_CODE
    return ""


def describe(proxy_text, k=None):
    """给界面和报错用的一句话：走的是哪个代理（不带用户名密码）。没单独设置时返回空字符串。"""
    kind, value = parse_proxy(proxy_text)
    if kind in ("http", "socks"):
        return "经代理 " + host_port(value)
    if kind == "direct":
        return "不走代理"
    if kind == "extract":
        now = current(_kernel(k), value)
        return f"经代理 API 取到的代理 {host_port(now)}" if now else "经代理 API 取到的代理"
    return ""


# ───────────────────────── 代理 API（提取链接） ─────────────────────────

def _kernel(k):
    if k is not None:
        return k
    try:
        from wp import kernel
        return kernel.current()
    except Exception:
        return None


def _state(k):
    """取到的代理、连接都放在 k.runtime["net"] 里。"""
    if k is None:
        return {"lock": threading.Lock(), "extracted": {}, "sessions": {}}
    st = k.runtime.get("net")
    if st is None:
        st = k.runtime.setdefault("net", {"lock": threading.Lock(), "extracted": {}, "sessions": {}})
    return st


def current(k, link):
    """提取链接眼下在用的那个代理；还没取过返回 None。"""
    if k is None:
        return None
    st = _state(k)
    with st["lock"]:
        return st["extracted"].get(link)


def from_answer(body):
    """
    从提取链接的回答里找出第一个代理。文本格式一行一个，写法和手填的那几种一样；
    也认常见的 JSON（字段名 ip / host / port / username / password）。
    """
    if not body or not body.strip():
        return None
    # 有的服务把换行符按字面写成 \r\n 两个字符拼在结果里
    text = body.replace("\\r", "\n").replace("\\n", "\n")
    head = text.lstrip()
    if not head.startswith("{") and not head.startswith("["):
        for line in re.split(r"[\n\r,; \t]+", text):
            line = line.strip().strip("\"'")
            if line:
                url = fixed(line)
                if url:
                    return url

    def field(*names):
        for name in names:
            m = re.search('"' + name + r'"\s*:\s*"?([^",}\s]+)', text, re.IGNORECASE)
            if m:
                return m.group(1)
        return ""
    host = field("ip", "host", "server", "proxy_ip")
    port = field("port", "proxy_port")
    if not host or not port:
        return None
    user, password = field("username", "user", "account"), field("password", "pass", "pwd")
    return fixed(f"{host}:{port}:{user}:{password}" if user else f"{host}:{port}")


def extract(k, link, fresh=False, cancel=None):
    """
    提取链接眼下对应的代理。已经取过、还没发现它失效，就接着用；否则访问链接取一个新的。
    fresh = True：现有的那个已经连不上了，必须取新的。
    """
    have = current(k, link)
    if have and not fresh:
        return have
    import requests
    host = urlsplit(link).hostname or link
    try:
        # 访问提取链接本身不经过它取出来的代理（服务商一般按来访的 IP 认人），按系统设置走
        resp = cancellable(lambda: requests.get(link, timeout=20), cancel)
        status, body = resp.status_code, resp.text
    except requests.Timeout:
        raise NetError(f"代理 API（{host}）20 秒内没有回应。")
    except requests.RequestException as e:
        raise NetError(f"访问代理 API（{host}）没有成功：{plain_error(e)}")
    proxy = from_answer(body)
    if proxy is None:
        # 没给出代理时，服务商的原话最有用（比如 IP 不在白名单、余额不足）
        said = re.sub(r"\s+", " ", body or "").strip()
        if len(said) > 200:
            said = said[:200] + "…"
        raise NetError(f"代理 API 没有给出代理（HTTP {status}）。它的回答是：{said or '（空）'}")
    if k is not None:
        st = _state(k)
        with st["lock"]:
            st["extracted"][link] = proxy
    return proxy


def alive(url, timeout=4):
    """一个代理还连不连得上（只是试着连一下它的端口，不发请求，不花流量）。"""
    try:
        u = urlsplit(url)
        with socket.create_connection((u.hostname, u.port), timeout=timeout):
            return True
    except Exception:
        return False


# ───────────────────────── 工作台自己发的请求 ─────────────────────────

def _through(k, proxy_url):
    """经过某个代理（None = 明确不经过任何代理）的连接。同一个代理共用一个，免得每次重新握手。"""
    import requests
    key = proxy_url or "direct"
    st = _state(k)
    with st["lock"]:
        s = st["sessions"].get(key)
        if s is None:
            s = requests.Session()
            s.trust_env = False         # 不看环境变量和系统设置：只走这里定的
            if proxy_url:
                url = proxy_url
                if url.lower().startswith("socks5h"):
                    url = "socks5h" + url[7:]
                s.proxies = {"http": url, "https": url}
            st["sessions"][key] = s
        return s


def _system(k):
    import requests
    st = _state(k)
    with st["lock"]:
        s = st["sessions"].get("system")
        if s is None:
            s = requests.Session()     # trust_env：跟随系统（Windows 的代理设置、环境变量）
            st["sessions"]["system"] = s
        return s


def session(k, proxy_text, cancel=None):
    """
    按这个 AI 的代理设置拿一个用来发请求的连接（requests.Session，不设超时，由调用的地方控制）。
    设的是提取链接时，可能要先去取一个代理。
    """
    kind, value = parse_proxy(proxy_text)
    if kind == "":
        return _system(k)
    if kind == "direct":
        return _through(k, None)
    if kind in ("http", "socks"):
        return _through(k, value)
    if kind == "extract":
        return _through(k, extract(k, value, False, cancel))
    raise NetError(INVALID_TEXT)


def send(k, proxy_text, method, url, cancel=None, **kw):
    """
    按代理设置发一个请求（参数同 requests）。用的是提取链接、而取来的代理已经失效时，会换一个新代理再发一次。
    cancel（threading.Event）设上时不再等，抛出 Cancelled。
    """
    import requests
    kind, value = parse_proxy(proxy_text)
    s = session(k, proxy_text, cancel)
    try:
        return cancellable(lambda: s.request(method, url, **kw), cancel)
    except (requests.ConnectionError, requests.Timeout):
        if kind != "extract":
            raise
        s = _through(k, extract(k, value, True, cancel))
        return cancellable(lambda: s.request(method, url, **kw), cancel)


class Cancelled(Exception):
    """调用的人不要结果了（停止、打断）。"""
    stopped = True


def cancellable(fn, cancel, poll=0.15):
    """
    在别的线程里执行 fn（通常是发请求、等回复头），cancel 设上时不再等，抛出 Cancelled。
    被丢下的那次请求等它自己结束后把连接关掉。
    """
    if cancel is None:
        return fn()
    if cancel.is_set():
        raise Cancelled("已停止")
    box, done = {}, threading.Event()

    def work():
        try:
            box["r"] = fn()
        except BaseException as e:      # noqa: BLE001 —— 原样交回给等着的那个线程
            box["e"] = e
        finally:
            done.set()
    threading.Thread(target=work, name="wp-net", daemon=True).start()
    while not done.wait(poll):
        if cancel.is_set():
            def cleanup():
                done.wait()
                r = box.get("r")
                if r is not None:
                    try:
                        r.close()
                    except Exception:
                        pass
            threading.Thread(target=cleanup, daemon=True).start()
            raise Cancelled("已停止")
    if "e" in box:
        raise box["e"]
    return box["r"]


def abort(resp):
    """从别的线程打断一个正在读的回复（停止、打断时用）：直接关掉底下的连接，读的那一边马上返回。"""
    socks = []
    try:
        conn = getattr(resp.raw, "_connection", None)
        if conn is not None and getattr(conn, "sock", None) is not None:
            socks.append(conn.sock)
    except Exception:
        pass
    try:
        socks.append(resp.raw._fp.fp.raw._sock)
    except Exception:
        pass
    seen = set()
    for s in socks:
        if id(s) in seen:
            continue
        seen.add(id(s))
        try:
            s.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        # Windows 上光 shutdown 叫不醒正卡在 recv 里的那个线程（要等对方再发来东西，模型一直没出声时“停止”就一直停不下）。
        # 把底下的连接直接关掉才行：先 detach（这个 socket 对象不再管这个连接，之后不会重复关掉别人刚拿到的同号连接），再关。
        try:
            fd = s.detach()
            if fd is not None and fd >= 0:
                socket.close(fd)
        except Exception:
            pass
    try:
        resp.close()
    except Exception:
        pass


# ───────────────────────── 出错时说人话 ─────────────────────────

def _os_text(text):
    """异常里 Windows 自己的那句话（[WinError 10061] 由于目标计算机积极拒绝，无法连接。）。"""
    m = re.findall(r"\[WinError \d+\][^'\")\]]*", text)
    return m[-1].strip() if m else ""


def plain_error(exc):
    """把 requests / 连接层的异常说成一句中文。"""
    try:
        import requests
    except Exception:
        requests = None
    text = str(exc)
    where = ""
    m = re.search(r"host='([^']+)', port=(\d+)", text)
    if m:
        where = f"{m.group(1)}:{m.group(2)}"
    os_text = _os_text(text)
    low = text.lower()
    if requests is not None and isinstance(exc, requests.exceptions.ProxyError):
        what = "代理连不上，或者代理拒绝了这次连接"
    elif requests is not None and isinstance(exc, requests.exceptions.SSLError):
        what = "安全连接（HTTPS）没有建立起来"
    elif requests is not None and isinstance(exc, requests.exceptions.ConnectTimeout):
        what = "连接超时"
    elif requests is not None and isinstance(exc, requests.exceptions.ReadTimeout):
        what = "等待回复超时"
    elif "nameresolution" in low or "getaddrinfo" in low or "failed to resolve" in low or "11001" in low:
        what = "找不到这个地址（域名解析失败，请检查地址是否写对、网络是否通）"
    elif "10061" in low or "refused" in low:
        what = "对方拒绝连接（地址或端口不对，或者那边的服务没开）"
    elif "10060" in low or "timed out" in low:
        what = "连接超时"
    elif "remotedisconnected" in low or "connection aborted" in low or "reset" in low or "10054" in low:
        what = "连接被对方断开了"
    elif "socks" in low:
        what = "SOCKS 代理没有连上"
    else:
        what = "网络连接失败"
    detail = os_text or ("" if len(text) > 200 else text)
    return what + (f"（{where}）" if where else "") + (f"：{detail}" if detail and detail not in what else "")


def explain_failure(proxy_text, exc, k=None):
    """连不上时说清楚原因；这个 AI 设了代理的话，把“问题多半出在代理上”说出来。"""
    kind, value = parse_proxy(proxy_text)
    if isinstance(exc, NetError):
        return str(exc)
    plain = plain_error(exc)
    if kind == "extract":
        value = current(_kernel(k), value)
    if kind not in ("http", "socks", "extract") or not value:
        return plain
    return (f"通过代理 {host_port(value)} 没有连上（{plain}）。请确认代理开着、地址和账号没填错；"
            "不想让这个 AI 走代理，就把“代理”一栏清空。")


# ───────────────────────── 交给外部程序 ─────────────────────────

def ready(k, ai, cancel=None):
    """
    启动外部程序之前调用：用的是提取链接时，先确认手上的代理还连得上，连不上就取一个新的。
    （外部程序自己联网，工作台没法在它连不上的时候替它换代理，所以在启动前把这件事做好。）
    """
    kind, link = parse_proxy(proxy_of(ai))
    if kind != "extract":
        return
    have = current(k, link)
    if have and alive(have):
        return
    extract(k, link, have is not None, cancel)


def apply_proxy_env(k, ai, env):
    """
    把这个 AI 的代理设置交给由工作台启动的外部程序：标准的环境变量 HTTPS_PROXY / HTTP_PROXY（SOCKS 还有 ALL_PROXY）。
    没单独设置时什么都不动，外部程序沿用用户系统里已有的设置。env 是要交给子进程的环境变量 dict（会被改）。
    """
    p = problem(ai)
    if p:
        raise NetError(f"「{(ai or {}).get('Name', '')}」：{p}")
    kind, value = parse_proxy(proxy_of(ai))

    def drop(name):
        for key in list(env):
            if key.upper() == name:
                del env[key]
    if kind == "direct":
        for name in PROXY_VARIABLES:
            drop(name)
        return
    if kind == "extract":
        value = current(k, value) or extract(k, value, False)
        if (ai or {}).get("Protocol") == "claude-code" and is_socks(value):
            raise NetError(f"「{ai.get('Name', '')}」：{NO_SOCKS_FOR_CLAUDE_CODE}")
    if kind not in ("http", "socks", "extract"):
        return
    for name in PROXY_VARIABLES:
        drop(name)
    env["HTTPS_PROXY"] = value
    env["HTTP_PROXY"] = value
    if is_socks(value):
        env["ALL_PROXY"] = value


def credentials(url):
    """代理地址里的用户名和密码（解码后的），没有就是 ("", "")。"""
    try:
        u = urlsplit(url)
        return unquote(u.username or ""), unquote(u.password or "")
    except ValueError:
        return "", ""
