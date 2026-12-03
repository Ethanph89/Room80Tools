"""Bridge between Blender data and the pure analysis code.

Heavy data (numpy snapshots, the seam planner, the last UV report) is kept in a module-level cache for the current
session only; the small, user-visible state lives in ``WindowManager.uv_guide``.
"""

import bpy
import numpy as np

from . import overlay
from .core import analysis, meshdata, seams, uvmetrics

_cache = {}
_suspend = [0]


# ----------------------------------------------------------------------------------------------------- basics
def state(context=None):
    return (context or bpy.context).window_manager.uv_guide


def target(context=None):
    st = state(context)
    obj = bpy.data.objects.get(st.target) if st.target else None
    if obj is None or obj.type != "MESH":
        return None
    return obj


def prefs(context=None):
    ctx = context or bpy.context
    try:
        addon = ctx.preferences.addons.get(__package__)
    except AttributeError:
        return None
    return addon.preferences if addon else None


def updates_suspended():
    return _suspend[0] > 0


class suspended:
    def __enter__(self):
        _suspend[0] += 1

    def __exit__(self, *exc):
        _suspend[0] -= 1


def clear():
    _cache.clear()
    overlay.invalidate()


def cache():
    return _cache


def mesh_signature(obj):
    me = obj.data
    return (obj.name, me.name, len(me.vertices), len(me.edges), len(me.polygons), len(me.loops))


def cache_valid(obj):
    return obj is not None and _cache.get("sig") == mesh_signature(obj) and "planner" in _cache


# ------------------------------------------------------------------------------------------------- reading
def evaluated_corner_normals(context, obj):
    """Corner normals after modifiers (e.g. a Smooth by Angle modifier), if the topology is unchanged."""
    try:
        depsgraph = context.evaluated_depsgraph_get()
        ob_eval = obj.evaluated_get(depsgraph)
        me = ob_eval.to_mesh()
    except (RuntimeError, AttributeError):
        return None
    try:
        src = obj.data
        same = (len(me.vertices), len(me.edges), len(me.polygons), len(me.loops)) == \
               (len(src.vertices), len(src.edges), len(src.polygons), len(src.loops))
        if not same or not len(me.loops):
            return None
        arr = np.empty(len(me.loops) * 3, np.float32)
        me.corner_normals.foreach_get("vector", arr)
        return arr.reshape(-1, 3).astype(np.float64)
    except (RuntimeError, AttributeError):
        return None
    finally:
        ob_eval.to_mesh_clear()


def read_mesh(context, obj, uv_index=0, evaluated_normals=True):
    if obj.mode == "EDIT":
        obj.update_from_editmode()
    cn = evaluated_corner_normals(context, obj) if evaluated_normals else None
    return meshdata.MeshData(obj.data, obj.matrix_world, corner_normals=cn, uv_index=uv_index)


def obj_info(obj):
    mods = []
    for m in obj.modifiers:
        if not m.show_viewport:
            continue
        kind = m.type
        if kind == "NODES" and m.node_group and m.node_group.name.startswith("Smooth by Angle"):
            kind = "SMOOTH_BY_ANGLE"
        mods.append((kind, m.name))
    return {
        "name": obj.name,
        "scale": tuple(obj.scale),
        "modifiers": mods,
        "users": obj.data.users,
    }


def settings_from_state(st):
    return seams.Settings.from_keys(set(st.hidden_sides), st.sensitivity)


def _fill_notes(collection, notes):
    collection.clear()
    for n in notes:
        item = collection.add()
        item.level = n.level
        item.icon = n.icon
        item.text = n.text
        item.fix = n.fix
        item.fix_label = n.fix_label
        item.why = n.why


# ------------------------------------------------------------------------------------------------ analysis
def analyse(context, obj):
    """Read the mesh, describe it and build all seam suggestions."""
    st = state(context)
    md = read_mesh(context, obj)
    hard = md.hard_edges()
    planner = seams.SeamPlanner(md, hard, settings_from_state(st))
    _cache.clear()
    _cache.update(sig=mesh_signature(obj), md=md, planner=planner)

    facts, warns = analysis.describe(md, planner.parts, hard, planner.groups["hard"].note, obj_info(obj))
    _fill_notes(st.facts, facts)
    _fill_notes(st.warnings, warns)

    old = {g.gid: (g.accept, g.touched) for g in st.groups}
    with suspended():
        st.groups.clear()
        for gid in seams.ORDER:
            grp = planner.group(gid)
            item = st.groups.add()
            item.gid = gid
            item.label = seams.GROUP_INFO[gid][0]
            item.color = seams.GROUP_INFO[gid][2]
            item.required = gid == "opening"
            default = grp.default_on if grp is not None else True
            accept, touched = old.get(gid, (default, False))
            item.accept = accept if touched else default
            item.touched = touched
    st.analysed = True
    resolve(context)
    update_mesh_status(context, obj, md)
    return planner


