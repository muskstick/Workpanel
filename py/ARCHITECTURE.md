# Workpanel 工作台 —— 结构和规矩

用 Python + PySide6 写的工作台。从 1.3.0 起只有这一个版本：以前的 C# 版（WPF / .NET 8）不再维护，代码原样放在 `legacy-csharp/` 里备查
（也在 GitHub 的 v1.2.0 标签里）。设置文件（config.json）的格式还是和 C# 版一样，下面很多地方写着“和 C# 版一样”，说的就是这个来历。

## 最重要的：改了代码马上生效

- `py/main.py` 启动，`wp/kernel.py` 每半秒看一次 `py/wp/**/*.py`，有改动就把所有 `wp.*` 模块（内核除外）**按导入顺序整体重新载入**，再调用 `wp.ui.shell.build(k)` 重画界面。
- 语法错误 / 载入时出错：界面不动，窗口最上面红字写出文件和行号；改好保存后自动消失。
- 运行中出错：`k.report(sys.exc_info(), "在做什么")` 记进窗口下面的「问题」栏。按钮回调、后台线程里没接住的异常也会自动进去。
- 某个方框画不出来：只有那个方框显示红字，别的照常（`wp/ui/board.py`）。

### 因此必须遵守

1. **模块里不要放会变的全局状态**（重新载入时模块从头执行，会被清空）。
   - 要一直留着的数据：`k.state`（设置在 `k.state["config"]`，用 `model.cfg(k)` 取）。
   - 正在运行的东西（AI 任务、子进程、服务器连接、线程、MCP 连接……）：`k.runtime["某个名字"]`。
   - 可以丢的缓存可以放模块里（丢了会重新算）。
2. **引用模块，不引用名字**：写 `from wp.core import store` 然后 `store.save(k)`；
   不要写 `from wp.core.store import save`（重新载入后拿到的还是旧函数）。类也一样：`from wp.servers import link` 然后 `link.Link(...)`。
3. 不用 `isinstance` 判断自己写的类（重新载入后类是新的、对象可能还是旧的）；数据一律是普通 dict / list。
4. 每个函数第一个参数是内核 `k`（需要的话）。不要把 `k` 存成模块全局变量。
5. 后台线程里不要直接动界面：用 `k.ui(fn)`（转回界面线程执行）或 `k.bus.emit(...)`（会自动转回界面线程）。
6. 需要用户点“允许 / 确定”：`wp.ui.dialogs.confirm(k, 标题, 正文, danger=...)`、`ask(...)`、`text_input(...)`——任何线程都能调用，会等用户点完。
   测试里设 `k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]` 就不弹框。
7. 界面上要能被测试找到的部件，`setObjectName(...)` 用 C# 版同名的 AutomationId / x:Name（比如 `SendBtn`、`Input`、`AgentBox`）。

## 数据（和 C# 版的 config.json 完全同一个格式）

- 设置是普通 dict：`model.cfg(k)`。字段名和 C# 一样：`Ais`、`Agents`、`Projects`、`Sections`、`Servers`、`Schedules`、`McpServers`、`DirectorId`、`ViewAllDescendants`、`RequireReview`、`SendBackLimit`、`SendBackUnlimited`、`ShowThinking`、`CodeEditor`、`Window` ……
  每种东西的字段见 `wp/core/model.py` 的 `new_agent / new_ai / new_server / new_project / new_schedule / new_mcp / new_widget / new_message`，以及对应的 C# 文件（`Core/*.cs`）。
- 加密字段：C# 里 `[JsonIgnore] ApiKey` + 存盘的 `ApiKeyProtected`。Python 里用 `secret.get(obj, "ApiKey")` / `secret.put(obj, "ApiKey", 值)`（DPAPI，两版互通）。
  有：AI 的 `ApiKey`、`Env`、`Proxy`；服务器的 `Password`、`KeyPassphrase`；MCP 的 `Env`、`Headers`。
- 枚举存成字符串：`CodeAccess`（"None" / "ReadOnly" / "WriteConfirm" / "WriteAuto"），服务器授权 `Access`（"None" / "ReadOnly" / "Edit" / "EditAndRun"）。
- 时间：`model.now_text()` 写，`model.parse_time(text)` 读（和 C# 的 DateTime 写法互通）。
- 方框种类：`model.kind_of(widget)` / `model.set_kind(widget, kind)`（AI 项目表、AI 明细存成 "Org" + `OrgPart`）。
- 存盘：`store.save(k)`（任何线程都行），打字之类频繁的改动用 `store.save_soon(k)`。写法（2026-12-23，`store.write_json`）：边编边写，外面四层缩进、每条聊天记录一行，不再先 `json.dumps` 成一整段——聊天记录多了 config.json 有二十几 MB，有 emoji 时那一整段要临时占一百六七十 MB，电脑内存紧时报 MemoryError。存失败了：原文件不动、删掉半截的临时文件，接连失败只报一次，`RETRY_MS`（5 秒）后自动再试，存上了弹一句提示。AI 改面板前的备份（`backup_panel`）同一种写法。测试：tests/test_save.py。
- 操作记录：`store.audit(k, agent, 做了什么, 结果)`（写 audit.log，格式同 C#）。
- 运行时状态（不存盘）：`model.busy(k)`（正在干活的主体编号的集合）、`model.is_busy(k, agent_id)`。
- 数据文件夹：`store.data_dir()`（平时是源代码最外层的 `py-data`，测试时用环境变量 `WORKPANEL_PY_DATA` 指到临时文件夹）。

## 事件（k.bus）

`k.bus.on(主题, 函数, owner=部件)`；`k.bus.emit(主题, *参数)`（任何线程都行，会转回界面线程通知）。owner 销毁后自动退订。
方框做到一半出错时，widgets.create 会撤掉它在出错前订阅的事件；每次重画界面（shell.build）还会清掉没有上级部件、没显示、又是旧版本代码做出来的部件的订阅（shell._drop_leftovers）——不然这种半成品永远不会被销毁，会用旧代码不停报错。

| 主题 | 参数 | 什么时候 |
|---|---|---|
| `agents-changed` | — | 主体多了、少了、上下级 / 所属项目变了 |
| `agent-changed` | agent_id | 某个主体的名字、职责、权限、AI 等改了 |
| `projects-changed` | — | 项目结构变了（新建、挪、删、换总管、总监） |
| `messages-changed` | agent_id | 某个主体的会话多了 / 少了消息 |
| `message-updated` | agent_id, message(dict) | 正在生成的那条消息内容变了（流式输出，已节流） |
| `busy-changed` | agent_id, busy(bool) | 主体开始 / 结束干活 |
| `knowledge-changed` | agent_id | 某个主体的知识点框架变了（它自己改的，或者用户在聊天框里删、恢复、清空） |
| `ais-changed` | — | AI 接入增删改 |
| `servers-changed` | — | 服务器增删改、连接状态变了 |
| `schedules-changed` | — | 定时任务变了 / 跑完了 |
| `mcp-changed` | — | MCP 服务增删改、连接状态变了 |
| `widgets-changed` | section_id | 某个栏目的方框多了 / 少了（board 会重画） |
| `sections-changed` | — | 栏目多了 / 少了（shell 会重画） |
| `show-section` | section_id | 请主窗口切到这个栏目 |
| `chat-with` | agent_id | “和它聊天”：切到聊天方框并选中它 |
| `chat-box-agent` | widget(dict) | 「和它聊天」把某个聊天方框换成了别的主体（方框已经做好了的，自己跟着换） |
| `background-changed` | boss_id, sub_id | 上级不等了、下级转到后台接着做，或者后台的做完了（聊天方框写出谁在后台，见 wp.agents.background） |
| `unseen-changed` | — | “有新结果”（AI 做完了、你还没看它的会话）变了：左边栏「🔔」、栏目后面的「●」、聊天方框下拉里的蓝点跟着变（见 wp.ui.notify） |
| `manage-servers` | — | 打开「设置 → 服务器」 |
| `open-settings` | tab（比如 "program"） | 打开设置的某一页（左边栏「🔔」菜单里的「Windows 通知：…」用） |
| `team-show` | section_id, project_id | 某个栏目的 AI 团队方框换成这个团队 |
| `reloaded` | — | 代码刚重新载入完 |
| `server-view` | server_id, folder, file | 用户在「服务器」方框里看的位置变了（AI 干活时会被告知） |
| `team-select` | section_id, agent_id | AI 团队：这个栏目里选中的主体变了（层级、明细跟着变） |
| `team-undo` | section_id | AI 团队：撤销那一步变了 |
| `team-rename` | section_id, agent_id | AI 团队：新建了主体，明细把光标放进名称框 |
| `team-rules` | — | AI 团队：所有团队共用的规则变了（上级能看几层下级等） |

