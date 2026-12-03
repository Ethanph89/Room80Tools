"""Caches analysis reports and re-runs them when materials, node groups, images or meshes change."""

import bpy
from bpy.app.handlers import persistent

from . import analyzer, fix
from .status import PROBLEMS

_generation = 0
_reports = {}
verify_results = {}
fix_logs = {}

_WATCHED = (bpy.types.Material, bpy.types.NodeTree, bpy.types.Image, bpy.types.Mesh, bpy.types.Object)


def invalidate(*_args):
    global _generation
    _generation += 1


def clear(*_args):
    invalidate()
    _reports.clear()
    verify_results.clear()
    fix_logs.clear()


def _build(material, obj):
    source = fix.source_of(material)
    if source is not None:
        report = analyzer.analyze(material, obj)
        report.is_copy = True
        report.source = source.name
        return report
    copy = fix.copy_of(material)
    fixed, fresh, still_open = frozenset(), False, 0
    if copy is not None:
        fresh = fix.is_fresh(material)
        if fresh:
            copy_report = analyzer.analyze(copy, obj)
            done = {k for k in copy.gltf_godot_fixed.split(",") if k}
            status = {c.key: c.status for c in copy_report.channels}
            fixed = frozenset(k for k in done if status.get(k) not in PROBLEMS)
            still_open = copy_report.problem_count
    report = analyzer.analyze(material, obj, fixed=fixed)
    report.copy = copy.name if copy is not None else ""
    report.copy_fresh = fresh
    report.copy_open = still_open
    fix.plan(report, material)
    return report


def get_report(material, obj=None):
    key = (material.name_full, obj.name_full if obj is not None else "")
    hit = _reports.get(key)
    if hit is not None and hit[0] == _generation:
        return hit[1]
    try:
        report = _build(material, obj)
    except Exception as exc:  # never let analysis break drawing
        import traceback
        traceback.print_exc()
        report = analyzer.error_report(material, exc)
    if len(_reports) > 512:
        _reports.clear()
    _reports[key] = (_generation, report)
    return report


def verify_signature(report):
    return f"{report.signature}|{report.copy}|{report.copy_fresh}"


def get_verify(material, report):
    """The last Verify result for this material, and whether it still matches the current node setup."""
    res = verify_results.get(material.name_full)
    if res is None:
        return None, False
    return res, res.signature == verify_signature(report)


@persistent
def _on_depsgraph(_scene, depsgraph):
    for update in depsgraph.updates:
        if isinstance(update.id, _WATCHED):
            invalidate()
            return


@persistent
def _on_load(*_args):
    clear()


@persistent
def invalidate_handler(*_args):
    invalidate()


def register():
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    bpy.app.handlers.undo_post.append(invalidate_handler)
    bpy.app.handlers.redo_post.append(invalidate_handler)
    bpy.app.handlers.load_post.append(_on_load)


def unregister():
    for lst, fn in ((bpy.app.handlers.depsgraph_update_post, _on_depsgraph),
                    (bpy.app.handlers.undo_post, invalidate_handler),
                    (bpy.app.handlers.redo_post, invalidate_handler),
                    (bpy.app.handlers.load_post, _on_load)):
        while fn in lst:
            lst.remove(fn)
    clear()
