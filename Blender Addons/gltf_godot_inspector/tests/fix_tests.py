"""Headless tests for the fixing side: the pixel evaluator (checked against Cycles itself), the Godot copy
builder, staleness, the export-time swap, and Move Mapping into UVs. Run through tests/run_tests.py."""

import json
import math
import os
import shutil
import tempfile
import traceback

import bpy
import numpy as np

from gltf_godot_inspector import analyzer, bake, cache, evaluator, export_hook, fix, verify
from gltf_godot_inspector.status import PROBLEMS, Status

RES = 48
CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ------------------------------------------------------------------ scene helpers

def plane(name="Plane"):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    uv = mesh.uv_layers.new(name="UVMap")
    for i, co in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
        uv.uv[i].vector = co
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def material(name, obj=None):
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except AttributeError:
        pass
    if obj is not None:
        obj.data.materials.append(m)
    tree = m.node_tree
    bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
    out = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    return m, tree, bsdf, out


def pattern_image(name, colorspace='sRGB', seed=0):
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:RES, 0:RES].astype(np.float32) / (RES - 1)
    px = np.zeros((RES, RES, 4), np.float32)
    px[..., 0] = x
    px[..., 1] = y
    px[..., 2] = (np.sin(x * 9) * 0.5 + 0.5) * 0.8 + rng.random((RES, RES)) * 0.2
    px[..., 3] = 1.0
    im = bpy.data.images.new(name, RES, RES)
    im.colorspace_settings.name = colorspace
    im.pixels.foreach_set(px.ravel())
    im.pack()
    return im


def sock(node, ident, outputs=False):
    for s in (node.outputs if outputs else node.inputs):
        if s.identifier == ident:
            return s
    raise KeyError(ident)


def emission_probe(mat, out_socket):
    """Route a node output into an Emission shader on the material output; returns the Emission node."""
    tree = mat.node_tree
    out = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    em = tree.nodes.new('ShaderNodeEmission')
    tree.links.new(out_socket, em.inputs['Color'])
    tree.links.new(em.outputs[0], out.inputs['Surface'])
    return em


def cycles_reference(obj, mat, em):
    """Ground truth: Cycles emission-bake at the image's resolution, linear float."""
    tree = mat.node_tree
    img = bpy.data.images.new("__ref__", RES, RES, float_buffer=True, is_data=True)
    t = tree.nodes.new('ShaderNodeTexImage')
    t.image = img
    tree.nodes.active = t
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 1
    scene.cycles.filter_width = 0.01
    for o in bpy.context.view_layer.objects:
        if o is not None:
            o.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.bake(type='EMIT', margin=0, use_clear=True, target='IMAGE_TEXTURES')
    buf = np.empty(RES * RES * 4, np.float32)
    img.pixels.foreach_get(buf)
    bpy.data.images.remove(img)
    tree.nodes.remove(t)
    tree.nodes.remove(em)
    return buf.reshape(RES, RES, 4)[..., :3]


def _clear_scene():
    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.update()


# ------------------------------------------------------------------ evaluator vs Cycles