| `code-settings-changed` | — | 代码框的配色、字号、开关改了（「配色」对话框点确定、Ctrl+滚轮） |
| `show-thinking-changed` | — | 「显示思考」开关变了（每个聊天方框都跟着变） |
| `todo-changed` | widget_id | 待办“让 AI 拆解”做完了（结果在 `k.runtime["todo_results"]`） |
| `workflow-progress` | widget_id | 工作流进度变了 |
| `claude-install` | text, ok | 「放进工作台里…」的进度；进行中 ok 为 None，结束时 True / False |
| `server-file-changed` | server_id, path | 工作台改了服务器上的一个文件（写、新建、删、挪、复制），正打开着它的查看区会刷新 |

服务器的运行时状态：`k.runtime["server_links"]`（每台服务器一个连接）、`k.runtime["server_view"]`（用户正在看哪里）；测试钩子 `k.runtime["clipboard_hook"] = fn(text)` 代替系统剪贴板。
`server_tools` 还有：`execute_outcome(k, a, name, args, ctx, audit=True) -> {"text","is_error","brief"}`、`brief(k, a, prefix)`、`describe(name, args)`、`is_server_tool(name)`、`granted / access_of / unconfirmed / access_text / fully_open`（第一个参数都是 k）。
`link` 还有：`connect_confirming(k, server)`（弹框确认指纹后连接）、`drop(k, server)`（地址、端口、用户改了以后断开重连）、`status`、`connected`、`save_backup`、`watching`。
对话框：`ask(..., cancel=Event)` / `confirm(..., stop=Event)`——事件被设上（这一轮被停下）时还开着的框自动关掉、算作没同意；`text_input(..., validate=函数, select=(开始, 长度))`。

AI 团队的运行时状态：`k.runtime["team_focus"][section_id]`（选中的主体、显示哪个团队、撤销），`k.runtime["team_rev"]`（结构改动计数，撤销据此作废）。
`projects` 拒绝改动时抛出带 `.refused = True` 的 `ValueError`，`projects.attempt(fn)` 把它变成“没有改：……”；新建项目的请求 dict：Name、Folder、ParentProjectId、Lead（主体 dict 或 None）、NewLeadName、BringSubs。
测试钩子：`k.runtime["test_dialog"] = fn(dialog)`——新建项目对话框不 exec()，交给测试填好再 `dlg.ok()`。

## 目录（谁负责哪一块）

```
py/main.py                 入口（bat 用 pythonw 运行它）；缺 PySide6 / PySocks / requests / paramiko 时问一句要不要用 pip 装到 py-packages（别人第一次打开分享包时）
py/wp/kernel.py            内核（不重新载入）
py/wp/app.py               启动后 / 关闭前调用各服务的 start / stop（见 SERVICES）
py/wp/core/                model、store、secret、templates；share（设置 → 程序 →「分享给别人」：只挑程序文件打 zip，py-data、dist、tests 一律不放）
py/wp/ui/shell.py          左边栏、上面一条、内容区；board.py 网格；dialogs.py 对话框；theme.py 颜色
py/wp/ui/widgets/          每种方框一个模块，create(ctx) -> QWidget（ctx 见 widgets/__init__.py）
py/wp/ui/settings/         设置页：page.py 的 build(k, tab) -> QWidget，各分页一个模块
py/wp/agents/              AI 干活：runner（一轮对话的循环）、tools（文件 / 命令 / 团队 / 面板工具）、org、projects、scheduler、server_tools
py/wp/connect/             连外面：net（代理、HTTP）、ai_client（OpenAI / Claude 接口）、presets、claude_code、codex、tool_relay、acp、mcp
py/wp/servers/             SSH（paramiko）：link、types
py/wp/code/                代码查看：语言、高亮、配色、语法检查；py/wp/ui/code_view.py 是控件
py/tests/                  不开窗口的自测（QT_QPA_PLATFORM=offscreen，数据放临时文件夹）
tools/                     自测用的模拟服务（mock_server.py 等）；tools/release.py 发新版本（打标签、在 GitHub 建发布页、附分享包）
Highlighting/、Assets/     代码上色规则（.xshd）和窗口图标：运行时从源代码最外层读
打开工作台.bat             双击打开工作台（用 pythonw 运行 py/main.py）
legacy-csharp/             以前的 C# 版（不再维护、不再编译，只是放着备查）
```

## 各块之间约好的接口（实现的人按这个写；用的人按这个调）

### wp.agents.org（AI 团队那一块实现）
- `parent(k, a) -> dict|None`、`children(k, a) -> list`、`descendants(k, a) -> list`（不含自己）、`ancestors(k, a) -> list`
- `can_view(k, viewer, target) -> bool`：viewer 能不能看 target 的会话（下级；`ViewAllDescendants` 为真时所有层级；加上 `ExtraViewIds`），同 C# `AgentTools.CanView` 的规矩
- `can_assign(k, boss, sub) -> bool`：boss 能不能给 sub 派活（直接下级）

「AI 团队层级」可以缩放（0.3～2 倍，Ctrl+滚轮或上面的 －/比例/＋/适合），比例存在那个方框的 `OrgZoom`；方框的 X/Y 和 team_canvas 里各个方法收的点都是没缩放的画布坐标，测试见 tests/test_team_zoom.py。

多选和全屏（2026-12-07，「AI 团队层级」和架构图都有）：在空白处按住拖出一个框，框到的方框都选中；Ctrl+点加选、减选；Ctrl+A 全选；Esc 取消（没东西可取消时 Esc 不接，交给外面）。按住多选里的一个拖动一起移动，能一步撤销（团队记成 focus 的 Before/After，架构图记 snapshot）；只点一下（不拖）就只选它。架构图多选后 Delete / 右键「删除选中的 N 个方框」一起删（问一次）。团队：`Surface.multi`（编号集合）、`band_start/band_to/band_end`；架构图：`st["Multi"]`、`ArchView.set_multi/delete_nodes/nodes_moved`、`ArchCanvas.band_*`。「全屏」（OrgFullScreen / ArchFullScreen）见 `wp/ui/fullscreen.py`：开一个挂在主窗口下的全屏窗口，用同一个 ctx 再做一个视图（同一份数据），整张图放进屏幕；Esc / F11 / 「退出全屏」关掉时原来的方框按数据重画、缩放回到原来的样子。测试：tests/test_multiselect.py。

### wp.agents.projects（AI 团队那一块实现）
- `repair(k)`：读设置时清悬空编号（store.ensure 会调用）
- `find(k, id)`、`lead(k, p)`、`director(k)`、`head_of(k, scope)`、`outer_boss(k, p)`、`label(k, a) -> str`、`default_work_dir(k, p, ai_id)`
- 结构改动（只从界面调用）：`create(k, request) -> project`、`delete(k, p) -> str`、`move_project(k, p, parent_id)`、`move_agent(k, a, scope, with_subs)`、`set_lead`、`set_director`、`rename`、`set_folder`；`problems(k) -> list[str]`
- 没有特殊的「最上层的团队」，也不能再选总监：项目表里全是普通项目（都能改名、挪动、删除）。`loose(k)`：没放进任何项目的主体（项目表里只在有这种主体时多一行「没放进项目的主体」，objectName ProjRow_loose）。`upgrade_top(k)`：旧设置里的那一层变成普通项目（store.upgrade 调用，只做一次，记 TopIsProject；没放进项目的主体放进去、原来最外层的项目挪进去、原来的总监当总管，所有上级不变）

### wp.agents.runner（AI 引擎那一块实现）
- `send(k, agent_id, text, from_name="") -> None`：用户（或上级）发一句话，后台开始一轮；消息、状态通过事件通知界面
- `steer(k, agent_id, text) -> str`：它正在干活时插一句话（C# 的“插话 / 打断并发送”），返回给界面看的说明
- `stop(k, agent_id)`：停下
- `run_and_wait(k, agent_id, text, from_agent=None, ctx=None, cancel=None) -> str`：派活 / 定时任务 / 工作流用，等这一轮做完返回结果文字
- `context_for(k, agent) -> str`：给模型的系统提示里“你是谁、你的上下级、你的权限”那一段（C# AgentRunner 里那段）

