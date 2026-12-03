"""Ground truth: export just one material with Blender's own glTF exporter and read back what it wrote."""

import json
import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field

import bpy

from . import graph as g
from . import rules as R
from .analyzer import fmt_color, fmt_value

PROBE_NAME = "__gltf_godot_inspector_probe__"
_LOGGERS = ("glTFImporter", "glTFImporter_errors")


@dataclass
class VerifyResult:
    material: str
    signature: str
    when: float
    seconds: float = 0.0
    error: str = ""
    differences: list = field(default_factory=list)
    godot: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    actual: dict = field(default_factory=dict)
    target: str = ""


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.lines = []

    def emit(self, record):
        try:
            msg = record.getMessage().strip()
        except Exception:
            return
        if msg and msg not in self.lines:
            self.lines.append(msg)


def _wanted_uvs(material, obj):
    names = []
    if obj is not None and obj.type == 'MESH':
        names = [u.name for u in obj.data.uv_layers]
    if material.node_tree is not None:
        for node, _stack in g.iter_nodes(material.node_tree):
            uv = getattr(node, "uv_map", "") if node.type in ('UVMAP', 'NORMAL_MAP', 'TANGENT') else ""
            if node.type == 'ATTRIBUTE' and node.attribute_type == 'GEOMETRY':
                uv = ""  # could be a color attribute; handled below
            if uv and uv not in names:
                names.append(uv)
    return names[:8] or ["UVMap"]


def _wanted_colors(material):
    names = []
    if material.node_tree is None:
        return names
    for node, _stack in g.iter_nodes(material.node_tree):
        if node.type == 'VERTEX_COLOR':
            names.append(node.layer_name or "Color")
        elif node.type == 'ATTRIBUTE' and node.attribute_type == 'GEOMETRY' and node.attribute_name:
            names.append(node.attribute_name)
    return list(dict.fromkeys(names))


def _make_probe(material, obj):
    mesh = bpy.data.meshes.new(PROBE_NAME)
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    render_uv = None
    if obj is not None and obj.type == 'MESH':
        render_uv = next((u.name for u in obj.data.uv_layers if u.active_render), None)
    for name in _wanted_uvs(material, obj):
        layer = mesh.uv_layers.new(name=name)
        for i, uv in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
            layer.uv[i].vector = uv
        if name == render_uv:
            layer.active_render = True
    for name in _wanted_colors(material):
        if name not in mesh.color_attributes:
            attr = mesh.color_attributes.new(name, 'BYTE_COLOR', 'CORNER')
            for item in attr.data:
                item.color = (1.0, 1.0, 1.0, 1.0)
    mesh.materials.append(material)
    probe = bpy.data.objects.new(PROBE_NAME, mesh)
    return probe, mesh


def _image_name(data, tex_info):
    try:
        tex = data["textures"][tex_info["index"]]
        src = tex.get("source")
        if src is None:
            for ext in tex.get("extensions", {}).values():
                src = ext.get("source", src)
        img = data["images"][src]
        return img.get("name") or os.path.basename(img.get("uri", "")) or f"image {src}"
    except (KeyError, IndexError, TypeError):
        return "?"


def summarize_actual(data, m):
    pbr = m.get("pbrMetallicRoughness", {})
    exts = m.get("extensions", {})
    unlit = "KHR_materials_unlit" in exts
    ef = m.get("emissiveFactor", [0.0, 0.0, 0.0])
    return {
        "unlit": unlit,
        "alphaMode": m.get("alphaMode", "OPAQUE"),
        "doubleSided": bool(m.get("doubleSided", False)),
        "tex.baseColor": "baseColorTexture" in pbr,
        "tex.metallicRoughness": "metallicRoughnessTexture" in pbr,
        "tex.normal": "normalTexture" in m,
        "tex.occlusion": "occlusionTexture" in m,
        "tex.emissive": "emissiveTexture" in m,
        "metallic": None if unlit else float(pbr.get("metallicFactor", 1.0)),
        "roughness": None if unlit else float(pbr.get("roughnessFactor", 1.0)),
        "emissive": any(v > 0 for v in ef) or "emissiveTexture" in m,
        "ext": tuple(sorted(exts.keys())),
    }


