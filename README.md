# Room 80 Tools

Pipeline tools for working in Blender and Godot. Every tool here works in any project and can be installed by anyone on
the team.

## Blender tools (Blender 5.0+)

| Tool | What it does |
|---|---|
| [Material Export Inspector](Blender%20Addons/gltf_godot_inspector/README.md) | Shows in the Shader Editor which material settings survive Blender → .glb → Godot 4.6, and how to fix the ones that don't. |

## Install the Blender tools

Close Blender first, then pick **one** of these.

**A. One-click installer**

Download [`Install-Room80-Blender-Tools.bat`](installers/Install-Room80-Blender-Tools.bat) (open it, then use "Download
raw file") and double-click it. If you prefer PowerShell, run:

```powershell
irm https://raw.githubusercontent.com/Ethanph89/Room80Tools/main/installers/install_blender_tools.ps1 | iex
```

For every Blender 5.x on your PC, the installer:
1. adds the "Room 80 Tools" repository
2. turns on update checks
3. installs and enables every tool

Run it again any time to pick up new tools.

**B. By hand, inside Blender**

1. Edit > Preferences > System > Network: turn on **Allow Online Access**.
2. Edit > Preferences > Get Extensions > Repositories (drop-down at the top right) > **+** > **Add Remote Repository**.
3. URL: `https://raw.githubusercontent.com/Ethanph89/Room80Tools/main/releases/blender/index.json`, and tick
   **Check for Updates on Startup**.
4. Search for the tools in Get Extensions and click **Install**.

## Updating

When a tool is updated, Blender shows it under Edit > Preferences > Get Extensions on the next start. Click
**Update**, or re-run the installer.

## Godot tools

None yet. See [Godot Addons](Godot%20Addons/README.md).

## Making or changing a tool

See [CONTRIBUTING.md](CONTRIBUTING.md). In short:
1. Each Blender add-on lives in `Blender Addons/<id>/` and ships with headless tests.
2. `scripts/release_blender.ps1` tests and builds the add-ons into `releases/blender/`.
3. Pushing publishes the update to everyone.
