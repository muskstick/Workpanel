"""启动外部程序时的小工具（和 C# 版 Proc.cs 一样，外加几样 Python 版要用的：不弹黑窗口、连子进程一起结束）。"""
import os
import subprocess
from pathlib import Path

# Windows：子进程不弹出黑色的命令行窗口
CREATE_NO_WINDOW = 0x08000000


def resolve(command, work_dir=None):
    """
    像命令行那样找程序：命令里带路径就直接用，否则到工作目录和 PATH 里按 .exe/.cmd/.bat 等后缀找。
    找不到返回 None。（npx、dsh 这类用 npm 装的命令在 Windows 上其实是 .cmd 文件，必须这样找。）
    """
    command = (command or "").strip().strip('"')
    if not command:
        return None
    base = work_dir or os.getcwd()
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
                candidate = Path(base, (folder or "").strip().strip('"'), command + ext).resolve()
                if candidate.is_file():
                    return str(candidate)
            except (OSError, ValueError):
                pass
    return None


def hidden():
    """传给 subprocess 的参数：不弹窗口。"""
    if os.name == "nt":
        return {"creationflags": CREATE_NO_WINDOW}
    return {}


def kill_tree(process):
    """结束一个子进程，连同它启动的子进程（Windows 上用 taskkill /T）。"""
    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, timeout=15, **hidden())
        except Exception:
            pass
    try:
        process.kill()
    except Exception:
        pass
