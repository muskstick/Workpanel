"""
下级主动向上级汇报（report_to_boss，2026-12-28 用户要的：他不常看面板，下级巡检发现问题要自己报上去，由上级处理）。

和“找上级商量”（ask_peer）不一样：
· 不等回复——下级交了就接着做自己的（巡检不会卡住）；
· 上级正忙就排队，等它这一轮做完马上交；排着的存在上级身上（PendingReports），工作台关了下次打开照样交，不会丢；
· 排着的几份一起交，上级一轮看完。

上级收到后在自己的会话里处理（按它自己的权限，该问用户的照样问），不用回复下级。
这一块的状态只有 k.runtime["report_wait"]（哪些上级已经在等它忙完，免得重复排定时器），代码重新载入不受影响。

同一个队列还用来交回“转到后台做完的事”（add_result，见 wp.agents.background）：每份多记 Kind = "result"、当时的任务（Task）、
要验收的那一项（Review，交给上级的那一轮时放进派活记录，它就能验收、打回）和跟在结果后面的说明（Footer）。这种不算进 20 份的上限。
"""
import importlib
import threading

from wp.core import model, store

KEY = "PendingReports"
MAX_PENDING = 20            # 一位上级最多积这么多份没看的；再多说明出了什么问题，先不收
MAX_TEXT = 6000             # 一份汇报最多这么多字
WAIT_MS = 3000              # 上级正忙：隔这么久再看一次

TAIL = ("（这是下级主动交上来的汇报，不是你派的活，也不用回复它。看完自己判断：要处理就派人复查或者自己动手；"
        "要用户拿主意的事，在你的回复里写清楚；没什么要做的就简单说一句“已知悉”。）")
RESULT_TAIL = ("（这是你之前交下去、后来转到后台做的事交回的结果。请接着把原来那件事收尾：该汇总的汇总，"
               "需要告诉用户的在你的回复里写清楚。）")


def pending(boss):
    return [r for r in (boss or {}).get(KEY) or [] if isinstance(r, dict)]


def add_result(k, sub, boss, task, text, review=None, footer=""):
    """（界面线程）转到后台的事做完了：把结果排到上级那里，马上试着交（上级正忙就等它忙完）。"""
    if model.find_agent(k, boss.get("Id")) is None:
        return
    rec = {"Kind": "result", "FromId": sub.get("Id"), "From": sub.get("Name", ""), "Task": _clip_task(task), "Text": text,
           "Time": model.now_text(), "Review": review, "Footer": footer or ""}
    boss[KEY] = pending(boss) + [rec]
    store.audit(k, sub, f"在后台做完了上级「{boss.get('Name', '')}」交下来的事：{_clip(text, 80)}", "交回上级")
    store.save(k)
    deliver(k, boss.get("Id"))


def _clip_task(task, n=1500):
    task = task or ""
    return task if len(task) <= n else task[:n] + "…"


def add(k, sub, boss, text):
    """（界面线程）把一份汇报排到上级那里，马上试着交。返回 (排在第几份, 上级正忙吗)。"""
    rec = {"FromId": sub.get("Id"), "From": sub.get("Name", ""), "Text": text, "Time": model.now_text()}
    boss[KEY] = pending(boss) + [rec]
    store.audit(k, sub, f"主动向上级「{boss.get('Name', '')}」汇报：{_clip(text, 80)}", "已交出")
    store.save(k)
    busy = model.is_busy(k, boss.get("Id"))
    deliver(k, boss.get("Id"))
    return len(boss.get(KEY) or []), busy


def deliver(k, boss_id):
    """（界面线程）上级闲着就把排着的汇报一起交给它（后台开一轮）；正忙就过一会儿再看。"""
    waiting = k.runtime.setdefault("report_wait", set())
    boss = model.find_agent(k, boss_id)
    if boss is None:
        waiting.discard(boss_id)
        return
    items = pending(boss)
    if not items:
        boss.pop(KEY, None)
        waiting.discard(boss_id)
        return
    if model.is_busy(k, boss_id):
        if boss_id not in waiting:
            waiting.add(boss_id)
            k.later(lambda: _again(k, boss_id), WAIT_MS)
        return
    waiting.discard(boss_id)
    boss.pop(KEY, None)
    store.save(k)
    runner = importlib.import_module("wp.agents.runner")
    names = []
    for r in items:
        if r.get("From") and r.get("From") not in names:
            names.append(r.get("From"))

    review = [r["Review"] for r in items if isinstance(r.get("Review"), dict)]

    def work():
        try:
            if review:
                runner.run_and_wait(k, boss_id, compose(items), from_name="、".join(names), peer=True, review_items=review)
            else:
                runner.run_and_wait(k, boss_id, compose(items), from_name="、".join(names), peer=True)
        except RuntimeError:
            # 刚好被别人抢先开了一轮：放回去，等它忙完再交
            k.later(lambda: _put_back(k, boss_id, items))
        except Exception:
            pass            # 出错或被停止的原因已经写进上级的会话里了；汇报本身也在那句话里
    threading.Thread(target=work, name="wp-report-" + boss.get("Name", ""), daemon=True).start()


def _again(k, boss_id):
    k.runtime.setdefault("report_wait", set()).discard(boss_id)
    importlib.import_module("wp.agents.reports").deliver(k, boss_id)     # 代码改过就用新的


def _put_back(k, boss_id, items):
    boss = model.find_agent(k, boss_id)
    if boss is None:
        return
    boss[KEY] = items + pending(boss)
    store.save(k)
    deliver(k, boss_id)


def compose(items) -> str:
    results = [r for r in items if r.get("Kind") == "result"]
    if results:
        parts = []
        for r in results:
            parts.append(f"【你交给「{r.get('From', '')}」的事，它在后台做完了】\n你当时交给它的任务：\n{r.get('Task', '')}\n\n"
                         f"它交回的结果：\n{r.get('Text', '')}{r.get('Footer') or ''}")
        rest = [r for r in items if r.get("Kind") != "result"]
        text = "\n\n".join(parts) + "\n\n" + RESULT_TAIL
        return text + ("\n\n" + compose(rest) if rest else "")
    if len(items) == 1:
        r = items[0]
        return f"【下级「{r.get('From', '')}」主动汇报】\n{r.get('Text', '')}\n\n{TAIL}"
    parts = [f"【下级主动汇报，共 {len(items)} 份】"]
    for r in items:
        when = model.parse_time(r.get("Time"))
        parts.append(f"—— 「{r.get('From', '')}」" + (f"（{when:%m-%d %H:%M}）" if when else "") + f"：\n{r.get('Text', '')}")
    return "\n\n".join(parts) + "\n\n" + TAIL


def start(k):
    """刚打开工作台：上次没交出去的汇报，等界面起来一会儿再交（别和“接着做”的提问挤在一起）。"""
    k.later(lambda: _deliver_all(k), 4000)


def _deliver_all(k):
    mod = importlib.import_module("wp.agents.reports")
    for a in list(model.cfg(k).get("Agents") or []):
        if pending(a):
            mod.deliver(k, a.get("Id"))


def _clip(s, n):
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + "…"
