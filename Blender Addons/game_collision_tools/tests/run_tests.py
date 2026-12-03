# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless tests for Game Collision Tools.

Run from the repo root:
  blender --background --factory-startup --python-exit-code 1 --python "Blender Addons/game_collision_tools/tests/run_tests.py"

Only writes to a temporary folder, which is deleted at the end. Exits non-zero on failure.
Set GODOT_BIN to a Godot 4.6+ executable to also import the exported file in a
throwaway Godot project (also in the temp folder) and check the bodies it builds.
"""

import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import traceback

import bpy
import numpy as np
from mathutils import Euler, Matrix, Quaternion, Vector

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON_DIR = os.path.dirname(HERE)
sys.path.insert(0, os.path.dirname(ADDON_DIR))

import game_collision_tools as gct  # noqa: E402
from game_collision_tools import collision, decompose, geometry, validate  # noqa: E402

TMP = tempfile.mkdtemp(prefix="gct_tests_")
RESULTS = []


def test(fn):
    RESULTS.append(fn)
    return fn


def close(a, b, tol=1e-4):
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    assert a.shape == b.shape and np.allclose(a, b, atol=tol), "{} != {}".format(a.tolist(), b.tolist())


# --------------------------------------------------------------------------
# Scene helpers
# --------------------------------------------------------------------------

def reset_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    enable_addon_entry()


def enable_addon_entry():
    """Make io_scene_gltf2 see this add-on (it scans preferences.addons + sys.modules)."""
    addons = bpy.context.preferences.addons
    if "game_collision_tools" not in addons:
        addons.new().module = "game_collision_tools"


def disable_addon_entry():
    addons = bpy.context.preferences.addons
    entry = addons.get("game_collision_tools")
    if entry is not None:
        addons.remove(entry)


def mesh_object(name, verts, faces, location=(0, 0, 0), rotation=(0, 0, 0), scale=(1, 1, 1)):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    ob.location = location
    ob.rotation_euler = rotation
    ob.scale = scale
    bpy.context.view_layer.update()
    return ob


def u_shape(name, **kw):
    """A U-shaped prism: concave, one connected closed mesh."""
    outline = [(0, 0), (3, 0), (3, 3), (2, 3), (2, 1), (1, 1), (1, 3), (0, 3)]
    n = len(outline)
    verts = [(x, y, 0.0) for x, y in outline] + [(x, y, 1.0) for x, y in outline]
    faces = [tuple(reversed(range(n))), tuple(range(n, 2 * n))]
    faces += [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    return mesh_object(name, verts, faces, **kw)


def select_only(*objs, active=None):
    for o in bpy.context.view_layer.objects:
        o.select_set(False)
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = active or (objs[-1] if objs else None)


def add(obj, shape, **kw):
    select_only(obj)
    res = bpy.ops.gct.add_collision(shape=shape, **kw)
    assert res == {'FINISHED'}, res
    bpy.context.view_layer.update()
    return collision.shapes_of(obj)


def export_glb(name, **kw):
    path = os.path.join(TMP, name + ".glb")
    bpy.ops.export_scene.gltf(filepath=path, export_format='GLB', **kw)
    return path


def read_glb(path):
    data = open(path, 'rb').read()
    magic, _version, length = struct.unpack_from('<4sII', data, 0)
    assert magic == b'glTF'
    off, doc, blob = 12, None, b''
    while off < length:
        clen, ctype = struct.unpack_from('<I4s', data, off)
        off += 8
        chunk = data[off:off + clen]
        off += clen
        if ctype == b'JSON':
            doc = json.loads(chunk)
        elif ctype == b'BIN\x00':
            blob = chunk
    return doc, blob


def accessor_array(doc, blob, index):
    acc = doc['accessors'][index]
    view = doc['bufferViews'][acc['bufferView']]
    comps = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4}[acc['type']]
    dtype = {5126: np.float32, 5123: np.uint16, 5125: np.uint32, 5121: np.uint8}[acc['componentType']]
    start = view.get('byteOffset', 0) + acc.get('byteOffset', 0)
    arr = np.frombuffer(blob, dtype=dtype, count=acc['count'] * comps, offset=start)
    return arr.reshape(-1, comps) if comps > 1 else arr


def node_local(n):
    t = n.get('translation', [0, 0, 0])
    r = n.get('rotation', [0, 0, 0, 1])
    s = n.get('scale', [1, 1, 1])
    return Matrix.LocRotScale(Vector(t), Quaternion((r[3], r[0], r[1], r[2])), Vector(s))


def world_matrices(doc):
    parent = {}
    for i, n in enumerate(doc['nodes']):
        for c in n.get('children', []):
            parent[c] = i
    out = {}

    def world(i):
        if i not in out:
            out[i] = (world(parent[i]) if i in parent else Matrix()) @ node_local(doc['nodes'][i])
        return out[i]

    for i in range(len(doc['nodes'])):
        world(i)
    return out, parent


def yup(v):
    return Vector((v[0], v[2], -v[1]))


def by_name(doc):
    return {n.get('name'): i for i, n in enumerate(doc['nodes'])}


def body_ext(node):
    return node.get('extensions', {}).get('OMI_physics_body')


# --------------------------------------------------------------------------
# Geometry
# --------------------------------------------------------------------------

@test
def geometry_fits():
    rot = np.array(Euler((0.3, 0.5, 0.7)).to_matrix())
    v, _ = geometry.box_mesh((2, 1, 0.5))
    pts = np.array(v) @ rot.T + [1, 2, 3]
    box = geometry.fit_box(pts)
    close(sorted(box.params['size']), [0.5, 1, 2])
    close(box.centre, [1, 2, 3])
    sph = geometry.fit_sphere(np.array(geometry.sphere_mesh(0.7)[0]) + [0, 0, 1])
    close(sph.params['radius'], 0.7)
    close(sph.centre, [0, 0, 1])
    cap = geometry.fit_round(np.array(geometry.capsule_mesh(0.3, 2.0)[0]) @ rot.T, 'CAPSULE')
    close([cap.params['radius'], cap.params['height']], [0.3, 2.0])
    assert abs(abs(float(cap.rotation[:, 2] @ rot[:, 2])) - 1) < 1e-4, "capsule axis wrong"
    cyl = geometry.fit_round(np.array(geometry.cylinder_mesh(0.5, 1.0)[0]), 'CYLINDER')
    close([cyl.params['radius'], cyl.params['height']], [0.5, 1.0])
    for mesh, expect in ((geometry.sphere_mesh(1), 'SPHERE'), (geometry.box_mesh((3, 1, 1)), 'BOX'),
                         (geometry.capsule_mesh(0.3, 3), 'CAPSULE'), (geometry.cylinder_mesh(1, 0.3), 'CYLINDER')):
        best, _ = geometry.fit_auto(np.array(mesh[0]))
        assert best.kind == expect, (best.kind, expect)


@test
def geometry_hulls():
    rng = np.random.default_rng(3)
    pts = rng.normal(size=(3000, 3))
    hull, added = geometry.reduce_hull(pts, 24)
    assert hull.vertex_count <= 24 and added == 0
    full = geometry.convex_hull(pts)
    assert hull.volume <= full.volume + 1e-9 and hull.volume > 0.9 * full.volume
    assert geometry.is_convex(hull.verts)
    cube = np.array(geometry.box_mesh((1, 1, 1))[0])
    assert geometry.is_convex(cube)
    assert not geometry.is_convex(np.vstack([cube, [[0, 0, 0.3]]]))
    assert geometry.convex_hull(cube).vertex_count == 8
    flat = rng.uniform(size=(40, 3))
    flat[:, 2] = 0
    hull, added = geometry.reduce_hull(flat, 16, 0.01)
    assert added > 0 and hull.vertex_count <= 16
    lo, hi = geometry.bounds(hull.verts)
    assert hi[2] - lo[2] >= 0.0099


@test
def geometry_builtin_decompose():
    reset_scene()
    ob = u_shape("U")
    verts, tris = collision.evaluated_geometry(ob, bpy.context.evaluated_depsgraph_get())
    pieces = decompose.builtin_decompose(verts, tris, max_parts=8, concavity=0.05)
    assert 2 <= len(pieces) <= 8, len(pieces)
    total = sum(geometry.convex_hull(p).volume for p in pieces)
    assert total < geometry.convex_hull(verts).volume * 0.9, "pieces should follow the U's gap"
    assert total >= 7.0 * 0.95, "pieces should still cover the U (volume 7)"


def _make_coacd_importable():
    """Use the bundled wheel (unpacked into the temp folder) when CoACD isn't installed."""
    try:
        import coacd  # noqa: F401
        return True
    except ImportError:
        pass
    import glob
    import platform
    import zipfile
    tag = {"Windows": "win_amd64", "Darwin": "macosx_11_0_arm64", "Linux": "manylinux_2_17_" + platform.machine()}
    wheels = glob.glob(os.path.join(ADDON_DIR, "wheels", "coacd-*{}*.whl".format(tag.get(platform.system(), "?"))))
    if not wheels:
        return False
    site = os.path.join(TMP, "coacd_site")
    zipfile.ZipFile(wheels[0]).extractall(site)
    sys.path.insert(0, site)
    return decompose.coacd_status()[0]


