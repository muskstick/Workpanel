"""
运行命令（和 C# 版 AgentTools.Commands.cs 一样）：在工作目录里运行一条 PowerShell 命令。
命令的影响范围无法事先限定在工作目录内，所以逐条确认，没有“本轮都允许”；只有用户对这个主体打开了“完全放开”，才直接运行
（照样记进 audit.log，会话里也看得到每一条）。不弹黑窗口；超时、停止、打断时连同它启动的子进程一起结束。
"""
import subprocess
import threading
import time

from wp.agents import tools_files
from wp.connect import proc

MAX_COMMAND_OUTPUT = 20000
COMMAND_TIMEOUT_SECONDS = 120


def run_command(k, a, args, ctx):
    root = tools_files.work_dir_of(a)
    command = (args or {}).get("command")
    if not isinstance(command, str) or not command.strip():
        return tools_files.fail("命令是空的。", "参数不完整")
    unconfirmed = tools_files.commands_unconfirmed(a)
    # 这一轮已经不要结果了：命令不启动
    if ctx.cancel.is_set():
        return tools_files.stopped() if unconfirmed else tools_files.abandoned()
    if not unconfirmed:
        answer = tools_files.ask(k, a, "想运行一条命令",
                                 f"运行位置：{root}\n\n──── 命令 ────\n{command}\n\n命令能做的事不受工作目录限制，请确认看得懂再允许。",
                                 offer_all=False, cancel=ctx.cancel)
        if ctx.cancel.is_set():
            return tools_files.abandoned()
        if answer == "deny":
            return tools_files.fail("用户拒绝运行这条命令。请不要重试，先问问用户想怎么做。", "用户已拒绝")

    argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command]
    process = subprocess.Popen(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               **proc.hidden())
    chunks = []
    lock = threading.Lock()

    def pump():
        for raw in iter(process.stdout.readline, b""):
            with lock:
                chunks.append(raw)
    reader = threading.Thread(target=pump, name="wp-command-output", daemon=True)
    reader.start()

    deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS
    timed_out = False
    while process.poll() is None:
        if ctx.cancel.wait(0.1):
            proc.kill_tree(process)
            reader.join(2)
            from wp.agents import run_context
            raise run_context.Stopped("命令被停止了")
        if time.monotonic() > deadline:
            proc.kill_tree(process)
            timed_out = True
            break
    reader.join(5)
    with lock:
        text = b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n").strip()
    full = len(text)
    if full > MAX_COMMAND_OUTPUT:
        text = f"（输出共 {full:,} 字，只保留最后 {MAX_COMMAND_OUTPUT:,} 字）\n" + text[full - MAX_COMMAND_OUTPUT:]
    if timed_out:
        return tools_files.fail(f"命令运行超过 {COMMAND_TIMEOUT_SECONDS} 秒，已被终止。已有输出：\n{text}", "超时，已终止")
    code = process.returncode
    result = f"退出码 {code}。\n{text if text else '（没有输出）'}"
    return tools_files.ok(result, "运行成功") if code == 0 else tools_files.fail(result, f"运行失败（退出码 {code}）")
