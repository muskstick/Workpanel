"""
「分享给别人」：把程序本身打成一个 zip（设置 → 程序 → 分享给别人）。

只放程序：py\\main.py、py\\wp 下面的代码、py\\ARCHITECTURE.md、代码上色规则（Highlighting\\*.xshd）、窗口图标
（Assets\\Workpanel.ico），再加一个「打开工作台.bat」和一份「使用说明.txt」。
你的数据（py-data：设置、AI 接入和密钥、项目和 AI 团队、会话、各种记录）、C# 版的东西（dist）、测试（py\\tests）、
缓存（__pycache__）一律不放——是按“只挑程序文件”来挑的，不是按“去掉数据”来删的，以后多了别的数据文件夹也不会被带进去。
本机自用、在 git 里排除了的代码文件（.gitignore、.git/info/exclude，比如带个人项目名的模块）也不放（见 local_only）。
tools/release.py 发新版本时也用这里打包（在一份从 git 导出的干净源代码里打）。

对方解压后双击「打开工作台.bat」：得到一个空白的工作台，数据放在他解压出来的那个文件夹里的 py-data；
第一次打开时 main.py 会问他要不要下载用到的几个 Python 库（见 main.py 的 ensure_packages）。
"""
import time
import zipfile
from pathlib import Path

from wp.core import store

ROOT_NAME = "工作台"                 # 压缩包里最外层的文件夹
LAUNCHER = "打开工作台.bat"
README = "使用说明.txt"

# 打开工作台用的 bat。前面只用英文（cmd 按系统的代码页读 bat），找不到 Python 时先 chcp 65001 再说中文。
BAT = r"""@echo off
rem Opens Workpanel (Python). Your data is kept in the py-data folder next to this file.
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%~dp0py\main.py"
  exit /b
)
where pyw >nul 2>nul
if %errorlevel%==0 (
  start "" pyw -3 "%~dp0py\main.py"
  exit /b
)
chcp 65001 >nul
echo.
echo 没有找到 Python，工作台打不开。
echo.
echo 请先到 https://www.python.org/downloads/ 下载安装 Python 3.10 或更新的版本，
echo 安装时记得勾选 "Add python.exe to PATH"。装好后再双击这个文件。
echo.
pause
"""

README_TEXT = """工作台（Python 版）

怎么打开
· 双击「打开工作台.bat」。
· 电脑上要先装好 Python 3.10 或更新的版本（https://www.python.org/downloads/ ，安装时勾选 "Add python.exe to PATH"）。
· 第一次打开时，会问你要不要下载工作台用到的几个 Python 库（界面库 PySide6 等，装好后大约 250 MB），
  点「是」会出现一个黑色窗口显示下载进度，下载完工作台会自己打开。这些库装在：
  %USERPROFILE%\\.workpanel\\py-packages

这是一个空白的工作台
· 里面没有任何别人的设置、AI 接入、密钥、项目或会话。
· 你的数据都放在这个文件夹里的 py-data（第一次打开时自动建）。换电脑时把整个文件夹带走即可；
  要再分享给别人，请用工作台里的「设置 → 程序 → 分享给别人」重新打包，不要直接把这个文件夹发出去（里面有你的 py-data）。
· 用 AI 之前，先在「设置 → AI 接入」里填你自己的 AI 地址和密钥。

改源代码
· 代码在 py\\wp 里，结构和规矩见 py\\ARCHITECTURE.md。改了保存后工作台会自动载入，不用重开；改出错会在窗口最上面用红字显示。
"""


def local_only(paths):
    """
    这些文件里，哪些是本机自用、不往外给的：源代码是 git 仓库时，git 说要忽略的（.gitignore、.git/info/exclude 里写了的，
    比如带个人项目名的模块）。不是 git 仓库、没装 git、git 出错时就当都能给。返回 set(Path)。
    """
    if not (store.REPO / ".git").exists() or not paths:
        return set()
    import subprocess
    rel = {p.relative_to(store.REPO).as_posix(): p for p in paths}
    try:
        done = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(store.REPO), "check-ignore", "--no-index", "--stdin"],
                              input="\n".join(rel).encode("utf-8"), capture_output=True, timeout=15,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return set()
    if done.returncode not in (0, 1):           # 1 = 一个都不忽略
        return set()
    out = done.stdout.decode("utf-8", "replace").splitlines()
    return {rel[x.strip().strip('"')] for x in out if x.strip().strip('"') in rel}


def program_files():
    """[(在压缩包里的路径, 本机文件)]——只挑程序文件；本机自用的（见 local_only）不放。"""
    py = store.PY_ROOT
    out = [("py/main.py", py / "main.py")]
    if (py / "ARCHITECTURE.md").is_file():
        out.append(("py/ARCHITECTURE.md", py / "ARCHITECTURE.md"))
    code = [f for f in sorted((py / "wp").rglob("*.py")) if "__pycache__" not in f.parts]
    skip = local_only(code)
    for f in code:
        if f in skip:
            continue
        out.append(("py/" + f.relative_to(py).as_posix(), f))
    hl = store.REPO / "Highlighting"
    if hl.is_dir():
        for f in sorted(hl.glob("*.xshd")):
            out.append(("Highlighting/" + f.name, f))
    icon = store.REPO / "Assets" / "Workpanel.ico"           # 窗口左上角的图标（wp/kernel.py 从这里读）
    if icon.is_file():
        out.append(("Assets/Workpanel.ico", icon))
    return out


def default_name() -> str:
    return f"工作台-分享-{time.strftime('%Y-%m-%d')}.zip"


def _free_path(folder: Path, name: str) -> Path:
    target = folder / name
    n = 2
    while target.exists():
        target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return target


def make(dest_dir):
    """在 dest_dir 里打一个分享包，返回 (zip 的路径, 里面有几个文件)。同名的已经有了就加 (2)、(3)，不覆盖。"""
    folder = Path(dest_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = _free_path(folder, default_name())
    part = target.with_name(target.name + ".part")
    files = program_files()
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
            for arc, f in files:
                z.write(f, ROOT_NAME + "/" + arc)
            z.writestr(ROOT_NAME + "/" + LAUNCHER, BAT.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
            z.writestr(ROOT_NAME + "/" + README,
                       ("﻿" + README_TEXT).replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8"))
        part.replace(target)
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass
    return target, len(files) + 2
