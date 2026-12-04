"""
设置页用的：检查 Claude Code、登录（同 C# ClaudeCode.Setup）。

test 不发任何消息、不花用量：只看程序在不在、是什么版本、登录了没有。套餐模式没有“登录”这回事，所以真的问一句“你好”。
login 打开 Claude Code 自己的登录窗口：整个登录在它和浏览器之间完成，工作台看不到账号和密码。
"""
import json
import shutil
import subprocess
import uuid
from pathlib import Path

from wp.connect import claude_code, proxy_env, stdio_pipe
from wp.core import secret, store

CREATE_NEW_CONSOLE = 0x00000010


def s_(v) -> str:
    return v if isinstance(v, str) else ""


def test(k, ai):
    """返回 (ok, 给人看的说明)。找不到程序时抛出说明。"""
    exe = claude_code.locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(claude_code.NOT_FOUND)
    _, version = claude_code.quick(k, ai, exe, "--version")
    if claude_code.is_plan(ai):
        return _test_plan(k, ai, exe, version)
    _, status = claude_code.quick(k, ai, exe, "auth", "status", "--json")
    logged_in, who = False, ""
    try:
        info = json.loads(status)
        if isinstance(info, dict):
            logged_in = info.get("loggedIn") is True
            who = "，".join(p for p in (s_(info.get("email")), s_(info.get("subscriptionType")), s_(info.get("orgName"))) if p)
            method = s_(info.get("authMethod"))
            if not who and method and method != "none":
                who = "登录方式：" + method
    except ValueError:
        pass
    text = f"找到了 Claude Code {claude_code.clip(version, 60)}\n位置：{exe}\n"
    text += ("已登录" + (f"（{who}）" if who else "") + "。接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。"
             if logged_in else
             "还没有登录。点“登录 Claude 账号”，在弹出的窗口里按提示完成登录（会打开浏览器），然后再点一次“测试连接”。")
    return logged_in, text


def _test_plan(k, ai, exe, version):
    """套餐模式的测试：真的让 Claude Code 向套餐接口问一句“你好”（会消耗一点点套餐额度），一次确认地址、密钥、模型三样都对。"""
    host = claude_code.plan_host(ai)
    head = f"找到了 Claude Code {claude_code.clip(version, 60)}\n位置：{exe}\n"
    folder = Path(store.data_dir()) / "tmp" / ("cc-test-" + uuid.uuid4().hex)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        # 和正式对话一样锁住：不给任何工具，不读用户自己的 Claude Code 设置（那里面可能写着别的地址）
        args = ["-p", "--output-format", "json", "--restricted", "--strict-mcp-config", "--tools", "", "--no-session-persistence"]
        if (ai.get("Model") or "").strip():
            args += ["--model", ai["Model"].strip()]
        proxy_env.ready(k, ai)
        env = claude_code.prepare_env(k, ai, exe, args)
        try:
            done = subprocess.run([exe] + args, cwd=str(folder), env=env, input="你好，请用一句话介绍你自己。".encode("utf-8"),
                                  capture_output=True, timeout=75, creationflags=stdio_pipe.no_window_flags())
        except subprocess.TimeoutExpired:
            return False, head + f"一分多钟内没有连上 {host}。请检查套餐的接口地址和网络（需要代理的话，在“环境变量”里填 HTTPS_PROXY=…）。"
        output = done.stdout.decode("utf-8", errors="replace").strip()
        result = find_result(output)
        if result is None:
            error = done.stderr.decode("utf-8", errors="replace").strip()
            return False, head + claude_code.friendly(error or output or "Claude Code 没有给出结果就退出了。")
        text = s_(result.get("result")).strip()
        if result.get("is_error") is True or not text:
            errors = [e for e in (result.get("errors") or []) if isinstance(e, str) and e]
            detail = text or ("；".join(errors) if errors else "没有收到回复")
            return False, head + f"通过 Claude Code 调用 {host} 没有成功：{claude_code.clip(detail, 500)}\n" + plan_advice(ai, detail)
        model_text = f"，模型 {ai['Model'].strip()}" if (ai.get("Model") or "").strip() else ""
        via = proxy_env.describe(secret.get(ai, "Proxy"))
        if via:
            model_text += "，" + via
        return True, head + (f"连接成功：已通过 Claude Code 调用 {host}{model_text}。它的回复：\n{claude_code.clip(text, 400)}\n"
                             "接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def find_result(output):
    """从“单个结果”格式的输出里找出结果那一条（不同版本可能是一个对象，也可能是一组消息）。"""
    def is_result(n):
        return isinstance(n, dict) and n.get("type") == "result"
    try:
        node = json.loads(output)
        if is_result(node):
            return node
        if isinstance(node, list):
            for n in reversed(node):
                if is_result(n):
                    return n
    except ValueError:
        pass
    for line in reversed(output.split("\n")):
        try:
            n = json.loads(line.strip())
        except ValueError:
            continue
        if is_result(n):
            return n
    return None


def plan_advice(ai, detail):
    """套餐接口报错时，按报错内容给一句该怎么办。"""
    d = detail.lower()
    if ("401" in d or "403" in d or ("invalid" in d and "key" in d) or "unauthorized" in d or "authenticat" in d
            or "not logged in" in d or "/login" in d):
        hint = ""
        try:
            from wp.connect import presets
            fn = getattr(presets, "wrong_region_hint", None)
            if fn is not None:
                hint = (fn(ai.get("BaseUrl"), True) or "").strip()
        except ModuleNotFoundError:
            pass
        return "多半是密钥不对：套餐有专用的密钥，和同一家按量计费的密钥不通用；国内版和国际版的密钥也不通用。" + hint
    if "404" in d or "model" in d:
        return "多半是模型名称不对，或者你的套餐档位用不了这个模型。可以点“获取最新模型”看看有哪些，或照服务商的文档填。"
    if "429" in d or "quota" in d or "limit" in d:
        return "多半是套餐额度用完了，或请求太频繁，过一会儿再试。"
    return "请对照服务商文档里“在 Claude Code 中使用”那一页，检查接口地址、密钥和模型名称。"


def login(k, ai):
    """打开 Claude Code 自己的登录窗口（一个看得见的命令行窗口，登录要在里面按提示操作）。"""
    if claude_code.is_plan(ai):
        raise RuntimeError("套餐方式不需要登录 Claude 账号，填好套餐的接口地址和密钥就可以了。")
    exe = claude_code.locate(k, ai, refresh=True)
    if not exe:
        raise RuntimeError(claude_code.NOT_FOUND)
    proxy_env.ready(k, ai)       # 登录也要联网：这个 AI 设了代理的话一并带上
    env = claude_code.prepare_env(k, ai, exe, ["auth", "login"])
    subprocess.Popen([exe, "auth", "login"], env=env, creationflags=CREATE_NEW_CONSOLE)
