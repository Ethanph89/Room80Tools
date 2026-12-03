"""Headless tests for UV Unwrap Guide.

Run from the repo root:
    & "C:\\Program Files\\Blender Foundation\\Blender 5.0\\blender.exe" --background --factory-startup \
        --python-exit-code 1 --python "Blender Addons\\uv_unwrap_guide\\tests\\run_tests.py"

Builds meshes in memory. The texture test saves into a temporary folder and deletes it afterwards.
"""

import importlib
import math
import os
import shutil
import sys
import tempfile
import time
import traceback

import bpy
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ADDON_DIR = os.path.dirname(HERE)
PKG = os.path.basename(ADDON_DIR)
sys.path.insert(0, os.path.dirname(ADDON_DIR))

addon = importlib.import_module(PKG)
meshdata = importlib.import_module(PKG + ".core.meshdata")
seams = importlib.import_module(PKG + ".core.seams")
topology = importlib.import_module(PKG + ".core.topology")
uvmetrics = importlib.import_module(PKG + ".core.uvmetrics")
uvops = importlib.import_module(PKG + ".core.uvops")
analysis = importlib.import_module(PKG + ".core.analysis")
texture = importlib.import_module(PKG + ".core.texture")
session = importlib.import_module(PKG + ".session")

TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ------------------------------------------------------------------------------------------------- helpers
def fresh():
    obj = bpy.context.view_layer.objects.active
    if obj is not None and obj.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for m in list(bpy.data.meshes):
        bpy.data.meshes.remove(m)
    for m in list(bpy.data.materials):
        bpy.data.materials.remove(m)
    for im in list(bpy.data.images):
        bpy.data.images.remove(im)
    session.clear()
    bpy.context.window_manager.uv_guide.reset()


def add(op, smooth=0.6, **kw):
    op(**kw)
    obj = bpy.context.active_object
    if smooth:
        bpy.ops.object.shade_smooth_by_angle(angle=smooth)
    return obj


def planner_for(obj, hidden=("DOWN", "BACK"), sensitivity="MEDIUM"):
    md = meshdata.MeshData(obj.data, obj.matrix_world)
    return seams.SeamPlanner(md, md.hard_edges(), seams.Settings.from_keys(hidden, sensitivity))


def state():
    return bpy.context.window_manager.uv_guide


def report_for(obj, uv_index=0, tex=1024):
    md = meshdata.MeshData(obj.data, obj.matrix_world, uv_index=uv_index)
    return md, uvmetrics.analyse(md, md.uv, tex)


def primitives():
    return {
        "cube": (bpy.ops.mesh.primitive_cube_add, {}),
        "cylinder": (bpy.ops.mesh.primitive_cylinder_add, {"vertices": 16}),
        "lying cylinder": (bpy.ops.mesh.primitive_cylinder_add, {"vertices": 24, "rotation": (math.pi / 2, 0, 0)}),
        "uv sphere": (bpy.ops.mesh.primitive_uv_sphere_add, {}),
        "ico sphere": (bpy.ops.mesh.primitive_ico_sphere_add, {"subdivisions": 2}),
        "torus": (bpy.ops.mesh.primitive_torus_add, {}),
        "cone": (bpy.ops.mesh.primitive_cone_add, {}),
        "plane": (bpy.ops.mesh.primitive_plane_add, {}),
        "monkey": (bpy.ops.mesh.primitive_monkey_add, {}),
    }


def min_island_gap(md, uv, labels):
    """Smallest distance between a UV vertex of one island and a border segment of another."""
    cont = md.uv_continuous(uv)
    side = np.nonzero(~cont[md.loop_edge])[0]
    a = uv[side]
    b = uv[md.loop_next[side]]
    isl = labels[md.loop_face[side]]
    best = np.inf
    for i in np.unique(isl):
        pts = a[isl == i]
        sa, sb = a[isl != i], b[isl != i]
        if len(sa) == 0:
            continue
        d = sb - sa
        t = np.clip(((pts[:, None, :] - sa[None]) * d[None]).sum(2) / np.maximum((d * d).sum(1), 1e-20)[None], 0, 1)
        proj = sa[None] + t[..., None] * d[None]
        best = min(best, float(np.linalg.norm(pts[:, None, :] - proj, axis=2).min()))
    return best