@test
def coacd_decompose():
    if not _make_coacd_importable():
        print("SKIP coacd_decompose (no CoACD wheel for this platform)")
        return
    reset_scene()
    bpy.ops.mesh.primitive_torus_add()
    torus = bpy.context.active_object
    verts, tris = collision.evaluated_geometry(torus, bpy.context.evaluated_depsgraph_get())
    pieces, backend = decompose.decompose(verts, tris, max_parts=16, concavity=0.05, part_points=32,
                                          backend='COACD')
    assert backend == 'COACD' and 4 <= len(pieces) <= 16, (backend, len(pieces))
    total = sum(geometry.convex_hull(p).volume for p in pieces)
    assert total < 0.7 * geometry.convex_hull(verts).volume, "pieces should leave the torus's hole empty"
    shapes = add(torus, 'DECOMPOSE', max_parts=16, hull_points=32)   # operator path picks CoACD too
    assert len(shapes) >= 4 and all(len(s.data.vertices) <= 32 for s in shapes)


# --------------------------------------------------------------------------
# Operators
# --------------------------------------------------------------------------

@test
def add_box_is_tidy():
    reset_scene()
    bpy.ops.mesh.primitive_cube_add(size=2, location=(1, 2, 3), rotation=(0, 0, 0.4))
    cube = bpy.context.active_object
    cube.name = "Crate"
    shapes = add(cube, 'BOX')
    assert len(shapes) == 1
    s = shapes[0]
    assert s.name == "Crate_ColBox", s.name
    assert s.parent == cube and s.game_collision.role == 'SHAPE' and s.game_collision.shape == 'BOX'
    assert s.display_type == 'WIRE' and s.hide_render
    assert "Collision" in [c.name for c in s.users_collection]
    close(s.matrix_world.translation, (1, 2, 3))
    close(s.matrix_world.to_scale(), (1, 1, 1))
    info = collision.read_shape(s, collision.body_frame(cube), bpy.context.evaluated_depsgraph_get())
    close(info.params['size'], (2, 2, 2))
    # Replace by default; moving the owner moves the shape.
    shapes = add(cube, 'SPHERE')
    assert [x.game_collision.shape for x in shapes] == ['SPHERE']
    cube.location.x += 5
    bpy.context.view_layer.update()
    close(shapes[0].matrix_world.translation, (6, 2, 3))


