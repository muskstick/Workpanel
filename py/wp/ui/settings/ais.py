"""
「设置 → AI 接入」（和 C# 版 SettingsView 一样）：左边是已绑定的 AI，右边改选中的那个。

- 从常用服务快速填入（预设在 wp.connect.presets）；名称、接口类型；
- 普通 AI：接口地址、API 密钥（加密保存）、模型（可以“获取最新模型”）、通用提示词、温度、最大输出长度、
  是否支持工具调用；
- 外部智能体（acp）：启动命令、参数、环境变量（加密保存）；
- Claude Code：用 Claude 账号登录，或者用别家的套餐（PlanMode）；程序的位置（留空自动找）和它是哪一份
  （OwnClaudeBtn：放进工作台里 / 检查更新）；「登录 Claude 账号…」；环境变量；
- 「思考程度」（EffortBox，存在 "Effort"）：只列这个模型真正有的档位，没有的说明原因（见 wp.connect.effort）；列表第二行也写出来；
- 「上下文」（ContextBox，存在 "Context"）：完整，还是省 token（只原样带最近几轮 + 进展摘要，见 wp.agents.context）；
- 每个 AI 单独的代理（加密保存），下面一行说明填的是什么；
- 测试连接、设为默认、解除绑定。

改了就存盘（打字时稍等一下再存）并发出「ais-changed」。别人那一块（ai_client、claude_code、net、presets、acp）
都在用到时才去取，还没搬过来时说明一句，不出错。

problem(k, ai) / summary(ai) 也给聊天方框用（“⚠ 某某 还没填 API 密钥，请到「设置」补上”）。
"""
import ipaddress
import sys
import threading
import urllib.parse

import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets

from wp.agents import context
from wp.connect import effort
from wp.core import model, secret, store
from wp.ui import dialogs, theme
from wp.ui.widgets import pickers

ACCOUNT_INTRO = ("用的是 Anthropic 官方的 Claude Code 程序和你的 Claude 账号（订阅），不需要 API 密钥。登录在 Claude Code 自己的窗口和浏览器里完成，"
                 "工作台看不到、也不保存你的账号和密码。用量算在你的 Claude 订阅额度里。")
PLAN_INTRO = ("用的还是 Anthropic 官方的 Claude Code 程序，但让它连到别家的套餐接口（智谱、Kimi、阿里云百炼、火山方舟等的 Coding Plan 一类）。"
              "这类套餐大多规定只能在指定的编程工具里、由订阅人本人使用，Claude Code 在各家的支持名单上，所以由它去调用，工作台自己不直接调套餐接口。"
              "具体规则以各家为准；请不要拿套餐去跑批量或无人值守的任务。")
INVALID_PROXY = ("“代理”一栏里填的内容看不懂。可以填 主机:端口，或带账号的四种写法之一（比如 主机:端口:用户名:密码），"
                 "或者代理 API 的提取链接；不想用代理就清空。")
NO_SOCKS = ("Claude Code 不支持 SOCKS 代理。请改填 HTTP 代理（多数代理软件同时提供一个 HTTP 端口或“混合端口”；"
            "代理服务商一般也能选 HTTP 协议）。")
PRESET_INTRO = ("列表按服务商排。同一家常有两种连接：按量付费的 API，和包月的套餐（Coding Plan 一类）——两者的接口地址和密钥都不一样，"
                "每一项下面写着它连的地址。套餐各家大多规定只能在指定的编程工具里用，所以交给官方的 Claude Code 程序去调用。"
                "不少服务还分国内版和国际版，同样互不通用，请选和你申请密钥的网站对应的那一项。")
PROTOCOLS = [("openai", "OpenAI 兼容接口（大多数服务）"), ("anthropic", "Claude 原生接口"),
             ("acp", "外部智能体（如 DSH，自己会动手干活）"), ("claude-code", "Claude Code（Claude 账号，或别家的套餐）"),
             ("codex", "Codex（ChatGPT 账号，花 Codex 的额度）")]
CODEX_INTRO = ("用的是 OpenAI 官方的 Codex 程序和你的 ChatGPT 账号，不需要 API 密钥，用量算在你 ChatGPT 账号的 Codex 额度里。"
               "登录在 Codex 自己的窗口和浏览器里完成，工作台看不到、也不保存你的账号和密码。\n"
               "Codex 在这里只负责“想”：它自带的运行命令、改文件、浏览器、插件等功能都关掉了，要读写文件、运行命令、派活，"
               "用的是工作台自己的工具，能做什么由「AI 团队」里每个主体的权限决定（和普通 AI 一样，默认什么都不能碰）。\n"
               "工作台用自己的一份 Codex 设置（在数据文件夹里），和你平时用的 Codex 分开：不会用到你在那边装的插件、记的记忆，"
               "所以第一次要在这里单独登录一次。")
GREEN = "#1E8E4E"


# ───────────────────────── 给别处也用的：这个 AI 还缺什么、列表里的第二行 ─────────────────────────

