# Checks "build and switch to the new version" and "go back to the previous version" on the program page.
#
#   powershell -ExecutionPolicy Bypass -File tools\update-test.ps1
#
# Works on a COPY of the program in a scratch folder with its own data folder: the real program in dist and
# your real data are never touched. The copy builds the real source code (this folder) into its own data
# folder, then replaces ITS OWN program files and restarts itself. Like the other tests it runs on a
# separate, invisible desktop unless -Foreground is given. Keep this file ASCII only.
param(
  [string]$Build = (Join-Path $PSScriptRoot '..\bin\Release\net8.0-windows'),
  [string]$Out = (Join-Path $env:TEMP 'wp-update-test'),
  [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
if (-not $Foreground -and -not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $PSScriptRoot 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Build '$Build' -Out '$Out'" 900
  exit $script:HiddenExit
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win6 {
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
function Check($ok, $what) { if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" } }
# The main window of the Workpanel.exe that runs from $exe (whichever process that is now).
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
# Answers OK in the app's Windows message box (see uitest.ps1 for why it is done this way).
function ClickMessageBoxOk($process, $timeoutMs = 300000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $process.Id)
  $boxCond = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32770')
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      $box = if ($w.Current.ClassName -eq '#32770') { $w } else { $w.FindFirst($Scope::Descendants, $boxCond) }
      if ($null -ne $box) { [Win6]::Command([IntPtr]$box.Current.NativeWindowHandle, 1); Start-Sleep -Milliseconds 300; return $true }
    }
    if ($process.HasExited) { return $false }
    Start-Sleep -Milliseconds 300
  }
  $false
}
function Hash($file) { if (Test-Path $file) { (Get-FileHash $file -Algorithm SHA256).Hash } else { 'missing' } }
function OpenProgramPage($app) {
  Click (Find $app.window 'SettingsBtn'); Start-Sleep -Milliseconds 800
  Toggle (Find $app.window 'ProgramTabBtn'); Start-Sleep -Milliseconds 800
}

$failed = 0
if (Test-Path $Out) { cmd /c rmdir /s /q "$Out" | Out-Null }
$program = Join-Path $Out 'app'
$data = Join-Path $Out 'data'
New-Item -ItemType Directory -Force $program, $data | Out-Null
Get-ChildItem $Build -File | Where-Object { $_.Extension -ne '.pdb' } | ForEach-Object { Copy-Item $_.FullName $program }
$exe = Join-Path $program 'Workpanel.exe'
$source = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$utf8 = New-Object System.Text.UTF8Encoding($false)
# The copy does not sit under the source code, so it is told where the source is (the box on the program page).
$config = '{"Version":2,"SourceDir":"' + $source.Replace('\', '\\') + '","Sections":[{"Name":"UPDATE-MARKER","Icon":"x","Widgets":[]}]}'
[IO.File]::WriteAllText((Join-Path $data 'config.json'), $config, $utf8)
$originalDll = Hash (Join-Path $program 'Workpanel.dll')

$env:WORKPANEL_DATA = $data
$first = Start-Process $exe -PassThru
try {
  $first.WaitForInputIdle() | Out-Null
  $app = AppOf $exe
  OpenProgramPage $app
  $sourceStatus = (Find $app.window 'SourceStatus').Current.Name
  $rollbackBefore = $null -eq (TryFind $app.window 'RollbackBtn')      # hidden while there is nothing to go back to
  Click (Find $app.window 'BuildBtn')
  $asked = ClickMessageBoxOk $first           # "the new version is built - switch to it now?"  OK
  $buildResult = try { (Find $app.window 'BuildResult').Current.Name } catch { '(window gone)' }
  $firstExited = $first.WaitForExit(60000)

  # the copy was replaced and started again by itself
  $second = AppOf $exe 90000
  Start-Sleep -Seconds 2
  $stagedDll = Hash (Join-Path $data 'updates\new\Workpanel.dll')
  $afterDll = Hash (Join-Path $program 'Workpanel.dll')
  $backupDll = Hash (Join-Path $data 'updates\previous\Workpanel.dll')
  $applyLog = if (Test-Path (Join-Path $data 'updates\apply.log')) { [IO.File]::ReadAllText((Join-Path $data 'updates\apply.log'), $utf8) } else { '' }
  $markerKept = [IO.File]::ReadAllText((Join-Path $data 'config.json'), $utf8).Contains('UPDATE-MARKER')

  # go back to the previous version
  OpenProgramPage $second
  $rollbackShown = $null -ne (TryFind $second.window 'RollbackBtn')
  Click (Find $second.window 'RollbackBtn')
  $askedBack = ClickMessageBoxOk $second.process 20000
  $secondExited = $second.process.WaitForExit(60000)
  $third = AppOf $exe 90000
  Start-Sleep -Seconds 2
  $rolledDll = Hash (Join-Path $program 'Workpanel.dll')
  $keptForRedo = Hash (Join-Path $data 'updates\previous\Workpanel.dll')
}
finally {
  foreach ($p in @(Get-Process Workpanel -ErrorAction SilentlyContinue)) {
    try { $path = $p.Path } catch { continue }
    if ($path -ne $exe -and $path -notlike "$data*") { continue }
    try {
      $w = AppOf $exe 3000
      [Win6]::Close([IntPtr]$w.window.Current.NativeWindowHandle)
      if (-not $p.WaitForExit(15000)) { $p.Kill() }
    } catch { if (-not $p.HasExited) { $p.Kill() } }
  }
}

"--- apply log ---"; if (Test-Path (Join-Path $data 'updates\apply.log')) { [IO.File]::ReadAllText((Join-Path $data 'updates\apply.log'), $utf8) }
"rollback: shown=$rollbackShown asked=$askedBack exited=$secondExited back-to-original=$($rolledDll -eq $originalDll) newer-kept=$($keptForRedo -eq $stagedDll)"
Check ($sourceStatus.Length -gt 0 -and $rollbackBefore) "the program page finds the source code it was pointed at, and offers no way back before there is one - $sourceStatus"
Check ($asked -and $firstExited) "building works, the user is asked before switching, and the app closes itself - $buildResult"
Check ($stagedDll -ne 'missing' -and $afterDll -eq $stagedDll -and $backupDll -eq $originalDll) 'the newly built program replaced the old one, and the old one was kept as a backup'
Check ($second.process.Id -ne $first.Id -and $markerKept) 'the app opened again by itself, with its data as it was'
Check ($applyLog.Length -gt 0 -and -not $applyLog.Contains('exception')) 'what the switch did is written down'
Check (@(Get-ChildItem (Join-Path $data 'updates') -Directory -Filter 'run-*' -ErrorAction SilentlyContinue).Count -le 2) 'old helper folders are cleaned up'
Check ($rollbackShown -and $askedBack -and $secondExited -and $rolledDll -eq $originalDll -and $keptForRedo -eq $stagedDll) 'going back puts the previous program back, and keeps the newer one so it could be switched to again'

"output folder: $Out"
if ($failed -gt 0) { throw "$failed check(s) failed" }
