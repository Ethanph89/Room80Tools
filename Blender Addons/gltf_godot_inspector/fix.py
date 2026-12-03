"""Builds each material's "Godot copy": a version of the material the glTF exporter and Godot 4.6 understand.

The original material is never changed (except by the explicit "Move Mapping into UVs" action). The copy is
rebuilt from the original every time Fix runs, then each problem input is resolved in the cheapest exact way:

  simplify  - a chain of plain values becomes one plain value
  pixel     - a per-pixel chain on images (Color Ramp, Hue/Saturation, Math, Mix…) is computed on the pixels
  render    - anything else (procedural textures, bump, mixed shaders…) is render-baked with Cycles
  flatten   - Mix Shader / other BSDFs are merged into one Principled BSDF first

The export hook (export_hook.py) swaps the copy in only while exporting, and renames it back to the original.
"""

import hashlib

import bpy
import numpy as np
from bpy.props import PointerProperty, StringProperty

from . import analyzer, bake, prefs
from . import graph as g
from .evaluator import Evaluator, Field, Unsupported, _resample, linear_to_srgb
from .status import PROBLEMS, Status

SUFFIX = " [Godot]"
# Bump when fixing changes what a copy contains, so copies made by an older version show "Update Godot Copy".
FIXER_VERSION = "2"
ORDER = ('shader', 'base_color', 'alpha', 'metallic', 'roughness', 'normal', 'emission', 'occlusion')
GODOT_TEXTURE_CHANNELS = ('base_color', 'alpha', 'metallic', 'roughness', 'normal', 'emission', 'occlusion')
FIXABLE_CATS = {'node', 'colorspace', 'mapping', 'sampler'}


class FixError(Exception):
    pass


# --------------------------------------------------------------------------------------------- original <-> copy

def source_of(mat):
    return getattr(mat, "gltf_godot_source", None)


def is_copy(mat):
    return source_of(mat) is not None


def copy_of(mat):
    c = getattr(mat, "gltf_godot_copy", None)
    if c is not None and source_of(c) == mat:
        return c
    return None


def copy_slots(copy=None):
    """(object, slot index, copy) for every material slot holding a Godot copy (or just `copy`)."""
    found = []
    for obj in bpy.data.objects:
        for i, slot in enumerate(obj.material_slots):
            m = slot.material
            if m is not None and is_copy(m) and (copy is None or m == copy):
                found.append((obj, i, m))
    return found


def show_copy(material, obj):
    """Put the Godot copy in `obj`'s slots that use `material`, to look at it. Returns the first slot index."""
    c = copy_of(material)
    if c is None:
        raise FixError("This material has no Godot copy yet.")
    slots = [i for i, s in enumerate(obj.material_slots) if s.material == material]
    if not slots:
        raise FixError(f"'{obj.name}' doesn't use this material.")
    for i in slots:
        obj.material_slots[i].material = c
    return slots[0]


def put_originals_back(copy=None):
    """Swap Godot copies sitting in material slots back to their originals. Returns how many slots changed."""
    n = 0
    for obj, i, c in copy_slots(copy):
        obj.material_slots[i].material = source_of(c)
        n += 1
    return n


_HASH_SKIP = {
    'rna_type', 'name', 'label', 'location', 'location_absolute', 'width', 'height', 'dimensions', 'select',
    'show_options', 'show_preview', 'hide', 'show_texture', 'color', 'use_custom_color', 'parent',
    'warning_propagation', 'color_tag', 'type', 'internal_links', 'inputs', 'outputs', 'bl_idname', 'bl_label',
    'bl_description', 'bl_icon', 'bl_static_type', 'bl_width_default', 'bl_width_min', 'bl_width_max',
    'bl_height_default', 'bl_height_min', 'bl_height_max', 'is_active_output',
}


def _hash_value(h, v):
    try:
        if hasattr(v, "__len__") and not isinstance(v, str):
            v = tuple(round(x, 6) if isinstance(x, float) else x for x in v)
        elif isinstance(v, float):
            v = round(v, 6)
        h.update(repr(v).encode())
    except Exception:
        pass


def _hash_tree(h, tree, seen):
    if tree is None or tree.as_pointer() in seen:
        return
    seen.add(tree.as_pointer())
    for node in tree.nodes:
        h.update(f"{node.bl_idname}|{node.name}|{node.mute}".encode())
        for p in node.bl_rna.properties:
            if p.identifier in _HASH_SKIP or p.type == 'COLLECTION':
                continue
            v = getattr(node, p.identifier, None)
            if p.type == 'POINTER':
                if isinstance(v, bpy.types.Image):
                    h.update(f"{v.name_full}|{tuple(v.size)}|{v.source}|{v.filepath}|"
                             f"{v.colorspace_settings.name}|{v.is_dirty}".encode())
                elif isinstance(v, bpy.types.NodeTree):
                    _hash_tree(h, v, seen)
                elif isinstance(v, bpy.types.ID):
                    h.update(v.name_full.encode())
                continue
            _hash_value(h, v)
        for s in node.inputs:
            if hasattr(s, "default_value"):
                _hash_value(h, s.default_value)
        ramp = getattr(node, "color_ramp", None)
        if ramp is not None:
            h.update(f"{ramp.interpolation}|{ramp.color_mode}".encode())
            for e in ramp.elements:
                _hash_value(h, (e.position,) + tuple(e.color))
        mapping = getattr(node, "mapping", None)
        if isinstance(mapping, bpy.types.CurveMapping):
            for c in mapping.curves:
                for pt in c.points:
                    _hash_value(h, tuple(pt.location))
    for link in tree.links:
        h.update(f"{link.from_node.name}.{link.from_socket.identifier}>{link.to_node.name}."
                 f"{link.to_socket.identifier}|{link.is_muted}".encode())


