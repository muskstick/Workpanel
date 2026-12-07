using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

public partial class SettingsView : UserControl
{
    const string AccountIntro =
        "用的是 Anthropic 官方的 Claude Code 程序和你的 Claude 账号（订阅），不需要 API 密钥。登录在 Claude Code 自己的窗口和浏览器里完成，" +
        "工作台看不到、也不保存你的账号和密码。用量算在你的 Claude 订阅额度里。";

    const string PlanIntro =
        "用的还是 Anthropic 官方的 Claude Code 程序，但让它连到别家的套餐接口（智谱、Kimi、阿里云百炼、火山方舟等的 Coding Plan 一类）。" +
        "这类套餐大多规定只能在指定的编程工具里、由订阅人本人使用，Claude Code 在各家的支持名单上，所以由它去调用，工作台自己不直接调套餐接口。" +
        "具体规则以各家为准；请不要拿套餐去跑批量或无人值守的任务。";

    bool loading;
    CancellationTokenSource testCts, fetchCts;
    List<ModelInfo> fetched = new();

    AiProfile Selected => AiList.SelectedItem as AiProfile;

    public SettingsView()
    {
        InitializeComponent();
        PresetBox.ItemsSource = AiPresets.All;
        PathText.Text = "所有数据保存在本机：\n" + Store.FilePath +
                        (Store.MovedFrom != null ? $"\n（这次启动时已从 {Store.MovedFrom} 搬过来，原来那份留在原处没有删。）" : "");
        Store.Ais.CollectionChanged += (_, _) => UpdateEmpty();
        Unloaded += (_, _) => { testCts?.Cancel(); fetchCts?.Cancel(); ownCts?.Cancel(); Store.Save(); };
        UpdateEmpty();
        if (Store.Ais.Count > 0) AiList.SelectedIndex = 0;
    }

    void UpdateEmpty() =>
        EmptyHint.Visibility = Store.Ais.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

    void AiList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        var ai = Selected;
        Form.Visibility = ai == null ? Visibility.Collapsed : Visibility.Visible;
        NoSelection.Visibility = ai == null ? Visibility.Visible : Visibility.Collapsed;

