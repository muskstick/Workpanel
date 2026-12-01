using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace Workpanel.Views;

public partial class ServerWidget
{
    // ───────────────────────── 文件树 ─────────────────────────

    static ServerNode NodeFor(ServerEntry e)
    {
        var node = new ServerNode
        {
            Name = e.Name, Path = e.Path, IsDir = e.IsDir, IsLink = e.IsLink,
            Detail = e.IsDir ? "" : ByteSize.Text(e.Size)
        };
        // 文件夹先放一行占位，这样它前面才有可以点开的小箭头；真正的内容等展开时再读
        if (e.IsDir) node.Children.Add(new ServerNode { Name = "正在读取…", IsNote = true });
        return node;
    }

    static string Counts(List<ServerEntry> entries)
    {
        var dirs = entries.Count(e => e.IsDir);
        var files = entries.Count - dirs;
        return entries.Count == 0 ? "空"
            : dirs == 0 ? $"{files} 个文件"
            : files == 0 ? $"{dirs} 个文件夹"
            : $"{dirs} 个文件夹，{files} 个文件";
    }

    /// <summary>
    /// 把列表更新成最新的内容：没了的去掉，新出现的插到该在的位置，原来就有的留着不动
    /// （这样已经展开的文件夹、正选中的文件都不受影响）。
    /// </summary>
    static void Merge(ObservableCollection<ServerNode> list, List<ServerEntry> entries)
    {
        var wanted = entries.Take(FolderLimit).ToList();
        var byPath = wanted.ToDictionary(e => e.Path);
        for (var i = list.Count - 1; i >= 0; i--)
        {
            var node = list[i];
            if (node.IsNote || !byPath.TryGetValue(node.Path, out var entry) || entry.IsDir != node.IsDir) list.RemoveAt(i);
            else if (!node.IsDir) node.Detail = ByteSize.Text(entry.Size);
        }
        for (var i = 0; i < wanted.Count; i++)
            if (i >= list.Count || list[i].Path != wanted[i].Path) list.Insert(i, NodeFor(wanted[i]));
        if (entries.Count > wanted.Count)
            list.Add(new ServerNode { Name = $"… 还有 {entries.Count - wanted.Count} 项没有显示", IsNote = true });
    }

    async Task<bool> LoadRootAsync()
    {
        if (server == null) return false;
        var target = server;
        var path = root;
        if (roots.Count == 0) TreeHint.Text = "正在读取…";
        try
        {
            var entries = await ServerLink.For(target).ListAsync(path);
            if (server != target || root != path) return false;
            Merge(roots, entries);
            rootOk = true;
            TreeHint.Text = entries.Count == 0 ? "这个文件夹是空的。" : "";
            await RefreshOpenFoldersAsync(roots, target);
            return true;
        }
        catch (Exception ex)
        {
            if (server != target || root != path) return false;
            roots.Clear();
            TreeHint.Text = $"读不了 {path}：\n{ex.Message}";
            return false;
        }
    }

    /// <summary>刷新时，展开着的文件夹也跟着读最新的；收起来的只标成“没读过”，下次展开再读。</summary>
    async Task RefreshOpenFoldersAsync(ObservableCollection<ServerNode> list, ServerProfile target)
    {
        foreach (var node in list.Where(n => n.IsDir && n.Loaded).ToList())
        {
            if (server != target) return;
            if (node.IsExpanded)
            {
                await LoadNodeAsync(node);
                await RefreshOpenFoldersAsync(node.Children, target);
            }
            else
            {
                node.Loaded = false;
                node.Detail = "";
                node.Children.Clear();
                node.Children.Add(new ServerNode { Name = "正在读取…", IsNote = true });
            }
        }
    }

    async Task LoadNodeAsync(ServerNode node)
    {
        var target = server;
        if (target == null) return;
        node.Loaded = true;         // 先标上，免得同一个文件夹同时读两遍
        try
        {
            var entries = await ServerLink.For(target).ListAsync(node.Path);
            if (server != target) return;
            Merge(node.Children, entries);
            node.Detail = Counts(entries);
        }
        catch (Exception ex)
        {
            node.Loaded = false;    // 收起再展开可以重试
            node.Detail = "";
            node.Children.Clear();
            node.Children.Add(new ServerNode { Name = "读不了：" + ex.Message, IsNote = true });
        }
    }

