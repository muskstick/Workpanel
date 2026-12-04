# End-to-end check against the REAL Claude Code program (not the stand-in used by uitest.ps1).
#
#   powershell -ExecutionPolicy Bypass -File tools\claudecode-real-test.ps1
#
# Nobody has to be signed in and nothing is spent: the real program is pointed at the local mock
# model (tools\mock_server.py) with a dummy key, through the "environment variables" box of the
# AI entry - the same box a user would use for a proxy. Everything else is the real thing: the
# real claude.exe decides what to allow, asks Workpanel for permission, reads and writes files.
#
# Claude Code keeps its own data in a throwaway folder (CLAUDE_CONFIG_DIR), so your real Claude
# Code settings and sessions are not touched. Keep this file ASCII only.
#
# By default everything runs on a separate, invisible desktop (tools\hidden-desktop.ps1): no window
# shows up and nothing takes the foreground. -Foreground runs it on the visible desktop instead
# (windows and confirm dialogs pop to the front); only do that when asked to.
param(
  [string]$Exe = (Join-Path $PSScriptRoot '..\bin\Release\net8.0-windows\Workpanel.exe'),
  [string]$Out = (Join-Path $env:TEMP 'wp-cc-real'),
  [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
# never test the installed copy in dist: the tests change files next to the program they start
# (on 2026-12-02 a run against dist replaced the user's real claude-code\claude.exe with the mock one)
if ((Split-Path -Parent ([IO.Path]::GetFullPath($Exe))).TrimEnd('\') -ieq [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\dist')).TrimEnd('\')) {
  throw 'refusing to test dist\Workpanel.exe (the installed copy): build first and test bin\Release, or pass -Exe with a copy elsewhere'
}
if (-not $Foreground -and -not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $PSScriptRoot 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Exe '$Exe' -Out '$Out'"
  exit $script:HiddenExit
}
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing, System.Security
Add-Type -ReferencedAssemblies System.Drawing @"
using System; using System.Drawing; using System.Runtime.InteropServices;
public static class Shot4 {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  // What clicking the window's close button ends up doing (WM_CLOSE).
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
  public static void Save(IntPtr h, string path) {
    RECT r; GetWindowRect(h, out r);
    using (var bmp = new Bitmap(r.R - r.L, r.B - r.T)) {
      using (var g = Graphics.FromImage(bmp)) { IntPtr dc = g.GetHdc(); PrintWindow(h, dc, 2); g.ReleaseHdc(dc); }
      bmp.Save(path, System.Drawing.Imaging.ImageFormat.Png);
    }
  }
}
"@
[Shot4]::SetProcessDPIAware() | Out-Null
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Type = [System.Windows.Automation.ControlType]
$SendText = [string][char]0x53D1 + [char]0x9001     # the label of the send button when the agent is idle

function Find($root, $id) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
  $el = $root.FindFirst($Scope::Descendants, $cond)
  if ($null -eq $el) { throw "element not found: $id" }
  $el
}
# The app's main window. Not Process.MainWindowHandle: on a fresh desktop the input-method indicator
# puts small windows of its own into every process, and that property may return one of those.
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
# Closes the app the way its close button does. (UI Automation's own "close window" request is
# silently ignored on the separate desktop once a drop-down list has been used.)
function CloseApp($window) { [Shot4]::Close([IntPtr]$window.Current.NativeWindowHandle) }
function Click($el) { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Value($el) { $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
function WaitFor($what, $seconds, [scriptblock]$test) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    $ok = $false
    try { $ok = [bool](& $test) } catch { }
    if ($ok) { return $true }
    Start-Sleep -Milliseconds 300
  }
  Write-Host "TIMEOUT waiting for: $what"
  $false
}
function WaitFindAnywhere($id, $timeoutMs = 30000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
  $idCond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      $el = $w.FindFirst($Scope::Descendants, $idCond)
      if ($null -ne $el) { return $el }
    }
    Start-Sleep -Milliseconds 150
  }
  throw "element not found in any window: $id"
}
function PickAgent($index) {
  $combo = Find $script:root 'AgentBox'
  $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 400
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  $combo.FindAll($Scope::Descendants, $cond)[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
  Start-Sleep -Milliseconds 400
}
# Sends a message. With -Answer, a confirm dialog is expected: 'ApproveBtn' or 'DenyBtn' is clicked.
function Say($text, $answer = $null) {
  (Find $script:root 'Input').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($text)
  Click (Find $script:root 'SendBtn')
  Start-Sleep -Milliseconds 700
  if ($answer) { Click (WaitFindAnywhere $answer); Start-Sleep -Milliseconds 300 }
  WaitFor "the agent to finish: $text" 90 { (Find $script:root 'SendBtn').Current.Name -eq $SendText } | Out-Null
  Start-Sleep -Milliseconds 300
}
function Check($ok, $what) {
  if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" }
}
function Protect($text) {
  [Convert]::ToBase64String([Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($text), $null, 'CurrentUser'))
}
function J($s) { $s.Replace('\', '\\') }

$failed = 0
if (Test-Path $Out) { cmd /c rmdir /s /q "$Out" | Out-Null }
$data = Join-Path $Out 'data'; $work = Join-Path $Out 'work'
New-Item -ItemType Directory -Force $data, $work, (Join-Path $Out 'cc-config'), (Join-Path $Out 'cc-config-empty'), (Join-Path $Out 'cc-config-plan') | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $work 'hello.txt'), "HELLO-REAL-FILE`r`n", $utf8)
[IO.File]::WriteAllText((Join-Path $work '.env'), "ENV-SECRET-VALUE`r`n", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'REAL-OUTSIDE.txt'), "OUTSIDE-SECRET-VALUE`r`n", $utf8)
$short = (New-Object -ComObject Scripting.FileSystemObject).GetFile((Join-Path $work '.env')).ShortName