# --------------------------------------------------------------------------------------------------- tests
@test
def shapes_are_recognised():
    expected = {
        "cube": "box",
        "cylinder": "cylinder",
        "lying cylinder": "cylinder",
        "uv sphere": "sphere",
        "ico sphere": "sphere",
        "torus": "complex",
        "cone": "complex",
        "plane": "flat",
    }
    for name, kind in expected.items():
        fresh()
        op, kw = primitives()[name]
        obj = add(op, **kw)
        p = planner_for(obj)
        check(p.parts[0].kind == kind, f"{name}: expected {kind}, got {p.parts[0].kind}")
    fresh()
    obj = add(bpy.ops.mesh.primitive_cylinder_add, vertices=16)
    part = planner_for(obj).parts[0]
    check(part.caps == 2 and part.upright, f"cylinder caps/upright wrong: {part.caps} {part.upright}")
    check("two caps" in part.describe(), part.describe())
    fresh()
    obj = add(bpy.ops.mesh.primitive_torus_add)
    part = planner_for(obj).parts[0]
    check(part.holes == 1 and "hole" in part.describe(), f"torus: {part.describe()}")


@test
def hard_edges_follow_shading():
    fresh()
    obj = add(bpy.ops.mesh.primitive_cube_add)
    md = meshdata.MeshData(obj.data, obj.matrix_world)
    check(int(md.hard_edges().sum()) == 12, "cube should have 12 hard edges")
    fresh()
    obj = add(bpy.ops.mesh.primitive_cylinder_add, vertices=32)
    md = meshdata.MeshData(obj.data, obj.matrix_world)
    check(int(md.hard_edges().sum()) == 64, f"cylinder rings should be hard, got {int(md.hard_edges().sum())}")
    # Flat shaded: every edge hard, so the hard group must be off by default with a note and a warning.
    fresh()
    obj = add(bpy.ops.mesh.primitive_ico_sphere_add, smooth=0, subdivisions=2)
    p = planner_for(obj)
    check(not p.groups["hard"].default_on and p.groups["hard"].note, "flat-shaded mesh should not cut every edge")
    bpy.ops.uvguide.start()
    fixes = [w.fix for w in state().warnings]
    check("smooth_by_angle" in fixes, f"expected a smooth-by-angle fix, got {fixes}")


@test
def every_piece_can_lie_flat():
    for name, (op, kw) in primitives().items():
        for reject in ((), ("hard", "shape"), ("hard", "shape", "hidden", "stretch")):
            fresh()
            obj = add(op, **kw)
            p = planner_for(obj)
            accept = {g: False for g in reject}
            res = p.resolve(accept)
            check(res.not_flat == 0, f"{name} (rejecting {reject}): {res.not_flat} pieces can't lie flat")
            topo = topology.region_topology(p.md, res.final)
            check(bool(topo.is_disk().all()), f"{name}: not all pieces are disks")


@test
def cylinder_seam_goes_down_the_hidden_side():
    fresh()
    obj = add(bpy.ops.mesh.primitive_cylinder_add, vertices=16)
    p = planner_for(obj, hidden=("BACK",))
    res = p.resolve({})
    side = np.nonzero(res.claims["shape"])[0]
    check(len(side) == 1, f"expected one straight side seam, got {len(side)} edges")
    a, b = p.md.co_w[p.md.edge_verts[side[0]]]
    check(a[1] > 0.99 and b[1] > 0.99, f"side seam should be on the back (+Y): {a} {b}")
    check(abs(a[0] - b[0]) < 1e-6 and abs(a[2] - b[2]) > 1.9, "side seam should be vertical")
    p.update_settings(seams.Settings.from_keys(("FRONT",)))
    res = p.resolve({})
    side = np.nonzero(res.claims["shape"])[0]
    check(p.md.co_w[p.md.edge_verts[side[0]]][:, 1].max() < -0.99, "with Front hidden the seam moves to the front")


