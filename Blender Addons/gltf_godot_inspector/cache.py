"""Caches analysis reports and re-runs them when materials, node groups, images or meshes change."""

import bpy
from bpy.app.handlers import persistent

from . import analyzer

_generation = 0
_reports = {}
verify_results = {}

_WATCHED = (bpy.types.Material, bpy.types.NodeTree, bpy.types.Image, bpy.types.Mesh, bpy.types.Object)


def invalidate(*_args):
    global _generation
    _generation += 1


def clear(*_args):
    invalidate()
    _reports.clear()
    verify_results.clear()


def get_report(material, obj=None):
    key = (material.name_full, obj.name_full if obj is not None else "")
    hit = _reports.get(key)
    if hit is not None and hit[0] == _generation:
        return hit[1]
    try:
        report = analyzer.analyze(material, obj)
    except Exception as exc:  # never let analysis break drawing
        import traceback
        traceback.print_exc()
        report = analyzer.error_report(material, exc)
    if len(_reports) > 512:
        _reports.clear()
    _reports[key] = (_generation, report)
    return report


def get_verify(material, report):
    """The last Verify result for this material, and whether it still matches the current node setup."""
    res = verify_results.get(material.name_full)
    if res is None:
        return None, False
    return res, res.signature == report.signature


@persistent
def _on_depsgraph(_scene, depsgraph):
    for update in depsgraph.updates:
        if isinstance(update.id, _WATCHED):
            invalidate()
            return


@persistent
def _on_load(*_args):
    clear()


def register():
    bpy.app.handlers.depsgraph_update_post.append(_on_depsgraph)
    bpy.app.handlers.undo_post.append(invalidate_handler)
    bpy.app.handlers.redo_post.append(invalidate_handler)
    bpy.app.handlers.load_post.append(_on_load)


@persistent
def invalidate_handler(*_args):
    invalidate()


def unregister():
    for lst, fn in ((bpy.app.handlers.depsgraph_update_post, _on_depsgraph),
                    (bpy.app.handlers.undo_post, invalidate_handler),
                    (bpy.app.handlers.redo_post, invalidate_handler),
                    (bpy.app.handlers.load_post, _on_load)):
        while fn in lst:
            lst.remove(fn)
    clear()
