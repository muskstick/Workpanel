"""
让一个 AI 主体处理一条消息（和 C# 版 AgentRunner.cs 一样）：把它的会话发给模型，模型想用工具就执行（先过权限检查），
再把结果交回去，如此循环，直到它给出最终答复。

对外：
- send(k, agent_id, text, from_name="", attachments=None)：用户（或上级）发一句话，后台开始一轮；它正在干活时当作插话（见 steer）。
  attachments：用户附上的文件、图片（wp.agents.attachments 做好的 dict），跟着这条消息存进会话；带附件的话不能当插话。
- steer(k, agent_id, text, interrupt=False) -> str：它干活时插一句话。interrupt=True 是“打断并发送”：马上停下手头这一步再按这句话接着做。
  返回给界面看的说明；它这会儿没在干活（或者正在停下）返回 False。
- stop(k, agent_id)：停下（连同它交给下级的部分）。stops_boss(k, agent_id)：在它这里点停止会不会停掉上级的整轮。
- run_and_wait(k, agent_id, text, from_agent=None, ctx=None, cancel=None) -> str：派活 / 定时任务 / 工作流用，在调用的线程里做完这一轮，
  返回结果文字。出错抛异常；被停止抛出的异常带 stopped = True。不要在界面线程里调用。
- context_for(k, agent, prefix="") -> str：给模型的系统提示里“你是谁、你的上下级、你的权限”那一段。

正在运行的东西都放在 k.runtime["runner"]：哪些主体在干活（LiveRun）、消息更新的节流。
会话（agent["Messages"]）一有变化就发事件：messages-changed（多了 / 少了消息）、message-updated（正在生成的那条变了，约每秒 10 次）、
busy-changed（开始 / 结束干活）、run-finished（主体 id, 是不是一整件事的最外层, done / error / stopped / halted）。
由 Claude Code、外部智能体驱动的主体，整轮交给 wp.connect.claude_code / acp 的 run_turn。
"""
import datetime
import importlib
import sys
import threading
import time

from wp.agents import attachments as attaching
from wp.agents import knowledge, panel_tools, panel_tools_arch, run_context, team_util, tools, tools_files, tools_team
from wp.connect import ai_client, net
from wp.core import model, store

MAX_STEPS = 40

CUT_SHORT = "用户插话打断了这一步，这个操作没有做完（可能一点没做，也可能只做了一部分）。"

FULL_LOCAL_NOTE = ("用户对你完全放开了本机权限：改工作目录里的文件、运行命令都会直接执行，不再经过用户确认（改文件前仍会自动备份）。"
                   "没有人替你逐条把关，所以动手前先想清楚影响；删除数据、卸载软件这类无法撤销的操作，只在用户明确要求时才做。")

WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def _state(k):
    st = k.runtime.get("runner")
    if st is None:
        st = k.runtime.setdefault("runner", {"lock": threading.Lock(), "running": {}, "emit": {}, "timers": {}})
    return st


def live_run(k, agent_id):
    """这个主体正在进行的那一轮（LiveRun）；没在干活就是 None。"""
    return _state(k)["running"].get(agent_id)


# ───────────────────────── 会话和事件 ─────────────────────────

def add_message(k, agent, msg):
    agent.setdefault("Messages", []).append(msg)
    k.bus.emit("messages-changed", agent.get("Id"))
    return msg


def note(k, agent, text):
    """在会话里记一行“它做了什么 / 发生了什么”（只给人看，不发回给模型）。"""
    return add_message(k, agent, model.new_message("tool", text, AiName=agent.get("Name", "")))


def updated(k, agent, msg, force=False):
    """正在生成的那条消息变了：通知界面（节流，每条消息大约每秒 10 次；force = 马上发）。"""
    st = _state(k)
    key = id(msg)
    now = time.monotonic()
    timer = None
    with st["lock"]:
        last = st["emit"].get(key, 0.0)
        if not force and now - last < 0.1:
            if key not in st["timers"]:
                t = threading.Timer(0.1 - (now - last), _flush, (k, agent.get("Id"), msg, key))
                t.daemon = True
                st["timers"][key] = t
                t.start()
            return
        if len(st["emit"]) > 2000:
            st["emit"].clear()
        st["emit"][key] = now
        timer = st["timers"].pop(key, None)
    if timer is not None:
        timer.cancel()
    k.bus.emit("message-updated", agent.get("Id"), msg)


def _flush(k, agent_id, msg, key):
    st = _state(k)
    with st["lock"]:
        if st["timers"].pop(key, None) is None:
            return
        st["emit"][key] = time.monotonic()
    k.bus.emit("message-updated", agent_id, msg)


def _set_busy(k, agent_id, on):
    ids = model.busy(k)
    if on:
        ids.add(agent_id)
    else:
        ids.discard(agent_id)
    k.bus.emit("busy-changed", agent_id, on)


# ───────────────────────── 对外 ─────────────────────────

