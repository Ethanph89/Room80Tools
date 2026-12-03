"""Builds the Supply Crate example used in WALKTHROUGH.md: supply_crate.blend plus its textures.

The crate's materials are set up the way people often set them up in Blender, including the things that don't
survive the trip to Godot, so the Material Export Inspector has something to show and fix:

  Crate_Wood   image textures, tinted with Hue/Saturation, roughness through a Color Ramp from a grain map saved
               with the wrong colour space, and a rotated Mapping node        -> pixel bake + Move Mapping into UVs
  Crate_Metal  painted metal with procedural edge wear: two Principled BSDFs mixed by a Noise mask, procedural
               bump, and a clear coat                                          -> merge + render bake
  Crate_Light  an emissive status light                                         -> already fine

Run (from the repo root):
  blender --background --factory-startup --python examples/supply_crate/build_supply_crate.py
"""

import math
import os

import bmesh
import bpy
import numpy as np
from mathutils import Vector

HERE = os.path.dirname(os.path.abspath(__file__))
TEX_DIR = os.path.join(HERE, "textures")
SIZE = 512


# --------------------------------------------------------------------------------------------- textures

def noise(size, cells_x, cells_y, seed, octaves=4):
    """Tileable fractal value noise in [0, 1], shape (size, size)."""
    rng = np.random.default_rng(seed)
    out = np.zeros((size, size), np.float32)
    amp, total = 1.0, 0.0
    for o in range(octaves):
        cx, cy = cells_x * 2 ** o, cells_y * 2 ** o
        grid = rng.random((cy, cx)).astype(np.float32)
        x = np.arange(size) * cx / size
        y = np.arange(size) * cy / size
        x0, y0 = np.floor(x).astype(int), np.floor(y).astype(int)
        fx, fy = x - x0, y - y0
        fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
        x1, y1 = (x0 + 1) % cx, (y0 + 1) % cy
        top = grid[y0][:, x0] * (1 - fx) + grid[y0][:, x1] * fx
        bot = grid[y1][:, x0] * (1 - fx) + grid[y1][:, x1] * fx
        out += amp * (top * (1 - fy)[:, None] + bot * fy[:, None])
        total += amp
        amp *= 0.5
    return out / total


