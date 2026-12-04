using System.Collections.ObjectModel;
using System.Collections.Specialized;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Workpanel;

/// <summary>配置与数据的读写：数据文件夹里的 config.json。</summary>
public static class Store
{
    public const int CurrentVersion = 2;

    /// <summary>以前放数据的地方：当前用户的 AppData 下。</summary>
    public static readonly string OldDir = Path.Combine(
        Environment.GetEnvironmentVariable("APPDATA") is { Length: > 0 } roaming
            ? roaming
            : Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
        "Workpanel");

    /// <summary>这次启动时如果把数据从旧位置搬了过来，这里是旧位置；否则为 null。</summary>
    public static string MovedFrom { get; private set; }

    /// <summary>
    /// 数据文件夹。放在工作台程序自己的文件夹里（程序所在位置的 data 子文件夹），这样设置、对话都跟着程序走，
    /// 也不会因为“从哪里启动”而读到不同的一份（AppData 在某些环境里会被系统重定向到私有副本）。
    /// 环境变量 WORKPANEL_DATA 可以指定别的文件夹（测试、便携用法）。
    /// 程序所在的位置不能写（比如装在 Program Files 里）时，仍然用 AppData。
    /// </summary>
    public static readonly string Dir = Resolve();

    static string Resolve()
    {
        if (Environment.GetEnvironmentVariable("WORKPANEL_DATA") is { Length: > 0 } custom) return custom;

        var own = Path.Combine(AppContext.BaseDirectory, "data");
        try
        {
            if (File.Exists(Path.Combine(own, "config.json"))) return own;      // 已经在自己的文件夹里了

            var oldConfig = Path.Combine(OldDir, "config.json");
            if (File.Exists(oldConfig))
            {
                // 从别的应用里启动时（比如被打包应用拉起来），系统给的 AppData 是那个应用的私有副本，不是用户真正的设置。
                // 这时不搬：搬了就会把一份过时的设置变成正式的。留给用户自己打开时再搬。
                if (IsPrivateCopy(oldConfig) || !CanWrite(own)) return OldDir;
                MoveIn(OldDir, own);
                MovedFrom = OldDir;
                return own;
            }
            return CanWrite(own) ? own : OldDir;        // 全新的：直接放在自己的文件夹里
        }
        catch
        {
            return File.Exists(Path.Combine(own, "config.json")) ? own : OldDir;
        }
    }

    static bool CanWrite(string folder)
    {
        try
        {
            Directory.CreateDirectory(folder);
            var probe = Path.Combine(folder, ".write-test");
            File.WriteAllText(probe, "");
            File.Delete(probe);
            return true;
        }
        catch { return false; }
    }

    /// <summary>
    /// 把旧位置的数据复制到新位置（旧的那份原样留着，不删）。config.json 放在最后复制：
    /// 新位置有了它才算搬完，中途被打断的话下次启动会重搬。
    /// </summary>
    static void MoveIn(string from, string to)
    {
        static bool Skip(string name) =>
            name.Equals("tmp", StringComparison.OrdinalIgnoreCase) || name.Equals("bridge.json", StringComparison.OrdinalIgnoreCase) ||   // 旧版和 VS Code 连接用的
            name.Equals("config.json", StringComparison.OrdinalIgnoreCase) || name.EndsWith(".part", StringComparison.OrdinalIgnoreCase);

        static void CopyTree(string source, string target, bool top)
        {
            Directory.CreateDirectory(target);
            foreach (var file in Directory.GetFiles(source))
            {
                var name = Path.GetFileName(file);
                if (top && Skip(name)) continue;
                File.Copy(file, Path.Combine(target, name), true);
            }
            foreach (var dir in Directory.GetDirectories(source))
            {
                var name = Path.GetFileName(dir);
                if (top && Skip(name)) continue;
                CopyTree(dir, Path.Combine(target, name), false);
            }
        }

        CopyTree(from, to, true);
        File.Copy(Path.Combine(from, "config.json"), Path.Combine(to, "config.json"), true);
        try
        {
            File.WriteAllText(Path.Combine(from, "数据已搬到工作台自己的文件夹.txt"),
                $"{DateTime.Now:yyyy-MM-dd HH:mm} 起，Workpanel 的设置和数据保存在：\r\n{to}\r\n\r\n" +
                "这个文件夹里是搬家那一刻留下的旧副本，工作台不再读写它，确认新位置一切正常后可以删掉。\r\n",
                new UTF8Encoding(true));
        }
        catch { }
    }