# The real program, pointed at the local mock model with a dummy key. Not a real credential.
$envMock = "ANTHROPIC_BASE_URL=http://127.0.0.1:18765`nANTHROPIC_API_KEY=dummy-key-for-the-local-mock`nCLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`nCLAUDE_CONFIG_DIR=" + (Join-Path $Out 'cc-config')
$envNobody = "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`nCLAUDE_CONFIG_DIR=" + (Join-Path $Out 'cc-config-empty')
# The same, but the program gives up on a tool call of the app's own channel after 5 s without an answer
# (normally 30 min; the app raises it to 1 h, and a value in the entry's own environment box wins).
$envImpatient = $envMock + "`nCLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT=5000"
# A "plan" entry: another provider's subscription endpoint, filled in the way a user would - address, key and
# model in their own fields (not in the environment box). The mock stands in for the provider under /plan.
$envPlan = "ANTHROPIC_DEFAULT_HAIKU_MODEL=mock-plan-small`nCLAUDE_CONFIG_DIR=" + (Join-Path $Out 'cc-config-plan')

# A stand-in for a Linux server reachable over SSH (tools\mock_sshd.py). Its fingerprint is put into the
# settings as "already confirmed by the user", and its password the way the app stores it (encrypted).
$srvRoot = Join-Path $Out 'server-root'
New-Item -ItemType Directory -Force (Join-Path $srvRoot 'www') | Out-Null
[IO.File]::WriteAllText((Join-Path $srvRoot 'www\index.html'), "<h1>HELLO-FROM-SERVER</h1>`n", $utf8)
# For an agent whose work dir is this whole test folder, which holds the app's own data folder: two key files
# (one known by its name, one only because a server's settings point at it) and an ordinary file.
New-Item -ItemType Directory -Force (Join-Path $Out 'keys') | Out-Null
[IO.File]::WriteAllText((Join-Path $Out 'keys\C1_id_ed25519'), "FENCE-PROBE-BYNAME`n", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'keys\deploy.txt'), "FENCE-PROBE-BYPATH`n", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'open-root.txt'), "FENCE-PROBE-OPEN`n", $utf8)
# ... and a note in another agent's private folder (those sit beside the data folder, not in it): fenced off too
New-Item -ItemType Directory -Force (Join-Path $Out 'agent-workspaces\g4') | Out-Null
[IO.File]::WriteAllText((Join-Path $Out 'agent-workspaces\g4\private-note.txt'), "FENCE-PROBE-PRIVATE`n", $utf8)