@test
def add_respects_owner_scale():
    reset_scene()
    bpy.ops.mesh.primitive_cylinder_add(radius=1, depth=2)
    barrel = bpy.context.active_object
    barrel.scale = (0.5, 0.5, 1.0)
    bpy.context.view_layer.update()
    shapes = add(barrel, 'AUTO')
    assert shapes[0].game_collision.shape == 'CYLINDER', shapes[0].game_collision.shape
    info = collision.read_shape(shapes[0], collision.body_frame(barrel), bpy.context.evaluated_depsgraph_get())
    close([info.params['radius'], info.params['height']], [0.5, 2.0], tol=1e-3)
    close(shapes[0].matrix_world.to_scale(), (1, 1, 1))


@test
def hull_decompose_trimesh():
    reset_scene()
    bpy.ops.mesh.primitive_monkey_add()
    monkey = bpy.context.active_object
    shapes = add(monkey, 'HULL', hull_points=20)
    assert len(shapes) == 1 and len(shapes[0].data.vertices) <= 20
    assert geometry.is_convex([v.co[:] for v in shapes[0].data.vertices])

    u = u_shape("Arch", location=(5, 0, 0))
    shapes = add(u, 'DECOMPOSE', max_parts=6, hull_points=16)
    assert 2 <= len(shapes) <= 6, len(shapes)
    assert all(s.game_collision.shape == 'CONVEX' and len(s.data.vertices) <= 16 for s in shapes)
    assert shapes[0].name.startswith("Arch_ColHull_")

    bpy.ops.mesh.primitive_grid_add(x_subdivisions=20, y_subdivisions=20, size=10)
    ground = bpy.context.active_object
    shapes = add(ground, 'TRIMESH', decimate=0.5)
    assert shapes[0].game_collision.shape == 'TRIMESH'
    assert shapes[0].modifiers and shapes[0].modifiers[0].type == 'DECIMATE'


