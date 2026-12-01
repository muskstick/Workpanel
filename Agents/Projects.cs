using System.Collections.ObjectModel;
using System.ComponentModel;

namespace Workpanel;

/// <summary>
/// 一张 AI 团队画布上画哪些方框、各自在哪。scope：画布属于哪个项目（"" = 最上层）。
/// 画布上有：属于这一层的主体，加上直接放在这一层里的小项目的总管（代表整个小项目，位置记在项目上，
/// 因为同一位总管在自己项目的画布上还有一个位置，两张画布各排各的，互不打乱）。
/// </summary>
public sealed class Scene
{
    public string Scope { get; }
    public List<Agent> Boxes { get; }
    readonly Dictionary<Agent, Project> via = new();

    public Scene(string scope)
    {
        Scope = scope ?? "";
        Boxes = new List<Agent>();
        foreach (var a in Store.Config.Agents)
        {
            if (a.ProjectId == Scope) { Boxes.Add(a); continue; }
            if (Projects.LedBy(a) is { } p && p.ParentProjectId == Scope && p.Id == a.ProjectId)
            {
                Boxes.Add(a);
                via[a] = p;
            }
        }
    }

    public bool Has(Agent a) => a != null && Boxes.Contains(a);

    /// <summary>这个方框代表放在这一层里的一个小项目（它是那个项目的总管）；不是的话为 null。</summary>
    public Project Via(Agent a) => a != null && via.TryGetValue(a, out var p) ? p : null;

    public double X(Agent a) => Via(a) is { } p ? p.X : a.X;
    public double Y(Agent a) => Via(a) is { } p ? p.Y : a.Y;

    public void Move(Agent a, double x, double y)
    {
        if (Via(a) is { } p) { p.X = x; p.Y = y; }
        else { a.X = x; a.Y = y; }
    }

    /// <summary>a 的上级在不在这张画布上；在的话返回它，不在（或没有上级）返回 null。</summary>
    public Agent ParentIn(Agent a) => Org.Parent(a) is { } p && Has(p) && p != a ? p : null;

    public Dictionary<string, (double X, double Y)> Positions() => Boxes.ToDictionary(a => a.Id, a => (X(a), Y(a)));
}

/// <summary>新建项目时用户在对话框里填的东西。</summary>
public sealed class ProjectRequest
{
    public string Name = "", Folder = "", ParentProjectId = "";
    /// <summary>选一位已有的主体当总管；null = 新建一位，名字是 NewLeadName。</summary>
    public Agent Lead;
    public string NewLeadName = "";
    /// <summary>选已有的主体当总管时，它的下级要不要一起带进项目。</summary>
    public bool BringSubs = true;
}

/// <summary>
/// 项目：每个项目是一个独立的 AI 团队（一位总管 + 成员），项目里还能放小项目；最上面可以有一位总监管所有的项目。
/// 这里的每个改动都只由用户在界面上发起：AI 的工具（AgentTools、PanelTools、工作台自带通道）一律碰不到项目、成员和上下级。
/// 规矩（每个改动都守住）：
/// · 成员只属于一个项目；项目里的上下级只连同一个项目的人；
/// · 项目总管的上级跟着项目走：大项目的总管，最上层的项目由总监管（没有总监就直接对用户负责）；
/// · 项目套项目不能套成圈；总监不属于任何项目，也不当哪个项目的总管。
/// 放进项目、当上总管都不会多给任何权限。
/// </summary>
public static class Projects
{
    static AppConfig C => Store.Config;
    public static ObservableCollection<Project> All => C.Projects;

    /// <summary>项目的结构变了（新建、删除、移动、换总管、换总监、成员进出）：画布、左边栏跟着刷新。</summary>
    public static event Action Changed;

    /// <summary>正在一次改好几处（中途的状态不完整）：画布先别跟着每一处重画，等 Changed。</summary>
    public static bool Applying { get; private set; }

    public static Project Find(string id) => string.IsNullOrEmpty(id) ? null : All.FirstOrDefault(p => p.Id == id);
    public static Project Of(Agent a) => Find(a?.ProjectId);
    public static Project LedBy(Agent a) => a == null || string.IsNullOrEmpty(a.Id) ? null : All.FirstOrDefault(p => p.LeadId == a.Id);
    public static Agent Lead(Project p) => Org.Find(p?.LeadId);
    public static Agent Director => Org.Find(C.DirectorId);
    public static bool IsDirector(Agent a) => a != null && !string.IsNullOrEmpty(C.DirectorId) && a.Id == C.DirectorId;
    public static Project Parent(Project p) => Find(p?.ParentProjectId);