def source_hash(material):
    """Changes whenever anything that affects the Godot copy changes: nodes, images, or the mesh's UVs."""
    h = hashlib.sha1(f"fixer {FIXER_VERSION}|".encode())
    _hash_tree(h, material.node_tree, set())
    h.update(f"{material.use_backface_culling}".encode())
    for obj in bake.material_objects(material):
        mesh = obj.data
        h.update(f"{mesh.name_full}|{len(mesh.loops)}|{len(mesh.polygons)}".encode())
        for layer in mesh.uv_layers:
            h.update(f"{layer.name}|{layer.active_render}".encode())
            if layer.active_render:
                uv = np.empty(len(mesh.loops) * 2, np.float32)
                layer.uv.foreach_get("vector", uv)
                h.update(uv.tobytes())
        idx = np.empty(len(mesh.polygons), np.int32)
        mesh.polygons.foreach_get("material_index", idx)
        h.update(idx.tobytes())
    return h.hexdigest()


def is_fresh(material):
    c = copy_of(material)
    return c is not None and c.gltf_godot_hash == source_hash(material)


def _image_in_node_trees(img):
    trees = [m.node_tree for m in bpy.data.materials if m.node_tree is not None] + list(bpy.data.node_groups)
    return any(n.type == 'TEX_IMAGE' and n.image == img for t in trees for n in t.nodes)


def remove_copy(material):
    for c in [m for m in bpy.data.materials if source_of(m) == material]:
        put_originals_back(c)  # never leave an empty slot behind
        names = [n for n in c.gltf_godot_images.split("\n") if n]
        bpy.data.materials.remove(c)
        for name in names:
            # The copy's baked images go with it, even if an Image Editor is still showing one (otherwise every
            # rebuild would leave a packed image behind and name the new one '.001').
            im = bpy.data.images.get(name)
            if im is not None and not _image_in_node_trees(im):
                bpy.data.images.remove(im)
    if getattr(material, "gltf_godot_copy", None) is not None:
        material.gltf_godot_copy = None


def _new_copy(material):
    remove_copy(material)
    copy = material.copy()
    copy.name = material.name + SUFFIX
    copy.use_fake_user = True
    copy.gltf_godot_copy = None
    copy.gltf_godot_source = material
    copy.gltf_godot_fixed = ""
    copy.gltf_godot_images = ""
    copy.gltf_godot_hash = ""
    material.gltf_godot_copy = copy
    return copy


# --------------------------------------------------------------------------------------------- planning (cheap)

def plan(report, material):
    """Fill each problem channel's .fix / .nofix / .uv_fix without changing anything."""
    can_render, render_why = bake.can_bake(material)
    movable = mapping_movable(material) is not None
    info = None
    for ch in report.channels:
        if ch.status not in PROBLEMS or ch.fixed:
            continue
        cats = ch.problem_cats
        ch.uv_fix = movable and 'mapping' in cats
        if ch.key not in ORDER or not (cats & FIXABLE_CATS):
            if cats & {'godot'}:
                ch.nofix = "Godot's importer ignores this. It needs a Godot-side plugin or manual setup in Godot."
            elif cats & {'gltf'}:
                ch.nofix = "glTF has no way to store this, so it can only be recreated in Godot."
            elif cats & {'image'}:
                ch.nofix = "Fix the image itself (see above)."
            else:
                ch.nofix = "This can't be fixed automatically."
            continue
        if ch.key == 'shader':
            ok, why = _flatten_possible(material)
            if ok and not can_render and _merge_needs_render(material):
                ok, why = False, f"Merging the shaders needs render baking, which isn't possible here. {render_why}"
            ch.fix, ch.nofix = ('flatten', "") if ok else ("", why)
            continue
        if cats <= {'sampler'}:
            ch.fix = 'settings'
            continue
        if cats <= {'mapping', 'sampler'}:
            ch.fix, ch.nofix = ('render', "") if can_render else ("", render_why)
            continue
        if info is None:
            info = analyzer.exported_shader(material)
        method = _pixel_possible(material, ch.key, info)
        if method:
            ch.fix = 'pixel'
        elif can_render:
            ch.fix = 'render'
        else:
            ch.nofix = render_why


def _channel_socket(material, key, info=None):
    """(socket, stack) the exporter reads for a channel, in this material."""
    info = info or analyzer.exported_shader(material)
    if key == 'occlusion':
        for node, stack in g.iter_nodes(material.node_tree):
            if node.type == 'GROUP' and node.node_tree is not None and \
                    node.node_tree.name.lower().startswith(analyzer.GLTF_GROUP_PREFIXES):
                s = node.inputs.get('Occlusion')
                if s is not None and g.first_link(s) is not None:
                    return s, stack
        return None, ()
    if info["backgrounds"] and key == 'base_color':
        bv = info["backgrounds"][0]
        return bv.node.inputs.get('Color'), bv.stack
    if key == 'emission' and info["emissions"]:
        ev = info["emissions"][0]
        return ev.node.inputs.get('Color'), ev.stack
    if not info["principled"]:
        return None, ()
    bv = info["principled"][0]
    name = {'base_color': 'Base Color', 'alpha': 'Alpha', 'metallic': 'Metallic', 'roughness': 'Roughness',
            'normal': 'Normal', 'emission': 'Emission Color'}.get(key)
    return (bv.node.inputs.get(name), bv.stack) if name else (None, ())


def _pixel_possible(material, key, info):
    sock, stack = _channel_socket(material, key, info)
    if sock is None:
        return False
    if key == 'normal':
        r = g.resolve(sock, stack)
        if r is None or r[0].type != 'NORMAL_MAP' or r[0].space != 'TANGENT':
            return False
        sock, stack = r[0].inputs['Color'], r[2]
    try:
        Evaluator().check(sock, stack)
        return True
    except Unsupported:
        return False


