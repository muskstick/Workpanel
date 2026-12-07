> **这是以前的 C# 版（WPF / .NET 8），从 1.3.0 起不再维护、不再编译。** 现在的工作台是 Python 版，见源代码最外层的 README.md。
> 这里的代码原样放着备查（Highlighting、Assets 留在了最外层，Python 版也用它们；所以这个项目现在直接编译会缺那两样）。
> 要完整的 C# 版，切到 GitHub 上的 v1.2.0 标签。

# Workpanel 工作台

在 Windows 上运行的原生桌面程序（WPF / .NET 8）：把多个 AI、AI 团队、服务器、待办、便签这些放在一个可以自己调节的面板里。

## 能做什么

- 接入多家 AI（兼容 OpenAI 接口的、Claude、DeepSeek 等），每个 AI 可以单独设置代理
- AI 团队：上下级、派活、上级验收，按项目分组
- 给 AI 用的工具：读写工作目录里的文件、运行命令（默认每次都要你同意，也可以完全放开）、MCP 外部服务、外部智能体（ACP）、Claude Code
- 服务器（SSH）：文件树、查看和编辑文件（按语言上色、边看边查语法错误、自己调配色）、运行命令、看用量
- 便签、随手记、待办、工作流、定时任务
- 从 GitHub 检查更新，一键下载并换上新版本

## 下载和安装

1. 需要 64 位的 Windows 10 / 11，和 [.NET 8 桌面运行时](https://dotnet.microsoft.com/zh-cn/download/dotnet/8.0)。没装的话，双击“打开工作台.exe”会提示，并打开下载页面。
2. 到[更新仓库的发布页](https://github.com/muskstick/Workpanel-updates/releases/latest)下载 `Workpanel-x.y.z.zip`，解压。
3. 双击 `Workpanel\打开工作台.exe`。设置和数据都保存在程序旁边的 `data` 文件夹里，整个文件夹拷到别的电脑上就能接着用。

程序包里不带 Claude Code（它是 Anthropic 的软件）。要用的话，在「设置 → AI 接入」里可以从官方下载一份放进程序的文件夹。

## 更新

「设置 → 程序 → 检查更新」：有新版本时会显示这个版本的更新内容，点“下载并换上新版本”就会下载、核对 SHA-256、检查新程序能启动，然后换上。换之前现在的程序会先备份，随时可以退回上一个版本；设置和数据不受影响。只有你点按钮才会检查和下载。

## 自己编译

需要 [.NET 8 SDK](https://dotnet.microsoft.com/zh-cn/download/dotnet/8.0)：

```
dotnet publish Workpanel.csproj -c Release -o dist
```

程序在 `dist` 里，双击 `dist\打开工作台.exe`（或者源代码最外层的那一份）打开。

## 目录

| 文件夹 | 里面是什么 |
|---|---|
| `Core` | 数据模型、保存和读取设置 |
| `Agents` | AI 的运行，以及给 AI 用的工具（文件、命令、面板、服务器、团队） |
| `Connect` | 各种 AI 接入：API、ACP、MCP、Claude Code、代理、检查更新 |
| `Servers` | SSH 连接 |
| `Code` | 代码框的语言识别、上色和语法检查 |
| `Views` | 界面 |
| `Highlighting` | 各种语言的上色规则 |
| `launcher` | “打开工作台.exe”（检查有没有装 .NET 8） |
| `tools` | 测试脚本、发布脚本、图标生成脚本 |

## 测试

`tools` 里的测试脚本会在一个看不见的桌面上自动操作程序（不会占用你的屏幕），用临时的数据文件夹，不碰真实数据：

- `uitest.ps1`：主要功能的界面测试
- `projects-test.ps1`、`claudecode-real-test.ps1`、`datafolder-test.ps1`
- `update-test.ps1`（编译并换上）、`download-update-test.ps1`（从更新仓库下载并换上）、`launcher-test.ps1`
- `codetest`：语法检查和上色规则的测试工具

## 发布新版本

```
powershell -ExecutionPolicy Bypass -File tools\release.ps1 -Version x.y.z -NotesFile notes.md
```

它会改版本号、编译、打包，把源代码推送到这个仓库，并在更新仓库里发布新版本。
