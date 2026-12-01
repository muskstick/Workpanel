using System.Globalization;
using System.Windows.Data;

namespace Workpanel;

/// <summary>界面绑定用：字符串非空时为 true。</summary>
public class HasText : IValueConverter
{
    public static readonly HasText Instance = new();
    public object Convert(object value, Type targetType, object parameter, CultureInfo culture) =>
        !string.IsNullOrEmpty(value as string);
    public object ConvertBack(object value, Type targetType, object parameter, CultureInfo culture) =>
        throw new NotSupportedException();
}

/// <summary>方框之间、方框与主窗口之间的少量跨界通知。</summary>
public static class AppEvents
{
    /// <summary>“和它聊天”：请主窗口切到带聊天方框的栏目，并选中这个主体。</summary>
    public static event Action<Agent> ChatWith;

    public static void RaiseChatWith(Agent agent) => ChatWith?.Invoke(agent);

    /// <summary>“管理服务器”：请主窗口打开「设置」里的“服务器”那一页。</summary>
    public static event Action ManageServers;

    public static void RaiseManageServers() => ManageServers?.Invoke();

    /// <summary>请主窗口切到这个栏目（比如刚建好的项目、团队图上双击的小项目）。</summary>
    public static event Action<Section> ShowSection;

    public static void RaiseShowSection(Section s) { if (s != null) ShowSection?.Invoke(s); }
}

/// <summary>
/// 用户此刻在「服务器」栏目里看的是什么。AI 干活时会被告知这一点（“用户正在看哪台服务器的哪个文件”），
/// 这样说“帮我改一下这个文件”时它知道指的是哪个。只是提示，不是权限：能不能碰仍然按主体被分配的服务器来。
/// </summary>
public static class ServerView
{
    public static string ServerId { get; set; } = "";
    public static string Folder { get; set; } = "";
    public static string File { get; set; } = "";
}