@test
def rehull_and_apply_scale():
    reset_scene()
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2)
    rock = bpy.context.active_object
    hull = add(rock, 'HULL', hull_points=32)[0]
    hull.data.vertices[0].co *= 0.2         # push a corner inside: no longer convex
    hull.data.update()
    dg = bpy.context.evaluated_depsgraph_get()
    texts = [i.text for i in validate.check([rock], dg)]
    assert any("isn't convex" in t for t in texts), texts
    select_only(hull)
    assert bpy.ops.gct.rehull(hull_points=12) == {'FINISHED'}
    assert len(hull.data.vertices) <= 12
    dg = bpy.context.evaluated_depsgraph_get()
    assert not any("isn't convex" in i.text for i in validate.check([rock], dg))

    bpy.ops.mesh.primitive_uv_sphere_add(location=(4, 0, 0))
    ball = bpy.context.active_object
    s = add(ball, 'SPHERE')[0]
    s.scale = (1, 1, 2)
    bpy.context.view_layer.update()
    dg = bpy.context.evaluated_depsgraph_get()
    assert any("stretched unevenly" in i.text for i in validate.check([ball], dg))
    select_only(s)
    assert bpy.ops.gct.apply_scale() == {'FINISHED'}
    bpy.context.view_layer.update()
    close(s.matrix_world.to_scale(), (1, 1, 1))
    dg = bpy.context.evaluated_depsgraph_get()
    assert not any("stretched unevenly" in i.text for i in validate.check([ball], dg))
    info = collision.read_shape(s, collision.body_frame(ball), dg)
    close(info.params['radius'], 2.0, tol=1e-3)


@test
def mark_volume_remove_visibility():
    reset_scene()
    bpy.ops.mesh.primitive_cube_add(location=(0, 0, 0))
    owner = bpy.context.active_object
    owner.name = "Door"
    bpy.ops.mesh.primitive_cube_add(location=(0, 0, 3), scale=(0.5, 0.5, 0.5))
    custom = bpy.context.active_object
    select_only(custom, owner, active=owner)
    assert bpy.ops.gct.mark_as_collision(shape='BOX') == {'FINISHED'}
    assert collision.is_shape(custom) and custom.parent == owner
    close(custom.matrix_world.translation, (0, 0, 3))

    bpy.context.scene.cursor.location = (7, 0, 0)
    assert bpy.ops.gct.add_volume(body_type='TRIGGER') == {'FINISHED'}
    trigger = bpy.context.active_object
    assert trigger.type == 'EMPTY' and trigger.game_collision.body_type == 'TRIGGER'
    assert len(collision.shapes_of(trigger)) == 1

    assert bpy.ops.gct.toggle_visibility() == {'FINISHED'}
    assert all(o.hide_get() for o in bpy.context.view_layer.objects if collision.is_shape(o))
    assert bpy.ops.gct.toggle_visibility() == {'FINISHED'}

    select_only(owner)
    assert bpy.ops.gct.remove_collision() == {'FINISHED'}
    assert not collision.shapes_of(owner)


@test
def validation_messages():
    reset_scene()
    bpy.ops.mesh.primitive_grid_add(size=4)
    floor = bpy.context.active_object
    floor.name = "Floor_col"
    add(floor, 'TRIMESH')
    floor.game_collision.body_type = 'DYNAMIC'
    texts = [i.text for i in validate.check([floor], bpy.context.evaluated_depsgraph_get())]
    assert any("only works properly on Static" in t for t in texts), texts
    assert any('ends in "col"' in t for t in texts), texts
    assert collision.godot_suffix_in_name("Rock-colonly") == "colonly"
    assert collision.godot_suffix_in_name("Rock_ColHull_03") is None
    assert collision.godot_suffix_in_name("Crate.001") is None

    bpy.ops.mesh.primitive_uv_sphere_add(segments=64, ring_count=32, location=(5, 0, 0))
    ball = bpy.context.active_object
    s = add(ball, 'HULL', hull_points=255)[0]
    select_only(s)
    big = np.random.default_rng(1).normal(size=(600, 3))
    big /= np.linalg.norm(big, axis=1)[:, None]
    collision.set_mesh(s, big, [])
    hull = geometry.convex_hull(big)
    collision.set_mesh(s, hull.verts, hull.faces)
    texts = [i.text for i in validate.check([ball], bpy.context.evaluated_depsgraph_get())]
    assert any("Jolt" in t for t in texts), texts


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------

def build_plain_scene():
    bpy.ops.mesh.primitive_cube_add(location=(0, 0, 1))
    bpy.ops.mesh.primitive_uv_sphere_add(location=(3, 0, 1), scale=(1, 2, 1))
    e = bpy.data.objects.new("Holder", None)
    bpy.context.scene.collection.objects.link(e)
    bpy.context.active_object.parent = e


@test
def export_untouched_without_collision():
    reset_scene()
    build_plain_scene()
    with_hook = open(export_glb("plain_hook"), 'rb').read()
    disable_addon_entry()
    baseline = open(export_glb("plain_baseline"), 'rb').read()
    enable_addon_entry()
    assert with_hook == baseline, "export changed although the scene has no collision"


