"""
同一个栏目里「AI 项目表」「AI 团队层级」「AI 明细」三个方框共用的东西（和 C# 版 Views/OrgFocus.cs 一样）：
现在显示哪个团队（Scope）、选中的是哪个主体（在层级里点一下，明细里就显示它）、上一步改动（层级下面的「撤销」）。每个栏目一份。
改上下级、删除主体这些几个方框都会用到的操作也放在这里，说明文字一致。

状态是普通 dict，放在 k.runtime["team_focus"][栏目编号]（改了代码重新载入也留着，不存盘：重开工作台从第一个项目看起）。
Focus 只是包着这份状态的一层，随用随建。

变了就发事件（只在 AI 团队这几个方框之间用）：
- "team-show"   (栏目编号, 项目编号)      换了显示的团队
- "team-select" (栏目编号, 主体编号或 "")  换了选中的主体
- "team-undo"   (栏目编号)                「撤销」那一步变了
- "team-rename" (栏目编号, 主体编号)       刚新建了主体：「AI 明细」把光标放进名称框
- "team-rules"  ()                        所有团队共用的规则变了（上级能看几层下级）
有主体被删掉、项目的结构变了（org.structure_changed 让 k.runtime["team_rev"] 加一）：所有栏目的「撤销」一起作废。
"""
from wp.agents import org, projects
from wp.core import model, store


def _states(k):
    return k.runtime.setdefault("team_focus", {})


def state(k, section_id) -> dict:
    st = _states(k).setdefault(section_id or "", {})
    for key, default in (("Scope", ""), ("Upper", ""), ("Selected", ""), ("Undo", None), ("UndoRev", -1), ("Tip", "")):
        st.setdefault(key, default)
    return st


def rev(k) -> int:
    return k.runtime.get("team_rev", 0)


def get(k, section):
    return Focus(k, section)


