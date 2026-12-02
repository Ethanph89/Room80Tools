# Shared helpers for the developer scripts in this folder (dot-source it).

$Script:RepoRoot = Split-Path $PSScriptRoot -Parent
$Script:BlenderAddonsDir = Join-Path $Script:RepoRoot 'Blender Addons'
$Script:BlenderReleaseDir = Join-Path $Script:RepoRoot 'releases\blender'

function Get-BlenderVersion([string]$Exe) {
    try {
        $v = (Get-Item $Exe).VersionInfo.ProductVersion
        if ($v -match '^(\d+)\.(\d+)') { return [version]"$($Matches[1]).$($Matches[2])" }
    } catch { }
    return $null
}

function Find-Blender([version]$Minimum = '5.0') {
    $candidates = @()
    $pf = @($env:ProgramFiles, ${env:ProgramFiles(x86)}) | Where-Object { $_ }
    foreach ($root in $pf) {
        $candidates += Get-ChildItem -Path (Join-Path $root 'Blender Foundation') -Filter 'blender.exe' -Recurse -Depth 1 -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }
    }
    $cmd = Get-Command blender -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    $best = $null
    $bestVersion = $null
    foreach ($c in ($candidates | Select-Object -Unique)) {
        $v = Get-BlenderVersion $c
        if ($v -and $v -ge $Minimum -and (-not $bestVersion -or $v -gt $bestVersion)) {
            $best = $c
            $bestVersion = $v
        }
    }
    return $best
}

function Resolve-Blender([string]$Path) {
    if ($Path) {
        if (-not (Test-Path $Path)) { throw "Blender not found at '$Path'" }
        return (Resolve-Path $Path).Path
    }
    $found = Find-Blender
    if (-not $found) { throw "Couldn't find Blender 5.0 or newer. Pass -Blender 'C:\path\to\blender.exe'." }
    return $found
}

function Get-BlenderAddons([string[]]$Only) {
    $all = Get-ChildItem -Path $Script:BlenderAddonsDir -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'blender_manifest.toml') }
    if ($Only) { $all = $all | Where-Object { $Only -contains $_.Name } }
    return $all
}

function Get-ManifestValue([string]$AddonDir, [string]$Key) {
    $line = Get-Content (Join-Path $AddonDir 'blender_manifest.toml') | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1
    if ($line -match '=\s*"([^"]*)"') { return $Matches[1] }
    return $null
}
