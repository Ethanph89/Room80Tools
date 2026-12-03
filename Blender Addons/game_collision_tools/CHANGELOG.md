# Changelog

## 0.1.1

- Simple concave runs CoACD in the background: Blender stays responsive, the status bar says what is happening,
  and Esc stops waiting.
- Lighter CoACD settings: about 5x faster on typical props with practically the same fit.
- Tests now also run the bundled CoACD wheel.

## 0.1.0

First version.

- Generate collision for selected objects: Auto (tightest primitive), box, sphere, capsule, cylinder, convex hull
  (with a point budget), Simple concave (convex pieces via bundled CoACD, with a built-in fallback) and Complex concave
  (triangle mesh, optionally simplified with a Decimate modifier).
- Trigger areas and invisible walls at the 3D cursor; turn your own meshes into collision.
- Collision shapes are normal objects: parented to their object, in a Collision collection, shown as wireframe,
  never rendered. Re-hull, Apply Scale, Show/Hide, Remove.
- Body types (Static, Animated, Physics, Trigger area), mass and balance point.
- Check panel with plain-language warnings and fix buttons.
- Exports through Blender's glTF exporter as OMI_physics_body + OMI_physics_shape, which Godot 4.6 imports as
  StaticBody3D / AnimatableBody3D / RigidBody3D / Area3D with CollisionShape3D children. Exports without collision are
  unchanged.