    /// <summary>直接放在 p 里的小项目；p 为 null 时是最上层的项目。</summary>
    public static List<Project> Children(Project p) => All.Where(x => x.ParentProjectId == (p?.Id ?? "") && x != p).ToList();

    public static List<Project> Descendants(Project p)
    {
        var result = new List<Project>();
        var queue = new Queue<Project>(Children(p));
        while (queue.Count > 0 && result.Count <= All.Count)
        {
            var next = queue.Dequeue();
            if (next == p || result.Contains(next)) continue;
            result.Add(next);
            foreach (var c in Children(next)) queue.Enqueue(c);
        }
        return result;
    }

    /// <summary>从最上层往下数，p 在第几层（最上层的项目是 0）。</summary>
    public static int Depth(Project p)
    {
        var depth = 0;
        var seen = new HashSet<Project>();
        for (var up = Parent(p); up != null && seen.Add(up) && depth < 50; up = Parent(up)) depth++;
        return depth;
    }

    /// <summary>“大项目 › 小项目”这样的全名。</summary>
    public static string PathName(Project p)
    {
        if (p == null) return "最上层";
        var names = new List<string> { p.Name };
        var seen = new HashSet<Project> { p };
        for (var up = Parent(p); up != null && seen.Add(up) && names.Count < 50; up = Parent(up)) names.Insert(0, up.Name);
        return string.Join(" › ", names);
    }

    /// <summary>所有项目，大项目在前、小项目紧跟在它后面（给下拉框用）。</summary>
    public static List<Project> TreeOrder()
    {
        var list = new List<Project>();
        void Walk(Project p)
        {
            if (list.Contains(p)) return;
            list.Add(p);
            foreach (var c in Children(p)) Walk(c);
        }
        foreach (var top in Children(null)) Walk(top);
        foreach (var p in All) if (!list.Contains(p)) list.Add(p);       // 数据里万一有圈：照样列出来
        return list;
    }

    /// <summary>项目总管的上级应该是谁：大项目的总管；最上层的项目由总监管（没有总监就是 null，直接对用户负责）。</summary>
    public static Agent OuterBoss(Project p) => Parent(p) is { } up ? Lead(up) : Director;

    /// <summary>scope（"" = 最上层）这一层的“头”：项目的总管，最上层是总监。</summary>
    public static Agent HeadOf(string scope) => string.IsNullOrEmpty(scope) ? Director : Lead(Find(scope));

    public static Section SectionOf(Project p) => p == null ? null : C.Sections.FirstOrDefault(s => s.ProjectId == p.Id);

    /// <summary>显示最上层团队的栏目：左边栏第一个放着团队图、又不是项目栏目的栏目（用户删光了就没有）。</summary>
    public static Section TopTeamSection() =>
        C.Sections.FirstOrDefault(s => s.ProjectId.Length == 0 && s.Widgets?.Any(w => w?.Type == WidgetType.Org) == true);

    public static string Label(Agent a) =>
        IsDirector(a) ? "总监" : LedBy(a) is { } p ? $"项目「{p.Name}」的总管" : Of(a) is { } q ? $"项目「{q.Name}」的成员" : "";

    // ───────────────────────── 上下级能不能这样连 ─────────────────────────

    /// <summary>用户想让 boss 当 sub 的上级：可以返回 null，不行返回原因。画布连线、「上级」下拉框、撤销都走这里。</summary>
    public static string LinkProblem(Agent boss, Agent sub)
    {
        if (boss == sub) return "不能当自己的上级";
        if (sub.ParentId == boss.Id) return $"「{boss.Name}」本来就是「{sub.Name}」的上级";
        if (Org.Descendants(sub).Contains(boss)) return $"「{boss.Name}」在「{sub.Name}」下面，这样会连成一个圈";
        if (IsDirector(sub)) return $"「{sub.Name}」是总监，在最上面，没有上级";
        if (LedBy(sub) is { } led) return $"「{sub.Name}」是项目「{led.Name}」的总管，它的上级跟着项目走（在项目设置里改）";
        if ((boss.ProjectId ?? "") != (sub.ProjectId ?? ""))
            return $"「{boss.Name}」和「{sub.Name}」不在同一个项目里";
        return null;
    }