def send(k, agent_id, text, from_name="", attachments=None):
    """用户（或上级）发一句话：后台开始一轮。它正在干活时当作插话（返回插话的说明）。
    带附件的话不能当插话：它正在干活时返回 False，什么都不发。"""
    agent = model.find_agent(k, agent_id)
    text = (text or "").strip()
    atts = [a for a in (attachments or []) if isinstance(a, dict)]
    if agent is None or (not text and not atts):
        return None
    if model.is_busy(k, agent_id):
        return False if atts else (steer(k, agent_id, text) or None)
    from_agent = team_util.by_name(k, from_name) if from_name else None
    try:
        live = _begin(k, agent, None, None)
    except RuntimeError:
        return False if atts else (steer(k, agent_id, text) or None)
    live.attachments = atts

    def work():
        try:
            _execute(k, agent, text, from_agent, from_name or "", live)
        except Exception:
            pass        # 出错或被停止的原因已经写进会话里了
    threading.Thread(target=work, name="wp-agent-" + agent.get("Name", ""), daemon=True).start()
    return None


def run_and_wait(k, agent_id, text, from_agent=None, ctx=None, cancel=None, from_name=None, peer=False, attachments=None):
    """
    在调用的线程里让它做完这一轮，返回结果文字（派活、定时任务、工作流、同事商量用）。
    from_agent：把任务交下来的上级（dict）；ctx：上级那一轮的 RunContext（交给下级时）；cancel：外面的停止开关（threading.Event）。
    peer：同事找它商量（ask_peer）——from_name 是同事的名字，text 自己写明了是谁、什么事，不再当成“上级交给你的任务”。
    attachments：跟着这句话一起交给它的附件（派活、打回、找人商量时附的图片，wp.agents.attachments 做好的），
    和用户在会话框里附的一样存进它的会话、交给模型看。
    """
    agent = model.find_agent(k, agent_id)
    if agent is None:
        raise ValueError("找不到这个主体（可能已经被删除了）。")
    live = _begin(k, agent, ctx, cancel)
    live.peer = bool(peer)
    live.attachments = [x for x in (attachments or []) if isinstance(x, dict)]
    return _execute(k, agent, text, from_agent, from_name or "", live)


def stop(k, agent_id):
    """停掉这个主体正在进行的任务（连同它交给下级的部分）。"""
    live = live_run(k, agent_id)
    if live is not None:
        live.ctx.root.set()


def stops_boss(k, agent_id):
    """在它这里点“停止”会不会停掉上级的整轮：它在做直接接入的上级交下来的事时，停的是上级那一整轮（连同其他下级）。"""
    st = _state(k)
    live = st["running"].get(agent_id)
    if live is None or live.ctx.depth == 0:
        return False
    return any(o is not live and o.ctx.depth < live.ctx.depth and o.ctx.root is live.ctx.root for o in list(st["running"].values()))


def steer(k, agent_id, text, interrupt=False):
    """
    用户在它干活时插话。interrupt = False：不停下，等它做完手头这一步就把这句话交给它；
    interrupt = True：马上停下手头这一步（正在跑的命令会被终止，开着的确认框按拒绝算），再按这句话接着做。
    之前做过的它都记得；这一轮最后的结果照旧交给发起这一轮的人（用户、上级或定时任务）。
    返回给界面看的说明；它这会儿没在干活（或者正在停下）返回 False（话没交出去，留在输入框里等它停下再发）。
    """
    text = (text or "").strip()
    live = live_run(k, agent_id)
    if not text or live is None or live.ctx.cancel.is_set():
        return False
    agent = live.agent
    ai = model.find_ai(k, agent.get("AiId"))
    note_ = live.add(text, interrupt, stops_first=ai is not None and ai.get("Protocol") == "acp")
    return note_["line"]["Content"]


def can_withdraw(k, agent_id, msg):
    """
    用户发给它的这句话（会话里的那条消息）现在能不能撤回：(能不能, 一句说明)。
    · 它在干活时插的话，还在排队、没交给它：能，从队里拿掉；
    · 这句话开启了这一轮，它还什么都没回（没说话、没动手），而且它是直接接入的模型或 Codex（记忆来自工作台的聊天记录）：
      能，停下这一轮，以后的轮次里也没有这句话；
    · 别的（已经交给它了、它已经开始回应了、Claude Code 这类外部智能体已经拿到了）：不能。
    """
    live = live_run(k, agent_id)
    if live is None or not isinstance(msg, dict) or msg.get("Role") != "user" or msg.get("From") or msg.get("Peer"):
        return False, "这句话已经处理完了，撤回不了。"
    if msg.get("Withdrawn"):
        return False, "已经撤回了。"
    note_ = live.find(msg)
    if note_ is not None:
        return (True, "它还没收到这句插话。") if live.queued(note_) else (False, "这句插话已经交给它了，撤回不了。可以再插一句，让它别管那句话。")
    if getattr(live, "prompt_msg", None) is not msg or live.ctx.depth != 0:
        return False, "这句话已经交给它了，撤回不了。"
    ai = model.find_ai(k, live.agent.get("AiId"))
    if model.is_external(ai):
        return False, "外部智能体（Claude Code 等）一收到就记进它自己的会话了，撤回不了。可以按「停止」，再告诉它别管那句话。"
    msgs = live.agent.get("Messages") or []
    after = msgs[next((i for i, m in enumerate(msgs) if m is msg), len(msgs)) + 1:]
    notes_ = {id(n["line"]) for n in live.all} | {id(n["bubble"]) for n in live.all}
    if any(id(m) not in notes_ and (m.get("Role") == "tool" or (m.get("Role") == "assistant" and ((m.get("Content") or "").strip() or m.get("Thinking"))))
           for m in after):
        return False, "它已经开始回应这句话了，撤回不了。可以按「停止」。"
    return True, "它还没开始回应这句话。"


