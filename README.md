# Workpanel 工作台

在 Windows 上运行的桌面程序（Python + PySide6）：把多个 AI、AI 团队、服务器、待办、便签这些放在一个可以自己调节的面板里。
改了源代码不用重开：工作台每半秒看一次，改了就自动载入。

## 能做什么

- 接入多家 AI（兼容 OpenAI 接口的、Claude、DeepSeek 等），每个 AI 可以单独设置代理、选思考程度（只列那个模型真正有的档位）；也能接 Claude Code、Codex（用 ChatGPT 账号）、外部智能体（ACP）、MCP 服务
- AI 团队：项目、上下级、派活、上级验收、同事之间商量；派活时上级可以定这件事想多深、最多用几次工具、带不带之前的内容（或只带摘要）、上下文多大就压缩；按住鼠标拖框多选，全屏展示
- 知识点框架：每个 AI 自己总结、整理知识点，每一轮都带着它干活；你可以把知识点定为「规范」，像 skill 一样约束 AI 做事的方向和内容
- 省 token：每个 AI 可以选只原样带最近几轮聊天，更早的自动整理成进展摘要；提示词按能命中缓存的方式排；每一轮真实用了多少 token（含命中缓存的）记在回答上；一轮之内上下文超过定的大小就压缩成摘要再发（Claude Code、Codex 自己压，DeepSeek 这类直接接入的模型由工作台压），会话里记一行
- 项目架构图：方框、连线、挂资料（笔记 / 文件 / 网址），能从代码自动生成；项目里的 AI 每一轮都看得到
- 给 AI 用的工具：读写工作目录里的文件、运行命令（默认每次都要你同意，也可以完全放开）
- 服务器（SSH）：文件树、查看和编辑文件（按语言上色、查语法错误）、运行命令、看用量
- 便签、随手记、待办、工作流、定时任务

## 打开

1. 需要 64 位的 Windows 10 / 11 和 [Python 3.10 或更新的版本](https://www.python.org/downloads/)（安装时勾选 “Add python.exe to PATH”）。
2. 下载源代码（或者[发布页](https://github.com/muskstick/Workpanel/releases/latest)上的 `Workpanel-x.y.z.zip`），解压。
3. 双击 `打开工作台.bat`。第一次打开时会问要不要下载用到的几个 Python 库（PySide6 等，约 250 MB，装在 `%USERPROFILE%\.workpanel\py-packages`），点「是」就行。

设置和数据都在源代码最外层的 `py-data` 文件夹里（AI 接入的密钥用 Windows 的加密保存）。这个文件夹不会上传到 GitHub，也不会放进分享包。

「设置 → 程序 → 分享给别人」可以把程序打成一个 zip 发给别人：只有程序文件，没有你的任何数据。

## 改代码

代码在 `py/wp` 里，入口是 `py/main.py`，结构和规矩见 [py/ARCHITECTURE.md](py/ARCHITECTURE.md)。改了保存，工作台自动载入；改出错会在窗口最上面用红字写出是哪个文件、第几行。

## 测试

`py/tests` 里是不开窗口的自测（数据放临时文件夹，AI 用 `tools` 里的模拟服务假扮，不连真的 AI、不碰你的数据）：

```
python py/tests/test_shell.py
```

## 发新版本

1. 改 `py/wp/version.py` 里的版本号，提交。
2. 写一份这一版的说明（UTF-8 文本），运行：

```
python tools/release.py 1.3.0 --notes 说明.md
```

它会从这次提交导出干净的源代码打成分享包，打标签 `v1.3.0` 并推送，再用 [GitHub CLI](https://cli.github.com/)（`gh`，要先 `gh auth login`）建发布页、附上分享包。加 `--dry-run` 只打包看看，什么都不推、不发。

## 目录

| 文件夹 | 里面是什么 |
|---|---|
| `py/main.py`、`py/wp` | 工作台本身 |
| `py/tests` | 自测 |
| `tools` | 自测用的模拟服务、发版脚本 |
| `Highlighting`、`Assets` | 代码上色规则、窗口图标（工作台运行时读） |
| `legacy-csharp` | 以前的 C# 版（WPF / .NET 8），1.2.0 以后不再维护，只是放着备查 |
