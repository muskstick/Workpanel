"""
上级等下级时也能接新活（2026-12-28 用户要的：上级正在等服务器 1 的助手干活，他临时让上级去服务器 2 做别的，不用等服务器 1 做完）。

派活（delegate_task）、打回（send_back）交下去以后，上级停在这一步等下级交回。等的时候：
· 用户在上级那里说了话（插话）：不再等——下级转到后台接着做，上级这一步马上返回（告诉它下级还在做、做完会自动交回），
  接着就看到用户的话，可以马上去做新的事（比如把服务器 2 的活交给另一位下级）；
· 下级在后台做完（或出错、被停下）：结果排到上级那里（和下级主动汇报同一个队列，见 wp.agents.reports：上级闲着马上开一轮，
  正忙就等它忙完），上级在新的一轮里接着把原来那件事收尾；要验收的照样能验收、打回。
只有上级在做最外层的那一轮（用户或定时任务直接交代的）时才这样；它在做它的上级交下来的事时照旧等着（不然结果交不回上上级）。
“打断并发送”、“停止”照旧：还没转到后台的下级跟着停。转到后台以后就和上级这一轮无关了：点上级的“停止”停不到它，
要停就到那位下级自己的会话里点“停止”（只停它和它交下去的）。工作台关掉时后台的也停下，下次打开不会接着做。

正在后台做的记在 k.runtime["background"]（下级编号 → {"Boss", "Task", "Since"}），变了发 background-changed（聊天方框写出来）。
"""
import importlib
import sys
import threading

from wp.agents import run_context
from wp.core import model

DETACHED = object()             # run() 的返回值：上级不等了，下级在后台接着做
POLL = 0.2

MOVED_TEXT = ("「{name}」还在做这件事，已经转到后台：你不用等它。它做完后，结果会自动交给你（你那时要是正忙，就等你忙完再交）。"
              "用户刚才在你等的时候说了新的话，就在后面：先处理用户的话。")


def jobs(k) -> dict:
    return k.runtime.setdefault("background", {})


def of_boss(k, boss_id):
    """这位上级转到后台、还没交回的下级（主体）。"""
    out = []
    for sub_id, info in list(jobs(k).items()):
        if info.get("Boss") == boss_id:
            sub = model.find_agent(k, sub_id)
            if sub is not None:
                out.append(sub)
    return out


def boss_of(k, sub_id):
    """这位下级在后台做的是谁交下来的事；不在后台就是 None。"""
    info = jobs(k).get(sub_id)
    return model.find_agent(k, info.get("Boss")) if info else None


def movable(ctx) -> bool:
    """可以转到后台：上级在做最外层的那一轮，而且是工作台自己的 RunContext（开关能接上、也能断开）。"""
    return (getattr(ctx, "depth", 1) == 0 and getattr(ctx, "live", None) is not None
            and hasattr(ctx.live, "listeners") and run_context.Bridge.possible(ctx))     # 改代码前就开始的那一轮没有 listeners


def run(k, boss, sub, text, ctx, on_result, **kw):
    """
    让下级做这件事、等它交回。返回它的回复；用户在上级那里说话了就返回 DETACHED（下级在后台接着做，做完调 on_result(回复, 出的错)，
    在后台的线程里调）。出错、被停止照旧抛出来（和 runner.run_and_wait 一样）。kw 原样交给 run_and_wait。
    """
    runner = importlib.import_module("wp.agents.runner")
    if not movable(ctx):
        return runner.run_and_wait(k, sub["Id"], text, ctx=ctx, **kw)
    bridge = run_context.Bridge(k, ctx)
    live = ctx.live
    box = {}
    done = threading.Event()
    wake = threading.Event()
    lock = threading.Lock()
    moved = {"yes": False}

    def move():
        """不等了：接头断开，下级接着在后台做（用户插话的那一刻就断开，免得外部智能体先停下这一步、连带下级）。"""
        with lock:
            if done.is_set() or moved["yes"] or ctx.cancel.is_set():
                return
            moved["yes"] = True
            bridge.detach()
        wake.set()

    def heard(note):
        if not note.get("interrupt"):           # “打断并发送”照旧：这一步连同下级一起停下
            move()

    def work():
        try:
            box["reply"] = runner.run_and_wait(k, sub["Id"], text, ctx=bridge.ctx, **kw)
        except BaseException as e:      # noqa: BLE001 —— 交回给等着的那个线程（或者后台交给上级）
            box["error"] = e
        with lock:
            gone = moved["yes"]
            done.set()
        wake.set()
        bridge.detach()                 # 做完了：挂在上级身上的接头收掉
        if gone:
            _finished(k, boss, sub, box, on_result)

    live.listeners.append(heard)
    try:
        threading.Thread(target=work, name="wp-delegate-" + sub.get("Name", ""), daemon=True).start()
        with live.lock:
            early = any(not n.get("interrupt") for n in live.inbox)
        if early:
            move()                      # 交下去之前用户就说了话、还没交给它：交下去以后马上转到后台，好让它先看用户的话
        while True:
            wake.wait(POLL)
            wake.clear()
            with lock:
                if moved["yes"]:
                    break
                if done.is_set():
                    if "error" in box:
                        raise box["error"]
                    return box.get("reply")
    finally:
        try:
            live.listeners.remove(heard)
        except ValueError:
            pass
    _started(k, boss, sub, text)
    return DETACHED


def _started(k, boss, sub, text):
    jobs(k)[sub["Id"]] = {"Boss": boss["Id"], "Task": text, "Since": model.now_text()}
    runner = importlib.import_module("wp.agents.runner")
    runner.note(k, sub, f"（上级「{boss.get('Name', '')}」先去处理用户新说的话了：这件事转到后台接着做，做完结果会自动交给它。"
                        "要停只停这件事，就在这里点「停止」。）")
    k.bus.emit("background-changed", boss["Id"], sub["Id"])


def _finished(k, boss, sub, box, on_result):
    jobs(k).pop(sub["Id"], None)
    k.bus.emit("background-changed", boss["Id"], sub["Id"])
    if k.runtime.get("closing"):
        return                          # 工作台正在关：不再交
    try:
        on_result(box.get("reply"), box.get("error"))
    except Exception:
        k.report(sys.exc_info(), f"把「{sub.get('Name', '')}」在后台做完的结果交给上级")


def outcome_text(reply, error):
    """后台做完交回给上级的那段话：做完了是它的回复；出错、被停下照实说。"""
    if error is None:
        return reply if (reply or "").strip() else "（对方没有给出文字结果）"
    if run_context.is_stop(error):
        why = str(error) or "已停止"
        return f"（这件事没做完就停下了：{why}。需要的话再交给它一次。）"
    return f"（没能完成：{error}）"