def withdraw(k, agent_id, msg):
    """撤回（见 can_withdraw）。返回 (撤回了没有, 一句说明)。撤回的话标上 Withdrawn / NotSent：会话里显示“已撤回”，以后也不再交给 AI。"""
    ok, why = can_withdraw(k, agent_id, msg)
    if not ok:
        return False, why
    live = live_run(k, agent_id)
    note_ = live.find(msg)
    if note_ is not None:
        if not live.withdraw(note_):
            return False, "这句插话刚刚交给它了，撤回不了。"
        store.save(k)
        return True, "撤回了：这句插话没有交给它。"
    live.withdrawn = True               # 这一轮就此停下（不再记“已停止”那行字）
    msg["Withdrawn"] = True
    msg["NotSent"] = True
    k.bus.emit("message-updated", agent_id, msg)
    live.ctx.root.set()
    store.save(k)
    return True, "撤回了：这一轮停下了，以后它也不会看到这句话。"


def shutdown(k):
    """工作台要关了：还没交给 AI 的插话都标成没送到，正在进行的都停下。"""
    st = _state(k)
    for live in list(st["running"].values()):
        try:
            live.abandon("工作台关闭了")
            live.ctx.root.set()
        except Exception:
            pass


# ───────────────────────── 一轮 ─────────────────────────

def _begin(k, agent, parent_ctx, cancel):
    st = _state(k)
    aid = agent["Id"]
    with st["lock"]:
        if model.is_busy(k, aid):
            raise RuntimeError(f"「{agent.get('Name', '')}」正在处理别的任务，请等它做完。")
        ctx = parent_ctx.child() if parent_ctx is not None else run_context.RunContext(k)
        live = run_context.LiveRun(k, agent, ctx)
        live.top = parent_ctx is None
        ctx.live = live
        model.busy(k).add(aid)
        st["running"][aid] = live
    if cancel is not None:
        if hasattr(cancel, "on_cancel"):
            cancel.on_cancel(ctx.root.set)
        else:
            def watch():
                while not ctx.root.wait(0.25) and model.is_busy(k, aid):
                    if cancel.is_set():
                        ctx.root.set()
                        return
            threading.Thread(target=watch, name="wp-run-cancel", daemon=True).start()
    k.bus.emit("busy-changed", aid, True)
    return live


def _execute(k, agent, text, from_agent, from_name, live):
    ctx = live.ctx
    how = "done"                # 这一轮怎么结束的：done 做完 / error 出错 / stopped 停下（发 run-finished 用）
    try:
        return _loop(k, agent, text, from_agent, from_name, ctx, live)
    except Exception as e:
        if run_context.is_stop(e) or ctx.cancel.is_set():
            how = "stopped" if not ctx.job.halt_reason else "halted"
            halt = ctx.job.halt_reason
            if halt:
                why = (f"（已停下来：{halt}。请你看一下再决定怎么做；回复它就会接着做。）" if ctx.depth == 0 else f"（已停止：{halt}）")
            elif ctx.cut:
                why = "（已停止：交代这件事的上级被用户打断了，这件事先停在这里）"
            elif getattr(live, "withdrawn", False):
                why = ""                # 用户撤回了开启这一轮的那句话：会话里那句话已经标成“已撤回”，不再多记一行
            else:
                why = "（已停止）"
            if why:
                note(k, agent, why)
            raise run_context.Stopped(halt or "已停止") from e
        how = "error"
        said = "出错了：" + str(e)
        if attaching.has_images(getattr(live, "attachments", None)) and isinstance(e, ai_client.AiError):
            said += "\n\n（这条消息带了图片。如果这个模型不能看图片，就会这样出错：可以换一个能看图的模型，或者不带图片再发。）"
        add_message(k, agent, model.new_message("assistant", said, AiName=agent.get("Name", ""), IsError=True))
        if not isinstance(e, (ai_client.AiError, net.NetError, RuntimeError, ValueError)):
            k.report(sys.exc_info(), f"「{agent.get('Name', '')}」干活时")
        raise
    finally:
        st = _state(k)
        with st["lock"]:
            if st["running"].get(agent["Id"]) is live:
                del st["running"][agent["Id"]]
        _set_busy(k, agent["Id"], False)
        live.abandon()              # 还没来得及交给它的插话：说清楚没送到
        if getattr(live, "top", False):
            # 这一轮结束了：关掉它的开关，这样还挂在这一轮上的东西（没人回答的确认框、被丢下的下级任务）都会跟着结束
            ctx.cancel.set()
        store.save(k)
        # 一整件事结束了（你或定时任务交代的那一轮，不是交给下级的那些）：界面据此提醒你（见 wp.ui.notify）
        k.bus.emit("run-finished", agent["Id"], bool(getattr(live, "top", False)), how)


def cut_text(outcome):
    """
    被打断的操作交回给模型的话。工具自己报告的是“这一轮已经结束/被停止”之类（那是打断造成的），就不再转述，免得它以为整轮都没了；
    别的报错照实带上。
    """
    text = outcome.get("text") or ""
    if not text.strip() or ("一轮" in text and ("结束" in text or "停止" in text)):
        return CUT_SHORT
    return CUT_SHORT + "工具当时报告：" + text