def host_of(url):
    try:
        return (urllib.parse.urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def is_local_service(ai):
    """跑在本机或局域网里的服务（比如 Ollama）通常不需要密钥。"""
    host = host_of(ai.get("BaseUrl"))
    if not host:
        return False
    if host in ("localhost", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and (ip.is_loopback or ip.is_private)


def env_pairs(text):
    """“名称=值”一行一个 → [(名称, 值)]（和 C# 版 Mcp.ParsePairs 一样：空行、没有等号的行跳过）。"""
    out = []
    for line in (text or "").replace("\r", "").split("\n"):
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            out.append((key, value.strip()))
    return out


def has_plan_key(ai):
    if secret.get(ai, "ApiKey").strip() or is_local_service(ai):
        return True
    return any(key.upper() in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY") and value
               for key, value in env_pairs(secret.get(ai, "Env")))


def parse_proxy(text):
    """(种类, 值)。种类见 wp.connect.net.parse_proxy；那一块还没搬过来时只认得“留空”和 direct。"""
    net = pickers.optional("wp.connect.net")
    fn = getattr(net, "parse_proxy", None) if net else None
    if fn is not None:
        try:
            return fn(text or "")
        except Exception:
            return "invalid", None
    t = (text or "").strip()
    return ("", None) if not t else ("direct", None) if t.lower() == "direct" else ("unknown", t)


def proxy_parts(value):
    """把代理的“值”拆成 (主机, 端口, 用户名)。值可能是网址文字、dict 或者带 hostname / port 的对象。"""
    if value is None:
        return "", "", ""
    if isinstance(value, dict):
        get = lambda *names: next((value[n] for n in names if value.get(n) not in (None, "")), "")
        return str(get("host", "Host", "hostname")), str(get("port", "Port")), str(get("user", "User", "username"))
    if isinstance(value, str):
        text = value if "://" in value else "http://" + value
        try:
            u = urllib.parse.urlsplit(text)
            return u.hostname or "", str(u.port or ""), urllib.parse.unquote(u.username or "")
        except ValueError:
            return value, "", ""
    return (str(getattr(value, "hostname", "") or getattr(value, "host", "") or ""),
            str(getattr(value, "port", "") or ""), str(getattr(value, "username", "") or ""))


def proxy_problem(ai, text=None):
    kind, _value = parse_proxy(secret.get(ai, "Proxy") if text is None else text)
    if kind == "invalid":
        return INVALID_PROXY
    if kind == "socks" and model.is_claude_code(ai):
        return NO_SOCKS
    return ""


def locate_claude(k, ai):
    """Claude Code 程序在哪（找不到 None）；Claude Code 那一块还没搬过来时返回 False。"""
    cc = pickers.optional("wp.connect.claude_code")
    if cc is None or not hasattr(cc, "locate"):
        return False
    try:
        return cc.locate(k, ai)
    except Exception:
        k.report(sys.exc_info(), "查找 Claude Code")
        return None


def problem(k, ai):
    """这个 AI 还缺什么才能用；空字符串表示已经填全（和 C# 版 AiProfile.Problem 一样）。"""
    if ai is None:
        return ""
    if parse_proxy(secret.get(ai, "Proxy"))[0] == "invalid":
        return "代理地址填得不对"
    protocol = ai.get("Protocol") or "openai"
    if protocol == "claude-code":
        where = locate_claude(k, ai)
        if where is False:
            return "Claude Code 接入还没搬过来"
        if not where:
            return "在这台电脑上没有找到 Claude Code 程序"
        if not ai.get("PlanMode"):
            return ""
        if not (ai.get("BaseUrl") or "").strip():
            return "还没填套餐的接口地址"
        return "" if has_plan_key(ai) else "还没填套餐的密钥"
    if protocol == "acp":
        return "" if (ai.get("Command") or "").strip() else "还没填启动命令"
    if protocol == "codex":
        cx = pickers.optional("wp.connect.codex")
        if cx is None:
            return "Codex 接入还没搬过来"
        try:
            found = cx.locate(k, ai)
        except Exception:
            k.report(sys.exc_info(), "查找 Codex")
            found = None
        if found:
            return ""
        return "填的 Codex 位置找不到程序" if (ai.get("Command") or "").strip() else "在这台电脑上没有找到 Codex 程序"
    if not (ai.get("BaseUrl") or "").strip():
        return "还没填接口地址"
    if not (ai.get("Model") or "").strip():
        return "还没填模型名称"
    if not secret.get(ai, "ApiKey").strip() and not is_local_service(ai):
        return "还没填 API 密钥"
    return ""


def _is_grok(ai):
    """由 Grok Build（启动命令是 grok）驱动的外部智能体：设置页给它「登录 Grok 账号…」。"""
    import os
    return (ai or {}).get("Protocol") == "acp" and os.path.splitext(os.path.basename(ai.get("Command") or ""))[0].lower() == "grok"


def summary(ai):
    """列表里显示的第二行：普通 AI 显示模型名，外部智能体显示启动命令。"""
    protocol = ai.get("Protocol") or "openai"
    m = (ai.get("Model") or "").strip()
    if effort.value(ai):
        m += (" · " if m else "") + "思考：" + model.effort_label(effort.value(ai))
    if protocol == "claude-code" and ai.get("PlanMode"):
        return "Claude Code · 套餐 " + (host_of(ai.get("BaseUrl")) or "（还没填地址）") + (" · " + m if m else "")
    if protocol == "claude-code":
        return "Claude Code · " + (m + " · " if m else "") + "用 Claude 账号登录"
    if protocol == "codex":
        return "Codex · " + (m + " · " if m else "") + "用 ChatGPT 账号登录"
    if protocol == "acp":
        return ("外部智能体 · " + (ai.get("Command") or "") + " " + " ".join(ai.get("Args") or [])).strip()
    return m


def refresh_default(k):
    c = model.cfg(k)
    ais = c["Ais"]
    if ais and all(a.get("Id") != c.get("DefaultAiId") for a in ais):
        c["DefaultAiId"] = ais[0].get("Id")
    if not ais:
        c["DefaultAiId"] = ""


def forget_sessions(k, ai):
    """
    换了模型的来源之后，让用这个 AI 的主体下一轮从头开始：
    Claude Code 那边旧会话里的内容是按原来那家模型的格式存的，换一家接着聊可能直接被拒绝。
    """
    for agent in model.cfg(k)["Agents"]:
        if agent.get("AcpSessionAi") == ai.get("Id"):
            agent["AcpSessionId"] = ""


def merge_env(preset_env, existing):
    """换套餐预设时的环境变量：以新预设推荐的为准，用户自己加的其他行（比如代理）保留；上一家套餐的设置不带过来。"""
    lines = [l for l in (preset_env or "").replace("\r", "").split("\n") if l.strip()]
    for key, value in env_pairs(existing):
        upper = key.upper()
        if upper.startswith("ANTHROPIC_") or upper.startswith("CLAUDE_CODE_") or upper == "API_TIMEOUT_MS":
            continue
        lines.append(f"{key}={value}")
    return "\n".join(lines)


# ───────────────────────── 预设（wp.connect.presets）：字段名大小写都认 ─────────────────────────

def _snake(name):
    out = ""
    for i, ch in enumerate(name):
        if ch.isupper() and i and not name[i - 1].isupper():
            out += "_"
        out += ch.lower()
    return out


def pv(p, field, default=None):
    """读预设的一个字段：C# 那样的 BaseUrl，或者 base_url / baseurl，dict 或对象都行。"""
    names = [field, _snake(field), field.lower()] + (["openai_url"] if field == "OpenAiUrl" else [])
    for n in names:
        if isinstance(p, dict):
            if n in p:
                return p[n]
        elif hasattr(p, n):
            v = getattr(p, n)
            return v() if callable(v) else v
    return default


def preset_list():
    mod = pickers.optional("wp.connect.presets")
    if mod is None:
        return None
    for name in ("ALL", "All", "PRESETS", "presets", "all_presets", "all"):
        v = getattr(mod, name, None)
        if callable(v):
            try:
                v = v()
            except TypeError:
                continue
        if isinstance(v, (list, tuple)):
            return list(v)
    return []


def preset_fn(name):
    """预设模块里的函数（recognize、plan_only_name、other_billing、other_regions、is_auto_name）；没有返回 None。"""
    mod = pickers.optional("wp.connect.presets")
    if mod is None:
        return None
    camel = "".join(part.capitalize() for part in name.split("_"))
    return getattr(mod, name, None) or getattr(mod, camel, None)


def is_header(p):
    return bool(pv(p, "IsHeader")) or (pv(p, "Protocol") is None and (pv(p, "Label") or "").startswith("──"))


def detail(p):
    """下拉列表里每一项下面那行小字：连的是哪个地址、怎么计费、由谁调用。"""
    d = pv(p, "Detail")
    if d is not None:
        return d
    protocol = pv(p, "Protocol")
    url = pv(p, "BaseUrl") or ""
    if is_header(p) or protocol is None:
        return ""
    if pv(p, "Plan"):
        return f"{url}　·　包月套餐，由 Claude Code 调用"
    if pv(p, "PlanDirect"):
        return f"{url}　·　包月套餐（这家允许直接调用），用套餐的密钥"
    if protocol == "claude-code":
        return "不用填地址和密钥，在 Claude Code 里用 Claude 账号登录"
    if protocol == "acp":
        return pv(p, "DetailText") or "装在这台电脑上的另一个 AI 程序，由工作台启动"
    if protocol == "codex":
        return "不用填地址和密钥，由官方的 Codex 程序调用，用 ChatGPT 账号登录"
    if "localhost" in url:
        return f"{url}　·　本机运行，不需要密钥"
    return f"{url}　·　按量付费的 API，工作台直接调用"


def other_regions(p):
    fn = preset_fn("other_regions")
    if fn is not None:
        try:
            return fn(p) or ""
        except Exception:
            pass
    family = pv(p, "Family")
    regions = []
    for x in preset_list() or []:
        if family and pv(x, "Family") == family and pv(x, "Region") != pv(p, "Region") and pv(x, "Region") not in regions:
            regions.append(pv(x, "Region"))
    return "、".join(r for r in regions if r)


def is_auto_name(name):
    fn = preset_fn("is_auto_name")
    if fn is not None:
        try:
            return bool(fn(name))
        except Exception:
            pass
    return not (name or "").strip() or name == "新的 AI" or any(pv(p, "Name") == name for p in preset_list() or [])


class _PresetDelegate(QtWidgets.QStyledItemDelegate):
    """预设下拉列表：每一项两行，名字，下面是它连的地址和计费方式（分组标题那几行加粗、不能选）。"""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        extra = index.data(QtCore.Qt.ItemDataRole.UserRole + 1)
        return QtCore.QSize(size.width(), size.height() + (option.fontMetrics.height() + 2 if extra else 0) + 4)

    def paint(self, painter, option, index):
        extra = index.data(QtCore.Qt.ItemDataRole.UserRole + 1) or ""
        header = bool(index.data(QtCore.Qt.ItemDataRole.UserRole + 2))
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = opt.text
        opt.text = ""
        style = opt.widget.style() if opt.widget else QtWidgets.QApplication.style()
        style.drawControl(QtWidgets.QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        rect = option.rect.adjusted(8, 2, -6, -2)
        painter.save()
        font = QtGui.QFont(option.font)
        font.setBold(header)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(theme.TEXT))
        line = option.fontMetrics.height() + 2
        painter.drawText(QtCore.QRect(rect.x(), rect.y(), rect.width(), line), QtCore.Qt.AlignmentFlag.AlignVCenter, text)
        if extra:
            small = QtGui.QFont(option.font)
            small.setPointSizeF(max(7.0, option.font.pointSizeF() - 1.5))
            painter.setFont(small)
            painter.setPen(QtGui.QColor(theme.SUB))
            painter.drawText(QtCore.QRect(rect.x(), rect.y() + line, rect.width(), line), QtCore.Qt.AlignmentFlag.AlignVCenter,
                             QtGui.QFontMetrics(small).elidedText(extra, QtCore.Qt.TextElideMode.ElideRight, rect.width()))
        painter.restore()


# ───────────────────────── 列表里的一项 ─────────────────────────

class _Item(QtWidgets.QWidget):
    def __init__(self, k, ai):
        super().__init__()
        self.k = k
        self.ai = ai
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        info = QtWidgets.QVBoxLayout()
        info.setSpacing(2)
        self.name = pickers.ElideLabel()
        self.name.setObjectName("AiItemName")
        self.line = pickers.ElideLabel()
        self.line.setObjectName("AiItemSummary")
        self.problem = pickers.ElideLabel()
        self.problem.setObjectName("AiItemProblem")
        info.addWidget(self.name)
        info.addWidget(self.line)
        info.addWidget(self.problem)
        lay.addLayout(info, 1)
        self.badge = QtWidgets.QLabel("默认")
        self.badge.setObjectName("AiItemDefault")
        self.badge.setStyleSheet(f"background:{theme.ACCENT}; color:white; font-size:8pt; border-radius:4px; padding:1px 6px;")
        lay.addWidget(self.badge, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.refresh()

    def refresh(self):
        ai = self.ai
        enabled = ai.get("Enabled", True)
        fg = theme.TEXT if enabled else "#AEB4C0"
        sub = theme.SUB if enabled else "#C2C7D0"
        self.name.set_full(ai.get("Name") or "")
        self.name.setStyleSheet(f"font-weight:600; color:{fg}; background:transparent;")
        why = problem(self.k, ai)
        # 没填全时用红字说明还缺什么
        self.line.set_full(summary(ai))
        self.line.setStyleSheet(f"color:{sub}; font-size:8pt; background:transparent;")
        self.line.setVisible(not why and bool(summary(ai)))
        self.problem.set_full(f"⚠ {why}，暂时不能用" if why else "")
        self.problem.setStyleSheet(f"color:{theme.DANGER}; font-size:8pt; background:transparent;")
        self.problem.setVisible(bool(why))
        self.badge.setVisible(model.cfg(self.k).get("DefaultAiId") == ai.get("Id"))


# ───────────────────────── 整页 ─────────────────────────

def _card():
    card = QtWidgets.QFrame()
    card.setObjectName("Card")
    return card


def _label(text, name=None):
    lab = QtWidgets.QLabel(text)
    lab.setProperty("field", "true")
    lab.setWordWrap(True)
    if name:
        lab.setObjectName(name)
    return lab


def _note(text="", name=None, color=None):
    lab = QtWidgets.QLabel(text)
    lab.setWordWrap(True)
    lab.setStyleSheet(f"color:{color or theme.SUB}; font-size:8pt; margin-top:3px;")
    if name:
        lab.setObjectName(name)
    return lab


def _alive(w):
    try:
        return shiboken6.isValid(w)
    except Exception:
        return False


class AisView(QtWidgets.QWidget):
    def __init__(self, k):
        super().__init__()
        self.k = k
        self.ai = None
        self.loading = False
        self.setObjectName("AisView")
        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(24, 12, 24, 20)
        outer.setSpacing(14)

        # 左：已绑定的 AI
        left = _card()
        left.setFixedWidth(290)
        ll = QtWidgets.QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        title = QtWidgets.QLabel("已绑定的 AI")
        title.setStyleSheet("font-weight:600; font-size:11pt; background:transparent; margin:2px 0 8px 4px;")
        ll.addWidget(title)
        self.empty_hint = QtWidgets.QLabel("还没有绑定任何 AI。点击下方按钮添加第一个，对话、工作流等栏目才能使用。")
        self.empty_hint.setObjectName("EmptyHint")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setProperty("sub", "true")
        ll.addWidget(self.empty_hint)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("AiList")
        self.list.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)     # 列表变宽变窄时，每一行跟着变
        self.list.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setStyleSheet(f"#AiList {{ background:transparent; border:none; outline:none; }}"
                                f"#AiList::item {{ border-radius:8px; margin:2px 0; }}"
                                f"#AiList::item:hover {{ background:{theme.SOFT}; }}"
                                f"#AiList::item:selected {{ background:#E9EFFF; }}")
        self.list.currentRowChanged.connect(self._row_changed)
        ll.addWidget(self.list, 1)
        add = QtWidgets.QPushButton("＋ 绑定新的 AI")
        add.setObjectName("AddAiBtn")
        theme.flag(add, "primary")
        add.clicked.connect(self.add)
        ll.addWidget(add)
        copied = k.state.get("copied_from_old") or ""
        self.path_text = _note("所有数据保存在本机：\n" + str(store.config_path()) +
                               (f"\n（这次启动时已从 {copied} 复制了一份过来，原来那份留在原处没有动。）" if copied else ""), "PathText")
        self.path_text.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        ll.addWidget(self.path_text)
        outer.addWidget(left)

        # 右：选中 AI 的详细设置
        right = _card()
        rl = QtWidgets.QVBoxLayout(right)
        rl.setContentsMargins(1, 1, 1, 1)
        self.right_stack = QtWidgets.QStackedWidget()
        self.no_selection = QtWidgets.QLabel("在左侧选择一个 AI 进行调节，或绑定一个新的。")
        self.no_selection.setObjectName("NoSelection")
        self.no_selection.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.no_selection.setProperty("sub", "true")
        self.right_stack.addWidget(self.no_selection)
        self.form = self._build_form()
        self.right_stack.addWidget(self.form)
        rl.addWidget(self.right_stack)
        outer.addWidget(right, 1)

        k.bus.on("ais-changed", self._ais_changed, self)
        k.bus.on("claude-install", self._install_progress, self)
        self.fill_list()
        if model.cfg(k)["Ais"]:
            self.list.setCurrentRow(0)
        else:
            self.select(None)

    # ───────────── 表单 ─────────────

    def _build_form(self):
        scroll = QtWidgets.QScrollArea()
        scroll.setObjectName("Form")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QtWidgets.QWidget()
        hl = QtWidgets.QHBoxLayout(holder)
        hl.setContentsMargins(22, 16, 22, 22)
        body = QtWidgets.QWidget()
        body.setMaximumWidth(680)        # 表单随窗口变宽，但最宽 680，多出来的空间留在右侧
        hl.addWidget(body, 1)
        hl.addStretch(0)
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        lay.addWidget(_label("从常用服务快速填入"))
        self.preset_box = QtWidgets.QComboBox()
        self.preset_box.setObjectName("PresetBox")
        self.preset_box.setItemDelegate(_PresetDelegate(self.preset_box))
        self.preset_box.setMaxVisibleItems(18)
        self.preset_box.activated.connect(self._preset_picked)
        lay.addWidget(self.preset_box)
        lay.addWidget(_note(PRESET_INTRO))
        self.presets = []
        self._fill_presets()

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(14)
        c1 = QtWidgets.QVBoxLayout()
        c1.addWidget(_label("名称（自己起，方便辨认）"))
        self.name_box = QtWidgets.QLineEdit()
        self.name_box.setObjectName("AiNameBox")
        self.name_box.textChanged.connect(lambda t: self._set("Name", t))
        c1.addWidget(self.name_box)
        row.addLayout(c1, 1)
        c2 = QtWidgets.QVBoxLayout()
        c2.addWidget(_label("接口类型"))
        self.protocol_box = QtWidgets.QComboBox()
        self.protocol_box.setObjectName("ProtocolBox")
        for tag, text in PROTOCOLS:
            self.protocol_box.addItem(text, tag)
        self.protocol_box.activated.connect(self._protocol_picked)
        c2.addWidget(self.protocol_box)
        row.addLayout(c2, 1)
        lay.addLayout(row)

        # Claude Code：官方程序。用 Claude 账号登录，或者让它连别家的套餐接口
        self.claude_panel = QtWidgets.QWidget()
        self.claude_panel.setObjectName("ClaudePanel")
        cl = QtWidgets.QVBoxLayout(self.claude_panel)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(4)
        cl.addWidget(_label("用哪种方式"))
        modes = QtWidgets.QHBoxLayout()
        self.account_mode = QtWidgets.QRadioButton("用 Claude 账号登录（Claude 订阅）")
        self.account_mode.setObjectName("AccountModeBtn")
        self.plan_mode = QtWidgets.QRadioButton("用别家的套餐（Coding Plan 一类）")
        self.plan_mode.setObjectName("PlanModeBtn")
        self.account_mode.clicked.connect(lambda: self._claude_mode(False))
        self.plan_mode.clicked.connect(lambda: self._claude_mode(True))
        modes.addWidget(self.account_mode)
        modes.addSpacing(22)
        modes.addWidget(self.plan_mode)
        modes.addStretch(1)
        cl.addLayout(modes)
        self.claude_intro = _note(name="ClaudeIntro")
        self.claude_intro.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; margin-top:6px;")
        cl.addWidget(self.claude_intro)
        cl.addWidget(_label("Claude Code 程序的位置（留空 = 自动查找）"))
        self.claude_path = QtWidgets.QLineEdit()
        self.claude_path.setObjectName("ClaudePathBox")
        self.claude_path.setFont(QtGui.QFont(theme.MONO, 9))
        self.claude_path.textChanged.connect(self._claude_path_changed)
        cl.addWidget(self.claude_path)
        where = QtWidgets.QHBoxLayout()
        self.claude_where = _note(name="ClaudeWhereNote")
        where.addWidget(self.claude_where, 1)
        self.own_btn = QtWidgets.QPushButton("放进工作台里…")
        self.own_btn.setObjectName("OwnClaudeBtn")
        self.own_btn.setToolTip("让工作台在自己的文件夹里放一份官方的 Claude Code（从 Anthropic 官方取得并核对），以后就不依赖装在别处的那一份。")
        self.own_btn.clicked.connect(self._own_claude)
        where.addWidget(self.own_btn, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        cl.addLayout(where)
        lay.addWidget(self.claude_panel)

        # Codex：官方程序 + ChatGPT 账号
        self.codex_panel = QtWidgets.QWidget()
        self.codex_panel.setObjectName("CodexPanel")
        xl = QtWidgets.QVBoxLayout(self.codex_panel)
        xl.setContentsMargins(0, 0, 0, 0)
        xl.setSpacing(4)
        self.codex_intro = _note(CODEX_INTRO, name="CodexIntro")
        self.codex_intro.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; margin-top:6px;")
        xl.addWidget(self.codex_intro)
        xl.addWidget(_label("Codex 程序的位置（留空 = 自动查找：Codex 桌面版自带的，或 npm 装的命令行版）"))
        self.codex_path = QtWidgets.QLineEdit()
        self.codex_path.setObjectName("CodexPathBox")
        self.codex_path.setFont(QtGui.QFont(theme.MONO, 9))
        self.codex_path.textChanged.connect(self._codex_path_changed)
        xl.addWidget(self.codex_path)
        self.codex_where = _note(name="CodexWhereNote")
        xl.addWidget(self.codex_where)
        lay.addWidget(self.codex_panel)

        # 外部智能体：在本机启动一个程序，由它完成整个任务
        self.agent_panel = QtWidgets.QWidget()
        self.agent_panel.setObjectName("AgentPanel")
        al = QtWidgets.QVBoxLayout(self.agent_panel)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(4)
        intro = _note("外部智能体是装在你电脑上的另一个 AI 程序（需要支持 ACP 协议，比如 Grok Build、DSH）。工作台启动它、把你的话转给它、显示它的进展。"
                      "它用自己的工具读写本机文件、运行命令，工作台只能在它“请求许可”时按主体的权限设置把关，所以请在它自己的设置里也确认好权限。"
                      "派活、服务器、面板、知识点这些工作台自己的工具，经一个叫 workpanel 的 MCP 服务交给它，由工作台执行、照常把关。")
        intro.setStyleSheet(f"color:{theme.SUB}; font-size:9pt; margin-top:12px;")
        al.addWidget(intro)
        al.addWidget(_label("启动命令（Grok Build 填 grok，DSH 填 dsh；也可以填某个 exe 的完整路径）"))
        self.command_box = QtWidgets.QLineEdit()
        self.command_box.setObjectName("CommandBox")
        self.command_box.setFont(QtGui.QFont(theme.MONO, 9))
        self.command_box.textChanged.connect(lambda t: (self._set("Command", t), self._login_button()))
        al.addWidget(self.command_box)
        al.addWidget(_label("参数（一行一个。Grok Build 填两行：agent 和 stdio；DSH 填两行：--profile 和 acp）"))
        self.args_box = QtWidgets.QPlainTextEdit()
        self.args_box.setObjectName("ArgsBox")
        self.args_box.setFont(QtGui.QFont(theme.MONO, 9))
        self.args_box.setFixedHeight(70)
        self.args_box.textChanged.connect(self._args_changed)
        al.addWidget(self.args_box)
        al.addWidget(_label("环境变量（选填，一行一个：名称=值。会加密保存）"))
        self.agent_env = QtWidgets.QPlainTextEdit()
        self.agent_env.setObjectName("AgentEnvBox")
        self.agent_env.setFont(QtGui.QFont(theme.MONO, 9))
        self.agent_env.setFixedHeight(64)
        self.agent_env.textChanged.connect(lambda: self._set_secret("Env", self.agent_env.toPlainText()))
        al.addWidget(self.agent_env)
        al.addWidget(_note("DSH 的密钥写在这里：DEEPSEEK_API_KEY=你的密钥（如果你已经在 DSH 自己的设置里配过密钥，这里可以留空）。"))
        lay.addWidget(self.agent_panel)

        # 接口地址、密钥、模型：普通 AI 三样都要；Claude Code 用账号登录时只有模型一项，套餐方式三样都要
        self.conn_panel = QtWidgets.QWidget()
        self.conn_panel.setObjectName("ConnPanel")
        cn = QtWidgets.QVBoxLayout(self.conn_panel)
        cn.setContentsMargins(0, 0, 0, 0)
        cn.setSpacing(4)
        self.endpoint_rows = QtWidgets.QWidget()
        er = QtWidgets.QVBoxLayout(self.endpoint_rows)
        er.setContentsMargins(0, 0, 0, 0)
        er.setSpacing(4)
        self.base_url_label = _label("接口地址（Base URL）", "BaseUrlLabel")
        er.addWidget(self.base_url_label)
        self.base_url = QtWidgets.QLineEdit()
        self.base_url.setObjectName("BaseUrlBox")
        self.base_url.textChanged.connect(self._base_url_changed)
        er.addWidget(self.base_url)
        self.region_note = _note(name="RegionNote", color=theme.ACCENT)
        self.region_note.hide()
        er.addWidget(self.region_note)
        self.key_label = _label("API 密钥", "KeyLabel")
        er.addWidget(self.key_label)
        self.key_box = QtWidgets.QLineEdit()
        self.key_box.setObjectName("KeyBox")
        self.key_box.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.key_box.textChanged.connect(lambda t: self._set_secret("ApiKey", t))
        er.addWidget(self.key_box)
        self.key_hint = _note(name="KeyHint")
        er.addWidget(self.key_hint)
        cn.addWidget(self.endpoint_rows)
        self.model_label = _label("模型名称", "ModelLabel")
        cn.addWidget(self.model_label)
        mr = QtWidgets.QHBoxLayout()
        self.model_box = QtWidgets.QLineEdit()
        self.model_box.setObjectName("ModelBox")
        self.model_box.textChanged.connect(lambda t: (self._set("Model", t), self.refresh_efforts()))
        mr.addWidget(self.model_box, 1)
        self.fetch_btn = QtWidgets.QPushButton("获取最新模型")
        self.fetch_btn.setObjectName("FetchModelsBtn")
        self.fetch_btn.setToolTip("向这个 AI 服务要它现在提供的模型列表，从里面点选，不用照着文档手抄。只是查询，不花钱。")
        self.fetch_btn.clicked.connect(self._fetch_models)
        mr.addWidget(self.fetch_btn)
        cn.addLayout(mr)
        self.model_panel = QtWidgets.QFrame()
        self.model_panel.setObjectName("ModelPanel")
        self.model_panel.setStyleSheet(f"#ModelPanel {{ background:{theme.SOFT}; border-radius:8px; }}")
        mp = QtWidgets.QVBoxLayout(self.model_panel)
        mp.setContentsMargins(12, 10, 12, 10)
        top = QtWidgets.QHBoxLayout()
        self.model_status = _note(name="ModelStatus")
        top.addWidget(self.model_status, 1)
        close = QtWidgets.QPushButton("收起")
        close.setObjectName("ModelCloseBtn")
        close.clicked.connect(self._close_models)
        top.addWidget(close, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        mp.addLayout(top)
        self.model_chooser = QtWidgets.QWidget()
        mc = QtWidgets.QVBoxLayout(self.model_chooser)
        mc.setContentsMargins(0, 8, 0, 0)
        fr = QtWidgets.QHBoxLayout()
        fr.addWidget(QtWidgets.QLabel("筛选："))
        self.model_filter = QtWidgets.QLineEdit()
        self.model_filter.setObjectName("ModelFilterBox")
        self.model_filter.setToolTip("输入名字的一部分，只显示包含它的模型")
        self.model_filter.textChanged.connect(lambda _: self._show_models())
        fr.addWidget(self.model_filter, 1)
        mc.addLayout(fr)
        self.model_list = QtWidgets.QListWidget()
        self.model_list.setObjectName("ModelList")
        self.model_list.setMaximumHeight(264)
        self.model_list.itemClicked.connect(self._model_clicked)
        mc.addWidget(self.model_list)
        self.model_all = QtWidgets.QCheckBox()
        self.model_all.setObjectName("ModelShowAllBox")
        self.model_all.toggled.connect(lambda _: self._show_models())
        mc.addWidget(self.model_all)
        mc.addWidget(_note("点一下某个模型，就会填进上面的“模型名称”。列表里有的模型不一定都能用（要看你的账号开通了哪些、套餐是哪一档），"
                           "换了之后可以点「测试连接」确认。"))
        mp.addWidget(self.model_chooser)
        self.model_panel.hide()
        cn.addWidget(self.model_panel)
        # 思考程度：存在 "Effort"，空 = 用模型自己的默认；有哪几档看是什么模型（effort.rule），换了模型、地址就重新列
        self.effort_row = QtWidgets.QWidget()
        ef = QtWidgets.QVBoxLayout(self.effort_row)
        ef.setContentsMargins(0, 0, 0, 0)
        ef.addWidget(_label("思考程度（越高想得越久、越仔细，也越慢、越费额度）", "EffortLabel"))
        self.effort_box = QtWidgets.QComboBox()
        self.effort_box.setObjectName("EffortBox")
        self.effort_box.setAccessibleName("思考程度")
        self.effort_box.currentIndexChanged.connect(self._effort_picked)
        ef.addWidget(self.effort_box)
        self.effort_note = _note(name="EffortNote")
        ef.addWidget(self.effort_note)
        self.effort_row.hide()
        cn.addWidget(self.effort_row)
        # 上下文：存在 "Context"（见 wp.agents.context）。空 = 默认：Claude Code 接着它自己的会话，别的只带最近 3 轮 + 进展摘要
        self.context_row = QtWidgets.QWidget()
        cx = QtWidgets.QVBoxLayout(self.context_row)
        cx.setContentsMargins(0, 0, 0, 0)
        cx.addWidget(_label("上下文（每次交给它多少以前的聊天）", "ContextLabel"))
        self.context_box = QtWidgets.QComboBox()
        self.context_box.setObjectName("ContextBox")
        self.context_box.setAccessibleName("上下文")
        self.context_box.currentIndexChanged.connect(self._context_picked)
        cx.addWidget(self.context_box)
        self.context_note = _note(name="ContextNote")
        cx.addWidget(self.context_note)
        self.context_row.hide()
        cn.addWidget(self.context_row)
        # 一轮之内超过多少就压缩：只给直接接入的模型（存在 "CompactAt"，见 wp.agents.turn_compact）；Claude Code 在上面那一栏里选，Codex 一律 15 万
        self.turn_compact_row = QtWidgets.QWidget()
        tc = QtWidgets.QVBoxLayout(self.turn_compact_row)
        tc.setContentsMargins(0, 0, 0, 0)
        tc.addWidget(_label("一轮之内什么时候压缩（它每用一次工具都要把这一轮的整段往来再发一遍）", "TurnCompactLabel"))
        self.turn_compact_box = QtWidgets.QComboBox()
        self.turn_compact_box.setObjectName("TurnCompactBox")
        self.turn_compact_box.setAccessibleName("一轮之内什么时候压缩")
        self.turn_compact_box.currentIndexChanged.connect(self._turn_compact_picked)
        tc.addWidget(self.turn_compact_box)
        self.turn_compact_note = _note(name="TurnCompactNote")
        tc.addWidget(self.turn_compact_note)
        self.turn_compact_row.hide()
        cn.addWidget(self.turn_compact_row)
        lay.addWidget(self.conn_panel)
        self.fetched = []

        # Claude Code 的其余设置
        self.claude_extras = QtWidgets.QWidget()
        self.claude_extras.setObjectName("ClaudeExtras")
        ce = QtWidgets.QVBoxLayout(self.claude_extras)
        ce.setContentsMargins(0, 0, 0, 0)
        ce.setSpacing(4)
        self.claude_env_label = _label("环境变量（选填，一行一个：名称=值。比如需要代理时填 HTTPS_PROXY=…。会加密保存）", "ClaudeEnvLabel")
        ce.addWidget(self.claude_env_label)
        self.claude_env = QtWidgets.QPlainTextEdit()
        self.claude_env.setObjectName("ClaudeEnvBox")
        self.claude_env.setFont(QtGui.QFont(theme.MONO, 9))
        self.claude_env.setFixedHeight(70)
        self.claude_env.textChanged.connect(lambda: self._set_secret("Env", self.claude_env.toPlainText()))
        self.claude_env.textChanged.connect(self.update_effort_note)        # 里面可能写着 CLAUDE_CODE_EFFORT_LEVEL
        ce.addWidget(self.claude_env)
        ce.addWidget(_note("它用自己的工具读写文件、运行命令，但能用哪些工具、能碰哪个文件夹，由「AI 团队」里每个主体的权限决定，默认什么都不能碰。"
                           "它在这里不能联网搜索，也用不了工作台的“看会话”“给下级派活”这些功能。"))
        lay.addWidget(self.claude_extras)

        # 普通 AI 的其余设置
        self.api_panel = QtWidgets.QWidget()
        self.api_panel.setObjectName("ApiPanel")
        ap = QtWidgets.QVBoxLayout(self.api_panel)
        ap.setContentsMargins(0, 0, 0, 0)
        ap.setSpacing(4)
        ap.addWidget(_label("通用提示词（选填。凡是用这个 AI 的地方都会带上；具体职责请到「AI 团队」里按主体设置）"))
        self.system_box = QtWidgets.QPlainTextEdit()
        self.system_box.setObjectName("SystemPromptBox")
        self.system_box.setFixedHeight(90)
        self.system_box.textChanged.connect(lambda: self._set("SystemPrompt", self.system_box.toPlainText()))
        ap.addWidget(self.system_box)
        tr = QtWidgets.QHBoxLayout()
        tr.setSpacing(14)
        t1 = QtWidgets.QVBoxLayout()
        t1.addWidget(_label("温度（0–2，留空用默认；仅 OpenAI 兼容接口）"))
        self.temp_box = QtWidgets.QLineEdit()
        self.temp_box.setObjectName("TemperatureBox")
        self.temp_box.editingFinished.connect(self._temperature_done)
        t1.addWidget(self.temp_box)
        tr.addLayout(t1, 1)
        t2 = QtWidgets.QVBoxLayout()
        t2.addWidget(_label("最大输出长度（tokens，0 表示用默认）"))
        self.max_box = QtWidgets.QLineEdit()
        self.max_box.setObjectName("MaxTokensBox")
        self.max_box.editingFinished.connect(self._max_tokens_done)
        t2.addWidget(self.max_box)
        tr.addLayout(t2, 1)
        ap.addLayout(tr)
        self.tools_box = QtWidgets.QCheckBox("这个模型支持工具调用")
        self.tools_box.setObjectName("SupportsToolsBox")
        self.tools_box.setStyleSheet("margin-top:10px;")
        self.tools_box.toggled.connect(lambda on: self._set("SupportsTools", on))
        ap.addWidget(self.tools_box)
        tools_note = _note("AI 主体查看会话、读写文件、给下级派任务都靠它。如果聊天时报“不支持 tools”之类的错误，就把它关掉，这个 AI 仍然可以正常对话。")
        tools_note.setContentsMargins(20, 0, 0, 0)
        ap.addWidget(tools_note)
        lay.addWidget(self.api_panel)

        self.enabled_box = QtWidgets.QCheckBox("启用这个 AI")
        self.enabled_box.setObjectName("EnabledBox")
        self.enabled_box.setStyleSheet("margin-top:14px;")
        self.enabled_box.toggled.connect(lambda on: self._set("Enabled", on))
        lay.addWidget(self.enabled_box)

        # 代理：每个 AI 单独设，所有类型都有
        lay.addWidget(_label("代理（选填，只影响这一个 AI）"))
        self.proxy_box = QtWidgets.QLineEdit()
        self.proxy_box.setObjectName("ProxyBox")
        self.proxy_box.setFont(QtGui.QFont(theme.MONO, 9))
        self.proxy_box.textChanged.connect(self._proxy_changed)
        lay.addWidget(self.proxy_box)
        self.proxy_note = _note(name="ProxyNote")
        lay.addWidget(self.proxy_note)

        buttons = QtWidgets.QHBoxLayout()
        buttons.setContentsMargins(0, 20, 0, 0)
        self.test_btn = QtWidgets.QPushButton("测试连接")
        self.test_btn.setObjectName("TestBtn")
        theme.flag(self.test_btn, "primary")
        self.test_btn.clicked.connect(self._test)
        buttons.addWidget(self.test_btn)
        self.login_btn = QtWidgets.QPushButton("登录 Claude 账号…")
        self.login_btn.setObjectName("LoginBtn")
        self.login_btn.setToolTip("打开 Claude Code 自己的登录窗口，它会带你到浏览器里登录。工作台不经手账号和密码。")
        self.login_btn.clicked.connect(self._login)
        buttons.addWidget(self.login_btn)
        default = QtWidgets.QPushButton("设为默认")
        default.setObjectName("DefaultBtn")
        default.clicked.connect(self._make_default)
        buttons.addWidget(default)
        buttons.addStretch(1)
        delete = QtWidgets.QPushButton("解除绑定")
        delete.setObjectName("DeleteAiBtn")
        theme.flag(delete, "danger")
        delete.clicked.connect(self._delete)
        buttons.addWidget(delete)
        lay.addLayout(buttons)
        self.test_result = QtWidgets.QLabel()
        self.test_result.setObjectName("TestResult")
        self.test_result.setWordWrap(True)
        self.test_result.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.test_result.setStyleSheet("margin-top:12px;")
        lay.addWidget(self.test_result)
        lay.addStretch(1)
        scroll.setWidget(holder)
        return scroll

    def _fill_presets(self):
        box = self.preset_box
        box.blockSignals(True)
        box.clear()
        items = preset_list()
        self.presets = []
        m = QtGui.QStandardItemModel(box)
        first = QtGui.QStandardItem("选择一个服务…" if items is not None else "（常用服务的列表还在从旧版搬过来）")
        m.appendRow(first)
        self.presets.append(None)
        for p in items or []:
            label = pv(p, "Label") or pv(p, "Name") or ""
            if label == "选择一个服务…":
                continue
            item = QtGui.QStandardItem(label)
            header = is_header(p)
            item.setData(detail(p), QtCore.Qt.ItemDataRole.UserRole + 1)
            item.setData(header, QtCore.Qt.ItemDataRole.UserRole + 2)
            item.setToolTip(detail(p))
            if header or pv(p, "Protocol") is None:
                item.setFlags(QtCore.Qt.ItemFlag.NoItemFlags)       # 分组标题那几行不能选
            m.appendRow(item)
            self.presets.append(p)
        box.setModel(m)
        box.setCurrentIndex(0)
        box.blockSignals(False)

    # ───────────── 列表 ─────────────

    def ais(self):
        return model.cfg(self.k)["Ais"]

    def fill_list(self):
        keep = self.ai
        self.loading = True
        self.list.clear()
        for ai in self.ais():
            item = QtWidgets.QListWidgetItem()
            item.setData(QtCore.Qt.ItemDataRole.AccessibleTextRole, ai.get("Name") or "")
            view = _Item(self.k, ai)
            item.setSizeHint(QtCore.QSize(0, view.sizeHint().height()))      # 宽度跟着列表走，不按文字撑宽
            self.list.addItem(item)
            self.list.setItemWidget(item, view)
            if ai is keep:
                self.list.setCurrentItem(item)
        self.loading = False
        self.empty_hint.setVisible(not self.ais())
        self.list.setVisible(bool(self.ais()))

    def _item_view(self, ai):
        for i in range(self.list.count()):
            view = self.list.itemWidget(self.list.item(i))
            if view is not None and view.ai is ai:
                return self.list.item(i), view
        return None, None

    def _update_item(self):
        item, view = self._item_view(self.ai)
        if view is not None:
            view.refresh()
            item.setSizeHint(QtCore.QSize(0, view.sizeHint().height()))
            item.setData(QtCore.Qt.ItemDataRole.AccessibleTextRole, self.ai.get("Name") or "")

    def _row_changed(self, row):
        if self.loading:
            return
        ais = self.ais()
        self.select(ais[row] if 0 <= row < len(ais) else None)

    def _ais_changed(self):
        """AI 接入变了（可能是这一页自己改的）：刷新列表；选中的那个还在就不动表单（免得打断正在打的字）。"""
        if self.ai is not None and not any(a is self.ai for a in self.ais()):
            self.ai = None
        self.fill_list()
        if self.ai is None:
            if self.ais():
                self.list.setCurrentRow(0)
            else:
                self.select(None)

    # ───────────── 选中一个 AI：把它的设置填进表单 ─────────────

    def select(self, ai):
        self.ai = ai
        self.right_stack.setCurrentWidget(self.no_selection if ai is None else self.form)
        self._close_models()
        if ai is None:
            return
        self.loading = True
        try:
            self.name_box.setText(ai.get("Name") or "")
            self.protocol_box.setCurrentIndex(max(0, self.protocol_box.findData(ai.get("Protocol") or "openai")))
            self.claude_path.setText(ai.get("Command") or "")
            self.codex_path.setText(ai.get("Command") or "")
            self.command_box.setText(ai.get("Command") or "")
            self.args_box.setPlainText("\n".join(ai.get("Args") or []))
            env = secret.get(ai, "Env")
            self.agent_env.setPlainText(env)
            self.claude_env.setPlainText(env)
            self.base_url.setText(ai.get("BaseUrl") or "")
            self.key_box.setText(secret.get(ai, "ApiKey"))
            self.model_box.setText(ai.get("Model") or "")
            self.system_box.setPlainText(ai.get("SystemPrompt") or "")
            t = ai.get("Temperature")
            self.temp_box.setText("" if t is None else f"{t:g}")
            self.max_box.setText(str(ai.get("MaxTokens") or 0))
            self.tools_box.setChecked(bool(ai.get("SupportsTools", True)))
            self.enabled_box.setChecked(bool(ai.get("Enabled", True)))
            self.proxy_box.setText(secret.get(ai, "Proxy"))
            self.preset_box.setCurrentIndex(0)
            self._result("", None)
        finally:
            self.loading = False
        self.show_panels()

    # ───────────── 改了一项 ─────────────

    def _changed(self):
        """改了：稍后存盘；列表里这一项马上更新；过一小会儿通知别处（ais-changed），打字时不用每个字都通知。"""
        k = self.k
        store.save_soon(k)
        self._update_item()
        rt = k.runtime
        if not rt.get("ais_emit_pending"):
            rt["ais_emit_pending"] = True

            def fire():
                rt["ais_emit_pending"] = False
                k.bus.emit("ais-changed")
            k.later(fire, 300)

    def _set(self, field, value):
        if self.loading or self.ai is None:
            return
        self.ai[field] = value
        self._changed()

    def _set_secret(self, field, value):
        if self.loading or self.ai is None:
            return
        if secret.get(self.ai, field) == value:
            return
        secret.put(self.ai, field, value)
        self._changed()

    def _args_changed(self):
        lines = [l.strip() for l in self.args_box.toPlainText().replace("\r", "").split("\n") if l.strip()]
        self._set("Args", lines)

    def _temperature_done(self):
        if self.ai is None:
            return
        text = self.temp_box.text().strip()
        if not text:
            value = None
        else:
            try:
                value = max(0.0, min(2.0, float(text)))
            except ValueError:
                t = self.ai.get("Temperature")
                self.temp_box.setText("" if t is None else f"{t:g}")
                return
        if value != self.ai.get("Temperature"):
            self._set("Temperature", value)

    def _max_tokens_done(self):
        if self.ai is None:
            return
        try:
            value = max(0, int(self.max_box.text().strip() or 0))
        except ValueError:
            self.max_box.setText(str(self.ai.get("MaxTokens") or 0))
            return
        if value != self.ai.get("MaxTokens"):
            self._set("MaxTokens", value)

    def _protocol_picked(self, index):
        ai = self.ai
        if ai is None:
            return
        new = self.protocol_box.itemData(index)
        old = ai.get("Protocol") or "openai"
        if new == old:
            return
        # 用户亲手把接口类型在“Claude Code”和别的类型之间切换时，原来的模型名对新类型没有意义
        if "claude-code" in (new, old) or "codex" in (new, old):
            ai["Model"] = ""
            self.loading = True
            self.model_box.setText("")
            self.loading = False
        ai["Protocol"] = new
        self._changed()
        self._close_models()
        self.show_panels()

    def _claude_mode(self, plan):
        """Claude Code 的两种用法之间切换：用 Claude 账号，还是连别家的套餐。"""
        ai = self.ai
        if self.loading or ai is None or not model.is_claude_code(ai):
            return
        if bool(ai.get("PlanMode")) == plan:
            return
        ai["PlanMode"] = plan
        ai["Model"] = ""                # 两边的模型名互不相通
        self.loading = True
        self.model_box.setText("")
        self.loading = False
        forget_sessions(self.k, ai)
        self._changed()
        self._close_models()
        self.show_panels()

    def _claude_path_changed(self, text):
        if self.loading or self.ai is None:
            return
        self._set("Command", text)
        self.loading = True
        self.command_box.setText(text)
        self.loading = False
        self.update_claude_where()

    def _codex_path_changed(self, text):
        if self.loading or self.ai is None:
            return
        self._set("Command", text)
        self.loading = True
        self.command_box.setText(text)
        self.claude_path.setText(text)
        self.loading = False
        self.update_codex_where()

    def update_codex_where(self):
        """说明现在用的是哪一份 Codex。"""
        ai = self.ai
        if ai is None or not model.is_codex(ai):
            return
        cx = pickers.optional("wp.connect.codex")
        if cx is None:
            self.codex_where.setText("Codex 接入那一块还没搬过来，暂时用不了。")
            return
        try:
            found = cx.locate(self.k, ai)
        except Exception:
            self.k.report(sys.exc_info(), "查找 Codex")
            found = None
        typed = (ai.get("Command") or "").strip()
        try:
            source = cx.where(self.k, ai) if hasattr(cx, "where") else None
        except Exception:
            source = None
        if found:
            self.codex_where.setText(
                "用的是你填的这一份：" + found + "\n（Codex 能用哪些模型和程序的版本有关，旧版本拿不到新模型。清空这一栏会自动用 Codex 桌面版自带的那一份。）"
                if typed else
                "用的是 Codex 桌面版自带的那一份（随桌面版一起自动更新，和你在桌面版里看到的模型一样）：" + found
                if source == "app" else
                "自动找到的：" + found + "\n（没找到 Codex 桌面版。这一份不会自己更新，可能拿不到最新的模型；装了桌面版后会自动改用它自带的那一份。）")
        else:
            self.codex_where.setText("在填的这个位置没有找到程序。清空它可以改回自动查找。" if typed else
                                     "这台电脑上还没有找到 Codex。请先安装 OpenAI 的 Codex（桌面版或命令行版），装好后点「测试连接」。")

    def _base_url_changed(self, text):
        self._set("BaseUrl", text)
        self.update_region_note()
        self.refresh_efforts()          # 同一个模型在不同平台上档位可能不一样

    def _proxy_changed(self, text):
        self._set_secret("Proxy", text)
        self.update_proxy_note()

    # ───────────── 不同类型显示不同的几组 ─────────────

    def show_panels(self):
        ai = self.ai
        claude = model.is_claude_code(ai)
        codex = model.is_codex(ai)
        plan = claude and bool(ai.get("PlanMode"))
        agent = model.is_external(ai) and not claude
        self.claude_panel.setVisible(claude)
        self.claude_extras.setVisible(claude)
        self.codex_panel.setVisible(codex)
        self.agent_panel.setVisible(agent)
        self.conn_panel.setVisible(not agent)
        self.endpoint_rows.setVisible((not claude or plan) and not codex)
        self.api_panel.setVisible(not agent and not claude and not codex)
        self._login_button()
        self.loading = True
        self.account_mode.setChecked(claude and not plan)
        self.plan_mode.setChecked(plan)
        self.loading = False
        self.claude_intro.setText(PLAN_INTRO if plan else ACCOUNT_INTRO)
        self.base_url_label.setText("套餐的接口地址（各家文档里“在 Claude Code 中使用”那一页给的地址，也就是 ANTHROPIC_BASE_URL）"
                                    if plan else "接口地址（Base URL）")
        self.key_label.setText("套餐的密钥" if plan else "API 密钥")
        self.key_hint.setText(
            "到套餐的页面里创建（套餐专用的密钥，和同一家按量计费的密钥通常不通用）。只保存在这台电脑上，并用你的 Windows 账户加密；"
            "启动 Claude Code 时由工作台交给它，不会写进 Claude Code 自己的设置文件。" if plan else
            "到对应 AI 服务的网站（开放平台 / 控制台）申请，然后粘贴到这里。只保存在这台电脑上，并用你的 Windows 账户加密。"
            "本机运行的模型（如 Ollama）可以不填。")
        self.model_label.setText("模型名称（套餐里能用的模型，照服务商的文档填；从预设填入的是它文档里推荐的）" if plan
                                 else "模型（选填，留空用 Claude Code 的默认。可以填 fable、opus、sonnet 这样的简称）" if claude
                                 else "模型（选填，留空用 Codex 的默认。点“获取最新模型”可以看你的账号能用哪些）" if codex
                                 else "模型名称")
        self.claude_env_label.setText(
            "环境变量（一行一个：名称=值。从预设填入的是服务商文档里推荐给 Claude Code 的设置，可以改；需要代理时加一行 HTTPS_PROXY=…。会加密保存）"
            if plan else "环境变量（选填，一行一个：名称=值。比如需要代理时填 HTTPS_PROXY=…。会加密保存）")
        self.refresh_efforts()
        self.update_region_note()
        self.update_claude_where()
        self.update_codex_where()
        self.update_proxy_note()

    def refresh_efforts(self):
        """按现在的接入方式、地址、模型重新列档位；这个模型没有档位时只留一句说明。"""
        ai = self.ai
        if ai is None or self.loading:
            return                      # 正在往表单里填：填完 show_panels 会再来一次
        levels = effort.rule(ai).levels
        self.effort_box.blockSignals(True)
        self.effort_box.clear()
        self.effort_box.addItem("不固定（上级派活时可以定，主体自己也可以调；都没定就用模型的默认）", "")
        for value in levels:
            self.effort_box.addItem(f"{model.effort_label(value)}（{value}）", value)
        self.effort_box.setCurrentIndex(max(0, self.effort_box.findData(effort.value(ai))))
        self.effort_box.blockSignals(False)
        self.effort_row.setVisible(ai.get("Protocol") != "acp")
        self.effort_box.setVisible(bool(levels))
        self.update_effort_note()
        self.refresh_context()

    def refresh_context(self):
        """“上下文”那一栏：按接入方式写默认是什么。外部智能体不显示（怎么记由它自己）。"""
        ai = self.ai
        if ai is None or self.loading:
            return
        claude = model.is_claude_code(ai)
        self.context_box.blockSignals(True)
        self.context_box.clear()
        if claude:
            self.context_box.addItem(f"默认：接着它自己的会话，超过 {context.window_text(context.COMPACT_DEFAULT)} tokens 就让它压缩", "")
            for n in context.COMPACTS:
                self.context_box.addItem(f"接着它自己的会话，超过 {context.window_text(n)} tokens 就压缩", f"compact:{n}")
            self.context_box.addItem("接着它自己的会话，快到模型上限才压缩（或按“环境变量”里写的；会话长了最费）", "full")
        else:
            self.context_box.addItem(f"默认：省 token（原样带最近 {context.DEFAULT_KEEP} 轮，更早的写成进展摘要）", "")
        for n in context.KEEPS:
            self.context_box.addItem(f"省 token：原样带最近 {n} 轮，更早的写成进展摘要", f"lean:{n}")
        if not claude:
            self.context_box.addItem("完整：每次带上全部聊天（会话越长越费 token）", "full")
        current = str(ai.get("Context") or "").strip().lower()
        index = self.context_box.findData(current)
        if index < 0 and current:
            self.context_box.addItem(f"省 token：原样带最近 {context.setting(ai)[1]} 轮" if context.lean(ai)
                                     else f"接着它自己的会话，超过 {context.window_text(context.compact_window(ai))} tokens 就压缩"
                                     if claude and context.compact_window(ai) else current, current)
            index = self.context_box.count() - 1
        self.context_box.setCurrentIndex(max(0, index))
        self.context_box.blockSignals(False)
        self.context_row.setVisible(ai.get("Protocol") != "acp")
        self.update_context_note()
        self.refresh_turn_compact()

    def refresh_turn_compact(self):
        """“一轮之内什么时候压缩”那一栏：只有直接接入的模型有。"""
        ai = self.ai
        box = getattr(self, "turn_compact_box", None)       # 代码刚重新载入、窗口还是旧的时没有这一栏
        if ai is None or box is None:
            return
        usable = context.direct(ai)
        self.turn_compact_row.setVisible(usable)
        if not usable:
            return
        box.blockSignals(True)
        box.clear()
        box.addItem(f"默认：超过 {context.window_text(context.DIRECT_DEFAULT)} tokens 就压缩", "")
        for n in context.DIRECT_CHOICES:
            box.addItem(f"超过 {context.window_text(n)} tokens 就压缩", str(n))
        box.addItem("不主动压缩，等模型说太长了才压（一轮长了最费）", "0")
        raw = ai.get("CompactAt")
        current = str(raw) if isinstance(raw, int) and not isinstance(raw, bool) else ""
        index = box.findData(current)
        if index < 0:
            box.addItem(f"超过 {context.window_text(context.ai_compact(ai))} tokens 就压缩", current)
            index = box.count() - 1
        box.setCurrentIndex(max(0, index))
        box.blockSignals(False)
        self.turn_compact_note.setText(
            "这一轮的上下文超过这个大小，工作台就请同一个模型（最低档思考）把前面的工具往来整理成工作摘要，原文不再发送，"
            "最近一步原样留着，接着往下做；会话里会记一行。模型直接说“太长了”时也会压一次再发。"
            "模型的上下文比这个小的（比如只有 6.4 万），要选小一点。主体自己、上级派活时也可以另定。下一次开口就按新的来。")

    def _turn_compact_picked(self, _index):
        raw = self.turn_compact_box.currentData()
        if self.loading or self.ai is None or raw is None:
            return
        if raw == "":
            if "CompactAt" in self.ai:
                self.ai.pop("CompactAt", None)
                self._changed()
            return
        self._set("CompactAt", int(raw))

    def _context_picked(self, _index):
        self._set("Context", self.context_box.currentData() or "")
        self.update_context_note()

    def update_context_note(self):
        ai = self.ai
        if ai is None:
            return
        mode, keep = context.setting(ai)
        if mode == "lean":
            text = (f"原样只带最近 {keep} 轮（还没整理的会多带几轮）。更早的由工作台交给同一个 AI 用最低档思考整理成进展摘要，"
                    f"大约每 {keep} 轮整理一次，会话里会记一行；摘要在聊天框「📚 知识点」的“⋯”里能看。"
                    "长期有用的东西在知识点框架里，本来就每轮都带。")
            if model.is_claude_code(ai):
                text += "选了这一项，Claude Code 就不再接着它自己的会话：以前读过哪些文件、做过哪些操作的细节它不记得了。"
        elif model.is_claude_code(ai):
            window = context.compact_window(ai)
            text = ("Claude Code 接着它自己的会话往下聊（连做过的操作都记得）。它每用一次工具，就把整个会话再发一遍，会话越长每一步越贵。"
                    + (f"上下文超过 {context.window_text(window)} tokens 时，它自己把前面的内容压缩成摘要接着干，会话里会记一行。" if window
                       else "选了这一项，要快到模型的上限（Opus 是 100 万）它才压缩。")
                    + ("“环境变量”里也写了 CLAUDE_CODE_AUTO_COMPACT_WINDOW 的话（套餐预设常带一行 =1000000），取两个里小的那个。" if window
                       else "“环境变量”里写了 CLAUDE_CODE_AUTO_COMPACT_WINDOW 的话按那里写的。"))
        else:
            text = "每次把以前所有的聊天文字都发过去：会话越长越费 token、越慢，超过模型的上限会直接出错。"
        self.context_note.setText(text + "下一次开口就按新的来。")

    def _effort_picked(self, _index):
        self._set("Effort", self.effort_box.currentData() or "")
        self.update_effort_note()

    def update_effort_note(self):
        """“思考程度”下面的说明：没有档位时为什么；有的话，没选时到底按什么来。"""
        ai = self.ai
        if ai is None:
            return
        rule = effort.rule(ai)
        if not rule.levels:
            self.effort_note.setText(rule.why)
            return
        text = "下一次开口就按新的来，正在进行的这一轮不变。用这个 AI 的主体都一样；想让不同主体用不同的档，就多加一个 AI 接入。"
        if rule.why:
            text = rule.why + text
        if effort.host_of(ai) == "api.openai.com" and not model.is_external(ai):
            text = "OpenAI 的新模型（GPT-6 这一代）在这种接口上不能边思考边用工具，要让它干活请改用 Codex 接入。" + text
        if effort.value(ai):
            text = "固定用这一档：上级派活时改不了，主体自己也调不了。" + text
        else:
            own = ""
            if model.is_claude_code(ai):
                for line in self.claude_env.toPlainText().splitlines():
                    key, eq, value = line.partition("=")
                    if eq and key.strip().upper() == "CLAUDE_CODE_EFFORT_LEVEL":
                        own = value.strip()
            if own:
                text = f"现在按下面“环境变量”里写的 CLAUDE_CODE_EFFORT_LEVEL={own} 来；在这里选一档就以这里为准。" + text
            elif model.is_codex(ai):
                text = "各个模型的默认不一样（点“获取最新模型”能看到，有的默认就是最低那档）。" + text
            elif model.is_claude_code(ai) and ai.get("PlanMode") and "glm" in (ai.get("Model") or "").lower():
                text = "不选时 Claude Code 让 GLM 用的是「高」；智谱对写代码推荐「最高」。" + text
            elif rule.default and not model.is_external(ai):
                text = f"不选时这个模型用的是「{model.effort_label(rule.default)}」。" + text
        self.effort_note.setText(text)

    def update_proxy_note(self):
        """“代理”一栏下面的说明：平时讲怎么填；填得不对、或这种 AI 用不了这种代理时，用红字说出来。"""
        ai = self.ai
        if ai is None:
            return
        text = self.proxy_box.text()
        kind, value = parse_proxy(text)
        claude = model.is_claude_code(ai)
        external = model.is_external(ai) or model.is_codex(ai)
        bad = INVALID_PROXY if kind == "invalid" else NO_SOCKS if kind == "socks" and claude else ""
        if bad:
            note = bad
        elif kind in ("http", "socks"):
            host, port, user = proxy_parts(value)
            note = (f"识别为{' SOCKS' if kind == 'socks' else ' HTTP'} 代理：主机 {host}，端口 {port}" +
                    (f"，用户名 {user}，密码已隐藏" if user else "，不带账号") +
                    "。这个 AI 的请求都从它走" + ("（工作台启动它的程序时把代理交给它）" if external else "") +
                    "。点「测试连接」可以确认通不通。会加密保存。")
        elif kind == "extract":
            host = proxy_parts(value)[0] or host_of(text)
            note = (f"识别为代理 API（提取链接，{host}）。需要代理时工作台访问这个链接取一个来用；取到的能用就一直用，连不上了才取新的，"
                    "免得白白消耗提取次数。点「测试连接」可以确认。会加密保存。")
        elif kind == "direct":
            note = "这个 AI 不走任何代理，直接连接（系统里设了代理也不走）。"
        elif kind == "unknown":
            note = "（代理那一块还没搬过来，暂时认不出填的是什么。）会加密保存。"
        else:
            note = ("留空 = 跟随系统的代理设置。可以填一个固定代理，服务商给的几种写法都认：主机:端口、主机:端口:用户名:密码、用户名:密码:主机:端口、"
                    "用户名:密码@主机:端口、主机:端口@用户名:密码" +
                    ("（Claude Code 只支持 HTTP 代理）" if claude else "（前面加 socks5:// 表示 SOCKS 代理）") +
                    "；也可以填代理 API 的提取链接；填 direct 表示这个 AI 不走任何代理。")
        self.proxy_note.setText(note)
        self.proxy_note.setStyleSheet(f"color:{theme.DANGER if bad else theme.SUB}; font-size:8pt; margin-top:3px;")

    def update_region_note(self):
        """
        接口地址认得出是哪一家的哪个版本时，在下面标出来，免得密钥和版本对不上。
        把“套餐专用”的地址填进了普通 AI 条目时，用红字提醒：那样由工作台直接调用，按各家的规则是不允许的。
        """
        ai = self.ai
        if ai is None:
            return
        url = self.base_url.text()
        text, warn = "", False
        recognize = preset_fn("recognize")
        other_billing = preset_fn("other_billing")
        plan_only = preset_fn("plan_only_name")
        try:
            if model.is_claude_code(ai) and ai.get("PlanMode"):
                known = recognize(url, plan=True) if recognize else None
                if known is not None:
                    text = (f"这是「{pv(known, 'Family')}」{pv(known, 'Region')}的套餐地址（给 Claude Code 用的那一个），"
                            f"密钥要在 {pv(known, 'KeySite')} 创建。" + self._others(known))
                    api = (other_billing(known) or [None])[0] if other_billing else None
                    if api is not None:
                        text += f"\n这家按量付费的 API 是另一个地址：{pv(api, 'BaseUrl')}，密钥也和套餐的不通用。"
                    if pv(known, "OpenAiUrl"):
                        text += (f"\n这个套餐另有一个 OpenAI 兼容的地址：{pv(known, 'OpenAiUrl')}。"
                                 "按它的规则那个地址只给指定的编程工具用，工作台不直接调用它。")
            elif not model.is_external(ai):
                plan_name = plan_only(url) if plan_only else None
                fmt = preset_fn("format_hint")
                mismatch = fmt(ai.get("Protocol"), url) if fmt else ""
                if mismatch:
                    warn = True             # 接口类型和地址对不上：服务器回的东西读不懂，「测试连接」也不会成功
                    text = mismatch
                elif plan_name:
                    warn = True
                    text = (f"这是「{plan_name}」套餐专用的地址。按它的使用规则，套餐只能在指定的编程工具里用；像这样由工作台直接调用，"
                            "可能被限制权益甚至封号。请改用上面预设里「套餐 / 订阅」那一组，由官方的 Claude Code 程序去调用。")
                else:
                    known = recognize(url) if recognize else None
                    if known is not None:
                        text = f"这是「{pv(known, 'Family')}」{pv(known, 'Region')}的地址，密钥要在 {pv(known, 'KeySite')} 申请。" + self._others(known)
                        plans = list(other_billing(known) or []) if other_billing else []
                        if plans:
                            names = "、".join(dict.fromkeys(pv(p, "Family") or "" for p in plans))
                            text += (f"\n这家还有包月套餐（{names}）：地址和这里一样，但要用套餐专用的密钥，默认模型也不同。想用套餐，请在上面的列表里选它。"
                                     if pv(plans[0], "BaseUrl") == pv(known, "BaseUrl") else
                                     f"\n这家还有包月套餐（{names}）：套餐用的是另一个地址（{pv(plans[0], 'BaseUrl')}）和另一把密钥，和这里的不通用。"
                                     "想用套餐，请在上面的列表里选它。")
        except Exception:
            self.k.report(sys.exc_info(), "识别接口地址")
            text = ""
        self.region_note.setText(text)
        self.region_note.setStyleSheet(f"color:{theme.DANGER if warn else theme.ACCENT}; font-size:8pt; margin-top:3px;")
        self.region_note.setVisible(bool(text))

    @staticmethod
    def _others(known):
        others = other_regions(known)
        return f"{others}的密钥在这里不能用。" if others else ""

    def update_claude_where(self):
        """说明现在用的是哪一份 Claude Code，并给出把它放进工作台自己文件夹（或检查更新）的按钮。用户自己填了位置时不多事。"""
        ai = self.ai
        if ai is None or not model.is_claude_code(ai):
            return
        installing = bool(self.k.runtime.get("claude_install"))
        cc = pickers.optional("wp.connect.claude_code")
        if cc is None or not hasattr(cc, "where"):
            self.claude_where.setText("Claude Code 接入那一块还没搬过来，暂时用不了。")
            self.own_btn.setVisible(False)
            return
        try:
            source = cc.where(self.k, ai)
        except Exception:
            self.k.report(sys.exc_info(), "查找 Claude Code")
            source = None
        auto = not (ai.get("Command") or "").strip()
        notes = {
            None: ("这台电脑上还没有 Claude Code。点右边的按钮，工作台会从 Anthropic 官方下载一份放进自己的文件夹（约 400 MB）。" if auto
                   else "在填的这个位置没有找到程序。清空它可以改回自动查找。"),
            "own": "用的是工作台自己文件夹里的这一份，不依赖 VS Code 或装在别处的 Claude Code。它不会自己更新，隔一段时间可以点右边的按钮检查一下。",
            "vscode": "现在用的是 VS Code 的 Claude Code 扩展里自带的那一份，卸载 VS Code 或那个扩展后它就没有了。可以放一份到工作台自己的文件夹里，以后就用工作台里的。",
            "standalone": "现在用的是单独安装在你用户文件夹里的那一份。可以放一份到工作台自己的文件夹里，以后就用工作台里的。",
        }
        self.claude_where.setText(notes.get(source, "用的是你填的这个位置。清空它可以改回自动查找（先用工作台里的，再找装在别处的）。"))
        if not installing:
            self.own_btn.setText("检查更新…" if source == "own" else "下载到工作台里…" if source is None else "放进工作台里…")
        else:
            self.own_btn.setText("取消")
        self.own_btn.setVisible(auto or installing)

    # ───────────── 预设 ─────────────

    def _preset_picked(self, index):
        ai = self.ai
        p = self.presets[index] if 0 <= index < len(self.presets) else None
        if ai is None or p is None or pv(p, "Protocol") is None or is_header(p):
            return
        label = pv(p, "Label") or pv(p, "Name") or ""
        # 这个条目已经配置过的话，选预设会把它的接口类型、地址和模型都换掉，所以先问一句。
        configured = (model.is_external(ai) or model.is_codex(ai) or bool(secret.get(ai, "ApiKey"))
                      or bool((ai.get("BaseUrl") or "").strip()))
        if configured and not dialogs.confirm(
                self.k, "替换这个 AI 的设置",
                f"「{ai.get('Name')}」已经有设置了。要把它改成「{label}」吗？\n\n"
                "它的接口类型、地址和模型会被替换，密钥不会清掉。\n如果只是想再绑定一个 AI，请点“取消”，然后用左下角的“绑定新的 AI”。"):
            self.preset_box.setCurrentIndex(0)
            return
        # 名字是自动起的才跟着换（比如从“国内版”换到“国际版”）；用户自己起的名字不动
        if is_auto_name(ai.get("Name")):
            ai["Name"] = pv(p, "Name") or ai.get("Name")
        was_claude = model.is_claude_code(ai)
        protocol = pv(p, "Protocol")
        ai["Protocol"] = protocol
        family, region, key_site = pv(p, "Family"), pv(p, "Region"), pv(p, "KeySite")
        typed_key = bool(secret.get(ai, "ApiKey"))
        if pv(p, "Plan"):
            # 套餐：官方的 Claude Code 程序 + 这家套餐的接口地址。密钥由用户自己填。
            if not was_claude:
                ai["Command"] = ""
            ai["PlanMode"] = True
            ai["BaseUrl"] = pv(p, "BaseUrl") or ""
            ai["Model"] = pv(p, "Model") or ""
            secret.put(ai, "Env", merge_env(pv(p, "Env") or "", secret.get(ai, "Env") if was_claude else ""))
            forget_sessions(self.k, ai)
            note = pv(p, "Note") or ""
            msg = (f"已填入「{family}」{region}的套餐地址、文档推荐的模型和设置。再填上套餐的密钥（在 {key_site} 创建），点「测试连接」。\n" +
                   (note + "\n" if note else "") + "测试会真的问模型一句“你好”，消耗一点点套餐额度。" +
                   ("\n如果上面已有的密钥不是这个套餐的，请换成这个套餐的。" if typed_key else ""))
        elif protocol == "claude-code":
            if not was_claude:
                ai["Command"] = ""
                secret.put(ai, "Env", "")
            ai["PlanMode"] = False
            ai["BaseUrl"] = ""
            ai["Model"] = ""
            forget_sessions(self.k, ai)
            msg = "不用填任何东西。点「测试连接」看看这台电脑上有没有 Claude Code、登录了没有；没登录就点「登录 Claude 账号…」。"
        elif protocol == "codex":
            ai["Command"] = ""
            ai["Args"] = []
            ai["PlanMode"] = False
            ai["BaseUrl"] = ""
            ai["Model"] = ""
            ai["SupportsTools"] = True
            msg = ("不用填任何东西。点「测试连接」看看这台电脑上有没有 Codex、登录了没有；没登录就点「登录 ChatGPT 账号…」。\n"
                   "然后到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它，它能做什么照那个主体的权限来。")
        elif protocol == "acp":
            ai["Command"] = pv(p, "BaseUrl") or ""
            ai["Args"] = (pv(p, "Model") or "").split()
            msg = pv(p, "Note") or "已填入启动命令。前提是这台电脑上已经装好了它（DSH 的安装命令：npm install -g @deepseek-ai/dsh）。装好并配好密钥后，点「测试连接」。"
        else:
            ai["BaseUrl"] = pv(p, "BaseUrl") or ""
            ai["Model"] = pv(p, "Model") or ""
            msg = ("已填入接口地址和模型，再填上你的 API 密钥就可以测试了。" if not family else
                   f"已填入「{family}」{region}的接口地址和模型。密钥要在 {key_site} 申请；" +
                   (f"{other_regions(p)}的账号和密钥在这里不能用，接口地址也不一样。" if other_regions(p) else "") +
                   ("\n如果刚才填的密钥是另一个版本的，请换成这个版本的。" if typed_key else ""))
        self._changed()
        keep = self.preset_box.currentIndex()
        self.select(ai)                         # 表单里的各项换成新的
        self.preset_box.setCurrentIndex(keep)
        self._result(msg, None)

    # ───────────── 获取最新模型 ─────────────

    def _close_models(self):
        self.k.runtime.pop("ais_fetch", None)
        self.model_panel.hide()

    def _fetch_models(self):
        ai = self.ai
        if ai is None:
            return
        fn = None
        for module, name in (("wp.connect.models", "fetch"), ("wp.connect.model_catalog", "fetch"), ("wp.connect.ai_client", "list_models")):
            mod = pickers.optional(module)
            fn = getattr(mod, name, None) if mod else None
            if fn is not None:
                break
        self.model_panel.show()
        self.model_chooser.hide()
        if fn is None:
            self._model_status("“获取最新模型”还在从旧版搬过来，暂时请照着服务商的文档填。", True)
            return
        token = object()
        self.k.runtime["ais_fetch"] = token
        self._model_status("正在获取模型列表…", False)
        self.fetch_btn.setEnabled(False)
        k = self.k

        def work():
            try:
                result, error = fn(k, ai), None
            except Exception as e:
                result, error = None, str(e) or type(e).__name__

            def done():
                if not _alive(self):
                    return
                self.fetch_btn.setEnabled(True)
                if k.runtime.get("ais_fetch") is not token or self.ai is not ai:
                    return          # 中途换了别的 AI，或又点了一次、收起了
                k.runtime.pop("ais_fetch", None)
                if error is not None:
                    return self._model_status("没能取到模型列表：" + error, True)
                self.fetched, note = _models_of(result)
                self.loading = True
                self.model_filter.setText("")
                self.model_all.setChecked(False)
                self.loading = False
                self._model_status(note or f"取到 {len(self.fetched)} 个模型。", False)
                self.model_chooser.show()
                self._show_models()
            k.ui(done)
        threading.Thread(target=work, name="获取模型列表", daemon=True).start()

    def _model_status(self, text, bad):
        self.model_status.setText(text)
        self.model_status.setStyleSheet(f"color:{theme.DANGER if bad else theme.SUB}; font-size:9pt;")

    def _show_models(self):
        if self.loading:
            return
        flt = self.model_filter.text().strip().lower()
        hidden = sum(1 for m in self.fetched if not m["chat"])
        show_all = self.model_all.isChecked()
        self.model_all.setText(f"也显示看起来不是对话用的模型（向量、语音、绘图等，共 {hidden} 个）")
        self.model_all.setVisible(hidden > 0)
        current = ((self.ai or {}).get("Model") or "").strip()
        self.model_list.clear()
        for m in self.fetched:
            if not (show_all or m["chat"]):
                continue
            if flt and flt not in m["display"].lower() and flt not in (m["label"] or "").lower():
                continue
            item = QtWidgets.QListWidgetItem(m["display"] + (f"　　{m['label']}" if m["label"] else ""))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, m["id"])
            self.model_list.addItem(item)
            if m["id"] == current:
                self.model_list.setCurrentItem(item)
        # 选中现在用的那个会把列表滚到它那里，排在最前面的（服务给的最新、默认的那几个）就被挡在上面看不见了——
        # 先前用户就以为 Codex 里有的 GPT-6.2 面板取不到。所以总是回到最上面，现在用的照样高亮。
        self.model_list.scrollToTop()
        QtCore.QTimer.singleShot(0, self.model_list.scrollToTop)       # 列表排好版以后再回一次（选中引起的滚动可能晚一步）

    def _model_clicked(self, item):
        if self.ai is None:
            return
        model_id = item.data(QtCore.Qt.ItemDataRole.UserRole) or ""
        self.model_box.setText(model_id)        # 会经 textChanged 写回去

    # ───────────── 绑定、默认、解除、测试、登录 ─────────────

    def add(self):
        ai = model.new_ai()
        self.ais().append(ai)
        refresh_default(self.k)
        store.save(self.k)
        self.ai = ai
        self.fill_list()
        self.select(ai)
        self.k.bus.emit("ais-changed")

    def _make_default(self):
        if self.ai is None:
            return
        model.cfg(self.k)["DefaultAiId"] = self.ai.get("Id")
        store.save(self.k)
        self.k.bus.emit("ais-changed")

    def _delete(self):
        ai = self.ai
        if ai is None:
            return
        if not dialogs.confirm(self.k, "解除绑定", f"确定解除绑定「{ai.get('Name')}」吗？它的接口地址和密钥会从本机删除。", danger=True):
            return
        if model.is_external(ai) and not model.is_claude_code(ai):
            acp = pickers.optional("wp.connect.acp")
            fn = getattr(acp, "disconnect", None) if acp else None
            if fn is not None:
                try:
                    fn(self.k, ai)
                except Exception:
                    self.k.report(sys.exc_info(), "断开外部智能体")
        ais = self.ais()
        for i, a in enumerate(ais):
            if a is ai:
                del ais[i]
                break
        refresh_default(self.k)
        store.save(self.k)
        self.ai = None
        self.k.bus.emit("ais-changed")

    def _result(self, text, ok):
        """ok：True 绿字，False 红字，None 灰字。"""
        self.test_result.setText(text)
        color = GREEN if ok is True else theme.DANGER if ok is False else theme.SUB
        self.test_result.setStyleSheet(f"color:{color}; margin-top:12px;")

    def _test(self):
        ai = self.ai
        if ai is None or self.k.runtime.get("ais_testing"):
            return
        self.test_btn.setFocus()        # 让正在编辑的输入框把内容写回去
        self._temperature_done()
        self._max_tokens_done()
        k = self.k
        protocol = ai.get("Protocol") or "openai"
        client = pickers.optional("wp.connect.ai_client")
        fn = getattr(client, "test", None) if client else None       # 各种接入都由它分派，结果统一成 (成功没有, 说明)
        if fn is None:
            return self._result("AI 接口那一块还没搬过来，暂时测试不了。", False)
        k.runtime["ais_testing"] = True
        self.test_btn.setEnabled(False)
        self._result("正在通过 Claude Code 连接套餐接口，可能要等十几秒…" if protocol == "claude-code" and ai.get("PlanMode")
                     else "正在连接…", None)

        def work():
            try:
                result = fn(k, ai)
                ok, text = result if isinstance(result, tuple) else (True, str(result or ""))
            except Exception as e:
                ok, text = False, "连接失败：" + (str(e) or type(e).__name__)

            def done():
                k.runtime.pop("ais_testing", None)
                if not _alive(self):
                    return
                self.test_btn.setEnabled(True)
                if self.ai is ai:
                    if ok and protocol == "acp" and "AI 团队" not in text:
                        text2 = text + "\n接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。"
                    else:
                        text2 = text
                    self._result(text2, bool(ok))
                    self.update_claude_where()      # 测试会重新找一遍程序（比如刚装好了独立版）
                store.save(k)
                self._update_item()
            k.ui(done)
        threading.Thread(target=work, name="测试连接", daemon=True).start()

    def _login_button(self):
        """「登录…」按钮：Claude Code（不是套餐）、Codex、Grok Build（外部智能体，启动命令是 grok）才有。"""
        if not hasattr(self, "login_btn"):
            return
        ai = self.ai or {}
        claude, codex, grok = model.is_claude_code(ai), model.is_codex(ai), _is_grok(ai)
        self.login_btn.setVisible((claude and not ai.get("PlanMode")) or codex or grok)
        self.login_btn.setText("登录 ChatGPT 账号…" if codex else "登录 Grok 账号…" if grok else "登录 Claude 账号…")
        self.login_btn.setToolTip(
            "打开 Codex 自己的登录窗口，它会带你到浏览器里登录 ChatGPT 账号。工作台不经手账号和密码。" if codex else
            "打开 Grok Build 自己的登录窗口（grok login），它会带你到浏览器里登录。工作台不经手账号和密码，登录存在它自己的文件夹里。" if grok else
            "打开 Claude Code 自己的登录窗口，它会带你到浏览器里登录。工作台不经手账号和密码。")

    def _login(self):
        ai = self.ai
        if ai is None:
            return
        codex, grok = model.is_codex(ai), _is_grok(ai)
        cc = pickers.optional("wp.connect.codex" if codex else "wp.connect.acp" if grok else "wp.connect.claude_code")
        fn = getattr(cc, "login", None) if cc else None
        who = "Codex" if codex else "Grok Build" if grok else "Claude Code"
        if fn is None:
            return self._result(who + " 接入那一块还没搬过来，暂时登录不了。", False)
        k = self.k

        def work():
            try:
                fn(k, ai)
                text, ok = (f"已打开 {who} 的登录窗口，请按里面的提示操作（它会打开浏览器让你登录）。\n"
                            "登录完成、窗口关闭后，点「测试连接」确认。"), None
            except Exception as e:
                text, ok = "没能打开登录窗口：" + (str(e) or type(e).__name__), False
            k.ui(lambda: _alive(self) and self.ai is ai and self._result(text, ok))
        threading.Thread(target=work, name="登录 Claude", daemon=True).start()

    def _own_claude(self):
        """把官方的 Claude Code 放一份进工作台的文件夹，或者检查更新。进行中再点一次是取消。"""
        k = self.k
        job = k.runtime.get("claude_install")
        if job:
            job["cancel"].set()
            return
        cc = pickers.optional("wp.connect.claude_code")
        fn = getattr(cc, "install", None) if cc else None
        if fn is None:
            return self._result("Claude Code 接入那一块还没搬过来，暂时放不进来。", False)
        ai = self.ai
        try:
            have = cc.where(k, ai) == "own" if ai is not None else False
        except Exception:
            have = False
        target = ""
        target_fn = getattr(cc, "own_target", None)
        if target_fn is not None:
            try:
                target = str(target_fn(k))
            except Exception as e:
                return self._result(str(e), False)
        text = (("工作台会向 Anthropic 官方查询 Claude Code 的最新版本。有新版本的话，下载（约 400 MB）并替换工作台里现有的这一份。\n\n") if have else
                ("工作台会在自己的文件夹里放一份 Anthropic 官方的 Claude Code" + (f"：\n\n    {target}\n\n" if target else "。\n\n") +
                 "先向官方查询最新版本。这台电脑上别处已有同一版本的话，核对一致后直接复制，不用下载；否则从官方下载，约 400 MB。\n\n")) + \
            "拿到的文件会和官方清单里的校验值核对，对不上就不用。程序本身不做任何改动。\n\n现在开始吗？"
        if not dialogs.confirm(k, "检查 Claude Code 的更新" if have else "把 Claude Code 放进工作台", text):
            return
        cancel = threading.Event()
        job = {"cancel": cancel}
        k.runtime["claude_install"] = job
        proxy = secret.get(ai, "Proxy") if ai is not None else ""
        self.test_btn.setEnabled(False)
        self.update_claude_where()

        def report(line):
            k.bus.emit("claude-install", str(line), None)

        def work():
            try:
                result = fn(k, report, cancel, proxy) or {}
                if cancel.is_set():
                    raise InterruptedError()
                get = (lambda n: result.get(n, result.get(n.lower()))) if isinstance(result, dict) else (lambda n: getattr(result, n.lower(), None))
                summary_text = str(get("Summary") or "完成了。")
                text, ok = summary_text + ("\n点「测试连接」可以确认它能用。" if get("Changed") else ""), True
                forget = getattr(cc, "forget", None)
                if forget is not None:
                    forget(k)
            except InterruptedError:
                text, ok = "已取消，工作台里的文件没有变化。", None
            except Exception as e:
                text, ok = ("已取消，工作台里的文件没有变化。", None) if cancel.is_set() else ("没有成功：" + (str(e) or type(e).__name__), False)

            def done():
                k.runtime.pop("claude_install", None)
                k.bus.emit("claude-install", text, ok)
                k.bus.emit("ais-changed")           # 列表里“找不到程序”的红字也跟着更新
            k.ui(done)
        threading.Thread(target=work, name="放进 Claude Code", daemon=True).start()

    def _install_progress(self, text, ok=None):
        if ok is None and self.k.runtime.get("claude_install"):
            self._result(text, None)
        else:
            self._result(text, ok)
            self.test_btn.setEnabled(not self.k.runtime.get("ais_testing"))
        self.update_claude_where()


def _models_of(result):
    """获取到的模型列表 → ([{"id","display","label","chat"}], 说明)。结果可以是列表，或带 models / note 的 dict。"""
    note = ""
    items = result
    if isinstance(result, dict):
        items = result.get("models", result.get("Models", []))
        note = result.get("note", result.get("Note", "")) or ""
    elif result is not None and not isinstance(result, (list, tuple)):
        items = getattr(result, "models", None) or getattr(result, "Models", None) or []
        note = getattr(result, "note", "") or getattr(result, "Note", "") or ""
    catalog = pickers.optional("wp.connect.model_catalog")
    looks_like_chat = getattr(catalog, "looks_like_chat", None) if catalog else None
    hint = getattr(catalog, "hint", None) if catalog else None
    out = []
    for m in items or []:
        if isinstance(m, str):
            m = {"Id": m}
        mid = pv(m, "Id", "") or ""
        try:
            label = hint(m) if hint and isinstance(m, dict) else (pv(m, "Label", "") or "")
        except Exception:
            label = pv(m, "Label", "") or ""
        chat = pv(m, "IsChat")
        if chat is None:
            chat = looks_like_chat(mid) if looks_like_chat else True
        out.append({"id": mid, "display": mid or "（留空 = 用 Claude Code 的默认模型）", "label": label or "", "chat": bool(chat)})
    return out, note


def build(k):
    return AisView(k)
