"""
一次“用户发话 → AI 干完”的过程中共享的状态（和 C# 版 RunContext.cs、AgentRunner.cs 里的 LiveRun 一样）。

- Cancel：取消开关。就是 threading.Event，外加两样：可以挂在上一级的开关下面（上一级关了它也跟着关），
  关的时候通知登记过的函数（on_cancel，比如断开正在读的网络连接）。
- RunContext：cancel（这一步 / 这一轮的开关）、root（用户点“停止”时关的那一个：整轮，连同交给下级的部分）、
  depth（交到第几层了）、job（这件事里上级派给下级的活，见 TeamJob）、grants（确认框里点的“本轮都允许”）、
  child()（交给下级时）、step()（同一轮里的一步：用户“打断”只停这一步），以及用户插的话：
  take_steering()（取走，每项 {"text", "interrupt"}）、steering_interrupts()、steering_lost(items, why)、steering_back(items)、
  steering_arrived（来了新插话时设上的 threading.Event）。外部智能体（Claude Code、ACP）那一块按这些名字使用它。
- LiveRun：正在进行的一轮里，用户插的话（插话 / 打断并发送）先放在这里，由各自的做法在合适的时候交给 AI。
- TeamJob：上级派给直接下级的活：汇报了没有、验收了没有、打回了几次。
- Bridge：派活时下级那一轮和上级这一步之间的接头，可以断开（上级不等了、下级转到后台，见 wp.agents.background）；
  top_root(开关)：往上找到真正的整轮（接头还接着时算上级的）。

这些对象只在运行时存在（挂在 k.runtime 里的正在运行的任务上），不存盘。
"""
import threading

from wp.core import model


class Stopped(Exception):
    """这一轮被停止了（用户点了停止、上级被打断、打回到了上限……）。用 getattr(e, "stopped", False) 判断。"""
    stopped = True


def is_stop(exc):
    return bool(getattr(exc, "stopped", False))


# ───────────────────────── 取消开关 ─────────────────────────

class Cancel(threading.Event):
    """取消开关：threading.Event + 挂在上一级下面 + 关的时候通知登记过的函数。"""

    def __init__(self, parent=None):
        super().__init__()
        self._wp_lock = threading.Lock()
        self._wp_callbacks = []
        self._wp_parent = parent
        self._wp_link = None
        if parent is not None:
            if hasattr(parent, "on_cancel"):
                self._wp_link = parent.on_cancel(self.set)
            else:
                # 别人给的普通 threading.Event：开一个小线程盯着它
                def watch():
                    while not self.wait(0.25):
                        if parent.is_set():
                            self.set()
                            return
                threading.Thread(target=watch, name="wp-cancel-link", daemon=True).start()

    def on_cancel(self, fn):
        """关的时候调用 fn（已经关了就马上调用）。返回 fn，可以用 off(fn) 取消登记。"""
        with self._wp_lock:
            if not self.is_set():
                self._wp_callbacks.append(fn)
                return fn
        try:
            fn()
        except Exception:
            pass
        return fn

    def off(self, fn):
        with self._wp_lock:
            try:
                self._wp_callbacks.remove(fn)
            except ValueError:
                pass

    def set(self):
        with self._wp_lock:
            if self.is_set():
                return
            super().set()
            callbacks, self._wp_callbacks = self._wp_callbacks, []
        for fn in callbacks:
            try:
                fn()
            except Exception:
                pass

    def unlink(self):
        """不再挂在上一级下面（这一步用完了）。"""
        parent, link = self._wp_parent, self._wp_link
        self._wp_parent = self._wp_link = None
        if parent is not None and link is not None and hasattr(parent, "off"):
            parent.off(link)


def top_root(cancel):
    """往上找到真正的“整轮”：派活时下级那一轮的 root 还接在上级那一轮上时（见 Bridge），算上级的。"""
    for _ in range(20):
        up = getattr(cancel, "wp_up", None)
        if up is None:
            break
        cancel = up
    return cancel


