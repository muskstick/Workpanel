using System.Collections.Specialized;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Workpanel;

/// <summary>新建栏目时可选的现成布局。</summary>
public static class Templates
{
    static Widget Box(WidgetType type, int col, int row, int w, int h, string title = null) => new()
    {
        Type = type, Title = title ?? WidgetKinds.Label(type), Col = col, Row = row, W = w, H = h
    };

    public static Section Overview(string name = "总览")
    {
        var s = new Section { Name = name, Icon = "🏠" };
        s.Widgets.Add(Box(WidgetType.Sticky, 0, 0, 7, 8));
        s.Widgets.Add(Box(WidgetType.Note, 0, 8, 7, 8));
        s.Widgets.Add(Box(WidgetType.Chat, 7, 0, 17, 16));
        return s;
    }

    public static Section Team(string name = "AI 团队")
    {
        var s = new Section { Name = name, Icon = "👥" };
        AddTeam(s, WidgetKinds.Label(WidgetType.Org));
        return s;
    }

    /// <summary>AI 团队的三个方框并排：左边项目表，中间层级画布，右边明细。</summary>
    static void AddTeam(Section s, string title)
    {
        s.Widgets.Add(Box(WidgetType.OrgProjects, 0, 0, 5, 16));
        s.Widgets.Add(Box(WidgetType.Org, 5, 0, 13, 16, title));
        s.Widgets.Add(Box(WidgetType.OrgDetail, 18, 0, 6, 16));
    }

    /// <summary>
    /// 升级时调用一次：以前的 AI 团队是一个大方框（画布 + 右边的设置），现在拆成三个。
    /// 栏目里最大的那个团队方框原地按比例切成三块（左项目表、中画布、右明细），标题和别的方框都不动。
    /// 栏目里已经有项目表或明细的不动；方框太窄切不开时，另找空地放，找不到空地就不加（用户可以自己从「添加方框」里加）。
    /// </summary>
    public static void SplitTeam(Section s)
    {
        if (s.Widgets == null || s.Widgets.Any(w => w?.Type is WidgetType.OrgProjects or WidgetType.OrgDetail)) return;
        var teams = s.Widgets.Where(w => w?.Type == WidgetType.Org).OrderBy(w => w.Col).ToList();
        // 拆过一次、又退回过不认识这三种方框的旧版本：旧版本存盘时把它们都存成了普通的团队方框。
        // 看到三个同一行、同样高、左右挨着的团队方框，就是原来拆出来的那三个：左边的当项目表、右边的当明细，不再切一次
        if (teams.Count == 3 && teams.All(w => w.Row == teams[0].Row && w.H == teams[0].H) &&
            teams[0].Col + teams[0].W == teams[1].Col && teams[1].Col + teams[1].W == teams[2].Col)
        {
            Relabel(teams[0], WidgetType.OrgProjects);
            Relabel(teams[2], WidgetType.OrgDetail);
            return;
        }
        var org = teams.OrderByDescending(w => w.W * w.H).FirstOrDefault();
        if (org == null) return;
        if (org.W >= 12)
        {
            var left = Math.Max(3, (int)Math.Round(org.W * 5 / 24.0, MidpointRounding.AwayFromZero));
            var right = Math.Max(4, (int)Math.Round(org.W * 6 / 24.0, MidpointRounding.AwayFromZero));
            s.Widgets.Add(Box(WidgetType.OrgProjects, org.Col, org.Row, left, org.H));
            s.Widgets.Add(Box(WidgetType.OrgDetail, org.Col + org.W - right, org.Row, right, org.H));
            org.Col += left;
            org.W -= left + right;
            return;
        }
        foreach (var type in new[] { WidgetType.OrgProjects, WidgetType.OrgDetail })
        {
            var (w, h) = WidgetKinds.DefaultSize(type);
            var box = Box(type, 0, 0, w, h);
            if (TryPlace(s, box, 24, 16)) s.Widgets.Add(box);
        }
    }