@test
def export_toggle_off_drops_collision():
    reset_scene()
    bpy.ops.mesh.primitive_cube_add()
    cube = bpy.context.active_object
    add(cube, 'BOX')
    bpy.context.scene.game_collision.export_enabled = False
    doc, _ = read_glb(export_glb("toggle_off"))
    names = [n.get('name') for n in doc['nodes']]
    assert 'Cube_ColBox' not in names and 'OMI_physics_body' not in doc.get('extensionsUsed', []), names


def build_physics_scene():
    reset_scene()
    dg_update = bpy.context.view_layer.update
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=8, y_subdivisions=8, size=20)
    ground = bpy.context.active_object
    ground.name = "Ground"
    add(ground, 'TRIMESH')

    bpy.ops.mesh.primitive_cube_add(size=1, location=(0.5, -0.25, 4), rotation=(0.2, 0.3, 0.4))
    crate = bpy.context.active_object
    crate.name = "Crate"
    add(crate, 'BOX')
    crate.game_collision.body_type = 'DYNAMIC'
    crate.game_collision.mass = 5.0

    bpy.ops.mesh.primitive_cylinder_add(radius=1, depth=2, location=(4, 0, 1))
    barrel = bpy.context.active_object
    barrel.name = "Barrel"
    barrel.scale = (0.5, 0.5, 1.0)
    dg_update()
    add(barrel, 'CYLINDER')
    barrel.game_collision.body_type = 'KINEMATIC'

    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5, location=(-4, 0, 3))
    ball = bpy.context.active_object
    ball.name = "Ball"
    add(ball, 'SPHERE')
    ball.game_collision.body_type = 'DYNAMIC'

    bpy.ops.mesh.primitive_cylinder_add(radius=0.3, depth=3, location=(-4, 4, 1.5), rotation=(0, math.radians(90), 0))
    pole = bpy.context.active_object
    pole.name = "Pole"
    add(pole, 'CAPSULE')

    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, location=(4, 4, 1), scale=(1.5, 1, 0.7))
    rock = bpy.context.active_object
    rock.name = "Rock"
    add(rock, 'HULL', hull_points=24)

    arch = u_shape("Arch", location=(-2, -6, 0))
    add(arch, 'DECOMPOSE', max_parts=6, hull_points=16)

    bpy.context.scene.cursor.location = (0, 8, 1)
    bpy.ops.gct.add_volume(body_type='TRIGGER')
    trigger = bpy.context.active_object
    trigger.name = "Goal"

    bpy.ops.mesh.primitive_cube_add(size=2, location=(8, 0, 1), scale=(0.25, 3, 1))
    wall = bpy.context.active_object
    wall.name = "InvisibleWall"
    select_only(wall)
    bpy.ops.gct.mark_as_collision(shape='BOX', fit=False)
    dg_update()
    return dict(ground=ground, crate=crate, barrel=barrel, ball=ball, pole=pole, rock=rock, arch=arch,
                trigger=trigger, wall=wall)