class Bridge:
    """
    上级派活（打回）时，下级那一轮和上级这一步之间的“接头”（见 wp.agents.background）。
    接着的时候和以前一模一样：上级这一步被打断、上级整轮停下，下级跟着停；在下级那里点“停止”，停的是上级的整轮。
    断开（detach，上级不等了、下级转到后台）以后：下级接着做，只听它自己的“停止”；上级这一轮结束也不影响它。
    下级那一轮用 self.ctx 当上一级（它的 child() 和以前交下去的一样：同一件事，层数加一）。
    """

    def __init__(self, k, ctx):
        self.root = Cancel()                    # 下级这件事自己的“停止”
        self.cancel = Cancel(self.root)         # 下级这一轮的开关（停止了它跟着关）
        self.root.wp_up = ctx.root              # 接着的时候，往上算是上级那一整轮（top_root、stops_boss 用）
        self._links = []
        step, whole = ctx.cancel, ctx.root

        def cut():                              # 上级这一步被打断（或者那边等超时了）：照样把原因带下去
            why = getattr(step, "why", None)
            if why:
                self.cancel.why = why
            self.cancel.set()
        self._link(step, cut)
        if whole is not step:
            self._link(whole, self.root.set)
        self._link(self.root, whole.set)
        self.ctx = RunContext(k, cancel=self.cancel, root=self.root, depth=ctx.depth, job=ctx.job)
        self.attached = True

    @staticmethod
    def possible(ctx):
        return all(hasattr(getattr(ctx, name, None), "on_cancel") for name in ("cancel", "root")) and hasattr(ctx, "job")

    def _link(self, src, fn):
        self._links.append((src, src.on_cancel(fn)))

    def detach(self):
        """断开：下级转到后台（或者下级已经做完了，把挂在上级身上的接头收掉）。"""
        self.attached = False
        self.root.wp_up = None
        links, self._links = self._links, []
        for src, fn in links:
            src.off(fn)


# ───────────────────────── 上级派给下级的活 ─────────────────────────

class TeamJob:
    """
    一件事（用户交代下来的那一轮）里，各位上级派给直接下级的活：汇报了没有、验收了没有、打回了几次。
    只在内存里，这一轮结束就没了；用户回复让它接着做，就是新的一件事，次数重新算。
    每一项是 dict：{"boss": 上级编号, "sub": 下级编号, "task": 任务, "send_backs": 打回次数, "awaiting": 汇报了还没验收}。
    """

    def __init__(self, k, root):
        self.k = k
        self.root = root
        self.items = []
        self.lock = threading.Lock()
        self.halt_reason = None
        # 这件事要不要上级验收：开始时的设置为准（工具清单在开始时就定了），中途用户关掉了也就不再要求。
        self._review = bool(model.cfg(k).get("RequireReview"))

    @property
    def review(self):
        return self._review and bool(model.cfg(self.k).get("RequireReview"))

    def last(self, boss_id, sub_id):
        with self.lock:
            for item in reversed(self.items):
                if item["boss"] == boss_id and item["sub"] == sub_id:
                    return item
        return None

    def add(self, boss_id, sub_id, task):
        item = {"boss": boss_id, "sub": sub_id, "task": task or "", "send_backs": 0, "awaiting": True}
        with self.lock:
            self.items.append(item)
        return item

    def unreviewed(self, boss):
        """boss 还没验收的汇报（下级已经删掉了、或者用户把它改到别人手下了的不算）。"""
        if not self.review:
            return []
        boss_id = boss.get("Id")
        with self.lock:
            items = [x for x in self.items if x["boss"] == boss_id and x["awaiting"]]
        result = []
        for x in items:
            sub = model.find_agent(self.k, x["sub"])
            if sub is not None and sub.get("ParentId") == boss_id:
                result.append(x)
        return result

    def halt(self, reason):
        """打回到了上限：整件事停下来交给用户。各层停下来时都照这句话说明。"""
        if self.halt_reason is not None:
            return
        self.halt_reason = reason
        # 不在这里直接取消：取消时挂着的东西会跟着同步执行。等这次调用返回再做
        root = self.root
        if root is not None:
            threading.Thread(target=root.set, name="wp-halt", daemon=True).start()


