"""
AI 做完一件事时提醒你，并且说清楚是哪个 AI、到哪里看（run-finished 事件，见 wp.agents.runner）。

只提醒一整件事的最外层（你或定时任务交代的那一轮、上级看下级汇报的那一轮）；交给下级的那些不单独提醒，上级做完才算这件事做完。
你自己点的“停止”不提醒（你知道）。
- 你正看着它的会话（工作台在前面、有个聊天方框正显示它）：右上角小字提示一下就行；
- 别的情况：
  · 右上角弹一张提示卡（NoticeCard）：谁做完了、它最后说了什么，点「查看」直接打开它的会话。你在工作台里时 8 秒后自己收起
    （鼠标放在上面时不收）；你不在时一直留着，等你切回来再开始算；
  · 记成“有新结果”，直到你在聊天方框里看到它的会话为止：左边栏多一个「🔔 N 个新结果」（UnseenBell，点开逐个列出，点哪个打开哪个）；
    哪个栏目的聊天方框正显示着它，那个栏目名后面带「●」；聊天方框的主体下拉列表里它的名字前面有个蓝点；
  · 你在别的窗口：任务栏图标一直闪到你切回工作台，标题上写明谁（几个就写几个名字），切回来恢复原来的标题；
    再按「设置 → 程序」里选的，在 Windows 右下角弹一条通知（点它直接打开那个 AI 的会话）。
“有新结果”只记在这次打开的工作台里（改代码重新载入不丢，关掉工作台就没了）。变了就发 unseen-changed。

Windows 通知：设置里的 SystemNotify = all（做完、出错都通知，默认）/ problems（只在出错、停下来等你决定时）/ off（不通知）。
用的是 Qt 的 QSystemTrayIcon：第一次要发通知时，右下角通知区域里出现工作台的小图标（点它把工作台叫到前面），
选“不通知”或者工作台关掉时收起。测试时 k.runtime["system_notify"](标题, 正文, 主体编号) 代替真的通知，不会真的弹出来。
"""
import time

from PySide6 import QtCore, QtGui, QtWidgets

from wp.core import model, store
from wp.ui import theme

TITLE = "Workpanel 工作台"
CARD_MS = 8000
SYSTEM_MS = 10000
VERB = {"done": "做完了", "error": "出错停下了", "halted": "停下来等你决定"}
SYSTEM_MODES = [("all", "做完、出错都通知"), ("problems", "只在出错、停下来等我决定时通知"), ("off", "不通知")]


def _state(k):
    st = k.runtime.setdefault("notify", {})
    st.setdefault("pending", [])        # 你不在工作台时有结果的：[(主体编号, how)]，标题用
    if any(not isinstance(p, tuple) for p in st["pending"]):
        st["pending"] = [p for p in st["pending"] if isinstance(p, tuple)]     # 旧版本记的是一句句话（重新载入前）
    st.setdefault("filter", None)
    st.setdefault("unseen", {})         # 主体编号 → {"How", "Time", "Text"}：还没看的结果（按先后）
    st.setdefault("card", None)
    return st


def unseen(k) -> dict:
    return _state(k)["unseen"]


def _mark(how):
    return "✓ " if how == "done" else "⚠ "


def _name(k, agent_id):
    return (model.find_agent(k, agent_id) or {}).get("Name") or "AI"


def snippet(agent, n=60):
    """它最后说的那段话里第一句正文（去掉 Markdown 的记号；“## 结果”这种标题跳过，只有标题时才用标题），提示里用。"""
    for m in reversed((agent or {}).get("Messages") or []):
        if m.get("Role") != "assistant" or not str(m.get("Content") or "").strip():
            continue
        heading = ""
        for raw in str(m.get("Content") or "").splitlines():
            raw = raw.strip()
            line = raw.lstrip("#>*-` ").strip().replace("**", "").replace("`", "")
            if not line or set(line) <= set("|-: "):
                continue
            if raw.startswith("#"):
                heading = heading or line
                continue
            return line if len(line) <= n else line[:n - 1] + "…"
        return heading[:n]
    return ""


# ───────────────────────── 你看到了没有 ─────────────────────────

def _window(k):
    win = getattr(k, "window", None)
    try:
        return win if win is not None and win.isVisible() else None
    except RuntimeError:
        return None


def chat_views(k):
    """现在看得到的聊天方框（在正显示的栏目里）。"""
    win = _window(k)
    if win is None:
        return []
    try:
        return [w for w in win.findChildren(QtWidgets.QWidget, "ChatWidget") if w.isVisibleTo(win)]
    except RuntimeError:
        return []


def _active(k):
    win = _window(k)
    try:
        return win is not None and win.isActiveWindow()
    except RuntimeError:
        return False