    public static Section Workflow(string name, bool sample)
    {
        var s = new Section { Name = name, Icon = "⚡" };
        var w = Box(WidgetType.Workflow, 0, 0, 24, 16);
        if (sample)
        {
            w.WorkflowInput = "在这里写下主题，例如：远程办公如何保持高效";
            w.Steps.Add(new WorkflowStep { Name = "列提纲", Prompt = "请围绕下面的主题列出一份 5 点以内的文章提纲：\n\n{{input}}" });
            w.Steps.Add(new WorkflowStep { Name = "扩写成文", Prompt = "请按照下面的提纲写一篇 600 字左右的文章，主题是「{{input}}」：\n\n{{prev}}" });
            w.Steps.Add(new WorkflowStep { Name = "起标题", Prompt = "请为下面这篇文章起 5 个吸引人的标题：\n\n{{prev}}" });
        }
        else
        {
            w.Steps.Add(new WorkflowStep { Name = "第 1 步", Prompt = "请处理下面的内容：\n\n{{input}}" });
        }
        s.Widgets.Add(w);
        return s;
    }

    public static Section Todo(string name)
    {
        var s = new Section { Name = name, Icon = "✅" };
        s.Widgets.Add(Box(WidgetType.Todo, 0, 0, 14, 16));
        s.Widgets.Add(Box(WidgetType.Note, 14, 0, 10, 16));
        return s;
    }

    /// <summary>「服务器」栏目：左边大块是服务器（用量、文件树、查看区），右边是 AI 聊天。</summary>
    public static Section Servers(string name)
    {
        var s = new Section { Name = name, Icon = "🖥" };
        s.Widgets.Add(Box(WidgetType.Server, 0, 0, 16, 16));
        s.Widgets.Add(Box(WidgetType.Chat, 16, 0, 8, 16));
        return s;
    }

    /// <summary>「定时任务」栏目：左边是定时任务，右边是 AI 聊天（可以让有“修改面板的权限”的主体帮你安排）。</summary>
    public static Section Schedules(string name)
    {
        var s = new Section { Name = name, Icon = "⏰" };
        s.Widgets.Add(Box(WidgetType.Schedule, 0, 0, 15, 16));
        s.Widgets.Add(Box(WidgetType.Chat, 15, 0, 9, 16));
        return s;
    }

    public static Section SingleNote(string name, string icon, string text)
    {
        var s = new Section { Name = name, Icon = string.IsNullOrEmpty(icon) ? "📝" : icon };
        var w = Box(WidgetType.Note, 0, 0, 24, 16);
        w.Text = text;
        s.Widgets.Add(w);
        return s;
    }

    public static Section Blank(string name) => new() { Name = name, Icon = "📁" };

    /// <summary>给新方框找一块没被占用的位置；找不到就放在左上角（会叠在别的方框上面，由用户再拖开）。</summary>
    public static void PlaceNew(Section s, Widget w, int cols, int rows)
    {
        if (TryPlace(s, w, cols, rows)) return;
        w.Col = 0;
        w.Row = 0;
    }

    /// <summary>旧版本存成普通团队方框的项目表 / 明细：换回原来的种类；标题还是旧版本自己起的默认名字时，也换回新的默认名字。</summary>
    static void Relabel(Widget w, WidgetType type)
    {
        var defaultTitle = w.Title is null or "" || w.Title == WidgetKinds.Label(WidgetType.Org) || w.Title == "项目团队";
        w.Type = type;
        if (defaultTitle) w.Title = WidgetKinds.Label(type);
    }

    /// <summary>找一块没被占用的位置放下 w；找不到返回 false（位置不动）。</summary>
    static bool TryPlace(Section s, Widget w, int cols, int rows)
    {
        w.W = Math.Min(w.W, cols);
        w.H = Math.Min(w.H, rows);
        for (var row = 0; row + w.H <= rows; row++)
        for (var col = 0; col + w.W <= cols; col++)
        {
            var free = s.Widgets.All(o => o == null ||
                col + w.W <= o.Col || o.Col + o.W <= col || row + w.H <= o.Row || o.Row + o.H <= row);
            if (free) { w.Col = col; w.Row = row; return true; }
        }
        return false;
    }
}