def resolve(context):
    """Re-run the suggestion logic for the current accept/reject choices and refresh counts and overlay."""
    st = state(context)
    planner = _cache.get("planner")
    if planner is None:
        return None
    accept = {g.gid: g.accept for g in st.groups}
    res = planner.resolve(accept)
    _cache["resolution"] = res
    for item in st.groups:
        grp = planner.group(item.gid, res)
        item.count = int(res.claims[item.gid].sum())
        item.total = int(grp.mask.sum())
        item.reason = grp.reason
        item.note = grp.note
        item.details = "\n".join(grp.details)
    st.pieces = res.pieces
    st.not_flat = res.not_flat
    st.seam_total = int(res.final.sum())
    method, reason = analysis.recommend_unwrap(planner.md, planner.parts, res.final)
    st.recommended_method = method
    st.recommended_reason = reason
    overlay.invalidate()
    return res


def on_choice_changed(context):
    if target(context) is not None and "planner" in _cache:
        resolve(context)


def on_settings_changed(context):
    st = state(context)
    planner = _cache.get("planner")
    if planner is None:
        return
    before = {g.gid: g.total for g in st.groups}
    planner.update_settings(settings_from_state(st))
    with suspended():
        for item in st.groups:
            grp = planner.group(item.gid)
            if grp is not None and not item.touched and before.get(item.gid, 0) == 0:
                item.accept = grp.default_on
    resolve(context)


def on_texture_changed(context):
    overlay.invalidate()


def on_overlay_changed(context):
    overlay.invalidate()


def final_seams():
    res = _cache.get("resolution")
    return None if res is None else res.final


def update_mesh_status(context, obj, md=None):
    """What the seams actually on the mesh produce (used by the Unwrap step)."""
    st = state(context)
    if md is None:
        md = read_mesh(context, obj, evaluated_normals=False)
    from .core import topology
    cut = md.seam & (md.edge_count > 0)
    topo = topology.region_topology(md, cut)
    st.seams_on_mesh = int(cut.sum())
    st.pieces_on_mesh = topo.count
    st.not_flat_on_mesh = int((~topo.is_disk()).sum())
    planner = _cache.get("planner")
    if planner is not None and planner.md.signature() == md.signature():
        method, reason = analysis.recommend_unwrap(md, planner.parts, cut)
        st.recommended_method = method
        st.recommended_reason = reason


# --------------------------------------------------------------------------------------------- uv reports
def refresh_report(context, obj):
    """Measure the current UV layout of the target and fill the quality list."""
    st = state(context)
    md = read_mesh(context, obj, uv_index=0)
    if md.uv is None:
        _cache.pop("report", None)
        _cache["uv_md"] = md
        st.has_report = False
        st.islands.clear()
        overlay.invalidate()
        return None
    report = uvmetrics.analyse(md, md.uv, st.tex)
    _cache["report"] = report
    _cache["uv_md"] = md
    counts = report.counts
    st.count_good = counts[uvmetrics.GOOD]
    st.count_slight = counts[uvmetrics.SLIGHT]
    st.count_bad = counts[uvmetrics.BAD]
    rank = {uvmetrics.BAD: 0, uvmetrics.SLIGHT: 1, uvmetrics.GOOD: 2}
    st.islands.clear()
    for isl in sorted(report.islands, key=lambda i: (rank[i.verdict], -i.mean)):
        item = st.islands.add()
        item.index = isl.index
        item.faces = len(isl.faces)
        item.verdict = isl.verdict
        item.text = isl.verdict_text()
        item.mean = isl.mean
    mean, spread = report.density_stats()
    st.density_current = mean
    st.density_spread = spread
    st.used_percent = 100.0 * report.used_fraction
    from .core import uvops
    st.grid_count = len(uvops.grid_islands(md, report.labels, len(report.islands)))
    st.has_report = True
    overlay.invalidate()
    return report


def report():
    return _cache.get("report")


def uv_mesh():
    return _cache.get("uv_md")