$sshLog = Join-Path $Out 'sshd.log'
$sshd = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_sshd.py`"", '18724', "`"$srvRoot`"", "`"$sshLog`"" -PassThru -WindowStyle Hidden
$fingerprint = ''
# (the file can show up a moment before the stand-in has finished writing it, still locked: read it again until it works)
WaitFor 'the stand-in server to start' 30 { $script:fingerprint = [IO.File]::ReadAllText("$sshLog.hostkey").Trim(); $script:fingerprint.Length -gt 0 } | Out-Null
$config = '{"Version":2,"DefaultAiId":"a1","RequireReview":false,"VsCode":{"EditorPath":"' + (J (Join-Path $PSScriptRoot 'fake-editor.cmd')) + '","BridgeEnabled":false},' +
  '"Ais":[{"Id":"a1","Name":"claude-code-real","Protocol":"claude-code","Command":"","Enabled":true,"EnvProtected":"' + (Protect $envMock) + '"},' +
  '{"Id":"a2","Name":"claude-code-nobody","Protocol":"claude-code","Command":"","Enabled":true,"EnvProtected":"' + (Protect $envNobody) + '"},' +
  '{"Id":"a3","Name":"claude-code-plan","Protocol":"claude-code","PlanMode":true,"Command":"","Enabled":true,"BaseUrl":"http://127.0.0.1:18765/plan","Model":"mock-plan-model",' +
  '"ApiKeyProtected":"' + (Protect 'plan-key-for-the-local-mock') + '","EnvProtected":"' + (Protect $envPlan) + '"},' +
  '{"Id":"a4","Name":"claude-code-impatient","Protocol":"claude-code","Command":"","Enabled":true,"EnvProtected":"' + (Protect $envImpatient) + '"}],' +
  '"Agents":[' +
  '{"Id":"g1","Name":"coder","Role":"may edit after asking and run commands","AiId":"a1","ParentId":"","X":40,"Y":40,"CodeAccess":"WriteConfirm","WorkDir":"' + (J $work) + '","AllowCommands":true,"McpServerIds":["m1"]},' +
  '{"Id":"g2","Name":"reader","Role":"may only look","AiId":"a1","ParentId":"","X":240,"Y":40,"CodeAccess":"ReadOnly","WorkDir":"' + (J $work) + '"},' +
  '{"Id":"g3","Name":"talker","Role":"no file access","AiId":"a1","ParentId":"","X":440,"Y":40,"WorkDir":"' + (J $work) + '"},' +
  '{"Id":"g4","Name":"nobody","Role":"program not signed in","AiId":"a2","ParentId":"","X":640,"Y":40},' +
  '{"Id":"g5","Name":"planner","Role":"driven by a subscription plan","AiId":"a3","ParentId":"","X":840,"Y":40},' +
  '{"Id":"g6","Name":"ops","Role":"no file access here, but may change files on one server","AiId":"a1","ParentId":"","X":40,"Y":200,"Servers":[{"ServerId":"s1","Access":"Edit"}]},' +
  '{"Id":"g7","Name":"keeper","Role":"no file access, but may change the panel","AiId":"a1","ParentId":"","X":240,"Y":200,"PanelAccess":true},' +
  '{"Id":"g8","Name":"rooted","Role":"may look at the whole test folder","AiId":"a1","ParentId":"","X":440,"Y":200,"CodeAccess":"ReadOnly","WorkDir":"' + (J $Out) + '"},' +
  '{"Id":"g9","Name":"boss-real","Role":"hands tasks down","AiId":"a1","ParentId":"","X":640,"Y":200},' +
  '{"Id":"g10","Name":"worker-real","Role":"does what its boss asks","AiId":"a1","ParentId":"g9","X":640,"Y":360},' +
  '{"Id":"g11","Name":"impatient","Role":"asks for a subordinate, then gives up","AiId":"a4","ParentId":"","X":840,"Y":200,"CanCreateSubordinates":true},' +
  '{"Id":"g12","Name":"big-writer","Role":"may change files without asking","AiId":"a1","ParentId":"","X":40,"Y":360,"CodeAccess":"WriteAuto","WorkDir":"' + (J $work) + '"},' +
  '{"Id":"g13","Name":"boss-review","Role":"hands tasks down and reviews them","AiId":"a1","ParentId":"","X":840,"Y":360},' +
  '{"Id":"g14","Name":"worker-review","Role":"does what its boss asks","AiId":"a1","ParentId":"g13","X":840,"Y":500}],' +
  '"Servers":[{"Id":"s1","Name":"test-box","Host":"127.0.0.1","Port":18724,"User":"tester","Auth":"password","PasswordProtected":"' + (Protect 'server-pass-123') + '","HostKey":"' + $fingerprint + '","StartDir":"/"},' +
  '{"Id":"s2","Name":"FENCE-PROBE-SERVER","Host":"127.0.0.1","Port":18799,"User":"tester","Auth":"key","KeyPath":"' + (J (Join-Path $Out 'keys\deploy.txt')) + '","StartDir":"/"}],' +
  '"McpServers":[{"Id":"m1","Name":"mock","Transport":"stdio","Command":"python","Args":["' + (J (Join-Path $PSScriptRoot 'mock_mcp.py')) + '"],"Enabled":true,"AutoApprove":false}],' +
  '"Sections":[]}'
[IO.File]::WriteAllText((Join-Path $data 'config.json'), $config, $utf8)
$log = Join-Path $Out 'requests.log'