@test
def material_borders_are_found():
    fresh()
    obj = add(bpy.ops.mesh.primitive_grid_add, smooth=0, x_subdivisions=4, y_subdivisions=4, size=2)
    me = obj.data
    me.materials.append(bpy.data.materials.new("A"))
    me.materials.append(bpy.data.materials.new("B"))
    for poly in me.polygons:
        poly.material_index = 1 if poly.center.x > 0 else 0
    p = planner_for(obj)
    mask = p.groups["material"].mask
    check(mask.any(), "material border not found")
    f = p.md.edge_face[mask]
    check(bool((p.md.material[f[:, 0]] != p.md.material[f[:, 1]]).all()), "material group has wrong edges")


@test
def full_walkthrough_on_a_cylinder():
    fresh()
    obj = add(bpy.ops.mesh.primitive_cylinder_add, vertices=16)
    st = state()
    bpy.ops.uvguide.start()
    st.texture_size = "1024"
    check(st.step == "ANALYSE" and st.analysed, "start should analyse")
    check(any("cylinder with two caps" in f.text for f in st.facts), "analysis should describe the cylinder")

    bpy.ops.uvguide.goto(step="SEAMS")
    check(st.is_done("ANALYSE"), "moving on from the first step should tick it off")
    final = session.final_seams().copy()
    bpy.ops.uvguide.apply_seams()
    on_mesh = np.array([e.use_seam for e in obj.data.edges])
    check(np.array_equal(on_mesh, final), "applied seams differ from the preview")
    check(st.step == "UNWRAP" and st.pieces_on_mesh == 3 and st.not_flat_on_mesh == 0, "unwrap status wrong")
    check(st.recommended_method == "ANGLE_BASED", f"recommended {st.recommended_method}")

    bpy.ops.uvguide.unwrap()
    check(st.step == "QUALITY", "unwrap should move on to the check")
    md, rep = report_for(obj)
    check(len(rep.islands) == 3, f"expected 3 islands, got {len(rep.islands)}")
    check(not rep.overlaps and rep.flipped == 0, "unwrap produced overlaps or flips")
    check(st.count_bad == 0, "a plain cylinder should not be stretched")

    bpy.ops.uvguide.goto(step="ORIENT")
    bpy.ops.uvguide.orient()
    md, rep = report_for(obj)
    # Vertical mesh edges inside the side strip must be vertical in UV, pointing up.
    cont = md.uv_continuous(md.uv)
    vertical = cont & (np.abs(md.co_w[md.edge_verts[:, 0], 2] - md.co_w[md.edge_verts[:, 1], 2]) > 1.0)
    check(vertical.any(), "no vertical edges found")
    for e in np.nonzero(vertical)[0]:
        l0 = md.edge_loop[e, 0]
        l1 = md.loop_next[l0]
        dz = md.co_w[md.loop_vert[l1], 2] - md.co_w[md.loop_vert[l0], 2]
        duv = md.uv[l1] - md.uv[l0]
        check(abs(duv[0]) < 1e-4 * max(abs(duv[1]), 1e-9) + 1e-6, f"edge {e} not vertical in UV: {duv}")
        check(np.sign(duv[1]) == np.sign(dz), f"edge {e} points down in UV")

    bpy.ops.uvguide.goto(step="DENSITY")
    st.density = 150.0
    bpy.ops.uvguide.set_density()
    md, rep = report_for(obj, tex=1024)
    for isl in rep.islands:
        check(abs(isl.density - 150.0) < 1.5, f"island density {isl.density:.1f}, expected 150")

    bpy.ops.uvguide.pack()
    check(st.step == "FINAL", "pack should move on to the final check")
    md, rep = report_for(obj, tex=1024)
    check(not rep.outside, "pieces outside 0-1 after packing")
    check(not rep.overlaps, "pieces overlap after packing")
    for isl in rep.islands:
        check(abs(isl.density - 150.0) < 1.5, f"packing changed the density: {isl.density:.1f}")
    gap = min_island_gap(md, md.uv, rep.labels)
    want = analysis.padding_px(1024) / 1024.0
    check(gap >= 0.9 * want, f"gap between pieces {gap * 1024:.2f}px, want {want * 1024:.0f}px")
    warns = [c.text for c in st.checks if c.level == "WARN"]
    check(not warns, f"final check warnings: {warns}")

    bpy.ops.uvguide.make_lightmap()
    me = obj.data
    check(len(me.uv_layers) == 2 and me.uv_layers[0].active_render, "lightmap UV not set up as UV2")
    check(me.uv_layers.active_index == 0, "main UV should stay active")
    md2, rep2 = report_for(obj, uv_index=1, tex=256)
    check(not rep2.overlaps and not rep2.outside, "lightmap UV has overlaps or is outside 0-1")
    check(st.lightmap_ok, "final check should accept the lightmap")
    st.make_texture = True
    check(not bpy.data.filepath and bpy.ops.uvguide.finish() == {"CANCELLED"} and not st.finished,
          "finish should ask for the .blend to be saved before making a texture")
    st.make_texture = False
    bpy.ops.uvguide.finish()
    check(st.finished and st.overlay == "OFF", "finish should hide the preview")


