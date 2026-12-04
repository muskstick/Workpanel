"""
「代码的配色和显示」（同 C# Views/CodeColorsDialog.xaml(.cs)）：选一套配色、逐类改颜色、调字号、行号、自动换行、语法检查。
右边是预览，改了马上看得到；点“确定”才保存（cfg["CodeEditor"]，store.save），再发 "code-settings-changed"，所有代码框一起变。

    code_colors.open_dialog(k, parent)      # 点了确定返回 True
"""
import copy

from PySide6 import QtCore, QtGui, QtWidgets

from wp.code import languages, theme
from wp.core import model, store
from wp.ui import code_view
from wp.ui import theme as ui_theme

SAMPLES = [
    ("python", "Python（故意留了一处错）", "import os\n\n\n@app.route(\"/hello\")\ndef hello(name: str = \"world\") -> str:\n    # 打个招呼\n    count = len(name) * 2 + 0x1F\n    if name is None or count > 10:\n        return f\"Hello, {name.title()}!\"\n    print(\"少了右括号\"\n"),
    ("shell", "Shell 脚本", "#!/bin/bash\n# 每天备份一次\nset -euo pipefail\nBACKUP_DIR=\"/var/backups/$(date +%F)\"\nfor db in app logs; do\n  if [ -n \"${db}\" ]; then\n    mysqldump \"$db\" > \"$BACKUP_DIR/$db.sql\"\n  fi\ndone\necho 'done' && exit 0\n"),
    ("json", "JSON", "{\n  \"name\": \"workpanel\",\n  \"version\": 2,\n  \"enabled\": true,\n  \"tags\": [\"server\", \"ops\"],\n  \"owner\": null\n}\n"),
    ("yaml", "YAML", "# docker-compose\nservices:\n  web:\n    image: nginx:1.27\n    ports:\n      - \"80:80\"\n    restart: always\n    healthcheck:\n      test: [\"CMD\", \"curl\", \"-f\", \"http://localhost\"]\n"),
    ("nginx", "Nginx 配置", "server {\n    listen 443 ssl;\n    server_name example.com;  # 域名\n    location /api/ {\n        proxy_pass http://127.0.0.1:8080;\n        proxy_set_header Host $host;\n    }\n}\n"),
    ("javascript", "JavaScript", "const express = require('express');\nconst app = express();\n\n// 返回当前时间\napp.get('/now', async (req, res) => {\n  const now = new Date();\n  res.json({ ok: true, now, pattern: /\\d+/g.source });\n});\n\napp.listen(3000);\n"),
    ("html", "HTML", "<!DOCTYPE html>\n<html lang=\"zh\">\n<head>\n  <title>首页</title>\n  <style>body { color: #333; }</style>\n</head>\n<body>\n  <p class=\"note\">你好 &amp; 欢迎</p>\n  <script>console.log(\"hi\");</script>\n</body>\n</html>\n"),
    ("sql", "SQL", "-- 最近 7 天的订单\nSELECT o.id, u.name, SUM(o.amount) AS total\nFROM orders o\nJOIN users u ON u.id = o.user_id\nWHERE o.created_at > NOW() - INTERVAL '7 days'\nGROUP BY o.id, u.name\nORDER BY total DESC\nLIMIT 10;\n"),
    ("log", "日志", "2026-11-30 10:15:02,118 INFO  [main] Server started on port 8080\n2026-11-30 10:15:09,502 WARN  [pool-1] Slow query took 2380 ms\n2026-11-30 10:16:44,007 ERROR [pool-3] Connection refused: 10.0.0.12:5432\nNov 30 10:17:01 web01 sshd[2231]: Failed password for root from 203.0.113.9 port 52144\n"),
    ("diff", "Diff", "--- a/app.conf\n+++ b/app.conf\n@@ -1,3 +1,3 @@\n port = 8080\n-debug = true\n+debug = false\n"),
]

NOTE = ("JSON、XML 是完整的语法检查。YAML 按 YAML 的规则扫一遍结构（缩进、冒号、引号、括号），大部分错能确定；"
        "Python、Shell、Nginx、SQL、PHP、C 一类、Go、Rust、JavaScript、TypeScript、CSS、Lua 只查括号、引号、缩进、配对的关键字这些最常见的错，"
        "所以写的是“可能有错”。只在这台电脑上查，不会在服务器上运行任何东西。")


