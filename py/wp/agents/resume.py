"""
工作台关掉（或者意外退出）时还没做完的任务，下次打开时可以接着做（2026-12-08 用户要的）。

- 每一轮最外层的任务（用户发的话、定时任务、工作流）开始时，在那个主体上记一条 Unfinished，马上存盘：
  {"Task": 原来的任务, "From": 谁交代的, "Since": 开始的时间, "Mark": 那句话在会话里的位置}。
  正常结束（做完、出错、用户点了停止）就清掉；工作台关闭时被打断的（k.runtime["closing"]）留着——
  意外退出（死机、断电、被强行结束）根本走不到结束那一步，记录本来就留着。交给下级的那部分不单独记（上级接着做时会重新安排）。
- 下次打开（wp.app.started → offer）：列出这些任务，问用户要不要接着做。
  接着做 = 给它发一句话（continue_text）：原来的任务；直接接入的 AI 还附上工作台记下的、上一轮已经做过的操作
  （Claude Code、Codex、外部智能体自己记得上一轮做了什么）；提醒它先查清楚做到哪一步，删除这类做过就不能撤销的不要重复做。
  它这会儿正忙（比如开机补跑的定时任务）就等它做完再发。不用了 = 清掉记录。
- 关窗口时有 AI 在干活：先问用户（wp.app.may_close → ask_close）。
"""
import importlib

from wp.core import model, store

KEY = "Unfinished"
MAX_OPS = 30            # 附上的“已经做过的操作”最多这么多条（最近的）
WAIT_MS = 2000          # 它正忙时，隔这么久看一次


START = "【工作台重新打开了】"


def mark(k, agent, text, from_label=""):
    """最外层的一轮开始了：记下来并马上存盘（意外退出也找得回来）。接着做的那一轮记的还是最初的任务。"""
    msgs = agent.get("Messages") or []
    first = k.runtime.setdefault("resume_tasks", {}).pop(agent.get("Id"), None)
    if first is not None and (text or "").startswith(START):
        text, from_label = first.get("Task") or text, first.get("From") or from_label
    agent[KEY] = {"Task": text, "From": from_label or "", "Since": model.now_text(), "Mark": len(msgs) - 1}
    store.save(k)


def clear(k, agent):
    """这一轮正常结束了（做完、出错、用户点了停止）。"""
    if agent.pop(KEY, None) is not None:
        store.save(k)


def pending(k):
    """[(主体, 记录)]：上次没做完的。"""
    return [(a, a[KEY]) for a in model.cfg(k).get("Agents", []) if isinstance(a.get(KEY), dict)]


def done_ops(agent, rec, limit=MAX_OPS):
    """上一轮已经做过的操作：会话里那句话后面的“它做了什么”（最近的 limit 条）。"""
    msgs = agent.get("Messages") or []
    start = rec.get("Mark")
    start = start + 1 if isinstance(start, int) and 0 <= start < len(msgs) else len(msgs)
    ops = [(m.get("Content") or "").strip() for m in msgs[start:] if m.get("Role") == "tool"]
    return [x for x in ops if x][-limit:]


def continue_text(k, agent, rec):
    ai = model.find_ai(k, agent.get("AiId"))
    remembers = ai is not None and model.is_external(ai)        # Claude Code、Codex、外部智能体自己记得做过什么
    task = (rec.get("Task") or "").strip()
    who = f"（「{rec['From']}」交给你的）" if rec.get("From") else ""
    parts = [START + "上次工作台关闭（或者意外退出）时，你这一轮的任务还没做完，被打断了。",
             f"原来的任务{who}：\n{task}"]
    ops = done_ops(agent, rec)
    if ops and not remembers:
        parts.append("工作台记下的、你上一轮已经做过的操作：\n" + "\n".join("· " + x for x in ops))
    parts.append("请先查清楚已经做到哪一步——特别是删除、修改这类做过就不能撤销的操作，已经做过的不要重复做——"
                 "然后接着把剩下的做完。做完照常汇报。")
    return "\n\n".join(parts)


def _brief(text, n=40):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n] + "……"


def resume(k, agent):
    """让它接着做。它正忙就等它做完再发。返回 True = 已经交给它（或者排上了）。"""
    rec = agent.get(KEY)
    if not isinstance(rec, dict):
        return False
    runner = importlib.import_module("wp.agents.runner")
    if model.is_busy(k, agent.get("Id")):
        k.later(lambda: resume(k, agent) if model.find_agent(k, agent.get("Id")) is agent else None, WAIT_MS)
        return True
    text = continue_text(k, agent, rec)
    agent.pop(KEY, None)                # 接着做的这一轮开始时会重新记（记的还是最初的任务）
    k.runtime.setdefault("resume_tasks", {})[agent["Id"]] = rec
    runner.send(k, agent["Id"], text)
    return True


def offer(k):
    """刚打开工作台：有上次没做完的，问用户要不要接着做。"""
    items = pending(k)
    if not items:
        return None
    dialogs = importlib.import_module("wp.ui.dialogs")
    lines = []
    for a, rec in items:
        when = model.parse_time(rec.get("Since"))
        lines.append(f"· 「{a.get('Name')}」：{_brief(rec.get('Task'))}" + (f"（{when:%m-%d %H:%M} 开始）" if when else ""))
    answer = dialogs.ask(k, "接着做上次没做完的任务？",
                         "上次关闭工作台（或者意外退出）时，这些任务还没做完：\n\n" + "\n".join(lines) +
                         "\n\n要让它们接着做吗？它们会先查清楚已经做到哪一步，做过就不能撤销的操作（比如删除）不会重复做；"
                         "需要你确认的操作，照样会先问你。", ("接着做", "不用了"), default="接着做")
    if answer == "接着做":
        for a, _rec in items:
            resume(k, a)
    elif answer == "不用了":
        for a, _rec in items:
            a.pop(KEY, None)
        store.save(k)
    return answer


def ask_close(k):
    """关窗口时：有 AI 在干活就先问。返回 True = 可以关。"""
    busy = [a.get("Name") for a in model.cfg(k).get("Agents", []) if model.is_busy(k, a.get("Id"))]
    if not busy:
        return True
    dialogs = importlib.import_module("wp.ui.dialogs")
    names = "、".join(f"「{n}」" for n in busy[:6]) + (f" 等 {len(busy)} 个" if len(busy) > 6 else "")
    answer = dialogs.ask(k, "关闭工作台",
                         f"{names}正在干活，现在关掉会打断它们。\n\n关掉的话，下次打开工作台时会问你要不要让它们接着做。",
                         ("关掉", "不关了"), default="不关了")
    return answer == "关掉"