@test
def export_with_collision():
    objs = build_physics_scene()
    path = export_glb("physics")
    doc, blob = read_glb(path)
    assert {'OMI_physics_body', 'OMI_physics_shape'} <= set(doc.get('extensionsUsed', []))
    assert 'OMI_physics_body' not in doc.get('extensionsRequired', [])
    shapes = doc['extensions']['OMI_physics_shape']['shapes']
    names = by_name(doc)
    nodes = doc['nodes']
    worlds, parent = world_matrices(doc)
    dg = bpy.context.evaluated_depsgraph_get()

    def body(name, motion):
        n = nodes[names[name]]
        ext = body_ext(n)
        assert ext and ext['motion']['type'] == motion, (name, ext)
        assert 'mesh' not in n and 'scale' not in n, (name, n)
        return n

    def shape_of(name):
        n = nodes[names[name]]
        ext = body_ext(n)
        role = 'collider' if 'collider' in ext else 'trigger'
        return n, shapes[ext[role]['shape']], role

    body("Ground", "static")
    crate = body("Crate", "dynamic")
    assert crate.get('extensions')['OMI_physics_body']['motion']['mass'] == 5
    body("Barrel", "kinematic")
    body("Ball", "dynamic")
    body("Pole", "static")
    body("Rock", "static")
    body("Arch", "static")

    # The visible mesh moved under the body and kept the owner's scale.
    for owner in ("Ground", "Crate", "Barrel", "Ball", "Pole", "Rock", "Arch"):
        vis = names[owner + "_Mesh"]
        assert parent[vis] == names[owner] and 'mesh' in nodes[vis], owner
    close(nodes[names["Barrel_Mesh"]]['scale'], [0.5, 1.0, 0.5])

    # Every shape sits where its Blender object is, with baked sizes.
    for obj in bpy.context.scene.objects:
        if not collision.is_shape(obj):
            continue
        owner = collision.body_owner(obj)
        node_name = obj.name if owner is not None else obj.name + "_Shape"
        idx = names[node_name]
        n, shape, role = shape_of(node_name)
        assert 'mesh' not in n and 'scale' not in n
        kind = obj.game_collision.shape
        world = worlds[idx]
        if kind in geometry.PRIMITIVES:
            lo, hi = collision.local_bounds(obj, dg)
            expect_centre = obj.matrix_world @ Vector(((lo + hi) * 0.5).tolist())
            close(world.translation, yup(expect_centre), tol=1e-4)
            assert shape['type'] == kind.lower(), (node_name, shape)
        else:
            mesh = doc['meshes'][shape[shape['type']]['mesh']]
            pos = accessor_array(doc, blob, mesh['primitives'][0]['attributes']['POSITION']).astype(float)
            m = np.array(world)
            world_pts = pos @ m[:3, :3].T + m[:3, 3]
            verts, _ = collision.evaluated_geometry(obj, dg)
            blender_world = collision.transform_points(obj.matrix_world, verts)
            expect = np.stack((blender_world[:, 0], blender_world[:, 2], -blender_world[:, 1]), axis=1)
            close(world_pts.min(axis=0), expect.min(axis=0), tol=1e-3)
            close(world_pts.max(axis=0), expect.max(axis=0), tol=1e-3)
            assert shape['type'] == {'CONVEX': 'convex', 'TRIMESH': 'trimesh'}[kind]

    # Shape sizes.
    _, crate_shape, _ = shape_of("Crate_ColBox")
    close(crate_shape['box']['size'], [1, 1, 1])
    _, barrel_shape, _ = shape_of("Barrel_ColCylinder")
    close([barrel_shape['cylinder']['radius'], barrel_shape['cylinder']['height']], [0.5, 2.0], tol=1e-3)
    _, pole_shape, _ = shape_of("Pole_ColCapsule")
    # A capsule around a 3 m cylinder of radius 0.3 needs its round caps beyond the rims: 3 + 2 * 0.3.
    close([pole_shape['capsule']['radius'], pole_shape['capsule']['height']], [0.3, 3.6], tol=1e-3)
    # The pole lies along Blender X, so the capsule's own Y axis must point along glTF X.
    axis = worlds[names["Pole_ColCapsule"]].to_3x3() @ Vector((0, 1, 0))
    assert abs(abs(axis.x) - 1) < 1e-3, axis
    _, rock_shape, _ = shape_of("Rock_ColHull")
    rock_mesh = doc['meshes'][rock_shape['convex']['mesh']]
    assert doc['accessors'][rock_mesh['primitives'][0]['attributes']['POSITION']]['count'] <= 24
    # Collision meshes are not drawn: no node uses them as its mesh.
    used = {n['mesh'] for n in nodes if 'mesh' in n}
    assert rock_shape['convex']['mesh'] not in used

    # Trigger: an Area3D listing its member shape.
    goal = nodes[names["Goal"]]
    trig = body_ext(goal)['trigger']
    member = names[collision.shapes_of(objs['trigger'])[0].name]
    assert member in trig['nodes'] and 'trigger' in body_ext(nodes[member])

    # A shape without a parent becomes its own static body with a child shape.
    wall = nodes[names["InvisibleWall"]]
    assert body_ext(wall)['motion']['type'] == 'static' and 'mesh' not in wall
    _, wall_shape, _ = shape_of("InvisibleWall_Shape")
    close(wall_shape['box']['size'], [0.5, 2.0, 6.0], tol=1e-4)

    # Centre of mass of the crate: its box centre, which is its origin.
    close(crate['extensions']['OMI_physics_body']['motion'].get('centerOfMass', [0, 0, 0]), [0, 0, 0], tol=1e-4)
    return path


@test
def export_selected_only_keeps_collision():
    reset_scene()
    bpy.ops.mesh.primitive_cube_add()
    crate = bpy.context.active_object
    crate.name = "Crate"
    shape = add(crate, 'BOX')[0]
    shape.hide_set(True)
    bpy.ops.mesh.primitive_cube_add(location=(5, 0, 0))
    select_only(crate)
    doc, _ = read_glb(export_glb("selected", use_selection=True, use_visible=True))
    names = by_name(doc)
    assert "Crate_ColBox" in names and "Cube" not in names, list(names)
    from io_scene_gltf2 import exporter_extension_layout_draw
    assert "Game Collision Tools" in exporter_extension_layout_draw