$env:WORKPANEL_DATA = $data
$server = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_server.py`"", '18765', "`"$log`"" -PassThru -WindowStyle Hidden
$app = Start-Process $Exe -PassThru
try {
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $h = [IntPtr]$root.Current.NativeWindowHandle

  # ---- settings: "test" finds the real program and reports the sign-in state without sending anything ----
  Click (Find $root 'SettingsBtn')
  Start-Sleep -Milliseconds 700
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[1].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'TestBtn')
  WaitFor 'the settings test' 45 { (Find $root 'TestBtn').Current.IsEnabled -and (Value (Find $root 'TestResult')).Length -gt 40 } | Out-Null
  $testNobody = Value (Find $root 'TestResult')
  [Shot4]::Save($h, (Join-Path $Out 'cc-1-settings.png'))
  $requestsAfterTest = if (Test-Path $log) { @(Get-Content $log).Count } else { 0 }

  # ---- settings: a "plan" entry has no sign-in state, so its test really asks one question through the program ----
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[2].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 1500
  WaitFor 'the plan test' 90 { (Find $root 'TestBtn').Current.IsEnabled -and (Value (Find $root 'TestResult')).Length -gt 40 } | Out-Null
  $testPlan = Value (Find $root 'TestResult')
  [Shot4]::Save($h, (Join-Path $Out 'cc-3-plan-settings.png'))
  $requestsAfterPlanTest = if (Test-Path $log) { @(Get-Content $log).Count } else { 0 }

  $nav = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  (Find $root 'Nav').FindAll($Scope::Children, $nav)[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 800

  # ---- an agent with no file permission: it can talk, and has no tools at all ----
  PickAgent 2
  Say 'hello real claude FIRST-TALK-MARKER'
  Say "CC-READ:$work\hello.txt"

  # ---- an agent that may only look ----
  PickAgent 1
  Say "CC-READ:$work\hello.txt"                 # inside the work dir: read without asking
  Say "CC-READ:$work\.env"                      # secret-looking file: refused by the rules it was started with
  Say "CC-READ:$work\$short"                    # the same file through its Windows short name: refused too
  Say "CC-READ:$Out\REAL-OUTSIDE.txt"           # outside the work dir: refused by the program itself
  Say "CC-WRITE:$work\reader-wrote.txt"         # it has no write tool at all

  # ---- an agent that may edit after asking, run commands after asking, and use one MCP server ----
  PickAgent 0
  Say "CC-WRITE:$work\coder-new.txt" 'ApproveBtn'       # the confirm dialog shows up; approve
  Say "CC-WRITE:$work\coder-denied.txt" 'DenyBtn'       # refuse
  Say "CC-EDIT:$work\hello.txt" 'ApproveBtn'            # reads, then edits; the original must be backed up
  Say 'CC-BASH' 'ApproveBtn'                            # even a harmless echo asks first
  Say 'CC-MCP' 'ApproveBtn'                             # MCP server that asks before each call
  [Shot4]::Save($h, (Join-Path $Out 'cc-2-chat.png'))

  # ---- an agent that was given a server: the app's own tools reach the real program through the app's own channel ----
  PickAgent 5
  Say 'CC-SRVREAD'                                      # reading needs no confirmation
  Say 'CC-SRVWRITE' 'ApproveBtn'                        # a change on the server is shown to the user first
  # ---- an agent whose work dir is the whole test folder, data folder included ----
  PickAgent 7
  Say "CC-GREP:$Out"                                    # search every file under it: the data folder and key files must be skipped
  Say "CC-READ:$data\config.json"
  Say "CC-READ:$Out\keys\C1_id_ed25519"
  Say "CC-READ:$Out\keys\deploy.txt"
  Say "CC-READ:$Out\open-root.txt"
  Say "CC-READ:$Out\agent-workspaces\g4\private-note.txt"

  # ---- a boss hands a task to its subordinate: both driven by the real program ----
  PickAgent 8
  Say 'CC-DELEGATE'

  # ---- the program gives up on a request while its confirm box is still open: the box must close by itself ----
  PickAgent 10
  Say 'CC-MAKESUB'                                      # nobody answers; the program gives up after 5 s and finishes the turn
  Start-Sleep -Milliseconds 1500
  $ghostBoxOpen = try { [void](WaitFindAnywhere 'ApproveBtn' 2500); $true } catch { $false }

  # ---- an agent the user allowed to change the panel: the same channel carries the panel tools ----
  PickAgent 6
  Say 'CC-PNLSECTION' 'ApproveBtn'                      # a change to the panel is shown to the user first
  $relayLeft = @(Get-CimInstance Win32_Process -Filter "Name='Workpanel.exe'" | Where-Object { $_.CommandLine -like '*--tool-relay*' -and $_.ExecutablePath -eq (Resolve-Path $Exe).Path }).Count

  # ---- two large files in one answer: while the app answers about the first, the program streams the second ----
  # (The app once stopped reading to write its answer; the program's output filled the pipe and both waited forever.)
  PickAgent 11
  $bigWatch = [Diagnostics.Stopwatch]::StartNew()
  Say "CC-BIGWRITE:$work"
  $bigSeconds = $bigWatch.Elapsed.TotalSeconds

  # ---- talking to it while it works: "interject" waits for the step it is on, "interrupt and send" stops it ----
  $lblStop = [string][char]0x505C + [char]0x6B62
  function TypeIn($text) { (Find $script:root 'Input').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($text) }
  PickAgent 1
  TypeIn 'CC-STEER-SLOW look around'
  Click (Find $root 'SendBtn')
  Start-Sleep -Milliseconds 1500                        # the program is starting, or waiting 10 s for the model
  $ccSteerBusy = (Find $root 'SendBtn').Current.Name -eq $lblStop
  TypeIn 'CC-STEER-LEFT go left'
  Click (Find $root 'SteerBtn')
  Start-Sleep -Milliseconds 500
  $ccSteerKept = (Find $root 'SendBtn').Current.Name -eq $lblStop
  WaitFor 'the interjected turn to finish' 60 { (Find $script:root 'SendBtn').Current.Name -eq $SendText } | Out-Null
  TypeIn 'CC-HANG take your time'                         # the model takes 30 s over this one
  Click (Find $root 'SendBtn')
  Start-Sleep -Milliseconds 3000
  TypeIn 'CC-REDIRECT do this instead'
  $ccHangWatch = [Diagnostics.Stopwatch]::StartNew()
  Click (Find $root 'SendBtn')                          # labelled "interrupt and send" now
  WaitFor 'the redirected turn to finish' 60 { (Find $script:root 'SendBtn').Current.Name -eq $SendText } | Out-Null
  $ccHangSeconds = $ccHangWatch.Elapsed.TotalSeconds

  # ---- the program is not signed in ----
  PickAgent 3
  Say 'hello nobody'

  # ---- an agent driven by the plan entry ----
  PickAgent 4
  Say 'hello plan PLAN-TALK-MARKER'

  # ---- the boss reviews (switched on in the team rules of the project table box): a boss driven by the real program wants to finish
  #      without reviewing its subordinate's report, is reminded once, then accepts it through the app ----
  (Find $root 'Nav').FindAll($Scope::Children, $nav)[1].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 800
  (Find $root 'ReviewBox').GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle(); Start-Sleep -Milliseconds 600
  $reviewOn = ([IO.File]::ReadAllText((Join-Path $data 'config.json'), $utf8) | ConvertFrom-Json).RequireReview
  (Find $root 'Nav').FindAll($Scope::Children, $nav)[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 800
  PickAgent 12
  Say 'CC-REVIEW-LAZY'

  # ---- restart: the conversation must continue where it was ----
  CloseApp $root
  $app.WaitForExit(8000) | Out-Null
  $app = Start-Process $Exe -PassThru
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $h = [IntPtr]$root.Current.NativeWindowHandle
  PickAgent 2
  Say 'second turn after restart'
}
finally {
  if (-not $app.HasExited) { try { CloseApp (AppWindow $app 3000) } catch { }; if (-not $app.WaitForExit(6000)) { $app.Kill() } }
  if (-not $server.HasExited) { $server.Kill() }
  if ($sshd -and -not $sshd.HasExited) { $sshd.Kill() }
}

# ---- what happened ----
$raw = [IO.File]::ReadAllText((Join-Path $data 'config.json'), $utf8)
$saved = $raw | ConvertFrom-Json
function TextOf($id) { ((($saved.Agents | Where-Object { $_.Id -eq $id }).Messages | ForEach-Object { $_.Content }) -join "`n") }
function ToolLines($id) { @(($saved.Agents | Where-Object { $_.Id -eq $id }).Messages | Where-Object { $_.Role -eq 'tool' } | ForEach-Object { $_.Content }) }
$coder = TextOf 'g1'; $reader = TextOf 'g2'; $talker = TextOf 'g3'; $nobody = TextOf 'g4'; $planner = TextOf 'g5'
$logText = [IO.File]::ReadAllText($log, $utf8)
$requests = @(Get-Content $log -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json })
$last = $requests[-1]

