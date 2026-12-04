"""
把某个 AI 单独设的代理交给由工作台启动的外部程序（Claude Code、ACP 外部智能体），同 C# Net.ApplyProxyEnv / ReadyAsync。
它们认标准的环境变量 HTTPS_PROXY / HTTP_PROXY（SOCKS 再加 ALL_PROXY）；没单独设置时什么都不动，沿用系统里已有的设置。

代理怎么写、提取链接怎么取，归 wp.connect.net（AI 引擎那一块）管：它有 apply_proxy_env(k, ai, env) / ready(k, ai) 就用它的；
没有时这里只认最常见的几种写法（直连、主机:端口、协议://主机:端口、带账号的 用户名:密码@主机:端口）。
"""
import re
from urllib.parse import quote

from wp.connect import stdio_pipe
from wp.core import secret

PROXY_VARIABLES = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY")
INVALID_TEXT = "“代理”一栏里填的内容看不懂。可以填 主机:端口，或带账号的四种写法之一（比如 主机:端口:用户名:密码），或者代理 API 的提取链接；不想用代理就清空。"
NO_SOCKS_FOR_CLAUDE_CODE = "Claude Code 不支持 SOCKS 代理。请改填 HTTP 代理（多数代理软件同时提供一个 HTTP 端口或“混合端口”；代理服务商一般也能选 HTTP 协议）。"


def _net():
    try:
        from wp.connect import net
        return net
    except ModuleNotFoundError as e:
        if e.name in ("wp.connect.net", "wp.connect"):
            return None
        raise


def ready(k, ai):
    """启动外部程序之前：用的是提取链接时，先确认手上的代理还连得上（由 net 负责）。"""
    net = _net()
    fn = getattr(net, "ready", None) if net is not None else None
    if fn is not None:
        fn(k, ai)


def _is_host(s):
    return bool(s) and bool(re.match(r"^[A-Za-z0-9.\-]+$", s)) and ("." in s or s.lower() == "localhost")


def _is_port(s):
    return s.isdigit() and 0 < int(s) <= 65535


def parse(text):
    """(kind, value)：kind 是 "" 跟随系统 / "direct" / "http" / "socks" / "extract" / "invalid"；value 是整理好的代理地址。"""
    net = _net()
    fn = getattr(net, "parse_proxy", None) if net is not None else None
    if fn is not None:
        return fn(text)
    t = (text or "").strip()
    if not t:
        return "", ""
    if t.lower() == "direct" or t in ("直连", "不用代理", "不走代理"):
        return "direct", ""
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*)://(.*)$", t)
    scheme, rest = ("http", t)
    if m:
        scheme, rest = m.group(1).lower(), m.group(2)
        if scheme in ("http", "https") and ("/" in rest.rstrip("/") or "?" in rest) and "@" not in rest:
            return "extract", t
        if scheme not in ("http", "https", "socks5", "socks5h", "socks4", "socks4a", "socks"):
            return "invalid", ""
    rest = rest.rstrip("/")
    user = password = ""
    if "@" in rest:
        cred, _, hostport = rest.rpartition("@")
        host, _, port = hostport.rpartition(":")
        if not (_is_host(host) and _is_port(port)):
            return "invalid", ""
        user, _, password = cred.partition(":")
    else:
        parts = rest.split(":")
        if len(parts) == 2 and _is_host(parts[0]) and _is_port(parts[1]):
            host, port = parts
        elif len(parts) >= 3 and _is_host(parts[0]) and _is_port(parts[1]):
            host, port, user, password = parts[0], parts[1], parts[2], ":".join(parts[3:])
        elif len(parts) >= 4 and _is_host(parts[-2]) and _is_port(parts[-1]):
            host, port, user, password = parts[-2], parts[-1], parts[0], ":".join(parts[1:-2])
        else:
            return "invalid", ""
    auth = f"{quote(user, safe='')}:{quote(password, safe='')}@" if user else ""
    kind = "socks" if scheme.startswith("socks") else "http"
    return kind, f"{scheme}://{auth}{host}:{port}"


def apply(k, ai, env, claude_code=False):
    """把这个 AI 的代理设置写进 env（交给外部程序）。设置有问题时抛出说明。"""
    net = _net()
    fn = getattr(net, "apply_proxy_env", None) if net is not None else None
    if fn is not None:
        fn(k, ai, env)
        return
    text = secret.get(ai, "Proxy")
    kind, value = parse(text)
    name = ai.get("Name") or "AI"
    if kind == "invalid":
        raise RuntimeError(f"「{name}」：{INVALID_TEXT}")
    if kind == "direct":
        for v in PROXY_VARIABLES:
            stdio_pipe.env_remove(env, v)
        return
    if kind == "extract":
        raise RuntimeError(f"「{name}」：用提取链接取代理的设置，外部程序暂时还用不了，请先填固定的代理地址（主机:端口）。")
    if kind not in ("http", "socks"):
        return
    if claude_code and kind == "socks":
        raise RuntimeError(f"「{name}」：{NO_SOCKS_FOR_CLAUDE_CODE}")
    stdio_pipe.env_set(env, "HTTPS_PROXY", value)
    stdio_pipe.env_set(env, "HTTP_PROXY", value)
    if kind == "socks":
        stdio_pipe.env_set(env, "ALL_PROXY", value)
    else:
        stdio_pipe.env_remove(env, "ALL_PROXY")


def describe(text) -> str:
    """给人看的一句话：走的是哪个代理（不带用户名密码）。没单独设置时返回空字符串。"""
    net = _net()
    fn = getattr(net, "describe", None) if net is not None else None
    if fn is not None:
        try:
            return fn(text) or ""
        except Exception:
            pass
    kind, value = parse(text)
    if kind in ("http", "socks"):
        return "经代理 " + value.split("@")[-1].split("://")[-1]
    if kind == "direct":
        return "不走代理"
    if kind == "extract":
        return "经代理 API 取到的代理"
    return ""