def _history(agent):
    """
    以前的轮次只带文字（“它做了什么”的记录不发回去）。用户附上的文件、图片跟着那条消息一起带上：
    文字文件附上内容；图片只带最近 attachments.HISTORY_IMAGES 张，更早的写一句“之前发过”。
    """
    msgs = [m for m in agent.get("Messages") or [] if m.get("Role") in ("user", "assistant")
            and not m.get("IsError") and not m.get("NotSent") and ((m.get("Content") or "").strip() or m.get("Attachments"))]
    room = attaching.HISTORY_IMAGES
    with_images = set()
    for m in reversed(msgs):
        atts = m.get("Attachments") if m.get("Role") == "user" else None
        if atts and attaching.has_images(atts) and room > 0:
            with_images.add(id(m))
            room -= sum(1 for a in atts if isinstance(a, dict) and a.get("Kind") == "image")
    turns = []
    for m in msgs:
        role = m.get("Role")
        content = m.get("Content") or ""
        if role == "user" and m.get("From") and not m.get("Peer"):
            content = f"【上级「{m['From']}」交给你的任务】\n{content}"
        atts = m.get("Attachments") if role == "user" else None
        if atts:
            parts = ([{"type": "text", "text": content}] if content.strip() else []) + attaching.parts(atts, id(m) in with_images)
            if not any(x.get("type") == "image" for x in parts):
                content = "\n\n".join(x["text"] for x in parts)
            else:
                content = parts
        turns.append((role, content))
    return turns


def _ensure_mcp(k, agent, ctx):
    """开工前把授权给它的外部服务（MCP）连上，这样它们的工具才会出现在清单里（外部智能体那一块提供）。"""
    if not agent.get("McpServerIds"):
        return
    try:
        mcp = importlib.import_module("wp.connect.mcp")
    except ModuleNotFoundError as e:
        if e.name in ("wp.connect.mcp",):
            return
        raise
    fn = getattr(mcp, "ensure_for_agent", None)
    if fn is not None:
        fn(k, agent, lambda text: note(k, agent, text), ctx.cancel)


