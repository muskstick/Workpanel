"""
把官方的 Claude Code 程序放一份到工作台自己的文件夹里，以及之后的更新（同 C# ClaudeInstaller）。

做的事情和 Anthropic 官方安装脚本的前半段一样：向官方下载站问最新版本号，取那个版本的清单，
清单里有每个平台的文件校验值（SHA256）；拿到的文件校验值对得上才用。区别只是放的位置：放进工作台的文件夹，由工作台来启动和更新。
程序本身一个字节都不改。这台电脑上别处已经有同一版本时，核对无误后直接复制，省掉几百兆的下载。

自动测试可以用环境变量 WORKPANEL_CLAUDE_RELEASES 把下载站指到本机的模拟服务；为了不让这个开关被用来把下载引到别的网站，只认本机地址。
"""
import hashlib
import json
import os
import platform
import re
import shutil
import time
from urllib.parse import urlparse

from wp.connect import claude_code

OFFICIAL = "https://downloads.claude.ai/claude-code-releases"


def base_url():
    test = os.environ.get("WORKPANEL_CLAUDE_RELEASES") or ""
    try:
        host = (urlparse(test).hostname or "").lower()
    except ValueError:
        host = ""
    if test and urlparse(test).scheme in ("http", "https") and (host in ("localhost", "::1") or host.startswith("127.")):
        return test.rstrip("/")
    return OFFICIAL


def _session(k, proxy):
    try:
        from wp.connect import net
        fn = getattr(net, "session", None)
        if fn is not None:
            return fn(k, proxy)
    except ModuleNotFoundError as e:
        if e.name not in ("wp.connect.net", "wp.connect"):
            raise
    import requests
    return requests.Session()


def _explain(proxy, exc):
    try:
        from wp.connect import net
        fn = getattr(net, "explain_failure", None)
        if fn is not None:
            return fn(proxy, exc)
    except ModuleNotFoundError:
        pass
    return str(exc)


def _platform():
    machine = (platform.machine() or "").lower()
    return "win32-arm64" if machine in ("arm64", "aarch64") else "win32-x64"