_LABELS = {
    "unlit": "Unlit (Shading Mode: Unshaded)",
    "alphaMode": "Transparency mode",
    "doubleSided": "Double-sided",
    "tex.baseColor": "Base Color texture",
    "tex.metallicRoughness": "Metallic/Roughness texture",
    "tex.normal": "Normal map",
    "tex.occlusion": "Ambient occlusion texture",
    "tex.emissive": "Emission texture",
    "metallic": "Metallic value in Godot",
    "roughness": "Roughness value in Godot",
    "emissive": "Emission",
}


def _yes(v):
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return fmt_value(v)
    return str(v)


def compare(predicted, actual):
    diffs = []
    for key, label in _LABELS.items():
        p, a = predicted.get(key), actual.get(key)
        if p is None or a is None:
            continue
        if isinstance(p, float) or isinstance(a, float):
            if abs(float(p) - float(a)) <= 0.01:
                continue
        elif p == a:
            continue
        diffs.append(f"{label}: predicted {_yes(p)}, the exporter wrote {_yes(a)}.")
    p_ext, a_ext = set(predicted.get("ext", ())), set(actual.get("ext", ()))
    for e in sorted(a_ext - p_ext):
        diffs.append(f"The exporter also wrote {e}, which wasn't predicted.")
    for e in sorted(p_ext - a_ext):
        diffs.append(f"{e} was predicted but the exporter didn't write it.")
    return diffs


def godot_lines(data, m, rules, mesh_attrs=()):
    """Plain-language list of what Godot 4.6's importer builds from the exported material."""
    lines = []
    pbr = m.get("pbrMetallicRoughness", {})
    exts = m.get("extensions", {})
    unlit = "KHR_materials_unlit" in exts
    if unlit:
        lines.append("Shading Mode: Unshaded")
    bc = pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0])
    s = f"Albedo: {fmt_color(bc[:3])}"
    if "baseColorTexture" in pbr:
        s += f" × texture '{_image_name(data, pbr['baseColorTexture'])}'"
    lines.append(s)
    if not unlit:
        mrt = pbr.get("metallicRoughnessTexture")
        for key, label, chan in (("metallicFactor", "Metallic", "blue"), ("roughnessFactor", "Roughness", "green")):
            val = pbr.get(key)
            s = f"{label}: {fmt_value(1.0 if val is None else val)}"
            if mrt is not None:
                s += f" × texture '{_image_name(data, mrt)}' ({chan} channel)"
            elif val is None:
                s += " (not in the file, so Godot uses 1.0)"
            lines.append(s)
        if "normalTexture" in m:
            nt = m["normalTexture"]
            s = f"Normal Map: texture '{_image_name(data, nt)}'"
            if "scale" in nt:
                s += f", strength {fmt_value(nt['scale'])}"
            lines.append(s)
        if "occlusionTexture" in m:
            lines.append(f"Ambient Occlusion: texture '{_image_name(data, m['occlusionTexture'])}' (red channel)")
    ef = m.get("emissiveFactor")
    if ef or "emissiveTexture" in m:
        energy = exts.get("KHR_materials_emissive_strength", {}).get("emissiveStrength", 1.0)
        s = f"Emission: {fmt_color(ef or (1.0, 1.0, 1.0))}, energy {fmt_value(energy)}"
        if "emissiveTexture" in m:
            s += f" × texture '{_image_name(data, m['emissiveTexture'])}'"
        lines.append(s)
    mode = m.get("alphaMode", "OPAQUE")
    if mode == "MASK":
        lines.append(f"Transparency: Alpha Scissor (threshold {fmt_value(m.get('alphaCutoff', 0.5))})")
    elif mode == "BLEND":
        lines.append("Transparency: Alpha + Depth Pre-Pass")
    lines.append("Cull Mode: Disabled (both sides)" if m.get("doubleSided") else "Cull Mode: Back")
    bct = pbr.get("baseColorTexture", {})
    tt = bct.get("extensions", {}).get("KHR_texture_transform") if bct else None
    if tt:
        parts = []
        if "offset" in tt:
            parts.append(f"offset {tuple(round(x, 3) for x in tt['offset'])}")
        if "scale" in tt:
            parts.append(f"scale {tuple(round(x, 3) for x in tt['scale'])}")
        if parts:
            lines.append("UV1 " + ", ".join(parts) + " (applies to every texture)")
        if tt.get("rotation"):
            lines.append("Texture rotation: ignored by Godot")
    if bct:
        try:
            sampler = data["samplers"][data["textures"][bct["index"]]["sampler"]]
            if sampler.get("magFilter") == 9728:
                lines.append("Texture Filter: Nearest (applies to every texture)")
        except (KeyError, IndexError, TypeError):
            pass
    if "COLOR_0" in mesh_attrs:
        lines.append("Vertex Color > Use as Albedo: On")
    ignored = [e for e in sorted(exts) if not R.imported(rules, e)]
    if ignored:
        lines.append("Ignored by Godot: " + ", ".join(ignored))
    if m.get("extras"):
        lines.append("Metadata 'extras': " + ", ".join(sorted(m["extras"].keys())[:6]))
    return lines


