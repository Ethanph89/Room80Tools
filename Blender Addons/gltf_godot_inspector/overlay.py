"""Draws coloured outlines and status badges over shader nodes in the Shader Editor."""

import math

import blf
import bpy
import gpu
from gpu_extras.batch import batch_for_shader

from . import cache, prefs
from . import graph as g
from .status import LABEL, SHORT, Status

_handle = None
_failed_once = False
_LEGEND = (Status.OK, Status.CHANGED, Status.LOST_GODOT, Status.LOST_EXPORT)
_DRAWN = set(_LEGEND)


def _abs_location(node):
    loc = getattr(node, "location_absolute", None)
    if loc is not None:
        return loc[0], loc[1]
    x, y = node.location
    p = node.parent
    while p is not None:
        x += p.location.x
        y += p.location.y
        p = p.parent
    return x, y


def node_rect(node, view2d, dpi_fac):
    """Region-space (left, bottom, right, top) of a node. Same maths as Blender's Node Wrangler add-on."""
    x, y = _abs_location(node)
    x = (x + 1) * dpi_fac
    y = (y + 1) * dpi_fac
    w, h = node.dimensions
    if node.hide:
        x -= 1
        y += 5
    left, top = view2d.view_to_region(x, y, clip=False)
    right, bottom = view2d.view_to_region(x + w, y - h, clip=False)
    return left, bottom, right, top


def rounded_rect(left, bottom, right, top, radius, segments=5):
    radius = max(0.0, min(radius, (right - left) / 2, (top - bottom) / 2))
    pts = []
    for cx, cy, a0 in ((right - radius, top - radius, 0), (left + radius, top - radius, 90),
                       (left + radius, bottom + radius, 180), (right - radius, bottom + radius, 270)):
        for i in range(segments + 1):
            a = math.radians(a0 + 90 * i / segments)
            pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    pts.append(pts[0])
    return pts


def _polyline(pts, color, width):
    shader = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    shader.uniform_float("viewportSize", gpu.state.viewport_get()[2:])
    shader.uniform_float("lineWidth", width)
    shader.uniform_float("color", color)
    batch_for_shader(shader, 'LINE_STRIP', {"pos": pts}).draw(shader)


def _rect(left, bottom, right, top, color):
    shader = gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.uniform_float("color", color)
    batch = batch_for_shader(shader, 'TRIS', {"pos": ((left, bottom), (right, bottom), (right, top), (left, top))},
                             indices=((0, 1, 2), (0, 2, 3)))
    batch.draw(shader)


def _badge(x, y, text, color, size, ui):
    blf.size(0, size * ui)
    w, _h = blf.dimensions(0, text)
    _w, h = blf.dimensions(0, "Hg")
    pad = 3 * ui
    _rect(x, y, x + w + 2 * pad, y + h + 2 * pad, color)
    blf.position(0, x + pad, y + pad + 1 * ui, 0)
    blf.color(0, 0.06, 0.06, 0.06, 1.0)
    blf.draw(0, text)


def badge_text(mark):
    fixed = any(r.startswith(("Fixed", "Baked into", "Contains nodes baked")) for r in mark.reasons)
    if fixed and mark.status == Status.OK:
        return "Fixed"
    if len(mark.channels) > 1:
        lost = sum(1 for _c, s in mark.channels if s in (Status.LOST_EXPORT, Status.LOST_GODOT))
        changed = sum(1 for _c, s in mark.channels if s == Status.CHANGED)
        parts = []
        if lost:
            parts.append(f"{lost} lost")
        if changed:
            parts.append(f"{changed} changed")
        return " · ".join(parts) if parts else "OK"
    return SHORT.get(mark.status, "")


def _legend(region, p, ui):
    size = max(9, p.badge_size - 1)
    blf.size(0, size * ui)
    _w, h = blf.dimensions(0, "Hg")
    swatch = h
    gap = 10 * ui
    x = 14 * ui
    y = 14 * ui
    widths = [swatch + 5 * ui + blf.dimensions(0, LABEL[s])[0] for s in _LEGEND]
    total = sum(widths) + gap * (len(_LEGEND) - 1)
    _rect(x - 6 * ui, y - 5 * ui, x + total + 6 * ui, y + h + 5 * ui, (0.0, 0.0, 0.0, 0.45))
    for s, w in zip(_LEGEND, widths):
        _rect(x, y, x + swatch, y + swatch, prefs.status_color(p, s))
        blf.position(0, x + swatch + 5 * ui, y + 1 * ui, 0)
        blf.color(0, 0.92, 0.92, 0.92, 1.0)
        blf.draw(0, LABEL[s])
        x += w + gap


def _draw():
    global _failed_once
    try:
        context = bpy.context
        wm = context.window_manager
        if not getattr(wm, "gltf_godot_overlay", False):
            return
        space = context.space_data
        if (space is None or space.type != 'NODE_EDITOR' or space.tree_type != 'ShaderNodeTree'
                or space.shader_type != 'OBJECT'):
            return
        mat = space.id
        tree = space.edit_tree
        if not isinstance(mat, bpy.types.Material) or tree is None:
            return
        obj = space.id_from if isinstance(space.id_from, bpy.types.Object) else context.object
        report = cache.get_report(mat, obj)
        if report.error:
            return
        p = prefs.get()
        region = context.region
        v2d = region.view2d
        fac = context.preferences.system.dpi / 72  # Blender's UI scale factor (includes HiDPI)
        ui = fac
        prefix = g.tree_prefix(tree, mat)

        gpu.state.blend_set('ALPHA')
        badges = []
        try:
            for node in tree.nodes:
                if node.type in ('FRAME', 'REROUTE'):
                    continue
                mark = report.marks.get(prefix + (node.name,))
                if mark is None or mark.status not in _DRAWN:
                    continue
                if mark.status == Status.OK and not p.show_ok:
                    continue
                left, bottom, right, top = node_rect(node, v2d, fac)
                if right < -40 or left > region.width + 40 or top < -40 or bottom > region.height + 40:
                    continue
                color = prefs.status_color(p, mark.status)
                pad = 4 * ui
                zoom = (right - left) / max(node.dimensions.x, 1.0)
                _polyline(rounded_rect(left - pad, bottom - pad, right + pad, top + pad, 9 * ui * max(zoom, 0.3)),
                          color, p.line_width * ui)
                if right - left > 70 * ui:
                    badges.append((left - pad, top + pad + 2 * ui, badge_text(mark), color))
            # Badges after all outlines, so a neighbour's outline never covers them.
            for x, y, text, color in badges:
                _badge(x, y, text, color, p.badge_size, ui)
            if p.show_legend:
                _legend(region, p, ui)
        finally:
            gpu.state.blend_set('NONE')
    except Exception:
        if not _failed_once:
            _failed_once = True
            import traceback
            traceback.print_exc()


def register():
    global _handle
    if _handle is None:
        _handle = bpy.types.SpaceNodeEditor.draw_handler_add(_draw, (), 'WINDOW', 'POST_PIXEL')


def unregister():
    global _handle
    if _handle is not None:
        bpy.types.SpaceNodeEditor.draw_handler_remove(_handle, 'WINDOW')
        _handle = None
