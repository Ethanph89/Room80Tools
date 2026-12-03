<#
.SYNOPSIS
  Installs the Room 80 Blender tools and keeps them updated.

.DESCRIPTION
  For every Blender 5.x found on this PC (each version keeps its own settings), this:
    1. adds the "Room 80 Tools" extension repository,
    2. turns on "Check for Updates on Startup" for it,
    3. installs and enables every tool in it.
  After that, updates show up inside Blender: Edit > Preferences > Get Extensions.

  Close Blender before running this, so Blender doesn't overwrite the new settings when it quits.

  If the online tool list can't be reached (for example, new tools that haven't been pushed yet) and this script sits in
  a copy of the repository, it offers to install the tools built in that copy's releases\blender folder instead.

.EXAMPLE
  Double-click Install-Room80-Blender-Tools.bat
.EXAMPLE
  irm https://raw.githubusercontent.com/Ethanph89/Room80Tools/main/installers/install_blender_tools.ps1 | iex
#>
param(
    [string]$Blender,                 # a specific blender.exe (otherwise every Blender 5.x found)
    [string[]]$Tools,                 # only these tool ids (otherwise every tool in the repository)
    [string]$Url = 'https://raw.githubusercontent.com/Ethanph89/Room80Tools/main/releases/blender/index.json',
    [switch]$Yes,                     # don't ask questions
    [switch]$IgnoreRunningBlender     # for testing with a separate profile (BLENDER_USER_RESOURCES)
)
$ErrorActionPreference = 'Stop'
$RepoId = 'room80tools'
$RepoName = 'Room 80 Tools'

function Get-BlenderVersion([string]$Exe) {
    try {
        $v = (Get-Item $Exe).VersionInfo.ProductVersion
        if ($v -match '^(\d+)\.(\d+)') { return [version]"$($Matches[1]).$($Matches[2])" }
    } catch { }
    return $null
}

function Find-Blenders {
    $candidates = @()
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)}) | Where-Object { $_ }) {
        $candidates += Get-ChildItem -Path (Join-Path $root 'Blender Foundation') -Filter 'blender.exe' -Recurse -Depth 1 -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }
    }
    # Steam installs (default library and any extra libraries)
    $steam = Join-Path ${env:ProgramFiles(x86)} 'Steam'
    $libs = @($steam)
    $vdf = Join-Path $steam 'steamapps\libraryfolders.vdf'
    if (Test-Path $vdf) {
        $libs += Select-String -Path $vdf -Pattern '"path"\s+"([^"]+)"' | ForEach-Object { $_.Matches[0].Groups[1].Value -replace '\\\\', '\' }
    }
    foreach ($lib in $libs) {
        $exe = Join-Path $lib 'steamapps\common\Blender\blender.exe'
        if (Test-Path $exe) { $candidates += $exe }
    }
    $cmd = Get-Command blender -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }

    # Newest blender.exe per Blender version (each version has its own settings folder).
    $byVersion = @{}
    foreach ($c in ($candidates | Select-Object -Unique)) {
        $v = Get-BlenderVersion $c
        if ($v -and $v -ge [version]'5.0' -and -not $byVersion.ContainsKey("$v")) { $byVersion["$v"] = $c }
    }
    return $byVersion.GetEnumerator() | Sort-Object { [version]$_.Key } -Descending | ForEach-Object {
        [pscustomobject]@{ Version = $_.Key; Exe = $_.Value }
    }
}

