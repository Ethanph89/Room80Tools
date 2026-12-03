"""Headless tests for the Material Export Inspector.

Run:
  blender --background --factory-startup --python-exit-code 1 --python "Blender Addons/gltf_godot_inspector/tests/run_tests.py"

Every case builds a material, checks the analyzer's prediction, and then runs a real export ("Verify") through
Blender's glTF exporter to make sure the prediction matches what the exporter actually writes.
"""

import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))

import bpy  # noqa: E402

import gltf_godot_inspector as addon  # noqa: E402
from gltf_godot_inspector import analyzer, cache, verify  # noqa: E402
from gltf_godot_inspector.status import Status  # noqa: E402

CASES = []
VERIFY_EXEMPT = set()


def case(fn):
    CASES.append(fn)
    return fn


# ------------------------------------------------------------------ builders

def new_mat(name):
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except AttributeError:
        pass
    tree = m.node_tree
    bsdf = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
    out = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    return m, tree, bsdf, out


def image(name, colorspace='sRGB'):
    im = bpy.data.images.new(name, 8, 8)
    im.colorspace_settings.name = colorspace
    return im


def tex(tree, im):
    n = tree.nodes.new('ShaderNodeTexImage')
    n.image = im
    return n


def sock(node, ident, outputs=False):
    for s in (node.outputs if outputs else node.inputs):
        if s.identifier == ident:
            return s
    raise KeyError(ident)


def link(tree, a, b):
    tree.links.new(a, b)


def chan(rep, key):
    for c in rep.channels:
        if c.key == key:
            return c
    raise AssertionError(f"channel {key!r} missing; have {[c.key for c in rep.channels]}")


def mark(rep, mat, node):
    return rep.marks.get(("MAT", mat.name_full, node.name))


def expect(cond, msg):
    if not cond:
        raise AssertionError(msg)


def run_analysis(mat):
    rep = analyzer.analyze(mat)
    expect(not rep.error, f"analyzer error: {rep.error}")
    return rep


# ------------------------------------------------------------------ cases

@case
def plain_principled():
    m, tree, bsdf, out = new_mat("plain")
    rep = run_analysis(m)
    expect(rep.problem_count == 0, f"expected no problems, got {[(c.key, c.status) for c in rep.channels]}")
    expect(chan(rep, 'base_color').status == Status.OK, "base color OK")
    return m


@case
def image_base_color():
    m, tree, bsdf, out = new_mat("image_base")
    t = tex(tree, image("albedo"))
    link(tree, t.outputs['Color'], bsdf.inputs['Base Color'])
    rep = run_analysis(m)
    expect(chan(rep, 'base_color').status == Status.OK, "base color OK")
    expect(mark(rep, m, t).status == Status.OK, "image node OK")
    expect(rep.prediction["tex.baseColor"], "texture predicted")
    return m


@case
def color_ramp_between():
    m, tree, bsdf, out = new_mat("ramp")
    t = tex(tree, image("albedo_ramp"))
    ramp = tree.nodes.new('ShaderNodeValToRGB')
    link(tree, t.outputs['Color'], ramp.inputs['Fac'])
    link(tree, ramp.outputs['Color'], bsdf.inputs['Base Color'])
    rep = run_analysis(m)
    expect(chan(rep, 'base_color').status == Status.CHANGED, "base color CHANGED")
    expect(mark(rep, m, ramp).status == Status.LOST_EXPORT, "ramp LOST_EXPORT")
    return m


@case
def noise_metallic():
    m, tree, bsdf, out = new_mat("noise_metal")
    noise = tree.nodes.new('ShaderNodeTexNoise')
    link(tree, noise.outputs['Fac'], bsdf.inputs['Metallic'])
    rep = run_analysis(m)
    c = chan(rep, 'metallic')
    expect(c.status == Status.LOST_EXPORT, f"metallic LOST_EXPORT, got {c.status}")
    expect(rep.prediction["metallic"] == 1.0, "Godot metallic 1.0")
    expect(mark(rep, m, noise).status == Status.LOST_EXPORT, "noise LOST_EXPORT")
    return m


@case
def coat():
    m, tree, bsdf, out = new_mat("coat")
    bsdf.inputs['Coat Weight'].default_value = 0.5
    rep = run_analysis(m)
    expect(chan(rep, 'coat').status == Status.LOST_GODOT, "coat LOST_GODOT")
    expect("KHR_materials_clearcoat" in rep.prediction["ext"], "clearcoat ext predicted")
    return m


