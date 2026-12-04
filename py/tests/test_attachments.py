"""
自测：会话框给 AI 发文件、图片（wp.agents.attachments、会话框的 📎 / 拖进来 / 粘贴、聊天记录里的小图）。

用 tools\\mock_server.py 当假的 AI（OpenAI 和 Claude 两种接口都会说，收到的请求原样记进日志），检查发出去的请求里：
图片是各家接口要的写法、文字文件的内容附上了、别的文件只说位置、以前的图片只带最近几张；会话里存的是路径不是图片本身。
Claude Code、外部智能体（ACP）那两种只检查交过去的内容块。不开窗口（offscreen），数据放临时文件夹，不调用任何真的 AI。

    python py/tests/test_attachments.py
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
work = Path(tempfile.mkdtemp(prefix="wp-attach-"))
data = work / "data"
data.mkdir()
os.environ["WORKPANEL_PY_DATA"] = str(data)
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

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


# ───────────────────────── 假的 AI ─────────────────────────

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


def bodies():
    if not LOG.exists():
        return []
    return [json.loads(line)["body"] for line in LOG.read_text(encoding="utf-8").splitlines() if line.strip()]


k = kernel.Kernel(app)
from wp.core import model, secret, store  # noqa: E402
from wp.ui import board as boards, theme  # noqa: E402

store.load(k)
app.setStyleSheet(theme.STYLE)
c = model.cfg(k)


def make_ai(name, protocol, base, model_name):
    ai = model.new_ai(name, protocol)
    ai.update({"BaseUrl": base, "Model": model_name})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"].append(ai)
    return ai


ai_openai = make_ai("mock-openai", "openai", f"http://127.0.0.1:{PORT}/v1", "mock")
ai_claude = make_ai("mock-claude", "anthropic", f"http://127.0.0.1:{PORT}", "mock-claude")
ai_bad = make_ai("mock-bad", "openai", f"http://127.0.0.1:{PORT}/v1", "mock-error")
seeing = model.new_agent("看图的", AiId=ai_openai["Id"])
clauder = model.new_agent("克劳德", AiId=ai_claude["Id"])
broken = model.new_agent("出错的", AiId=ai_bad["Id"])
c["Agents"][:] = [seeing, clauder, broken]
c["DefaultAiId"] = ai_openai["Id"]
opened = []
k.runtime["open_hook"] = lambda kind, value: opened.append((kind, value))
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]

from wp.agents import attachments, runner  # noqa: E402
from wp.connect import acp, ai_client, claude_code  # noqa: E402

# ───────────────────────── 1. 做成附件 ─────────────────────────

files = work / "files"
files.mkdir()
big = QtGui.QImage(3000, 1500, QtGui.QImage.Format.Format_RGB32)
big.fill(QtGui.QColor("#3366cc"))
big.save(str(files / "big.png"))
small = QtGui.QImage(120, 60, QtGui.QImage.Format.Format_ARGB32)
small.fill(QtGui.QColor(255, 0, 0, 128))
small.save(str(files / "small.png"))
bmp = QtGui.QImage(50, 40, QtGui.QImage.Format.Format_RGB32)
bmp.fill(QtGui.QColor("green"))
bmp.save(str(files / "photo.bmp"))
(files / "hello.py").write_text("print('你好，附件')\n# 第二行\n", encoding="utf-8")
(files / "中文.txt").write_bytes("这是 GB18030 编码的中文".encode("gb18030"))
(files / "doc.pdf").write_bytes(b"%PDF-1.4\x00\x01\x02 binary")

a_big = attachments.from_file(k, files / "big.png")
img = QtGui.QImage(a_big["Path"])
check(a_big["Kind"] == "image" and max(img.width(), img.height()) == attachments.IMAGE_SIDE,
      f"a big image is scaled down to {attachments.IMAGE_SIDE} px on its long side ({img.width()}x{img.height()})")
check(Path(a_big["Path"]).is_relative_to(data / "attachments") and a_big["Size"] <= attachments.IMAGE_BYTES,
      "it is kept as a copy in the data folder, small enough to send")
a_small = attachments.from_file(k, files / "small.png")
check(a_small["Kind"] == "image" and a_small["Mime"] == "image/png" and
      Path(a_small["Path"]).read_bytes() == (files / "small.png").read_bytes(), "a small PNG is copied as it is")
a_bmp = attachments.from_file(k, files / "photo.bmp")
check(a_bmp["Kind"] == "image" and a_bmp["Mime"] in ("image/png", "image/jpeg"), f"a BMP is converted to something AI accepts ({a_bmp['Mime']})")
a_py = attachments.from_file(k, files / "hello.py")
check(a_py["Kind"] == "text" and Path(a_py["Path"]).exists(), "a code file is a text attachment (copied)")
a_gb = attachments.from_file(k, files / "中文.txt")
check(a_gb["Kind"] == "text" and "GB18030 编码的中文" in attachments.read_text(a_gb["Path"]), "a GB18030 text file is read correctly")
a_pdf = attachments.from_file(k, files / "doc.pdf")
check(a_pdf["Kind"] == "file" and a_pdf["Path"] == str(files / "doc.pdf"), "a PDF is only sent as its location (not copied)")
try:
    attachments.from_file(k, files)
    check(False, "a folder is refused")
except ValueError as e:
    check("文件夹" in str(e), "a folder is refused with a reason")
pasted = attachments.from_image(k, small, "截图.png")
check(pasted["Kind"] == "image" and Path(pasted["Path"]).exists(), "a pasted image becomes an image attachment")
ps = attachments.parts([a_small, a_py, a_pdf])
check([p["type"] for p in ps] == ["text", "image", "text", "text"] and "你好，附件" in ps[2]["text"] and str(files / "doc.pdf") in ps[3]["text"],
      "parts: image with its name, the text file's content, the PDF's location")
check(ps[1]["media_type"] == "image/png" and ps[1]["data"], "parts: the image is base64 with its type")

# ───────────────────────── 2. 会话框：📎、粘贴、拖进来、去掉 ─────────────────────────

chat_section = next(s for s in c["Sections"] if any(model.kind_of(w) == "Chat" for w in s["Widgets"]))
chat_widget = next(w for w in chat_section["Widgets"] if model.kind_of(w) == "Chat")
chat_widget["AgentId"] = seeing["Id"]
b = boards.Board(k, chat_section)
b.resize(1500, 900)
b.show()
pump(0.4)
view = b.findChild(QtWidgets.QWidget, "ChatWidget")
picked_titles = []
k.runtime["pick_hook"] = lambda kind, title: (picked_titles.append((kind, title)), [str(files / "big.png"), str(files / "hello.py")])[1]
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "AttachBtn"), QtCore.Qt.MouseButton.LeftButton)
pump()
chips = lambda: [w for w in b.findChildren(QtWidgets.QFrame, "AttachChip") if w.isVisible()]
check(picked_titles and picked_titles[0][0] == "files" and len(view.attachments) == 2 and len(chips()) == 2,
      "📎 picks several files; they show as chips above the input")
mime = QtCore.QMimeData()
mime.setImageData(small)
view.input.insertFromMimeData(mime)
pump()
check(len(view.attachments) == 3 and view.attachments[-1]["Name"] == "截图.png" and not view.input.toPlainText(),
      "Ctrl+V of a screenshot attaches it instead of typing anything")
mime = QtCore.QMimeData()
mime.setUrls([QtCore.QUrl.fromLocalFile(str(files / "doc.pdf"))])
drop = QtGui.QDropEvent(QtCore.QPointF(20, 20), QtCore.Qt.DropAction.CopyAction, mime, QtCore.Qt.MouseButton.LeftButton,
                        QtCore.Qt.KeyboardModifier.NoModifier)
view.dropEvent(drop)            # 测试环境里没有真的拖动，Qt 不投递凭空造的“放下”事件：直接交给会话框处理
pump()
check(len(view.attachments) == 4 and view.attachments[-1]["Kind"] == "file", "dropping a file on the chat attaches it")
mime = QtCore.QMimeData()
mime.setText("just words")
view.input.insertFromMimeData(mime)
check(view.input.toPlainText() == "just words" and len(view.attachments) == 4, "pasting plain text still types text")
view.input.clear()
x = [w for w in chips()[1].findChildren(QtWidgets.QPushButton) if w.objectName() == "AttachRemove"][0]
QTest.mouseClick(x, QtCore.Qt.MouseButton.LeftButton)
pump()
check(len(view.attachments) == 3 and [a["Name"] for a in view.attachments] == ["big.jpg", "截图.png", "doc.pdf"],
      f"× takes one off ({[a['Name'] for a in view.attachments]})")
check(b.findChild(QtWidgets.QPushButton, "SendBtn").text() == "发送", "the send button is ready with only attachments")

# ───────────────────────── 3. 发给 OpenAI 接口的 AI ─────────────────────────

view.input.setPlainText("看看这些")
QTest.mouseClick(b.findChild(QtWidgets.QPushButton, "SendBtn"), QtCore.Qt.MouseButton.LeftButton)
pump(0.2)
check(not view.attachments and not chips() and not view.input.toPlainText(), "after sending, the chips and the input are cleared")
wait_until(lambda: not model.is_busy(k, seeing["Id"]), 30)
pump(0.3)
user = next(m for m in seeing["Messages"] if m["Role"] == "user")
check(user["Content"] == "看看这些" and [a["Name"] for a in user["Attachments"]] == ["big.jpg", "截图.png", "doc.pdf"],
      "the message keeps the typed words and its attachments")
reply = [m for m in seeing["Messages"] if m["Role"] == "assistant"]
check(reply and not reply[-1].get("IsError"), f"the AI answered ({(reply[-1]['Content'] if reply else '')[:40]})")
body = bodies()[-1]
last = body["messages"][-1]
content = last["content"] if isinstance(last.get("content"), list) else []
imgs = [p for p in content if p.get("type") == "image_url"]
check(len(imgs) == 2 and all(p["image_url"]["url"].startswith("data:image/") and ";base64," in p["image_url"]["url"] for p in imgs),
      "OpenAI request: both images go as image_url data URLs")
texts = " ".join(p.get("text", "") for p in content if p.get("type") == "text")
check("看看这些" in texts and str(files / "doc.pdf") in texts, "OpenAI request: the words and the PDF's location are there")
thumbs = [w for w in b.findChildren(QtWidgets.QLabel, "AttachThumb") if w.isVisible()]
fbtns = [w for w in b.findChildren(QtWidgets.QPushButton, "AttachFile") if w.isVisible()]
check(len(thumbs) == 2 and len(fbtns) == 1, f"the chat shows two thumbnails and the PDF's name ({len(thumbs)}, {len(fbtns)})")
QTest.mouseClick(thumbs[0], QtCore.Qt.MouseButton.LeftButton)
pump()
check(opened and opened[-1][1] == user["Attachments"][0]["Path"], "clicking a thumbnail opens the picture")

# 下一句没附件：以前的图片还在历史里
runner.send(k, seeing["Id"], "刚才第一张是什么颜色")
wait_until(lambda: not model.is_busy(k, seeing["Id"]), 30)
body = bodies()[-1]
first_user = next(m for m in body["messages"] if m["role"] == "user")
check(isinstance(first_user["content"], list) and sum(1 for p in first_user["content"] if p.get("type") == "image_url") == 2,
      "the next turn still carries the earlier images")

# ───────────────────────── 4. 文字文件、Claude 接口 ─────────────────────────

runner.send(k, clauder["Id"], "", attachments=[a_small, a_py])
wait_until(lambda: not model.is_busy(k, clauder["Id"]), 30)
body = bodies()[-1]
last = body["messages"][-1]
blocks = last["content"] if isinstance(last["content"], list) else []
img_blocks = [x for x in blocks if x.get("type") == "image"]
check(len(img_blocks) == 1 and img_blocks[0]["source"]["type"] == "base64" and img_blocks[0]["source"]["media_type"] == "image/png",
      "Claude request: the image is an image block with base64 source")
check(any("你好，附件" in x.get("text", "") for x in blocks if x.get("type") == "text"), "Claude request: the text file's content is attached")
check(clauder["Messages"][0]["Content"] == "" and len(clauder["Messages"][0]["Attachments"]) == 2, "attachments alone (no words) can be sent")

# 只有文字文件：发出去的是纯文字
seeing["Messages"] = []
runner.send(k, seeing["Id"], "看代码", attachments=[a_py])
wait_until(lambda: not model.is_busy(k, seeing["Id"]), 30)
last = bodies()[-1]["messages"][-1]
check(isinstance(last["content"], str) and "看代码" in last["content"] and "你好，附件" in last["content"],
      "with only text files, the message stays plain text")

# ───────────────────────── 5. 以前的图片只带最近几张；出错时提示；忙的时候不能当插话 ─────────────────────────

hist_agent = {"Messages": [model.new_message("user", f"第 {i} 张", Attachments=[a_small]) for i in range(10)]}
turns = runner._history(hist_agent)
n_images = sum(1 for _r, ct in turns if isinstance(ct, list) for p in ct if p.get("type") == "image")
check(n_images == attachments.HISTORY_IMAGES, f"history: only the latest {attachments.HISTORY_IMAGES} images are resent ({n_images})")
check(isinstance(turns[0][1], str) and "之前发过" in turns[0][1], "history: older images are mentioned, not resent")
merged = ai_client.start_messages(turns)
check(len(merged) == 1 and isinstance(merged[0]["content"], list), "history: consecutive user messages with images merge into one")

runner.send(k, broken["Id"], "看图", attachments=[a_small])
wait_until(lambda: not model.is_busy(k, broken["Id"]), 30)
err = broken["Messages"][-1]
check(err.get("IsError") and "带了图片" in err["Content"], "an error after sending a picture says the model may not see pictures")

model.busy(k).add(seeing["Id"])
check(runner.send(k, seeing["Id"], "插一句", attachments=[a_small]) is False, "while it works, a message with attachments is not sent as an interjection")
model.busy(k).discard(seeing["Id"])

# ───────────────────────── 6. Claude Code、外部智能体（ACP）交过去的内容 ─────────────────────────

cc = claude_code.with_attachments("看这个", [a_small, a_pdf])
check(isinstance(cc, list) and cc[0] == {"type": "text", "text": "看这个"} and any(x.get("type") == "image" and x["source"]["type"] == "base64" for x in cc),
      "Claude Code: the first message becomes text + image blocks")
check(claude_code.with_attachments("只有字", []) == "只有字", "Claude Code: without attachments it is plain text as before")


class Conn:
    capabilities = {"promptCapabilities": {"image": True}}


blocks = acp.attachment_blocks(Conn(), [a_small, a_py])
check(any(x.get("type") == "image" and x.get("mimeType") == "image/png" and x.get("data") for x in blocks),
      "ACP: an agent that takes images gets an image block")
Conn.capabilities = {}
blocks = acp.attachment_blocks(Conn(), [a_small])
check(all(x["type"] == "text" for x in blocks) and a_small["Path"] in blocks[0]["text"], "ACP: an agent that does not take images only gets where the image is")

# ───────────────────────── 7. 存盘：存的是路径，不是图片本身 ─────────────────────────

store.save(k)
raw = store.config_path().read_text(encoding="utf-8-sig")
saved = json.loads(raw)
sa = next(a for a in saved["Agents"] if a["Id"] == seeing["Id"])
check(any(m.get("Attachments") for m in sa["Messages"]), "attachments are saved with the messages")
check(";base64," not in raw and len(raw) < 200_000, f"no picture data in the settings file ({len(raw)} bytes)")
print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
