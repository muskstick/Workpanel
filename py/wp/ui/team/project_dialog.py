"""
新建一个项目（独立的 AI 团队）：名称、放在哪里、项目文件夹、谁当总管（和 C# 版 Views/ProjectDialog 一样）。
建好后 result 是这个项目（不加左边栏的栏目）。

run(k, owner, parent_id, name, lead) 弹出来等用户点完，返回建好的项目或 None。
测试时不弹框：k.runtime["test_dialog"] = 函数(对话框)，在里面填好、调用 dlg.ok()；run 直接返回 dlg.result。
"""
import os

from PySide6 import QtCore, QtWidgets

from wp.agents import org, projects
from wp.ui import dialogs, theme
from wp.ui.team import access, ui


def unique(stem, taken):
    """stem 本身，或者 stem 加上编号，总长不超过 40 个字、还没被占用的第一个名字。"""
    stem = stem[:40]
    if not taken(stem):
        return stem
    for i in range(2, 1000):
        suffix = f" {i}"
        name = (stem[:40 - len(suffix)] if len(stem) + len(suffix) > 40 else stem) + suffix
        if not taken(name):
            return name
    return stem         # 找不到也不卡住：真重名的话，点“创建”时会说清楚


def safe_combine(folder, name):
    bad = set('<>:"/\\|?*') | {chr(i) for i in range(32)}
    clean = "".join("_" if c in bad else c for c in name).strip().rstrip(".")
    try:
        return folder if not clean else os.path.join(folder, clean)
    except Exception:
        return folder


