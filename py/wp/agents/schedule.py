"""
定时任务的时间计算（和 C# 版 Core/Schedule.cs 一样），以及“15:30、明天 9:00、11-27 14:00”这类时间的读法（同 C# StickyView.ParseTime）。

一个定时任务是 dict（字段同 C# ScheduledTask，见 model.new_schedule）：
Repeat："once" 只一次（At 是那个时刻）；"daily" 每天（At 只看几点几分）；"weekly" 每周的 Days 这几天（0 = 星期日 … 6 = 星期六）；
"interval" 每隔 EveryMinutes 分钟。Since：从这个时刻之后开始算下一次（新建、修改、打开、刚执行过时都会更新），所以改时间不会让它马上补跑。
"""
import datetime
import re

from wp.core import model

DAY_NAMES = ("日", "一", "二", "三", "四", "五", "六")


def _today():
    return datetime.date.today()


def at(task):
    t = model.parse_time(task.get("At"))
    return t if t is not None else datetime.datetime.combine(_today(), datetime.time(9, 0))


def since(task):
    t = model.parse_time(task.get("Since"))
    return t if t is not None else datetime.datetime.now()


def every_minutes(task):
    try:
        return max(5, int(task.get("EveryMinutes") or 60))
    except (TypeError, ValueError):
        return 60


def days(task):
    result = []
    for d in task.get("Days") or []:
        try:
            d = int(d)
        except (TypeError, ValueError):
            continue
        if 0 <= d <= 6 and d not in result:
            result.append(d)
    return result


def _weekday(dt):
    """和 C# 的 DayOfWeek 一样：0 = 星期日，1 = 星期一 …… 6 = 星期六。"""
    return (dt.weekday() + 1) % 7


def when(t):
    """“今天 09:00”“明天 14:30”“11-28 09:00”这样的说法。"""
    diff = (t.date() - _today()).days
    day = {0: "今天", 1: "明天", 2: "后天", -1: "昨天"}.get(diff)
    if day is None:
        day = f"{t.month}-{t.day}" if t.year == _today().year else f"{t.year}-{t.month}-{t.day}"
    return f"{day} {t:%H:%M}"


def describe(task):
    a = at(task)
    repeat = task.get("Repeat") or "daily"
    if repeat == "once":
        return f"只一次，{a.year}-{a.month}-{a.day} {a:%H:%M}"
    if repeat == "weekly":
        names = "、".join(DAY_NAMES[d] for d in sorted(days(task), key=lambda d: 7 if d == 0 else d))
        return f"每周{names} {a:%H:%M}"
    if repeat == "interval":
        m = every_minutes(task)
        return f"每隔 {m // 60} 小时" if m % 60 == 0 else f"每隔 {m} 分钟"
    return f"每天 {a:%H:%M}"


def next_after(task, after):
    """在 after 之后的下一次；不会再有了返回 None。"""
    a = at(task)
    clock = datetime.timedelta(hours=a.hour, minutes=a.minute, seconds=a.second, microseconds=a.microsecond)
    repeat = task.get("Repeat") or "daily"
    if repeat == "once":
        return a if a > after else None         # 执行时 Since 会挪到执行的时刻，所以执行过就不会再来
    if repeat == "interval":
        return after + datetime.timedelta(minutes=every_minutes(task))
    midnight = datetime.datetime.combine(after.date(), datetime.time())
    if repeat == "weekly":
        wanted = set(days(task))
        if not wanted:
            return None
        for i in range(8):
            candidate = midnight + datetime.timedelta(days=i) + clock
            if candidate > after and _weekday(candidate) in wanted:
                return candidate
        return None
    today = midnight + clock
    return today if today > after else today + datetime.timedelta(days=1)


def next_run(task):
    """下一次什么时候执行；不会再执行了（关掉了、只一次的已经执行过）时为 None。"""
    return next_after(task, since(task)) if task.get("Enabled", True) else None


def next_text(task):
    n = next_run(task)
    if n is not None:
        return "下次：" + when(n)
    return "不会再执行" if task.get("Enabled", True) else "已关闭"


def last_text(task):
    last = model.parse_time(task.get("LastRun"))
    result = task.get("LastResult") or ""
    return f"上次 {when(last)}：{result}" if last else result


def summary(k, task):
    agent = model.find_agent(k, task.get("AgentId"))
    return f"{describe(task)} · 交给「{agent.get('Name', '') if agent else '（主体已删除）'}」"


# ───────────────────────── 读用户（或 AI）写的时间 ─────────────────────────

def parse_time(text):
    """“15:30”“明天 9:00”“11-27 14:00”“2026-11-27 14:00”“11月27日 14:00”…… 读不懂返回 None。"""
    t = (text or "").strip().replace("：", ":").replace("点", ":").replace("分", "")
    if t.endswith(":"):
        t += "00"
    day = _today()
    has_day = False
    for word, offset in (("今天", 0), ("明天", 1), ("后天", 2)):
        if t.startswith(word):
            day = day + datetime.timedelta(days=offset)
            t = t[len(word):].strip()
            has_day = True
            break
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if h < 24 and mi < 60:
            return datetime.datetime.combine(day, datetime.time(h, mi))
    if has_day:
        return None
    patterns = (
        (r"(\d{4})([-/])(\d{1,2})\2(\d{1,2})\s+(\d{1,2}):(\d{2})", (1, 3, 4, 5, 6)),
        (r"(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2}):(\d{2})", (1, 2, 3, 4, 5)),
        (r"(\d{1,2})([-/.])(\d{1,2})\s+(\d{1,2}):(\d{2})", (None, 1, 3, 4, 5)),
        (r"(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2}):(\d{2})", (None, 1, 2, 3, 4)),
    )
    for pattern, groups in patterns:
        m = re.fullmatch(pattern, t)
        if not m:
            continue
        y = int(m.group(groups[0])) if groups[0] else _today().year
        try:
            return datetime.datetime(y, int(m.group(groups[1])), int(m.group(groups[2])),
                                     int(m.group(groups[3])), int(m.group(groups[4])))
        except ValueError:
            return None
    return None
