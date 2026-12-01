using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;

namespace Workpanel.Views;

public partial class ServerWidget
{
    // ───────────────────────── 查看区 ─────────────────────────

    void Show(string pane)
    {
        ViewNote.Visibility = pane == "note" ? Visibility.Visible : Visibility.Collapsed;
        ViewCodeHost.Visibility = pane == "text" ? Visibility.Visible : Visibility.Collapsed;
        ViewImageHost.Visibility = pane == "image" ? Visibility.Visible : Visibility.Collapsed;
        if (pane != "image") ViewImage.Source = null;
        if (pane != "text") ViewCode.Text = "";
        Buttons();
    }

    void Buttons()
    {
        var text = ViewCodeHost.Visibility == Visibility.Visible;
        ViewLangBox.Visibility = ViewColorsBtn.Visibility = text ? Visibility.Visible : Visibility.Collapsed;
        ViewEditBtn.Visibility = text && !editing && opened is { Truncated: false } && encoding != null ? Visibility.Visible : Visibility.Collapsed;
        ViewSaveBtn.Visibility = ViewCancelBtn.Visibility = editing ? Visibility.Visible : Visibility.Collapsed;
        ViewReloadBtn.Visibility = opened != null && !editing ? Visibility.Visible : Visibility.Collapsed;
        ViewCode.IsReadOnly = !editing;
    }

    void Info(string text)
    {
        ViewInfo.Text = text;
        ViewInfo.ToolTip = text.Length > 0 ? text : null;
    }

    void Note(string text)
    {
        ViewNote.Text = text;
        Show("note");
    }

    void CloseFile(string note)
    {
        viewToken++;
        opened = null;
        viewing = "";
        editing = false;
        // 查看区关掉了：AI 不该再被告知“用户正开着这个文件”
        if (server != null && ServerView.ServerId == server.Id) ServerView.File = "";
        ViewPath.Text = "";
        Info("");
        Note(note);
    }

    bool Unsaved => editing && ViewCode.Text != original;

