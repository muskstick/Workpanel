"""
自测：AI 之间传图片（2026-12-06 加的）。不开窗口，数据放临时文件夹，AI 用 tools\\mock_server.py 假扮（OpenAI 和 Claude 两种接口）。

· 派活、打回、找人商量时附图（images）：对方真的收到图片（模拟模型数一数请求里有几张图）；
  工作目录外面的、不是图片的、太多的都附不上，任务也不交出去；
· 汇报 / 回复里用 ![说明](路径) 写上的图（在回复者的工作目录里）：上级 / 找它的人下一次请求里真的带着这张图；
  工作目录外面的图不附，说明原因；临时看的图不在数据文件夹里另存，设置文件里也没有图片数据；
· 读文件工具读到图片：把图片交给模型看；看不了图的模型（发图就报 400）去掉图片再试一次，不会整件事出错；
· Claude Code 那边（MCP 结果里的图片块）、聊天框里 ![说明](路径) 显示成能点开的小图。

只用 18874 这个端口。真的 Claude Code 程序的部分见 test_cc_real_images.py。

    python py/tests/test_images.py
"""
import base64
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
work = Path(tempfile.mkdtemp(prefix="wp-images-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18874

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import attachments, runner, tools_team  # noqa: E402
from wp.connect import tool_relay  # noqa: E402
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


def pump(seconds=0.2):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def wait_until(cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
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
check(not wait_port(PORT, 0.2), "setup: the test port is free")
mock = subprocess.Popen([sys.executable, str(REPO / "tools" / "mock_server.py"), str(PORT), str(log)],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)


def cleanup():
    try:
        mock.kill()
    except Exception:
        pass
    shutil.rmtree(work, ignore_errors=True)


import atexit  # noqa: E402
atexit.register(cleanup)
check(wait_port(PORT), "setup: the mock AI is listening")


def bodies():
    if not log.exists():
        return []
    return [json.loads(line)["body"] for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def image_count(message):
    content = message.get("content") if isinstance(message, dict) else None
    n = 0
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") in ("image", "image_url"):
            n += 1
    return n


def image_bytes(message):
    """一条消息里每张图片的字节（OpenAI 的 data: 地址、Claude 的 base64）。"""
    out = []
    for b in message.get("content") if isinstance(message.get("content"), list) else []:
        if b.get("type") == "image_url":
            out.append(base64.b64decode(b["image_url"]["url"].split(",", 1)[1]))
        elif b.get("type") == "image":
            out.append(base64.b64decode(b["source"]["data"]))
    return out


def picture(path, color, w=60, h=40):
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path))
    return path


# ───────────────────────── 设置 ─────────────────────────

boss_ws, sub_ws, outside = work / "boss-ws", work / "sub-ws", work / "outside"
for d in (boss_ws, sub_ws, outside):
    d.mkdir()
red = picture(boss_ws / "red.png", "red")
green = picture(boss_ws / "green.png", "green")
blue = picture(sub_ws / "render.png", "blue")
secret_pic = picture(outside / "secret.png", "black")
(boss_ws / "notes.txt").write_text("not a picture\n", encoding="utf-8")
(boss_ws / "fake.png").write_text("this is not really a png\n", encoding="utf-8")

k = kernel.Kernel(app)
store.load(k)
c = model.cfg(k)


def make_ai(name, protocol, base, model_name):
    ai = model.new_ai(name, protocol)
    ai.update({"BaseUrl": base, "Model": model_name})
    secret.put(ai, "ApiKey", "sk-test-not-real")
    c["Ais"].append(ai)
    return ai


ai_o = make_ai("mock-openai", "openai", f"http://127.0.0.1:{PORT}/v1", "mock")
ai_c = make_ai("mock-claude", "anthropic", f"http://127.0.0.1:{PORT}", "mock-claude")
ai_blind = make_ai("mock-blind", "openai", f"http://127.0.0.1:{PORT}/v1", "mock-blind")
c["DefaultAiId"] = ai_o["Id"]

boss = model.new_agent("老板", AiId=ai_o["Id"], CodeAccess="ReadOnly", WorkDir=str(boss_ws))
sub = model.new_agent("乙", AiId=ai_o["Id"], ParentId=boss["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
sub_c = model.new_agent("丙", AiId=ai_c["Id"], ParentId=boss["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
no_dir = model.new_agent("没目录", AiId=ai_o["Id"], ParentId=boss["Id"], WorkDir="")
boss_c = model.new_agent("克劳德老板", AiId=ai_c["Id"], CodeAccess="ReadOnly", WorkDir=str(boss_ws))
sub2 = model.new_agent("丁", AiId=ai_o["Id"], ParentId=boss_c["Id"], CodeAccess="ReadOnly", WorkDir=str(sub_ws))
blind = model.new_agent("看不了图", AiId=ai_blind["Id"], CodeAccess="ReadOnly", WorkDir=str(boss_ws))
everyone = [boss, sub, sub_c, no_dir, boss_c, sub2, blind]
c["Agents"][:] = everyone
c["RequireReview"] = False
k.runtime["auto_answer"] = lambda title, text, buttons: buttons[-1]


def reset():
    for a in everyone:
        a["Messages"] = []


def run(agent, text, timeout=40):
    before = len(agent.get("Messages", []))
    runner.send(k, agent["Id"], text)
    done = wait_until(lambda: not any(model.is_busy(k, a["Id"]) for a in everyone), timeout)
    pump(0.15)
    if not done:
        print("   (still busy after", timeout, "s)")
    return agent["Messages"][before:]


def last_reply(agent_or_msgs):
    msgs = agent_or_msgs.get("Messages", []) if isinstance(agent_or_msgs, dict) else agent_or_msgs
    return next((m.get("Content") or "" for m in reversed(msgs) if m["Role"] == "assistant"), "")


def tool_lines(msgs):
    return [m["Content"] for m in msgs if m["Role"] == "tool"]


def received(agent):
    """它收到的（上级 / 同事交来的）最后一条话。"""
    return next((m for m in reversed(agent.get("Messages", [])) if m["Role"] == "user"), {})


def saved_attachments():
    d = Path(os.environ["WORKPANEL_PY_DATA"]) / "attachments"
    return sorted(str(p) for p in d.rglob("*") if p.is_file()) if d.exists() else []


# ───────────────────────── 1. 说明里告诉它能附图 ─────────────────────────

note = runner.team_note(k, boss)
check("images" in note and "delegate_task" in note, "the boss is told delegate_task etc. can carry images")
note_sub = runner.team_note(k, sub)
check("![说明](图片的完整路径)" in note_sub, "a subordinate is told how to put pictures in its report")
check("images" not in runner.team_note(k, no_dir) and "![说明]" not in runner.team_note(k, no_dir),
      "an agent without a work folder is not told about pictures")

# ───────────────────────── 2. 派活附图：OpenAI 接口的下级真的看到图 ─────────────────────────

reset()
msgs = run(boss, "IMG-SEND 乙 red.png IMG-SEE 看看这张图")
got = received(sub)
check(len(got.get("Attachments") or []) == 1 and got["Attachments"][0]["Kind"] == "image",
      "delegate with an image: the subordinate's task carries the picture as an attachment")
check(last_reply(sub) == "IMG-SEEN n=1", f"delegate with an image: the subordinate's model got 1 picture ({last_reply(sub)!r})")
sub_bodies = [b for b in bodies() if any("IMG-SEE 看看这张图" in json.dumps(m, ensure_ascii=False) for m in b["messages"][-1:])
              and b["messages"][-1].get("role") == "user"]
check(sub_bodies and image_bytes(sub_bodies[-1]["messages"][-1]) == [red.read_bytes()],
      "delegate with an image: what reached the model is exactly the boss's red.png")
check("IMG-SEEN n=1" in last_reply(boss) and any("附了 1 张图片" in line for line in tool_lines(msgs)),
      f"delegate with an image: the boss got the answer, its line says a picture went along ({tool_lines(msgs)[:1]})")

# 绝对路径、两张
reset()
run(boss, f"IMG-SEND 乙 {red},{green} IMG-SEE 两张")
check(last_reply(sub) == "IMG-SEEN n=2", f"two pictures by full path both arrive ({last_reply(sub)!r})")

# Claude 接口的下级
reset()
run(boss, "IMG-SEND 丙 red.png IMG-SEE 看看这张图")
check(last_reply(sub_c) == "IMG-SEEN n=1", f"a Claude-protocol subordinate gets the picture as an image block ({last_reply(sub_c)!r})")

# ───────────────────────── 3. 附不上的：工作目录外面、不是图片、太多、假图片 ─────────────────────────

for path_text, why in ((str(secret_pic), "a picture outside the boss's work folder"),
                       ("..\\outside\\secret.png", "a picture reached with ..\\"),
                       ("notes.txt", "a text file"),
                       ("fake.png", "a file named .png that is not a picture"),
                       ("missing.png", "a file that does not exist"),
                       (",".join(["red.png"] * 7), "seven pictures (more than six)")):
    reset()
    msgs = run(boss, f"IMG-SEND 乙 {path_text} IMG-SEE 看看")
    lines = tool_lines(msgs)
    check(not sub.get("Messages") and any("图片附不上" in line for line in lines) and "工具结果" in last_reply(boss),
          f"refused: {why} — the task is not handed down ({lines[:1]})")
check(all(secret_pic.read_bytes() not in image_bytes(m) for b in bodies() for m in b["messages"] if isinstance(m, dict)),
      "the picture outside the work folder never reached any model")

# ───────────────────────── 4. 汇报里带图：上级下一次请求里真的有这张图 ─────────────────────────

reset()
before_files = saved_attachments()
msgs = run(boss, f"IMG-SEND 乙 red.png IMG-REPLY:{blue}")
check("![渲染图1]" in last_reply(sub), "the subordinate's report has a ![..](path) picture")
final = last_reply(boss)
check("IMG-COUNT=1" in final, f"report picture: the boss's next request carried 1 picture ({final[:120]!r})")
boss_last = [b for b in bodies() if b["messages"][-1].get("role") == "user"
             and "【上面的工具结果里附的图片】" in json.dumps(b["messages"][-1], ensure_ascii=False)]
check(boss_last and image_bytes(boss_last[-1]["messages"][-1]) == [blue.read_bytes()],
      "report picture: it is exactly the subordinate's render.png")
check("附了 1 张图片" in final, "report picture: the tool result says the picture is attached below")
after_files = saved_attachments()
check(len(after_files) - len(before_files) == 1,
      f"report pictures are not copied into the data folder (only the delegated one is: {len(after_files) - len(before_files)})")

# 汇报里写了工作目录外面的图：不附，说明原因
reset()
run(boss, f"IMG-SEND 乙 red.png IMG-REPLY:{red}")
final = last_reply(boss)
check("IMG-COUNT" not in final and "没能附上" in final, f"a report picture outside the subordinate's folder is not attached ({final[-80:]!r})")

# 同一张图写两次：只附一次
reset()
run(boss, f"IMG-SEND 乙 red.png IMG-REPLY:{blue},{blue}")
check("IMG-COUNT=1" in last_reply(boss), "the same picture written twice is attached once")

# 没有工作目录的下级：它写的图附不上
reset()
run(boss, f"IMG-SEND 没目录 red.png IMG-REPLY:{blue}")
final = last_reply(boss)
check("IMG-COUNT" not in final and "没能附上" in final, "a subordinate without a work folder cannot hand pictures up")

# Claude 接口的上级收到汇报里的图（工具结果和图片在同一条用户消息里）
reset()
run(boss_c, f"IMG-SEND 丁 red.png IMG-REPLY:{blue}")
final = last_reply(boss_c)
check("IMG-COUNT=1" in final, f"a Claude-protocol boss also gets the report picture ({final[:100]!r})")
claude_req = [b for b in bodies() if b.get("model") == "mock-claude" and image_count(b["messages"][-1])]
check(claude_req and any(x.get("type") == "tool_result" for x in claude_req[-1]["messages"][-1]["content"]),
      "Claude request: the picture sits next to the tool result in one user message")

# ───────────────────────── 5. 找人商量附图、回复带图；打回附图 ─────────────────────────

reset()
msgs = run(boss, "IMG-ASK 乙 red.png IMG-SEE 你看这张")
got = received(sub)
check(got.get("Peer") and len(got.get("Attachments") or []) == 1 and last_reply(sub) == "IMG-SEEN n=1",
      f"ask_peer with a picture: the colleague saw it ({last_reply(sub)!r})")
reset()
run(boss, f"IMG-ASK 乙 red.png IMG-REPLY:{blue}")
check("IMG-COUNT=1" in last_reply(boss), "ask_peer: a picture in the reply reaches the asker")

c["RequireReview"] = True
reset()
run(boss, f"REVIEW-IMGBACK:乙@{red}", timeout=60)
sub_answers = [m.get("Content") for m in sub["Messages"] if m["Role"] == "assistant"]
backs = [m for m in sub["Messages"] if m["Role"] == "user" and "打回重做" in (m.get("Content") or "")]
check(backs and len(backs[-1].get("Attachments") or []) == 1, "send_back with a picture: the redo request carries it")
check(sub_answers[-1:] == ["IMG-SEEN n=1"] and "REVIEW-IMGBACK-DONE backs=1" in last_reply(boss),
      f"send_back with a picture: the subordinate's model saw it, the boss then accepted ({sub_answers}, {last_reply(boss)[:40]!r})")
c["RequireReview"] = False

# ───────────────────────── 6. 读文件读到图片 ─────────────────────────

reset()
before_files = saved_attachments()
msgs = run(boss, "IMG-READ red.png")
final = last_reply(boss)
check("是一张图片" in final and "IMG-COUNT=1" in final, f"read_file of a picture: the model gets the picture ({final[:80]!r})")
check(any("看了一张图片" in line for line in tool_lines(msgs)), "read_file of a picture: the chat line says it looked at a picture")
check(saved_attachments() == before_files, "read_file of a picture does not copy it into the data folder")
reset()
run(boss_c, "IMG-READ red.png")
check("IMG-COUNT=1" in last_reply(boss_c), "read_file of a picture works for a Claude-protocol model too")
reset()
msgs = run(boss, "IMG-READ ..\\outside\\secret.png")
check("IMG-COUNT" not in last_reply(boss) and any("已拒绝" in line for line in tool_lines(msgs)),
      "read_file of a picture outside the work folder is refused")
reset()
msgs = run(boss, "IMG-READ notes.txt")
check("not a picture" in last_reply(boss) and "IMG-COUNT" not in last_reply(boss), "read_file of a text file is unchanged")

# 看不了图的模型：去掉图片再试一次，不出错
reset()
msgs = run(blind, "IMG-READ red.png")
final = last_reply(blind)
errors = [m for m in blind["Messages"] if m.get("IsError")]
check(not errors and "看不了图片" in final and "IMG-COUNT" not in final,
      f"a model that cannot see pictures: the picture is dropped and the turn still finishes ({final[:100]!r})")
check(any("看不了图片" in (m.get("Content") or "") for m in blind["Messages"] if m["Role"] == "tool"),
      "a model that cannot see pictures: the chat says the picture was left out")

# ───────────────────────── 7. Claude Code 那边：MCP 结果里的图片块；工具说明里的 images ─────────────────────────

att = attachments.from_file(k, blue, keep=False)
blocks = tool_relay.content_of({"text": "汇报", "images": [att]})
check(blocks[0] == {"type": "text", "text": "汇报"} and blocks[1]["type"] == "image" and blocks[1]["mimeType"] == "image/png"
      and base64.b64decode(blocks[1]["data"]) == blue.read_bytes(), "MCP result: text block plus the picture as an image block")
check(tool_relay.content_of({"text": "x"}) == [{"type": "text", "text": "x"}], "MCP result without pictures: just the text")
check(att["Path"] == "" and att.get("Data"), "a picture only looked at stays in memory (no file in the data folder)")
from wp.agents import tools as tools_mod  # noqa: E402
c["RequireReview"] = True             # 打回（send_back）只在上级要验收时才有
listed = {t["name"]: t for t in tool_relay.listing(tools_mod.definitions(k, boss))}
c["RequireReview"] = False
for name in ("delegate_task", "send_back", "ask_peer"):
    schema = (listed.get(name) or {}).get("inputSchema") or {}
    check(schema.get("properties", {}).get("images", {}).get("items") == {"type": "string"},
          f"the {name} tool Claude Code sees has an images list of paths")

# ───────────────────────── 8. 聊天框：![说明](路径) 显示成小图，点了打开原图 ─────────────────────────

from wp.ui.widgets import chat_markdown as md  # noqa: E402
html_ = md.to_html("做好了：\n![渲染图](render.png)", base=str(sub_ws))
check("<img " in html_ and "data:image/png;base64," in html_ and QtCore.QUrl.fromLocalFile(str(blue)).toString() in html_,
      "chat: a relative picture path (in the agent's folder) becomes a clickable thumbnail")
check(md.has_markup("看图 ![x](a.png)"), "chat: picture syntax alone counts as formatting")
check("找不到" in md.to_html("![没有的图](nowhere.png)", base=str(sub_ws)), "chat: a missing picture shows a short note, not a broken image")
check("<img" not in md.to_html("`![x](render.png)`", base=str(sub_ws)), "chat: picture syntax inside `code` stays code")
big = picture(sub_ws / "big.png", "blue", 2000, 1000)
uri = md._thumb(str(big))
check(uri and uri[1] <= md.THUMB_W and uri[2] <= md.THUMB_H, f"chat: a big picture is shown small ({uri[1] if uri else 0}x{uri[2] if uri else 0})")
check(md._thumb(str(big)) is uri, "chat: the thumbnail is made once and reused while the answer streams in")

from wp.ui.widgets import chat_messages  # noqa: E402
reset()
sub["Messages"] = [model.new_message("user", "看这个", From="老板", Attachments=[attachments.from_file(k, red)]),
                   model.new_message("assistant", f"![渲染图]({blue})", AiName="乙")]
view = chat_messages.MessageList(k)
view.resize(800, 600)
view.set_agent(sub)
view.show()
pump(0.4)
labels = [w for w in view.findChildren(chat_messages.WrapLabel) if w.isVisible() and "<img" in w.text()]
check(len(labels) == 1, "chat: the subordinate's answer shows the picture inline")
thumbs = [w for w in view.findChildren(QtWidgets.QLabel, "AttachThumb") if w.isVisible()]
check(len(thumbs) == 1, "chat: the picture the boss sent shows as an attachment thumbnail in the subordinate's chat")


class Opener(QtCore.QObject):
    urls = []

    @QtCore.Slot(QtCore.QUrl)
    def open(self, url):
        Opener.urls.append(url.toLocalFile())


opener = Opener()
QtGui.QDesktopServices.setUrlHandler("file", opener, "open")
if labels:
    lab = labels[0]
    QtWidgets.QApplication.processEvents()
    from PySide6.QtTest import QTest  # noqa: E402
    QTest.mouseClick(lab, QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.KeyboardModifier.NoModifier, QtCore.QPoint(12, 12))
    pump(0.3)
check(Opener.urls and os.path.normcase(Opener.urls[-1]) == os.path.normcase(str(blue)),
      f"chat: clicking the thumbnail opens the full picture ({Opener.urls[-1:]})")
QtGui.QDesktopServices.unsetUrlHandler("file")

# ───────────────────────── 9. 存盘：设置文件里没有图片数据 ─────────────────────────

store.save(k)
raw = store.config_path().read_text(encoding="utf-8-sig")
check(";base64," not in raw and '"Data"' not in raw, f"no picture data in the settings file ({len(raw)} bytes)")
print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
check(not k.errors, "no errors were reported")
print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