实际写成的样子（AI 引擎那一块，2026-12-02）：
- `steer(k, id, text, interrupt=False)` 返回给界面看的说明；没送到（不在干活、正在停）返回 `False`，界面据此把打的字留在输入框里。`send()` 在它忙的时候会变成插话。
- `run_and_wait(..., from_name=None)`；`shutdown(k)`（关工作台时调用，见 app.py）；`stops_boss(k, agent_id) -> bool`。
- `scheduler.run_now(k, task) -> bool`、`scheduler.running(k) -> task | None`。
- 设置页里可以复用的：`wp.ui.settings.ais.problem(k, ai)`、`summary(ai)`；`wp.ui.widgets.pickers.optional(模块名)`（还没搬过来就返回 None）。
- RunContext 的插话：`take_steering() -> [{"text","interrupt"}]`（取走即算送到）、`steering_interrupts()`、`steering_lost()`、`steering_back()`、`steering_delivered()`、`steering_arrived`（Event）；还有 `cancel`、`root`、`depth`、`job`、`grants`、`child()`、`step()` / `close()`、`cut`。
- `tools.execute_full(k, agent, name, args, ctx) -> {"text","is_error","brief"}`（工具通道也用它）；`tools_files.ask(...)` / `tools_files.confirm(k, agent, title, detail, cancel=None, hint=None)` 是各块弹“允许吗”的统一入口，签名保持不变。
- 文件禁区：数据文件夹、`py\`（代码，改了立即生效）、`dist`（旧的 C# 版和它的数据）、各主体的专属文件夹（`py-agent-workspaces`）、工作台自带的 Claude Code、服务器的密钥文件，以及最外层的 `打开工作台.bat`、`打开工作台.exe`。
- `ai_client.chat()` 的结果里还有 `"raw"`（Claude 的 `"blocks"`，思考块和签名原样回放）；往历史里加消息用 `ai_client.append_*`，保证历史格式对。

### wp.connect.ai_client（AI 引擎那一块实现）
- `chat(k, ai, messages, system="", tools=None, on_text=None, on_thinking=None, cancel=None) -> dict`
  返回 `{"text", "thinking", "tool_calls": [{"id","name","arguments"(dict)}], "stop_reason"}`；messages 用 OpenAI 风格的 role/content（工具结果用 role="tool"）
- `simple(k, ai, prompt, system="") -> str`（待办拆任务、工作流的一步用）
- `test(k, ai) -> (ok: bool, text: str)`（设置页「测试连接」）

### wp.connect.net（AI 引擎那一块实现）
- `parse_proxy(text) -> (kind, value)`（kind："" 跟随系统 / "direct" / "http" / "socks" / "extract" 提取链接 / "invalid"）
- `session(k, proxy_text) -> requests.Session`、`explain_failure(proxy_text, exc) -> str`

### wp.connect.claude_code / tool_relay / acp / mcp（外部智能体那一块实现）
- `claude_code.locate(k, ai) -> path|None`、`where(k, ai) -> "own"|"standalone"|"vscode"|"custom"|None`、`run_turn(k, agent, ai, prompt, ctx, on_event) -> dict`、`login(k, ai)`、`install(k, report, cancel, proxy) -> dict`、`kill_all(k)`
- `tool_relay.open_session(k, agent, ctx) -> dict`（给 Claude Code 的 MCP 设置里那一项）、`stop(k)`
- `codex.locate(k, ai)`、`run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=None)`、`test(k, ai) -> (ok, text)`、`login(k, ai)`、`models(k, ai)`、`kill_all(k)`：Protocol "codex"，官方 Codex 程序（`codex app-server`）+ ChatGPT 账号。Codex 只负责想：它自带的动手功能全部关掉（只读沙箱、从不批准），工具是工作台自己的那一套（客户端工具 item/tool/call，走 `tools.execute_full`，和普通 AI 一样把关）；每轮一个不存盘的新会话，放进工作台的聊天记录；设置文件夹是数据文件夹里的 `codex-home`（单独登录一次）。程序优先用 Codex 桌面版自带的 codex.exe（`codex.app_exe()` 问 Windows 包的安装位置；旧版本拿不到新模型）。新版 Codex 对列表里的模型用“代码模式”：模型写 JavaScript 在 codex-code-mode-host 里跑（没有 Node / 文件 / 网络），只能经 `tools.*` 调工作台的工具，所以 code_mode_host 不关；Codex 自己的子智能体用 `agents.enabled=false` 关掉。代码模式里工具结果被压成一段字，图片是单独一行 data:image/…，说明里交代模型用 image(...) 看。`model.is_codex(ai)`；`is_external` 不含它（权限界面和普通 AI 一样），runner 照样走 `_external`。
- `acp.run_turn(...)`、`acp.dispose_all(k)`
- `mcp.tools_for(k, agent) -> list[tool]`、`mcp.call(k, server_id, name, args, cancel=None) -> str`、`mcp.connect(k, server)`、`mcp.dispose_all(k)`

实际写成的样子（外部智能体那一块，2026-12-02）：
- `claude_code.run_turn(k, agent, ai, prompt, ctx, on_event, from_agent=None)` / `acp.run_turn(...)` → `{"text", "error"}`，被停下时多一项 `"cancelled": True`。
  on_event 的种类：`"text"`、`"thinking"`（一段段的字）、`"tool"`（以“🔧 ”开头的一行，成为 Role="tool" 的消息）、`"status"`、
  `"tool_result"` `{"id","tool","line","result","is_error"}`（把内容等于 tool 的那条工具消息换成 line）、`"break"`（这一段回答结束，下一段另起一条）。
- `claude_code.test(k, ai) -> (ok, text)`；`acp.test(k, ai) -> str`；`install(...) -> {"changed","path","summary"}`，取消时抛 `InterruptedError`。
- `tool_relay.open_session(k, agent, ctx, gone=None, lasting=False) -> {"command","args","env","token"}`，还有 `close_session`、`take`、`tools_for`、`stop`、`session_of`；lasting 的（给 ACP 会话的）用 `Session.bind(ctx, step)` / `unbind(step)`、`offered()`、`busy()`、`refresh_list()`。
- `mcp.call(k, server_id, name, args, cancel=None, agent=None, ctx=None, ask=None) -> {"text","is_error","brief"}`，停下时抛 `CancelledError`；
  给了 agent 就重新查授权、没有 AutoApprove 就弹框确认；没给 agent 表示调用方已经确认过（AI 引擎的 `_call_mcp` 自己问，所以不重复问）。
- `mcp.tools_for(k, agent)` 不等连接（没连过的在后台开始连）；`mcp.ensure_for_agent(k, agent, report, cancel)` 等连上。另有 `connect`、`connect_async`、`disconnect`、`state`、`find`、`servers_for`、`import_json`、`delete`。
- 外部智能体那块自己的小工具：`stdio_pipe`（读、写分两个线程，读的循环绝不等写；子进程不开黑窗口、停的时候整棵进程树一起结束）、`fence`、`confirm`、`steering`、`proxy_env`。
- 测试用的环境变量：`WORKPANEL_CLAUDE_RELEASES`（Claude Code 安装包的下载站，只认本机地址）。

### wp.agents.tools / server_tools（AI 引擎 / 服务器两块各自实现）
- 工具定义统一用 `{"name", "description", "parameters"(JSON Schema)}`。
- `tools.definitions(k, agent, ctx) -> list`、`tools.execute(k, agent, name, args, ctx) -> str`（会按名字转给 server_tools / mcp / panel 工具）
- `server_tools.definitions(k, agent) -> list`、`server_tools.execute(k, agent, name, args, ctx) -> str`

### wp.servers.link（服务器那一块实现）
- `get(k, server) -> Link`（同一台服务器共用一个连接，放在 k.runtime）；Link 有 `run(cmd, timeout)`、`listdir(path)`、`read(path, limit)`、`write(path, data)`、`stats()` 等
- 指纹没确认过：弹框让用户确认（AI 的工具遇到没确认的直接拒绝）；`dispose_all(k)`

### wp.ui.code_view（代码查看那一块实现）
- `CodeView(k, read_only=True, editor_id="CodeEditor")`（QWidget）：`set_text(text, file_name, language=None)`、`text()`、`set_read_only(bool)`、`is_modified()`、
  `set_language(id)`、`language()`、`set_partial(bool)`、`issues()`、`check_now(text=None) -> {"issues","note"}`、`scroll_to_home()` / `scroll_to_top()`；
  信号 `textChanged`、`saveRequested`（Ctrl+S）、`checked`。每个问题是 dict：`line`、`column`、`message`、`sure`、`offset`、`length`；`wp.code.issues.describe(问题)` 写成“第 N 行，第 M 列：……”。
- 高亮、行号、语法检查、配色都按 `cfg["CodeEditor"]`；改了之后发 `code-settings-changed`（每个代码框都跟着变）。配色对话框：`wp.ui.code_colors.open_dialog(k, parent=None)`；语言列表 `wp.code.languages.ALL`。
- 高亮规则在运行时读源代码最外层 `Highlighting\*.xshd`（和 C# 版用的是同一套文件）。用到的 `regex` 模块在用户本机的 Python 里已经有。

## 架构图（2026-12-02 加的，C# 版没有）

方框种类 `"Arch"`，存盘写成 `Type="Note"` + `Part="Arch"`（C# 版当成空的随手记，不会读坏）。图的数据在方框的 `widget["Arch"]`（`model.new_arch()`）：

```
Arch = {
  "Nodes": [ { "Id", "Title", "Kind",            # Kind：模块 / 服务 / 界面 / 数据库 / 外部 / 文件夹 / 文件 / 概念 / 其他
               "Text",                            # 这个方框的说明 / 笔记
               "X", "Y", "W", "H",                # 在画布上的位置和大小（像素，缩放 1.0 时）
               "Color",                           # "" = 按 Kind 的默认颜色，或 "#RRGGBB"
               "Items": [ { "Id", "Type": "note" | "file" | "url", "Title", "Value" } ],   # 挂的资料：笔记正文 / 本机文件路径 / 网址
               "Path",                            # 从代码生成的：对应的文件夹或文件（相对 Source.Folder）
               "Auto": bool } ],                  # 是从代码生成的（重新扫描时会更新；用户加的笔记、资料、位置不动）
  "Links": [ { "Id", "From", "To", "Label",       # Label：关系（调用 / 依赖 / 包含 / 读写 / 引用……）
               "Auto": bool, "Count": int } ],    # Count：从代码生成时，这两块之间有多少处引用
  "Source": { "Folder": "", "Detail": "folder" | "file", "Scanned": 时间或 None },   # 从哪个项目文件夹生成的
  "Zoom": 1.0
}
```

- 用户自己画：加方框、拖、连线、写说明、挂资料。也可以“从代码生成”：选一个项目文件夹，读出模块（按文件夹或按文件）和它们之间的引用，画成方框和带 Count 的连线；
  再扫一次只更新 `Auto` 的方框和连线，用户的笔记、资料、位置、手画的都不动；代码里没了的自动方框先标出来问用户删不删。
- 只扫用户选的那个文件夹；跳过 `.git`、`node_modules`、`bin`、`obj`、`dist`、`__pycache__`、虚拟环境、数据文件夹。
- AI：打开了“修改面板的权限”（PanelAccess）的主体能用 `arch_read` 看图和资料；改图、挂资料（`arch_change`）从 2026-12-06 起直接生效、不弹框（有这个工具就是用户给了权限；只有挂程序、脚本文件还先问）：`panel_tools_arch._direct` 每一轮第一次改之前 `store.backup_panel` 一次，并把改之前的图放在 `k.runtime["arch_ai_undo"][图的编号]`，画布（`ArchView.ai_undo`）上的「撤销：「某某」刚才改的图」一次撤回这一轮的改动（中间用户自己改过就不给撤）。
- 事件：`arch-changed`（widget_id）——图被改了（AI 经用户同意、或别的方框），正显示着它的画布重画。
- 代码：`wp/ui/widgets/arch.py`（方框：工具栏 + 画布 + 侧栏）、`arch_canvas.py`、`arch_panel.py`、`arch_scan.py`（不含 Qt：取数据 `arch_of`、搜索 `search`、分层排列 `layered_positions`、扫描 `scan`、合并 `merge`、后台扫描 `start` / `job` / `take`）；AI 工具 `wp/agents/panel_tools_arch.py`。
- 运行时状态：`k.runtime["arch_ui"][widget_id]`（选中、缩放、滚动位置、搜索、侧栏、撤销、“代码里没了”的标记），`k.runtime["arch_scans"]`（正在跑的扫描）。
- 测试钩子：`k.runtime["open_hook"](kind, value)`（kind = "file" / "url" / "folder"，代替真的打开）；`k.runtime["pick_hook"](kind, title)`（kind = "folder" / "file"，代替选文件 / 文件夹的对话框，`dialogs.pick_folder / pick_file` 也认它）。

## 项目架构图（2026-12-05，栏目「栏目架构图」）

- 方框种类 ProjectArch（wp/ui/widgets/arch_projects.py），存盘写成 Type="Note" + Part="ProjectArch"（C# 版读得懂）。跟着「AI 团队」里的项目走：每个项目一张图，放在方框的 `ProjectArchs[项目编号]`（`arch_scan.project_sheet`：`{"Id": "方框编号:项目编号", "Arch": 图, "AutoScanned"}`），上次看的项目记在 `ProjectId`。
- 每张图就是一个普通的 ArchView（画法、资料、扫描、撤销都一样），Ctx 里的 widget 换成那一份；扫描状态、界面状态按“方框编号:项目编号”分开放。
- 第一次看有项目文件夹、图还空着的项目：自动用项目文件夹生成一次（记 AutoScanned）；之后用上面的「用项目文件夹生成」（ProjectArchScan）更新。「AI 团队」里换团队（team-show）、项目增删改名（projects-changed）跟着变；项目删了，图先留在数据里。
- 栏目右边是一个“只能选这个项目的 AI”的聊天方框（Chat + `ProjectOnly: true`，`templates.project_chat`）：主体只列出同一栏目里项目架构图正在显示的项目的成员；架构图换项目时发 `project-arch-shown`（栏目编号, 项目编号），聊天跟着换，每个项目上次选的主体记在 `ProjectAgents`；「和它聊天」不会跳进这种方框。旧的「栏目架构图」由 `store.upgrade`（ProjectArchChatAdded）把架构图缩到 16 格、右边补上它。只放着空的普通架构图的栏目会被去掉（SingleArchSection）。
- `store.upgrade` 给每份设置补一次「栏目架构图」栏目（ProjectArchSectionAdded）。AI 的 arch_read / arch_change 多一个 project 参数；widget 也认栏目名（那个栏目里只有一张架构图时）。测试：tests/test_project_arch.py。
- 系统提示里自动带上它所在项目（和它从外面接管的项目）的图：`panel_tools_arch.project_brief`（方框、说明、挂的资料——笔记截前 200 字、文件路径（在它工作目录里的标出来）、网址——和连线；超过 `PROJECT_CHARS` 先去掉资料，再多就截断）。只读、不补字段（在引擎线程上读）。`runner.system_prompt` / `context_for`、`claude_code.role_text` 都带；测试在 tests/test_knowledge.py（mock_server 的 ARCH-ECHO）。

## 一轮最多用几次工具（2026-12-18）

- 设置里的 `MaxSteps`（默认 200，0 = 不限；以前写死 40），在「AI 项目表」下面的团队规则里调（MaxStepsBox），一律经 `runner.max_steps(k)` 取。到了就先停下，会话里记一行 `runner.steps_note`；用户回一句就接着做，插话后重新算。
- 直接接入的模型（`runner._loop`）和 Codex（`codex._Turn._tool_call`）都按“用了几次工具”算。Claude Code、外部智能体用它们自己的循环，工作台不数。
- 上级给一件事另外定次数：`delegate_task` / `send_back` 的 `max_steps`（打回时不填就和上次一样，记在 job item 的 `steps` 里），经 `run_and_wait(..., steps=)` 放在那一轮的 `live.steps` 上，`runner.steps_for(k, ctx)` 取。多给、少给都行，最多放宽到用户定的 `BOSS_STEPS_FACTOR`（5）倍（`runner.boss_steps_cap`）；对 Claude Code、外部智能体不起作用（会告诉上级）。任务那条消息记 `MaxSteps`，会话里显示出来。
- 替上级干活时被拦下：交回上级的话后面加 `runner.steps_report`，免得上级把半截的话当成做完了。测试：tests/test_steps.py（mock_server 的 CMD-LOOP）。

## 上下文：省 token（2026-12-18）

- 每次交给模型多少以前的聊天，由 AI 接入的 `Context` 定，**只在 `wp/agents/context.py` 里算**：`"lean:N"` = 只原样带最近 N 轮（一轮 = 交给它的一句话连同它的回答；正在回答的这一句另算），更早的换成「进展摘要」；`"full"` = 完整；空 = 默认（Claude Code 是 full：接着它自己的会话；直接接入的模型、Codex 是 lean:3）。外部智能体（ACP）一律不管。知识点框架本来就每轮都带，长期的东西放那里；摘要只记“在做什么、做到哪了”。
- 摘要存在主体的 `ContextSummary`，覆盖到哪条消息记在 `ContextSummaryUntil`（那条消息的 `Time`）。`context.prepare(k, agent, ai, cancel)` 在一轮开始时挑出要原样带的消息：还没整理的旧话攒到 N 轮（或超过 `BACKLOG_CHARS` 字）才整理一次——旧摘要 + 这几轮原话交给同一个 AI（`context.ask`：最低档思考、不给工具；Codex 用 `codex.simple`、Claude Code 用 `claude_code.simple`，在主体的专属空文件夹里开），会话里记一行。旧聊天很长时一轮只整理最早的一段（`CHUNK_CHARS`），剩下的这一轮照样原样带上，下一轮接着整理。整理失败、没有 `Time` 的老消息：照样原样带上，**从不悄悄丢掉没整理的话**；用户停下就真停。
- 接上的地方：`runner._loop`（`_history(agent, msgs)`）、`codex.run_turn`（注入的以前轮次）、`claude_code._turn`（选了 lean 就不 `--resume`，最近几轮由 `context.prompt_prefix` 写在话前面）。摘要由 `context.summary_section` 放进系统提示（`runner.system_prompt` / `context_for`、`claude_code.role_text`），标明只当资料用。
- Claude Code 接着自己的会话时（默认），它每用一次工具就把整个会话再发一遍；Opus 的上限是 100 万，它默认要快到上限才压缩，长会话每一步都要带二三十万 tokens。所以 `Context` 还可以是 `"compact:N"`：上下文超过 N tokens 就让它自己压缩（`context.compact_window`，经环境变量 `CLAUDE_CODE_AUTO_COMPACT_WINDOW` 交给它，它认的最小是 10 万；`claude_code.prepare_env` 设；“环境变量”一栏里也写了的取两个里小的那个——智谱、Kimi 的套餐预设按官方推荐带一行 `=1000000` / `=512000` / `=262144`，意思只是“用满上限”；选 `"full"` 时只按那里写的）。没选 = 15 万（`COMPACT_DEFAULT`）；`"full"` = 它自己原来的做法。Claude Code 算的是“窗口减去给输出留的”：15 万实际在 11.7 万左右开始压缩。测试：tests/test_context.py（mock_server 的 HUGE-CONTEXT 让它以为会话多了 13 万，`<summary>` 请求回一段假摘要；真的 claude.exe 才测得到）。
- Codex、Claude Code 自己压缩上下文时会话里记一行：Codex 的 `contextCompaction` 项 / `thread/compacted` 通知（`_Turn.compacted`，同一次只记一次），Claude Code 的 `system` / `compact_boundary`（`claude_turn._on_system`）。
- 界面：设置页 `ContextBox` / `ContextNote`（ais.py 的 `refresh_context`）；聊天框抬头 `context.describe`（“上下文：最近 3 轮 + 摘要 · 约 X 字”）；知识点栏“⋯”里 `ShowContextSummary` 打开 `ContextSummaryDialog`（只读，ForgetContextSummary 清掉）；清空会话连摘要一起清（`context.forget`）。测试：tests/test_context.py（mock_server 的 CTX-ECHO 和整理摘要的请求；有 codex.exe、claude.exe 就连模拟模型再测）。

## 什么时候压缩、派活时带多少之前的内容（2026-12-19）

- 什么时候压缩（一轮里每用一次工具都要把整段上下文再发一遍；Claude Code、Codex 自己压，直接接入的模型由工作台压，见下一条；外部智能体没有）：AI 接入里的（`context.ai_compact`：Claude Code 看 `Context`，Codex 一律 15 万，直接接入的看 AI 接入的 `CompactAt`，默认 10 万）< 主体自己的（主体的 `CompactAt`，tokens，0 = 快到上限才压缩；它用 `set_compact` 调，用户在「AI 明细」的 AgentCompactBox 定，都记 audit.log）< 上级给这一件事定的（`delegate_task` / `send_back` 的 `compact_at`，打回时不填照上次）。`runner._turn_ai` 用 `context.for_turn` 写进 AI 的副本（`CompactWindow`），`context.compact_window` 读出来：Claude Code 走环境变量 `CLAUDE_CODE_AUTO_COMPACT_WINDOW`（和“环境变量”一栏里的取小的），Codex 走 `-c model_auto_compact_token_limit=`（`codex.server_args`）。大小最少：Claude Code、Codex 10 万（`COMPACT_MIN`），直接接入的 2 万（`DIRECT_MIN`；可选的大小见 `context.choices`）。上级给的比下级认的最小值小时按最小值、告诉上级（`context.for_task`）。
- 派活时带多少之前的内容（`delegate_task` / `send_back` 的 `history`，打回时不填照上次）：`all` 照平时的；`summary` 之前的对话只给进展摘要（`context._prepare_task` 先把还没整理的都整理进去，会话里记一行）；`none` 都不带。这件事本身的来回总是带上：派活那一刻记在 job item 的 `since` 里，经 `run_and_wait(..., history=, since=)` 交给那一轮（`live.history` / `live.since`）。这一轮的选择记在 `k.runtime["context_turn"]`（`context.turn_mode`），`summary_section` 按它带不带摘要，`_execute` 结束时 `context.end_turn` 清掉。Claude Code 选了后两种：这件事不 `--resume`、单独开新会话（这件事前面的来回由 `prompt_prefix` 写在话前面），结束后**不记**新会话的编号，原来的会话接着用。外部智能体不支持（告诉上级）。
- 任务那条消息记 `History`、`CompactAt`，会话里那行小字写出来；上级那一行操作记录也写（`tools._think`）。测试：tests/test_task_context.py（mock_server 的 CMD-TELL-HIST / CMD-TELL-COMPACT / CMD-SET-COMPACT / HIST-BACK；Codex 的 HUGE-CONTEXT 让它以为这一轮多了 16 万；真的 codex.exe、claude.exe 都测）。
- 直接接入的模型一轮之内压缩（2026-12-19，`wp/agents/turn_compact.py`，`runner._loop` 里每步发送前）：估这次要带多少（上一次请求对方报的输入 + 输出，加上之后新加的消息按字数估；没报用量就整段按字数估，中日韩字一个算一个、别的 3.5 个字符一个），超过 `context.compact_window` 就把这一轮前面的往来交给同一个模型（最低档思考）写成工作摘要，接在这一轮那句话后面，原文删掉；最近一步（最后一条 assistant 和它后面的工具结果、插话）原样留着，所以 OpenAI、Claude 两种写法的工具调用和结果都还配得上。再压时旧摘要 + 之后的往来合成新的（`Squeeze.task` 记着那句话原来的内容，摘要每次整块换掉）。用户中途插的话原样留在摘要后面。模型报 413、或 400/422 说超过上下文（`turn_compact.too_long`）时马上压一次再发；没有可压的了就照常报错。压完还是大、或者整理失败，要再长出大小的四分之一才再试（`Squeeze.floor`），不会每步都压。会话里记一行。设置：「AI 接入」的 TurnCompactBox（只有直接接入的有）。测试：tests/test_turn_compact.py（mock_server 的 `mock-fat` 每个工具结果报 3 万 tokens，`mock-small` 三个工具结果就回 400，CMD-FATLOOP 数步数时把摘要里的 STEPS-SO-FAR 也算上，SUMMARY-FAILS 让整理请求回 500）。
- 派活要等多久（2026-12-19）：Claude Code 调工作台的工具（派活给下级、确认框）有一道死时限 `MCP_TOOL_TIMEOUT`（中途报进度也续不了），以前设 1 小时，下级做满 1 小时就被停掉、上级只好重派。现在 `claude_code.TOOL_WAIT_MS` = 24 小时（`CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT` 一样；要小于 2^31 毫秒，不然它的计时器会溢出；“环境变量”一栏里另写了的按那里的）。等的时候不发请求、不花 token。它真放弃了一次调用（`notifications/cancelled` 的 reason 里有 timed out / -32001）：`tool_relay` 在那一步的停止开关上记 `why`，下级停下时会话里写“上级那边等了 X，超过了它自己的等待时限（不是用户打断的）”，不再说成用户打断了上级。

- Codex 的“只读”（2026-12-19）：开会话时 `sandbox` 故意是 `read-only`、`approvalPolicy` 是 `never`，这样它自带的改文件、跑命令一律做不成，改文件只能走工作台的工具（照样过权限）。可 Codex 会在每次请求里自己加一段 `<permissions instructions>`（“sandbox_mode 是 read-only，只能读文件”），模型当成自己什么都改不了，明明有 `write_file` 也不用，反过来让用户“开放写入权限”。所以 `codex.CONFIG` 带 `include_permissions_instructions=false` 把那段去掉，`CODEX_NOTE` 里再写明 Codex 的沙箱不限制工作台的工具、以前说过“只读”的不用管。**不要**为此把 sandbox 改成 `workspace-write`：那样它自带的 apply_patch 在 `never` 下会不问就改文件。测试：tests/test_codex.py。

## 缓存和真实用量（2026-12-18）

- 缓存：DeepSeek、OpenAI 会自动缓存“和以前的请求开头完全一样”的部分，命中的按便宜得多的价格算。所以直接接入的模型、Codex 的系统提示（`runner.system_prompt`）里**只写日期**（`_today_line`），具体时间写在每句交给它的话前面（`runner.stamp`：按消息存着的 `Time` 算，`〔2026-12-18 22:26〕` 加换行，同一句话每次发出去都一样）。**不要再往系统提示里放每轮都变的东西**（几点几分、计数、状态），不然后面整段聊天记录都对不上缓存。`context_for`（外部智能体，没有逐句的时间）照旧写到分钟。省 token 模式两次整理之间聊天记录只往后加，也是为了缓存。
- 真实用量（一轮的还有 `Requests`：发了几次请求。直接接入的模型数 `usage.add` 的次数，Codex 数 tokenUsage 通知，Claude Code 用结果里的 `num_turns`；回答上那行写“共 N 次请求，平均每次 X”，看得出是会话太长还是步数太多）：`ai_client.chat` 返回 `usage`（`openai_usage` / `claude_usage` 统一成 `{"Input","Cached","Output","Reasoning"}`；Input 含命中缓存的）。OpenAI 兼容接口请求里带 `stream_options.include_usage`，对方说不认就去掉再发一次，这个地址记在 `_NO_STREAM_USAGE` 里以后不带。Codex：`thread/tokenUsage/updated` 的 total；Claude Code：结果里的 `usage`（插过话时只算最后一段）。都经 `wp/agents/usage.py` 汇总：直接接入的模型每一步 `usage.add`，Codex / Claude Code 用 `on_event("usage")` → `usage.engine`；一轮结束（`_execute` 的 finally）`usage.finish` 记到这一轮最后一条回答的 `Usage` 上、主体的 `LastUsage` 上。聊天气泡上面那行小字“这一轮用量：…”，聊天框抬头“上一轮 X tokens（缓存 Y%）”。不估算：对方没报就什么都不显示；整理进展摘要的那次请求不算在里面，一轮之内压缩时整理工作摘要的请求算在里面（`turn_compact` 里 `usage.add`）。
- 测试：tests/test_usage.py（mock_server 按“开头一样的部分算命中”模拟缓存；`mock-no-opts` 模型不认 stream_options）。

## 思考程度（2026-12-16）

- 存在 AI 接入的 `Effort`（空 = 用模型自己的默认），全部档位是 `model.EFFORTS`（low / medium / high / xhigh / max）。**哪个模型有哪几档、参数怎么写只在 `wp/connect/effort.py` 里定**（照各家官方文档）：`rule(ai)` 给出档位、默认档、没有档位的原因；`value(ai)` 是真正要发的那一档（存着的档位这个模型没有时往上找最近的）。加新模型、新平台就改 `rule`。
- 普通 API：OpenAI 兼容接口写 `reasoning_effort`，Claude 格式的接口写 `output_config.effort`（`effort.apply`）；没选就什么都不加。对方报 400 / 422 说不认时，报错后面提醒改回「默认」，不悄悄去掉再试。Codex：`turn/start` 的 `effort`（不放 ultra、persistent：派活走 AI 团队）。Claude Code：环境变量 `CLAUDE_CODE_EFFORT_LEVEL`（盖过“环境变量”一栏里写的；不用 `--effort`，旧版本不认识会直接退出）。
- 上级定档位：`delegate_task` / `send_back` 有 `effort` 参数（打回时不填就和派活时一样，记在 job item 的 `effort` 里）。`effort.for_task(ai, want)` 给出真正要用的档位和要告诉上级的话：用户自己定过的（`effort.fixed`：设置里选的、Claude Code“环境变量”里写的）永远以用户的为准；模型没有那一档就用最近的；没有档位就照平时。用 `run_and_wait(..., effort=)` 交给那一轮，在 `_loop` 里换成一份改了 `Effort` 的 AI 副本，**不改设置**；任务那条消息记 `Effort`，会话里显示出来。上级的系统提示里每位下级后面写着它能不能定、有哪几档（`effort.boss_note`）。
- 主体自己的档位（2026-12-18）：存在主体的 `Effort`。它自己用 `set_effort` 工具调（`tools.set_effort`；模型有档位、用户没在 AI 接入里固定时才有这个工具，见 `effort.can_adjust`），用户在「AI 明细」的 AgentEffortBox 里也能定、能改回去。一轮真正用哪一档由 `effort.for_turn(ai, agent, boss)` 定：AI 接入里固定的 > 上级给这一件事定的 > 主体自己的 > 模型的默认。直接接入的模型每一步现算（中途调了下一步就生效）；Codex、Claude Code 的档位在一轮开始时定，调了要到下一次开口才生效。聊天框抬头写出现在的档位。
- 思考内容带回去（`effort.replay`）：DeepSeek 官方文档要求带工具的请求里以前每一条回答都有 `reasoning_content`，说缺了会报 400（2026-12-16 实测 deepseek-flash 缺了也没报，仍照文档做）；Kimi、GLM 有就带上；别家不带。助手消息里存在 `reasoning` 这个内部字段里，不会直接发出去。
- 设置页：`EffortBox`（ais.py 的 `refresh_efforts`）只列这个模型有的档位，没有的写明原因；换模型、地址、接入类型就重新列。测试：tests/test_effort.py（真的 claude.exe、codex.exe 连模拟模型看发出去的请求；DeepSeek 用照它规矩来的小假服务）。

## 知识点框架（2026-12-06 加的，C# 版没有）

- 每个主体一份自己的知识点树，存在主体身上：`Knowledge`（`[{"Id","Title","Text","Time","Children":[...]}]`）、`KnowledgeTime`、`KnowledgeUndo`（`{"Nodes","What","Time"}`，大改前留的一份底）。清空会话不动它们。
- 权限和「项目架构图」一样直接给：`tools.definitions` 里每个主体都有 `knowledge_read` / `knowledge_change`（add / update / remove / move / organize），不用开 PanelAccess，也不弹确认框（改的只是它自己的笔记，工具里没有“看、改别人的”参数）；照样记 audit.log。读写都经 `tools.on_ui` 在界面线程上做。代码：`wp/agents/knowledge.py`。
- 系统提示（`runner.system_prompt`、`context_for`、`claude_code.role_text`）里带着现在的框架（`knowledge.brief`：超过 `PROMPT_CHARS` 只列标题），所以它每一轮都“记得”。Claude Code 和 ACP 智能体经工作台自带的通道拿到这两个工具，Codex 拿到的是 dynamicTools。
- 规范（像 skill 一样约束它，2026-12-06）：节点上的 `Rule`（用户定的）/ `Suggested`（它用 `suggest_rule` 提议的，等用户确认）。`knowledge.rules_brief` 放在系统提示最前面（紧跟“你是谁”：`runner.system_prompt` / `context_for`、`claude_code.role_text`；ACP 智能体每一句都带，见 `acp._rules`），要求动手前对照、做完自查，上级交代的和规范冲突时照规范做。规范连同下面的条目 AI 改不了、删不了、加不了、挪不走（`lock_of`），organize 必须原样保留（写一行“- 📌 标题”就行，`_sig` 比较）；只有 `user_set_rule` / `user_add_rule` / `user_edit`（知识点栏的右键菜单、「📌 写规范」AddRuleBtn）能定、能改。
- 聊天框：「📚 知识点」（KnowledgeBtn，开没开记在方框的 `ShowKnowledge`）拉开右边的 `chat_knowledge.KnowledgePanel`：编号和它看到的一样的树、选中看要点、右键复制 / 删掉、“⋯”里复制整个框架 / 恢复到上次大改之前 / 清空；「让它总结整理」（OrganizeBtn）发 `ORGANIZE_PROMPT` 给它。测试：tests/test_knowledge.py（mock_server 的 CMD-KNOW / KNOW-ECHO）。

## 会话里的附件（2026-12-04 加的，C# 版没有）

- 会话框（wp/ui/widgets/chat.py）：📎（AttachBtn，测试用 `pick_hook("files", 标题)`）、把文件拖到会话框里、Ctrl+V 粘贴截图或复制的文件，都附在下一句话上（输入框上面的 AttachChip，点 × 去掉）；带附件的话不能插话，它在干活时只能“打断并发送”（先停下再发）。
- 附件是 dict（wp/agents/attachments.py）：`{"Name","Kind":"image|text|file","Path","Mime","Size","Source"}`，跟着那条用户消息存在 `Attachments` 里。图片缩到长边 1568 像素、3.5 MB 以内另存到数据文件夹的 attachments\年-月；文字文件另存一份，发的时候附上内容；别的文件不复制，只告诉 AI 在哪里。会话里存的是路径，不是图片本身。
- 发给 AI：`runner.send(k, id, text, attachments=[...])`；`attachments.parts(atts)` 给出中性片段 `{"type":"text"}` / `{"type":"image","media_type","data"}`，ai_client 换成 OpenAI 的 image_url / Claude 的 image 块；以前消息里的图片只重发最近 `HISTORY_IMAGES` 张。Claude Code 由 `claude_code.with_attachments` 换成图片块；ACP 智能体说过 `promptCapabilities.image` 才直接收图片，不然只告诉它图片存在哪里（`acp.attachment_blocks`）。外部智能体从 `ctx.attachments` 拿附件。
- 聊天记录里图片显示成小图（AttachThumb），文件是一行名字（AttachFile），点一下用系统默认的程序打开（`open_hook`）。测试：tests/test_attachments.py（用 tools\mock_server.py 当假的 AI）。

## 关掉以后接着做（2026-12-08）

- wp/agents/resume.py：每一轮最外层的任务（用户发的话、定时任务、工作流）开始时，在主体上记 `Unfinished`（Task、From、Since、Mark）并马上存盘；正常结束（做完、出错、用户点停止、撤回）就清掉，工作台关闭时被打断的（`k.runtime["closing"]`）留着，意外退出本来就留着。
- 打开工作台（`wp.app.started` 过 1.5 秒）→ `resume.offer`：列出来问「接着做 / 不用了」。接着做 = 发一句以「【工作台重新打开了】」开头的话：原来的任务；直接接入的 AI 再附上会话里记下的、上一轮做过的操作；提醒先查清楚、做过就不能撤销的不要重复做。它正忙就隔 2 秒再看。接着做的那一轮再被打断，记录里还是最初的任务。
- 关窗口：内核的 closeEvent 先问 `wp.app.may_close`（→ `resume.ask_close`）：有 AI 在干活就问「关掉 / 不关了」。这一处在内核里，改了要重开工作台才生效。测试：tests/test_resume.py。

## 问一句的框（2026-12-09）

- `dialogs.ask` / `confirm` / `info` 用自己画的 `AskBox`，不用系统的 QMessageBox：正文在能滚动的只读框里（最高占屏幕 60%，很长的命令也折行，能选中复制），按钮一直在最下面；Esc、点右上角关掉 = 最后一个按钮；危险的问题默认是最后一个按钮。按钮 objectName 还是 AskBtn_<序号>。测试：tests/test_askbox.py（真的弹框，用定时器去点）。

## AI 回的东西不对劲时（2026-12-11）

- `ai_client.chat`：一段流式数据都没读到，就把服务器回的内容拿来说明原因（`_not_stream`），不再当成空回复；一次回整段的 OpenAI 格式照样读（`_whole_openai`）；流里是另一种接口的格式（`_check_shape`）就说接口类型选错了。`test`：连上了但一个字都没回，不算成功。401/403 里服务器说不支持你所在的地区时（OpenAI 的 unsupported_country），提示设代理（`region_hint`，模型列表也用）。
- `presets.format_hint(接口类型, 地址)`：地址的样子和接口类型对不上（OpenAI 类型配 …/anthropic、Claude 类型配 OpenAI 样子的地址），设置页用红字提示；正好是套餐地址时指名让用户选那个套餐（由 Claude Code 调用）。「获取最新模型」遇到这种对不上的直接报这句；HTTP 200 里写着的错误（智谱 {"code":…, "msg":…, "success":false}）也认得出：404 一类当作“没有提供列表”（套餐就用预设里的模型），鉴权一类当作密钥问题（`model_catalog._check_error_body`）。测试：tests/test_ai_replies.py。

## 派活时指定服务器（2026-12-27）

- 上级的系统提示里“你的直接下级”每人后面写着能用哪几台服务器、各能做到哪一步（`runner._kid_servers`）。`delegate_task` 多一个 `server`：只能选用户分配给那位下级的（`tools_team._server_choice`，不改任何权限），任务前面加「【这件事在服务器「…」上做】」，记在这一轮的 `live.server`；下级的服务器工具没写 server 时用它（`server_tools._dispatch`）；打回时照旧（job 里的 `server`）。分配服务器本身仍然只能由用户在「AI 明细」里做。测试：tests/test_server_route.py。

## 上级把服务器分给下级（2026-12-28）

- 用户不常在面板前，要让上级自己给下级分服务器跑自动化、批量检查。「AI 明细」里每个主体一个开关「允许它把服务器分给直接下级」（`CanAssignServers`，默认关），放在「🌐 服务器」那一段最下面（用户曾在服务器列表里给上级勾了服务器、却没找到原来放在“上级”那一段的开关）。开关没开时，上级的提示里写明让用户去哪里勾（`runner.SWITCH`）。开了才有 `assign_server`（`tools_team.assign_server`）：只能给直接下级；任何一台服务器都能分，包括以后新加的（用户选的“所有服务器都能分”，不要求上级自己有那台）；档位 none / read / edit / run，不能给“完全放开”，用户亲自设的它改不了；不问用户，但写进 audit.log 和下级的会话。
- AI 分的那条 grant 多记 `By`（上级的 Id）和 `Since`。`server_tools.access_of` 对带 `By` 的要求那位还是它的直接上级、开关还开着——用户关开关 / 下级换了上级 / 删掉那位上级，就跟着失效，不用另外清理。`unconfirmed`（完全放开）对带 `By` 的永远是 False。界面上在服务器名后面标「（上级「…」分的）」；用户在下拉框里改了就变成用户亲自设的（不再带 `By`）。测试：tests/test_assign_server.py。

## 下级主动向上级汇报（2026-12-28）

- 用户不常看面板：下级（尤其是跑定时巡检的）发现问题要自己报上去。有上级的主体都有 `report_to_boss`（`tools_team.report_to_boss` → `wp/agents/reports.py`）：交了就接着做，不等回复；上级闲着马上开一轮（`run_and_wait(peer=True, from_name=下级)`，会话里显示是谁报的，不当成上级交代的任务），正忙就排在上级身上的 `PendingReports`（存盘，关了也不丢，`reports.start` 打开后补交），忙完把排着的几份合成一句交；刚好被别人抢先开了一轮（RuntimeError）就放回去再等。
- 不能用的时候：正在做上级交下来的事（`ctx.from_agent` 是上级）——结果写进交回的汇报；一位上级最多积 20 份；一份最多 6000 字。说明里写“发现异常、要上级拿主意、用户让你报时才报，一切正常不要报”。测试：tests/test_report_boss.py（mock_server 的 `CMD-REPORTUP`）。

## 上级等下级时也能接新活（2026-12-28）

用户的例子：上级在等服务器 1 的助手干活，他临时让上级去服务器 2 做别的。以前上级停在“派活”这一步，插话要等下级交回才看得到，“打断并发送”又会连带下级停在半路。现在 `wp.agents.background`：派活、打回交下去以后，下级那一轮挂在一个可以断开的接头上（`run_context.Bridge`：接着时和以前一样——上级停、上级这一步被打断，下级跟着停；在下级那里点停止停的是上级整轮）。用户在上级那里插话（不是“打断并发送”）的那一刻（`LiveRun.listeners`，赶在外部智能体先停下这一步之前）接头断开：下级在后台接着做，上级这一步马上返回“它还在做，做完自动交给你”，接着就看到用户的话。后台做完（出错、被停下也算）结果走下级主动汇报那个队列（`reports.add_result`，Kind = result，存在上级身上），上级闲着马上开一轮、正忙就等它忙完；要验收的那一项随结果带着，交回那一轮放进派活记录（`run_and_wait(review_items=…)`），照样能验收、打回。只在上级做最外层那一轮时这样（它在做它上级的事时照旧等，不然结果交不回上上级）。转到后台以后上级的“停止”停不到它，要在下级自己的会话里停；工作台关掉时后台的也停下，不会接着做。正在后台的记在 k.runtime["background"]。测试：tests/test_background.py（18905 端口）。

## 做完了是谁、到哪里看（2026-12-28）

用户反映 AI 做完事后不知道是哪个窗口做完的（每小时的巡检一多，标题只写“N 件事有结果了”，右上角小字 2.5 秒就没了）。现在 `wp.ui.notify`：你正看着它的会话时照旧只有小字；别的情况右上角弹提示卡（谁、它最后说的第一句正文，点「查看」打开它的会话；你不在工作台时一直留着），并记成“有新结果”直到你在聊天方框里看到它——左边栏「🔔 N 个新结果」逐个列出，聊天方框正显示它的那个栏目名后面带「●」，聊天方框下拉里它前面有蓝点；不在工作台时标题写出每个 AI 的名字（超过 3 个写“等 N 个 AI”）。“有新结果”只放在 k.runtime 里（重新载入不丢，关掉就没了）。顺手修了：聊天方框已经做好时，「和它聊天」以前不会把它换过去。
你不在工作台时还会在 Windows 右下角弹通知（QSystemTrayIcon，点通知打开那个 AI 的会话），「设置 → 程序」最上面选三档：做完、出错都通知（默认）/ 只在出错、停下来等我决定时 / 不通知（存在 SystemNotify），可以「发一条试试」。测试用 k.runtime["system_notify"] 记下来，不真的弹。

## 外部智能体（ACP）也能用工作台的工具；接入 Grok Build（2026-12-29）

用户要接 Grok，想花订阅额度。官方的 Grok Build 命令行程序（grok）有 ACP 模式 `grok agent stdio`（docs.grok.com/build/cli/headless-scripting），所以按外部智能体接（预设「Grok Build · 套餐」：启动命令 grok、参数 agent stdio），登录由用户自己在命令行里运行一次 grok 完成，工作台不碰。按量的 xAI API 另有预设（api.grok.com，OpenAI 兼容）。
以前 ACP 智能体只有它自己的工具，派活、服务器、面板、知识点都用不了；用户主要拿 AI 做服务器巡检和派活，所以补上：
- `acp_connection.ensure_session` 开会话（session/new、session/resume）时在 mcpServers 里多放一个叫 workpanel 的服务 = 工具通道（`tool_relay.open_session(..., lasting=True)`：整个会话一个口子，连接断了、同一个主体换了会话就关）。每一段对话 `bind(ctx, step)`，结束 `unbind`；两段之间来的调用一律不做。执行照旧走 `tools.execute_full`，权限、确认框、备份、记录和别的 AI 一样。工具清单变了（分了服务器……）发 `notifications/tools/list_changed`。
- 它来请求许可时（`_on_request`），标题里完整出现交给它的工具名并提到 workpanel（会话里只有这一个 MCP 服务时光有名字也算，改文件 / 运行命令类的除外）就直接允许，记进 audit.log（`relay_tool`）；认不出来的照旧按“说不清类别的操作”问用户——宁可多问一次。Grok 怎么给 MCP 工具起标题文档没写，没用真程序验证过。
- 没有系统提示可写，所以 `acp.briefing`（团队、服务器、面板、架构图、知识点：和 Claude Code 的 role_text 同一份说明，工具名不带前缀）写在新会话第一句话前面，以后只在交给它的工具、团队、分给它的服务器、面板权限变了时再写（`_situation_key`）；用户在「服务器」栏目里正看着什么每一句都带。上级验收：还有汇报没验收就要结束时提醒它，最多 3 次。
- 插话：对方没法边做边听，照旧先请它停下这一段。它正在等工作台的工具（比如等下级）时，普通插话先等最多 1 秒（`RELAY_GRACE`），让转到后台的派活先交回结果再停；“打断并发送”马上停，正在执行的工作台工具跟着停。
- 登录：对方列出的登录方式一个个试，先试登录过的账号、要密钥的放最后（不悄悄改成按量花钱），带 `_meta.headless` 请它别弹浏览器；都不行时写清每种的原因和怎么登录（grok 有专门的说法）。启动 grok 时设 `GROK_DISABLE_AUTOUPDATER=1`（文档要求自动化时别让它自己更新）。
- 测试：tests/test_external.py 第 6b 段（tools/mock_acp.py 会像真程序那样启动工具通道、调工具；`MOCK_ACP_AUTH` / `MOCK_ACP_DEFAULT_AUTH` 指定它报的登录方式；`MOCK_ACP_DEAF=1` 学 Grok 的样子）。
- 同一天用户同意后装了真的 Grok Build 2.0.31（官方脚本，装在 ~/.grok/bin），让它连本机的模拟 AI（假密钥、GROK_HOME 放在临时文件夹）跑通了：握手、登录、开会话、经工具通道调工作台的工具、停止、打断、断开后接着会话。实测和文档不一样、已经照实测改的：
  - 登录方式叫 `grok.com`（账号）和 `xai.api_key`（有 XAI_API_KEY 时才有），不是文档写的 cached_token；它在 `_meta.defaultAuthMethodId` 里说默认用哪种（登录过账号就是账号），先试那种。没登录时请它用账号登录，它不回答也不报错，一直等——所以没有 `GROK_HOME\auth.json` 就不去试（`grok_signed_in`）。每次连上都要先登录，不然开会话报 Authentication required。还设 `NO_OPEN_BROWSER=1`（它自己认的“别开浏览器”）。没有 agentInfo，版本在 `_meta.agentVersion`。
  - 它不把 MCP 工具直接给模型，而是用 GetMcpTools / CallMcpTool；请求许可时标题是 `workpanel__工具名`、类别 other，原始输入是 `{"tool_name", "tool_input"}`；最先那条 tool_call 的标题只是 use_tool，后面才改（`relay_call` 看原始输入；对方改了说法，那一行照后来的写）。
  - 它不理会 `notifications/tools/list_changed`：交给它的工具变了，等 1 秒（`RELIST_WAIT`）它没重新取清单，就 session/close 再 session/resume（`reopen_session`），之前的对话它照样记得，工具通道重新启动。
  - 读文件、搜索和它认为只读的命令（cat、echo、type……，工作目录以外的也行）它不来问就做；写、删、会改东西的命令会来问。`GROK_PERMISSION_ASK_LOCAL_READS`、`GROK_SANDBOX` 在 Windows 上都没让它改成来问。「AI 团队」里对用 grok 的主体照实写明（`team_summaries.GROK_NOTE`）。被拒绝后它自己以 cancelled 结束这一轮，聊天里写“有操作被拒绝了”而不是“已停止”。
  - 模型接口它走 Responses（`/v1/responses`，流式），默认模型 grok-4.6。账号登录后走它自己的 CLI 通道花订阅额度——这一点没用真账号验证过。
- 「设置 → AI 接入」里启动命令是 grok 的外部智能体有「登录 Grok 账号…」（`acp.login`：在看得见的命令行窗口里跑 `grok login`，出错时停住；和 Claude Code、Codex 的登录按钮一样，工作台不经手账号密码）。找 grok 时 PATH 里没有就去 `~/.grok/bin`（`acp_connection.locate`）：刚装好时已经开着的工作台记的 PATH 还是旧的。

## 部件先放进布局再显示（2026-12-29）

用户说面板“老是有什么东西一闪就没了”。实测是工作台自己：「定时任务」列表每 30 秒刷新，每一项的两行小字在放进布局之前就 `setVisible(True)`——还没有父部件的部件一显示就单独成一个窗口（标题 Workpanel，约 0.02 秒），接着放进布局才消失。同样写法的还有布局编辑的提示、打开着知识点栏的聊天方框、左边栏「🔔 新结果」按钮，都已改成先放进布局（或建的时候就给父部件）再 setVisible。规矩：**没有父部件的部件不要先 show / setVisible(True)**。tests/test_shell.py 装了一个全局的事件过滤器（StrayWindows），整个测试里有任何部件这样冒出来就失败，并写出是哪一行代码。

## 自测

- 每一块在 `py/tests/test_<块>.py` 写不开窗口的自测：`os.environ["QT_QPA_PLATFORM"]="offscreen"`、`WORKPANEL_PY_DATA` 指到临时文件夹、`k.runtime["auto_answer"]` 代替用户点按钮。
- 模拟的服务都在源代码最外层的 `tools/`：`mock_server.py`（OpenAI / Claude 接口，还有 Codex 用的 /v1/responses）、`mock_claude.py`（假的 Claude Code）、`mock_sshd.py`（假的 SSH 服务器）、`mock_acp.py`、`mock_mcp.py`、`mock_proxy.py`。
- 绝不：连真的服务器、用真的 AI 密钥、碰 `dist`、`py-data`、用户的其他文件夹；不下载任何东西（PySide6、paramiko、requests、PySocks、cryptography 都已经装好）。
- 运行：`python py/tests/test_xxx.py`（界面库在 `%USERPROFILE%\.workpanel\py-packages`，测试脚本自己把它加进 sys.path，见 tests/test_live_reload.py）。
