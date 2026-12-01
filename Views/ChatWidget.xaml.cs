using System.ComponentModel;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace Workpanel.Views;

/// <summary>
/// AI 聊天方框：选哪个主体，就显示并延续哪个主体的会话。
/// 会话属于主体本身，所以在别的栏目里再放一个聊天方框、选同一个主体，看到的是同一份记录。
/// </summary>
public partial class ChatWidget : UserControl
{
    readonly Widget widget;
    Agent current;
    bool follow = true;

    public ChatWidget(Widget w)
    {
        InitializeComponent();
        widget = w;
        DataContext = w;
        AgentBox.ItemsSource = Store.Config.Agents;

        // 气泡里的文本框会吃掉滚轮事件，这里统一交给外层滚动。
        Scroll.PreviewMouseWheel += (_, e) =>
        {
            Scroll.ScrollToVerticalOffset(Scroll.VerticalOffset - e.Delta);
            e.Handled = true;
        };

        // “显示思考”是全局的开关：每个聊天方框上都有，一处改了，别处跟着变
        void SyncThinking() => ThinkingToggle.IsChecked = Store.Config.ShowThinking;
        Loaded += (_, _) => { SyncThinking(); Store.ShowThinkingChanged += SyncThinking; };
        Unloaded += (_, _) => Store.ShowThinkingChanged -= SyncThinking;

        Loaded += (_, _) =>
        {
            // 还没选过，或选中的主体已被删除：默认选第一个没有上级的主体。
            if (Org.Find(widget.AgentId) == null)
                widget.AgentId = (Store.Config.Agents.FirstOrDefault(a => Org.Parent(a) == null)
                                  ?? Store.Config.Agents.FirstOrDefault())?.Id ?? "";
            Show(Org.Find(widget.AgentId));
            Scroll.ScrollToEnd();
        };
        Unloaded += (_, _) => Detach();
    }