function Read-Index([string]$IndexUrl) {
    if ($IndexUrl -match '^file:///(.+)$') {
        $path = [uri]::UnescapeDataString($Matches[1]) -replace '/', '\'
        return Get-Content -Raw -Path $path | ConvertFrom-Json
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    return Invoke-RestMethod -Uri $IndexUrl -UseBasicParsing
}

function Get-LocalIndexUrl {
    # When this script runs from a copy of the repository, the built tools sit next to it.
    if (-not $PSScriptRoot) { return $null }
    $local = Join-Path $PSScriptRoot '..\releases\blender\index.json'
    if (-not (Test-Path $local)) { return $null }
    return ([uri](Resolve-Path $local).Path).AbsoluteUri
}

function Invoke-Blender([string]$Exe, [string[]]$Arguments) {
    # Returns Blender's output; prints it if Blender reports a failure.
    $out = & $Exe @Arguments | Out-String
    $script:BlenderExit = $LASTEXITCODE
    if ($script:BlenderExit -ne 0) { Write-Host $out -ForegroundColor DarkGray }
    return $out
}

function Ask([string]$Question, [bool]$Default = $true) {
    if ($Yes) { return $Default }
    $hint = if ($Default) { '[Y/n]' } else { '[y/N]' }
    $answer = Read-Host "$Question $hint"
    if (-not $answer) { return $Default }
    return $answer -match '^(y|yes)$'
}

Write-Host ''
Write-Host '  Room 80 Tools - Blender installer' -ForegroundColor Cyan
Write-Host ''

if (-not $IgnoreRunningBlender -and (Get-Process -Name blender -ErrorAction SilentlyContinue)) {
    Write-Host 'Blender is running. Please save your work and close Blender first.' -ForegroundColor Yellow
    if (-not (Ask 'Continue anyway? (Blender may undo these settings when it quits)' $false)) { exit 1 }
}

if ($Blender) {
    $targets = @([pscustomobject]@{ Version = "$(Get-BlenderVersion $Blender)"; Exe = $Blender })
} else {
    $targets = @(Find-Blenders)
}
if (-not $targets.Count) {
    Write-Host "Couldn't find Blender 5.0 or newer." -ForegroundColor Red
    if ($Yes) { exit 1 }
    $manual = Read-Host 'Paste the full path to blender.exe (or press Enter to cancel)'
    if (-not $manual -or -not (Test-Path $manual)) { exit 1 }
    $targets = @([pscustomobject]@{ Version = "$(Get-BlenderVersion $manual)"; Exe = $manual.Trim('"') })
}

Write-Host 'Reading the tool list...'
try {
    $index = Read-Index $Url
} catch {
    Write-Host "Couldn't read the tool list at $Url" -ForegroundColor Yellow
    Write-Host "  ($($_.Exception.Message))" -ForegroundColor DarkGray
    $localUrl = Get-LocalIndexUrl
    if (-not $localUrl -or $localUrl -eq $Url) {
        Write-Host 'Check your internet connection. If it works, the tools may not be published yet: ask whoever maintains them.' -ForegroundColor Red
        exit 1
    }
    Write-Host 'This installer is in a copy of the tools repository, which has its own built tools.'
    if (-not (Ask 'Install from this folder instead? (Blender takes updates from here until you rerun the installer after the tools are online)' $true)) { exit 1 }
    $Url = $localUrl
    $index = Read-Index $Url
}
$available = @($index.data | ForEach-Object { $_.id })
if ($Tools) {
    $missing = $Tools | Where-Object { $available -notcontains $_ }
    if ($missing) { throw "Not in the repository: $($missing -join ', '). Available: $($available -join ', ')" }
    $ids = $Tools
} else {
    $ids = $available
}
if (-not $ids) { throw 'The repository has no tools in it yet.' }
foreach ($pkg in $index.data | Where-Object { $ids -contains $_.id }) {
    Write-Host ("  - {0} {1}: {2}" -f $pkg.name, $pkg.version, $pkg.tagline)
}
Write-Host ''

$online = Ask 'Let Blender check for tool updates when it starts? (turns on Allow Online Access in Blender)' $true

foreach ($t in $targets) {
    Write-Host "Blender $($t.Version): $($t.Exe)" -ForegroundColor Cyan
    $exe = $t.Exe

    $repos = Invoke-Blender $exe @('--command', 'extension', 'repo-list')
    if ($repos -notmatch "(?m)^\s*$RepoId\s*:") {
        Invoke-Blender $exe @('--command', 'extension', 'repo-add', $RepoId, '--name', $RepoName, '--url', $Url) | Out-Null
        if ($BlenderExit -ne 0) { throw "Couldn't add the repository to Blender $($t.Version)." }
        Write-Host '  added the Room 80 Tools repository'
    } else {
        Write-Host '  repository already added'
    }

    # Copies of these tools installed from .zip files (e.g. while testing) would clash with the repository ones.
    $idList = ($ids | ForEach-Object { "'$_'" }) -join ','
    $pyFind = @"
import bpy, os
for repo in bpy.context.preferences.extensions.repos:
    if repo.module != '$RepoId' and os.path.isdir(repo.directory):
        for pkg in [$idList]:
            if os.path.isdir(os.path.join(repo.directory, pkg)):
                print('DUPLICATE', repo.module, pkg)
"@
    $dupes = @()
    $found = Invoke-Blender $exe @('--background', '--python-exit-code', '1', '--python-expr', $pyFind)
    foreach ($line in ($found -split "`r?`n")) {
        if ($line -match '^DUPLICATE (\S+) (\S+)') { $dupes += [pscustomobject]@{ Repo = $Matches[1]; Id = $Matches[2] } }
    }
    if ($dupes.Count) {
        Write-Host "  found copies installed from files: $(($dupes | ForEach-Object { $_.Id }) -join ', ')" -ForegroundColor Yellow
        if (Ask '  Replace them with the Room 80 repository versions (so they get updates)?' $true) {
            $pairs = ($dupes | ForEach-Object { "('$($_.Repo)','$($_.Id)')" }) -join ','
            $pyRemove = @"
import bpy, os, shutil, addon_utils
prefs = bpy.context.preferences
for repo_id, pkg in [$pairs]:
    repo = next(r for r in prefs.extensions.repos if r.module == repo_id)
    try:
        addon_utils.disable('bl_ext.' + repo_id + '.' + pkg, default_set=True)
    except Exception:
        pass
    shutil.rmtree(os.path.join(repo.directory, pkg), ignore_errors=True)
prefs.is_dirty = True
bpy.ops.wm.save_userpref()
"@
            Invoke-Blender $exe @('--background', '--python-exit-code', '1', '--python-expr', $pyRemove) | Out-Null
            if ($BlenderExit -ne 0) { throw "Couldn't remove the old copies." }
            Write-Host '  removed the old copies'
        } else {
            Write-Host '  kept them (you may see the tools twice in Blender)' -ForegroundColor Yellow
        }
    }

    $flag = if ($online) { 'True' } else { 'False' }
    $py = @"
import bpy
prefs = bpy.context.preferences
for repo in prefs.extensions.repos:
    if repo.module == '$RepoId':
        repo.use_sync_on_startup = True
        repo.remote_url = '$Url'
if ${flag}:
    prefs.system.use_online_access = True
prefs.is_dirty = True
bpy.ops.wm.save_userpref()
"@
    Invoke-Blender $exe @('--background', '--python-exit-code', '1', '--python-expr', $py) | Out-Null
    if ($BlenderExit -ne 0) { throw "Couldn't save Blender $($t.Version) preferences." }

    # What's already installed from this repository, and at which version?
    $pyList = @"
import bpy, os, tomllib
for repo in bpy.context.preferences.extensions.repos:
    if repo.module == '$RepoId' and os.path.isdir(repo.directory):
        for name in os.listdir(repo.directory):
            manifest = os.path.join(repo.directory, name, 'blender_manifest.toml')
            if os.path.isfile(manifest):
                try:
                    with open(manifest, 'rb') as f:
                        version = tomllib.loads(f.read().decode('utf-8-sig')).get('version', '0.0.0')
                except Exception:
                    version = '0.0.0'
                print('INSTALLED', name, version)
"@
    $installed = @{}
    $listing = Invoke-Blender $exe @('--background', '--python-exit-code', '1', '--python-expr', $pyList)
    foreach ($line in ($listing -split "`r?`n")) {
        if ($line -match '^INSTALLED (\S+) (\S+)') { $installed[$Matches[1]] = $Matches[2] }
    }

    $toInstall = @()
    $toUpgrade = @()
    foreach ($id in $ids) {
        $latest = ($index.data | Where-Object { $_.id -eq $id }).version
        if (-not $installed.ContainsKey($id)) {
            $toInstall += $id
        } elseif ([version]$installed[$id] -lt [version]$latest) {
            $toUpgrade += $id
        } else {
            Write-Host "  $id $($installed[$id]) is up to date"
        }
    }
    if ($toUpgrade.Count) {
        Invoke-Blender $exe @('--command', 'extension', 'remove', ($toUpgrade -join ',')) | Out-Null
        if ($BlenderExit -ne 0) { throw "Couldn't remove the old version of $($toUpgrade -join ', ')." }
        $toInstall += $toUpgrade
    }
    if ($toInstall.Count) {
        Invoke-Blender $exe @('--online-mode', '--command', 'extension', 'install', ($toInstall -join ','), '--sync', '--enable') | Out-Null
        if ($BlenderExit -ne 0) { throw "Installing into Blender $($t.Version) failed." }
        foreach ($id in $toInstall) {
            $verb = if ($toUpgrade -contains $id) { 'updated' } else { 'installed' }
            Write-Host "  $verb $id" -ForegroundColor Green
        }
    }
}

Write-Host ''
Write-Host 'Done. Open Blender to use the tools.' -ForegroundColor Green
Write-Host 'Updates: Edit > Preferences > Get Extensions (Blender checks on startup if you allowed online access).'
