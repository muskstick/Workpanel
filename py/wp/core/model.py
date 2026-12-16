"""
数据结构和小工具。设置全是普通的 dict / list（直接就是 config.json 里的样子，字段名和 C# 版一样），
这样代码重新载入时数据不受影响。这里放：方框的种类、新建各种东西时的默认值、按编号查找、时间的读写。

设置的根：k.state["config"]（用 cfg(k) 取）。改了数据之后：
- 要存盘就调用 store.save(k)（或 store.save_soon(k)：一小会儿后再存，适合打字这类频繁的改动）；
- 要让别的方框知道，就 k.bus.emit(主题, ...)。主题一览见 py/ARCHITECTURE.md。
"""
import datetime
import uuid

COLS, ROWS = 24, 16      # 每个栏目是 24 列 × 16 行的网格


def cfg(k) -> dict:
    return k.state["config"]


def new_id() -> str:
    return uuid.uuid4().hex


# ───────────────────────── 时间（和 C# 的 DateTime 写法互通） ─────────────────────────

def now_text() -> str:
    """现在的时刻，写成 C# 版也读得懂的样子：2026-12-02T12:23:33.534208+08:00。"""
    return datetime.datetime.now().astimezone().isoformat(timespec="microseconds")


def to_text(dt) -> str:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.isoformat(timespec="microseconds")


def parse_time(text):
    """读 C# 写的时间（小数点后可能有 7 位、可能带时区、可能不带）。读不懂返回 None。结果是不带时区的本地时间。"""
    if not text:
        return None
    if isinstance(text, datetime.datetime):
        dt = text
    else:
        s = str(text).strip().replace("Z", "+00:00")
        if "." in s:
            head, rest = s.split(".", 1)
            digits = ""
            i = 0
            while i < len(rest) and rest[i].isdigit():
                digits += rest[i]
                i += 1
            s = head + "." + (digits[:6].ljust(6, "0")) + rest[i:]
        try:
            dt = datetime.datetime.fromisoformat(s)
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


# ───────────────────────── 方框的种类 ─────────────────────────
# 种类名和 C# 版一样。AI 项目表、AI 明细存盘时写成 "Org" + OrgPart（旧版本也读得进去），见 kind_of / set_kind。

KINDS = ["Sticky", "Note", "Chat", "Todo", "Workflow", "OrgProjects", "Org", "OrgDetail", "Server", "Schedule", "Arch", "ProjectArch"]

LABELS = {
    "Sticky": "时间便签", "Note": "随手记", "Chat": "AI 聊天", "Todo": "待办清单", "Workflow": "工作流",
    "Org": "AI 团队层级", "OrgProjects": "AI 项目表", "OrgDetail": "AI 明细", "Server": "服务器", "Schedule": "定时任务",
    "Arch": "架构图",
    "ProjectArch": "项目架构图",
}

DESCRIBE = {
    "Sticky": "当前时间 + 带提醒时间的小便签",
    "Note": "一块随便写的文本区",
    "Chat": "选一个 AI 主体聊天，自动调出它的会话",
    "Todo": "勾选式待办，可让 AI 把目标拆成任务",
    "Workflow": "多个 AI 步骤按顺序自动执行",
    "Org": "用方框和连线规划 AI 的上下级；右键方框可以归类、转移、添加、删除",
    "OrgProjects": "所有项目一览：新建、挪动、删除项目，选总管和团队规则",
    "OrgDetail": "在层级里选中的 AI：职责、上级、所属项目和各项权限",
    "Server": "连接服务器：CPU、负载、内存、硬盘用量，浏览和查看文件",
    "Schedule": "到点把任务交给指定的 AI 主体去做：一次、每天、每周或每隔一段时间",
    "Arch": "画项目的架构：方框、连线，每个方框挂笔记 / 文件 / 网址；也能从代码自动生成，再自己调",
    "ProjectArch": "跟着「AI 团队」里的项目走：每个项目一张架构图，用项目文件夹自动生成，换项目就换图",
}

DEFAULT_SIZE = {"Sticky": (7, 8), "Note": (7, 8), "Chat": (12, 12), "Todo": (8, 10), "Workflow": (12, 14),
                "Org": (13, 14), "OrgProjects": (5, 14), "OrgDetail": (6, 14), "Server": (16, 16), "Schedule": (14, 14),
                "Arch": (24, 16), "ProjectArch": (24, 16)}