    /// <summary>主体改名能不能用这个名字：空的、太长、和别的主体重名都不行（派活、看会话都按名字找人）。</summary>
    public static string NameProblem(Agent a, string name)
    {
        var clean = (name ?? "").Trim().Trim('「', '」', '"', '\'');
        if (clean.Length == 0) return "名称不能为空";
        if (clean.Length > 40) return "名称太长了，请控制在 40 个字以内";
        var other = Store.Config.Agents.FirstOrDefault(x => x != a &&
            (string.Equals(x.Name?.Trim(), clean, StringComparison.OrdinalIgnoreCase) || x.Id == clean));
        return other != null ? $"已经有一个叫「{other.Name}」的主体了（派活和查看会话都按名字找人，不能重名）" : null;
    }

    static string BusyIn(IEnumerable<Agent> agents) =>
        agents.FirstOrDefault(a => a is { IsBusy: true }) is { } busy ? $"「{busy.Name}」正在处理任务，等它做完再改" : null;

    // ───────────────────────── 读进来时整理一遍 ─────────────────────────

    /// <summary>
    /// 读设置文件时调用：只清掉指向不存在的东西的编号、补上缺的栏目，不弹任何框，也不存盘。
    /// 上下级（ParentId）一律不动：改了就等于让别的主体能派活给它、看它的会话。不合规矩的地方列在画布的「团队设置」里，由用户处理。
    /// </summary>
    public static void Repair()
    {
        C.Projects ??= new();
        foreach (var p in All.ToList())
        {
            if (string.IsNullOrEmpty(p.Id)) All.Remove(p);
        }
        foreach (var p in All)
        {
            if (p.ParentProjectId.Length > 0 && (p.ParentProjectId == p.Id || Find(p.ParentProjectId) == null)) p.ParentProjectId = "";
            if (p.LeadId.Length > 0 && Org.Find(p.LeadId) == null) p.LeadId = "";
        }
        // 项目套成了圈：圈上的一个改成放在最上层
        foreach (var p in All)
        {
            var seen = new HashSet<Project> { p };
            for (var up = Parent(p); up != null; up = Parent(up))
                if (!seen.Add(up)) { p.ParentProjectId = ""; break; }
        }
        // 一位主体只当一个项目的总管；总管属于自己的项目
        var leads = new HashSet<string>();
        foreach (var p in All)
        {
            if (p.LeadId.Length == 0) continue;
            if (!leads.Add(p.LeadId)) { p.LeadId = ""; continue; }
            if (Lead(p) is { } lead) lead.ProjectId = p.Id;
        }
        foreach (var a in C.Agents)
            if (a.ProjectId.Length > 0 && Find(a.ProjectId) == null) a.ProjectId = "";
        if (C.DirectorId.Length > 0 && (Director == null || Director.ProjectId.Length > 0 || LedBy(Director) != null)) C.DirectorId = "";

        // 栏目：每个项目一个；指向不存在的项目的栏目变回普通栏目（里面的东西都留着）
        var claimed = new HashSet<string>();
        foreach (var s in C.Sections)
        {
            if (s.ProjectId.Length == 0) continue;
            if (Find(s.ProjectId) == null || !claimed.Add(s.ProjectId)) s.ProjectId = "";
        }
        foreach (var p in All)
        {
            var s = SectionOf(p);
            if (s == null) C.Sections.Add(s = Templates.Project(p.Name, p.Id));
            if (s.Name != p.Name && s.Name.Trim().Length > 0) p.Name = s.Name;      // 名字以左边栏为准（用户就在那里改）
        }
        foreach (var s in C.Sections) Bind(s);
        ArrangeSections();
    }

