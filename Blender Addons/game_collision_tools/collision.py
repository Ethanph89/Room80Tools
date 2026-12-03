# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender-side helpers: which objects are collision, who owns them, and creating/reading them.

Vocabulary used across the add-on:
- shape: a mesh object tagged as collision (object.game_collision.role == 'SHAPE').
- owner/body: the object a shape is parented to. In Godot it becomes the physics
  body (StaticBody3D, RigidBody3D...) and its own mesh becomes a child of the body.
- body frame: the owner's world location and rotation, without its scale. Godot
  physics bodies can't be scaled, so everything is measured in this frame and any
  scale is baked into the shapes.
"""

import bpy
import numpy as np
from mathutils import Matrix, Vector

from . import geometry, prefs
from .props import SHAPE_LABELS

# Object types that can own collision (become a physics body in Godot).
OWNER_TYPES = {'MESH', 'EMPTY', 'CURVE', 'SURFACE', 'FONT', 'META'}
# Object types we can read geometry from.
GEOMETRY_TYPES = {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}

NAME_PART = {'BOX': "ColBox", 'SPHERE': "ColSphere", 'CAPSULE': "ColCapsule", 'CYLINDER': "ColCylinder",
             'CONVEX': "ColHull", 'TRIMESH': "ColTrimesh"}

# Godot's scene importer treats nodes whose names end in these (after "-", "_" or "$")
# specially, see _teststr in editor/import/3d/resource_importer_scene.cpp.
GODOT_SUFFIXES = ("noimp", "colonly", "convcolonly", "convcol", "col", "rigid", "navmesh", "occonly", "occ",
                  "vehicle", "wheel", "loop", "cycle")


def is_shape(obj):
    return obj is not None and obj.type == 'MESH' and obj.game_collision.role == 'SHAPE'


def shape_kind(obj):
    return obj.game_collision.shape


def owner_of(shape):
    """The nearest parent that is not itself a collision shape (or None)."""
    p = shape.parent
    while p is not None and is_shape(p):
        p = p.parent
    return p


def owner_problem(owner):
    """Why this object can't own collision, or None if it can."""
    if owner is None:
        return "has no parent"
    if owner.type not in OWNER_TYPES:
        return "is parented to a {} object".format(owner.type.lower().replace('_', ' '))
    if any(m.type == 'ARMATURE' and m.show_viewport for m in getattr(owner, "modifiers", ())):
        return "is parented to a skinned (rigged) mesh"
    return None


def body_owner(shape):
    """The owner whose body this shape belongs to, or None if it exports as its own body."""
    owner = owner_of(shape)
    if owner is None or owner_problem(owner):
        return None
    return owner


def shapes_of(owner):
    """Collision shapes that belong to this owner (direct children, plus children of those)."""
    out = []
    stack = list(owner.children)
    while stack:
        c = stack.pop()
        if is_shape(c):
            out.append(c)
            stack.extend(c.children)
    return sorted(out, key=lambda o: o.name)


def is_body(obj):
    return obj is not None and not is_shape(obj) and owner_problem(obj) is None and any(
        is_shape(c) for c in obj.children)


def body_settings_object(obj):
    """The object whose body settings apply when `obj` is selected."""
    if is_shape(obj):
        return body_owner(obj) or obj
    return obj


def all_shapes(objects=None):
    return [o for o in (objects if objects is not None else bpy.data.objects) if is_shape(o)]


def body_frame(obj):
    """World matrix of `obj` with its scale removed."""
    loc, rot, _ = obj.matrix_world.decompose()
    return Matrix.LocRotScale(loc, rot, None)


def relative_trs(frame, obj):
    """(translation, rotation, scale) of obj in `frame`. Scale includes anything inherited."""
    return (frame.inverted_safe() @ obj.matrix_world).decompose()


