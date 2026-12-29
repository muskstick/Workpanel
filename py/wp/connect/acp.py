"""
外部智能体接入，走 ACP（Agent Client Protocol）v1，同 C# Acp：工作台在本机启动对方的程序（比如 dsh --profile acp），
通过它的标准输入输出收发消息。和普通 AI 的区别是：
  普通 AI   —— 工作台自己跑“想 → 用工具 → 再想”的循环，工具由工作台执行，权限由工作台强制。
  外部智能体 —— 整个循环和所有工具都在对方那边。工作台只负责递话、显示进展，
               以及在对方“请求许可”时按主体的权限设置把关。对方不来问的操作，工作台拦不住。
所以工作目录和工作台自己的文件夹重叠时整个拒绝（fence_clash）。
工作台自己的工具（派活、服务器、面板、知识点）经工具通道交给它（见 acp_connection 和 tool_relay）：这些工具由工作台执行，
权限照常由工作台强制，和别的 AI 用它们时一样。

连接按 AI 条目各一个，放在 k.runtime["acp"]["live"]（AI 编号 → 连接）。
"""
import importlib
import json
import os
import threading
import time
from concurrent.futures import CancelledError
from pathlib import Path

from wp.connect import acp_connection, confirm, fence, mcp, mcp_base, proxy_env, steering, stdio_pipe, tool_relay
from wp.core import secret

RELAY_GRACE = 1.0       # 用户插话时，正在执行的工作台工具（比如等下级的派活）先给一秒钟交回结果，再请对方停下
REMINDERS = 3           # 还有汇报没验收就要结束时，最多提醒几次
RELIST_WAIT = 1.0       # 交给它的工具变了：等它重新取清单的时间，过了就关掉会话再接着（见 Connection.reopen_session）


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


def can_login(ai) -> bool:
    """设置页的「登录…」按钮：只有 Grok Build（grok）有官方的登录命令可以替用户打开。"""
    return (ai or {}).get("Protocol") == "acp" and acp_connection.program_name(ai.get("Command")) == "grok"


def login(k, ai):
    """
    打开 Grok Build 自己的登录（grok login：一个看得见的命令行窗口，它会打开浏览器）。整个登录在它和浏览器之间完成，
    工作台不经手账号和密码，登录存在它自己的文件夹（~/.grok）里。别的外部智能体在它们自己的程序里登录。
    """
    if not can_login(ai):
        raise RuntimeError("这个外部智能体要在它自己的程序里登录，工作台没法替它打开登录。")
    command = ai.get("Command") or ""
    exe = acp_connection.locate(command)
    if exe is None:
        raise RuntimeError(f"找不到命令「{command}」。请先装好 Grok Build（安装方法见 docs.grok.com），或者填写 grok.exe 的完整路径。")
    proxy_env.ready(k, ai)          # 登录也要联网：这个 AI 设了代理的话一并带上
    env = dict(os.environ)
    proxy_env.apply(k, ai, env)
    stdio_pipe.env_set(env, "GROK_DISABLE_AUTOUPDATER", "1")
    for key, value in mcp.parse_pairs(secret.get(ai, "Env"), "=").items():
        stdio_pipe.env_set(env, key, value)
    _launch([exe, "login"], env)


def _launch(args, env):
    """在一个看得见的命令行窗口里运行（出错时停住，好让人看清楚）。测试里换掉它。"""
    import subprocess
    line = subprocess.list2cmdline(args)
    subprocess.Popen('cmd /c "' + line + ' || pause"', env=env, creationflags=0x00000010)      # CREATE_NEW_CONSOLE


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


def _rules(k, agent, tools=False):
    """用户在知识点栏里定的规范（见 wp.agents.knowledge.rules_brief）；没有就是空字符串。tools：它有没有知识点工具。"""
    try:
        from wp.agents import knowledge
        return knowledge.rules_brief(k, agent, tools=tools)
    except Exception:
        return ""


def _call(module, fn, *args, default=""):
    """别的那一块的函数（不在、调法对不上或出错时返回 default，不耽误这一轮）。"""
    try:
        f = getattr(importlib.import_module("wp.agents." + module), fn, None)
        return f(*args) if f is not None else default
    except Exception:
        return default


def briefing(k, agent):
    """
    工作台交给它的工具怎么用、团队里的情况：和 Claude Code 写进系统提示的是同一份说明（工具名不带前缀）。
    外部智能体没有系统提示可写，所以写在话的前面：新会话的第一句，以后只在情况变了时再写（见 _situation_key）。
    """
    parts = [f"工作台把它自己的工具放在一个叫「{tool_relay.SERVER_NAME}」的 MCP 服务里交给了你（调用时服务名就是 {tool_relay.SERVER_NAME}；在你那边工具名前面可能多一段前缀）。"
             "这些工具由工作台执行，用户给你的权限也由工作台把关：被拒绝时不要换个办法绕过，直接告诉用户。"]
    for text in (_call("runner", "team_note", k, agent, ""), _call("server_tools", "brief", k, agent, ""),
                 _call("panel_tools", "brief", k, agent, ""), _call("panel_tools_arch", "project_brief", k, agent, ""),
                 _call("knowledge", "brief", k, agent, "")):
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "【工作台里的情况】\n" + "\n".join(parts)