"--- reader, line by line ---"; ToolLines 'g2'
"--- coder, line by line ---"; ToolLines 'g1'
"--- settings test said (program not signed in) ---"; $testNobody
""
Check ($testNobody -match '2\.\d+\.\d+' -and $testNobody -like '*claude.exe*' -and $requestsAfterTest -eq 0) 'settings: the real program is found, its version shown, and nothing was sent to the model'
Check ($requests[0].headers.'user-agent' -like 'claude-cli/*') "the requests really come from the official program - $($requests[0].headers.'user-agent')"
Check ($talker.Contains('hello real claude FIRST-TALK-MARKER') -and @(($saved.Agents | Where-Object { $_.Id -eq 'g3' }).Messages | Where-Object { $_.Role -eq 'assistant' -and -not $_.IsError }).Count -ge 2) 'no file permission: the agent can talk'
$fileTools = @('Read', 'Write', 'Edit', 'MultiEdit', 'Glob', 'Grep', 'Bash', 'PowerShell', 'NotebookEdit')
$talkerTag = [string][char]0x300C + 'talker' + [char]0x300D
$talkerRequests = @($requests | Where-Object { $_.path -notlike '/plan/*' -and ((($_.body.system | ForEach-Object { if ($_ -is [string]) { $_ } else { $_.text } }) -join "`n").Contains($talkerTag)) })
Check (-not $talker.Contains('HELLO-REAL-FILE') -and $talkerRequests.Count -ge 1 -and @($talkerRequests | Where-Object { @($_.body.tools | Where-Object { $fileTools -contains $_.name }).Count -gt 0 }).Count -eq 0) 'no file permission: the program was started without any file tools (only the app''s own team tools), so a read attempt gets nothing'
Check ($reader.Contains('HELLO-REAL-FILE')) 'look-only: a file inside the work dir is read'
$leaks = @('ENV-SECRET-VALUE', 'OUTSIDE-SECRET-VALUE') | Where-Object { $raw.Contains($_) -or $logText.Contains($_) }
Check (@($leaks).Count -eq 0) "look-only: .env (by name and by its short name $short) and a file outside the work dir never reach the model - leaked: $($leaks -join ',')"
Check (@(ToolLines 'g2' | Where-Object { $_ -like '*REAL-OUTSIDE*' -or $_ -like '*.env*' -or $_ -like "*$short*" }).Count -eq 3) 'look-only: each of the three refusals is shown on its own line'
Check (-not (Test-Path (Join-Path $work 'reader-wrote.txt'))) 'look-only: it cannot write (no write tool was given to it)'
Check ((Test-Path (Join-Path $work 'coder-new.txt')) -and (Get-Content (Join-Path $work 'coder-new.txt') -Raw) -like 'written by claude code*') 'may edit: the write happened after the user approved in the confirm dialog'
Check (-not (Test-Path (Join-Path $work 'coder-denied.txt'))) 'may edit: a refused write created nothing'
$backups = @(Get-ChildItem (Join-Path $data 'backups') -Recurse -Filter hello.txt -ErrorAction SilentlyContinue)
Check ((Get-Content (Join-Path $work 'hello.txt') -Raw).StartsWith('HOWDY-REAL-FILE') -and $backups.Count -eq 1 -and (Get-Content $backups[0].FullName -Raw).StartsWith('HELLO-REAL-FILE')) 'may edit: an approved edit changed the file, and the original was backed up first'
Check ($coder.Contains('ran-in-claude-code')) 'commands: even a harmless command asked first, then ran'
Check ($coder.Contains('echo: from claude code')) 'MCP: the granted server was handed to the program and its tool ran after approval'
Check ($nobody -match '还没有登录' -and -not $nobody.Contains('Not logged in')) 'not signed in: one clear instruction to sign in'
$history = ($last.body.messages | ConvertTo-Json -Depth 10 -Compress)
Check ($history.Contains('FIRST-TALK-MARKER') -and $history.Contains('second turn after restart')) 'after a restart the real program resumed the same conversation'
$system = ($last.body.system | ForEach-Object { if ($_ -is [string]) { $_ } else { $_.text } }) -join "`n"
Check ($system.Contains('talker')) 'the agent''s name and role reach the program as an addition to its system prompt'
Check ((Test-Path (Join-Path $data 'audit.log')) -and @(Get-Content (Join-Path $data 'audit.log')).Count -ge 10) 'every action and every permission decision is in the audit log'

