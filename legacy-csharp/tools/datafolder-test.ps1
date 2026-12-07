# Checks where Workpanel keeps its data: in a "data" folder next to the program, with a one-time move
# from the old place (AppData\Workpanel) on the first start.
#
#   powershell -ExecutionPolicy Bypass -File tools\datafolder-test.ps1
#
# It works on a COPY of the program in a scratch folder and on a stand-in for AppData (the APPDATA
# variable is pointed at that folder for the copies it starts), so neither the real program folder
# nor anybody's real settings are touched. Like the other tests it runs on a separate, invisible
# desktop unless -Foreground is given. Keep this file ASCII only.
param(
  [string]$Build = (Join-Path $PSScriptRoot '..\bin\Release\net8.0-windows'),
  [string]$Out = (Join-Path $PSScriptRoot '..\obj\datafolder-test'),
  [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
if (-not $Foreground -and -not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $PSScriptRoot 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Build '$Build' -Out '$Out'" 600
  exit $script:HiddenExit
}

Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Win5 {
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
}
"@
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Type = [System.Windows.Automation.ControlType]

function AppWindow($process, $timeoutMs = 20000) {
  $cond = New-Object System.Windows.Automation.AndCondition -ArgumentList (,[System.Windows.Automation.Condition[]]@(
    (New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $process.Id)),
    (New-Object System.Windows.Automation.PropertyCondition($AE::FrameworkIdProperty, 'WPF')),
    (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::Window))))
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    $w = $AE::RootElement.FindFirst($Scope::Children, $cond)
    if ($null -ne $w) { return $w }
    Start-Sleep -Milliseconds 200
  }
  throw 'the app window did not appear'
}
function Find($root, $id) {
  $el = $root.FindFirst($Scope::Descendants, (New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)))
  if ($null -eq $el) { throw "element not found: $id" }
  $el
}
function Click($el) { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Check($ok, $what) { if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" } }

# Starts one copy of the program with APPDATA pointed at $roaming, runs $steps against its window,
# then closes it the way its close button does and waits for it to finish.
function RunApp($exe, $roaming, [scriptblock]$steps) {
  $env:APPDATA = $roaming
  Remove-Item Env:WORKPANEL_DATA -ErrorAction SilentlyContinue
  $p = Start-Process $exe -PassThru
  try {
    $p.WaitForInputIdle() | Out-Null
    Start-Sleep -Seconds 2
    $root = AppWindow $p
    & $steps $root
    [Win5]::Close([IntPtr]$root.Current.NativeWindowHandle)
    if (-not $p.WaitForExit(15000)) { throw 'the app did not close' }
    $p.ExitCode
  }
  finally { if (-not $p.HasExited) { $p.Kill() } }
}
function NewProgramCopy($name) {
  $dir = Join-Path $Out $name
  & robocopy $Build $dir /E /XD data claude-code /NFL /NDL /NJH /NJS /NP | Out-Null
  $dir
}
function AiNames($configFile) { @((Get-Content $configFile -Raw -Encoding UTF8 | ConvertFrom-Json).Ais | ForEach-Object { $_.Name }) }

$failed = 0
$Out = [IO.Path]::GetFullPath($Out)
if (Test-Path $Out) { cmd /c rmdir /s /q "$Out" | Out-Null }
New-Item -ItemType Directory -Force $Out | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
$work = Join-Path $Out 'work'; New-Item -ItemType Directory -Force $work | Out-Null
$config = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'test-config.json'), $utf8).Replace('__WORKDIR__', $work.Replace('\', '\\')).Replace('__TOOLS__', $PSScriptRoot.Replace('\', '\\')).Replace('"BridgeEnabled": false', '"BridgeEnabled": true')

function NewOldData($roaming) {
  $old = Join-Path $roaming 'Workpanel'
  New-Item -ItemType Directory -Force $old, (Join-Path $old 'backups\20260101-000000\agent'), (Join-Path $old 'tmp') | Out-Null
  [IO.File]::WriteAllText((Join-Path $old 'config.json'), $config, $utf8)
  [IO.File]::WriteAllText((Join-Path $old 'backups\20260101-000000\agent\keep.txt'), 'a backed-up file', $utf8)
  [IO.File]::WriteAllText((Join-Path $old 'audit.log'), "an old audit line`r`n", $utf8)
  [IO.File]::WriteAllText((Join-Path $old 'tmp\junk.txt'), 'scratch', $utf8)
  [IO.File]::WriteAllText((Join-Path $old 'bridge.json'), '{"pipe":"stale","pid":1,"protocol":1}', $utf8)
  $old
}

# ---- A. the usual case: old data in AppData, the program starts for the first time from its own folder ----
$appA = NewProgramCopy 'app'
$roamingA = Join-Path $Out 'roaming'
$oldA = NewOldData $roamingA
$oldHash = (Get-FileHash (Join-Path $oldA 'config.json')).Hash
$ownA = Join-Path $appA 'data'

$first = @{}
$exit1 = RunApp (Join-Path $appA 'Workpanel.exe') $roamingA {
  param($root)
  Click (Find $root 'SettingsBtn'); Start-Sleep -Milliseconds 800
  $first.path = (Find $root 'PathText').Current.Name
  $first.markerOwn = Test-Path (Join-Path $ownA 'bridge.json')
}
$notes = @(Get-ChildItem $oldA -Filter *.txt)
Check ($exit1 -eq 0 -and (Test-Path (Join-Path $ownA 'config.json')) -and ((AiNames (Join-Path $ownA 'config.json')) -join ',') -eq ((AiNames (Join-Path $oldA 'config.json')) -join ',')) 'first start: the settings are moved into the data folder next to the program'
Check ((Test-Path (Join-Path $ownA 'backups\20260101-000000\agent\keep.txt')) -and (Test-Path (Join-Path $ownA 'audit.log')) -and -not (Test-Path (Join-Path $ownA 'tmp\junk.txt'))) 'first start: backups and the audit log come along, scratch files do not'
Check ((Get-FileHash (Join-Path $oldA 'config.json')).Hash -eq $oldHash -and $notes.Count -eq 1 -and (Get-Content $notes[0].FullName -Raw -Encoding UTF8).Contains($ownA)) 'first start: the old copy is left as it was, with a note saying where the data went'
Check ($first.path.Contains((Join-Path $ownA 'config.json')) -and $first.path.Contains($oldA)) "first start: the settings page shows the new place and says it was moved - $($first.path -replace '\s+', ' ')"
Check (-not $first.markerOwn -and -not (Test-Path (Join-Path $ownA 'bridge.json'))) 'first start: the marker file of the old VS Code connection is not copied (VS Code support was removed)'

$second = @{}
$exit2 = RunApp (Join-Path $appA 'Workpanel.exe') $roamingA {
  param($root)
  Click (Find $root 'SettingsBtn'); Start-Sleep -Milliseconds 800
  $second.path = (Find $root 'PathText').Current.Name
  Click (Find $root 'AddAiBtn'); Start-Sleep -Milliseconds 800       # a change: must land in the new place only
}
Check ($exit2 -eq 0 -and (AiNames (Join-Path $ownA 'config.json')).Count -eq (AiNames (Join-Path $oldA 'config.json')).Count + 1 -and (Get-FileHash (Join-Path $oldA 'config.json')).Hash -eq $oldHash) 'second start: the app reads and writes the data folder next to the program; the old copy is no longer touched'
Check ($second.path.Contains((Join-Path $ownA 'config.json')) -and -not $second.path.Contains($oldA)) 'second start: nothing is moved again'

# ---- B. started from inside another app: the AppData it is shown is that app's private copy - do not move it ----
$appB = NewProgramCopy 'app-b'
$roamingB = Join-Path $Out 'AppData\Local\Packages\SomeApp_abc\LocalCache\Roaming'     # what such a private copy looks like on disk
$oldB = NewOldData $roamingB
$third = @{}
$exit3 = RunApp (Join-Path $appB 'Workpanel.exe') $roamingB {
  param($root)
  Click (Find $root 'SettingsBtn'); Start-Sleep -Milliseconds 800
  $third.path = (Find $root 'PathText').Current.Name
}
Check ($exit3 -eq 0 -and -not (Test-Path (Join-Path $appB 'data\config.json')) -and $third.path.Contains((Join-Path $oldB 'config.json'))) "private copy: settings that are really another app's private copy are not moved in; the app keeps using them where they are - $($third.path -replace '\s+', ' ')"

# ---- C. a brand-new start: no old data anywhere ----
$appC = NewProgramCopy 'app-c'
$roamingC = Join-Path $Out 'roaming-empty'; New-Item -ItemType Directory -Force $roamingC | Out-Null
$fourth = @{}
$exit4 = RunApp (Join-Path $appC 'Workpanel.exe') $roamingC {
  param($root)
  $fourth.started = $true
}
Check ($exit4 -eq 0 -and $fourth.started -and (Test-Path (Join-Path $appC 'data\config.json')) -and -not (Test-Path (Join-Path $roamingC 'Workpanel\config.json'))) 'brand-new: the data folder is created next to the program, nothing is written to AppData'

"output folder: $Out"
if ($failed -gt 0) { throw "$failed check(s) failed" }
