using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

public partial class OrgDetailView
{
    void RefreshDetail()
    {
        var a = shown;
        Detail.Visibility = a == null ? Visibility.Collapsed : Visibility.Visible;
        NoSelection.Visibility = a == null ? Visibility.Visible : Visibility.Collapsed;
        DeleteAgentBtn.ToolTip = a != null && Org.Children(a).Count > 0
            ? "删除它，它的下级交给它的上级。要连同下级一起删，在「AI 团队层级」里右键它。" : null;
        RefreshPick();
        if (a == null) { Detail.DataContext = null; return; }

        loading = true;
        Detail.DataContext = a;
        if (nameFor != a) { nameFor = a; nameBefore = a.Name; }      // 同一个主体刷新时不动：正在改的名字还要能退回去

        // 所属项目：总监和项目总管不能在这里挪（总管跟着整个项目走）
        var projects = new List<ParentChoice> { new("", "（不属于任何项目，在最上层）") };
        projects.AddRange(Projects.TreeOrder().Select(p => new ParentChoice(p.Id, Projects.PathName(p))));
        ProjectBox.ItemsSource = projects;
        ProjectBox.SelectedItem = projects.FirstOrDefault(c => c.Id == a.ProjectId) ?? projects[0];
        var ledProject = Projects.LedBy(a);
        ProjectBox.IsEnabled = ledProject == null && !Projects.IsDirector(a) && Projects.All.Count > 0;
        ProjectNote.Text = Projects.IsDirector(a) ? "它是总监，在最上层，不属于任何项目。"
            : ledProject != null ? $"它是项目「{ledProject.Name}」的总管：要挪就挪整个项目（在「AI 项目表」里改那个项目「放在哪里」，或者右键它选「转移」）。"
            : Projects.All.Count == 0 ? "还没有项目。在「AI 项目表」里点「＋ 新建项目…」就能建一个。"
            : "";
        ProjectNote.Visibility = ProjectNote.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

        // 上级的候选：不能选自己，也不能选自己的下级（否则会形成循环）；只能选同一个项目里的人。项目总管的上级跟着项目走
        var choices = new List<ParentChoice> { new("", "（没有上级，直接对我负责）") };
        choices.AddRange(Store.Config.Agents.Where(x => x.Id == a.ParentId || Projects.LinkProblem(x, a) == null).Select(x => new ParentChoice(x.Id, x.Name)));
        ParentBox.ItemsSource = choices;
        ParentBox.SelectedItem = choices.FirstOrDefault(c => c.Id == a.ParentId) ?? choices[0];
        ParentBox.IsEnabled = ledProject == null && !Projects.IsDirector(a);

        // 完全放开时，文件和命令两项按最高一档显示并锁住；关掉后回到原来选的（存着的值没动过）
        CodeBox.SelectedIndex = (int)a.Files;
        CodeBox.IsEnabled = !a.FullLocal;
        CmdBox.IsChecked = a.Commands;
        CmdBox.IsEnabled = !a.FullLocal;
        CmdBox.Content = a.FullLocal ? "允许它运行命令（已完全放开本机：直接执行，不再问我）" : "允许它请求运行命令（每条都要我确认）";
        FullLocalBox.IsChecked = a.FullLocal;

        var byRank = Store.Config.Agents.Where(x => Org.SeesByRank(a, x)).ToList();
        RefreshViewSummary();

        GrantList.Children.Clear();
        var others = Store.Config.Agents.Where(x => x != a && !byRank.Contains(x)).ToList();
        if (others.Count == 0)
            GrantList.Children.Add(new TextBlock { Text = "（没有其他主体）", Foreground = (Brush)FindResource("SubBrush"), FontSize = 12 });
        foreach (var other in others)
        {
            var box = new CheckBox
            {
                Content = other.Name + (Projects.Of(other) is { } op ? $"（{op.Name}）" : ""), Margin = new Thickness(0, 2, 0, 3),
                IsChecked = a.ExtraViewIds.Contains(other.Id)
            };
            box.Click += (_, _) =>
            {
                var on = box.IsChecked == true;
                if (on) { if (!a.ExtraViewIds.Contains(other.Id)) a.ExtraViewIds.Add(other.Id); }
                else a.ExtraViewIds.Remove(other.Id);
                Store.Audit(a, $"用户{(on ? "授权" : "取消授权")}查看「{other.Name}」的会话", "已生效");
                Store.Save();
            };
            GrantList.Children.Add(box);
        }

        McpList.Children.Clear();
        if (Store.Config.McpServers.Count == 0)
            McpList.Children.Add(new TextBlock { Text = "（还没有添加任何 MCP 服务）", Foreground = (Brush)FindResource("SubBrush"), FontSize = 12 });
        foreach (var server in Store.Config.McpServers)
        {
            var box = new CheckBox
            {
                Content = server.Name + (server.Enabled ? "" : "（已停用）") + (server.AutoApprove ? "" : " · 每次调用都会问你"),
                Margin = new Thickness(0, 2, 0, 3),
                IsChecked = a.McpServerIds.Contains(server.Id),
                ToolTip = server.Summary
            };
            box.Click += (_, _) =>
            {
                var on = box.IsChecked == true;
                if (on) { if (!a.McpServerIds.Contains(server.Id)) a.McpServerIds.Add(server.Id); }
                else a.McpServerIds.Remove(server.Id);
                Store.Audit(a, $"用户{(on ? "授权" : "取消授权")}使用 MCP 服务「{server.Name}」", "已生效");
                Store.Save();
            };
            McpList.Children.Add(box);
        }

        // 分配给它的服务器：每台一个下拉框，选它能做到哪一步
        ServerGrantList.Children.Clear();
        if (Store.Config.Servers.Count == 0)
            ServerGrantList.Children.Add(new TextBlock { Text = "（还没有添加服务器）", Foreground = (Brush)FindResource("SubBrush"), FontSize = 12 });
        var row = 0;
        foreach (var server in Store.Config.Servers)
        {
            var choice = new ComboBox { Margin = new Thickness(0, 3, 0, 8), ToolTip = server.Summary };
            foreach (var level in new[] { "不能用", "只能查看（用量、目录、文件内容、安全巡检）", "可以改文件（每次都先问我）", "可以改文件、运行命令（每次都先问我）",
                         "完全放开：改文件、运行命令都直接做，不再问我" })
                choice.Items.Add(level);
            int Level() => ServerTools.Unconfirmed(a, server) ? FullLevel : (int)ServerTools.AccessOf(a, server);
            choice.SelectedIndex = Level();
            System.Windows.Automation.AutomationProperties.SetAutomationId(choice, "SrvGrant" + row++);
            System.Windows.Automation.AutomationProperties.SetName(choice, server.Name);
            choice.SelectionChanged += (_, _) =>
            {
                var index = Math.Clamp(choice.SelectedIndex, 0, FullLevel);
                if (loading || index == Level()) return;
                if (index != FullLevel) { SetServerLevel(a, server, index); return; }

                // 完全放开之前先把后果讲清楚：先退回原来那一档，用户在提示框里点了“确定”才真的放开。
                // 提示框等这次选择处理完再弹，不在下拉框自己的事件里套一个对话框。
                loading = true;
                choice.SelectedIndex = Level();
                loading = false;
                Dispatcher.BeginInvoke(() =>
                {
                    if (shown != a || Level() == FullLevel || !Store.Config.Servers.Contains(server)) return;
                    if (!ConfirmFullServer(a, server)) return;
                    SetServerLevel(a, server, FullLevel);
                    RefreshDetail();        // 下拉框重新按存好的那一档显示
                });
            };
            ServerGrantList.Children.Add(new TextBlock { Text = server.Name, ToolTip = server.Summary });
            ServerGrantList.Children.Add(choice);
        }
        RefreshServerSummary();
        PanelBox.IsChecked = a.PanelAccess;
        RefreshPanelSummary();
        CreateSubBox.IsChecked = a.CanCreateSubordinates;
        RefreshTeamSummary();

        RefreshCodeSummary();
        loading = false;
    }
}