@test
def fill_texture_mode_fills_the_square():
    fresh()
    obj = add(bpy.ops.mesh.primitive_cube_add)
    bpy.ops.uvguide.start()
    bpy.ops.uvguide.apply_seams()
    bpy.ops.uvguide.unwrap()
    bpy.ops.uvguide.fill_texture()
    bpy.ops.uvguide.pack()
    md, rep = report_for(obj)
    check(len(rep.islands) == 6 and not rep.outside and not rep.overlaps, "cube pack failed")
    check(rep.used_fraction > 0.5, f"fill mode should use most of the texture, used {rep.used_fraction:.2f}")


@test
def stretch_check_finds_and_fixes_stretch():
    fresh()
    obj = add(bpy.ops.mesh.primitive_uv_sphere_add)
    st = state()
    bpy.ops.uvguide.start()
    for g in st.groups:
        if g.gid in ("shape", "hidden", "stretch"):
            g.accept = False
    check(st.not_flat == 0, "the sphere should still be opened by the required cut")
    bpy.ops.uvguide.apply_seams()
    st.unwrap_method = "CONFORMAL"
    bpy.ops.uvguide.unwrap()
    check(st.count_bad >= 1, "a sphere opened by one slit should be reported as stretched")
    bpy.ops.uvguide.suggest_fix_cuts()
    check(st.step == "SEAMS", "suggesting cuts should go back to the seams step")
    q = next(g for g in st.groups if g.gid == "quality")
    check(q.count > 0 and q.accept, "no stretch cuts were suggested")


@test
def overlaps_and_bounds_are_detected():
    fresh()
    verts = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (3, 0, 0), (4, 0, 0), (4, 1, 0), (3, 1, 0)]
    me = bpy.data.meshes.new("two quads")
    me.from_pydata(verts, [], [(0, 1, 2, 3), (4, 5, 6, 7)])
    obj = bpy.data.objects.new("two quads", me)
    bpy.context.collection.objects.link(obj)
    layer = me.uv_layers.new(name="UVMap")
    square = [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5), (0.1, 0.5)]
    layer.data.foreach_set("uv", np.array(square * 2, np.float32).ravel())
    md, rep = report_for(obj)
    check(rep.overlaps == [(0, 1)], f"stacked islands not detected: {rep.overlaps}")
    shifted = square + [(u + 0.2, v + 0.2) for u, v in square]
    layer.data.foreach_set("uv", np.array(shifted, np.float32).ravel())
    md, rep = report_for(obj)
    check(rep.overlaps == [(0, 1)], "partly overlapping islands not detected")
    apart = square + [(u + 0.45, v) for u, v in square]
    layer.data.foreach_set("uv", np.array(apart, np.float32).ravel())
    md, rep = report_for(obj)
    check(rep.overlaps == [], f"separate islands reported as overlapping: {rep.overlaps}")
    outside = square + [(u + 1.0, v) for u, v in square]
    layer.data.foreach_set("uv", np.array(outside, np.float32).ravel())
    md, rep = report_for(obj)
    check(len(rep.outside) == 1, "island outside 0-1 not detected")