# --------------------------------------------------------------------------------------------- node helpers

def _sock(node, ident, outputs=False):
    for s in (node.outputs if outputs else node.inputs):
        if s.identifier == ident:
            return s
    return None


def _set_default(target, value):
    if target.type == 'RGBA':
        if isinstance(value, (int, float)):
            value = (value, value, value)
        value = tuple(value)[:3]
        target.default_value = (value[0], value[1], value[2], 1.0)
    elif target.type == 'VALUE':
        if not isinstance(value, (int, float)):
            value = tuple(value)
            value = 0.2126 * value[0] + 0.7152 * value[1] + 0.0722 * value[2]
        target.default_value = float(value)
    elif target.type == 'VECTOR':
        target.default_value = tuple(value)[:3]


def _feed(tree, source, target):
    """Make `target` receive whatever `source` receives (its link, or its typed-in value)."""
    link = g.first_link(source)
    if link is not None:
        tree.links.new(link.from_socket, target)
    elif hasattr(source, "default_value") and hasattr(target, "default_value"):
        _set_default(target, source.default_value)


def _unlink(tree, sock):
    for link in list(sock.links):
        tree.links.remove(link)


def _set_const(tree, sock, field):
    _unlink(tree, sock)
    _set_default(sock, field.value())


def _place(node, anchor, dx, dy=0.0):
    node.location = (anchor.location.x + dx, anchor.location.y + dy)


class _State:
    def __init__(self, context, source, copy):
        p = prefs.get()
        self.context = context
        self.source = source
        self.copy = copy
        self.tree = copy.node_tree
        self.size = int(getattr(p, "bake_resolution", "1024"))
        self.samples = int(getattr(p, "bake_samples", 4))
        self.max_res = int(getattr(p, "pixel_max_resolution", 2048))
        self.images = []
        objs = bake.material_objects(source)
        self.obj = objs[0] if objs else None

    def image_name(self, key):
        return f"{self.source.name}_{key}_godot"

    def track(self, img):
        self.images.append(img.name)
        return img

    def analyze(self):
        return analyzer.analyze(self.copy, self.obj)


def _image_from_field(st, field, key, srgb, alpha=False):
    a = field.a
    h, w = a.shape[:2]
    if field.kind == 'VALUE':
        rgb = np.repeat(a[..., :1], 3, axis=-1)
    else:
        rgb = a[..., :3]
    rgb = linear_to_srgb(rgb) if srgb else np.clip(rgb, 0.0, 1.0)
    alpha_ch = np.clip(a[..., :1], 0.0, 1.0) if alpha else np.ones((h, w, 1), np.float32)
    img = bpy.data.images.new(st.image_name(key), w, h, alpha=alpha, float_buffer=False, is_data=not srgb)
    img.pixels.foreach_set(np.concatenate([rgb, alpha_ch], axis=-1).astype(np.float32).ravel())
    img.file_format = 'PNG'
    img.pack()
    return st.track(img)


def _link_image(st, img, sock, uv=None, output='Color', via_round=False):
    tree = st.tree
    anchor = sock.node
    t = tree.nodes.new('ShaderNodeTexImage')
    t.image = img
    t.label = img.name
    idx = list(anchor.inputs).index(sock) if sock in list(anchor.inputs) else 0
    _place(t, anchor, -460, -30 * idx)
    vec = None
    if uv and uv.get("uv"):
        u = tree.nodes.new('ShaderNodeUVMap')
        u.uv_map = uv["uv"]
        _place(u, t, -420)
        vec = u.outputs['UV']
    mapping = uv.get("mapping") if uv else None
    if mapping is not None:
        m = tree.nodes.new('ShaderNodeMapping')
        m.vector_type = mapping.vector_type
        for name in ('Location', 'Rotation', 'Scale'):
            m.inputs[name].default_value = tuple(mapping.inputs[name].default_value)
        _place(m, t, -220)
        if vec is None:
            tc = tree.nodes.new('ShaderNodeTexCoord')
            _place(tc, m, -220)
            vec = tc.outputs['UV']
        tree.links.new(vec, m.inputs['Vector'])
        vec = m.outputs['Vector']
    if vec is not None:
        tree.links.new(vec, t.inputs['Vector'])
    src = t.outputs[output]
    if via_round:
        r = tree.nodes.new('ShaderNodeMath')
        r.operation = 'ROUND'
        _place(r, t, 300, -60)
        tree.links.new(src, r.inputs[0])
        src = r.outputs[0]
    _unlink(tree, sock)
    tree.links.new(src, sock)
    return t


def _render(st, sock, key, data, alpha=False, clip=False, reason=""):
    ok, why = bake.can_bake(st.source)
    if not ok:
        raise FixError(f"{reason[:1].upper() + reason[1:]}, and it can't be render-baked: {why}" if reason else why)
    img = bake.bake(st.context, st.copy, st.source, st.image_name(key), st.size, st.samples, socket=sock,
                    data=data, alpha=alpha)
    st.track(img)
    if alpha:
        bake.gray_to_alpha(img)
    _link_image(st, img, sock, None, output='Alpha' if alpha else 'Color', via_round=clip)
    why = f" because {reason}" if reason else ""
    return f"render-baked ({st.size}×{st.size}){why}."