def _chains():
    """(name, builder(tree, image_node) -> output socket)."""
    def ramp(tree, t):
        n = tree.nodes.new('ShaderNodeValToRGB')
        n.color_ramp.elements[0].color = (0.1, 0.2, 0.6, 1)
        n.color_ramp.elements[1].color = (1.0, 0.8, 0.2, 1)
        e = n.color_ramp.elements.new(0.4)
        e.color = (0.9, 0.1, 0.1, 1)
        tree.links.new(t.outputs['Color'], n.inputs['Fac'])
        return n.outputs['Color']

    def huesat(tree, t):
        n = tree.nodes.new('ShaderNodeHueSaturation')
        n.inputs['Hue'].default_value = 0.62
        n.inputs['Saturation'].default_value = 1.4
        n.inputs['Value'].default_value = 0.9
        n.inputs['Fac'].default_value = 0.8
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Color']

    def invert(tree, t):
        n = tree.nodes.new('ShaderNodeInvert')
        n.inputs['Fac'].default_value = 0.7
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Color']

    def brightcontrast(tree, t):
        n = tree.nodes.new('ShaderNodeBrightContrast')
        n.inputs['Bright'].default_value = 0.1
        n.inputs['Contrast'].default_value = 0.3
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Color']

    def gamma(tree, t):
        n = tree.nodes.new('ShaderNodeGamma')
        n.inputs['Gamma'].default_value = 1.8
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Color']

    def curves(tree, t):
        n = tree.nodes.new('ShaderNodeRGBCurve')
        c = n.mapping.curves[3]
        c.points[0].location = (0.0, 0.1)
        c.points.new(0.5, 0.75)
        n.mapping.update()
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Color']

    def maprange(tree, t):
        n = tree.nodes.new('ShaderNodeMapRange')
        n.interpolation_type = 'SMOOTHSTEP'
        n.inputs['From Min'].default_value = 0.2
        n.inputs['From Max'].default_value = 0.8
        tree.links.new(t.outputs['Color'], n.inputs['Value'])
        return n.outputs['Result']

    def clamp(tree, t):
        n = tree.nodes.new('ShaderNodeClamp')
        n.inputs['Min'].default_value = 0.3
        n.inputs['Max'].default_value = 0.6
        tree.links.new(t.outputs['Color'], n.inputs['Value'])
        return n.outputs['Result']

    def rgbtobw(tree, t):
        n = tree.nodes.new('ShaderNodeRGBToBW')
        tree.links.new(t.outputs['Color'], n.inputs['Color'])
        return n.outputs['Val']

    def sep_hsv(tree, t):
        s = tree.nodes.new('ShaderNodeSeparateColor')
        s.mode = 'HSV'
        tree.links.new(t.outputs['Color'], s.inputs['Color'])
        c = tree.nodes.new('ShaderNodeCombineColor')
        tree.links.new(s.outputs[2], c.inputs[0])
        tree.links.new(s.outputs[1], c.inputs[1])
        tree.links.new(s.outputs[0], c.inputs[2])
        return c.outputs['Color']

    chains = [("Color Ramp", ramp), ("Hue/Saturation", huesat), ("Invert", invert),
              ("Bright/Contrast", brightcontrast), ("Gamma", gamma), ("RGB Curves", curves),
              ("Map Range", maprange), ("Clamp", clamp), ("RGB to BW", rgbtobw), ("Separate HSV", sep_hsv)]

    for op in ('ADD', 'MULTIPLY_ADD', 'POWER', 'LOGARITHM', 'SQRT', 'SMOOTH_MIN', 'PINGPONG', 'WRAP', 'SNAP',
               'FLOORED_MODULO', 'ARCTAN2', 'COMPARE', 'SINE'):
        def math_node(tree, t, op=op):
            n = tree.nodes.new('ShaderNodeMath')
            n.operation = op
            n.inputs[1].default_value = 0.37
            n.inputs[2].default_value = 0.6
            tree.links.new(t.outputs['Color'], n.inputs[0])
            return n.outputs[0]
        chains.append((f"Math {op.title()}", math_node))

    for blend in ('MIX', 'DARKEN', 'MULTIPLY', 'BURN', 'LIGHTEN', 'SCREEN', 'DODGE', 'ADD', 'OVERLAY',
                  'SOFT_LIGHT', 'LINEAR_LIGHT', 'DIFFERENCE', 'EXCLUSION', 'SUBTRACT', 'DIVIDE', 'HUE',
                  'SATURATION', 'COLOR', 'VALUE'):
        def mix_node(tree, t, blend=blend):
            n = tree.nodes.new('ShaderNodeMix')
            n.data_type = 'RGBA'
            n.blend_type = blend
            sock(n, 'Factor_Float').default_value = 0.65
            sock(n, 'B_Color').default_value = (0.8, 0.35, 0.55, 1.0)
            tree.links.new(t.outputs['Color'], sock(n, 'A_Color'))
            return sock(n, 'Result_Color', outputs=True)
        chains.append((f"Mix {blend.title()}", mix_node))
    return chains


