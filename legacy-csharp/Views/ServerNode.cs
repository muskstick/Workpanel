using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace Workpanel.Views;

/// <summary>文件树上的一项：一个文件、一个文件夹，或者一行说明（“正在读取…”）。</summary>
public class ServerNode : Observable
{
    bool expanded;
    string detail = "";

    public string Name { get; init; } = "";
    public string Path { get; init; } = "";
    public bool IsDir { get; init; }
    public bool IsLink { get; init; }

    /// <summary>不是真的文件，只是一行说明（“正在读取…”“还有 N 项没有显示”）。</summary>
    public bool IsNote { get; init; }

    /// <summary>这个文件夹里面的内容读过了没有（没读过时只有一行“正在读取…”占位，展开时才去读）。</summary>
    public bool Loaded { get; set; }

    public ObservableCollection<ServerNode> Children { get; } = new();

    public string Icon => IsNote ? "" : IsDir ? "📁" : IsLink ? "🔗" : ServerWidget.IsImage(Name) ? "🖼" : "📄";

    /// <summary>名字后面的小字：文件是大小，文件夹展开后是“3 个文件夹，12 个文件”。</summary>
    public string Detail { get => detail; set => Set(ref detail, value); }

    public bool IsExpanded { get => expanded; set => Set(ref expanded, value); }

    public override string ToString() => Name;
}