def _check(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("已取消。")


def _fetch(http, url, cancel):
    _check(cancel)
    resp = http.get(url, timeout=30)
    if resp.status_code >= 400:
        raise ConnectionError(f"HTTP {resp.status_code}")
    return resp.content.decode("utf-8", errors="replace")       # 不靠它猜编码（没写编码时会被猜成别的）


def _hash(path, cancel=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            _check(cancel)
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _place(exe, write):
    """先写到旁边的临时文件，写完整了再换上去；中途失败或取消不会留下半个文件，也不会弄坏原来那一份。"""
    part = exe + ".part"
    try:
        write(part)
        try:
            os.replace(part, exe)
        except PermissionError:
            raise RuntimeError("新文件已经准备好，但旧的那一份正在被使用（有主体正在用 Claude Code 干活）。等它结束后再点一次。")
    finally:
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass


def install(k, report, cancel=None, proxy=""):
    """
    让工作台自己的文件夹里有一份最新的官方程序。已经是最新就什么都不做。返回 {"changed", "path", "summary"}。
    report(文字) 显示进度（在调用者的线程上被调用）；cancel 是 threading.Event；proxy 是发起这次操作的那个 AI 条目的代理设置。
    """
    report = report or (lambda text: None)
    import requests
    http = _session(k, proxy)
    plat = _platform()
    folder = claude_code.own_target(k)
    exe = os.path.join(folder, "claude.exe")
    had = os.path.isfile(exe)
    elsewhere = claude_code.elsewhere(k)
    base = base_url()

    # 1. 向官方问：最新是哪个版本，它的文件校验值是多少
    report("正在向 Anthropic 官方查询最新版本…")
    try:
        version = _fetch(http, f"{base}/latest", cancel).strip()
        # 连不上时拿到的可能是一个报错网页，不能把它当版本号拼进下一个地址
        if not re.match(r"^\d+\.\d+\.\d+[\w.\-]*$", version):
            raise RuntimeError("官方下载站返回的不是版本号（可能是网络被拦截，或所在地区不在服务范围内）。")
        manifest = http.get(f"{base}/{version}/manifest.json", timeout=30)
        if manifest.status_code >= 400:
            raise ConnectionError(f"HTTP {manifest.status_code}")
        try:
            parsed = json.loads(manifest.content.decode("utf-8", errors="replace"))
            checksum = (((parsed if isinstance(parsed, dict) else {}).get("platforms") or {}).get(plat) or {}).get("checksum")
        except (ValueError, AttributeError):
            checksum = None
        checksum = (checksum or "").strip().lower() if isinstance(checksum, str) else ""
        if not checksum:
            raise RuntimeError(f"官方清单里没有适合这台电脑的版本（{plat}）。")
    except (requests.RequestException, ConnectionError) as ex:
        # 连不上官方：已有的那一份不受影响；一份都没有、但电脑上别处有官方程序时，先复制过来用
        why = "半分钟内没有回应" if isinstance(ex, requests.Timeout) else _explain(proxy, ex)
        if had:
            return {"changed": False, "path": exe,
                    "summary": f"连不上 Anthropic 的下载站（{why}），没法检查更新。工作台里现有的这一份不受影响，可以照常用。"}
        if not elsewhere:
            raise RuntimeError(f"连不上 Anthropic 的下载站（{why}）。请检查网络后再试。")
        report("连不上官方下载站，先把这台电脑上已有的那一份复制过来…")
        _place(exe, lambda part: shutil.copyfile(elsewhere[0], part))
        claude_code.forget(k)
        return {"changed": True, "path": exe,
                "summary": f"已把这台电脑上已有的 Claude Code 复制进工作台：\n{exe}\n（来自 {elsewhere[0]}。当时连不上官方下载站，"
                           "没能核对它是不是最新版，之后可以再点一次检查更新。）"}

    # 2. 已经是这个版本了
    if had and _hash(exe, cancel) == checksum:
        return {"changed": False, "path": exe, "summary": f"工作台里的 Claude Code 已经是最新版（{version}），不用更新。\n{exe}"}

    # 3. 这台电脑上别处有一模一样的文件：复制，不用下载
    for other in elsewhere:
        report("正在核对这台电脑上已有的 Claude Code 是不是最新版…")
        if _hash(other, cancel) != checksum:
            continue
        report(f"这台电脑上已有 {version}，正在复制进工作台…")
        _place(exe, lambda part: shutil.copyfile(other, part))
        claude_code.forget(k)
        return {"changed": True, "path": exe,
                "summary": f"已把 Claude Code {version} 放进工作台：\n{exe}\n（这台电脑上已有同一版本，和官方清单核对一致后直接复制，没有重新下载。）"}

    # 4. 从官方下载，边下边算校验值
    def download(part):
        resp = http.get(f"{base}/{version}/{plat}/claude.exe", stream=True, timeout=(30, 120))
        try:
            if resp.status_code >= 400:
                raise RuntimeError(f"官方下载站没有给出文件（HTTP {resp.status_code}）。")
            total = int(resp.headers.get("Content-Length") or 0)
            h = hashlib.sha256()
            done = 0
            last = time.monotonic()
            with open(part, "wb") as out:
                for chunk in resp.iter_content(1 << 20):
                    _check(cancel)
                    if not chunk:
                        continue
                    h.update(chunk)
                    out.write(chunk)
                    done += len(chunk)
                    if time.monotonic() - last < 0.4:
                        continue
                    last = time.monotonic()
                    report(f"正在从 Anthropic 官方下载 Claude Code {version}：{done / 1048576:.0f}" +
                           (f" / {total / 1048576:.0f}" if total else "") + " MB…")
            if h.hexdigest().lower() != checksum:
                raise RuntimeError("下载下来的文件和官方清单里的校验值对不上，已经丢弃，没有使用。请再试一次；反复出现的话，可能是网络中途改动了文件。")
        finally:
            resp.close()
    try:
        _place(exe, download)
    except requests.RequestException as ex:
        raise RuntimeError(f"从官方下载站下载时出错（{_explain(proxy, ex)}）。请检查网络后再试。")
    claude_code.forget(k)
    return {"changed": True, "path": exe, "summary": f"已从 Anthropic 官方下载 Claude Code {version}，校验一致，放在工作台里：\n{exe}"}