    /// <summary>打开一个文件显示出来。ask：正改着别的文件、还没保存时，先问一声。</summary>
    async Task OpenAsync(string path, bool ask)
    {
        if (server == null) return;
        if (saving)
        {
            Info("正在保存到服务器，保存完再打开别的文件");
            return;
        }
        if (ask && Unsaved && MessageBox.Show(Window.GetWindow(this),
                $"「{ServerPath.NameOf(opened.Path)}」还有没保存的修改。\n\n放弃这些修改，打开另一个文件吗？",
                "还没保存", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;

        var target = server;
        var token = ++viewToken;
        editing = false;
        opened = null;
        viewing = path;
        ViewPath.Text = path;
        ViewPath.ToolTip = path;
        Info("正在读取…");
        Note("");
        try
        {
            var image = IsImage(path);
            var file = await ServerLink.For(target).ReadAsync(path, image ? ImageLimit : TextLimit);
            if (token != viewToken) return;         // 这期间用户又点了别的文件
            opened = file;
            Watching(target, ServerPath.Parent(path), path);
            if (image) ShowImage(file);
            else ShowText(file);
        }
        catch (Exception ex)
        {
            if (token != viewToken) return;
            Info("");
            Note("打不开这个文件：" + ex.Message);
        }
    }

    static string About(ServerFile file) => $"{ByteSize.Text(file.Size)} · 修改于 {file.Modified:yyyy-MM-dd HH:mm}";

    void ShowImage(ServerFile file)
    {
        if (file.Truncated)
        {
            Info(About(file));
            Note($"这张图片有 {ByteSize.Text(file.Size)}，超过了 {ByteSize.Text(ImageLimit)}，没有显示。");
            return;
        }
        try
        {
            var picture = new BitmapImage();
            using (var stream = new MemoryStream(file.Data))
            {
                picture.BeginInit();
                picture.CacheOption = BitmapCacheOption.OnLoad;
                picture.StreamSource = stream;
                picture.EndInit();
            }
            picture.Freeze();
            ViewImage.Source = picture;
            Info($"{picture.PixelWidth} × {picture.PixelHeight} 像素 · {About(file)}");
            Show("image");
        }
        catch
        {
            Info(About(file));
            Note("这个图片文件显示不了（可能已经损坏，或者不是常见的图片格式）。");
        }
    }

    void ShowText(ServerFile file)
    {
        var decoded = ServerText.Decode(file.Data, file.Truncated);
        if (decoded == null)
        {
            Info(About(file));
            Note("这不是文字文件（是程序、压缩包之类的二进制文件），这里显示不了它的内容。");
            return;
        }
        var (text, used, bom, label, exact) = decoded;
        encoding = exact ? used : null;       // 编码拿不准的只给看、不给改，免得把文件存坏
        hasBom = bom;
        crlf = text.Contains("\r\n");
        original = text;
        // 先认出是哪种语言（按文件名、开头的 #!、内容），再放文字进去：上色和语法检查都跟着它。
        // 这个文件用户手动选过语言的（保存、重新读取之后）：还用用户选的
        if (pickedPath != file.Path) (pickedPath, pickedLanguage) = (null, null);
        var language = pickedLanguage ?? CodeLanguages.Detect(file.Path, text);
        choosingLanguage = true;
        ViewLangBox.SelectedItem = language;
        choosingLanguage = false;
        ViewCode.Partial = file.Truncated;      // 只读了开头的大文件：不检查语法（截断的地方会被当成错）
        ViewCode.Syntax = language;
        ViewCode.Text = text;
        Info(About(file) + " · " + label +
             (file.Truncated ? $" · 文件太大，只显示了开头 {ByteSize.Text(TextLimit)}，不能在这里编辑"
                 : exact ? "" : " · 编码拿不准，只能查看"));
        Show("text");
        ViewCode.ScrollToHome();
    }

    void Edit_Click(object sender, RoutedEventArgs e)
    {
        if (opened == null || encoding == null) return;
        editing = true;
        original = ViewCode.Text;
        Buttons();
        ViewCode.FocusText();
    }

    void Cancel_Click(object sender, RoutedEventArgs e)
    {
        editing = false;
        ViewCode.Text = original;
        Buttons();
    }

    /// <summary>用户在“语言”里换了一种：按它重新上色、重新检查。</summary>
    void Lang_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (choosingLanguage || ViewLangBox.SelectedItem is not CodeLanguage language) return;
        ViewCode.Syntax = language;
        if (opened != null) (pickedPath, pickedLanguage) = (opened.Path, language);
    }

    void Colors_Click(object sender, RoutedEventArgs e)
    {
        new CodeColorsDialog { Owner = Window.GetWindow(this) }.ShowDialog();
    }

    async void Reload_Click(object sender, RoutedEventArgs e)
    {
        if (opened != null) await OpenAsync(opened.Path, ask: false);
    }

    async void Save_Click(object sender, RoutedEventArgs e)
    {
        if (!editing || saving || opened == null || encoding == null || server == null) return;
        var target = server;
        var file = opened;
        var path = file.Path;
        var owner = Window.GetWindow(this);
        // 存的就是这一刻的内容和编码：后面要等网络，这期间不管界面上发生什么，都不会把别的东西写上去
        var text = ViewCode.Text;
        var (enc, bom, keepCrlf) = (encoding, hasBom, crlf);
        saving = true;
        ViewSaveBtn.IsEnabled = false;
        ViewCancelBtn.IsEnabled = false;
        ViewCode.IsReadOnly = true;         // 保存的时候不能再改（改了也存不上，保存完重新读取时还会丢掉）
        try
        {
            // 查出语法错误：先问一声（改坏的配置文件存上去，服务可能就起不来了）
            if (Store.Config.CodeEditor is { CheckSyntax: true, AskBeforeSaveWithErrors: true })
            {
                var check = await ViewCode.CheckNowAsync(text);
                if (check.Issues.Count > 0)
                {
                    var first = check.Issues[0];
                    var sure = check.Issues.Any(x => x.Sure);
                    if (MessageBox.Show(owner,
                            $"「{ServerPath.NameOf(path)}」{(sure ? "有语法错误" : "可能有语法错误")}（{ViewCode.Syntax.Name}）：\n\n{first}" +
                            (check.Issues.Count > 1 ? $"\n（一共 {check.Issues.Count} 处）" : "") +
                            "\n\n仍然保存到服务器吗？（保存之前原文件照样会先备份到这台电脑上）",
                            "保存之前检查了一下", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) != MessageBoxResult.OK)
                        return;
                }
            }

            var link = ServerLink.For(target);

            // 打开之后，服务器上的这个文件有没有被别人（或 AI）改过
            if (await link.ExistsAsync(path))
            {
                var now = await link.ReadAsync(path, 0);
                if ((now.Size != file.Size || now.Modified != file.Modified) && MessageBox.Show(owner,
                        $"服务器上的「{ServerPath.NameOf(path)}」在你打开之后被改动过了。\n\n" +
                        "继续保存，会用你现在的内容盖掉那些改动（盖之前仍然会先备份一份到这台电脑上）。\n\n继续保存吗？",
                        "文件已经变了", MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
            }

            var backup = await ServerBackups.SaveAsync(target, path);       // 备份不成会抛出来，下面就不会写

            // 输入框里新敲的回车是 Windows 的换行；原文件用的是 Linux 换行的话，统一换回去
            if (!keepCrlf) text = text.Replace("\r\n", "\n");
            var body = ServerText.Encode(text, enc, bom);

            savingPath = path;
            try { await link.WriteAsync(path, body); }
            finally { savingPath = null; }

            saving = false;
            if (server != target || opened != file) return;
            editing = false;
            await OpenAsync(path, ask: false);
            if (opened?.Path == path)
                Info("已保存到服务器" + (backup != null ? " · 原来的文件备份在 " + backup : "") + " · " + ViewInfo.Text);
            _ = RefreshFolderAsync(ServerPath.Parent(path));
        }
        catch (Exception ex)
        {
            MessageBox.Show(owner, "没有保存成功：" + ex.Message + (opened == file && editing ? "\n\n你的修改还在输入框里，没有丢。" : ""),
                "保存失败", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
        finally
        {
            saving = false;
            ViewSaveBtn.IsEnabled = true;
            ViewCancelBtn.IsEnabled = true;
            Buttons();          // 没存成：接着编辑（输入框重新可以改）；存好了：已经重新读出来，只能看
        }
    }

    // ───────────────────────── 文件被改动时 ─────────────────────────

    /// <summary>服务器上的某个文件刚被工作台写过（AI 改的，或别的方框里保存的）。可能从后台线程通知过来。</summary>
    void File_Changed(ServerProfile changed, string path) => Dispatcher.BeginInvoke(() =>
    {
        if (changed != server || path == savingPath || !shown) return;
        _ = RefreshFolderAsync(ServerPath.Parent(path));
        if (opened?.Path != path) return;
        if (Unsaved) Info("⚠ 这个文件刚刚在服务器上被改动了（可能是 AI 改的），而你这里还有没保存的修改。");
        else _ = OpenAsync(path, ask: false);
    });

    ServerNode Find(ObservableCollection<ServerNode> list, string path)
    {
        foreach (var node in list)
        {
            if (node.IsNote) continue;
            if (node.Path == path) return node;
            if (node.IsDir && node.Loaded && path.StartsWith(node.Path.TrimEnd('/') + "/", StringComparison.Ordinal))
            {
                var inner = Find(node.Children, path);
                if (inner != null) return inner;
            }
        }
        return null;
    }

    /// <summary>文件树里某个文件夹（如果已经读过）重新读一遍，这样新建的文件马上看得到。</summary>
    async Task RefreshFolderAsync(string folder)
    {
        if (server == null || !Connected) return;
        if (folder == root)
        {
            await LoadRootAsync();
            return;
        }
        if (Find(roots, folder) is { IsDir: true, Loaded: true } node) await LoadNodeAsync(node);
    }
}