    /// <summary>不合规矩、但读进来时没有自动改的地方（给用户看）。</summary>
    public static List<string> Problems()
    {
        var list = new List<string>();
        foreach (var a in C.Agents)
        {
            var boss = Org.Parent(a);
            if (LedBy(a) is { } led)
            {
                var want = OuterBoss(led);
                if (boss != want)
                    list.Add($"「{a.Name}」是项目「{led.Name}」的总管，它的上级应该是{(want == null ? "空的（直接对你负责）" : $"「{want.Name}」")}，现在是{(boss == null ? "空的" : $"「{boss.Name}」")}。");
            }
            else if (boss != null && boss.ProjectId != a.ProjectId)
                list.Add($"「{a.Name}」和它的上级「{boss.Name}」不在同一个项目里。");
        }
        if (Director is { } d && Org.Parent(d) != null) list.Add($"总监「{d.Name}」有上级「{Org.Parent(d).Name}」。");
        foreach (var g in C.Agents.GroupBy(a => (a.Name ?? "").Trim().ToLowerInvariant()).Where(g => g.Count() > 1))
            list.Add($"有 {g.Count()} 个主体都叫「{g.First().Name}」：派活和查看会话时会认错人，请改成不同的名字。");
        return list;
    }

    // ───────────────────────── 左边栏：每个项目一个栏目 ─────────────────────────

    /// <summary>项目栏目的名字就是项目的名字：用户在左边栏或标题里改了，项目跟着改。</summary>
    static void Bind(Section s)
    {
        s.PropertyChanged -= Section_Changed;
        s.PropertyChanged += Section_Changed;
    }

