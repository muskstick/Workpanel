# Checks "check for updates / download and switch to the new version" on the program page, against a local
# stand-in for the GitHub update repository (python's http.server serving latest.json and the program package).
#
#   powershell -ExecutionPolicy Bypass -File tools\download-update-test.ps1
#
# Works on a COPY of the program in a scratch folder with its own data folder: the real program in dist and your
# real data are never touched, and nothing is fetched from the internet. Steps: (1) the repository holds an older
# version: "already up to date"; (2) the package does not match its SHA-256: refused, nothing replaced; (3) a real
# 9.9.9 package: downloaded, checked, switched to, and the app restarts as 9.9.9.
# Runs on a separate, invisible desktop unless -Foreground is given. Keep this file ASCII only.
param(
  [string]$Build = '',
  [string]$Out = (Join-Path $env:TEMP 'wp-download-update-test'),
  [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
$tools = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Build) { $Build = Join-Path $tools '..\bin\Release\net8.0-windows' }
if (-not $Foreground -and -not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $tools 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Build '$Build' -Out '$Out'" 900
  exit $script:HiddenExit
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.IO.Compression, System.IO.Compression.FileSystem
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win7 {
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
  public static void Command(IntPtr dialog, int id) { PostMessage(dialog, 0x0111, new IntPtr(id), IntPtr.Zero); }
}
"@
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Type = [System.Windows.Automation.ControlType]
function TryFind($root, $id) {
  $root.FindFirst($Scope::Descendants, (New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)))
}
function Find($root, $id) {
  $el = TryFind $root $id
  if ($null -eq $el) { throw "element not found: $id" }
  $el
}
function Click($el) { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Toggle($el) { $el.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() }
function NameOf($root, $id) { $el = TryFind $root $id; if ($null -eq $el) { '' } else { $el.Current.Name } }
function ValueOf($root, $id) { $el = TryFind $root $id; if ($null -eq $el) { '' } else { $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } }
function Check($ok, $what) { if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" } }
function AppOf($exe, $timeoutMs = 60000) {
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($p in @(Get-Process Workpanel -ErrorAction SilentlyContinue)) {
      try { $path = $p.Path } catch { continue }
      if ($path -ne $exe) { continue }
      $cond = New-Object System.Windows.Automation.AndCondition -ArgumentList (,[System.Windows.Automation.Condition[]]@(
        (New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $p.Id)),
        (New-Object System.Windows.Automation.PropertyCondition($AE::FrameworkIdProperty, 'WPF')),
        (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::Window))))
      $w = $AE::RootElement.FindFirst($Scope::Children, $cond)
      if ($null -ne $w) { return @{ process = $p; window = $w } }
    }
    Start-Sleep -Milliseconds 300
  }
  throw "no window of $exe appeared"
}
function ClickMessageBoxOk($process, $timeoutMs = 120000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $process.Id)
  $boxCond = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32770')
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      $box = if ($w.Current.ClassName -eq '#32770') { $w } else { $w.FindFirst($Scope::Descendants, $boxCond) }
      if ($null -ne $box) { [Win7]::Command([IntPtr]$box.Current.NativeWindowHandle, 1); Start-Sleep -Milliseconds 300; return $true }
    }
    if ($process.HasExited) { return $false }
    Start-Sleep -Milliseconds 300
  }
  $false
}
# Waits until the element's name stops saying it is busy (the status line of the update card).
function WaitStatus($root, $id, $pattern, $timeoutMs = 120000) {
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    $text = NameOf $root $id
    if ($text -match $pattern) { return $text }
    Start-Sleep -Milliseconds 300
  }
  NameOf $root $id
}
function Hash($file) { if (Test-Path $file) { (Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant() } else { 'missing' } }
function OpenProgramPage($app) {
  Click (Find $app.window 'SettingsBtn'); Start-Sleep -Milliseconds 800
  Toggle (Find $app.window 'ProgramTabBtn'); Start-Sleep -Milliseconds 800
}
function WriteFeed($version, $sha, $size) {
  $json = '{"version":"' + $version + '","date":"2026-12-01","notes":"TEST-NOTES-' + $version + '","file":"Workpanel-9.9.9.zip","size":' + $size + ',"sha256":"' + $sha + '"}'
  [IO.File]::WriteAllText((Join-Path $feed 'latest.json'), $json, (New-Object System.Text.UTF8Encoding($false)))
}

$failed = 0
if (Test-Path $Out) { cmd /c rmdir /s /q "$Out" | Out-Null }
$program = Join-Path $Out 'app'
$data = Join-Path $Out 'data'
$feed = Join-Path $Out 'feed'
New-Item -ItemType Directory -Force $program, $data, $feed | Out-Null
Get-ChildItem $Build -File | Where-Object { $_.Extension -ne '.pdb' } | ForEach-Object { Copy-Item $_.FullName $program }
$exe = Join-Path $program 'Workpanel.exe'
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $data 'config.json'), '{"Version":2,"Sections":[{"Name":"UPDATE-MARKER","Icon":"x","Widgets":[]}]}', $utf8)
$originalDll = Hash (Join-Path $program 'Workpanel.dll')

