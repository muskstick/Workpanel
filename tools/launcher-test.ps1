# Test for the launcher ("open the workbench" exe, launcher\Launcher.cs): on a computer without the .NET 8
# desktop runtime it explains that in Chinese and, once the message is closed, opens the download page;
# with the runtime it just starts Workpanel.exe and goes away. Runs on the invisible desktop
# (tools\hidden-desktop.ps1). The missing runtime is simulated by a copy of the program whose
# Workpanel.runtimeconfig.json asks for a runtime version that does not exist. No browser is opened:
# WORKPANEL_LAUNCHER_URL_LOG makes the launcher write the address to a file instead.
# Keep this file ASCII only.
#
#   powershell -ExecutionPolicy Bypass -File tools\launcher-test.ps1 -Launcher path\to\launcher.exe [-Build folder]
param(
  [string]$Launcher = '',
  [string]$Build = '',
  [string]$Out = (Join-Path $env:TEMP 'wp-launcher-test')
)

$ErrorActionPreference = 'Stop'
if (-not $Launcher) { throw 'give the launcher to test: -Launcher path\to\launcher.exe' }
if (-not $Build) { $Build = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) '..\bin\Release\net8.0-windows' }
if (-not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $PSScriptRoot 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Launcher '$Launcher' -Build '$Build' -Out '$Out'" 300
  exit $script:HiddenExit
}
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Native {
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
  [DllImport("user32.dll")] static extern IntPtr GetDlgItem(IntPtr dialog, int id);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowText(IntPtr h, System.Text.StringBuilder text, int max);
  // a message box keeps its text in the static control with id 0xFFFF
  public static string MessageText(IntPtr box) {
    var item = GetDlgItem(box, 0xFFFF);
    if (item == IntPtr.Zero) return "";
    var sb = new System.Text.StringBuilder(4096);
    GetWindowText(item, sb, sb.Capacity);
    return sb.ToString();
  }
}
"@
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]

$failed = 0
function Check($ok, $what) {
  if ($ok) { "PASS  $what" } else { "FAIL  $what"; $script:failed++ }
}

# the top-level windows of one process, as (name, handle)
function WindowsOf($processId) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $processId)
  @($AE::RootElement.FindAll($Scope::Children, $cond) | Where-Object { $_.Current.ClassName -notlike '*IME*' -and $_.Current.Name -ne '' })
}
function WaitWindow($processId, $seconds) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    $w = @(WindowsOf $processId)
    if ($w.Count -gt 0) { return $w[0] }
    Start-Sleep -Milliseconds 200
  }
  $null
}
function TextOf($window) { [Native]::MessageText([IntPtr]$window.Current.NativeWindowHandle) }

if (Test-Path $Out) { Remove-Item -Recurse -Force $Out }
New-Item -ItemType Directory -Force $Out | Out-Null
function NewCopy($name, $withApp) {
  $dir = Join-Path $Out $name
  New-Item -ItemType Directory -Force $dir | Out-Null
  if ($withApp) { Copy-Item (Join-Path $Build '*') $dir -Recurse }
  Copy-Item $Launcher (Join-Path $dir 'launcher.exe')
  $dir
}
function StartLauncher($dir, $tag) {
  $env:WORKPANEL_DATA = Join-Path $Out "data-$tag"
  $env:WORKPANEL_LAUNCHER_URL_LOG = Join-Path $Out "url-$tag.txt"
  Start-Process (Join-Path $dir 'launcher.exe') -PassThru
}