    void Agent_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (IsLoaded) Show(AgentBox.SelectedItem as Agent);
    }

    void Detach()
    {
        if (current == null) return;
        current.PropertyChanged -= Agent_PropertyChanged;
        current.Messages.CollectionChanged -= Messages_Changed;
    }

    /// <summary>切换到某个主体：调出它的会话。</summary>
    void Show(Agent agent)
    {
        Detach();
        current = agent;
        List.ItemsSource = agent?.Messages;
        if (agent != null)
        {
            agent.PropertyChanged += Agent_PropertyChanged;
            agent.Messages.CollectionChanged += Messages_Changed;
        }
        follow = true;
        Refresh();
        Scroll.ScrollToEnd();
    }

    void Messages_Changed(object sender, System.Collections.Specialized.NotifyCollectionChangedEventArgs e) => Refresh();

    void Agent_PropertyChanged(object sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(Agent.IsBusy) or nameof(Agent.AiId) or nameof(Agent.ParentId)) Refresh();
    }

    void Refresh()
    {
        if (current == null)
        {
            Info.Text = "";
            Empty.Text = "还没有 AI 主体。请到「AI 团队」里新建一个。";
            Empty.Visibility = Visibility.Visible;
            SendBtn.IsEnabled = false;
            SteerBtn.Visibility = Visibility.Collapsed;
            return;
        }

        var ai = Store.FindAi(current.AiId);
        var boss = Org.Parent(current);
        Info.Text = (ai == null ? "还没有绑定 AI"
                     : ai.Problem.Length > 0 ? $"⚠ {ai.Name} {ai.Problem}，请到「设置」补上"
                     : ai.IsClaudeCode ? $"由 Claude Code（{ai.Name}）驱动"
                     : ai.IsAgent ? $"由外部智能体 {ai.Name} 驱动"
                     : $"由 {ai.Name} 驱动") +
                    (boss != null ? $" · 上级：{boss.Name}" : "") +
                    (current.IsBusy ? " · 正在处理…" : "");
        SendBtn.IsEnabled = true;
        RefreshButtons();
        Empty.Text = $"这是「{current.Name}」的会话，现在还是空的。\n在下面输入内容开始。";
        Empty.Visibility = current.Messages.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    const string SteerTip = "不让它停下：等它做完手头这一步（比如正在跑的命令），就把这句话交给它，它会按你说的调整接下来要做的事。直接按 Enter 也是插话。";
    const string ExternalSteerTip = "外部智能体没法边做边听：会先请它停下手头这一步，再把这句话交给它，之前做过的它都记得。直接按 Enter 也是插话。";
    const string InterruptTip = "马上停下手头的事（正在跑的命令会被终止，开着的确认框按拒绝算），再按这句话接着做。之前做过的它都记得。";
    const string IdleInputTip = "Enter 发送，Shift + Enter 换行";

    /// <summary>
    /// 按钮跟着状态变：没在干活时是“发送”。在干活时，输入框空着是“停止”，写了字就是“打断并发送”，
    /// 旁边多一个“插话”（不让它停下）。
    /// </summary>
    void RefreshButtons()
    {
        if (current == null) return;
        var busy = current.IsBusy;
        var typed = Input.Text.Trim().Length > 0;
        SendBtn.Content = !busy ? "发送" : typed ? "打断并发送" : "停止";
        SendBtn.ToolTip = !busy ? null : typed ? InterruptTip
            : AgentRunner.StopsBoss(current) ? "停下这一轮。它在做上级交下来的事：上级的整轮（连同其他下级）也会一起停下"
            : "停下这一轮（连同它交给下级的部分）";
        SteerBtn.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
        SteerBtn.IsEnabled = typed;
        var external = Store.FindAi(current.AiId) is { IsClaudeCode: false, IsAgent: true };
        SteerBtn.ToolTip = external ? ExternalSteerTip : SteerTip;
        Input.ToolTip = !busy ? IdleInputTip
            : external ? "它正在处理：Enter 插话（外部智能体会先停下手头这一步，再听你说），Shift + Enter 换行"
            : "它正在处理：Enter 插话（不让它停下，做完手头这一步就交给它），Shift + Enter 换行";
    }

    void Input_TextChanged(object sender, TextChangedEventArgs e) => RefreshButtons();

    // 停在底部时跟着新内容滚动；用户往上翻了就不打扰。
    void Scroll_Changed(object sender, ScrollChangedEventArgs e)
    {
        if (e.ExtentHeightChange == 0)
            follow = Scroll.VerticalOffset >= Scroll.ScrollableHeight - 30;
        else if (follow)
            Scroll.ScrollToVerticalOffset(Scroll.ExtentHeight);
    }

    void Input_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter && Keyboard.Modifiers == ModifierKeys.None)
        {
            e.Handled = true;
            if (current is { IsBusy: true }) Steer(interrupt: false);
            else Send();
        }
    }

    void Send_Click(object sender, RoutedEventArgs e)
    {
        if (current is { IsBusy: true })
        {
            // 空着是“停止”，写了字是“打断并发送”。插不进话（它正在停下）时什么也不停：
            // 它可能是被上级的打断带停的下级，这时按“停止”会把上级的整轮都停掉
            if (Input.Text.Trim().Length == 0) AgentRunner.Stop(current);
            else Steer(interrupt: true);
        }
        else Send();
    }

    void Steer_Click(object sender, RoutedEventArgs e) => Steer(interrupt: false);

    /// <summary>它在干活时插话：话交给正在进行的这一轮（见 AgentRunner.Steer）。交出去了就清空输入框。</summary>
    bool Steer(bool interrupt)
    {
        var agent = current;
        var text = Input.Text.Trim();
        if (agent == null || text.Length == 0) return false;
        if (!AgentRunner.Steer(agent, text, interrupt))
        {
            // 它正在停下：话留在输入框里，等它停下再发
            const string hint = " · 它正在停下，这句话还没发出去，等它停下后再发送";
            if (!Info.Text.EndsWith(hint)) Info.Text += hint;
            return false;
        }
        Input.Clear();
        follow = true;
        return true;
    }

    async void Send()
    {
        var agent = current;
        var text = Input.Text.Trim();
        if (agent == null || agent.IsBusy || text.Length == 0) return;

        if (Store.FindAi(agent.AiId) == null)
        {
            MessageBox.Show("还没有可用的 AI。请点击左下角的「设置」绑定至少一个 AI。", "需要先绑定 AI",
                MessageBoxButton.OK, MessageBoxImage.Information);
            return;
        }

        Input.Clear();
        follow = true;
        try
        {
            await AgentRunner.RunAsync(agent, text);
        }
        catch
        {
            // 出错或被停止的原因已经写进会话里了，这里不用再弹窗。
        }
    }

    void Thinking_Changed(object sender, RoutedEventArgs e)
    {
        if (IsLoaded) Store.SetShowThinking(ThinkingToggle.IsChecked == true);
    }

    void Clear_Click(object sender, RoutedEventArgs e)
    {
        if (current == null || current.IsBusy || current.Messages.Count == 0) return;
        if (MessageBox.Show($"确定清空「{current.Name}」的全部会话吗？清空后它会忘记之前聊过的内容，无法恢复。", "清空会话",
                MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        current.Messages.Clear();
        current.AcpSessionId = "";      // 由外部智能体驱动时，让对方那边也从头开始，否则它还记得
        Store.Save();
    }

    /// <summary>弹出一个小菜单，勾选当前主体额外可以查看哪些主体的会话。</summary>
    void Grant_Click(object sender, RoutedEventArgs e)
    {
        if (current == null) return;
        var agent = current;
        var menu = new ContextMenu { PlacementTarget = GrantBtn, Placement = System.Windows.Controls.Primitives.PlacementMode.Bottom };
        menu.Items.Add(new MenuItem { Header = $"允许「{agent.Name}」查看这些主体的会话：", IsEnabled = false });
        menu.Items.Add(new Separator());

        var others = Store.Config.Agents.Where(a => a != agent).ToList();
        if (others.Count == 0) menu.Items.Add(new MenuItem { Header = "（没有其他主体）", IsEnabled = false });

        foreach (var other in others)
        {
            var byRank = Org.SeesByRank(agent, other);
            var item = new MenuItem
            {
                Header = other.Name + (byRank ? "（它的下级，本来就能看）" : ""),
                IsCheckable = true,
                IsChecked = byRank || agent.ExtraViewIds.Contains(other.Id),
                IsEnabled = !byRank,
                StaysOpenOnClick = true
            };
            item.Click += (_, _) =>
            {
                if (item.IsChecked) { if (!agent.ExtraViewIds.Contains(other.Id)) agent.ExtraViewIds.Add(other.Id); }
                else agent.ExtraViewIds.Remove(other.Id);
                Store.Audit(agent, $"用户{(item.IsChecked ? "授权" : "取消授权")}查看「{other.Name}」的会话", "已生效");
                Store.Save();
            };
            menu.Items.Add(item);
        }
        menu.IsOpen = true;
    }
}
