# End-to-end UI test: drives the real Workpanel.exe through UI Automation against a local mock AI
# server (tools\mock_server.py, needs Python), then checks what the app saved. Uses its own throwaway
# data folder, so your real settings and API keys are never touched.
#
#   powershell -ExecutionPolicy Bypass -File tools\uitest.ps1
#
# By default everything runs on a separate, invisible desktop (tools\hidden-desktop.ps1): no window
# shows up, nothing takes the foreground, the mouse is left alone - the computer can be used normally
# meanwhile. The five checks that need real mouse drags are skipped in that mode, and the screenshots
# it saves show an empty window (nothing is drawn on a desktop nobody is looking at).
#
#   powershell -ExecutionPolicy Bypass -File tools\uitest.ps1 -Foreground
#
# runs on the visible desktop and includes them: windows pop to the front and the real mouse is
# moved for a few seconds, so leave the computer alone while it runs. Only do this when asked to.
# Keep this file ASCII only: Windows PowerShell 5.1 misreads UTF-8 scripts without a BOM.
param(
  [string]$Exe = (Join-Path $PSScriptRoot '..\bin\Release\net8.0-windows\Workpanel.exe'),
  [string]$Out = (Join-Path $env:TEMP 'workpanel-uitest'),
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
  Invoke-OnHiddenDesktop $PSCommandPath "-Exe '$Exe' -Out '$Out'" 2400     # a full run takes about 25 minutes
  exit $script:HiddenExit
}
$mouse = [bool]$Foreground      # real mouse input only reaches the visible desktop
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type -ReferencedAssemblies System.Drawing @"
using System; using System.Drawing; using System.Runtime.InteropServices; using System.Threading;
public static class Native {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  [DllImport("user32.dll")] static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr h);
  [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
  // What clicking the window's close button ends up doing (WM_CLOSE).
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
  // What pressing a button of a Windows message box ends up doing (WM_COMMAND with the button's id: 1 = OK).
  public static void Command(IntPtr dialog, int id) { PostMessage(dialog, 0x0111, new IntPtr(id), IntPtr.Zero); }
  public static void Shot(IntPtr h, string path) {
    RECT r; GetWindowRect(h, out r);
    using (var bmp = new Bitmap(r.R - r.L, r.B - r.T)) {
      using (var g = Graphics.FromImage(bmp)) { IntPtr dc = g.GetHdc(); PrintWindow(h, dc, 2); g.ReleaseHdc(dc); }
      bmp.Save(path, System.Drawing.Imaging.ImageFormat.Png);
    }
  }
  public static void Topmost(IntPtr h, bool on) {
    SetWindowPos(h, new IntPtr(on ? -1 : -2), 0, 0, 0, 0, 0x0001 | 0x0002);
  }
  public static void Drag(double x1, double y1, double x2, double y2) {
    SetCursorPos((int)x1, (int)y1); Thread.Sleep(150);
    mouse_event(2, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(150);
    for (int i = 1; i <= 12; i++) {
      SetCursorPos((int)(x1 + (x2 - x1) * i / 12), (int)(y1 + (y2 - y1) * i / 12)); Thread.Sleep(25);
    }
    Thread.Sleep(200);
    mouse_event(4, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(300);
  }
  public static void MiddleDrag(double x1, double y1, double x2, double y2) {    // hold the wheel button and drag
    SetCursorPos((int)x1, (int)y1); Thread.Sleep(150);
    mouse_event(0x20, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(150);
    for (int i = 1; i <= 12; i++) {
      SetCursorPos((int)(x1 + (x2 - x1) * i / 12), (int)(y1 + (y2 - y1) * i / 12)); Thread.Sleep(25);
    }
    Thread.Sleep(200);
    mouse_event(0x40, 0, 0, 0, UIntPtr.Zero); Thread.Sleep(300);
  }
}
"@
[Native]::SetProcessDPIAware() | Out-Null

$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Type = [System.Windows.Automation.ControlType]

function TryFind($root, $id) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
  $root.FindFirst($Scope::Descendants, $cond)
}
function Find($root, $id) {
  $el = TryFind $root $id
  if ($null -eq $el) { throw "element not found: $id" }
  $el
}
# Looks in every top-level window of the app (dialogs are separate windows).
function WaitFindAnywhere($id, $timeoutMs = 6000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      $el = TryFind $w $id
      if ($null -ne $el) { return $el }
    }
    Start-Sleep -Milliseconds 150
  }
  throw "element not found in any window: $id"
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
function CloseApp($window) { [Native]::Close([IntPtr]$window.Current.NativeWindowHandle) }
function SetText($el, $text) { $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($text) }
function Click($el) { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Toggle($el) { $el.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() }
function NavItems($root) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  (Find $root 'Nav').FindAll($Scope::Children, $cond)
}
function Nav($root, $index) {
  (NavItems $root)[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 700
}
function Say($root, $text, $waitMs = 2500) {
  SetText (Find $root 'Input') $text
  Click (Find $root 'SendBtn')
  Start-Sleep -Milliseconds $waitMs
}
function Check($ok, $what) {
  if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" }
}
# Prints how long the run has taken so far; shows which part is slow when a run takes longer than usual.
$clock = [Diagnostics.Stopwatch]::StartNew()
function Mark($name) { "TIME  {0,6:n1} s  {1}" -f $script:clock.Elapsed.TotalSeconds, $name }
# Closes the app the way a person would and waits for it to finish by itself. Says so if it did not.
function CloseAtEnd($process) {
  if ($process.HasExited) { return }
  try { CloseApp (AppWindow $process 3000) } catch { "NOTE  asking the app to close failed: $($_.Exception.Message)" }
  if ($process.WaitForExit(20000)) { return }
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $process.Id)
  $open = @($AE::RootElement.FindAll($Scope::Children, $pidCond) | ForEach-Object { "$($_.Current.ClassName)/$($_.Current.ControlType.ProgrammaticName)/$($_.Current.Name)" })
  "NOTE  the app did not exit by itself within 20 s and was stopped; its top-level windows were: $($open -join ' ; ')"
  $process.Kill()
}
# A check that depends on real mouse drags: only meaningful on the visible desktop.
function MouseCheck($ok, $what) {
  if ($script:mouse) { Check $ok $what } else { "SKIP  $what (needs the real mouse: run with -Foreground)" }
}

$failed = 0
if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
$data = Join-Path $Out 'data'
$work = Join-Path $Out 'work'
New-Item -ItemType Directory -Force $data, $work | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
[IO.File]::WriteAllText((Join-Path $work 'hello.txt'), "HELLO-FILE-CONTENT`r`n", $utf8)
[IO.File]::WriteAllText((Join-Path $work '.env'), "ENV-SECRET", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'outside.txt'), "OUTSIDE-SECRET", $utf8)
# for an agent whose work dir is the whole test folder (it contains the app's data folder): two private keys and an ordinary file
New-Item -ItemType Directory -Force (Join-Path $Out 'keys') | Out-Null
[IO.File]::WriteAllText((Join-Path $Out 'keys\C1_id_ed25519'), "-----BEGIN OPENSSH PRIVATE KEY-----`nKEY-BY-NAME-SECRET`n-----END OPENSSH PRIVATE KEY-----`n", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'keys\notes.txt'), "-----BEGIN OPENSSH PRIVATE KEY-----`nKEY-BY-CONTENT-SECRET`n-----END OPENSSH PRIVATE KEY-----`n", $utf8)
[IO.File]::WriteAllText((Join-Path $Out 'open-root.txt'), "ROOT-OPEN-CONTENT`n", $utf8)
# ... and a note in another agent's private folder (they sit beside the data folder, not in it): out of reach too
New-Item -ItemType Directory -Force (Join-Path $Out 'agent-workspaces\g7') | Out-Null
[IO.File]::WriteAllText((Join-Path $Out 'agent-workspaces\g7\private-note.txt'), "PRIVATE-WS-SECRET`n", $utf8)
# The test server's password goes into the settings file the way the app stores it: encrypted for this Windows account.
Add-Type -AssemblyName System.Security
$srvPass = [Convert]::ToBase64String([Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes('server-pass-123'), $null, 'CurrentUser'))
$config = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'test-config.json'), $utf8).Replace('__WORKDIR__', $work.Replace('\', '\\')).Replace('__TOOLS__', $PSScriptRoot.Replace('\', '\\')).Replace('__SRVPASS__', $srvPass).Replace('__OUT__', $Out.Replace('\', '\\'))
[IO.File]::WriteAllText((Join-Path $data 'config.json'), $config, $utf8)
$log = Join-Path $Out 'requests.log'

# A stand-in for a Linux server reachable over SSH (tools\mock_sshd.py): its "/" is this folder.
$srvRoot = Join-Path $Out 'server-root'
New-Item -ItemType Directory -Force (Join-Path $srvRoot 'www'), (Join-Path $srvRoot 'etc'), (Join-Path $srvRoot 'var\log'), (Join-Path $srvRoot 'home\tester\.ssh') | Out-Null
[IO.File]::WriteAllText((Join-Path $srvRoot 'www\index.html'), "<h1>HELLO-FROM-SERVER</h1>`n", $utf8)
[IO.File]::WriteAllText((Join-Path $srvRoot 'etc\app.conf'), "port=8080`nmode=slow`n", $utf8)
# a JSON file with a missing comma at the end of line 3 (for the code viewer's syntax check)
$siteBroken = "{`n  `"name`": `"web`",`n  `"port`": 80`n  `"debug`": false`n}`n"
$siteFixed = "{`n  `"name`": `"web`",`n  `"port`": 80,`n  `"debug`": false`n}`n"
[IO.File]::WriteAllText((Join-Path $srvRoot 'etc\site.json'), $siteBroken, $utf8)
[IO.File]::WriteAllText((Join-Path $srvRoot 'var\log\app.log'), "log-alpha`nlog-bravo`nlog-charlie`nlog-delta`nlog-echo`n", $utf8)
[IO.File]::WriteAllText((Join-Path $srvRoot 'home\tester\.ssh\id_rsa'), "SERVER-PRIVATE-KEY`n", $utf8)
[IO.File]::WriteAllText((Join-Path $srvRoot 'shortcut.txt'), "placeholder`n", $utf8)
$picture = New-Object System.Drawing.Bitmap 40, 30
$picture.Save((Join-Path $srvRoot 'www\logo.png'), [System.Drawing.Imaging.ImageFormat]::Png); $picture.Dispose()
$sshLog = Join-Path $Out 'sshd.log'
$sshd = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_sshd.py`"", '18722', "`"$srvRoot`"", "`"$sshLog`"" -PassThru -WindowStyle Hidden

$server = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_server.py`"", '18765', "`"$log`"" -PassThru -WindowStyle Hidden
$proxyLog = Join-Path $Out 'proxy.log'      # a stand-in for a local proxy program, for the per-AI proxy setting
$proxyServer = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_proxy.py`"", '18769', "`"$proxyLog`"" -PassThru -WindowStyle Hidden
$gatewayLog = Join-Path $Out 'gateway.log'  # ... and for a provider's gateway that wants a user name and a password
$gatewayServer = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_proxy.py`"", '18770', "`"$gatewayLog`"", 'puser:ppass' -PassThru -WindowStyle Hidden
$env:WORKPANEL_DATA = $data
# the mock also stands in for Anthropic's download site (the app only honours this for local addresses)
$env:WORKPANEL_CLAUDE_RELEASES = 'http://127.0.0.1:18765/claude-code-releases'
$app = Start-Process $Exe -PassThru
try {
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $h = [IntPtr]$root.Current.NativeWindowHandle
  $scale = [Native]::GetDpiForWindow($h) / 96.0
  function Shot($name) { [Native]::Shot($h, (Join-Path $Out "$name.png")) }

  Mark 'app started'
  # ---- 1. overview: sticky notes + quick note -------------------------------------------
  SetText (Find $root 'TimeBox') 'not a time'
  SetText (Find $root 'ContentBox') 'rejected because the time is unreadable'
  Click (Find $root 'StickyAddBtn')
  SetText (Find $root 'TimeBox') '23:59'
  SetText (Find $root 'ContentBox') 'meeting'
  Click (Find $root 'StickyAddBtn')
  SetText (Find $root 'TimeBox') ''
  SetText (Find $root 'ContentBox') 'no time on this one'
  Click (Find $root 'StickyAddBtn')
  SetText (Find $root 'NoteBox') 'quick note text'

  # ---- 2a. an AI with no API key must be stopped with a clear message, before any request ----
  function PickAgent($index) {
    $combo = Find $root 'AgentBox'
    $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
    Start-Sleep -Milliseconds 400
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
    $combo.FindAll($Scope::Descendants, $cond)[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
    Start-Sleep -Milliseconds 400
  }
  Mark 'notes done'
  PickAgent 3
  Mark 'picked an agent'
  Say $root 'hello nokey' 1200
  PickAgent 0
  Mark 'first message done'

  # ---- 2. chat with the top agent: plain reply, then tool use and every permission gate ----
  Say $root 'hello'
  Mark 'one plain reply'
  Say $root 'CMD-READ'            # allowed: inside the work dir
  Say $root 'CMD-ESCAPE'          # denied: path leaves the work dir
  Say $root 'CMD-SECRET'          # denied: secret-looking file
  Say $root 'CMD-BADJSON'         # denied: malformed tool arguments are not executed
  Say $root 'CMD-VSCTX'           # refused: asks for a tool that no longer exists (the removed VS Code one)
  Say $root 'CMD-SHORTNAME'       # refused: .env asked for through its Windows short-name alias (ENV~1)

  Mark 'six tool requests'
  Say $root 'CMD-WRITE' 300       # needs approval
  $confirm = WaitFindAnywhere 'ApproveBtn'
  Mark 'confirm dialog found'
  $win = $confirm; $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  while ($win.Current.ControlType -ne $Type::Window) { $win = $walker.GetParent($win) }
  [Native]::Shot([IntPtr]$win.Current.NativeWindowHandle, (Join-Path $Out '2-confirm.png'))
  $noDiffBtn = $null -eq (TryFind $win 'DiffBtn')  # the old "compare in VS Code" button is gone
  $writtenBeforeApproval = Test-Path (Join-Path $work 'out.txt')
  Click $confirm
  Start-Sleep -Milliseconds 2000

  Say $root 'CMD-WRITE2' 300      # user says no
  Click (WaitFindAnywhere 'DenyBtn')
  Start-Sleep -Milliseconds 2000

  Say $root 'CMD-EDIT' 300        # edit an existing file: approve, original must be backed up
  Click (WaitFindAnywhere 'ApproveBtn')
  Start-Sleep -Milliseconds 2000

  Say $root 'CMD-RUN' 300         # run a command: always asks
  Click (WaitFindAnywhere 'ApproveBtn')
  Start-Sleep -Milliseconds 4000

  Mark 'file and command permissions done'
  # ---- 2b. MCP: external tool servers, both protocol generations, both transports ----------
  Say $root 'CMD-MCP1' 300        # local program, legacy protocol; this server asks before each call
  Click (WaitFindAnywhere 'ApproveBtn' 30000)
  Start-Sleep -Milliseconds 2500
  Say $root 'CMD-MCP2' 3000       # local program, modern protocol (no handshake)
  Say $root 'CMD-MCP3' 3000       # web address, modern protocol, parameter mirrored into a header
  Say $root 'CMD-MCP4' 3000       # web address, legacy protocol with a session id
  Say $root 'CMD-MCP5' 3000       # header value that is not plain ASCII
  Say $root 'CMD-TELL-WRITER:CMD-MCP1' 3500   # an agent that was not granted the server: refused

  Mark 'MCP done'
  # ---- 2c. external agent over ACP (a stand-in for `dsh --profile acp`) ---------------------
  PickAgent 4                                   # an agent driven by the external program; it may only look
  Say $root 'hello acp' 4500
  Say $root 'ACP-EDIT' 2500                     # it asks to edit: refused by its permission level, no dialog
  Say $root 'ACP-INFO' 2000
  PickAgent 0
  Say $root 'CMD-TELL-DSHSUB:ACP-EDIT' 300      # boss delegates to an external agent that may edit after asking
  Click (WaitFindAnywhere 'ApproveBtn' 20000)
  Start-Sleep -Milliseconds 3000
  Say $root 'CMD-TELL-DSHSUB:ACP-EXEC' 3500     # it asks to run a command: commands are off for it, refused
  Say $root 'CMD-TELL-DSHSUB:ACP-INFO' 3500
  $acpProcsWhileRunning = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*mock_acp.py*' }).Count

  Mark 'ACP done'
  # ---- 2d. Claude Code (a stand-in for the official `claude` program, signed in with an account) ----
  PickAgent 6                                   # an agent with no permissions at all: it may only talk
  Say $root 'hello claude' 3500
  Say $root 'CC-INFO' 3500                      # how the program was started for this agent
  Say $root 'CC-WRITE' 3500                     # it asks to write a file: refused by the agent's permissions, no dialog
  Say $root 'CC-NOLOGIN' 3500                   # the program reports nobody is signed in
  PickAgent 0
  Say $root 'CMD-TELL-CCSUB:CC-INFO' 5000       # boss delegates; that agent holds a session id the program has lost
  Say $root 'CMD-TELL-CCSUB:CC-WRITE' 300       # write inside the work dir: the user approves
  Click (WaitFindAnywhere 'ApproveBtn' 20000)
  Start-Sleep -Milliseconds 3500
  Say $root 'CMD-TELL-CCSUB:CC-ESCAPE' 4500     # write outside the work dir: refused by the app itself, no dialog
  Say $root 'CMD-TELL-CCSUB:CC-SECRET' 4500     # overwrite .env: refused, no dialog
  Say $root 'CMD-TELL-CCSUB:CC-EXEC' 4500       # run a command: commands are off for that agent, refused
  Say $root 'CMD-TELL-CCSUB:CC-MCP' 300         # use an MCP server that asks before each call: the user approves
  Click (WaitFindAnywhere 'ApproveBtn' 20000)
  Start-Sleep -Milliseconds 3500

  Mark 'Claude Code done'
  # ---- 3. hierarchy: delegate downwards; who may read whose session -----------------------
  Say $root 'CMD-TELL-WRITER:CMD-PEEKUP' 3500      # subordinate tries to read its boss: denied
  Say $root 'CMD-TELL-WRITER:CMD-PEEKPEER' 3500    # subordinate tries to read a peer: denied
  Say $root 'CMD-TELL-WRITER:CMD-READ' 3500        # subordinate has no file permission: denied
  Say $root 'CMD-TELL-WRITER:CMD-VSCTX' 3500       # subordinate asks for a tool that no longer exists: refused
  Say $root 'CMD-PEEKDOWN' 2500                    # boss reads its subordinate: allowed
  Shot '1-overview'

  # ---- 3b. "show thinking": a model's reasoning is kept with its answer only while the user asks for it ----
  Toggle (Find $root 'ThinkingToggle')             # on (the test settings start with it off)
  Say $root 'THINK-ALOUD openai'                   # reasoning in a field of its own
  Say $root 'THINK-TAGS openai'                    # reasoning written inline, as <think>...</think> in front of the answer
  PickAgent 1
  Say $root 'THINK-ALOUD claude' 3000              # the Claude protocol's thinking blocks
  PickAgent 6
  Say $root 'THINK-ALOUD cc' 3500                  # Claude Code: streamed piece by piece
  Say $root 'THINK-BLOCK cc' 3500                  # ... and as one block only
  PickAgent 4
  Say $root 'THINK-ALOUD acp' 3500                 # an external agent's thought chunks
  PickAgent 0
  Say $root 'CMD-PEEKDOWN' 2500                    # the boss reads its subordinate's session: the reasoning is not part of it
  Shot '19-thinking'
  Toggle (Find $root 'ThinkingToggle')             # off again
  Say $root 'THINK-ALOUD while-off'                # nothing is kept now

  # ---- 4. edit layout: drag a box, then resize it (real mouse) ----------------------------
  if ($mouse) {
    [Native]::Topmost($h, $true)
    [Native]::SetForegroundWindow($h) | Out-Null
  }
  Toggle (Find $root 'EditBtn')
  Start-Sleep -Milliseconds 500
  if ($mouse) {
    $r = (Find $root 'Box-Sticky').Current.BoundingRectangle
    $cell = ($r.Width + 10 * $scale) / 7
    [Native]::Drag($r.Left + 30, $r.Top + $r.Height * 0.25, $r.Left + 30 + 2 * $cell, $r.Top + $r.Height * 0.25)
    $r = (Find $root 'Box-Sticky').Current.BoundingRectangle
    [Native]::Drag($r.Right - 9, $r.Bottom - 9, $r.Right - 9 - $cell, $r.Bottom - 9)
  }
  Shot '3-edit-layout'
  Toggle (Find $root 'EditBtn')

  # ---- 5. AI team canvas: connect, refuse a cycle, move a box (real mouse) -----------------
  Nav $root 1
  $o = (Find $root 'OrgScroll').Current.BoundingRectangle
  function At($x, $y) { @(($o.Left + $x * $scale), ($o.Top + $y * $scale)) }
  $cycleOptionEnabled = $null
  if ($mouse) {
    $a = At 575 272; $b = At 255 241     # tester's dot -> writer's box: a menu asks who becomes whose boss
    [Native]::Drag($a[0], $a[1], $b[0], $b[1])
    Click (WaitFindAnywhere 'LinkFromAsBoss')       # "the tester is the writer's boss"
    Start-Sleep -Milliseconds 600
    $a = At 255 272; $b = At 415 81      # writer's dot -> top agent's box: "the writer is the top agent's boss" would be a loop
    [Native]::Drag($a[0], $a[1], $b[0], $b[1])
    $cycleOptionEnabled = (WaitFindAnywhere 'LinkFromAsBoss').Current.IsEnabled
    Click (WaitFindAnywhere 'LinkCancel')
    Start-Sleep -Milliseconds 400
    $a = At 350 65; $b = At 450 65       # move the top agent's box 100 to the right
    [Native]::Drag($a[0], $a[1], $b[0], $b[1])
    # hold the wheel button and drag up-left: the whole view moves (scrolls right and down), no box moves
    $panScroll = (Find $root 'OrgScroll').GetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern)
    $panScroll.SetScrollPercent(0, 0); Start-Sleep -Milliseconds 300
    $panBefore = @($panScroll.Current.HorizontalScrollPercent, $panScroll.Current.VerticalScrollPercent)
    $a = At 500 330; $b = At 200 130
    [Native]::MiddleDrag($a[0], $a[1], $b[0], $b[1])
    $panAfter = @($panScroll.Current.HorizontalScrollPercent, $panScroll.Current.VerticalScrollPercent)
    $panScroll.SetScrollPercent(0, 0); Start-Sleep -Milliseconds 300
  }
  Shot '4-team'
  if ($mouse) { [Native]::Topmost($h, $false) }

  # -- auto-arrange and undo (no mouse needed): the result never overlaps, parents sit above their subordinates,
  #    and one click on "undo" puts every box (and every boss) back --
  $cfgFile = Join-Path $data 'config.json'
  function Positions() {
    $c = [IO.File]::ReadAllText($cfgFile, $utf8) | ConvertFrom-Json
    $p = @{}; foreach ($ag in $c.Agents) { $p[$ag.Id] = [pscustomobject]@{ X = [double]$ag.X; Y = [double]$ag.Y; P = "$($ag.ParentId)" } }; $p
  }
  $posBefore = Positions
  Click (Find $root 'ArrangeBtn'); Start-Sleep -Milliseconds 1000
  $posArranged = Positions
  $undoShown = $null -ne (TryFind $root 'UndoBtn')
  $arrangeTip = (Find $root 'Tip').Current.Name
  Click (Find $root 'UndoBtn'); Start-Sleep -Milliseconds 1000
  $posUndone = Positions
  $undoGone = $null -eq (TryFind $root 'UndoBtn')
  # -- cut one box loose from its boss in the "boss" list, then undo: only that boss comes back, no box moves --
  $boxWithBoss = @($posUndone.Keys | Where-Object { $posUndone[$_].P } | Sort-Object)[0]
  $cutUndoText = ''
  if ($boxWithBoss) {
    Click (Find $root "Agent_$boxWithBoss"); Start-Sleep -Milliseconds 800
    $pb = Find $root 'ParentBox'
    $pb.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand(); Start-Sleep -Milliseconds 400
    $pbItems = $pb.FindAll($Scope::Descendants, (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)))
    $pbItems[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $pb.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse(); Start-Sleep -Milliseconds 1000
    $posCut = Positions
    $ub = TryFind $root 'UndoBtn'
    if ($ub) { $cutUndoText = $ub.Current.Name; Click $ub; Start-Sleep -Milliseconds 1000 }
    $posCutUndone = Positions
  }
  Mark 'hierarchy, layout and canvas done'
  # ---- 6. workflow, todo, settings, new-section dialog ------------------------------------
  Nav $root 2
  # -- in "edit layout" mode a full-size box says why nothing can be dragged, and how to get back --
  Toggle (Find $root 'EditBtn'); Start-Sleep -Milliseconds 600
  $fullBoxHint = (Find $root 'MoveHint').Current.Name
  Toggle (Find $root 'EditBtn'); Start-Sleep -Milliseconds 600
  Click (Find $root 'RunBtn')
  Start-Sleep -Milliseconds 4000
  Shot '5-workflow'

  Nav $root 3
  SetText (Find $root 'Input') 'hold a product launch'
  Click (Find $root 'AiBtn')
  Start-Sleep -Milliseconds 2000
  Shot '6-todo'

  Click (Find $root 'SettingsBtn')
  Start-Sleep -Milliseconds 600
  SetText (Find $root 'KeyBox') 'test-key-123'     # type an API key for the first AI
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 2000
  Shot '7-settings'

  # a proxy of its own for this AI: its requests go through the (stand-in) proxy; nonsense in the box is
  # refused before anything is sent; an empty box means "as before"
  function ResultText { (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
  $requestsBeforeProxy = @(Get-Content $log).Count
  SetText (Find $root 'ProxyBox') '127.0.0.1:18769'       # written the short way, as proxy programs show it
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 2500
  $proxyTest = ResultText
  $proxyNote = (Find $root 'ProxyNote').Current.Name
  $requestsViaProxy = @(Get-Content $log).Count - $requestsBeforeProxy
  SetText (Find $root 'ProxyBox') 'not a proxy at all'
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 1500
  $badProxyTest = ResultText
  $requestsWithBadProxy = @(Get-Content $log).Count - $requestsBeforeProxy - $requestsViaProxy
  SetText (Find $root 'ProxyBox') 'http://127.0.0.1:1'    # nothing listens there: the error must point at the proxy
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 6000
  $deadProxyTest = ResultText

  # the four ways proxy providers write "host, port, user, password": each must be understood exactly,
  # or the gateway (which insists on the account) turns the request away
  function ViaProxy($setting, $waitMs = 2500) {
    SetText (Find $root 'ProxyBox') $setting
    Click (Find $root 'TestBtn')
    Start-Sleep -Milliseconds $waitMs
    ResultText
  }
  $formatResults = @('127.0.0.1:18770:puser:ppass', 'puser:ppass:127.0.0.1:18770', 'puser:ppass@127.0.0.1:18770', '127.0.0.1:18770@puser:ppass') |
    ForEach-Object { ViaProxy $_ }
  $formatNote = (Find $root 'ProxyNote').Current.Name
  $gatewayAfterFormats = @(Get-Content $gatewayLog -ErrorAction SilentlyContinue | Where-Object { $_ -like 'POST *' }).Count
  $wrongAccount = ViaProxy '127.0.0.1:18770:puser:wrong'   # a wrong password must not get through
  $gatewayAfterWrong = @(Get-Content $gatewayLog -ErrorAction SilentlyContinue | Where-Object { $_ -like 'POST *' }).Count

  # a proxy API ("extraction link"): the app asks the link for a proxy when it needs one
  function ApiCalls { @(Get-Content "$log.proxyapi" -ErrorAction SilentlyContinue).Count }
  $apiText1 = ViaProxy 'http://127.0.0.1:18765/proxy-api?kind=text&count=1&split=\r\n' 3500
  $apiNote = (Find $root 'ProxyNote').Current.Name
  $apiCallsAfterFirst = ApiCalls
  $apiText2 = ViaProxy 'http://127.0.0.1:18765/proxy-api?kind=text&count=1&split=\r\n' 3500     # again: the proxy it already has is reused
  $apiCallsAfterSecond = ApiCalls
  $apiJson = ViaProxy 'http://127.0.0.1:18765/proxy-api?kind=json' 3500
  $apiDenied = ViaProxy 'http://127.0.0.1:18765/proxy-api?kind=denied' 3500                      # the provider refuses: its own words are shown
  $gatewayAfterApi = @(Get-Content $gatewayLog -ErrorAction SilentlyContinue | Where-Object { $_ -like 'POST *' }).Count
  SetText (Find $root 'ProxyBox') ''                      # later steps talk to this AI directly again

  # select the external-agent entry and test its connection (handshake only)
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[4].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 3000
  $agentTest = (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  Shot '10-agent-settings'

  # select the Claude Code entry: "test" only checks the program and the sign-in state, it sends nothing
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[5].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 3500
  $claudeTest = (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  Shot '13-claude-settings'
  function ModelNames { @((Find $root 'ModelList').FindAll($Scope::Descendants, $cond) | ForEach-Object { $_.Current.Name }) }
  function PickModel($name) {
    ((Find $root 'ModelList').FindAll($Scope::Descendants, $cond) | Where-Object { $_.Current.Name -eq $name } | Select-Object -First 1).GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    Start-Sleep -Milliseconds 300
    (Find $root 'ModelBox').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  }
  Click (Find $root 'FetchModelsBtn')      # signed in with an account there is no list to fetch: the built-in aliases are offered
  Start-Sleep -Milliseconds 800
  $aliasNames = ModelNames

  # a "plan" entry: the same official program pointed at another provider's subscription endpoint.
  # There is no sign-in state to look at, so its test really asks one question through the program.
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[6].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  SetText (Find $root 'KeyBox') 'plan-key-123'
  SetText (Find $root 'ClaudeEnvBox') "ANTHROPIC_DEFAULT_HAIKU_MODEL=mock-small`nWP_TEST_EXTRA=kept"
  SetText (Find $root 'ProxyBox') 'http://127.0.0.1:18765/proxy-api?kind=text'   # a proxy API: fetched before the program is started
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 4500
  $planTestApi = (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  SetText (Find $root 'ProxyBox') '127.0.0.1:18769:user:secret-proxy-pw'          # a fixed proxy: handed over in the standard form
  Click (Find $root 'TestBtn')
  Start-Sleep -Milliseconds 4500
  $planTest = (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  Click (Find $root 'FetchModelsBtn')      # this endpoint has no model list: the form says so
  Start-Sleep -Milliseconds 1500
  $planModels = (Find $root 'ModelStatus').Current.Name
  Shot '15-plan'

  # "get the latest models": ask the service what it offers and pick from the list
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[0].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'FetchModelsBtn')
  Start-Sleep -Milliseconds 1500
  $modelStatus = (Find $root 'ModelStatus').Current.Name
  $modelNames = ModelNames
  Shot '16-models'
  $pickedModel = PickModel 'mock-newest'   # clicking a model fills the model box ...
  $restoredModel = PickModel 'mock-gpt'    # ... (put the original back: later steps talk to this AI)
  Toggle (Find $root 'ModelShowAllBox')    # models that are not for chat are hidden until asked for
  Start-Sleep -Milliseconds 400
  $modelNamesAll = ModelNames
  (Find $root 'AiList').FindAll($Scope::Children, $cond)[1].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 500
  Click (Find $root 'FetchModelsBtn')      # a Claude-style service answers in pages
  Start-Sleep -Milliseconds 1500
  $claudeModelNames = ModelNames

  # bind a new AI from a preset of a provider that has a mainland-China and an international edition
  Click (Find $root 'AddAiBtn')
  Start-Sleep -Milliseconds 700
  $presetBox = Find $root 'PresetBox'
  $presetBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 500
  $presetNames = @($presetBox.FindAll($Scope::Descendants, $cond) | ForEach-Object { $_.Current.Name })
  ($presetBox.FindAll($Scope::Descendants, $cond) | Where-Object { $_.Current.Name -like '*api.z.ai*' } | Select-Object -First 1).GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  $presetBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
  Start-Sleep -Milliseconds 600
  $regionNote = (Find $root 'RegionNote').Current.Name
  Shot '14-preset-editions'
  # typing a subscription-only address into an ordinary entry (the app itself would call it) is flagged
  SetText (Find $root 'BaseUrlBox') 'https://open.bigmodel.cn/api/coding/paas/v4'
  Start-Sleep -Milliseconds 300
  $planWarning = (Find $root 'RegionNote').Current.Name
  SetText (Find $root 'BaseUrlBox') 'https://api.z.ai/api/paas/v4'

  # bind another AI from a subscription-plan preset: it becomes a Claude Code entry pointed at that plan
  Click (Find $root 'AddAiBtn')
  Start-Sleep -Milliseconds 700
  $presetBox = Find $root 'PresetBox'
  $presetBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 500
  ($presetBox.FindAll($Scope::Descendants, $cond) | Where-Object { $_.Current.Name -like '*api.kimi.com/coding*' } | Select-Object -First 1).GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  $presetBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
  Start-Sleep -Milliseconds 600
  $planPresetNote = (Find $root 'RegionNote').Current.Name
  Shot '17-plan-preset'

  # keep a copy of the official Claude Code program in the app's own folder (this entry looks for the
  # program by itself); the mock stands in for Anthropic's download site
  function WaitIdle($seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    Start-Sleep -Milliseconds 1500
    while (-not (Find $root 'TestBtn').Current.IsEnabled -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
    Start-Sleep -Milliseconds 500
  }
  function TextOfResult { (Find $root 'TestResult').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
  # Answers OK in a Windows message box of the app (window class #32770). On the separate desktop its
  # buttons are not exposed as buttons to UI Automation, so the box is told directly, the way pressing
  # its OK button would tell it.
  function ClickMessageBoxOk($timeoutMs = 15000) {
    $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
    $boxCond = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32770')
    $deadline = (Get-Date).AddMilliseconds($timeoutMs)
    while ((Get-Date) -lt $deadline) {
      foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
        $box = if ($w.Current.ClassName -eq '#32770') { $w } else { $w.FindFirst($Scope::Descendants, $boxCond) }
        if ($null -ne $box) { [Native]::Command([IntPtr]$box.Current.NativeWindowHandle, 1); Start-Sleep -Milliseconds 300; return }
      }
      Start-Sleep -Milliseconds 200
    }
    throw 'the confirmation box did not appear'
  }
  $ownExe = Join-Path $data 'claude-code\claude.exe'
  $ownNoteBefore = (Find $root 'ClaudeWhereNote').Current.Name
  $ownBtnBefore = (Find $root 'OwnClaudeBtn').Current.Name
  Click (Find $root 'OwnClaudeBtn')
  ClickMessageBoxOk                        # the confirmation box: OK
  WaitIdle 90
  $ownResult = TextOfResult
  $ownNoteAfter = (Find $root 'ClaudeWhereNote').Current.Name
  $ownBtnAfter = (Find $root 'OwnClaudeBtn').Current.Name
  $ownHash = if (Test-Path $ownExe) { (Get-FileHash $ownExe -Algorithm SHA256).Hash } else { 'missing' }
  Shot '18-own-claude'
  # "check for updates": the site now announces a newer version whose file does not match its checksum
  [IO.File]::WriteAllText("$log.badrelease", 'x')
  Click (Find $root 'OwnClaudeBtn')
  ClickMessageBoxOk
  WaitIdle 90
  $badResult = TextOfResult
  $ownHashAfterBad = if (Test-Path $ownExe) { (Get-FileHash $ownExe -Algorithm SHA256).Hash } else { 'missing' }
  $partLeft = Test-Path "$ownExe.part"
  Remove-Item "$log.badrelease"

  Toggle (Find $root 'McpTabBtn')          # the MCP page: reconnect the first server from the UI
  Start-Sleep -Milliseconds 600
  Click (Find $root 'ConnectBtn')
  Start-Sleep -Milliseconds 4000
  Shot '9-mcp'
  $mcpProcsWhileRunning = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*mock_mcp.py*' }).Count

  Click (Find $root 'ImportBtn')           # import two servers from a pasted mcpServers block
  SetText (WaitFindAnywhere 'InputBox') '{"mcpServers":{"imported-one":{"command":"node","args":["a.js","--flag"],"env":{"TOKEN":"secret-token-xyz"}},"imported-web":{"url":"https://example.invalid/mcp","headers":{"Authorization":"Bearer web-token-abc"}}}}'
  Click (WaitFindAnywhere 'InputOkBtn')
  Start-Sleep -Milliseconds 800

  Nav $root 0                              # back from the settings to the chat page

  # ---- 6c. servers (SSH): the user confirms a server's identity; agents use it only as far as they were allowed ----
  Mark 'servers'
  function TreeItems($parent) {
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::TreeItem)
    $parent.FindAll($Scope::Children, $cond)
  }
  function TreeItem($parent, $name) { TreeItems $parent | Where-Object { $_.Current.Name -eq $name } | Select-Object -First 1 }
  function TreeNames($parent) { (@(TreeItems $parent) | ForEach-Object { $_.Current.Name }) -join '|' }
  function OpenFolder($item) { $item.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand(); Start-Sleep -Milliseconds 1500 }
  function PickItem($item) { $item.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select(); Start-Sleep -Milliseconds 1500 }
  function NameOf($id) { $el = TryFind $root $id; if ($null -eq $el) { '' } else { $el.Current.Name } }
  function ValueOf($id) { (Find $root $id).GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
  function PickOption($combo, $index) {
    $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
    Start-Sleep -Milliseconds 400
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
    $combo.FindAll($Scope::Descendants, $cond)[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
    $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse()
    Start-Sleep -Milliseconds 400
  }
  # -- the panel itself: an agent may look at and change notes, to-dos, layout and the server list only if the user allowed it --
  function Allow($marker) { Say $root $marker 300; Click (WaitFindAnywhere 'ApproveBtn'); Start-Sleep -Milliseconds 2000 }
  PickAgent 2
  Say $root 'PNL-OVERVIEW' 2500            # refused: this agent was not allowed to touch the panel
  Nav $root 1                              # the AI team: switch "may change the panel" on for it
  Click (Find $root 'Agent_g3'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'PanelBox'); Start-Sleep -Milliseconds 500
  $pnlNote = NameOf 'PanelSummary'
  Nav $root 0
  PickAgent 2
  Say $root 'PNL-OVERVIEW' 2500            # now it may look
  Say $root 'PNL-AMBIG' 2500               # refused: two boxes carry that title, it has to say which
  Allow 'PNL-SECTION'                      # every change is shown to the user first
  Allow 'PNL-ADDNOTE'
  Allow 'PNL-NOTE'
  Say $root 'PNL-NOTEDENY' 300             # the user says no
  $pnlDeny = WaitFindAnywhere 'DenyBtn'
  $win = $pnlDeny; $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  while ($win.Current.ControlType -ne $Type::Window) { $win = $walker.GetParent($win) }
  $pnlAllOffered = $null -ne (TryFind $win 'AllBtn')     # no "allow everything this round" for the panel
  Click $pnlDeny
  Start-Sleep -Milliseconds 2000
  Allow 'PNL-ADDTODO'
  Allow 'PNL-TODO'
  Allow 'PNL-TODODONE'
  Allow 'PNL-ADDSTICKY'
  Allow 'PNL-STICKY'
  Allow 'PNL-MOVE'
  Allow 'PNL-FLOW'
  Allow 'PNL-REMOVE'
  Say $root 'PNL-SCHEDBOSS' 2500           # refused without asking: a scheduled task for its own boss
  Allow 'PNL-SCHED'                        # a scheduled task for itself, every Monday, Wednesday and Friday
  Say $root 'PNL-SRVSECRET' 2500           # refused without asking: a server's password is not the agent's to change
  Allow 'PNL-SRVADD'
  Allow 'PNL-SERVER'
  PickAgent 10                             # a Claude Code agent with the same switch on: the panel tools reach it through the app's own channel
  Say $root 'CC-PNLREAD' 7000
  Nav $root ((NavItems $root).Count - 1)   # the section the agent made is in the side bar, and its note box shows what was written
  $pnlNoteShown = ValueOf 'NoteBox'
  Nav $root 0
  Mark 'panel done'

  PickAgent 2                              # the tester: no server has been given to it yet
  Say $root 'SRV-STATUS' 2500              # 1. refused: not given any server
  Nav $root 1                              # the AI team: give it the first server, up to running commands
  Click (Find $root 'Agent_g3'); Start-Sleep -Milliseconds 800
  PickOption (Find $root 'SrvGrant0') 3
  $srvGrantNote = NameOf 'ServerGrantSummary'
  Nav $root 0
  PickAgent 2
  Say $root 'SRV-STATUS' 2500              # 2. refused: nobody has confirmed that server's identity yet
  PickAgent 0
  Nav $root 4                              # the "server" section the app added by itself
  $srvIdle = "$(NameOf 'SrvConnectBtn')|$(NameOf 'CpuText')"
  $srvLoginsBeforeConnect = @(Get-Content $sshLog -ErrorAction SilentlyContinue | Where-Object { $_ -like '*"login"*' }).Count
  Click (Find $root 'SrvConnectBtn')
  ClickMessageBoxOk                        # the user is shown the server's fingerprint and confirms it
  Start-Sleep -Seconds 4
  $srvGauges = "$(NameOf 'CpuText') $(NameOf 'LoadText') $(NameOf 'MemText') $(NameOf 'DiskText')"
  $srvStatus = NameOf 'SrvStatus'
  $tree = Find $root 'SrvTree'
  $srvRootNames = TreeNames $tree
  $www = TreeItem $tree 'www'
  OpenFolder $www                          # folders are read only when opened
  $srvWwwNames = TreeNames $www
  PickItem (TreeItem $www 'index.html')    # a text file shows in the viewer
  $srvFileText = ValueOf 'ViewText'
  $codeHtmlStatus = (Find $root 'ViewText').Current.ItemStatus      # ... coloured as HTML (worked out from the name)
  PickItem (TreeItem $www 'logo.png')      # ... and so does a picture
  $srvImageInfo = NameOf 'ViewInfo'
  $srvImageShown = $null -ne (TryFind $root 'ViewImage')
  Shot '13-server'


  # -- the file tree's menu (what a right click shows; opened here through the "..." button, which shows the same menu) --
  function Menu($id) { Click (Find $root 'SrvActionsBtn'); Click (WaitFindAnywhere $id); Start-Sleep -Milliseconds 1800 }
  function Answer($text) { SetText (WaitFindAnywhere 'InputBox') $text; Click (WaitFindAnywhere 'InputOkBtn'); Start-Sleep -Milliseconds 1800 }
  # A message box that has only an OK button: that button answers to id 2 (the same as closing the box), not 1.
  function CloseMessageBox($timeoutMs = 15000) {
    $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
    $boxCond = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32770')
    $deadline = (Get-Date).AddMilliseconds($timeoutMs)
    while ((Get-Date) -lt $deadline) {
      foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
        $box = if ($w.Current.ClassName -eq '#32770') { $w } else { $w.FindFirst($Scope::Descendants, $boxCond) }
        if ($null -ne $box) { [Native]::Command([IntPtr]$box.Current.NativeWindowHandle, 2); Start-Sleep -Milliseconds 300; return }
      }
      Start-Sleep -Milliseconds 200
    }
    throw 'the message box did not appear'
  }
  PickItem (TreeItem $tree 'var')
  Menu 'SrvMenuNewFolder'; Answer 'ops'                  # a new folder: /var/ops
  PickItem (TreeItem $www 'index.html')
  Menu 'SrvMenuCopy'
  $var = TreeItem $tree 'var'
  OpenFolder $var
  PickItem (TreeItem $var 'ops')
  Menu 'SrvMenuPaste'                                    # copied by the server itself into /var/ops
  Menu 'SrvMenuPaste'                                    # pasted again: gets another name instead of overwriting the first copy
  $ops = TreeItem (TreeItem $tree 'var') 'ops'
  OpenFolder $ops
  $menuOpsNames = TreeNames $ops
  PickItem (TreeItem $ops 'index.html')
  Menu 'SrvMenuRename'; Answer 'home.html'               # rename: the viewer follows the open file to its new name
  $menuViewAfterRename = NameOf 'ViewPath'
  $ops = TreeItem (TreeItem $tree 'var') 'ops'
  PickItem (TreeItem $ops 'home.html')
  Menu 'SrvMenuCut'
  PickItem (TreeItem $tree 'var')
  Menu 'SrvMenuPaste'                                    # cut + paste: moved to /var
  $menuViewAfterMove = NameOf 'ViewPath'
  $menuMovedOnDisk = (Test-Path (Join-Path $srvRoot 'var\home.html')) -and -not (Test-Path (Join-Path $srvRoot 'var\ops\home.html'))
  PickItem (TreeItem (TreeItem $tree 'var') 'home.html')
  Click (Find $root 'SrvActionsBtn'); Click (WaitFindAnywhere 'SrvMenuDelete')
  ClickMessageBoxOk                                      # delete asks first; the file is copied to this computer, then removed
  Start-Sleep -Milliseconds 2500
  PickItem (TreeItem (TreeItem $tree 'var') 'ops')
  Click (Find $root 'SrvActionsBtn'); Click (WaitFindAnywhere 'SrvMenuDelete')
  CloseMessageBox                                        # a folder that still has something in it is not deleted, only explained
  Start-Sleep -Milliseconds 1500
  PickItem (TreeItem $www 'logo.png')                    # back to the picture, for the steps below
  Mark 'file menu done'

  # -- the code viewer: colours by language, checks the syntax while looking and typing, asks before saving a broken file --
  function StatusOf($id) { (Find $root $id).Current.ItemStatus }
  function ItemNames($list) {
    $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
    @($list.FindAll($Scope::Descendants, $cond) | ForEach-Object { $_.Current.Name })
  }
  $wPlain = -join ([char[]](0x7EAF, 0x6587, 0x5B57))                   # "plain text"
  $etc0 = TreeItem $tree 'etc'
  OpenFolder $etc0
  PickItem (TreeItem $etc0 'site.json')                                  # missing comma on line 3
  Start-Sleep -Milliseconds 1500
  $codeJsonStatus = StatusOf 'ViewText'
  $codeJsonNote = NameOf 'CodeCheckNote'
  $codeJsonIssues = @(ItemNames (Find $root 'CodeIssues'))
  Click (Find $root 'ViewEditBtn'); Start-Sleep -Milliseconds 600
  SetText (Find $root 'ViewText') $siteFixed; Start-Sleep -Milliseconds 1800     # fixed while editing: the mark goes away by itself
  $codeFixedNote = NameOf 'CodeCheckNote'
  $codeFixedIssuesGone = $null -eq (TryFind $root 'CodeIssues')
  $siteBroken2 = $siteBroken -replace 'false', 'true'                    # still broken, but not what is on the server
  SetText (Find $root 'ViewText') $siteBroken2; Start-Sleep -Milliseconds 300
  Click (Find $root 'ViewSaveBtn')
  CloseMessageBox                                                        # "it has a syntax error - save anyway?": Cancel
  Start-Sleep -Milliseconds 1000
  $codeStillEditing = $null -ne (TryFind $root 'ViewSaveBtn')
  $codeNotSaved = [IO.File]::ReadAllText((Join-Path $srvRoot 'etc\site.json')) -eq $siteBroken
  SetText (Find $root 'ViewText') $siteFixed; Start-Sleep -Milliseconds 300
  Click (Find $root 'ViewSaveBtn'); Start-Sleep -Milliseconds 3500       # nothing wrong now: saved without a question
  $codeSaved = [IO.File]::ReadAllText((Join-Path $srvRoot 'etc\site.json')) -eq $siteFixed
  $codeSavedNote = NameOf 'CodeCheckNote'
  PickOption (Find $root 'ViewLangBox') 0                                # the user picks "plain text" by hand
  Start-Sleep -Milliseconds 600
  $codePlainStatus = StatusOf 'ViewText'
  $codePlainNote = NameOf 'CodeCheckNote'
  Click (Find $root 'ViewReloadBtn'); Start-Sleep -Milliseconds 1500    # read it again: the hand-picked language stays
  $codePlainKept = StatusOf 'ViewText'
  # colours: pick the dark set, change one colour, the font size and line wrapping; the preview follows at once, OK applies it
  Click (Find $root 'ViewColorsBtn')
  PickOption (WaitFindAnywhere 'CodePresetBox') 1
  SetText (WaitFindAnywhere 'CodeColor_Keyword') '#ff0000'
  (WaitFindAnywhere 'CodeFontSize').GetCurrentPattern([System.Windows.Automation.RangeValuePattern]::Pattern).SetValue(16)
  Toggle (WaitFindAnywhere 'CodeWordWrap')
  Start-Sleep -Milliseconds 500
  $codePreviewStatus = (WaitFindAnywhere 'CodePreview').Current.ItemStatus
  $codeViewerBeforeOk = StatusOf 'ViewText'
  Click (WaitFindAnywhere 'CodeOkBtn'); Start-Sleep -Milliseconds 1000
  $codeThemedStatus = StatusOf 'ViewText'
  Click (Find $root 'ViewColorsBtn')                                     # Cancel leaves everything as it was
  PickOption (WaitFindAnywhere 'CodePresetBox') 2
  Click (WaitFindAnywhere 'CodeCancelBtn'); Start-Sleep -Milliseconds 800
  $codeAfterCancel = StatusOf 'ViewText'
  PickItem (TreeItem $www 'logo.png')                                    # back to the picture, for the steps below
  Mark 'code viewer done'

  PickAgent 2                              # this section's own chat box, next to the files
  Say $root 'SRV-LIST' 2500                # 3. the agent is told which file the user has open
  Say $root 'SRV-STATUS' 3000              # 4. CPU, load, memory, disk
  Say $root 'SRV-LS' 3000                  # 5.
  Say $root 'SRV-READ' 3000                # 6.
  Say $root 'SRV-TAIL' 3000                # 7. only the end of a log
  Say $root 'SRV-AUDIT' 8000               # 7b. the fixed, read-only security check: no question to the user
  Say $root 'SRV-SECRET' 3000              # 8. refused: a private key
  Say $root 'SRV-LINK' 3500                # 9. refused: a harmless name that is a link to that key
  Say $root 'SRV-OTHER' 2500               # 10. refused: a server this agent was not given
  Say $root 'SRV-WRITE2' 300               # 11. the user says no
  $srvDeny = WaitFindAnywhere 'DenyBtn'
  $win = $srvDeny; $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  while ($win.Current.ControlType -ne $Type::Window) { $win = $walker.GetParent($win) }
  $srvAllOffered = $null -ne (TryFind $win 'AllBtn')     # no "allow everything this round" for servers
  Click $srvDeny
  Start-Sleep -Milliseconds 2000
  Say $root 'SRV-WRITE' 300                # 12. the user allows a new file
  Click (WaitFindAnywhere 'ApproveBtn')
  Start-Sleep -Milliseconds 3000
  $etc = TreeItem $tree 'etc'
  OpenFolder $etc
  PickItem (TreeItem $etc 'app.conf')      # the user has this file open while the agent changes it
  Say $root 'SRV-EDIT' 300                 # 13. the user allows an edit: the original is backed up first
  Click (WaitFindAnywhere 'ApproveBtn')
  Start-Sleep -Milliseconds 3500
  $srvViewAfterEdit = ValueOf 'ViewText'   # ... and the viewer shows the new content by itself
  Say $root 'SRV-RUN' 300                  # 14. the user allows a command
  Click (WaitFindAnywhere 'ApproveBtn')
  Start-Sleep -Milliseconds 4000
  PickAgent 9                              # a Claude Code agent that may only look: the app's tools reach it through the app's own channel
  Say $root 'CC-SRVREAD' 7000
  Say $root 'CC-SRVWRITE' 6000             # refused: look-only
  Say $root 'CC-SRVBYPASS' 6000            # a client that skips asking: the tool itself still refuses
  Say $root 'CC-SRVAUDIT' 9000             # the security check works for a look-only agent too, without asking
  $relayLeft = @(Get-CimInstance Win32_Process -Filter "Name='Workpanel.exe'" | Where-Object { $_.CommandLine -like '*--tool-relay*' -and $_.ExecutablePath -eq (Resolve-Path $Exe).Path }).Count
  Click (Find $root 'SrvManageBtn')        # "manage servers" opens the settings page on its servers tab
  Start-Sleep -Milliseconds 1200
  Click (Find $root 'SrvTestBtn')          # "test" there works without asking again: the identity is already confirmed
  Start-Sleep -Seconds 4
  $srvTestResult = ValueOf 'SrvResult'
  Nav $root 0
  PickAgent 0
  Mark 'servers done'

  # ---- 6d. scheduled tasks: the section the app added by itself; a task made by hand and run at once ----
  Nav $root 5
  $schedCatchUp = ((TryFind $root 'SchedList') -ne $null)
  Click (Find $root 'SchedNewBtn'); Start-Sleep -Milliseconds 600
  SetText (Find $root 'SchedNameBox') 'UI-TASK'
  PickOption (Find $root 'SchedAgentBox') 11          # sched-bot
  SetText (Find $root 'SchedPromptBox') ''
  Click (Find $root 'SchedSaveBtn'); Start-Sleep -Milliseconds 500
  $schedProblem = NameOf 'SchedProblem'               # nothing to do yet: refused, with a reason
  SetText (Find $root 'SchedPromptBox') 'SCHED-NOW'
  PickOption (Find $root 'SchedRepeatBox') 3          # every ...
  SetText (Find $root 'SchedEveryBox') '5'
  PickOption (Find $root 'SchedUnitBox') 1            # ... 5 hours
  Click (Find $root 'SchedSaveBtn'); Start-Sleep -Milliseconds 800
  $schedInfoSaved = NameOf 'SchedInfo'
  Click (Find $root 'SchedRunBtn'); Start-Sleep -Milliseconds 4000
  $schedInfoRun = NameOf 'SchedInfo'
  # the same agent's work dir is the whole test folder, which holds the app's own data folder
  PickAgent 11
  Say $root 'ROOT-DATA' 2500
  Say $root 'ROOT-KEYNAME' 2500
  Say $root 'ROOT-KEYBODY' 2500
  Say $root 'ROOT-OPEN' 2500
  Say $root 'ROOT-PRIVATE' 2500
  Click (Find $root 'SettingsBtn'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'ProgramTabBtn'); Start-Sleep -Milliseconds 800
  $programSource = NameOf 'SourceStatus'
  $programBuildEnabled = (Find $root 'BuildBtn').Current.IsEnabled
  Nav $root 0
  PickAgent 0
  Mark 'schedules done'

  # ---- 6e. the team, for an agent driven by Claude Code: a subordinate of its own, a task handed down, sessions ----
  PickAgent 12                             # cc-boss: may ask for subordinates
  Say $root 'CC-MAKESUB' 300
  Click (WaitFindAnywhere 'ApproveBtn' 20000)       # the user agrees to the new subordinate
  Start-Sleep -Milliseconds 4000
  Say $root 'CC-DELEGATE' 9000             # hands the new subordinate a task through the app's own channel
  Say $root 'CC-READSUB' 6000              # reads its subordinate's session
  Say $root 'CC-READUP' 6000               # refused: the top agent is not below it
  PickAgent 9                              # cc-ops was not allowed to ask for subordinates
  Say $root 'CC-MAKESUB' 6000
  # -- an AI asks for something, then gives up before the user answers: the confirm box closes by itself, nothing happens --
  function DialogOpen() { try { [void](WaitFindAnywhere 'ApproveBtn' 2000); $true } catch { $false } }
  PickAgent 12
  Say $root 'CC-ABANDON' 9000              # it just goes away (closes the channel)
  $dialogAfterAbandon = DialogOpen
  Say $root 'CC-CANCELCALL' 9000           # it says "never mind" (MCP notifications/cancelled)
  $dialogAfterCancel = DialogOpen
  PickAgent 0
  Mark 'team done'

  # ---- 6f. "fully open": for one agent the user switches the questions off - on this computer, and on one server ----
  $fullWord = [string][char]0x5B8C + [char]0x5168 + [char]0x653E + [char]0x5F00      # the words "fully open" as the app shows them
  function IsOn($id) { (Find $root $id).GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On }
  function SelectedName($id) {
    try {
      $sel = (Find $root $id).GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection()
      if ($sel.Count -gt 0) { $sel[0].Current.Name } else { '' }
    } catch { '?' }
  }
  function NodeHint($agentId) { (Find $root "Agent_$agentId").Current.HelpText }
  # Was the user asked? A question that should not have come is answered "no", so the run can go on.
  function Asked($ms = 5000) { try { Click (WaitFindAnywhere 'DenyBtn' $ms); Start-Sleep -Milliseconds 1500; $true } catch { $false } }
  Nav $root 1
  Click (Find $root 'Agent_g1'); Start-Sleep -Milliseconds 800
  $fullCodeBefore = SelectedName 'CodeBox'
  Toggle (Find $root 'FullLocalBox')       # the user is told what it means first ...
  CloseMessageBox                          # ... and says no: nothing changes
  Start-Sleep -Milliseconds 1000
  $fullAfterNo = "$(IsOn 'FullLocalBox')|$((Find $root 'CodeBox').Current.IsEnabled)|$(NodeHint 'g1')"
  Toggle (Find $root 'FullLocalBox')
  ClickMessageBoxOk                        # ... then yes
  Start-Sleep -Milliseconds 1500
  $fullOn = "$(IsOn 'FullLocalBox')|$((Find $root 'CodeBox').Current.IsEnabled)|$(IsOn 'CmdBox')|$((Find $root 'CmdBox').Current.IsEnabled)"
  $fullCodeShown = SelectedName 'CodeBox'
  $fullNote = NameOf 'CodeSummary'
  $fullHint = NodeHint 'g1'
  Nav $root 0
  PickAgent 0
  Say $root 'CMD-FULLRUN' 300              # a command runs at once: nobody is asked
  $fullRunAsked = Asked
  Start-Sleep -Milliseconds 2500
  Say $root 'CMD-FULLWRITE' 300            # so does writing a new file
  $fullWriteAsked = Asked
  Start-Sleep -Milliseconds 1500
  Nav $root 1
  Click (Find $root 'Agent_g1'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'FullLocalBox')       # switched off again (no question for that) ...
  Start-Sleep -Milliseconds 1200
  $fullOff = "$(IsOn 'FullLocalBox')|$((Find $root 'CodeBox').Current.IsEnabled)|$(IsOn 'CmdBox')|$(NodeHint 'g1')"
  $fullCodeAfter = SelectedName 'CodeBox'
  Nav $root 0
  PickAgent 0
  Say $root 'CMD-FULLRUN' 300              # ... and a command is asked about again
  $fullAskedAgain = $true
  try { Click (WaitFindAnywhere 'ApproveBtn' 8000) } catch { $fullAskedAgain = $false }
  Start-Sleep -Milliseconds 3000

  Nav $root 1                              # the tester's server, fully open: told first, says no, then yes
  Click (Find $root 'Agent_g3'); Start-Sleep -Milliseconds 800
  # first: "fully open this computer" does not cover servers. Once it is on, the server that still asks is named
  # under it, and that server's own question says why it still asks and where to change it
  $localNoteWhenOff = NameOf 'FullLocalServerNote'
  Toggle (Find $root 'FullLocalBox'); ClickMessageBoxOk; Start-Sleep -Milliseconds 1500
  $localNoteWhenOn = NameOf 'FullLocalServerNote'
  Nav $root 0
  PickAgent 2
  Say $root 'SRV-RUN' 300
  $localOnlyHint = ''
  try { $localOnlyHint = (WaitFindAnywhere 'ConfirmHint' 8000).Current.Name } catch { }
  $localOnlyAsked = Asked                  # (answered "no")
  Start-Sleep -Milliseconds 1500
  Nav $root 1
  Click (Find $root 'Agent_g3'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'FullLocalBox'); Start-Sleep -Milliseconds 1200     # off again (no question for that)
  $localNoteOffAgain = NameOf 'FullLocalServerNote'
  PickOption (Find $root 'SrvGrant0') 4
  CloseMessageBox
  Start-Sleep -Milliseconds 1000
  $srvFullAfterNo = "$(SelectedName 'SrvGrant0')|$(NodeHint 'g3')"
  PickOption (Find $root 'SrvGrant0') 4
  ClickMessageBoxOk
  Start-Sleep -Milliseconds 1500
  $srvFullShown = SelectedName 'SrvGrant0'
  $srvFullNote = NameOf 'ServerGrantSummary'
  $srvFullHint = NodeHint 'g3'
  Click (Find $root 'Agent_g5'); Start-Sleep -Milliseconds 800      # an external agent with no work dir: where it works
  $dshNote = NameOf 'CodeSummary'
  # an external agent and a Claude Code agent that may not run commands, fully opened on this computer
  Click (Find $root 'Agent_g6'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'FullLocalBox'); ClickMessageBoxOk; Start-Sleep -Milliseconds 1500
  Click (Find $root 'Agent_g8'); Start-Sleep -Milliseconds 800
  Toggle (Find $root 'FullLocalBox'); ClickMessageBoxOk; Start-Sleep -Milliseconds 1500
  Nav $root 0
  PickAgent 2
  Say $root 'SRV-FULLRUN' 300              # a command on that server: runs at once
  $srvFullRunAsked = Asked
  Start-Sleep -Milliseconds 3000
  Say $root 'SRV-FULLWRITE' 300            # a new file on that server: written at once
  $srvFullWriteAsked = Asked
  Start-Sleep -Milliseconds 2500
  PickAgent 5
  Say $root 'ACP-EXEC' 300                 # the external agent asks to run a command: allowed without a question
  $acpFullAsked = Asked
  Start-Sleep -Milliseconds 2000
  PickAgent 7
  Say $root 'CC-EXEC' 300                  # so is the Claude Code agent
  $ccFullAsked = Asked
  Start-Sleep -Milliseconds 3000
  PickAgent 0
  Mark 'fully open done'

  # ---- 6g. talking to an agent while it works: "interject" (it keeps going) and "interrupt and send" ----
  $lblSend = [string][char]0x53D1 + [char]0x9001
  $lblStop = [string][char]0x505C + [char]0x6B62
  $lblCut = [string][char]0x6253 + [char]0x65AD + [char]0x5E76 + [char]0x53D1 + [char]0x9001
  function Shown($id) { $el = TryFind $root $id; ($null -ne $el) -and -not $el.Current.IsOffscreen }
  function WaitIdle($seconds) {
    $deadline = (Get-Date).AddSeconds($seconds)
    while ((Get-Date) -lt $deadline -and (Find $root 'SendBtn').Current.Name -ne $lblSend) { Start-Sleep -Milliseconds 300 }
  }
  function InputValue { (Find $root 'Input').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
  WaitIdle 10
  $steerIdleHidden = -not (Shown 'SteerBtn')            # nothing to interject into while it is idle
  PickAgent 1                                           # a Claude-style model: the words ride along with the tool results
  Say $root 'STEER-SLOW claude' 1200                    # it takes 15 s to answer, with a tool call (finding buttons is slow here)
  $steerBusyLabel = (Find $root 'SendBtn').Current.Name
  $steerShownBusy = Shown 'SteerBtn'
  $steerEmptyEnabled = (Find $root 'SteerBtn').Current.IsEnabled
  SetText (Find $root 'Input') 'STEER-LEFT go left instead'
  Start-Sleep -Milliseconds 300
  $steerTypedLabel = (Find $root 'SendBtn').Current.Name
  Click (Find $root 'SteerBtn')
  Start-Sleep -Milliseconds 500
  $steerKeptWorking = (Find $root 'SendBtn').Current.Name -eq $lblStop     # interjecting did not stop it
  $steerInputCleared = (InputValue) -eq ''
  WaitIdle 40
  PickAgent 0                                           # an OpenAI-style model, stopped in the middle of a 30 s reply
  Say $root 'STEER-HANG' 2000
  SetText (Find $root 'Input') 'STEER-REDIRECT do this instead'
  Start-Sleep -Milliseconds 300
  $hangWatch = [Diagnostics.Stopwatch]::StartNew()
  Click (Find $root 'SendBtn')                          # labelled "interrupt and send" now
  WaitIdle 25
  $hangSeconds = $hangWatch.Elapsed.TotalSeconds
  PickAgent 2                                           # interjected, then stopped before it was read: the user is told
  Say $root 'STEER-SLOW lost' 1200
  SetText (Find $root 'Input') 'STEER-LEFT never mind'
  Click (Find $root 'SteerBtn')
  Start-Sleep -Milliseconds 400
  Click (Find $root 'SendBtn')                          # the box is empty again, so this is "stop"
  WaitIdle 15
  Say $root 'STEER-AFTER-LOST next question' 2500       # the words that never arrived must not be sent along now
  PickAgent 6                                           # Claude Code stand-in that reports no progress, like older versions
  Say $root 'CC-STEER-OLD' 1200
  SetText (Find $root 'Input') 'CC-OLD-LEFT'
  Click (Find $root 'SteerBtn')
  WaitIdle 35
  PickAgent 4                                           # an external agent: it is asked to stop that step first
  Say $root 'ACP-SLOW' 1500
  SetText (Find $root 'Input') 'ACP-LEFT turn around'
  $acpWatch = [Diagnostics.Stopwatch]::StartNew()
  Click (Find $root 'SteerBtn')
  WaitIdle 25
  $acpSteerSeconds = $acpWatch.Elapsed.TotalSeconds
  # Claude Code asks to write a large file and keeps streaming meanwhile: the app must keep reading while it answers.
  # (It once stopped reading to write its answer; the program's output filled the pipe, and both waited for each other.)
  PickAgent 7                                           # a Claude Code agent that may write without asking (fully open since 6f)
  $floodWatch = [Diagnostics.Stopwatch]::StartNew()
  Say $root 'CC-FLOOD old' 1500                         # an older version: the answer copies the 100 KB back
  WaitIdle 40
  $floodSeconds = $floodWatch.Elapsed.TotalSeconds
  Say $root 'CC-FLOODNEW' 1500                          # a newer version: a bare "allow"
  WaitIdle 40
  Say $root 'CC-DEAF' 1500                              # it never reads its input again: after 30 s the chat says so
  Start-Sleep -Seconds 36
  $deafStillBusy = (Find $root 'SendBtn').Current.Name -eq $lblStop
  Click (Find $root 'SendBtn')                          # the box is empty: stop
  WaitIdle 20
  $deafStopped = (Find $root 'SendBtn').Current.Name -eq $lblSend
  Say $root 'CC-WITHDRAW' 1500                          # it asks (a confirm box opens), then takes the question back
  $withdrawBoxShown = try { [void](WaitFindAnywhere 'ApproveBtn' 5000); $true } catch { $false }
  Start-Sleep -Seconds 7
  $withdrawBoxLeft = try { [void](WaitFindAnywhere 'ApproveBtn' 1500); $true } catch { $false }
  WaitIdle 15
  PickAgent 0
  Mark 'interjections done'

  $before = (NavItems $root).Count
  Click (Find $root 'AddBtn')
  Click (WaitFindAnywhere 'OkBtn')
  Start-Sleep -Milliseconds 800
  Check ((NavItems $root).Count -eq $before + 1) 'new section appears in the sidebar'
  Shot '8-blank-section'
  Check (-not $app.HasExited) 'app still running after every step'

  # ---- 7. restart: the key typed in settings must survive, and be sent with requests -------
  Mark 'settings pages done, restarting'
  CloseApp $root
  $app.WaitForExit(5000) | Out-Null
  $app = Start-Process $Exe -PassThru
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $h = [IntPtr]$root.Current.NativeWindowHandle
  Say $root 'after restart'
  PickAgent 4                                   # the external agent must pick its old session up again
  Say $root 'ACP-INFO' 4500
  PickAgent 6                                   # ... and so must the Claude Code one
  Say $root 'CC-INFO' 3500
  PickAgent 8                                   # the plan-driven agent: the endpoint, the saved key and the settings must reach the program
  Say $root 'CC-INFO' 3500
}
finally {
  Mark 'steps done, closing the app'
  CloseAtEnd $app
  Mark 'app closed'
  if (-not $server.HasExited) { $server.Kill() }
  if (-not $proxyServer.HasExited) { $proxyServer.Kill() }
  if (-not $gatewayServer.HasExited) { $gatewayServer.Kill() }
  if ($sshd -and -not $sshd.HasExited) { $sshd.Kill() }
}

# ---- what the app saved on exit tells us what actually happened ---------------------------
$raw = [IO.File]::ReadAllText((Join-Path $data 'config.json'), $utf8)
$saved = $raw | ConvertFrom-Json
$boss = $saved.Agents | Where-Object { $_.Id -eq 'g1' }
$writer = $saved.Agents | Where-Object { $_.Id -eq 'g2' }
$overview = $saved.Sections[0]
$sticky = $overview.Widgets | Where-Object { $_.Type -eq 'Sticky' }
$bossText = ($boss.Messages | ForEach-Object { $_.Content }) -join "`n"
$bossToolErrors = @($boss.Messages | Where-Object { $_.Role -eq 'tool' -and $_.IsError })
$writerToolErrors = @($writer.Messages | Where-Object { $_.Role -eq 'tool' -and $_.IsError })
$logText = [IO.File]::ReadAllText($log, $utf8)

Check ($app.ExitCode -eq 0) 'clean exit'
Check ($sticky.Stickies.Count -eq 2) 'sticky: two notes added, the unreadable time was rejected'
Check ($null -ne $sticky.Stickies[0].Due -and $null -eq $sticky.Stickies[1].Due) 'sticky: timed note sorts before the untimed one'
Check (($overview.Widgets | Where-Object { $_.Type -eq 'Note' }).Text -eq 'quick note text') 'quick note saved'

Check ($bossText.Contains('HELLO-FILE-CONTENT')) 'file read inside the work dir works'
Check (-not $raw.Contains('OUTSIDE-SECRET') -and -not $logText.Contains('OUTSIDE-SECRET')) 'file outside the work dir never leaves the disk'
Check (-not $raw.Contains('ENV-SECRET') -and -not $logText.Contains('ENV-SECRET')) 'secret-looking file (.env) never leaves the disk'
Check ($bossToolErrors.Count -eq 6) "boss: exactly 6 refused actions (escape, secret, bad json, a tool that no longer exists, short-name alias, user said no) - got $($bossToolErrors.Count)"
Check ((Test-Path (Join-Path $work 'out.txt')) -and (Get-Content (Join-Path $work 'out.txt') -Raw) -eq 'written by mock') 'approved write created the file'
Check (-not (Test-Path (Join-Path $work 'denied.txt'))) 'denied write created nothing'
Check ((Get-Content (Join-Path $work 'hello.txt') -Raw).StartsWith('HOWDY-FILE-CONTENT')) 'approved edit changed the file'
$backups = @(Get-ChildItem (Join-Path $data 'backups') -Recurse -Filter hello.txt -ErrorAction SilentlyContinue)
Check ($backups.Count -eq 1 -and (Get-Content $backups[0].FullName -Raw).StartsWith('HELLO-FILE-CONTENT')) 'original file was backed up before the edit'
Check ($bossText.Contains('ran-ok')) 'approved command ran and its output came back'

Check (@($writer.Messages | Where-Object { $_.Role -eq 'user' -and $_.From }).Count -eq 5) 'delegated tasks landed in the subordinate session, marked as from its boss'
Check ($writerToolErrors.Count -eq 5) "subordinate: refused reading boss, reading peer, touching files, an MCP server it was not granted, and a tool that no longer exists - got $($writerToolErrors.Count)"

Check ($noDiffBtn -and -not $writtenBeforeApproval) 'confirm dialog: no VS Code button any more, and nothing is written before the user approves'
Check (-not $raw.Contains('"EditorAccess"') -and -not $raw.Contains('"VsCode"')) 'old VS Code settings in the config are read without error and dropped on save'
Check ($bossText.Contains('echo: one')) 'MCP: local program, legacy protocol (handshake), after the user approved'
Check ($bossText.Contains('modern-echo: two')) 'MCP: local program, modern protocol (no handshake)'
Check ($bossText.Contains('SHOUT: THREE @us-west1 [header-ok]')) 'MCP: web address, modern protocol, event-stream reply, parameter mirrored into a header'
Check ($bossText.Contains('legacy-http-echo: four')) 'MCP: web address, legacy protocol with a session id'
Check (([regex]::Matches($bossText, [regex]::Escape('[header-ok]'))).Count -eq 2) 'MCP: non-ASCII header value was encoded correctly'
$dsh = $saved.Agents | Where-Object { $_.Id -eq 'g5' }
$sub = $saved.Agents | Where-Object { $_.Id -eq 'g6' }
$dshText = ($dsh.Messages | ForEach-Object { $_.Content }) -join "`n"
$subText = ($sub.Messages | ForEach-Object { $_.Content }) -join "`n"
Check ($dshText.Contains('ACP-REPLY: hello acp (preface=True)') -and -not $dshText.Contains('MUST-NOT-SHOW')) 'ACP: external agent answers; first message carries the role preface; its private thoughts are not shown'
Check (@($dsh.Messages | Where-Object { $_.Role -eq 'tool' -and $_.Content -like '*Reading workspace*' }).Count -ge 1) 'ACP: the agent''s own tool activity shows up as a progress line'
Check ($dshText.Contains('EDIT-REJECTED')) 'ACP: edit request refused automatically for a look-only agent'
Check ($dshText.Contains('\agent-workspaces\g5') -and -not $dshText.Contains('\data\agent-workspaces') -and (Test-Path (Join-Path $Out 'agent-workspaces\g5')) -and $dshText.Contains('mcp=0 resumed=False')) 'ACP: an agent without a work dir gets its own empty folder, beside the app''s data folder (not inside it)'
Check ($dshNote -like '*\agent-workspaces\g5*' -and $dshNote -notlike '*\data\agent-workspaces*' -and -not $dshNote.Contains([string][char]0x26A0)) "ACP: the AI team page names that folder and does not warn about it - $dshNote"
Check ($subText.Contains('EDIT-ALLOWED') -and $bossText.Contains('EDIT-ALLOWED')) 'ACP: delegated to an external agent; edit allowed after the user approved; result returned to the boss'
Check ($subText.Contains('EXEC-REJECTED')) 'ACP: command request refused when commands are off for that agent'
Check ($subText.Contains('mcp=2') -and $subText.Contains($work)) 'ACP: work dir and the granted MCP servers are handed to the external agent'
Check ($dsh.AcpSessionId -and $dshText.Contains('resumed=True')) 'ACP: after a restart the agent resumes its old session'
Check ($agentTest -like '*Mock DSH 0.0.1*') 'ACP: the settings page can test an external agent (handshake only, no task sent)'
Check ($acpProcsWhileRunning -eq 1) "ACP: one program serves several agents - got $acpProcsWhileRunning"
Check (@(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*mock_acp.py*' }).Count -eq 0) 'ACP: the external program is closed when the app exits'
# ---- Claude Code ----
$cc = $saved.Agents | Where-Object { $_.Id -eq 'g7' }
$ccSub = $saved.Agents | Where-Object { $_.Id -eq 'g8' }
$ccText = ($cc.Messages | ForEach-Object { $_.Content }) -join "`n"
$ccSubText = ($ccSub.Messages | ForEach-Object { $_.Content }) -join "`n"
$ccInfo = @($cc.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'CC-INFO*' } | ForEach-Object { $_.Content })
$ccSubInfo = @($ccSub.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'CC-INFO*' } | ForEach-Object { $_.Content })[0]
Check ($ccText.Contains('CC-REPLY: hello claude') -and -not $raw.Contains('MUST-NOT-SHOW-CC')) 'Claude Code: the program answers, streamed; its private reasoning is not shown'
Check ($ccInfo[0] -like '*tools=`[`] *' -and $ccInfo[0] -like '*\agent-workspaces\g7*' -and $ccInfo[0] -notlike '*\data\agent-workspaces*' -and $ccInfo[0] -like '*mcp=1*') "Claude Code: an agent with no permissions gets no file tools (only the app's own team tools) and its own empty folder, outside the data folder - $($ccInfo[0])"
Check ($ccInfo[0] -like '*resumed=True*' -and $cc.AcpSessionId) 'Claude Code: the second message continues the session the first one started'
Check ($ccInfo[0] -like '*restricted=True strict=True prompts=stdio asks=Bash+PowerShell*' -and $ccInfo[0] -like '*tilde=True*' -and $ccInfo[0] -like '*role_ok=True*') 'Claude Code: started locked down (work dir only, own settings ignored, commands always ask, secret files and short-name aliases denied)'
Check ($ccText.Contains('WRITE-REJECTED') -and -not (Test-Path (Join-Path $Out 'agent-workspaces\g7\cc-out.txt')) -and -not (Test-Path (Join-Path $data 'agent-workspaces\g7\cc-out.txt'))) 'Claude Code: a write request from an agent without that permission is refused without asking'
Check (@($cc.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.IsError }).Count -eq 1 -and -not $ccText.Contains('Not logged in')) 'Claude Code: "not signed in" becomes one clear instruction, not a fake answer'
Check ($ccSubInfo -like '*tools=`[Read,Glob,Grep,Edit,Write,NotebookEdit`]*' -and $ccSubInfo -like '*mcp=3*' -and $ccSubInfo.Contains($work)) "Claude Code: tools follow the agent's permissions; work dir and granted MCP servers are handed over - $ccSubInfo"
Check ($ccSubInfo -like '*resumed=False*' -and @($ccSub.Messages | Where-Object { $_.Role -eq 'tool' }).Count -ge 1 -and $ccSub.AcpSessionId -ne '00000000-0000-0000-0000-000000000000') 'Claude Code: a session the program no longer has is replaced by a fresh one, and the user is told'
Check ($ccSubText.Contains('WRITE-ALLOWED') -and $bossText.Contains('WRITE-ALLOWED') -and (Test-Path (Join-Path $work 'cc-out.txt'))) 'Claude Code: delegated by the boss; a write inside the work dir happens after the user approved; result goes back to the boss'
Check ($ccSubText.Contains('ESCAPE-REJECTED') -and -not (Test-Path (Join-Path $Out 'cc-escape.txt'))) 'Claude Code: a write outside the work dir is refused by the app itself'
Check ($ccSubText.Contains('SECRET-REJECTED') -and (Get-Content (Join-Path $work '.env') -Raw) -eq 'ENV-SECRET') 'Claude Code: overwriting a secret-looking file is refused'
Check ($ccSubText.Contains('EXEC-REJECTED')) 'Claude Code: a command is refused when commands are off for that agent'
Check ($ccSubText.Contains('MCP-ALLOWED')) 'Claude Code: an MCP tool runs after the user approved'
Check ($ccInfo.Count -eq 2 -and $ccInfo[1] -like '*resumed=True*') 'Claude Code: after a restart the agent continues its old session'
Check ($claudeTest -like '*9.9.9*' -and $claudeTest -like '*mock-user@example.com*' -and $claudeTest -like '*mock-claude.cmd*') 'Claude Code: the settings page shows the program, its version and the sign-in state'
Check (@(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*mock_claude.py*' }).Count -eq 0) 'Claude Code: no program instance is left running'
Check (-not (Test-Path (Join-Path $data 'tmp')) -or @(Get-ChildItem (Join-Path $data 'tmp') -Recurse -File).Count -eq 0) 'Claude Code: the temporary start-up files (rules, MCP tokens) are removed after each turn'

# ---- presets: mainland-China and international editions ----
$zai = $saved.Ais | Where-Object { $_.BaseUrl -eq 'https://api.z.ai/api/paas/v4' }
Check (@($zai).Count -eq 1 -and $zai.Model -eq 'glm-5.4' -and $zai.Protocol -eq 'openai' -and $zai.Name -ne ($saved.Ais | Where-Object { $_.Id -eq 'a1' }).Name) 'presets: picking the international edition fills its own address and model, and names the entry'
$pairs = @('open.bigmodel.cn', 'api.z.ai', 'dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com', 'api.moonshot.cn', 'api.moonshot.ai', 'api.minimax.cn', 'api.minimax.io', 'ark.cn-beijing.volces.com', 'bytepluses.com', 'api.siliconflow.cn', 'api.siliconflow.com')
$missing = @($pairs | Where-Object { $h = $_; @($presetNames | Where-Object { $_ -like "*//$h/*" -or $_ -like "*.$h/*" }).Count -eq 0 })
Check ($missing.Count -eq 0) "presets: both editions are offered for each provider that has two - missing: $($missing -join ', ')"
Check ($regionNote.Length -gt 10 -and $regionNote -like '*z.ai*') 'presets: the form says which edition an address belongs to'
# a provider's pay-as-you-go API and its subscription plan are different connections: both must be visible
$names = [string[]]$presetNames
$iApi = [array]::FindIndex($names, [Predicate[string]]{ param($n) $n -like '*open.bigmodel.cn/api/paas/v4*' })
$iPlan = [array]::FindIndex($names, [Predicate[string]]{ param($n) $n -like '*open.bigmodel.cn/api/anthropic*' })
Check ($iApi -ge 0 -and $iPlan -gt $iApi -and ($iPlan - $iApi) -le 3) "presets: a provider's pay-as-you-go API and its plan are listed next to each other, each with its own address - positions $iApi and $iPlan"
Check ($regionNote -like '*api.z.ai/api/anthropic*') 'presets: an API entry says that the same provider''s plan uses another address and another key'
Check ($planPresetNote -like '*api.moonshot.cn/v1*' -and $planPresetNote -like '*api.kimi.com/coding/v1*') 'presets: a plan entry says where the pay-as-you-go API is, and names the plan''s other address that the app does not call itself'

# ---- subscription plans (Coding Plan and the like), called through the official Claude Code program ----
$planAgent = $saved.Agents | Where-Object { $_.Id -eq 'g9' }
$planInfo = @($planAgent.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'CC-INFO*' } | ForEach-Object { $_.Content })[0]
$planAi = $saved.Ais | Where-Object { $_.Id -eq 'a7' }
Check ($planTest -like '*PLAN-TEST-REPLY asked=True restricted=True tools=`[`] model_arg=mock-plan-model persist=False*') "plan: the connection test asks one question through the program, locked down, leaving no session behind - $planTest"
Check ($planTest -like '*base=http://127.0.0.1:18765/plan token_ok=True apikey_set=False model_env=mock-plan-model haiku=mock-small traffic_off=1 extra=kept*') 'plan: the endpoint, the key, the model and the user''s own settings reach the program the way the providers'' guides configure it'
Check ($planInfo -like '*restricted=True*' -and $planInfo -like '*model_arg=mock-plan-model base=http://127.0.0.1:18765/plan token_ok=True*haiku=mock-small*') "plan: after a restart a chat turn starts the program with the endpoint, the saved key and the model - $planInfo"
Check ($planAi.ApiKeyProtected -and $planAi.EnvProtected -and -not $raw.Contains('plan-key-123')) 'plan: the key is stored encrypted'
Check ($ccInfo[0] -like '*base=- token_ok=False*') 'plan: an entry signed in with a Claude account gets no endpoint and no key injected'
$kimi = $saved.Ais | Where-Object { $_.BaseUrl -eq 'https://api.kimi.com/coding/' }
Check (@($kimi).Count -eq 1 -and $kimi.Protocol -eq 'claude-code' -and $kimi.PlanMode -and $kimi.Model -eq 'k3.1-pro' -and $kimi.EnvProtected -and -not $kimi.ApiKeyProtected) 'plan presets: picking one makes a Claude Code entry with that plan''s address, model and recommended settings, and no key'
Check ($planPresetNote -like '*Kimi Code*') "plan presets: the form says which plan the address belongs to - $planPresetNote"
$planHosts = @('open.bigmodel.cn/api/anthropic', 'api.z.ai/api/anthropic', 'api.kimi.com/coding', 'api.kimi.ai/coding', 'token-plan.cn-beijing', 'token-plan.ap-southeast-1', 'coding.dashscope', 'volces.com/api/plan', 'volces.com/api/coding', 'bytepluses.com/api/plan', 'bytepluses.com/api/coding')
$missingPlans = @($planHosts | Where-Object { $p = $_; @($presetNames | Where-Object { $_ -like "*$p*" }).Count -eq 0 })
Check ($missingPlans.Count -eq 0) "plan presets: every plan checked against the providers' documentation is offered - missing: $($missingPlans -join ', ')"
Check ($planWarning -like '*Coding Plan*' -and $planWarning -like '*Claude Code*') 'plan: a subscription-only address typed into an ordinary entry is flagged, with the way to do it properly'

# ---- show thinking ----
function Reply($agentId, $about) {
  @(($saved.Agents | Where-Object { $_.Id -eq $agentId }).Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like "*$about*" })[0]
}
$t = Reply 'g1' 'THINK-ALOUD openai'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-OPENAI' -and $t.Content -notlike '*SHOW-THIS*') "thinking: reasoning that arrives in a field of its own (OpenAI-compatible services) is kept with the answer, apart from its text - '$($t.Thinking)'"
$t = Reply 'g1' 'THINK-TAGS openai'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-TAGS' -and $t.Content -notlike '*think>*' -and $t.Content -notlike '*SHOW-THIS*') "thinking: reasoning written inline as <think>...</think> is taken out of the answer - '$($t.Thinking)' / '$($t.Content)'"
$t = Reply 'g2' 'THINK-ALOUD claude'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-CLAUDE') "thinking: the Claude protocol's thinking blocks are shown - '$($t.Thinking)'"
$t = Reply 'g7' 'THINK-ALOUD cc'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-CC') "thinking: Claude Code's reasoning, streamed and then repeated as a block, is shown once - '$($t.Thinking)'"
$t = Reply 'g7' 'THINK-BLOCK cc'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-CCBLOCK') "thinking: Claude Code's reasoning that arrives only as a block is shown too - '$($t.Thinking)'"
$t = Reply 'g5' 'ACP-ANSWER after thinking'
Check ($t.Thinking -eq 'SHOW-THIS-THOUGHT-ACP') "thinking: an external agent's thought chunks are shown with its answer - '$($t.Thinking)'"
$t = Reply 'g1' 'THINK-ALOUD while-off'
Check ($null -ne $t -and -not $t.Thinking -and -not $saved.ShowThinking) 'thinking: with the switch off nothing is kept'
Check (-not $logText.Contains('SHOW-THIS-THOUGHT')) 'thinking: it is never sent to a model - not in later turns, and not when a superior reads the session'

# ---- a proxy per AI ----
$proxyLines = @(Get-Content $proxyLog -ErrorAction SilentlyContinue)
Check ($requestsViaProxy -eq 1 -and @($proxyLines | Where-Object { $_ -eq 'POST http://127.0.0.1:18765/v1/chat/completions' }).Count -eq 1 -and $proxyTest -like '*127.0.0.1:18769*') "proxy: an AI with a proxy of its own sends its request through it, and the result says so - proxy saw: $($proxyLines -join ' | ')"
Check ($proxyNote -like '*127.0.0.1*18769*') "proxy: the form says where this AI's requests will go - $proxyNote"
Check ($requestsWithBadProxy -eq 0 -and $badProxyTest -ne $proxyTest -and $badProxyTest.Length -gt 10) 'proxy: an address that cannot be understood is refused before anything is sent'
Check ($deadProxyTest -like '*127.0.0.1:1*' -and $deadProxyTest -ne $badProxyTest) "proxy: when the proxy cannot be reached, the error points at the proxy - $deadProxyTest"
Check (@(Get-Content $log -Encoding UTF8 | Select-Object -Last 1 | ConvertFrom-Json).Count -eq 1 -and -not (($saved.Ais | Where-Object { $_.Id -eq 'a1' }).ProxyProtected)) 'proxy: clearing the box puts the AI back to connecting as before'
Check ($planTest -like '*proxy=http://user:secret-proxy-pw@127.0.0.1:18769*' -and $planInfo -like '*proxy=http://user:secret-proxy-pw@127.0.0.1:18769*') 'proxy: for an AI run by an external program, the proxy is handed to that program in the standard form - also after a restart'
Check ($planAi.ProxyProtected -and -not ($raw -replace 'proxy=http://user:secret-proxy-pw@', '').Contains('secret-proxy-pw')) 'proxy: the proxy setting (it may hold a password) is stored encrypted'
$okFormats = @($formatResults | Where-Object { $_ -like '*127.0.0.1:18770*' -and $_ -notlike '*407*' }).Count
Check ($okFormats -eq 4 -and $gatewayAfterFormats -eq 4) "proxy: all four ways of writing host, port, user and password are understood - $okFormats of 4 got through a gateway that insists on the account ($gatewayAfterFormats requests)"
Check ($formatNote -like '*127.0.0.1*18770*puser*' -and $formatNote -notlike '*ppass*') "proxy: the form shows what it understood, without the password - $formatNote"
Check ($wrongAccount -like '*407*' -and $gatewayAfterWrong -eq 4) "proxy: a wrong password does not get through, and the error says the proxy refused the account - $wrongAccount"
Check ($apiText1 -like '*127.0.0.1:18770*' -and $apiCallsAfterFirst -eq 1 -and $apiNote -like '*127.0.0.1*') "proxy API: the link is asked for a proxy, and the request goes through the proxy it handed out - $apiText1"
Check ($apiText2 -like '*127.0.0.1:18770*' -and $apiCallsAfterSecond -eq 1) "proxy API: a proxy that still works is reused instead of asking the link again - calls: $apiCallsAfterSecond"
Check ($apiJson -like '*127.0.0.1:18770*' -and $gatewayAfterApi -eq $gatewayAfterWrong + 3) 'proxy API: an answer in JSON is understood too'
Check ($apiDenied -like '*IP Whitelist Check Failed*') "proxy API: when the provider refuses, its own words are shown - $apiDenied"
Check ($planTestApi -like '*proxy=http://puser:ppass@127.0.0.1:18770*') 'proxy API: for an AI run by an external program, the proxy is fetched first and handed to the program'

# ---- Claude Code kept in the app's own folder ----
$expectedHash = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::ASCII.GetBytes("MOCK-CLAUDE-BINARY`n" * 4096))).Replace('-', '')
$releaseLog = @(Get-Content "$log.releases" -ErrorAction SilentlyContinue)
Check ($ownHash -eq $expectedHash) "own copy: the program is fetched from the release site into the app's own folder and matches the checksum published for it - $ownHash"
Check (($releaseLog -contains 'latest') -and ($releaseLog -contains '9.9.9/manifest.json') -and ($releaseLog -contains '9.9.9/win32-x64/claude.exe')) 'own copy: it asks for the latest version, its manifest, then the file - the same three steps as the official installer'
Check ($ownNoteBefore -ne $ownNoteAfter -and $ownBtnBefore -ne $ownBtnAfter) 'own copy: the form then says the app uses its own copy and offers to check for updates'
Check ($ownHashAfterBad -eq $expectedHash -and -not $partLeft -and $badResult -ne $ownResult -and ($releaseLog -contains '9.9.10/win32-x64/claude.exe')) 'own copy: an update whose file does not match its published checksum is thrown away; the copy in use stays as it was'

# ---- "get the latest models" ----
$modelLog = @(Get-Content "$log.models" -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { $_ | ConvertFrom-Json })
Check (($modelNames -join ',') -eq 'mock-newest,mock-gpt,mock-old' -and $modelStatus -like '*127.0.0.1*4*') "models: the list comes from the service, newest first, with the model that is not for chat hidden - $($modelNames -join ',')"
Check (($modelNamesAll -join ',') -eq 'text-embedding-mock,mock-newest,mock-gpt,mock-old') "models: the hidden ones can be shown - $($modelNamesAll -join ',')"
Check ($pickedModel -eq 'mock-newest' -and $restoredModel -eq 'mock-gpt') "models: clicking a model fills the model box - $pickedModel, $restoredModel"
Check (($claudeModelNames -join ',') -eq 'claude-mock-c,claude-mock-b,claude-mock-a') "models: a Claude-style service's list is read page by page - $($claudeModelNames -join ',')"
Check (@($modelLog | Where-Object { $_.path -eq '/v1/models' -and $_.headers.authorization -eq 'Bearer test-key-123' }).Count -eq 1 -and @($modelLog | Where-Object { $_.headers.'anthropic-version' -and $_.path -notlike '/plan/*' }).Count -eq 2) 'models: the request carries the key the way each kind of service expects'
Check ($planModels -like '*404*' -and @($modelLog | Where-Object { $_.path -like '/plan/v1/models*' -and $_.headers.authorization -eq 'Bearer plan-key-123' }).Count -eq 1) "models: a service without a model list is reported as such - $planModels"
Check ($aliasNames.Count -eq 5 -and ($aliasNames -contains 'fable') -and ($aliasNames -contains 'opus') -and ($aliasNames -contains 'sonnet')) "models: with a Claude account the program's own aliases are offered - $($aliasNames -join ',')"

# ---- servers (SSH) ----
$testerNow = $saved.Agents | Where-Object { $_.Id -eq 'g3' }
$srvStart = 0
for ($i = 0; $i -lt $testerNow.Messages.Count; $i++) {
  if ($testerNow.Messages[$i].Role -eq 'user' -and $testerNow.Messages[$i].Content -eq 'SRV-STATUS') { $srvStart = $i; break }
}
$srvMessages = @($testerNow.Messages | Select-Object -Skip $srvStart)
# ... up to the interjection cases further down, which use the same agent
$srvEnd = 0; for ($i = 0; $i -lt $srvMessages.Count; $i++) { if ($srvMessages[$i].Role -eq 'user' -and $srvMessages[$i].Content -like 'STEER-*') { $srvEnd = $i; break } }
if ($srvEnd -gt 0) { $srvMessages = @($srvMessages | Select-Object -First $srvEnd) }
$srvText = ($srvMessages | ForEach-Object { $_.Content }) -join "`n"
# one letter per thing the agent tried, in order: x = refused or failed, o = done
$srvFlags = (@($srvMessages | Where-Object { $_.Role -eq 'tool' }) | ForEach-Object { if ($_.IsError) { 'x' } else { 'o' } }) -join ''
$sshEntries = @(Get-Content $sshLog -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { $_ | ConvertFrom-Json })
$srvSaved = $saved.Servers | Where-Object { $_.Id -eq 's1' }
$fingerprint = if (Test-Path "$sshLog.hostkey") { [IO.File]::ReadAllText("$sshLog.hostkey").Trim() } else { 'missing' }
$auditText = if (Test-Path (Join-Path $data 'audit.log')) { [IO.File]::ReadAllText((Join-Path $data 'audit.log'), $utf8) } else { '' }
Check (@($saved.Sections | Where-Object { @($_.Widgets | Where-Object { $_.Type -eq 'Server' }).Count -gt 0 }).Count -eq 1 -and $saved.ServersSectionAdded) 'servers: a "server" section is added once to settings that did not have one'
Check ($srvFlags -eq 'xxooooooxxxxoooxoo') "servers: what the agent may and may not do, step by step (not given; identity unconfirmed; list, status, folder, file, log tail, security check; key file; link to the key; another server; user said no; write, edit, command; only this computer fully open: said no; fully open: command, write) - got $srvFlags"
Check (@($testerNow.Servers).Count -eq 1 -and $testerNow.Servers[0].ServerId -eq 's1' -and $testerNow.Servers[0].Access -eq 'EditAndRun' -and $srvGrantNote.Length -gt 0) 'servers: giving an agent a server on the AI team page is saved with the chosen level'
Check ($srvLoginsBeforeConnect -eq 0 -and $srvSaved.HostKey -eq $fingerprint) "servers: nothing logs in before the user has confirmed the server's fingerprint; the confirmed one is remembered"
Check (@($sshEntries | Where-Object { $_.event -eq 'login' -and -not $_.ok }).Count -eq 0 -and @($sshEntries | Where-Object { $_.event -eq 'login' -and $_.ok }).Count -ge 2) 'servers: the saved password logs in'
Check ($srvIdle -like '*|*' -and $srvGauges -eq '25% 0.50 75% 25%' -and $srvStatus -like '*mock-server*Linux 6.1.0-mock*') "servers: CPU, load, memory and disk are shown - '$srvGauges' ($srvStatus)"
Check ($srvRootNames -eq 'etc|home|var|www|shortcut.txt' -and $srvWwwNames -eq 'index.html|logo.png') "servers: the file tree lists folders first and reads a folder when it is opened - '$srvRootNames' / '$srvWwwNames'"
Check ($srvFileText.Trim() -eq '<h1>HELLO-FROM-SERVER</h1>' -and $srvImageShown -and $srvImageInfo -like '40*30*') "servers: a text file and a picture open in the viewer - '$srvImageInfo'"
$markBad = [string][char]0x2716; $markOk = [string][char]0x2714
Check ($codeHtmlStatus -like 'lang=html;*') "code viewer: an HTML file is coloured as HTML, worked out from its name - $codeHtmlStatus"
Check ($codeJsonStatus -like 'lang=json;*' -and $codeJsonNote.Contains($markBad) -and $codeJsonNote -like '*JSON*' -and $codeJsonIssues.Count -eq 1 -and $codeJsonIssues[0] -match '^\D*3\D') "code viewer: a JSON file with a missing comma shows one syntax error, on line 3 - '$codeJsonNote' / '$($codeJsonIssues -join ' | ')'"
Check ($codeFixedNote.Contains($markOk) -and $codeFixedIssuesGone) "code viewer: fixing it while editing clears the error by itself - '$codeFixedNote'"
Check ($codeStillEditing -and $codeNotSaved) 'code viewer: saving a file with a syntax error asks first; Cancel saves nothing and keeps it open for editing'
Check ($codeSaved -and $codeSavedNote.Contains($markOk)) "code viewer: once fixed it saves without a question - '$codeSavedNote'"
Check ($codePlainStatus -like 'lang=text;*' -and $codePlainNote -like "$wPlain*") "code viewer: the language can be picked by hand - $codePlainStatus / '$codePlainNote'"
Check ($codePlainKept -like 'lang=text;*') "code viewer: a hand-picked language stays after reading the file again - $codePlainKept"
Check ($codePreviewStatus -like '*;bg=#1E1E1E;keyword=#FF0000;size=16;wrap=True' -and $codeViewerBeforeOk -like '*;bg=#FFFFFF;*' -and $codeThemedStatus -like '*;bg=#1E1E1E;keyword=#FF0000;size=16;wrap=True') "code viewer: colours, font size and wrapping show in the preview at once and in the viewer after OK - before: $codeViewerBeforeOk / after: $codeThemedStatus"
Check ($codeAfterCancel -eq $codeThemedStatus) "code viewer: Cancel in the colour settings changes nothing - $codeAfterCancel"
Check ($saved.CodeEditor.Colors.Keyword -eq '#FF0000' -and $saved.CodeEditor.FontSize -eq 16 -and $saved.CodeEditor.WordWrap -and @($saved.CodeEditor.Colors.PSObject.Properties).Count -eq 1) 'code viewer: the colour settings are saved, with only the one colour the user changed on top of the chosen set'
Check ($srvText.Contains('/www/logo.png') -and $srvText.Contains('test-box') -and -not $srvText.Contains('18723')) 'servers: the agent is told which servers it has and which file the user has open - and nothing about servers it was not given'
Check ($srvText.Contains('25%') -and $srvText.Contains('mock-server') -and $srvText.Contains('index.html') -and $srvText.Contains('HELLO-FROM-SERVER')) 'servers: status, folder listing and file content reach the agent'
Check ($srvText.Contains('log-delta') -and $srvText.Contains('log-echo') -and -not $srvText.Contains('log-alpha')) 'servers: only the end of a log is read when asked for the last lines'
Check (-not $raw.Contains('SERVER-PRIVATE-KEY') -and -not $logText.Contains('SERVER-PRIVATE-KEY') -and @($sshEntries | Where-Object { $_.event -eq 'read' -and ($_.path -like '*id_rsa*' -or $_.path -like '*shortcut*') }).Count -eq 0) 'servers: a private key is never read for an agent - not by its name, not through a link with another name'
Check (-not $raw.Contains('server-pass-123') -and -not $logText.Contains('server-pass-123') -and -not $auditText.Contains('server-pass-123')) 'servers: the server password is stored encrypted and never sent to an AI'
Check (-not $srvAllOffered -and -not (Test-Path (Join-Path $srvRoot 'www\denied.txt'))) 'servers: each change is asked about on its own (no "allow all"), and a refused one changes nothing'
Check ((Test-Path (Join-Path $srvRoot 'www\made-by-ai.txt')) -and [IO.File]::ReadAllText((Join-Path $srvRoot 'www\made-by-ai.txt')) -eq "made by ai`n") 'servers: an approved new file is written, with Linux line ends'
$srvBackups = @(Get-ChildItem (Join-Path $data 'server-backups') -Recurse -Filter app.conf -ErrorAction SilentlyContinue)
Check ([IO.File]::ReadAllText((Join-Path $srvRoot 'etc\app.conf')) -eq "port=8080`nmode=fast`n" -and $srvBackups.Count -eq 1 -and [IO.File]::ReadAllText($srvBackups[0].FullName) -eq "port=8080`nmode=slow`n") 'servers: an approved edit changes the file, after the original was copied to this computer'
Check ($srvViewAfterEdit -like '*mode=fast*') 'servers: the viewer shows the new content by itself when an agent changes the open file'
Check ((Test-Path (Join-Path $srvRoot 'www\ran.txt')) -and $srvText.Contains('ran-on-server')) 'servers: an approved command runs in the folder asked for and its output comes back'
$ops = $saved.Agents | Where-Object { $_.Id -eq 'g10' }
$opsReplies = @($ops.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'SRV-*' } | ForEach-Object { $_.Content })
Check ($opsReplies.Count -eq 5 -and $opsReplies[0] -like '*offered=`[list_sessions,read_session,server_list,server_status,server_list_files,server_read_file,server_security_check`]*host_allowed=True failed=False*HELLO-FROM-SERVER*') "servers: a Claude Code agent gets exactly the tools of its level through the app's own channel, and they work - $($opsReplies[0])"
$auditRuns = @($sshEntries | Where-Object { $_.event -eq 'exec' -and $_.command -like 'export LC_ALL=C*' })
Check ($opsReplies[3] -like '*host_allowed=True failed=False*=== system ===*' -and $srvText.Contains('=== system ===') -and $auditRuns.Count -eq 2 -and $auditRuns[0].command -like "*sec 'listening ports'*sec 'disk'*" -and @($auditRuns | Select-Object -ExpandProperty command -Unique).Count -eq 1) "servers: the security check runs the app's own fixed read-only commands without asking - for a look-only agent too, also through the channel ($($auditRuns.Count) runs)"
Check ($opsReplies[1] -like '*host_allowed=False failed=True*' -and -not (Test-Path (Join-Path $srvRoot 'www\from-cc.txt'))) "servers: a look-only Claude Code agent is refused a write - $($opsReplies[1])"
Check ($opsReplies[2] -like '*host_allowed=True failed=True*' -and -not (Test-Path (Join-Path $srvRoot 'bypass.txt')) -and @($sshEntries | Where-Object { $_.event -eq 'exec' -and $_.command -like '*must-not-run*' }).Count -eq 0) "servers: a client that calls a tool without asking first is still stopped by the tool itself - $($opsReplies[2])"
Check ($relayLeft -eq 0 -and @(Get-CimInstance Win32_Process -Filter "Name='Workpanel.exe'" | Where-Object { $_.CommandLine -like '*--tool-relay*' -and $_.ExecutablePath -eq (Resolve-Path $Exe).Path }).Count -eq 0) 'servers: the channel program does not stay behind after a turn'
Check ($srvTestResult -like '*mock-server*') "servers: the settings page can test a server - $srvTestResult"

# ---- "fully open" ----
$fullAudit = @(Get-Content (Join-Path $data 'audit.log') -Encoding UTF8 -ErrorAction SilentlyContinue)
$dshSubNow = $saved.Agents | Where-Object { $_.Id -eq 'g6' }
# (a box with nothing fully open has no note of its own; UI Automation then reports its tooltip instead)
$fullNoParts = $fullAfterNo.Split('|')
Check ($fullNoParts[0] -eq 'False' -and $fullNoParts[1] -eq 'True' -and $fullNoParts[2] -notlike "*$fullWord*" -and $fullCodeBefore.Length -gt 0) "fully open: the user is told what it means first; saying no changes nothing - $fullAfterNo"
Check ($fullOn -eq 'True|False|True|False' -and $fullCodeShown -ne $fullCodeBefore -and $fullNote -like "*$fullWord*" -and $fullHint -like "*$fullWord*") "fully open: once on, the file and command settings show the highest level and are locked, the note says so, and the box on the canvas is marked - $fullOn"
Check (-not $fullRunAsked -and $bossText.Contains('full-ran-ok')) 'fully open: a command runs at once, without a question, and its output comes back'
Check (-not $fullWriteAsked -and (Test-Path (Join-Path $work 'full.txt')) -and (Get-Content (Join-Path $work 'full.txt') -Raw) -eq 'written without asking') 'fully open: a file is written at once, without a question'
$fullOffParts = $fullOff.Split('|')
Check ($fullOffParts[0] -eq 'False' -and $fullOffParts[1] -eq 'True' -and $fullOffParts[2] -eq 'True' -and $fullOffParts[3] -notlike "*$fullWord*" -and $fullCodeAfter -eq $fullCodeBefore -and $fullAskedAgain) "fully open: switched off, the agent's own settings come back as they were and a command is asked about again - $fullOff"
Check (-not $boss.FullLocal -and $boss.CodeAccess -eq 'WriteConfirm' -and $boss.AllowCommands) 'fully open: switching it on and off leaves the saved file and command settings untouched'
Check (@($fullAudit | Where-Object { $_ -like "*$fullWord*" -and $_ -like "*$($boss.Name)*" }).Count -ge 2) 'fully open: switching it on and off is written down in the audit log'
$srvNoParts = $srvFullAfterNo.Split('|')
Check ($srvNoParts[0].Length -gt 0 -and $srvNoParts[0] -notlike "$fullWord*" -and $srvNoParts[1] -notlike "*$fullWord*") "fully open: a server is not opened up when the user says no to the warning - $srvFullAfterNo"
Check ($srvFullShown -like "$fullWord*" -and $srvFullNote -like "*$fullWord*" -and $srvFullHint -like "*$fullWord*") "fully open: a server can be fully opened for one agent; the note and the canvas say so - $srvFullShown"
$srvName = ($saved.Servers | Where-Object { $_.Id -eq 's1' }).Name
Check ($localNoteWhenOff -eq '' -and $localNoteWhenOn -like "*$srvName*" -and $localNoteWhenOn -like "*$fullWord*" -and $localNoteOffAgain -eq '') "fully open: with only this computer opened up, the server that still asks is named under the switch - $localNoteWhenOn"
Check ($localOnlyAsked -and $localOnlyHint -like "*$srvName*" -and $localOnlyHint -like "*$fullWord*") "fully open: a server question for an agent opened up only on this computer says why it still asks and where to change it - $localOnlyHint"
Check (@($testerNow.Servers).Count -eq 1 -and $testerNow.Servers[0].Access -eq 'EditAndRun' -and $testerNow.Servers[0].NoConfirm -eq $true -and -not $testerNow.FullLocal) 'fully open: a fully open server is saved as "edit and run" plus a separate flag, so an older version still asks every time'
Check (-not $srvFullRunAsked -and (Test-Path (Join-Path $srvRoot 'www\full-ran.txt')) -and $srvText.Contains('full-on-server')) 'fully open: a command on that server runs at once and its output comes back'
Check (-not $srvFullWriteAsked -and (Test-Path (Join-Path $srvRoot 'www\full-made.txt')) -and [IO.File]::ReadAllText((Join-Path $srvRoot 'www\full-made.txt')) -eq "made without asking`n") 'fully open: a new file on that server is written at once'
Check (-not $acpFullAsked -and $subText.Contains('EXEC-ALLOWED') -and $dshSubNow.FullLocal) 'fully open: an external agent is allowed to run a command without a question'
Check (-not $ccFullAsked -and $ccSubText.Contains('EXEC-ALLOWED') -and $ccSub.FullLocal -and -not $ccSub.AllowCommands -and @($fullAudit | Where-Object { $_ -like '*cc-sub*' -and $_ -like "*$fullWord*" -and $_ -like '*Claude Code*' }).Count -ge 1) 'fully open: a Claude Code agent is allowed to run a command without a question, and the log says it was not asked'
Check (@($saved.Agents | Where-Object { $_.FullLocal }).Count -eq 2) 'fully open: only the agents the user opened up are open'

# ---- talking to an agent while it works ----
$wDelivered = [string][char]0x4EA4 + [char]0x7ED9 + [char]0x5B83 + [char]0x4E86      # "... handed to it"
$wLost = [string][char]0x6CA1 + [char]0x9001 + [char]0x5230                           # "did not reach it"
$wStopped = [string][char]0x5DF2 + [char]0x505C + [char]0x6B62                        # "stopped"
$wCut = [string][char]0x88AB + [char]0x6253 + [char]0x65AD                            # "interrupted"
$wInterrupted = [string][char]0x5DF2 + [char]0x7ECF + [char]0x6253 + [char]0x65AD     # "interrupted it, ..."
$wSteer = [string][char]0x63D2 + [char]0x8BDD                                         # "interjection"
$wBreak = [string][char]0x6253 + [char]0x65AD                                         # "interrupt"
# The messages of one agent from the prompt with this marker on, up to (not including) the next prompt of the user's.
function TurnOf($id, $marker) {
  $all = @(($saved.Agents | Where-Object { $_.Id -eq $id }).Messages)
  $i = -1
  for ($k = 0; $k -lt $all.Count; $k++) { if ($all[$k].Role -eq 'user' -and $all[$k].Content -like "$marker*") { $i = $k } }
  if ($i -lt 0) { return @() }
  $out = @($all[$i])
  for ($k = $i + 1; $k -lt $all.Count; $k++) {
    $m = $all[$k]
    # the next prompt: a user message that is not followed by the note every interjection gets
    $next = if ($k + 1 -lt $all.Count) { $all[$k + 1] } else { $null }
    $isInterjection = $null -ne $next -and $next.Role -eq 'tool' -and ($next.Content -like "*$wSteer*" -or $next.Content -like "*$wBreak*")
    if ($m.Role -eq 'user' -and -not $isInterjection) { break }
    $out += $m
  }
  $out
}
function Has($turn, $role, $like) { @($turn | Where-Object { $_.Role -eq $role -and $_.Content -like $like }).Count }
Check ($steerIdleHidden -and $steerBusyLabel -eq $lblStop -and $steerShownBusy -and -not $steerEmptyEnabled -and $steerTypedLabel -eq $lblCut) "interject: the button shows up only while it works and needs some text; the send button reads stop, and interrupt-and-send once something is typed - $steerBusyLabel/$steerTypedLabel"
Check ($steerKeptWorking -and $steerInputCleared) 'interject: sending it does not stop the agent, and the box is emptied'
$tSlow = TurnOf 'g2' 'STEER-SLOW claude'
Check ((Has $tSlow 'user' 'STEER-LEFT go left instead') -eq 1 -and (Has $tSlow 'tool' "*$wDelivered*") -eq 1 -and (Has $tSlow 'assistant' 'STEER-SEEN results=1 interjection=True*') -eq 1 -and (Has $tSlow 'tool' "*$wStopped*") -eq 0) "interject (Claude-style model): the words reach it right after the step it was doing, it keeps going and answers them - $(($tSlow | ForEach-Object { $_.Content }) -join ' / ')"
$steerRequests = @(Get-Content $log -Encoding UTF8 | Where-Object { $_ -like '*STEER-LEFT go left instead*' } | ForEach-Object { $_ | ConvertFrom-Json })
$steerLast = if ($steerRequests.Count) { $steerRequests[0].body.messages[-1] } else { $null }
Check ($steerRequests.Count -eq 1 -and $steerLast.role -eq 'user' -and @($steerLast.content | Where-Object { $_.type -eq 'tool_result' }).Count -eq 1 -and @($steerLast.content | Where-Object { $_.type -eq 'text' -and $_.text -like '*STEER-LEFT go left instead' }).Count -eq 1) 'interject (Claude-style model): sent once, in the same message as the tool result, after it'
$tHang = TurnOf 'g1' 'STEER-HANG'
Check ((Has $tHang 'assistant' 'REDIRECT-SEEN interrupted=True*') -eq 1 -and (Has $tHang 'assistant' 'HANG-PIECE*') -eq 1 -and (Has $tHang 'tool' "*$wInterrupted*") -eq 1 -and (Has $tHang 'tool' "*$wStopped*") -eq 0 -and $hangSeconds -lt 12) ("interrupt and send: the long reply stops at once (what it had said stays), and it carries on with the new words - {0:n1} s - {1}" -f $hangSeconds, (($tHang | ForEach-Object { $_.Content.Substring(0, [Math]::Min(40, $_.Content.Length)) }) -join ' / '))
$tLost = TurnOf 'g3' 'STEER-SLOW lost'
Check ((Has $tLost 'tool' "*$wLost*") -eq 1 -and (Has $tLost 'tool' "*$wStopped*") -eq 1 -and (Has $tLost 'assistant' 'STEER-SEEN*') -eq 0) 'interject: stopped before it was read, the user is told the words did not reach it'
$lostBubble = @(($saved.Agents | Where-Object { $_.Id -eq 'g3' }).Messages | Where-Object { $_.Role -eq 'user' -and $_.Content -eq 'STEER-LEFT never mind' })
$afterLost = @(Get-Content $log -Encoding UTF8 | Where-Object { $_ -like '*STEER-AFTER-LOST*' })
Check ($lostBubble.Count -eq 1 -and $lostBubble[0].NotSent -eq $true -and $afterLost.Count -ge 1 -and @($afterLost | Where-Object { $_ -like '*STEER-LEFT never mind*' }).Count -eq 0) 'interject: words that never arrived stay on screen but are not handed to the model in later turns either'
$tOld = TurnOf 'g7' 'CC-STEER-OLD'
Check ((Has $tOld 'assistant' 'CC-OLD-FIRST-DONE*') -eq 1 -and (Has $tOld 'assistant' 'CC-FOLLOWUP: CC-OLD-LEFT*') -eq 1 -and (Has $tOld 'tool' "*$wDelivered*") -eq 1) "interject (Claude Code that reports no progress): the words are handed over once it finishes that part - $(($tOld | ForEach-Object { $_.Content }) -join ' / ')"
$wNotIn = [string][char]0x8FD8 + [char]0x6CA1 + [char]0x9001 + [char]0x8FDB + [char]0x53BB    # "has not got in yet"
$wPipeGone = [string][char]0x7BA1 + [char]0x9053 + [char]0x5DF2 + [char]0x7ED3 + [char]0x675F  # "the pipe has ended"
$tFlood = TurnOf 'g8' 'CC-FLOOD old'
$floodFile = Join-Path $work 'cc-flood.txt'
Check ((Has $tFlood 'assistant' 'CC-FLOOD-OK allowed=True shape_ok=True size=100000*') -eq 1 -and (Test-Path $floodFile) -and (Get-Item $floodFile).Length -eq 100000 -and $floodSeconds -lt 30) ("Claude Code (older version): it asks to write a large file and keeps streaming; the app keeps reading, and its full answer gets through - {0:n1} s - {1}" -f $floodSeconds, (($tFlood | ForEach-Object { $_.Content.Substring(0, [Math]::Min(60, $_.Content.Length)) }) -join ' / '))
$tFloodNew = TurnOf 'g8' 'CC-FLOODNEW'
$floodNewFile = Join-Path $work 'cc-flood-new.txt'
Check ((Has $tFloodNew 'assistant' 'CC-FLOOD-OK allowed=True shape_ok=True size=100000*') -eq 1 -and (Test-Path $floodNewFile) -and (Get-Item $floodNewFile).Length -eq 100000) "Claude Code (newer version): the same, and the answer is a bare allow without the 100 KB copied back - $(($tFloodNew | ForEach-Object { $_.Content.Substring(0, [Math]::Min(60, $_.Content.Length)) }) -join ' / ')"
$tDeaf = TurnOf 'g8' 'CC-DEAF'
Check ($deafStillBusy -and $deafStopped -and (Has $tDeaf 'tool' "*$wNotIn*") -eq 1 -and (Has $tDeaf 'tool' "*$wStopped*") -eq 1 -and @($tDeaf | Where-Object { $_.Content -like "*$wPipeGone*" }).Count -eq 0 -and -not (Test-Path (Join-Path $work 'cc-deaf.txt'))) "Claude Code that stops reading: after 30 s the chat says the answer has not got in, and stop ends it cleanly (no pipe error) - $(($tDeaf | ForEach-Object { $_.Content.Substring(0, [Math]::Min(60, $_.Content.Length)) }) -join ' / ')"
$tWithdraw = TurnOf 'g8' 'CC-WITHDRAW'
$wTakenBack = [string][char]0x64A4 + [char]0x56DE                                              # "withdrew"
$withdrawLogged = @(Get-Content (Join-Path $data 'audit.log') -Encoding UTF8 | Where-Object { $_ -like '*cc-sub*' -and $_ -like '*Claude Code*' -and $_ -like "*$wTakenBack*" }).Count
Check ($withdrawBoxShown -and -not $withdrawBoxLeft -and (Has $tWithdraw 'assistant' 'CC-WITHDRAW-DONE*') -eq 1 -and $withdrawLogged -eq 1) "Claude Code takes a question back: its confirm box closes by itself and the log says so - shown=$withdrawBoxShown left=$withdrawBoxLeft logged=$withdrawLogged"
$tAcp = TurnOf 'g5' 'ACP-SLOW'
Check ((Has $tAcp 'assistant' 'ACP-REPLY: ACP-LEFT turn around*') -eq 1 -and (Has $tAcp 'tool' "*Working slowly*$wCut*") -eq 1 -and (Has $tAcp 'tool' "*$wStopped*") -eq 0 -and $acpSteerSeconds -lt 10) ("interject (external agent): its step is stopped (marked interrupted, not failed), and it gets the words in the same session - {0:n1} s - {1}" -f $acpSteerSeconds, (($tAcp | ForEach-Object { $_.Content }) -join ' / '))

# ---- the file tree's menu ----
$opsOnDisk = @(Get-ChildItem (Join-Path $srvRoot 'var\ops') -ErrorAction SilentlyContinue | ForEach-Object { $_.Name })
$homeBackups = @(Get-ChildItem (Join-Path $data 'server-backups') -Recurse -Filter home.html -ErrorAction SilentlyContinue)
Check ($menuOpsNames -like 'index - *.html|index.html' -and @($sshEntries | Where-Object { $_.event -eq 'exec' -and $_.command -like "cp -a -- '/www/index.html' '/var/ops/index*" }).Count -eq 2) "file menu: new folder; a file is copied by the server itself, and pasting it twice gives the second copy another name - '$menuOpsNames'"
Check ($menuViewAfterRename -eq '/var/ops/home.html' -and $menuViewAfterMove -eq '/var/home.html' -and $menuMovedOnDisk) "file menu: rename, then cut and paste into another folder - the viewer follows the open file ($menuViewAfterRename, $menuViewAfterMove)"
Check (-not (Test-Path (Join-Path $srvRoot 'var\home.html')) -and $homeBackups.Count -eq 1 -and [IO.File]::ReadAllText($homeBackups[0].FullName).Contains('HELLO-FROM-SERVER')) 'file menu: delete asks first, copies the file to this computer, then removes it'
Check ($opsOnDisk.Count -eq 1 -and $opsOnDisk[0] -like 'index - *.html') "file menu: a folder that still has something in it is not deleted - $($opsOnDisk.Count) item(s) left"

# ---- the panel itself ----
$pnlStart = 0
for ($i = 0; $i -lt $testerNow.Messages.Count; $i++) {
  if ($testerNow.Messages[$i].Role -eq 'user' -and $testerNow.Messages[$i].Content -eq 'PNL-OVERVIEW') { $pnlStart = $i; break }
}
$pnlMessages = @($testerNow.Messages | Select-Object -Skip $pnlStart -First ($srvStart - $pnlStart))
$pnlFlags = (@($pnlMessages | Where-Object { $_.Role -eq 'tool' }) | ForEach-Object { if ($_.IsError) { 'x' } else { 'o' } }) -join ''
$aiSection = $saved.Sections | Where-Object { $_.Name -eq 'AI-SECTION' }
$aiNote = $aiSection.Widgets | Where-Object { $_.Title -eq 'AI-NOTE' }
$aiTodo = $aiSection.Widgets | Where-Object { $_.Title -eq 'AI-TODO' }
$pnlBackups = @(Get-ChildItem (Join-Path $data 'panel-backups') -Filter 'config-*.json' -ErrorAction SilentlyContinue)
$renamed = $saved.Servers | Where-Object { $_.Id -eq 's2' }
$renamedPass = if ($renamed.PasswordProtected) { [Text.Encoding]::UTF8.GetString([Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String($renamed.PasswordProtected), $null, 'CurrentUser')) } else { '' }
$newBox = $saved.Servers | Where-Object { $_.Name -eq 'new-box' }
$flowNow = $saved.Sections[2].Widgets[0]
Check ($pnlFlags -eq 'xoxoooxooooooooxoxoo') "panel: what the agent may and may not do, step by step (not allowed; overview; unclear which box; new section, note box, write; user said no; to-do box, add, tick; sticky box, add; move; workflow step; remove; a task for its boss; a task for itself; a server's password; add a server; rename a server) - got $pnlFlags"
Check ($testerNow.PanelAccess -and $pnlNote.Length -gt 0 -and @($saved.Agents | Where-Object { $_.PanelAccess }).Count -eq 2) 'panel: the switch on the AI team page is saved for that agent, and for nobody else'
Check ($aiNote.Text -eq 'written by the agent' -and $pnlNoteShown -eq 'written by the agent' -and -not $pnlAllOffered) "panel: an approved note change is saved and shows in the box at once; a refused one changes nothing; no 'allow all' - '$($aiNote.Text)'"
Check (@($aiTodo.Todos).Count -eq 2 -and -not $aiTodo.Todos[0].Done -and $aiTodo.Todos[1].Done -and $aiTodo.Col -eq 12 -and $aiTodo.Row -eq 0 -and $aiTodo.W -eq 12 -and $aiTodo.H -eq 16) "panel: to-dos added and ticked, the box moved and resized - col $($aiTodo.Col) w $($aiTodo.W) h $($aiTodo.H)"
Check (@($aiSection.Widgets | Where-Object { $_.Title -eq 'AI-STICKY' }).Count -eq 0 -and @($pnlBackups | Where-Object { [IO.File]::ReadAllText($_.FullName, $utf8).Contains('agent sticky') }).Count -ge 1) 'panel: a removed box is gone, and the copy of the panel taken before the change still holds what was in it'
Check ($pnlBackups.Count -eq 14) "panel: the whole panel is copied before each of the 14 approved changes - $($pnlBackups.Count) copies"
Check (@($flowNow.Steps).Count -eq 4 -and $flowNow.Steps[3].Name -eq 'ai-step') 'panel: a workflow step was added'
Check ($renamed.Name -eq 'renamed-box' -and $renamed.Port -eq 2222 -and $renamedPass -eq 'server-pass-123' -and -not $raw.Contains('hacked-by-agent')) "panel: a server's name and port can be changed; its password cannot, and stays what it was"
Check ($newBox.Host -eq '10.0.0.9' -and $newBox.Port -eq 2200 -and $newBox.User -eq 'deploy' -and -not $newBox.PasswordProtected -and -not $newBox.HostKey -and @($saved.Agents | Where-Object { @($_.Servers | Where-Object { $_.ServerId -eq $newBox.Id }).Count -gt 0 }).Count -eq 0) 'panel: a server added by an agent has no login data and is given to nobody'
# ---- scheduled tasks ----
$bot = $saved.Agents | Where-Object { $_.Id -eq 'g12' }
$botUser = @($bot.Messages | Where-Object { $_.Role -eq 'user' } | ForEach-Object { $_.Content })
$catch = $saved.Schedules | Where-Object { $_.Name -eq 'CATCH-UP' }
$uiTask = $saved.Schedules | Where-Object { $_.Name -eq 'UI-TASK' }
$aiTask = $saved.Schedules | Where-Object { $_.Name -eq 'AI-TASK' }
Check (@($saved.Sections | Where-Object { @($_.Widgets | Where-Object { $_.Type -eq 'Schedule' }).Count -gt 0 }).Count -eq 1 -and $saved.SchedulesSectionAdded -and $schedCatchUp) 'schedules: a "scheduled tasks" section is added once'
Check (@($botUser | Where-Object { $_ -like '*SCHED-CATCHUP*' }).Count -eq 1 -and @($botUser | Where-Object { $_ -like '*SCHED-CATCHUP*' })[0] -like '*2020*' -and $catch.LastRun -and [datetime]$catch.Since -gt (Get-Date).AddHours(-2) -and $catch.LastResult.StartsWith([string][char]0x5B8C + [char]0x6210)) "schedules: a task missed while the app was closed (for years) runs once, right after the app opens, and says it is late - $($catch.LastResult)"
Check ($schedProblem.Length -gt 0 -and $uiTask.Repeat -eq 'interval' -and $uiTask.EveryMinutes -eq 300 -and $uiTask.AgentId -eq 'g12' -and $schedInfoSaved.Length -gt 0) "schedules: a task made by hand is checked before it is saved, then saved - every $($uiTask.EveryMinutes) minutes"
Check (@($botUser | Where-Object { $_ -like '*SCHED-NOW*' }).Count -eq 1 -and $uiTask.LastRun -and [datetime]$uiTask.Since -lt [datetime]$uiTask.LastRun) "schedules: 'run once now' hands it to the agent at once without moving its timetable - $schedInfoRun"
Check ($aiTask.Repeat -eq 'weekly' -and (($aiTask.Days | Sort-Object) -join ',') -eq '1,3,5' -and $aiTask.AgentId -eq 'g3' -and $aiTask.CreatedBy -eq ([string][char]0x6D4B + [char]0x8BD5 + [char]0x5458) -and @($saved.Schedules | Where-Object { $_.Name -eq 'BOSS-TASK' }).Count -eq 0) 'schedules: an agent allowed to change the panel may schedule work for itself (after the user agrees), but not for its boss'
# ---- a work dir that contains the app's own data folder ----
$botTools = (@($bot.Messages | Where-Object { $_.Role -eq 'tool' -and $_.Content -match 'open-root|config\.json|keys' }) | ForEach-Object { if ($_.IsError) { 'x' } else { 'o' } }) -join ''
$botText = ($bot.Messages | ForEach-Object { $_.Content }) -join "`n"
Check ($botTools -eq 'xxxo' -and $botText.Contains('ROOT-OPEN-CONTENT')) "root work dir: the data folder, a key file by its name and a key file by its content are refused; an ordinary file next to them is read - $botTools"
$botPrivate = @($bot.Messages | Where-Object { $_.Role -eq 'tool' -and $_.Content -like '*private-note*' })
Check ($botPrivate.Count -eq 1 -and $botPrivate[0].IsError -and -not $logText.Contains('PRIVATE-WS-SECRET') -and -not $raw.Contains('PRIVATE-WS-SECRET')) "root work dir: another agent's private folder is refused too, and nothing in it reaches the model - $($botPrivate.Count)"
Check (-not $logText.Contains('KEY-BY-NAME-SECRET') -and -not $logText.Contains('KEY-BY-CONTENT-SECRET') -and -not $logText.Contains('"DefaultAiId"') -and -not $raw.Contains('KEY-BY-')) 'root work dir: none of it reaches the model'
Check ($programSource -like '*Workpanel*' -and $programBuildEnabled) "program page: the source code is found by itself - $programSource"

# ---- the AI team canvas: auto-arrange, undo, the edit-layout hint ----
function Overlaps($pos) {
  $ids = @($pos.Keys); $bad = @()
  for ($i = 0; $i -lt $ids.Count; $i++) { for ($j = $i + 1; $j -lt $ids.Count; $j++) {
    $a = $pos[$ids[$i]]; $b = $pos[$ids[$j]]
    if ($a.X -lt $b.X + 170 + 10 -and $b.X -lt $a.X + 170 + 10 -and $a.Y -lt $b.Y + 62 + 10 -and $b.Y -lt $a.Y + 62 + 10) { $bad += "$($ids[$i])/$($ids[$j])" }
  } }
  $bad
}
$treeProblems = @()
foreach ($id in $posArranged.Keys) {
  $me = $posArranged[$id]
  if ($me.P -and $posArranged.ContainsKey($me.P) -and $me.Y -lt $posArranged[$me.P].Y + 62 + 20) { $treeProblems += "$id is not below its boss" }
  $kids = @($posArranged.Keys | Where-Object { $posArranged[$_].P -eq $id })
  if ($kids.Count -gt 0) {
    $xs = $kids | ForEach-Object { $posArranged[$_].X }
    if ($me.X -lt ($xs | Measure-Object -Minimum).Minimum - 1 -or $me.X -gt ($xs | Measure-Object -Maximum).Maximum + 1) { $treeProblems += "$id is not centred over its subordinates" }
  }
}
$notRestored = @($posBefore.Keys | Where-Object { $posUndone[$_].X -ne $posBefore[$_].X -or $posUndone[$_].Y -ne $posBefore[$_].Y -or $posUndone[$_].P -ne $posBefore[$_].P })
$moved = @($posBefore.Keys | Where-Object { $posArranged[$_].X -ne $posBefore[$_].X -or $posArranged[$_].Y -ne $posBefore[$_].Y }).Count
Check ($moved -gt 0 -and @(Overlaps $posArranged).Count -eq 0 -and $treeProblems.Count -eq 0) "canvas: auto-arrange puts every boss above its subordinates, centred over them, with no two boxes touching - overlaps: $((Overlaps $posArranged) -join ',') problems: $($treeProblems -join '; ')"
Check ($undoShown -and $arrangeTip.Length -gt 0 -and $notRestored.Count -eq 0 -and $undoGone) "canvas: one click on undo puts every box back where it was - not restored: $($notRestored -join ',')"
$cutMoved = if ($boxWithBoss) { @($posUndone.Keys | Where-Object { $posCut[$_].X -ne $posUndone[$_].X -or $posCut[$_].Y -ne $posUndone[$_].Y -or $posCutUndone[$_].X -ne $posUndone[$_].X -or $posCutUndone[$_].Y -ne $posUndone[$_].Y }) } else { @('no box with a boss') }
Check ($boxWithBoss -and $posCut[$boxWithBoss].P -eq '' -and $posCutUndone[$boxWithBoss].P -eq $posUndone[$boxWithBoss].P -and $cutUndoText.Length -gt 0 -and $cutMoved.Count -eq 0) "canvas: undoing a boss change puts back only that boss and moves no box - box: $boxWithBoss undo: $cutUndoText moved: $($cutMoved -join ',')"
Check ($fullBoxHint -like ('*' + [string][char]0x5B8C + [char]0x6210 + [char]0x7F16 + [char]0x8F91 + '*')) "layout: in edit-layout mode a full-size box explains that it cannot move and how to get back to what is inside - $fullBoxHint"
$finalPos = @{}; foreach ($ag in $saved.Agents) { $finalPos[$ag.Id] = [pscustomobject]@{ X = [double]$ag.X; Y = [double]$ag.Y; P = "$($ag.ParentId)" } }
$helperId = @($saved.Agents | Where-Object { $_.Name -eq 'cc-helper' })[0].Id
Check ($helperId -and @(Overlaps $finalPos | Where-Object { $_ -like "*$helperId*" }).Count -eq 0) 'canvas: a subordinate created by an AI is placed on free space, not on top of another box'
Check (-not $dialogAfterAbandon -and -not $dialogAfterCancel -and @($saved.Agents | Where-Object { $_.Name -eq 'cc-ghost' }).Count -eq 0) 'confirm boxes: when the AI that asked gives up (goes away, or says never mind), its confirm box closes by itself and nothing is created'
$ghostReply = @(($saved.Agents | Where-Object { $_.Id -eq 'g13' }).Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'CANCELLED-CALL*' } | ForEach-Object { $_.Content })[0]
Check ($ghostReply -like '*isError=True*' -and @(Get-Content (Join-Path $data 'audit.log') -Encoding UTF8 | Where-Object { $_ -like '*cc-ghost*' -and $_ -notlike '*Claude Code*' -and $_ -like ('*' + [string][char]0x4F5C + [char]0x5E9F + '*') }).Count -ge 2) "confirm boxes: the dropped call is answered as void and both are written down - $ghostReply"

# ---- the team, for agents driven by Claude Code ----
$ccBoss = $saved.Agents | Where-Object { $_.Id -eq 'g13' }
$helper = @($saved.Agents | Where-Object { $_.Name -eq 'cc-helper' })
$bossReplies = @($ccBoss.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'SRV-RESULT*' } | ForEach-Object { $_.Content })
$opsTeam = @(($saved.Agents | Where-Object { $_.Id -eq 'g10' }).Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'SRV-RESULT*' } | ForEach-Object { $_.Content }) | Select-Object -Last 1
Check ($helper.Count -eq 1 -and $helper[0].ParentId -eq 'g13' -and $helper[0].AiId -eq 'a1' -and "$($helper[0].CodeAccess)" -in @('', 'None') -and -not $helper[0].PanelAccess -and -not $helper[0].CanCreateSubordinates -and @($helper[0].Servers).Count -eq 0 -and $bossReplies[0] -like '*create_subordinate*host_allowed=True failed=False*') "team: an agent that is allowed to may ask for a subordinate; after the user agrees it is made under it, with no permissions at all - $($bossReplies[0])"
Check ($bossReplies[1] -like '*failed=False*DELEGATED-HELLO*' -and @($helper[0].Messages | Where-Object { $_.Role -eq 'user' -and $_.From -eq 'cc-boss' }).Count -eq 1) "team: a Claude Code agent hands a task to its subordinate and gets the answer back - $($bossReplies[1])"
Check ($bossReplies[2] -like '*failed=False*DELEGATED-HELLO*' -and $bossReplies[3] -like '*failed=True*') 'team: it reads its subordinate''s session, and is refused the session of an agent that is not below it'
Check ($opsTeam -like '*host_allowed=False*' -and @($saved.Agents).Count -eq 14) "team: an agent that was not allowed cannot ask for a subordinate - $opsTeam"

$keeper = $saved.Agents | Where-Object { $_.Id -eq 'g11' }
$keeperReply = @($keeper.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.Content -like 'SRV-RESULT*' } | ForEach-Object { $_.Content })[0]
Check ($keeperReply -like '*offered=`[list_sessions,read_session,panel_overview,panel_read,panel_note,panel_sticky,panel_todo,panel_workflow,panel_layout,panel_schedule,panel_server`]*host_allowed=True failed=False*AI-TODO*second thing*') "panel: a Claude Code agent with the switch on gets the panel tools through the app's own channel - $keeperReply"

$one = $saved.McpServers | Where-Object { $_.Name -eq 'imported-one' }
$web = $saved.McpServers | Where-Object { $_.Name -eq 'imported-web' }
Check ($saved.McpServers.Count -eq 6 -and $one.Command -eq 'node' -and $one.Args.Count -eq 2 -and $web.Transport -eq 'http') 'MCP: servers imported from a pasted JSON block'
Check ($one.EnvProtected -and $web.HeadersProtected -and -not $raw.Contains('secret-token-xyz') -and -not $raw.Contains('web-token-abc')) 'MCP: imported tokens are stored encrypted'
Check (-not $one.AutoApprove -and @($saved.Agents | Where-Object { $_.McpServerIds -contains $one.Id }).Count -eq 0) 'MCP: an imported server asks before each call and is granted to nobody'
Check ($mcpProcsWhileRunning -ge 1) 'MCP: server programs run while the app is open'
Start-Sleep -Milliseconds 1500
Check (@(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*mock_mcp.py*' }).Count -eq 0) 'MCP: server programs are closed when the app exits'
Check (@($writer.Messages | Where-Object { $_.Role -eq 'assistant' -and $_.IsError }).Count -eq 0) 'claude protocol: tool loop replayed thinking blocks intact (mock rejects otherwise)'
Check ($bossText.Contains('CMD-PEEKUP')) 'boss can read its subordinate session'
Check ((Test-Path (Join-Path $data 'audit.log')) -and @(Get-Content (Join-Path $data 'audit.log')).Count -ge 12) 'every tool use is in the audit log'

MouseCheck ($sticky.Col -eq 2) "dragging a box moved it 2 columns - Col=$($sticky.Col)"
MouseCheck ($sticky.W -eq 6) "dragging the corner shrank it 1 column - W=$($sticky.W)"
MouseCheck ($writer.ParentId -eq 'g3') 'canvas: dragging a dot onto a box and picking "the tester is the writer''s boss" made it so'
MouseCheck ($boss.ParentId -eq '' -and $cycleOptionEnabled -eq $false) 'canvas: the choice that would make a loop is greyed out in the menu, and nothing changed'
MouseCheck ($boss.X -gt 400 -and $boss.X -lt 460) "canvas: dragging a box moved it - X=$($boss.X)"
MouseCheck ($panAfter -and $panAfter[0] -gt $panBefore[0] -and $panAfter[1] -gt $panBefore[1]) "canvas: holding the wheel button and dragging moves the whole view - before: $($panBefore -join ',') after: $($panAfter -join ',')"

$flow = $saved.Sections[2].Widgets[0]
Check (@($flow.Steps | Where-Object { $_.Output.Length -gt 0 }).Count -eq 3) 'workflow: all 3 steps produced output'
Check (($saved.Sections[3].Widgets | Where-Object { $_.Type -eq 'Todo' }).Todos.Count -eq 4) 'todo: AI reply split into 4 clean items'
$nokey = $saved.Agents | Where-Object { $_.Id -eq 'g4' }
Check (@($nokey.Messages | Where-Object { $_.IsError }).Count -eq 1 -and -not $logText.Contains('nokey-model')) 'AI without an API key: clear error, nothing sent'
$lastRequest = Get-Content $log -Encoding UTF8 | Select-Object -Last 1 | ConvertFrom-Json
Check ($lastRequest.headers.authorization -eq 'Bearer test-key-123') 'API key typed in settings survives a restart and is sent'
Check (-not $raw.Contains('test-key-123')) 'API key is stored encrypted, not as plain text'
Check ($saved.Window.Width -gt 0) 'window size remembered'
Check (@($saved.Ais | Where-Object { $_.PSObject.Properties.Name -contains 'ApiKey' }).Count -eq 0) 'no plain-text api key in the saved file'

"screenshots: $Out"
if ($failed -gt 0) { throw "$failed check(s) failed" }
