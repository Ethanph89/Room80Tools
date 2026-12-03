"""Viewport preview: coloured seam suggestions, a stretch heatmap and a checker pattern, plus a small legend.

Nothing here touches the user's data; it only draws. GPU objects are created lazily inside the draw callbacks, so
importing this module is safe in background mode.
"""

import bpy
import numpy as np

_handles = []
_batches = {}
_shaders = {}
_failed = set()

LEGEND_STRETCH = (
    ((0.20, 0.80, 0.30), "good"),
    ((1.00, 0.85, 0.10), "a little stretched"),
    ((1.00, 0.15, 0.10), "stretched"),
)

CHECKER_FRAG = """
void main()
{
  vec2 g = uvInterp * cells;
  vec2 cell = floor(g);
  vec2 f = fract(g);
  float parity = mod(cell.x + cell.y, 2.0);
  vec3 col = mix(vec3(0.93, 0.93, 0.93), vec3(0.33, 0.52, 0.85), parity);
  float x = abs(f.x - 0.5);
  float head = step(0.45, f.y) * step(f.y, 0.82) * step(x, (0.82 - f.y) * 0.85);
  float shaft = step(0.18, f.y) * step(f.y, 0.46) * step(x, 0.07);
  col = mix(col, vec3(0.90, 0.22, 0.18), max(head, shaft));
  if (uvInterp.x < 0.0 || uvInterp.x > 1.0 || uvInterp.y < 0.0 || uvInterp.y > 1.0) {
    col = mix(col, vec3(1.0, 0.0, 1.0), 0.55);
  }
  FragColor = vec4(col, alpha);
}
"""

CHECKER_VERT = """
void main()
{
  uvInterp = uv;
  gl_Position = ModelViewProjectionMatrix * vec4(pos, 1.0);
}
"""


# ------------------------------------------------------------------------------------------------- utilities
def tag_redraw():
    try:
        wm = bpy.context.window_manager
    except AttributeError:
        return
    if wm is None:
        return
    for win in wm.windows:
        screen = win.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type in {"VIEW_3D", "IMAGE_EDITOR"}:
                area.tag_redraw()


def invalidate():
    _batches.clear()
    _failed.clear()
    tag_redraw()


def preview_failed(kind):
    return kind in _failed


def stretch_colors(distortion):
    t = np.clip(np.asarray(distortion) / 0.6, 0.0, 1.0)[:, None]
    good = np.array(LEGEND_STRETCH[0][0])
    mid = np.array(LEGEND_STRETCH[1][0])
    bad = np.array(LEGEND_STRETCH[2][0])
    lo = good + (mid - good) * np.clip(t * 2, 0, 1)
    hi = mid + (bad - mid) * np.clip(t * 2 - 1, 0, 1)
    return np.where(t < 0.5, lo, hi)


def _offset(md):
    return max(md.bbox_diag, 1e-6) * 0.0015


def _state():
    try:
        return bpy.context.window_manager.uv_guide
    except AttributeError:
        return None


def _target(st):
    obj = bpy.data.objects.get(st.target) if st and st.target else None
    if obj is None or obj.type != "MESH":
        return None
    try:
        if not obj.visible_get():
            return None
    except RuntimeError:
        return None
    return obj


def _shader(name):
    import gpu
    if name not in _shaders:
        if name == "checker":
            info = gpu.types.GPUShaderCreateInfo()
            info.push_constant("MAT4", "ModelViewProjectionMatrix")
            info.push_constant("FLOAT", "cells")
            info.push_constant("FLOAT", "alpha")
            info.vertex_in(0, "VEC3", "pos")
            info.vertex_in(1, "VEC2", "uv")
            iface = gpu.types.GPUStageInterfaceInfo("uvg_checker_iface")
            iface.smooth("VEC2", "uvInterp")
            info.vertex_out(iface)
            info.fragment_out(0, "VEC4", "FragColor")
            info.vertex_source(CHECKER_VERT)
            info.fragment_source(CHECKER_FRAG)
            _shaders[name] = gpu.shader.create_from_info(info)
        else:
            _shaders[name] = gpu.shader.from_builtin(name)
    return _shaders[name]


