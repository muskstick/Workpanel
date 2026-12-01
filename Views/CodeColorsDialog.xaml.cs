using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;

namespace Workpanel.Views;

/// <summary>颜色设置里的一行：一类文字的颜色。</summary>
public sealed class CodeColorRow : Observable
{
    readonly CodeColorsDialog owner;
    string hex = "";

    public CodeColorRow(CodeColorsDialog owner, CodeTheme.Item item)
    {
        this.owner = owner;
        Item = item;
    }

    public CodeTheme.Item Item { get; }
    public string Label => Item.Label;
    public string Example => Item.Example;
    public Visibility ExampleVisibility => Item.Example.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
    public string SwatchId => "CodeSwatch_" + Item.Key;
    public string HexId => "CodeColor_" + Item.Key;

    /// <summary>输入框里的字。填对了马上生效；填错了框变红，先不生效。</summary>
    public string Hex
    {
        get => hex;
        set
        {
            if (hex == value) return;
            hex = value ?? "";
            Raise(nameof(Hex));
            Raise(nameof(Swatch));
            Raise(nameof(HexBorder));
            if (CodeTheme.TryParse(hex, out var color)) owner.SetColor(Item.Key, color);
        }
    }

    public Brush Swatch => CodeTheme.TryParse(hex, out var c) ? new SolidColorBrush(c) : Brushes.Transparent;

    public Brush HexBorder => CodeTheme.TryParse(hex, out _)
        ? (Brush)Application.Current.FindResource("LineBrush")
        : (Brush)Application.Current.FindResource("DangerBrush");

    /// <summary>只改显示，不当成用户改了颜色（换配色、恢复原样时用）。</summary>
    internal void Show(string value)
    {
        hex = value ?? "";
        Raise(nameof(Hex));
        Raise(nameof(Swatch));
        Raise(nameof(HexBorder));
    }
}

/// <summary>
/// 「代码的配色和显示」：选一套配色、逐类改颜色、调字号、行号、自动换行、语法检查。右边是预览，改了马上看得到；点“确定”才保存，所有代码框一起变。
/// </summary>
public partial class CodeColorsDialog : Window
{
    readonly CodeEditorSettings working = (Store.Config.CodeEditor ?? new CodeEditorSettings()).Copy();
    readonly List<CodeColorRow> rows;
    bool loading = true;

    static readonly (string lang, string name, string text)[] Samples =
    {
        ("python", "Python（故意留了一处错）", "import os\n\n\n@app.route(\"/hello\")\ndef hello(name: str = \"world\") -> str:\n    # 打个招呼\n    count = len(name) * 2 + 0x1F\n    if name is None or count > 10:\n        return f\"Hello, {name.title()}!\"\n    print(\"少了右括号\"\n"),
        ("shell", "Shell 脚本", "#!/bin/bash\n# 每天备份一次\nset -euo pipefail\nBACKUP_DIR=\"/var/backups/$(date +%F)\"\nfor db in app logs; do\n  if [ -n \"${db}\" ]; then\n    mysqldump \"$db\" > \"$BACKUP_DIR/$db.sql\"\n  fi\ndone\necho 'done' && exit 0\n"),
        ("json", "JSON", "{\n  \"name\": \"workpanel\",\n  \"version\": 2,\n  \"enabled\": true,\n  \"tags\": [\"server\", \"ops\"],\n  \"owner\": null\n}\n"),
        ("yaml", "YAML", "# docker-compose\nservices:\n  web:\n    image: nginx:1.27\n    ports:\n      - \"80:80\"\n    restart: always\n    healthcheck:\n      test: [\"CMD\", \"curl\", \"-f\", \"http://localhost\"]\n"),
        ("nginx", "Nginx 配置", "server {\n    listen 443 ssl;\n    server_name example.com;  # 域名\n    location /api/ {\n        proxy_pass http://127.0.0.1:8080;\n        proxy_set_header Host $host;\n    }\n}\n"),
        ("javascript", "JavaScript", "const express = require('express');\nconst app = express();\n\n// 返回当前时间\napp.get('/now', async (req, res) => {\n  const now = new Date();\n  res.json({ ok: true, now, pattern: /\\d+/g.source });\n});\n\napp.listen(3000);\n"),
        ("html", "HTML", "<!DOCTYPE html>\n<html lang=\"zh\">\n<head>\n  <title>首页</title>\n  <style>body { color: #333; }</style>\n</head>\n<body>\n  <p class=\"note\">你好 &amp; 欢迎</p>\n  <script>console.log(\"hi\");</script>\n</body>\n</html>\n"),
        ("sql", "SQL", "-- 最近 7 天的订单\nSELECT o.id, u.name, SUM(o.amount) AS total\nFROM orders o\nJOIN users u ON u.id = o.user_id\nWHERE o.created_at > NOW() - INTERVAL '7 days'\nGROUP BY o.id, u.name\nORDER BY total DESC\nLIMIT 10;\n"),
        ("log", "日志", "2026-11-30 10:15:02,118 INFO  [main] Server started on port 8080\n2026-11-30 10:15:09,502 WARN  [pool-1] Slow query took 2380 ms\n2026-11-30 10:16:44,007 ERROR [pool-3] Connection refused: 10.0.0.12:5432\nNov 30 10:17:01 web01 sshd[2231]: Failed password for root from 203.0.113.9 port 52144\n"),
        ("diff", "Diff", "--- a/app.conf\n+++ b/app.conf\n@@ -1,3 +1,3 @@\n port = 8080\n-debug = true\n+debug = false\n"),
    };