    /// <summary>
    /// 这个文件是不是被系统重定向到了某个应用的私有副本。办法：问系统“它真正在磁盘上的位置”，
    /// 如果落在 AppData\Local\Packages\某应用\LocalCache 里，就是私有副本。
    /// </summary>
    static bool IsPrivateCopy(string file)
    {
        try
        {
            using var handle = CreateFile(file, 0, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero);
            if (handle.IsInvalid) return false;
            var buffer = new StringBuilder(2048);
            if (GetFinalPathNameByHandle(handle, buffer, buffer.Capacity, 0) <= 0) return false;
            var real = buffer.ToString();
            return real.Contains(@"\AppData\Local\Packages\", StringComparison.OrdinalIgnoreCase) &&
                   real.Contains(@"\LocalCache\", StringComparison.OrdinalIgnoreCase);
        }
        catch { return false; }
    }

    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
    static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(string name, uint access, uint share, IntPtr security,
        uint disposition, uint flags, IntPtr template);

    [System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode, SetLastError = true)]
    static extern int GetFinalPathNameByHandle(Microsoft.Win32.SafeHandles.SafeFileHandle handle, StringBuilder path, int size, int flags);

    public static string FilePath => Path.Combine(Dir, "config.json");

    /// <summary>“显示思考过程”开关变了（每个聊天方框上都有这个开关，要一起跟着变）。</summary>
    public static event Action ShowThinkingChanged;

    public static void SetShowThinking(bool on)
    {
        if (Config.ShowThinking == on) return;
        Config.ShowThinking = on;
        foreach (var agent in Config.Agents)
            foreach (var message in agent.Messages)
                message.RefreshThinking();
        ShowThinkingChanged?.Invoke();
        Save();
    }

    public static AppConfig Config { get; private set; } = new();

    public static ObservableCollection<AiProfile> Ais => Config.Ais;

    /// <summary>已添加的服务器（给界面绑定用）。</summary>
    public static ObservableCollection<ServerProfile> ServerList => Config.Servers;

    public static ServerProfile FindServer(string id) =>
        string.IsNullOrEmpty(id) ? null : Config.Servers.FirstOrDefault(s => s.Id == id);

    /// <summary>给“选择 AI”下拉框用：第一项是“跟随默认 AI”（Id 为空），后面是全部已绑定的 AI。</summary>
    public static ObservableCollection<AiProfile> AiChoices { get; } = new();

    static readonly AiProfile FollowDefault = new() { Id = "", Name = "跟随默认 AI" };

    static readonly JsonSerializerOptions Options = new()
    {
        WriteIndented = true,
        Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        Converters = { new JsonStringEnumConverter() }
    };

    public static void Load()
    {
        var existed = File.Exists(FilePath);
        try
        {
            if (existed)
                Config = JsonSerializer.Deserialize<AppConfig>(File.ReadAllText(FilePath), Options) ?? new AppConfig();
        }
        catch
        {
            // 配置损坏时保留一份备份，再用全新配置启动。
            try { File.Copy(FilePath, FilePath + ".broken", true); } catch { }
            Config = new AppConfig();
        }

        Config.Ais ??= new();
        Config.Agents ??= new();
        Config.McpServers ??= new();
        Config.Servers ??= new();
        Config.Schedules ??= new();
        foreach (var t in Config.Schedules) t.Days ??= new();
        Config.Sections ??= new();
        Config.Window ??= new();
        Config.Projects ??= new();
        Config.CodeEditor ??= new();
        Config.CodeEditor.Repair();
        Config.DirectorId ??= "";
        Config.SendBackLimit = Math.Clamp(Config.SendBackLimit, 0, 1000);

        if (Config.Version < CurrentVersion)
        {
            // 升级前把旧文件原样留一份，万一迁移结果不合心意还能找回来。
            if (existed) try { File.Copy(FilePath, Path.Combine(Dir, "config.v1-backup.json"), false); } catch { }
            Migrate();
        }

        foreach (var s in Config.Sections) s.Widgets ??= new();
        foreach (var a in Config.Agents) { a.Messages ??= new(); a.ExtraViewIds ??= new(); a.McpServerIds ??= new(); a.Servers ??= new(); }

        if (Config.Agents.Count == 0) SeedAgents();
        if (Config.Sections.Count == 0)
        {
            Config.Sections.Add(Templates.Overview());
            Config.Sections.Add(Templates.Team());
            Config.Sections.Add(Templates.Workflow("写作工作流", sample: true));
            Config.Sections.Add(Templates.Todo("待办"));
        }

        // 「服务器」栏目是后来加的功能：给每份设置补一次（已经有的不重复加；用户之后删掉了也不再加回来）
        if (!Config.ServersSectionAdded)
        {
            if (!Config.Sections.Any(s => s.Widgets.Any(w => w.Type == WidgetType.Server)))
                Config.Sections.Add(Templates.Servers("服务器"));
            Config.ServersSectionAdded = true;
        }
        if (!Config.SchedulesSectionAdded)
        {
            if (!Config.Sections.Any(s => s.Widgets.Any(w => w.Type == WidgetType.Schedule)))
                Config.Sections.Add(Templates.Schedules("定时任务"));
            Config.SchedulesSectionAdded = true;
        }
        // AI 团队拆成了三个方框（项目表、层级、明细）：原来一个大方框的地方，按比例分成三块。只拆一次
        if (!Config.TeamSplit)
        {
            foreach (var s in Config.Sections) Templates.SplitTeam(s);
            Config.TeamSplit = true;
        }
        Projects.Repair();      // 项目：清掉指向不存在的东西的编号、每个项目补一个栏目、排好左边栏（没有项目时什么都不做）

        RefreshDefault();
        BuildChoices();
    }

    public static void Save()
    {
        try
        {
            Directory.CreateDirectory(Dir);
            var tmp = FilePath + ".tmp";
            File.WriteAllText(tmp, JsonSerializer.Serialize(Config, Options));
            File.Move(tmp, FilePath, true);
        }
        catch { }
    }

    /// <summary>
    /// AI 改面板之前，把整份面板数据原样存一份到数据文件夹的 panel-backups 里（保留最近 20 份），返回备份的位置。
    /// 存不成会抛出来——调用的地方看到异常就不改了。
    /// </summary>
    public static string BackupPanel()
    {
        Directory.CreateDirectory(Dir);
        var folder = Path.Combine(Dir, "panel-backups");
        Directory.CreateDirectory(folder);
        var target = Path.Combine(folder, $"config-{DateTime.Now:yyyyMMdd-HHmmss-fff}.json");
        File.WriteAllText(target, JsonSerializer.Serialize(Config, Options));
        foreach (var old in Directory.GetFiles(folder, "config-*.json").OrderByDescending(f => f).Skip(20))
            try { File.Delete(old); } catch { }
        return target;
    }

    /// <summary>把第一版（按栏目类型）的数据搬到第二版（栏目 = 一组方框）。有内容的都保留，空的重复栏目去掉。</summary>
    static void Migrate()
    {
        var old = Config.Sections.ToList();
        Config.Sections.Clear();
        if (old.Count > 0)
        {
            Config.Sections.Add(Templates.Overview());
            Config.Sections.Add(Templates.Team());
        }

        foreach (var s in old)
        {
            switch (s.LegacyType)
            {
                case "Workflow":
                {
                    var sec = Templates.Workflow(s.Name, sample: false);
                    sec.Icon = s.Icon;
                    var w = sec.Widgets[0];
                    w.WorkflowInput = s.WorkflowInput ?? "";
                    w.AiId = s.AiId ?? "";
                    w.Steps.Clear();
                    foreach (var step in s.Steps ?? new()) w.Steps.Add(step);
                    Config.Sections.Add(sec);
                    break;
                }
                case "Todo":
                {
                    var sec = Templates.Todo(s.Name);
                    sec.Icon = s.Icon;
                    sec.Widgets[0].AiId = s.AiId ?? "";
                    foreach (var t in s.Todos ?? new()) sec.Widgets[0].Todos.Add(t);
                    Config.Sections.Add(sec);
                    break;
                }
                case "Notes" when !string.IsNullOrWhiteSpace(s.NoteText):
                    Config.Sections.Add(Templates.SingleNote(s.Name, s.Icon, s.NoteText));
                    break;
                case "Chat" when s.Messages is { Count: > 0 }:
                {
                    // 旧的“AI 对话”栏目没有对应的主体，把记录原样存成一页文字，不丢内容。
                    var sb = new StringBuilder();
                    foreach (var m in s.Messages)
                        sb.AppendLine((m.Role == "user" ? "我" : m.AiName) + "：" + m.Content).AppendLine();
                    Config.Sections.Add(Templates.SingleNote(s.Name + "（旧对话记录）", s.Icon, sb.ToString()));
                    break;
                }
                case null:
                    Config.Sections.Add(s);     // 已经是新格式
                    break;
                // 其余（空的对话 / 笔记 / 旧版团队）已被“总览”和“AI 团队”取代，不再保留。
            }
        }
        Config.Version = CurrentVersion;
    }

    static void SeedAgents()
    {
        var lead = new Agent
        {
            Name = "总管", X = 230, Y = 40,
            Role = "负责理解我的需求、安排分工、把关结果。复杂的事先拆开，再交给合适的下级去做。"
        };
        var writer = new Agent
        {
            Name = "写作助手", ParentId = lead.Id, X = 70, Y = 190,
            Role = "负责写作、润色、整理资料。"
        };
        var coder = new Agent
        {
            Name = "编程助手", ParentId = lead.Id, X = 390, Y = 190,
            Role = "负责阅读、优化和修改代码。动手修改前先说明打算改什么。"
        };
        Config.Agents.Add(lead);
        Config.Agents.Add(writer);
        Config.Agents.Add(coder);
    }

    // ───────────────────────── AI 接入 ─────────────────────────

    /// <summary>按 id 找 AI；找不到时退回默认 AI，再退回第一个已启用的 AI。</summary>
    public static AiProfile FindAi(string id)
    {
        return Ais.FirstOrDefault(a => a.Id == id && !string.IsNullOrEmpty(id))
            ?? Ais.FirstOrDefault(a => a.Id == Config.DefaultAiId && a.Enabled)
            ?? Ais.FirstOrDefault(a => a.Enabled);
    }

    public static void SetDefault(AiProfile ai)
    {
        Config.DefaultAiId = ai?.Id ?? "";
        RefreshDefault();
    }

    public static void RefreshDefault()
    {
        if (Ais.Count > 0 && Ais.All(a => a.Id != Config.DefaultAiId))
            Config.DefaultAiId = Ais[0].Id;
        foreach (var a in Ais) a.IsDefault = a.Id == Config.DefaultAiId;
    }

    static void BuildChoices()
    {
        AiChoices.Clear();
        AiChoices.Add(FollowDefault);
        foreach (var a in Ais) AiChoices.Add(a);

        // 逐项同步而不是整表重建，否则下拉框会在重建的瞬间丢掉已选中的 AI。
        Ais.CollectionChanged += (_, e) =>
        {
            if (e.Action == NotifyCollectionChangedAction.Add)
                AiChoices.Insert(Math.Min(e.NewStartingIndex + 1, AiChoices.Count), (AiProfile)e.NewItems[0]);
            else if (e.Action == NotifyCollectionChangedAction.Remove)
                AiChoices.Remove((AiProfile)e.OldItems[0]);
        };
    }

    // ───────────────────────── 操作记录 ─────────────────────────

    /// <summary>AI 每一次动用权限（看会话、读写文件、运行命令、派活）都记一行，方便事后查。</summary>
    public static void Audit(Agent agent, string action, string outcome)
    {
        try
        {
            Directory.CreateDirectory(Dir);
            var line = $"{DateTime.Now:yyyy-MM-dd HH:mm:ss}\t{agent?.Name}\t{action.Replace('\n', ' ')}\t{outcome.Replace('\n', ' ')}";
            File.AppendAllText(Path.Combine(Dir, "audit.log"), line + Environment.NewLine, Encoding.UTF8);
        }
        catch { }
    }
}
