# UI test for AI-team projects: drives the real Workpanel.exe through UI Automation on a separate,
# invisible desktop (tools\hidden-desktop.ps1) with its own throwaway data folder, then checks what the
# app saved. No AI is called. Keep this file ASCII only (Chinese text is built from char codes).
#
#   powershell -ExecutionPolicy Bypass -File tools\projects-test.ps1 [-Exe path\to\Workpanel.exe]
param(
  [string]$Exe = (Join-Path $PSScriptRoot '..\bin\Release\net8.0-windows\Workpanel.exe'),
  [string]$Out = (Join-Path $env:TEMP 'workpanel-projects-test')
)

$ErrorActionPreference = 'Stop'
if (-not $env:WORKPANEL_TEST_DESKTOP) {
  . (Join-Path $PSScriptRoot 'hidden-desktop.ps1')
  Invoke-OnHiddenDesktop $PSCommandPath "-Exe '$Exe' -Out '$Out'" 900
  exit $script:HiddenExit
}
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class Native {
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint msg, IntPtr w, IntPtr l);
  public static void Close(IntPtr h) { PostMessage(h, 0x0010, IntPtr.Zero, IntPtr.Zero); }
  public static void Command(IntPtr dialog, int id) { PostMessage(dialog, 0x0111, new IntPtr(id), IntPtr.Zero); }
  // a key press posted to one window (never SendInput: that would type into whatever the user has in front)
  public static void Key(IntPtr h, int vk) { PostMessage(h, 0x0100, new IntPtr(vk), new IntPtr(1)); PostMessage(h, 0x0101, new IntPtr(vk), new IntPtr(unchecked((int)0xC0000001))); }
}
"@
$AE = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$Type = [System.Windows.Automation.ControlType]