    async void Node_Expanded(object sender, RoutedEventArgs e)
    {
        if ((e.OriginalSource as TreeViewItem)?.DataContext is ServerNode { IsDir: true, Loaded: false } node)
            await LoadNodeAsync(node);
    }

    static DependencyObject Up(DependencyObject d) =>
        d is Visual or System.Windows.Media.Media3D.Visual3D ? VisualTreeHelper.GetParent(d) : LogicalTreeHelper.GetParent(d);

    /// <summary>点文件夹的名字（不只是前面的小箭头）就展开或收起它。</summary>
    void Tree_MouseDown(object sender, MouseButtonEventArgs e)
    {
        TreeViewItem item = null;
        for (var d = e.OriginalSource as DependencyObject; d != null && d != SrvTree; d = Up(d))
        {
            if (d is ToggleButton) return;              // 点的就是小箭头：它自己会处理
            if (d is TreeViewItem found) { item = found; break; }
        }
        if (item?.DataContext is not ServerNode { IsDir: true } node) return;
        if (e.ClickCount > 1)
        {
            e.Handled = true;                           // 双击的第二下：第一下已经展开过了，别再收回去
            return;
        }
        node.IsExpanded = !node.IsExpanded;
    }

    async void Tree_Selected(object sender, RoutedPropertyChangedEventArgs<object> e)
    {
        if (e.NewValue is not ServerNode node || node.IsNote || server == null) return;
        if (node.IsDir) Watching(server, node.Path, null);
        else if (!quietSelect) await OpenAsync(node.Path, ask: true);       // 右键点中时只选中，不打开
    }

    // ───────────────────────── 右键菜单：复制、粘贴、改名、新建、删除 ─────────────────────────

    TreeViewItem ItemAt(DependencyObject d)
    {
        for (; d != null && d != SrvTree; d = Up(d))
            if (d is TreeViewItem item) return item;
        return null;
    }

    static ServerNode Real(object o) => o is ServerNode { IsNote: false } node ? node : null;

    /// <summary>右键按下：先把点中的那一项选中（这样看得出菜单是对谁的），但不打开文件。</summary>
    void Tree_RightDown(object sender, MouseButtonEventArgs e)
    {
        if (ItemAt(e.OriginalSource as DependencyObject) is not { } item || Real(item.DataContext) == null) return;
        quietSelect = true;
        item.IsSelected = true;
        quietSelect = false;
        item.Focus();
    }

    /// <summary>右键松开：弹出菜单。点在某一项上就是对它的；点在空白处是对当前显示的这个目录的。</summary>
    void Tree_RightUp(object sender, MouseButtonEventArgs e)
    {
        e.Handled = true;
        OpenMenu(Real(ItemAt(e.OriginalSource as DependencyObject)?.DataContext), null);
    }

    void Actions_Click(object sender, RoutedEventArgs e) => OpenMenu(Real(SrvTree.SelectedItem), SrvActionsBtn);

    void Tree_KeyDown(object sender, KeyEventArgs e)
    {
        if (!Connected || working) return;
        var node = Real(SrvTree.SelectedItem);
        var ctrl = Keyboard.Modifiers == ModifierKeys.Control;
        Func<Task> act = e.Key switch
        {
            Key.F2 when node != null => () => RenameAsync(node),
            Key.Delete when node != null => () => DeleteAsync(node),
            Key.C when ctrl && node != null => () => { Remember(node, cut: false); return Task.CompletedTask; },
            Key.X when ctrl && node != null => () => { Remember(node, cut: true); return Task.CompletedTask; },
            Key.V when ctrl && clip != null => () => PasteAsync(FolderOf(node)),
            Key.Apps => () => { OpenMenu(node, SrvTree); return Task.CompletedTask; },
            _ => null
        };
        if (act == null) return;
        e.Handled = true;
        _ = act();
    }

    /// <summary>新建、粘贴落在哪个文件夹：选中的是文件夹就是它，是文件就是它所在的文件夹，什么都没选就是当前显示的目录。</summary>
    string FolderOf(ServerNode node) => node == null ? root : node.IsDir ? node.Path : ServerPath.Parent(node.Path);

