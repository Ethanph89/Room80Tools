# UV Unwrap Guide

A step-by-step walkthrough for UV unwrapping one mesh for a game (Blender → glTF → Godot). Instead of a toolbox, it
looks at the selected mesh, explains what it sees in plain words, recommends what to do next with a reason, and checks
the result. Nothing changes until you press a button that says so, every change is one undo step, and you can go back
to any step at any time.

Blender 5.0 or newer. No extra downloads; it only uses what ships with Blender.

## Where to find it

3D View → Sidebar (press **N**) → **UV Guide** tab. The same panel is in the UV Editor's sidebar.

Select a mesh object and press **Start**.

Each step shows what the guide found in a line or two and one big button for what it recommends. Press **Explain**
(next to the step title) to see why under every choice; rarely needed options are under **More options**. **Back**
and the numbered step buttons take you to any step.

## The steps

1. **Look at the mesh.** Describes the mesh ("a cylinder with two caps, standing upright", "12 edges are hard") and
   flags problems that would spoil the unwrap, each with a fix button: uneven object scale, a flat-shaded mesh where
   every edge is hard, collapsed faces, edges shared by three faces. It asks two questions: the texture size, and
   which sides of the model players rarely see.
2. **Choose the seams.** Suggests seams in colour-coded groups, previewed in the viewport before anything is changed.
   Each group says why:
   - **Hard edges** (red): the engine already splits the mesh there, so the seam is free.
   - **Material borders** (yellow): also already split in Godot.
   - **Shape cuts** (cyan): standard cuts for boxes, cylinders and balls, e.g. rings around a cylinder's caps and
     one straight seam down its hidden side.
   - **Hidden areas** (blue): cut around large areas facing a side you said is hidden.
   - **Needed to lie flat** (orange): closed shells, tubes and handles can't flatten without a cut.
   - **Less stretch** (green): short cuts from pointy spots, like the corners of a box or the tip of a cone.
   - **Your existing seams** (grey) and **Current UV layout** (purple).
   - **Stretch fixes** (pink): cuts suggested by the stretch check in step 4.

   Tick or untick each group; the "lie flat" and "stretch" cuts update to match. **Apply Seams** marks them in one undo
   step. Seams you added by hand are kept.
3. **Unwrap.** Recommends Angle Based for flat and simply curved pieces, or Minimum Stretch for rounded, organic ones,
   and says why. **Show UV Layout** opens a UV Editor next to the 3D View.
4. **Check for stretching.** A heatmap in the viewport (green good, yellow a little, red stretched) and a verdict for
   each piece. If pieces are stretched, **Suggest Cuts** adds cuts at the worst spots and takes you back to the seams.
5. **Straighten and orient.** Turns every piece so the model's up points up in the texture (for wood grain, bricks,
   text and trim sheets), straightens grid-like pieces into rectangles (Follow Active Quads) and lines up nearly
   straight ones. A checker with up-arrows shows the result in the viewport.
6. **Texel density.** Sets pixels per metre so objects look equally sharp, and can apply the same value to the other
   selected objects. It tells you if the object won't fit on the texture at that density and what to change. Or
   choose **Fill the texture** for an object with a texture of its own.
7. **Pack.** Packs with a gap of 1/128 of the texture size (16 px at 2048), so pieces don't bleed into each other in
   the smaller mipmaps. Rotation is off by default so up stays up.
8. **Finish.** A checklist: overlaps, pieces outside the 0–1 square, flipped faces, stretch, density, tiny pieces,
   UV map order, and roughly how many vertices Godot will end up with. Optionally creates a clean second UV map for
   Godot's LightmapGI.

   **Finish** also saves a **starting texture** at the chosen size, next to your .blend in a `textures` folder
   (`textures/<Object>_BaseColor.png`), and plugs it into the object's material. Choose what it looks like:
   - **UV outlines** (default): grey with the outline of every piece, to paint over in any image editor.
   - **Plain grey**: for painting from scratch, for example in Blender's Texture Paint.
   - **Test grid**: Blender's colour grid, to check stretching and sharpness on the real material.

   The .blend must be saved first, since the texture goes next to it. An existing texture file is reused, never
   overwritten, unless you tick **Replace the existing file** under **More options**. If the object has no material,
   one is made. Otherwise the texture goes into the existing material's Base Color, unless something is already
   plugged in there; then that material is left alone. **Show Texture** switches the 3D View to solid shading with
   texture colours, so you can see it without Material Preview.

## Godot notes

- Godot reads the first UV map as UV and the second as UV2. The guide keeps your main map first.
- For baked lighting with the lightmap UV from step 8, set **Light Baking** to **Static** in Godot's import settings.
  **Static Lightmaps** makes Godot generate its own UV2 instead.
- If your hard edges come from a Smooth by Angle *modifier*, keep **Apply Modifiers** on when exporting glTF.

## Preferences

Edit → Preferences → Add-ons → UV Unwrap Guide: default texture size, default texel density, default hidden sides,
whether to show the colour key in the viewport, and the starting texture defaults (make it or not, what it looks
like, connect it to a material or not, and the folder, relative to the .blend, default `textures`).

## What it stores

Nothing in your .blend file except the changes you apply: seams, UVs, the optional lightmap UV map, and at Finish the
starting texture (an image linked by a relative path) and the material nodes it adds. The texture file itself is
written next to the .blend. The guide's own state is kept for the current session only.

## Developers

Pure analysis code lives in `core/` (numpy only, no Blender calls besides reading mesh data) and is tested headless:

```powershell
& "C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" --background --factory-startup --python-exit-code 1 --python "Blender Addons\uv_unwrap_guide\tests\run_tests.py"
```
