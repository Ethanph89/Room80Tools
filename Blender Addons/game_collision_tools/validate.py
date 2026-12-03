# SPDX-License-Identifier: GPL-3.0-or-later
"""Plain-language checks for collision that Godot would handle badly."""

import hashlib
from dataclasses import dataclass

import numpy as np

from . import collision, geometry
from .props import BODY_LABELS

# Jolt (Godot 4.6's default physics engine for new projects) refuses hulls with
# more points than this; see ConvexHullShape::cMaxPointsInHull.
JOLT_MAX_HULL_POINTS = 256
HEAVY_TRIANGLES = 20000
TINY = 1e-4

_convex_cache = {}


@dataclass
class Issue:
    level: str          # 'ERROR', 'WARNING' or 'INFO'
    obj: str            # object name
    text: str
    fix_op: str = ""    # operator idname that fixes it, if there's a safe one
    fix_label: str = ""


def _vertex_hash(verts):
    return hashlib.blake2b(np.ascontiguousarray(verts, dtype=np.float32).tobytes(), digest_size=16).hexdigest()


def _cached_convex(obj, verts):
    key = (obj.name, len(verts), _vertex_hash(verts))
    result = _convex_cache.get(key)
    if result is None:
        result = geometry.is_convex(verts)
        if len(_convex_cache) > 256:
            _convex_cache.clear()
        _convex_cache[key] = result
    return result


def _uneven(scale, rel=1e-3):
    s = [abs(x) for x in scale]
    return max(s) - min(s) > rel * max(max(s), 1e-9)


def gather(objects):
    """Bodies and shapes related to `objects` (selection): (bodies, standalone_shapes)."""
    bodies, standalone = [], []
    seen = set()
    for obj in objects:
        if collision.is_shape(obj):
            owner = collision.body_owner(obj)
            if owner is None:
                if obj.name not in seen:
                    standalone.append(obj)
                    seen.add(obj.name)
                continue
            obj = owner
        if collision.is_body(obj) and obj.name not in seen:
            bodies.append(obj)
            seen.add(obj.name)
    return bodies, standalone


def check(objects, depsgraph, budget=32):
    """Issues for the given objects and everything collision-related around them."""
    bodies, standalone = gather(objects)
    issues = []
    for body in bodies:
        issues.extend(_check_body(body))
        for shape in collision.shapes_of(body):
            issues.extend(_check_shape(shape, body, depsgraph, budget))
    for shape in standalone:
        issues.extend(_check_shape(shape, None, depsgraph, budget))
    order = {'ERROR': 0, 'WARNING': 1, 'INFO': 2}
    issues.sort(key=lambda i: order[i.level])
    return issues


def _check_name(obj, issues):
    suffix = collision.godot_suffix_in_name(obj.name)
    if suffix:
        issues.append(Issue('WARNING', obj.name,
                            "Its name ends in \"{0}\". Godot's importer treats names ending in -{0} / _{0} "
                            "specially, which would clash with this collision. Rename it.".format(suffix)))


def _check_body(body):
    issues = []
    settings = body.game_collision
    _check_name(body, issues)
    scale = body.matrix_world.to_scale()
    if _uneven(scale):
        issues.append(Issue('WARNING', body.name,
                            "It is stretched unevenly (scale {:.2f}, {:.2f}, {:.2f}). Physics bodies can't be "
                            "scaled in Godot, so the stretch is baked into the collision; rotated shapes may come "
                            "out skewed. Apply its scale (Ctrl+A > Scale) to be sure.".format(*scale)))
    parent = body.parent
    while parent is not None:
        if collision.is_body(parent):
            if settings.body_type == 'DYNAMIC':
                issues.append(Issue('WARNING', body.name,
                                    "It is a Physics body inside another body ({}). In Godot it will fall and "
                                    "tumble on its own; it won't stay attached.".format(parent.name)))
            break
        parent = parent.parent
    if settings.body_type == 'DYNAMIC' and settings.mass <= 0:
        issues.append(Issue('ERROR', body.name, "Physics bodies need a mass above zero."))
    return issues


