"""
自测：撤回还没交给 AI 的话（2026-12-06 加的）。不开窗口，AI 用 tools\\mock_server.py 假扮，只用 18885 端口。

· 它在干活时插的话，还在排队（“⏳ 插话”）：能撤回，模型从头到尾看不到这句话；
· 上级在等下级交回结果时插的话：2026-12-28 起不再排到下级做完（下级转到后台，见 test_background），马上交给它，撤回不了；
· 开启这一轮的那句话，它还什么都没回：能撤回——这一轮停下，以后的轮次里也没有这句话；
· 已经交给它了、已经处理完了、Claude Code 这类外部智能体已经拿到了：撤回不了，说清楚为什么；
· 会话框：右键自己的话有“撤回”，撤回后那句话变灰写着“已撤回”，原话放回输入框。

    python py/tests/test_withdraw.py
"""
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
work = Path(tempfile.mkdtemp(prefix="wp-withdraw-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18885

from PySide6 import QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import background, reports, runner  # noqa: E402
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


def requests():
    if not log.exists():
        return ""
    return log.read_text(encoding="utf-8")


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
    writer = model.new_agent("写手", AiId=ai["Id"], ParentId=boss["Id"])
    c["Agents"][:] = [boss, writer]
    c["RequireReview"] = False
    c["DefaultAiId"] = ai["Id"]
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    everyone = [boss, writer]

    def idle(timeout=60):
        """都停下来了：没人在做、后台没有、也没有排着等交回上级的结果（连续一小会儿都这样）。"""
        end = time.time() + timeout
        quiet = None
        while time.time() < end:
            pump(0.05)
            if any(model.is_busy(k, a["Id"]) for a in everyone) or background.jobs(k) or any(a.get(reports.KEY) for a in everyone):
                quiet = None
            elif quiet is None:
                quiet = time.time()
            elif time.time() - quiet > 0.6:
                break
        pump(0.2)

    def bubble_of(agent, text):
        return next((m for m in reversed(agent["Messages"]) if m.get("Role") == "user" and m.get("Content") == text), None)

    # ───────── 1. 插话还在排队：撤回，模型从头到尾看不到 ─────────
    runner.send(k, boss["Id"], "SLOW-REPLY-4 先慢慢说")
    pump(1.0)
    runner.steer(k, boss["Id"], "WITHDRAW-ONE 不要了的话")
    msg = bubble_of(boss, "WITHDRAW-ONE 不要了的话")
    line = boss["Messages"][-1]
    check("右键这句话可以撤回" in line.get("Content", ""), f"the queued line says it can be withdrawn ({line.get('Content', '')[:40]!r})")
    ok, why = runner.can_withdraw(k, boss["Id"], msg)
    check(ok, f"a queued interjection can be withdrawn ({why})")
    ok, why = runner.withdraw(k, boss["Id"], msg)
    check(ok and msg.get("Withdrawn") and msg.get("NotSent") and "已撤回" in line["Content"], f"withdrawn: marked on the bubble and the line ({why})")
    idle()
    check("WITHDRAW-ONE" not in requests(), "the model never saw the withdrawn interjection")
    check(not any(m.get("Role") == "tool" and "交给它了" in (m.get("Content") or "") for m in boss["Messages"][-4:]),
          "no 'delivered' line for it either")
    ok, why = runner.can_withdraw(k, boss["Id"], msg)
    check(not ok and why, f"once the run is over there is nothing to withdraw ({why})")

    # ───────── 2. 上级在等下级：插话不再排到下级做完（下级转到后台），马上交给它，也就撤回不了 ─────────
    runner.send(k, boss["Id"], "CMD-TELL-WRITER:SLOW-REPLY-4 写一句诗")
    end = time.time() + 10
    while time.time() < end and not model.is_busy(k, writer["Id"]):
        pump(0.05)
    pump(0.5)
    runner.steer(k, boss["Id"], "WAITING-TWO 等下级时插的话")
    msg2 = bubble_of(boss, "WAITING-TWO 等下级时插的话")
    end = time.time() + 5
    while time.time() < end and "WAITING-TWO" not in requests():
        pump(0.05)
    check("WAITING-TWO" in requests() and model.is_busy(k, writer["Id"]),
          "while the boss waits on a subordinate, an interjection reaches it right away (the subordinate goes on in the background)")
    ok, why = runner.can_withdraw(k, boss["Id"], msg2)
    check(not ok, f"…so it can no longer be withdrawn ({why})")
    idle()
    check(any("写一句诗" in (m.get("Content") or "") for m in writer["Messages"])
          and any(m.get("Role") == "user" and "【你交给「写手」" in (m.get("Content") or "") for m in boss["Messages"]),
          "the delegation still finished and its result came back to the boss by itself")

    # ───────── 3. 交出去以后撤回不了 ─────────
    runner.send(k, boss["Id"], "SLOW-REPLY-3 再慢慢说")
    pump(0.8)
    runner.steer(k, boss["Id"], "TAKEN 已经交出去的话")
    msg3 = bubble_of(boss, "TAKEN 已经交出去的话")
    live = runner.live_run(k, boss["Id"])
    taken = live.take()                    # 就像引擎马上要把它交给模型了
    ok, why = runner.can_withdraw(k, boss["Id"], msg3)
    check(not ok and "交给它了" in why, f"an interjection already handed over cannot be withdrawn ({why})")
    live.back(taken)
    idle()

    # ───────── 4. 开启这一轮的那句话：它还没回，撤回 = 停下这一轮，以后也没有这句话 ─────────
    runner.send(k, boss["Id"], "SLOW-REPLY-6 WITHDRAW-FIRST 发错了的话")
    pump(1.0)
    first = bubble_of(boss, "SLOW-REPLY-6 WITHDRAW-FIRST 发错了的话")
    ok, why = runner.can_withdraw(k, boss["Id"], first)
    check(ok, f"the message that started the run can be withdrawn while nothing has come back ({why})")
    t0 = time.time()
    ok, why = runner.withdraw(k, boss["Id"], first)
    idle(20)
    check(ok and not model.is_busy(k, boss["Id"]) and time.time() - t0 < 5, f"withdrawing it stops the run quickly ({time.time() - t0:.1f} s; {why})")
    check(first.get("Withdrawn") and not any("已停止" in (m.get("Content") or "") for m in boss["Messages"][-3:]),
          "it shows as withdrawn, without an extra 'stopped' line")
    before = requests().count("WITHDRAW-FIRST")
    runner.send(k, boss["Id"], "下一句")
    idle()
    check(requests().count("WITHDRAW-FIRST") == before, "later turns do not carry the withdrawn message")

    # 它已经开始回应了：撤回不了
    runner.send(k, boss["Id"], "CMD-TELL-WRITER:SLOW-REPLY-3 再写一句")
    end = time.time() + 10
    while time.time() < end and not model.is_busy(k, writer["Id"]):
        pump(0.05)
    started = bubble_of(boss, "CMD-TELL-WRITER:SLOW-REPLY-3 再写一句")
    ok, why = runner.can_withdraw(k, boss["Id"], started)
    check(not ok and "开始回应" in why, f"once it has started acting on it, it cannot be withdrawn ({why})")
    # 外部智能体（Claude Code 等）一收到就记进自己的会话了：开启这一轮的那句话撤回不了（排队的插话照样能撤回）
    real_external = model.is_external
    model.is_external = lambda a: True
    try:
        ok, why = runner.can_withdraw(k, boss["Id"], started)
        check(not ok and "外部智能体" in why, f"an external agent's first message cannot be withdrawn ({why})")
    finally:
        model.is_external = real_external
    task = next(m for m in reversed(writer["Messages"]) if m.get("Role") == "user")
    ok, why = runner.can_withdraw(k, writer["Id"], task)
    check(not ok, f"a task its boss handed down is not the user's to withdraw ({why})")
    idle()

    # ───────── 5. 会话框：右键撤回，变灰，原话放回输入框 ─────────
    from wp.ui import board as boards  # noqa: E402
    chat_section = next(s for s in c["Sections"] if any(model.kind_of(w) == "Chat" for w in s["Widgets"]))
    chat_widget = next(w for w in chat_section["Widgets"] if model.kind_of(w) == "Chat")
    chat_widget["AgentId"] = boss["Id"]
    b = boards.Board(k, chat_section)
    b.resize(1400, 900)
    b.show()
    pump(0.4)
    view = b.findChild(QtWidgets.QWidget, "ChatWidget")
    runner.send(k, boss["Id"], "SLOW-REPLY-5 界面上的一轮")
    pump(0.8)
    runner.steer(k, boss["Id"], "UI-WITHDRAW 右键撤回的话")
    pump(0.4)
    from wp.ui.widgets import chat_messages  # noqa: E402
    target = bubble_of(boss, "UI-WITHDRAW 右键撤回的话")
    bub = next((w for w in b.findChildren(chat_messages.Bubble) if w.msg is target), None)
    check(bub is not None, "the interjection is on screen")
    if bub is not None:
        menu = bub._menu(bub.mapToGlobal(bub.rect().center()))
        acts = [a for a in menu.actions() if a.objectName() == "WithdrawAction"]
        check(acts and acts[0].isEnabled() and acts[0].text().startswith("撤回这句话"), f"right-click shows an enabled 撤回 ({[a.text() for a in menu.actions()]})")
        menu.close()
        view.input.clear()
        acts[0].trigger()
        pump(0.3)
        check(target.get("Withdrawn") and bub.frame.property("kind") == "withdrawn" and "已撤回" in bub.who.text(),
              f"the bubble turns grey and says 已撤回 ({bub.who.text()!r})")
        check(view.input.toPlainText() == "UI-WITHDRAW 右键撤回的话", "the words are back in the input box, ready to edit and resend")
        menu2 = bub._menu(bub.mapToGlobal(bub.rect().center()))
        check(not [a for a in menu2.actions() if a.objectName() == "WithdrawAction"], "a withdrawn message offers no second withdraw")
        menu2.close()
    idle()
    check("UI-WITHDRAW" not in requests(), "the model never saw it")
    pending = bubble_of(boss, "下一句")
    menu3 = next(w for w in b.findChildren(chat_messages.Bubble) if w.msg is pending)._menu(bub.mapToGlobal(bub.rect().center()))
    check([a.text() for a in menu3.actions()] == ["复制"], "when it is not working, the menu only has 复制")
    menu3.close()
    store.save(k)
    saved = json.loads(store.config_path().read_text(encoding="utf-8-sig"))
    sb = next(a for a in saved["Agents"] if a["Id"] == boss["Id"])
    # 第 1、4、5 段各撤回一句（第 2 段等下级时的插话现在马上交给它，撤回不了）
    check(sum(1 for m in sb["Messages"] if m.get("Withdrawn")) == 3, "withdrawn messages are saved as withdrawn")
    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
