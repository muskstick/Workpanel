"""
外部智能体接入，走 ACP（Agent Client Protocol）v1，同 C# Acp：工作台在本机启动对方的程序（比如 dsh --profile acp），
通过它的标准输入输出收发消息。和普通 AI 的区别是：
  普通 AI   —— 工作台自己跑“想 → 用工具 → 再想”的循环，工具由工作台执行，权限由工作台强制。
  外部智能体 —— 整个循环和所有工具都在对方那边。工作台只负责递话、显示进展，
               以及在对方“请求许可”时按主体的权限设置把关。对方不来问的操作，工作台拦不住。
所以工作目录和工作台自己的文件夹重叠时整个拒绝（fence_clash）。

连接按 AI 条目各一个，放在 k.runtime["acp"]["live"]（AI 编号 → 连接）。
"""
import importlib
import os
import threading
import time
from concurrent.futures import CancelledError
from pathlib import Path

from wp.connect import acp_connection, confirm, fence, mcp, mcp_base, steering
from wp.core import secret


def _rt(k):
    return k.runtime.setdefault("acp", {"live": {}, "opening": {}, "lock": threading.RLock()})


def ensure(k, ai):
    """这个 AI 条目的连接；没有就启动对方的程序并握手（同时有几处要，只启动一次）。"""
    rt = _rt(k)
    aid = ai.get("Id")
    with rt["lock"]:
        existing = rt["live"].get(aid)
        if existing is not None:
            # 用户改过启动命令、参数或环境变量（比如刚填了密钥）：空闲时换成按新设置启动的程序
            if existing.signature == acp_connection.signature_of(ai) or existing.turns:
                return existing
            disconnect(k, ai)
        attempt = rt["opening"].get(aid)
        mine = attempt is None
        if mine:
            attempt = {"done": threading.Event(), "conn": None, "error": None}
            rt["opening"][aid] = attempt
    if not mine:
        attempt["done"].wait()
        if attempt["error"] is not None:
            raise attempt["error"]
        return attempt["conn"]
    conn = acp_connection.Connection(k, ai)
    try:
        conn.open()

        def closed():
            with rt["lock"]:
                if rt["live"].get(aid) is conn:
                    del rt["live"][aid]
        conn.on_closed = closed
        with rt["lock"]:
            rt["live"][aid] = conn
        attempt["conn"] = conn
        return conn
    except BaseException as e:
        conn.dispose()
        attempt["error"] = e
        raise
    finally:
        with rt["lock"]:
            if rt["opening"].get(aid) is attempt:
                del rt["opening"][aid]
        attempt["done"].set()


def disconnect(k, ai):
    rt = _rt(k)
    with rt["lock"]:
        conn = rt["live"].pop(ai.get("Id"), None)
    if conn is not None:
        conn.dispose()


def dispose_all(k):
    rt = _rt(k)
    with rt["lock"]:
        conns = list(rt["live"].values())
        rt["live"].clear()
    threads = [threading.Thread(target=c.dispose, daemon=True) for c in conns]
    for t in threads:
        t.start()
    for t in threads:
        t.join(3)


def test(k, ai) -> str:
    """设置页的“测试连接”：重新启动对方的程序并握手，不发任何任务（不花钱）。返回给人看的说明，失败时抛出原因。"""
    disconnect(k, ai)
    conn = ensure(k, ai)
    summary = f"已连上「{conn.agent_name}」。" + ("它支持重启后接着之前的会话。" if conn.can_resume
                                              else "它不支持恢复会话，工作台重启后它会忘记之前聊过的内容。")
    # 握手不会检查模型的密钥，要等真正发任务时才知道。对 DSH 先帮用户看一眼，免得聊天时才报错。
    if _is_dsh(ai, conn) and not _dsh_key_likely_configured(ai):
        summary += ("\n注意：还没有发现 DeepSeek 的 API 密钥，发任务时会失败。请在上面的“环境变量”里写一行 DEEPSEEK_API_KEY=你的密钥，"
                    "再点一次「测试连接」。（如果你已经在 DSH 自己的界面里配过密钥，可以忽略这条。）")
    return summary


def _is_dsh(ai, conn):
    return "deepseek" in conn.agent_name.lower() or os.path.splitext(os.path.basename(ai.get("Command") or ""))[0].lower() == "dsh"


def _dsh_key_likely_configured(ai):
    env = mcp.parse_pairs(secret.get(ai, "Env"), "=")
    if any(key.upper() == "DEEPSEEK_API_KEY" and value for key, value in env.items()):
        return True
    if os.environ.get("DEEPSEEK_API_KEY"):
        return True
    try:
        home = next((v for key, v in env.items() if key.upper() == "DSH_HOME" and v), None) or \
            os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
        # DSH 自己保存密钥的地方（由它的界面写入）：只看这一层有没有名字里带 credential 的文件
        return os.path.isdir(home) and any("credential" in n.lower() for n in os.listdir(home))
    except OSError:
        return False