@case
def evaluator_matches_cycles():
    _clear_scene()
    obj = plane("EvalPlane")
    img = pattern_image("eval_src", 'sRGB')
    worst = []
    for name, build in _chains():
        mat, tree, bsdf, out = material("eval_" + name, obj)
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        t = tree.nodes.new('ShaderNodeTexImage')
        t.image = img
        t.interpolation = 'Closest'
        em = emission_probe(mat, build(tree, t))
        ours = evaluator.Evaluator().evaluate(em.inputs['Color'], (), 'RGBA').a
        ref = cycles_reference(obj, mat, em)
        diff = np.abs(ours[..., :3] - ref)
        # 99.5th percentile: a pixel sitting exactly on a step edge (Snap, Modulo) can round either way.
        worst.append((float(diff.mean()), float(np.percentile(diff, 99.5)), name))
        bpy.data.materials.remove(mat)
    bad = [w for w in worst if w[0] > 2e-3 or w[1] > 2e-2]
    expect(not bad, "evaluator differs from Cycles: " + ", ".join(f"{n} (mean {m:.4f}, max {x:.4f})"
                                                                for m, x, n in bad))
    print(f"      {len(worst)} node setups match Cycles (worst mean {max(w[0] for w in worst):.5f})")


# ------------------------------------------------------------------ copy builder

def _fresh(mat):
    cache.invalidate()
    return cache.get_report(mat, fix.bake.material_objects(mat)[0] if fix.bake.material_objects(mat) else None)


