using System.Diagnostics;
using System.Text;
using Workpanel.Views;

namespace Workpanel;

public static partial class AgentTools
{
    // ───────────────────────── 命令 ─────────────────────────

    static async Task<ToolOutcome> RunCommand(Agent a, ToolCall call, RunContext ctx)
    {
        var root = WorkDirOf(a);
        var command = call.Str("command");
        if (string.IsNullOrWhiteSpace(command)) return ToolOutcome.Fail("命令是空的。", "参数不完整");

        // 命令的影响范围无法事先限定在工作目录内，所以逐条确认，没有“本轮都允许”。
        // 只有用户对这个主体打开了“完全放开”，才直接运行（照样记进 audit.log，会话里也看得到每一条）。
        if (ctx.Token.IsCancellationRequested) return a.CommandsUnconfirmed ? Stopped : Abandoned;     // 这一轮已经不要结果了：命令不启动
        if (!a.CommandsUnconfirmed)
        {
            var answer = ConfirmDialog.Ask(a.Name, "想运行一条命令",
                $"运行位置：{root}\n\n──── 命令 ────\n{command}\n\n命令能做的事不受工作目录限制，请确认看得懂再允许。", offerAll: false, cancel: ctx.Token);
            if (ctx.Token.IsCancellationRequested) return Abandoned;
            if (answer == ConfirmResult.Deny)
                return ToolOutcome.Fail("用户拒绝运行这条命令。请不要重试，先问问用户想怎么做。", "用户已拒绝");
        }

        var psi = new ProcessStartInfo("powershell.exe")
        {
            WorkingDirectory = root,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var arg in new[] { "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                     "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command })
            psi.ArgumentList.Add(arg);

        using var process = Process.Start(psi);
        var output = new StringBuilder();
        void Collect(string line) { if (line != null) lock (output) output.AppendLine(line); }
        process.OutputDataReceived += (_, e) => Collect(e.Data);
        process.ErrorDataReceived += (_, e) => Collect(e.Data);
        process.BeginOutputReadLine();
        process.BeginErrorReadLine();

        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ctx.Token);
        timeout.CancelAfter(TimeSpan.FromSeconds(CommandTimeoutSeconds));
        var timedOut = false;
        try
        {
            await process.WaitForExitAsync(timeout.Token);
        }
        catch (OperationCanceledException)
        {
            try { process.Kill(entireProcessTree: true); } catch { }
            if (ctx.Token.IsCancellationRequested) throw;
            timedOut = true;
        }

        string text;
        lock (output) text = output.ToString().Trim();
        var full = text.Length;
        if (full > MaxCommandOutput)
            text = $"（输出共 {full:N0} 字，只保留最后 {MaxCommandOutput:N0} 字）\n" + text.Substring(full - MaxCommandOutput);

        if (timedOut)
            return ToolOutcome.Fail($"命令运行超过 {CommandTimeoutSeconds} 秒，已被终止。已有输出：\n{text}", "超时，已终止");

        var code = process.ExitCode;
        var result = $"退出码 {code}。\n{(text.Length == 0 ? "（没有输出）" : text)}";
        return code == 0 ? ToolOutcome.Ok(result, "运行成功") : ToolOutcome.Fail(result, $"运行失败（退出码 {code}）");
    }
}