MIN_SIZE = {"Note": (3, 2), "Sticky": (5, 5), "Todo": (5, 4), "Chat": (6, 6), "Workflow": (8, 6), "Org": (5, 6),
            "OrgProjects": (3, 5), "OrgDetail": (4, 6), "Server": (10, 8), "Schedule": (10, 8), "Arch": (10, 8), "ProjectArch": (10, 8)}


def is_team(kind) -> bool:
    return kind in ("Org", "OrgProjects", "OrgDetail")


def kind_of(widget: dict) -> str:
    t = widget.get("Type") or "Note"
    if t == "Org":
        part = widget.get("OrgPart")
        return "OrgProjects" if part == "Projects" else "OrgDetail" if part == "Detail" else "Org"
    if t == "Note" and widget.get("Part") in ("Arch", "ProjectArch"):
        return widget["Part"]
    return t


def set_kind(widget: dict, kind: str):
    """
    存盘时的种类。C# 版不认识的种类也写成它认识的（读不懂整个设置文件会坏）：
    AI 项目表、AI 明细写成 "Org" + OrgPart；架构图写成 "Note" + Part="Arch"（C# 版把它当成一块空的随手记，图的数据在 "Arch" 里，它会忽略）；
    项目架构图同样写成 "Note" + Part="ProjectArch"（每个项目的图在 "ProjectArchs" 里）。
    """
    widget.pop("OrgPart", None)
    widget.pop("Part", None)
    if kind == "OrgProjects":
        widget["Type"], widget["OrgPart"] = "Org", "Projects"
    elif kind == "OrgDetail":
        widget["Type"], widget["OrgPart"] = "Org", "Detail"
    elif kind in ("Arch", "ProjectArch"):
        widget["Type"], widget["Part"] = "Note", kind
    else:
        widget["Type"] = kind


def new_arch() -> dict:
    """一张架构图的数据（放在方框的 "Arch" 里）。字段见 py/ARCHITECTURE.md 的“架构图”。"""
    return {"Nodes": [], "Links": [], "Source": {"Folder": "", "Detail": "folder", "Scanned": None}, "Zoom": 1.0}


def new_widget(kind, col=0, row=0, w=None, h=None, title=None) -> dict:
    dw, dh = DEFAULT_SIZE.get(kind, (8, 8))
    widget = {"Id": new_id(), "Title": title if title is not None else LABELS.get(kind, ""),
              "Col": col, "Row": row, "W": w if w is not None else dw, "H": h if h is not None else dh,
              "Text": "", "AgentId": "", "ServerId": "", "AiId": "", "WorkflowInput": "",
              "Stickies": [], "Todos": [], "Steps": []}
    set_kind(widget, kind)
    if kind == "Workflow":
        widget["Steps"].append(new_step("第 1 步", "请处理下面的内容：\n\n{{input}}"))
    if kind == "Arch":
        widget["Arch"] = new_arch()
    if kind == "ProjectArch":
        widget["ProjectArchs"], widget["ProjectId"] = {}, ""
    return widget


def new_step(name="新步骤", prompt="") -> dict:
    return {"Name": name, "AiId": "", "Prompt": prompt, "Output": "", "Status": ""}


def new_section(name="新栏目", icon="📁") -> dict:
    return {"Id": new_id(), "Name": name, "Icon": icon, "Widgets": [], "ProjectId": ""}


# ───────────────────────── 新建各种东西时的默认值（字段和 C# 版一样） ─────────────────────────

def new_agent(name="新主体", **extra) -> dict:
    a = {"Id": new_id(), "Name": name, "Role": "", "AiId": "", "ParentId": "", "ProjectId": "", "X": 0.0, "Y": 0.0,
         "ExtraViewIds": [], "TalkIds": [], "McpServerIds": [], "Servers": [], "AcpSessionId": "", "AcpSessionAi": "",
         "CodeAccess": "None", "WorkDir": "", "AllowCommands": False, "FullLocal": False,
         "PanelAccess": False, "CanCreateSubordinates": False, "Messages": []}
    a.update(extra)
    return a


def new_message(role="user", content="", **extra) -> dict:
    m = {"Role": role, "From": "", "AiName": "", "Time": now_text(), "Content": content, "IsError": False}
    m.update(extra)
    return m


def new_ai(name="新的 AI", protocol="openai") -> dict:
    return {"Id": new_id(), "Name": name, "Protocol": protocol, "PlanMode": False, "Command": "", "Args": [],
            "EnvProtected": "", "BaseUrl": "", "Model": "", "SystemPrompt": "", "Temperature": None, "MaxTokens": 0,
            "Enabled": True, "SupportsTools": True, "ProxyProtected": "", "ApiKeyProtected": ""}