def _check_shape(shape, body, depsgraph, budget):
    issues = []
    name = shape.name
    kind = collision.shape_kind(shape)
    _check_name(shape, issues)
    if body is None:
        owner = collision.owner_of(shape)
        problem = collision.owner_problem(owner)
        target = shape
        if owner is None:
            issues.append(Issue('INFO', name, "It has no parent, so it exports as its own {} body."
                                .format(BODY_LABELS[shape.game_collision.body_type].lower())))
        else:
            issues.append(Issue('WARNING', name, "It {}, which can't be a physics body, so it exports as its own "
                                "{} body instead.".format(problem, BODY_LABELS[shape.game_collision.body_type].lower())))
    else:
        target = body
    body_type = target.game_collision.body_type
    frame = collision.body_frame(target)

    try:
        info = collision.read_shape(shape, frame, depsgraph)
    except Exception as exc:  # unreadable mesh: report rather than crash the panel
        issues.append(Issue('ERROR', name, "Couldn't read this shape ({}).".format(exc)))
        return issues

    if kind in geometry.PRIMITIVES:
        p = info.params
        sizes = list(p['size']) if kind == 'BOX' else [p['radius'], p.get('height', p['radius'])]
        if min(sizes) <= TINY:
            issues.append(Issue('ERROR', name, "It has no thickness, so things will pass straight through it. "
                                "Scale it up on its thin side."))
        if not info.exact:
            what = {"SPHERE": "spheres", "CAPSULE": "capsules", "CYLINDER": "cylinders"}[kind]
            issues.append(Issue('WARNING', name,
                                "It is stretched unevenly, but Godot can't stretch {} into ovals. It will export "
                                "as the round shape that fits around it. Apply Scale to see exactly what you'll get."
                                .format(what), "gct.apply_scale", "Apply Scale"))
    else:
        verts = info.verts
        if len(verts) == 0:
            issues.append(Issue('ERROR', name, "Its mesh is empty, so it won't export."))
            return issues
        lo, hi = geometry.bounds(verts)
        if kind == 'CONVEX':
            n = len(geometry.unique_points(verts))
            if min(hi - lo) <= TINY:
                issues.append(Issue('ERROR', name, "It is flat (no thickness), so things will pass through it. "
                                    "Re-hull it to give it some thickness.", "gct.rehull", "Re-hull"))
            elif not _cached_convex(shape, verts):
                issues.append(Issue('WARNING', name,
                                    "It isn't convex any more (it has dents). Godot will shrink-wrap it, so the game "
                                    "won't match what you see here. Re-hull it.", "gct.rehull", "Re-hull"))
            if n > JOLT_MAX_HULL_POINTS:
                issues.append(Issue('WARNING', name,
                                    "It has {} points. Godot's Jolt physics simplifies hulls over {} points, and big "
                                    "hulls are slow. Re-hull it with fewer points.".format(n, JOLT_MAX_HULL_POINTS),
                                    "gct.rehull", "Re-hull"))
            elif n > budget:
                issues.append(Issue('INFO', name, "It has {} points, more than your budget of {}. Fine, but fewer "
                                    "points means faster physics.".format(n, budget), "gct.rehull", "Re-hull"))
        else:  # TRIMESH
            tri_count = len(info.tris)
            if tri_count > HEAVY_TRIANGLES:
                issues.append(Issue('WARNING', name,
                                    "It has {:,} triangles. Collision this detailed slows physics down. Lower the "
                                    "Decimate modifier's ratio, or use Simple concave.".format(tri_count)))
            if body_type in ('DYNAMIC', 'KINEMATIC'):
                issues.append(Issue('WARNING', name,
                                    "Triangle-mesh collision only works properly on Static bodies. On a {} body it "
                                    "will jitter or let things fall through. Use Convex hull or Simple concave "
                                    "instead.".format(BODY_LABELS[body_type])))
            elif body_type == 'TRIGGER':
                issues.append(Issue('WARNING', name,
                                    "Trigger areas made of triangle meshes don't notice other triangle meshes (Godot "
                                    "can't test two triangle meshes against each other). Use Convex hull or a box."))
    if any(not collision.is_shape(c) for c in shape.children):
        issues.append(Issue('INFO', name, "Objects parented to a collision shape are not exported with the collision."))
    return issues