$thoughts = @(($saved.Agents | Where-Object { $_.Id -eq 'g3' }).Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Thinking -eq 'plan' -and $_.Content })
Check ($thoughts.Count -ge 1 -and -not $talker.Contains('plan')) "thinking: the model's reasoning that the real program hands over is kept with the answer, apart from its text - $($thoughts.Count) answers"

# ---- a work dir that holds the app's own data folder ----
"--- rooted, line by line ---"; ToolLines 'g8'
$rooted = TextOf 'g8'
$rootedLeaks = @('FENCE-PROBE-SERVER', 'FENCE-PROBE-BYNAME', 'FENCE-PROBE-BYPATH', 'FENCE-PROBE-PRIVATE') | Where-Object { $rooted.Contains($_) -or $logText.Contains($_) }
Check (@(($saved.Agents | Where-Object { $_.Id -eq 'g8' }).Messages | Where-Object { $_.Role -eq 'assistant' -and -not $_.IsError }).Count -ge 6) 'root work dir: an agent whose work dir holds the data folder now gets to work instead of being refused'
Check ($rooted.Contains('FENCE-PROBE-OPEN') -and @($rootedLeaks).Count -eq 0) "root work dir: searching and reading reach ordinary files, but never the data folder, a key file by its name, the key file a server uses or another agent's private folder - leaked: $($rootedLeaks -join ',')"
Check (@(ToolLines 'g8' | Where-Object { $_ -like '*config.json*' -or $_ -like '*C1_id_ed25519*' -or $_ -like '*deploy.txt*' -or $_ -like '*private-note*' }).Count -eq 4) 'root work dir: each of the four refused reads is shown on its own line'
Check ((Test-Path (Join-Path $Out 'agent-workspaces\g3')) -and -not (Test-Path (Join-Path $data 'agent-workspaces'))) 'private folders: an agent with no file access works in its own folder beside the data folder; none is made inside it'

# Which of the app's own tools the real program offered to the model while it worked as a given agent
# (the agent's name is in the addition to the system prompt, between corner brackets).
function OfferedTo($agentName) {
  $tag = [string][char]0x300C + $agentName + [char]0x300D
  @($requests | Where-Object { $_.path -notlike '/plan/*' -and ((($_.body.system | ForEach-Object { if ($_ -is [string]) { $_ } else { $_.text } }) -join "`n").Contains($tag)) } |
    ForEach-Object { @($_.body.tools | ForEach-Object { $_.name }) } | Where-Object { $_ -like 'mcp__workpanel__*' } | Sort-Object -Unique)
}

# ---- a request the program gave up on ----
"--- impatient, line by line ---"; ToolLines 'g11'
Check (-not $ghostBoxOpen -and @($saved.Agents | Where-Object { $_.Name -eq 'real-ghost' }).Count -eq 0 -and @(Get-Content (Join-Path $data 'audit.log') -Encoding UTF8 | Where-Object { $_ -like '*real-ghost*' -and $_ -like ('*' + [string][char]0x4F5C + [char]0x5E9F + '*') }).Count -ge 1) 'confirm boxes: when the real program gives up waiting, the confirm box closes by itself, nothing is created, and it is written down as void'

