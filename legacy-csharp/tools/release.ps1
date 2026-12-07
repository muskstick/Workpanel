# Publishes a new version of Workpanel:
#   1. sets the version number in Workpanel.csproj,
#   2. builds the program in a scratch folder (its own build folders: bin\, obj\ and dist\ are not touched),
#   3. packs it as Workpanel-<version>.zip (a Workpanel folder with the program files - never anyone's data,
#      never the Claude Code program) and writes latest.json (version, date, notes, file, size, SHA-256),
#   4. commits and pushes the source code to its GitHub repository, with a v<version> tag,
#   5. creates a release in the update repository (UpdateRepo in Workpanel.csproj) with the package and
#      latest.json; the app's "check for updates" reads that release.
#
#   powershell -ExecutionPolicy Bypass -File tools\release.ps1 -Version 1.2.0 -NotesFile notes.md [-DryRun]
#
# NotesFile: UTF-8 text saying what changed (shown in the app before downloading). -DryRun builds and packs
# but does not change the version number, commit, push or publish anything. Needs git and an authenticated gh.
# Keep this file ASCII only.
param(
  [string]$Version = '',
  [string]$NotesFile = '',
  [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$project = Join-Path $root 'Workpanel.csproj'
$utf8 = New-Object System.Text.UTF8Encoding($false)

if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'give the version as -Version x.y.z' }
if (-not $NotesFile -or -not (Test-Path $NotesFile)) { throw 'give the release notes as -NotesFile path (UTF-8 text)' }
$notes = [IO.File]::ReadAllText((Resolve-Path $NotesFile), [Text.Encoding]::UTF8).Trim()
$gh = (Get-Command gh -ErrorAction SilentlyContinue).Source
if (-not $gh) { $gh = Join-Path $env:ProgramFiles 'GitHub CLI\gh.exe' }
$csproj = [IO.File]::ReadAllText($project, [Text.Encoding]::UTF8)
if ($csproj -notmatch '<UpdateRepo>([^<]+)</UpdateRepo>') { throw 'UpdateRepo is not set in Workpanel.csproj' }
$repo = $Matches[1].Trim()

# the new version must be newer than the newest release
if (-not $DryRun) {
  # "release not found" (nothing released yet) comes on stderr: not an error here
  $ErrorActionPreference = 'Continue'
  $latest = & $gh release view --repo $repo --json tagName --jq .tagName 2>$null
  $found = $LASTEXITCODE -eq 0
  $ErrorActionPreference = 'Stop'
  if ($found -and $latest -match '^v(\d+\.\d+\.\d+)$' -and [version]$Matches[1] -ge [version]$Version) {
    throw "the newest release in $repo is $latest; the new version must be higher than that"
  }
}

# 1. version number
if (-not $DryRun) {
  $csproj = [regex]::Replace($csproj, '<Version>[^<]*</Version>', "<Version>$Version</Version>")
  [IO.File]::WriteAllText($project, $csproj, $utf8)
}

# 2. build in a scratch folder
$work = Join-Path $env:TEMP ("workpanel-release-" + $Version)
if (Test-Path $work) { cmd /c rmdir /s /q "$work" | Out-Null }
$out = Join-Path $work 'Workpanel'
& dotnet publish $project -c Release -p:DebugType=none -p:Version=$Version -o $out --artifacts-path (Join-Path $work 'artifacts') -nologo
if ($LASTEXITCODE -ne 0) { throw 'the build failed' }
foreach ($must in 'Workpanel.exe', 'Workpanel.dll') { if (-not (Test-Path (Join-Path $out $must))) { throw "$must is missing from the build" } }
if (Get-ChildItem $out -Directory) { throw 'the build has sub-folders (data? claude-code?) - only program files may be packed' }

# 3. package and latest.json
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$file = "Workpanel-$Version.zip"
$zip = Join-Path $work $file
$archive = [IO.Compression.ZipFile]::Open($zip, 'Create')
foreach ($f in Get-ChildItem $out -File) {
  [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $f.FullName, 'Workpanel/' + $f.Name, [IO.Compression.CompressionLevel]::Optimal)
}
$archive.Dispose()
$sha = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
$size = (Get-Item $zip).Length
$manifest = [ordered]@{ version = $Version; date = (Get-Date -Format 'yyyy-MM-dd'); notes = $notes; file = $file; size = $size; sha256 = $sha }
$json = Join-Path $work 'latest.json'
[IO.File]::WriteAllText($json, ($manifest | ConvertTo-Json), $utf8)
"package: $zip ($size bytes, sha256 $sha)"
if ($DryRun) { "dry run: nothing committed, pushed or published"; return }

# 4. source code: commit, tag, push
Push-Location $root
try {
  & git add -A
  & git diff --cached --quiet
  if ($LASTEXITCODE -ne 0) {
    & git commit -m "Workpanel $Version" -m $notes
    if ($LASTEXITCODE -ne 0) { throw 'git commit failed' }
  }
  & git tag -a "v$Version" -m "Workpanel $Version"
  if ($LASTEXITCODE -ne 0) { throw 'git tag failed' }
  & git push origin HEAD --follow-tags
  if ($LASTEXITCODE -ne 0) { throw 'git push failed' }
}
finally { Pop-Location }

# 5. release in the update repository (marked as the latest one: the app reads releases/latest)
$notesFile = Join-Path $work 'notes.md'
[IO.File]::WriteAllText($notesFile, $notes, $utf8)
& $gh release create "v$Version" $zip $json --repo $repo --title "Workpanel $Version" --notes-file $notesFile --latest
if ($LASTEXITCODE -ne 0) { throw 'creating the release failed' }
"released ${Version}: https://github.com/$repo/releases/tag/v$Version"