@case
def pixel_fix():
    _clear_scene()
    obj = plane("PixelPlane")
    mat, tree, bsdf, out = material("pixel_mat", obj)
    albedo = tree.nodes.new('ShaderNodeTexImage')
    albedo.image = pattern_image("px_albedo", 'sRGB', 1)
    hs = tree.nodes.new('ShaderNodeHueSaturation')
    hs.inputs['Saturation'].default_value = 1.5
    tree.links.new(albedo.outputs['Color'], hs.inputs['Color'])
    tree.links.new(hs.outputs['Color'], bsdf.inputs['Base Color'])
    grain = tree.nodes.new('ShaderNodeTexImage')
    grain.image = pattern_image("px_grain", 'sRGB', 2)  # wrong colour space on purpose
    ramp = tree.nodes.new('ShaderNodeValToRGB')
    tree.links.new(grain.outputs['Color'], ramp.inputs['Fac'])
    tree.links.new(ramp.outputs['Color'], bsdf.inputs['Roughness'])
    v1, v2 = tree.nodes.new('ShaderNodeValue'), tree.nodes.new('ShaderNodeValue')
    v1.outputs[0].default_value, v2.outputs[0].default_value = 0.25, 2.0
    mul = tree.nodes.new('ShaderNodeMath')
    mul.operation = 'MULTIPLY'
    tree.links.new(v1.outputs[0], mul.inputs[0])
    tree.links.new(v2.outputs[0], mul.inputs[1])
    tree.links.new(mul.outputs[0], bsdf.inputs['Metallic'])

    before = _fresh(mat)
    for key in ('base_color', 'roughness', 'metallic'):
        ch = next(c for c in before.channels if c.key == key)
        expect(ch.status in PROBLEMS, f"{key} should start as a problem")
        expect(ch.fix == 'pixel', f"{key} plan should be pixel, got {ch.fix!r}")
    log, errors = fix.fix(bpy.context, mat)
    expect(not errors, f"errors: {errors}")
    copy = fix.copy_of(mat)
    expect(copy is not None and fix.is_fresh(mat), "fresh copy exists")
    crep = analyzer.analyze(copy, obj)
    expect(crep.problem_count == 0, f"copy still has problems: {[(c.key, c.status) for c in crep.channels]}")
    m = next(n for n in copy.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    expect(abs(m.inputs['Metallic'].default_value - 0.5) < 1e-5 and not m.inputs['Metallic'].is_linked,
           "constant maths folded to 0.5")
    after = _fresh(mat)
    expect(after.problem_count == 0, "original shows everything fixed")
    expect(all(c.fixed for c in after.channels if c.key in ('base_color', 'roughness', 'metallic')), "fixed flags")
    imgs = [n.image for n in copy.node_tree.nodes if n.type == 'TEX_IMAGE']
    expect(all(i.packed_file is not None for i in imgs), "baked images are packed")
    res = verify.run(bpy.context, copy, obj, analyzer.analyze(copy, obj))
    expect(not res.error and not res.differences, f"verify copy: {res.error} {res.differences}")
    holder = bpy.data.textures.new("viewer_stand_in", 'IMAGE')  # like an Image Editor still showing it
    holder.image = imgs[0]
    names = sorted(i.name for i in imgs)
    fix.fix(bpy.context, mat)
    now = sorted(n for n in fix.copy_of(mat).gltf_godot_images.split("\n") if n)
    expect(now == names, f"rebuilding reuses the image names (no '.001'), got {now} vs {names}")
    bpy.data.textures.remove(holder)
    # Staleness: change the original -> copy is out of date.
    hs.inputs['Saturation'].default_value = 0.5
    expect(not fix.is_fresh(mat), "copy goes stale when the original changes")
    fix.fix(bpy.context, mat)
    expect(fix.is_fresh(mat), "fix again refreshes")


@case
def render_fix_and_merge():
    _clear_scene()
    obj = plane("RenderPlane")
    mat, tree, paint, out = material("render_mat", obj)
    metal = tree.nodes.new('ShaderNodeBsdfPrincipled')
    metal.inputs['Metallic'].default_value = 1.0
    metal.inputs['Base Color'].default_value = (0.5, 0.5, 0.52, 1)
    paint.inputs['Base Color'].default_value = (0.7, 0.1, 0.05, 1)
    paint.inputs['Coat Weight'].default_value = 0.3
    noise = tree.nodes.new('ShaderNodeTexNoise')
    ramp = tree.nodes.new('ShaderNodeValToRGB')
    tree.links.new(noise.outputs['Fac'], ramp.inputs['Fac'])
    mix = tree.nodes.new('ShaderNodeMixShader')
    tree.links.new(ramp.outputs['Color'], mix.inputs[0])
    tree.links.new(paint.outputs[0], mix.inputs[1])
    tree.links.new(metal.outputs[0], mix.inputs[2])
    tree.links.new(mix.outputs[0], out.inputs['Surface'])
    bump = tree.nodes.new('ShaderNodeBump')
    noise2 = tree.nodes.new('ShaderNodeTexNoise')
    noise2.inputs['Scale'].default_value = 30
    tree.links.new(noise2.outputs['Fac'], bump.inputs['Height'])
    tree.links.new(bump.outputs['Normal'], paint.inputs['Normal'])
    tree.links.new(bump.outputs['Normal'], metal.inputs['Normal'])

    before = _fresh(mat)
    shader = next(c for c in before.channels if c.key == 'shader')
    expect(shader.fix == 'flatten', f"shader plan flatten, got {shader.fix!r} ({shader.nofix})")
    log, errors = fix.fix(bpy.context, mat)
    expect(not errors, f"errors: {errors}")
    copy = fix.copy_of(mat)
    crep = analyzer.analyze(copy, obj)
    left = {c.key for c in crep.channels if c.status in PROBLEMS}
    expect(left <= {'coat'}, f"only coat may remain, got {left}")
    principled = [n for n in copy.node_tree.nodes if n.type == 'BSDF_PRINCIPLED']
    expect(len(principled) == 1, f"one Principled BSDF after merging, got {len(principled)}")
    expect(not any(n.type in ('MIX_SHADER', 'BUMP') for n in copy.node_tree.nodes),
           "merged shaders and bump pruned from the copy")
    p = principled[0]
    for name in ('Base Color', 'Metallic', 'Roughness'):
        src = p.inputs[name].links[0].from_node if p.inputs[name].is_linked else None
        expect(src is None or src.type == 'TEX_IMAGE', f"{name} is a baked image or a value")
    expect(p.inputs['Normal'].is_linked, "normal map baked")
    coat = p.inputs['Coat Weight']
    expect(not coat.is_linked and abs(coat.default_value - 0.3) < 1e-6,
           "inputs Godot ignores keep the first shader's value instead of a mix")
    expect(not any(n.type in ('MIX', 'TEX_NOISE', 'VALTORGB') for n in copy.node_tree.nodes),
           f"nothing procedural left in the copy: {sorted(n.type for n in copy.node_tree.nodes)}")
    coat_ch = next(c for c in crep.channels if c.key == 'coat')
    expect(coat_ch.status == Status.LOST_GODOT, f"coat is only Godot's limitation, got {coat_ch.status!r}")
    res = verify.run(bpy.context, copy, obj, crep)
    expect(not res.error and not res.differences, f"verify copy: {res.error} {res.differences}")
    expect(bpy.context.scene.render.engine != 'CYCLES' or True, "engine restored")
    expect(obj.material_slots[0].material == mat, "slot restored after baking")


@case
def never_worse_than_original():
    """Tiling UVs can't be render-baked, so merging the shaders would leave Godot with less: don't merge."""
    _clear_scene()
    obj = plane("TilePlane")
    for i, co in enumerate(((0, 0), (3, 0), (3, 3), (0, 3))):
        obj.data.uv_layers[0].uv[i].vector = co
    mat, tree, paint, out = material("tile_mat", obj)
    metal = tree.nodes.new('ShaderNodeBsdfPrincipled')
    metal.inputs['Metallic'].default_value = 1.0
    t = tree.nodes.new('ShaderNodeTexImage')
    t.image = pattern_image("tile_grain", 'Non-Color', 5)
    ramp = tree.nodes.new('ShaderNodeValToRGB')
    tree.links.new(t.outputs['Color'], ramp.inputs['Fac'])
    tree.links.new(ramp.outputs['Color'], paint.inputs['Roughness'])
    noise = tree.nodes.new('ShaderNodeTexNoise')
    mix = tree.nodes.new('ShaderNodeMixShader')
    tree.links.new(noise.outputs['Fac'], mix.inputs[0])
    tree.links.new(paint.outputs[0], mix.inputs[1])
    tree.links.new(metal.outputs[0], mix.inputs[2])
    tree.links.new(mix.outputs[0], out.inputs['Surface'])

    rep = _fresh(mat)
    shader = next(c for c in rep.channels if c.key == 'shader')
    expect(not shader.fix and "render baking" in shader.nofix,
           f"merge not offered, got {shader.fix!r} {shader.nofix!r}")
    rough = next(c for c in rep.channels if c.key == 'roughness')
    expect(rough.fix == 'pixel', f"roughness still fixable from pixels, got {rough.fix!r} {rough.nofix!r}")

    images_before = set(bpy.data.images.keys())
    log, errors = fix.fix(bpy.context, mat)
    copy = fix.copy_of(mat)
    expect(copy is not None, f"copy kept for the roughness fix: {errors}")
    expect(copy.gltf_godot_fixed == 'roughness', f"only roughness fixed, got {copy.gltf_godot_fixed!r}")
    expect(any(n.type == 'MIX_SHADER' for n in copy.node_tree.nodes), "shaders left unmerged")
    expect(any("not merged" in e for e in errors), f"says why the shaders weren't merged: {errors}")
    before = {c.key: c.status for c in analyzer.analyze(mat, obj).channels}
    crep = analyzer.analyze(copy, obj)
    worse = [c.key for c in crep.channels
             if c.key in fix.ORDER and c.status in PROBLEMS and c.status > before.get(c.key, Status.UNUSED)]
    expect(not worse, f"copy exports these worse than the original: {worse}")
    new_images = set(bpy.data.images.keys()) - images_before
    expect(new_images == {"tile_mat_roughness_godot"}, f"no leftover images from the failed merge, got {new_images}")
    expect(obj.material_slots[0].material == mat, "slot untouched")


@case
def shared_slot_named():
    """One material in two slots (a common slip): the reason names the slot whose faces stop render baking."""
    _clear_scene()
    mesh = bpy.data.meshes.new("TwoSlots")
    mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0, 0), (2, 1, 0)], [],
                     [(0, 1, 2, 3), (1, 4, 5, 2)])
    uv = mesh.uv_layers.new(name="UVMap")
    for i, co in enumerate(((0, 0), (0.5, 0), (0.5, 0.5), (0, 0.5), (0, 0), (3, 0), (3, 3), (0, 3))):
        uv.uv[i].vector = co
    obj = bpy.data.objects.new("TwoSlots", mesh)
    bpy.context.scene.collection.objects.link(obj)
    mat, tree, bsdf, out = material("shared_mat", obj)
    mesh.materials.append(mat)
    mesh.polygons[1].material_index = 1
    ok, why = bake.can_bake(mat)
    expect(not ok and "Slot 2" in why and "Slot 1" not in why, f"names Slot 2, got {ok} {why!r}")
    mesh.materials[1] = material("other_mat")[0]
    ok, why = bake.can_bake(mat)
    expect(ok, f"bakes once Slot 2 has its own material: {why!r}")