def godot_suffix_in_name(name):
    """Return the Godot import suffix this name ends with, or None."""
    what = name.replace('.', '_')
    while what and (what[-1].isdigit() or what[-1] <= ' ' or what[-1] == '_'):
        what = what[:-1]
    low = what.lower()
    for s in GODOT_SUFFIXES:
        if low.endswith("-" + s) or low.endswith("_" + s) or ("$" + s) in low:
            return s
    return None


# --------------------------------------------------------------------------
# Reading geometry
# --------------------------------------------------------------------------

def evaluated_geometry(obj, depsgraph, polygons=False):
    """Vertices (local space, modifiers applied) and triangles, or polygons when asked.

    Returns (verts (N, 3) float64, faces). faces is an (M, 3) int array of
    triangles, or a list of tuples when polygons=True.
    """
    eval_obj = obj.evaluated_get(depsgraph)
    mesh = eval_obj.to_mesh()
    try:
        n = len(mesh.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        mesh.vertices.foreach_get("co", co)
        verts = co.reshape(-1, 3)
        if polygons:
            faces = [tuple(p.vertices) for p in mesh.polygons]
        else:
            mesh.calc_loop_triangles()
            t = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int64)
            mesh.loop_triangles.foreach_get("vertices", t)
            faces = t.reshape(-1, 3)
        return verts, faces
    finally:
        eval_obj.to_mesh_clear()


def transform_points(matrix, points):
    m = np.array(matrix, dtype=np.float64)
    pts = np.asarray(points, dtype=np.float64)
    return pts @ m[:3, :3].T + m[:3, 3]


def points_in_frame(obj, frame, depsgraph):
    """obj's evaluated vertices and triangles expressed in `frame`."""
    verts, tris = evaluated_geometry(obj, depsgraph)
    to_frame = frame.inverted_safe() @ obj.matrix_world
    return transform_points(to_frame, verts), tris


def local_bounds(obj, depsgraph):
    """Bounding box of the evaluated mesh in the object's own space."""
    verts, _ = evaluated_geometry(obj, depsgraph)
    if len(verts) == 0:
        z = np.zeros(3)
        return z, z
    return verts.min(axis=0), verts.max(axis=0)


def min_thickness_for(points):
    """Thinnest a generated shape may be: 1 % of the object's size, at least 1 mm."""
    if len(points) == 0:
        return 0.001
    return max(geometry.diagonal(points) * 0.01, 0.001)


# --------------------------------------------------------------------------
# Creating shapes
# --------------------------------------------------------------------------

def ensure_collection(context, owner=None):
    """Collection that new shapes go into."""
    if not prefs.get("use_collection", context):
        if owner is not None and owner.users_collection:
            return owner.users_collection[0]
        return context.scene.collection
    name = prefs.get("collection_name", context) or prefs.DEFAULTS["collection_name"]
    coll = bpy.data.collections.get(name)
    if coll is None or coll.library is not None:
        coll = bpy.data.collections.new(name)
        coll.color_tag = 'COLOR_05'
    if coll not in context.scene.collection.children_recursive:
        context.scene.collection.children.link(coll)
    return coll


def style_shape(obj):
    """Make a shape look like collision: wireframe, never rendered, no shadows."""
    obj.display_type = 'WIRE'
    obj.show_in_front = False
    obj.hide_render = True
    obj.visible_shadow = False
    obj.visible_camera = False
    obj.visible_diffuse = False
    obj.visible_glossy = False
    obj.visible_transmission = False
    obj.visible_volume_scatter = False


def shape_name(owner, kind, index=None):
    base = (owner.name if owner else "Collision") + "_" + NAME_PART[kind]
    return base if index is None else "{}_{:02d}".format(base, index)


