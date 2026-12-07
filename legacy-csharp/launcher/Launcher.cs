// 「打开工作台.exe」：双击它打开工作台。发布时放在程序旁边（给别人的程序包里）。
// 源代码文件夹最外层那个同名的不是它，是工作台程序自己的启动文件（直接加载 dist 里的程序，见 Workpanel.csproj 的 MakeOuterHost）；
// 下面“去旁边的 dist 里找 Workpanel.exe”是给以前的放法留的。
// 这台电脑没装 .NET 8 桌面运行时（工作台需要它）时，用中文说明，关掉提示后打开微软的下载页面。
//
// 它自己用 .NET Framework 4 写（Windows 10/11 都自带），所以在没装 .NET 8 的电脑上也能运行。
// 发布时由 Workpanel.csproj 用 Windows 自带的 csc.exe 编译，只能用 C# 5 的写法。
// 判断缺不缺 .NET 8 不靠自己猜：直接启动 Workpanel.exe，由 .NET 自己的启动程序决定；
// 它找不到运行环境时会马上退出并给出固定的错误码，这时候才提示。
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Launcher
{
    const string Download = "https://dotnet.microsoft.com/zh-cn/download/dotnet/8.0";

    // .NET 启动程序的错误码：一个 .NET 都没装（找不到 hostfxr），装了但没有 8.0 的桌面运行时
    const uint NoDotnet = 0x80008083;
    const uint FrameworkMissing = 0x80008096;

    [STAThread]
    static int Main()
    {
        var dir = AppDomain.CurrentDomain.BaseDirectory;
        var app = Path.Combine(dir, "Workpanel.exe");
        // 放在源代码文件夹最外层的那一份：程序在旁边的 dist 文件夹里
        var inDist = Path.Combine(dir, "dist", "Workpanel.exe");
        if (!File.Exists(app) && File.Exists(inDist)) app = inDist;
        if (!File.Exists(app))
        {
            MessageBox.Show("在这个文件夹里找不到 Workpanel.exe。\n\n请把整个工作台文件夹一起拷过来，再双击“打开工作台”。",
                "打不开工作台", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 2;
        }

        var start = new ProcessStartInfo(app) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(app) };
        // 缺运行环境时不要弹微软的英文对话框，由这里用中文说
        start.EnvironmentVariables["DOTNET_DISABLE_GUI_ERRORS"] = "1";
        Process process;
        try { process = Process.Start(start); }
        catch (Exception ex)
        {
            MessageBox.Show("没能打开工作台：" + ex.Message, "打不开工作台", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 3;
        }

        // 缺运行环境时它马上就退出；正常打开的话会一直开着，等一会儿就不管它了
        if (!process.WaitForExit(10000)) return 0;
        var code = unchecked((uint)process.ExitCode);
        if (code != NoDotnet && code != FrameworkMissing) return process.ExitCode;

        MessageBox.Show(
            "这台电脑还没有安装 .NET 8 桌面运行时，工作台需要它才能运行。\n\n" +
            "关掉这个提示后会打开微软的下载页面：请在“.NET 桌面运行时 8.0”那一栏，下载 Windows x64 的安装程序。\n\n" +
            "装好以后，再双击“打开工作台”就行了。",
            "需要先安装 .NET 8", MessageBoxButtons.OK, MessageBoxIcon.Information);
        Open(Download);
        return 1;
    }

    static void Open(string url)
    {
        // 测试时不真的打开浏览器：把网址写到这个文件里
        var log = Environment.GetEnvironmentVariable("WORKPANEL_LAUNCHER_URL_LOG");
        if (!string.IsNullOrEmpty(log))
        {
            File.WriteAllText(log, url);
            return;
        }
        try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
        catch (Exception ex)
        {
            MessageBox.Show("没能打开浏览器（" + ex.Message + "）。请自己在浏览器里打开这个网址：\n\n" + url,
                "需要先安装 .NET 8", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }
    }
}