def friendly(ai, message):
    """把对方的报错翻成用户能照着做的话；认不出来的原样带上。"""
    if "no api key" in message.lower() or "DEEPSEEK_API_KEY" in message:
        return (f"「{ai.get('Name')}」还没有配置模型的 API 密钥。请点左下角「设置」→ 选中它 → 在“环境变量”里写一行 "
                f"DEEPSEEK_API_KEY=你的密钥，再回来重试。（对方的原话：{message}）")
    return "外部智能体报告出错：" + message


def workspace(k, agent):
    """外部智能体的工作目录：主体设置了就用它的；没设置就给一个专属的空文件夹，避免它在用户的文件里乱逛。"""
    return fence.external_work_dir(agent) or fence.private_folder(k, agent)


def preface(k, agent):
    text = f"（背景：你现在接入了用户的个人 AI 工作台，在这里的名字是「{agent.get('Name')}」。"
    if (agent.get("Role") or "").strip():
        text += f"用户给你的职责是：{agent['Role'].strip()}。"
    try:
        from wp.agents import org
        boss = org.parent(k, agent)
    except Exception:
        boss = None
    if boss:
        text += f"你的上级是「{boss.get('Name')}」，它或用户都可能给你布置任务。"
    return text + "）"


def _rules(k, agent):
    """用户在知识点栏里定的规范（见 wp.agents.knowledge.rules_brief）；没有就是空字符串。"""
    try:
        from wp.agents import knowledge
        return knowledge.rules_brief(k, agent, tools=False)
    except Exception:
        return ""


def _check_fence(k, agent, cwd):
    """外部智能体自己读写文件、不来逐个请求许可，工作台没法在工作目录里划出禁区：重叠时只能整个拒绝。"""
    clash = fence.fence_clash(k, agent, cwd)
    if clash is None:
        return
    if fence.external_work_dir(agent) is None:
        raise RuntimeError(f"工作台给这个主体准备的专属文件夹（{cwd}）落在了工作台自己的数据或程序文件夹里。它由外部智能体驱动，"
                           "工作台没法替它挡住那里的文件，请到「AI 团队」里给它选一个不包含这些文件夹的工作目录。")
    if fence.is_private_fence(clash):
        raise RuntimeError(f"这个主体的工作目录和工作台给各个主体准备的专属文件夹（{clash[0]}）重叠。它由外部智能体驱动，"
                           "工作台没法替它挡住别的主体放在那里的文件，请到「AI 团队」里给它换一个工作目录。")
    raise RuntimeError("这个主体的工作目录把工作台自己的数据或程序文件夹也包了进去。它由外部智能体驱动，工作台没法替它挡住里面的文件，"
                       "请到「AI 团队」里给它换一个不包含这些文件夹的工作目录。（由 Claude Code 驱动的主体可以用这样的工作目录。）")


def _send_cancel(conn, sid):
    """请对方停下这一段（session/cancel）。不等它写完，返回 Pending 好看出是不是一直没写进去。"""
    try:
        return conn.notify("session/cancel", {"sessionId": sid})
    except Exception:
        return None


def _drop_if_stuck(k, ai, conn, sent):
    """十秒了连“请停下”都没写进去：对方已经不读输入了。结束这个程序，下次重新启动。"""
    if sent is not None and not sent.done.is_set() and _rt(k)["live"].get(ai.get("Id")) is conn:
        disconnect(k, ai)


def _safe(k, on_event):
    def emit(kind, data=None):
        if on_event is None:
            return
        try:
            on_event(kind, data)
        except Exception:
            import sys
            k.report(sys.exc_info(), "显示外部智能体的进展")
    return emit


def run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=None):
    """
    把一条消息交给由外部智能体驱动的主体，等它干完。返回 {"text", "error"}（被停止时还有 "cancelled": True）。
    进展经 on_event 报告，种类同 claude_code.run_turn。
    """
    emit = _safe(k, on_event)
    if from_agent is None:
        from_agent = getattr(ctx, "from_agent", None)       # 引擎的 RunContext：把这件事交下来的上级
    try:
        return _run(k, agent, ai, prompt, ctx, emit, from_agent)
    except CancelledError:
        return {"text": "", "error": "已停止", "cancelled": True}
    except Exception as e:
        code = getattr(e, "acp_code", None)
        return {"text": "", "error": friendly(ai, str(e)) if code is not None else (str(e) or type(e).__name__)}