class _ColorRow(QtWidgets.QWidget):
    """一类文字的颜色：色块（点了用取色框挑）、名字和例子、#RRGGBB 输入框。"""

    def __init__(self, dialog, item):
        super().__init__()
        self.dialog = dialog
        self.item = item
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 5)
        self.swatch = QtWidgets.QPushButton()
        self.swatch.setObjectName("CodeSwatch_" + item["key"])
        self.swatch.setAccessibleName(item["label"])
        self.swatch.setFixedSize(30, 22)
        self.swatch.setToolTip("挑一个颜色")
        self.swatch.clicked.connect(self._pick)
        lay.addWidget(self.swatch)
        names = QtWidgets.QVBoxLayout()
        names.setSpacing(0)
        label = QtWidgets.QLabel(item["label"])
        names.addWidget(label)
        if item["example"]:
            ex = QtWidgets.QLabel(item["example"])
            ui_theme.flag(ex, "sub")
            names.addWidget(ex)
        lay.addLayout(names, 1)
        self.hex = QtWidgets.QLineEdit()
        self.hex.setObjectName("CodeColor_" + item["key"])
        self.hex.setAccessibleName(item["label"])
        self.hex.setFixedWidth(90)
        self.hex.setFont(QtGui.QFont("Consolas", 10))
        self.hex.textEdited.connect(self._edited)
        self.hex.editingFinished.connect(self._finished)
        lay.addWidget(self.hex)

    def show_color(self, value):
        """只改显示，不当成用户改了颜色（换配色、恢复原样时用）。"""
        self.hex.setText(value or "")
        self._paint()

    def _paint(self):
        hex_ = theme.try_parse(self.hex.text())
        self.swatch.setStyleSheet(f"QPushButton {{ background:{hex_ or 'transparent'}; border:1px solid {ui_theme.LINE}; border-radius:4px; padding:0; }}")
        self.hex.setStyleSheet("" if hex_ else f"QLineEdit {{ border:1px solid {ui_theme.DANGER}; }}")

    def _edited(self, text):
        """输入框里的字：填对了马上生效；填错了框变红，先不生效。"""
        self._paint()
        hex_ = theme.try_parse(text)
        if hex_:
            self.dialog.set_color(self.item["key"], hex_)

    def _finished(self):
        # 填对了就整理成 #RRGGBB；填错了就恢复成现在生效的颜色
        hex_ = theme.try_parse(self.hex.text())
        self.show_color(hex_ or self.dialog.current()[self.item["key"]])

    def _pick(self):
        current = QtGui.QColor(theme.try_parse(self.hex.text()) or "#000000")
        color = QtWidgets.QColorDialog.getColor(current, self, "挑一个颜色")
        if color.isValid():
            hex_ = color.name().upper()
            self.show_color(hex_)
            self.dialog.set_color(self.item["key"], hex_)