    void OpenMenu(ServerNode node, UIElement below)
    {
        if (server == null || !Connected) return;
        var folder = FolderOf(node);
        menu.IsOpen = false;
        menu.Items.Clear();         // 始终是同一个菜单，每次打开前按点中的那一项重新填
        MenuItem Add(string id, string header, Func<Task> act, bool enabled = true)
        {
            var item = new MenuItem { Header = header, IsEnabled = enabled && !working };
            System.Windows.Automation.AutomationProperties.SetAutomationId(item, id);
            // 先让菜单收起来，再动手：有的操作会弹出询问框或提示框，不能让菜单还挂在那里
            item.Click += (_, _) =>
            {
                menu.IsOpen = false;
                Dispatcher.BeginInvoke(() => { _ = act(); });
            };
            menu.Items.Add(item);
            return item;
        }
        Task Now(Action act) { act(); return Task.CompletedTask; }

        Add("SrvMenuCopyPath", "复制路径", () => Now(() => ToClipboard(node?.Path ?? root)));
        if (node != null) Add("SrvMenuCopyName", "复制名称", () => Now(() => ToClipboard(node.Name)));
        menu.Items.Add(new Separator());
        if (node != null)
        {
            Add("SrvMenuCopy", "复制", () => Now(() => Remember(node, cut: false)));
            Add("SrvMenuCut", "剪切", () => Now(() => Remember(node, cut: true)));
        }
        var held = clip is { } c && c.server == server ? c : ((ServerProfile server, string path, bool isDir, bool cut)?)null;
        Add("SrvMenuPaste", held is { } h ? $"粘贴「{ServerPath.NameOf(h.path)}」到 {folder}" : "粘贴", () => PasteAsync(folder), held != null);
        menu.Items.Add(new Separator());
        if (node != null) Add("SrvMenuRename", "重命名…", () => RenameAsync(node));
        Add("SrvMenuNewFolder", $"在 {folder} 里新建文件夹…", () => NewAsync(folder, isFolder: true));
        Add("SrvMenuNewFile", $"在 {folder} 里新建文件…", () => NewAsync(folder, isFolder: false));
        menu.Items.Add(new Separator());
        if (node != null) Add("SrvMenuDelete", "删除…", () => DeleteAsync(node));
        Add("SrvMenuRefresh", "刷新", async () => await LoadRootAsync());

        menu.PlacementTarget = below;
        menu.Placement = below != null ? PlacementMode.Bottom : PlacementMode.MousePoint;
        menu.IsOpen = true;
    }

    void ToClipboard(string text)
    {
        try
        {
            Clipboard.SetDataObject(text, true);
            Status("已复制：" + text, false);
        }
        catch (Exception ex)
        {
            Status("没能复制到剪贴板（可能正被别的程序占用）：" + ex.Message, true);
        }
    }

    /// <summary>“复制 / 剪切”只在工作台里记一下是哪个文件，不占用 Windows 的剪贴板；真正动手是在“粘贴”的时候。</summary>
    void Remember(ServerNode node, bool cut)
    {
        clip = (server, node.Path, node.IsDir, cut);
        Status($"{(cut ? "已剪切" : "已复制")}「{node.Name}」，到要放的文件夹上点右键选“粘贴”。", false);
    }