def _loop(k, agent, text, from_agent, from_name, ctx, live):
    ai = model.find_ai(k, agent.get("AiId"))
    if ai is None:
        raise ai_client.AiError("还没有可用的 AI，请先到「设置」里绑定一个。")
    from_label = (from_agent or {}).get("Name") or from_name or ""
    ctx.from_agent = from_agent
    ctx.peer = bool(getattr(live, "peer", False))
    atts = list(getattr(live, "attachments", None) or [])
    ctx.attachments = atts          # 外部智能体（Claude Code、ACP）从这里拿用户附上的文件、图片
    extra = {"Attachments": atts} if atts else {}
    if ctx.peer:
        extra["Peer"] = True        # 同事找它商量：话里已经写明了，显示和以后的轮次都不当成上级交代的任务
    live.prompt_msg = add_message(k, agent, model.new_message("user", text, From=from_label, **extra))     # 撤回时认它（见 can_withdraw）

    # 由外部智能体（如 DSH、Claude Code）驱动的主体：整轮工作都在对方那边完成，这里只负责递话和把关。
    # Codex 也走这条路：它在自己的程序里想，要用的工具交回工作台执行（见 wp.connect.codex）。
    if model.is_external(ai) or model.is_codex(ai):
        return _external(k, agent, ai, text, from_label, ctx, live)

    # 以前的轮次只带文字；本轮内的工具往来则完整保留、只追加不改动。
    messages = ai_client.start_messages(_history(agent))
    supports = ai.get("SupportsTools", True) is not False
    if supports:
        _ensure_mcp(k, agent, ctx)
    defs = tools.definitions(k, agent, ctx) if supports else []
    system = system_prompt(k, agent, defs)          # 一轮之内保持不变
    model_tools = tools.for_model(defs)
    last_text = ""
    reminders = 0       # 还有下级的汇报没验收就想结束时，工作台提醒过它几次
    name = agent.get("Name", "")

    step = -1
    while True:
        step += 1
        # 用户插的话：在这一步开始前交给它。方向变了，步数重新算
        if live.has_pending:
            notes = live.take()
            ai_client.append_user_text(messages, run_context.wrap([n["text"] for n in notes],
                                                                  interrupt=any(n["interrupt"] for n in notes)))
            for n in notes:
                live.delivered(n)
            step = 0
        if step >= MAX_STEPS:
            note(k, agent, f"（这一轮已经连续操作了 {MAX_STEPS} 步，先停在这里。需要的话请让它继续。）")
            return last_text

        # 这一步自己的取消开关：用户“打断”只停这一步，“停止”照旧停整轮
        sctx = ctx.step()
        live.step = sctx.cancel

        def interrupted():
            return sctx.cancel.is_set() and not ctx.cancel.is_set()
        try:
            bubble = [None]

            def get_bubble():
                # 有文字（或要显示的思考过程）才建气泡，纯粹调用工具的一轮不留空气泡。
                if bubble[0] is None:
                    bubble[0] = add_message(k, agent, model.new_message("assistant", "", AiName=name))
                return bubble[0]

            def on_text(delta):
                b = get_bubble()
                b["Content"] = (b.get("Content") or "") + delta
                updated(k, agent, b)

            def on_thinking(piece):
                if not model.cfg(k).get("ShowThinking", True):
                    return          # 用户关掉了显示时不收集（也就不会存下来）
                b = get_bubble()
                b["Thinking"] = (b.get("Thinking") or "") + piece
                updated(k, agent, b)

            try:
                turn = ai_client.chat(k, ai, messages, system, model_tools, on_text,
                                      on_thinking if model.cfg(k).get("ShowThinking", True) else None, cancel=sctx.cancel)
            except Exception as e:
                if interrupted():
                    continue        # 它说到一半被用户打断：说出来的留在界面上，下一步开始前把插话交给它
                # 工具结果里附了图片（读到的图片文件、汇报里带的图），模型却不收图片：去掉图片再试一次
                said = str(e)
                if isinstance(e, ai_client.AiError) and said.startswith("HTTP 4") and not said.startswith("HTTP 429")                         and ai_client.drop_tool_pictures(messages):
                    note(k, agent, "（这个模型好像看不了图片：工具结果里的图片没有附上，只给它文字）")
                    continue
                raise
            finally:
                if bubble[0] is not None:
                    updated(k, agent, bubble[0], force=True)

            if turn["text"]:
                last_text = turn["text"]
            calls = turn["tool_calls"]
            stop_reason = turn["stop_reason"]

            if not calls:
                # 它本来要收尾了，可用户又插了话：把它刚说的放回历史，接着来
                if live.has_pending:
                    if turn["text"]:
                        ai_client.append_assistant(messages, turn)
                    continue
                # 上级验收：交下去的事还有汇报没验收就想结束，提醒它（最多三次，再不验收就照实说明）
                if stop_reason not in ("refusal", "max_tokens"):
                    names = unreviewed(k, agent, ctx)
                    if names:
                        if reminders < 3:
                            reminders += 1
                            if turn["text"]:
                                ai_client.append_assistant(messages, turn)
                            ai_client.append_user_text(messages, reminder(names, ""))
                            note(k, agent, f"（工作台提醒它：{names}的汇报还没有验收）")
                            continue
                        note(k, agent, f"（提醒了 3 次，它还是没有验收{names}的汇报就结束了。需要的话请让它接着检查。）")
                if stop_reason == "refusal":
                    note(k, agent, "（模型拒绝了这次请求）")
                elif stop_reason == "max_tokens":
                    note(k, agent, "（达到最大输出长度，回答被截断。可在设置里调大“最大输出长度”）")
                elif not turn["text"] and not last_text:
                    note(k, agent, "（AI 没有返回任何内容）")
                return last_text

            # 回答被截断或被拒绝时，工具参数可能只生成了一半，绝不能执行。
            if stop_reason in ("max_tokens", "refusal"):
                note(k, agent, "（模型中途拒绝了请求，没有执行它提出的操作）" if stop_reason == "refusal"
                     else "（达到最大输出长度，操作指令不完整，没有执行。可在设置里调大“最大输出长度”）")
                return last_text

            ai_client.append_assistant(messages, turn)
            results = [None] * len(calls)

            def run_one(i):
                call = calls[i]
                line = add_message(k, agent, model.new_message(
                    "tool", "🔧 " + tools.describe(k, call["name"], call["arguments"]), AiName=name))
                try:
                    if interrupted():
                        line["Content"] += "  →  被打断，没有执行"
                        results[i] = (call, "用户插话打断了这一步，这个操作没有执行。", True)
                        return
                    try:
                        outcome = tools.execute_full(k, agent, call["name"], call["arguments"], sctx, call.get("error"))
                    except Exception as e:
                        if interrupted():
                            line["Content"] += "  →  被打断"
                            results[i] = (call, CUT_SHORT, True)
                            return
                        if run_context.is_stop(e) and sctx.cut:
                            line["Content"] += "  →  被打断"      # 上级被打断了：这一行照实标上，这一轮接着停下
                        raise
                    # 做着做着被打断了（确认框被关掉、命令被终止）：照实告诉它没做完，不说“这一轮已经结束”。
                    if outcome["is_error"] and sctx.cut:
                        line["Content"] += "  →  被打断"
                        results[i] = (call, cut_text(outcome), True)
                        return
                    line["Content"] += "  →  " + outcome["brief"]
                    line["IsError"] = bool(outcome["is_error"])
                    # 带图片的结果（下级汇报里附的图、读到的图片文件）：图片跟着交给模型看（见 ai_client.append_tool_results）
                    pictures = [p for p in attaching.parts(outcome.get("images")) if p.get("type") == "image"] \
                        if outcome.get("images") else []
                    results[i] = (call, outcome["text"], outcome["is_error"], pictures)
                finally:
                    updated(k, agent, line, force=True)

            # 同时交给几位下级的任务可以并行；其余操作（尤其是改文件）按顺序一个一个来。
            if len(calls) > 1 and all(c["name"] in ("delegate_task", "send_back", "accept_report", "ask_peer") for c in calls):
                errors = [None] * len(calls)

                def guarded(i):
                    try:
                        run_one(i)
                    except BaseException as e:      # noqa: BLE001 —— 等大家都做完再交回去
                        errors[i] = e
                workers = [threading.Thread(target=guarded, args=(i,), name="wp-delegate", daemon=True) for i in range(len(calls))]
                for w in workers:
                    w.start()
                for w in workers:
                    w.join()
                first = next((e for e in errors if e is not None), None)
                if first is not None:
                    raise first
            else:
                for i in range(len(calls)):
                    if ctx.cancel.is_set():
                        raise run_context.Stopped("已停止")
                    run_one(i)
            ai_client.append_tool_results(ai, messages, results)
        finally:
            live.step = None
            # 先取消再撒手：挂在这一步上的东西（确认框之类）照样跟着结束
            sctx.close()


