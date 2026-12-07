using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

public partial class OrgDetailView
{
    void RefreshViewSummary()
    {
        var a = shown;
        if (a == null) return;
        var byRank = Store.Config.Agents.Where(x => Org.SeesByRank(a, x)).ToList();
        var others = LocalOpenNow(a)
            ? "查看会话的工具读不到上级和同级的会话。⚠ 但它对本机完全放开了，它的命令能读到工作台的设置文件，里面有所有主体的会话。"
            : "上级和同级的会话看不到。";
        ViewSummary.Text = byRank.Count > 0
            ? $"它能看自己的会话，以及下级的会话：{string.Join("、", byRank.Select(x => x.Name))}。" + others
            : "它只能看自己的会话。" + others;
    }

    void CreateSub_Changed(object sender, RoutedEventArgs e)
    {
        if (loading || shown == null) return;
        var on = CreateSubBox.IsChecked == true;
        if (shown.CanCreateSubordinates == on) return;
        shown.CanCreateSubordinates = on;
        Store.Audit(shown, $"用户{(on ? "允许" : "取消允许")}它申请新建下级", "已生效");
        Store.Save();
        RefreshTeamSummary();
    }

    /// <summary>它能不能派活、能不能新建下级：一句话说清楚。</summary>
    void RefreshTeamSummary()
    {
        var a = shown;
        if (a == null) return;
        var kids = Org.Children(a);
        var ai = Store.FindAi(a.AiId);
        var parts = new List<string>();
        if (kids.Count > 0)
            parts.Add($"它可以把任务交给直接下级：{string.Join("、", kids.Select(k => "「" + k.Name + "」"))}，下级还能再往下交，最多 {AgentTools.MaxDepth} 层。");
        if (a.CanCreateSubordinates)
            parts.Add("它可以申请新建自己的下级，每次都会先问你；新下级一开始没有任何权限，要由你来开。");
        if (ai is { IsAgent: true, IsClaudeCode: false } && (kids.Count > 0 || a.CanCreateSubordinates))
            parts.Add($"⚠ 它由外部智能体「{ai.Name}」驱动，这类 AI 目前还用不了派活和新建下级。");
        TeamSummary.Text = string.Join(" ", parts);
        TeamSummary.Visibility = parts.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    // 用“勾上 / 取消”这两个事件而不是“点击”：键盘和读屏软件切换时同样算数
    void Panel_Changed(object sender, RoutedEventArgs e)
    {
        if (loading || shown == null) return;
        var on = PanelBox.IsChecked == true;
        if (shown.PanelAccess == on) return;
        shown.PanelAccess = on;
        Store.Audit(shown, $"用户{(on ? "允许" : "取消允许")}它查看和修改面板", "已生效");
        Store.Save();
        RefreshPanelSummary();
    }

    void RefreshPanelSummary()
    {
        var a = shown;
        if (a == null) return;
        var ai = Store.FindAi(a.AiId);
        PanelSummary.Text = !a.PanelAccess
            ? (LocalOpenNow(a)
                ? "没有允许它用面板工具。⚠ 但它对本机完全放开了，它的命令能读、能改工作台自己的设置文件（里面有面板上的全部内容，也包括权限）。"
                : "默认不允许：它看不到也改不了面板上的任何内容。")
            : ai is { IsAgent: true, IsClaudeCode: false }
                ? $"已允许，但它由外部智能体「{ai.Name}」驱动，这类 AI 目前还用不了面板工具。请把这个主体换成 Claude Code 或直接接入的模型。" +
                  (LocalOpenNow(a) ? " ⚠ 不过它对本机完全放开了，它的命令能读、能改工作台自己的设置文件（里面有面板上的全部内容，也包括权限）。" : "")
                : (LocalOpenNow(a) ? "⚠ 它对本机完全放开了：它的命令能读、能改工作台自己的设置文件（包括权限）和保存的密码，不会先问你。以下只是它用面板工具时的情况：" : "") +
                  "它能看到并修改：便签、随手记、待办、工作流的步骤、栏目和方框的布局，以及服务器的名称、地址、端口、用户名。" +
                  "每一次修改都会先弹出来让你确认，改之前整份面板数据会自动备份。" +
                  "它始终改不了：任何主体的权限（包括它自己的）、密码和密钥、AI 接入、别的主体的会话。" +
                  (ai is { IsClaudeCode: false, SupportsTools: false } ? " 注意：它绑定的模型没有开“工具调用”，所以实际上用不了。" : "");
    }

    void RefreshServerSummary()
    {
        var a = shown;
        if (a == null) return;
        var granted = ServerTools.Granted(a);
        var ai = Store.FindAi(a.AiId);
        string text;
        if (Store.Config.Servers.Count == 0) text = "";
        else if (granted.Count == 0)
            text = LocalOpenNow(a)
                ? "没有给它分配服务器，它用不了服务器工具。⚠ 但它对本机完全放开了，它的命令能读到工作台保存的服务器密码和密钥，可以自己连上去。"
                : "它现在碰不到任何服务器。";
        else if (ai is { IsAgent: true, IsClaudeCode: false })
            text = $"已分配 {granted.Count} 台，但它由外部智能体「{ai.Name}」驱动，这类 AI 目前还用不了服务器工具。请把这个主体换成 Claude Code 或直接接入的模型。" +
                   (LocalOpenNow(a) ? " ⚠ 不过它对本机完全放开了，它的命令能读到工作台保存的服务器密码和密钥，可以自己连上去。" : "");
        else
        {
            var full = granted.Where(g => ServerTools.Unconfirmed(a, g.server)).Select(g => "「" + g.server.Name + "」").ToList();
            text = (LocalOpenNow(a) ? "⚠ 它对本机完全放开了：它的命令能读到工作台保存的服务器密码和密钥，可以自己连上这些服务器，不经过下面的任何确认。以下只是它用服务器工具时的情况：" : "") +
                   $"已分配 {granted.Count} 台。它可以对这些服务器做安全巡检（工作台写死的一组只读命令，不用你逐条确认，适合放进定时任务）。" +
                   (full.Count == 0 ? "改文件和运行别的命令每一次都会先弹出来让你确认，改之前原文件会备份到这台电脑上；"
                       : $"⚠ {string.Join("、", full)}已完全放开：在上面改文件、运行命令都不会再问你，直接执行（改之前原文件仍会备份到这台电脑上）。" +
                         (full.Count < granted.Count ? "其余的改文件和运行别的命令每一次都会先弹出来让你确认；" : "")) +
                   // 什么都没放开时，这一句和以前一字不差
                   (full.Count == 0 && !LocalOpenNow(a)
                       ? "服务器的密码、密钥和存密钥的文件（.ssh、.env、*.pem 等）它始终看不到。"
                       : (LocalOpenNow(a)
                             ? "工作台不会把服务器的密码、密钥交给它；"
                             : "服务器的密码、密钥它看不到；") +
                         "它的文件工具读写不了存密钥的文件（.ssh、.env、*.pem 等）" +
                         (full.Count > 0 ? "，但完全放开的服务器上它的命令拦不住。" : "。")) +
                   (granted.Any(g => g.server.HostKey.Length == 0) ? " 其中有还没连接过的服务器：要先到「服务器」栏目里点一次“连接”，由你确认它的身份，AI 才能用。" : "") +
                   (ai is { IsClaudeCode: false, SupportsTools: false } ? " 注意：它绑定的模型没有开“工具调用”，所以实际上用不了。" : "");
        }
        ServerGrantSummary.Text = text;
        ServerGrantSummary.Visibility = text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        RefreshFullLocalServerNote();
    }

    /// <summary>
    /// 本机「完全放开」下面的一句：这个勾不放开服务器工具，哪几台服务器上它用服务器工具改东西还会先问你、去哪里改。
    /// 只在本机放开了、又有还会先问的服务器时显示（外部智能体用不了服务器工具，不显示）。
    /// 它在本机的命令真能用时，要照实说：命令能读到保存的服务器密码、自己连上去，不经过这些确认（和下面服务器的说明一致）。
    /// </summary>
    void RefreshFullLocalServerNote()
    {
        var a = shown;
        var asking = a == null || !a.FullLocal || IsExternal(a) ? new() :
            ServerTools.Granted(a).Where(g => g.access >= ServerAccess.Edit && !ServerTools.Unconfirmed(a, g.server)).ToList();
        static string Names(IEnumerable<(ServerProfile server, ServerAccess access)> list) =>
            string.Join("、", list.Select(g => "「" + g.server.Name + "」"));
        var parts = new List<string>();
        if (asking.Any(g => g.access == ServerAccess.EditAndRun))
            parts.Add($"在服务器{Names(asking.Where(g => g.access == ServerAccess.EditAndRun))}上改文件、运行命令");
        if (asking.Any(g => g.access == ServerAccess.Edit))
            parts.Add($"在服务器{Names(asking.Where(g => g.access == ServerAccess.Edit))}上改文件");
        FullLocalServerNote.Text = asking.Count == 0 ? "" :
            "这个勾只放开这台电脑，不放开服务器工具：它用服务器工具" + string.Join("，", parts) + "，还是每次都会先问你" +
            (LocalOpenNow(a) ? "（不过它在本机的命令能读到工作台保存的服务器密码和密钥、自己连上去，那样就不经过这些确认，见下面服务器的说明）" : "") +
            "；要它用服务器工具时也不再问，到下面「可以使用的服务器」里逐台选最后一项「完全放开」。";
        FullLocalServerNote.Visibility = asking.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
    }

    void RefreshCodeSummary()
    {
        var a = shown;
        if (a == null) return;
        // 完全放开时，固定的几句标签也要跟着改，免得和下面的说明打架；没打开时和以前一字不差
        var ext = IsExternal(a);
        WriteAutoItem.Content = !a.FullLocal ? "可以直接修改（自动备份原文件）"
            : ext ? "可以直接修改（已完全放开：不限位置，不备份原文件）"
                  : "可以直接修改（已完全放开：不再问我，仍自动备份原文件）";
        DirLabel.Text = !a.FullLocal ? "工作目录（它只能碰这个文件夹里的东西）"
            : ext ? "工作目录（已完全放开：它来请求的操作不限于这个文件夹）"
                  : "工作目录（它的文件工具只能碰这个文件夹；已完全放开，命令不受这个限制）";
        var dir = ext ? AgentTools.ExternalWorkDir(a) : AgentTools.WorkDirOf(a);
        string text;
        if (Store.FindAi(a.AiId) is { IsClaudeCode: true } claude)
        {
            // Claude Code：能用哪些工具在启动它时就定死了，改文件和运行命令再由工作台把关
            var tools = ClaudeCode.ToolsFor(a);
            text = $"它由「{claude.Name}」（Claude Code）驱动，用 Claude Code 自己的工具干活。工作台启动它时就按上面的设置限定了范围：";
            if (tools.Count == 0)
                text += dir == null && (a.Files != CodeAccess.None || a.Commands)
                    ? "还没有选工作目录，所以它只能对话，碰不到任何文件。"
                    : "它只能对话，碰不到任何文件。";
            else
            {
                text += a.Files switch
                {
                    CodeAccess.ReadOnly => "可以查看这个文件夹里的文件，不能修改",
                    CodeAccess.WriteConfirm => "可以修改这个文件夹里的文件，每次修改你都会先看到内容，点了允许才生效，原文件会自动备份",
                    CodeAccess.WriteAuto => "可以直接修改这个文件夹里的文件，不再询问，原文件会自动备份",
                    _ => "不能读写文件"
                };
                text += a.CommandsUnconfirmed ? "；运行命令直接执行，不再问你（命令能做的事不受这个文件夹限制）。"
                    : a.Commands ? "；可以请求运行命令，每一条都要你确认（命令能做的事不受这个文件夹限制）。" : "；不能运行命令。";
                text += a.CommandsUnconfirmed
                    ? " 它的文件工具碰不到这个文件夹之外的东西和密钥类文件（.env、.pem 等），但它的命令不受这个限制。它启动时不会加载你和项目里的 Claude Code 设置文件（但它的命令能读、能改这些文件），也用不了 Claude Code 自带的联网搜索。"
                    : " 这个文件夹之外的东西和密钥类文件（.env、.pem 等）它始终碰不到。它不会读取你和项目里的 Claude Code 设置文件，也不能联网搜索。";
            }
        }
        else if (Store.FindAi(a.AiId) is { IsAgent: true } external)
        {
            // 外部智能体自己动手，工作台只能在它来“请求许可”时把关
            text = $"它由外部智能体「{external.Name}」驱动，用的是对方自己的工具。上面的设置决定它来请求许可时工作台怎么回答：" +
                   (a.Files switch
                   {
                       CodeAccess.None => "看文件、改文件一律拒绝",
                       CodeAccess.ReadOnly => "看文件允许，改文件拒绝",
                       CodeAccess.WriteConfirm => "看文件允许，改文件每次问你",
                       _ => "看文件、改文件都允许"
                   }) + (a.CommandsUnconfirmed ? "；运行命令和其他说不清类别的操作也直接允许。" : a.Commands ? "；运行命令每次问你。" : "；运行命令拒绝。") +
                   (dir != null
                       ? $" 它的工作目录是 {dir}。"
                       : $" 还没有给它选工作目录，它在工作台给它准备的专属空文件夹 {AgentTools.PrivateFolderPath(a)} 里干活。") +
                   "注意：对方不来请求许可就直接做的事，工作台拦不住，请在它自己的设置里也把权限收紧。";
        }
        else if (a.Files == CodeAccess.None && !a.Commands)
            text = "它现在碰不到你电脑上的任何文件。";
        else if (dir == null)
            text = string.IsNullOrWhiteSpace(a.WorkDir)
                ? "还没有选工作目录，所以它仍然碰不到任何文件。"
                : "这个文件夹不存在，所以它仍然碰不到任何文件。";
        else
        {
            text = a.Files switch
            {
                CodeAccess.ReadOnly => "它可以查看这个文件夹里的文件，但不能修改。",
                CodeAccess.WriteConfirm => "它可以修改这个文件夹里的文件；每次修改你都会先看到内容，点了允许才生效，原文件会自动备份。",
                CodeAccess.WriteAuto => "它可以直接修改这个文件夹里的文件，不再询问；原文件会自动备份到工作台的 backups 文件夹。",
                _ => "它不能读写文件。"
            };
            if (a.CommandsUnconfirmed) text += " 它运行命令也直接执行，不再问你。注意：命令能做的事不受这个文件夹限制。";
            else if (a.Commands) text += " 它还可以请求运行命令，每一条都要你确认。注意：命令能做的事不受这个文件夹限制。";
            text += a.CommandsUnconfirmed
                ? " 它的文件工具碰不到密钥类文件（.env、.pem 等）和这个文件夹之外的东西，但它的命令不受这个限制。"
                : " 密钥类文件（.env、.pem 等）和这个文件夹之外的东西，它始终碰不到。";
        }

        // 按项目文件夹自动填的工作目录：外部智能体不用它（填上就等于给了它），要用户自己选过才算
        if (ext && a.WorkDirFromProject && AgentTools.WorkDirOf(a) != null)
            text += " 这里的工作目录是新建它时按项目文件夹自动填的：它由外部智能体驱动，不会用这个文件夹，仍在给它的专属文件夹里干活。要让它在这个文件夹里干活，点「选择…」自己选一下。";
        // 外部智能体的工作目录（或给它的专属文件夹）和工作台自己的文件夹重叠：它会拒绝开工（和 Acp 开会话前的检查一样）
        if (IsExternal(a) && ExternalClash(a) is { } clash)
            text += dir != null && AgentTools.FencedFolders().Any(f => !AgentTools.IsPrivateFence(f) && AgentTools.IsUnder(f.path, dir))
                ? " ⚠ 这个文件夹里包含工作台自己的数据和程序文件夹。它由外部智能体驱动，工作台挡不住它读那里的文件，所以它会拒绝开工：请换一个文件夹。"
                : $" ⚠ {clash}。它由外部智能体驱动，工作台挡不住它读那里的文件，所以它会拒绝开工：" + (dir == null ? "请给它选一个工作目录。" : "请换一个文件夹。");
        // 工作目录把工作台自己的文件夹也包了进去（比如选了工作台的根目录）
        else if (!IsExternal(a) && dir != null && a.Files >= CodeAccess.ReadOnly &&
                 AgentTools.FencedFolders().Any(f => !AgentTools.IsPrivateFence(f) && AgentTools.IsUnder(f.path, dir)))
            text += (a.CommandsUnconfirmed
                      ? " 这个文件夹里包含工作台自己的数据文件夹和程序文件夹：它的文件工具碰不到那两处（还有服务器的密钥文件），但它的命令拦不住。"
                      : " 这个文件夹里包含工作台自己的数据文件夹和程序文件夹，那两处（还有服务器的密钥文件）它照样碰不到。") +
                  (SourceCode.Dir() is { } src && AgentTools.IsUnder(src, dir)
                      ? " 工作台的源代码在里面，" + (a.Files switch
                        {
                            CodeAccess.ReadOnly => "它能看，不能改。",
                            CodeAccess.WriteConfirm => "它能看，改的话每次先问你",
                            _ => "它能看，也能直接改、不会先问你（包括检查权限的代码）"
                        }) + (a.Files == CodeAccess.ReadOnly ? ""
                            : a.CommandsUnconfirmed
                            ? "；它的命令还能自己编译、替换或运行改过的程序，不一定等你在「设置 → 程序」里点“编译并换上”。"
                            : "；改完要你在「设置 → 程序」里点“编译并换上”才生效。")
                      : "");

        // 完全放开：放在最前面说，并且说清楚它的命令能碰到什么
        if (a.FullLocal)
            text = "⚠ 已完全放开本机权限：" +
                   (IsExternal(a)
                       ? LocalOpenNow(a)
                           ? "它由外部智能体驱动，它来请求的任何操作（看文件、改文件、删文件、运行命令、联网等）工作台都直接允许，不限位置，也不备份原文件；" +
                             "它能做到你自己在这台电脑上能做的一切（包括工作台自己的设置和保存的密钥）。"
                           : "它由外部智能体驱动，它来请求的任何操作工作台都会直接允许，不限位置，也不备份原文件。" +
                             $"不过{ExternalClash(a)}，它会拒绝开工，所以现在什么也做不了；" + (dir == null ? "给它选一个工作目录后才生效。" : "换一个文件夹后才生效。")
                       : !LocalOpenNow(a)
                           ? "改文件、运行命令都不会再问你。" + (AgentTools.WorkDirOf(a) == null ? "不过还没有选好工作目录" : "不过它绑定的模型没有开“工具调用”") +
                             "，所以现在仍然碰不到文件、也运行不了命令。"
                           : "改文件、运行命令都不会再问你。它的命令能做到你自己在这台电脑上能做的一切（包括工作台自己的设置和保存的密钥），工作台只拦得住它的文件工具。") +
                   " " + text;

        CodeSummary.Text = text;
    }

    void Parent_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || shown == null || ParentBox.SelectedItem is not ParentChoice choice) return;
        var boss = Org.Find(choice.Id);
        if (choice.Id == shown.ParentId || (choice.Id.Length > 0 && boss == null)) return;
        Say(focus.ChangeParent(shown, boss));      // 和画布上连线一样：记下来可以撤销（「AI 团队层级」下面的「撤销」），并说清楚改了什么
    }

    void Code_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || shown == null || CodeBox.SelectedIndex < 0 || shown.FullLocal) return;
        shown.CodeAccess = (CodeAccess)CodeBox.SelectedIndex;
        Store.Audit(shown, "用户调整了文件权限", CodeBox.SelectedIndex.ToString());
        Store.Save();
    }

    // 用“勾上 / 取消”这两个事件而不是绑定：完全放开时这里显示的是实际生效的值，不能反写回去
    void Cmd_Changed(object sender, RoutedEventArgs e)
    {
        if (loading || shown == null || shown.FullLocal) return;
        var on = CmdBox.IsChecked == true;
        if (shown.AllowCommands == on) return;
        shown.AllowCommands = on;        // 和以前的绑定一样：不另记一行、不马上存盘（之后存盘或关窗口时存）
    }

    /// <summary>把它对一台服务器的权限设成下拉框里的第 index 项（最后一项是“完全放开”），存盘并记下来。</summary>
    void SetServerLevel(Agent a, ServerProfile server, int index)
    {
        var access = index == FullLevel ? ServerAccess.EditAndRun : (ServerAccess)index;
        a.Servers.RemoveAll(g => g.ServerId == server.Id);
        if (access != ServerAccess.None) a.Servers.Add(new ServerGrant { ServerId = server.Id, Access = access, NoConfirm = index == FullLevel });
        Store.Audit(a, $"用户把它对服务器「{server.Name}」的权限设为“{ServerTools.AccessText(a, server)}”", "已生效");
        Store.Save();
        RefreshServerSummary();
        OrgFocus.RaiseGrantsChanged(this, a);      // 层级里方框上的“完全放开”标记、别处的明细跟着变
    }

    void FullLocal_Changed(object sender, RoutedEventArgs e)
    {
        if (loading || shown == null) return;
        var a = shown;
        var on = FullLocalBox.IsChecked == true;
        if (a.FullLocal == on) return;
        if (!on)
        {
            a.FullLocal = false;        // 会触发重画方框和刷新右边（见 Agent_Changed）
            Store.Audit(a, "用户关掉了本机的完全放开", "已生效");
            Store.Save();
            return;
        }

        // 打开之前先把后果讲清楚：先把勾去掉，用户在提示框里点了“确定”才真的打开。
        // 提示框等这次点击处理完再弹，不在勾选框自己的事件里套一个对话框。
        loading = true;
        FullLocalBox.IsChecked = false;
        loading = false;
        Dispatcher.BeginInvoke(() =>
        {
            if (shown != a || a.FullLocal || !Store.Config.Agents.Contains(a)) return;
            if (!ConfirmFullLocal(a)) return;
            a.FullLocal = true;
            Store.Audit(a, "用户对它完全放开了本机权限（改文件、运行命令都不再询问）", "已生效");
            Store.Save();
        });
    }

    /// <summary>打开本机的“完全放开”之前，把后果讲清楚。返回 true 表示用户确定要放开。</summary>
    bool ConfirmFullLocal(Agent a)
    {
        var external = IsExternal(a);
        return MessageBox.Show(Window.GetWindow(this),
                $"确定要对「{a.Name}」完全放开本机权限吗？\n\n" +
                "打开后：\n" +
                (external
                    ? "· 它由外部智能体驱动，用的是它自己的工具。它来请求许可时，看文件、改文件、删文件、运行命令，以及联网、切换模式这类说不清类别的操作，工作台一律直接允许，不再问你；不限于工作目录，也不会备份原文件。\n"
                    : "· 它改工作目录里的文件不再问你，直接生效（改之前仍会自动备份）；\n" +
                      "· 它运行命令不再逐条问你，直接执行。\n") +
                (external
                    ? "· 「可以使用的服务器」里的设置对这类 AI 不起作用（它用不了工作台的服务器工具），但它能读到工作台保存的服务器密码和密钥，可以自己连上服务器，工作台拦不住。\n\n"
                    : "· 这个勾不放开服务器工具：它用服务器工具在服务器上改文件、运行命令，仍按「可以使用的服务器」里逐台的设置先问你。" +
                      "但它的命令能读到工作台保存的服务器密码和密钥，可以自己连上服务器，不经过那些确认。\n\n") +
                "请先想清楚：\n" +
                "· 命令不受工作目录限制。你自己在这台电脑上能做的事它都能做：删文件、装软件、读到电脑上保存的各种登录信息和密钥，甚至改工作台自己的设置和权限。" +
                (external ? "工作台对它的任何操作都拦不住。\n" : "工作台只拦得住它的文件工具，拦不住命令。\n") +
                "· 它看到的内容会发给驱动它的 AI 服务。\n" +
                "· 它读到的内容（文件、网页、外部服务的结果、下级的回复）里如果藏着别人写的指令，它可能照着去做，而且不会再有确认框让你拦下来。\n" +
                "· 它的上级派给它的活、定时任务里的活，它也会不问你直接做。\n\n" +
                "只给你信得过的主体、并且只在它不会读到来路不明的内容时打开，随时可以回到这里关掉。",
                "完全放开本机权限", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) == MessageBoxResult.OK;
    }

    /// <summary>选“完全放开”一台服务器之前，把后果讲清楚。返回 true 表示用户确定要放开。</summary>
    bool ConfirmFullServer(Agent a, ServerProfile server) =>
        MessageBox.Show(Window.GetWindow(this),
            $"确定要对「{a.Name}」完全放开服务器「{server.Name}」吗？\n\n" +
            "打开后它在这台服务器上改文件、运行命令都不再问你，直接执行（改文件前仍会把原文件备份到这台电脑上）。\n\n" +
            "请先想清楚：\n" +
            $"· 命令以账号 {server.User} 的身份执行，这个账号能做的事它都能做，包括删除数据、停掉服务、改防火墙和登录设置。\n" +
            "· 它的文件工具仍然不读写 .ssh、.env、*.pem 这类文件，但命令拦不住。\n" +
            "· 服务器的身份指纹仍然只能由你确认。\n" +
            "· 它读到的服务器日志、文件内容里如果藏着别人写的指令，它可能照着去做，而且不会再有确认框让你拦下来。\n" +
            "· 它的上级派给它的活、定时任务里的活，它也会不问你直接做。\n\n" +
            "只给你信得过的主体、并且只在它不会读到来路不明的内容时打开，随时可以改回去。",
            "完全放开服务器", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) == MessageBoxResult.OK;

    /// <summary>服务器下拉框里“完全放开”是第几项（排在四档权限后面）。</summary>
    const int FullLevel = 4;

    /// <summary>由外部智能体（DSH 这类 ACP 程序）驱动：用的是对方自己的工具，工作台只能在它来请求许可时回答。</summary>
    static bool IsExternal(Agent a) => Store.FindAi(a.AiId) is { IsAgent: true, IsClaudeCode: false };

    /// <summary>
    /// 本机的完全放开此刻真的起作用：直接接入的模型和 Claude Code 要有工作目录才有文件和命令工具（直接接入的模型还要开了“工具调用”）；
    /// 外部智能体不需要工作目录，但工作目录和工作台自己的文件夹重叠时它根本不开工。
    /// </summary>
    static bool LocalOpenNow(Agent a) => a.FullLocal && (IsExternal(a)
        ? !ExternalRefuses(a)
        : AgentTools.WorkDirOf(a) != null && Store.FindAi(a.AiId) is not { IsClaudeCode: false, SupportsTools: false });

    /// <summary>外部智能体的工作目录（没选时是给它的专属文件夹）和工作台自己的文件夹重叠：它会拒绝开工（和 Acp 开会话前的检查一样）。</summary>
    static bool ExternalRefuses(Agent a) => ExternalClash(a) != null;

    /// <summary>外部智能体为什么会拒绝开工，半句话（接在“不过”之类的词后面）；不会拒绝时是 null。</summary>
    static string ExternalClash(Agent a)
    {
        if (!IsExternal(a)) return null;
        var dir = AgentTools.ExternalWorkDir(a);
        if (AgentTools.FenceClash(a, dir ?? AgentTools.PrivateFolderPath(a)) is not { } fence) return null;
        return dir == null ? "工作台给它准备的专属文件夹落在了工作台自己的数据或程序文件夹里"
            : AgentTools.IsPrivateFence(fence) ? "它的工作目录和工作台给各个主体准备的专属文件夹重叠"
            : "它的工作目录和工作台自己的数据或程序文件夹重叠";
    }

    void Browse_Click(object sender, RoutedEventArgs e)
    {
        if (shown == null) return;
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = $"选择「{shown.Name}」可以访问的文件夹" };
        if (dialog.ShowDialog(Window.GetWindow(this)) == true)
        {
            shown.WorkDir = dialog.FolderName;
            shown.WorkDirFromProject = false;        // 用户自己选的
            Store.Save();
        }
    }

    void Chat_Click(object sender, RoutedEventArgs e)
    {
        if (shown != null) AppEvents.RaiseChatWith(shown);
    }
}
