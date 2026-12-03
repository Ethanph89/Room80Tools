# Game Collision Tools

Make game collision in Blender and get it into Godot 4 through your normal glTF (.glb) export.
No Godot plugin and no Godot collision editing: Godot builds the physics bodies and shapes itself when it imports the file.

Made for Blender 5.0+ and Godot 4.6+ (tested with Blender 5.0.0 and Godot 4.6.1).

## Install

1. In Blender: **Edit › Preferences › Get Extensions**.
2. Click the **▾** dropdown (top right) › **Install from Disk…** and choose the `game_collision_tools-<version>.zip`.
3. Open the 3D View sidebar (**N**) and click the **Collision** tab.

## Quick start

1. Select an object (say a crate).
2. In **Collision**, click **Auto**. A wireframe box, sphere, capsule or cylinder (whichever fits tightest) appears,
   parented to the crate and placed in a **Collision** collection.
3. In **Body**, pick what the object does in the game: **Static**, **Animated**, **Physics** or **Trigger area**.
4. **File › Export › glTF 2.0 (.glb)** as usual.
5. Drop the .glb into your Godot project. Open it, or instance it, and you'll see something like:

```
Crate          RigidBody3D        <- the body (what you move, script or connect signals to)
├─ Crate_Mesh  MeshInstance3D     <- your visible mesh
└─ Crate_ColBox CollisionShape3D  <- BoxShape3D sized to match Blender
```

## Making collision

All buttons work on every selected object at once. After clicking one, open **Adjust Last Operation**
(bottom-left of the viewport) to tweak the settings and watch the result update.

| Button | What you get | Use it for |
|---|---|---|
| **Auto** | The tightest of box / sphere / capsule / cylinder (it tells you how well it fits) | Most props |
| **Box**, **Sphere**, **Capsule**, **Cylinder** | That shape, fitted as tightly as possible (boxes may be rotated) | When you know what you want |
| **Convex hull** | One shrink-wrapped, dent-free shape, limited to *Max points per hull* corners | Rocks, odd props, anything that moves |
| **Simple concave** | Several convex pieces that follow the object's dents | Concave things that move (a chair, a U-shaped bracket), or cheap level pieces |
| **Complex concave** | A copy of the object's actual triangles, optionally simplified | Floors, terrain, walls: things that **never move** |
| **Trigger area** | An invisible box at the 3D cursor that notices things entering it | Pickups, checkpoints, kill zones |
| **Invisible wall** | An invisible box at the 3D cursor that blocks things | Keeping the player in bounds |
| **Use selected mesh as collision** | Turns meshes you modelled yourself into collision | Hand-made collision. Select your collision mesh(es), then the object they belong to last |

*Generation settings* (collapsed under the buttons) sets the hull point budget, how many pieces Simple concave may
make, its tolerance, and how much Complex concave is simplified.

## Editing collision

Collision shapes are ordinary objects. Move, rotate and scale them, or edit them in Edit Mode.

- **Box / sphere / capsule / cylinder**: the shape is read from the object's bounding box, so scale it to resize it.
  Capsules and cylinders run along the object's local Z axis.
- **Convex hulls**: edit them freely, then click **Re-hull** to make them convex (and within the point budget) again.
- **Apply Scale** bakes the object's scale into the shape, so what you see is exactly what Godot gets.
- **Show/Hide Collision** hides or shows every collision shape. Hidden collision is still exported.
- To remove collision, select the object (or the shapes) and click **Remove** in **Body**.

### Body settings

| Body type | In Godot | Notes |
|---|---|---|
| Static | StaticBody3D | Never moves |
| Animated | AnimatableBody3D | Move it with animation or code; it pushes things |
| Physics | RigidBody3D | Set its **Mass**; its balance point is worked out from the collision unless you choose *Object origin* |
| Trigger area | Area3D | Use its `body_entered` / `body_exited` signals |

### The Check panel

**Check** lists problems with the selected objects' collision in plain language, with a fix button where one is safe:

