# Material Export Inspector (glTF to Godot)

Shows, right inside Blender's Shader Editor, which parts of a material survive the trip
**Blender → .glb → Godot 4.6**, and which get changed or lost on the way.

Built for Blender 5.0 (its bundled glTF exporter 5.0.x) and Godot 4.6 (checked against 4.6.1's importer source).

## Using it

1. Open the **Shader Editor** on any material.
2. Nodes get a coloured outline. When you're zoomed in far enough, they also get a label:

   | Colour | Meaning |
   |---|---|
   | Green: **Reaches Godot** | Arrives in Godot as you see it in Blender. |
   | Orange: **Changed** | Arrives, but looks or behaves differently in Godot. |
   | Purple: **Lost in Godot** | Written into the .glb, but Godot 4.6's importer ignores it. |
   | Red: **Lost at export** | Never makes it into the .glb. |

   The Principled BSDF's label sums up its inputs, for example "2 lost · 1 changed".
3. Press **N** and open the **Godot Export** tab in the sidebar. You get one row per material input (Base Color,
   Metallic, Normal…), each with:
   - what Godot will get
   - why anything is changed or lost
   - a **Fix** suggestion
   
   The magnifier button on each row selects and frames the nodes involved.
4. Press **Verify** to check the prediction against a real export. It exports only this material, using Blender's own
   glTF exporter, to a temporary folder that is deleted straight away. It then shows:
   - whether the real file matches the prediction
   - a plain list of what Godot will build from it
   - any warnings the exporter printed
5. **All Materials in View Layer** (in the same tab) lists every material on visible objects, worst first. Use it as a
   check before exporting.

There's also a compact version in **Material Properties > Godot Export Check**. To hide or show the outlines, use the
**Godot** toggle in the Shader Editor header.

## Common surprises it catches

- **Color Ramp / Hue-Saturation / Invert between an image and the shader:** the exporter grabs the image and
  silently skips everything in between.
- **Anything procedural on Metallic or Roughness** (Noise, math, etc.): the exporter leaves the value out and
  Godot then uses **1.0**, so the material becomes fully metallic or fully rough.
- **Procedural Emission Color:** the exporter falls back to **white**, so the whole surface glows.
- **Bump node:** the height image is exported *as a normal map*, so it looks wrong.
- **Mix Shader / two Principled BSDFs:** only one BSDF is exported.
- **Mapping or "Closest" filtering on textures other than Base Color:** Godot applies the Base Color texture's
  mapping and filtering to every texture.
- **Coat, Transmission, Sheen, Specular, IOR, Anisotropy:** exported, but Godot 4.6 ignores them.
- **Subsurface, Thin Film, Diffuse Roughness:** not part of glTF at all.
- **Wrong image color space:** data maps (roughness, metallic, normal) set to sRGB, or color maps set to
  Non-Color, look different in Godot.

## Settings

Edit > Preferences > Add-ons > Material Export Inspector:
- hide the green outlines (only show problems)
- hide the colour legend
- change outline width, label size and colours

## Notes

- The add-on never changes your materials. Its only data is whether the outlines are shown, which isn't saved into
  .blend files.
- Verify briefly adds a hidden helper object to the scene and removes it again. It needs Object Mode.
- Godot's rules live in `godot_rules/godot_4_6.json`, so a future Godot plugin can reuse them.