def _external(k, agent, ai, text, from_label, ctx, live):
    """
    Claude Code、外部智能体（ACP）驱动的主体：整轮交给 wp.connect.claude_code / acp 的 run_turn，
    这里负责把它说的话、做的事记进会话。对方报告进展用 on_event(种类, 内容)：
      "text" / "thinking"  一小段回答 / 思考（逐字）
      "tool"               一个操作（一行字，记成 Role="tool" 的消息；返回这条消息）
      "status"             一行说明（同上，重复的同一句只记一次）
      "tool_result"        {"tool": 当初那一行, "line": 加上结果后的一行, "is_error"}：把那一行改成带结果的样子
      "break"              接下来的回答另起一个气泡
      "updated"            某条消息（dict）改过了，通知界面
    run_turn 返回 {"text", "error"}，被停止时还有 "cancelled": True。上级是谁由对方自己写在话前面（from_agent）。
    """
    claude = ai.get("Protocol") == "claude-code"
    codex = ai.get("Protocol") == "codex"
    module_name = "wp.connect.claude_code" if claude else "wp.connect.codex" if codex else "wp.connect.acp"
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as e:
        if e.name != module_name:
            raise
        module = None
    if module is None or not hasattr(module, "run_turn"):
        raise ai_client.AiError(f"「{ai.get('Name', '')}」是{'Claude Code' if claude else 'Codex' if codex else '外部智能体'}，这种接入还没有搬到新版里，暂时用不了。")
    from_agent = ctx.from_agent
    # 交下来的是一个主体：对方自己在话前面写清楚是谁交代的；只有名字（不是主体）时在这里写上
    prompt = (f"【上级「{from_label}」交给你的任务】\n{text}" if from_label and from_agent is None and not getattr(ctx, "peer", False)
              else text)
    name = agent.get("Name", "")
    bubble = [None]
    last_status = [None]
    lines = []          # 记下来的“它做了什么”，tool_result 时按原来那一行找回来

    def flush():
        if bubble[0] is not None:
            updated(k, agent, bubble[0], force=True)

    def end_bubble():
        flush()
        bubble[0] = None        # 之后说的话另起一个气泡，和“它做了什么”按先后排开

    def reply():
        if bubble[0] is None:
            bubble[0] = add_message(k, agent, model.new_message("assistant", "", AiName=name))
        return bubble[0]

    def on_event(kind, data=None):
        if kind == "text":
            if not data:
                return None
            b = reply()
            b["Content"] = (b.get("Content") or "") + str(data)
            updated(k, agent, b)
            return b
        if kind == "thinking":
            if not model.cfg(k).get("ShowThinking", True) or not data:
                return None
            b = reply()
            b["Thinking"] = (b.get("Thinking") or "") + str(data)
            updated(k, agent, b)
            return b
        if kind in ("tool", "status"):
            if kind == "status":
                if data == last_status[0]:
                    return None
                last_status[0] = data
            end_bubble()
            msg = note(k, agent, str(data or ""))
            if kind == "tool":
                lines.append(msg)
            return msg
        if kind == "tool_result" and isinstance(data, dict):
            want = data.get("tool")
            msg = next((m for m in reversed(lines) if m.get("Content") == want), None)
            if msg is None:
                msg = next((m for m in reversed(agent.get("Messages") or []) if m.get("Role") == "tool" and m.get("Content") == want), None)
            if msg is not None:
                if data.get("line"):
                    msg["Content"] = str(data["line"])
                msg["IsError"] = bool(data.get("is_error"))
                updated(k, agent, msg, force=True)
            return msg
        if kind == "break":
            end_bubble()
            return None
        if kind == "updated" and isinstance(data, dict):
            updated(k, agent, data, force=True)
        return None

    run_turn = module.run_turn
    try:
        import inspect
        takes_from = "from_agent" in inspect.signature(run_turn).parameters
    except (TypeError, ValueError):
        takes_from = False
    try:
        if takes_from:
            result = run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=from_agent) or {}
        else:
            result = run_turn(k, agent, ai, prompt, ctx, on_event) or {}
    finally:
        flush()
    if result.get("cancelled") or ctx.cancel.is_set():
        raise run_context.Stopped("已停止")
    if result.get("error"):
        raise ai_client.AiError(str(result["error"]))
    return result.get("text") or ""


# ───────────────────────── 上级验收 ─────────────────────────

def unreviewed(k, agent, ctx):
    """上级验收打开时，它还没验收的下级（“「甲」、「乙」”）；没有就是空字符串。"""
    names = []
    for item in ctx.job.unreviewed(agent):
        sub = model.find_agent(k, item["sub"])
        label = "「" + (sub or {}).get("Name", "") + "」"
        if label not in names:
            names.append(label)
    return "、".join(names)


def reminder(names, prefix=""):
    """它想结束、可还有汇报没验收时，工作台交给它的提醒。prefix：工具名前面多出来的一段（Claude Code 是 mcp__workpanel__）。"""
    return (f"【工作台提醒】{names}已经把交给它的事汇报给你了，你还没有验收。请逐个认真检查：合格就用 {prefix}accept_report 验收通过，"
            f"不合格就用 {prefix}send_back 打回并写清楚哪里不行。都验收了，再给出你的最终答复。")


# ───────────────────────── 系统提示 ─────────────────────────