class Focus:
    def __init__(self, k, section):
        self.k = k
        self.section = section
        self.sid = (section or {}).get("Id") or ""
        self.st = state(k, self.sid)

    def _emit(self, topic, *args):
        self.k.bus.emit(topic, self.sid, *args)

    # ───────────────────────── 显示哪个团队 ─────────────────────────

    @property
    def scope(self) -> str:
        """
        这几个方框现在显示哪个团队：某个项目的编号，或者 ""（没放进项目的主体）。显示的项目被删掉了就退到它原来所在的那一层
        （那一层也没了就是 ""）。
        """
        s = self.st["Scope"]
        if s:
            p = projects.find(self.k, s)
            if p is not None:
                self.st["Upper"] = p.get("ParentProjectId") or ""
            else:
                up = self.st["Upper"]
                s = up if projects.find(self.k, up) is not None else ""
                self.st["Scope"] = s
                self.st["Upper"] = (projects.find(self.k, s) or {}).get("ParentProjectId") or ""
                self.forget(quiet=True)
        return s

    @property
    def project(self):
        return projects.find(self.k, self.scope)

    def show_team(self, project_id):
        """项目表、“当前团队”、双击代表小项目的方框都走这里：同一个栏目里的几个方框一起换成那个团队。"""
        pid = project_id or ""
        if pid and projects.find(self.k, pid) is None:
            pid = ""
        if self.scope == pid:
            return
        self.st["Scope"] = pid
        self.st["Upper"] = (projects.find(self.k, pid) or {}).get("ParentProjectId") or ""
        self.st["Tip"] = ""
        self.forget(quiet=True)         # 上一步撤销是在原来那个团队里做的
        self.check(quiet=True)          # 选中的主体不在这个团队里了就不再选中
        self._emit("team-show", pid)

    def scene(self):
        return org.Scene(self.k, self.scope)

    # ───────────────────────── 选中的主体 ─────────────────────────

    @property
    def selected(self):
        sid = self.st["Selected"]
        return org.find(self.k, sid) if sid else None

    def select(self, a, quiet=False):
        new = (a or {}).get("Id") or ""
        if self.st["Selected"] == new:
            return
        self.st["Selected"] = new
        if not quiet:
            self._emit("team-select", new)

    def check(self, quiet=False):
        """选中的主体被删掉了，或者挪出了这个团队：不再选中它。"""
        if not self.st["Selected"]:
            return
        a = self.selected
        if a is None or not self.scene().has(a):
            self.select(None, quiet=quiet)

    @property
    def has_detail(self) -> bool:
        """栏目里有没有「AI 明细」方框（没有的话，在层级里选中主体也看不到它的设置）。"""
        return any(model.kind_of(w) == "OrgDetail" for w in (self.section or {}).get("Widgets") or [])

    def request_rename(self, a):
        """新建了主体：让「AI 明细」把光标放进名称框，方便马上改名。"""
        self._emit("team-rename", (a or {}).get("Id") or "")

    @property
    def tip(self) -> str:
        return self.st.get("Tip") or ""

    @tip.setter
    def tip(self, text):
        self.st["Tip"] = text or ""

    # ───────────────────────── 撤销（只记上一步） ─────────────────────────
    #
    # 上一步改动，只记这一步自己改了什么：
    # 改上下级只记那几个主体原来的上级，撤销时不动任何方框的位置（{"What", "Links": [[谁, 原来的上级, 改成了谁], ...]}）；
    # 自动排列记下排之前和排之后的位置，撤销时只把还停在排好位置上的方框挪回去（{"What", "Before", "After"}）。

    @property
    def undo(self):
        if self.st["Undo"] is not None and self.st["UndoRev"] != rev(self.k):
            self.st["Undo"] = None      # 之后有主体被删掉、项目的结构变了：作废
        return self.st["Undo"]

    def remember(self, step):
        self.st["Undo"] = step
        self.st["UndoRev"] = rev(self.k)
        self._emit("team-undo")

    def forget(self, quiet=False):
        if self.st["Undo"] is None:
            return
        self.st["Undo"] = None
        if not quiet:
            self._emit("team-undo")

    def remember_parent(self, sub, new_boss, what):
        self.remember({"What": what, "Links": [[sub["Id"], sub.get("ParentId") or "", (new_boss or {}).get("Id") or ""]]})

    def positions(self):
        return self.scene().positions()

    def undo_last(self) -> str:
        """撤销上一步，返回给用户看的一句话。"""
        step = self.undo
        if step is None:
            return ""
        self.forget()
        text = self._undo_links(step) if step.get("Links") is not None else self._undo_arrange(step)
        store.save(self.k)
        self.k.bus.emit("agents-changed")
        return text

    def _undo_links(self, step):
        links = step["Links"]
        if len(links) == 1:
            return self._undo_link(step, links[0])[0]
        failed = []
        for link in links:
            text, ok = self._undo_link(step, link)
            if not ok:
                failed.append(text)
        what = step.get("What")
        if not failed:
            return f"已撤销：{what}。"
        if len(failed) == len(links):
            return " ".join(failed)
        return f"已撤销：{what}，但有 {len(failed)} 个没改回去：" + " ".join(failed)

    def _undo_link(self, step, link):
        k, what = self.k, step.get("What")
        sub_id, old_parent, new_parent = link
        sub = org.find(k, sub_id)
        old_boss = org.find(k, old_parent)
        if sub is None:
            return f"没有撤销「{what}」：那个主体已经删掉了。", False
        now = sub.get("ParentId") or ""
        if now == old_parent:
            return f"不用撤销「{what}」：「{sub.get('Name')}」的上级已经是原来的样子。", True
        # 之后又在别处（比如另一个栏目的团队图）改过它的上级：不拿旧的一步盖掉新的改动
        if now != new_parent:
            return f"没有撤销「{what}」：「{sub.get('Name')}」的上级之后又改过了。可以在「AI 明细」的「上级」里重新选。", False
        if old_parent and old_boss is None:
            return f"没有撤销「{what}」：原来的上级已经删掉了。可以在「AI 明细」的「上级」里重新选。", False
        if old_boss is not None and (old_boss is sub or org.contains(org.descendants(k, sub), old_boss)):
            return (f"没有撤销「{what}」：「{old_boss.get('Name')}」现在在「{sub.get('Name')}」下面，改回去会连成一个圈。"
                    "可以在「AI 明细」的「上级」里重新选。"), False
        if old_boss is not None:
            why = projects.link_problem(k, old_boss, sub)
            if why:
                return f"没有撤销「{what}」：{why}。", False
        org.set_parent(k, sub, old_boss)
        store.audit(k, sub, "用户撤销了刚才的修改，" + ("它现在没有上级" if old_boss is None else f"上级改回「{old_boss.get('Name')}」"), "已生效")
        return f"已撤销：{what}。", True

    def _undo_arrange(self, step):
        before, after = step.get("Before") or {}, step.get("After") or {}
        restored, kept = set(), 0
        sc = self.scene()
        for a in sc.items():                                # 主体的方框和项目方框
            aid = a.get("Id") or ""
            if aid not in before or aid not in after:
                continue                                    # 之后才新建的
            was, put = before[aid], after[aid]
            if sc.x(a) != put[0] or sc.y(a) != put[1]:
                kept += 1                                   # 排好之后你又拖过它：留在你拖到的地方
                continue
            sc.move(a, was[0], was[1])
            restored.add(id(a))
        # 挪回去的方框彼此不会压在一起（排之前就是这样摆的）；别的方框（新建的、你拖过的）要是被压住了，挪到旁边空地
        shifted = []
        for a in [a for a in sc.items() if id(a) not in restored]:
            if not org.is_free(sc, sc.x(a), sc.y(a), a):
                x, y = org.free_spot(sc, sc.x(a), sc.y(a), a)
                sc.move(a, x, y)
                shifted.append(a.get("Name") or "")
        return (f"已撤销：{step.get('What')}。" +
                (f"排好之后你又拖过的 {kept} 个方框留在原地。" if kept else "") +
                (f"「{'」「'.join(shifted[:3])}」{'等' if len(shifted) > 3 else ''}挪到了旁边的空位，免得压在一起。" if shifted else ""))

    # ───────────────────────── 改上下级 ─────────────────────────

    def change_parent(self, sub, boss) -> str:
        """让 boss 当 sub 的上级（boss 为 None = 断开）。改之前记下来，可以撤销。返回给用户看的一句话。"""
        k = self.k
        if boss is not None:
            problem = projects.link_problem(k, boss, sub)
            if problem:
                return "没有改：" + problem + "。"
        else:
            led = projects.inside_led(k, sub)
            if led is not None:
                return f"没有改：「{sub.get('Name')}」是项目「{led.get('Name')}」的总管，它的上级跟着项目走（在「AI 项目表」里改项目放在哪里）。"
        old = org.parent(k, sub)
        moved = len(org.descendants(k, sub))
        self.remember_parent(sub, boss, f"断开「{sub.get('Name')}」的上级" if boss is None else f"让「{boss.get('Name')}」当「{sub.get('Name')}」的上级")
        org.set_parent(k, sub, boss)
        store.audit(k, sub, "用户取消了它的上级" if boss is None else f"用户把它的上级设为「{boss.get('Name')}」", "已生效")
        store.save(k)
        k.bus.emit("agents-changed")
        return (("「" + (sub.get("Name") or "") + "」现在没有上级，直接对你负责。") if boss is None else f"已让「{boss.get('Name')}」当「{sub.get('Name')}」的上级。") + \
            (f"原来的上级「{old.get('Name')}」不再管它。" if old is not None and old is not boss else "") + \
            (f"它下面的 {moved} 个主体跟着一起挪过去了。" if moved > 0 else "") + "改错了可以点「撤销」。"

    def break_link(self, child, boss):
        """双击连线：断开 child 和它的上级 boss。可以撤销。"""
        k = self.k
        self.remember_parent(child, None, f"断开「{boss.get('Name')}」和「{child.get('Name')}」")
        child["ParentId"] = ""
        store.audit(k, child, "用户断开了它和上级的关系", "已生效")
        store.save(k)
        k.bus.emit("agents-changed")
        return f"已断开：「{child.get('Name')}」现在没有上级，直接对你负责。改错了可以点「撤销」。"

    def reparent(self, subs, boss, what) -> str:
        """
        几个主体一起改归 boss 管（None = 都没有上级，直接对你负责）。连不了的（会连成圈、不在同一个项目、项目总管）跳过并说明。
        记成一步，可以一起撤销。返回给用户看的一句话。
        """
        k = self.k
        links, done, skipped, seen = [], [], [], set()
        boss_id = (boss or {}).get("Id") or ""
        for sub in subs:
            if id(sub) in seen:
                continue
            seen.add(id(sub))
            if (sub.get("ParentId") or "") == boss_id:
                continue
            if boss is not None:
                why = projects.link_problem(k, boss, sub)
            else:
                led = projects.inside_led(k, sub)
                why = f"它是项目「{led.get('Name')}」的总管，上级跟着项目走" if led is not None else None
            if why:
                skipped.append(f"「{sub.get('Name')}」（{why}）")
                continue
            old_id = sub.get("ParentId") or ""
            if not org.set_parent(k, sub, boss):
                skipped.append(f"「{sub.get('Name')}」（会连成一个圈）")
                continue
            links.append([sub["Id"], old_id, boss_id])
            done.append(sub.get("Name") or "")
            store.audit(k, sub, "用户取消了它的上级" if boss is None else f"用户把它的上级设为「{boss.get('Name')}」", "已生效")
        if links:
            self.remember({"What": what, "Links": links})
            store.save(k)
            k.bus.emit("agents-changed")
        head = "直接对你负责" if boss is None else f"归「{boss.get('Name')}」管"
        text = "没有改：" if not done else f"已把「{'」「'.join(done[:6])}」{f'等 {len(done)} 个' if len(done) > 6 else ''}改成{head}。"
        if skipped:
            text += ("" if not done else "这几个没改：") + "；".join(skipped[:4]) + ("……" if len(skipped) > 4 else "") + "。"
        if done:
            text += "改错了可以点「撤销」。"
        return text

    # ───────────────────────── 删除主体 ─────────────────────────

    def delete(self, a, with_subs) -> str:
        """
        删除一个主体（with_subs：连同它下面所有的主体）。先弹框问用户。
        只删它自己时，它的下级改由它的上级接管。
        返回给用户看的一句话（删了，或者为什么删不了）；用户点了取消返回 None。
        """
        from wp.ui import dialogs
        k = self.k
        if a is None or not org.exists(k, a):
            return None
        group = org.descendants(k, a) if with_subs else []
        for x in [a] + group:
            if model.is_busy(k, x.get("Id")):
                return f"「{x.get('Name')}」正在处理任务，等它做完再删除。"
        led = projects.led_by(k, a)
        if led is not None:
            return f"「{a.get('Name')}」是项目「{led.get('Name')}」的总管，不能直接删除：先在「AI 项目表」里给这个项目换一位总管，或者删除整个项目。"
        for x in group:
            led = projects.led_by(k, x)
            if led is not None:
                return f"「{a.get('Name')}」下面的「{x.get('Name')}」是项目「{led.get('Name')}」的总管，不能一起删：先在「AI 项目表」里处理那个项目。"

        kids = org.children(k, a)
        if with_subs and group:
            message = (f"确定删除主体「{a.get('Name')}」和它下面的 {len(group)} 个主体吗？\n\n"
                       f"会一起删除：{'、'.join(x.get('Name') or '' for x in group[:12])}{' 等' if len(group) > 12 else ''}。\n\n"
                       "它们的会话会一起删除，无法恢复。")
        else:
            message = f"确定删除主体「{a.get('Name')}」吗？它的会话会一起删除，无法恢复。"
            if kids:
                message += f"\n\n它的下级（{'、'.join(x.get('Name') or '' for x in kids)}）会改由它的上级接管。"
        title = "删除主体和它的下级" if with_subs and group else "删除主体"
        if not dialogs.confirm(k, title, message, danger=True):
            return None
        for x in [a] + group:
            if model.is_busy(k, x.get("Id")):
                return f"没有删：「{x.get('Name')}」刚开始处理任务，等它做完再删除。"

        was_director = projects.is_director(k, a)

        def depth(x):
            return len(org.ancestors(k, x))
        # 从最下面一层往上删：每删一个，它的下级都已经不在了，不会被临时挂到别人下面
        for x in sorted(group, key=depth, reverse=True):
            org.remove(k, x)
        org.remove(k, a)
        if was_director:
            model.cfg(k)["DirectorId"] = ""      # 最上层项目的总管跟着改由总监原来的上级（通常是你）管
        self.forget()
        sel = self.st["Selected"]
        if sel and (sel == a.get("Id") or any(sel == x.get("Id") for x in group)):
            self.select(None)
        store.audit(k, a, "用户删除了这个主体" + (f"和它下面的 {len(group)} 个主体" if group else ""), "已生效")
        store.save(k)
        k.bus.emit("agents-changed")
        if was_director:
            k.bus.emit("projects-changed")
        return f"已删除「{a.get('Name')}」和它下面的 {len(group)} 个主体。" if with_subs and group else f"已删除「{a.get('Name')}」。"