- spheres, capsules or cylinders stretched into ovals (Godot can't do that)
- hulls that aren't convex any more, or have too many points (Jolt simplifies anything over 256 points)
- triangle-mesh collision on something that moves (only reliable on Static bodies)
- trigger areas made of triangle meshes (they can't detect other triangle meshes)
- flat shapes with no thickness, unevenly scaled bodies, names Godot's importer would treat specially (`-col`, `_rigid`...)

## Exporting

Just use **File › Export › glTF 2.0**. The export dialog also has a **Game Collision (Godot)** section with an on/off
switch, which is the same as **Export collision** in the sidebar. With it off, collision objects are left out of the
file entirely.

Some things to know:

- Collision always travels with the object it belongs to, even if you export *Selected Objects* or *Visible Objects*
  only and the collision isn't selected or visible.
- Files without any collision objects are exported exactly as they would be without this add-on.
- A body's scale moves to its `_Mesh` child, and the collision shapes get the scale baked in, because Godot physics
  bodies can't be scaled. Animated scale is moved to the `_Mesh` child too.
- Collision shapes with no parent become a body of their own, named after the shape.
- Godot 4.6's own default for new projects is the **Jolt** physics engine. Everything here works with Jolt and with
  Godot Physics.

### What doesn't come across (set these in Godot)

Collision layers and masks, physics materials (friction, bounce), gravity scale and damping aren't part of the glTF
physics format Godot reads, so they can't be set from Blender. Set them on the bodies in Godot, for example in an
inherited scene or an import script.

## How it works (for the curious)

The add-on adds the **OMI_physics_body** and **OMI_physics_shape** glTF extensions through the Blender glTF exporter's
add-on hooks. This route was chosen after checking Godot 4.6.1's source and binary:

| Route | Godot 4.6.1 | What it carries |
|---|---|---|
| **OMI_physics_shape + OMI_physics_body** | Imported natively (`modules/gltf/extensions/physics`) | Box, sphere, capsule, cylinder, convex and trimesh shapes; static, animatable, rigid and area bodies; mass, centre of mass |
| KHR_physics_rigid_bodies / KHR collision shapes | **Not** imported as bodies (the importer only maps their animation pointers) | Nothing usable |
| Name suffixes (`-col`, `-convcol`, `-colonly`, `-convcolonly`, `-rigid`) | Imported | Only trimesh or convex shapes made from the mesh; no primitives, mass or triggers |
| Empty display types with `-colonly` | Only through Collada; glTF has no empty display type | Nothing via glTF |

Two Godot details shape the output. A glTF node that has a physics body becomes the body *instead of* a mesh, which is why
the visible mesh moves to a `_Mesh` child. Shapes only join their **direct** parent body, which is why shapes sit
directly under the body.

## Third-party code

**Simple concave** uses [CoACD](https://github.com/SarahWeiii/CoACD) 1.0.14 (approximate convex decomposition,
SIGGRAPH 2022), bundled as Python wheels from PyPI in `wheels/`:

- `coacd-1.0.14-cp39-abi3-win_amd64.whl` (Windows x64, works with Blender's Python 3.11)
- macOS arm64, Linux x86-64 and Linux arm64 wheels of the same version

CoACD is under the **MIT licence** (Copyright (c) 2022 Xinyue Wei, Minghua Liu). Its native library also includes CDT
and Eigen (MPL-2.0), OpenVDB (Apache-2.0 / MPL-2.0), Boost (BSL-1.0), spdlog (MIT) and zlib (zlib licence). All of
these are compatible with this add-on's GPL-3.0-or-later licence.

If CoACD can't load on a computer (for example an Intel Mac, which has no wheel), Simple concave falls back to a
built-in splitter. It is rougher but has no dependencies, and the add-on says when it was used. You can choose the
method in the add-on's preferences, and **Check CoACD** there tells you whether CoACD works.

## For tool developers

Run the tests (headless, writes only to a temp folder):

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" --background --factory-startup --python-exit-code 1 --python "Blender Addons\game_collision_tools\tests\run_tests.py"
```

Set `GODOT_BIN` to a Godot 4.6+ console executable to also import the test export in a throwaway Godot project (in the
temp folder) and check the bodies it builds, including dropping a crate onto the floor:

```powershell
$env:GODOT_BIN = "C:\path\to\Godot_v4.6.1-stable_win64_console.exe"
```

Code map: `geometry.py` (fitting, hulls; no scene access), `decompose.py` (CoACD and the fallback), `collision.py`
(which objects are collision, creating and reading them), `validate.py` (the Check rules), `gltf_export.py` (the
exporter hooks), `operators.py`, `ui.py`, `props.py`, `prefs.py`.
