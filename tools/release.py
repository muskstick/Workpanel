"""
发新版本（2026-12-07 起工作台只有 Python 版；以前 C# 版的发布脚本在 legacy-csharp/tools/release.ps1）。

    python tools/release.py 1.3.0 --notes 说明.md            正式发：打标签、推送、在 GitHub 建发布页
    python tools/release.py 1.3.0 --notes 说明.md --dry-run  只打包，看看包里有什么，什么都不推、不发

做的事：
1. 核对：py/wp/version.py 里的 VERSION 要等于这次的版本号；没有没提交的改动（本机自用、git 里排除了的不算）；
   标签 v<版本> 还没有；装了 gh 并且登录了（--dry-run 不查 gh）。
2. 打包：用 git archive 从这次提交导出一份干净的源代码（没提交的、本机自用的文件都不在里面），
   用里面的 wp/core/share.py 打分享包，改名成 Workpanel-<版本>.zip——只有程序文件，没有任何人的数据。
3. 打标签 v<版本>（附注标签），推送当前分支和这个标签到 origin。
4. 用 gh 在 origin 那个 GitHub 仓库建发布页「Workpanel <版本>」，附上分享包，说明用 --notes 的文件，标成最新。
"""
import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args, capture=True, check=True, **kw):
    done = subprocess.run(list(args), cwd=ROOT, capture_output=capture, **kw)
    if check and done.returncode != 0:
        err = (done.stderr or b"").decode("utf-8", "replace").strip() if capture else ""
        raise SystemExit(f"失败：{' '.join(map(str, args))}\n{err}")
    return done


def out(*args):
    return run(*args).stdout.decode("utf-8", "replace").strip()


def find_gh():
    gh = shutil.which("gh")
    if gh:
        return gh
    for base in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        for sub in ("GitHub CLI", "Programs\\GitHub CLI"):
            p = Path(base or "") / sub / "gh.exe"
            if base and p.is_file():
                return str(p)
    return None


def repo_slug():
    url = out("git", "remote", "get-url", "origin")
    m = re.search(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not m:
        raise SystemExit(f"origin 不是 GitHub 上的仓库：{url}")
    return m.group(1)


def version_in_code():
    text = (ROOT / "py" / "wp" / "version.py").read_text(encoding="utf-8")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def build_package(version, dest):
    """从 HEAD 导出干净的源代码，用它自己的 share.py 打包。返回 zip 的路径。"""
    work = Path(tempfile.mkdtemp(prefix="workpanel-release-"))
    src = work / "src"
    tar = run("git", "archive", "--format=tar", "HEAD").stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        t.extractall(src, filter="data") if sys.version_info >= (3, 12) else t.extractall(src)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from wp.core import share; "
            "p, n = share.make(sys.argv[2]); print(p); print(n)")
    env = dict(os.environ)
    env.pop("WORKPANEL_PY_DATA", None)
    done = subprocess.run([sys.executable, "-c", code, str(src / "py"), str(work / "out")], capture_output=True, env=env)
    if done.returncode != 0:
        raise SystemExit("打包失败：\n" + done.stderr.decode("utf-8", "replace"))
    made = Path(done.stdout.decode("utf-8", "replace").splitlines()[0].strip())
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"Workpanel-{version}.zip"
    if target.exists():
        target.unlink()
    shutil.move(str(made), target)
    shutil.rmtree(work, ignore_errors=True)
    return target


def main():
    ap = argparse.ArgumentParser(description="发工作台的新版本")
    ap.add_argument("version", help="比如 1.3.0（要和 py/wp/version.py 里的一样）")
    ap.add_argument("--notes", required=True, help="这一版的说明（UTF-8 文本文件），会写在发布页上")
    ap.add_argument("--dry-run", action="store_true", help="只打包，不打标签、不推送、不发布")
    ap.add_argument("--out", default="", help="分享包放在哪个文件夹（默认是系统的临时文件夹）")
    a = ap.parse_args()

    version = a.version.strip().lstrip("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit("版本号写成 x.y.z，比如 1.3.0")
    if version_in_code() != version:
        raise SystemExit(f"py/wp/version.py 里写的是 {version_in_code() or '（没写）'}，和 {version} 对不上：先改那里、提交，再来发。")
    notes = Path(a.notes)
    if not notes.is_file():
        raise SystemExit(f"找不到说明文件：{notes}")
    dirty = out("git", "status", "--porcelain")
    if dirty:
        raise SystemExit("还有没提交的改动，先提交再发：\n" + dirty)
    tag = f"v{version}"
    if out("git", "tag", "--list", tag):
        raise SystemExit(f"标签 {tag} 已经有了：换一个更大的版本号。")
    gh = None
    if not a.dry_run:
        gh = find_gh()
        if gh is None:
            raise SystemExit("没装 GitHub CLI（gh）：winget install --id GitHub.cli，然后 gh auth login 登录。")
        if run(gh, "auth", "status", check=False).returncode != 0:
            raise SystemExit("gh 还没登录：先运行 gh auth login。")

    dest = Path(a.out) if a.out else Path(tempfile.gettempdir()) / f"workpanel-release-{version}"
    package = build_package(version, dest)
    print(f"分享包：{package}（{package.stat().st_size} 字节）")
    if a.dry_run:
        print("试运行：没打标签、没推送、没发布。")
        return

    slug = repo_slug()
    run("git", "tag", "-a", tag, "-m", f"Workpanel {version}")
    run("git", "push", "origin", "HEAD", f"refs/tags/{tag}", capture=False)
    run(gh, "release", "create", tag, str(package), "--repo", slug, "--title", f"Workpanel {version}",
        "--notes-file", str(notes), "--latest", capture=False)
    print(f"发好了：https://github.com/{slug}/releases/tag/{tag}")


if __name__ == "__main__":
    main()
