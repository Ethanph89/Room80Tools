@echo off
rem Double-click to install (or update) every Room 80 Blender tool. Close Blender first.
rem Works on its own: if install_blender_tools.ps1 isn't next to this file, it is fetched from GitHub.
if exist "%~dp0install_blender_tools.ps1" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_blender_tools.ps1" %*
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://raw.githubusercontent.com/Ethanph89/Room80Tools/main/installers/install_blender_tools.ps1 | iex"
)
echo.
pause
