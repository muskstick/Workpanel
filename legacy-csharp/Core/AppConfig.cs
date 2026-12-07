using System.Collections.ObjectModel;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.Json.Serialization;

namespace Workpanel;

public class WindowState
{
    public double Width { get; set; }
    public double Height { get; set; }
    public double Left { get; set; }
    public double Top { get; set; }
    public bool Maximized { get; set; }
    public double Sidebar { get; set; }
}

public class AppConfig
{
    public int Version { get; set; }
    public string DefaultAiId { get; set; } = "";
    /// <summary>true：上级能看所有层级的下级；false：只能看直接下级。</summary>
    public bool ViewAllDescendants { get; set; } = true;
    /// <summary>聊天时显示模型的思考过程（模型给了才有）。关掉后不显示、也不再收集。</summary>
    public bool ShowThinking { get; set; } = true;
    /// <summary>总监：管所有最上层的项目（空 = 没有总监，最上层项目的总管直接对用户负责）。</summary>
    public string DirectorId { get; set; } = "";
    /// <summary>项目：每个是一个独立的 AI 团队，里面还能放小项目。</summary>
    public ObservableCollection<Project> Projects { get; set; } = new();
    /// <summary>上级验收：下级做完要向上级汇报，派过活的上级要验收通过或打回，都验收了才算这件事做完。</summary>
    public bool RequireReview { get; set; } = true;
    /// <summary>同一件事最多打回几次，到了就停下来问用户（0..1000）；SendBackUnlimited 为 true 时不限。</summary>
    public int SendBackLimit { get; set; } = 10;
    public bool SendBackUnlimited { get; set; }
    /// <summary>「服务器」栏目是不是已经给过了（升级后自动加一次；之后用户删掉就不再加回来）。</summary>
    public bool ServersSectionAdded { get; set; }
    /// <summary>「定时任务」栏目是不是已经给过了（同上）。</summary>
    public bool SchedulesSectionAdded { get; set; }
    /// <summary>AI 团队方框是不是已经拆成了「AI 项目表」「AI 团队层级」「AI 明细」三个（升级后自动拆一次；之后用户删掉哪个都不再加回来）。</summary>
    public bool TeamSplit { get; set; }
    /// <summary>工作台源代码所在的文件夹（「设置 → 程序」里“编译并换上”用）。空 = 从程序所在的位置往上自动找。</summary>
    public string SourceDir { get; set; } = "";
    /// <summary>定时任务：到点把一段话交给指定的主体去做。</summary>
    public ObservableCollection<ScheduledTask> Schedules { get; set; } = new();
    public WindowState Window { get; set; } = new();
    public ObservableCollection<AiProfile> Ais { get; set; } = new();
    public ObservableCollection<Agent> Agents { get; set; } = new();
    public ObservableCollection<McpServer> McpServers { get; set; } = new();
    public ObservableCollection<ServerProfile> Servers { get; set; } = new();
    public ObservableCollection<Section> Sections { get; set; } = new();
    /// <summary>代码查看区（「服务器」方框右边）的配色、字号、行号、语法检查。</summary>
    public CodeEditorSettings CodeEditor { get; set; } = new();
}

/// <summary>
/// 代码查看区的显示设置。Theme 是选的那一套配色（浅色 / 深色 / 护眼）；Colors 只记用户自己改过的颜色（类名 → #RRGGBB），
/// 盖在那一套上面。旧版本读到这一项会直接忽略。
/// </summary>
public class CodeEditorSettings
{
    public string Theme { get; set; } = CodeTheme.DefaultPreset;
    public Dictionary<string, string> Colors { get; set; } = new();
    public double FontSize { get; set; } = 13;
    public bool LineNumbers { get; set; } = true;
    public bool WordWrap { get; set; }
    public bool HighlightLine { get; set; } = true;
    /// <summary>边看边查语法错误。</summary>
    public bool CheckSyntax { get; set; } = true;
    /// <summary>保存到服务器之前，查出语法错误就先问一声。</summary>
    public bool AskBeforeSaveWithErrors { get; set; } = true;

    public CodeEditorSettings Copy() => new()
    {
        Theme = Theme, Colors = new Dictionary<string, string>(Colors ?? new()), FontSize = FontSize, LineNumbers = LineNumbers,
        WordWrap = WordWrap, HighlightLine = HighlightLine, CheckSyntax = CheckSyntax, AskBeforeSaveWithErrors = AskBeforeSaveWithErrors,
    };

    /// <summary>读进来的值可能是旧的、手改坏的：收拾到能用的范围。</summary>
    public void Repair()
    {
        Colors ??= new();
        if (!CodeTheme.PresetNames.Contains(Theme ?? "")) Theme = CodeTheme.DefaultPreset;
        foreach (var key in Colors.Keys.ToList())
            if (!CodeTheme.Items.Any(i => i.Key == key) || !CodeTheme.TryParse(Colors[key], out _)) Colors.Remove(key);
        if (double.IsNaN(FontSize) || FontSize < 8 || FontSize > 40) FontSize = 13;
    }
}