        loading = true;
        Form.DataContext = ai;
        KeyBox.Password = ai?.ApiKey ?? "";
        PresetBox.SelectedIndex = 0;
        TestResult.Text = "";
        loading = false;
        CloseModels();
        ShowPanels();
    }

    void Protocol_Changed(object sender, SelectionChangedEventArgs e)
    {
        // 用户亲手把接口类型在“Claude Code”和别的类型之间切换时，原来的模型名对新类型没有意义
        // （比如把 gpt-xx 传给 Claude Code 只会报错），所以清掉，让它用默认的。
        if (!loading && Selected != null && ProtocolBox.IsKeyboardFocusWithin &&
            e.AddedItems.Count == 1 && e.RemovedItems.Count == 1)
        {
            static string TagOf(object item) => (item as ComboBoxItem)?.Tag as string;
            if (TagOf(e.AddedItems[0]) == "claude-code" || TagOf(e.RemovedItems[0]) == "claude-code") Selected.Model = "";
        }
        CloseModels();
        ShowPanels();
    }

    /// <summary>Claude Code 的两种用法之间切换：用 Claude 账号，还是连别家的套餐。</summary>
    void ClaudeMode_Changed(object sender, RoutedEventArgs e)
    {
        var ai = Selected;
        if (loading || ai == null || !ai.IsClaudeCode) return;
        var plan = PlanModeBtn.IsChecked == true;
        if (ai.PlanMode == plan) return;
        ai.PlanMode = plan;
        ai.Model = "";              // 两边的模型名互不相通
        ForgetSessions(ai);
        CloseModels();
        ShowPanels();
    }

    /// <summary>
    /// 换了模型的来源之后，让用这个 AI 的主体下一轮从头开始：
    /// Claude Code 那边旧会话里的内容是按原来那家模型的格式存的，换一家接着聊可能直接被拒绝。
    /// </summary>
    static void ForgetSessions(AiProfile ai)
    {
        foreach (var agent in Store.Config.Agents.Where(a => a.AcpSessionAi == ai.Id)) agent.AcpSessionId = "";
    }

    /// <summary>不同类型的 AI 要填的东西不一样，只显示对应的那几组，并把标签换成对应的说法。</summary>
    void ShowPanels()
    {
        if (ApiPanel == null || AgentPanel == null || ClaudePanel == null || ClaudeExtras == null || ConnPanel == null || LoginBtn == null) return;
        var ai = Selected;
        var claude = ai?.IsClaudeCode == true;
        var plan = ai?.IsPlan == true;
        var agent = ai?.IsAgent == true && !claude;

        static Visibility Show(bool yes) => yes ? Visibility.Visible : Visibility.Collapsed;
        ClaudePanel.Visibility = ClaudeExtras.Visibility = Show(claude);
        AgentPanel.Visibility = Show(agent);
        ConnPanel.Visibility = Show(!agent);
        EndpointRows.Visibility = Show(!claude || plan);
        ApiPanel.Visibility = Show(!agent && !claude);
        LoginBtn.Visibility = Show(claude && !plan);

        loading = true;
        AccountModeBtn.IsChecked = claude && !plan;
        PlanModeBtn.IsChecked = plan;
        loading = false;

        ClaudeIntro.Text = plan ? PlanIntro : AccountIntro;
        BaseUrlLabel.Text = plan
            ? "套餐的接口地址（各家文档里“在 Claude Code 中使用”那一页给的地址，也就是 ANTHROPIC_BASE_URL）"
            : "接口地址（Base URL）";
        KeyLabel.Text = plan ? "套餐的密钥" : "API 密钥";
        KeyHint.Text = plan
            ? "到套餐的页面里创建（套餐专用的密钥，和同一家按量计费的密钥通常不通用）。只保存在这台电脑上，并用你的 Windows 账户加密；启动 Claude Code 时由工作台交给它，不会写进 Claude Code 自己的设置文件。"
            : "到对应 AI 服务的网站（开放平台 / 控制台）申请，然后粘贴到这里。只保存在这台电脑上，并用你的 Windows 账户加密。本机运行的模型（如 Ollama）可以不填。";
        ModelLabel.Text = plan ? "模型名称（套餐里能用的模型，照服务商的文档填；从预设填入的是它文档里推荐的）"
            : claude ? "模型（选填，留空用 Claude Code 的默认。可以填 fable、opus、sonnet 这样的简称）"
            : "模型名称";
        ClaudeEnvLabel.Text = plan
            ? "环境变量（一行一个：名称=值。从预设填入的是服务商文档里推荐给 Claude Code 的设置，可以改；需要代理时加一行 HTTPS_PROXY=…。会加密保存）"
            : "环境变量（选填，一行一个：名称=值。比如需要代理时填 HTTPS_PROXY=…。会加密保存）";
        UpdateRegionNote();
        UpdateClaudeWhere();
        UpdateProxyNote();
    }

    void Proxy_Changed(object sender, TextChangedEventArgs e) => UpdateProxyNote();

    /// <summary>“代理”一栏下面的说明：平时讲怎么填；填得不对、或这种 AI 用不了这种代理时，用红字说出来。</summary>
    void UpdateProxyNote()
    {
        if (ProxyNote == null || ProxyBox == null) return;
        var ai = Selected;
        var kind = Net.Parse(ProxyBox.Text, out var uri);
        var external = ai?.IsAgent == true;
        var problem = kind == Net.ProxyKind.Invalid ? Net.InvalidText
            : kind == Net.ProxyKind.Custom && ai?.IsClaudeCode == true && Net.IsSocks(uri) ? Net.NoSocksForClaudeCode
            : "";
        ProxyNote.Foreground = (Brush)FindResource(problem.Length > 0 ? "DangerBrush" : "SubBrush");
        ProxyNote.Text = problem.Length > 0 ? problem
            : kind == Net.ProxyKind.Custom
                // 把识别出来的各部分写出来（密码不显示），好让人确认没有认错
                ? $"识别为{(Net.IsSocks(uri) ? " SOCKS" : " HTTP")} 代理：主机 {uri.Host}，端口 {uri.Port}" +
                  (uri.UserInfo.Length > 0 ? $"，用户名 {Uri.UnescapeDataString(uri.UserInfo.Split(':')[0])}，密码已隐藏" : "，不带账号") +
                  "。这个 AI 的请求都从它走" + (external ? "（工作台启动它的程序时把代理交给它）" : "") +
                  "。点「测试连接」可以确认通不通。会加密保存。"
            : kind == Net.ProxyKind.Api
                ? $"识别为代理 API（提取链接，{uri.Host}）。需要代理时工作台访问这个链接取一个来用；取到的能用就一直用，连不上了才取新的，" +
                  "免得白白消耗提取次数。点「测试连接」可以确认。会加密保存。"
            : kind == Net.ProxyKind.Direct
                ? "这个 AI 不走任何代理，直接连接（系统里设了代理也不走）。"
            : "留空 = 跟随系统的代理设置。可以填一个固定代理，服务商给的几种写法都认：主机:端口、主机:端口:用户名:密码、用户名:密码:主机:端口、" +
              "用户名:密码@主机:端口、主机:端口@用户名:密码" +
              (ai?.IsClaudeCode == true ? "（Claude Code 只支持 HTTP 代理）" : "（前面加 socks5:// 表示 SOCKS 代理）") +
              "；也可以填代理 API 的提取链接；填 direct 表示这个 AI 不走任何代理。";
    }

    void ClaudePath_Changed(object sender, TextChangedEventArgs e) { if (!loading) UpdateClaudeWhere(); }

    /// <summary>
    /// 说明现在用的是哪一份 Claude Code，并给出把它放进工作台自己文件夹（或检查更新）的按钮。
    /// 用户自己填了位置时不多事。
    /// </summary>
    void UpdateClaudeWhere()
    {
        if (ClaudeWhereNote == null || OwnClaudeBtn == null) return;
        var ai = Selected;
        if (ai == null || !ai.IsClaudeCode) return;
        var source = ClaudeCode.Where(ai);
        var auto = string.IsNullOrWhiteSpace(ai.Command);
        ClaudeWhereNote.Text = source switch
        {
            ClaudeCode.Source.NotFound => auto
                ? "这台电脑上还没有 Claude Code。点右边的按钮，工作台会从 Anthropic 官方下载一份放进自己的文件夹（约 400 MB）。"
                : "在填的这个位置没有找到程序。清空它可以改回自动查找。",
            ClaudeCode.Source.Own =>
                "用的是工作台自己文件夹里的这一份，不依赖 VS Code 或装在别处的 Claude Code。它不会自己更新，隔一段时间可以点右边的按钮检查一下。",
            ClaudeCode.Source.VsCodeExtension =>
                "现在用的是 VS Code 的 Claude Code 扩展里自带的那一份，卸载 VS Code 或那个扩展后它就没有了。可以放一份到工作台自己的文件夹里，以后就用工作台里的。",
            ClaudeCode.Source.Standalone =>
                "现在用的是单独安装在你用户文件夹里的那一份。可以放一份到工作台自己的文件夹里，以后就用工作台里的。",
            _ => "用的是你填的这个位置。清空它可以改回自动查找（先用工作台里的，再找装在别处的）。"
        };
        if (ownCts == null)
            OwnClaudeBtn.Content = source switch
            {
                ClaudeCode.Source.Own => "检查更新…",
                ClaudeCode.Source.NotFound => "下载到工作台里…",
                _ => "放进工作台里…"
            };
        OwnClaudeBtn.Visibility = auto || ownCts != null ? Visibility.Visible : Visibility.Collapsed;
    }

    CancellationTokenSource ownCts;

    /// <summary>把官方的 Claude Code 放一份进工作台的文件夹，或者检查更新。进行中再点一次是取消。</summary>
    async void OwnClaude_Click(object sender, RoutedEventArgs e)
    {
        if (ownCts != null) { ownCts.Cancel(); return; }

        var have = ClaudeCode.OwnExe() != null;
        string folder;
        try { folder = ClaudeCode.OwnTarget(); }
        catch (Exception ex) { Show(ex.Message, true); return; }

        if (MessageBox.Show(Window.GetWindow(this),
                (have
                    ? "工作台会向 Anthropic 官方查询 Claude Code 的最新版本。有新版本的话，下载（约 400 MB）并替换工作台里现有的这一份。\n\n"
                    : "工作台会在自己的文件夹里放一份 Anthropic 官方的 Claude Code：\n\n    " + folder + "\n\n" +
                      "先向官方查询最新版本。这台电脑上别处已有同一版本的话，核对一致后直接复制，不用下载；否则从官方下载，约 400 MB。\n\n") +
                "拿到的文件会和官方清单里的校验值核对，对不上就不用。程序本身不做任何改动。\n\n现在开始吗？",
                have ? "检查 Claude Code 的更新" : "把 Claude Code 放进工作台", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;

        var cts = ownCts = new CancellationTokenSource();
        OwnClaudeBtn.Content = "取消";
        TestBtn.IsEnabled = false;
        try
        {
            var result = await ClaudeInstaller.InstallAsync(text => Show(text, false), cts.Token, Selected?.Proxy ?? "");
            ClaudeCode.Forget();                                    // 位置可能变了，重新找
            foreach (var ai in Store.Ais) ai.Recheck();             // 列表里“找不到程序”的红字也跟着更新
            TestResult.Foreground = new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E));
            TestResult.Text = result.Summary + (result.Changed ? "\n点「测试连接」可以确认它能用。" : "");
        }
        catch (OperationCanceledException)
        {
            Show("已取消，工作台里的文件没有变化。", false);
        }
        catch (Exception ex)
        {
            Show("没有成功：" + ex.Message, true);
        }
        finally
        {
            ownCts = null;
            cts.Dispose();
            TestBtn.IsEnabled = true;
            UpdateClaudeWhere();
        }

        void Show(string text, bool bad)
        {
            TestResult.Foreground = (Brush)FindResource(bad ? "DangerBrush" : "SubBrush");
            TestResult.Text = text;
        }
    }

    void BaseUrl_Changed(object sender, TextChangedEventArgs e) => UpdateRegionNote();

    /// <summary>
    /// 接口地址认得出是哪一家的哪个版本时，在下面标出来，免得密钥和版本对不上。
    /// 把“套餐专用”的地址填进了普通 AI 条目时，用红字提醒：那样由工作台直接调用，按各家的规则是不允许的。
    /// </summary>
    void UpdateRegionNote()
    {
        if (RegionNote == null || BaseUrlBox == null) return;
        var ai = Selected;
        var url = BaseUrlBox.Text;
        var text = "";
        var warn = false;

        if (ai != null && ai.IsPlan)
        {
            var known = AiPresets.Recognize(url, plan: true);
            if (known != null)
            {
                text = $"这是「{known.Family}」{known.Region}的套餐地址（给 Claude Code 用的那一个），密钥要在 {known.KeySite} 创建。" + Others(known);
                // 同一家按量付费的 API 是另一个地址，写出来，免得把两边的地址或密钥混用
                var api = AiPresets.OtherBilling(known).FirstOrDefault();
                if (api != null) text += $"\n这家按量付费的 API 是另一个地址：{api.BaseUrl}，密钥也和套餐的不通用。";
                if (known.OpenAiUrl.Length > 0)
                    text += $"\n这个套餐另有一个 OpenAI 兼容的地址：{known.OpenAiUrl}。按它的规则那个地址只给指定的编程工具用，工作台不直接调用它。";
            }
        }
        else if (ai != null && !ai.IsAgent)
        {
            var planName = AiPresets.PlanOnlyName(url);
            if (planName != null)
            {
                warn = true;
                text = $"这是「{planName}」套餐专用的地址。按它的使用规则，套餐只能在指定的编程工具里用；像这样由工作台直接调用，" +
                       "可能被限制权益甚至封号。请改用上面预设里「套餐 / 订阅」那一组，由官方的 Claude Code 程序去调用。";
            }
            else
            {
                var known = AiPresets.Recognize(url);
                if (known != null)
                {
                    text = $"这是「{known.Family}」{known.Region}的地址，密钥要在 {known.KeySite} 申请。" + Others(known);
                    // 这家还有包月套餐的话，说明套餐走的是另一条连接
                    var plans = AiPresets.OtherBilling(known);
                    if (plans.Count > 0)
                    {
                        var names = string.Join("、", plans.Select(p => p.Family).Distinct());
                        text += plans[0].BaseUrl == known.BaseUrl
                            ? $"\n这家还有包月套餐（{names}）：地址和这里一样，但要用套餐专用的密钥，默认模型也不同。想用套餐，请在上面的列表里选它。"
                            : $"\n这家还有包月套餐（{names}）：套餐用的是另一个地址（{plans[0].BaseUrl}）和另一把密钥，和这里的不通用。想用套餐，请在上面的列表里选它。";
                    }
                }
            }
        }

        RegionNote.Text = text;
        RegionNote.Foreground = (Brush)FindResource(warn ? "DangerBrush" : "AccentBrush");
        RegionNote.Visibility = text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;

        static string Others(AiPreset known)
        {
            var others = AiPresets.OtherRegions(known);
            return others.Length == 0 ? "" : $"{others}的密钥在这里不能用。";
        }
    }

    async void Login_Click(object sender, RoutedEventArgs e)
    {
        var ai = Selected;
        if (ai == null) return;
        LoginBtn.Focus();       // 让正在编辑的输入框把内容写回去
        try
        {
            await ClaudeCode.LoginAsync(ai);
            TestResult.Foreground = (Brush)FindResource("SubBrush");
            TestResult.Text = "已打开 Claude Code 的登录窗口，请按里面的提示操作（它会打开浏览器让你登录）。\n登录完成、窗口关闭后，点「测试连接」确认。";
        }
        catch (Exception ex)
        {
            TestResult.Foreground = (Brush)FindResource("DangerBrush");
            TestResult.Text = "没能打开登录窗口：" + ex.Message;
        }
    }

    void Key_Changed(object sender, RoutedEventArgs e)
    {
        if (!loading && Selected != null) Selected.ApiKey = KeyBox.Password;
    }

    void Preset_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Selected == null || PresetBox.SelectedItem is not AiPreset p || p.Protocol == null) return;
        var ai = Selected;

        // 这个条目已经配置过的话，选预设会把它的接口类型、地址和模型都换掉，所以先问一句。
        // （只是想看看有哪些服务、或者想再加一个 AI 时，很容易在这里点错。）
        var configured = ai.IsAgent || ai.ApiKey.Length > 0 || !string.IsNullOrWhiteSpace(ai.BaseUrl);
        if (configured && MessageBox.Show(Window.GetWindow(this),
                $"「{ai.Name}」已经有设置了。要把它改成「{p.Label}」吗？\n\n" +
                "它的接口类型、地址和模型会被替换，密钥不会清掉。\n如果只是想再绑定一个 AI，请点“取消”，然后用左下角的“绑定新的 AI”。",
                "替换这个 AI 的设置", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK)
        {
            loading = true;
            PresetBox.SelectedIndex = 0;
            loading = false;
            return;
        }
        // 名字是自动起的才跟着换（比如从“国内版”换到“国际版”）；用户自己起的名字不动
        if (AiPresets.IsAutoName(ai.Name)) ai.Name = p.Name;
        var wasClaude = ai.IsClaudeCode;
        ai.Protocol = p.Protocol;
        TestResult.Foreground = (Brush)FindResource("SubBrush");
        if (p.Plan)
        {
            // 套餐：官方的 Claude Code 程序 + 这家套餐的接口地址。密钥由用户自己填。
            if (!wasClaude) ai.Command = "";
            ai.PlanMode = true;
            ai.BaseUrl = p.BaseUrl;
            ai.Model = p.Model;
            ai.Env = MergeEnv(p.Env, wasClaude ? ai.Env : "");
            ForgetSessions(ai);
            TestResult.Text =
                $"已填入「{p.Family}」{p.Region}的套餐地址、文档推荐的模型和设置。再填上套餐的密钥（在 {p.KeySite} 创建），点「测试连接」。\n" +
                (p.Note.Length > 0 ? p.Note + "\n" : "") +
                "测试会真的问模型一句“你好”，消耗一点点套餐额度。" +
                (KeyBox.Password.Length > 0 ? "\n如果上面已有的密钥不是这个套餐的，请换成这个套餐的。" : "");
        }
        else if (p.Protocol == "claude-code")
        {
            if (!wasClaude) { ai.Command = ""; ai.Env = ""; }
            ai.PlanMode = false;
            ai.BaseUrl = "";
            ai.Model = "";
            ForgetSessions(ai);
            TestResult.Text = "不用填任何东西。点「测试连接」看看这台电脑上有没有 Claude Code、登录了没有；没登录就点「登录 Claude 账号…」。";
        }
        else if (p.Protocol == "acp")
        {
            ai.Command = p.BaseUrl;
            ai.Args = p.Model.Split(' ', StringSplitOptions.RemoveEmptyEntries).ToList();
            TestResult.Text = "已填入启动命令。前提是这台电脑上已经装好了它（DSH 的安装命令：npm install -g @deepseek-ai/dsh）。装好并配好密钥后，点「测试连接」。";
        }
        else
        {
            ai.BaseUrl = p.BaseUrl;
            ai.Model = p.Model;
            TestResult.Text = p.Family == null
                ? "已填入接口地址和模型，再填上你的 API 密钥就可以测试了。"
                : $"已填入「{p.Family}」{p.Region}的接口地址和模型。密钥要在 {p.KeySite} 申请；" +
                  $"{AiPresets.OtherRegions(p)}的账号和密钥在这里不能用，接口地址也不一样。" +
                  (KeyBox.Password.Length > 0 ? "\n如果刚才填的密钥是另一个版本的，请换成这个版本的。" : "");
        }
        CloseModels();
        ShowPanels();
    }

    /// <summary>
    /// 换套餐预设时的环境变量：以新预设推荐的为准，用户自己加的其他行（比如代理）保留；
    /// 上一家套餐留下的模型、上下文窗口之类的设置不带过来。
    /// </summary>
    static string MergeEnv(string preset, string existing)
    {
        var lines = (preset ?? "").Replace("\r", "").Split('\n', StringSplitOptions.RemoveEmptyEntries).ToList();
        foreach (var (key, value) in Mcp.ParsePairs(existing, '='))
        {
            if (key.StartsWith("ANTHROPIC_", StringComparison.OrdinalIgnoreCase) ||
                key.StartsWith("CLAUDE_CODE_", StringComparison.OrdinalIgnoreCase) ||
                key.Equals("API_TIMEOUT_MS", StringComparison.OrdinalIgnoreCase)) continue;
            lines.Add($"{key}={value}");
        }
        return string.Join("\n", lines);
    }

    // ───────────────────────── 获取最新模型 ─────────────────────────

    void CloseModels()
    {
        fetchCts?.Cancel();
        if (ModelPanel != null) ModelPanel.Visibility = Visibility.Collapsed;
    }

    void ModelClose_Click(object sender, RoutedEventArgs e) => CloseModels();

    async void FetchModels_Click(object sender, RoutedEventArgs e)
    {
        var ai = Selected;
        if (ai == null) return;
        FetchModelsBtn.Focus();     // 让正在编辑的输入框把内容写回去

        fetchCts?.Cancel();
        var cts = fetchCts = new CancellationTokenSource(TimeSpan.FromSeconds(30));
        fetched = new();
        ModelPanel.Visibility = Visibility.Visible;
        ModelChooser.Visibility = Visibility.Collapsed;
        ModelStatus.Foreground = (Brush)FindResource("SubBrush");
        ModelStatus.Text = "正在获取模型列表…";
        FetchModelsBtn.IsEnabled = false;
        try
        {
            var listing = await ModelCatalog.FetchAsync(ai, cts.Token);
            if (Selected != ai || cts != fetchCts) return;      // 中途换了别的 AI，或又点了一次
            fetched = listing.Models;
            loading = true;
            ModelFilterBox.Text = "";
            ModelShowAllBox.IsChecked = false;
            loading = false;
            ModelStatus.Text = listing.Note;
            ModelChooser.Visibility = Visibility.Visible;
            ShowModels();
        }
        catch (OperationCanceledException)
        {
            if (cts == fetchCts && cts.IsCancellationRequested && Selected == ai && ModelPanel.Visibility == Visibility.Visible)
                Fail("半分钟内没有收到模型列表。请检查接口地址和网络。");
        }
        catch (Exception ex)
        {
            if (cts == fetchCts && Selected == ai) Fail(ex.Message);
        }
        finally
        {
            if (cts == fetchCts)
            {
                fetchCts = null;
                FetchModelsBtn.IsEnabled = true;
            }
            cts.Dispose();
        }

        void Fail(string why)
        {
            ModelStatus.Foreground = (Brush)FindResource("DangerBrush");
            ModelStatus.Text = "没能取到模型列表：" + why;
        }
    }

    /// <summary>按筛选框和“全部显示”把取到的模型列出来，并选中当前正在用的那个。</summary>
    void ShowModels()
    {
        var filter = ModelFilterBox.Text.Trim();
        var hidden = fetched.Count(m => !m.IsChat);
        var showAll = ModelShowAllBox.IsChecked == true;
        var shown = fetched
            .Where(m => showAll || m.IsChat)
            .Where(m => filter.Length == 0 || m.Display.Contains(filter, StringComparison.OrdinalIgnoreCase) ||
                        (m.Label ?? "").Contains(filter, StringComparison.OrdinalIgnoreCase))
            .ToList();

        ModelShowAllBox.Content = $"也显示看起来不是对话用的模型（向量、语音、绘图等，共 {hidden} 个）";
        ModelShowAllBox.Visibility = hidden > 0 ? Visibility.Visible : Visibility.Collapsed;

        var current = (Selected?.Model ?? "").Trim();
        loading = true;
        ModelList.ItemsSource = shown;
        ModelList.SelectedItem = shown.FirstOrDefault(m => m.Id == current);
        loading = false;
    }

    void ModelFilter_Changed(object sender, TextChangedEventArgs e) { if (!loading) ShowModels(); }

    void ModelShowAll_Changed(object sender, RoutedEventArgs e) { if (!loading) ShowModels(); }

    void ModelList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (loading || Selected == null || ModelList.SelectedItem is not ModelInfo model) return;
        Selected.Model = model.Id;
    }

    // ───────────────────────── 绑定、默认、解除、测试 ─────────────────────────

    void Add_Click(object sender, RoutedEventArgs e)
    {
        var ai = new AiProfile();
        Store.Ais.Add(ai);
        Store.RefreshDefault();
        AiList.SelectedItem = ai;
        Store.Save();
    }

    void Default_Click(object sender, RoutedEventArgs e)
    {
        if (Selected == null) return;
        Store.SetDefault(Selected);
        Store.Save();
    }

    void Delete_Click(object sender, RoutedEventArgs e)
    {
        var ai = Selected;
        if (ai == null) return;
        if (MessageBox.Show($"确定解除绑定「{ai.Name}」吗？它的接口地址和密钥会从本机删除。", "解除绑定",
                MessageBoxButton.OKCancel, MessageBoxImage.Warning) != MessageBoxResult.OK) return;
        if (ai.IsAgent) Acp.Disconnect(ai);
        Store.Ais.Remove(ai);
        Store.RefreshDefault();
        Store.Save();
        if (Store.Ais.Count > 0) AiList.SelectedIndex = 0;
    }

    async void Test_Click(object sender, RoutedEventArgs e)
    {
        var ai = Selected;
        if (ai == null || testCts != null) return;

        testCts = new CancellationTokenSource(TimeSpan.FromSeconds(45));
        TestBtn.IsEnabled = false;
        TestResult.Foreground = (Brush)FindResource("SubBrush");
        TestResult.Text = "正在连接…";
        try
        {
            if (ai.IsClaudeCode)
            {
                // 用 Claude 账号时只看程序在不在、登录了没有，不发消息，不花用量；
                // 套餐方式没有“登录状态”可看，所以真的问一句“你好”，一次确认地址、密钥、模型都对。
                TestBtn.Focus();
                if (ai.IsPlan) TestResult.Text = "正在通过 Claude Code 连接套餐接口，可能要等十几秒…";
                var (ok, summary) = await ClaudeCode.TestAsync(ai);
                TestResult.Foreground = ok ? new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E)) : (Brush)FindResource("DangerBrush");
                TestResult.Text = summary;
                if (Selected == ai) UpdateClaudeWhere();     // 测试会重新找一遍程序（比如刚装好了独立版）
                Store.Save();
                return;
            }

            if (ai.IsAgent)
            {
                // 外部智能体：先让正在编辑的输入框把内容写回去，再启动程序并握手（不发任务，不花钱）
                TestBtn.Focus();
                var summary = await Acp.TestAsync(ai);
                TestResult.Foreground = new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E));
                TestResult.Text = "连接成功。" + summary + "\n接下来到「AI 团队」里，把某个主体的“由哪个 AI 驱动”选成它。";
                Store.Save();
                return;
            }

            var reply = await AiClient.SendAsync(ai,
                new[] { new ChatTurn("user", "你好，请用一句话介绍你自己。") }, null, testCts.Token);
            var via = Net.Describe(ai.Proxy);
            TestResult.Foreground = new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E));
            TestResult.Text = "连接成功" + (via.Length > 0 ? $"（{via}）" : "") + "。AI 的回复：\n" + reply.Trim();
            Store.Save();
        }
        catch (OperationCanceledException)
        {
            TestResult.Foreground = (Brush)FindResource("DangerBrush");
            TestResult.Text = "连接超时（45 秒内没有收到回复）。请检查接口地址和网络。";
        }
        catch (Exception ex)
        {
            TestResult.Foreground = (Brush)FindResource("DangerBrush");
            TestResult.Text = "连接失败：" + ex.Message;
        }
        finally
        {
            testCts.Dispose();
            testCts = null;
            TestBtn.IsEnabled = true;
        }
    }
}
