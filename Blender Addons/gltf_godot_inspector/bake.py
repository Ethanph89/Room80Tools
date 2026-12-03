"""Render-bakes one material input (or the shading normal) into an image with Cycles.

Nothing about the user's scene is left changed: the material being baked is a temporary copy, other material
slots get a throwaway material for the duration, and render engine, samples, selection and active UV map are
all put back afterwards.
"""

import bpy
import numpy as np

from . import graph as g

TEMP = "__gltf_godot_bake__"


class BakeError(Exception):
    pass


def material_objects(material):
    return [o for o in bpy.data.objects
            if o.type == 'MESH' and any(s.material == material for s in o.material_slots)]


def can_bake(material):
    """(ok, reason). Render baking needs exactly one mesh with a UV map using the material."""
    objs = material_objects(material)
    if not objs:
        return False, "No mesh uses this material, so there's nothing to render-bake onto."
    meshes = {o.data for o in objs}
    if len(meshes) > 1:
        return False, (f"{len(meshes)} different meshes use this material. Render baking needs one, so give each "
                       "object its own material first.")
    if not objs[0].data.uv_layers:
        return False, f"'{objs[0].name}' has no UV map. Unwrap it first (the UV Unwrap Guide can help)."
    problem = uv_layout_problem(material, objs[0])
    if problem:
        return False, problem
    return True, ""


def uv_layout_problem(material, obj):
    """Render baking needs this material's faces laid out once inside the 0-1 square, without overlaps."""
    mesh = obj.data
    layer = next((u for u in mesh.uv_layers if u.active_render), mesh.uv_layers[0])
    slots = [i for i, s in enumerate(obj.material_slots) if s.material == material]
    n_loops, n_polys = len(mesh.loops), len(mesh.polygons)
    if not n_polys:
        return ""
    uv = np.empty(n_loops * 2, np.float32)
    layer.uv.foreach_get("vector", uv)
    uv = uv.reshape(-1, 2)
    start = np.empty(n_polys, np.int64)
    total = np.empty(n_polys, np.int64)
    mat_idx = np.empty(n_polys, np.int32)
    mesh.polygons.foreach_get("loop_start", start)
    mesh.polygons.foreach_get("loop_total", total)
    mesh.polygons.foreach_get("material_index", mat_idx)
    order = np.argsort(start)
    start, total, mat_idx = start[order], total[order], mat_idx[order]
    nxt = np.arange(n_loops) + 1
    ends = start + total - 1
    nxt[ends] = start
    x, y = uv[:, 0], uv[:, 1]
    cross = x * y[nxt] - x[nxt] * y
    area = 0.5 * np.add.reduceat(cross, start)

    def kind(which):
        picked = np.isin(mat_idx, which)
        if not picked.any():
            return ""
        used = uv[np.concatenate([np.arange(s, s + t) for s, t in zip(start[picked], total[picked])])]
        if (used < -0.001).any() or (used > 1.001).any():
            return "tile"
        if np.abs(area[picked]).sum() > 1.02:
            return "overlap"
        return ""

    problem = kind(slots)
    if not problem:
        return ""
    if len(slots) > 1:
        # One material in several slots is usually a slip (picking a material from the list next to its name
        # replaces the current slot's material). Name the slot whose faces break the layout.
        bad = [i for i in slots if kind([i])]
        if 0 < len(bad) < len(slots):
            which = " and ".join(f"Slot {i + 1}" for i in bad)
            what = "tile (they go outside the 0-1 square)" if kind(bad) == "tile" else "overlap"
            return (f"'{material.name}' is also in {which} of '{obj.name}', and those faces' UVs {what}, so render "
                    f"baking isn't possible. If {which} should have a different material, select {which} in the "
                    "Slot drop-down, then pick that material from the list next to the material's name.")
        listing = " and ".join(str(i + 1) for i in slots)
        return (f"'{material.name}' is in Slots {listing} of '{obj.name}', and together their faces overlap in the "
                "UVs, so render baking isn't possible. If one of those slots should have a different material, "
                "select it in the Slot drop-down and pick that material.")
    if problem == "tile":
        return ("The UVs for this material go outside the 0-1 square (they tile), so render baking would stack "
                "faces on top of each other. Use 'Move Mapping into UVs' or give it its own non-overlapping UV "
                "layout first.")
    return ("The UVs for this material overlap, so render baking would mix faces together. Give it a "
            "non-overlapping UV layout first (the UV Unwrap Guide can help).")


def _new_image(name, size, data, alpha=False):
    img = bpy.data.images.new(name, size, size, alpha=alpha, float_buffer=False, is_data=data)
    img.file_format = 'PNG'
    return img


def _dummy_material():
    mat = bpy.data.materials.new(TEMP + "other")
    try:
        mat.use_nodes = True
    except AttributeError:
        pass
    tree = mat.node_tree
    img = bpy.data.images.new(TEMP + "other", 8, 8)
    node = tree.nodes.new('ShaderNodeTexImage')
    node.image = img
    tree.nodes.active = node
    return mat, img