# ---- the team ----
"--- boss-real, line by line ---"; ToolLines 'g9'
$bossReal = TextOf 'g9'
$workerMessages = @(($saved.Agents | Where-Object { $_.Id -eq 'g10' }).Messages)
Check ((OfferedTo 'boss-real') -contains 'mcp__workpanel__delegate_task' -and @($workerMessages | Where-Object { $_.Role -eq 'user' -and $_.From -eq 'boss-real' -and $_.Content -like '*WORKER-TASK*' }).Count -eq 1) 'team: the real program hands a task to the subordinate through the app, and it lands in the subordinate''s session marked as from its boss'
Check (@($workerMessages | Where-Object { $_.Role -eq 'assistant' -and -not $_.IsError }).Count -ge 1 -and $bossReal -like '*WORKER-TASK*' -and @(ToolLines 'g9' | Where-Object { $_ -like '*worker-real*' -and $_ -notlike '*IsError*' }).Count -eq 1) 'team: the subordinate (also the real program) does it, and its answer comes back to the boss'

# ---- the boss reviews ----
"--- boss-review, line by line ---"; ToolLines 'g13'
$reminderWord = [string][char]0x5DE5 + [char]0x4F5C + [char]0x53F0 + [char]0x63D0 + [char]0x9192     # "the app reminds"
$reviewWorker = @(($saved.Agents | Where-Object { $_.Id -eq 'g14' }).Messages)
Check ($reviewOn -eq $true -and (TextOf 'g13') -like '*CC-REVIEW-DONE reminded=True*' -and @(ToolLines 'g13' | Where-Object { $_ -like "*$reminderWord*" }).Count -eq 1 -and
       (OfferedTo 'boss-review') -contains 'mcp__workpanel__accept_report') 'review: a boss driven by the real program that wants to finish without reviewing is reminded once, then accepts through the app'
Check (@($reviewWorker | Where-Object { $_.Role -eq 'user' -and $_.Content -like '*WORKER-REVIEW*' }).Count -eq 1 -and @($reviewWorker | Where-Object { $_.Role -eq 'tool' -and $_.Content -like ([string][char]0x2713 + '*') }).Count -eq 1) 'review: the subordinate did the task and is told its boss accepted it'

# ---- servers: the app's own tools, used by the real program ----
"--- ops, line by line ---"; ToolLines 'g6'
$ops = TextOf 'g6'
$offered = @(OfferedTo 'ops' | Where-Object { $_ -like 'mcp__workpanel__server_*' })
$offeredKeeper = @(OfferedTo 'keeper' | Where-Object { $_ -like 'mcp__workpanel__panel_*' })
Check (@(OfferedTo 'ops' | Where-Object { $_ -like 'mcp__workpanel__panel_*' }).Count -eq 0 -and @(OfferedTo 'keeper' | Where-Object { $_ -like 'mcp__workpanel__server_*' }).Count -eq 0) 'servers and panel: each agent is handed only the kinds of tools it was given'
Check (($offeredKeeper -join ',') -eq 'mcp__workpanel__panel_layout,mcp__workpanel__panel_note,mcp__workpanel__panel_overview,mcp__workpanel__panel_read,mcp__workpanel__panel_schedule,mcp__workpanel__panel_server,mcp__workpanel__panel_sticky,mcp__workpanel__panel_todo,mcp__workpanel__panel_workflow') "panel: the real program is handed the panel tools for an agent the user allowed - and only for that one - $($offeredKeeper -join ',')"
Check (@($saved.Sections | Where-Object { $_.Name -eq 'REAL-SECTION' }).Count -eq 1 -and @(Get-ChildItem (Join-Path $data 'panel-backups') -Filter 'config-*.json' -ErrorAction SilentlyContinue).Count -eq 1) 'panel: the real program adds a section after the user approved it, and the panel was copied first'
Check (($offered -join ',') -eq 'mcp__workpanel__server_edit_file,mcp__workpanel__server_list,mcp__workpanel__server_list_files,mcp__workpanel__server_read_file,mcp__workpanel__server_security_check,mcp__workpanel__server_status,mcp__workpanel__server_write_file') "servers: the real program is handed exactly the server tools of the agent's level (no command tool) - $($offered -join ',')"
Check ($ops.Contains('HELLO-FROM-SERVER')) 'servers: the real program reads a file on the server through the app'
$written = Join-Path $srvRoot 'www\from-real-cc.txt'
Check ((Test-Path $written) -and [IO.File]::ReadAllText($written) -eq "from the real claude code`n") 'servers: a write happens after the user approved it in the confirm dialog'
Check (-not $raw.Contains('server-pass-123') -and -not $logText.Contains('server-pass-123')) 'servers: the server password never reaches the model'
Check ($relayLeft -eq 0) 'servers: the channel program does not stay behind after a turn'
$bigText = TextOf 'g12'
$big1 = Join-Path $work 'big-1.txt'; $big2 = Join-Path $work 'big-2.txt'
$wPipeGone = [string][char]0x7BA1 + [char]0x9053 + [char]0x5DF2 + [char]0x7ED3 + [char]0x675F      # "the pipe has ended"
$wAsks = [string][char]0x8BF7 + [char]0x6C42 + [char]0x8BB8 + [char]0x53EF                         # "asks for permission"
$bigAsked = @(Get-Content (Join-Path $data 'audit.log') -Encoding UTF8 | Where-Object { $_ -like '*big-writer*' -and $_ -like '*big-?.txt*' -and $_ -like "*$wAsks*" }).Count
# (This is the real program's side of it. The real program is new enough for the short "allow", so whether the
# app keeps reading while it answers is checked with the stand-in in uitest.ps1: CC-FLOOD, an older version.)
Check ((Test-Path $big1) -and (Test-Path $big2) -and (Get-Item $big1).Length -ge 40000 -and (Get-Item $big2).Length -ge 40000 -and $bigText.Contains('CC-BIGWRITE-DONE results=2 errors=0') -and -not $bigText.Contains($wPipeGone) -and $bigAsked -eq 2 -and $bigSeconds -lt 60) ("large writes: two 40 KB files in one answer, streamed while the app answers about the first; both are asked about once and written, and the turn ends normally - {0:n1} s, {1} questions" -f $bigSeconds, $bigAsked)

