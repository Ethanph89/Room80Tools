# Building tools for Room80Tools

These are the rules every tool in this repo follows. They exist so that every tool can be installed by
anyone on the team, and none of them depend on a specific game project.

## Golden rules

1. **Project-agnostic.** A tool never hard-codes a path, a project name, or anything specific to one game. Settings
   live in the add-on's preferences or come from the user's current selection/file.
2. **Never write into game project folders.** Tools only write where the user explicitly chooses (for example an export
   path in a file dialog) or into the OS temp folder, which is cleaned up afterwards.
3. **Non-destructive by default.** Prefer previews, overlays and undoable operators. When a tool must change the user's
   data, it is one undo step and it says what it changed.
4. **Don't pollute .blend files.** Store per-session UI state on `WindowManager` properties, which are not saved. Only
   store data in the .blend when the user would expect it to travel with the file (for example collision settings on an
   object).
5. **Plain-language UI.** Teammates are artists, not programmers. Every button has a tooltip that says what it does and
   why you'd use it.

## Repository layout

```
Blender Addons/<addon_id>/   one folder per Blender add-on (folder name == manifest id)
Godot Addons/<plugin_id>/    one folder per Godot plugin (none yet)
installers/                  team installer scripts (what teammates run)
scripts/                     build/test/release scripts (what tool developers run)
releases/blender/            built add-on zips + index.json, served to Blender as an extension repository
```

## Blender add-ons

Target: **Blender 5.0.0 or newer** (Python 3.11), Windows first, but don't use platform-specific code unless you must.

Every add-on is a Blender 5 extension:

```
Blender Addons/<addon_id>/
  blender_manifest.toml
  __init__.py            register()/unregister()
  README.md              user-facing: what it does, how to use it
  CHANGELOG.md           one entry per released version
  tests/run_tests.py     headless test runner (see below)
  ...your modules...
```

### Manifest template

```toml
schema_version = "1.0.0"

id = "<addon_id>"
version = "0.1.0"
name = "<Display Name>"
tagline = "<one line, under 64 characters, no trailing period>"
maintainer = "Room 80"
type = "add-on"
website = "https://github.com/Ethanph89/Room80Tools"
tags = ["<from Blender's tag list, e.g. Material, Mesh, UV, Import-Export, Object, Physics>"]

blender_version_min = "5.0.0"
license = ["SPDX:GPL-3.0-or-later"]

# Only declare what you use. Each value is a short sentence shown to the user.
# [permissions]
# files = "Write temporary export files to check results"

[build]
paths_exclude_pattern = ["__pycache__/", "/tests/", "/.git/", "*.blend1"]
```

If you bundle Python wheels, put them in `<addon_id>/wheels/`, list them in the manifest's `wheels = [...]`, include at
least the Windows x64 `cp311` wheel, and note the wheel's licence (it must be GPL-compatible) in the add-on README.

### Code rules

- Relative imports only. Installed extensions live under `bl_ext.<repo>.<addon_id>`, so look up preferences with
  `bpy.context.preferences.addons[__package__]` and never assume a module name.
- Core logic must work without the add-on's preferences being available (tests import the package directly).
- Clean up everything in `unregister()`: classes, handlers, draw callbacks, timers, properties.

### Tests

Each add-on ships `tests/run_tests.py`. It must run headless, exit non-zero on failure, and only touch a temp folder:

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" --background --factory-startup --python-exit-code 1 --python "Blender Addons\<addon_id>\tests\run_tests.py"
```

`scripts/test_all.ps1` runs every add-on's tests.

### Validating and building

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" --factory-startup --command extension validate "Blender Addons\<addon_id>"
```

`scripts/release_blender.ps1` builds every add-on into `releases/blender/` and regenerates the repository listing.

## Releasing

1. Bump `version` in the add-on's `blender_manifest.toml` and add a `CHANGELOG.md` entry.
2. Run `scripts/test_all.ps1`.
3. Run `scripts/release_blender.ps1`.
4. Commit and push. Teammates get the update from inside Blender (Preferences → Get Extensions → Check for Updates).