def create_shape(context, owner, kind, verts, faces, matrix_world, name=None):
    """Create a tagged, styled collision object parented to `owner` (keeps matrix_world)."""
    name = name or shape_name(owner, kind)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(map(float, v)) for v in verts], [], [tuple(map(int, f)) for f in faces])
    mesh.validate(clean_customdata=False)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    ensure_collection(context, owner).objects.link(obj)
    style_shape(obj)
    obj.game_collision.role = 'SHAPE'
    obj.game_collision.shape = kind
    if owner is not None:
        obj.parent = owner
        obj.matrix_parent_inverse = owner.matrix_world.inverted_safe()
    obj.matrix_world = matrix_world
    return obj


def remove_shapes(owner):
    """Delete the collision shapes owned by `owner`. Returns how many were removed."""
    shapes = shapes_of(owner)
    for s in shapes:
        mesh = s.data
        bpy.data.objects.remove(s, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
    return len(shapes)


def set_mesh(obj, verts, faces):
    """Replace obj's mesh data (keeps the object, its transform and modifiers)."""
    old = obj.data
    mesh = bpy.data.meshes.new(old.name if old else obj.name)
    mesh.from_pydata([tuple(map(float, v)) for v in verts], [], [tuple(map(int, f)) for f in faces])
    mesh.validate(clean_customdata=False)
    mesh.update()
    obj.data = mesh
    if old is not None and old.users == 0:
        bpy.data.meshes.remove(old)
        mesh.name = obj.name


# --------------------------------------------------------------------------
# Reading shapes back (used by export, validation and Apply Scale)
# --------------------------------------------------------------------------

class ShapeInFrame:
    """A collision shape measured in a body frame, ready to export.

    translation/rotation place the shape in the frame (Blender axes, no scale).
    For primitives `params` holds the baked size; for CONVEX/TRIMESH `verts`
    and `tris` hold baked vertices in the shape's own (unscaled) space.
    """

    def __init__(self, obj, kind, translation, rotation, params=None, verts=None, tris=None,
                 exact=True, mirrored=False):
        self.obj = obj
        self.kind = kind
        self.translation = translation
        self.rotation = rotation
        self.params = params
        self.verts = verts
        self.tris = tris
        self.exact = exact
        self.mirrored = mirrored

    def volume_and_centroid(self):
        """Volume and centre (in the frame), used for the automatic balance point."""
        rot = self.rotation.to_matrix()
        if self.kind in geometry.PRIMITIVES:
            vol = geometry.primitive_volume(self.kind, self.params)
            return vol, np.array(self.translation)
        hull = geometry.convex_hull(self.verts) if self.kind == 'CONVEX' else None
        if hull is not None:
            vol, c = hull.volume, hull.centroid()
        else:
            vol, c = geometry.mesh_volume_centroid(self.verts, self.tris)
            if vol <= 0:
                lo, hi = geometry.bounds(self.verts)
                vol, c = float(np.prod(np.maximum(hi - lo, 1e-6))), (lo + hi) * 0.5
        return vol, np.array(self.translation) + np.array(rot @ Vector(c))


def read_shape(obj, frame, depsgraph):
    """Measure a collision shape in `frame`, baking any scale into its size or vertices."""
    kind = shape_kind(obj)
    t, q, s = relative_trs(frame, obj)
    mirrored = (s.x * s.y * s.z) < 0
    if kind in geometry.PRIMITIVES:
        lo, hi = local_bounds(obj, depsgraph)
        params, exact = geometry.params_from_bounds(kind, lo, hi, s)
        centre = Vector(((lo + hi) * 0.5 * np.array(s)).tolist())
        return ShapeInFrame(obj, kind, t + q @ centre, q, params=params, exact=exact, mirrored=mirrored)
    verts, tris = evaluated_geometry(obj, depsgraph)
    verts = verts * np.array(s)
    if mirrored and len(tris):
        tris = tris[:, ::-1]
    return ShapeInFrame(obj, kind, t, q, verts=verts, tris=np.asarray(tris), mirrored=mirrored)


def describe(kind):
    return SHAPE_LABELS.get(kind, kind)