def new_server(name="新的服务器") -> dict:
    return {"Id": new_id(), "Name": name, "Host": "", "Port": 22, "User": "root", "Auth": "password",
            "PasswordProtected": "", "KeyPath": "", "KeyPassphraseProtected": "", "HostKey": "", "StartDir": "/"}


def new_project(name="新项目") -> dict:
    return {"Id": new_id(), "Name": name, "Folder": "", "LeadId": "", "ParentProjectId": "", "LeadOutside": False, "X": 0.0, "Y": 0.0}


def new_schedule(name="新的定时任务") -> dict:
    today9 = datetime.datetime.combine(datetime.date.today(), datetime.time(9, 0))
    return {"Id": new_id(), "Name": name, "AgentId": "", "Prompt": "", "Repeat": "daily", "At": to_text(today9),
            "Days": [], "EveryMinutes": 60, "Enabled": True, "Since": now_text(), "LastRun": None,
            "LastResult": "", "CreatedBy": ""}


def new_mcp(name="新的 MCP 服务") -> dict:
    return {"Id": new_id(), "Name": name, "Transport": "stdio", "Command": "", "Args": [], "WorkDir": "", "Url": "",
            "Enabled": True, "AutoApprove": False, "EnvProtected": "", "HeadersProtected": ""}


# ───────────────────────── 查找 ─────────────────────────

def _find(items, id_):
    if not id_:
        return None
    for x in items or []:
        if x.get("Id") == id_:
            return x
    return None


def agents(k):
    return cfg(k)["Agents"]


def find_agent(k, id_):
    return _find(cfg(k)["Agents"], id_)


def agent_by_name(k, name):
    name = (name or "").strip().lower()
    for a in cfg(k)["Agents"]:
        if (a.get("Name") or "").strip().lower() == name:
            return a
    return None


def find_project(k, id_):
    return _find(cfg(k)["Projects"], id_)


def find_server(k, id_):
    return _find(cfg(k)["Servers"], id_)


def find_section(k, id_):
    return _find(cfg(k)["Sections"], id_)


def find_schedule(k, id_):
    return _find(cfg(k)["Schedules"], id_)


def find_mcp(k, id_):
    return _find(cfg(k)["McpServers"], id_)


def find_ai(k, id_=None):
    """按编号找 AI；找不到时退回默认 AI，再退回第一个启用的 AI（和 C# 版 Store.FindAi 一样）。"""
    c = cfg(k)
    ais = c["Ais"]
    hit = _find(ais, id_)
    if hit:
        return hit
    hit = _find(ais, c.get("DefaultAiId"))
    if hit and hit.get("Enabled", True):
        return hit
    for a in ais:
        if a.get("Enabled", True):
            return a
    return None


def ai_of_agent(k, agent):
    return find_ai(k, (agent or {}).get("AiId"))


def is_claude_code(ai) -> bool:
    return (ai or {}).get("Protocol") == "claude-code"


def is_codex(ai) -> bool:
    """由 OpenAI 官方的 Codex 程序驱动（用 ChatGPT 账号的 Codex 额度）。它只负责“想”，工具用工作台自己的，所以权限设置和普通 AI 一样。"""
    return (ai or {}).get("Protocol") == "codex"


# 思考程度（2026-12-16，存在 AI 接入的 "Effort"，空着 = 用模型自己的默认）：所有的档位。哪个模型有哪几档、怎么发给它，见 wp.connect.effort。
# Codex 还有 ultra（让 Codex 自己再派子任务）和 persistent（长时间挂着干）：工作台里派活走 AI 团队，所以不放。
EFFORTS = (("low", "低"), ("medium", "中"), ("high", "高"), ("xhigh", "很高"), ("max", "最高"))


def effort_label(value) -> str:
    return dict(EFFORTS).get(value or "", value or "")


def is_external(ai) -> bool:
    """自己会动手干活的外部程序（外部智能体、Claude Code），不是单纯的模型接口。"""
    return (ai or {}).get("Protocol") in ("acp", "claude-code")


def busy(k):
    """正在干活的主体的编号（运行时状态，不存盘）。"""
    return k.runtime.setdefault("busy", set())


def is_busy(k, agent_id) -> bool:
    return agent_id in busy(k)
