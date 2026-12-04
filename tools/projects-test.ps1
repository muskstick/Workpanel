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
function Pick($root, $agentId) { Click (Find $root "Agent_$agentId"); Start-Sleep -Milliseconds 700 }
# the right-click menu of a box on the chart ("expand" through UI Automation opens it), its sub-menus and items
function Menu($root, $agentId) {
  (Find $root "Agent_$agentId").GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
  Start-Sleep -Milliseconds 700
}
function MenuOpen($id) { (WaitFindAnywhere $id).GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand(); Start-Sleep -Milliseconds 500 }
function MenuClick($id) { Click (WaitFindAnywhere $id); Start-Sleep -Milliseconds 900 }
function CloseMenu {
  $e = WaitFindAnywhere 'MenuTitle' 3000
  $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  while ($null -ne $e -and $e.Current.NativeWindowHandle -eq 0) { $e = $walker.GetParent($e) }
  if ($null -ne $e) { [Native]::Key([IntPtr]$e.Current.NativeWindowHandle, 0x1B) }      # Escape
  Start-Sleep -Milliseconds 500
}
# the side bar's right-click menu: a closed menu can stay findable for a while, so only what is on screen counts
function VisibleAnywhere($id, $timeoutMs = 3000) {
  $pidCond = New-Object System.Windows.Automation.PropertyCondition($AE::ProcessIdProperty, $script:app.Id)
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::AutomationIdProperty, $id)
  $deadline = (Get-Date).AddMilliseconds($timeoutMs)
  while ((Get-Date) -lt $deadline) {
    foreach ($w in $AE::RootElement.FindAll($Scope::Children, $pidCond)) {
      foreach ($el in $w.FindAll($Scope::Descendants, $cond)) { if (-not $el.Current.IsOffscreen) { return $el } }
    }
    Start-Sleep -Milliseconds 150
  }
  $null
}
# select a side bar item and give it the keyboard (keys posted to the window then reach it)
function FocusNav($root, $index) {
  $item = (NavItems $root)[$index]
  $item.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select(); Start-Sleep -Milliseconds 700
  try { $root.SetFocus(); $item.SetFocus() } catch {}
  Start-Sleep -Milliseconds 400
}
# opens the right-click menu with the menu key: the same code as a right-click. (Posted mouse clicks are not
# used: on this invisible desktop the app ignores them unless its window is in front, and it often is not.)
function SectionMenu($root, $index) {
  FocusNav $root $index
  [Native]::Key([IntPtr]$root.Current.NativeWindowHandle, 0x5D)                    # the menu key
  Start-Sleep -Milliseconds 1000
}
function SectionMenuLooks {          # name of the delete item, and whether "new sub-project" is there
  $del = VisibleAnywhere 'SectionMenuDelete'
  $sub = VisibleAnywhere 'SectionMenuNewSub' 500
  @($(if ($del) { $del.Current.Name } else { '' }), ($null -ne $sub))
}
function CloseSectionMenu { $m = VisibleAnywhere 'SectionMenuRename' 1500; if ($m) { Click $m; Start-Sleep -Milliseconds 800 } }    # "rename" only puts the cursor in the title
# click a row of the project table: the team boxes of this section switch to that team right here
function ShowTeamRow($root, $projectId) {
  $id = if ($projectId) { "ProjRow_$projectId" } else { 'ProjRow_top' }
  (Find $root $id).GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
  Start-Sleep -Milliseconds 1200
}
function NoProjectSections($cfg) { @($cfg.Sections | Where-Object { $_.ProjectId }).Count -eq 0 }
function AgentById($cfg, $id) { $cfg.Agents | Where-Object { $_.Id -eq $id } | Select-Object -First 1 }
function Rows($root) {
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  @((Find $root 'ProjectTable').FindAll($Scope::Children, $cond))
}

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
$wDelSection = Word 0x5220, 0x9664, 0x680F, 0x76EE                 # "delete section"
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
  Check ((Shown $root 'ProjectTable') -and (Shown $root 'OrgScroll') -and (Shown $root 'AgentPick')) 'team boxes: the AI team section has a project table, the hierarchy and a details box'
  Check ((Shown $root 'TeamBox') -and (Shown $root 'NewProjectBtn')) 'team boxes: the team switcher is above the chart, the new-project button in the project table'
  Check ((OptionCount (Find $root 'TeamBox')) -eq 1) 'team bar: with no projects it lists only the top-level team'
  Check ((Rows $root).Count -eq 1 -and (Shown $root 'DirectorBox')) 'project table: with no projects only the top-level team, its director below'
  Pick $root 'w1'
  Check ((Find $root 'NameBox').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value -eq 'Writer') 'details box: shows the box picked in the hierarchy'

  # ---- 2. the director: picked in the project table, only after the user says OK ----
  PickOption (Find $root 'DirectorBox') 1                     # (none), Boss, Writer, Tester, Solo
  Check (MessageBoxAnswer 2) 'director: asked first (answered Cancel)'
  Check ((Saved).DirectorId -in @($null, '')) 'director: Cancel changes nothing'
  PickOption (Find $root 'DirectorBox') 1
  [void](MessageBoxAnswer 1)
  $cfg = Saved
  Check ($cfg.DirectorId -eq 'boss') 'director: OK makes Boss the director'
  # the three boxes are saved so that an older version still reads the file: all as "Org", the part on the side
  $parts = @($cfg.Sections[1].Widgets | ForEach-Object { "$($_.Type)/$($_.OrgPart)" }) -join ','
  Check ($parts -eq 'Org/Projects,Org/,Org/Detail' -and $cfg.TeamSplit) "team boxes: saved as three team boxes an older version can read ($parts)"

  # ---- 3. a project with a new lead, from the project table (projects never get a side bar section) ----
  $alphaDir = Join-Path $work 'alpha'
  $typesOffered = @()
  Click (Find $root 'AddBtn')
  $types = WaitFindAnywhere 'TypeList'
  $cond = New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $Type::ListItem)
  $typesOffered = @($types.FindAll($Scope::Children, $cond))
  # close just the dialog: walk up from its list to its own window (UI Automation shows the dialog inside the main window)
  $addDialog = $types; $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  while ($addDialog.Current.ControlType -ne $Type::Window) { $addDialog = $walker.GetParent($addDialog) }
  [Native]::Close([IntPtr]$addDialog.Current.NativeWindowHandle); Start-Sleep -Milliseconds 800
  Check ($typesOffered.Count -eq 7) "add section: no project type any more, projects are made in the project table ($($typesOffered.Count) types)"
  Click (Find $root 'NewProjectBtn')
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
  Check ((NavItems $root).Count -eq $navBefore -and (NavIndex $root) -eq 1 -and (NoProjectSections $cfg)) 'new project: no side bar section was added, still in the AI team section'
  Check ((Shown $root "Agent_$($alphaLead.Id)") -and -not (Shown $root 'Agent_boss')) 'project chart: the boxes switched to the new project right here (its lead, not the director)'
  Check (Shown $root 'ScopeBanner') 'project chart: the grey line says who it reports to'
  Check ((Chosen (Find $root 'TeamBox')) -like '*Alpha*') 'team bar: on the project chart it shows the project'
  Check ((Find $root 'NewSubProjectBtn').Current.IsEnabled -and (Rows $root).Count -eq 2 -and (Shown $root 'ProjFolderBox')) 'project table: the shown project is picked, its settings below'
  # switch teams from the bar above the chart: up to the top-level team, then back into Alpha - all in this section
  PickOption (Find $root 'TeamBox') 0; Start-Sleep -Milliseconds 900
  Check ((NavIndex $root) -eq 1 -and (Shown $root 'Agent_boss') -and (Shown $root 'Agent_solo')) 'team bar: picking the top-level team shows it right here'
  Check ((Chosen (Find $root 'TeamBox')) -like "*$wTop*" -and (OptionCount (Find $root 'TeamBox')) -eq 2) 'team bar: the top-level chart lists itself and Alpha'
  PickOption (Find $root 'TeamBox') 1; Start-Sleep -Milliseconds 900
  Check ((NavIndex $root) -eq 1 -and (Shown $root "Agent_$($alphaLead.Id)") -and -not (Shown $root 'Agent_boss')) 'team bar: picking Alpha shows its team right here'
  # the project table does the same: click a row, the hierarchy and details switch to that team
  ShowTeamRow $root ''
  Check ((NavIndex $root) -eq 1 -and (Shown $root 'Agent_boss') -and (Chosen (Find $root 'TeamBox')) -like "*$wTop*" -and (Shown $root 'DirectorBox')) 'project table: clicking the top-level row shows that team here, its director below'
  ShowTeamRow $root $alpha.Id
  Check ((NavIndex $root) -eq 1 -and (Shown $root "Agent_$($alphaLead.Id)") -and (Chosen (Find $root 'TeamBox')) -like '*Alpha*' -and (Shown $root 'ProjFolderBox')) 'project table: clicking Alpha shows its team here, its settings below'
  # the arrow key on the closed box only opens the list; it does not jump to another team straight away
  (Find $root 'TeamBox').SetFocus(); Start-Sleep -Milliseconds 400
  [Native]::Key([IntPtr]$root.Current.NativeWindowHandle, 0x26); Start-Sleep -Milliseconds 900      # Up
  $teamBox = Find $root 'TeamBox'
  $opened = $teamBox.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Current.ExpandCollapseState -eq 'Expanded'
  Check ($opened -and (Chosen $teamBox) -like '*Alpha*') 'team bar: an arrow key opens the list instead of switching teams'
  Collapse $teamBox; Start-Sleep -Milliseconds 400
  Check ((Shown $root "Agent_$($alphaLead.Id)") -and (Chosen (Find $root 'TeamBox')) -like '*Alpha*') 'team bar: closing the list without picking stays on the same team'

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

  # ---- 5. a sub-project from the project table while Alpha is shown: inside Alpha's folder, shown right away ----
  Click (Find $root 'NewSubProjectBtn')
  Check ((Chosen (WaitFindAnywhere 'ProjParent')) -like '*Alpha*') 'project table: the new sub-project goes inside Alpha unless changed'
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
  Check ((NoProjectSections $cfg) -and (NavItems $root).Count -eq $navBefore -and (Chosen (Find $root 'TeamBox')) -like '*Beta*') 'sub-project: no side bar section; the boxes now show Beta'

  # ---- 6. move an agent from the top level into Alpha (with its consent box) ----
  Nav $root 1
  ShowTeamRow $root ''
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
  ShowTeamRow $root $beta.Id
  $places = (Items (Find $root 'ParentProjectBox')) | ForEach-Object { $_.Current.Name }; Collapse (Find $root 'ParentProjectBox')
  Check ($places.Count -eq 2) 'move project: offers the top level and Alpha, not itself'
  PickOption (Find $root 'ParentProjectBox') 0
  Check (MessageBoxAnswer 1) 'move project: asked first'
  $cfg = Saved
  Check (((ProjNamed $cfg 'Beta').ParentProjectId -in @($null, '')) -and ((AgentNamed $cfg 'BetaLead').ParentId -eq 'boss')) 'move project out: its lead now reports to the director'
  Check ((NoProjectSections $cfg) -and (Chosen (Find $root 'TeamBox')) -like '*Beta*') 'move project out: still no section, the boxes still show Beta'

  # ---- 8. deleting: a lead cannot be deleted; deleting Alpha sends its people back to the top level ----
  ShowTeamRow $root $alpha.Id
  Pick $root $alphaLead.Id
  Click (Find $root 'DeleteAgentBtn'); Start-Sleep -Milliseconds 700
  Check ($null -ne (AgentNamed (Saved) 'AlphaLead')) 'delete: a project lead cannot be deleted directly'
  $sectionsBefore = @((Saved).Sections).Count
  Click (Find $root 'DeleteProjectBtn')                                # "delete project..." in the project table
  Check (MessageBoxAnswer 1) 'delete project: asked first'
  Start-Sleep -Milliseconds 800
  $cfg = Saved
  Check ($null -eq (ProjNamed $cfg 'Alpha') -and @($cfg.Sections).Count -eq $sectionsBefore) 'delete project: the project is gone, no section was touched'
  Check ((Chosen (Find $root 'TeamBox')) -like "*$wTop*" -and (Shown $root 'Agent_boss')) 'delete project: the boxes go back to the level it was in (the top level)'
  $back = @($cfg.Agents | Where-Object { $_.Name -in @('AlphaLead', 'Solo') -and $_.ProjectId -in @($null, '') }).Count
  Check ($back -eq 2) 'delete project: its people are back at the top level, sessions kept'
  Check ($cfg.Agents.Count -eq 7) 'delete project: no agent was deleted'

  # ---- 8b. the right-click menu on a box in the hierarchy: add, copy, classify, gather, transfer, delete ----
  Nav $root 1
  ShowTeamRow $root ''
  $cfg = Saved
  $soloBoss = (AgentNamed $cfg 'Solo').ParentId
  Menu $root 'solo'
  Check ($null -ne (WaitFindAnywhere 'MenuTitle')) 'menu: a right-click on a box opens its menu'
  MenuOpen 'MenuAdd'; MenuClick 'MenuAddSub'
  $kid = (Saved).Agents | Where-Object { $_.ParentId -eq 'solo' } | Select-Object -First 1
  Check ($null -ne $kid -and $kid.ProjectId -in @($null, '') -and $kid.CodeAccess -in @($null, 'None') -and -not $kid.AllowCommands -and -not $kid.FullLocal) 'menu add: a new subordinate under Solo, with no permissions'
  Menu $root $kid.Id
  MenuOpen 'MenuAdd'; MenuClick 'MenuAddSub'
  $grand = (Saved).Agents | Where-Object { $_.ParentId -eq $kid.Id } | Select-Object -First 1
  Check ($null -ne $grand) 'menu add: a subordinate of that subordinate'
  Menu $root 'solo'
  MenuOpen 'MenuAdd'; MenuClick 'MenuCopy'
  $copy = (Saved).Agents | Where-Object { $_.Name -like 'Solo ?*' } | Select-Object -First 1
  Check ($null -ne $copy -and $copy.ParentId -eq $soloBoss -and $copy.CodeAccess -in @($null, 'None') -and -not $copy.FullLocal -and -not $copy.PanelAccess -and @($copy.Messages).Count -eq 0) 'menu copy: same boss, no permissions, no conversation'
  # classify into a project: only itself (its subordinate stays and goes to its old boss), then one with its subordinates
  Menu $root 'solo'
  MenuOpen 'MenuClassifyAlone'; MenuClick "MenuClassifyAlone_$($beta.Id)"
  Check (MessageBoxAnswer 1) 'menu classify: asked first'
  $cfg = Saved
  $solo = AgentNamed $cfg 'Solo'; $kidNow = AgentById $cfg $kid.Id
  Check ($solo.ProjectId -eq $beta.Id -and $solo.ParentId -eq $betaLead.Id) 'menu classify (only itself): Solo is in Beta, under its lead'
  Check ($kidNow.ProjectId -in @($null, '') -and $kidNow.ParentId -eq $soloBoss) 'menu classify (only itself): its subordinate stayed, now under the old boss'
  Menu $root $kid.Id
  MenuOpen 'MenuClassify'; MenuClick "MenuClassify_$($beta.Id)"
  [void](MessageBoxAnswer 1)
  $cfg = Saved
  $kidNow = AgentById $cfg $kid.Id; $grandNow = AgentById $cfg $grand.Id
  Check ($kidNow.ProjectId -eq $beta.Id -and $kidNow.ParentId -eq $betaLead.Id -and $grandNow.ProjectId -eq $beta.Id -and $grandNow.ParentId -eq $kid.Id) 'menu classify (with subordinates): both moved into Beta, still boss and subordinate'
  # gather: Writer's siblings go under Writer (a project lead stays where it is); one undo puts them all back
  $siblings = @($cfg.Agents | Where-Object { $_.ParentId -eq 'boss' -and $_.Id -ne 'w1' -and $_.Id -ne $betaLead.Id } | ForEach-Object { $_.Id })
  Menu $root 'w1'
  MenuOpen 'MenuGather'; MenuClick 'MenuGatherSiblings'
  Check (MessageBoxAnswer 1) 'menu gather: asked first'
  $cfg = Saved
  Check ($siblings.Count -ge 2 -and @($siblings | Where-Object { (AgentById $cfg $_).ParentId -ne 'w1' }).Count -eq 0 -and (AgentById $cfg $betaLead.Id).ParentId -eq 'boss') "menu gather: the $($siblings.Count) siblings of Writer are under it now, the project lead stays"
  Click (Find $root 'UndoBtn'); Start-Sleep -Milliseconds 900
  $cfg = Saved
  Check (@($siblings | Where-Object { (AgentById $cfg $_).ParentId -ne 'boss' }).Count -eq 0) 'menu gather: one undo puts them all back'
  # transfer: another boss for Tester, then undo
  Menu $root 'w2'
  MenuOpen 'MenuBoss'; MenuClick 'MenuBoss_w1'
  Check ((AgentNamed (Saved) 'Tester').ParentId -eq 'w1') 'menu transfer: Tester reports to Writer now'
  Click (Find $root 'UndoBtn'); Start-Sleep -Milliseconds 900
  Check ((AgentNamed (Saved) 'Tester').ParentId -eq 'boss') 'menu transfer: undo puts its boss back'
  # the director cannot be put into a project
  Menu $root 'boss'
  Check (-not (WaitFindAnywhere 'MenuClassify').Current.IsEnabled) 'menu: the director cannot be classified into a project'
  CloseMenu
  # delete one box, then one with everything under it (asked first; Cancel changes nothing)
  Menu $root $copy.Id
  MenuClick 'MenuDelete'
  Check (MessageBoxAnswer 1) 'menu delete: asked first'
  Check ($null -eq (AgentById (Saved) $copy.Id)) 'menu delete: the copy is gone'
  ShowTeamRow $root $beta.Id
  Menu $root $kid.Id
  MenuClick 'MenuDeleteAll'
  Check (MessageBoxAnswer 2) 'menu delete all: asked first (answered Cancel)'
  Check ((@((Saved).Agents | Where-Object { $_.Id -in @($kid.Id, $grand.Id) })).Count -eq 2) 'menu delete all: Cancel deletes nothing'
  Menu $root $kid.Id
  MenuClick 'MenuDeleteAll'
  [void](MessageBoxAnswer 1)
  $cfg = Saved
  Check ((@($cfg.Agents | Where-Object { $_.Id -in @($kid.Id, $grand.Id) })).Count -eq 0 -and $cfg.Agents.Count -eq 7) 'menu delete all: it and its subordinate are gone, nobody else'

  # ---- 8c (part 1). two spare plain sections; the side bar menu itself is checked after the restart (9b) ----
  foreach ($n in 1, 2) {
    Click (Find $root 'AddBtn')
    # the dialog's own name box (the details box in the main window has a "NameBox" too): walk up from its list to its window
    $dialog = WaitFindAnywhere 'TypeList'; $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    while ($dialog.Current.ControlType -ne $Type::Window) { $dialog = $walker.GetParent($dialog) }
    SetText (Find $dialog 'NameBox') "Spare$n"
    Click (Find $dialog 'OkBtn'); Start-Sleep -Milliseconds 900
  }
  function SpareIndex($name) { $i = 0; foreach ($s in (Saved).Sections) { if ($s.Name -eq $name) { return $i }; $i++ }; -1 }
  Check ((SpareIndex 'Spare1') -ge 0 -and (SpareIndex 'Spare2') -ge 0) 'side bar: two spare sections added'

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
  Check ((ProjNamed $cfg 'Beta') -ne $null -and (NoProjectSections $cfg)) 'restart: the project is still there, still without a section'
  Check (Test-Path (Join-Path $data 'config.before-projects.json')) 'a copy of the settings from before the first project was kept'

  # ---- 9b. the side bar's right-click menu is made for the section it was opened on, every time ----
  # (it used to be one shared menu that kept the look of the first section it was opened on: a project then
  # showed "delete section", a plain section a "delete project..." that did nothing.)
  $count = @((Saved).Sections).Count
  SectionMenu $root 0
  $look = SectionMenuLooks; CloseSectionMenu
  Check ($look[0] -eq $wDelSection -and -not $look[1]) 'side bar menu: a section offers "delete section", no project items'
  SectionMenu $root 1
  $look = SectionMenuLooks; CloseSectionMenu
  Check ($look[0] -eq $wDelSection -and -not $look[1]) 'side bar menu: opened on another section it is made for that one (same plain menu)'
  SectionMenu $root (SpareIndex 'Spare1')
  $del = VisibleAnywhere 'SectionMenuDelete'
  if ($null -ne $del) { Click $del }
  Check (MessageBoxAnswer 1) 'side bar menu delete: asked first'
  Check ((SpareIndex 'Spare1') -eq -1 -and (SpareIndex 'Spare2') -ge 0 -and @((Saved).Sections).Count -eq $count - 1) 'side bar menu delete: OK deletes that section and no other'
  # the Delete key on the selected section: asked first, Cancel keeps it, OK deletes it
  FocusNav $root (SpareIndex 'Spare2')
  [Native]::Key([IntPtr]$root.Current.NativeWindowHandle, 0x2E)                    # Delete
  Check (MessageBoxAnswer 2) 'side bar Delete key: asks first (answered Cancel)'
  Check ((SpareIndex 'Spare2') -ge 0) 'side bar Delete key: Cancel keeps the section'
  FocusNav $root (SpareIndex 'Spare2')
  [Native]::Key([IntPtr]$root.Current.NativeWindowHandle, 0x2E)
  [void](MessageBoxAnswer 1)
  Check ((SpareIndex 'Spare2') -eq -1 -and @((Saved).Sections).Count -eq $count - 2) 'side bar Delete key: OK deletes the selected section'
  Check ((ProjNamed (Saved) 'Beta') -ne $null) 'side bar: deleting sections never deletes a project'

  # ---- 13. settings from before the split: each big team box is cut into project table, hierarchy and details, once ----
  [Native]::Close([IntPtr]$root.Current.NativeWindowHandle)
  [void]$app.WaitForExit(20000)
  $old = @{
    Version = 2; DefaultAiId = 'a1'; ServersSectionAdded = $true; SchedulesSectionAdded = $true
    Ais = @(@{ Id = 'a1'; Name = 'mock'; Protocol = 'openai'; BaseUrl = 'http://127.0.0.1:18799/v1'; Model = 'm'; Enabled = $true })
    Agents = @(@{ Id = 'x1'; Name = 'Old'; AiId = 'a1'; ParentId = ''; X = 40; Y = 40 },
               @{ Id = 'x2'; Name = 'LeadP1'; AiId = 'a1'; ParentId = ''; ProjectId = 'p1'; X = 40; Y = 40 },
               @{ Id = 'x3'; Name = 'LeadP2'; AiId = 'a1'; ParentId = ''; ProjectId = 'p2'; X = 40; Y = 40 })
    Projects = @(@{ Id = 'p1'; Name = 'P1'; LeadId = 'x2'; ParentProjectId = ''; X = 200; Y = 40 },
                 @{ Id = 'p2'; Name = 'P2'; LeadId = 'x3'; ParentProjectId = ''; X = 400; Y = 40 })
    Sections = @(
      @{ Name = 'Team'; Icon = 'T'; Widgets = @(@{ Type = 'Org'; Title = 'MyTeam'; Col = 0; Row = 0; W = 24; H = 16 }) },
      @{ Name = 'Mixed'; Icon = 'M'; Widgets = @(@{ Type = 'Note'; Col = 0; Row = 0; W = 6; H = 16 }, @{ Type = 'Org'; Col = 6; Row = 0; W = 18; H = 10 }) },
      # what an older version saves after this version had split the boxes (it forgets which box was which)
      @{ Name = 'Back'; Icon = 'B'; Widgets = @(@{ Type = 'Org'; Title = 'P'; Col = 0; Row = 0; W = 5; H = 16 }, @{ Type = 'Org'; Title = 'H'; Col = 5; Row = 0; W = 13; H = 16 },
                                                @{ Type = 'Org'; Title = 'D'; Col = 18; Row = 0; W = 6; H = 16 }) },
      # an older version gave every project its own section: one with only its team box, one where a note was added
      @{ Name = 'P1'; Icon = 'P'; ProjectId = 'p1'; Widgets = @(@{ Type = 'Org'; Title = 'T1'; Col = 0; Row = 0; W = 24; H = 16 }) },
      @{ Name = 'P2'; Icon = 'P'; ProjectId = 'p2'; Widgets = @(@{ Type = 'Note'; Col = 0; Row = 0; W = 6; H = 16 }, @{ Type = 'Org'; Title = 'T2'; Col = 6; Row = 0; W = 18; H = 16 }) }
    )
  } | ConvertTo-Json -Depth 6
  [IO.File]::WriteAllText((Join-Path $data 'config.json'), $old, $utf8)
  $app = Start-Process $Exe -PassThru
  $app.WaitForInputIdle() | Out-Null
  Start-Sleep -Seconds 2
  $root = AppWindow $app
  Nav $root 0
  Check ((Shown $root 'ProjectTable') -and (Shown $root 'OrgScroll') -and (Shown $root 'AgentPick')) 'old settings: the big team box became three boxes'
  Pick $root 'x1'
  Check ((Find $root 'NameBox').GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value -eq 'Old') 'old settings: picking a box shows it in the new details box'
  [Native]::Close([IntPtr]$root.Current.NativeWindowHandle)
  [void]$app.WaitForExit(20000)
  $cfg = Saved
  function Geo($section) { @($section.Widgets | ForEach-Object { "$($_.Type)/$($_.OrgPart):$($_.Col),$($_.W),$($_.H)" }) -join ' ' }
  $g0 = Geo $cfg.Sections[0]; $g1 = Geo $cfg.Sections[1]; $g2 = Geo $cfg.Sections[2]
  Check ($g0 -eq 'Org/:5,13,16 Org/Projects:0,5,16 Org/Detail:18,6,16' -and ($cfg.Sections[0].Widgets[0].Title -eq 'MyTeam')) "old settings: a full-width team box is cut 5 + 13 + 6 columns, its title kept ($g0)"
  Check ($g1 -eq 'Note/:0,6,16 Org/:10,9,10 Org/Projects:6,4,10 Org/Detail:19,5,10') "old settings: a smaller team box is cut within its own place, other boxes untouched ($g1)"
  Check ($g2 -eq 'Org/Projects:0,5,16 Org/:5,13,16 Org/Detail:18,6,16') "old settings: three boxes split before and saved by an older version get their kinds back, not cut again ($g2)"
  $oldTypes = @('Sticky', 'Note', 'Chat', 'Todo', 'Workflow', 'Org', 'Server', 'Schedule')
  Check ($cfg.TeamSplit -and @($cfg.Sections | ForEach-Object { $_.Widgets } | Where-Object { $_.Type -notin $oldTypes }).Count -eq 0) 'old settings: split once, and every box type is one the older version knows'
  $names = @($cfg.Sections | ForEach-Object { $_.Name }) -join ','
  Check ($names -eq 'Team,Mixed,Back,P2' -and (NoProjectSections $cfg) -and @($cfg.Projects).Count -eq 2 -and @($cfg.Agents).Count -eq 3) "old project sections: the one with only its team is gone, the one with a note stays as a plain section, projects and agents kept ($names)"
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