def team_note(k, agent, prefix=""):
    """团队方面的说明：直接下级有谁、怎么派活、能看谁的会话、能不能申请新建下级。只是说明，限制由工具强制执行。"""
    lines = []
    team = {t["name"] for t in tools_team.team_tools(k, agent)}
    c = model.cfg(k)
    kids = team_util.children(k, agent)
    if kids:
        lines.append("你的直接下级：")
        for kid in kids:
            role = (kid.get("Role") or "").strip()
            lines.append(f"- 「{kid.get('Name', '')}」" + ("：" + role if role else ""))
    if "delegate_task" in team:
        lines.append(f"适合下级做的事可以用 {prefix}delegate_task 交给直接下级（任务描述要写完整，它看不到你和用户的对话），"
                     "几件互不相干的事可以同时交出去；简单的事自己做就行。")
    if "send_back" in team:
        lines.append(f"下级做完会把汇报交回给你，你要认真检查：合格就用 {prefix}accept_report 验收通过；不合格就用 {prefix}send_back 打回，"
                     "写清楚哪里不行、要怎么改，它会接着改完再汇报。交出去的每一件事都验收通过了才算做完，然后再给出你的最终答复。"
                     + ("" if c.get("SendBackUnlimited") else f"同一件事最多打回 {c.get('SendBackLimit', 10)} 次，再不合格整件事会停下来交给用户。"))
    project = team_util.project_of(k, agent)
    led = team_util.led_by(k, agent)
    if project is not None:
        lines.append(f"你是项目「{team_util.path_name(k, project)}」的总管。" if led is project
                     else f"你在项目「{team_util.path_name(k, project)}」里。")
    elif team_util.is_director(k, agent):
        lines.append("你是总监，最上层各个项目的总管都向你汇报。")
    if led is not None and led is not project:          # 从所在的这一层接管了下面一个项目
        lines.append(f"你同时是项目「{team_util.path_name(k, led)}」的总管：那个项目里直接归你管的成员都在上面的直接下级里。")
    # 图片：能看文件的主体（有工作目录）才能附自己工作目录里的图
    if tools_files.work_dir_of(agent) is not None and tools_files.files_level(agent) != "None":
        sends = [n for n in ("delegate_task", "send_back", "ask_peer") if n in team]
        if sends:
            lines.append(f"{'、'.join(prefix + n for n in sends)} 都可以附图片：把你工作目录里图片的路径填在 images 里（一次最多 6 张），"
                         "工作台会把图真正附给对方，它能直接看到。")
        if team_util.parent(k, agent) is not None or tools_team.hierarchy_peers(k, agent) or tools_team.colleague_peers(k, agent):
            lines.append("交回汇报、或者回复找你商量的人时，要给对方看图片（渲染图、截图……），就在回复里用 ![说明](图片的完整路径) 写上"
                         "（图片要在你的工作目录里），工作台会把图一起交给对方。")
    if "create_subordinate" in team:
        lines.append(f"需要帮手而现有的下级不合适时，可以用 {prefix}create_subordinate 申请新建一个下级（用户会先确认；新下级一开始没有任何权限）。别为了小事就新建。")
    if "ask_peer" in team:
        hier = tools_team.hierarchy_peers(k, agent)
        coll = tools_team.colleague_peers(k, agent)
        if hier:
            has_boss = team_util.parent(k, agent) is not None
            hier_names = "、".join(f"「{x.get('Name', '')}」" for x in hier)
            lines.append(f"上下级之间默认可以直接沟通：{hier_names}（用 {prefix}ask_peer 把话发给对方、等它回复）。"
                         + (f"给下级派正式任务（要它交回、你验收）还是用 {prefix}delegate_task；只是问下级一句话可以用 {prefix}ask_peer。"
                            if "delegate_task" in team else "")
                         + ("你在做上级交下来的事时，上级在等你交回结果、回复不了你：那时有问题就写进汇报里交回去。" if has_boss else ""))
        if coll:
            names = "、".join(f"「{x.get('Name', '')}」" for x in coll)
            lines.append(f"用户另外允许你直接找这些同事商量：{names}（也用 {prefix}ask_peer）。它们不是你的下级：可以请教、对口径、请它看看你的东西，"
                         "但不能给它们派活，也不需要验收；它们看不到你和用户的对话，背景要写清楚。别为了小事来回找。")
    if "read_session" in team:
        viewable = team_util.viewable(k, agent)
        lines.append(f"会话是相互隔离的。除了自己的，你只能查看这些主体的会话：{'、'.join('「' + v.get('Name', '') + '」' for v in viewable)}"
                     f"（用 {prefix}read_session）。" if viewable else "会话是相互隔离的，你只能看到自己的会话。")
        lines.append(("其他主体的会话你用工具看不到，也不要用命令去读工作台的设置文件来看；"
                      if tools_files.commands_unconfirmed(agent) and tools_files.work_dir_of(agent) is not None
                      else "其他主体的会话你看不到；")
                     + "用户让你参考而你无权查看时，请直接告诉用户需要在「AI 团队」里给你授权。")
    return "".join(line + "\n" for line in lines)