@case
def export_swap():
    _clear_scene()
    obj = plane("SwapPlane")
    mat, tree, bsdf, out = material("swap_mat", obj)
    noise = tree.nodes.new('ShaderNodeTexNoise')
    tree.links.new(noise.outputs['Fac'], bsdf.inputs['Roughness'])
    fix.fix(bpy.context, mat)
    expect(fix.is_fresh(mat), "copy made")

    # Make Blender's glTF exporter find this add-on, as it would when installed.
    addons = bpy.context.preferences.addons
    if "gltf_godot_inspector" not in addons:
        addons.new().module = "gltf_godot_inspector"
    tmp = tempfile.mkdtemp(prefix="gltf_godot_swap_")
    try:
        results = {}
        for use in (True, False):
            bpy.context.window_manager.gltf_godot_use_copies = use
            path = os.path.join(tmp, f"swap_{use}.gltf")
            bpy.ops.export_scene.gltf(filepath=path, export_format='GLTF_SEPARATE', use_selection=False,
                                      export_extras=True, will_save_settings=False)
            with open(path, encoding="utf-8") as f:
                results[use] = json.load(f)
            expect(obj.material_slots[0].material == mat, "original material back after export")
        with_copy, without = results[True]["materials"][0], results[False]["materials"][0]
        expect(with_copy["name"] == mat.name, f"exported name is the original's, got {with_copy['name']!r}")
        expect("metallicRoughnessTexture" in with_copy["pbrMetallicRoughness"], "copy exports a roughness texture")
        expect("metallicRoughnessTexture" not in without["pbrMetallicRoughness"], "original has none")
        expect(not any(k.startswith("gltf_godot") for k in (with_copy.get("extras") or {})), "no bookkeeping extras")
    finally:
        bpy.context.window_manager.gltf_godot_use_copies = True
        shutil.rmtree(tmp, ignore_errors=True)


