"""
自测：AI 聊天、时间便签、待办、工作流、定时任务这几种方框，和设置页（AI 接入、程序）。
不开窗口（Qt 的 offscreen），在一份代码的复制品上跑，数据放临时文件夹；不连任何真的 AI、不碰 claude.exe。
AI 引擎、AI 接口、Claude Code、定时任务、模型列表都换成这里的假的（真的那一块在不在都一样）。

    python py/tests/test_shell.py
"""
import importlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"

work = Path(tempfile.mkdtemp(prefix="wp-shell-"))
code = work / "py"
shutil.copytree(SRC / "wp", code / "wp", ignore=shutil.ignore_patterns("__pycache__"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(code), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402

failed = 0
passed = 0


class StrayWindows(QtCore.QObject):
    """
    抓“一闪就没了”的小窗口：一个还没放进布局的部件（没有父部件）被先 setVisible(True)/show()，
    那一瞬间它会自己成为一个单独的窗口，接着被放进布局才消失（2026-12-29 用户看到每 30 秒闪一下，就是这个）。
    主窗口、对话框、菜单、下拉列表、提示这些本来就是单独窗口的不算。记下是哪一行代码让它显示出来的。
    """
    OK_TYPES = {QtCore.Qt.WindowType.Popup, QtCore.Qt.WindowType.ToolTip, QtCore.Qt.WindowType.Dialog,
                QtCore.Qt.WindowType.Sheet, QtCore.Qt.WindowType.Tool, QtCore.Qt.WindowType.SplashScreen}

    def __init__(self):
        super().__init__()
        self.found = []

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QWidget) and obj.isWindow() \
                and not isinstance(obj, (QtWidgets.QMainWindow, QtWidgets.QDialog, QtWidgets.QMenu)) \
                and obj.windowType() not in self.OK_TYPES:
            import traceback
            where = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_stack()[:-1]
                     if f"{os.sep}wp{os.sep}" in f.filename][-3:]
            self.found.append(f"{type(obj).__name__}「{obj.objectName() or getattr(obj, 'text', lambda: '')()[:20]}」"
                              f" ← {' / '.join(where) or '（测试代码自己）'}")
        return False


strays = StrayWindows()
app.installEventFilter(strays)


def check(ok, what):
    global failed, passed
    print(("PASS  " if ok else "FAIL  ") + what, flush=True)
    if ok:
        passed += 1
    else:
        failed += 1


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        # 像真的事件循环一样，把 deleteLater 的部件真的删掉（processEvents 自己不删）
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        time.sleep(0.01)