def watching(k, agent_id) -> bool:
    """你正看着它的会话：工作台在前面，有个看得到的聊天方框正显示它。"""
    return _active(k) and any((getattr(w, "current", None) or {}).get("Id") == agent_id for w in chat_views(k))


def seen(k, agent_id):
    if unseen(k).pop(agent_id, None) is not None:
        k.bus.emit("unseen-changed")


def seen_all(k):
    if unseen(k):
        unseen(k).clear()
        k.bus.emit("unseen-changed")


def seen_visible(k):
    """工作台在前面时：看得到的聊天方框正显示的那些主体，结果都算看过了。"""
    if not _active(k):
        return
    for w in chat_views(k):
        a = getattr(w, "current", None)
        if a is not None:
            seen(k, a.get("Id"))


def section_has_unseen(k, section) -> bool:
    """这个栏目里有聊天方框正显示着有新结果的主体（左边栏那一行后面带「●」）。"""
    ids = unseen(k)
    return bool(ids) and any(model.kind_of(w) == "Chat" and w.get("AgentId") in ids for w in (section or {}).get("Widgets", []))


# ───────────────────────── 切回工作台 ─────────────────────────

class _BackFilter(QtCore.QObject):
    """主窗口被你切回来（激活）时：标题恢复，看得到的会话算看过了，提示卡开始倒计时。"""

    def __init__(self, k):
        super().__init__()
        self.k = k

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.WindowActivate:
            clear(self.k)
        return False


def _watch(k, win):
    st = _state(k)
    if st["filter"] is None:
        st["filter"] = _BackFilter(k)
        win.installEventFilter(st["filter"])


def clear(k):
    """切回工作台：标题恢复原样；正看得到的会话里的结果算看过了（没看到的还留着「🔔」）。"""
    st = _state(k)
    st["pending"].clear()
    win = getattr(k, "window", None)
    if win is not None:
        try:
            win.setWindowTitle(TITLE)
        except RuntimeError:
            pass
    k.later(lambda: seen_visible(k), 0)


def _title(k, pending):
    ids = []
    for aid, _how in pending:
        if aid not in ids:
            ids.append(aid)
    mark = "✓ " if all(how == "done" for _aid, how in pending) else "⚠ "
    if len(ids) == 1:
        how = [h for aid, h in pending if aid == ids[0]][-1]
        return f"{_mark(how)}「{_name(k, ids[0])}」{VERB.get(how, VERB['done'])} — {TITLE}"
    names = "、".join(_name(k, aid) for aid in ids[:3])
    more = f" 等 {len(ids)} 个 AI" if len(ids) > 3 else ""
    return f"{mark}{names}{more} 有新结果 — {TITLE}"


# ───────────────────────── 做完了 ─────────────────────────

def run_finished(k, agent_id, top, how):
    if not top or how == "stopped":
        return
    win = getattr(k, "window", None)
    if win is None:
        return
    a = model.find_agent(k, agent_id) or {}
    name = a.get("Name") or "AI"
    text = f"「{name}」{VERB.get(how, VERB['done'])}"
    try:
        if watching(k, agent_id):
            win.toast(_mark(how) + text)
            return
        st = _state(k)
        st["unseen"].pop(agent_id, None)        # 再记一次：排到最后
        st["unseen"][agent_id] = {"How": how, "Time": time.strftime("%H:%M"), "Text": snippet(a)}
        k.bus.emit("unseen-changed")
        show_card(k, agent_id)
        if win.isActiveWindow():
            return
        _watch(k, win)
        st["pending"].append((agent_id, how))
        win.setWindowTitle(_title(k, st["pending"]))
        QtWidgets.QApplication.alert(win, 0)        # 0 = 一直闪，直到你切回工作台
        mode = system_mode(k)
        if mode == "all" or (mode == "problems" and how != "done"):
            body = st["unseen"][agent_id]["Text"] or "点这条通知打开它的会话"
            others = len(st["unseen"]) - 1
            if others > 0:
                body += f"\n（另外还有 {others} 个 AI 有新结果，在工作台左边栏的「🔔」里）"
            system_notify(k, f"{_mark(how)}「{name}」{VERB.get(how, VERB['done'])}", body, agent_id, warn=how != "done")
    except RuntimeError:
        pass                                        # 窗口正在关


def bring(k):
    """把工作台叫到前面（最小化了就先还原）。"""
    win = getattr(k, "window", None)
    if win is None:
        return
    try:
        if win.isMinimized():
            win.showNormal()
        win.raise_()
        win.activateWindow()
    except RuntimeError:
        pass