    static void Section_Changed(object sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName != nameof(Section.Name) || sender is not Section s || Find(s.ProjectId) is not { } p) return;
        if (s.Name.Trim().Length > 0 && p.Name != s.Name) { p.Name = s.Name; Changed?.Invoke(); }
    }

    /// <summary>
    /// 把左边栏排成“大项目下面紧跟着它的小项目”，并算好每个项目栏目缩进几格。
    /// 只用 Move 挪位置（不删了再加：那样会把正在显示的栏目和它的方框丢掉）。别的栏目的先后不变。
    /// </summary>
    public static void ArrangeSections()
    {
        var sections = C.Sections;
        var target = Flatten(sections.ToList());
        Apply(target);
        foreach (var s in sections)
            s.Depth = Find(s.ProjectId) is { } p ? Depth(p) : 0;
    }

    /// <summary>按现在的先后，排成树再摊平：根是普通栏目和最上层（或上一层没有栏目）的项目栏目，项目栏目的孩子是它的小项目。</summary>
    static List<Section> Flatten(List<Section> order)
    {
        Section ParentSection(Section s) =>
            Find(s.ProjectId) is { } p && Parent(p) is { } up && SectionOf(up) is { } ps && ps != s ? ps : null;

        var result = new List<Section>();
        var seen = new HashSet<Section>();
        void Walk(Section s)
        {
            if (!seen.Add(s)) return;
            result.Add(s);
            foreach (var child in order.Where(x => ParentSection(x) == s)) Walk(child);
        }
        foreach (var s in order.Where(x => ParentSection(x) == null)) Walk(s);
        foreach (var s in order) if (!seen.Contains(s)) Walk(s);        // 圈：照样排上
        return result;
    }

    static void Apply(List<Section> target)
    {
        var sections = C.Sections;
        for (var i = 0; i < target.Count; i++)
        {
            var j = sections.IndexOf(target[i]);
            if (j >= 0 && j != i) sections.Move(j, i);
        }
    }

    /// <summary>上移 / 下移一个栏目：项目栏目连同它的小项目整块一起挪；小项目只在同一个大项目里面挪。</summary>
    public static void MoveBlock(Section s, int offset)
    {
        var order = C.Sections.ToList();
        var flat = Flatten(order);
        Section ParentSection(Section x) =>
            Find(x.ProjectId) is { } p && Parent(p) is { } up && SectionOf(up) is { } ps && ps != x ? ps : null;
        var parent = ParentSection(s);
        var siblings = flat.Where(x => ParentSection(x) == parent).ToList();
        var i = siblings.IndexOf(s);
        var j = i + offset;
        if (i < 0 || j < 0 || j >= siblings.Count) return;
        // 在“先后顺序”里把 s 挪到相邻那位的前面（上移）或后面（下移），再摊平（孩子跟着各自的大项目走）
        order.Remove(s);
        var neighbor = siblings[j];
        var at = order.IndexOf(neighbor);
        order.Insert(offset < 0 ? at : at + 1, s);
        Apply(Flatten(order));
        foreach (var x in C.Sections) x.Depth = Find(x.ProjectId) is { } p ? Depth(p) : 0;
    }

    // ───────────────────────── 结构改动（只从界面上调用） ─────────────────────────

    static void Done(Agent who, string what)
    {
        Store.Audit(who, what, "已生效");
        Applying = false;
        ArrangeSections();
        Changed?.Invoke();
        Store.Save();
    }

    /// <summary>第一次有项目之前，把设置文件原样留一份：万一换回不认识项目的旧版本，项目的信息还找得回来。</summary>
    static void KeepCopy()
    {
        try
        {
            if (All.Count == 0 && File.Exists(Store.FilePath))
                File.Copy(Store.FilePath, Path.Combine(Store.Dir, "config.before-projects.json"), false);
        }
        catch { }
    }

    /// <summary>scope 里可以当新项目总管的主体：这一层的主体，不是总监、不是别的项目的总管。</summary>
    public static List<Agent> LeadCandidates(string scope) =>
        C.Agents.Where(a => a.ProjectId == (scope ?? "") && !IsDirector(a) && LedBy(a) == null).ToList();

    /// <summary>建一个项目，返回它的栏目。不行时抛出 InvalidOperationException，消息就是给用户看的原因。</summary>
    public static Section Create(ProjectRequest r)
    {
        var name = (r.Name ?? "").Trim();
        if (name.Length == 0) throw new InvalidOperationException("请给项目起个名字。");
        if (name.Length > 40) throw new InvalidOperationException("项目名字太长了，请控制在 40 个字以内。");
        var parentScope = r.ParentProjectId ?? "";
        if (parentScope.Length > 0 && Find(parentScope) == null) throw new InvalidOperationException("选的大项目已经不在了。");

        var lead = r.Lead;
        List<Agent> bring = new();
        if (lead != null)
        {
            if (!C.Agents.Contains(lead)) throw new InvalidOperationException("选的总管已经删掉了。");
            if (!LeadCandidates(parentScope).Contains(lead))
                throw new InvalidOperationException($"「{lead.Name}」不能当这个项目的总管：它要和项目在同一层，而且不是总监、也不是别的项目的总管。");
            if (r.BringSubs) bring = Org.Descendants(lead).Where(d => d.ProjectId == parentScope && LedBy(d) == null && !IsDirector(d)).ToList();
            if (BusyIn(new[] { lead }.Concat(bring).Concat(Org.Children(lead))) is { } busy) throw new InvalidOperationException(busy + "。");
        }
        else if (NameProblem(null, r.NewLeadName) is { } problem) throw new InvalidOperationException("总管的名字不行：" + problem + "。");

        KeepCopy();
        var parentScene = new Scene(parentScope);
        var p = new Project { Name = name, Folder = (r.Folder ?? "").Trim(), ParentProjectId = parentScope };
        Applying = true;
        try
        {
            All.Add(p);
            var outer = OuterBoss(p);
            if (lead != null)
            {
                // 它在上一层画布上的位置，留给代表这个项目的方框；在项目自己的画布上，它和带进来的下级整体挪到左上角，相对位置不变
                (p.X, p.Y) = (parentScene.X(lead), parentScene.Y(lead));
                var group = bring.Append(lead).ToList();
                var dx = Org.Margin - group.Min(a => a.X);
                var dy = Org.Margin - group.Min(a => a.Y);
                if (!r.BringSubs)
                    foreach (var kid in Org.Children(lead).Where(k => k.ProjectId == parentScope)) kid.ParentId = lead.ParentId;    // 留在原地的下级交给它原来的上级
                foreach (var a in group) { a.ProjectId = p.Id; a.X = Math.Max(0, a.X + dx); a.Y = Math.Max(0, a.Y + dy); }
                lead.ParentId = outer?.Id ?? "";
                // 原来就压在一起的，挪到旁边空地
                var placed = new Scene(p.Id);
                foreach (var a in bring)
                    if (!Org.IsFree(placed, a.X, a.Y, a)) (a.X, a.Y) = Org.FreeSpot(placed, a.X, a.Y, a);
            }
            else
            {
                lead = new Agent
                {
                    Name = r.NewLeadName.Trim(), ProjectId = p.Id, X = Org.Margin, Y = Org.Margin,
                    Role = $"负责项目「{name}」：理解交下来的任务，拆开交给下级去做；下级汇报后认真检查，合格就验收通过，不合格就打回并写清楚哪里不行，直到都做好了再向上汇报。",
                    ParentId = outer?.Id ?? "",
                    WorkDir = DefaultWorkDir(p, null)
                };
                lead.WorkDirFromProject = lead.WorkDir.Length > 0;
                (p.X, p.Y) = outer != null && parentScene.Has(outer) ? Org.SpotForNewChild(parentScene, outer) : Org.FreeSpot(parentScene, Org.Margin, Org.Margin);
                C.Agents.Add(lead);
            }
            p.LeadId = lead.Id;

            // 栏目先加在最后：Done 里整理左边栏时，小项目会挪到大项目那一块的最后
            var section = Templates.Project(name, p.Id);
            Bind(section);
            C.Sections.Add(section);
            Done(lead, $"用户新建了项目「{PathName(p)}」，由它当总管" + (bring.Count > 0 ? $"，带进来 {bring.Count} 个下级" : ""));
            return section;
        }
        finally { Applying = false; }
    }

    /// <summary>
    /// 在项目里新建主体时，工作目录默认填什么：项目文件夹。外部智能体（ACP）除外——它的工作目录就是它开工的地方，
    /// 不看文件权限，填上就等于给了它，所以留空，由用户自己决定。
    /// </summary>
    public static string DefaultWorkDir(Project p, string aiId)
    {
        if (p == null || p.Folder.Length == 0) return "";
        return Store.FindAi(aiId) is { IsAgent: true, IsClaudeCode: false } ? "" : p.Folder;
    }

    /// <summary>
    /// 把一个主体（连同它下面的人）挪到另一个项目（"" = 最上层）。挪过去以后它的上级是那个项目的总管（最上层就没有上级）。
    /// 返回给用户看的一句话。不行时抛出 InvalidOperationException。
    /// </summary>
    public static string MoveAgent(Agent a, string targetScope)
    {
        targetScope ??= "";
        if (IsDirector(a)) throw new InvalidOperationException($"「{a.Name}」是总监，不属于任何项目。");
        if (LedBy(a) is { } led) throw new InvalidOperationException($"「{a.Name}」是项目「{led.Name}」的总管，要挪就挪整个项目（在项目设置里改它属于哪个大项目）。");
        if (a.ProjectId == targetScope) throw new InvalidOperationException("它本来就在这里。");
        var target = Find(targetScope);
        if (targetScope.Length > 0 && target == null) throw new InvalidOperationException("那个项目已经不在了。");
        var group = new List<Agent> { a };
        foreach (var d in Org.Descendants(a))
        {
            if (d.ProjectId != a.ProjectId || LedBy(d) != null || IsDirector(d))
                throw new InvalidOperationException($"「{a.Name}」下面的「{d.Name}」不在同一个项目里，先把上下级理顺再挪。");
            group.Add(d);
        }
        if (BusyIn(group) is { } busy) throw new InvalidOperationException(busy + "。");

        var boss = target == null ? null : Lead(target);
        var scene = new Scene(targetScope);
        var (x, y) = boss != null && scene.Has(boss) ? Org.SpotForNewChild(scene, boss) : Org.FreeSpot(scene, Org.Margin, Org.Margin);
        var dx = x - a.X;
        var dy = y - a.Y;
        var from = Of(a);
        Applying = true;
        try
        {
            foreach (var m in group) { m.ProjectId = targetScope; m.X = Math.Max(0, m.X + dx); m.Y = Math.Max(0, m.Y + dy); }
            a.ParentId = boss?.Id ?? "";
            var placed = new Scene(targetScope);
            foreach (var m in group.Skip(1))
                if (!Org.IsFree(placed, m.X, m.Y, m)) (m.X, m.Y) = Org.FreeSpot(placed, m.X, m.Y, m);
            Done(a, $"用户把它从{(from == null ? "最上层" : $"项目「{from.Name}」")}挪到了{(target == null ? "最上层" : $"项目「{target.Name}」")}" +
                    (group.Count > 1 ? $"，下面的 {group.Count - 1} 个主体一起挪了过去" : ""));
        }
        finally { Applying = false; }
        return $"已把「{a.Name}」" + (group.Count > 1 ? $"和它下面的 {group.Count - 1} 个主体" : "") +
               $"挪到{(target == null ? "最上层" : $"项目「{target.Name}」")}。" +
               (boss != null ? $"它的上级现在是总管「{boss.Name}」：总管可以派活给它、看它的会话。" : "它现在没有上级，直接对你负责。") +
               "权限都没有变。";
    }

    /// <summary>把项目 p（连同它的团队和小项目）放进另一个大项目（"" = 最上层）。返回给用户看的一句话。</summary>
    public static string MoveProject(Project p, string newParentId)
    {
        newParentId ??= "";
        if (p.ParentProjectId == newParentId) throw new InvalidOperationException("它本来就在这里。");
        var newParent = Find(newParentId);
        if (newParentId.Length > 0 && newParent == null) throw new InvalidOperationException("那个大项目已经不在了。");
        if (newParent == p || Descendants(p).Contains(newParent)) throw new InvalidOperationException("不能把项目放进它自己或它下面的小项目里，那样会套成一个圈。");
        var lead = Lead(p);
        if (BusyIn(new[] { lead }) is { } busy) throw new InvalidOperationException(busy + "。");

        var oldParent = p.ParentProjectId;
        Applying = true;
        try
        {
            p.ParentProjectId = newParentId;
            var outer = OuterBoss(p);
            if (lead != null && !Org.SetParent(lead, outer))
            {
                p.ParentProjectId = oldParent;
                throw new InvalidOperationException("这样会让上下级连成一个圈，没有挪。");
            }
            var scene = new Scene(newParentId);
            if (lead != null)
                (p.X, p.Y) = outer != null && scene.Has(outer) ? Org.SpotForNewChild(scene, outer, lead) : Org.FreeSpot(scene, Org.Margin, Org.Margin, lead);
            Done(lead, $"用户把项目「{p.Name}」挪到了{(newParent == null ? "最上层" : $"项目「{newParent.Name}」里面")}");
            return $"已把项目「{p.Name}」挪到{(newParent == null ? "最上层" : $"「{newParent.Name}」里面")}。" +
                   (lead == null ? "" : outer != null ? $"它的总管「{lead.Name}」现在向「{outer.Name}」汇报。" : $"它的总管「{lead.Name}」现在直接对你负责。");
        }
        finally { Applying = false; }
    }

    /// <summary>换项目的总管（必须是这个项目的成员）。原来的总管留在项目里，归新总管管。</summary>
    public static string SetLead(Project p, Agent newLead)
    {
        var old = Lead(p);
        if (newLead == null || newLead == old) throw new InvalidOperationException("没有换。");
        if (newLead.ProjectId != p.Id || LedBy(newLead) != null) throw new InvalidOperationException($"「{newLead.Name}」不是这个项目的成员。");
        var subLeads = Children(p).Select(Lead).Where(l => l != null).ToList();
        if (BusyIn(new[] { old, newLead }.Concat(subLeads)) is { } busy) throw new InvalidOperationException(busy + "。");

        Applying = true;
        try
        {
            var outer = OuterBoss(p);
            newLead.ParentId = outer?.Id ?? "";
            p.LeadId = newLead.Id;
            if (old != null)
            {
                old.ParentId = newLead.Id;
                (old.X, old.Y, newLead.X, newLead.Y) = (newLead.X, newLead.Y, old.X, old.Y);
            }
            foreach (var l in subLeads) l.ParentId = newLead.Id;
            Done(newLead, $"用户让它当项目「{p.Name}」的总管" + (old != null ? $"（原来是「{old.Name}」）" : ""));
        }
        finally { Applying = false; }
        return $"项目「{p.Name}」的总管换成了「{newLead.Name}」" + (old != null ? $"，「{old.Name}」留在项目里归它管" : "") + "。权限都没有变。";
    }

    /// <summary>选总监（null = 不要总监）。最上层项目的总管都向总监汇报。</summary>
    public static string SetDirector(Agent d)
    {
        var old = Director;
        if (d == old) throw new InvalidOperationException("没有换。");
        if (d != null && (d.ProjectId.Length > 0 || LedBy(d) != null))
            throw new InvalidOperationException($"「{d.Name}」在项目里，或者是某个项目的总管：总监要在最上层，不属于任何项目。");
        var leads = Children(null).Select(Lead).Where(l => l != null).ToList();
        if (BusyIn(leads.Append(d).Append(old)) is { } busy) throw new InvalidOperationException(busy + "。");

        Applying = true;
        try
        {
            if (d != null) d.ParentId = "";
            C.DirectorId = d?.Id ?? "";
            foreach (var l in leads) l.ParentId = d?.Id ?? "";
            Done(d ?? old, d != null ? "用户让它当总监，管所有最上层的项目" : $"用户取消了总监（原来是「{old?.Name}」）");
        }
        finally { Applying = false; }
        return d != null
            ? $"「{d.Name}」现在是总监：最上层的 {leads.Count} 个项目的总管都向它汇报，它可以派活给这些总管，" +
              (C.ViewAllDescendants ? "也能看所有项目里每个主体的会话。" : "也能看这些总管的会话。") + "它的权限没有变。"
            : "已取消总监：最上层项目的总管直接对你负责。";
    }

    /// <summary>删除项目之前问用户的话：成员回到哪里、小项目挪到哪里、小项目的总管改向谁汇报（新上级能派活、看会话）。</summary>
    public static string DeleteQuestion(Project p)
    {
        var members = C.Agents.Count(a => a.ProjectId == p.Id);
        var subs = Children(p);
        var up = Parent(p);
        var where = up == null ? "最上层" : $"项目「{up.Name}」";
        var head = HeadOf(p.ParentProjectId);
        var lines = $"确定删除项目「{p.Name}」吗？\n\n· 它的 {members} 个主体回到{where}，会话和权限都留着；\n";
        if (subs.Count > 0)
        {
            lines += $"· 它里面的 {subs.Count} 个小项目挪到{(up == null ? "最上层" : $"「{up.Name}」里面")}；\n";
            foreach (var q in subs)
                if (Lead(q) is { } l)
                    lines += head != null
                        ? $"· 小项目「{q.Name}」的总管「{l.Name}」改向「{head.Name}」汇报：「{head.Name}」可以把任务派给它、看它的会话；\n"
                        : $"· 小项目「{q.Name}」的总管「{l.Name}」改为直接对你负责；\n";
        }
        return lines + "· 左边栏的这个栏目和里面的方框会删掉。";
    }

    /// <summary>删除项目：成员回到上一层（总管照旧向原来的上级汇报），小项目也挪到上一层，栏目删掉。主体和会话都留着。</summary>
    public static string Delete(Project p)
    {
        var members = C.Agents.Where(a => a.ProjectId == p.Id).ToList();
        var subs = Children(p);
        var subLeads = subs.Select(Lead).Where(l => l != null).ToList();
        if (BusyIn(members.Concat(subLeads)) is { } busy) throw new InvalidOperationException(busy + "。");

        var up = p.ParentProjectId;
        var lead = Lead(p);
        Applying = true;
        try
        {
            // 成员回到上一层：整体平移到代表这个项目的方框那里，再把压在别人身上的挪开
            var dx = lead == null ? 0 : p.X - lead.X;
            var dy = lead == null ? 0 : p.Y - lead.Y;
            foreach (var m in members) { m.ProjectId = up; m.X = Math.Max(0, m.X + dx); m.Y = Math.Max(0, m.Y + dy); }
            // 小项目也挪到上一层：代表它们的方框跟着成员一起平移
            foreach (var q in subs) { q.ParentProjectId = up; q.X = Math.Max(0, q.X + dx); q.Y = Math.Max(0, q.Y + dy); }
            All.Remove(p);
            var newOuter = HeadOf(up);
            foreach (var l in subLeads) l.ParentId = newOuter?.Id ?? "";
            var scene = new Scene(up);
            foreach (var m in members.Where(m => m != lead).Concat(subLeads))
                if (scene.Has(m) && !Org.IsFree(scene, scene.X(m), scene.Y(m), m))
                {
                    var (x, y) = Org.FreeSpot(scene, scene.X(m), scene.Y(m), m);
                    scene.Move(m, x, y);
                }
            if (SectionOf(p) is { } s) C.Sections.Remove(s);
            Done(lead, $"用户删除了项目「{p.Name}」，{members.Count} 个成员回到了{(Find(up) is { } u ? $"项目「{u.Name}」" : "最上层")}");
        }
        finally { Applying = false; }
        return $"已删除项目「{p.Name}」。{members.Count} 个成员回到了{(Find(up) is { } upper ? $"项目「{upper.Name}」" : "最上层")}，会话都还在。";
    }

    public static void SetFolder(Project p, string folder)
    {
        folder = (folder ?? "").Trim();
        if (p.Folder == folder) return;
        p.Folder = folder;
        Store.Audit(Lead(p), $"用户把项目「{p.Name}」的项目文件夹设为「{folder}」", "已生效");
        Changed?.Invoke();
        Store.Save();
    }
}