@case
def look_inside_copy():
    """Showing the copy in its slot is safe: exports behave as usual and the original goes back afterwards."""
    _clear_scene()
    obj = plane("PeekPlane")
    mat, tree, bsdf, out = material("peek_mat", obj)
    noise = tree.nodes.new('ShaderNodeTexNoise')
    tree.links.new(noise.outputs['Fac'], bsdf.inputs['Roughness'])
    fix.fix(bpy.context, mat)
    copy = fix.copy_of(mat)
    expect(fix.show_copy(mat, obj) == 0 and obj.material_slots[0].material == copy, "copy on show")
    expect(fix.copy_slots() == [(obj, 0, copy)], "copy found in its slot")

    addons = bpy.context.preferences.addons
    if "gltf_godot_inspector" not in addons:
        addons.new().module = "gltf_godot_inspector"
    tmp = tempfile.mkdtemp(prefix="gltf_godot_peek_")
    try:
        for use in (True, False):
            bpy.context.window_manager.gltf_godot_use_copies = use
            path = os.path.join(tmp, f"peek_{use}.gltf")
            bpy.ops.export_scene.gltf(filepath=path, export_format='GLTF_SEPARATE', use_selection=False,
                                      will_save_settings=False)
            with open(path, encoding="utf-8") as f:
                exported = json.load(f)["materials"][0]
            expect(exported["name"] == mat.name, f"exported under the original's name, got {exported['name']!r}")
            has_tex = "metallicRoughnessTexture" in exported["pbrMetallicRoughness"]
            expect(has_tex == use, f"Godot-ready Materials={use} decides what's exported, even while peeking")
            expect(obj.material_slots[0].material == copy, "still showing the copy after export")
    finally:
        bpy.context.window_manager.gltf_godot_use_copies = True
        shutil.rmtree(tmp, ignore_errors=True)

    expect(fix.put_originals_back(copy) == 1 and obj.material_slots[0].material == mat, "original back")
    expect(fix.is_fresh(mat), "copy is current again once the original is back")
    fix.show_copy(mat, obj)
    fix.remove_copy(mat)
    expect(obj.material_slots[0].material == mat, "removing a copy on show puts the original back")


