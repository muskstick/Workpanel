"""
自测：工作台关掉（或意外退出）时没做完的任务，下次打开时可以接着做（wp.agents.resume）；关窗口时有 AI 在干活先问。

用 tools\\mock_server.py 当假的 AI（STEER-HANG：一句回答要 30 秒，用来模拟“正在干活”）。
不开窗口（offscreen），数据放临时文件夹，不调用任何真的 AI。

    python py/tests/test_resume.py
"""
import atexit
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-resume-"))
data = work / "data"
data.mkdir()
os.environ["WORKPANEL_PY_DATA"] = str(data)
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = passed = 0


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
LOG = work / "ai.log"
proc = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(LOG)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 if os.name == "nt" else 0)


def cleanup():
    try:
        proc.kill()
    except Exception:
        pass
    shutil.rmtree(work, ignore_errors=True)


atexit.register(cleanup)
end = time.time() + 10
while time.time() < end:
    try:
        with socket.create_connection(("127.0.0.1", PORT), 0.3):
            break
    except OSError:
        time.sleep(0.1)


def last_user_text():
    lines = [json.loads(x)["body"] for x in LOG.read_text(encoding="utf-8").splitlines() if x.strip()] if LOG.exists() else []
    if not lines:
        return ""
    msgs = lines[-1].get("messages") or []
    users = [m for m in msgs if m.get("role") == "user"]
    c = users[-1].get("content") if users else ""
    return c if isinstance(c, str) else " ".join(p.get("text", "") for p in c if isinstance(p, dict))


k = kernel.Kernel(app)
from wp import app as wp_app  # noqa: E402
from wp.agents import resume, runner  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

store.load(k)
c = model.cfg(k)
ai = model.new_ai("mock-openai", "openai")
ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
secret.put(ai, "ApiKey", "sk-test-not-real")
c["Ais"].append(ai)
worker = model.new_agent("服务器助手", AiId=ai["Id"])
other = model.new_agent("写手", AiId=ai["Id"])
c["Agents"][:] = [worker, other]
asked = []
answers = []


def auto(title, text, buttons):
    asked.append((title, text))
    return answers.pop(0) if answers else buttons[0]


k.runtime["auto_answer"] = auto


def saved():
    return json.loads(store.config_path().read_text(encoding="utf-8-sig"))


def busy(a):
    return model.is_busy(k, a["Id"])


# ───────────────────────── 1. 正常做完：不留记录 ─────────────────────────

runner.send(k, other["Id"], "你好")
wait_until(lambda: not busy(other), 20)
pump(0.3)
check(resume.KEY not in other and not resume.pending(k), "a turn that finishes normally leaves no record")

# ───────────────────────── 2. 开始时就记下、马上存盘（意外退出也找得回来） ─────────────────────────

runner.send(k, worker["Id"], "STEER-HANG 检查越-1 的站点，解析不在的删掉")
wait_until(lambda: busy(worker), 5)
pump(0.5)
rec = worker.get(resume.KEY)
on_disk = next(a for a in saved()["Agents"] if a["Id"] == worker["Id"]).get(resume.KEY)
check(rec and rec["Task"].endswith("解析不在的删掉") and on_disk and on_disk["Task"] == rec["Task"],
      "when a turn starts, it is recorded and saved to disk right away")

# ───────────────────────── 3. 关窗口：有 AI 在干活先问 ─────────────────────────

asked.clear()
answers[:] = ["不关了"]
ev = QtGui.QCloseEvent()
k.window.closeEvent(ev)
check(not ev.isAccepted() and asked and "服务器助手" in asked[-1][1] and busy(worker),
      "closing while an AI works asks first; 「不关了」 keeps the window and the work going")
asked.clear()
answers[:] = []
model.busy(k).discard("nobody")
check(resume.ask_close(k) is True and asked and asked[-1][0] == "关闭工作台", "「关掉」 lets it close")

# ───────────────────────── 4. 关掉：被打断的留着记录 ─────────────────────────

