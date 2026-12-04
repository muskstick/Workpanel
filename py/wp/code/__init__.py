"""
代码查看（「服务器」方框右边的查看 / 编辑区用）：认语言、上色、配色、语法检查。界面控件在 wp/ui/code_view.py。

- languages：认得的语言，按文件名、开头的 #!、内容认出一个文件是哪种语言（同 C# CodeLanguages.cs）
- theme：配色（浅色 / 深色 / 护眼）和每一类颜色；上色规则里的颜色名归到哪一类（同 C# CodeTheme.cs）
- xshd：读 Highlighting 文件夹里的 .xshd 上色规则（AvalonEdit 的格式），按 AvalonEdit 的办法一行一行地上色
- highlighter：把 xshd 的结果交给 Qt 的 QSyntaxHighlighter
- checks：语法检查的入口 run(语言, 文字)；各种语言的检查在 check_*.py
- issues：查出来的一处错、检查结果，和各检查器共用的小工具

只在本机读文字，不运行任何东西，也不连网。宁可漏报，不能误报。
"""