# ───────────────────────── 项目结构：改之前问用户的话（几个方框共用） ─────────────────────────

def move_question(k, a, target_scope, with_subs) -> str:
    """把 a 挪到 target_scope 这个项目（"" = 项目外面）之前问的话。with_subs：它下面的人一起挪。"""
    target = projects.find(k, target_scope)
    boss = projects.lead(k, target) if target is not None else None
    count = len(org.descendants(k, a))
    kids = org.children(k, a)
    old_boss = org.parent(k, a)
    where = "项目外面（不属于任何项目）" if target is None else f"项目「{target.get('Name')}」"
    text = f"确定把「{a.get('Name')}」{f'和它下面的 {count} 个主体' if with_subs and count > 0 else ''}挪到{where}吗？\n\n"
    if not with_subs and kids:
        text += (f"只挪它自己：它的直接下级（{'、'.join(x.get('Name') or '' for x in kids)}）留在原地，"
                 f"改归{'你直接管' if old_boss is None else '「' + (old_boss.get('Name') or '') + '」管'}。\n\n")
    text += (f"挪过去以后它的上级是总管「{boss.get('Name')}」：总管可以把任务派给它、看它的会话。" if boss is not None
             else "挪过去以后它没有上级，直接对你负责。")
    return text + "\n\n它的权限、工作目录和会话都不变。"


