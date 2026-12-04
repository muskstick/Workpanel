"""
让定时任务到点执行（和 C# 版 Scheduler.cs 一样）。工作台开着时每 15 秒看一眼有没有到点的任务；
到点了就把任务交给它指定的主体，和用户在聊天框里发给它一样——权限、确认框、备份、记录全都照旧。

一次只执行一个任务（免得几个确认框叠在一起弹）；那个主体正忙就等它忙完。
工作台关着时到点的任务，下次打开时补跑一次（不管错过了几次，都只补一次）。

start(k) / stop(k) 由 wp/app.py 在开、关工作台时调用。时钟（QTimer）放在 k.runtime["scheduler"]，
每次响都重新找一遍这个模块（importlib），所以代码改了马上用新的。任务跑完会发 "schedules-changed"。
"""
import datetime
import importlib
import sys
import threading

from wp.agents import schedule
from wp.core import model, store

INTERVAL_MS = 15000


def _state(k):
    st = k.runtime.get("scheduler")
    if st is None:
        st = k.runtime.setdefault("scheduler", {"timer": None, "running": None})
    return st


def _tick_current(k):
    try:
        importlib.import_module("wp.agents.scheduler").tick(k)
    except Exception:
        k.report(sys.exc_info(), "定时任务")


def _shutdown_runner(k):
    try:
        importlib.import_module("wp.agents.runner").shutdown(k)
    except Exception:
        pass


def start(k):
    st = _state(k)
    if st["timer"] is not None:
        return
    from PySide6 import QtCore
    timer = QtCore.QTimer()
    timer.setInterval(INTERVAL_MS)
    timer.timeout.connect(lambda: _tick_current(k))
    timer.start()
    st["timer"] = timer
    # 刚打开时先等几秒，让窗口先显示出来再补跑错过的任务
    QtCore.QTimer.singleShot(3000, lambda: _tick_current(k))
    # 工作台关的时候：还没交给 AI 的插话标成没送到，正在进行的停下（只登记一次）
    if not k.runtime.get("runner_exit_hooked"):
        k.runtime["runner_exit_hooked"] = True
        k.runtime.setdefault("on_exit", []).append(lambda: _shutdown_runner(k))


def stop(k):
    st = _state(k)
    timer = st.get("timer")
    if timer is not None:
        timer.stop()
    st["timer"] = None


def running(k):
    """正在执行的那个任务（界面上用来显示“正在执行…”、禁用“立即运行”）；没有就是 None。"""
    return model.find_schedule(k, _state(k).get("running"))


def _changed(k):
    k.bus.emit("schedules-changed")


def due_tasks(k, now=None):
    """到点了的任务，按原定时刻先后：[(原定时刻, 任务)]。"""
    now = now or datetime.datetime.now()
    found = []
    for task in model.cfg(k).get("Schedules", []):
        n = schedule.next_run(task)
        if n is not None and n <= now:
            found.append((n, task))
    found.sort(key=lambda x: x[0])
    return found


def tick(k):
    """看一眼有没有到点的任务（界面线程上调用）。一次只执行一个。"""
    st = _state(k)
    if st.get("running"):
        return
    now = datetime.datetime.now()
    for due, task in due_tasks(k, now):
        agent = model.find_agent(k, task.get("AgentId"))
        if agent is None:
            task["Enabled"] = False
            task["LastRun"] = model.to_text(now)
            task["LastResult"] = "没有执行：要交给的主体已经被删除了，这个任务已关闭"
            store.save(k)
            _changed(k)
            continue
        if model.is_busy(k, agent["Id"]):
            # 下一次再看；一直忙着就一直等，不跳过
            if not (task.get("LastResult") or "").startswith("等「"):
                task["LastResult"] = f"等「{agent.get('Name', '')}」忙完再执行"
                _changed(k)
            continue
        _start(k, task, due)        # 告诉它原定的时刻，晚了的话会说明是补跑
        return                      # 一次只执行一个


def run_now(k, task):
    """用户点“立即运行”：不改它原来的时间安排。开始了返回 True。"""
    if _state(k).get("running"):
        return False
    agent = model.find_agent(k, task.get("AgentId"))
    if agent is None or model.is_busy(k, agent["Id"]):
        return False
    _start(k, task, None)
    return True


def _clip(s, n):
    s = (s or "").replace("\r", "").replace("\n", " ").strip()
    return s[:n] + "…" if len(s) > n else s


def _start(k, task, due):
    """due：这一次本来该在什么时候执行；None = 用户点的“立即运行”。"""
    agent = model.find_agent(k, task.get("AgentId"))
    if agent is None:
        return
    st = _state(k)
    st["running"] = task.get("Id")
    now = datetime.datetime.now()
    if due is not None:
        # 下一次从这里往后算。“每隔”的任务按原定时刻接着排；落后超过一个间隔（比如工作台关了很久）就从现在重新排，免得连着补跑好几次
        nxt = schedule.next_run(task) or now
        keep = task.get("Repeat") == "interval" and now - nxt < datetime.timedelta(minutes=schedule.every_minutes(task))
        task["Since"] = model.to_text(nxt if keep else now)
        if task.get("Repeat") == "once":
            task["Enabled"] = False
    task["LastRun"] = model.to_text(now)
    task["LastResult"] = "正在执行…"
    store.save(k)
    _changed(k)

    late = (f"（原定 {schedule.when(due)}，工作台当时没开着，现在补上）"
            if due is not None and now - due > datetime.timedelta(minutes=2) else "")
    head = "（用户点了立即运行）" if due is None else "到点了" + late
    text = f"【定时任务「{task.get('Name', '')}」{head}。这是事先安排好、经用户同意的任务，不是用户此刻在说话】\n{task.get('Prompt', '')}"

    def work():
        from wp.agents import runner
        try:
            reply = runner.run_and_wait(k, agent["Id"], text)
            result = "完成" + ("：" + _clip(reply, 120) if (reply or "").strip() else "")
        except Exception as e:
            result = "被停止了" if getattr(e, "stopped", False) else "出错了：" + _clip(str(e), 160)

        def finish():
            task["LastResult"] = result
            st["running"] = None
            store.save(k)
            _changed(k)
        k.ui(finish)
    threading.Thread(target=work, name="wp-schedule", daemon=True).start()