    /// <summary>做一件整理文件的事：做的时候显示在状态栏上，出了错弹框说明。</summary>
    async Task Work(string doing, Func<Task<string>> work)
    {
        if (server == null || working) return;
        working = true;
        Status(doing, false);
        try
        {
            Status(await work() ?? "", false);
        }
        catch (Exception ex)
        {
            Status("", false);
            MessageBox.Show(Window.GetWindow(this), ex.Message, "没有成功", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally
        {
            working = false;
        }
    }

    /// <summary>查看区里开着的文件被改名、移走或删掉了：跟过去，或者关掉。</summary>
    void Relocated(string from, string to)
    {
        // 按“查看区现在显示的是哪个路径”来判断，而不是“已经读完的是哪个文件”：
        // 文件一变动，查看区可能正好在重新读它（读的还是旧路径），这时也要跟过去
        var path = viewing;
        if (path.Length == 0 || (path != from && !path.StartsWith(from.TrimEnd('/') + "/", StringComparison.Ordinal))) return;
        if (to == null) CloseFile("这个文件已经被删除了。");
        else _ = OpenAsync(to + path.Substring(from.Length), ask: false);
    }

    /// <summary>要动的这一项（或它里面的文件）正在查看区里编辑、还没保存：先不让动。</summary>
    bool BlockedByEdit(string path)
    {
        if (!Unsaved || opened == null) return false;
        if (opened.Path != path && !opened.Path.StartsWith(path.TrimEnd('/') + "/", StringComparison.Ordinal)) return false;
        MessageBox.Show(Window.GetWindow(this), $"「{ServerPath.NameOf(opened.Path)}」正在右边编辑，还有没保存的修改。请先保存或取消编辑。",
            "还没保存", MessageBoxButton.OK, MessageBoxImage.Information);
        return true;
    }

    static string NameProblem(string name) =>
        name.Length == 0 ? "名字不能是空的。"
        : name is "." or ".." ? "不能用这个名字。"
        : name.Contains('/') || name.Contains('\0') ? "名字里不能有 / 。"
        : Encoding.UTF8.GetByteCount(name) > 255 ? "名字太长了。"
        : null;

    async Task RenameAsync(ServerNode node)
    {
        if (BlockedByEdit(node.Path)) return;
        var dot = node.IsDir ? -1 : node.Name.LastIndexOf('.');
        var name = InputDialog.Ask(Window.GetWindow(this), "重命名", $"把「{node.Name}」改成：", node.Name, NameProblem,
            selectLength: dot > 0 ? dot : -1);
        if (name == null || name == node.Name) return;
        var target = ServerPath.Combine(ServerPath.Parent(node.Path), name);
        await Work("正在改名…", async () =>
        {
            await ServerLink.For(server).MoveAsync(node.Path, target);
            if (clip is { } c && c.path == node.Path) clip = null;      // 记着要粘贴的就是它：名字变了，作废
            Relocated(node.Path, target);
            return $"已改名为「{name}」";
        });
    }

    async Task NewAsync(string folder, bool isFolder)
    {
        var name = InputDialog.Ask(Window.GetWindow(this), isFolder ? "新建文件夹" : "新建文件",
            $"在 {folder} 里新建{(isFolder ? "文件夹" : "文件")}，名字是：", isFolder ? "新建文件夹" : "新建文件.txt", NameProblem,
            selectLength: isFolder ? -1 : "新建文件".Length);
        if (name == null) return;
        var target = ServerPath.Combine(folder, name);
        await Work("正在新建…", async () =>
        {
            var link = ServerLink.For(server);
            if (await link.ExistsAsync(target)) throw new ServerException($"{folder} 里已经有「{name}」了。");
            if (isFolder) await link.CreateFolderAsync(target);
            else await link.WriteAsync(target, Array.Empty<byte>());
            return $"已新建 {target}";
        });
        if (!isFolder && Connected) await OpenAsync(target, ask: true);       // 新文件直接打开，点“编辑”就能写
    }

    async Task PasteAsync(string folder)
    {
        if (clip is not { } c || c.server != server) return;
        var name = ServerPath.NameOf(c.path);
        if (c.cut && BlockedByEdit(c.path)) return;
        await Work(c.cut ? $"正在移动「{name}」…" : $"正在复制「{name}」…", async () =>
        {
            var link = ServerLink.For(server);
            if (c.isDir && (folder == c.path || folder.StartsWith(c.path.TrimEnd('/') + "/", StringComparison.Ordinal)))
                throw new ServerException("不能把文件夹放到它自己里面。");

            if (c.cut)
            {
                if (ServerPath.Parent(c.path) == folder) throw new ServerException($"「{name}」本来就在 {folder} 里。");
                var moved = ServerPath.Combine(folder, name);
                await link.MoveAsync(c.path, moved);        // 那里已经有同名的就不覆盖，直接报错
                clip = null;
                Relocated(c.path, moved);
                return $"已把「{name}」移到 {folder}";
            }

            // 复制：同名的不覆盖，自动起名“xxx - 副本”
            var stem = name;
            var extension = "";
            var dot = c.isDir ? -1 : name.LastIndexOf('.');
            if (dot > 0) { stem = name.Substring(0, dot); extension = name.Substring(dot); }
            var copy = ServerPath.Combine(folder, name);
            for (var n = 1; await link.ExistsAsync(copy); n++)
            {
                if (n > 200) throw new ServerException("同名的副本太多了，请先整理一下。");
                copy = ServerPath.Combine(folder, $"{stem} - 副本{(n == 1 ? "" : $" ({n})")}{extension}");
            }
            await link.CopyAsync(c.path, copy);
            return $"已复制为 {copy}";
        });
    }

    async Task DeleteAsync(ServerNode node)
    {
        if (BlockedByEdit(node.Path)) return;
        var owner = Window.GetWindow(this);
        bool Sure(string text) => MessageBox.Show(owner, text, "删除", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) == MessageBoxResult.OK;
        var link = ServerLink.For(server);

        await Work("正在删除…", async () =>
        {
            if (node.IsLink)
            {
                if (!Sure($"删除链接「{node.Name}」吗？\n\n{node.Path}\n\n只删除链接本身，它指向的内容不受影响。")) return "";
                await link.DeleteFileAsync(node.Path);
            }
            else if (node.IsDir)
            {
                var inside = await link.ListAsync(node.Path);
                if (inside.Count > 0)
                {
                    MessageBox.Show(owner, $"文件夹「{node.Name}」不是空的（里面有 {inside.Count} 项）。\n\n为了安全，这里只能删除空文件夹：请先把里面的东西删掉或移走。",
                        "没有删除", MessageBoxButton.OK, MessageBoxImage.Information);
                    return "";
                }
                if (!Sure($"删除空文件夹「{node.Name}」吗？\n\n{node.Path}")) return "";
                await link.DeleteFolderAsync(node.Path);
            }
            else
            {
                var size = (await link.ReadAsync(node.Path, 0)).Size;
                var big = size > ServerBackups.MaxBytes;
                if (!Sure($"删除文件「{node.Name}」吗？\n\n{node.Path}（{ByteSize.Text(size)}）\n\n服务器上没有回收站，删了就找不回来。" +
                          (big ? $"\n这个文件超过 {ByteSize.Text(ServerBackups.MaxBytes)}，太大了，删除前不会备份。" : "\n删除前会先备份一份到这台电脑上。"))) return "";
                var backup = big ? null : await ServerBackups.SaveAsync(server, node.Path);      // 备份不成会抛出来，就不删了
                await link.DeleteFileAsync(node.Path);
                if (clip is { } c && c.path == node.Path) clip = null;
                Relocated(node.Path, null);
                return backup != null ? $"已删除，备份在 {backup}" : "已删除";
            }
            if (clip is { } held && held.path == node.Path) clip = null;
            Relocated(node.Path, null);
            return "已删除";
        });
    }

    async void RefreshTree_Click(object sender, RoutedEventArgs e)
    {
        if (server == null) return;
        if (!Connected) await ConnectAsync(auto: false);
        else await LoadRootAsync();
    }

    void Path_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        e.Handled = true;
        Go_Click(sender, e);
    }

    void Up_Click(object sender, RoutedEventArgs e)
    {
        SrvPathBox.Text = ServerPath.Parent(root);
        Go_Click(sender, e);
    }

    async void Go_Click(object sender, RoutedEventArgs e)
    {
        if (server == null) return;
        var target = server;
        var before = root;
        root = ServerPath.Normalize(SrvPathBox.Text);
        SrvPathBox.Text = root;
        roots.Clear();
        Watching(target, root, null);

        rootOk = false;
        if (Connected) await LoadRootAsync();
        else await ConnectAsync(auto: false);       // 连上之后会自己读这个目录
        var ok = rootOk && root == SrvPathBox.Text;
        // 能打开才记住，下次从这里开始；打不开的路径不记
        if (ok && server == target && root != before)
        {
            target.StartDir = root;
            Store.Save();
        }
    }
}
