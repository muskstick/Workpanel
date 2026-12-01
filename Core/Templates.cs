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
        s.Widgets.Add(Box(WidgetType.Org, 0, 0, 24, 16));
        return s;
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

    /// <summary>一个项目的栏目：一个 AI 团队方框，只显示这个项目的团队。</summary>
    public static Section Project(string name, string projectId)
    {
        var s = new Section { Name = name, Icon = "📂", ProjectId = projectId };
        s.Widgets.Add(Box(WidgetType.Org, 0, 0, 24, 16, "项目团队"));
        return s;
    }

    /// <summary>给新方框找一块没被占用的位置；找不到就放在左上角（会叠在别的方框上面，由用户再拖开）。</summary>
    public static void PlaceNew(Section s, Widget w, int cols, int rows)
    {
        w.W = Math.Min(w.W, cols);
        w.H = Math.Min(w.H, rows);
        for (var row = 0; row + w.H <= rows; row++)
        for (var col = 0; col + w.W <= cols; col++)
        {
            var free = s.Widgets.All(o =>
                col + w.W <= o.Col || o.Col + o.W <= col || row + w.H <= o.Row || o.Row + o.H <= row);
            if (free) { w.Col = col; w.Row = row; return; }
        }
        w.Col = 0;
        w.Row = 0;
    }
}
