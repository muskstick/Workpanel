"""颜色和整体样式（和 C# 版 App.xaml 里的颜色一样）。"""

BG = "#F3F4F7"
CARD = "#FFFFFF"
SOFT = "#F7F8FA"
LINE = "#E1E4EA"
TEXT = "#1E2330"
SUB = "#7B8494"
ACCENT = "#3D6BF2"
SIDE = "#191D27"
DANGER = "#C8372D"
OK = "#1E8E4E"

FONT = "Microsoft YaHei UI"
MONO = "Consolas"

STYLE = f"""
QWidget {{ color: {TEXT}; font-family: "{FONT}"; font-size: 10pt; }}
QMainWindow, #Main {{ background: {BG}; }}
QPushButton {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 6px; padding: 5px 12px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #B4BAC6; }}
QPushButton[primary="true"] {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
QPushButton[flat="true"] {{ background: transparent; border: none; color: {SUB}; }}
QPushButton[danger="true"] {{ color: {DANGER}; }}
QPushButton:checked {{ background: {ACCENT}; border-color: {ACCENT}; color: white; }}
QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDateTimeEdit, QTimeEdit {{
    background: {CARD}; border: 1px solid {LINE}; border-radius: 6px; padding: 4px 6px; selection-background-color: {ACCENT}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QListWidget {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 6px; }}
QToolTip {{ background: {TEXT}; color: white; border: none; padding: 4px 8px; }}
QLabel[sub="true"] {{ color: {SUB}; font-size: 9pt; }}
QLabel[field="true"] {{ color: {SUB}; font-size: 9pt; margin-top: 8px; }}
QLabel[danger="true"] {{ color: {DANGER}; }}
QLabel[ok="true"] {{ color: {OK}; }}
QFrame#Card {{ background: {CARD}; border: 1px solid {LINE}; border-radius: 10px; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QDialog, QMessageBox {{ background: {CARD}; }}
QDialog QLabel, QMessageBox QLabel {{ color: {TEXT}; background: transparent; }}
QComboBox QAbstractItemView {{ background: {CARD}; color: {TEXT}; selection-background-color: #E8EDFB; selection-color: {TEXT}; }}
QMenu {{ background: {CARD}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 4px; }}
QMenu::item:selected {{ background: #E8EDFB; color: {TEXT}; }}
QMenu::item:disabled {{ color: #B4BAC6; }}
"""


def flag(widget, name, value=True):
    """给按钮、文字加样式标记（primary / flat / danger / sub / field），见上面的 STYLE。"""
    widget.setProperty(name, "true" if value else "false")
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    return widget