@test
def export_animation_retarget():
    reset_scene()
    bpy.ops.mesh.primitive_cube_add()
    door = bpy.context.active_object
    door.name = "Door"
    add(door, 'BOX')
    door.game_collision.body_type = 'KINEMATIC'
    door.keyframe_insert("location", frame=1)
    door.keyframe_insert("scale", frame=1)
    door.location.z = 2
    door.scale = (1, 1, 1.5)
    door.keyframe_insert("location", frame=20)
    door.keyframe_insert("scale", frame=20)
    doc, _ = read_glb(export_glb("anim", export_animations=True))
    names = by_name(doc)
    targets = {(c['target']['path'], c['target']['node']) for a in doc.get('animations', []) for c in a['channels']}
    assert ('translation', names['Door']) in targets, targets
    assert ('scale', names['Door_Mesh']) in targets and ('scale', names['Door']) not in targets, targets


class _FakeOp:
    """Stands in for the operator-properties object a layout.operator() call returns."""

    def __init__(self, idname):
        module, name = idname.split(".")
        rna = getattr(getattr(bpy.ops, module), name).get_rna_type()
        object.__setattr__(self, "_props", set(rna.properties.keys()))
        object.__setattr__(self, "_idname", idname)

    def __setattr__(self, key, value):
        assert key in self._props, "{} has no property {}".format(self._idname, key)


class _FakeLayout:
    ICONS = set(bpy.types.UILayout.bl_rna.functions['label'].parameters['icon'].enum_items.keys())

    def __init__(self, log):
        object.__setattr__(self, "log", log)

    def __setattr__(self, key, value):  # scale_y, active, use_property_split, ...
        assert key in ("scale_y", "active", "use_property_split", "use_property_decorate", "alert",
                       "enabled", "alignment"), key

    def _icon(self, kw):
        icon = kw.get("icon", 'NONE')
        assert icon in self.ICONS, "unknown icon " + icon

    def _child(self, *a, **kw):
        return _FakeLayout(self.log)

    column = row = box = grid_flow = split = _child

    def panel(self, idname, default_closed=False):
        return _FakeLayout(self.log), _FakeLayout(self.log)

    def separator(self, **kw):
        pass

    def label(self, text="", **kw):
        self._icon(kw)
        self.log.append(text)

    def prop(self, data, prop, **kw):
        self._icon(kw)
        assert prop in data.bl_rna.properties, "{} has no property {}".format(data, prop)

    def operator(self, idname, **kw):
        self._icon(kw)
        self.log.append(kw.get("text", idname))
        return _FakeOp(idname)


@test
def ui_panels_draw():
    from types import SimpleNamespace
    from game_collision_tools import gltf_export, ui
    objs = build_physics_scene()
    wm = bpy.context.window_manager
    rock_hull = collision.shapes_of(objs['rock'])[0]
    rock_hull.data.vertices[0].co *= 0.1   # make the Check panel show a fix button
    rock_hull.data.update()
    for active in (objs['crate'], rock_hull, objs['trigger'], objs['wall'], objs['ground'], None):
        selected = [active] if active else []
        ctx = SimpleNamespace(
            active_object=active, selected_objects=selected, window_manager=wm, scene=bpy.context.scene,
            region=SimpleNamespace(width=300), preferences=bpy.context.preferences, mode='OBJECT',
            evaluated_depsgraph_get=bpy.context.evaluated_depsgraph_get)
        for cls in ui.classes:
            if hasattr(cls, "poll") and not cls.poll(ctx):
                continue
            log = []
            panel = SimpleNamespace(layout=_FakeLayout(log), _button=getattr(cls, "_button", None))
            if panel._button is not None:
                panel._button = cls._button.__get__(panel)
            cls.draw(panel, ctx)
    log = []
    gltf_export.draw_export(SimpleNamespace(scene=bpy.context.scene), _FakeLayout(log))
    assert any("collision shape" in t for t in log), log


@test
def unregister_cleans_up():
    gct.unregister()
    assert not hasattr(bpy.types.WindowManager, "gct_hull_points")
    assert not hasattr(bpy.types.Object, "game_collision")
    assert not hasattr(bpy.types, "GCT_OT_add_collision") and not hasattr(bpy.types, "GCT_PT_main")
    gct.register()


# --------------------------------------------------------------------------
# Optional: check the export in a real Godot (set GODOT_BIN)
# --------------------------------------------------------------------------

