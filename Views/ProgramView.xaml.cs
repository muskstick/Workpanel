using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>「设置 → 程序」：从 GitHub 下载新版本，或者编译源代码换上新版本，或者退回上一个版本。</summary>
public partial class ProgramView : UserControl
{
    readonly StringBuilder log = new();
    CancellationTokenSource building, updating;
    AppUpdate.Release found;        // 检查到的新版本
    bool loading;

    public ProgramView()
    {
        InitializeComponent();
        loading = true;
        SourceDirBox.Text = Store.Config.SourceDir ?? "";
        loading = false;
        Loaded += (_, _) => Refresh();
        Unloaded += (_, _) => Store.Save();
    }

    void Refresh()
    {
        var dll = Path.Combine(SourceCode.ProgramDir, "Workpanel.dll");
        ProgramInfo.Text = $"位置：{SourceCode.ProgramDir}" +
                           (File.Exists(dll) ? $"\n编译于：{File.GetLastWriteTime(dll):yyyy-MM-dd HH:mm:ss}" : "");
        var src = SourceCode.Dir();
        var typed = SourceDirBox.Text.Trim().Length > 0;
        SourceStatus.Text = src != null
            ? (typed ? "找到了源代码。" : $"自动找到的源代码：{src}")
            : typed ? "这个文件夹里没有 Workpanel.csproj。" : "没有自动找到源代码，请填上它所在的文件夹。";
        SourceStatus.Foreground = (Brush)FindResource(src != null ? "SubBrush" : "DangerBrush");
        BuildBtn.IsEnabled = (src != null || building != null) && updating == null;
        RollbackBtn.Visibility = SourceCode.HasPrevious && building == null && updating == null ? Visibility.Visible : Visibility.Collapsed;
        VersionText.Text = $"现在的版本：{AppUpdate.Current.ToString(3)}" +
                           (AppUpdate.Repo.Length > 0 ? $"　·　新版本从 github.com/{AppUpdate.Repo} 获取" : "　·　这个版本没有设置更新仓库");
        CheckUpdateBtn.IsEnabled = updating == null && building == null && AppUpdate.Feed != null;
    }

