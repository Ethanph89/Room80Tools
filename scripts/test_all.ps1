<#
.SYNOPSIS
  Runs every Blender add-on's headless tests (Blender Addons\<id>\tests\run_tests.py).
.EXAMPLE
  .\scripts\test_all.ps1
  .\scripts\test_all.ps1 -Only gltf_godot_inspector
#>
param(
    [string]$Blender,
    [string[]]$Only
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')

$exe = Resolve-Blender $Blender
Write-Host "Using $exe"
$failed = @()
foreach ($addon in (Get-BlenderAddons $Only)) {
    $tests = Join-Path $addon.FullName 'tests\run_tests.py'
    if (-not (Test-Path $tests)) {
        Write-Host "[skip] $($addon.Name): no tests\run_tests.py" -ForegroundColor Yellow
        continue
    }
    Write-Host "[test] $($addon.Name)" -ForegroundColor Cyan
    & $exe --background --factory-startup --python-exit-code 1 --python $tests | Where-Object { $_ -match '^(PASS|FAIL)|failure' } | ForEach-Object { Write-Host "       $_" }
    if ($LASTEXITCODE -ne 0) { $failed += $addon.Name }
}
if ($failed.Count) {
    Write-Host "Failed: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host "All tests passed." -ForegroundColor Green