# ---- 1. no .NET 8: Chinese message, the download page once it is closed ----
$missing = NewCopy 'missing' $true
$rc = Join-Path $missing 'Workpanel.runtimeconfig.json'
[IO.File]::WriteAllText($rc, ([IO.File]::ReadAllText($rc) -replace '"version": "8\.0\.0"', '"version": "99.0.0"'))
$clock = [Diagnostics.Stopwatch]::StartNew()
$p1 = StartLauncher $missing 'missing'
$box = WaitWindow $p1.Id 20
$shownAfter = $clock.Elapsed.TotalSeconds
$title = if ($box) { $box.Current.Name } else { '' }
$text = if ($box) { TextOf $box } else { '' }
$appWindows = @(Get-Process Workpanel -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$missing*" })
if ($box) { [Native]::Close([IntPtr]$box.Current.NativeWindowHandle) }
$p1.WaitForExit(10000) | Out-Null
$url = Get-Content (Join-Path $Out 'url-missing.txt') -Raw -ErrorAction SilentlyContinue
Check ($box -and $title -like '*.NET 8*' -and $text -like '*.NET 8*' -and $text -like '*x64*') "no .NET 8: the launcher explains it in its own message - '$title' / '$($text -replace '\s+', ' ')'"
Check ($shownAfter -lt 10) "no .NET 8: the message comes at once, not after a wait - $([Math]::Round($shownAfter, 1)) s"
Check ($appWindows.Count -eq 0) 'no .NET 8: no English .NET dialog stays open behind it'
Check ($p1.HasExited -and $p1.ExitCode -eq 1 -and "$url".Trim() -eq 'https://dotnet.microsoft.com/zh-cn/download/dotnet/8.0') "no .NET 8: closing the message opens the .NET 8 download page - exit $($p1.ExitCode), '$url'"

# ---- 1b. no .NET at all: the same message (DOTNET_ROOT points at an empty folder, so no runtime is found) ----
$empty = Join-Path $Out 'no-dotnet'
New-Item -ItemType Directory -Force $empty | Out-Null
$env:DOTNET_ROOT = $empty; $env:DOTNET_ROOT_X64 = $empty
$noDotnet = NewCopy 'nodotnet' $true
$p1b = StartLauncher $noDotnet 'nodotnet'
$box1b = WaitWindow $p1b.Id 20
$text1b = if ($box1b) { TextOf $box1b } else { '' }
if ($box1b) { [Native]::Close([IntPtr]$box1b.Current.NativeWindowHandle) }
$p1b.WaitForExit(10000) | Out-Null
Remove-Item Env:DOTNET_ROOT, Env:DOTNET_ROOT_X64
$url1b = Get-Content (Join-Path $Out 'url-nodotnet.txt') -Raw -ErrorAction SilentlyContinue
Check ($box1b -and $text1b -like '*.NET 8*' -and $p1b.ExitCode -eq 1 -and "$url1b".Trim() -like 'https://dotnet.microsoft.com/*') "no .NET at all: the same message and download page - exit $($p1b.ExitCode)"

# ---- 2. with .NET 8: the workbench opens, no message, the launcher goes away ----
$ok = NewCopy 'ok' $true
$p2 = StartLauncher $ok 'ok'
$deadline = (Get-Date).AddSeconds(30)
$app = $null
while (-not $app -and (Get-Date) -lt $deadline) {
  $app = Get-Process Workpanel -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$ok*" -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  Start-Sleep -Milliseconds 300
}
$launcherWindows = @(WindowsOf $p2.Id).Count
$p2.WaitForExit(15000) | Out-Null
Check ($null -ne $app) 'with .NET 8: the workbench opens'
Check ($launcherWindows -eq 0 -and -not (Test-Path (Join-Path $Out 'url-ok.txt'))) 'with .NET 8: no message and no download page'
Check ($p2.HasExited -and $p2.ExitCode -eq 0) "with .NET 8: the launcher goes away by itself - exit $(if ($p2.HasExited) { $p2.ExitCode } else { 'still running' })"
if ($app) {
  [Native]::Close($app.MainWindowHandle)
  if (-not $app.WaitForExit(20000)) { $app.Kill() }
}

# ---- 2b. the copy in the source folder's top level: the program is in the dist folder beside it ----
$top = Join-Path $Out 'top'
New-Item -ItemType Directory -Force (Join-Path $top 'dist') | Out-Null
Copy-Item (Join-Path $Build '*') (Join-Path $top 'dist') -Recurse
Copy-Item $Launcher (Join-Path $top 'launcher.exe')
$p2b = StartLauncher $top 'top'
$deadline = (Get-Date).AddSeconds(30)
$app2b = $null
while (-not $app2b -and (Get-Date) -lt $deadline) {
  $app2b = Get-Process Workpanel -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$top\dist\*" -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
  Start-Sleep -Milliseconds 300
}
$topWindows = @(WindowsOf $p2b.Id).Count
$p2b.WaitForExit(15000) | Out-Null
Check ($null -ne $app2b -and $topWindows -eq 0 -and $p2b.ExitCode -eq 0) "top level: the launcher opens the program in the dist folder beside it - exit $(if ($p2b.HasExited) { $p2b.ExitCode } else { 'still running' })"
if ($app2b) {
  [Native]::Close($app2b.MainWindowHandle)
  if (-not $app2b.WaitForExit(20000)) { $app2b.Kill() }
}

# ---- 3. the launcher copied without the rest of the program ----
$alone = NewCopy 'alone' $false
$p3 = StartLauncher $alone 'alone'
$box3 = WaitWindow $p3.Id 15
$text3 = if ($box3) { TextOf $box3 } else { '' }
if ($box3) { [Native]::Close([IntPtr]$box3.Current.NativeWindowHandle) }
$p3.WaitForExit(10000) | Out-Null
Check ($box3 -and $text3 -like '*Workpanel.exe*' -and $p3.ExitCode -eq 2 -and -not (Test-Path (Join-Path $Out 'url-alone.txt'))) "launcher alone: it says Workpanel.exe is missing - '$($text3 -replace '\s+', ' ')'"

"failed: $failed"
if ($failed -gt 0) { throw "$failed check(s) failed" }
