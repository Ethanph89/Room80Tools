# Walkthrough: a supply crate from Blender to Godot

About 10 minutes. You'll take a game prop with a typical "I built it in Blender's shader editor" material and get it
into Godot looking the way it does in Blender, with collision.

![Left: the crate in Blender. Right: in Godot, before and after fixing.](expected_result.png)

You need Blender 5.0+, Godot 4.6, and the Room 80 tools installed (see the repo's README).

## What's in the crate

`supply_crate.blend` holds one object, **SupplyCrate**, with three materials:

| Material | How it's built | What goes wrong in Godot |
|---|---|---|
| **Crate_Wood** | Image textures for colour, grain and normal. The colour is warmed with Hue/Saturation, roughness comes from the grain through a Color Ramp, and a Mapping node rotates the planks 90°. | The tint, the Color Ramp and the rotation are all dropped, so you get grey, sideways planks. |
| **Crate_Metal** | Painted metal with worn edges: two Principled BSDFs (paint and bare metal) mixed by a Noise mask, dents from a Noise bump, and a clear coat. | Only the paint is exported: no wear, no dents. |
| **Crate_Light** | An emissive status light. | Nothing. It already works. |

## 1. Open it and look

1. Open `examples/supply_crate/supply_crate.blend`.
2. Switch to the **Shading** workspace and select the crate.
3. In the Shader Editor, press **N** › **Godot Export**.

Look at each material in turn by switching **slots**: use the **Slot** drop-down at the left of the Shader Editor
header (Slot 1 is Crate_Wood, Slot 2 Crate_Metal, Slot 3 Crate_Light). You can also open **All Materials** at the
bottom of the Godot Export tab and click the arrow next to a material.

> Don't pick a material from the list next to the material's *name*. That doesn't switch slots: it puts the
> material you pick onto the current slot's faces (for example, the planks would turn into painted metal).

- **Crate_Wood**: *2 problems · 2 fixable*. Base Color and Roughness are **Changed**, and the Hue/Saturation and
  Color Ramp nodes have red outlines.
- **Crate_Metal**: *3 problems · 2 fixable*. Almost everything is red.
- **Crate_Light**: *Ready for Godot*.

Click **Explain** on any of them to see why.

## 2. Add collision

1. In the 3D View, press **N** › **Collision**.
2. With the crate selected, click **Auto**. A wireframe box appears, with its body type set to **Static**.

## 3. Export the "before" version

So you can compare later:

1. **File › Export › glTF 2.0**. Set **Format: glTF Binary (.glb)**.
2. Open the **Godot-ready Materials** section and *untick* it.
3. Save as `crate_1_before.glb` in `examples/godot_preview/drop_glb_here/`.

## 4. Fix the materials

1. **Crate_Wood** (Slot 1): click the **UV** button on the Base Color row and confirm. This moves the 90° Mapping
   into the crate's UVs, which keeps full texture detail. Then click **Fix All**.
2. **Crate_Metal** (Slot 2): click **Fix All**. It merges the two shaders and render-bakes the colour, metal,
   roughness and dents (a second or two).

Both now say **Fixed** and their nodes turn green. Crate_Metal keeps one purple row, **Coat**. That's expected:
Godot's importer ignores clear coat, so it has to be set up in Godot if you want it. Click **Verify** to see the
exporter agree.

Your materials haven't changed. Each now has a `[Godot]` copy (shown at the bottom of the panel), and that copy is
what gets exported. To look inside it, click the **eye** button next to it; **Back to Crate_Metal** puts the
original back. (Don't pick the `[Godot]` copy from the material list: that puts it on the faces in place of the
original.)

## 5. Export the "after" version

1. **File › Export › glTF 2.0** again.
2. This time *tick* **Godot-ready Materials** (it's on by default).
3. Save as `crate_2_after.glb` in the same `drop_glb_here` folder.

## 6. Look at it in Godot

1. Open Godot 4.6, choose **Import**, and pick `examples/godot_preview/project.godot`. Open it and let it import.
2. Press **Play** (F5). Both crates appear side by side.
   - **Drag** to orbit, **scroll** to zoom, **Space** for a turntable.
   - **C** shows the collision box.

Compare them with Blender:
- the wood should be warm, with vertical planks;
- the metal frame should show worn, scratched edges and small dents.

The "before" crate has grey, sideways planks and clean paint.

To check what Godot built, double-click a .glb in the FileSystem dock:
- you'll see `SupplyCrate` as a **StaticBody3D** with a **CollisionShape3D** (BoxShape3D);
- the materials keep their Blender names (`Crate_Wood`, not `Crate_Wood [Godot]`).

## Try breaking it

- Change the Hue/Saturation on Crate_Wood. The panel shows **Update Godot Copy**. Until you press it, exports use the
  original material.
- Plug a Noise Texture into Crate_Light's Emission Color. The inspector warns that Godot would get a solid white glow,
  and Fix bakes it.

## Rebuilding the example

`build_supply_crate.py` regenerates the .blend and textures from scratch:

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" --background --factory-startup --python examples\supply_crate\build_supply_crate.py
```