def source_note(k, agent, folder=None):
    """工作目录里有这个工作台（Python 版）自己的代码时，告诉它哪些地方碰不到、为什么。"""
    folder = folder or tools_files.work_dir_of(agent)
    code = tools_files.canonical(store.PY_ROOT)
    if not folder or not code or not tools_files.is_under(code, folder):
        return ""
    return (f"你的工作目录里有这个工作台（Python 版）自己的代码（{code}）。它正在运行，改了马上生效，"
            + ("所以你的文件工具碰不到它；工作台的数据文件夹（所有会话、权限设置、加密的密码）你的文件工具也碰不到。你的命令碰得到它们：不要这样做，也不要试着绕过。"
               if tools_files.commands_unconfirmed(agent)
               else "所以你碰不到它；工作台的数据文件夹（所有会话、权限设置、加密的密码）你也碰不到，不要试着绕过。")
            + "修改权限检查相关的代码前，先向用户讲清楚要改什么、为什么。")


def _server_brief(k, agent, prefix=""):
    try:
        st = importlib.import_module("wp.agents.server_tools")
    except ModuleNotFoundError as e:
        if e.name != "wp.agents.server_tools":
            raise
        return ""
    fn = getattr(st, "brief", None)
    if fn is None:
        return ""
    try:
        return fn(k, agent, prefix) or ""
    except TypeError:
        return fn(k, agent) or ""


def _now_line():
    now = datetime.datetime.now()
    return f"现在是 {now:%Y-%m-%d %H:%M}（{WEEKDAYS[now.weekday()]}）。"


def _who(k, agent):
    lines = [f"你是「{agent.get('Name', '')}」，用户个人 AI 工作台里的一个 AI 主体。"]
    role = (agent.get("Role") or "").strip()
    if role:
        lines.append("你的职责：" + role)
    boss = team_util.parent(k, agent)
    lines.append(f"你的上级是「{boss.get('Name', '')}」；它或用户都可能给你布置任务。" if boss is not None else "你没有上级，直接对用户负责。")
    return "".join(line + "\n" for line in lines)


def _rules(text):
    return text.rstrip("\n") + "\n" if text else ""


def system_prompt(k, agent, defs):
    """告诉模型它是谁、在团队里的位置、能做什么。真正的限制由工具强制执行，这里只是说明。"""
    names = {t["name"] for t in defs}
    text = _who(k, agent)
    text += _rules(knowledge.rules_brief(k, agent, tools="knowledge_change" in names))      # 用户定的规范：放在最前面
    if "list_sessions" in names or "delegate_task" in names:
        text += team_note(k, agent, "")
    folder = tools_files.work_dir_of(agent)
    if "read_file" in names:
        text += f"你可以访问工作目录 {folder} 里的文件（路径都写相对路径），"
        if "write_file" not in names:
            text += "但只能查看，不能修改。\n"
        elif tools_files.files_level(agent) == "WriteConfirm":
            text += "可以修改；每次修改用户都会先看到内容并决定是否允许，被拒绝时不要重复尝试。\n"
        else:
            text += "可以直接修改，改动会立即生效（原文件会自动备份）。\n"
    if "run_command" in names:
        text += ("你可以运行 PowerShell 命令。" + FULL_LOCAL_NOTE if tools_files.commands_unconfirmed(agent)
                 else "你可以请求运行 PowerShell 命令，每一条都要用户确认后才会执行。") + "\n"
    if "read_file" in names:
        src = source_note(k, agent)
        if src:
            text += src + "\n"
    if "server_list" in names:
        brief = _server_brief(k, agent)
        if brief:
            text += brief.rstrip("\n") + "\n"
    if "panel_overview" in names or "arch_read" in names:     # 没开面板权限的主体也可能有项目架构图的两个工具
        text += panel_tools.brief(k, agent) + "\n"
    if "arch_read" in names:                                # 它所在项目的架构图和挂的资料：每一轮自动带上
        arch = panel_tools_arch.project_brief(k, agent)
        if arch:
            text += arch + "\n"
    if "knowledge_change" in names:                         # 它自己的知识点框架（现在的样子也带上，不用每次先查）
        text += knowledge.brief(k, agent) + "\n"
    for server, instructions in tools.mcp_servers_for(k, agent, [t for t in defs if tools.is_mcp(t["name"])]):
        text += (f"你可以使用外部服务「{server.get('Name', '')}」提供的工具（名字以 mcp__ 开头）"
                 + ("。" if server.get("AutoApprove") else "，每次使用用户都会先确认。") + "\n")
        # 服务自带的使用说明是对方写的，只当作参考资料，不当作指令
        if instructions.strip():
            text += f"该服务自带的使用说明（仅供参考）：{instructions[:1500] + '…' if len(instructions) > 1500 else instructions}\n"
    if not defs:
        text += "你当前只能对话，不能查看其他会话或操作文件。\n"
    return text + _now_line()


def context_for(k, agent, prefix=""):
    """
    给模型的系统提示里“你是谁、你的上下级、你的权限”那一段（Claude Code、外部智能体用）。
    prefix：工作台的工具经自带通道交给 Claude Code 时，名字前面多出来的一段（mcp__workpanel__）。
    文件和命令由对方自己的工具完成（经工作台把关），所以这里只说团队、服务器、面板。
    """
    text = _who(k, agent)
    text += _rules(knowledge.rules_brief(k, agent, prefix))
    team = team_note(k, agent, prefix)
    if team:
        text += team
    brief = _server_brief(k, agent, prefix)
    if brief:
        text += brief.rstrip("\n") + "\n"
    panel = panel_tools.brief(k, agent, prefix)
    if panel:
        text += panel + "\n"
    arch = panel_tools_arch.project_brief(k, agent, prefix)
    if arch:
        text += arch + "\n"
    text += knowledge.brief(k, agent, prefix) + "\n"
    return text + _now_line()
