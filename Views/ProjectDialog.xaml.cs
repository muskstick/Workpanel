using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

/// <summary>新建一个项目（独立的 AI 团队）：名称、放在哪里、项目文件夹、谁当总管。建好后 Result 是这个项目（不加左边栏的栏目）。</summary>
public partial class ProjectDialog : Window
{
    // ToString：读屏软件（和自动测试）读到的是名字，不是记录本身
    record Choice(string Id, string Name) { public override string ToString() => Name; }
    record LeadChoice(Agent Agent, string Name) { public override string ToString() => Name; }

    public Project Result { get; private set; }

    string suggestedFolder = "", suggestedLead = "";

    /// <param name="parentId">预先选好的大项目（"" = 最上层）。</param>
    /// <param name="name">预先填好的名字（空 = 用“新项目”）。</param>
    /// <param name="lead">预先选好的总管（已有的主体，要和项目在同一层；null = 新建一位）。</param>
    public ProjectDialog(string parentId = "", string name = "", Agent lead = null)
    {
        InitializeComponent();
        var places = new List<Choice> { new("", "最上层（由总监管）") };
        places.AddRange(Projects.TreeOrder().Select(p => new Choice(p.Id, "放进「" + Projects.PathName(p) + "」")));
        ParentBox.ItemsSource = places;
        ParentBox.SelectedItem = places.FirstOrDefault(c => c.Id == (parentId ?? "")) ?? places[0];
        NameBox.Text = (name ?? "").Trim().Length > 0 ? name.Trim() : Unique("新项目", n => Projects.All.Any(p => p.Name == n));
        if (lead != null && LeadBox.ItemsSource is IEnumerable<LeadChoice> leads && leads.FirstOrDefault(l => l.Agent == lead) is { } pick)
            LeadBox.SelectedItem = pick;
        Loaded += (_, _) => { NameBox.Focus(); NameBox.SelectAll(); };
    }

    /// <summary>stem 本身，或者 stem 加上编号，总长不超过 40 个字、还没被占用的第一个名字。</summary>
    static string Unique(string stem, Func<string, bool> taken)
    {
        stem = stem.Length > 40 ? stem.Substring(0, 40) : stem;
        if (!taken(stem)) return stem;
        for (var i = 2; i < 1000; i++)
        {
            var suffix = " " + i;
            var name = (stem.Length + suffix.Length > 40 ? stem.Substring(0, 40 - suffix.Length) : stem) + suffix;
            if (!taken(name)) return name;
        }
        return stem;        // 找不到也不卡住：真重名的话，点“创建”时会说清楚
    }

    string ParentId => (ParentBox.SelectedItem as Choice)?.Id ?? "";

    /// <summary>新项目的总管要向谁汇报：大项目的总管，最上层是总监（没有就是 null）。</summary>
    Agent Outer() => Projects.Find(ParentId) is { } parent ? Projects.Lead(parent) : Projects.Director;

    void Name_Changed(object sender, TextChangedEventArgs e) { Suggest(); Problem.Visibility = Visibility.Collapsed; }

    void Folder_Changed(object sender, TextChangedEventArgs e) => Problem.Visibility = Visibility.Collapsed;

    void Parent_Changed(object sender, SelectionChangedEventArgs e)
    {
        // 总管的候选跟着“放在哪里”变：要和项目在同一层
        var leads = new List<LeadChoice> { new(null, "新建一位总管") };
        leads.AddRange(Projects.LeadCandidates(ParentId).Select(a => new LeadChoice(a, a.Name)));
        var keep = (LeadBox.SelectedItem as LeadChoice)?.Agent;
        LeadBox.ItemsSource = leads;
        LeadBox.SelectedItem = leads.FirstOrDefault(l => l.Agent == keep) ?? leads[0];
        Suggest();
    }

    void Lead_Changed(object sender, SelectionChangedEventArgs e) => RefreshLead();

    /// <summary>用户没自己改过的话，文件夹和新总管的名字跟着项目名变；小项目的文件夹默认放在大项目的文件夹里面。</summary>
    void Suggest()
    {
        if (NameBox == null || FolderBox == null) return;
        var name = NameBox.Text.Trim();
        var parent = Projects.Find(ParentId);
        var folder = parent != null && parent.Folder.Length > 0 && name.Length > 0 ? SafeCombine(parent.Folder, name) : "";
        if (FolderBox.Text == suggestedFolder) FolderBox.Text = folder;
        suggestedFolder = folder;

        var stem = name.Length > 0 ? name : "项目";
        var lead = Unique((stem.Length > 36 ? stem.Substring(0, 36) : stem) + "总管", n => Org.ByName(n) != null);
        if (LeadNameBox.Text == suggestedLead) LeadNameBox.Text = lead;
        suggestedLead = lead;
        RefreshLead();
    }