wp_app.stopping(k)                  # 和关窗口时一样（不真的退出这个测试）
wait_until(lambda: not busy(worker), 20)
pump(0.5)
check(worker.get(resume.KEY) and worker[resume.KEY]["Task"] == rec["Task"], "a turn cut off by closing keeps its record")
check(any("工作台关闭了" in (m.get("Content") or "") for m in worker["Messages"]), "the session says it was cut off by closing")
k.runtime.pop("closing", None)      # “下次打开”
asked.clear()
check(resume.ask_close(k) is True and not asked, "nothing works now: closing does not ask")

# ───────────────────────── 5. 下次打开：问要不要接着做 ─────────────────────────

worker[resume.KEY]["Task"] = "检查越-1 的站点，解析不在的删掉"          # 下面接着做时不要再触发假 AI 的“慢回答”
worker["Messages"].append(model.new_message("tool", "🔧 删除了站点 a.example.com"))
asked.clear()
answers[:] = ["接着做"]
got = resume.offer(k)
check(got == "接着做" and asked and "服务器助手" in asked[-1][1] and "解析不在的删掉" in asked[-1][1],
      "on reopening, it lists the unfinished tasks and asks")
wait_until(lambda: busy(worker), 5)
wait_until(lambda: not busy(worker), 20)
pump(0.3)
said = last_user_text()
check("【工作台重新打开了】" in said and "解析不在的删掉" in said, "「接着做」 sends the original task")
check("删除了站点 a.example.com" in said, "…with the operations already done (for an AI connected directly)")
check("不要重复做" in said, "…and tells it to check first and not repeat what cannot be undone")
check(resume.KEY not in worker, "the resumed turn finished normally: no record left")

# 接着做的那一轮又被打断：记录里还是最初的任务，不会一层套一层
worker["Messages"].append(model.new_message("tool", "🔧 删除了站点 b.example.com"))
worker[resume.KEY] = {"Task": "检查越-1 的站点，解析不在的删掉", "From": "", "Since": model.now_text(), "Mark": len(worker["Messages"]) - 2}
k.runtime.setdefault("resume_tasks", {})[worker["Id"]] = dict(worker[resume.KEY])
resume.mark(k, worker, resume.START + "……", "")
check(worker[resume.KEY]["Task"] == "检查越-1 的站点，解析不在的删掉", "if the resumed turn is cut off again, the record still holds the first task")

# ───────────────────────── 6. 它正忙：等它做完再交给它 ─────────────────────────

model.busy(k).add(worker["Id"])
before = len(LOG.read_text(encoding="utf-8").splitlines())
check(resume.resume(k, worker) and resume.KEY in worker, "while it is busy (say, a scheduled task), resuming waits")
pump(2.5)
check(len(LOG.read_text(encoding="utf-8").splitlines()) == before, "…nothing is sent yet")
model.busy(k).discard(worker["Id"])
wait_until(lambda: len(LOG.read_text(encoding="utf-8").splitlines()) > before, 10)
wait_until(lambda: not busy(worker), 20)
check("【工作台重新打开了】" in last_user_text(), "…and once it is free, the task is handed over")

# ───────────────────────── 7. 不用了；用户自己点停止 ─────────────────────────

other[resume.KEY] = {"Task": "写一篇稿子", "From": "", "Since": model.now_text(), "Mark": 0}
answers[:] = ["不用了"]
resume.offer(k)
check(resume.KEY not in other and resume.KEY not in next(a for a in saved()["Agents"] if a["Id"] == other["Id"]),
      "「不用了」 clears the records")
runner.send(k, worker["Id"], "STEER-HANG 再查一次")
wait_until(lambda: busy(worker), 5)
pump(0.3)
runner.stop(k, worker["Id"])
wait_until(lambda: not busy(worker), 20)
pump(0.3)
check(resume.KEY not in worker, "a turn the user stopped is not offered again")
check(resume.offer(k) is None, "with nothing unfinished, nothing is asked on reopening")

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
