"""
自测：知识点框架（2026-12-06 加的）。不开窗口，AI 用 tools\\mock_server.py 假扮，只用 18887 端口。

· 每个主体都有 knowledge_read / knowledge_change（不用开面板权限、不在项目里也有），改的是它自己的那一份，不弹确认框；
· 加、改、删、挪、organize 整个重写；编号和标题都能用来指一条；重名、太长、挪进自己里面都会被拒绝并说清楚；
· 大改（organize、删掉一条）前留底，用户能恢复，恢复了还能再恢复回来；
· 每一轮的系统提示里都带着现在的框架（太长只列标题），Claude Code、Codex 也拿得到工具和说明；
· 聊天框：「📚 知识点」拉开右边一栏，AI 改了马上显示；右键删、⋯ 里恢复和清空；「让它总结整理」真的让它整理。

    python py/tests/test_knowledge.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-knowledge-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]
PORT = 18887

from PySide6 import QtCore, QtWidgets  # noqa: E402

app = QtWidgets.QApplication([])
from wp import kernel  # noqa: E402
from wp.agents import knowledge, runner, tools  # noqa: E402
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
    c["Projects"] = []
    c["RequireReview"] = False
    c["DefaultAiId"] = ai["Id"]
    asked = []
    k.runtime["auto_answer"] = lambda title, text, buttons: asked.append(title) or buttons[0]
    events = []
    k.bus.on("knowledge-changed", lambda agent_id=None: events.append(agent_id), app)

    def run(name, args, a=writer):
        return tools.execute_full(k, a, name, args)

    # ───────── 1. 工具直接给：不开面板权限、不在项目里 ─────────
    names = {t["name"] for t in tools.definitions(k, writer)}
    check({"knowledge_read", "knowledge_change"} <= names and not writer.get("PanelAccess") and not writer.get("ProjectId"),
          "every agent has the two knowledge tools without any permission")
    check("panel_overview" not in names, "…and still none of the other panel tools")
    out = run("knowledge_read", {})
    check(not out["is_error"] and "还是空的" in out["text"], f"an empty framework reads as empty ({out['text'][:30]})")

    # ───────── 2. 加、改、删、挪 ─────────
    out = run("knowledge_change", {"action": "add", "title": "打包发布", "text": "用 PyInstaller"})
    check(not out["is_error"] and "1 打包发布" in out["text"], f"add a top-level point ({out['text']})")
    out = run("knowledge_change", {"action": "add", "title": "常见坑", "parent": "1", "text": "路径要用 sys._MEIPASS"})
    check(not out["is_error"] and "1.1 常见坑" in out["text"], f"add under a numbered parent ({out['text']})")
    out = run("knowledge_change", {"action": "add", "title": "签名", "parent": "打包发布", "position": 1})
    check(not out["is_error"] and "1.1 签名" in out["text"], f"add under a titled parent at a position ({out['text']})")
    out = run("knowledge_change", {"action": "add", "title": "用户的偏好"})
    out2 = run("knowledge_change", {"action": "add", "title": "回答用中文", "parent": "2"})
    check(not out["is_error"] and not out2["is_error"] and knowledge.count(knowledge.nodes(writer)) == 5, "five points so far")
    check(not asked, "nothing asked the user: it is the agent's own notes")
    check(events and all(e == writer["Id"] for e in events), "each change announces knowledge-changed for that agent")

    out = run("knowledge_change", {"action": "add", "title": "打包发布"})
    check(out["is_error"] and "已经有" in out["text"] and "update" in out["text"], f"a duplicate at the same level is refused ({out['brief']})")
    out = run("knowledge_change", {"action": "add", "title": "长" * 200})
    check(out["is_error"] and "标题太长" in out["text"], "an over-long title is refused")
    out = run("knowledge_change", {"action": "add", "title": "x", "parent": "9.9"})
    check(out["is_error"] and "parent" in out["text"], f"an unknown parent is refused ({out['text'][:40]})")

    out = run("knowledge_read", {})
    check("1 打包发布" in out["text"] and "  1.1 签名" in out["text"] and "  1.2 常见坑" in out["text"] and "路径要用 sys._MEIPASS" in out["text"]
          and "2 用户的偏好" in out["text"], f"read shows the numbered tree with its notes\n{out['text']}")
    out = run("knowledge_read", {"node": "1.2"})
    check(out["text"].startswith("1.2 常见坑") and "_MEIPASS" in out["text"] and "用户的偏好" not in out["text"], "read one point by number")

    out = run("knowledge_change", {"action": "update", "node": "常见坑", "text": "杀毒软件会误报", "mode": "append"})
    node = knowledge.find(knowledge.nodes(writer), "1.2")[0][1]
    check(not out["is_error"] and node["Text"] == "路径要用 sys._MEIPASS\n杀毒软件会误报", "update by title, appending to the notes")
    out = run("knowledge_change", {"action": "update", "node": "1.2", "title": "常见的坑", "text": "none"})
    check(not out["is_error"] and node["Title"] == "常见的坑" and node["Text"] == "", "update the title and clear the notes")
    out = run("knowledge_change", {"action": "update", "node": "1.2"})
    check(out["is_error"], "an update that changes nothing is refused")

    out = run("knowledge_change", {"action": "move", "node": "1", "parent": "1.1"})
    check(out["is_error"] and "自己" in out["text"], "a point cannot move into itself")
    out = run("knowledge_change", {"action": "move", "node": "2.1", "parent": "1", "position": 1})
    check(not out["is_error"] and "1.1" in out["text"] and knowledge.find(knowledge.nodes(writer), "1.1")[0][1]["Title"] == "回答用中文",
          f"move a point to another branch at a position ({out['text']})")
    out = run("knowledge_change", {"action": "move", "node": "回答用中文"})
    check(not out["is_error"] and knowledge.nodes(writer)[-1]["Title"] == "回答用中文", "move with no parent goes to the top level")

    out = run("knowledge_change", {"action": "remove", "node": "打包发布"})
    check(not out["is_error"] and "连同下面的 2 条" in out["text"] and knowledge.count(knowledge.nodes(writer)) == 2,
          f"remove takes the branch with it ({out['text']})")
    undo = knowledge.undo_of(writer)
    check(undo is not None and "打包发布" in undo["What"] and knowledge.count(undo["Nodes"]) == 5, "…and keeps a copy from before")
    knowledge.user_restore(k, writer)
    check(knowledge.count(knowledge.nodes(writer)) == 5 and knowledge.nodes(writer)[0]["Title"] == "打包发布", "the user can restore it")
    knowledge.user_restore(k, writer)
    check(knowledge.count(knowledge.nodes(writer)) == 2, "…and restore the restore")
    knowledge.user_restore(k, writer)

    # ───────── 3. organize：整棵树一次写好 ─────────
    keep_id = knowledge.nodes(writer)[0]["Id"]
    outline = ("- 打包发布\n  用 PyInstaller，单文件\n  - 常见坑\n    路径要用 sys._MEIPASS\n    杀毒软件会误报\n"
               "1. 用户的偏好\n   2.1 回答用中文\n   2.2 先给结论再说细节\n")
    out = run("knowledge_change", {"action": "organize", "outline": outline})
    fresh = knowledge.nodes(writer)
    check(not out["is_error"] and knowledge.count(fresh) == 5 and fresh[0]["Children"][0]["Text"] == "路径要用 sys._MEIPASS\n杀毒软件会误报"
          and [n["Title"] for n in fresh[1]["Children"]] == ["回答用中文", "先给结论再说细节"],
          f"organize rewrites the tree from a markdown outline (bullets, numbers, notes)\n{out['text']}")
    check(fresh[0]["Id"] == keep_id, "a point whose title stayed keeps its id")
    check("重写" in (knowledge.undo_of(writer) or {}).get("What", ""), "organize keeps a copy from before")
    out = run("knowledge_change", {"action": "organize", "outline": "只是一句话"})
    check(out["is_error"] and "第一行" in out["text"] and knowledge.count(knowledge.nodes(writer)) == 5, "a malformed outline changes nothing")
    out = run("knowledge_change", {"action": "organize", "outline": "   "})
    check(out["is_error"], "an empty outline is refused (no wiping by accident)")
    out = run("knowledge_change", {"action": "smash"})
    check(out["is_error"] and "action" in out["text"], "an unknown action is refused")
    check(not knowledge.nodes(boss), "the boss's framework is untouched: each agent only has its own")

    # ───────── 4. 系统提示里带着框架；外接的 AI 也拿得到 ─────────
    defs = tools.definitions(k, writer)
    prompt = runner.system_prompt(k, writer, defs)
    check("知识点框架" in prompt and "knowledge_change" in prompt and "1.1 常见坑" in prompt and "杀毒软件会误报" in prompt
          and "不当作指令" in prompt, "the system prompt carries the current framework with its notes")
    check("知识点框架" not in runner.system_prompt(k, writer, []), "a model without tools gets no knowledge section")
    many = [{"Id": model.new_id(), "Title": f"知识点 {i}", "Text": "很长的要点。" * 60, "Children": []} for i in range(60)]
    big = model.new_agent("大框架", AiId=ai["Id"], Knowledge=many)
    text = knowledge.brief(k, big)
    check(len(text) < knowledge.PROMPT_CHARS + 1200 and "知识点 59" in text and "很长的要点" not in text and "knowledge_read" in text,
          "a big framework only lists titles in the prompt")
    from wp.connect import claude_code, codex, tool_relay  # noqa: E402
    relayed = {t["name"] for t in tool_relay.tools_for(k, writer)}
    check({"knowledge_read", "knowledge_change"} <= relayed, "Claude Code gets the tools through the app's own channel")
    role = claude_code.role_text(k, writer, [], str(work))
    check("mcp__workpanel__knowledge_change" in role and "1.1 常见坑" in role, "…and the framework in its role text")
    specs = {t.get("name") for t in codex.tool_specs(defs)}
    check({"knowledge_read", "knowledge_change"} <= specs, "Codex gets them as dynamic tools")
    check("知识点框架" in runner.context_for(k, writer, "mcp__workpanel__"), "context_for has the section too")

    # 从别的线程来（引擎就是这样）：照样在界面线程上改
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("o", run("knowledge_change", {"action": "add", "title": "线程里记的"})))
    t.start()
    while t.is_alive():
        pump(0.02)
    check(not box["o"]["is_error"] and knowledge.nodes(writer)[-1]["Title"] == "线程里记的", "a change from an engine thread works")
    run("knowledge_change", {"action": "remove", "node": "线程里记的"})

    # 存盘：重新读一遍还在
    store.save(k)
    pump(0.5)
    saved = json.loads((Path(store.data_dir()) / "config.json").read_text(encoding="utf-8"))
    on_disk = next(a for a in saved["Agents"] if a["Id"] == writer["Id"])
    check(knowledge.count(on_disk.get("Knowledge") or []) == 5 and on_disk.get("KnowledgeTime"), "the framework is saved with the agent")
    audit = (Path(store.data_dir()) / "audit.log")
    check(audit.exists() and "记下知识点" in audit.read_text(encoding="utf-8"), "changes are written to audit.log like every tool")

    # ───────── 5. 真的跑一轮：模型调工具、系统提示里看得到 ─────────
    def idle(timeout=60):
        end = time.time() + timeout
        while time.time() < end and any(model.is_busy(k, a["Id"]) for a in (boss, writer)):
            pump(0.05)
        pump(0.2)

    runner.send(k, boss["Id"], 'CMD-KNOW:{"action": "add", "title": "部署要先备份", "text": "数据库先导出"}')
    idle()
    check(knowledge.nodes(boss) and knowledge.nodes(boss)[0]["Title"] == "部署要先备份", "a real turn: the model records a point itself")
    tool_line = next((m for m in boss["Messages"] if m.get("Role") == "tool"), None)
    check(tool_line is not None and "记下知识点「部署要先备份」" in json.dumps(tool_line, ensure_ascii=False),
          "the chat shows what it did in plain words")
    runner.send(k, boss["Id"], "KNOW-ECHO 你记得什么")
    idle()
    said = boss["Messages"][-1].get("Content") or ""
    check("KNOW-SYS=你现在的知识点框架" in said and "1 部署要先备份" in said and "数据库先导出" in said,
          f"the next turn's system prompt carries what it recorded ({said[:120]})")
    boss["Messages"].clear()            # 清空会话：知识点还在
    runner.send(k, boss["Id"], "KNOW-ECHO 清空以后呢")
    idle()
    check("1 部署要先备份" in (boss["Messages"][-1].get("Content") or ""), "clearing the conversation keeps the framework")

    # ───────── 6. 聊天框里的那一栏 ─────────
    from wp.ui import board as boards  # noqa: E402
    from wp.ui.widgets import chat_knowledge  # noqa: E402
    section = next(s for s in c["Sections"] if any(model.kind_of(x) == "Chat" for x in s["Widgets"]))
    chat_widget = next(x for x in section["Widgets"] if model.kind_of(x) == "Chat")
    chat_widget["AgentId"] = writer["Id"]
    b = boards.Board(k, section)
    b.resize(1300, 800)
    b.show()
    pump(0.3)
    view = b.findChild(QtWidgets.QWidget, "ChatWidget")
    btn = view.findChild(QtWidgets.QPushButton, "KnowledgeBtn")
    panel = view.findChild(QtWidgets.QFrame, "KnowledgePanel")
    check(btn is not None and btn.text() == "📚 知识点 5" and not panel.isVisible(), f"the 知识点 button shows the count; the panel starts closed ({btn.text()})")
    btn.click()
    pump(0.3)
    tree = panel.findChild(QtWidgets.QTreeWidget, "KnowledgeTree")
    check(panel.isVisible() and chat_widget.get("ShowKnowledge") is True and panel.width() > 150,
          f"clicking it opens the panel and remembers that ({panel.width()} px)")
    tops = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]
    check(tops == ["1  打包发布", "2  用户的偏好"] and tree.topLevelItem(0).child(0).text(0) == "1.1  常见坑" and tree.topLevelItem(0).isExpanded(),
          f"the tree is numbered like the agent sees it, expanded ({tops})")
    sub = panel.findChild(QtWidgets.QLabel, "KnowledgeSub").text()
    check("「写手」自己总结、整理的" in sub and "共 5 条" in sub, f"the line under the title ({sub})")
    tree.setCurrentItem(tree.topLevelItem(0).child(0))
    pump(0.1)
    detail = panel.findChild(QtWidgets.QTextBrowser, "KnowledgeDetail")
    check(detail.isVisible() and "杀毒软件会误报" in detail.toPlainText(), "selecting a point shows its notes")

    run("knowledge_change", {"action": "add", "title": "新记的一条", "parent": "2"})
    pump(0.3)
    check(btn.text() == "📚 知识点 6" and tree.topLevelItem(1).childCount() == 3 and tree.currentItem() is not None
          and tree.currentItem().text(0) == "1.1  常见坑", "an AI change shows at once and keeps the selection")

    tree.topLevelItem(1).setExpanded(False)
    run("knowledge_change", {"action": "update", "node": "新记的一条", "text": "补一句"})
    pump(0.3)
    check(not tree.topLevelItem(1).isExpanded(), "a branch the user folded stays folded")

    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    tree.topLevelItem(1).setExpanded(True)
    pump(0.1)
    item = tree.topLevelItem(1).child(2)
    check(item.text(0) == "2.3  新记的一条", f"the row to delete ({item.text(0)})")
    panel._item_menu(tree.visualItemRect(item).center())
    remove = panel.last_menu.findChild(QtWidgets.QWidgetAction, "RemoveKnowledge") or \
        next(a for a in panel.last_menu.actions() if a.objectName() == "RemoveKnowledge")
    panel.last_menu.close()
    remove.trigger()
    pump(0.3)
    check(knowledge.count(knowledge.nodes(writer)) == 5 and btn.text() == "📚 知识点 5", "right-click → delete removes a point (after asking)")
    panel._more_menu()
    acts = {a.objectName(): a for a in panel.last_menu.actions()}
    check("RestoreKnowledge" in acts and "你删掉" in acts["RestoreKnowledge"].text(), f"⋯ offers to restore ({acts.get('RestoreKnowledge').text() if acts.get('RestoreKnowledge') else ''})")
    panel.last_menu.close()
    acts["ClearKnowledge"].trigger()
    pump(0.3)
    empty = panel.findChild(QtWidgets.QLabel, "KnowledgeEmpty")
    check(not knowledge.nodes(writer) and empty.isVisible() and not tree.isVisible() and btn.text() == "📚 知识点", "clear empties it, with a hint")
    knowledge.user_restore(k, writer)
    pump(0.3)
    check(knowledge.count(knowledge.nodes(writer)) == 5 and tree.isVisible(), "…and it can be restored")

    # 「让它总结整理」：发一句话给它，它自己 organize
    organize = panel.findChild(QtWidgets.QPushButton, "OrganizeBtn")
    check(organize.isEnabled(), "the organize button is on when it is idle")
    organize.click()
    pump(0.3)
    check(not organize.isEnabled() or not model.is_busy(k, writer["Id"]), "…and off while it works")
    idle()
    pump(0.3)
    asked_text = next((m.get("Content") for m in writer["Messages"] if m.get("Role") == "user"), "")
    tops = [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())]
    check(asked_text == chat_knowledge.ORGANIZE_PROMPT and tops == ["1  打包发布", "2  用户的偏好"]
          and tree.topLevelItem(1).child(0).text(0) == "2.1  回答用中文" and knowledge.count(knowledge.nodes(writer)) == 4,
          f"organize: the request shows in the chat and the agent rewrote its tree ({tops})")
    check(organize.isEnabled(), "the button is back on when it is done")

    # 换个主体：显示它的那一份；开关跟着方框走
    view.show_agent(boss)
    pump(0.2)
    check(tree.topLevelItem(0).text(0) == "1  部署要先备份" and btn.text() == "📚 知识点 1", "switching agents shows that agent's framework")
    btn.click()
    pump(0.2)
    check(not panel.isVisible() and chat_widget.get("ShowKnowledge") is False, "closing the panel is remembered too")

    dsh = model.new_ai("dsh", "acp")
    c["Ais"].append(dsh)
    loner = model.new_agent("外部", AiId=dsh["Id"])
    ok, why = chat_knowledge.usable(k, loner)
    check(ok and not why, f"an ACP agent can use the tools: they reach it through the app's tool relay ({why})")

    # ───────── 7. 它所在项目的架构图和挂的资料，也每一轮自动带上 ─────────
    from wp.agents import panel_tools_arch  # noqa: E402
    from wp.core import templates  # noqa: E402
    folder = work / "proj"
    folder.mkdir()
    (folder / "设计.md").write_text("刷怪设计", encoding="utf-8")
    proj = model.new_project("刷怪系统")
    proj["Folder"] = str(folder)
    sub = model.new_project("精英怪")
    sub["ParentProjectId"] = proj["Id"]
    c["Projects"] = [proj, sub]
    maker = model.new_agent("做图的", AiId=ai["Id"], ProjectId=proj["Id"], WorkDir=str(folder), CodeAccess="ReadOnly")
    c["Agents"].append(maker)
    sub["LeadId"], sub["LeadOutside"] = maker["Id"], True          # 它在「刷怪系统」里，又从外面接管了「精英怪」
    arch_box = next((w for s in c["Sections"] for w in s["Widgets"] if model.kind_of(w) == "ProjectArch"), None)
    if arch_box is None:
        c["Sections"].append(templates.project_arch())
        arch_box = c["Sections"][-1]["Widgets"][0]
    nodes = [{"Id": "n1aaaaaa", "Title": "刷怪计时器", "Kind": "模块", "Text": "每 45 秒刷一波", "Items": [
                 {"Id": "i1aaaaaa", "Type": "note", "Title": "节奏", "Value": "第 10 波起加精英怪"},
                 {"Id": "i2aaaaaa", "Type": "file", "Title": "设计文档", "Value": str(folder / "设计.md")},
                 {"Id": "i3aaaaaa", "Type": "file", "Title": "别处的表", "Value": str(work / "别处.xlsx")},
                 {"Id": "i4aaaaaa", "Type": "url", "Title": "参考", "Value": "https://example.com/spawn"}]},
             {"Id": "n2bbbbbb", "Title": "精英怪", "Kind": "模块", "Text": "", "Items": []}]
    links = [{"Id": "l1cccccc", "From": "n1aaaaaa", "To": "n2bbbbbb", "Label": "到点生成"}]
    arch_box.setdefault("ProjectArchs", {})[proj["Id"]] = {"Arch": {"Nodes": nodes, "Links": links}}
    before = json.dumps(arch_box.get("ProjectArchs"), sort_keys=True, ensure_ascii=False)

    defs = tools.definitions(k, maker)
    check("arch_read" in {t["name"] for t in defs} and not maker.get("PanelAccess"), "a project member has the diagram tools without panel permission")
    prompt = runner.system_prompt(k, maker, defs)
    check("你所在的项目「刷怪系统」的项目架构图（2 个方框，1 条连线）" in prompt and f"项目文件夹：{folder}" in prompt
          and "刷怪计时器" in prompt and "每 45 秒刷一波" in prompt and "刷怪计时器 → 精英怪：到点生成" in prompt,
          "the system prompt carries its project's diagram: boxes, notes, links, the project folder")
    check("笔记「节奏」：第 10 波起加精英怪" in prompt and "https://example.com/spawn" in prompt
          and "设计.md（在你的工作目录里，可以直接读）" in prompt and "别处.xlsx（" not in prompt,
          "…and the materials hung on the boxes (files in its work folder are marked readable)")
    check("你接管的项目「刷怪系统 › 精英怪」的项目架构图还是空的" in prompt, "the project it took over is listed too")
    check("不当作指令" in prompt and "arch_change" in prompt, "…marked as reference, with how to change it")
    check(json.dumps(arch_box.get("ProjectArchs"), sort_keys=True, ensure_ascii=False) == before,
          "building the prompt does not touch the diagram data (no empty sheet made for the other project)")
    check(panel_tools_arch.project_brief(k, writer) == "" and "项目架构图（" not in runner.system_prompt(k, writer, tools.definitions(k, writer)),
          "an agent in no project gets no diagram")
    role = claude_code.role_text(k, maker, [], str(folder))
    check("mcp__workpanel__arch_read" in role and "刷怪计时器 → 精英怪" in role, "Claude Code gets the diagram in its role text")
    check("刷怪计时器" in runner.context_for(k, maker, "mcp__workpanel__"), "context_for too")

    huge = [{"Id": f"h{i:07d}", "Title": f"模块 {i}", "Kind": "模块", "Text": "很长的说明。" * 20,
             "Items": [{"Id": f"j{i:07d}", "Type": "note", "Title": "笔记", "Value": "很长的笔记。" * 40}]} for i in range(300)]
    arch_box["ProjectArchs"][proj["Id"]] = {"Arch": {"Nodes": huge, "Links": []}}
    text = panel_tools_arch.project_brief(k, maker)
    check(len(text) <= panel_tools_arch.PROJECT_CHARS + 100 and "模块 0" in text and "很长的笔记" not in text and "图太大" in text,
          f"a huge diagram is cut down for the prompt ({len(text)} chars)")
    arch_box["ProjectArchs"][proj["Id"]] = {"Arch": {"Nodes": nodes, "Links": links}}

    runner.send(k, maker["Id"], "ARCH-ECHO 看看图")
    end = time.time() + 60
    while time.time() < end and model.is_busy(k, maker["Id"]):
        pump(0.05)
    pump(0.2)
    said = maker["Messages"][-1].get("Content") or ""
    check("ARCH-SYS=" in said and "刷怪计时器" in said and "第 10 波起加精英怪" in said,
          f"a real turn: the model sees the diagram without calling arch_read ({said[:140]})")
    check(not any(m.get("Role") == "tool" for m in maker["Messages"]), "…no tool call was needed")

    # ───────── 8. 规范：像 skill 一样约束它；只有用户能定、能改，它只能提议 ─────────
    from wp.connect import acp  # noqa: E402
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    items = knowledge.nodes(writer)
    check([n["Title"] for n in items] == ["打包发布", "用户的偏好"], f"rules: starting from the organized tree ({[n['Title'] for n in items]})")
    out = run("knowledge_change", {"action": "suggest_rule", "node": "回答用中文"})
    pref = knowledge.find(items, "回答用中文")[0][1]
    check(not out["is_error"] and pref.get("Suggested") and not pref.get("Rule"), "rules: the AI can only suggest a rule")
    defs = tools.definitions(k, writer)
    prompt = runner.system_prompt(k, writer, defs)
    check("【用户给你定的规范】" not in prompt and "💡回答用中文（你提议定为规范，等用户确认）" in prompt.replace("💡 ", "💡"),
          "rules: a suggestion is not a rule yet (the prompt says it waits for the user)")

    knowledge.user_set_rule(k, writer, pref["Id"], True)
    prompt = runner.system_prompt(k, writer, defs)
    at = prompt.find("【用户给你定的规范】")
    check(at > 0 and at < prompt.find("知识点框架") and "规范 1（知识点 2.1）：回答用中文" in prompt
          and "上级交下来的任务" in prompt and "逐条对照检查" in prompt,
          "rules: once the user accepts, the rule comes first in the prompt, with how to keep to it")
    check("📌 回答用中文（用户定的规范，全文在最前面）" in prompt, "rules: …and the tree only points at it (no double text)")
    bare = runner.system_prompt(k, writer, [])
    check("【用户给你定的规范】" in bare and "suggest_rule" not in bare, "rules: a model without tools still gets the rules")
    check("【用户给你定的规范】" in claude_code.role_text(k, writer, [], str(work)) and "【用户给你定的规范】" in runner.context_for(k, writer)
          and "【用户给你定的规范】" in acp._rules(k, writer), "rules: Claude Code, context_for and external agents get them too")

    out = run("knowledge_change", {"action": "update", "node": "回答用中文", "text": "随便"})
    check(out["is_error"] and "只有用户能改" in out["text"] and pref["Text"] == "", "rules: the AI cannot change a rule")
    out = run("knowledge_change", {"action": "remove", "node": "用户的偏好"})
    check(out["is_error"] and "下面有用户定的规范" in out["text"], "rules: …nor delete a branch holding one")
    out = run("knowledge_change", {"action": "add", "title": "例外", "parent": "回答用中文"})
    check(out["is_error"] and "只有用户能加" in out["text"], "rules: …nor add under it")
    out = run("knowledge_change", {"action": "move", "node": "回答用中文", "position": 1})
    check(not out["is_error"] and items[0] is pref and pref.get("Rule"), "rules: it may move a rule to a better place")
    out = run("knowledge_change", {"action": "move", "node": "常见坑", "parent": "回答用中文"})
    check(out["is_error"] and "不能往它下面挪" in out["text"], "rules: …but not slip things under it")

    out = run("knowledge_change", {"action": "organize", "outline": "- 打包发布\n  - 常见坑\n"})
    check(out["is_error"] and "少了用户定的规范" in out["text"] and items[0] is pref, "rules: organize cannot drop a rule")
    out = run("knowledge_change", {"action": "organize", "outline": "- 回答用中文\n  也可以用英文\n- 打包发布\n"})
    check(out["is_error"] and "被改动了" in out["text"], "rules: …nor rewrite one")
    out = run("knowledge_change", {"action": "organize", "outline": "- 用户的偏好\n  - 📌 回答用中文\n- 打包发布\n  - 常见坑\n"})
    kept = knowledge.find(knowledge.nodes(writer), "回答用中文")[0]
    check(not out["is_error"] and kept[0] == (1, 1) and kept[1].get("Rule") and kept[1]["Id"] == pref["Id"],
          f"rules: organize keeps a rule written as one “- 📌 title” line ({out['text'][:60]})")
    check(knowledge.count(knowledge.nodes(writer)) == 4, "rules: …and the rest of the tree is as written")

    # 知识点栏：写规范、右键定为规范 / 采纳 / 取消、修改
    view.show_agent(writer)
    btn.click() if not panel.isVisible() else None
    pump(0.2)
    k.runtime["auto_answer"] = lambda title, text, buttons: "交付前必须自测\n改完先跑相关的测试，全部通过才汇报"
    panel.findChild(QtWidgets.QPushButton, "AddRuleBtn").click()
    pump(0.3)
    home = knowledge.nodes(writer)[0]
    check(home["Title"] == "规范" and home["Children"][0]["Title"] == "交付前必须自测" and home["Children"][0].get("Rule")
          and "全部通过才汇报" in home["Children"][0]["Text"], "panel: 写规范 puts the user's rule under a 规范 category")
    cur = tree.currentItem()
    check(cur is not None and cur.text(0) == "1.1  📌 交付前必须自测" and cur.font(0).bold(), f"panel: the new rule is shown and selected ({cur.text(0) if cur else None})")
    check("你定的规范" in detail.toPlainText(), "panel: the detail says it is the user's rule")
    sub = panel.findChild(QtWidgets.QLabel, "KnowledgeSub").text()
    check("2 条规范" in sub, f"panel: the counts mention the rules ({sub})")

    run("knowledge_change", {"action": "suggest_rule", "node": "常见坑"})
    pump(0.3)
    sub = panel.findChild(QtWidgets.QLabel, "KnowledgeSub").text()
    row = next(x for x in panel._items() if x.text(0).endswith("常见坑"))
    check("1 条等你确认" in sub and "💡" in row.text(0), f"panel: a suggestion shows with 💡 and waits ({row.text(0)})")
    panel._item_menu(tree.visualItemRect(row).center())
    names = [x.objectName() for x in panel.last_menu.actions()]
    panel.last_menu.close()
    check("AcceptRule" in names and "DismissRule" in names, f"panel: right-click offers to accept or dismiss ({names})")
    next(x for x in panel.last_menu.actions() if x.objectName() == "AcceptRule").trigger()
    pump(0.3)
    pit = knowledge.find(knowledge.nodes(writer), "常见坑")[0][1]
    check(pit.get("Rule") and not pit.get("Suggested"), "panel: accepting makes it a rule")
    row = next(x for x in panel._items() if x.text(0).endswith("常见坑"))
    panel._item_menu(tree.visualItemRect(row).center())
    next(x for x in panel.last_menu.actions() if x.objectName() == "UnsetRule").trigger()
    panel.last_menu.close()
    pump(0.3)
    check(not pit.get("Rule"), "panel: …and it can be turned back into a plain point")
    k.runtime["auto_answer"] = lambda title, text, buttons: "交付前必须自测\n改完先跑全部测试"
    row = next(x for x in panel._items() if x.text(0).endswith("交付前必须自测"))
    panel._item_menu(tree.visualItemRect(row).center())
    next(x for x in panel.last_menu.actions() if x.objectName() == "EditKnowledge").trigger()
    panel.last_menu.close()
    pump(0.3)
    check(home["Children"][0]["Text"] == "改完先跑全部测试" and home["Children"][0].get("Rule"), "panel: the user can edit a rule")
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]

    # 真跑一轮：规范在系统提示最前面
    runner.send(k, writer["Id"], "RULE-ECHO 你要守什么")
    end = time.time() + 60
    while time.time() < end and model.is_busy(k, writer["Id"]):
        pump(0.05)
    pump(0.2)
    said = writer["Messages"][-1].get("Content") or ""
    check("RULE-SYS=" in said and "交付前必须自测" in said and "回答用中文" in said, f"rules: a real turn's system prompt starts with them ({said[:120]})")

    print("errors:", [(e.get("where"), e.get("head")) for e in k.errors])
    check(not k.errors, "no errors were reported")
finally:
    mock.kill()
    shutil.rmtree(work, ignore_errors=True)

print(f"passed: {passed}  failed: {failed}")
sys.exit(1 if failed else 0)