def move_project_question(k, p, new_parent_id) -> str:
    """把项目 p（连同它的团队和小项目）放进 new_parent_id（"" = 最外层）之前问的话。"""
    target = projects.find(k, new_parent_id)
    new_boss = projects.director(k) if target is None else projects.lead(k, target)
    lead = projects.lead(k, p)
    text = f"确定把项目「{p.get('Name')}」（连同它的团队和小项目）挪到{'最外层' if target is None else '「' + (target.get('Name') or '') + '」里面'}吗？\n\n"
    if lead is not None:
        if new_boss is not None:
            text += (f"挪过去以后，总管「{lead.get('Name')}」向「{new_boss.get('Name')}」汇报："
                     f"「{new_boss.get('Name')}」可以把任务派给它、看它（和它下面的人）的会话。")
        else:
            text += f"挪过去以后，总管「{lead.get('Name')}」直接对你负责。"
    return text + "\n\n权限都不变。"


def lead_question(k, p, nxt) -> str:
    """让 nxt 当项目 p 的总管之前问的话。"""
    old = projects.lead(k, p)
    outer = projects.outer_boss(k, p)
    return (f"确定让「{nxt.get('Name')}」当项目「{p.get('Name')}」的总管吗？\n\n" +
            (f"「{old.get('Name')}」留在项目里，改归「{nxt.get('Name')}」管；" if old is not None else "") +
            f"「{nxt.get('Name')}」向{'「' + (outer.get('Name') or '') + '」' if outer is not None else '你'}汇报，小项目的总管改向它汇报。权限都不变。")