@case
def bump_as_normal():
    m, tree, bsdf, out = new_mat("bump")
    t = tex(tree, image("height", 'Non-Color'))
    bump = tree.nodes.new('ShaderNodeBump')
    link(tree, t.outputs['Color'], bump.inputs['Height'])
    link(tree, bump.outputs['Normal'], bsdf.inputs['Normal'])
    rep = run_analysis(m)
    expect(chan(rep, 'normal').status == Status.CHANGED, "normal CHANGED")
    expect(mark(rep, m, bump).status == Status.LOST_EXPORT, "bump LOST_EXPORT")
    return m


@case
def normal_map_ok():
    m, tree, bsdf, out = new_mat("normal_ok")
    t = tex(tree, image("nrm", 'Non-Color'))
    nm = tree.nodes.new('ShaderNodeNormalMap')
    nm.inputs['Strength'].default_value = 0.7
    link(tree, t.outputs['Color'], nm.inputs['Color'])
    link(tree, nm.outputs['Normal'], bsdf.inputs['Normal'])
    rep = run_analysis(m)
    expect(chan(rep, 'normal').status == Status.OK, f"normal OK, got {chan(rep, 'normal').findings}")
    return m


@case
def normal_map_srgb():
    m, tree, bsdf, out = new_mat("normal_srgb")
    t = tex(tree, image("nrm_srgb", 'sRGB'))
    nm = tree.nodes.new('ShaderNodeNormalMap')
    link(tree, t.outputs['Color'], nm.inputs['Color'])
    link(tree, nm.outputs['Normal'], bsdf.inputs['Normal'])
    rep = run_analysis(m)
    expect(chan(rep, 'normal').status == Status.CHANGED, "sRGB normal map CHANGED")
    return m


@case
def mix_two_principled():
    m, tree, bsdf, out = new_mat("mix_shader")
    b2 = tree.nodes.new('ShaderNodeBsdfPrincipled')
    mix = tree.nodes.new('ShaderNodeMixShader')
    link(tree, bsdf.outputs[0], mix.inputs[1])
    link(tree, b2.outputs[0], mix.inputs[2])
    link(tree, mix.outputs[0], out.inputs['Surface'])
    rep = run_analysis(m)
    expect(chan(rep, 'shader').status == Status.CHANGED, "shader CHANGED")
    expect(mark(rep, m, mix).status == Status.LOST_EXPORT, "mix LOST_EXPORT")
    expect(mark(rep, m, b2).status == Status.LOST_EXPORT, "second principled LOST_EXPORT")
    return m


@case
def procedural_emission():
    m, tree, bsdf, out = new_mat("noise_emission")
    noise = tree.nodes.new('ShaderNodeTexNoise')
    link(tree, noise.outputs['Color'], bsdf.inputs['Emission Color'])
    bsdf.inputs['Emission Strength'].default_value = 2.0
    rep = run_analysis(m)
    expect(chan(rep, 'emission').status == Status.CHANGED, "emission CHANGED (white glow)")
    return m


@case
def alpha_clip():
    m, tree, bsdf, out = new_mat("alpha_clip")
    t = tex(tree, image("cutout"))
    rnd = tree.nodes.new('ShaderNodeMath')
    rnd.operation = 'ROUND'
    link(tree, t.outputs['Color'], bsdf.inputs['Base Color'])
    link(tree, t.outputs['Alpha'], rnd.inputs[0])
    link(tree, rnd.outputs[0], bsdf.inputs['Alpha'])
    rep = run_analysis(m)
    expect(chan(rep, 'alpha').status == Status.OK, f"alpha OK, got {chan(rep, 'alpha').findings}")
    expect(rep.prediction["alphaMode"] == "MASK", "MASK predicted")
    return m