def attachment_blocks(conn, atts):
    """
    用户附上的文件、图片 → ACP 的内容块。对方说过能收图片（promptCapabilities.image）才把图片直接交过去，
    不能收的只告诉它图片存在哪里；文字文件的内容、别的文件的位置写成文字。
    """
    if not atts:
        return []
    attaching = importlib.import_module("wp.agents.attachments")
    caps = getattr(conn, "capabilities", None) or {}
    prompt_caps = caps.get("promptCapabilities") if isinstance(caps.get("promptCapabilities"), dict) else {}
    images = prompt_caps.get("image") is True
    out = []
    for a in atts:
        if isinstance(a, dict) and a.get("Kind") == "image" and not images:
            out.append({"type": "text", "text": attaching.as_text([a])})
            continue
        for p in attaching.parts([a]):
            if p.get("type") == "image":
                out.append({"type": "image", "mimeType": p.get("media_type") or "image/png", "data": p["data"]})
            else:
                out.append({"type": "text", "text": p.get("text") or ""})
    return out


def _run(k, agent, ai, prompt, ctx, emit, from_agent):
    cancel = confirm.cancel_of(ctx) or threading.Event()
    cwd = workspace(k, agent)
    _check_fence(k, agent, cwd)
    conn = ensure(k, ai)
    if cancel.is_set():
        raise CancelledError()
    sid, is_new = conn.ensure_session(agent, cwd)
    parts = []
    # 对方有自己的记忆，所以只在新会话的第一句话里交代一次“你是谁”
    if is_new:
        parts.append(preface(k, agent) + "\n")
    rules = _rules(k, agent)
    if rules:                   # 用户定的规范：对方没有工作台的工具，每一句都带上，免得它做着做着偏了
        parts.append(rules + "\n")
    if from_agent:
        parts.append(f"【上级「{from_agent.get('Name')}」交给你的任务】")
    parts.append(prompt)
    text = "\n".join(parts)
    last_text = ""
    extra = attachment_blocks(conn, getattr(ctx, "attachments", None))     # 用户附上的文件、图片：只跟第一段一起交过去
    while True:
        # 开工之前用户就插了话：一起交过去
        early = steering.take(ctx)
        if early:
            text += "\n\n" + steering.wrap(early)
            steering.delivered(ctx, early, emit)

        # 每一段有自己的取消开关：用户插话时只停这一段，开着的确认框跟着作废
        step = threading.Event()
        turn = acp_connection.Turn(k, agent, ctx, step, emit)
        conn.turns[sid] = turn
        try:
            request = conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}] + extra})
            extra = []
            steered = []
            while not request.done:
                if cancel.is_set():
                    break
                steered = steering.take(ctx)
                if steered:
                    break
                request.event.wait(0.2)
            if cancel.is_set() and not request.done:
                # 用户点了停止：通知对方，再等它收尾（它会把这一轮以“已取消”结束）
                step.set()
                sent = _send_cancel(conn, sid)
                mcp_base.wait_any([request], 10)
                _drop_if_stuck(k, ai, conn, sent)
                raise CancelledError()
            if steered:
                # 用户插话：对方没法边做边听，先请它停下这一段，再把话交过去。之前做过的它都记得
                step.set()
                # 手头还没做完的操作：是用户叫停的，不是失败（先写上，对方随后报来的“失败”就不再盖上去）
                for call_id, entry in list(turn.tools.items()):
                    if not entry["settled"]:
                        turn.settle(call_id, "被打断", False)
                sent = _send_cancel(conn, sid)
                end = time.monotonic() + 10
                while not request.done and not cancel.is_set() and time.monotonic() < end:
                    request.event.wait(0.2)
                if cancel.is_set() and not request.done:
                    steering.back(ctx, steered, emit, "用户停止了这一轮")
                    raise CancelledError()
                if not request.done:
                    _drop_if_stuck(k, ai, conn, sent)
                    steering.lost(ctx, steered, "外部智能体等了十秒也没停下", emit)
                    raise RuntimeError("请外部智能体停下来接着听你插的话，它等了十秒也没停下。这句插话没能交给它。")
                if turn.last_text:
                    last_text = turn.last_text
                text = steering.wrap(steered, stopped=True)
                steering.delivered(ctx, steered, emit)
                continue

            try:
                result = request.result()
            except Exception as e:
                if getattr(e, "acp_code", None) is not None:
                    raise RuntimeError(friendly(ai, str(e)))
                raise
            if turn.last_text:
                last_text = turn.last_text
            # 它刚做完，用户正好插了话：接着交过去
            notes = steering.take(ctx)
            if notes:
                text = steering.wrap(notes)
                steering.delivered(ctx, notes, emit)
                continue
            stop = result.get("stopReason") if isinstance(result.get("stopReason"), str) else ""
            note = {"refusal": "（对方拒绝了这次请求）", "max_tokens": "（达到对方的输出长度上限，回答可能不完整）",
                    "max_turn_requests": "（对方这一轮已经连续操作了太多步，先停下了）", "cancelled": "（已停止）"}.get(stop)
            if note:
                emit("status", note)
            elif not last_text:
                emit("status", "（对方没有返回文字）")
            return {"text": last_text, "error": ""}
        finally:
            if conn.turns.get(sid) is turn:
                del conn.turns[sid]
            step.set()          # 这一段因为出错、停止或者插话结束时，还开着的确认框照样作废