function TryFind($root, $id) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
  $root.FindFirst($Scope::Descendants, $cond)
}
function Find($root, $id) { $el = TryFind $root $id; if ($null -eq $el) { throw "element not found: $id" }; $el }
function Shown($root, $id) { $el = TryFind $root $id; ($null -ne $el) -and -not $el.Current.IsOffscreen }
function WaitFindAnywhere($id, $timeoutMs = 8000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) { $el = TryFind $w $id; if ($null -ne $el) { return $el } }
    Start-Sleep -Milliseconds 150
  }
  throw "element not found in any window: $id"
}
function AppWindow($process, $timeoutMs = 20000) {
  $cond = New-Object System.Windows.Automation.AndCondition -ArgumentList (,[System.Windows.Automation.Condition[]]@(
    (New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $process.Id)),
    (New-Object System.Windows.Automation.PropertyCondition($AE::FrameworkIdProperty, 'WPF')),
    (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::Window))))
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) { $w = $AE::RootElement.FindFirst($Scope::Children, $cond); if ($null -ne $w) { return $w }; Start-Sleep -Milliseconds 200 }
  throw 'the app window did not appear'
}
function SetText($el, $text) { $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($text) }
function Click($el) { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() }
function Check($ok, $what) { if ($ok) { "PASS  $what" } else { $script:failed++; "FAIL  $what" } }
function NavItems($root) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  (Find $root 'Nav').FindAll($Scope::Children, $cond)
}
function Nav($root, $index) {
  (NavItems $root)[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 900
}
function Items($combo) {
  $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 400
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  $list = @($combo.FindAll($Scope::Descendants, $cond))
  $list
}
function Collapse($combo) { $combo.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse(); Start-Sleep -Milliseconds 300 }
function PickOption($combo, $index) {
  $list = Items $combo
  $list[$index].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Collapse $combo
}
function OptionCount($combo) { $n = (Items $combo).Count; Collapse $combo; $n }
function Chosen($combo) {
  $sel = $combo.GetCurrentPattern([System.Windows.Automation.SelectionPattern]::Pattern).Current.GetSelection()
  if ($sel.Count -gt 0) { $sel[0].Current.Name } else { '' }
}
function NavIndex($root) {
  $i = 0
  foreach ($item in (NavItems $root)) {
    if ($item.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected) { return $i }
    $i++
  }
  -1
}
function MessageBoxAnswer($id, $timeoutMs = 10000) {     # 1 = OK, 2 = Cancel
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
  $boxCond = New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, '#32770')
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      $box = if ($w.Current.ClassName -eq '#32770') { $w } else { $w.FindFirst($Scope::Descendants, $boxCond) }
      if ($null -ne $box) { [Native]::Command([IntPtr]$box.Current.NativeWindowHandle, $id); Start-Sleep -Milliseconds 900; return $true }
    }
    Start-Sleep -Milliseconds 200
  }
  $false
}
function Saved { Get-Content (Join-Path $data 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json }
function AgentNamed($cfg, $name) { $cfg.Agents | Where-Object { $_.Name -eq $name } | Select-Object -First 1 }
function ProjNamed($cfg, $name) { $cfg.Projects | Where-Object { $_.Name -eq $name } | Select-Object -First 1 }
function SectionIndex($cfg, $projectId) { $i = 0; foreach ($s in $cfg.Sections) { if ($s.ProjectId -eq $projectId) { return $i }; $i++ }; -1 }
function Pick($root, $agentId) { Click (Find $root "Agent_$agentId"); Start-Sleep -Milliseconds 700 }

$failed = 0
if (Test-Path $Out) { Remove-Item $Out -Recurse -Force }
$data = Join-Path $Out 'data'
$work = Join-Path $Out 'work'
New-Item -ItemType Directory -Force $data, $work | Out-Null
$utf8 = New-Object System.Text.UTF8Encoding($false)
# three agents at the top level: a boss with two subordinates, and one more on its own
$config = @{
  Version = 2; DefaultAiId = 'a1'; ShowThinking = $true
  Ais = @(@{ Id = 'a1'; Name = 'mock'; Protocol = 'openai'; BaseUrl = 'http://127.0.0.1:18799/v1'; Model = 'm'; Enabled = $true; SupportsTools = $true })
  Agents = @(
    @{ Id = 'boss'; Name = 'Boss'; AiId = 'a1'; ParentId = ''; X = 300; Y = 40 },
    @{ Id = 'w1'; Name = 'Writer'; AiId = 'a1'; ParentId = 'boss'; X = 200; Y = 170 },
    @{ Id = 'w2'; Name = 'Tester'; AiId = 'a1'; ParentId = 'boss'; X = 420; Y = 170 },
    @{ Id = 'solo'; Name = 'Solo'; AiId = 'a1'; ParentId = ''; X = 700; Y = 40 }
  )
} | ConvertTo-Json -Depth 6
[IO.File]::WriteAllText((Join-Path $data 'config.json'), $config, $utf8)
$env:WORKPANEL_DATA = $data
$log = Join-Path $Out 'requests.log'
$server = Start-Process python -ArgumentList "`"$PSScriptRoot\mock_server.py`"", '18799', "`"$log`"" -PassThru -WindowStyle Hidden
# Chinese words the checks look for, built from char codes (this file stays ASCII)
function Word([int[]]$codes) { -join ($codes | ForEach-Object { [char]$_ }) }
$wReminder = Word 0x5DE5, 0x4F5C, 0x53F0, 0x63D0, 0x9192          # "workbench reminds"
$wHalted = Word 0x5DF2, 0x505C, 0x4E0B, 0x6765                     # "has stopped (to ask you)"
$wSentBack = Word 0x6253, 0x56DE, 0x91CD, 0x505A                   # "sent back, redo"
$wSub = Word 0x5C0F, 0x9879, 0x76EE                                # "sub-project"
$wTop = Word 0x6700, 0x4E0A, 0x5C42                                # "top level"
function Said($agentName, $like) {
  $a = AgentNamed (Saved) $agentName
  @($a.Messages | Where-Object { $_.Content -like $like }).Count
}
function WaitSaid($agentName, $like, $seconds = 60) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) { if ((Said $agentName $like) -gt 0) { return $true }; Start-Sleep -Milliseconds 700 }
  $false
}
function Say($root, $text) { SetText (Find $root 'Input') $text; Click (Find $root 'SendBtn') }