def _situation_key(k, agent, names):
    """决定要不要再交代一遍的那几样：交给它的工具、团队、分给它的服务器和档位、面板权限。"""
    servers = []
    for s, _lv in _call("server_tools", "granted", k, agent, default=[]) or []:
        servers.append([s.get("Id"), _call("server_tools", "access_text", k, agent, s)])
    return json.dumps([sorted(n for n in names if n), _call("runner", "team_note", k, agent, ""), servers,
                       bool(agent.get("PanelAccess"))], ensure_ascii=False, sort_keys=True)


def _unreviewed(k, agent, ctx):
    """上级验收打开时，它还没验收的下级（“「甲」、「乙」”）；没有就是空字符串。"""
    if getattr(ctx, "job", None) is None:
        return ""
    names = _call("runner", "unreviewed", k, agent, ctx)
    return names if isinstance(names, str) else ""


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
    relay, relay_alone = conn.relay_of(sid)
    if relay is not None:
        relay.bind(ctx, None)       # 先按这一轮看一眼交给它的工具（真正的一段在下面绑定）；变了会通知它重新取
        if not relay.up_to_date(RELIST_WAIT) and conn.can_close and conn.can_resume:
            # 它不理会通知（Grok Build 就这样）：关掉会话再接着，让它重新启动工具通道
            relay.unbind(None)
            sid, is_new = conn.reopen_session(agent, cwd, sid)
            relay, relay_alone = conn.relay_of(sid)
            if relay is not None:
                relay.bind(ctx, None)
    names = relay.offered() if relay is not None else []
    parts = []
    # 对方有自己的记忆，所以只在新会话的第一句话里交代一次“你是谁”
    if is_new:
        parts.append(preface(k, agent) + "\n")
    rules = _rules(k, agent, tools=any(n.startswith("knowledge_") for n in names))
    if rules:                   # 用户定的规范：每一句都带上，免得它做着做着偏了
        parts.append(rules + "\n")
    if relay is not None:
        # 工作台交给它的工具、团队和服务器的情况：新会话（或工作台重启后接着的会话）交代一次，以后变了才再交代
        key = _situation_key(k, agent, names)
        if conn.briefed.get(sid) != key:
            parts.append(briefing(k, agent) + "\n")
            conn.briefed[sid] = key
        else:
            seen = _call("server_tools", "_viewing", k, agent)      # 用户此刻在「服务器」栏目里看的东西：每一句都带上
            if isinstance(seen, str) and seen.strip():
                parts.append(seen.strip() + "\n")
    if from_agent:
        parts.append(f"【上级「{from_agent.get('Name')}」交给你的任务】")
    parts.append(prompt)
    text = "\n".join(parts)
    last_text = ""
    reminders = 0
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
        if relay is not None:
            relay.bind(ctx, step)   # 这一段里它调工作台的工具：权限、确认框、停止都跟着这一段
            turn.relay, turn.relay_names, turn.relay_alone = relay, tuple(relay.offered()), relay_alone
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
                # 用户插话：对方没法边做边听，先请它停下这一段，再把话交过去。之前做过的它都记得。
                # 它正在等工作台的工具（比如等下级做完）：插话时下级已经转到后台，派活那一步马上交回——先让它拿到这个结果再停
                if relay is not None and not any(n.get("interrupt") for n in steered):
                    end = time.monotonic() + RELAY_GRACE
                    while relay.busy() and time.monotonic() < end and not cancel.is_set():
                        time.sleep(0.05)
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
            # 上级验收：交下去的事还有汇报没验收就要结束了，提醒它（最多三次，再不验收就照实说明）
            names = _unreviewed(k, agent, ctx) if relay is not None and stop in ("", "end_turn") else ""
            if names:
                if reminders < REMINDERS:
                    reminders += 1
                    emit("status", f"（工作台提醒它：{names}的汇报还没有验收）")
                    text = _call("runner", "reminder", names, "") or (
                        f"【工作台提醒】{names}已经把交给它的事汇报给你了，你还没有验收。请逐个认真检查：合格就用 accept_report 验收通过，"
                        "不合格就用 send_back 打回并写清楚哪里不行。都验收了，再给出你的最终答复。")
                    continue
                emit("status", f"（提醒了 {REMINDERS} 次，它还是没有验收{names}的汇报就结束了。需要的话请让它接着检查。）")
            note = {"refusal": "（对方拒绝了这次请求）", "max_tokens": "（达到对方的输出长度上限，回答可能不完整）",
                    "max_turn_requests": "（对方这一轮已经连续操作了太多步，先停下了）", "cancelled": "（已停止）"}.get(stop)
            if stop == "cancelled" and turn.refused:
                note = "（有操作被拒绝了，对方停下了这一轮）"       # Grok Build 被拒绝后会自己停下（实测），不是用户点了停止
            if note:
                emit("status", note)
            elif not last_text:
                emit("status", "（对方没有返回文字）")
            return {"text": last_text, "error": ""}
        finally:
            if conn.turns.get(sid) is turn:
                del conn.turns[sid]
            step.set()          # 这一段因为出错、停止或者插话结束时，还开着的确认框照样作废
            if relay is not None:
                relay.unbind(step)  # 两段之间它再来调工作台的工具：不做