def open_result(k, agent_id):
    """打开它的会话：哪个栏目的聊天方框正显示着它就翻到那个栏目，没有就和「和它聊天」一样放进第一个聊天方框。"""
    bring(k)
    sections = model.cfg(k)["Sections"]
    home = next((s for s in sections if any(model.kind_of(w) == "Chat" and w.get("AgentId") == agent_id for w in s["Widgets"])), None)
    if home is not None:
        k.bus.emit("show-section", home["Id"])
    else:
        k.bus.emit("chat-with", agent_id)
    seen(k, agent_id)


# ───────────────────────── Windows 右下角的通知 ─────────────────────────

def system_mode(k) -> str:
    v = model.cfg(k).get("SystemNotify")
    return v if v in {m for m, _label in SYSTEM_MODES} else "all"


def set_system_mode(k, mode):
    if mode not in {m for m, _label in SYSTEM_MODES} or model.cfg(k).get("SystemNotify") == mode:
        return
    model.cfg(k)["SystemNotify"] = mode
    store.save(k)
    if mode == "off":
        hide_tray(k)


def system_available(k) -> bool:
    """这台电脑上能不能弹 Windows 通知（要有系统托盘）。"""
    return callable(k.runtime.get("system_notify")) or QtWidgets.QSystemTrayIcon.isSystemTrayAvailable()


def _tray(k):
    """右下角通知区域里工作台的小图标（发通知要靠它）。第一次要用时才做，之后留着。"""
    st = _state(k)
    tray = st.get("tray")
    if tray is not None:
        try:
            tray.isVisible()
        except RuntimeError:
            tray = None
    if tray is None:
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon = QtWidgets.QApplication.windowIcon()
        if icon.isNull() and getattr(k, "window", None) is not None:
            icon = k.window.windowIcon()
        tray = QtWidgets.QSystemTrayIcon(icon, k.app)
        tray.setToolTip(TITLE)
        tray.messageClicked.connect(lambda: _clicked(k))
        tray.activated.connect(lambda _reason: bring(k))
        k.app.aboutToQuit.connect(lambda: hide_tray(k))        # 关掉工作台时收起，不在右下角留个空图标
        st["tray"] = tray
    if not tray.isVisible():
        tray.show()
    return tray


def hide_tray(k):
    tray = _state(k).get("tray")
    if tray is not None:
        try:
            tray.hide()
        except RuntimeError:
            pass


def _clicked(k):
    """点了通知：打开那个 AI 的会话（试发的那条、AI 已经删掉了的：只把工作台叫到前面）。"""
    aid = _state(k).get("last_system")
    if aid and model.find_agent(k, aid) is not None:
        open_result(k, aid)
    else:
        bring(k)


def system_notify(k, title, body, agent_id=None, warn=False) -> bool:
    """在 Windows 右下角弹一条通知；发不出去（没有系统托盘）返回 False。"""
    _state(k)["last_system"] = agent_id
    hook = k.runtime.get("system_notify")
    if callable(hook):
        hook(title, body, agent_id)
        return True
    tray = _tray(k)
    if tray is None:
        return False
    if warn:
        tray.showMessage(title, body, QtWidgets.QSystemTrayIcon.MessageIcon.Warning, SYSTEM_MS)
    else:
        icon = tray.icon()
        tray.showMessage(title, body, icon if not icon.isNull() else QtGui.QIcon(), SYSTEM_MS)
    return True


def system_test(k) -> bool:
    """「设置 → 程序」里的「发一条试试」。"""
    return system_notify(k, "Workpanel 工作台 · 通知试一下",
                         "以后 AI 做完事、你又不在工作台时，就会这样提醒你。点通知会打开那个 AI 的会话。")


# ───────────────────────── 提示卡 ─────────────────────────