# ------------------------------------------------------------------------------------------------- batches
def _seam_batches(st):
    from . import session
    from gpu_extras.batch import batch_for_shader
    cache = session.cache()
    planner = cache.get("planner")
    res = cache.get("resolution")
    if planner is None or res is None:
        return []
    md = planner.md
    shader = _shader("POLYLINE_UNIFORM_COLOR")
    off = _offset(md)
    out = []
    for item in st.groups:
        mask = res.claims.get(item.gid)
        if mask is None or not mask.any():
            continue
        ev = md.edge_verts[mask]
        pts = md.co[ev] + md.vert_normal_local[ev] * off
        pts = pts.reshape(-1, 3).astype(np.float32)
        out.append((item.gid, batch_for_shader(shader, "LINES", {"pos": pts})))
    return out


def _tri_positions(md):
    lv = md.loop_vert[md.tris]
    return (md.co[lv] + md.vert_normal_local[lv] * _offset(md)).reshape(-1, 3).astype(np.float32)


def _stretch_batch():
    from . import session
    from gpu_extras.batch import batch_for_shader
    md = session.uv_mesh()
    rep = session.report()
    if md is None or rep is None or len(md.tris) == 0:
        return None
    col = stretch_colors(rep.tri_distortion)
    rgba = np.concatenate([col, np.full((len(col), 1), 0.78)], axis=1)
    rgba = np.repeat(rgba, 3, axis=0).astype(np.float32)
    return batch_for_shader(_shader("SMOOTH_COLOR"), "TRIS", {"pos": _tri_positions(md), "color": rgba})


def _checker_batch():
    from . import session
    from gpu_extras.batch import batch_for_shader
    md = session.uv_mesh()
    if md is None or md.uv is None or len(md.tris) == 0:
        return None
    uv = md.uv[md.tris].reshape(-1, 2).astype(np.float32)
    return batch_for_shader(_shader("checker"), "TRIS", {"pos": _tri_positions(md), "uv": uv})


def _get(key, builder, *args):
    if key in _failed:
        return None
    if key not in _batches:
        try:
            _batches[key] = builder(*args)
        except Exception as exc:  # noqa: BLE001 - never let drawing break the viewport
            _failed.add(key)
            print(f"UV Unwrap Guide: could not build the {key} preview: {exc}")
            _batches[key] = None
    return _batches[key]


# --------------------------------------------------------------------------------------------- draw callbacks
def draw_3d():
    st = _state()
    if st is None or st.overlay == "OFF":
        return
    obj = _target(st)
    if obj is None:
        return
    try:
        _draw_3d(st, obj)
    except Exception as exc:  # noqa: BLE001
        if "draw" not in _failed:
            _failed.add("draw")
            print(f"UV Unwrap Guide: viewport preview error: {exc}")


def _draw_3d(st, obj):
    import gpu
    region = bpy.context.region
    gpu.matrix.push()
    gpu.matrix.multiply_matrix(obj.matrix_world)
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_mask_set(False)
    try:
        if st.overlay == "SEAMS":
            batches = _get("seams", _seam_batches, st) or []
            if batches:
                shader = _shader("POLYLINE_UNIFORM_COLOR")
                shader.bind()
                shader.uniform_float("viewportSize", (region.width, region.height))
                colors = {g.gid: (tuple(g.color), g.accept) for g in st.groups}
                for depth, strength in (("ALWAYS", 0.22), ("LESS_EQUAL", 1.0)):
                    gpu.state.depth_test_set(depth)
                    for gid, batch in batches:
                        color, on = colors.get(gid, ((1, 1, 1), True))
                        alpha = strength * (1.0 if on else 0.3)
                        shader.uniform_float("lineWidth", 4.0 if on else 2.0)
                        shader.uniform_float("color", (*color, alpha))
                        batch.draw(shader)
        elif st.overlay == "STRETCH":
            batch = _get("stretch", _stretch_batch)
            if batch is not None:
                gpu.state.depth_test_set("LESS_EQUAL")
                shader = _shader("SMOOTH_COLOR")
                shader.bind()
                batch.draw(shader)
        elif st.overlay == "CHECKER":
            batch = _get("checker", _checker_batch)
            if batch is not None:
                gpu.state.depth_test_set("LESS_EQUAL")
                shader = _shader("checker")
                shader.bind()
                mvp = gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix()
                shader.uniform_float("ModelViewProjectionMatrix", mvp)
                shader.uniform_float("cells", max(4.0, st.tex / 64.0))
                shader.uniform_float("alpha", 0.92)
                batch.draw(shader)
    finally:
        gpu.state.depth_test_set("NONE")
        gpu.state.depth_mask_set(True)
        gpu.state.blend_set("NONE")
        gpu.matrix.pop()