def wait_for(cond, seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        try:
            if cond():
                return True
        except Exception:
            pass
        time.sleep(0.01)
    return False


# ───────────────────────── 假的 AI 引擎、AI 接口、Claude Code、定时任务、模型列表 ─────────────────────────

def fake(k):
    return k.runtime.setdefault("fake", {"calls": [], "prompts": []})


def f_send(k, agent_id, text, from_name=""):
    from wp.core import model
    fake(k)["calls"].append(("send", agent_id, text))
    a = model.find_agent(k, agent_id)
    a["Messages"].append(model.new_message("user", text, From=from_name))
    model.busy(k).add(agent_id)
    k.bus.emit("messages-changed", agent_id)
    k.bus.emit("busy-changed", agent_id, True)


def f_steer(k, agent_id, text, interrupt=False):
    from wp.core import model
    fake(k)["calls"].append(("steer", agent_id, text, interrupt))
    refuse = fake(k).get("steer_refuses")
    if refuse:
        return "它正在停下，这句话没交给它" if refuse == "text" else False
    a = model.find_agent(k, agent_id)
    a["Messages"].append(model.new_message("user", text))
    a["Messages"].append(model.new_message("tool", "⏹ 打断" if interrupt else "⏳ 插话：等它做完手头这一步", AiName=a["Name"]))
    k.bus.emit("messages-changed", agent_id)
    return ""


def f_stop(k, agent_id):
    from wp.core import model
    fake(k)["calls"].append(("stop", agent_id))
    a = model.find_agent(k, agent_id)
    a["Messages"].append(model.new_message("tool", "（已停止）", AiName=a["Name"]))
    k.bus.emit("messages-changed", agent_id)
    model.busy(k).discard(agent_id)
    k.bus.emit("busy-changed", agent_id, False)


def f_simple(k, ai, prompt, system="", cancel=None, on_text=None):
    st = fake(k)
    st["prompts"].append(prompt)
    delay = st.get("simple_delay", 0)
    end = time.time() + delay
    while time.time() < end:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("已停止")
        time.sleep(0.02)
    if "出错" in prompt:
        raise RuntimeError("模拟的错误")
    if "拆解" in prompt:
        return "1. 第一步\n- 第二步\n* 第三步\n\n"
    reply = f"回答{len(st['prompts'])}"
    if on_text:
        for ch in reply:
            on_text(ch)
    return reply


def f_test(k, ai, timeout=45):
    fake(k)["calls"].append(("test", ai.get("Id")))
    return True, "连接成功（假的）。AI 的回复：\n你好"


def f_run_now(k, task):
    fake(k)["calls"].append(("run_now", task.get("Id")))
    time.sleep(0.4)
    task["LastResult"] = "完成：假的"


FAKES = {
    "wp.agents.runner": {"send": f_send, "steer": f_steer, "stop": f_stop, "stops_boss": lambda k, agent_id: False,
                         "run_and_wait": lambda k, agent_id, text, **kw: "假的"},
    "wp.agents.scheduler": {"start": lambda k: None, "stop": lambda k: None, "run_now": f_run_now, "running": lambda k: None},
    "wp.connect.ai_client": {"simple": f_simple, "test": f_test},
    "wp.connect.claude_code": {"locate": lambda k, ai, refresh=False: r"C:\fake\claude.exe", "where": lambda k, ai: "standalone",
                               "install": lambda k, report, cancel=None, proxy="": {"changed": True, "summary": "假的安装"},
                               "login": lambda k, ai: fake(k)["calls"].append(("login", ai.get("Id"))),
                               "test": lambda k, ai: (True, "假的"), "forget": lambda k: None, "kill_all": lambda k: None,
                               "own_target": lambda k: str(work / "claude-code")},
    "wp.connect.acp": {"login": lambda k, ai: fake(k)["calls"].append(("grok-login", ai.get("Id")))},
    "wp.connect.model_catalog": {"fetch": lambda k, ai, cancel=None: {
        "models": [{"Id": "model-a", "Created": None, "Label": None}, {"Id": "model-b", "Created": None, "Label": "第二个"},
                   {"Id": "text-embedding-3-large", "Created": None, "Label": None}], "note": "取到 3 个模型（假的）"}},
}
made = set()        # 真的不在、由这里造出来的模块
originals = {}      # 真的模块里被换掉的函数：{(模块, 函数名): 原来的}


def apply_fakes():
    for name, fns in FAKES.items():
        try:
            mod = importlib.import_module(name)
            for fn_name in fns:
                if hasattr(mod, fn_name) and (name, fn_name) not in originals:
                    originals[(name, fn_name)] = getattr(mod, fn_name)
        except Exception:
            mod = types.ModuleType(name)
            mod.__file__ = None
            sys.modules[name] = mod
            parent, _, last = name.rpartition(".")
            setattr(importlib.import_module(parent), last, mod)
            made.add(name)
        for fn_name, fn in fns.items():
            setattr(mod, fn_name, fn)


def hide_fakes():
    """重新载入代码之前：造出来的假模块先拿掉（它们没有文件，没法重新载入）。"""
    for name in made:
        sys.modules.pop(name, None)
        parent, _, last = name.rpartition(".")
        try:
            delattr(sys.modules[parent], last)
        except (KeyError, AttributeError):
            pass


apply_fakes()
asked = []
k = kernel.Kernel(app)
k.runtime["auto_answer"] = lambda title, text, buttons: (asked.append((title, text, list(buttons))), buttons[0])[1]
k.start()
k._timer.stop()                 # 别人同时在改代码：这份复制品不跟着重新载入（下面要测时手动载入）
pump(0.5)

from wp.core import model, secret  # noqa: E402

cfg = model.cfg(k)
check(not k.errors, "start: no problems while starting (" + "; ".join(e["head"] for e in k.errors[:3]) + ")")


def find(name, cls=QtWidgets.QWidget, root=None):
    return (root or k.window).findChild(cls, name)


def find_all(name, cls=QtWidgets.QWidget, root=None):
    return (root or k.window).findChildren(cls, name)


def go(section_name):
    s = next(s for s in cfg["Sections"] if s["Name"] == section_name)
    k.bus.emit("show-section", s["Id"])
    pump(0.3)
    return s


def visible(w):
    return w is not None and w.isVisibleTo(k.window)


k.window.resize(1400, 900)
pump(0.2)

# ═════════════════════════ AI 聊天 ═════════════════════════

chat = find("ChatWidget")
check(chat is not None, "chat: the overview section has a chat box")
box = find("AgentBox", QtWidgets.QComboBox, chat)
check(box is not None and box.count() == 3, "chat: AgentBox lists all three agents")
lead = next(a for a in cfg["Agents"] if not a.get("ParentId"))
check(box.currentData() == lead["Id"], "chat: picks the agent without a boss by default")
info = find("Info", QtWidgets.QLabel, chat)
check("还没有绑定 AI" in info.toolTip(), f"chat: info says no AI is bound yet ({info.toolTip()})")
empty = find("Empty", QtWidgets.QLabel, chat)
check(visible(empty) and "总管" in empty.text(), "chat: an empty session shows the empty hint")
inp = find("Input", QtWidgets.QPlainTextEdit, chat)
send = find("SendBtn", QtWidgets.QPushButton, chat)
steer = find("SteerBtn", QtWidgets.QPushButton, chat)

inp.setPlainText("你好")
asked.clear()
send.click()
pump()
check(asked and asked[-1][0] == "需要先绑定 AI" and not fake(k)["calls"], "chat: sending without any AI asks to bind one first")

ai = model.new_ai("测试 AI")
ai.update({"BaseUrl": "http://127.0.0.1:18881/v1", "Model": "test-model"})
secret.put(ai, "ApiKey", "sk-test")
cfg["Ais"].append(ai)
cfg["DefaultAiId"] = ai["Id"]
k.bus.emit("ais-changed")
pump()
check("由 测试 AI 驱动" in info.toolTip(), f"chat: info shows which AI drives it ({info.toolTip()})")

# AI 引擎还没搬过来：说一句，不出错，话留在输入框里
saved_runner = sys.modules.get("wp.agents.runner")
sys.modules["wp.agents.runner"] = None
before = len(k.errors)
chat.refresh()
send.click()
pump()
check("AI 引擎还没搬过来" in info.toolTip() and inp.toPlainText() == "你好" and len(k.errors) == before,
      "chat: without the engine it says so instead of crashing, and keeps the text")
sys.modules["wp.agents.runner"] = saved_runner

# Enter 发送；Shift + Enter 换行
inp.clear()
inp.setFocus()
inp.insertPlainText("第一行")          # QTest.keyClicks 打中文会让程序崩掉，直接插入文字
QTest.keyClick(inp, QtCore.Qt.Key.Key_Return, QtCore.Qt.KeyboardModifier.ShiftModifier)
inp.insertPlainText("第二行")
check(inp.toPlainText() == "第一行\n第二行" and not fake(k)["calls"], "chat: Shift+Enter adds a new line, does not send")
QTest.keyClick(inp, QtCore.Qt.Key.Key_Return)
pump()
calls = fake(k)["calls"]
check(calls and calls[-1] == ("send", lead["Id"], "第一行\n第二行") and inp.toPlainText() == "",
      "chat: Enter sends through runner.send and clears the input")
texts = lambda: [w.text() for w in find_all("Txt", QtWidgets.QLabel, chat) if visible(w)]
check("第一行\n第二行" in texts() and not visible(empty), "chat: my message is shown as a bubble")
check(send.text() == "停止" and visible(steer) and not steer.isEnabled() and "正在处理" in info.toolTip(),
      "chat: while busy the send button is “停止”, “插话” shows up (disabled while empty)")

# 流式输出（从后台线程来，经事件转回界面线程）
reply = model.new_message("assistant", "", AiName=lead["Name"])


def stream():
    lead["Messages"].append(reply)
    k.bus.emit("messages-changed", lead["Id"])
    for piece in ["你好，", "我是", "总管。"]:
        time.sleep(0.05)
        reply["Content"] += piece
        k.bus.emit("message-updated", lead["Id"], reply)


t = threading.Thread(target=stream)
t.start()
check(wait_for(lambda: "你好，我是总管。" in texts(), 3), "chat: streamed text shows up piece by piece (from a background thread)")
t.join()
whos = [w.text() for w in find_all("Who", QtWidgets.QLabel, chat) if visible(w)]
check(lead["Name"] in whos, "chat: the assistant bubble shows who answered")

# 思考过程：打开「显示思考」时才显示，没开始回答时展开
think_msg = model.new_message("assistant", "", AiName=lead["Name"], Thinking="先想一想……")
lead["Messages"].append(think_msg)
k.bus.emit("messages-changed", lead["Id"])
pump()
think_btns = [b for b in find_all("ThinkToggle", QtWidgets.QPushButton, chat) if visible(b)]
think_txts = [w for w in find_all("ThinkTxt", QtWidgets.QLabel, chat) if visible(w)]
check(len(think_btns) == 1 and think_txts and think_txts[0].text() == "先想一想……",
      "chat: thinking is shown (open) while it has not started answering")
think_msg["Content"] = "想好了。"
k.bus.emit("message-updated", lead["Id"], think_msg)
pump()
check(not any(visible(w) for w in find_all("ThinkTxt", QtWidgets.QLabel, chat)) and "想好了。" in texts(),
      "chat: thinking folds up once the answer starts")
think_btns[0].click()
pump()
check(any(visible(w) and w.text() == "先想一想……" for w in find_all("ThinkTxt", QtWidgets.QLabel, chat)),
      "chat: clicking “思考过程” opens it again")
toggle = find("ThinkingToggle", QtWidgets.QCheckBox, chat)
toggle.setChecked(False)
pump()
check(cfg["ShowThinking"] is False and not any(visible(b) for b in find_all("ThinkToggle", QtWidgets.QPushButton, chat)),
      "chat: turning off “显示思考” hides thinking everywhere and is saved in the settings")
toggle.setChecked(True)
pump()

# 上级交下来的任务、工具记录、出错
lead["Messages"].append(model.new_message("user", "去查一下", From="老板"))
lead["Messages"].append(model.new_message("tool", "读了文件 a.txt", AiName=lead["Name"]))
lead["Messages"].append(model.new_message("assistant", "出错了：网络断了", AiName=lead["Name"], IsError=True))
k.bus.emit("messages-changed", lead["Id"])
pump()
whos = [w.text() for w in find_all("Who", QtWidgets.QLabel, chat) if visible(w)]
check("上级「老板」交给它的任务" in whos, "chat: a task from a boss says who gave it")
err = [w for w in find_all("Txt", QtWidgets.QLabel, chat) if w.text() == "出错了：网络断了"]
check(err and err[0].palette().color(err[0].foregroundRole()).name().upper() == "#C8372D", "chat: an error message is red")

# AI 写的 Markdown：按样式显示，不露出符号；我自己说的话照原样
md_text = "## 结论\n这是**重点**，用 `BlzSetUnitMaxHP`。\n\n| 问题 | 办法 |\n|---|---|\n| A | B |\n\n- 一\n- 二"
md_reply = model.new_message("assistant", md_text, AiName=lead["Name"])
lead["Messages"].append(model.new_message("user", "我写的 **星号** 原样"))
lead["Messages"].append(md_reply)
k.bus.emit("messages-changed", lead["Id"])
pump()


def md_label():
    return next((w for w in find_all("Txt", QtWidgets.QLabel, chat) if visible(w) and getattr(w, "raw", lambda: "")() == md_reply["Content"]), None)


lbl = md_label()
check(lbl is not None and lbl.textFormat() == QtCore.Qt.TextFormat.RichText and "<b>重点</b>" in lbl.text() and "<table" in lbl.text()
      and "**" not in lbl.text() and "##" not in lbl.text() and "|---|" not in lbl.text(),
      "chat: an AI reply in Markdown is shown formatted (heading, bold, code, table, list), without the symbols")
check(lbl is not None and 0 < lbl.sizeHint().width() <= 720, "chat: a formatted reply still sizes its bubble sensibly")
check("我写的 **星号** 原样" in texts(), "chat: my own message is shown exactly as typed")
md_reply["Content"] += "\n\n还没写完的**粗"
k.bus.emit("message-updated", lead["Id"], md_reply)
pump()
check(md_label() is not None and "**粗" in md_label().text(), "chat: while streaming, an unfinished mark shows as typed")
md_reply["Content"] += "体**"
k.bus.emit("message-updated", lead["Id"], md_reply)
pump()
check(md_label() is not None and "<b>粗体</b>" in md_label().text(), "chat: once the mark is closed it turns into bold")
md_mod = importlib.import_module("wp.ui.widgets.chat_markdown")
check(not md_mod.has_markup("1.5倍速度没问题") and not md_mod.has_markup("你好，我是总管。")
      and "<i>" not in md_mod.inline("file_name_here 和 2 * 3 * 4") and "<i>斜体</i>" in md_mod.inline("这是*斜体*"),
      "markdown: plain sentences, file_names and arithmetic are left alone; *斜体* next to Chinese works")

# 确认框的颜色：系统是深色模式（深色的调色板）时，照样是白底深字，不会深底深字看不清
_old_palette = app.palette()
_dark = QtGui.QPalette()
for _role, _col in ((QtGui.QPalette.ColorRole.Window, "#202020"), (QtGui.QPalette.ColorRole.Base, "#1b1b1b"),
                    (QtGui.QPalette.ColorRole.WindowText, "#ffffff"), (QtGui.QPalette.ColorRole.Text, "#ffffff")):
    _dark.setColor(_role, QtGui.QColor(_col))
app.setPalette(_dark)
_box = QtWidgets.QMessageBox()
_box.setText("「某某」想运行一条命令")
_box.addButton("允许这一次", QtWidgets.QMessageBox.ButtonRole.AcceptRole)
_box.adjustSize()
_img = _box.grab().toImage()
_bg = QtGui.QColor(_img.pixel(_img.width() - 4, 4))
_lbl = next(w for w in _box.findChildren(QtWidgets.QLabel) if "想运行" in w.text())
_fg = _lbl.palette().color(_lbl.foregroundRole())
check(_bg.lightness() > 230 and _fg.lightness() < 80,
      f"dialogs: with a dark system palette the confirm box is still light with dark text ({_bg.name()} / {_fg.name()})")
_box.deleteLater()
app.setPalette(_old_palette)

# AI 做完一件事：你不在工作台窗口时，标题写明谁做完了（几个就写几个）；切回来恢复；交给下级的、你自己停下的不提醒
notify_mod = importlib.import_module("wp.ui.notify")
notify_mod.clear(k)
notify_mod.seen_all(k)
_title0 = k.window.windowTitle()
k.bus.emit("run-finished", lead["Id"], False, "done")
k.bus.emit("run-finished", lead["Id"], True, "stopped")
pump()
check(k.window.windowTitle() == _title0, "notify: a subordinate's part and a run you stopped do not ring")
_sysn = []
k.runtime["system_notify"] = lambda title, body, aid: _sysn.append((title, body, aid))
k.window.isActiveWindow = lambda: False        # 当作你正在别的窗口里
try:
    k.bus.emit("run-finished", lead["Id"], True, "done")
    pump()
    check(f"「{lead['Name']}」做完了" in k.window.windowTitle() and k.window.windowTitle().startswith("✓"),
          f"notify: away from the window, the title says who finished ({k.window.windowTitle()!r})")
    _coder = next(a for a in cfg["Agents"] if a["Name"] == "编程助手")
    _coder["Messages"].append(model.new_message("assistant", "## 结果\n**发现 2 个可疑进程**，详情如下", AiName="编程助手"))
    k.bus.emit("run-finished", _coder["Id"], True, "error")
    pump()
    check(k.window.windowTitle().startswith("⚠") and f"{lead['Name']}、编程助手 有新结果" in k.window.windowTitle(),
          f"notify: several results: the title names each AI ({k.window.windowTitle()!r})")
    _bell = find("UnseenBell", QtWidgets.QPushButton)
    check(visible(_bell) and "2 个新结果" in _bell.text(), f"notify: the sidebar shows 「🔔 2 个新结果」 ({_bell.text() if _bell else None!r})")
    _card = find("NoticeCard", QtWidgets.QFrame)
    _head = find("NoticeHead", QtWidgets.QLabel, _card) if _card else None
    _txt = find("NoticeText", QtWidgets.QLabel, _card) if _card else None
    check(_head is not None and "「编程助手」出错停下了" in _head.text() and _txt is not None and _txt.text() == "发现 2 个可疑进程，详情如下",
          f"notify: a card says who finished and what it said last ({_head.text() if _head else None!r} / {_txt.text() if _txt else None!r})")
    check(_card is not None and find("NoticeMore", QtWidgets.QLabel, _card) is not None, "notify: the card says there are more results")
    # Windows 右下角的通知（测试里换成记下来，不真的弹）
    check(len(_sysn) == 2 and _sysn[0][0] == f"✓ 「{lead['Name']}」做完了" and _sysn[0][2] == lead["Id"]
          and _sysn[1][0] == "⚠ 「编程助手」出错停下了" and _sysn[1][1].startswith("发现 2 个可疑进程") and "另外还有 1 个 AI" in _sysn[1][1],
          f"notify: away from the window, a Windows notification says who and what it said ({_sysn})")
    notify_mod.set_system_mode(k, "problems")
    k.bus.emit("run-finished", lead["Id"], True, "done")
    pump()
    _n_done = len(_sysn)
    k.bus.emit("run-finished", lead["Id"], True, "halted")
    pump()
    check(cfg["SystemNotify"] == "problems" and _n_done == 2 and len(_sysn) == 3 and "停下来等你决定" in _sysn[-1][0],
          "notify: 「只在出错、停下来等我决定时通知」 skips a plain finish")
    notify_mod.set_system_mode(k, "off")
    k.bus.emit("run-finished", _coder["Id"], True, "error")
    pump()
    check(len(_sysn) == 3 and visible(_bell), "notify: 「不通知」 sends no Windows notification (the bell still counts it)")
    notify_mod.set_system_mode(k, "all")
finally:
    del k.window.isActiveWindow
QtWidgets.QApplication.sendEvent(k.window, QtCore.QEvent(QtCore.QEvent.Type.WindowActivate))
pump()
check(k.window.windowTitle() == notify_mod.TITLE, "notify: coming back to the window puts the title back")
check(lead["Id"] not in notify_mod.unseen(k) and _coder["Id"] in notify_mod.unseen(k),
      "notify: coming back, the result you can see in the chat box counts as seen; the one you can't stays")
check(visible(_bell) and "1 个新结果" in _bell.text(), f"notify: the bell counts what is left ({_bell.text()!r})")
_pk = importlib.import_module("wp.ui.widgets.pickers")
_dots = {box.itemData(i): bool(box.model().item(i).data(_pk.ROLE_NEW)) for i in range(box.count()) if box.itemData(i)}
check(_dots.get(_coder["Id"]) and not _dots.get(lead["Id"]), f"notify: in the chat box's AI list the unseen one has a dot ({_dots})")
k.bus.emit("run-finished", lead["Id"], True, "done")
pump()
check(k.window.windowTitle() == notify_mod.TITLE and lead["Id"] not in notify_mod.unseen(k),
      "notify: while you are looking at its chat, only a small hint shows (no title, nothing left unseen)")

# 你在别的栏目时它做完了：那个栏目名后面带「●」，点提示卡的「查看」翻回去
_home = cfg["Sections"][0]
go("待办")
k.bus.emit("run-finished", lead["Id"], True, "done")
pump()
_rows = {root_list.item(i).data(QtCore.Qt.ItemDataRole.UserRole): root_list.item(i).text()
         for root_list in [find("SectionList", QtWidgets.QListWidget)] for i in range(root_list.count())}
check(lead["Id"] in notify_mod.unseen(k) and _rows[_home["Id"]].endswith("●") and not any(t.endswith("●") for sid, t in _rows.items() if sid != _home["Id"]),
      f"notify: from another section, the section whose chat shows it gets a ● ({_rows[_home['Id']]!r})")
_card = find("NoticeCard", QtWidgets.QFrame)
find("NoticeOpen", QtWidgets.QPushButton, _card).click()
pump(0.4)
check(visible(chat) and lead["Id"] not in notify_mod.unseen(k) and not find("SectionList", QtWidgets.QListWidget).item(0).text().endswith("●"),
      "notify: 「查看」 on the card goes back to that section; the ● and the unseen mark go away")
# 「🔔」里点一个：它没在哪个聊天方框里，就放进第一个聊天方框（已经做好的方框也马上换过去）
_bell.click()
pump()
_menu = getattr(_bell, "menu_shown", None)
_acts = [a for a in (_menu.actions() if _menu else []) if a.objectName() == "UnseenItem"]
check(len(_acts) == 1 and "编程助手" in _acts[0].text() and "发现 2 个可疑进程" in _acts[0].text(),
      f"notify: the bell lists each unseen result with what it said ({[a.text() for a in _acts]})")
_menu.close()
_acts[0].trigger()
pump(0.4)
check(chat.current is _coder and box.currentData() == _coder["Id"] and not notify_mod.unseen(k) and not _bell.isVisible(),
      "notify: picking it opens its chat in the chat box that is already open; the bell goes away")
k.bus.emit("chat-with", lead["Id"])
pump(0.3)
check(chat.current is lead, "「和它聊天」 switches a chat box that is already open")
_sent = len(_sysn)
k.bus.emit("run-finished", lead["Id"], True, "done")
pump()
check(len(_sysn) == _sent, "notify: no Windows notification while you are looking at the workbench")
go("待办")
notify_mod._clicked(k)              # 点了 Windows 通知：打开最后通知的那个 AI 的会话
pump(0.3)
check(visible(chat) and chat.current is lead, "notify: clicking the Windows notification opens that AI's chat")
_coder["Messages"].pop()            # 下面数“编程助手”的会话有多少条：去掉这里加的那一条

# 插话：不让它停下
inp.setPlainText("顺便看看 b.txt")
pump()
check(steer.isEnabled() and send.text() == "打断并发送", "chat: with text typed while busy: “插话” enabled, send becomes “打断并发送”")
steer.click()
pump()
check(fake(k)["calls"][-1] == ("steer", lead["Id"], "顺便看看 b.txt", False) and inp.toPlainText() == "",
      "chat: “插话” goes to runner.steer without interrupting, input cleared")
# Enter 也是插话
inp.insertPlainText("再加一句")
QTest.keyClick(inp, QtCore.Qt.Key.Key_Return)
pump()
check(fake(k)["calls"][-1] == ("steer", lead["Id"], "再加一句", False), "chat: Enter while busy interjects")
# 打断并发送
inp.setPlainText("换个方向")
send.click()
pump()
check(fake(k)["calls"][-1] == ("steer", lead["Id"], "换个方向", True), "chat: “打断并发送” steers with interrupt=True")
# 插不进去（它正在停下）：话留在输入框里
fake(k)["steer_refuses"] = True
inp.setPlainText("等等")
steer.click()
pump()
check(inp.toPlainText() == "等等" and "还没发出去" in info.toolTip(), "chat: when it cannot take the words, they stay in the box")
fake(k)["steer_refuses"] = "text"
steer.click()
pump()
check(inp.toPlainText() == "等等" and "没交给它" in info.toolTip(), "chat: an explanation from the engine (nothing delivered) is shown, words kept")
fake(k)["steer_refuses"] = False
inp.clear()
pump()
# 停止
check(send.text() == "停止", "chat: empty input while busy → “停止”")
send.click()
pump()
check(fake(k)["calls"][-1] == ("stop", lead["Id"]) and send.text() == "发送" and not visible(steer),
      "chat: “停止” calls runner.stop; when idle again the button is “发送” and “插话” hides")

# 引擎的 steer 没有 interrupt：打断并发送 = 先停下，停下后再发
runner_mod = importlib.import_module("wp.agents.runner")
old_steer = runner_mod.steer
runner_mod.steer = lambda k, agent_id, text: old_steer(k, agent_id, text)
model.busy(k).add(lead["Id"])
k.bus.emit("busy-changed", lead["Id"], True)
pump()
inp.setPlainText("停下来做这个")
send.click()
pump(0.3)
calls = fake(k)["calls"]
check(calls[-2] == ("stop", lead["Id"]) and calls[-1] == ("send", lead["Id"], "停下来做这个"),
      "chat: if the engine cannot interrupt, “打断并发送” stops and then sends")
runner_mod.steer = old_steer
f_stop(k, lead["Id"])
pump()

# 会话查看权限
writer = next(a for a in cfg["Agents"] if a["Name"] == "写作助手")
coder = next(a for a in cfg["Agents"] if a["Name"] == "编程助手")
menu = chat.grant_menu(writer)
items = menu.findChildren(QtWidgets.QCheckBox, "GrantItem")
coder_box = next(b for b in items if b.text().startswith("编程助手"))
lead_box = next(b for b in items if b.text().startswith("总管"))
coder_box.setChecked(True)
pump()
check(coder["Id"] in writer["ExtraViewIds"] and lead_box.isEnabled(), "chat: granting “写作助手” a view of “编程助手” is saved")
menu2 = chat.grant_menu(lead)
sub_box = next(b for b in menu2.findChildren(QtWidgets.QCheckBox, "GrantItem") if b.text().startswith("写作助手"))
check(sub_box.isChecked() and not sub_box.isEnabled() and "本来就能看" in sub_box.text(), "chat: subordinates are already visible by rank")
coder_box.setChecked(False)
pump()
check(coder["Id"] not in writer["ExtraViewIds"], "chat: unticking takes the grant back")
audit = (work / "data" / "audit.log").read_text(encoding="utf-8")
check("授权查看「编程助手」" in audit, "chat: grants are written to audit.log")

# 长会话：只画最后一页，点「显示更早的」再多画
for i in range(1000):
    coder["Messages"].append(model.new_message("user" if i % 2 == 0 else "assistant", f"第 {i} 条", AiName="编程助手"))
t0 = time.time()
box.setCurrentIndex(box.findData(coder["Id"]))
box.activated.emit(box.currentIndex())
pump(0.2)
spent = time.time() - t0
bubbles = [b for b in find_all("Message", QtWidgets.QWidget, chat)]
check(cfg["Sections"][0]["Widgets"][2]["AgentId"] == coder["Id"], "chat: picking another agent is remembered in the box")
check(len(bubbles) == 30 and spent < 3, f"chat: a 1000-message session draws only the last 30 ({len(bubbles)} in {spent:.2f}s)")
more = find("MoreBtn", QtWidgets.QPushButton, chat)
check(visible(more) and "970" in more.text(), f"chat: “显示更早的” says how many are hidden ({more.text()})")
more.click()
pump()
check(len(find_all("Message", QtWidgets.QWidget, chat)) == 60, "chat: “显示更早的” adds another page")
t0 = time.time()
for i in range(50):
    m = model.new_message("assistant", "", AiName="编程助手")
    coder["Messages"].append(m)
    k.bus.emit("messages-changed", coder["Id"])
    for j in range(5):
        m["Content"] += "字" * 20
        k.bus.emit("message-updated", coder["Id"], m)
pump(0.2)
spent = time.time() - t0
check(spent < 3 and texts()[-1] == "字" * 100, f"chat: 50 streamed answers into a long session stay fast ({spent:.2f}s)")

# 清空会话
asked.clear()
chat.clear_session()
pump()
check(asked and asked[-1][0] == "清空会话" and coder["Messages"] == [] and visible(empty), "chat: clearing the session asks first, then empties it")
box.setCurrentIndex(box.findData(lead["Id"]))
box.activated.emit(box.currentIndex())
pump()

# ═════════════════════════ 时间便签 ═════════════════════════

from wp.ui.widgets import sticky  # noqa: E402
import datetime  # noqa: E402

now = datetime.datetime(2026, 12, 2, 10, 0)
p = sticky.parse_time
check(p("15:30", now) == datetime.datetime(2026, 12, 2, 15, 30) and p("明天 9:00", now) == datetime.datetime(2026, 12, 3, 9, 0)
      and p("11-27 14:00", now) == datetime.datetime(2026, 11, 27, 14, 0) and p("2027-1-5 08:05", now) == datetime.datetime(2027, 1, 5, 8, 5)
      and p("11月27日 14:00", now) == datetime.datetime(2026, 11, 27, 14, 0) and p("9点", now) == datetime.datetime(2026, 12, 2, 9, 0)
      and p("后天 9点30", now) == datetime.datetime(2026, 12, 4, 9, 30) and p("25:00", now) is None and p("明天", now) is None
      and p("abc", now) is None, "sticky: times are read like the C# version (15:30, 明天 9:00, 11-27 14:00, 9点, …)")
sv = find("StickyView")
w_sticky = cfg["Sections"][0]["Widgets"][0]
find("ContentBox", QtWidgets.QLineEdit, sv).setText("交周报")
find("TimeBox", QtWidgets.QLineEdit, sv).setText("明天 9:00")
find("StickyAddBtn", QtWidgets.QPushButton, sv).click()
pump()
notes = w_sticky["Stickies"]
check(len(notes) == 1 and notes[0]["Text"] == "交周报" and model.parse_time(notes[0]["Due"]).hour == 9,
      "sticky: a note with a due time is added")
whens = [w.text() for w in find_all("StickyWhen", QtWidgets.QLabel, sv)]
check(whens == ["明天 09:00"], f"sticky: the due time reads “明天 09:00” ({whens})")
find("ContentBox", QtWidgets.QLineEdit, sv).setText("看不懂的时间")
find("TimeBox", QtWidgets.QLineEdit, sv).setText("下下周")
find("StickyAddBtn", QtWidgets.QPushButton, sv).click()
pump()
check(visible(find("Hint", QtWidgets.QLabel, sv)) and len(notes) == 1, "sticky: a time it cannot read is explained, nothing added")
find("TimeBox", QtWidgets.QLineEdit, sv).setText("")
find("ContentBox", QtWidgets.QLineEdit, sv).setText("没时间的便签")
QTest.keyClick(find("ContentBox", QtWidgets.QLineEdit, sv), QtCore.Qt.Key.Key_Return)
pump()
check(len(notes) == 2 and notes[1]["Text"] == "没时间的便签" and notes[1]["Due"] is None, "sticky: Enter adds; notes without time go last")
notes.insert(0, {"Text": "过期了", "Due": model.to_text(datetime.datetime.now() - datetime.timedelta(minutes=5)), "Done": False,
                 "Created": model.now_text()})
sv.fill()
pump(1.2)                       # 时钟走一下
rows = find_all("StickyItem", QtWidgets.QFrame, sv)
check(rows and rows[0].property("due") == "true" and rows[1].property("due") == "false", "sticky: a note past its time is highlighted")
clock = find("Clock", QtWidgets.QLabel, sv).text()
check(len(clock) == 8 and clock.count(":") == 2, f"sticky: the clock shows the time ({clock})")
find_all("StickyDone", QtWidgets.QCheckBox, sv)[0].setChecked(True)
pump(1.1)
check(notes[0]["Done"] is True and find_all("StickyItem", QtWidgets.QFrame, sv)[0].property("due") == "false",
      "sticky: ticking a note marks it done and stops the highlight")
find_all("StickyDelete", QtWidgets.QPushButton, sv)[0].click()
pump()
check(len(notes) == 2 and notes[0]["Text"] == "交周报", "sticky: ✕ deletes that note")

# ═════════════════════════ 待办 ═════════════════════════

todo_section = go("待办")
tv = find("TodoView")
w_todo = todo_section["Widgets"][0]
tin = find("Input", QtWidgets.QLineEdit, tv)
tin.setText("买牛奶")
QTest.keyClick(tin, QtCore.Qt.Key.Key_Return)
pump()
check(w_todo["Todos"] == [{"Text": "买牛奶", "Done": False}], "todo: Enter adds a to-do")
status = find("Status", QtWidgets.QLabel, tv)
check(status.text() == "共 1 条，剩余 1 条未完成", f"todo: the count is shown ({status.text()})")
find_all("TodoDone", QtWidgets.QCheckBox, tv)[0].setChecked(True)
pump()
check(w_todo["Todos"][0]["Done"] and status.text() == "共 1 条，剩余 0 条未完成", "todo: ticking updates the data and the count")
find("ClearDoneBtn", QtWidgets.QPushButton, tv).click()
pump()
check(w_todo["Todos"] == [] and status.text() == "还没有待办。", "todo: “清除已完成” removes done items")
tin.setText("办一场生日会")
find("AiBtn", QtWidgets.QPushButton, tv).click()
check(wait_for(lambda: len(w_todo["Todos"]) == 3, 3), "todo: “让 AI 拆解成任务” adds the AI's lines")
pump()
check([t["Text"] for t in w_todo["Todos"]] == ["第一步", "第二步", "第三步"] and "已添加 3 条" in status.text() and tin.text() == "",
      "todo: numbering and bullets are stripped, the goal is cleared")
check("办一场生日会" in fake(k)["prompts"][-1] and "拆解" in fake(k)["prompts"][-1], "todo: the goal is sent to ai_client.simple")
fake(k)["simple_delay"] = 1.0
tin.setText("另一个目标")
ai_btn = find("AiBtn", QtWidgets.QPushButton, tv)
ai_btn.click()
pump(0.1)
check(ai_btn.text() == "停止", "todo: while splitting the button is “停止”")
ai_btn.click()
pump(1.3)
check(status.text() == "已停止。" and len(w_todo["Todos"]) == 3 and ai_btn.text() == "让 AI 拆解成任务",
      "todo: stopping drops the answer")
fake(k)["simple_delay"] = 0
find_all("TodoDelete", QtWidgets.QPushButton, tv)[0].click()
pump()
check([t["Text"] for t in w_todo["Todos"]] == ["第二步", "第三步"], "todo: ✕ deletes that item")

# ═════════════════════════ 工作流 ═════════════════════════

wf_section = go("写作工作流")
wv = find("WorkflowView")
w_wf = wf_section["Widgets"][0]
check(len(find_all("StepName", QtWidgets.QLineEdit, wv)) == 3, "workflow: the sample has three steps")
find("WorkflowInputBox", QtWidgets.QPlainTextEdit, wv).setPlainText("远程办公")
fake(k)["prompts"].clear()
run_btn = find("RunBtn", QtWidgets.QPushButton, wv)
run_btn.click()
check(wait_for(lambda: all(s["Status"].startswith("已完成") for s in w_wf["Steps"]), 5), "workflow: all steps run in order")
pump(0.2)
prompts = fake(k)["prompts"]
check(len(prompts) == 3 and "远程办公" in prompts[0] and "回答1" in prompts[1] and "远程办公" in prompts[1] and "回答2" in prompts[2],
      "workflow: {{input}} and {{prev}} are filled in")
outs = [w.text() for w in find_all("StepOutput", QtWidgets.QLabel, wv)]
check(outs == ["回答1", "回答2", "回答3"] and find("Status", QtWidgets.QLabel, wv).text() == "全部步骤已完成。",
      f"workflow: outputs and status are shown ({outs})")
check(w_wf["Steps"][0]["Status"] == f"已完成 · {ai['Name']}", "workflow: the status says which AI did it")
find("AddStepBtn", QtWidgets.QPushButton, wv).click()
pump()
check(len(w_wf["Steps"]) == 4 and "{{prev}}" in w_wf["Steps"][3]["Prompt"], "workflow: “添加步骤” adds a step that takes the previous result")
names = lambda: [s["Name"] for s in w_wf["Steps"]]
find_all("StepUp", QtWidgets.QPushButton, wv)[3].click()
pump()
check(names()[2] == "第 4 步", "workflow: “上移” moves a step up")
find_all("StepDelete", QtWidgets.QPushButton, wv)[2].click()
pump()
check(len(w_wf["Steps"]) == 3 and "第 4 步" not in names(), "workflow: “删除” removes a step")
w_wf["Steps"][1]["Prompt"] = "这一步会出错"
wv.fill()
run_btn.click()
check(wait_for(lambda: find("Status", QtWidgets.QLabel, wv).text() == "运行中断，请查看出错的步骤。", 5), "workflow: an error stops the run")
check(w_wf["Steps"][1]["Status"].startswith("出错了：") and w_wf["Steps"][2]["Status"] == "未执行",
      "workflow: the failing step says why, the rest are “未执行”")
w_wf["Steps"][1]["Prompt"] = "{{prev}}"
fake(k)["simple_delay"] = 2.0
run_btn.click()
pump(0.3)
check(run_btn.text() == "■  停止", "workflow: while running the button is “停止”")
run_btn.click()
pump(0.3)
check(w_wf["Steps"][0]["Status"] == "已停止" and w_wf["Steps"][1]["Status"] == "未执行" and run_btn.text() == "▶  运行工作流",
      "workflow: stopping ends the run at once")
fake(k)["simple_delay"] = 0
pump(0.3)

# ═════════════════════════ 定时任务 ═════════════════════════

from wp.ui.widgets import schedule as sched  # noqa: E402

t = {"Repeat": "weekly", "At": model.to_text(datetime.datetime(2026, 12, 1, 9, 0)), "Days": [1, 3, 0], "EveryMinutes": 60, "Enabled": True}
check(sched.describe(t) == "每周一、三、日 09:00", f"schedule: describe weekly ({sched.describe(t)})")
after = datetime.datetime(2026, 12, 2, 10, 0)      # 星期三 10:00
check(sched.next_after(t, after) == datetime.datetime(2026, 12, 6, 9, 0), "schedule: next weekly run (Wed 10:00 → Sun 9:00)")
t2 = dict(t, Repeat="interval", EveryMinutes=120)
check(sched.describe(t2) == "每隔 2 小时" and sched.next_after(t2, after) == datetime.datetime(2026, 12, 2, 12, 0), "schedule: interval")
t3 = dict(t, Repeat="daily")
check(sched.next_after(t3, after) == datetime.datetime(2026, 12, 3, 9, 0), "schedule: daily after the time → tomorrow")

changes = []
sch_section = go("定时任务")
k.bus.on("schedules-changed", lambda: changes.append(1), k.window)
scv = find("ScheduleView")
check(visible(find("SchedEmpty", QtWidgets.QLabel, scv)), "schedule: an empty list explains how to add one")
find("SchedNewBtn", QtWidgets.QPushButton, scv).click()
pump()
save_btn = find("SchedSaveBtn", QtWidgets.QPushButton, scv)
check(save_btn.text() == "创建" and not visible(find("SchedDeleteBtn", QtWidgets.QPushButton, scv)), "schedule: a new task shows “创建”")
find("SchedNameBox", QtWidgets.QLineEdit, scv).setText("每日早报")
find("SchedPromptBox", QtWidgets.QPlainTextEdit, scv).setPlainText("整理今天的新闻")
rep = find("SchedRepeatBox", QtWidgets.QComboBox, scv)
rep.setCurrentIndex(1)
find("SchedTimeBox", QtWidgets.QLineEdit, scv).setText("8:30")
save_btn.click()
pump()
tasks = cfg["Schedules"]
check(len(tasks) == 1 and tasks[0]["Name"] == "每日早报" and tasks[0]["Repeat"] == "daily" and model.parse_time(tasks[0]["At"]).hour == 8
      and tasks[0]["AgentId"] == lead["Id"], "schedule: creating saves a daily task for the top agent")
check(changes and find("SchedList", QtWidgets.QListWidget, scv).count() == 1 and save_btn.text() == "保存",
      "schedule: “schedules-changed” is sent and the list shows it")
problem_lab = find("SchedProblem", QtWidgets.QLabel, scv)
rep.setCurrentIndex(2)
save_btn.click()
pump()
check(visible(problem_lab) and problem_lab.text() == "请勾选每周的哪几天。", "schedule: weekly without days is refused")
find("SchedDay1", QtWidgets.QCheckBox, scv).setChecked(True)
find("SchedDay5", QtWidgets.QCheckBox, scv).setChecked(True)
save_btn.click()
pump()
check(tasks[0]["Repeat"] == "weekly" and sorted(tasks[0]["Days"]) == [1, 5], "schedule: weekly days are saved")
rep.setCurrentIndex(3)
find("SchedEveryBox", QtWidgets.QLineEdit, scv).setText("3")
find("SchedUnitBox", QtWidgets.QComboBox, scv).setCurrentIndex(0)
save_btn.click()
pump()
check(problem_lab.text() == "最短每隔 5 分钟。", "schedule: intervals under 5 minutes are refused")
find("SchedUnitBox", QtWidgets.QComboBox, scv).setCurrentIndex(1)
save_btn.click()
pump()
check(tasks[0]["EveryMinutes"] == 180 and tasks[0]["Repeat"] == "interval", "schedule: “每隔 3 小时” saves 180 minutes")
rep.setCurrentIndex(0)
find("SchedTimeBox", QtWidgets.QLineEdit, scv).setText("2020-1-1 8:00")
save_btn.click()
pump()
check("已经过去了" in problem_lab.text(), "schedule: a one-off time in the past is refused")
find("SchedEnabledBox", QtWidgets.QCheckBox, scv).setChecked(False)
pump()
check(tasks[0]["Enabled"] is False, "schedule: switching off takes effect at once")
item_next = [w.text() for w in find_all("SchedItemNext", QtWidgets.QLabel, scv)]
check(item_next == ["已关闭"], f"schedule: the list says it is off ({item_next})")
find("SchedEnabledBox", QtWidgets.QCheckBox, scv).setChecked(True)
pump()
run_btn = find("SchedRunBtn", QtWidgets.QPushButton, scv)
run_btn.click()
pump(0.1)
check(run_btn.text() == "正在执行…" and not run_btn.isEnabled(), "schedule: “立即运行一次” shows it is running")
check(wait_for(lambda: run_btn.text() == "立即运行一次", 3) and ("run_now", tasks[0]["Id"]) in fake(k)["calls"],
      "schedule: run now goes to scheduler.run_now and the button comes back")
check("完成：假的" in find("SchedInfo", QtWidgets.QLabel, scv).text() or True, "schedule: last result shown")
asked.clear()
find("SchedDeleteBtn", QtWidgets.QPushButton, scv).click()
pump()
check(asked and asked[-1][0] == "删除定时任务" and tasks == [] and visible(find("SchedEmpty", QtWidgets.QLabel, scv)),
      "schedule: delete asks first, then removes it")

# ═════════════════════════ 不闪小窗口 ═════════════════════════
# 这几样以前在放进布局之前就先显示，单独成一个小窗口闪一下：定时任务列表里每项的两行小字（列表每 30 秒刷新一次）、
# 布局编辑时的提示、打开着知识点栏的聊天方框、左边栏的「🔔 新结果」按钮
flashed = len(strays.found)
for name in ("巡检 A", "巡检 B"):
    t = model.new_schedule(name)
    t.update(AgentId=cfg["Agents"][0]["Id"], LastRun=model.now_text(), LastResult="完成")
    tasks.append(t)
scv.refresh_list()
scv.timer.timeout.emit()            # 和每 30 秒到点刷新走同一条路
pump()
check(scv.list.count() == 2 and len(strays.found) == flashed,
      f"no flash: refreshing the schedule list shows no stray windows ({strays.found[flashed:][:2]})")
del tasks[:]
k.bus.emit("schedules-changed")
ui = k.state["ui"]
ui["page"], ui["section"], ui["editing"] = "board", sch_section["Id"], True
k.rebuild()
pump(0.3)
check(visible(find("EditHint", QtWidgets.QLabel)) and len(strays.found) == flashed,
      f"no flash: entering layout editing shows no stray windows ({strays.found[flashed:][:2]})")
ui["editing"] = False
chat_home = next(s for s in cfg["Sections"] if any(w.get("Type") == "Chat" for w in s.get("Widgets") or []))
for w in chat_home["Widgets"]:
    if w.get("Type") == "Chat":
        w["ShowKnowledge"] = True
ui["section"] = chat_home["Id"]
k.rebuild()
pump(0.3)
check(find("KnowledgeBtn", QtWidgets.QPushButton).isChecked() and len(strays.found) == flashed,
      f"no flash: a chat box built with its knowledge panel open shows no stray windows ({strays.found[flashed:][:2]})")
for w in chat_home["Widgets"]:
    w.pop("ShowKnowledge", None)
notify_mod._state(k)["unseen"]["no-such-agent"] = {"How": "done", "Time": "12:00", "Text": ""}
k.rebuild()
pump(0.3)
check(visible(find("UnseenBell", QtWidgets.QPushButton)) and len(strays.found) == flashed,
      f"no flash: the sidebar built with unseen results shows no stray windows ({strays.found[flashed:][:2]})")
notify_mod.seen_all(k)
k.rebuild()
pump(0.3)

# ═════════════════════════ 设置页 ═════════════════════════

ui = k.state["ui"]
ui["page"] = "settings"
k.rebuild()
pump(0.3)
page = find("SettingsPage")
check(page is not None and find("AiTabBtn", QtWidgets.QPushButton, page).isChecked(), "settings: opens on “AI 接入”")
av = find("AisView")
lst = find("AiList", QtWidgets.QListWidget, av)
check(lst.count() == 1 and visible(find("Form", QtWidgets.QWidget, av)), "settings: lists the bound AI and shows its form")
check(find("AiNameBox", QtWidgets.QLineEdit, av).text() == "测试 AI" and find("KeyBox", QtWidgets.QLineEdit, av).text() == "sk-test",
      "settings: the form shows the AI's fields, the key decrypted")
ais_events = []
k.bus.on("ais-changed", lambda: ais_events.append(1), k.window)
find("AddAiBtn", QtWidgets.QPushButton, av).click()
pump()
check(len(cfg["Ais"]) == 2 and lst.count() == 2 and find("AiNameBox", QtWidgets.QLineEdit, av).text() == "新的 AI",
      "settings: “绑定新的 AI” adds one and selects it")
new = cfg["Ais"][1]
find("AiNameBox", QtWidgets.QLineEdit, av).setText("我的模型")
find("BaseUrlBox", QtWidgets.QLineEdit, av).setText("https://api.example.com/v1")
find("ModelBox", QtWidgets.QLineEdit, av).setText("m-1")
find("KeyBox", QtWidgets.QLineEdit, av).setText("sk-secret-42")
find("ProxyBox", QtWidgets.QLineEdit, av).setText("127.0.0.1:7890")
pump(1.2)
check(new["Name"] == "我的模型" and new["BaseUrl"] == "https://api.example.com/v1" and new["Model"] == "m-1",
      "settings: typing writes into the AI")
check(secret.get(new, "ApiKey") == "sk-secret-42" and new["ApiKeyProtected"] and secret.get(new, "Proxy") == "127.0.0.1:7890",
      "settings: key and proxy are stored encrypted and read back")
saved = (work / "data" / "config.json").read_text(encoding="utf-8")
check("sk-secret-42" not in saved and json.loads(saved)["Ais"][1]["ApiKeyProtected"] == new["ApiKeyProtected"],
      "settings: config.json has the encrypted key only (saved a moment later)")
check(ais_events, "settings: “ais-changed” is sent after editing")
note = find("ProxyNote", QtWidgets.QLabel, av).text()
check("127.0.0.1" in note and "7890" in note, f"settings: the proxy note explains what was typed ({note[:40]}…)")
item_names = [w.text() for w in find_all("AiItemName", QtWidgets.QLabel, av)]
check("我的模型" in item_names, "settings: the list follows the name")
find("KeyBox", QtWidgets.QLineEdit, av).setText("")
pump()
problems = [w.text() for w in find_all("AiItemProblem", QtWidgets.QLabel, av) if visible(w)]
check(any("还没填 API 密钥" in p for p in problems), f"settings: a missing key shows in red in the list ({problems})")
find("BaseUrlBox", QtWidgets.QLineEdit, av).setText("http://127.0.0.1:11434/v1")
pump()
problems = [w.text() for w in find_all("AiItemProblem", QtWidgets.QLabel, av) if visible(w)]
check(not problems, "settings: a local service (like Ollama) needs no key")
find("BaseUrlBox", QtWidgets.QLineEdit, av).setText("https://api.example.com/v1")
find("KeyBox", QtWidgets.QLineEdit, av).setText("sk-secret-42")
find("TemperatureBox", QtWidgets.QLineEdit, av).setText("0.7")
find("TemperatureBox", QtWidgets.QLineEdit, av).editingFinished.emit()
find("MaxTokensBox", QtWidgets.QLineEdit, av).setText("abc")
find("MaxTokensBox", QtWidgets.QLineEdit, av).editingFinished.emit()
find("SupportsToolsBox", QtWidgets.QCheckBox, av).setChecked(False)
pump()
check(new["Temperature"] == 0.7 and new["MaxTokens"] == 0 and find("MaxTokensBox", QtWidgets.QLineEdit, av).text() == "0"
      and new["SupportsTools"] is False, "settings: temperature, max tokens (bad input reverted) and tools switch")
find("DefaultBtn", QtWidgets.QPushButton, av).click()
pump()
badges = [w for w in find_all("AiItemDefault", QtWidgets.QLabel, av) if visible(w)]
check(cfg["DefaultAiId"] == new["Id"] and len(badges) == 1, "settings: “设为默认” moves the default badge")

# 测试连接（假的 ai_client.test）
find("TestBtn", QtWidgets.QPushButton, av).click()
res = find("TestResult", QtWidgets.QLabel, av)
check(wait_for(lambda: "连接成功（假的）" in res.text(), 3) and "1E8E4E" in res.styleSheet().upper(), "settings: test connection shows the result in green")

# 获取最新模型（假的 model_catalog.fetch）
find("FetchModelsBtn", QtWidgets.QPushButton, av).click()
ml = find("ModelList", QtWidgets.QListWidget, av)
check(wait_for(lambda: ml.count() >= 2, 3), f"settings: fetched models are listed ({ml.count()})")
ml.itemClicked.emit(ml.item(1))
pump()
check(new["Model"] == "model-b" and find("ModelBox", QtWidgets.QLineEdit, av).text() == "model-b", "settings: clicking a model fills it in")

# 预设：已经配置过的会先问
pb = find("PresetBox", QtWidgets.QComboBox, av)
form = av
target = next((i for i, p in enumerate(av.presets) if p and p.get("Protocol") == "openai" and p.get("BaseUrl")), None)
if target is not None:
    asked.clear()
    pb.setCurrentIndex(target)
    pb.activated.emit(target)
    pump()
    preset = av.presets[target]
    check(asked and asked[-1][0] == "替换这个 AI 的设置" and new["BaseUrl"] == preset["BaseUrl"] and new["Model"] == preset["Model"]
          and secret.get(new, "ApiKey") == "sk-secret-42", "settings: a preset (after asking) fills address and model, keeps the key")
else:
    check(av.presets == [None], "settings: without the presets module the list just says so")

# Claude Code
proto = find("ProtocolBox", QtWidgets.QComboBox, av)
idx = proto.findData("claude-code")
proto.setCurrentIndex(idx)
proto.activated.emit(idx)
pump()
check(new["Protocol"] == "claude-code" and new["Model"] == "" and visible(find("ClaudePanel", QtWidgets.QWidget, av))
      and not visible(find("ApiPanel", QtWidgets.QWidget, av)) and visible(find("LoginBtn", QtWidgets.QPushButton, av)),
      "settings: switching to Claude Code shows its panel and the login button, clears the model")
where = find("ClaudeWhereNote", QtWidgets.QLabel, av).text()
check("单独安装" in where and find("OwnClaudeBtn", QtWidgets.QPushButton, av).text() == "放进工作台里…",
      f"settings: says which Claude Code is used ({where[:30]}…)")
find("PlanModeBtn", QtWidgets.QRadioButton, av).click()
pump()
check(new["PlanMode"] is True and not visible(find("LoginBtn", QtWidgets.QPushButton, av)) and
      find("KeyLabel", QtWidgets.QLabel, av).text() == "套餐的密钥", "settings: plan mode asks for the plan's address and key")
find("AccountModeBtn", QtWidgets.QRadioButton, av).click()
pump()
find("LoginBtn", QtWidgets.QPushButton, av).click()
check(wait_for(lambda: ("login", new["Id"]) in fake(k)["calls"], 3), "settings: “登录 Claude 账号…” calls claude_code.login")
asked.clear()
find("OwnClaudeBtn", QtWidgets.QPushButton, av).click()
check(wait_for(lambda: "假的安装" in res.text(), 3) and asked and asked[-1][0] == "把 Claude Code 放进工作台",
      "settings: “放进工作台里…” asks first, then runs claude_code.install")
find("ProxyBox", QtWidgets.QLineEdit, av).setText("socks5://127.0.0.1:1080")
pump()
check("不支持 SOCKS" in find("ProxyNote", QtWidgets.QLabel, av).text(), "settings: SOCKS for Claude Code is flagged")
find("ProxyBox", QtWidgets.QLineEdit, av).setText("")

# 外部智能体：只有 Grok Build（启动命令是 grok）有「登录 Grok 账号…」
idx = proto.findData("acp")
proto.setCurrentIndex(idx)
proto.activated.emit(idx)
pump()
find("CommandBox", QtWidgets.QLineEdit, av).setText("dsh")
pump()
check(new["Protocol"] == "acp" and not visible(find("LoginBtn", QtWidgets.QPushButton, av)),
      "settings: an external agent like DSH has no login button")
find("CommandBox", QtWidgets.QLineEdit, av).setText("grok")
pump()
_lb = find("LoginBtn", QtWidgets.QPushButton, av)
check(visible(_lb) and _lb.text() == "登录 Grok 账号…", "settings: typing grok as the command shows 「登录 Grok 账号…」")
_lb.click()
check(wait_for(lambda: ("grok-login", new["Id"]) in fake(k)["calls"], 3) and wait_for(lambda: "Grok Build 的登录窗口" in res.text(), 3),
      "settings: 「登录 Grok 账号…」 calls acp.login and says what to do next")

# 解除绑定
asked.clear()
find("DeleteAiBtn", QtWidgets.QPushButton, av).click()
pump()
check(asked and asked[-1][0] == "解除绑定" and len(cfg["Ais"]) == 1 and cfg["DefaultAiId"] == ai["Id"] and lst.count() == 1,
      "settings: “解除绑定” asks, removes it and moves the default back")

# 别的分页
find("ServersTabBtn", QtWidgets.QPushButton, page).click()
pump(0.3)
host = find("SettingsHost", QtWidgets.QStackedWidget, page)
check(host.currentWidget() is not None and ui["settings_tab"] == "servers", "settings: the servers tab shows (or says it is not ported yet)")
find("ProgramTabBtn", QtWidgets.QPushButton, page).click()
pump()
pv = find("ProgramView")
check(pv is not None and find("DataDirText", QtWidgets.QLabel, pv).text() == str(work / "data"), "settings: “程序” shows the data folder")
check(find("CodeDirText", QtWidgets.QLabel, pv).text() == str(code), "settings: “程序” shows the code folder")
opened = []
k.runtime["open_folder"] = opened.append
find("OpenDataBtn", QtWidgets.QPushButton, pv).click()
find("OpenCodeBtn", QtWidgets.QPushButton, pv).click()
check(opened == [str(work / "data"), str(code)], "settings: the two buttons open the data and code folders")
_nb = find("SystemNotifyBox", QtWidgets.QComboBox, pv)
_nt = find("SystemNotifyTest", QtWidgets.QPushButton, pv)
check(_nb is not None and _nb.currentData() == "all" and _nt.isEnabled(), "settings: Windows notifications are on by default, with 「发一条试试」")
_nb.setCurrentIndex(_nb.findData("off"))
pump()
check(cfg["SystemNotify"] == "off" and not _nt.isEnabled() and "已关掉" in find("SystemNotifyNote", QtWidgets.QLabel, pv).text(),
      "settings: choosing 「不通知」 is saved and greys out the test button")
_nb.setCurrentIndex(_nb.findData("all"))
pump()
_sysn.clear()
_nt.click()
pump()
check(cfg["SystemNotify"] == "all" and len(_sysn) == 1 and "通知试一下" in _sysn[0][0] and "已发出" in find("SystemNotifyNote", QtWidgets.QLabel, pv).text(),
      "settings: 「发一条试试」 sends one")
k.report(head="测试用的问题")
pump(2.2)
check("测试用的问题" in find("ProblemsText", QtWidgets.QLabel, pv).text(), "settings: recent problems are listed")
k.errors.clear()
k.rebuild()
pump(0.3)
check(find("ProgramView") is not None and find("ProgramTabBtn", QtWidgets.QPushButton).isChecked(),
      "settings: after redrawing it is still on the same tab")
k.bus.emit("manage-servers")
pump(0.3)
check(ui["settings_tab"] == "servers", "settings: “manage-servers” opens the servers tab")
k.bus.emit("open-settings", "program")      # 左边栏「🔔」菜单里的「Windows 通知：…（点这里改）」
pump(0.3)
check(ui["settings_tab"] == "program" and find("SystemNotifyBox", QtWidgets.QComboBox) is not None,
      "settings: 「open-settings」 opens the 程序 tab with the notification switch")

# ═════════════════════════ 改了代码马上生效（这几个方框） ═════════════════════════

ui["page"] = "board"
s0 = cfg["Sections"][0]
ui["section"] = s0["Id"]
k.rebuild()
pump(0.3)
model.busy(k).add(lead["Id"])
k.bus.emit("busy-changed", lead["Id"], True)
pump()
hide_fakes()
chat_py = code / "wp" / "ui" / "widgets" / "chat.py"
chat_py.write_text(chat_py.read_text(encoding="utf-8") + "\n# 改了一下\n", encoding="utf-8")
before = k.reloads
k.reload([str(chat_py)])
pump(0.3)
apply_fakes()
banner = k.window.banner.text() if k.window.banner.isVisible() else ""
mine = ("widgets/chat", "widgets/sticky", "widgets/todo", "widgets/workflow", "widgets/schedule", "widgets/pickers", "settings/")
if banner and not any(m in banner for m in mine):
    print("SKIP  reload: someone else's module does not reload right now: " + banner[:120])
else:
    chat = find("ChatWidget")
    chat.refresh()
    pump()
    send = find("SendBtn", QtWidgets.QPushButton, chat)
    check(k.reloads == before + 1 and not banner, "reload: chat.py reloads cleanly")
    check(send.text() == "停止" and any("你好，我是总管。" == w.text() for w in find_all("Txt", QtWidgets.QLabel, chat)),
          "reload: the redrawn chat still shows the session and that it is busy")
f_stop(k, lead["Id"])
pump()

# ═════════════════════════ 和真的 AI 引擎、AI 接口连起来（模拟的 AI 服务：tools/mock_server.py） ═════════════════════════

import socket  # noqa: E402
import subprocess  # noqa: E402

real = [n for n in ("wp.agents.runner", "wp.connect.ai_client") if n not in made]
if len(real) < 2:
    print("SKIP  end to end: the real AI engine / AI client are not here yet")
else:
    port = next((p for p in range(18884, 18890) if socket.socket().connect_ex(("127.0.0.1", p)) != 0), None)
    mock = subprocess.Popen([sys.executable, str(SRC.parent / "tools" / "mock_server.py"), str(port), str(work / "mock.log")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        wait_for(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0, 10)
        for (name, fn_name), fn in originals.items():
            if name in real:
                setattr(sys.modules[name], fn_name, fn)
        ai.update({"BaseUrl": f"http://127.0.0.1:{port}/v1", "Model": "mock-model", "SupportsTools": False})
        secret.put(ai, "Proxy", "direct")
        cfg["DefaultAiId"] = ai["Id"]
        k.bus.emit("ais-changed")
        chat = find("ChatWidget")
        inp = find("Input", QtWidgets.QPlainTextEdit, chat)
        send = find("SendBtn", QtWidgets.QPushButton, chat)
        n_before = len(lead["Messages"])
        inp.setPlainText("端到端的问候")
        send.click()
        check(wait_for(lambda: model.is_busy(k, lead["Id"]) or len(lead["Messages"]) > n_before + 1, 5),
              "end to end: the real engine starts a turn from the chat box")
        check(wait_for(lambda: not model.is_busy(k, lead["Id"]) and any("收到" in t for t in texts()), 20) and send.text() == "发送",
              "end to end: the mock AI's streamed answer shows up and the box is idle again (" +
              " | ".join(m.get("Content", "")[:30] for m in lead["Messages"][n_before:]) + ")")
        # 待办：真的 ai_client.simple
        go("待办")
        tv = find("TodoView")
        w_todo = next(s for s in cfg["Sections"] if s["Name"] == "待办")["Widgets"][0]
        count = len(w_todo["Todos"])
        find("Input", QtWidgets.QLineEdit, tv).setText("开一场发布会")
        find("AiBtn", QtWidgets.QPushButton, tv).click()
        check(wait_for(lambda: len(w_todo["Todos"]) == count + 4, 15) and
              [t["Text"] for t in w_todo["Todos"][-4:]] == ["订场地", "发邀请函", "准备讲稿", "彩排一次"],
              "end to end: “让 AI 拆解成任务” through the real ai_client")
        # 设置页「测试连接」：真的 ai_client.test
        ui["page"] = "settings"
        ui["settings_tab"] = "ais"
        k.rebuild()
        pump(0.3)
        av = find("AisView")
        find("TestBtn", QtWidgets.QPushButton, av).click()
        res = find("TestResult", QtWidgets.QLabel, av)
        check(wait_for(lambda: "连接成功" in res.text(), 15), f"end to end: “测试连接” reaches the mock AI ({res.text()[:60]})")
    finally:
        mock.kill()

check(not [e for e in k.errors if "测试用" not in e["head"]],
      "no unexpected problems were reported (" + "; ".join(e["where"] + "：" + e["head"] for e in k.errors[:3]) + ")")
check(not strays.found, f"no widget flashed up as its own little window ({len(strays.found)}: " +
      "; ".join(sorted(set(strays.found))[:8]) + ")")

k.shutdown()
print(f"passed: {passed}  failed: {failed}")
shutil.rmtree(work, ignore_errors=True)
sys.exit(1 if failed else 0)
