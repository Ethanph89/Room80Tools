# Material Export Inspector (glTF to Godot)

Shows, right inside Blender's Shader Editor, which parts of a material survive the trip
**Blender → .glb → Godot 4.6**, and fixes what it can.

Built for Blender 5.0 (its bundled glTF exporter 5.0.x) and Godot 4.6 (checked against 4.6.1's importer source).
Want to see it in action first? Follow the [Supply Crate walkthrough](../../examples/supply_crate/WALKTHROUGH.md).

## Using it

Open the **Shader Editor** on a material and press **N** › **Godot Export**.

- The top line says how many inputs have problems and how many can be fixed.
- **Fix All** fixes everything it can. Each row also has its own **Fix** button.
- **Explain** shows why each input is changed or lost, and what Fix will do.
- **Verify** exports the material with Blender's own exporter and checks the result.
- Nodes get coloured outlines. Zoom in to see their labels.

| Colour | Meaning |
|---|---|
| Green: **Reaches Godot** | Arrives in Godot as you see it in Blender. **Fixed** means it's fixed in the Godot copy. |
| Orange: **Changed** | Arrives, but looks or behaves differently in Godot. |
| Purple: **Lost in Godot** | Written into the .glb, but Godot 4.6's importer ignores it. |
| Red: **Lost at export** | Never makes it into the .glb. |

## How fixing works

Fix never changes your material. It builds a **Godot copy** (`<name> [Godot]`), and when you export glTF the copy is
swapped in automatically, keeping your material's name. Each problem is fixed the cheapest exact way:

| Problem | What Fix does |
|---|---|
| Maths on plain values (Value × Value) | Works out the single value |
| Color Ramp, Hue/Saturation, Invert, Curves, Math, Mix… on an image | Computes the result from the image's pixels (exact, instant) |
| Data image set to sRGB, or colour image set to Non-Color | Re-saves the pixels so Godot reads what Blender shows |
| Noise/Voronoi/other procedural textures, Bump, ambient-occlusion tricks | Render-bakes with Cycles onto the UV map |
| Mix Shader, two Principled BSDFs, Diffuse/Glossy BSDF, Transparent mix | Merges into one Principled BSDF, then bakes as needed |
| Different filtering/repeat per texture | Gives every texture the same setting (Godot only has one per material) |
| Different or rotated Mapping per texture | Re-bakes onto the UV map, or use **Move Mapping into UVs** (the UV button) |

Render baking needs the material's faces laid out once inside the 0–1 UV square without overlaps; the panel tells you
when that isn't the case. Bake size and quality are in the add-on preferences.

If you change the material or mesh later, the copy is marked out of date and exports use the original until you
press **Update Godot Copy**. To turn the copies off for one export, untick **Godot-ready Materials** in the glTF
export dialog. To look inside a copy, use the eye icon next to its name (**Back to …** puts the original back); to
delete it, use the bin icon.

Switch between an object's materials with the **Slot** drop-down in the Shader Editor header. Picking a material
from the list next to its name *replaces* the material on that slot's faces. The panel warns when that has left one
material in two slots, or a Godot copy in a slot.

**What can't be fixed from Blender:** settings Godot's importer ignores (Coat, Transmission, Sheen, Specular, IOR,
Anisotropy) and effects that depend on the camera (Fresnel, Layer Weight, Light Path). Those need setting up in Godot.

## Other places

- **Material Properties › Godot Export Check**: status and Fix All without opening the Shader Editor.
- **Godot Export › All Materials**: every material on visible objects, worst first. Use it as a check before
  exporting.
- The **Godot** toggle in the Shader Editor header shows or hides the outlines.

## Settings

Edit › Preferences › Add-ons › Material Export Inspector:
- outline colours, width and label size
- whether to outline OK nodes, and whether to show the legend
- render bake size and samples, and the largest pixel bake

## Notes

- Godot copies and their baked images are saved in your .blend (the images are packed), so they travel with the file.
- Verify and render baking briefly add helper objects/materials and remove them again. Both need Object Mode.
- Godot's rules live in `godot_rules/godot_4_6.json`, so a future Godot plugin can reuse them.
