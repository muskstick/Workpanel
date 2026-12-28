"""
自测：上级等下级时也能接新活（wp.agents.background，2026-12-28 用户要的：上级在等服务器 1 的助手干活，
他临时让上级去服务器 2 做别的，不用等服务器 1 做完）。AI 用 tools\\mock_server.py 假扮，只用 18905 端口，不连真的 AI。

· 上级在等下级时你说话（插话）：下级转到后台接着做，上级马上看你的话、去做新的事（服务器 2），两边同时在做；
· 后台做完：结果自动交回上级，上级在新的一轮里收尾；上级正忙就排队，忙完再交；要验收的照样能验收；
· “打断并发送”照旧连同下级一起停；上级的“停止”只停它还在等的，停不到后台的；后台的在它自己那里停，停下也告诉上级；
· 聊天方框写出谁在后台做。

    python py/tests/test_background.py
"""
import os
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
work = Path(tempfile.mkdtemp(prefix="wp-background-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18905

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import background, reports, run_context, runner  # noqa: E402
from wp.core import model, secret, store  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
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


def wait_until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        pump(0.05)
    return bool(cond())


def wait_port(port, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


log = work / "ai.log"
flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)

try:
    check(wait_port(PORT), "setup: the mock AI is listening")
    k = kernel.Kernel(app)
    store.load(k)
    c = model.cfg(k)
    ai = model.new_ai("mock", "openai")
    ai.update({"BaseUrl": f"http://127.0.0.1:{PORT}/v1", "Model": "mock"})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"][:] = [ai]
    boss = model.new_agent("总管", AiId=ai["Id"])
    s1 = model.new_agent("服务器1助手", AiId=ai["Id"], ParentId=boss["Id"])
    s2 = model.new_agent("服务器2助手", AiId=ai["Id"], ParentId=boss["Id"])
    c["Agents"][:] = [boss, s1, s2]
    c["RequireReview"] = False
    c["DefaultAiId"] = ai["Id"]
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    everyone = [boss, s1, s2]

    def busy(a):
        return model.is_busy(k, a["Id"])

    def settle(timeout=60):
        """都停下来了：没人在做、后台没有、也没有排着等交回的结果（连续一小会儿都这样）。"""
        end = time.time() + timeout
        quiet = None
        while time.time() < end:
            pump(0.05)
            calm = not any(busy(a) for a in everyone) and not background.jobs(k) and not any(a.get(reports.KEY) for a in everyone)
            if calm:
                quiet = quiet or time.time()
                if time.time() - quiet > 1.0:
                    return True
            else:
                quiet = None
        return False

    def tool_lines(a):
        return [m.get("Content") or "" for m in a["Messages"] if m.get("Role") == "tool"]

    def came_back(word):
        """上级会话里，后台做完交回来的那条（任务里有 word）。"""
        return next((m for m in boss["Messages"] if m.get("Role") == "user" and "【你交给「" in (m.get("Content") or "")
                     and word in (m.get("Content") or "")), None)

    # 什么时候能转到后台：只有上级在做最外层的那一轮（用户、定时任务交代的）
    top = run_context.RunContext(k)
    top.live = run_context.LiveRun(k, boss, top)
    deep = run_context.RunContext(k, depth=1)
    deep.live = run_context.LiveRun(k, boss, deep)
    check(background.movable(top) and not background.movable(deep),
          "only a boss working on something given to it directly can move a wait to the background (not while it works for its own boss)")

    # 聊天方框：看着上级
    from wp.ui import board as boards  # noqa: E402
    chat_section = next(s for s in c["Sections"] if any(model.kind_of(w) == "Chat" for w in s["Widgets"]))
    next(w for w in chat_section["Widgets"] if model.kind_of(w) == "Chat")["AgentId"] = boss["Id"]
    b = boards.Board(k, chat_section)
    b.resize(1400, 900)
    b.show()
    pump(0.4)
    info = b.findChild(QtWidgets.QWidget, "ChatWidget").findChild(QtWidgets.QLabel, "Info")

    # ───────── 1. 用户说的情况：等服务器 1 时，让它去服务器 2 ─────────
    runner.send(k, boss["Id"], "CMD-BG:服务器1助手:BG-SLOW-8 检查服务器1")
    check(wait_until(lambda: busy(s1), 15), "the boss hands server 1's check to 服务器1助手 and waits")
    pump(0.6)
    check(runner.stops_boss(k, s1["Id"]), "while the boss waits, stopping 服务器1助手 still stops the boss's whole run (as before)")
    t0 = time.time()
    runner.send(k, boss["Id"], "CMD-BG:服务器2助手:BG-SLOW-2 检查服务器2")       # 它在忙：和会话框一样，当作插话
    check(wait_until(lambda: busy(s2), 10) and busy(s1), "the boss does not wait: 服务器2助手 starts while 服务器1助手 is still working")
    check(time.time() - t0 < 6, f"…right away ({time.time() - t0:.1f} s), not after server 1 is done")
    check(background.jobs(k).get(s1["Id"], {}).get("Boss") == boss["Id"], "server 1's job is now recorded as running in the background")
    check(any("服务器1助手" in line and "转到后台接着做" in line for line in tool_lines(boss)),
          "the boss's session shows that 服务器1助手 moved to the background")
    check(any("转到后台接着做" in line and "停止" in line for line in tool_lines(s1)),
          "服务器1助手's own session says so, and that its stop button stops just it")
    check(not runner.stops_boss(k, s1["Id"]), "in the background, stopping 服务器1助手 only stops it")
    pump(0.3)
    check("后台还在做：「服务器1助手」" in info.toolTip(), f"the boss's chat box says who is working in the background ({info.toolTip()[-60:]!r})")
    check(wait_until(lambda: not busy(boss) and not busy(s2), 20) and busy(s1),
          "the boss finishes the server 2 job (and its turn) while server 1 is still working")
    check(any(m.get("Role") == "assistant" and "检查服务器2" in (m.get("Content") or "") for m in boss["Messages"]),
          "the boss got server 2's result in the same turn")
    check(settle(60), "server 1 finishes later and everything settles")
    got = came_back("BG-SLOW-8 检查服务器1")
    check(got is not None and got.get("From") == "服务器1助手" and got.get("Peer") and "收到" in got.get("Content", ""),
          "server 1's result came back to the boss by itself, with the task it was given")
    after = boss["Messages"][boss["Messages"].index(got) + 1:] if got is not None else []
    check(any(m.get("Role") == "assistant" and (m.get("Content") or "").strip() for m in after), "…and the boss handled it in a turn of its own")
    pump(0.3)
    check("后台" not in info.toolTip(), "once it is back, the chat box no longer mentions the background")

    # ───────── 2. 上级正忙时做完：排队，忙完再交 ─────────
    runner.send(k, boss["Id"], "CMD-BG:服务器1助手:BG-SLOW-3 排队用的检查")
    check(wait_until(lambda: busy(s1), 15), "again: server 1 starts")
    pump(0.4)
    runner.send(k, boss["Id"], "CMD-BG:服务器2助手:BG-SLOW-9 很久的检查")
    check(wait_until(lambda: busy(s2), 10), "…the boss moves it to the background and waits on server 2 for a long while")
    check(wait_until(lambda: not busy(s1), 15) and busy(boss), "server 1 finishes while the boss is still busy")
    pump(0.5)
    check(any(r.get("Kind") == "result" for r in reports.pending(boss)), "its result waits in the boss's queue (saved, not lost)")
    check(settle(60) and came_back("排队用的检查") is not None, "when the boss is free, the queued result is handed over")

    # ───────── 3. “打断并发送”照旧：连同下级一起停 ─────────
    runner.send(k, boss["Id"], "CMD-BG:服务器1助手:BG-SLOW-8 会被打断的检查")
    check(wait_until(lambda: busy(s1), 15), "server 1 starts")
    pump(0.6)
    runner.steer(k, boss["Id"], "先停一下 INTERRUPT-NOW", interrupt=True)
    check(wait_until(lambda: not busy(s1), 10) and s1["Id"] not in background.jobs(k),
          "“打断并发送” stops server 1's part as before (nothing goes to the background)")
    check(settle(60) and came_back("会被打断的检查") is None, "…and nothing comes back later")

    # ───────── 4. 上级的“停止”停不到后台的；后台的在它自己那里停 ─────────
    runner.send(k, boss["Id"], "CMD-BG:服务器1助手:BG-SLOW-12 第三次检查服务器1")
    check(wait_until(lambda: busy(s1), 15), "server 1 starts")
    pump(0.4)
    runner.send(k, boss["Id"], "CMD-BG:服务器2助手:BG-SLOW-12 第三次检查服务器2")
    check(wait_until(lambda: busy(s2) and s1["Id"] in background.jobs(k), 10), "server 1 in the background, the boss waits on server 2")
    runner.stop(k, boss["Id"])
    check(wait_until(lambda: not busy(s2) and not busy(boss), 10) and busy(s1),
          "stopping the boss stops what it was still waiting on (server 2), not what went to the background (server 1)")
    runner.stop(k, s1["Id"])
    check(wait_until(lambda: not busy(s1), 10), "server 1 stops from its own stop")
    check(settle(60), "it settles")
    stopped = came_back("第三次检查服务器1")
    check(stopped is not None and "没做完就停下了" in stopped.get("Content", ""), "the boss is told that the background job was stopped")

    # ───────── 5. 要验收：交回来的那一轮里照样能验收 ─────────
    c["RequireReview"] = True
    runner.send(k, boss["Id"], "CMD-BG:服务器1助手:BG-SLOW-4 要验收的检查")
    check(wait_until(lambda: busy(s1), 15), "server 1 starts (review on)")
    pump(0.4)
    runner.send(k, boss["Id"], "顺便说一句 PLAIN-NOTE")
    check(wait_until(lambda: s1["Id"] in background.jobs(k), 5), "it moves to the background")
    check(settle(60), "it settles")
    check(any("已验收通过" in line for line in tool_lines(boss)), "the boss could accept the background result in the turn it came back in")
    check(any("验收通过了这件事" in line for line in tool_lines(s1)), "…and 服务器1助手 is told it passed")
    c["RequireReview"] = False
finally:
    mock.kill()

print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