class NoticeCard(QtWidgets.QFrame):
    def __init__(self, k, win, agent_id):
        super().__init__(win)
        self.k = k
        self.agent_id = agent_id
        self.setObjectName("NoticeCard")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"#NoticeCard {{ background:white; border:1px solid {theme.LINE}; border-left:4px solid {theme.ACCENT};"
                           " border-radius:8px; }"
                           "#NoticeCard QLabel { background:transparent; border:none; }"
                           f"#NoticeClose {{ border:none; background:transparent; color:{theme.SUB}; padding:0 4px; }}"
                           f"#NoticeClose:hover {{ color:{theme.DANGER}; }}")
        info = unseen(k).get(agent_id) or {}
        how = info.get("How") or "done"
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 8, 8)
        lay.setSpacing(10)
        col = QtWidgets.QVBoxLayout()
        col.setSpacing(2)
        head = QtWidgets.QLabel(f"{_mark(how)}「{_name(k, agent_id)}」{VERB.get(how, VERB['done'])}")
        head.setObjectName("NoticeHead")
        head.setStyleSheet("font-weight:600;" + (f"color:{theme.DANGER};" if how != "done" else ""))
        col.addWidget(head)
        if info.get("Text"):
            body = QtWidgets.QLabel(info["Text"])
            body.setObjectName("NoticeText")
            body.setStyleSheet(f"color:{theme.SUB}; font-size:9pt;")
            body.setMaximumWidth(360)
            col.addWidget(body)
        others = len(unseen(k)) - (1 if agent_id in unseen(k) else 0)
        if others > 0:
            more = QtWidgets.QLabel(f"另外还有 {others} 个 AI 有新结果：点左边栏的「🔔」看")
            more.setObjectName("NoticeMore")
            more.setStyleSheet(f"color:{theme.SUB}; font-size:8pt;")
            col.addWidget(more)
        lay.addLayout(col, 1)
        go = QtWidgets.QPushButton("查看")
        go.setObjectName("NoticeOpen")
        theme.flag(go, "primary")
        go.setToolTip("打开它的会话")
        go.clicked.connect(self._open)
        lay.addWidget(go, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)
        close = QtWidgets.QPushButton("×")
        close.setObjectName("NoticeClose")
        close.setToolTip("收起（它还会留在左边栏的「🔔」里，看过它的会话才去掉）")
        close.clicked.connect(self.close_card)
        lay.addWidget(close, 0, QtCore.Qt.AlignmentFlag.AlignTop)
        self.timer = QtCore.QTimer(self, singleShot=True, interval=CARD_MS, timeout=self._expire)
        self.adjustSize()
        self.move(max(0, win.width() - self.width() - 20), 52)
        self.show()
        self.raise_()
        self.timer.start()

    def _expire(self):
        if not _active(self.k) or self.underMouse():
            self.timer.start()          # 你不在工作台、或者鼠标正放在上面：先不收
            return
        self.close_card()

    def _open(self):
        aid = self.agent_id
        self.close_card()
        open_result(self.k, aid)

    def close_card(self):
        self.timer.stop()
        self.hide()
        self.deleteLater()


def show_card(k, agent_id):
    st = _state(k)
    old = st.get("card")
    if old is not None:
        try:
            old.close_card()
        except (RuntimeError, AttributeError):
            pass
    win = getattr(k, "window", None)
    st["card"] = NoticeCard(k, win, agent_id) if win is not None else None
    return st["card"]


# ───────────────────────── 左边栏的「🔔 N 个新结果」 ─────────────────────────

def bell(k, owner):
    """左边栏的按钮：有新结果时才显示，点开逐个列出（谁、几点、最后说了什么），点哪个打开哪个。"""
    # 一开始就挂在 owner 上：下面 refresh() 会立刻 setVisible，没有父部件的话它会单独成一个小窗口闪一下
    btn = QtWidgets.QPushButton(owner if isinstance(owner, QtWidgets.QWidget) else None)
    btn.setObjectName("UnseenBell")
    btn.setToolTip("这些 AI 做完了事、你还没看它们的会话。点开选一个，直接打开它的会话。")
    btn.setStyleSheet(f"#UnseenBell {{ background:{theme.ACCENT}; color:white; border-radius:8px; padding:7px 12px; text-align:left; }}"
                      "#UnseenBell:hover { background:#5580F5; }")

    def refresh():
        n = len(unseen(k))
        btn.setText(f"🔔  {n} 个新结果")
        btn.setVisible(n > 0)

    def menu():
        m = QtWidgets.QMenu(btn)
        m.setObjectName("UnseenMenu")
        for aid, info in reversed(list(unseen(k).items())):         # 最新的在最上面
            how = info.get("How") or "done"
            label = f"{_mark(how)}{_name(k, aid)} {VERB.get(how, VERB['done'])} · {info.get('Time') or ''}"
            if info.get("Text"):
                label += f" — {info['Text'][:30]}"
            act = m.addAction(label, lambda aid=aid: open_result(k, aid))
            act.setObjectName("UnseenItem")
            act.setData(aid)
        m.addSeparator()
        m.addAction("全部标成看过了", lambda: seen_all(k)).setObjectName("UnseenClearAll")
        label = dict(SYSTEM_MODES).get(system_mode(k), "")
        m.addAction(f"Windows 通知：{label}（点这里改）", lambda: k.bus.emit("open-settings", "program")).setObjectName("UnseenNotifySettings")
        m.popup(btn.mapToGlobal(QtCore.QPoint(0, btn.height())))
        btn.menu_shown = m

    btn.clicked.connect(menu)
    k.bus.on("unseen-changed", refresh, owner)
    refresh()
    return btn