def take_over_question(k, a, p) -> str:
    """让 a 接管项目 p（当 p 的总管，自己留在原来那一层，两张画布上都有它）之前问的话。"""
    name = a.get("Name") or ""
    old = projects.lead(k, p)
    text = (f"确定让「{name}」接管项目「{p.get('Name')}」、当它的总管吗？\n\n"
            f"「{name}」自己留在原来的位置（上级不变），项目的方框挂到它下面；打开这个项目，最上面也是它，项目里的成员归它管。\n")
    if old is not None and projects.outside_lead(k, p) is not None:
        text += f"原来的总管「{old.get('Name')}」不再管这个项目，直接归它管的成员改归「{name}」。\n"
    elif old is not None:
        text += f"原来的总管「{old.get('Name')}」变成项目里的普通成员，归「{name}」管（之后不想要它可以删掉）。\n"
    return text + "\n权限、工作目录和会话都不变。"


def director_question(k, d) -> str:
    """选 d 当总监（None = 不要总监）之前问的话。"""
    if d is None:
        return "确定不要总监吗？最上层项目的总管会改成直接对你负责。"
    tops = [x for x in (projects.lead(k, p) for p in projects.children(k, None)) if x is not None]
    if tops:
        middle = (f"最上层项目的总管（{'、'.join(x.get('Name') or '' for x in tops)}）都会向它汇报：它可以把任务派给这些总管，" +
                  ("也能看各个项目里每个主体的会话。" if model.cfg(k).get("ViewAllDescendants", True) else "也能看这些总管的会话。") + "\n\n")
    else:
        middle = "以后建的最上层项目，总管都向它汇报。\n\n"
    return f"确定让「{d.get('Name')}」当总监吗？\n\n" + middle + "它自己的权限不变。"


def ask_ok(k, title, question) -> bool:
    """问一句（默认按钮是“取消”），用户点了“确定”返回 True。"""
    from wp.ui import dialogs
    return dialogs.ask(k, title, question, ("确定", "取消"), default="取消") == "确定"