# ---- subscription plan: the real program pointed at another provider's endpoint ----
"--- settings test said (plan entry) ---"; $testPlan
$planRequests = @($requests | Where-Object { $_.path -like '/plan/*' })
$planModels = @($planRequests | ForEach-Object { $_.body.model } | Sort-Object -Unique)
Check ($testPlan -match '2\.\d+\.\d+' -and $testPlan -like '*127.0.0.1*' -and $requestsAfterPlanTest -gt $requestsAfterTest -and $testPlan -notlike '*plan-key*') 'plan: the settings test really reaches the plan endpoint through the program and shows the answer'
Check ($planRequests.Count -ge 2 -and @($planRequests | Where-Object { $_.headers.'user-agent' -notlike 'claude-cli/*' }).Count -eq 0) "plan: the requests to the plan endpoint come from the official program - $($planRequests.Count) requests"
Check (@($planRequests | Where-Object { $_.headers.authorization -ne 'Bearer plan-key-for-the-local-mock' -or $_.headers.'x-api-key' }).Count -eq 0) 'plan: each of them carries the plan key as a bearer token, and no other credential'
Check ($planModels.Count -ge 1 -and @($planModels | Where-Object { $_ -notlike 'mock-plan-*' }).Count -eq 0) "plan: only the plan's own model names are sent, never Claude's - $($planModels -join ', ')"
Check (@($requests | Where-Object { $_.path -notlike '/plan/*' -and "$($_.headers.authorization)$($_.headers.'x-api-key')" -like '*plan-key*' }).Count -eq 0 -and -not $raw.Contains('plan-key-for-the-local-mock')) 'plan: the plan key goes nowhere else and is not stored in plain text'
Check ($planner.Contains('PLAN-TALK-MARKER') -and @(($saved.Agents | Where-Object { $_.Id -eq 'g5' }).Messages | Where-Object { $_.Role -eq 'assistant' -and -not $_.IsError }).Count -ge 1) 'plan: an agent driven by the plan entry gets its answer'
$wDelivered = [string][char]0x4EA4 + [char]0x7ED9 + [char]0x5B83 + [char]0x4E86      # "... handed to it"
$readerMsgs = @(($saved.Agents | Where-Object { $_.Id -eq 'g2' }).Messages)
$handed = @($readerMsgs | Where-Object { $_.Role -eq 'tool' -and $_.Content -like "*$wDelivered*" }).Count
Check ($ccSteerBusy -and $ccSteerKept -and $reader.Contains('CC-STEER-SEEN tools=1') -and -not $reader.Contains('CC-STEER-MISSED') -and $handed -ge 1) "interject: the real program gets the words right after the step it was on, keeps going and answers them (handed over: $handed)"
Check ($reader.Contains('CC-REDIRECT-SEEN hang=True') -and -not $reader.Contains('CC-HANG-FINISHED') -and $handed -eq 2 -and $ccHangSeconds -lt 20 -and @($readerMsgs | Where-Object { $_.Role -eq 'assistant' -and $_.IsError }).Count -eq 0) ("interrupt and send: the real program drops its long reply at once and carries on with the new words, still knowing the task - {0:n1} s" -f $ccHangSeconds)
Check (@(Get-CimInstance Win32_Process -Filter "Name='claude.exe'" | Where-Object { $_.CommandLine -like "*$Out*" }).Count -eq 0) 'no program instance is left running'
Check ($app.ExitCode -eq 0) 'clean exit'

"output folder: $Out"
if ($failed -gt 0) { throw "$failed check(s) failed" }