class ProjectDialog(QtWidgets.QDialog):
    def __init__(self, k, owner=None, parent_id="", name="", lead=None):
        super().__init__(owner if owner is not None else k.window)
        self.k = k
        self.result = None
        self.suggested_folder = ""
        self.suggested_lead = ""
        self.setObjectName("ProjectDialog")
        self.setWindowTitle("新建项目")
        self.setModal(True)
        self.resize(470, 10)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(22, 16, 22, 20)
        lay.addWidget(ui.note("每个项目是一个独立的 AI 团队：一位总管带着成员干活，在「AI 团队」的项目表里点它就能看它的团队。项目里还能再放小项目。"))

        lay.addWidget(ui.label("项目名称", kind="field"))
        self.name_box = QtWidgets.QLineEdit()
        self.name_box.setObjectName("ProjName")
        self.name_box.setMaxLength(40)
        lay.addWidget(self.name_box)

        lay.addWidget(ui.label("放在哪里", kind="field"))
        self.parent_box = ui.combo("ProjParent")
        lay.addWidget(self.parent_box)

        lay.addWidget(ui.label("项目文件夹", kind="field"))
        row = QtWidgets.QHBoxLayout()
        self.folder_box = QtWidgets.QLineEdit()
        self.folder_box.setObjectName("ProjFolder")
        pick = QtWidgets.QPushButton("选择…")
        pick.setObjectName("ProjFolderPick")
        row.addWidget(self.folder_box, 1)
        row.addWidget(pick)
        lay.addLayout(row)
        lay.addWidget(ui.note("在这个项目里新建主体时，工作目录默认填这个文件夹（还能改）。不会因此多给任何权限：能不能看文件、改文件，照旧由你逐个打开。可以留空。"))

        lay.addWidget(ui.label("谁当总管", kind="field"))
        self.lead_box = ui.combo("ProjLead")
        lay.addWidget(self.lead_box)
        self.lead_name_box = QtWidgets.QLineEdit()
        self.lead_name_box.setObjectName("ProjLeadName")
        self.lead_name_box.setMaxLength(40)
        self.lead_name_box.setToolTip("新总管的名字（不能和别的主体重名）")
        lay.addWidget(self.lead_name_box)
        holder, self.bring_box = ui.check("它的下级一起带进项目", "ProjBringSubs")
        self.bring_box.setChecked(True)
        self.bring_holder = holder
        lay.addWidget(holder)
        self.lead_note = ui.note()
        lay.addWidget(self.lead_note)

        self.problem = ui.label("", "ProjProblem", kind="danger")
        self.problem.hide()
        lay.addWidget(self.problem)

        buttons = QtWidgets.QHBoxLayout()
        buttons.addStretch(1)
        cancel = QtWidgets.QPushButton("取消")
        cancel.setObjectName("ProjCancel")
        self.ok_btn = QtWidgets.QPushButton("创建")
        self.ok_btn.setObjectName("ProjOk")
        self.ok_btn.setDefault(True)
        theme.flag(self.ok_btn, "primary")
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok_btn)
        lay.addLayout(buttons)

        places = [("", "最外层（不放进别的项目）")] + [(p["Id"], "放进「" + projects.path_name(k, p) + "」") for p in projects.tree_order(k)]
        ui.fill(self.parent_box, places, parent_id or "")
        self._parent_changed()
        self.name_box.setText(name.strip() if (name or "").strip() else
                              unique("新项目", lambda n: any(p.get("Name") == n for p in projects.all_projects(k))))
        self._suggest()
        if lead is not None:
            for i in range(self.lead_box.count()):
                if self.lead_box.itemData(i) == lead.get("Id"):
                    self.lead_box.setCurrentIndex(i)
                    break
        self._refresh_lead()

        self.name_box.textChanged.connect(lambda _t: (self._suggest(), self.problem.hide()))
        self.folder_box.textChanged.connect(lambda _t: self.problem.hide())
        self.parent_box.currentIndexChanged.connect(lambda _i: self._parent_changed())
        self.lead_box.currentIndexChanged.connect(lambda _i: self._refresh_lead())
        pick.clicked.connect(self._pick)
        cancel.clicked.connect(self.reject)
        self.ok_btn.clicked.connect(self.ok)
        QtCore.QTimer.singleShot(0, lambda: (self.name_box.setFocus(), self.name_box.selectAll()))

    # ───────────────────────── 跟着变的部分 ─────────────────────────

    def parent_id(self):
        return ui.current_id(self.parent_box) or ""

    def outer(self):
        """新项目的总管要向谁汇报：大项目的总管；放在最外层就直接对你负责（None）。"""
        p = projects.find(self.k, self.parent_id())
        return projects.lead(self.k, p) if p is not None else projects.director(self.k)

    def chosen_lead(self):
        return org.find(self.k, ui.current_id(self.lead_box) or "")

    def _parent_changed(self):
        # 总管的候选跟着“放在哪里”变：要和项目在同一层
        keep = ui.current_id(self.lead_box) or ""
        leads = [("", "新建一位总管")] + [(a["Id"], a.get("Name") or "") for a in projects.lead_candidates(self.k, self.parent_id())]
        ui.fill(self.lead_box, leads, keep)
        self._suggest()

    def _suggest(self):
        """用户没自己改过的话，文件夹和新总管的名字跟着项目名变；小项目的文件夹默认放在大项目的文件夹里面。"""
        name = self.name_box.text().strip()
        parent = projects.find(self.k, self.parent_id())
        base = (parent.get("Folder") or "") if parent is not None else ""
        folder = safe_combine(base, name) if base and name else ""
        if self.folder_box.text() == self.suggested_folder:
            self.folder_box.setText(folder)
        self.suggested_folder = folder
        stem = name or "项目"
        lead = unique(stem[:36] + "总管", lambda n: org.by_name(self.k, n) is not None)
        if self.lead_name_box.text() == self.suggested_lead:
            self.lead_name_box.setText(lead)
        self.suggested_lead = lead
        self._refresh_lead()

    def _refresh_lead(self):
        existing = self.chosen_lead()
        self.lead_name_box.setVisible(existing is None)
        pid = self.parent_id()
        subs = 0 if existing is None else sum(1 for d in org.descendants(self.k, existing) if (d.get("ProjectId") or "") == pid)
        self.bring_holder.setVisible(subs > 0)
        self.bring_box.text_label.setText(f"它下面的 {subs} 个主体一起带进项目（不勾的话，它们留在原地，交给它原来的上级管）")
        outer = self.outer()
        if existing is None:
            text = "新总管一开始没有任何权限，只能对话；要让它看文件、改文件、用服务器，到「AI 团队」里给它打开。"
        else:
            text = f"「{existing.get('Name')}」挪进项目当总管，它的权限不变。"
            if outer is not None:
                text += (f"它改向「{outer.get('Name')}」汇报：「{outer.get('Name')}」可以把任务派给它、看它" +
                         ("和带进来的下级" if subs > 0 else "") + "的会话。")
            else:
                text += "它直接对你负责。"
        self.lead_note.setText(text)
        self.problem.hide()

    def _pick(self):
        now = self.folder_box.text().strip()
        got = dialogs.pick_folder(self.k, "选择项目文件夹", now if now and os.path.isdir(now) else "")
        if got:
            self.folder_box.setText(got)

    def show_problem(self, text):
        self.problem.setText(text)
        self.problem.show()

    # ───────────────────────── 创建 ─────────────────────────

    def ok(self):
        k = self.k
        folder = self.folder_box.text().strip()
        if folder:
            try:
                folder = os.path.abspath(folder)
            except Exception:
                self.show_problem("项目文件夹的路径不对。")
                return False
            # 工作台自己的程序和数据文件夹：AI 一律碰不到，当项目文件夹没有意义
            if access.fence_of(k, folder):
                self.show_problem("这个文件夹在工作台自己的程序或数据文件夹里，AI 一律不能碰，请换一个。")
                return False
            if not os.path.isdir(folder):
                if not dialogs.confirm(k, "新建项目", f"文件夹「{folder}」还不存在，要现在建一个吗？"):
                    return False
                try:
                    os.makedirs(folder, exist_ok=True)
                except OSError as e:
                    self.show_problem("没能建这个文件夹：" + str(e))
                    return False

        lead = self.chosen_lead()
        outer = self.outer()
        # 已有的主体当总管：它（和带进来的下级）换了上级，新上级能派活、能看会话。先说清楚
        if lead is not None and outer is not None:
            brings = sum(1 for d in org.descendants(k, lead) if (d.get("ProjectId") or "") == self.parent_id()) \
                if self.bring_box.isChecked() else 0
            text = (f"「{lead.get('Name')}」挪进项目「{self.name_box.text().strip()}」当总管后，改向「{outer.get('Name')}」汇报："
                    f"「{outer.get('Name')}」可以把任务派给它、看它{f'和带进来的 {brings} 个下级' if brings > 0 else ''}的会话。\n\n权限都不变。确定吗？")
            if not dialogs.confirm(k, "新建项目", text):
                return False
        request = projects.new_request(self.name_box.text(), folder, self.parent_id(), lead,
                                       self.lead_name_box.text(), self.bring_box.isChecked())
        try:
            self.result = projects.create(k, request)
        except ValueError as e:
            if not getattr(e, "refused", False):
                raise
            self.show_problem(str(e))
            return False
        self.accept()
        return True


def run(k, owner=None, parent_id="", name="", lead=None):
    """弹出「新建项目」，等用户点完。返回建好的项目，取消或没建成返回 None。"""
    dlg = ProjectDialog(k, owner, parent_id, name, lead)
    try:
        hook = k.runtime.get("test_dialog")
        if hook is not None:
            hook(dlg)
            return dlg.result
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            return dlg.result
        return None
    finally:
        dlg.deleteLater()
