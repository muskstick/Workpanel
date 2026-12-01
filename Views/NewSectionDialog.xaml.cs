using System.Windows;
using System.Windows.Controls;

namespace Workpanel.Views;

public partial class NewSectionDialog : Window
{
    public record Layout(string Icon, string Title, string Desc, Func<string, Section> Create);

    static readonly Layout[] Layouts =
    {
        new("📁", "空白", "一张空面板，自己往里加方框", Templates.Blank),
        new("🏠", "总览式", "时间便签 + 随手记 + AI 聊天", name => Templates.Overview(name)),
        new("⚡", "工作流", "多个 AI 步骤按顺序自动执行", name => Templates.Workflow(name, sample: false)),
        new("✅", "待办", "待办清单 + 一块随手记", Templates.Todo),
        new("👥", "AI 团队", "规划 AI 主体的上下级与权限", name => Templates.Team(name)),
        new("🖥", "服务器", "服务器的用量、文件 + AI 聊天", Templates.Servers),
        new("⏰", "定时任务", "到点把任务交给 AI 主体 + AI 聊天", Templates.Schedules),
        new("📂", "项目团队", "一个独立的 AI 团队：总管带着成员干活，还能放进别的项目", null),     // 选它时接着问项目的详细设置
    };

    public Section Result { get; private set; }

    /// <summary>用户选的是“项目团队”：主窗口接着打开新建项目的对话框（ProjectName 是这里填的名字）。</summary>
    public bool WantsProject { get; private set; }
    public string ProjectName { get; private set; } = "";

    string lastSuggested = "";

    public NewSectionDialog()
    {
        InitializeComponent();
        TypeList.ItemsSource = Layouts;
        TypeList.SelectedIndex = 0;
        Loaded += (_, _) => { NameBox.Focus(); NameBox.SelectAll(); };
    }

    void Type_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (TypeList.SelectedItem is not Layout t) return;
        // 只有用户没自己改过名字时，才跟着模板换默认名。
        if (NameBox.Text == lastSuggested || NameBox.Text.Length == 0)
        {
            lastSuggested = t.Title == "空白" ? "新栏目" : t.Title.Replace("式", "");
            NameBox.Text = lastSuggested;
        }
    }

    void Ok_Click(object sender, RoutedEventArgs e)
    {
        if (TypeList.SelectedItem is not Layout t) return;
        var name = NameBox.Text.Trim();
        if (t.Create == null)
        {
            WantsProject = true;
            ProjectName = name.Length > 0 && name != lastSuggested ? name : "";
            DialogResult = true;
            return;
        }
        Result = t.Create(name.Length > 0 ? name : lastSuggested);
        DialogResult = true;
    }
}