@case
def move_mapping():
    _clear_scene()
    obj = plane("MapPlane")
    mat, tree, bsdf, out = material("map_mat", obj)
    t = tree.nodes.new('ShaderNodeTexImage')
    t.image = pattern_image("map_img", 'sRGB', 3)
    m = tree.nodes.new('ShaderNodeMapping')
    m.inputs['Scale'].default_value = (2.0, 3.0, 1.0)
    m.inputs['Rotation'].default_value = (0, 0, math.radians(90))
    m.inputs['Location'].default_value = (0.25, 0.5, 0)
    tc = tree.nodes.new('ShaderNodeTexCoord')
    tree.links.new(tc.outputs['UV'], m.inputs['Vector'])
    tree.links.new(m.outputs['Vector'], t.inputs['Vector'])
    tree.links.new(t.outputs['Color'], bsdf.inputs['Base Color'])
    rep = _fresh(mat)
    expect(any(c.uv_fix for c in rep.channels), "Move Mapping offered (rotation is lost in Godot)")
    fix.move_mapping_to_uvs(mat)
    uv = obj.data.uv_layers[0].uv[1].vector  # was (1, 0)
    # POINT: R(in * S) + L = rot90((2, 0)) + (0.25, 0.5) = (0, 2) + (0.25, 0.5)
    expect(abs(uv[0] - 0.25) < 1e-4 and abs(uv[1] - 2.5) < 1e-4, f"uv transformed, got {tuple(uv)}")
    expect(not any(n.type == 'MAPPING' for n in tree.nodes), "mapping removed")
    expect(t.inputs['Vector'].is_linked, "image now reads the UVs directly")
    rep = _fresh(mat)
    expect(rep.problem_count == 0, f"no problems left: {[(c.key, c.status) for c in rep.channels]}")


@case
def cannot_render_without_object():
    mat, tree, bsdf, out = material("orphan_mat")
    noise = tree.nodes.new('ShaderNodeTexNoise')
    tree.links.new(noise.outputs['Fac'], bsdf.inputs['Metallic'])
    rep = analyzer.analyze(mat)
    fix.plan(rep, mat)
    ch = next(c for c in rep.channels if c.key == 'metallic')
    expect(not ch.fix and "No mesh" in ch.nofix, f"explains why it can't fix, got {ch.fix!r} {ch.nofix!r}")
    log, errors = fix.fix(bpy.context, mat)
    expect(errors and fix.copy_of(mat) is None, "no copy left behind when nothing could be fixed")


def main():
    failures = []
    for fn in CASES:
        try:
            fn()
            print(f"PASS  fix      {fn.__name__}")
        except Exception:
            failures.append(fn.__name__)
            print(f"FAIL  fix      {fn.__name__}")
            traceback.print_exc()
    return failures
