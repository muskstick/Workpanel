"""随手记：一块随便写的文本区。内容存在方框的 Text 里，打字停下来一会儿就存盘。"""
from PySide6 import QtWidgets


def create(ctx):
    edit = QtWidgets.QPlainTextEdit()
    edit.setObjectName("NoteText")
    edit.setPlaceholderText("随手记点什么……")
    edit.setPlainText(ctx.widget.get("Text") or "")
    edit.setStyleSheet("QPlainTextEdit { border:none; background:transparent; padding:0 8px 8px 8px; }")

    def changed():
        ctx.widget["Text"] = edit.toPlainText()
        ctx.save(soon=True)
    edit.textChanged.connect(changed)
    return edit