# ───────────────────────── 用户插的话 ─────────────────────────

def wrap(texts, stopped=False, interrupt=False):
    """交给模型的那段话：说清楚这是用户在它干活时插的话。stopped：它手头的事已经停下了。"""
    head = ("【用户打断了你正在做的事，插话如下。请先按这段话调整，再决定接下来做什么】\n" if stopped or interrupt
            else "【用户在你工作时插话，内容如下。请按这段话调整接下来要做的事】\n")
    return head + "\n\n".join(texts)


class LiveRun:
    """
    正在进行的一轮。用户在它干活时插的话先放在这里：直接接入的模型在下一步开始前交给它；
    Claude Code 交给它自己；外部智能体没法边做边听，先停下这一步再交。
    每句插话是 dict：{"text", "interrupt", "line"(界面上跟在后面的那行小字), "bubble"(这句话自己的气泡), "settled"}。
    还在排队、没交给它的插话可以撤回（withdraw）：从队里拿掉，它就永远看不到这句话。
    """
    WITHDRAW_HINT = "　·　交给它之前，右键这句话可以撤回"

    def __init__(self, k, agent, ctx):
        self.k = k
        self.agent = agent
        self.ctx = ctx
        self.step = None                    # 直接接入的模型正在走的这一步的取消开关；“打断”就是关掉它
        self.lock = threading.Lock()
        self.inbox = []
        self.all = []
        self.said = 0                       # 这一轮里用户一共插了几句话
        self.listeners = []                 # 用户插话时马上叫的函数 fn(插话)：等下级的那一步用它转到后台（见 wp.agents.background）
        self.arrived = threading.Event()    # 来了新的插话（Claude Code、外部智能体在这里接着处理）

    def _changed(self, msg):
        self.k.bus.emit("message-updated", self.agent.get("Id"), msg)

    def add(self, text, interrupt, stops_first):
        bubble = model.new_message("user", text)
        line = model.new_message("tool", AiName=self.agent.get("Name", ""), Content=(
            "⏹ 打断：正在让它停下手头的事，再把这句话交给它" if interrupt
            else "⏳ 插话：外部智能体没法边做边听，正在让它先停下手头这一步，再把这句话交给它" if stops_first
            else "⏳ 插话：等它做完手头这一步，就把这句话交给它") + self.WITHDRAW_HINT)
        msgs = self.agent.setdefault("Messages", [])
        msgs.append(bubble)
        msgs.append(line)
        note = {"text": text, "interrupt": bool(interrupt), "line": line, "bubble": bubble, "settled": False}
        with self.lock:
            self.inbox.append(note)
            self.all.append(note)
            self.said += 1
            listeners = list(self.listeners)
        for fn in listeners:                # 在交给 AI 之前（外部智能体收到插话会先停下手头这一步）
            try:
                fn(note)
            except Exception:
                pass
        self.k.bus.emit("messages-changed", self.agent.get("Id"))
        if interrupt and self.step is not None:
            self.step.set()
        self.arrived.set()
        return note

    @property
    def has_pending(self):
        with self.lock:
            return bool(self.inbox)

    def take(self):
        """取走攒着的插话（马上要交给 AI 了）。交到了再调 delivered；没交出去的用 back 放回来。"""
        with self.lock:
            notes, self.inbox = self.inbox, []
            self.arrived.clear()
        return notes

    def find(self, bubble):
        """这句话（用户的气泡）对应的插话；不是这一轮的插话就是 None。"""
        with self.lock:
            return next((n for n in self.all if n["bubble"] is bubble), None)

    def queued(self, note):
        with self.lock:
            return note in self.inbox

    def withdraw(self, note):
        """撤回一句还在排队的插话：从队里拿掉，它不会再看到。已经被取走（交出去了）返回 False。"""
        with self.lock:
            if note not in self.inbox:
                return False
            self.inbox.remove(note)
            if not self.inbox:
                self.arrived.clear()
            note["settled"] = True
        note["line"]["Content"] = "已撤回：这句插话没有交给它"
        note["bubble"]["NotSent"] = True
        note["bubble"]["Withdrawn"] = True
        self._changed(note["line"])
        self._changed(note["bubble"])
        return True

    def back(self, notes):
        """没交出去的放回来，排在后来的前面。"""
        if not notes:
            return
        with self.lock:
            self.inbox[0:0] = list(notes)
            self.arrived.set()

    def waiting_on(self):
        """它这会儿在等谁：它交下去（派活、找同事商量）、还没交回来的那些主体（同一件事里深一层、还在跑的）。"""
        st = self.k.runtime.get("runner") or {}
        running = list((st.get("running") or {}).values())
        mine = top_root(self.ctx.root)
        return [o.agent for o in running
                if o is not self and getattr(o, "ctx", None) is not None and top_root(o.ctx.root) is mine and o.ctx.depth == self.ctx.depth + 1]

    def delivered(self, note):
        waiting = [] if note["interrupt"] else self.waiting_on()
        running = list(((self.k.runtime.get("runner") or {}).get("running") or {}).values())
        moving = self.ctx.depth == 0 and waiting and all(
            getattr(o.ctx.root, "wp_up", None) is not None for o in running if any(o.agent is w for w in waiting))
        if note["interrupt"]:
            text = "✉ 已经打断，这句话交给它了"
        elif moving:
            # 它在等下级交回、但这一轮是你直接交代的：不再等，下级转到后台接着做（见 wp.agents.background）
            names = "、".join(f"「{a.get('Name', '')}」" for a in waiting)
            text = f"✉ 这句话交给它了：它不再等{names}，那边转到后台接着做，做完结果会自动交给它"
        elif waiting:
            # 交给它了，但它卡在“等下级交回来”这一步上：那一步完了它才会看到（别让人以为它没收到）
            names = "、".join(f"「{a.get('Name', '')}」" for a in waiting)
            text = f"✉ 这句插话交给它了。它正在等{names}做完交下去的事，等那边交回结果，它才会看到这句话"
        else:
            text = "✉ 这句插话交给它了"
        note["line"]["Content"] = text
        note["settled"] = True
        self._changed(note["line"])

    def lost(self, note, why):
        note["line"]["Content"] = f"（这句插话没送到：{why}。需要的话请重新发送）"
        note["bubble"]["NotSent"] = True
        note["settled"] = True
        self._changed(note["line"])
        self._changed(note["bubble"])

    def abandon(self, why="这一轮已经结束了"):
        """这一轮结束了（或者工作台要关了），还没交出去的：说清楚没送到。"""
        with self.lock:
            left = [n for n in self.all if not n["settled"]]
            self.inbox = []
        for note in left:
            self.lost(note, why)