@case
def mapping_on_normal_only():
    m, tree, bsdf, out = new_mat("mapping_normal")
    base = tex(tree, image("base_tiled"))
    link(tree, base.outputs['Color'], bsdf.inputs['Base Color'])
    t = tex(tree, image("nrm_tiled", 'Non-Color'))
    mp = tree.nodes.new('ShaderNodeMapping')
    mp.inputs['Scale'].default_value = (4.0, 4.0, 1.0)
    uv = tree.nodes.new('ShaderNodeTexCoord')
    link(tree, uv.outputs['UV'], mp.inputs['Vector'])
    link(tree, mp.outputs['Vector'], t.inputs['Vector'])
    nm = tree.nodes.new('ShaderNodeNormalMap')
    link(tree, t.outputs['Color'], nm.inputs['Color'])
    link(tree, nm.outputs['Normal'], bsdf.inputs['Normal'])
    rep = run_analysis(m)
    expect(chan(rep, 'normal').status == Status.CHANGED, "normal CHANGED by Godot transform rule")
    expect(chan(rep, 'base_color').status == Status.OK, "base color OK")
    return m


@case
def unlit_background():
    m, tree, bsdf, out = new_mat("unlit")
    bg = tree.nodes.new('ShaderNodeBackground')
    link(tree, bg.outputs[0], out.inputs['Surface'])
    rep = run_analysis(m)
    expect(rep.shading == "UNLIT", "unlit")
    expect("KHR_materials_unlit" in rep.prediction["ext"], "unlit ext")
    return m


@case
def diffuse_only():
    m, tree, bsdf, out = new_mat("diffuse")
    d = tree.nodes.new('ShaderNodeBsdfDiffuse')
    link(tree, d.outputs[0], out.inputs['Surface'])
    rep = run_analysis(m)
    expect(chan(rep, 'shader').status == Status.LOST_EXPORT, "shader LOST_EXPORT")
    expect(mark(rep, m, d).status == Status.LOST_EXPORT, "diffuse LOST_EXPORT")
    return m


@case
def subsurface():
    m, tree, bsdf, out = new_mat("sss")
    bsdf.inputs['Subsurface Weight'].default_value = 0.3
    rep = run_analysis(m)
    expect(chan(rep, 'subsurface').status == Status.LOST_EXPORT, "subsurface LOST_EXPORT")
    return m


@case
def separate_green_roughness():
    m, tree, bsdf, out = new_mat("orm")
    t = tex(tree, image("orm", 'Non-Color'))
    sep = tree.nodes.new('ShaderNodeSeparateColor')
    link(tree, t.outputs['Color'], sep.inputs['Color'])
    link(tree, sep.outputs['Green'], bsdf.inputs['Roughness'])
    link(tree, sep.outputs['Blue'], bsdf.inputs['Metallic'])
    rep = run_analysis(m)
    expect(chan(rep, 'roughness').status == Status.OK, f"roughness OK, got {chan(rep, 'roughness').findings}")
    expect(chan(rep, 'metallic').status == Status.OK, "metallic OK")
    return m


@case
def ramp_inside_group():
    m, tree, bsdf, out = new_mat("group_ramp")
    ng = bpy.data.node_groups.new("RampGroup", 'ShaderNodeTree')
    ng.interface.new_socket(name="In", in_out='INPUT', socket_type='NodeSocketColor')
    ng.interface.new_socket(name="Out", in_out='OUTPUT', socket_type='NodeSocketColor')
    gi = ng.nodes.new('NodeGroupInput')
    go = ng.nodes.new('NodeGroupOutput')
    ramp = ng.nodes.new('ShaderNodeValToRGB')
    ng.links.new(gi.outputs[0], ramp.inputs['Fac'])
    ng.links.new(ramp.outputs['Color'], go.inputs[0])
    gnode = tree.nodes.new('ShaderNodeGroup')
    gnode.node_tree = ng
    t = tex(tree, image("albedo_group"))
    link(tree, t.outputs['Color'], gnode.inputs[0])
    link(tree, gnode.outputs[0], bsdf.inputs['Base Color'])
    rep = run_analysis(m)
    expect(chan(rep, 'base_color').status == Status.CHANGED, "base CHANGED")
    expect(mark(rep, m, gnode).status == Status.LOST_EXPORT, "group node flagged")
    expect(rep.marks.get(("GROUP", ng.name_full, ramp.name)).status == Status.LOST_EXPORT, "ramp inside group flagged")
    return m