    static string SafeCombine(string folder, string name)
    {
        var clean = string.Concat(name.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c)).Trim().TrimEnd('.');
        try { return clean.Length == 0 ? folder : Path.Combine(folder, clean); }
        catch { return folder; }
    }

    void RefreshLead()
    {
        if (LeadBox?.SelectedItem is not LeadChoice choice || LeadNameBox == null) return;
        var existing = choice.Agent;
        LeadNameBox.Visibility = existing == null ? Visibility.Visible : Visibility.Collapsed;
        var subs = existing == null ? 0 : Org.Descendants(existing).Count(d => d.ProjectId == ParentId);
        BringBox.Visibility = subs > 0 ? Visibility.Visible : Visibility.Collapsed;
        BringText.Text = $"它下面的 {subs} 个主体一起带进项目（不勾的话，它们留在原地，交给它原来的上级管）";
        var outer = Outer();
        LeadNote.Text = existing == null
            ? "新总管一开始没有任何权限，只能对话；要让它看文件、改文件、用服务器，到「AI 团队」里给它打开。"
            : $"「{existing.Name}」挪进项目当总管，它的权限不变。" +
              (outer != null ? $"它改向「{outer.Name}」汇报：「{outer.Name}」可以把任务派给它、看它" + (subs > 0 ? "和带进来的下级" : "") + "的会话。"
                             : "它直接对你负责。");
        Problem.Visibility = Visibility.Collapsed;
    }

    void Pick_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = "选择项目文件夹" };
        if (FolderBox.Text.Trim() is { Length: > 0 } now && Directory.Exists(now)) dialog.InitialDirectory = now;
        if (dialog.ShowDialog(this) == true) FolderBox.Text = dialog.FolderName;
    }

    void Show(string text)
    {
        Problem.Text = text;
        Problem.Visibility = Visibility.Visible;
    }

    void Ok_Click(object sender, RoutedEventArgs e)
    {
        var folder = FolderBox.Text.Trim();
        if (folder.Length > 0)
        {
            try { folder = Path.GetFullPath(folder); }
            catch { Show("项目文件夹的路径不对。"); return; }
            // 工作台自己的程序和数据文件夹：AI 一律碰不到，当项目文件夹没有意义
            if (AgentTools.FenceOf(folder) != null) { Show("这个文件夹在工作台自己的程序或数据文件夹里，AI 一律不能碰，请换一个。"); return; }
            if (!Directory.Exists(folder))
            {
                if (MessageBox.Show(this, $"文件夹「{folder}」还不存在，要现在建一个吗？", "新建项目",
                        MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
                try { Directory.CreateDirectory(folder); }
                catch (Exception ex) { Show("没能建这个文件夹：" + ex.Message); return; }
            }
        }

        var lead = (LeadBox.SelectedItem as LeadChoice)?.Agent;
        // 已有的主体当总管：它（和带进来的下级）换了上级，新上级能派活、能看会话。先说清楚
        if (lead != null && Outer() is { } outer)
        {
            var brings = BringBox.IsChecked == true ? Org.Descendants(lead).Count(d => d.ProjectId == ParentId) : 0;
            if (MessageBox.Show(this,
                    $"「{lead.Name}」挪进项目「{NameBox.Text.Trim()}」当总管后，改向「{outer.Name}」汇报：" +
                    $"「{outer.Name}」可以把任务派给它、看它{(brings > 0 ? $"和带进来的 {brings} 个下级" : "")}的会话。\n\n权限都不变。确定吗？",
                    "新建项目", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        }
        try
        {
            Result = Projects.Create(new ProjectRequest
            {
                Name = NameBox.Text, Folder = folder, ParentProjectId = ParentId,
                Lead = lead, NewLeadName = LeadNameBox.Text, BringSubs = BringBox.IsChecked == true
            });
            DialogResult = true;
        }
        catch (InvalidOperationException ex) { Show(ex.Message); }
    }
}