# ───────────────────────── 一轮的上下文 ─────────────────────────

class RunContext:
    def __init__(self, k, cancel=None, root=None, depth=0, job=None, grants=None, live=None, owned=False):
        self.k = k
        self.cancel = cancel if cancel is not None else Cancel()
        self.root = root if root is not None else self.cancel
        self.depth = depth
        self.job = job if job is not None else TeamJob(k, self.root)
        # 用户在确认框里点过的“本轮都允许”：同一轮里的每一步共用（见 step）；交给下级时是新的一份
        self.grants = grants if grants is not None else {"all_writes": False, "mcp": set()}
        self.live = live
        self._owned = owned
        self.from_agent = None          # 把这件事交下来的上级（dict）；None = 用户本人
        self.peer = False               # 这一轮是同事找它商量（ask_peer），不是上级交代的任务

    def child(self):
        """交给下级的那一轮：同一个停止开关、同一件事，层数加一。"""
        return RunContext(self.k, cancel=self.cancel, root=self.root, depth=self.depth + 1, job=self.job)

    def step(self):
        """
        同一轮里的一步：有自己的取消开关（用户插话打断时只停这一步，开着的确认框跟着作废），
        “本轮都允许”的选择照旧共用，“停止”照旧停整轮。用完调用 close()。
        """
        ctx = RunContext(self.k, cancel=Cancel(self.cancel), root=self.root, depth=self.depth, job=self.job,
                         grants=self.grants, live=self.live, owned=True)
        ctx.from_agent = self.from_agent
        ctx.peer = self.peer
        return ctx

    def close(self):
        if self._owned:
            self.cancel.set()           # 先“取消”再撒手：挂在这一步上的东西（确认框之类）照样跟着结束
            self.cancel.unlink()

    @property
    def cut(self):
        """这一步（或交代这件事的上级那一步）被用户插话打断了，整轮还在继续。"""
        return self.cancel is not self.root and self.cancel.is_set() and not self.root.is_set()

    @property
    def cancelled(self):
        return self.cancel.is_set()

    @property
    def approve_all_writes(self):
        return self.grants["all_writes"]

    @approve_all_writes.setter
    def approve_all_writes(self, value):
        self.grants["all_writes"] = bool(value)

    @property
    def approved_mcp(self):
        return self.grants["mcp"]

    # —— 用户插的话（外部智能体那一块也用这几个）——

    @property
    def steering_arrived(self):
        """来了新的插话时被设上的 threading.Event（取走以后清掉）。"""
        return self.live.arrived if self.live is not None else threading.Event()

    def has_steering(self):
        return self.live is not None and self.live.has_pending

    def steering_interrupts(self):
        """攒着的插话里有没有“打断并发送”。"""
        if self.live is None:
            return False
        with self.live.lock:
            return any(n["interrupt"] for n in self.live.inbox)

    def take_steering(self):
        """
        取走攒着的插话，并在界面上标成“交给它了”。没有就是空列表。
        每一项是 {"text": 这句话, "interrupt": 是不是“打断并发送”}（交回 steering_lost / steering_back 时原样给回来）。
        """
        if self.live is None:
            return []
        notes = self.live.take()
        for note in notes:
            self.live.delivered(note)
        return [{"text": n["text"], "interrupt": n["interrupt"], "_note": n} for n in notes]

    def _notes_of(self, items):
        if self.live is None:
            return []
        found = []
        for item in items or []:
            note = item.get("_note") if isinstance(item, dict) else None
            if note is None:
                text = item.get("text") if isinstance(item, dict) else str(item)
                note = next((n for n in self.live.all if n["text"] == text and n not in found), None)
            if note is not None and note not in found:
                found.append(note)
        return found

    def steering_delivered(self, items):
        """交给它了（取走时已经标过，这里不用再做什么）。"""

    def steering_lost(self, items, why):
        """取走了、但没能交给它（比如它已经结束了）：在界面上标成没送到。items：take_steering 给出的项（或文字）。"""
        for note in self._notes_of(items):
            self.live.lost(note, why)

    def steering_back(self, items):
        """取走了、但没交出去：放回去（排在后来的前面）。这一轮结束时还没交出去的，由引擎说清楚没送到。"""
        notes = self._notes_of(items)
        for note in notes:
            note["settled"] = False
            note["line"]["Content"] = ("⏹ 打断：正在让它停下手头的事，再把这句话交给它" if note["interrupt"]
                                       else "⏳ 插话：等它做完手头这一步，就把这句话交给它")
            self.live._changed(note["line"])
        self.live.back(notes)

    @staticmethod
    def wrap_steering(texts, stopped=False):
        return wrap(texts, stopped)
