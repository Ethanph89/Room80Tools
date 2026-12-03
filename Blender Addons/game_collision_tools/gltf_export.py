# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes collision into glTF exports as OMI_physics_body + OMI_physics_shape.

Why these extensions: Godot 4.6's glTF importer turns them into real physics
nodes (StaticBody3D / AnimatableBody3D / RigidBody3D / Area3D with
CollisionShape3D children holding Box/Sphere/Capsule/Cylinder/ConvexPolygon/
ConcavePolygon shapes). See modules/gltf/extensions/physics in Godot's source.

What an owner with collision becomes in the glTF (and so in Godot):

    Crate                 node with OMI_physics_body.motion (no mesh, no scale)
    ├── Crate_Mesh        the visible mesh, carrying the owner's scale, plus its children
    └── Crate_ColBox      node with OMI_physics_body.collider -> a shape in OMI_physics_shape

Godot replaces a node that has a physics body with the body node and drops
that node's mesh, which is why the mesh moves to a child. Bodies can't be
scaled in Godot, so scale is baked into the shapes.

Exports without collision objects are left completely untouched.
"""

import math

import bpy
import numpy as np
from mathutils import Matrix, Quaternion, Vector

from . import collision, geometry

EXT_BODY = "OMI_physics_body"
EXT_SHAPE = "OMI_physics_shape"
MOTION_TYPES = {'STATIC': "static", 'KINEMATIC': "kinematic", 'DYNAMIC': "dynamic"}

# Godot's capsules and cylinders run along their local +Y. Converting to glTF's
# Y-up turns Blender's local Z into glTF's local Y, so no extra turn is needed.
# Without that conversion, this turn points Y along Blender's Z instead.
_ALIGN_WITHOUT_YUP = Quaternion((1.0, 0.0, 0.0), math.radians(90.0))


# --------------------------------------------------------------------------
# Blender -> glTF axis conversion (mirrors io_scene_gltf2 blender/exp/nodes.py)
# --------------------------------------------------------------------------

def convert_location(v, yup):
    return [float(v[0]), float(v[2]), float(-v[1])] if yup else [float(v[0]), float(v[1]), float(v[2])]


def convert_rotation(q, yup):
    """Blender quaternion -> glTF [x, y, z, w]."""
    if yup:
        q = Quaternion((q[0], q[1], q[3], -q[2]))
    q = q.normalized()
    return [float(q.x), float(q.y), float(q.z), float(q.w)]


def swap_scale_axes(s, yup):
    """Blender scale <-> glTF scale (the swap is its own inverse)."""
    return (float(s[0]), float(s[2]), float(s[1])) if yup else (float(s[0]), float(s[1]), float(s[2]))


def convert_points(points, yup):
    p = np.asarray(points, dtype=np.float64)
    if yup:
        p = np.stack((p[:, 0], p[:, 2], -p[:, 1]), axis=1)
    return p


def _is_identity_rotation(r):
    return abs(r[0]) < 1e-9 and abs(r[1]) < 1e-9 and abs(r[2]) < 1e-9


class glTF2ExportUserExtension:
    """Found by io_scene_gltf2 on our add-on module and instantiated once per export."""

    def __init__(self):
        # Imported here so the add-on loads even if the glTF add-on is disabled.
        from io_scene_gltf2.io.com import gltf2_io, constants
        from io_scene_gltf2.io.com.gltf2_io_extensions import ChildOfRootExtension, Extension
        from io_scene_gltf2.io.exp.binary_data import BinaryData
        self._io = gltf2_io
        self._const = constants
        self._Extension = Extension
        self._ChildOfRoot = ChildOfRootExtension
        self._BinaryData = BinaryData
        self._active = False

    # ---- hooks -------------------------------------------------------------

    def pre_export_hook(self, export_settings):
        self._active = False
        if not any(collision.is_shape(o) for o in bpy.data.objects):
            return  # nothing of ours: leave the export exactly as it would be without this add-on
        self._active = True
        # With "Export collision" off, collision objects are still left out of the file
        # (they're invisible helpers, not art), but no physics is written.
        scene = bpy.context.scene
        settings = getattr(scene, "game_collision", None)
        self._write = bool(settings is None or settings.export_enabled)
        self._yup = bool(export_settings.get('gltf_yup', True))
        self._depsgraph = bpy.context.evaluated_depsgraph_get()
        self._body_visual = {}      # id(body node) -> (body node, visual node)
        self._mesh_cache = {}
        self._log = export_settings.get('log')

    def gather_tree_filter_tag_hook(self, vtree, export_settings):
        """Drop collision objects from the normal export; they're rebuilt under their body."""
        if not self._active:
            return
        kept = {n.blender_object for n in vtree.nodes.values()
                if n.keep_tag and isinstance(n.blender_object, bpy.types.Object)}
        for n in vtree.nodes.values():
            obj = n.blender_object
            if not isinstance(obj, bpy.types.Object) or not collision.is_shape(obj):
                continue
            owner = collision.body_owner(obj)
            if not self._write or (owner is not None and owner in kept):
                n.keep_tag = False
            # Otherwise it stays and becomes a body of its own in gather_node_hook.

    def gather_node_hook(self, node, blender_object, export_settings):
        if not self._active or not self._write or not isinstance(blender_object, bpy.types.Object):
            return
        try:
            if collision.is_shape(blender_object):
                self._make_standalone_body(node, blender_object)
            elif collision.owner_problem(blender_object) is None:
                shapes = collision.shapes_of(blender_object)
                if shapes:
                    self._make_body(node, blender_object, shapes)
        except Exception as exc:
            if self._log is not None:
                self._log.error("Game Collision Tools: couldn't export collision for '{}': {}".format(
                    blender_object.name, exc))
            raise

    def gather_gltf_hook(self, active_scene_idx, scenes, animations, export_settings):
        """Point scale and shape-key animation at the visible mesh, not the (unscalable) body."""
        if not self._active or not self._write or not self._body_visual:
            return
        for animation in animations or []:
            for channel in animation.channels or []:
                target = channel.target
                if target is None or not isinstance(target.node, self._io.Node):
                    continue
                pair = self._body_visual.get(id(target.node))
                if pair and target.path in ('scale', 'weights'):
                    target.node = pair[1]

    # ---- building ----------------------------------------------------------

    def _node_scale_in_blender_axes(self, node):
        if not node.scale:
            return Vector((1.0, 1.0, 1.0))
        return Vector(swap_scale_axes(node.scale, self._yup))

    def _make_body(self, node, owner, shapes):
        # The body sits where the owner is, minus the scale the exporter gave this node.
        scale = self._node_scale_in_blender_axes(node)
        frame = owner.matrix_world @ Matrix.Diagonal(scale).to_4x4().inverted_safe()

        children = list(node.children or [])
        if node.mesh is not None or node.camera is not None or node.scale:
            visual = self._io.Node(
                camera=node.camera, children=children or None, extensions=None, extras=None, matrix=None,
                mesh=node.mesh, name=node.name + ("_Mesh" if node.mesh is not None else "_Visual"),
                rotation=None, scale=node.scale, skin=node.skin, translation=None, weights=node.weights)
            node.mesh = node.camera = node.skin = node.weights = None
            node.scale = None
            children = [visual]
            self._body_visual[id(node)] = (node, visual)

        settings = owner.game_collision
        trigger = settings.body_type == 'TRIGGER'
        infos = [collision.read_shape(s, frame, self._depsgraph) for s in shapes]
        shape_nodes = [self._shape_node(info, trigger, info.obj.name) for info in infos]
        node.children = children + shape_nodes
        self._set_body(node, settings, infos, shape_nodes)

    def _make_standalone_body(self, node, shape):
        scale = self._node_scale_in_blender_axes(node)
        frame = shape.matrix_world @ Matrix.Diagonal(scale).to_4x4().inverted_safe()
        node.mesh = node.skin = node.weights = None
        node.scale = None
        settings = shape.game_collision
        info = collision.read_shape(shape, frame, self._depsgraph)
        shape_node = self._shape_node(info, settings.body_type == 'TRIGGER', shape.name + "_Shape")
        node.children = list(node.children or []) + [shape_node]
        self._set_body(node, settings, [info], [shape_node])

    def _set_body(self, node, settings, infos, shape_nodes):
        if settings.body_type == 'TRIGGER':
            # An Area3D. Listing the member shapes keeps the dict non-empty (the exporter
            # strips empty ones) and is the OMI "compound trigger" form Godot reads.
            body = {"trigger": {"nodes": list(shape_nodes)}}
        else:
            motion = {"type": MOTION_TYPES[settings.body_type]}
            if settings.body_type == 'DYNAMIC':
                motion["mass"] = float(settings.mass)
                if settings.center_of_mass == 'AUTO' and infos:
                    weighted = [info.volume_and_centroid() for info in infos]
                    total = sum(w for w, _ in weighted)
                    if total > 0:
                        com = sum(w * c for w, c in weighted) / total
                        motion["centerOfMass"] = convert_location(com, self._yup)
            body = {"motion": motion}
        if node.extensions is None:
            node.extensions = {}
        node.extensions[EXT_BODY] = self._Extension(EXT_BODY, body, required=False)

    def _shape_node(self, info, trigger, name):
        rotation = info.rotation
        if info.kind in geometry.PRIMITIVES and not self._yup:
            rotation = rotation @ _ALIGN_WITHOUT_YUP
        t = convert_location(info.translation, self._yup)
        r = convert_rotation(rotation, self._yup)
        shape = self._ChildOfRoot(name=EXT_SHAPE, path=["shapes"], extension=self._shape_dict(info),
                                  required=False)
        role = "trigger" if trigger else "collider"
        return self._io.Node(
            camera=None, children=None,
            extensions={EXT_BODY: self._Extension(EXT_BODY, {role: {"shape": shape}}, required=False)},
            extras=None, matrix=None, mesh=None, name=name,
            rotation=None if _is_identity_rotation(r) else r,
            scale=None, skin=None,
            translation=None if all(abs(x) < 1e-12 for x in t) else t,
            weights=None)

    def _shape_dict(self, info):
        p = info.params
        if info.kind == 'BOX':
            size = p['size']
            return {"type": "box", "box": {"size": [float(size[0]), float(size[2]), float(size[1])]}}
        if info.kind == 'SPHERE':
            return {"type": "sphere", "sphere": {"radius": float(p['radius'])}}
        if info.kind == 'CAPSULE':
            r = float(p['radius'])
            return {"type": "capsule", "capsule": {"radius": r, "height": max(float(p['height']), 2 * r)}}
        if info.kind == 'CYLINDER':
            return {"type": "cylinder", "cylinder": {"radius": float(p['radius']), "height": float(p['height'])}}
        if info.kind == 'CONVEX':
            hull, _ = geometry.safe_hull(info.verts, collision.min_thickness_for(info.verts))
            if hull is None:
                raise ValueError("'{}' has no usable vertices".format(info.obj.name))
            mesh = self._mesh(info.obj.name, hull.verts, hull.triangles())
            return {"type": "convex", "convex": {"mesh": mesh}}
        if info.kind == 'TRIMESH':
            if len(info.tris) == 0:
                raise ValueError("'{}' has no faces".format(info.obj.name))
            mesh = self._mesh(info.obj.name, info.verts, info.tris)
            return {"type": "trimesh", "trimesh": {"mesh": mesh}}
        raise ValueError(info.kind)

    def _mesh(self, name, verts, tris):
        """A positions-only glTF mesh for a convex or trimesh shape (shared when identical)."""
        pts = convert_points(verts, self._yup).astype(np.float32)
        tris = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
        used = np.unique(tris)
        remap = -np.ones(len(pts), dtype=np.int64)
        remap[used] = np.arange(len(used))
        pts = np.ascontiguousarray(pts[used])
        tris = remap[tris]
        key = (pts.tobytes(), tris.tobytes())
        cached = self._mesh_cache.get(key)
        if cached is not None:
            return cached
        C = self._const
        big = len(pts) > 65535
        idx = np.ascontiguousarray(tris.ravel().astype(np.uint32 if big else np.uint16))
        positions = self._io.Accessor(
            buffer_view=self._BinaryData(pts.tobytes(), C.BufferViewTarget.ARRAY_BUFFER),
            byte_offset=None, component_type=C.ComponentType.Float, count=len(pts), extensions=None,
            extras=None, max=[float(x) for x in pts.max(axis=0)], min=[float(x) for x in pts.min(axis=0)],
            name=None, normalized=None, sparse=None, type=C.DataType.Vec3)
        indices = self._io.Accessor(
            buffer_view=self._BinaryData(idx.tobytes(), C.BufferViewTarget.ELEMENT_ARRAY_BUFFER),
            byte_offset=None,
            component_type=C.ComponentType.UnsignedInt if big else C.ComponentType.UnsignedShort,
            count=len(idx), extensions=None, extras=None, max=None, min=None, name=None, normalized=None,
            sparse=None, type=C.DataType.Scalar)
        primitive = self._io.MeshPrimitive(attributes={"POSITION": positions}, extensions=None, extras=None,
                                           indices=indices, material=None, mode=4, targets=None)
        mesh = self._io.Mesh(extensions=None, extras=None, name=name, primitives=[primitive], weights=None)
        self._mesh_cache[key] = mesh
        return mesh


# --------------------------------------------------------------------------
# Option in the glTF export dialog
# --------------------------------------------------------------------------

_PANEL_KEY = "Game Collision Tools"


def draw_export(context, layout):
    header, body = layout.panel("GCT_gltf_export_options", default_closed=True)
    header.use_property_split = False
    header.prop(context.scene.game_collision, "export_enabled", text="Game Collision (Godot)")
    if body is not None:
        col = body.column(align=True)
        col.active = context.scene.game_collision.export_enabled
        count = sum(1 for o in context.scene.objects if collision.is_shape(o))
        col.label(text="{} collision shape{} in this scene".format(count, "" if count == 1 else "s"))
        col.label(text="Written as OMI physics; Godot 4 builds the bodies.")


def register_export_panel():
    try:
        from io_scene_gltf2 import exporter_extension_layout_draw
    except Exception:
        return
    exporter_extension_layout_draw[_PANEL_KEY] = draw_export


def unregister_export_panel():
    try:
        from io_scene_gltf2 import exporter_extension_layout_draw
    except Exception:
        return
    exporter_extension_layout_draw.pop(_PANEL_KEY, None)