@case
def two_images_multiplied():
    m, tree, bsdf, out = new_mat("two_images")
    a = tex(tree, image("img_a"))
    b = tex(tree, image("img_b"))
    mix = tree.nodes.new('ShaderNodeMix')
    mix.data_type = 'RGBA'
    mix.blend_type = 'MULTIPLY'
    sock(mix, 'Factor_Float').default_value = 1.0
    link(tree, a.outputs['Color'], sock(mix, 'A_Color'))
    link(tree, b.outputs['Color'], sock(mix, 'B_Color'))
    link(tree, sock(mix, 'Result_Color', outputs=True), bsdf.inputs['Base Color'])
    rep = run_analysis(m)
    expect(chan(rep, 'base_color').status == Status.CHANGED, "base CHANGED")
    expect(mark(rep, m, b).status == Status.LOST_EXPORT, "second image skipped")
    return m


@case
def value_node_roughness():
    m, tree, bsdf, out = new_mat("value_rough")
    v = tree.nodes.new('ShaderNodeValue')
    v.outputs[0].default_value = 0.3
    link(tree, v.outputs[0], bsdf.inputs['Roughness'])
    rep = run_analysis(m)
    expect(chan(rep, 'roughness').status == Status.OK, "roughness OK")
    expect(abs(rep.prediction["roughness"] - 0.3) < 1e-4, "0.3 predicted")
    return m


@case
def image_times_half_metallic():
    m, tree, bsdf, out = new_mat("metal_half")
    t = tex(tree, image("metal", 'Non-Color'))
    mul = tree.nodes.new('ShaderNodeMath')
    mul.operation = 'MULTIPLY'
    mul.inputs[1].default_value = 0.5
    link(tree, t.outputs['Color'], mul.inputs[0])
    link(tree, mul.outputs[0], bsdf.inputs['Metallic'])
    rep = run_analysis(m)
    expect(chan(rep, 'metallic').status == Status.OK, f"metallic OK, got {chan(rep, 'metallic').findings}")
    expect(abs(rep.prediction["metallic"] - 0.5) < 1e-4, "factor 0.5")
    return m


@case
def transmission_and_specular():
    m, tree, bsdf, out = new_mat("glassy")
    bsdf.inputs['Transmission Weight'].default_value = 1.0
    bsdf.inputs['IOR'].default_value = 1.33
    bsdf.inputs['Specular IOR Level'].default_value = 0.7
    rep = run_analysis(m)
    expect(chan(rep, 'transmission').status == Status.LOST_GODOT, "transmission LOST_GODOT")
    expect(chan(rep, 'specular').status == Status.LOST_GODOT, "specular LOST_GODOT")
    expect(chan(rep, 'ior').status == Status.LOST_GODOT, "ior LOST_GODOT")
    return m


@case
def no_surface():
    m, tree, bsdf, out = new_mat("no_surface")
    for l in list(tree.links):
        tree.links.remove(l)
    rep = run_analysis(m)
    expect(chan(rep, 'shader').status == Status.LOST_EXPORT, "shader LOST_EXPORT")
    VERIFY_EXEMPT.add(m.name)
    return m


# ------------------------------------------------------------------ runner

def main():
    addon.register()
    failures = []
    materials = []
    try:
        for fn in CASES:
            try:
                materials.append(fn())
                print(f"PASS  analyze  {fn.__name__}")
            except Exception:
                failures.append(fn.__name__)
                print(f"FAIL  analyze  {fn.__name__}")
                traceback.print_exc()

        # Ground truth: every prediction must match a real export.
        for mat in materials:
            if mat is None or mat.name in VERIFY_EXEMPT:
                continue
            rep = cache.get_report(mat, None)
            res = verify.run(bpy.context, mat, None, rep)
            if res.error or res.differences:
                failures.append(f"verify:{mat.name}")
                print(f"FAIL  verify   {mat.name}: {res.error or ''} {res.differences}")
            else:
                print(f"PASS  verify   {mat.name}  ({res.seconds:.2f}s)")
            leftovers = [o.name for o in bpy.data.objects if o.name.startswith(verify.PROBE_NAME)]
            if leftovers:
                failures.append(f"cleanup:{mat.name}")
                print(f"FAIL  cleanup  probe objects left behind: {leftovers}")

        sys.path.insert(0, HERE)
        import fix_tests
        failures += fix_tests.main()
    finally:
        addon.unregister()

    print()
    print(f"{len(CASES)} analysis cases, {len(failures)} failure(s)")
    if failures:
        raise SystemExit(1)


main()