def _resolve_socket(st, sock, stack, key, kind, srgb, alpha=False, clip=False, force_render=False):
    if stack:
        raise FixError("This input is inside a node group, which the fixer can't edit. Ungroup it first "
                       "(select the group, Ctrl+Alt+G).")
    reason = ""
    field = None
    ev = Evaluator(st.max_res)
    if not force_render:
        try:
            field = ev.evaluate(sock, stack, kind)
        except Unsupported as exc:
            reason = exc.reason
    if field is not None:
        if field.is_const:
            if alpha and field.value() < 1.0 and clip:
                _set_const(st.tree, sock, field)
            else:
                _set_const(st.tree, sock, field)
            return "simplified to a plain value."
        img = _image_from_field(st, field, key, srgb=srgb, alpha=alpha)
        _link_image(st, img, sock, ev.uv, output='Alpha' if alpha else 'Color', via_round=clip)
        return f"baked from the image pixels ({img.size[0]}×{img.size[1]})."
    return _render(st, sock, key, data=not srgb, alpha=alpha, clip=clip, reason=reason)


# --------------------------------------------------------------------------------------------- channel fixers

def _principled(st):
    info = analyzer.exported_shader(st.copy)
    return info, (info["principled"][0] if info["principled"] else None)


def _fix_scalar(st, key, force_render=False):
    sock, stack = _channel_socket(st.copy, key)
    if sock is None:
        raise FixError("Couldn't find the input to fix.")
    return _resolve_socket(st, sock, stack, key, 'VALUE', srgb=False, force_render=force_render)


def _fix_base_color(st, force_render=False):
    sock, stack = _channel_socket(st.copy, 'base_color')
    if sock is None:
        raise FixError("Couldn't find the Base Color input.")
    if sock.type == 'SHADER':
        raise FixError("This unlit setup can't be fixed automatically. Use a Background or Emission shader.")
    return _resolve_socket(st, sock, stack, 'base_color', 'RGBA', srgb=True, force_render=force_render)


def _fix_alpha(st, force_render=False):
    sock, stack = _channel_socket(st.copy, 'alpha')
    if sock is None:
        raise FixError("Couldn't find the Alpha input.")
    clip = st.analyze().prediction.get("alphaMode") == "MASK"
    return _resolve_socket(st, sock, stack, 'alpha', 'VALUE', srgb=False, alpha=True, clip=clip,
                           force_render=force_render)


def _fix_occlusion(st, force_render=False):
    sock, stack = _channel_socket(st.copy, 'occlusion')
    if sock is None:
        raise FixError("Couldn't find the glTF Material Output's Occlusion input.")
    return _resolve_socket(st, sock, stack, 'occlusion', 'VALUE', srgb=False, force_render=force_render)


def _fix_normal(st, force_render=False):
    info, bv = _principled(st)
    if bv is None:
        raise FixError("There's no Principled BSDF to fix.")
    if bv.stack:
        raise FixError("The Principled BSDF is inside a node group. Ungroup it first.")
    sock = bv.node.inputs['Normal']
    r = g.resolve(sock, ())
    if not force_render and r is not None and r[0].type == 'NORMAL_MAP' and not r[0].mute and \
            r[0].space == 'TANGENT' and not r[2] and g.first_link(r[0].inputs['Strength']) is None:
        csock = r[0].inputs['Color']
        ev = Evaluator(st.max_res)
        try:
            field = ev.evaluate(csock, (), 'RGBA')
            if not field.is_const:
                img = _image_from_field(st, field, 'normal', srgb=False)
                _link_image(st, img, csock, ev.uv)
                return "re-saved the normal map as Non-Color data."
        except Unsupported:
            pass
    ok, why = bake.can_bake(st.source)
    if not ok:
        raise FixError(f"The normal setup needs render baking, which isn't possible: {why}")
    img = bake.bake(st.context, st.copy, st.source, st.image_name('normal'), st.size, st.samples, normal=True)
    st.track(img)
    nm = st.tree.nodes.new('ShaderNodeNormalMap')
    nm.space = 'TANGENT'
    _place(nm, bv.node, -260, -420)
    t = st.tree.nodes.new('ShaderNodeTexImage')
    t.image = img
    t.label = img.name
    _place(t, nm, -320)
    st.tree.links.new(t.outputs['Color'], nm.inputs['Color'])
    _unlink(st.tree, sock)
    st.tree.links.new(nm.outputs['Normal'], sock)
    return f"render-baked a normal map ({st.size}×{st.size})."


def _fix_emission(st, force_render=False):
    info, bv = _principled(st)
    if info["emissions"]:
        node = info["emissions"][0].node
        color, strength = node.inputs['Color'], node.inputs['Strength']
    elif bv is not None:
        node = bv.node
        color, strength = node.inputs['Emission Color'], node.inputs['Emission Strength']
    else:
        raise FixError("Couldn't find the emission inputs.")
    if (info["emissions"] and info["emissions"][0].stack) or (not info["emissions"] and bv.stack):
        raise FixError("The emission shader is inside a node group. Ungroup it first.")
    try:
        s = Evaluator(st.max_res).evaluate(strength, (), 'VALUE')
    except Unsupported:
        raise FixError("The emission strength is driven by something that can't be baked. Type a plain value "
                       "into Strength.")
    cev = Evaluator(st.max_res)
    c, reason = None, ""
    if not force_render:
        try:
            c = cev.evaluate(color, (), 'RGBA')
        except Unsupported as exc:
            reason = exc.reason
    if s.is_const:
        if g.first_link(strength) is not None:
            _set_const(st.tree, strength, s)
        if c is None:
            return _render(st, color, 'emission', data=False, reason=reason)
        if c.is_const:
            _set_const(st.tree, color, c)
            return "simplified to a plain color."
        img = _image_from_field(st, c, 'emission', srgb=True)
        _link_image(st, img, color, cev.uv)
        return f"baked from the image pixels ({img.size[0]}×{img.size[1]})."
    if c is None:
        raise FixError("Both the emission color and strength vary, and the color needs render baking. Type a plain "
                       "value into Strength.")
    ca, sa = c.a, s.a
    if not c.is_const and ca.shape[:2] != sa.shape[:2]:
        sa = _resample(sa, ca.shape[:2])
    prod = ca[..., :3] * sa
    peak = float(prod.max()) or 1.0
    field = Field(prod / peak, 'RGBA')
    img = _image_from_field(st, field, 'emission', srgb=True)
    _link_image(st, img, color, cev.uv if not c.is_const else None)
    _unlink(st.tree, strength)
    strength.default_value = peak
    return f"baked color × strength into one image (strength {peak:.2f})."


# --------------------------------------------------------------------------------------------- shader merging

def _flatten_possible(material):
    info = analyzer.exported_shader(material)
    out = info["out"]
    if out is None:
        return False, "There's no Material Output."
    r = g.resolve(out.inputs['Surface'], ())
    if r is None:
        return False, "Nothing is connected to the Material Output."
    try:
        _check_mergeable(r[0], r[2])
        return True, ""
    except FixError as exc:
        return False, str(exc)


_MERGED_INPUTS = ('Base Color', 'Color', 'Metallic', 'Roughness', 'Alpha', 'Emission Color', 'Emission Strength',
                  'Strength', 'Normal')


def _merge_needs_render(material):
    """True if merging the shaders leaves inputs that only render baking can turn into images (cheap check)."""
    info = analyzer.exported_shader(material)
    r = g.resolve(info["out"].inputs['Surface'], ()) if info["out"] is not None else None
    if r is None:
        return False
    ev = Evaluator()
    todo, seen = [r[0]], set()
    while todo:
        node = todo.pop()
        if node.name in seen:
            continue
        seen.add(node.name)
        socks = []
        if node.type in ('MIX_SHADER', 'ADD_SHADER'):
            if node.type == 'MIX_SHADER':
                socks.append(node.inputs[0])
            for i in ((1, 2) if node.type == 'MIX_SHADER' else (0, 1)):
                kid = g.resolve(node.inputs[i], ())
                if kid is not None:
                    todo.append(kid[0])
        else:
            socks += [s for s in node.inputs if s.name in _MERGED_INPUTS]
        for s in socks:
            if g.first_link(s) is None:
                continue
            if s.name == 'Normal':
                nm = g.resolve(s, ())
                if nm is None or nm[0].type != 'NORMAL_MAP' or nm[0].space != 'TANGENT':
                    return True
                s = nm[0].inputs['Color']
            try:
                ev.check(s, ())
            except Unsupported:
                return True
    return False


def _check_mergeable(node, stack):
    if stack:
        raise FixError("The shaders are inside a node group. Ungroup it first (select it, Ctrl+Alt+G).")
    t = node.type
    if t in ('BSDF_PRINCIPLED', 'BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_ANISOTROPIC', 'EMISSION'):
        return
    if t in ('MIX_SHADER', 'ADD_SHADER'):
        idx = (1, 2) if t == 'MIX_SHADER' else (0, 1)
        kids = []
        for i in idx:
            r = g.resolve(node.inputs[i], stack)
            if r is not None:
                kids.append(r)
        if t == 'MIX_SHADER' and any(k[0].type == 'BSDF_TRANSPARENT' for k in kids):
            for k in kids:
                if k[0].type != 'BSDF_TRANSPARENT':
                    _check_mergeable(k[0], k[2])
            return
        if t == 'ADD_SHADER':
            kinds = sorted(k[0].type for k in kids)
            if 'EMISSION' not in kinds:
                raise FixError("Adding two surface shaders together can't be merged into one Principled BSDF.")
        for k in kids:
            _check_mergeable(k[0], k[2])
        return
    raise FixError(f"'{g.label(node)}' can't be converted into a Principled BSDF automatically.")


def _as_principled(st, node):
    """Turn a shader node (and what feeds it) into one Principled BSDF node in the copy."""
    tree = st.tree
    t = node.type
    if t == 'BSDF_PRINCIPLED':
        return node
    if t in ('BSDF_DIFFUSE', 'BSDF_GLOSSY', 'BSDF_ANISOTROPIC', 'EMISSION'):
        p = tree.nodes.new('ShaderNodeBsdfPrincipled')
        _place(p, node, 0, -80)
        if t == 'EMISSION':
            p.inputs['Base Color'].default_value = (0, 0, 0, 1)
            _feed(tree, node.inputs['Color'], p.inputs['Emission Color'])
            _feed(tree, node.inputs['Strength'], p.inputs['Emission Strength'])
            return p
        _feed(tree, node.inputs['Color'], p.inputs['Base Color'])
        if t == 'BSDF_DIFFUSE':
            p.inputs['Roughness'].default_value = 1.0
            p.inputs['Metallic'].default_value = 0.0
        else:
            p.inputs['Metallic'].default_value = 1.0
            _feed(tree, node.inputs['Roughness'], p.inputs['Roughness'])
        if node.inputs.get('Normal') is not None:
            _feed(tree, node.inputs['Normal'], p.inputs['Normal'])
        return p
    if t == 'ADD_SHADER':
        kids = [g.resolve(node.inputs[i], ()) for i in (0, 1)]
        kids = [k[0] for k in kids if k is not None]
        em = next((k for k in kids if k.type == 'EMISSION'), None)
        other = next((k for k in kids if k is not em), None)
        p = _as_principled(st, other) if other is not None else tree.nodes.new('ShaderNodeBsdfPrincipled')
        if em is not None:
            _feed(tree, em.inputs['Color'], p.inputs['Emission Color'])
            _feed(tree, em.inputs['Strength'], p.inputs['Emission Strength'])
        return p
    if t == 'MIX_SHADER':
        fac = node.inputs[0]
        ra, rb = g.resolve(node.inputs[1], ()), g.resolve(node.inputs[2], ())
        a = ra[0] if ra else None
        b = rb[0] if rb else None
        if a is not None and a.type == 'BSDF_TRANSPARENT' and b is not None:
            return _with_alpha(st, _as_principled(st, b), fac, invert=False)
        if b is not None and b.type == 'BSDF_TRANSPARENT' and a is not None:
            return _with_alpha(st, _as_principled(st, a), fac, invert=True)
        if a is None or b is None:
            return _as_principled(st, a or b)
        return _mix_principled(st, fac, _as_principled(st, a), _as_principled(st, b))
    raise FixError(f"'{g.label(node)}' can't be converted into a Principled BSDF automatically.")


def _with_alpha(st, p, fac, invert):
    """Mixing with Transparent BSDF = the Principled BSDF's Alpha times the mix weight."""
    tree = st.tree
    if invert:
        weight_node = tree.nodes.new('ShaderNodeMath')
        weight_node.operation = 'SUBTRACT'
        weight_node.inputs[0].default_value = 1.0
        _feed(tree, fac, weight_node.inputs[1])
        _place(weight_node, p, -260, -560)
        weight = weight_node.outputs[0]
    else:
        weight = None
    alpha = p.inputs['Alpha']
    if g.first_link(alpha) is None and abs(alpha.default_value - 1.0) < 1e-6:
        if weight is not None:
            tree.links.new(weight, alpha)
        else:
            _feed(tree, fac, alpha)
        return p
    mul = tree.nodes.new('ShaderNodeMath')
    mul.operation = 'MULTIPLY'
    _place(mul, p, -200, -620)
    _feed(tree, alpha, mul.inputs[0])
    if weight is not None:
        tree.links.new(weight, mul.inputs[1])
    else:
        _feed(tree, fac, mul.inputs[1])
    _unlink(tree, alpha)
    tree.links.new(mul.outputs[0], alpha)
    return p


# Inputs Godot's importer reads. Only these are worth mixing (and baking); the rest keep the first shader's setting,
# which is what the exporter used before merging, so Godot gets the same as before for them.
GODOT_INPUTS = {'Base Color', 'Metallic', 'Roughness', 'Alpha', 'Normal', 'Emission Color', 'Emission Strength'}


def _mix_principled(st, fac, pa, pb):
    tree = st.tree
    p = tree.nodes.new('ShaderNodeBsdfPrincipled')
    _place(p, pa, 300, 0)
    p.distribution = pa.distribution
    p.subsurface_method = pa.subsurface_method
    for inp in p.inputs:
        a = _sock(pa, inp.identifier)
        b = _sock(pb, inp.identifier)
        if a is None:
            continue
        if b is None or inp.name not in GODOT_INPUTS:
            _feed(tree, a, inp)
            continue
        la, lb = g.first_link(a), g.first_link(b)
        if la is None and lb is None:
            va, vb = getattr(a, "default_value", None), getattr(b, "default_value", None)
            same = va is not None and vb is not None and (
                abs(va - vb) < 1e-6 if isinstance(va, float) else
                all(abs(x - y) < 1e-6 for x, y in zip(va, vb)))
            if same:
                _set_default(inp, va)
                continue
        elif la is not None and lb is not None and la.from_socket == lb.from_socket:
            tree.links.new(la.from_socket, inp)
            continue
        if inp.type == 'VECTOR':
            src = la or lb
            if src is not None:
                tree.links.new(src.from_socket, inp)
            continue
        if inp.type not in ('VALUE', 'RGBA'):
            continue
        m = tree.nodes.new('ShaderNodeMix')
        m.data_type = 'RGBA' if inp.type == 'RGBA' else 'FLOAT'
        m.blend_type = 'MIX'
        m.clamp_factor = True
        _place(m, p, -260, -30 * list(p.inputs).index(inp))
        _feed(tree, fac, _sock(m, 'Factor_Float'))
        ida, idb, idr = ('A_Color', 'B_Color', 'Result_Color') if inp.type == 'RGBA' else \
            ('A_Float', 'B_Float', 'Result_Float')
        _feed(tree, a, _sock(m, ida))
        _feed(tree, b, _sock(m, idb))
        tree.links.new(_sock(m, idr, outputs=True), inp)
    return p


def _fix_shader(st, force_render=False):
    info = analyzer.exported_shader(st.copy)
    out = info["out"]
    r = g.resolve(out.inputs['Surface'], ()) if out is not None else None
    if r is None:
        raise FixError("Nothing is connected to the Material Output.")
    _check_mergeable(r[0], r[2])
    if r[0].type == 'BSDF_PRINCIPLED':
        return "already a single Principled BSDF."
    p = _as_principled(st, r[0])
    _unlink(st.tree, out.inputs['Surface'])
    st.tree.links.new(p.outputs[0], out.inputs['Surface'])
    return "merged into one Principled BSDF (each input now mixes the originals)."


FIXERS = {
    'shader': _fix_shader,
    'base_color': _fix_base_color,
    'alpha': _fix_alpha,
    'metallic': lambda st, force_render=False: _fix_scalar(st, 'metallic', force_render),
    'roughness': lambda st, force_render=False: _fix_scalar(st, 'roughness', force_render),
    'normal': _fix_normal,
    'emission': _fix_emission,
    'occlusion': _fix_occlusion,
}


# --------------------------------------------------------------------------------------------- consistency

def _match_texture_settings(st):
    info, bv = _principled(st)
    base = None
    if bv is not None:
        sock = bv.node.inputs['Base Color']
        base = next((v.node for v in g.dfs(sock, bv.stack) if v.node.type == 'TEX_IMAGE'), None)
    interp = base.interpolation if base is not None else 'Linear'
    ext = base.extension if base is not None else 'REPEAT'
    ext = {'MIRROR': 'REPEAT', 'CLIP': 'EXTEND'}.get(ext, ext)
    changed = False
    for n in st.tree.nodes:
        if n.type == 'TEX_IMAGE' and (n.interpolation != interp or n.extension != ext):
            n.interpolation = interp
            n.extension = ext
            changed = True
    return changed


def _consistency(st, log):
    rep = st.analyze()
    if any('sampler' in ch.problem_cats for ch in rep.channels if ch.key in GODOT_TEXTURE_CHANNELS):
        if _match_texture_settings(st):
            log.append("Texture settings: every texture now uses the same filtering and repeat (Godot uses one "
                       "setting per material).")
        rep = st.analyze()
    bad = [ch for ch in rep.channels if ch.key in GODOT_TEXTURE_CHANNELS and 'mapping' in ch.problem_cats]
    if not bad:
        return
    ok, why = bake.can_bake(st.source)
    if not ok:
        log.append(f"Mapping: couldn't line the textures up for Godot ({why}). Try 'Move Mapping into UVs'.")
        return
    def moved(tf):
        return tf is not None and (abs(tf["offset"][0]) > 1e-6 or abs(tf["offset"][1]) > 1e-6 or
                                   abs(tf["rotation"]) > 1e-6 or abs(tf["scale"][0] - 1) > 1e-6 or
                                   abs(tf["scale"][1] - 1) > 1e-6)

    redo = {key for key, _img, tf, uv in rep.textures if key in GODOT_TEXTURE_CHANNELS and (moved(tf) or uv)}
    redo |= {ch.key for ch in bad}
    for key in ORDER:
        if key in redo and key != 'shader':
            FIXERS[key](st, force_render=True)
    log.append("Mapping: re-baked the textures onto the UV map, because Godot can only use one Mapping per "
               "material.")


def _prune(st):
    tree = st.tree
    keep = set()
    info = analyzer.exported_shader(st.copy)
    out = info["out"]
    roots = []
    if out is not None:
        keep.add(out.name)
        roots += [s for s in out.inputs if g.first_link(s) is not None]
    for node in tree.nodes:
        if node.type == 'GROUP' and node.node_tree is not None and \
                node.node_tree.name.lower().startswith(analyzer.GLTF_GROUP_PREFIXES):
            keep.add(node.name)
            roots += [s for s in node.inputs if g.first_link(s) is not None]
    for sock in roots:
        for v in g.dfs(sock):
            if v.node.id_data == tree:
                keep.add(v.node.name)
            for n, _s in v.via:
                if n.id_data == tree:
                    keep.add(n.name)
            for n in v.stack:
                if n.id_data == tree:
                    keep.add(n.name)
    parents = {tree.nodes[n].parent.name for n in keep if tree.nodes[n].parent is not None}
    for node in list(tree.nodes):
        if node.name not in keep and node.name not in parents:
            tree.nodes.remove(node)


# --------------------------------------------------------------------------------------------- entry points

def fix(context, material, keys=None):
    """Rebuild the Godot copy and fix `keys` (None = everything fixable). Returns (log, errors)."""
    if is_copy(material):
        raise FixError("This is a Godot copy. Open and fix the original material instead.")
    if material.node_tree is None:
        raise FixError("This material has no shader nodes.")
    if context.mode != 'OBJECT':
        raise FixError("Switch to Object Mode first.")
    old = copy_of(material)
    previous = {k for k in old.gltf_godot_fixed.split(",") if k} if old is not None else set()
    wanted = set(ORDER) if keys is None else set(keys) | previous

    log, errors, attempted, worse = _build(context, material, wanted)
    if worse and 'shader' in attempted:
        # Merging the shaders handed other inputs fixes that then failed: build it again without merging.
        errors.append(f"Shader: not merged, because the merged {_labels(worse)} couldn't be fixed, so Godot would "
                      "get less than it does now.")
        log, more, attempted, worse = _build(context, material, wanted - {'shader'})
        errors += more
    if worse:
        remove_copy(material)
        errors.append(f"No Godot copy made: its {_labels(worse)} would export worse than the original.")
        log = []
    return log, list(dict.fromkeys(errors))


def _labels(channels):
    return ", ".join(c.label for c in channels)


def _regressions(st, final):
    """Channels the copy would give Godot in worse shape than the original does. A copy must never do that."""
    before = {c.key: c.status for c in analyzer.analyze(st.source, st.obj).channels}
    return [c for c in final.channels if c.key in ORDER and c.status in PROBLEMS and
            int(c.status) > int(before.get(c.key, Status.UNUSED))]


def _build(context, material, wanted):
    """Make a fresh copy and fix the `wanted` channels in it. Returns (log, errors, attempted, regressions)."""
    copy = _new_copy(material)
    st = _State(context, material, copy)
    log, errors, attempted = [], [], set()
    for key in ORDER:
        if key not in wanted:
            continue
        rep = st.analyze()
        ch = next((c for c in rep.channels if c.key == key), None)
        if ch is None or ch.status not in PROBLEMS:
            continue
        cats = ch.problem_cats
        if not (cats & FIXABLE_CATS):
            continue
        attempted.add(key)
        if cats <= {'mapping', 'sampler'}:
            continue  # handled by the consistency pass below
        try:
            log.append(f"{ch.label}: {FIXERS[key](st)}")
        except (FixError, bake.BakeError) as exc:
            errors.append(f"{ch.label}: {exc}")
    try:
        _consistency(st, log)
    except (FixError, bake.BakeError) as exc:
        errors.append(f"Mapping: {exc}")
    _prune(st)

    copy.gltf_godot_images = "\n".join(st.images)  # so remove_copy also deletes them
    final = st.analyze()
    worse = _regressions(st, final)
    if worse:
        return log, errors, attempted, worse
    done = {c.key for c in final.channels if c.key in attempted and c.status not in PROBLEMS}
    if not done:
        remove_copy(material)
        if not errors:
            errors.append("Nothing here can be fixed from Blender.")
        return log, errors, attempted, []
    copy.gltf_godot_fixed = ",".join(sorted(done))
    copy.gltf_godot_hash = source_hash(material)
    return log, errors, attempted, []


# --------------------------------------------------------------------------------------------- Mapping -> UVs

def _mapping_key(node):
    """(vector_type, loc xy, rot z, scale xy, uv) for the Mapping feeding an image node, or 'identity', or None."""
    sock = node.inputs.get('Vector')
    r = g.resolve(sock, ()) if sock is not None else None
    if r is None:
        return 'identity', None
    m = r[0]
    if m.type != 'MAPPING' or m.mute:
        return ('identity' if m.type in ('UVMAP', 'TEX_COORD') else None), None
    if m.vector_type not in ('POINT', 'TEXTURE', 'VECTOR'):
        return None, None
    if any(g.first_link(m.inputs[n]) is not None for n in ('Location', 'Rotation', 'Scale')):
        return None, None
    rot = m.inputs['Rotation'].default_value
    if abs(rot[0]) > 1e-6 or abs(rot[1]) > 1e-6:
        return None, None
    loc = m.inputs['Location'].default_value
    scale = m.inputs['Scale'].default_value
    src = g.resolve(m.inputs['Vector'], ())
    uv = src[0].uv_map if src is not None and src[0].type == 'UVMAP' else None
    key = (m.vector_type, round(loc[0], 6), round(loc[1], 6), round(rot[2], 6), round(scale[0], 6),
           round(scale[1], 6), uv)
    return key, m


def mapping_movable(material):
    """The single Mapping shared by every texture of the material, if it can be moved into the UVs."""
    if material is None or material.node_tree is None or is_copy(material):
        return None
    keys = set()
    for node in material.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and not node.mute and any(o.is_linked for o in node.outputs):
            key, _m = _mapping_key(node)
            if key is None:
                return None
            keys.add(key)
    keys.discard('identity')
    if len(keys) != 1 or not bake.material_objects(material):
        return None
    if any(not o.data.uv_layers for o in bake.material_objects(material)):
        return None
    return next(iter(keys))


def move_mapping_to_uvs(material):
    key = mapping_movable(material)
    if key is None:
        raise FixError("The textures don't share one simple Mapping, so it can't be moved into the UVs.")
    vtype, lx, ly, rz, sx, sy, uv_name = key
    cos, sin = np.cos(rz), np.sin(rz)
    meshes = {}
    for obj in bake.material_objects(material):
        for i, slot in enumerate(obj.material_slots):
            if slot.material == material:
                meshes.setdefault(obj.data, set()).add(i)
    for mesh, slots in meshes.items():
        layer = mesh.uv_layers.get(uv_name) if uv_name else next(
            (u for u in mesh.uv_layers if u.active_render), mesh.uv_layers[0])
        n = len(mesh.loops)
        uv = np.empty(n * 2, np.float32)
        layer.uv.foreach_get("vector", uv)
        uv = uv.reshape(-1, 2)
        mat_idx = np.empty(len(mesh.polygons), np.int32)
        mesh.polygons.foreach_get("material_index", mat_idx)
        totals = np.empty(len(mesh.polygons), np.int32)
        mesh.polygons.foreach_get("loop_total", totals)
        mask = np.repeat(np.isin(mat_idx, list(slots)), totals)
        p = uv[mask].astype(np.float64)
        if vtype == 'TEXTURE':
            p = p - (lx, ly)
            p = np.stack([p[:, 0] * cos + p[:, 1] * sin, -p[:, 0] * sin + p[:, 1] * cos], axis=-1)
            p = p / (sx if sx else 1, sy if sy else 1)
        else:
            p = p * (sx, sy)
            p = np.stack([p[:, 0] * cos - p[:, 1] * sin, p[:, 0] * sin + p[:, 1] * cos], axis=-1)
            if vtype == 'POINT':
                p = p + (lx, ly)
        uv[mask] = p.astype(np.float32)
        layer.uv.foreach_set("vector", uv.ravel())
        mesh.update()
    tree = material.node_tree
    removed = set()
    for node in list(tree.nodes):
        if node.type != 'TEX_IMAGE':
            continue
        _k, m = _mapping_key(node)
        if m is None:
            continue
        src = g.first_link(m.inputs['Vector'])
        for link in list(m.outputs['Vector'].links):
            target = link.to_socket
            tree.links.remove(link)
            if src is not None:
                tree.links.new(src.from_socket, target)
        removed.add(m.name)
    for name in removed:
        if name in tree.nodes:
            tree.nodes.remove(tree.nodes[name])
    return len(meshes)


# --------------------------------------------------------------------------------------------- registration

def register():
    bpy.types.Material.gltf_godot_copy = PointerProperty(
        type=bpy.types.Material, name="Godot Copy",
        description="Generated version of this material that exports cleanly to Godot")
    bpy.types.Material.gltf_godot_source = PointerProperty(
        type=bpy.types.Material, name="Godot Copy Of", description="The material this Godot copy was made from")
    bpy.types.Material.gltf_godot_hash = StringProperty(options={'HIDDEN'})
    bpy.types.Material.gltf_godot_fixed = StringProperty(options={'HIDDEN'})
    bpy.types.Material.gltf_godot_images = StringProperty(options={'HIDDEN'})


def unregister():
    for name in ("gltf_godot_copy", "gltf_godot_source", "gltf_godot_hash", "gltf_godot_fixed",
                 "gltf_godot_images"):
        if hasattr(bpy.types.Material, name):
            delattr(bpy.types.Material, name)