def run(context, material, obj, report, rules_id=R.DEFAULT):
    start = time.perf_counter()
    result = VerifyResult(material=material.name_full, signature=report.signature, when=time.time())
    view_layer = context.view_layer
    scene = context.scene
    prev_selected = [o for o in view_layer.objects if o.select_get()]
    prev_active = view_layer.objects.active
    tmp = tempfile.mkdtemp(prefix="gltf_godot_inspector_")
    path = os.path.join(tmp, "probe.gltf")
    capture = _Capture()
    loggers = [logging.getLogger(name) for name in _LOGGERS]
    probe = mesh = None
    data = None
    try:
        probe, mesh = _make_probe(material, obj)
        scene.collection.objects.link(probe)
        for o in prev_selected:
            try:
                o.select_set(False)
            except RuntimeError:
                pass
        probe.select_set(True)
        view_layer.objects.active = probe
        for lg in loggers:
            lg.addHandler(capture)
        from . import export_hook
        export_hook.suspended = True
        ret = bpy.ops.export_scene.gltf(
            filepath=path, check_existing=False, export_format='GLTF_SEPARATE', use_selection=True,
            export_materials='EXPORT', export_animations=False, export_skins=False, export_morph=False,
            export_cameras=False, export_lights=False, export_extras=True, export_apply=False,
            will_save_settings=False,
        )
        if 'FINISHED' not in ret:
            result.error = "The glTF exporter didn't finish. Check the system console for details."
        elif os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        else:
            result.error = "The glTF exporter didn't write a file."
    except Exception as exc:
        result.error = f"Export failed: {exc}"
    finally:
        from . import export_hook
        export_hook.suspended = False
        for lg in loggers:
            lg.removeHandler(capture)
        if probe is not None:
            try:
                probe.select_set(False)
            except RuntimeError:
                pass
            bpy.data.objects.remove(probe, do_unlink=True)
        if mesh is not None and mesh.users == 0:
            bpy.data.meshes.remove(mesh)
        for o in prev_selected:
            try:
                o.select_set(True)
            except (RuntimeError, ReferenceError):
                pass
        try:
            view_layer.objects.active = prev_active
        except (RuntimeError, ReferenceError):
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    result.warnings = capture.lines[:12]
    result.seconds = time.perf_counter() - start
    if data is None:
        return result
    mats = data.get("materials", [])
    m = next((x for x in mats if x.get("name") == material.name), mats[0] if mats else None)
    if m is None:
        result.error = "The exporter didn't write this material."
        return result
    attrs = set()
    for me in data.get("meshes", []):
        for prim in me.get("primitives", []):
            attrs.update(prim.get("attributes", {}).keys())
    result.actual = summarize_actual(data, m)
    result.differences = compare(report.prediction, result.actual)
    result.godot = godot_lines(data, m, R.load(rules_id), attrs)
    return result