def draw_2d():
    st = _state()
    if st is None or st.overlay == "OFF" or _target(st) is None:
        return
    from . import session
    p = session.prefs()
    if p is not None and not p.show_legend:
        return
    try:
        _draw_legend(st)
    except Exception as exc:  # noqa: BLE001
        if "legend" not in _failed:
            _failed.add("legend")
            print(f"UV Unwrap Guide: legend error: {exc}")


def _legend_rows(st):
    rows = []
    if st.overlay == "SEAMS":
        groups = [g for g in st.groups if g.count > 0]
        if not groups:
            return []
        rows.append((None, "UV Guide seam preview (faded = not used)", 1.0))
        for g in groups:
            rows.append((tuple(g.color), f"{g.label} ({g.count})", 1.0 if g.accept else 0.45))
    elif st.overlay == "STRETCH":
        from . import session
        if session.report() is None:
            return []
        rows.append((None, "UV Guide stretch check", 1.0))
        for color, text in LEGEND_STRETCH:
            rows.append((color, text, 1.0))
    elif st.overlay == "CHECKER":
        from . import session
        if session.uv_mesh() is None:
            return []
        rows.append((None, "UV Guide checker: squares should look square and evenly sized,", 1.0))
        rows.append((None, "arrows point up. Pink tint = outside the 0-1 square.", 1.0))
    return rows


def _draw_legend(st):
    import blf
    import gpu
    from gpu_extras.batch import batch_for_shader
    rows = _legend_rows(st)
    if not rows:
        return
    area = bpy.context.area
    scale = bpy.context.preferences.system.ui_scale
    x = 12 * scale
    for r in area.regions:
        if r.type == "TOOLS" and r.width > 1:
            x += r.width
    y = 14 * scale
    line = 17 * scale
    size = 11 * scale
    font = 0
    blf.size(font, 12 * scale)
    shader = _shader("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    for i, (color, text, alpha) in enumerate(reversed(rows)):
        yy = y + i * line
        tx = x
        if color is not None:
            quad = [(x, yy), (x + size, yy), (x + size, yy + size), (x, yy + size)]
            batch = batch_for_shader(shader, "TRIS", {"pos": quad}, indices=((0, 1, 2), (0, 2, 3)))
            shader.bind()
            shader.uniform_float("color", (*color, alpha))
            batch.draw(shader)
            tx += size + 6 * scale
        blf.position(font, tx, yy + 1 * scale, 0)
        blf.color(font, 1.0, 1.0, 1.0, 0.9 * alpha)
        blf.enable(font, blf.SHADOW)
        blf.shadow(font, 3, 0.0, 0.0, 0.0, 0.8)
        blf.draw(font, text)
        blf.disable(font, blf.SHADOW)
    gpu.state.blend_set("NONE")


# -------------------------------------------------------------------------------------------- registration
def register():
    if _handles:
        return
    _handles.append(bpy.types.SpaceView3D.draw_handler_add(draw_3d, (), "WINDOW", "POST_VIEW"))
    _handles.append(bpy.types.SpaceView3D.draw_handler_add(draw_2d, (), "WINDOW", "POST_PIXEL"))


def unregister():
    for h in _handles:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(h, "WINDOW")
        except (ValueError, RuntimeError):
            pass
    _handles.clear()
    _batches.clear()
    _shaders.clear()
    _failed.clear()