def wood_maps():
    v = (np.arange(SIZE, dtype=np.float32) + 0.5) / SIZE
    planks = 4
    t = v * planks
    plank = np.floor(t).astype(int)
    local = t - plank
    rng = np.random.default_rng(7)
    plank_shift = rng.random(planks).astype(np.float32)
    plank_tint = 0.85 + 0.3 * rng.random(planks).astype(np.float32)

    warp = noise(SIZE, 3, 6, 1) * 1.6
    streaks = noise(SIZE, 2, 48, 2, octaves=3)
    rings = 0.5 + 0.5 * np.sin(2 * np.pi * (local[:, None] * 5 + warp + plank_shift[plank][:, None] * 3))
    seam = np.minimum(local, 1 - local)[:, None] * np.ones((1, SIZE), np.float32)
    seam = np.clip(seam / 0.025, 0, 1)

    grain = np.clip(0.55 * rings + 0.45 * streaks, 0, 1)
    light = np.array([0.56, 0.47, 0.38], np.float32)   # deliberately a bit grey: the material warms it up
    dark = np.array([0.32, 0.25, 0.19], np.float32)
    albedo = light + (dark - light) * grain[..., None]
    albedo *= plank_tint[plank][:, None, None]
    albedo = albedo * (0.25 + 0.75 * seam[..., None])

    height = 0.6 * rings + 0.4 * streaks - (1 - seam) * 1.5
    gy, gx = np.gradient(height)
    k = 6.0
    n = np.stack([-gx * k, -gy * k, np.ones_like(height)], axis=-1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    normal = n * 0.5 + 0.5
    return np.clip(albedo, 0, 1), grain, normal


def save_png(name, rgb, colorspace):
    h, w = rgb.shape[:2]
    if rgb.ndim == 2:
        rgb = np.repeat(rgb[..., None], 3, axis=-1)
    px = np.concatenate([rgb, np.ones((h, w, 1), np.float32)], axis=-1)
    img = bpy.data.images.new(name, w, h)
    img.colorspace_settings.name = colorspace
    img.pixels.foreach_set(px.astype(np.float32).ravel())
    path = os.path.join(TEX_DIR, name + ".png")
    img.filepath_raw = path
    img.file_format = 'PNG'
    img.save()
    bpy.data.images.remove(img)
    return path


# --------------------------------------------------------------------------------------------- mesh

def build_mesh():
    W, D, H, T = 1.2, 0.8, 0.8, 0.07
    bm = bmesh.new()

    def box(center, size, mat):
        verts = bmesh.ops.create_cube(bm, size=1.0)["verts"]
        for vert in verts:
            vert.co = Vector((vert.co.x * size[0] + center[0], vert.co.y * size[1] + center[1],
                              vert.co.z * size[2] + center[2]))
        for f in {f for vert in verts for f in vert.link_faces}:
            f.material_index = mat

    box((0, 0, H / 2), (W - 0.04, D - 0.04, H - 0.04), 0)                      # wooden body
    for y in (-(D / 2 - T / 2), D / 2 - T / 2):                                 # frame along X
        for z in (T / 2, H - T / 2):
            box((0, y, z), (W, T, T), 1)
    for x in (-(W / 2 - T / 2), W / 2 - T / 2):                                 # frame along Y
        for z in (T / 2, H - T / 2):
            box((x, 0, z), (T, D - 2 * T, T), 1)
    for x in (-(W / 2 - T / 2), W / 2 - T / 2):                                 # uprights
        for y in (-(D / 2 - T / 2), D / 2 - T / 2):
            box((x, y, H / 2), (T, T, H - 2 * T), 1)
    box((0, -(D - 0.04) / 2 - 0.004, H * 0.62), (0.46, 0.03, 0.05), 2)        # status light, sticks out a little

    # Planar UVs in metres for everything (tiling wood); the metal gets a proper layout below.
    uv = bm.loops.layers.uv.new("UVMap")
    for f in bm.faces:
        axis = max(range(3), key=lambda i: abs(f.normal[i]))
        for loop in f.loops:
            co = loop.vert.co
            u, v = [(co.y, co.z), (co.x, co.z), (co.x, co.y)][axis]
            loop[uv].uv = (u, v)

    mesh = bpy.data.meshes.new("SupplyCrate")
    bm.to_mesh(mesh)
    bm.free()
    return mesh


# --------------------------------------------------------------------------------------------- materials

def principled(tree):
    return next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')


def new_material(name):
    mat = bpy.data.materials.new(name)
    try:
        mat.use_nodes = True
    except AttributeError:
        pass
    return mat, mat.node_tree


def wood_material(paths):
    mat, tree = new_material("Crate_Wood")
    bsdf = principled(tree)
    bsdf.location = (300, 300)
    coord = tree.nodes.new('ShaderNodeTexCoord')
    coord.location = (-1100, 200)
    mapping = tree.nodes.new('ShaderNodeMapping')
    mapping.location = (-900, 200)
    mapping.inputs['Scale'].default_value = (1.3, 1.3, 1.0)
    mapping.inputs['Rotation'].default_value = (0, 0, math.radians(90))   # planks run vertically
    tree.links.new(coord.outputs['UV'], mapping.inputs['Vector'])

    def tex(name, y, colorspace):
        t = tree.nodes.new('ShaderNodeTexImage')
        t.image = bpy.data.images.load(paths[name])
        t.image.colorspace_settings.name = colorspace
        t.location = (-650, y)
        tree.links.new(mapping.outputs['Vector'], t.inputs['Vector'])
        return t

    albedo = tex("wood_albedo", 500, 'sRGB')
    grain = tex("wood_grain", 150, 'sRGB')           # mistake on purpose: data map left as sRGB
    normal = tex("wood_normal", -200, 'Non-Color')

    hue = tree.nodes.new('ShaderNodeHueSaturation')
    hue.location = (-300, 520)
    hue.inputs['Hue'].default_value = 0.52
    hue.inputs['Saturation'].default_value = 1.35
    hue.inputs['Value'].default_value = 1.05
    tree.links.new(albedo.outputs['Color'], hue.inputs['Color'])
    tree.links.new(hue.outputs['Color'], bsdf.inputs['Base Color'])

    ramp = tree.nodes.new('ShaderNodeValToRGB')
    ramp.location = (-320, 200)
    ramp.color_ramp.elements[0].color = (0.45, 0.45, 0.45, 1)
    ramp.color_ramp.elements[1].color = (0.85, 0.85, 0.85, 1)
    tree.links.new(grain.outputs['Color'], ramp.inputs['Fac'])
    tree.links.new(ramp.outputs['Color'], bsdf.inputs['Roughness'])

    nmap = tree.nodes.new('ShaderNodeNormalMap')
    nmap.location = (-300, -200)
    nmap.inputs['Strength'].default_value = 0.8
    tree.links.new(normal.outputs['Color'], nmap.inputs['Color'])
    tree.links.new(nmap.outputs['Normal'], bsdf.inputs['Normal'])
    mat.use_backface_culling = True
    return mat


def metal_material():
    mat, tree = new_material("Crate_Metal")
    out = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL')
    out.location = (700, 0)
    paint = principled(tree)
    paint.name = paint.label = "Paint"
    paint.location = (100, 300)
    paint.inputs['Base Color'].default_value = (0.75, 0.33, 0.02, 1)
    paint.inputs['Roughness'].default_value = 0.42
    paint.inputs['Coat Weight'].default_value = 0.25

    metal = tree.nodes.new('ShaderNodeBsdfPrincipled')
    metal.name = metal.label = "Bare Metal"
    metal.location = (100, -350)
    metal.inputs['Base Color'].default_value = (0.56, 0.56, 0.58, 1)
    metal.inputs['Metallic'].default_value = 1.0
    metal.inputs['Roughness'].default_value = 0.3

    wear_noise = tree.nodes.new('ShaderNodeTexNoise')
    wear_noise.location = (-500, 150)
    wear_noise.inputs['Scale'].default_value = 7.0
    wear_noise.inputs['Detail'].default_value = 8.0
    wear_noise.inputs['Roughness'].default_value = 0.62
    wear = tree.nodes.new('ShaderNodeValToRGB')
    wear.location = (-300, 150)
    wear.color_ramp.elements[0].position = 0.6
    wear.color_ramp.elements[1].position = 0.66
    tree.links.new(wear_noise.outputs['Fac'], wear.inputs['Fac'])

    mix = tree.nodes.new('ShaderNodeMixShader')
    mix.location = (450, 0)
    tree.links.new(wear.outputs['Color'], mix.inputs[0])
    tree.links.new(paint.outputs[0], mix.inputs[1])
    tree.links.new(metal.outputs[0], mix.inputs[2])
    tree.links.new(mix.outputs[0], out.inputs['Surface'])

    dents = tree.nodes.new('ShaderNodeTexNoise')
    dents.location = (-500, -150)
    dents.inputs['Scale'].default_value = 45.0
    bump = tree.nodes.new('ShaderNodeBump')
    bump.location = (-250, -150)
    bump.inputs['Strength'].default_value = 0.12
    tree.links.new(dents.outputs['Fac'], bump.inputs['Height'])
    tree.links.new(bump.outputs['Normal'], paint.inputs['Normal'])
    tree.links.new(bump.outputs['Normal'], metal.inputs['Normal'])
    mat.use_backface_culling = True
    return mat


def light_material():
    mat, tree = new_material("Crate_Light")
    bsdf = principled(tree)
    bsdf.inputs['Base Color'].default_value = (0.03, 0.03, 0.03, 1)
    bsdf.inputs['Roughness'].default_value = 0.25
    bsdf.inputs['Emission Color'].default_value = (1.0, 0.45, 0.05, 1)
    bsdf.inputs['Emission Strength'].default_value = 8.0
    mat.use_backface_culling = True
    return mat


# --------------------------------------------------------------------------------------------- scene

def main():
    os.makedirs(TEX_DIR, exist_ok=True)
    albedo, grain, normal = wood_maps()
    paths = {
        "wood_albedo": save_png("wood_albedo", albedo, 'sRGB'),
        "wood_grain": save_png("wood_grain", grain, 'Non-Color'),
        "wood_normal": save_png("wood_normal", normal, 'Non-Color'),
    }

    for o in list(bpy.data.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    for m in list(bpy.data.materials):
        bpy.data.materials.remove(m)

    mesh = build_mesh()
    for mat in (wood_material(paths), metal_material(), light_material()):
        mesh.materials.append(mat)
    obj = bpy.data.objects.new("SupplyCrate", mesh)
    bpy.context.scene.collection.objects.link(obj)

    # Give the metal frame its own non-overlapping UV layout, so its procedural look can be render-baked.
    view_layer = bpy.context.view_layer
    view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode='EDIT')
    for index in (1, 2):  # metal frame, then the light: each gets its own 0-1 layout
        bm = bmesh.from_edit_mesh(mesh)
        for f in bm.faces:
            f.select = f.material_index == index
        bmesh.update_edit_mesh(mesh)
        bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.02)
    bpy.ops.object.mode_set(mode='OBJECT')

    cam_data = bpy.data.cameras.new("Camera")
    cam = bpy.data.objects.new("Camera", cam_data)
    cam.location = Vector((2.1, -2.5, 1.45))
    cam.rotation_euler = (Vector((0, 0, 0.38)) - cam.location).to_track_quat('-Z', 'Y').to_euler()
    cam_data.lens = 45
    bpy.context.scene.collection.objects.link(cam)
    bpy.context.scene.camera = cam
    sun_data = bpy.data.lights.new("Sun", 'SUN')
    sun_data.energy = 3.0
    sun = bpy.data.objects.new("Sun", sun_data)
    sun.rotation_euler = (math.radians(50), 0, math.radians(35))
    bpy.context.scene.collection.objects.link(sun)

    path = os.path.join(HERE, "supply_crate.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path, compress=True, relative_remap=True)
    print("Saved", path)


main()