# the "9.9.9" package: the real source built with another version number, in its own build folders
$release = Join-Path $Out 'release\Workpanel'
$source = (Resolve-Path (Join-Path $tools '..')).Path
& dotnet publish (Join-Path $source 'Workpanel.csproj') -c Release -p:DebugType=none -p:Version=9.9.9 -o $release --artifacts-path (Join-Path $Out 'artifacts') -nologo | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'could not build the test package' }
$zip = Join-Path $feed 'Workpanel-9.9.9.zip'
$archive = [IO.Compression.ZipFile]::Open($zip, 'Create')
foreach ($f in Get-ChildItem $release -File) { [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $f.FullName, 'Workpanel/' + $f.Name) }
$archive.Dispose()
$zipSha = Hash $zip
$zipSize = (Get-Item $zip).Length
$releaseDll = Hash (Join-Path $release 'Workpanel.dll')

# the stand-in for GitHub
$listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0); $listener.Start(); $port = $listener.LocalEndpoint.Port; $listener.Stop()
$server = Start-Process python -ArgumentList '-m', 'http.server', $port, '--bind', '127.0.0.1', '--directory', "`"$feed`"" -PassThru -WindowStyle Hidden
Start-Sleep -Seconds 2

$env:WORKPANEL_DATA = $data
$env:WORKPANEL_UPDATE_FEED = "http://127.0.0.1:$port/latest.json"
$first = Start-Process $exe -PassThru
try {
  $first.WaitForInputIdle() | Out-Null
  $app = AppOf $exe
  OpenProgramPage $app
  $versionBefore = NameOf $app.window 'VersionText'

  # 1. the repository's newest version is older: nothing to do
  WriteFeed '1.0.0' $zipSha $zipSize
  Click (Find $app.window 'CheckUpdateBtn')
  $upToDate = WaitStatus $app.window 'UpdateStatus' '\d+\.\d+\.\d+'
  $noDownloadButton = $null -eq (TryFind $app.window 'DownloadUpdateBtn')

  # 2. a newer version whose package does not match its SHA-256: shown, but refused at download
  WriteFeed '9.9.9' ('0' * 64) $zipSize
  Click (Find $app.window 'CheckUpdateBtn')
  $offered = WaitStatus $app.window 'UpdateStatus' '9\.9\.9'
  $notes = ValueOf $app.window 'UpdateNotes'
  Click (Find $app.window 'DownloadUpdateBtn')
  $refused = WaitStatus $app.window 'UpdateStatus' 'SHA-256'
  Start-Sleep -Seconds 1
  $stillRunning = -not $first.HasExited
  $unchanged = (Hash (Join-Path $program 'Workpanel.dll')) -eq $originalDll

  # 3. the real package: downloaded, checked, switched to; the app restarts as 9.9.9
  WriteFeed '9.9.9' $zipSha $zipSize
  Click (Find $app.window 'CheckUpdateBtn')
  [void](WaitStatus $app.window 'UpdateStatus' '9\.9\.9')
  Click (Find $app.window 'DownloadUpdateBtn')
  $asked = ClickMessageBoxOk $first
  $firstExited = $first.WaitForExit(60000)
  $second = AppOf $exe 90000
  Start-Sleep -Seconds 2
  $afterDll = Hash (Join-Path $program 'Workpanel.dll')
  $backupDll = Hash (Join-Path $data 'updates\previous\Workpanel.dll')
  OpenProgramPage $second
  $versionAfter = NameOf $second.window 'VersionText'
  $markerKept = [IO.File]::ReadAllText((Join-Path $data 'config.json'), $utf8).Contains('UPDATE-MARKER')
}
finally {
  foreach ($p in @(Get-Process Workpanel -ErrorAction SilentlyContinue)) {
    try { $path = $p.Path } catch { continue }
    if ($path -ne $exe -and $path -notlike "$data*") { continue }
    try {
      $w = AppOf $exe 3000
      [Win7]::Close([IntPtr]$w.window.Current.NativeWindowHandle)
      if (-not $p.WaitForExit(15000)) { $p.Kill() }
    } catch { if (-not $p.HasExited) { $p.Kill() } }
  }
  if ($server -and -not $server.HasExited) { $server.Kill() }
}

Check ($versionBefore -match '1\.\d+\.\d+' -and $versionBefore -notmatch '9\.9\.9') "the program page shows the version of the running program - '$versionBefore'"
Check ($upToDate -match '\d+\.\d+\.\d+' -and $upToDate -notmatch '1\.0\.0' -and $noDownloadButton) "an older version in the repository: up to date, nothing offered - '$upToDate'"
Check ($offered -match '9\.9\.9' -and $notes -eq 'TEST-NOTES-9.9.9') "a newer version is offered with its release notes - '$offered' / '$notes'"
Check ($refused -match 'SHA-256' -and $stillRunning -and $unchanged) "a package that does not match its SHA-256 is refused and nothing is replaced - '$refused'"
Check ($asked -and $firstExited -and $afterDll -eq $releaseDll -and $backupDll -eq $originalDll) 'the real package is downloaded, the user is asked, and it replaces the program (the old one is kept as a backup)'
Check ($versionAfter -match '9\.9\.9' -and $markerKept) "the app restarts as the new version, with its data as it was - '$versionAfter'"

"output folder: $Out"
if ($failed -gt 0) { throw "$failed check(s) failed" }