    public CodeColorsDialog()
    {
        InitializeComponent();
        working.Repair();
        rows = CodeTheme.Items.Select(i => new CodeColorRow(this, i)).ToList();
        ColorRows.ItemsSource = rows;

        PresetBox.ItemsSource = CodeTheme.PresetNames;
        PresetBox.SelectedItem = working.Theme;
        SizeSlider.Value = working.FontSize;
        SizeText.Text = working.FontSize.ToString("0");
        LineNumbersBox.IsChecked = working.LineNumbers;
        WrapBox.IsChecked = working.WordWrap;
        CurrentLineBox.IsChecked = working.HighlightLine;
        CheckBox.IsChecked = working.CheckSyntax;
        AskBox.IsChecked = working.AskBeforeSaveWithErrors;
        AskBox.IsEnabled = working.CheckSyntax;
        SampleBox.ItemsSource = Samples.Select(x => x.name).ToList();

        Fill();
        Preview.PreviewSettings = working;
        // 在预览里按 Ctrl + 滚轮改了字号：滑块跟着变
        Preview.FontSizeChanged += () => SizeSlider.Value = working.FontSize;
        loading = false;
        SampleBox.SelectedIndex = 0;
    }

    /// <summary>每一行显示现在的颜色。</summary>
    void Fill()
    {
        var resolved = CodeTheme.Resolve(working.Theme, working.Colors);
        foreach (var row in rows) row.Show(CodeTheme.Hex(resolved[row.Item.Key]));
        Note();
    }

    void Note()
    {
        MineNote.Text = working.Colors.Count > 0
            ? $"在「{working.Theme}」的基础上，自己改了 {working.Colors.Count} 种颜色。"
            : $"用的是「{working.Theme}」原来的颜色。";
        ResetBtn.IsEnabled = working.Colors.Count > 0;
    }

    void Refresh()
    {
        Note();
        Preview.PreviewSettings = working;
    }

    /// <summary>用户改了一类颜色：和那一套原来的一样就不记。</summary>
    internal void SetColor(string key, Color color)
    {
        if (loading) return;
        var basis = CodeTheme.Preset(working.Theme)[key];
        var hex = CodeTheme.Hex(color);
        if (string.Equals(basis, hex, StringComparison.OrdinalIgnoreCase)) working.Colors.Remove(key);
        else working.Colors[key] = hex;
        Refresh();
    }

