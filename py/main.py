"""
Workpanel 工作台（Python 版）的入口。双击源代码最外层的「打开新版工作台.bat」会用 pythonw 运行它。

它只做三件事：找到界面库（PySide6，装在 %USERPROFILE%\\.workpanel\\py-packages）、开 Qt、交给内核（wp/kernel.py）。
改了 wp 下面的代码不用重开：内核每半秒看一次，改了就重新载入，出错就显示在面板上。
"""
import importlib
import importlib.util
import os
import subprocess
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if DEPS.is_dir() and str(DEPS) not in sys.path:
    sys.path.insert(1, str(DEPS))


def _fatal(text):
    """界面还没起来就出错了：用 Windows 自己的提示框说出来（pythonw 没有黑窗口，不说就什么都看不到）。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text[-3000:], "工作台打不开", 0x10)
    except Exception:
        print(text, file=sys.stderr)


# 工作台用到的库：(pip 上的名字, import 时的名字)。缺了哪个就问一句要不要下载（分享包第一次在别的电脑上打开时）。
NEEDED = (("PySide6-Essentials", "PySide6"), ("PySocks", "socks"), ("requests", "requests"), ("paramiko", "paramiko"))
OPTIONAL = (("regex", "regex"),)        # 没有也能用（代码上色少几条规则）；要装别的时顺便装上


def _has(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _ask(text, title):
    """Windows 自己的“是 / 否”框（这时界面库可能还没有）。点“是”返回 True。"""
    try:
        import ctypes
        return ctypes.windll.user32.MessageBoxW(None, text, title, 0x4 | 0x20 | 0x40000) == 6
    except Exception:
        return False


def ensure_packages():
    """缺工作台用到的库时，问用户要不要从 PyPI 下载，点“是”就用 pip 装到 DEPS（开一个黑色窗口显示进度）。
    返回 True：都有了（或者刚装好）；False：用户不装，或者没装成（已经用提示框说过怎么办）。"""
    missing = [pip for pip, mod in NEEDED if not _has(mod)]
    if not missing:
        return True
    packages = missing + [pip for pip, mod in OPTIONAL if not _has(mod)]
    manual = "python -m pip install --target \"" + str(DEPS) + "\" " + " ".join(packages)
    if not _ask("工作台在这台电脑上还缺这几个 Python 库：\n" + "、".join(missing) +
                "\n\n现在从 Python 官方的软件库（PyPI）下载吗？装好后大约 250 MB，放在：\n" + str(DEPS) +
                "\n\n点「是」会出现一个黑色窗口显示下载进度，下载完工作台会自己打开。", "工作台：下载用到的库"):
        _fatal("没有下载，工作台先不打开。下次双击「打开工作台.bat」还会再问。\n\n也可以自己在命令行里运行：\n" + manual)
        return False
    exe = Path(sys.executable)
    console = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
    if not console.exists():
        console = exe
    try:
        DEPS.mkdir(parents=True, exist_ok=True)
        pip = subprocess.list2cmdline([str(console), "-m", "pip", "install", "--disable-pip-version-check",
                                       "--target", str(DEPS)] + packages)
        # 外面再包一层引号：cmd /c 会去掉最外面那一对。装失败时停在黑色窗口里，让人看得到原因
        subprocess.run('cmd /c "' + pip + ' || pause"', creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except OSError:
        pass
    if str(DEPS) not in sys.path:
        sys.path.insert(1, str(DEPS))
    importlib.invalidate_caches()
    still = [pip for pip, mod in NEEDED if not _has(mod)]
    if still:
        _fatal("没装成：还缺 " + "、".join(still) + "。\n\n可以检查一下网络，然后再双击「打开工作台.bat」试一次；"
               "也可以自己在命令行里运行：\n" + manual)
        return False
    return True


def main():
    # Claude Code 用工作台的工具时，会用 `python main.py --tool-relay` 启动一个“传话筒”：
    # 它不开窗口、不读设置，只把 Claude Code 的请求经命名管道转给正开着的工作台（见 wp/connect/relay_client.py）。
    if "--tool-relay" in sys.argv:
        try:
            from wp.connect import relay_client
        except Exception:
            print(traceback.format_exc(), file=sys.stderr)
            return 3
        return relay_client.main(sys.argv)
    if sys.version_info < (3, 10):
        _fatal(f"这台电脑上的 Python 是 {sys.version.split()[0]}，太旧了：工作台要 Python 3.10 或更新的版本。\n\n"
               "请到 https://www.python.org/downloads/ 下载安装新的 Python（安装时勾选 \"Add python.exe to PATH\"）。")
        return 1
    if not ensure_packages():
        return 1
    try:
        from PySide6 import QtWidgets, QtGui, QtCore  # noqa: F401
    except Exception:
        _fatal("找不到界面库 PySide6。\n\n它应该装在：\n" + str(DEPS) +
               "\n\n可以在命令行里运行：\npython -m pip install --target \"" + str(DEPS) + "\" PySide6-Essentials PySocks\n\n" +
               traceback.format_exc())
        return 1
    try:
        from wp import kernel
        return kernel.run(sys.argv)
    except Exception:
        _fatal("工作台启动时出错了：\n\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