    void UpdateResult(string text, bool? ok)
    {
        UpdateStatus.Text = text;
        UpdateStatus.Foreground = ok == true ? new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E))
            : ok == false ? (Brush)FindResource("DangerBrush") : (Brush)FindResource("TextBrush");
    }

    async void CheckUpdate_Click(object sender, RoutedEventArgs e)
    {
        if (updating != null) return;
        found = null;
        DownloadUpdateBtn.Visibility = UpdateNotes.Visibility = Visibility.Collapsed;
        UpdateResult("正在检查…", null);
        updating = new CancellationTokenSource();
        Refresh();
        try { found = await AppUpdate.CheckAsync(updating.Token); }
        catch (Exception ex) { UpdateResult(ex.Message, false); return; }
        finally
        {
            updating.Dispose();
            updating = null;
            Refresh();
        }
        if (!AppUpdate.IsNewer(found))
        {
            UpdateResult($"已经是最新版本（{AppUpdate.Current.ToString(3)}）。", true);
            found = null;
            return;
        }
        UpdateResult($"有新版本：{found.Version.ToString(3)}" + (found.Date.Length > 0 ? $"（{found.Date}）" : "") +
                     $"，程序包 {ByteSize.Text(found.Size)}。下面是这个版本的更新内容：", null);
        UpdateNotes.Text = found.Notes.Length > 0 ? found.Notes : "（这个版本没有写更新内容）";
        UpdateNotes.Visibility = DownloadUpdateBtn.Visibility = Visibility.Visible;
    }

    async void DownloadUpdate_Click(object sender, RoutedEventArgs e)
    {
        if (updating != null) { updating.Cancel(); return; }
        if (found == null) return;
        var release = found;
        Store.Save();
        log.Clear();
        BuildLog.Text = "";
        BuildLog.Visibility = Visibility.Visible;
        updating = new CancellationTokenSource();
        DownloadUpdateBtn.Content = "停止下载";
        Refresh();
        UpdateResult("正在下载…", null);
        var last = DateTime.MinValue;
        void Progress(long done, long total) => Dispatcher.BeginInvoke(() =>
        {
            // 不用每一块都刷新界面
            if ((DateTime.Now - last).TotalMilliseconds < 200 && done < total) return;
            last = DateTime.Now;
            UpdateResult($"正在下载… {ByteSize.Text(done)} / {ByteSize.Text(total)}", null);
        });
        string problem;
        try { problem = await AppUpdate.DownloadAsync(release, Append, Progress, updating.Token); }
        catch (Exception ex) { problem = "下载时出错：" + ex.Message; }
        finally
        {
            updating.Dispose();
            updating = null;
            DownloadUpdateBtn.Content = "下载并换上新版本";
            Refresh();
        }
        if (problem != null) { UpdateResult(problem, false); return; }

        UpdateResult($"新版本 {release.Version.ToString(3)} 下载好了，核对无误，能正常启动。", true);
        if (MessageBox.Show(Window.GetWindow(this),
                $"新版本 {release.Version.ToString(3)} 下载好了。\n\n现在关掉工作台、换上新版本，然后自动重新打开吗？\n现在的程序会先备份一份，有问题可以在这里点“退回上一个版本”；" +
                "新版本要是启动不起来，会自动退回。" + BusyNote(),
                "换上新版本", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK)
        {
            UpdateResult("新版本下载好了，但还没有换上。要换的时候再点一次“下载并换上新版本”。", null);
            return;
        }
        Apply(SourceCode.Staged, $"新版本 {release.Version.ToString(3)}");
    }

    void Source_Changed(object sender, TextChangedEventArgs e)
    {
        if (loading) return;
        Store.Config.SourceDir = SourceDirBox.Text.Trim();
        Refresh();
    }

    void Browse_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new Microsoft.Win32.OpenFolderDialog { Title = "选择工作台源代码所在的文件夹（里面有 Workpanel.csproj）" };
        var start = SourceCode.Dir();
        if (start != null) dialog.InitialDirectory = start;
        if (dialog.ShowDialog(Window.GetWindow(this)) == true) SourceDirBox.Text = dialog.FolderName;
    }

    void Result(string text, bool? ok)
    {
        BuildResult.Text = text;
        BuildResult.Foreground = ok == true ? new SolidColorBrush(Color.FromRgb(0x1E, 0x8E, 0x4E))
            : ok == false ? (Brush)FindResource("DangerBrush") : (Brush)FindResource("SubBrush");
    }

    void Append(string line) => Dispatcher.BeginInvoke(() =>
    {
        log.AppendLine(line);
        // 只留最后一段，太长了界面会卡
        if (log.Length > 60000) log.Remove(0, log.Length - 50000);
        BuildLog.Text = log.ToString();
        BuildLog.ScrollToEnd();
    });

    static string BusyNote() =>
        Store.Config.Agents.Where(a => a.IsBusy).Select(a => a.Name).ToList() is { Count: > 0 } busy
            ? $"\n\n注意：{string.Join("、", busy.Select(n => "「" + n + "」"))}正在干活，关掉工作台会打断它。"
            : "";

    async void Build_Click(object sender, RoutedEventArgs e)
    {
        if (building != null) { building.Cancel(); return; }
        Store.Save();
        log.Clear();
        BuildLog.Text = "";
        BuildLog.Visibility = Visibility.Visible;
        building = new CancellationTokenSource();
        BuildBtn.Content = "停止编译";
        RollbackBtn.Visibility = Visibility.Collapsed;
        Result("正在编译，大约需要一两分钟…", null);
        string problem;
        try { problem = await SourceCode.BuildAsync(Append, building.Token); }
        catch (Exception ex) { problem = "编译时出错：" + ex.Message; }
        finally
        {
            building.Dispose();
            building = null;
            BuildBtn.Content = "编译并换上新版本";
            Refresh();
        }
        if (problem != null) { Result(problem, false); return; }

        Result("编译通过，新程序能正常启动。", true);
        if (MessageBox.Show(Window.GetWindow(this),
                "新版本编译好了。\n\n现在关掉工作台、换上新版本，然后自动重新打开吗？\n现在的程序会先备份一份，有问题可以在这里点“退回上一个版本”；" +
                "新版本要是启动不起来，会自动退回。" + BusyNote(),
                "换上新版本", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK)
        {
            Result("编译通过，但还没有换上。要换的时候再点一次“编译并换上新版本”。", null);
            return;
        }
        Apply(SourceCode.Staged, "新版本");
    }

    void Rollback_Click(object sender, RoutedEventArgs e)
    {
        if (!SourceCode.HasPrevious) return;
        var dll = Path.Combine(SourceCode.Previous, "Workpanel.dll");
        if (MessageBox.Show(Window.GetWindow(this),
                $"退回到上一个版本（编译于 {File.GetLastWriteTime(dll):yyyy-MM-dd HH:mm}）吗？\n\n会关掉工作台、换回那个版本，然后自动重新打开。现在这个版本会留作备份，可以再换回来。" + BusyNote(),
                "退回上一个版本", MessageBoxButton.OKCancel, MessageBoxImage.Question) != MessageBoxResult.OK) return;
        Apply(SourceCode.Previous, "上一个版本");
    }

    void Apply(string from, string what)
    {
        try
        {
            Store.Save();
            SourceCode.StartApply(from);
        }
        catch (Exception ex)
        {
            Result($"没能开始换上{what}：{ex.Message}", false);
            return;
        }
        Result($"正在关掉工作台、换上{what}…", null);
        Application.Current.MainWindow?.Close();
    }
}
