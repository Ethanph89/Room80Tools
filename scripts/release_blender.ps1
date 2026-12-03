<#
.SYNOPSIS
  Tests, validates and builds Blender add-ons into releases\blender, then regenerates the repository listing
  (releases\blender\index.json) that teammates' Blender installs read updates from.
.EXAMPLE
  .\scripts\release_blender.ps1                              # every add-on
  .\scripts\release_blender.ps1 -Only gltf_godot_inspector   # just one (other built zips stay listed)
#>
param(
    [string]$Blender,
    [string[]]$Only,
    [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$exe = Resolve-Blender $Blender
Write-Host "Using $exe"
New-Item -ItemType Directory -Force -Path $BlenderReleaseDir | Out-Null

$addons = @(Get-BlenderAddons $Only)
if (-not $addons.Count) { throw "No add-ons to release." }

foreach ($addon in $addons) {
    $id = Get-ManifestValue $addon.FullName 'id'
    $version = Get-ManifestValue $addon.FullName 'version'
    if ($id -ne $addon.Name) { throw "$($addon.Name): manifest id '$id' must match the folder name." }
    Write-Host "== $id $version" -ForegroundColor Cyan

    $tests = Join-Path $addon.FullName 'tests\run_tests.py'
    if (-not $SkipTests -and (Test-Path $tests)) {
        & $exe --background --factory-startup --python-exit-code 1 --python $tests | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "$id tests failed. Run scripts\test_all.ps1 -Only $id to see why." }
        Write-Host "   tests passed"
    }

    & $exe --factory-startup --command extension validate $addon.FullName | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "$id failed validation." }

    Get-ChildItem -Path $BlenderReleaseDir -Filter '*.zip' | Where-Object { $_.Name -match "^$([regex]::Escape($id))-\d" } | Remove-Item
    $buildArgs = @('--factory-startup', '--command', 'extension', 'build', '--source-dir', $addon.FullName, '--output-dir', $BlenderReleaseDir)
    $declaresPlatforms = Select-String -Path (Join-Path $addon.FullName 'blender_manifest.toml') -Pattern '^\s*platforms\s*=' -Quiet
    if ($declaresPlatforms) {
        # Add-ons that list their platforms (usually because of bundled wheels) get one download per platform.
        $buildArgs += '--split-platforms'
    }
    & $exe @buildArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "$id failed to build." }
    Get-ChildItem -Path $BlenderReleaseDir -Filter "$id-$version*.zip" | ForEach-Object { Write-Host "   built $($_.Name)" }
}

& $exe --factory-startup --command extension server-generate --repo-dir $BlenderReleaseDir | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Couldn't generate releases\blender\index.json" }
Write-Host "Updated releases\blender\index.json. Commit and push to publish." -ForegroundColor Green
