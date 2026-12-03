# Export preview (Godot 4.6)

A throwaway Godot project for checking exports from Blender. It isn't part of any game.

1. Put `.glb` files in `drop_glb_here/`.
2. Open this folder's `project.godot` in Godot 4.6 and press **Play**.

Every file appears side by side, labelled with its name, under lighting set up to resemble Blender's (AgX tone
mapping, a sky and a sun).

| Input | Action |
|---|---|
| Drag | orbit |
| Wheel | zoom |
| Space | turntable |
| C | show or hide collision shapes |
| R | reload the files |

The .glb files and Godot's `.godot/` cache are git-ignored, so the folder stays clean.