GODOT_SCRIPT = r'''
extends SceneTree

func describe(n: Node, depth: int) -> void:
	var line := "%s%s [%s]" % ["  ".repeat(depth), n.name, n.get_class()]
	if n is CollisionShape3D and n.shape:
		var s = n.shape
		line += " " + s.get_class()
		if s is BoxShape3D: line += " size=%s" % s.size
		elif s is SphereShape3D: line += " r=%.3f" % s.radius
		elif s is CapsuleShape3D or s is CylinderShape3D: line += " r=%.3f h=%.3f" % [s.radius, s.height]
		elif s is ConvexPolygonShape3D: line += " points=%d" % s.points.size()
		elif s is ConcavePolygonShape3D: line += " faces=%d" % (s.get_faces().size() / 3)
		line += " at=%s" % n.global_position
	if n is RigidBody3D: line += " mass=%.2f com=%s" % [n.mass, n.center_of_mass]
	print("TREE ", line)
	for c in n.get_children():
		describe(c, depth + 1)

func _initialize() -> void:
	print("ENGINE ", ProjectSettings.get_setting("physics/3d/physics_engine"))
	var scene: PackedScene = load("res://physics.glb")
	var root := scene.instantiate()
	get_root().add_child(root)
	await process_frame
	describe(root, 0)
	var crate := root.find_child("Crate", true, false) as RigidBody3D
	var start := crate.global_position
	for i in 240:
		await physics_frame
	print("CRATE_START ", start, " CRATE_END ", crate.global_position)
	print("GODOT_CHECK_DONE")
	quit()
'''


def godot_check(glb_path):
    godot = os.environ.get("GODOT_BIN")
    if not godot:
        print("SKIP godot_check (set GODOT_BIN to run it)")
        return None
    project = os.path.join(TMP, "godot_project")
    os.makedirs(project, exist_ok=True)
    # New Godot 4.6 projects use Jolt; set GODOT_PHYSICS=GodotPhysics3D to check the older engine.
    engine = os.environ.get("GODOT_PHYSICS", "Jolt Physics")
    with open(os.path.join(project, "project.godot"), "w") as f:
        f.write('config_version=5\n\n[application]\nconfig/name="gct_check"\n\n'
                '[physics]\n3d/physics_engine="{}"\n'.format(engine))
    with open(os.path.join(project, "check.gd"), "w") as f:
        f.write(GODOT_SCRIPT)
    shutil.copy(glb_path, os.path.join(project, "physics.glb"))
    subprocess.run([godot, "--headless", "--path", project, "--import"], capture_output=True, text=True,
                   timeout=300)
    out = subprocess.run([godot, "--headless", "--path", project, "--script", "res://check.gd"],
                         capture_output=True, text=True, timeout=300)
    text = out.stdout + out.stderr
    print(text)
    assert "GODOT_CHECK_DONE" in text, "Godot check didn't finish"
    tree = [l[5:] for l in text.splitlines() if l.startswith("TREE ")]
    joined = "\n".join(tree)
    for needle in ("Ground [StaticBody3D]", "Crate [RigidBody3D]", "Barrel [AnimatableBody3D]",
                   "Goal [Area3D]", "InvisibleWall [StaticBody3D]", "Crate_Mesh [MeshInstance3D]",
                   "BoxShape3D", "SphereShape3D", "CapsuleShape3D", "CylinderShape3D",
                   "ConvexPolygonShape3D", "ConcavePolygonShape3D"):
        assert needle in joined, "Godot result is missing " + needle
    line = next(l for l in text.splitlines() if l.startswith("CRATE_START"))
    start_z = float(line.split("CRATE_START (")[1].split(")")[0].split(",")[1])
    end_z = float(line.split("CRATE_END (")[1].split(")")[0].split(",")[1])
    assert end_z < start_z - 1.0 and end_z > 0.2, "crate should fall and land on the ground ({} -> {})".format(
        start_z, end_z)
    return text


# --------------------------------------------------------------------------

def main():
    try:
        gct.register()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
    failures = 0
    physics_glb = None
    for fn in RESULTS:
        try:
            out = fn()
            if fn is export_with_collision:
                physics_glb = out
            print("PASS", fn.__name__)
        except Exception:
            failures += 1
            print("FAIL", fn.__name__)
            traceback.print_exc()
    if physics_glb and not failures:
        try:
            godot_check(physics_glb)
            if os.environ.get("GODOT_BIN"):
                print("PASS godot_check")
        except Exception:
            failures += 1
            print("FAIL godot_check")
            traceback.print_exc()
    try:
        gct.unregister()
    except Exception:
        failures += 1
        traceback.print_exc()
    shutil.rmtree(TMP, ignore_errors=True)
    print("{} of {} tests passed".format(len(RESULTS) - failures, len(RESULTS)))
    sys.exit(1 if failures else 0)


main()