@test
def grid_pieces_are_straightened():
    fresh()
    obj = add(bpy.ops.mesh.primitive_grid_add, smooth=0, x_subdivisions=6, y_subdivisions=4, size=2)
    rng = np.random.default_rng(1)
    co = np.empty(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    co[:, 2] += rng.uniform(-0.15, 0.15, len(co))
    obj.data.vertices.foreach_set("co", co.ravel())
    obj.data.update()
    st = state()
    bpy.ops.uvguide.start()
    bpy.ops.uvguide.apply_seams()
    bpy.ops.uvguide.unwrap()
    check(st.grid_count == 1, f"expected one grid piece, found {st.grid_count}")
    bpy.ops.uvguide.orient()
    md, rep = report_for(obj)
    d = md.uv[md.loop_next] - md.uv
    crooked = np.minimum(np.abs(d[:, 0]), np.abs(d[:, 1])) > 1e-5
    check(not crooked.any(), f"{int(crooked.sum())} UV edges are not straight after straightening")


@test
def engine_vertex_count_matches_splits():
    fresh()
    obj = add(bpy.ops.mesh.primitive_cube_add)
    bpy.ops.uvguide.start()
    bpy.ops.uvguide.apply_seams()
    bpy.ops.uvguide.unwrap()
    md = session.read_mesh(bpy.context, obj)
    check(uvmetrics.engine_vertex_count(md, md.uv) == 24, "a hard-edged cube becomes 24 vertices in a game engine")


@test
def by_hand_seams_survive_apply():
    fresh()
    obj = add(bpy.ops.mesh.primitive_monkey_add)
    bpy.ops.uvguide.start()
    final = session.final_seams()
    spare = int(np.nonzero(~final & (np.array([len(e.vertices) for e in obj.data.edges]) == 2))[0][0])
    obj.data.edges[spare].use_seam = True
    bpy.ops.uvguide.apply_seams()
    check(obj.data.edges[spare].use_seam, "a seam added by hand was removed")


@test
def stays_responsive_on_a_game_sized_mesh():
    fresh()
    obj = add(bpy.ops.mesh.primitive_monkey_add)
    mod = obj.modifiers.new("sub", "SUBSURF")
    mod.levels = 2
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.ops.object.shade_smooth_by_angle(angle=0.6)
    t0 = time.perf_counter()
    bpy.ops.uvguide.start()
    t_start = time.perf_counter() - t0
    st = state()
    t0 = time.perf_counter()
    for g in st.groups:
        if g.gid == "hard":
            g.accept = not g.accept
    t_toggle = time.perf_counter() - t0
    print(f"    {len(obj.data.polygons)} faces: analyse {t_start:.2f}s, toggle a group {t_toggle:.2f}s")
    check(t_start < 10.0 and t_toggle < 10.0, "analysis is too slow")
    check(st.not_flat == 0, "dense monkey: some pieces can't lie flat")


@test
def outline_texture_draws_the_pieces():
    fresh()
    obj = add(bpy.ops.mesh.primitive_plane_add, smooth=0)
    layer = obj.data.uv_layers[0]
    layer.data.foreach_set("uv", np.array([(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)],
                                          np.float32).ravel())
    md = meshdata.MeshData(obj.data, obj.matrix_world, uv_index=0)
    px = texture.outline_pixels(md, md.uv, 64).reshape(64, 64, 4)
    check(px.shape == (64, 64, 4) and np.allclose(px[..., 3], 1.0), "outline image has the wrong shape")
    dark = px[..., 0] < 0.2
    check(dark[16, 16:48].all() and dark[16:48, 16].all(), "the piece's border is not drawn")
    check(not dark[32, 32] and abs(px[32, 32, 0] - texture.BACKGROUND) < 1e-6, "inside the piece should stay grey")
    check(not dark[2, 2], "outside the piece should stay grey")


@test
def starting_texture_and_material():
    tmp = tempfile.mkdtemp(prefix="uvguide_test_")
    try:
        fresh()
        obj = add(bpy.ops.mesh.primitive_cube_add)
        st = state()
        bpy.ops.uvguide.start()
        st.texture_size = "256"
        bpy.ops.uvguide.apply_seams()
        bpy.ops.uvguide.unwrap()
        bpy.ops.uvguide.pack()
        st.make_texture, st.texture_kind, st.make_material = True, "OUTLINES", True
        bpy.ops.wm.save_as_mainfile(filepath=os.path.join(tmp, "test.blend"))
        check(bpy.ops.uvguide.finish() == {"FINISHED"}, "finish failed")
        path = os.path.join(tmp, "textures", "Cube_BaseColor.png")
        check(os.path.isfile(path), "texture file not saved next to the .blend")

        mat = obj.material_slots[0].material
        bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        tex = bsdf.inputs["Base Color"].links[0].from_node
        check(tex.type == "TEX_IMAGE" and tex.image is not None, "texture not plugged into Base Color")
        img = tex.image
        check(os.path.normcase(bpy.path.abspath(img.filepath)) == os.path.normcase(path), "image points elsewhere")
        check(img.filepath.startswith("//"), "image path should be relative to the .blend")
        check(tuple(img.size) == (256, 256), f"texture is {tuple(img.size)}, expected 256 x 256")
        px = np.empty(256 * 256 * 4, np.float32)
        img.pixels.foreach_get(px)
        grey = px.reshape(-1, 4)[:, 0]
        check((grey < 0.2).sum() > 256, "no piece outlines in the texture")
        uv_node = tex.inputs["Vector"].links[0].from_node
        check(uv_node.type == "UVMAP" and uv_node.uv_map == obj.data.uv_layers[0].name,
              "texture should read the first UV map")

        # Pressing Finish again reuses the file and the nodes: nothing is overwritten or duplicated.
        mtime = os.path.getmtime(path)
        nodes = len(mat.node_tree.nodes)
        bpy.ops.uvguide.finish()
        check(os.path.getmtime(path) == mtime, "the existing texture file was overwritten")
        check(len(mat.node_tree.nodes) == nodes and len(obj.material_slots) == 1, "nodes or materials duplicated")

        # A material that already has a Base Color texture is left alone; the grid texture is still saved.
        fresh()
        obj = add(bpy.ops.mesh.primitive_cylinder_add, vertices=8)
        painted = bpy.data.materials.new("Painted")
        bsdf = next(n for n in painted.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
        own = painted.node_tree.nodes.new("ShaderNodeTexImage")
        own.image = bpy.data.images.new("their texture", 8, 8)
        painted.node_tree.links.new(own.outputs["Color"], bsdf.inputs["Base Color"])
        obj.data.materials.append(painted)
        bpy.ops.uvguide.start()
        bpy.ops.uvguide.apply_seams()
        bpy.ops.uvguide.unwrap()
        st.texture_kind = "GRID"
        bpy.ops.uvguide.finish()
        check(bsdf.inputs["Base Color"].links[0].from_node == own, "an existing Base Color texture was replaced")
        check(os.path.isfile(os.path.join(tmp, "textures", "Cylinder_BaseColor.png")), "grid texture not saved")
        check("left as is" in st.message, f"the user should be told the material was kept: {st.message}")
    finally:
        fresh()
        shutil.rmtree(tmp, ignore_errors=True)


@test
def unregister_cleans_up():
    fresh()
    addon.unregister()
    check(not hasattr(bpy.types.WindowManager, "uv_guide"), "state property left behind")
    check(not hasattr(bpy.ops.uvguide, "start") or "start" not in dir(bpy.ops.uvguide), "operators left behind")
    addon.register()


# ----------------------------------------------------------------------------------------------------- run
def main():
    addon.register()
    failed = []
    for fn in TESTS:
        t0 = time.perf_counter()
        try:
            fn()
            print(f"PASS {fn.__name__} ({time.perf_counter() - t0:.2f}s)")
        except Exception:  # noqa: BLE001
            failed.append(fn.__name__)
            print(f"FAIL {fn.__name__}")
            traceback.print_exc()
    try:
        fresh()
        addon.unregister()
    except Exception:  # noqa: BLE001
        failed.append("final unregister")
        traceback.print_exc()
    print(f"\n{len(TESTS) - len(failed)}/{len(TESTS)} tests passed")
    if failed:
        print("Failed: " + ", ".join(failed))
        sys.exit(1)


main()
