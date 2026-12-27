"""
自测：保存设置（2026-12-23）。聊天记录多了 config.json 有二十几 MB，以前一次保存要先拼出一整段（有 emoji 时一百多 MB），
电脑内存紧的时候报 MemoryError，而且接连失败时每两秒往「问题」栏里加一条。

· 边编边写：读回来和内存里的完全一样（中文、emoji、各种值）；外面几层缩进、每条聊天记录一行；
· 写一份二十几 MB 的设置，临时只占几 MB（以前的写法要一百多 MB），也不比以前慢；
· 存失败了：原来的 config.json 不动、不留半截的临时文件，只报一次，过几秒自动再试，存上了就好了；
· 后台线程里叫保存照样存得上；AI 改面板前的备份也用同一种写法。

    python py/tests/test_save.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-save-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.core import model, store  # noqa: E402

passed = failed = 0


def check(ok, what):
    global passed, failed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.1):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


try:
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    a = model.new_agent("甲")
    a["Messages"] = [model.new_message("tool", f"🔧 运行命令：第 {i} 步 \"引号\" \\ 反斜杠 \n 换行 →  完成") for i in range(300)]
    a["Messages"][0]["Usage"] = {"Input": 12345, "Cached": 0, "Output": 6, "Ratio": 0.5, "Flag": True, "None": None}
    a["Empty"], a["EmptyList"], a["Nested"] = {}, [], {"x": [1, {"y": [2, 3]}], "z": {"w": "深"}}
    c["Agents"][:] = [a]
    store.save(k)
    raw = store.config_path().read_text(encoding="utf-8")
    check(json.loads(raw) == c, "round trip: what is read back equals what was in memory (Chinese, emoji, quotes, numbers, empty ones)")
    lines = raw.splitlines()
    check(sum(1 for x in lines if "🔧 运行命令：第" in x) == 300 and lines[0] == "{" and any(x.startswith('  "Agents": [') for x in lines),
          "layout: the outer levels are indented, each chat message is one line")
    check(not store.config_path().with_suffix(".json.tmp").exists(), "no temporary file is left behind")

    # 二十几 MB 的设置：临时占多少内存
    big = [dict(a, Id=f"a{n}", Messages=[model.new_message("assistant", f"🔧 第 {n}-{i} 条 " + "很长的回答" * 60) for i in range(2500)])
           for n in range(8)]
    c["Agents"][:] = big
    tracemalloc.start()
    t0 = time.perf_counter()
    store.save(k)
    spent = time.perf_counter() - t0
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    size = store.config_path().stat().st_size
    tracemalloc.start()
    json.dumps(c, ensure_ascii=False, indent=2)
    _, old_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    check(size > 15_000_000 and peak < 8_000_000 and old_peak > 10 * peak,
          f"memory: writing {size / 1e6:.0f} MB takes {peak / 1e6:.1f} MB at most (the old way took {old_peak / 1e6:.0f} MB)")
    check(json.loads(store.config_path().read_text(encoding="utf-8")) == c, f"memory: and the big one reads back the same ({spent:.1f}s with tracing)")
    c["Agents"][:] = [a]
    store.save(k)

    # 存失败
    before = store.config_path().read_bytes()
    real = store.write_json
    calls = []

    def broken(path, value):
        calls.append(path)
        Path(path).write_text("{半截", encoding="utf-8")
        raise MemoryError()
    store.write_json = broken
    errors = len(k.errors)
    a["Name"] = "乙"
    store.save(k)
    store.save(k)
    store.save(k)
    check(store.config_path().read_bytes() == before and not store.config_path().with_suffix(".json.tmp").exists(),
          "failure: config.json stays as it was and the half-written temporary file is removed")
    new_errors = k.errors[errors:]
    check(len(new_errors) == 1 and "没存上" in new_errors[0]["where"] and "自动再试" in new_errors[0]["where"],
          f"failure: three failures in a row are reported once, saying it will try again ({[e['where'] for e in new_errors]})")
    store.write_json = real
    pump(store.RETRY_MS / 1000 + 1.5)
    saved = json.loads(store.config_path().read_text(encoding="utf-8"))
    check(saved["Agents"][0]["Name"] == "乙" and not k.runtime.get("save_failing") and len(k.errors) == errors + 1,
          "failure: a few seconds later it tries again by itself and the change is saved")

    # 后台线程里叫保存
    a["Name"] = "丙"
    threading.Thread(target=lambda: store.save(k), daemon=True).start()
    pump(0.8)
    check(json.loads(store.config_path().read_text(encoding="utf-8"))["Agents"][0]["Name"] == "丙", "a save asked for from a background thread is written too")

    where = store.backup_panel(k)
    check(json.loads(Path(where).read_text(encoding="utf-8")) == c, "the backup before the AI changes the panel is written the same way")
finally:
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