$app = Start-Process $Exe -PassThru
try {
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $navBefore = (NavItems $root).Count

  # ---- 1. no projects yet: the team chart looks as before ----
  Nav $root 1
  Check (-not (Shown $root 'ScopeBanner')) 'no projects: no banner above the team chart'
  Check ((Shown $root 'Agent_boss') -and (Shown $root 'Agent_solo')) 'no projects: every agent is on the chart'
  Check ((Shown $root 'TeamBox') -and (Shown $root 'AddProjectBtn')) 'team bar: the team switcher and the new-project button are above the chart'
  Check ((OptionCount (Find $root 'TeamBox')) -eq 1) 'team bar: with no projects it lists only the top-level team'

  # ---- 2. the director: picked in "team settings", only after the user says OK ----
  Click (Find $root 'ScopeBtn'); Start-Sleep -Milliseconds 600
  PickOption (Find $root 'DirectorBox') 1                     # (none), Boss, Writer, Tester, Solo
  Check (MessageBoxAnswer 2) 'director: asked first (answered Cancel)'
  Check ((Saved).DirectorId -in @($null, '')) 'director: Cancel changes nothing'
  PickOption (Find $root 'DirectorBox') 1
  [void](MessageBoxAnswer 1)
  $cfg = Saved
  Check ($cfg.DirectorId -eq 'boss') 'director: OK makes Boss the director'

  # ---- 3. a project with a new lead, from the side bar's "add section" ----
  $alphaDir = Join-Path $work 'alpha'
  Click (Find $root 'AddBtn')
  $types = WaitFindAnywhere 'TypeList'
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  $all = @($types.FindAll($Scope::Children, $cond))
  $all[$all.Count - 1].GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Click (WaitFindAnywhere 'OkBtn'); Start-Sleep -Milliseconds 900
  SetText (WaitFindAnywhere 'ProjName') 'Alpha'
  SetText (WaitFindAnywhere 'ProjFolder') $alphaDir
  SetText (WaitFindAnywhere 'ProjLeadName') 'AlphaLead'
  Click (WaitFindAnywhere 'ProjOk'); Start-Sleep -Milliseconds 600
  Check (MessageBoxAnswer 1) 'new project: asked whether to create the missing folder'
  Start-Sleep -Milliseconds 800
  $cfg = Saved
  $alpha = ProjNamed $cfg 'Alpha'
  $alphaLead = AgentNamed $cfg 'AlphaLead'
  Check ($null -ne $alpha -and $null -ne $alphaLead) 'new project: saved with its new lead'
  Check ($alpha.LeadId -eq $alphaLead.Id -and $alphaLead.ProjectId -eq $alpha.Id) 'new project: the lead belongs to it'
  Check ($alphaLead.ParentId -eq 'boss') 'new project: its lead reports to the director'
  Check ($alphaLead.WorkDir -eq $alphaDir -and (Test-Path $alphaDir)) 'new project: the folder was made and is the lead''s work folder'
  $noRights = ($alphaLead.CodeAccess -in @($null, 'None')) -and -not $alphaLead.AllowCommands -and -not $alphaLead.FullLocal -and
              -not $alphaLead.PanelAccess -and -not $alphaLead.EditorAccess -and -not $alphaLead.CanCreateSubordinates
  Check $noRights 'new project: the new lead has no permissions at all'
  $alphaIdx = SectionIndex $cfg $alpha.Id
  Check ($alphaIdx -eq $cfg.Sections.Count - 1 -and (NavItems $root).Count -eq $navBefore + 1) 'new project: its own section at the end of the side bar'
  Check ((Shown $root "Agent_$($alphaLead.Id)") -and -not (Shown $root 'Agent_boss')) 'project chart: shows its lead, not the director'
  Check (Shown $root 'ScopeBanner') 'project chart: the grey line says who it reports to'
  Check ((Chosen (Find $root 'TeamBox')) -like '*Alpha*') 'team bar: on the project chart it shows the project'
  Check ((Find $root 'AddProjectBtn').Current.Name -like "*$wSub*") 'team bar: in a project the button makes a sub-project'
  # switch teams from the bar above the chart: up to the top-level team, then back into Alpha
  PickOption (Find $root 'TeamBox') 0; Start-Sleep -Milliseconds 900
  Check ((NavIndex $root) -eq 1 -and (Shown $root 'Agent_boss') -and (Shown $root 'Agent_solo')) 'team bar: picking the top-level team opens it'
  Check ((Chosen (Find $root 'TeamBox')) -like "*$wTop*" -and (OptionCount (Find $root 'TeamBox')) -eq 2) 'team bar: the top-level chart lists itself and Alpha'
  PickOption (Find $root 'TeamBox') 1; Start-Sleep -Milliseconds 900
  Check ((NavIndex $root) -eq $alphaIdx -and (Shown $root "Agent_$($alphaLead.Id)") -and -not (Shown $root 'Agent_boss')) 'team bar: picking Alpha opens its team'
  # the arrow key on the closed box only opens the list; it does not jump to another team straight away
  (Find $root 'TeamBox').SetFocus(); Start-Sleep -Milliseconds 400
  [Native]::Key([IntPtr]$root.Current.NativeWindowHandle, 0x26); Start-Sleep -Milliseconds 900      # Up
  $teamBox = Find $root 'TeamBox'
  $opened = $teamBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Current.ExpandCollapseState -eq 'Expanded'
  Check ((NavIndex $root) -eq $alphaIdx -and $opened -and (Chosen $teamBox) -like '*Alpha*') 'team bar: an arrow key opens the list instead of switching teams'
  Collapse $teamBox; Start-Sleep -Milliseconds 400
  Check ((NavIndex $root) -eq $alphaIdx) 'team bar: closing the list without picking stays on the same team'

  # ---- 4. a new agent in the project chart: in the project, under the lead, folder filled in, no rights ----
  Click (Find $root 'NewBtn'); Start-Sleep -Milliseconds 900
  $cfg = Saved
  $member = $cfg.Agents | Where-Object { $_.ProjectId -eq $alpha.Id -and $_.Id -ne $alphaLead.Id } | Select-Object -First 1
  Check ($null -ne $member -and $member.ParentId -eq $alphaLead.Id -and $member.WorkDir -eq $alphaDir) 'new member: in the project, under its lead, project folder as work folder'
  Check ($member.CodeAccess -in @($null, 'None') -and -not $member.AllowCommands) 'new member: no permissions'
  # its "superior" list offers only people of the same project
  # (a list item's name is the text of its choice, e.g. "ParentChoice { Id = ..., Name = AlphaLead }")
  $parents = @((Items (Find $root 'ParentBox')) | ForEach-Object { $_.Current.Name }); Collapse (Find $root 'ParentBox')
  $offered = @($parents | Where-Object { $_ -match 'AlphaLead' }).Count -eq 1 -and @($parents | Where-Object { $_ -match '\bBoss\b|\bSolo\b|\bWriter\b' }).Count -eq 0
  Check $offered "new member: superior can only be someone in the same project ($($parents -join ' | '))"
  # names must be unique: a duplicate is put back
  (Find $root 'NameBox').SetFocus()
  SetText (Find $root 'NameBox') 'Writer'
  (Find $root 'DirBox').SetFocus(); Start-Sleep -Milliseconds 500    # leaving the name box checks the name
  Click (Find $root 'ArrangeBtn'); Start-Sleep -Milliseconds 800     # (arranging saves the settings)
  Check ((Saved | ForEach-Object { ($_.Agents | Where-Object { $_.Id -eq $member.Id }).Name }) -ne 'Writer') 'names: a duplicate name is put back'

  # ---- 5. a sub-project from the button above Alpha's chart: inside Alpha's folder, right after it in the side bar ----
  Click (Find $root 'AddProjectBtn')
  Check ((Chosen (WaitFindAnywhere 'ProjParent')) -like '*Alpha*') 'team bar: the new project goes inside Alpha unless changed'
  SetText (WaitFindAnywhere 'ProjName') 'Beta'
  Start-Sleep -Milliseconds 300
  $suggested = (WaitFindAnywhere 'ProjFolder').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
  SetText (WaitFindAnywhere 'ProjLeadName') 'BetaLead'
  Click (WaitFindAnywhere 'ProjOk'); Start-Sleep -Milliseconds 600
  [void](MessageBoxAnswer 1)                                           # create the folder
  Start-Sleep -Milliseconds 800
  $cfg = Saved
  $beta = ProjNamed $cfg 'Beta'
  $betaLead = AgentNamed $cfg 'BetaLead'
  Check ($suggested -eq (Join-Path $alphaDir 'Beta')) 'sub-project: folder suggested inside the parent''s'
  Check ($beta.ParentProjectId -eq $alpha.Id -and $betaLead.ParentId -eq $alphaLead.Id) 'sub-project: its lead reports to the parent''s lead'
  Check ((SectionIndex $cfg $beta.Id) -eq (SectionIndex $cfg $alpha.Id) + 1) 'sub-project: its section sits right below the parent''s'

  # ---- 6. move an agent from the top level into Alpha (with its consent box) ----
  Nav $root 1
  Pick $root 'solo'
  PickOption (Find $root 'ProjectBox') 1                               # (none), Alpha, Alpha > Beta
  Check (MessageBoxAnswer 1) 'move agent: asked first'
  $cfg = Saved
  $solo = AgentNamed $cfg 'Solo'
  Check ($solo.ProjectId -eq $alpha.Id -and $solo.ParentId -eq $alphaLead.Id) 'move agent: now in Alpha, under its lead'
  Check (-not (Shown $root 'Agent_solo')) 'move agent: gone from the top-level chart'
  # a lead cannot be moved on its own, nor deleted
  Check ($null -eq (TryFind $root "Agent_$($betaLead.Id)")) 'top-level chart: a sub-project lead is not shown here'

  # ---- 7. move Beta out to the top level, then back in ----
  Nav $root (SectionIndex (Saved) $beta.Id)
  Click (Find $root 'ScopeBtn'); Start-Sleep -Milliseconds 600
  $places = (Items (Find $root 'ParentProjectBox')) | ForEach-Object { $_.Current.Name }; Collapse (Find $root 'ParentProjectBox')
  Check ($places.Count -eq 2) 'move project: offers the top level and Alpha, not itself'
  PickOption (Find $root 'ParentProjectBox') 0
  Check (MessageBoxAnswer 1) 'move project: asked first'
  $cfg = Saved
  Check (((ProjNamed $cfg 'Beta').ParentProjectId -in @($null, '')) -and ((AgentNamed $cfg 'BetaLead').ParentId -eq 'boss')) 'move project out: its lead now reports to the director'
  Check ((SectionIndex $cfg $beta.Id) -eq $cfg.Sections.Count - 1) 'move project out: its section moved to the end'

  # ---- 8. deleting: a lead cannot be deleted; deleting Alpha sends its people back to the top level ----
  Nav $root (SectionIndex (Saved) $alpha.Id)
  Pick $root $alphaLead.Id
  $del = $root.FindFirst($Scope::Descendants, (New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, ([string][char]0x5220 + [char]0x9664 + [char]0x8FD9 + [char]0x4E2A + [char]0x4E3B + [char]0x4F53))))
  Click $del; Start-Sleep -Milliseconds 700
  Check ($null -ne (AgentNamed (Saved) 'AlphaLead')) 'delete: a project lead cannot be deleted directly'
  Click (Find $root 'DeleteBtn')                                       # "delete project..." at the top right
  Check (MessageBoxAnswer 1) 'delete project: asked first'
  Start-Sleep -Milliseconds 800
  $cfg = Saved
  Check ($null -eq (ProjNamed $cfg 'Alpha') -and (SectionIndex $cfg $alpha.Id) -eq -1) 'delete project: project and section gone'
  $back = @($cfg.Agents | Where-Object { $_.Name -in @('AlphaLead', 'Solo') -and $_.ProjectId -in @($null, '') }).Count
  Check ($back -eq 2) 'delete project: its people are back at the top level, sessions kept'
  Check ($cfg.Agents.Count -eq 7) 'delete project: no agent was deleted'

  # ---- 10. the boss reviews: send back twice, then accept ----
  Nav $root 0                                                          # the overview: it has the chat box
  PickOption (Find $root 'AgentBox') 0                                 # Boss
  Say $root 'REVIEW-BACK2:Writer'
  Check (WaitSaid 'Boss' '*REVIEW-BACK2-DONE backs=2*' 90) 'review: the boss sent the report back twice, then finished'
  $writerUser = @((AgentNamed (Saved) 'Writer').Messages | Where-Object { $_.Role -eq 'user' -and $_.From -eq 'Boss' }).Count
  Check ($writerUser -eq 3) "review: the writer got the task and two send-backs ($writerUser)"
  $backs = @((AgentNamed (Saved) 'Writer').Messages | Where-Object { $_.Role -eq 'user' -and $_.Content -like "*$wSentBack*" -and $_.Content -like '*PROBLEM-*' }).Count
  Check ($backs -eq 2) "review: each send-back says what is wrong ($backs)"
  Check ((Said 'Writer' ([string][char]0x2713 + '*')) -ge 1) 'review: the writer is told its work was accepted'

  # ---- 11. a boss that tries to finish without reviewing is reminded ----
  Say $root 'REVIEW-LAZY:Tester'
  Check (WaitSaid 'Boss' '*REVIEW-LAZY-DONE nudged=True*' 90) 'review: reminded once, then it accepted and finished'
  Check ((Said 'Boss' "*$wReminder*") -ge 1) 'review: the reminder is shown in the chat'

  # ---- 12. the limit: at most 1 send-back, then the whole thing stops and waits for the user ----
  Nav $root 1
  Click (Find $root 'ScopeBtn'); Start-Sleep -Milliseconds 600
  PickOption (Find $root 'SendBackBox') 1                              # 0, 1, 2, ... times: "1"
  Check ((Saved).SendBackLimit -eq 1) 'review limit: saved'
  Nav $root 0
  $before = @((AgentNamed (Saved) 'Writer').Messages | Where-Object { $_.Role -eq 'user' }).Count
  Say $root 'REVIEW-LOOP:Writer'
  Check (WaitSaid 'Boss' "*$wHalted*" 90) 'review limit: the boss stopped and says why'
  $after = @((AgentNamed (Saved) 'Writer').Messages | Where-Object { $_.Role -eq 'user' }).Count
  Check ($after - $before -eq 2) "review limit: the writer got the task and exactly one send-back ($($after - $before))"
  Start-Sleep -Seconds 2
  Check ((Find $root 'SendBtn').Current.IsEnabled) 'review limit: the chat box is ready again'

  # ---- 9. restart: everything loads again, nothing broken ----
  [Native]::Close([IntPtr]$root.Current.NativeWindowHandle)
  [void]$app.WaitForExit(20000)
  $app = Start-Process $Exe -PassThru
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  $cfg = Saved
  Check (-not (Test-Path (Join-Path $data 'config.json.broken'))) 'restart: the settings file still loads'
  Check ((ProjNamed $cfg 'Beta') -ne $null -and (SectionIndex $cfg $beta.Id) -ge 0) 'restart: the project and its section are still there'
  Check (Test-Path (Join-Path $data 'config.before-projects.json')) 'a copy of the settings from before the first project was kept'
}
finally {
  try { if (-not $server.HasExited) { $server.Kill() } } catch { }
  if (-not $app.HasExited) {
    try { [Native]::Close([IntPtr](AppWindow $app 3000).Current.NativeWindowHandle) } catch { }
    if (-not $app.WaitForExit(20000)) { $app.Kill() }
  }
}
"failed: $failed"
exit $failed