def bake(context, bake_material, slot_material, name, size=1024, samples=4, socket=None, data=False,
         normal=False, alpha=False):
    """Bake `socket` (a top-level input of `bake_material`) as emission, or the shading normal if `normal`.

    The bake runs on the mesh that uses `slot_material` (the original material); the shading comes from
    `bake_material` (usually the Godot copy). Returns the new, packed image.
    """
    ok, why = can_bake(slot_material)
    if not ok:
        raise BakeError(why)
    obj = material_objects(slot_material)[0]
    scene = context.scene
    view_layer = context.view_layer
    if obj.name not in view_layer.objects:
        raise BakeError(f"'{obj.name}' isn't in the current view layer.")
    if context.mode != 'OBJECT':
        raise BakeError("Switch to Object Mode first.")

    temp = bake_material.copy()
    temp.name = TEMP
    tree = temp.node_tree
    out = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
    if out is None:
        bpy.data.materials.remove(temp)
        raise BakeError("The material has no active Material Output.")
    disp = out.inputs.get('Displacement')
    if disp is not None:
        for link in list(disp.links):
            tree.links.remove(link)

    if not normal:
        node = tree.nodes.get(socket.node.name)
        target = next((s for s in node.inputs if s.identifier == socket.identifier), None) if node else None
        if target is None:
            bpy.data.materials.remove(temp)
            raise BakeError("Couldn't find the input to bake.")
        em = tree.nodes.new('ShaderNodeEmission')
        em.inputs['Strength'].default_value = 1.0
        link = g.first_link(target)
        if link is not None:
            tree.links.new(link.from_socket, em.inputs['Color'])
        else:
            v = target.default_value
            em.inputs['Color'].default_value = (v, v, v, 1.0) if target.type == 'VALUE' else tuple(v)
        for l in list(out.inputs['Surface'].links):
            tree.links.remove(l)
        tree.links.new(em.outputs[0], out.inputs['Surface'])

    img = _new_image(name, size, data or normal, alpha=alpha)
    tex = tree.nodes.new('ShaderNodeTexImage')
    tex.image = img
    for n in tree.nodes:
        n.select = False
    tex.select = True
    tree.nodes.active = tex

    dummy, dummy_img = _dummy_material()
    saved_slots = [s.material for s in obj.material_slots]
    saved_selected = [o for o in view_layer.objects if o.select_get()]
    saved_active = view_layer.objects.active
    uvs = obj.data.uv_layers
    saved_uv = uvs.active_index
    saved_engine = scene.render.engine
    saved_samples = scene.cycles.samples if hasattr(scene, "cycles") else None
    try:
        for s in obj.material_slots:
            s.material = temp if s.material == slot_material else dummy
        for o in saved_selected:
            o.select_set(False)
        obj.select_set(True)
        view_layer.objects.active = obj
        render_uv = next((i for i, u in enumerate(uvs) if u.active_render), 0)
        uvs.active_index = render_uv
        try:
            scene.render.engine = 'CYCLES'
        except TypeError:
            raise BakeError("Render baking needs Cycles, which is turned off in Preferences > Add-ons.")
        scene.cycles.samples = samples
        with context.temp_override(active_object=obj, object=obj, selected_objects=[obj],
                                   selected_editable_objects=[obj]):
            bpy.ops.object.bake(
                type='NORMAL' if normal else 'EMIT', normal_space='TANGENT', normal_r='POS_X',
                normal_g='POS_Y', normal_b='POS_Z', margin=16, margin_type='EXTEND', use_clear=True,
                target='IMAGE_TEXTURES', use_selected_to_active=False)
    except RuntimeError as exc:
        bpy.data.images.remove(img)
        raise BakeError(f"Cycles couldn't bake: {exc}")
    finally:
        for s, m in zip(obj.material_slots, saved_slots):
            s.material = m
        for o in view_layer.objects:
            if o.select_get() and o not in saved_selected:
                o.select_set(False)
        for o in saved_selected:
            try:
                o.select_set(True)
            except RuntimeError:
                pass
        view_layer.objects.active = saved_active
        uvs.active_index = saved_uv
        scene.render.engine = saved_engine
        if saved_samples is not None:
            scene.cycles.samples = saved_samples
        bpy.data.materials.remove(temp)
        bpy.data.materials.remove(dummy)
        bpy.data.images.remove(dummy_img)

    img.pack()
    return img


def gray_to_alpha(img):
    """Copy the red channel into alpha (for alpha maps baked as grey) and re-pack."""
    w, h = img.size
    buf = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(buf)
    px = buf.reshape(-1, 4)
    px[:, 3] = px[:, 0]
    img.alpha_mode = 'STRAIGHT'
    img.pixels.foreach_set(px.ravel())
    img.pack()
