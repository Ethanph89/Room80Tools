# Changelog

## 0.2.0

Much less to read, plus a starting texture.

- Every step now shows one status line, one big button for the recommended action and only the choices that
  matter. Explanations moved behind a new **Explain** button (next to the step title); options that are rarely
  needed stay under **More options**.
- Shorter names for the seam groups ("Shape cuts", "Needed to lie flat", "Less stretch", ...) in the panel and the
  viewport legend. A group's reason shows when you open it with the arrow.
- The stretch check lists only the pieces that need attention.
- Texel density: when the object doesn't fit, one-click **Use N px/m** and **Use 4096** buttons.
- Final check: passed checks are summed up in one line; pieces that don't fit point you back to the density step.
- New: **Finish** saves a starting texture at the chosen size next to the .blend (`textures/<Object>_BaseColor.png`):
  UV outlines on grey (default), plain grey, or Blender's colour grid. It never overwrites an existing file unless
  you tick **Replace the existing file**.
- New: **Finish** can also plug the texture into the object's material (Base Color, reading the first UV map), or
  make a material if it has none. A material that already has a Base Color texture is left alone.
- New: **Show Texture** switches the 3D View to solid shading with texture colours.
- New preferences: texture folder, and whether to make the texture and material by default.
- The step bar now ticks off the "look" steps (1 and 4) when you move on from them.

## 0.1.0

First version.

- Eight-step guided walkthrough in the 3D View and UV Editor sidebars (tab "UV Guide").
- Mesh analysis in plain words: shape recognition (flat panels, boxes, cylinders, balls), hard edges, materials,
  holes, and fixable problems (uneven scale, flat shading, collapsed and non-manifold faces).
- Colour-coded seam suggestions with reasons (hard edges, material borders, recognised shapes, hidden areas, cuts so
  every piece can lie flat, stretch-reducing cuts), previewed in the viewport and applied in one undo step.
- Recommended unwrap method with an explanation.
- Stretch heatmap, per-piece verdicts and suggested cuts for stretched pieces.
- Orient pieces so up is up, straighten grid pieces, line up nearly straight pieces; checker preview with up-arrows.
- Texel density: set, measure, match across selected objects, with a "will it fit" check.
- Packing with mipmap-safe padding.
- Final checklist and optional lightmap UV (UV2) for Godot's LightmapGI.