class CodeColorsDialog(QtWidgets.QDialog):
    def __init__(self, k, parent=None):
        super().__init__(parent)
        self.k = k
        self.setObjectName("CodeColorsDialog")
        self.setWindowTitle("代码的配色和显示")
        self.resize(900, 640)
        self.setMinimumSize(720, 480)
        self.loading = True
        self.working = theme.settings_of(copy.deepcopy(model.cfg(k).get("CodeEditor")))

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(16)
        outer.addLayout(body, 1)

        # 左：设置
        card = QtWidgets.QFrame()
        card.setObjectName("Card")
        card.setFixedWidth(370)
        card_lay = QtWidgets.QVBoxLayout(card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        card_lay.addWidget(scroll)
        inner = QtWidgets.QWidget()
        scroll.setWidget(inner)
        left = QtWidgets.QVBoxLayout(inner)
        left.setContentsMargins(14, 12, 14, 12)

        row = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("配色")
        title.setStyleSheet("font-weight:600;")
        title.setFixedWidth(64)
        self.preset_box = QtWidgets.QComboBox()
        self.preset_box.setObjectName("CodePresetBox")
        self.preset_box.setAccessibleName("配色")
        self.preset_box.addItems(theme.PRESET_NAMES)
        row.addWidget(title)
        row.addWidget(self.preset_box, 1)
        left.addLayout(row)
        self.mine_note = QtWidgets.QLabel()
        self.mine_note.setObjectName("CodeMineNote")
        self.mine_note.setWordWrap(True)
        ui_theme.flag(self.mine_note, "sub")
        left.addWidget(self.mine_note)

        head = QtWidgets.QLabel("每一类文字的颜色")
        head.setStyleSheet("font-weight:600; margin-top:4px;")
        left.addWidget(head)
        tip = QtWidgets.QLabel("点色块用取色框挑，或者直接填 #RRGGBB。改了马上能在右边看到。")
        tip.setWordWrap(True)
        ui_theme.flag(tip, "sub")
        left.addWidget(tip)
        self.rows = []
        for item in theme.ITEMS:
            r = _ColorRow(self, item)
            self.rows.append(r)
            left.addWidget(r)

        head = QtWidgets.QLabel("显示")
        head.setStyleSheet("font-weight:600; margin-top:12px;")
        left.addWidget(head)
        row = QtWidgets.QHBoxLayout()
        label = QtWidgets.QLabel("字号")
        label.setFixedWidth(64)
        self.size_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.size_slider.setObjectName("CodeFontSize")
        self.size_slider.setAccessibleName("字号")
        self.size_slider.setRange(8, 40)
        self.size_slider.setPageStep(2)
        self.size_slider.setToolTip("在代码框里按住 Ctrl 滚动鼠标滚轮也能调")
        self.size_text = QtWidgets.QLabel()
        self.size_text.setFixedWidth(36)
        self.size_text.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(label)
        row.addWidget(self.size_slider, 1)
        row.addWidget(self.size_text)
        left.addLayout(row)
        self.line_numbers_box = self._check(left, "显示行号", "CodeLineNumbers")
        self.wrap_box = self._check(left, "长的行自动换行", "CodeWordWrap")
        self.current_line_box = self._check(left, "给光标所在的行加底色", "CodeCurrentLine")

        head = QtWidgets.QLabel("语法检查")
        head.setStyleSheet("font-weight:600; margin-top:12px;")
        left.addWidget(head)
        self.check_box = self._check(left, "边看边检查语法错误，在出错的地方画红线", "CodeCheckSyntax")
        self.ask_box = self._check(left, "保存到服务器之前，查出语法错误就先问我", "CodeAskOnSave")
        note = QtWidgets.QLabel(NOTE)
        note.setWordWrap(True)
        ui_theme.flag(note, "sub")
        left.addWidget(note)
        left.addStretch(1)
        body.addWidget(card)

        # 右：预览
        right = QtWidgets.QVBoxLayout()
        row = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("预览")
        title.setStyleSheet("font-weight:600;")
        self.sample_box = QtWidgets.QComboBox()
        self.sample_box.setObjectName("CodeSampleBox")
        self.sample_box.setAccessibleName("预览哪种代码")
        self.sample_box.setFixedWidth(220)
        self.sample_box.addItems([x[1] for x in SAMPLES])
        row.addWidget(title)
        row.addWidget(self.sample_box)
        row.addStretch(1)
        right.addLayout(row)
        frame = QtWidgets.QFrame()
        frame.setObjectName("Card")
        frame_lay = QtWidgets.QVBoxLayout(frame)
        frame_lay.setContentsMargins(1, 1, 1, 1)
        self.preview = code_view.CodeView(k, read_only=False, editor_id="CodePreview")
        frame_lay.addWidget(self.preview)
        right.addWidget(frame, 1)
        body.addLayout(right, 1)

        # 底下的按钮
        buttons = QtWidgets.QHBoxLayout()
        self.reset_btn = QtWidgets.QPushButton("恢复这一套的原样")
        self.reset_btn.setObjectName("CodeResetBtn")
        self.reset_btn.setToolTip("把自己改过的颜色都去掉，回到上面选的那一套原来的颜色")
        self.cancel_btn = QtWidgets.QPushButton("取消")
        self.cancel_btn.setObjectName("CodeCancelBtn")
        self.ok_btn = QtWidgets.QPushButton("确定")
        self.ok_btn.setObjectName("CodeOkBtn")
        self.ok_btn.setDefault(True)
        ui_theme.flag(self.ok_btn, "primary")
        buttons.addWidget(self.reset_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.ok_btn)
        outer.addLayout(buttons)

        # 填上现在的设置
        self.preset_box.setCurrentText(self.working["Theme"])
        self.size_slider.setValue(round(float(self.working["FontSize"])))
        self.size_text.setText(f"{round(float(self.working['FontSize']))}")
        self.line_numbers_box.setChecked(self.working["LineNumbers"])
        self.wrap_box.setChecked(self.working["WordWrap"])
        self.current_line_box.setChecked(self.working["HighlightLine"])
        self.check_box.setChecked(self.working["CheckSyntax"])
        self.ask_box.setChecked(self.working["AskBeforeSaveWithErrors"])
        self.ask_box.setEnabled(self.working["CheckSyntax"])
        self.fill()
        self.preview.set_preview_settings(self.working)
        # 在预览里按 Ctrl + 滚轮改了字号：滑块跟着变
        self.preview.fontSizeChanged.connect(lambda: self.size_slider.setValue(round(float(self.working["FontSize"]))))

        self.preset_box.currentTextChanged.connect(self._preset_changed)
        self.size_slider.valueChanged.connect(self._size_changed)
        for box in (self.line_numbers_box, self.wrap_box, self.current_line_box, self.check_box, self.ask_box):
            box.toggled.connect(self._option_changed)
        self.sample_box.currentIndexChanged.connect(self._sample_changed)
        self.reset_btn.clicked.connect(self._reset)
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn.clicked.connect(self.save)
        self.loading = False
        self._sample_changed(0)

    def _check(self, layout, text, name):
        box = QtWidgets.QCheckBox(text)
        box.setObjectName(name)
        layout.addWidget(box)
        return box

    # ───── 颜色 ─────

    def current(self):
        """现在生效的颜色（选的那一套 + 自己改过的）。"""
        return theme.resolve(self.working["Theme"], self.working["Colors"])

    def fill(self):
        """每一行显示现在的颜色。"""
        resolved = self.current()
        for r in self.rows:
            r.show_color(resolved[r.item["key"]])
        self.note()

    def note(self):
        count = len(self.working["Colors"])
        self.mine_note.setText(f"在「{self.working['Theme']}」的基础上，自己改了 {count} 种颜色。" if count
                               else f"用的是「{self.working['Theme']}」原来的颜色。")
        self.reset_btn.setEnabled(count > 0)

    def refresh(self):
        self.note()
        self.preview.set_preview_settings(self.working)

    def set_color(self, key, hex_):
        """用户改了一类颜色：和那一套原来的一样就不记。"""
        if self.loading:
            return
        hex_ = theme.try_parse(hex_)
        if not hex_:
            return
        if theme.preset(self.working["Theme"])[key].upper() == hex_.upper():
            self.working["Colors"].pop(key, None)
        else:
            self.working["Colors"][key] = hex_
        self.refresh()

    def _preset_changed(self, name):
        if self.loading or name not in theme.PRESET_NAMES:
            return
        self.working["Theme"] = name
        self.working["Colors"] = {}         # 换一套配色：从那一套原来的颜色开始
        self.fill()
        self.refresh()

    def _reset(self):
        self.working["Colors"] = {}
        self.fill()
        self.refresh()

    # ───── 显示、检查 ─────

    def _size_changed(self, value):
        self.size_text.setText(str(value))
        if self.loading:
            return
        self.working["FontSize"] = int(value)
        self.refresh()

    def _option_changed(self, *_):
        if self.loading:
            return      # 打开时程序自己勾的，不算
        self.working["LineNumbers"] = self.line_numbers_box.isChecked()
        self.working["WordWrap"] = self.wrap_box.isChecked()
        self.working["HighlightLine"] = self.current_line_box.isChecked()
        self.working["CheckSyntax"] = self.check_box.isChecked()
        self.working["AskBeforeSaveWithErrors"] = self.ask_box.isChecked()
        self.ask_box.setEnabled(self.working["CheckSyntax"])
        self.refresh()

    def _sample_changed(self, index):
        if index < 0 or index >= len(SAMPLES):
            return
        lang, _, text = SAMPLES[index]
        self.preview.set_text(text, language=languages.by_id(lang))

    # ───── 保存 ─────

    def save(self):
        """确定：存进设置、存盘，所有代码框一起变。"""
        theme.repair(self.working)
        ce = model.cfg(self.k).get("CodeEditor")
        if not isinstance(ce, dict):
            ce = model.cfg(self.k)["CodeEditor"] = {}
        saved = copy.deepcopy(self.working)
        ce.update(saved)
        store.save(self.k)
        self.k.bus.emit("code-settings-changed")
        self.accept()


def open_dialog(k, parent=None):
    """打开「代码的配色和显示」；点了确定返回 True。"""
    dlg = CodeColorsDialog(k, parent if parent is not None else k.window)
    return dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted
