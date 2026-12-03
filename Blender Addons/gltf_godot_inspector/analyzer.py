"""Predicts what Blender's glTF exporter (io_scene_gltf2 5.0.x) and Godot 4.6's importer do with a material.

The rules here mirror the exporter's own node-tree search (blender/exp/material/search_node_tree.py) and Godot's
GLTFDocument::_parse_materials. The "Verify" button in verify.py checks these predictions against a real export.
"""

import os
from dataclasses import dataclass, field

import bpy

from . import graph as g
from . import rules as R
from .status import Status, LABEL, PROBLEMS, worst

GLTF_GROUP_PREFIXES = ("gltf material output", "gltf settings")

PROCEDURAL = {
    'TEX_NOISE', 'TEX_VORONOI', 'TEX_WAVE', 'TEX_MAGIC', 'TEX_GRADIENT', 'TEX_CHECKER', 'TEX_BRICK',
    'TEX_WHITE_NOISE', 'TEX_GABOR', 'TEX_MUSGRAVE', 'TEX_SKY', 'TEX_ENVIRONMENT', 'TEX_POINTDENSITY', 'TEX_IES',
}
RENDER_TIME_INPUTS = {
    'FRESNEL', 'LAYER_WEIGHT', 'NEW_GEOMETRY', 'LIGHT_PATH', 'OBJECT_INFO', 'CAMERA', 'AMBIENT_OCCLUSION', 'BEVEL',
    'WIREFRAME', 'PARTICLE_INFO', 'HAIR_INFO', 'POINT_INFO', 'VOLUME_INFO', 'LIGHT_FALLOFF', 'TANGENT',
    'UVALONGSTROKE', 'SHADERTORGB',
}
COLOR_KINDS = ('color',)
DATA_KINDS = ('scalar', 'normal')
GODOT_TEXTURE_CHANNELS = {'base_color', 'metallic', 'roughness', 'normal', 'emission', 'occlusion'}

BAKE_FIX = "Bake the final look into an image texture and connect that instead, or recreate the effect in Godot."


# --------------------------------------------------------------------------------------------- data model

@dataclass
class Finding:
    status: Status
    text: str
    fix: str = ""
    # What kind of problem: node (bake fixes it), colorspace, mapping, sampler, image (fix the file),
    # godot (Godot's importer ignores it), gltf (no glTF equivalent), structure, info.
    cat: str = "node"


@dataclass
class Channel:
    key: str
    label: str
    status: Status = Status.OK
    summary: str = ""
    findings: list = field(default_factory=list)
    used: list = field(default_factory=list)      # [(node_key, [container keys])]
    ignored: list = field(default_factory=list)   # [(node_key, [container keys], reason)]
    fixed: bool = False      # resolved in the material's up-to-date Godot copy
    fix: str = ""            # how "Fix" would resolve it: 'pixel', 'render', 'flatten', 'settings' ('' = can't)
    nofix: str = ""          # why it can't be fixed from Blender
    uv_fix: bool = False     # "Move Mapping into UVs" is available

    def add(self, status, text, fix="", cat=None):
        if any(f.text == text for f in self.findings):
            return
        if cat is None:
            cat = {Status.LOST_GODOT: 'godot', Status.INFO: 'info'}.get(status, 'node')
        self.findings.append(Finding(status, text, fix, cat))
        self.status = worst(self.status, status)

    @property
    def problem_cats(self):
        return {f.cat for f in self.findings if f.status in PROBLEMS}

    @property
    def focus(self):
        keys = []
        for item in self.ignored + self.used:
            if item[0] not in keys:
                keys.append(item[0])
        return keys


@dataclass
class NodeMark:
    status: Status
    reasons: list = field(default_factory=list)
    channels: list = field(default_factory=list)   # [(channel label, Status)]


@dataclass
class Report:
    material: str
    godot: str = "Godot"
    shading: str = "PBR"            # PBR / UNLIT / NONE
    channels: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    marks: dict = field(default_factory=dict)
    prediction: dict = field(default_factory=dict)
    error: str = ""
    is_copy: bool = False          # this material is a generated Godot copy
    source: str = ""               # for a copy: the original material's name
    copy: str = ""                 # for an original: its Godot copy's name ('' if none)
    copy_fresh: bool = False       # the copy matches the original's current nodes and mesh
    copy_open: int = 0             # problems still left in the (fresh) copy
    textures: list = field(default_factory=list)  # [(channel key, image name, transform or None, uv or None)]

    def mark(self, key, status, reason="", channel=None):
        m = self.marks.get(key)
        if m is None:
            m = self.marks[key] = NodeMark(status)
        else:
            m.status = worst(m.status, status)
        if reason and reason not in m.reasons:
            m.reasons.append(reason)
        if channel is not None and (channel, status) not in m.channels:
            m.channels.append((channel, status))

    def counts(self):
        out = {s: 0 for s in (Status.OK, Status.CHANGED, Status.LOST_GODOT, Status.LOST_EXPORT)}
        for ch in self.channels:
            if ch.status in out:
                out[ch.status] += 1
        return out

    @property
    def worst(self):
        return worst(*(ch.status for ch in self.channels)) if self.channels else Status.UNUSED

    @property
    def problem_count(self):
        return sum(1 for ch in self.channels if ch.status in PROBLEMS)

    @property
    def signature(self):
        return repr(sorted(self.prediction.items()))


@dataclass
class TexUse:
    channel: Channel
    image: str
    transform: object      # dict(offset, rotation, scale) or None
    filter: str            # 'NEAREST' / 'LINEAR'
    extension: str         # Blender Image Texture extension mode
    uv: object             # fixed UV map name, or None for "the active one"


@dataclass(eq=False)
class Trace:
    linked: bool = False
    const: object = None
    image_visit: object = None
    image_name: str = ""
    factor: object = None
    attrib: object = None
    clip: object = None
    channel_out: str = ""
    empty_image: bool = False

    @property
    def image(self):
        return self.image_visit.node if self.image_visit is not None else None

    @property
    def exportable(self):
        return any(x is not None for x in (self.image_visit, self.factor, self.attrib, self.const))


# --------------------------------------------------------------------------------------------- small helpers

def _close(a, b, eps=1e-4):
    if a is None or b is None:
        return False
    if isinstance(a, (tuple, list)):
        return len(a) == len(b) and all(abs(x - y) <= eps for x, y in zip(a, b))
    return abs(a - b) <= eps


def _lin2srgb(c):
    c = max(0.0, min(1.0, c))
    return 12.92 * c if c <= 0.0031308 else 1.055 * (c ** (1 / 2.4)) - 0.055


def fmt_color(c):
    if c is None:
        return "?"
    r, gg, b = (round(_lin2srgb(x) * 255) for x in tuple(c)[:3])
    return f"#{r:02X}{gg:02X}{b:02X}"


def fmt_value(v):
    return "?" if v is None else f"{v:.2f}"


def _by_id(node, ident):
    for s in node.inputs:
        if s.identifier == ident:
            return s
    return None


def _names(labels):
    labels = list(dict.fromkeys(labels))
    quoted = [f"'{x}'" for x in labels]
    if len(quoted) <= 1:
        return "".join(quoted)
    return ", ".join(quoted[:-1]) + " and " + quoted[-1]


def _attrib_of(visit):
    if visit is None:
        return None
    n = visit.node
    if n.type == 'VERTEX_COLOR':
        return n.layer_name
    if n.type == 'ATTRIBUTE' and n.attribute_type == 'GEOMETRY':
        return n.attribute_name
    return None


def _const_of(visit, sock):
    """(value, feeding_visit) for a constant on one of `visit.node`'s inputs, else (None, None)."""
    if sock is None:
        return None, None
    child = g.child_through(visit, sock)
    if child is None:
        return g.socket_default(sock), None
    if child.node.type == 'RGB' and sock.type == 'RGBA':
        return tuple(child.out.default_value)[:3], child
    if child.node.type == 'VALUE' and sock.type == 'VALUE':
        return float(child.out.default_value), child
    return None, None


def _mul_parts(visit, kind):
    """(input_a, input_b, factor_visit) when `visit` is a multiply the exporter understands, else None."""
    n = visit.node
    if n.mute:
        return None
    if kind == 'color' and n.type == 'MIX' and n.data_type == 'RGBA' and n.blend_type == 'MULTIPLY':
        fac_sock = _by_id(n, 'Factor_Float') or n.inputs.get('Factor')
        fac, fac_visit = _const_of(visit, fac_sock)
        if fac is None or not _close(fac, 1.0):
            return None
        return _by_id(n, 'A_Color'), _by_id(n, 'B_Color'), fac_visit
    if kind in ('scalar', 'alpha') and n.type == 'MATH' and n.operation == 'MULTIPLY':
        return n.inputs[0], n.inputs[1], None
    return None


# --------------------------------------------------------------------------------------------- analysis context

class _Ctx:
    def __init__(self, material, obj, rules):
        self.mat = material
        self.obj = obj
        self.rules = rules
        self.rep = Report(material=material.name_full, godot=R.label(rules))
        self.textures = []
        self.uses_vertex_color = False
        self.pred = {
            "unlit": False,
            "alphaMode": "OPAQUE",
            "doubleSided": not material.use_backface_culling,
            "tex.baseColor": False,
            "tex.metallicRoughness": False,
            "tex.normal": False,
            "tex.occlusion": False,
            "tex.emissive": False,
            "metallic": None,
            "roughness": None,
            "emissive": False,
            "ext": (),
        }
        self.ext = set()

    def key(self, node):
        return g.node_key(node, self.mat)

    def containers(self, visit):
        keys = [self.key(n) for n in visit.stack]
        keys += [self.key(n) for n, _s in visit.via if n.type == 'GROUP']
        return list(dict.fromkeys(keys))

    def use(self, ch, visit):
        ch.used.append((self.key(visit.node), self.containers(visit)))

    def use_node(self, ch, node, stack=()):
        ch.used.append((self.key(node), [self.key(n) for n in stack]))

    def ignore(self, ch, visit, reason):
        ch.ignored.append((self.key(visit.node), self.containers(visit), reason))


# --------------------------------------------------------------------------------------------- tracing one input

def _skip_reason(visit, ch):
    n = visit.node
    lbl = g.label(n)
    if n.type == 'TEX_IMAGE':
        return (f"Only one image per input is exported. '{lbl}' isn't the one the exporter picked for "
                f"{ch.label}, so it's skipped.")
    if n.type in PROCEDURAL:
        return f"Procedural textures like '{lbl}' can't be exported. Bake them to an image texture."
    if n.type in RENDER_TIME_INPUTS:
        return f"'{lbl}' is worked out at render time, which glTF can't store, so it's skipped."
    if n.type == 'VALTORGB':
        return "Color Ramps can't be exported (glTF only stores images and plain values), so it's skipped."
    if n.type == 'TEX_COORD':
        return f"'{lbl}' coordinates other than UV can't be exported, so it's skipped."
    return f"The glTF exporter can't export '{lbl}' here, so it's skipped."


def _check_between(kind, visit, upstream, ch, image_name):
    """Is `visit` (on the path from the input to the image) something the exporter handles?

    Returns (ok, extra_used_visits, problem_text, fix).
    """
    n = visit.node
    if n.mute:
        return True, [], "", ""
    lbl = g.label(n)
    entered = upstream.in_socket

    if kind == 'color':
        parts = _mul_parts(visit, 'color')
        if parts:
            a, b, fac_visit = parts
            other = b if entered.identifier == a.identifier else a
            extra = [fac_visit] if fac_visit else []
            c, cv = _const_of(visit, other)
            if c is not None:
                return True, extra + ([cv] if cv else []), "", ""
            oc = g.child_through(visit, other)
            if _attrib_of(oc) is not None:
                return True, extra + [oc], "", ""
            return (False, [], f"'{lbl}' multiplies the image by something that isn't a plain color, so only the "
                    f"image '{image_name}' is exported.", "Bake the combined result into one image.")

    if kind in ('scalar', 'alpha'):
        if n.type in ('SEPARATE_COLOR', 'SEPRGB') and getattr(n, 'mode', 'RGB') == 'RGB':
            return True, [], "", ""
        if n.type == 'MATH' and n.operation == 'MULTIPLY':
            other = n.inputs[1] if entered.identifier == n.inputs[0].identifier else n.inputs[0]
            c, cv = _const_of(visit, other)
            if c is not None:
                return True, [cv] if cv else [], "", ""

    if kind == 'alpha' and n.type == 'MATH':
        if n.operation == 'ROUND':
            return True, [], "", ""
        if n.operation == 'SUBTRACT' and entered.identifier == n.inputs[1].identifier:
            c, cv = _const_of(visit, n.inputs[0])
            if _close(c, 1.0):
                return True, [cv] if cv else [], "", ""
        if n.operation in ('LESS_THAN', 'GREATER_THAN'):
            other = n.inputs[1] if entered.identifier == n.inputs[0].identifier else n.inputs[0]
            c, cv = _const_of(visit, other)
            if c is not None:
                return True, [cv] if cv else [], "", ""

    if kind == 'normal':
        if n.type == 'NORMAL_MAP':
            if n.space != 'TANGENT':
                space = n.bl_rna.properties['space'].enum_items[n.space].name
                return (False, [], f"The Normal Map node is set to '{space}'. glTF only supports Tangent Space normal "
                        "maps, so the image will look wrong in Godot.",
                        "Set the Normal Map node to Tangent Space and use a tangent-space normal map.")
            return True, [], "", ""
        if n.type == 'BUMP':
            return (False, [], "The Bump node turns a grayscale height image into bumps, but the exporter exports "
                    "that height image as if it were a normal map, so it will look wrong in Godot.",
                    "Bake a normal map (Cycles > Bake > Normal) and connect it through a Normal Map node instead.")

    return (False, [], f"'{lbl}' sits between the image and {ch.label}. The exporter skips it, so Godot gets the "
            f"raw image '{image_name}'.", BAKE_FIX)


def _peel_alpha_clip(cur, used):
    """Detect the exporter's alpha-clip patterns right below the Alpha socket. Returns (next_visit, cutoff)."""
    n = cur.node
    if n.type != 'MATH' or n.mute:
        return cur, None
    if n.operation == 'ROUND':
        used.add(cur)
        return g.child_through(cur, n.inputs[0]), 0.5
    if n.operation == 'SUBTRACT':
        one, one_v = _const_of(cur, n.inputs[0])
        inner = g.child_through(cur, n.inputs[1])
        if _close(one, 1.0) and inner is not None and inner.node.type == 'MATH':
            m = inner.node
            c0, v0 = _const_of(inner, m.inputs[0])
            c1, v1 = _const_of(inner, m.inputs[1])
            if m.operation == 'LESS_THAN' and c0 is None and c1 is not None:
                used.update(x for x in (cur, one_v, inner, v1) if x)
                return g.child_through(inner, m.inputs[0]), c1
            if m.operation == 'GREATER_THAN' and c0 is not None and c1 is None:
                used.update(x for x in (cur, one_v, inner, v0) if x)
                return g.child_through(inner, m.inputs[1]), c0
    if n.operation in ('GREATER_THAN', 'LESS_THAN'):
        c0, v0 = _const_of(cur, n.inputs[0])
        c1, v1 = _const_of(cur, n.inputs[1])
        if n.operation == 'GREATER_THAN' and c1 is not None:
            used.update(x for x in (cur, v1) if x)
            return g.child_through(cur, n.inputs[0]), c1
        if n.operation == 'LESS_THAN' and c0 is not None:
            used.update(x for x in (cur, v0) if x)
            return g.child_through(cur, n.inputs[1]), c0
    return cur, None


def _mapping_transform(ch, node):
    if node.vector_type == 'NORMAL':
        ch.add(Status.CHANGED, "The Mapping node is set to 'Normal', which the exporter can't convert, so Godot gets "
               "the texture without this Mapping.", "Set the Mapping node's type to Point.", cat='mapping')
        return None
    rot = node.inputs['Rotation'].default_value
    if abs(rot[0]) > 1e-6 or abs(rot[1]) > 1e-6:
        ch.add(Status.CHANGED, "The Mapping node rotates around X or Y. Only rotation around Z can be exported, so the "
               "exporter drops this whole Mapping.", "Only use the Z rotation on Mapping nodes for textures.",
               cat='mapping')
        return None
    for name in ('Location', 'Rotation', 'Scale'):
        if g.first_link(node.inputs[name]) is not None:
            ch.add(Status.CHANGED, f"The Mapping node's {name} is driven by other nodes. Only typed-in values export, "
                   "so Godot gets the typed-in value.", "Type the value into the Mapping node instead.", cat='mapping')
    loc = node.inputs['Location'].default_value
    scale = node.inputs['Scale'].default_value
    offset = (0.0, 0.0) if node.vector_type == 'VECTOR' else (loc[0], loc[1])
    return {"offset": (offset[0], offset[1]), "rotation": rot[2], "scale": (scale[0], scale[1]),
            "type": node.vector_type}


def _trace_vector(ctx, ch, img_visit):
    used = set()
    node = img_visit.node
    v = g.child_through(img_visit, node.inputs.get('Vector'))
    transform = None
    uv = None
    if v is not None and v.node.type == 'MAPPING':
        used.add(v)
        if not v.node.mute:
            transform = _mapping_transform(ch, v.node)
        v = g.child_through(v, v.node.inputs.get('Vector'))
    if v is not None:
        n = v.node
        if n.type == 'UVMAP':
            used.add(v)
            uv = n.uv_map or None
        elif n.type == 'ATTRIBUTE' and n.attribute_type == 'GEOMETRY':
            used.add(v)
            uv = n.attribute_name or None
        elif n.type == 'TEX_COORD' and v.out.name == 'UV':
            used.add(v)
        else:
            what = f"'{v.out.name}' coordinates" if n.type == 'TEX_COORD' else f"'{g.label(n)}'"
            ch.add(Status.CHANGED, f"The image '{node.image.name}' is placed using {what}. Only UV maps can be "
                   "exported, so in Godot the image follows the mesh's UV map instead.",
                   "Unwrap the mesh and use UV coordinates, or bake the texture.")
    ctx.textures.append(TexUse(
        channel=ch, image=node.image.name, transform=transform,
        filter='NEAREST' if node.interpolation == 'Closest' else 'LINEAR',
        extension=node.extension, uv=uv))
    return used


def _check_image(ch, kind, img_visit):
    node = img_visit.node
    im = node.image
    name = im.name
    if im.source == 'FILE' and im.packed_file is None:
        path = bpy.path.abspath(im.filepath, library=im.library)
        if not path or not os.path.exists(path):
            ch.add(Status.LOST_EXPORT, f"The file for image '{name}' can't be found on disk, so it can't be exported.",
                   "Re-link the image (Image Editor > Image > Replace) or pack it into the .blend.", cat='image')
    if im.source in ('FILE', 'TILED'):
        fmt = im.file_format
        if fmt in ('OPEN_EXR', 'OPEN_EXR_MULTILAYER', 'HDR'):
            ch.add(Status.CHANGED, f"'{name}' is an HDR image. The exporter converts it to PNG, so brightness above "
                   "1.0 is clipped.", "Use an 8-bit PNG for game textures, or keep HDR images out of glTF.",
                   cat='image')
        elif fmt not in ('PNG', 'JPEG', 'WEBP'):
            ch.add(Status.INFO, f"'{name}' is a {fmt} file. The exporter converts it to PNG, which makes exporting "
                   "slower.", "Save the image as PNG to skip the conversion.")
    if img_visit.out.name != 'Alpha':
        is_data = im.colorspace_settings.is_data
        if kind in COLOR_KINDS and is_data:
            ch.add(Status.CHANGED, f"'{name}' is set to {im.colorspace_settings.name}, but Godot treats {ch.label} "
                   "textures as sRGB color, so it will look different in Godot.",
                   "Set the Image Texture node's Color Space to sRGB.", cat='colorspace')
        if kind in DATA_KINDS and not is_data:
            ch.add(Status.CHANGED, f"'{name}' is set to the '{im.colorspace_settings.name}' color space. Blender "
                   f"converts its values before using them, but Godot reads the raw values for {ch.label}, so it "
                   "will look different.", "Set the Image Texture node's Color Space to Non-Color.", cat='colorspace')
    if node.projection != 'FLAT':
        ch.add(Status.CHANGED, f"'{name}' uses {node.projection.title()} projection, which isn't exported. Godot maps "
               "the image using the UV map instead.",
               "Use Flat projection with a UV map, or use Triplanar on the material in Godot.")
    if node.extension == 'CLIP':
        ch.add(Status.CHANGED, f"'{name}' uses Clip extension, which glTF doesn't have. It becomes Extend.",
               "Use Repeat or Extend.", cat='sampler')


def trace(ctx, ch, socket, stack, kind, check_colorspace=True):
    """Work out what the exporter does with one shader input; marks used/skipped nodes on `ch`."""
    t = Trace()
    if socket is None:
        return t
    if g.first_link(socket) is None:
        t.const = g.socket_default(socket)
        return t
    visits = g.dfs(socket, stack)
    if not visits:
        t.const = g.socket_default(socket)
        return t
    t.linked = True
    used = set()
    problems = set()
    cur = visits[0]

    # Constant node (RGB / Value) straight into the socket.
    c = g.constant(socket, stack)
    if c is not None:
        t.const = c
        used.add(cur)
        cur = None

    if cur is not None and kind == 'alpha':
        cur, t.clip = _peel_alpha_clip(cur, used)

    # [Multiply by constant] and [Multiply by Color Attribute], in either order (like the exporter).
    for _ in range(2):
        if cur is None:
            break
        parts = _mul_parts(cur, kind)
        if parts:
            a, b, fac_visit = parts
            ca, va = _const_of(cur, a)
            cb, vb = _const_of(cur, b)
            if t.factor is None and (ca is None) != (cb is None):
                const_side, const_visit, other = (a, va, b) if ca is not None else (b, vb, a)
                t.factor = ca if ca is not None else cb
                used.update(x for x in (cur, const_visit, fac_visit) if x)
                cur = g.child_through(cur, other)
                continue
            if kind == 'color' and t.attrib is None:
                ka, kb = g.child_through(cur, a), g.child_through(cur, b)
                if _attrib_of(ka) is not None or _attrib_of(kb) is not None:
                    attr_v, other_v = (ka, kb) if _attrib_of(ka) is not None else (kb, ka)
                    t.attrib = _attrib_of(attr_v)
                    used.update(x for x in (cur, attr_v, fac_visit) if x)
                    cur = other_v
                    continue
            break
        if kind in ('color', 'alpha') and t.attrib is None and _attrib_of(cur) is not None:
            t.attrib = _attrib_of(cur)
            used.add(cur)
            cur = None
        break

    if t.attrib is not None:
        ctx.uses_vertex_color = True

    # The exporter takes the FIRST Image Texture it finds upstream, whatever sits in between.
    img = next((v for v in visits if v.node.type == 'TEX_IMAGE'), None)
    if img is not None and img.node.image is None:
        ch.add(Status.LOST_EXPORT, f"The Image Texture node '{g.label(img.node)}' has no image picked, so no texture "
               f"is exported for {ch.label}.", "Pick an image in that node, or delete it.", cat='image')
        t.empty_image = True
        img = None
    if img is not None:
        t.image_visit = img
        t.image_name = img.node.image.name
        path = g.path_to(img)
        for i, v in enumerate(path[:-1]):
            if v in used:
                continue
            ok, extra, problem, fix = _check_between(kind, v, path[i + 1], ch, t.image_name)
            if ok:
                used.add(v)
                used.update(x for x in extra if x)
            else:
                problems.add(v)
                ctx.ignore(ch, v, problem)
                ch.add(Status.CHANGED, problem, fix)
        sep = next((v for v in path if v.node.type in ('SEPARATE_COLOR', 'SEPRGB')), None)
        if sep is not None:
            t.channel_out = sep.out.name
        used.add(img)
        if kind in COLOR_KINDS and img.out.name == 'Alpha':
            ch.add(Status.CHANGED, f"The Alpha output of '{t.image_name}' is connected to {ch.label}. The exporter "
                   "uses the image's color instead.", "Connect the Color output, or bake the result.")
        used.update(_trace_vector(ctx, ch, img))
        _check_image(ch, kind if check_colorspace else 'other', img)

    # Everything else upstream is skipped by the exporter.
    skipped = []
    for v in visits:
        if v in used or v in problems:
            continue
        ctx.ignore(ch, v, _skip_reason(v, ch))
        skipped.append(g.label(v.node))
    for v in used:
        ctx.use(ch, v)

    if skipped and t.exportable:
        one = len(set(skipped)) == 1
        if t.image_visit is not None:
            left = f"the image '{t.image_name}'"
        elif t.attrib is not None:
            left = "the vertex colors"
        else:
            left = "a plain value"
        ch.add(Status.CHANGED, f"{_names(skipped)} {'is' if one else 'are'} skipped by the exporter, so Godot gets "
               f"{left} without {'it' if one else 'them'}.", BAKE_FIX)
    return t


# --------------------------------------------------------------------------------------------- channels

def _input(node, *names):
    return g.find_input(node, *names)


def _active(socket, neutral):
    if socket is None:
        return False
    if g.first_link(socket) is not None:
        return True
    return not _close(g.socket_default(socket), neutral)


def _base_color(ctx, bsdf, rgb_socket, stack, label="Base Color"):
    ch = Channel('base_color', label)
    t = trace(ctx, ch, rgb_socket, stack, 'color')
    ctx.use_node(ch, bsdf, stack)
    if not t.linked:
        ch.summary = f"Color {fmt_color(t.const)} → Godot Albedo color."
    elif t.image is not None:
        extra = ""
        if t.factor is not None and not _close(t.factor, (1.0, 1.0, 1.0)):
            extra += f" × {fmt_color(t.factor)}"
        if t.attrib is not None:
            extra += " × vertex color"
        ch.summary = f"Image '{t.image_name}'{extra} → Godot Albedo texture."
        ctx.pred["tex.baseColor"] = True
    elif t.attrib is not None:
        ch.summary = "Vertex colors → Godot (Vertex Color > Use as Albedo)."
    elif t.factor is not None or t.const is not None:
        ch.summary = f"Color {fmt_color(t.factor if t.factor is not None else t.const)} → Godot Albedo color."
    else:
        ch.summary = "Nothing here can be exported, so Godot gets plain white."
        ch.add(Status.LOST_EXPORT, "This color setup can't be exported, so Godot gets a plain white material.",
               BAKE_FIX)
    return ch, t


def _alpha(ctx, bsdf, socket, stack, base_t):
    if socket is None:
        return None
    linked = g.first_link(socket) is not None
    if not linked and _close(socket.default_value, 1.0):
        return None
    ch = Channel('alpha', "Alpha")
    t = trace(ctx, ch, socket, stack, 'alpha', check_colorspace=False)
    ctx.use_node(ch, bsdf, stack)
    mode = "BLEND"
    if t.clip is not None:
        mode = "MASK"
    elif not t.linked or t.const is not None:
        value = t.const
        if _close(value, 1.0):
            mode = "OPAQUE"
        elif _close(value, 0.0):
            mode, t.clip = "MASK", 0.5
    ctx.pred["alphaMode"] = mode
    if t.image is not None:
        ctx.pred["tex.baseColor"] = True
    blend = ctx.rules.get("alpha", {}).get("BLEND", "Alpha + Depth Pre-Pass")
    scissor = ctx.rules.get("alpha", {}).get("MASK", "Alpha Scissor")
    if mode == "MASK":
        ch.summary = f"Alpha clip at {fmt_value(t.clip)} → Godot Transparency: {scissor} (threshold {fmt_value(t.clip)})."
    elif mode == "OPAQUE":
        ch.summary = "Opaque → Godot draws it solid."
    else:
        src = f"image '{t.image_name}'" if t.image is not None else (
            f"value {fmt_value(t.const if t.const is not None else t.factor)}")
        ch.summary = f"See-through ({src}) → Godot Transparency: {blend}."
        ch.add(Status.INFO, f"Godot draws this as transparent ({blend}), which costs more and can sort wrongly. "
               "If you only need cut-out holes (leaves, fences), use alpha clip instead.",
               "Put a Math node set to Round between the alpha and the Alpha socket. Godot then uses Alpha Scissor.")
    if t.linked and not t.exportable:
        what = "cut-out (Alpha Scissor)" if mode == "MASK" else "transparent"
        ch.summary = f"Nothing here can be exported. Godot gets a {what} material that is fully opaque."
        ch.add(Status.LOST_EXPORT, f"This alpha setup can't be exported. Godot gets a material that is set to "
               f"{what} but is fully opaque.", BAKE_FIX)
    return ch


def _scalar(ctx, bsdf, socket, stack, key, label, godot_name, full_word):
    ch = Channel(key, label)
    t = trace(ctx, ch, socket, stack, 'scalar')
    ctx.use_node(ch, bsdf, stack)
    missing = ctx.rules.get("missing_factor_default", {}).get(key, 1.0)
    if not t.linked:
        ch.summary = f"{fmt_value(t.const)} → Godot {godot_name}."
        ctx.pred[key] = t.const
    elif t.image is not None:
        chan = f" ({t.channel_out.lower()} channel)" if t.channel_out else ""
        fac = f" × {fmt_value(t.factor)}" if t.factor is not None and not _close(t.factor, 1.0) else ""
        ch.summary = f"Image '{t.image_name}'{chan}{fac} → Godot {godot_name} texture."
        ctx.pred["tex.metallicRoughness"] = True
        ctx.pred[key] = t.factor if t.factor is not None else 1.0
    elif t.factor is not None or t.const is not None:
        value = t.factor if t.factor is not None else t.const
        ch.summary = f"{fmt_value(value)} → Godot {godot_name}."
        ctx.pred[key] = value
    else:
        ch.summary = f"Can't be exported, so Godot uses {fmt_value(missing)} ({full_word})."
        ch.add(Status.LOST_EXPORT, f"This {label.lower()} setup can't be exported. The exporter leaves the value out "
               f"and Godot then uses {fmt_value(missing)}, which means {full_word}.",
               "Bake it into an image texture, or type a plain value into the socket.")
        ctx.pred[key] = missing
    return ch


def _normal(ctx, bsdf, socket, stack, key="normal", label="Normal"):
    if socket is None or g.first_link(socket) is None:
        return None
    ch = Channel(key, label)
    t = trace(ctx, ch, socket, stack, 'normal')
    ctx.use_node(ch, bsdf, stack)
    if t.image is not None:
        strength = ""
        nm = next((v.node for v in g.path_to(t.image_visit) if v.node.type == 'NORMAL_MAP'), None)
        if nm is not None:
            s = nm.inputs.get('Strength')
            if s is not None and g.first_link(s) is not None:
                ch.add(Status.CHANGED, "The Normal Map strength is driven by other nodes. Only a typed-in value "
                       "exports, so Godot uses strength 1.", "Type the strength into the Normal Map node.")
            elif s is not None and not _close(s.default_value, 1.0):
                strength = f" (strength {fmt_value(s.default_value)})"
        ch.summary = f"Image '{t.image_name}'{strength} → Godot Normal Map."
        if key == "normal":
            ctx.pred["tex.normal"] = True
    else:
        ch.summary = "Can't be exported, so Godot gets a flat surface."
        ch.add(Status.LOST_EXPORT, "This bump/normal setup has no image the exporter can use, so Godot gets a "
               "flat surface.", "Bake a normal map (Cycles > Bake > Normal) and connect it through a Normal Map node.")
    return ch


def _emission(ctx, bsdf, stack, emission_visit):
    if emission_visit is not None:
        node, nstack = emission_visit.node, emission_visit.stack
        color_s, strength_s = node.inputs.get('Color'), node.inputs.get('Strength')
    else:
        node, nstack = bsdf, stack
        color_s, strength_s = _input(bsdf, 'Emission Color'), _input(bsdf, 'Emission Strength')
    if color_s is None:
        return None
    if not (_active(color_s, (0.0, 0.0, 0.0)) and _active(strength_s, 0.0)):
        return None
    ch = Channel('emission', "Emission")
    t = trace(ctx, ch, color_s, nstack, 'color')
    st = trace(ctx, ch, strength_s, nstack, 'scalar') if strength_s is not None else Trace()
    ctx.use_node(ch, node, nstack)
    strength = st.const if st.const is not None else st.factor
    if st.linked and strength is None:
        strength = 1.0
        ch.add(Status.CHANGED, "The emission strength is driven by other nodes, which can't be exported. Godot uses "
               "strength 1.", "Type a plain value into the Strength socket.")
    if strength is None:
        strength = 1.0
    if t.image is not None:
        color_desc = f"image '{t.image_name}'"
        peak = strength * (max(t.factor) if t.factor is not None else 1.0)
        ctx.pred["tex.emissive"] = True
    elif not t.linked or t.factor is not None or t.const is not None:
        col = t.factor if t.factor is not None else t.const
        color_desc = f"color {fmt_color(col)}"
        peak = strength * max(col)
    else:
        color_desc = "plain white"
        peak = strength
        ch.add(Status.CHANGED, "This emission color setup can't be exported. The exporter falls back to white, so in "
               f"Godot the whole surface glows white at strength {fmt_value(strength)}.", BAKE_FIX)
    ch.summary = f"Godot Emission: {color_desc}, energy {fmt_value(strength)}."
    if peak > 0:
        ctx.pred["emissive"] = True
    if peak > 1.0:
        ctx.ext.add("KHR_materials_emissive_strength")
    if emission_visit is not None and bsdf is not None and _active(_input(bsdf, 'Emission Color'), (0, 0, 0)) \
            and _active(_input(bsdf, 'Emission Strength'), 0.0):
        ch.add(Status.CHANGED, "Both an Emission shader and the Principled BSDF's own emission are set. Only the "
               "Emission shader is exported.", "Use just one of them.")
    return ch


def _extension_channel(ctx, bsdf, stack, key, label, trigger_name, others, ext, neutral=0.0, kind='scalar',
                       exported_when=None):
    trig = _input(bsdf, trigger_name)
    if trig is None or not _active(trig, neutral):
        return None
    ch = Channel(key, label)
    t = trace(ctx, ch, trig, stack, kind)
    for name in others:
        s = _input(bsdf, name)
        if s is not None and g.first_link(s) is not None:
            trace(ctx, ch, s, stack, 'normal' if 'Normal' in name else 'scalar')
    ctx.use_node(ch, bsdf, stack)
    exported = (not t.linked) or t.image is not None if exported_when is None else exported_when(t)
    if exported:
        ctx.ext.add(ext)
        if R.imported(ctx.rules, ext):
            ch.summary = f"Exported as {ext} and imported by Godot."
        else:
            ch.summary = f"Exported as {ext}, but {ctx.rep.godot} ignores it."
            ch.add(Status.LOST_GODOT, f"{label} is written into the .glb ({ext}), but {ctx.rep.godot}'s importer "
                   "doesn't read it.", R.hint(ctx.rules, ext))
            ch.status = Status.LOST_GODOT if ch.status != Status.LOST_EXPORT else ch.status
    else:
        ch.summary = "Can't be exported (only a plain value or an image texture can)."
        ch.add(Status.LOST_EXPORT, f"Only a typed-in value or an image texture can be exported for {label}. This "
               "setup is skipped.", R.hint(ctx.rules, ext), cat='gltf')
        ch.status = Status.LOST_EXPORT
    return ch


def _unsupported(ctx, bsdf, stack, key, label, socket_name, neutral, why, fix):
    s = _input(bsdf, socket_name)
    if s is None or not _active(s, neutral):
        return None
    ch = Channel(key, label)
    trace(ctx, ch, s, stack, 'scalar')
    ctx.use_node(ch, bsdf, stack)
    ch.summary = "Not part of glTF, so it's dropped on export."
    ch.add(Status.LOST_EXPORT, why, fix, cat='gltf')
    ch.status = Status.LOST_EXPORT
    return ch


def _principled_channels(ctx, bv, emission_visit):
    bsdf, stack = bv.node, bv.stack
    chans = []
    base, base_t = _base_color(ctx, bsdf, _input(bsdf, 'Base Color'), stack)
    chans.append(base)
    chans.append(_alpha(ctx, bsdf, _input(bsdf, 'Alpha'), stack, base_t))
    chans.append(_scalar(ctx, bsdf, _input(bsdf, 'Metallic'), stack, 'metallic', "Metallic", "Metallic",
                         "fully metallic"))
    chans.append(_scalar(ctx, bsdf, _input(bsdf, 'Roughness'), stack, 'roughness', "Roughness", "Roughness",
                         "fully rough"))
    chans.append(_normal(ctx, bsdf, _input(bsdf, 'Normal'), stack))
    chans.append(_emission(ctx, bsdf, stack, emission_visit))

    coat = _extension_channel(ctx, bsdf, stack, 'coat', "Coat", 'Coat Weight', ('Coat Roughness', 'Coat Normal'),
                              "KHR_materials_clearcoat")
    transmission = _extension_channel(ctx, bsdf, stack, 'transmission', "Transmission", 'Transmission Weight', (),
                                      "KHR_materials_transmission")
    sheen = _extension_channel(ctx, bsdf, stack, 'sheen', "Sheen", 'Sheen Weight', ('Sheen Roughness', 'Sheen Tint'),
                               "KHR_materials_sheen", exported_when=lambda t: True)
    spec_level = _input(bsdf, 'Specular IOR Level')
    spec_tint = _input(bsdf, 'Specular Tint')
    specular = None
    if _active(spec_level, 0.5) or _active(spec_tint, (1.0, 1.0, 1.0)):
        specular = Channel('specular', "Specular")
        for s in (spec_level, spec_tint):
            if s is not None and g.first_link(s) is not None:
                trace(ctx, specular, s, stack, 'scalar' if s == spec_level else 'color')
        ctx.use_node(specular, bsdf, stack)
        ext = "KHR_materials_specular"
        ctx.ext.add(ext)
        specular.summary = f"Exported as {ext}, but {ctx.rep.godot} ignores it."
        specular.add(Status.LOST_GODOT, f"Specular is written into the .glb ({ext}), but {ctx.rep.godot}'s importer "
                     "doesn't read it. Godot uses its default specular (0.5).", R.hint(ctx.rules, ext))
        specular.status = Status.LOST_GODOT
    anis = _extension_channel(ctx, bsdf, stack, 'anisotropy', "Anisotropy", 'Anisotropic',
                              ('Anisotropic Rotation', 'Tangent'), "KHR_materials_anisotropy",
                              exported_when=lambda t: not t.linked or t.image is not None)
    chans += [coat, transmission, sheen, specular, anis]

    ior_s = _input(bsdf, 'IOR')
    if ior_s is not None and _active(ior_s, 1.5):
        ior = Channel('ior', "IOR")
        trace(ctx, ior, ior_s, stack, 'scalar')
        ctx.use_node(ior, bsdf, stack)
        partners = {"KHR_materials_transmission", "KHR_materials_volume", "KHR_materials_specular"}
        if g.first_link(ior_s) is None and ctx.ext & partners:
            ctx.ext.add("KHR_materials_ior")
            ior.summary = f"Exported as KHR_materials_ior, but {ctx.rep.godot} ignores it."
            ior.add(Status.LOST_GODOT, "IOR is written into the .glb, but Godot's importer doesn't read it.",
                    R.hint(ctx.rules, "KHR_materials_ior"))
            ior.status = Status.LOST_GODOT
        else:
            ior.summary = "Only exported together with Transmission or Specular, so it's dropped."
            ior.add(Status.LOST_EXPORT, "IOR is only exported alongside Transmission, Volume or Specular, and only "
                    "as a typed-in value, so it's dropped here. Godot ignores IOR anyway.",
                    R.hint(ctx.rules, "KHR_materials_ior"), cat='gltf')
            ior.status = Status.LOST_EXPORT
        chans.append(ior)

    if coat is not None:
        chans.append(_unsupported(ctx, bsdf, stack, 'coat_tint', "Coat Tint", 'Coat Tint', (1.0, 1.0, 1.0),
                                  "Coat Tint isn't exported (glTF's clearcoat has no tint).",
                                  "Recreate the tint in Godot."))
        chans.append(_unsupported(ctx, bsdf, stack, 'coat_ior', "Coat IOR", 'Coat IOR', 1.5,
                                  "Coat IOR isn't exported (glTF's clearcoat has a fixed IOR).", ""))
    chans.append(_unsupported(ctx, bsdf, stack, 'subsurface', "Subsurface", 'Subsurface Weight', 0.0,
                              "Subsurface scattering isn't part of glTF, so it's dropped on export.",
                              "Turn on Subsurf Scatter on the StandardMaterial3D in Godot."))
    chans.append(_unsupported(ctx, bsdf, stack, 'thin_film', "Thin Film", 'Thin Film Thickness', 0.0,
                              "Thin film (iridescence) isn't exported by Blender 5.0's glTF exporter.",
                              "Recreate the effect with a custom shader in Godot."))
    chans.append(_unsupported(ctx, bsdf, stack, 'diffuse_roughness', "Diffuse Roughness", 'Diffuse Roughness', 0.0,
                              "Diffuse Roughness isn't part of glTF, so it's dropped on export.",
                              "In Godot, try Shading > Diffuse Mode on the StandardMaterial3D."))
    return [c for c in chans if c is not None]


def _occlusion(ctx):
    for node, stack in g.iter_nodes(ctx.mat.node_tree):
        if node.type != 'GROUP' or node.node_tree is None or node.mute:
            continue
        if not node.node_tree.name.lower().startswith(GLTF_GROUP_PREFIXES):
            continue
        sock = node.inputs.get('Occlusion')
        if sock is None or g.first_link(sock) is None:
            continue
        ch = Channel('occlusion', "Ambient Occlusion")
        t = trace(ctx, ch, sock, stack, 'scalar')
        ctx.use_node(ch, node, stack)
        if t.image is not None:
            ch.summary = f"Image '{t.image_name}' → Godot Ambient Occlusion (red channel)."
            ctx.pred["tex.occlusion"] = True
        else:
            ch.summary = "Only an image texture can be exported here."
            ch.add(Status.LOST_EXPORT, "The Occlusion input only exports an image texture, and none was found.",
                   "Bake ambient occlusion to an image (Cycles > Bake > Ambient Occlusion) and connect it.")
        return ch
    return None


def _godot_texture_pass(ctx):
    """Godot reads one texture transform and one sampler (from the Base Color texture) and applies them to all."""
    # Only textures Godot actually imports. Alpha is packed into the Base Color texture by the exporter.
    textures = [t for t in ctx.textures if t.channel.key in GODOT_TEXTURE_CHANNELS]
    if not textures:
        return
    base = next((t for t in textures if t.channel.key == 'base_color'), None)
    ident = {"offset": (0.0, 0.0), "rotation": 0.0, "scale": (1.0, 1.0)}
    godot_tf = base.transform if base is not None and base.transform else ident
    godot_filter = base.filter if base is not None else 'LINEAR'
    godot_repeat = (base.extension in ('REPEAT', 'MIRROR')) if base is not None else True
    if base is not None and base.transform and abs(base.transform["rotation"]) > 1e-6:
        base.channel.add(Status.CHANGED, "This texture's Mapping rotates it. Godot ignores texture rotation, so it "
                         "appears unrotated in Godot.", "Rotate the UVs instead of using a Mapping rotation.",
                         cat='mapping')
    if base is not None and base.extension == 'MIRROR':
        base.channel.add(Status.CHANGED, "Godot doesn't import mirrored repeat. The texture repeats normally.",
                         "Mirror the UVs instead.", cat='sampler')

    def same_tf(a):
        a = a or ident
        return _close(a["offset"], godot_tf["offset"]) and _close(a["scale"], godot_tf["scale"])

    for tex in textures:
        if tex is base:
            continue
        if not same_tf(tex.transform):
            if base is not None and base.transform:
                msg = (f"Godot uses the Base Color texture's Mapping for every texture, so '{tex.image}' gets that "
                       "Mapping instead of its own.")
            elif base is not None:
                msg = (f"Godot only reads Mapping from the Base Color texture, so the Mapping on '{tex.image}' is "
                       "ignored.")
            else:
                msg = (f"Godot only reads Mapping from a Base Color texture, and there isn't one, so the Mapping on "
                       f"'{tex.image}' is ignored.")
            tex.channel.add(Status.CHANGED, msg, "Use the same Mapping (or none) on every texture of the material.",
                            cat='mapping')
        if tex.filter != godot_filter:
            src = "the Base Color texture" if base is not None else "its default"
            tex.channel.add(Status.CHANGED, f"Godot uses one texture filter per material, taken from {src}, so "
                            f"'{tex.image}' is filtered as {godot_filter.title()} instead of "
                            f"{tex.filter.title()}.", "Use the same Interpolation on every Image Texture node.",
                            cat='sampler')
        repeat = tex.extension in ('REPEAT', 'MIRROR')
        if repeat != godot_repeat:
            tex.channel.add(Status.CHANGED, f"Godot uses one repeat setting per material, taken from the Base Color "
                            f"texture, so '{tex.image}' {'repeats' if godot_repeat else 'stops repeating'} in Godot.",
                            "Use the same Extension mode on every Image Texture node.", cat='sampler')

    uvs = {t.uv for t in textures if t.uv}
    first_uv = None
    if ctx.obj is not None and ctx.obj.type == 'MESH' and ctx.obj.data.uv_layers:
        layers = ctx.obj.data.uv_layers
        first_uv = next((u.name for u in layers if u.active_render), layers[0].name)
    for tex in textures:
        if tex.uv and ((first_uv and tex.uv != first_uv) or len(uvs) > 1):
            tex.channel.add(Status.CHANGED, f"'{tex.image}' uses the UV map '{tex.uv}'. Godot ignores which UV map a "
                            "texture asks for and uses the first UV map for every texture.",
                            "Use one UV map for all textures (put lightmap UVs second).", cat='mapping')


def _material_notes(ctx):
    rep, mat = ctx.rep, ctx.mat
    if not mat.use_backface_culling:
        rep.notes.append(Finding(
            Status.INFO, "Backface Culling is off, so Godot draws both sides of every face (Cull Mode: Disabled).",
            "If the back of the faces is never seen, turn on Backface Culling (Material Properties > Settings). "
            "It's cheaper in Godot."))
    if ctx.obj is not None and ctx.obj.type == 'MESH' and len(ctx.obj.data.color_attributes) and \
            not ctx.uses_vertex_color:
        rep.notes.append(Finding(
            Status.INFO, f"'{ctx.obj.name}' has color attributes this material doesn't use. With the exporter's "
            "default settings that's harmless.",
            "If you change the exporter's 'Use Vertex Color' to Active, Godot will tint this material with them."))
    if ctx.uses_vertex_color:
        rep.notes.append(Finding(
            Status.INFO, "This material uses vertex colors, so Godot turns on Vertex Color > Use as Albedo. In Godot "
            "that applies to every mesh using this material.", ""))
    props = [k for k in mat.keys() if not k.startswith("_") and k not in ("cycles",)]
    if props:
        rep.notes.append(Finding(
            Status.INFO, f"Custom properties ({', '.join(props[:4])}{'…' if len(props) > 4 else ''}) export as glTF "
            "extras when the exporter's Include > Custom Properties is on. Godot stores them as material metadata "
            "named 'extras'.", ""))


def _shader_structure(ctx, surface_visits, chosen):
    """Mark Mix/Add shaders, extra BSDFs and unsupported shaders."""
    ch = None
    for v in surface_visits:
        n = v.node
        if v.out is None or v.out.type != 'SHADER' or n.mute:
            continue
        if chosen is not None and n == chosen.node:
            continue
        lbl = g.label(n)
        if n.type in ('MIX_SHADER', 'ADD_SHADER'):
            has_transparent = any(c.node.type == 'BSDF_TRANSPARENT' for c in v.children)
            if has_transparent:
                reason = ("Mixing with a Transparent BSDF isn't exported. Use the Principled BSDF's Alpha input for "
                          "transparency instead.")
            else:
                keep = f"'{g.label(chosen.node)}'" if chosen is not None else "one shader"
                reason = f"glTF can't mix or add shaders. Only {keep} is exported; '{lbl}' is skipped."
            ch = ch or Channel('shader', "Shader")
            ch.add(Status.CHANGED, reason, "Combine everything into a single Principled BSDF, or bake the result.")
            ch.ignored.append((ctx.key(n), ctx.containers(v), reason))
        elif n.type == 'BSDF_PRINCIPLED':
            reason = (f"Only one Principled BSDF per material is exported ('{g.label(chosen.node)}'), so this one is "
                      "skipped.") if chosen is not None else "This Principled BSDF isn't exported."
            ch = ch or Channel('shader', "Shader")
            ch.add(Status.CHANGED, reason, "Use a single Principled BSDF per material.")
            ch.ignored.append((ctx.key(n), ctx.containers(v), reason))
        elif n.type in ('EMISSION', 'BACKGROUND'):
            continue
        else:
            reason = f"'{lbl}' can't be exported. glTF (and Godot's import) only understands the Principled BSDF."
            ch = ch or Channel('shader', "Shader")
            ch.add(Status.CHANGED if chosen is not None else Status.LOST_EXPORT, reason,
                   "Use a Principled BSDF instead.")
            ch.ignored.append((ctx.key(n), ctx.containers(v), reason))
    return ch


def _exporter_order(visit):
    tree = visit.node.id_data
    try:
        idx = list(tree.nodes).index(visit.node)
    except ValueError:
        idx = 0
    return (len(visit.stack), idx)


# --------------------------------------------------------------------------------------------- entry point

def exported_shader(material):
    """What the exporter reads: dict(out, surface_visits, principled (in exporter order), emissions, backgrounds)."""
    tree = material.node_tree
    info = {"out": None, "surface_visits": [], "principled": [], "emissions": [], "backgrounds": []}
    if tree is None:
        return info
    out = next((n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None)
    info["out"] = out
    surface = out.inputs.get('Surface') if out is not None else None
    if surface is None:
        return info
    visits = g.dfs(surface)
    shaders = [v for v in visits if v.out is not None and v.out.type == 'SHADER' and not v.node.mute]
    info["surface_visits"] = visits
    info["principled"] = sorted((v for v in shaders if v.node.type == 'BSDF_PRINCIPLED'), key=_exporter_order)
    info["emissions"] = [v for v in shaders if v.node.type == 'EMISSION']
    info["backgrounds"] = [v for v in shaders if v.node.type == 'BACKGROUND']
    return info


def analyze(material, obj=None, rules_id=R.DEFAULT, fixed=frozenset()):
    rules = R.load(rules_id)
    ctx = _Ctx(material, obj, rules)
    rep = ctx.rep
    tree = material.node_tree
    if tree is None:
        rep.shading = "NONE"
        ch = Channel('shader', "Shader", summary="No shader nodes, so Godot gets a default white material.")
        ch.add(Status.LOST_EXPORT, "This material has no shader nodes.", "Add a Principled BSDF.", cat='structure')
        rep.channels.append(ch)
        rep.prediction = ctx.pred
        return rep

    outputs = [n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL']
    out = next((n for n in outputs if n.is_active_output), None)
    surface = out.inputs.get('Surface') if out is not None else None
    if surface is None or g.first_link(surface) is None:
        rep.shading = "NONE"
        ch = Channel('shader', "Shader", summary="Nothing is connected to the Material Output's Surface.")
        ch.add(Status.LOST_EXPORT, "No shader reaches the active Material Output, so Godot gets a default white "
               "material.", "Connect a Principled BSDF to the Material Output's Surface input.", cat='structure')
        rep.channels.append(ch)
        rep.prediction = ctx.pred
        _material_notes(ctx)
        return rep

    # Everything that feeds the output (used for "this node does nothing in Godot" marks at the end).
    connected = {}
    for name in ('Surface', 'Volume', 'Displacement'):
        sock = out.inputs.get(name)
        if sock is None or g.first_link(sock) is None:
            continue
        for v in g.dfs(sock):
            connected.setdefault(ctx.key(v.node), ctx.containers(v))

    surface_visits = g.dfs(surface)
    shaders = [v for v in surface_visits if v.out is not None and v.out.type == 'SHADER' and not v.node.mute]
    principled = sorted((v for v in shaders if v.node.type == 'BSDF_PRINCIPLED'), key=_exporter_order)
    emissions = [v for v in shaders if v.node.type == 'EMISSION']
    backgrounds = [v for v in shaders if v.node.type == 'BACKGROUND']
    first = surface_visits[0] if surface_visits else None

    chosen = None
    if backgrounds or (first is not None and first.out.type == 'RGBA'):
        rep.shading = "UNLIT"
        ctx.pred["unlit"] = True
        ctx.ext.add("KHR_materials_unlit")
        if backgrounds:
            bv = backgrounds[0]
            base, _t = _base_color(ctx, bv.node, bv.node.inputs.get('Color'), bv.stack, label="Color (unlit)")
        else:
            base, _t = _base_color(ctx, out, surface, (), label="Color (unlit)")
        shade = Channel('shader', "Shader", summary="Unlit → Godot Shading Mode: Unshaded.")
        if backgrounds:
            ctx.use_node(shade, backgrounds[0].node, backgrounds[0].stack)
        rep.channels += [shade, base]
    elif principled:
        chosen = principled[0]
        name = g.label(chosen.node)
        name = "Principled BSDF" if name == "Principled BSDF" else f"Principled BSDF '{name}'"
        shade = Channel('shader', "Shader", summary=f"{name} → Godot StandardMaterial3D.")
        ctx.use_node(shade, chosen.node, chosen.stack)
        extra = _shader_structure(ctx, surface_visits, chosen)
        if extra is not None:
            shade.findings += extra.findings
            shade.ignored += extra.ignored
            shade.status = worst(shade.status, extra.status)
        rep.channels.append(shade)
        rep.channels += _principled_channels(ctx, chosen, emissions[0] if emissions else None)
    elif emissions:
        ev = emissions[0]
        shade = Channel('shader', "Shader", summary="Emission only → Godot material with black albedo and emission.")
        extra = _shader_structure(ctx, surface_visits, ev)
        if extra is not None:
            shade.findings += extra.findings
            shade.ignored += extra.ignored
            shade.status = worst(shade.status, extra.status)
        rep.channels.append(shade)
        em = _emission(ctx, None, (), ev)
        if em is not None:
            rep.channels.append(em)
    else:
        rep.shading = "NONE"
        shade = Channel('shader', "Shader", summary="No Principled BSDF, so Godot gets a default white material.")
        extra = _shader_structure(ctx, surface_visits, None)
        if extra is not None:
            shade.findings += extra.findings
            shade.ignored += extra.ignored
        shade.add(Status.LOST_EXPORT, "No Principled BSDF is connected, so the exporter has nothing to read and Godot "
                  "gets a plain white material.", "Use a Principled BSDF as the material's main shader.")
        rep.channels.append(shade)

    occ = _occlusion(ctx)
    if occ is not None:
        rep.channels.append(occ)

    for name, label, why, fix in (
        ('Volume', "Volume", "Volume shaders aren't imported by Godot (and the exporter only writes glTF volume "
         "data for transmissive materials with a Thickness).", "Fake the look with Refraction or a shader in Godot."),
        ('Displacement', "Displacement", "Displacement isn't part of glTF, so Godot never sees it.",
         "Bake it into a normal map, or use Godot's Height (parallax) on the material."),
    ):
        sock = out.inputs.get(name)
        if sock is None or g.first_link(sock) is None:
            continue
        ch = Channel(name.lower(), label, summary="Dropped on export.")
        ch.add(Status.LOST_EXPORT, why, fix, cat='gltf')
        for v in g.dfs(sock):
            ctx.ignore(ch, v, why)
        rep.channels.append(ch)

    _godot_texture_pass(ctx)
    _material_notes(ctx)

    # Inputs that the material's up-to-date Godot copy already resolves.
    for ch in rep.channels:
        if ch.key in fixed and ch.status in PROBLEMS:
            ch.fixed = True
            ch.status = Status.OK
            ch.summary = "Fixed in the Godot copy."
    baked_away = 'shader' in fixed

    # Node marks: channels first, then anything still unmarked that feeds the output.
    for ch in rep.channels:
        for key, containers in ch.used:
            reason = "Fixed in the Godot copy." if ch.fixed else (
                f"{ch.label}: {ch.summary}" if ch.summary else ch.label)
            rep.mark(key, ch.status, reason, channel=ch.label)
            for ck in containers:
                rep.mark(ck, ch.status, f"Contains nodes used for {ch.label}.", channel=ch.label)
        for key, containers, reason in ch.ignored:
            status = Status.OK if ch.fixed else Status.LOST_EXPORT
            reason = "Baked into the Godot copy." if ch.fixed else reason
            rep.mark(key, status, reason)
            for ck in containers:
                rep.mark(ck, status, "Contains nodes baked into the Godot copy." if ch.fixed
                         else "Contains nodes the exporter skips.")
    for key, containers in connected.items():
        if key not in rep.marks:
            status = Status.OK if baked_away else Status.LOST_EXPORT
            reason = "Baked into the Godot copy." if baked_away else \
                "Nothing the glTF exporter reads depends on this node, so Godot never sees it."
            rep.mark(key, status, reason)
            for ck in containers:
                rep.mark(ck, status, reason)
    if out is not None:
        rep.marks.pop(ctx.key(out), None)

    ctx.pred["ext"] = tuple(sorted(ctx.ext))
    rep.prediction = ctx.pred
    rep.textures = [(t.channel.key, t.image, t.transform, t.uv) for t in ctx.textures]
    return rep


def error_report(material, exc):
    rep = Report(material=getattr(material, "name_full", "?"))
    rep.error = f"{type(exc).__name__}: {exc}"
    return rep
