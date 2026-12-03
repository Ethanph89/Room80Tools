# Changelog

## 0.2.3

- Merging shaders now mixes only the inputs Godot reads (colour, metallic, roughness, alpha, normal, emission).
  Inputs Godot ignores, such as Coat, keep the first shader's value, so the copy no longer has leftover red nodes.
- **Look inside** (eye icon next to the copy) shows the Godot copy, and **Back to …** puts the original back. A copy
  left in a slot by picking it from the material list gets the same Back button, and exports treat it like the
  original would be treated.
- Copies made by an older version of the fixer show **Update Godot Copy**.
- Rebuilding or deleting a copy also deletes its baked images, even if an Image Editor is showing one (no more
  `.001` images piling up).

## 0.2.2

- The panel warns when a material is in more than one slot of an object ("In Slots 1 and 2 of …"). That's
  usually a slip: picking a material from the list next to its name replaces the current slot's material. When it
  stops render baking, the reason names the slot whose faces are the problem.

## 0.2.1

- A Godot copy can no longer export anything worse than the original. If merging shaders needs render baking that
  isn't possible (for example, tiling UVs), the shaders stay unmerged, the other fixes still apply, and the panel says
  why. Previously Fix All could keep a merged copy that exported plain white and showed it as Fixed.
- Shader rows show "not fixable" up front when the merge would need render baking that can't happen.

## 0.2.0

- **Fix and Fix All** build a "Godot copy" of the material. Blender's glTF export uses the copy automatically, and
  your original material is never changed. Each problem is fixed the cheapest exact way:
  - plain-value maths is simplified to one value;
  - per-pixel node chains on images (Color Ramp, Hue/Saturation, Invert, Curves, Math, Mix…) and wrong colour spaces
    are computed directly from the image pixels;
  - procedural textures, bump and mixed shaders are render-baked with Cycles;
  - Mix Shader / Diffuse / Glossy setups are merged into one Principled BSDF first.
- **Move Mapping into UVs**: one click moves a Mapping node into the mesh's UVs (keeps full texture detail).
- The Godot copy is checked against the original; when the material or mesh changes it's marked out of date and
  exports fall back to the original until you press **Update Godot Copy**.
- Export dialog: a **Godot-ready Materials** checkbox turns the copies on or off for an export.
- Shorter panel: one status line, one big button, and reasons behind an **Explain** toggle.
- Verify checks the Godot copy when there is one.

## 0.1.0

First version.

- Node overlay in the Shader Editor: coloured outlines and labels showing what reaches Godot 4.6.
- "Godot Export" sidebar tab: one row per material input, with a reason and a fix for each problem.
- Verify: exports the material with Blender's own glTF exporter and compares the result with the prediction.
- Scene check that lists every material on visible objects.
- Compact panel in Material Properties.