    void Preset_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (loading || PresetBox.SelectedItem is not string name) return;
        working.Theme = name;
        working.Colors.Clear();         // 换一套配色：从那一套原来的颜色开始
        Fill();
        Refresh();
    }

    void Reset_Click(object sender, RoutedEventArgs e)
    {
        working.Colors.Clear();
        Fill();
        Refresh();
    }

    void Swatch_Click(object sender, RoutedEventArgs e)
    {
        if ((sender as FrameworkElement)?.DataContext is not CodeColorRow row) return;
        CodeTheme.TryParse(row.Hex, out var current);
        if (ColorPicker.Pick(this, current, out var picked)) row.Hex = CodeTheme.Hex(picked);
    }

    void Hex_LostFocus(object sender, RoutedEventArgs e)
    {
        if ((sender as FrameworkElement)?.DataContext is not CodeColorRow row) return;
        var resolved = CodeTheme.Resolve(working.Theme, working.Colors);
        // 填对了就整理成 #RRGGBB；填错了就恢复成现在生效的颜色
        row.Show(CodeTheme.TryParse(row.Hex, out var c) ? CodeTheme.Hex(c) : CodeTheme.Hex(resolved[row.Item.Key]));
    }

    void Size_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (SizeText == null) return;
        SizeText.Text = SizeSlider.Value.ToString("0");
        if (loading) return;
        working.FontSize = Math.Round(SizeSlider.Value);
        Refresh();
    }

    void Option_Click(object sender, RoutedEventArgs e)
    {
        if (loading || AskBox == null) return;      // 打开时程序自己勾的，不算
        working.LineNumbers = LineNumbersBox.IsChecked == true;
        working.WordWrap = WrapBox.IsChecked == true;
        working.HighlightLine = CurrentLineBox.IsChecked == true;
        working.CheckSyntax = CheckBox.IsChecked == true;
        working.AskBeforeSaveWithErrors = AskBox.IsChecked == true;
        AskBox.IsEnabled = working.CheckSyntax;
        Refresh();
    }

    void Sample_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (SampleBox.SelectedIndex < 0) return;
        var (lang, _, text) = Samples[SampleBox.SelectedIndex];
        Preview.Syntax = CodeLanguages.ById(lang);
        Preview.Text = text;
    }

    void Ok_Click(object sender, RoutedEventArgs e)
    {
        working.Repair();
        Store.Config.CodeEditor = working.Copy();
        Store.Save();
        CodeView.RaiseSettingsChanged();
        DialogResult = true;
    }
}

/// <summary>Windows 自带的取色框（和画图、记事本里的一样）。挑过的“自定义颜色”在这次打开工作台期间记着。</summary>
static class ColorPicker
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct ChooseColorInfo
    {
        public int lStructSize;
        public IntPtr hwndOwner;
        public IntPtr hInstance;
        public int rgbResult;
        public IntPtr lpCustColors;
        public int Flags;
        public IntPtr lCustData;
        public IntPtr lpfnHook;
        public IntPtr lpTemplateName;
    }

    [DllImport("comdlg32.dll", EntryPoint = "ChooseColorW", CharSet = CharSet.Unicode)]
    static extern bool ChooseColor(ref ChooseColorInfo info);

    const int RgbInit = 0x1, FullOpen = 0x2, AnyColor = 0x100;
    static readonly int[] custom = new int[16];

    public static bool Pick(Window owner, Color initial, out Color picked)
    {
        picked = initial;
        var pin = GCHandle.Alloc(custom, GCHandleType.Pinned);
        try
        {
            var info = new ChooseColorInfo
            {
                lStructSize = Marshal.SizeOf<ChooseColorInfo>(),
                hwndOwner = owner == null ? IntPtr.Zero : new WindowInteropHelper(owner).Handle,
                rgbResult = initial.R | initial.G << 8 | initial.B << 16,
                lpCustColors = pin.AddrOfPinnedObject(),
                Flags = RgbInit | FullOpen | AnyColor,
            };
            if (!ChooseColor(ref info)) return false;
            picked = Color.FromRgb((byte)(info.rgbResult & 0xFF), (byte)(info.rgbResult >> 8 & 0xFF), (byte)(info.rgbResult >> 16 & 0xFF));
            return true;
        }
        finally { pin.Free(); }
    }
}
