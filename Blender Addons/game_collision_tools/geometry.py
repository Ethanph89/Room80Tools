# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure geometry helpers: convex hulls, shape fitting and primitive meshes.

Everything here works on numpy arrays of points in one coordinate frame and
never touches scene data, so it can be tested on its own. Capsules and
cylinders always use the frame's local Z axis, the same way Blender's own
primitives do.
"""

import math
from dataclasses import dataclass, field

import bmesh
import numpy as np
from mathutils import Matrix, Vector

# Shapes whose size is read from the collision object's bounding box.
PRIMITIVES = ('BOX', 'SPHERE', 'CAPSULE', 'CYLINDER')

# Segment count for round primitive meshes. Must be a multiple of 4 so the
# mesh's bounding box is exactly the shape's radius (vertices sit on +X, +Y...).
ROUND_SEGMENTS = 16

_EPS = 1e-9


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def as_points(points):
    """Return points as a (N, 3) float64 array."""
    pts = np.asarray(points, dtype=np.float64)
    if pts.ndim != 2 or (len(pts) and pts.shape[1] != 3):
        raise ValueError("points must be an (N, 3) array")
    return pts


def unique_points(points, decimals=7):
    pts = as_points(points)
    if len(pts) == 0:
        return pts
    _, idx = np.unique(np.round(pts, decimals), axis=0, return_index=True)
    return pts[np.sort(idx)]


def fibonacci_directions(count):
    """Evenly spread unit vectors over the sphere."""
    i = np.arange(count, dtype=np.float64) + 0.5
    phi = np.arccos(1.0 - 2.0 * i / count)
    theta = math.pi * (1.0 + 5.0 ** 0.5) * i
    return np.stack((np.cos(theta) * np.sin(phi), np.sin(theta) * np.sin(phi), np.cos(phi)), axis=1)


def bounds(points):
    pts = as_points(points)
    lo = pts.min(axis=0)
    hi = pts.max(axis=0)
    return lo, hi


def diagonal(points):
    lo, hi = bounds(points)
    return float(np.linalg.norm(hi - lo))


def _perpendicular(n):
    n = np.asarray(n, dtype=np.float64)
    helper = np.array((1.0, 0.0, 0.0)) if abs(n[0]) < 0.9 else np.array((0.0, 1.0, 0.0))
    u = np.cross(n, helper)
    return u / np.linalg.norm(u)


# --------------------------------------------------------------------------
# Convex hulls
# --------------------------------------------------------------------------

@dataclass
class Hull:
    verts: np.ndarray            # (N, 3)
    faces: list                  # list of vertex index tuples (convex polygons)
    volume: float = 0.0

    @property
    def vertex_count(self):
        return len(self.verts)

    def triangles(self):
        tris = []
        for f in self.faces:
            for k in range(1, len(f) - 1):
                tris.append((f[0], f[k], f[k + 1]))
        return np.array(tris, dtype=np.int64).reshape(-1, 3)

    def centroid(self):
        return mesh_volume_centroid(self.verts, self.triangles())[1]


def convex_hull(points, merge_coplanar=True):
    """Convex hull of a point cloud, or None if the points are flat or too few.

    Coplanar hull faces are merged into polygons so a box comes back with 8
    corners and 6 faces instead of a fan of triangles.
    """
    pts = unique_points(points)
    if len(pts) < 4:
        return None
    bm = bmesh.new()
    try:
        for p in pts:
            bm.verts.new(p)
        bm.verts.ensure_lookup_table()
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:], use_existing_faces=False)
        drop = list({g for g in res['geom_interior'] + res['geom_unused'] if isinstance(g, bmesh.types.BMVert)})
        if drop:
            bmesh.ops.delete(bm, geom=drop, context='VERTS')
        loose = [v for v in bm.verts if not v.link_faces]
        if loose:
            bmesh.ops.delete(bm, geom=loose, context='VERTS')
        if len(bm.faces) < 4:
            return None
        if merge_coplanar:
            bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(0.5), use_dissolve_boundaries=False,
                                     verts=bm.verts[:], edges=bm.edges[:])
        bm.normal_update()
        volume = abs(bm.calc_volume(signed=False))
        if volume <= _EPS * max(diagonal(pts), 1e-6) ** 3:
            return None
        bm.verts.index_update()
        verts = np.array([v.co[:] for v in bm.verts], dtype=np.float64)
        faces = [tuple(v.index for v in f.verts) for f in bm.faces]
        return Hull(verts, faces, volume)
    finally:
        bm.free()


def thicken_if_flat(points, min_thickness):
    """If the points are (nearly) flat, push copies out on both sides of the plane.

    Returns (points, added_thickness). added_thickness is 0 when nothing changed.
    """
    pts = unique_points(points)
    if len(pts) == 0:
        return pts, 0.0
    centred = pts - pts.mean(axis=0)
    if len(pts) >= 3:
        _, s, vt = np.linalg.svd(centred, full_matrices=False)
        normal = vt[-1]
    else:
        normal = np.array((0.0, 0.0, 1.0))
    extent = np.ptp(centred @ normal) if len(pts) > 1 else 0.0
    if extent >= min_thickness * 0.5:
        return pts, 0.0
    half = (min_thickness - extent) * 0.5
    if len(pts) < 3:
        # A point or a line: make a small box around it.
        u = _perpendicular(normal)
        w = np.cross(normal, u)
        offsets = [s1 * half * normal + s2 * half * u + s3 * half * w
                   for s1 in (-1, 1) for s2 in (-1, 1) for s3 in (-1, 1)]
        out = np.concatenate([pts + o for o in offsets])
        return out, min_thickness
    return np.concatenate((pts + normal * half, pts - normal * half)), min_thickness


def safe_hull(points, min_thickness):
    """Convex hull that never fails for non-empty input (flat input is thickened)."""
    hull = convex_hull(points)
    if hull is not None:
        return hull, 0.0
    pts, added = thicken_if_flat(points, min_thickness)
    hull = convex_hull(pts)
    if hull is None and len(pts):
        # Still degenerate (for example every point identical): use a tiny cube.
        c = as_points(pts).mean(axis=0)
        h = min_thickness * 0.5
        cube = np.array([[x, y, z] for x in (-h, h) for y in (-h, h) for z in (-h, h)]) + c
        hull = convex_hull(cube)
        added = min_thickness
    return hull, added


def reduce_hull(points, budget, min_thickness=0.001):
    """Convex hull with at most `budget` corners.

    Keeps the corners that stick out the most: it shoots many evenly spread
    directions at the hull and keeps the vertices that are furthest along the
    most directions. The result sits inside the full hull, so it can only be a
    little smaller, never bigger.
    Returns (hull, added_thickness).
    """
    budget = max(4, int(budget))
    hull, added = safe_hull(points, min_thickness)
    if hull is None or hull.vertex_count <= budget:
        return hull, added
    verts = hull.verts
    centred = verts - verts.mean(axis=0)
    dirs = fibonacci_directions(max(1024, budget * 32))
    support = np.argmax(centred @ dirs.T, axis=0)
    counts = np.bincount(support, minlength=len(verts))
    order = np.argsort(-counts, kind='stable')
    order = order[counts[order] > 0]
    best = None
    k = min(budget, len(order))
    for _ in range(12):
        candidate = convex_hull(verts[order[:k]])
        if candidate is not None and candidate.vertex_count <= budget:
            best = candidate
            if candidate.vertex_count == budget or k >= len(order):
                break
            k = min(len(order), k + (budget - candidate.vertex_count))
        else:
            break
    if best is None:
        # Very unusual: fall back to the extreme points along the box axes.
        best = convex_hull(verts[order[:max(4, min(budget, len(order)))]]) or hull
    return best, added


def is_convex(verts, tolerance=1e-3):
    """True if no vertex is tucked inside the convex hull (by more than a tiny tolerance).

    Vertices lying on the hull's surface are fine. Flat meshes count as convex
    (the "no thickness" check reports those).
    """
    pts = unique_points(verts)
    if len(pts) < 4:
        return True
    bm = bmesh.new()
    try:
        for p in pts:
            bm.verts.new(p)
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:], use_existing_faces=False)
        interior = [v.co.copy() for v in res['geom_interior'] if isinstance(v, bmesh.types.BMVert)]
        if not interior:
            return True
        planes = []
        centre = Vector(pts.mean(axis=0))
        for f in res['geom']:
            if isinstance(f, bmesh.types.BMFace) and f.calc_area() > _EPS:
                n = f.normal.copy()
                co = f.verts[0].co.copy()
                if n.dot(co - centre) < 0:
                    n.negate()
                planes.append((n, co))
        if not planes:
            return True
        limit = tolerance * max(diagonal(pts), 1e-6)
        for p in interior:
            depth = -max(n.dot(p - co) for n, co in planes)   # > 0 means inside the hull
            if depth > limit:
                return False
        return True
    finally:
        bm.free()


# --------------------------------------------------------------------------
# Volumes
# --------------------------------------------------------------------------

def mesh_volume_centroid(verts, tris):
    """Signed-tetrahedron volume and centroid of a closed triangle mesh."""
    v = as_points(verts)
    t = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    if len(t) == 0:
        return 0.0, v.mean(axis=0) if len(v) else np.zeros(3)
    a, b, c = v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]
    vols = np.einsum('ij,ij->i', a, np.cross(b, c)) / 6.0
    total = vols.sum()
    if abs(total) < _EPS:
        return 0.0, v.mean(axis=0)
    centroid = ((a + b + c) / 4.0 * vols[:, None]).sum(axis=0) / total
    return abs(float(total)), centroid


def primitive_volume(kind, params):
    if kind == 'BOX':
        sx, sy, sz = params['size']
        return sx * sy * sz
    if kind == 'SPHERE':
        return 4.0 / 3.0 * math.pi * params['radius'] ** 3
    if kind == 'CAPSULE':
        r = params['radius']
        return math.pi * r * r * max(params['height'] - 2 * r, 0.0) + 4.0 / 3.0 * math.pi * r ** 3
    if kind == 'CYLINDER':
        return math.pi * params['radius'] ** 2 * params['height']
    raise ValueError(kind)


# --------------------------------------------------------------------------
# Minimal enclosing circle / sphere (incremental Welzl-style, expected O(n))
# --------------------------------------------------------------------------

def _circle2(a, b):
    c = (a + b) * 0.5
    return c, float(np.linalg.norm(a - c))


def _circle3(a, b, c):
    """Circumcircle of three 2D points; falls back to the widest pair if collinear."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < _EPS:
        pairs = [_circle2(a, b), _circle2(a, c), _circle2(b, c)]
        return max(pairs, key=lambda p: p[1])
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    centre = np.array((ux, uy))
    return centre, float(np.linalg.norm(a - centre))


def min_circle(points2d):
    """Smallest circle containing all 2D points. Returns (centre (2,), radius)."""
    pts = np.asarray(points2d, dtype=np.float64)
    pts = pts[np.unique(np.round(pts, 9), axis=0, return_index=True)[1]]
    rng = np.random.default_rng(12345)
    pts = pts[rng.permutation(len(pts))]
    if len(pts) == 0:
        return np.zeros(2), 0.0
    c, r = pts[0].copy(), 0.0

    def outside(p, c, r):
        return np.linalg.norm(p - c) > r * (1 + 1e-10) + 1e-12

    for i in range(1, len(pts)):
        if outside(pts[i], c, r):
            c, r = pts[i].copy(), 0.0
            for j in range(i):
                if outside(pts[j], c, r):
                    c, r = _circle2(pts[i], pts[j])
                    for k in range(j):
                        if outside(pts[k], c, r):
                            c, r = _circle3(pts[i], pts[j], pts[k])
    return c, r


def _sphere2(a, b):
    c = (a + b) * 0.5
    return c, float(np.linalg.norm(a - c))


def _sphere3(a, b, c):
    """Smallest sphere through three points (their circumcircle)."""
    ab, ac = b - a, c - a
    n = np.cross(ab, ac)
    denom = 2.0 * float(n @ n)
    if denom < _EPS:
        pairs = [_sphere2(a, b), _sphere2(a, c), _sphere2(b, c)]
        return max(pairs, key=lambda p: p[1])
    centre = a + (np.cross(n, ab) * float(ac @ ac) + np.cross(ac, n) * float(ab @ ab)) / denom
    return centre, float(np.linalg.norm(a - centre))


def _sphere4(a, b, c, d):
    m = np.array((b - a, c - a, d - a)) * 2.0
    rhs = np.array((b @ b - a @ a, c @ c - a @ a, d @ d - a @ a))
    try:
        if abs(np.linalg.det(m)) < _EPS:
            raise np.linalg.LinAlgError
        centre = np.linalg.solve(m, rhs)
    except np.linalg.LinAlgError:
        options = [_sphere3(a, b, c), _sphere3(a, b, d), _sphere3(a, c, d), _sphere3(b, c, d)]
        pts = (a, b, c, d)
        options = [o for o in options if all(np.linalg.norm(p - o[0]) <= o[1] * (1 + 1e-7) + 1e-9 for p in pts)]
        return min(options, key=lambda o: o[1]) if options else _sphere3(a, b, c)
    return centre, float(np.linalg.norm(a - centre))


def min_sphere(points):
    """Smallest sphere containing all points. Returns (centre (3,), radius)."""
    pts = unique_points(points)
    rng = np.random.default_rng(12345)
    pts = pts[rng.permutation(len(pts))]
    if len(pts) == 0:
        return np.zeros(3), 0.0
    c, r = pts[0].copy(), 0.0

    def outside(p, c, r):
        return np.linalg.norm(p - c) > r * (1 + 1e-10) + 1e-12

    for i in range(1, len(pts)):
        if outside(pts[i], c, r):
            c, r = pts[i].copy(), 0.0
            for j in range(i):
                if outside(pts[j], c, r):
                    c, r = _sphere2(pts[i], pts[j])
                    for k in range(j):
                        if outside(pts[k], c, r):
                            c, r = _sphere3(pts[i], pts[j], pts[k])
                            for m in range(k):
                                if outside(pts[m], c, r):
                                    c, r = _sphere4(pts[i], pts[j], pts[k], pts[m])
    return c, r


# --------------------------------------------------------------------------
# Fitting
# --------------------------------------------------------------------------

@dataclass
class Fit:
    kind: str
    rotation: np.ndarray            # 3x3, columns are the shape's local X, Y, Z in the input frame
    centre: np.ndarray              # (3,)
    params: dict = field(default_factory=dict)
    volume: float = 0.0

    def matrix(self):
        """4x4 mathutils Matrix placing the shape in the input frame."""
        m = Matrix(self.rotation.tolist()).to_4x4()
        m.translation = Vector(self.centre)
        return m


def _hull2d(points2d):
    """Monotone-chain 2D convex hull, counter-clockwise, no repeated end point."""
    pts = sorted(set(map(tuple, np.round(np.asarray(points2d, dtype=np.float64), 10))))
    if len(pts) <= 2:
        return np.array(pts)

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.array(lower[:-1] + upper[:-1])


def _proper_rotation(axes):
    """Make a 3x3 basis right-handed and orthonormal."""
    q, _ = np.linalg.qr(axes)
    if np.linalg.det(q) < 0:
        q[:, 2] *= -1
    return q


def _align_to_local(rot):
    """Reorder/flip box axes so they line up with the frame's X, Y, Z as closely as possible.

    The box is the same either way; this only makes the generated object's
    rotation look sensible to an artist (no needless 90 degree turns).
    """
    best = None
    import itertools
    for perm in itertools.permutations(range(3)):
        m = rot[:, perm].copy()
        for i in range(3):
            if m[i, i] < 0:
                m[:, i] *= -1
        if np.linalg.det(m) < 0:
            continue
        score = np.trace(m)
        if best is None or score > best[0]:
            best = (score, m)
    return best[1] if best else rot


def _box_from_axes(points, rot):
    proj = points @ rot
    lo, hi = proj.min(axis=0), proj.max(axis=0)
    size = hi - lo
    centre = rot @ ((lo + hi) * 0.5)
    return size, centre


def fit_box(points, min_thickness=0.001, prefer_local=0.02):
    """Smallest-volume oriented box around the points (in practice, not exhaustively).

    Tries the frame's own axes, the principal axes and every hull face
    direction with the best rectangle on that face. Within `prefer_local`
    (2 %) of the best result the frame's own axes win, because artists
    usually model props straight.
    """
    hull, _ = safe_hull(points, min_thickness)
    verts = hull.verts
    candidates = [np.eye(3)]
    centred = verts - verts.mean(axis=0)
    _, vecs = np.linalg.eigh(np.cov(centred.T))
    candidates.append(_proper_rotation(vecs))

    # Face-aligned candidates (one hull face lies flat on a box side).
    normals = []
    for f in hull.faces:
        p = verts[list(f)]
        n = np.zeros(3)
        for i in range(len(p)):  # Newell's method, fine for convex polygons
            a, b = p[i], p[(i + 1) % len(p)]
            n += np.array(((a[1] - b[1]) * (a[2] + b[2]), (a[2] - b[2]) * (a[0] + b[0]), (a[0] - b[0]) * (a[1] + b[1])))
        ln = np.linalg.norm(n)
        if ln > _EPS:
            normals.append(n / ln)
    if normals:
        nrm = np.array(normals)
        # n and -n give the same box: flip so the first clearly non-zero component is positive.
        sign = np.where(np.abs(nrm[:, 0]) > 1e-6, np.sign(nrm[:, 0]),
                        np.where(np.abs(nrm[:, 1]) > 1e-6, np.sign(nrm[:, 1]), np.sign(nrm[:, 2])))
        nrm = np.unique(np.round(nrm * sign[:, None], 6), axis=0)
        for n in nrm[:400]:
            n = n / np.linalg.norm(n)
            u = _perpendicular(n)
            w = np.cross(n, u)
            p2 = np.stack((verts @ u, verts @ w), axis=1)
            h2 = _hull2d(p2)
            if len(h2) < 3:
                continue
            edges = np.roll(h2, -1, axis=0) - h2
            lens = np.linalg.norm(edges, axis=1)
            edges = edges[lens > _EPS] / lens[lens > _EPS, None]
            perp = np.stack((-edges[:, 1], edges[:, 0]), axis=1)
            a = h2 @ edges.T
            b = h2 @ perp.T
            areas = np.ptp(a, axis=0) * np.ptp(b, axis=0)
            e = edges[int(np.argmin(areas))]
            ax1 = e[0] * u + e[1] * w
            ax2 = np.cross(n, ax1)
            candidates.append(_proper_rotation(np.stack((ax1, ax2, n), axis=1)))

    best = None
    local_volume = None
    for i, rot in enumerate(candidates):
        size, centre = _box_from_axes(verts, rot)
        size = np.maximum(size, min_thickness)
        vol = float(np.prod(size))
        if i == 0:
            local_volume = (vol, rot, size, centre)
        if best is None or vol < best[0]:
            best = (vol, rot, size, centre)
    if local_volume[0] <= best[0] * (1.0 + prefer_local):
        best = local_volume
    vol, rot, size, centre = best
    rot = _align_to_local(rot)
    size, centre = _box_from_axes(verts, rot)
    size = np.maximum(size, min_thickness)
    return Fit('BOX', rot, centre, {'size': tuple(float(s) for s in size)}, float(np.prod(size)))


def fit_sphere(points, min_thickness=0.001):
    hull, _ = safe_hull(points, min_thickness)
    centre, radius = min_sphere(hull.verts)
    radius = max(radius, min_thickness * 0.5)
    return Fit('SPHERE', np.eye(3), centre, {'radius': float(radius)}, primitive_volume('SPHERE', {'radius': radius}))


def _round_fit_on_axis(verts, rot, kind):
    """Fit a capsule or cylinder whose axis is rot[:, 2]."""
    u, w, a = rot[:, 0], rot[:, 1], rot[:, 2]
    q = np.stack((verts @ u, verts @ w), axis=1)
    c2, r = min_circle(q)
    t = verts @ a
    if kind == 'CYLINDER':
        t0, t1 = float(t.min()), float(t.max())
        height = t1 - t0
        mid = (t0 + t1) * 0.5
        params = {'radius': float(r), 'height': float(height)}
    else:
        d2 = np.sum((q - c2) ** 2, axis=1)
        s = np.sqrt(np.maximum(r * r - d2, 0.0))
        top = float(np.max(t - s))      # centre of the top cap must be at least here
        bottom = float(np.min(t + s))   # centre of the bottom cap must be at most here
        if top < bottom:
            top = bottom = (top + bottom) * 0.5
        mid = (top + bottom) * 0.5
        params = {'radius': float(r), 'height': float(top - bottom + 2 * r)}
    centre = c2[0] * u + c2[1] * w + mid * a
    return Fit(kind, rot, centre, params, primitive_volume(kind, params))


def _axis_candidates(verts, min_thickness):
    """Rotations whose Z axis is a candidate capsule/cylinder axis."""
    box = fit_box(verts, min_thickness)
    out = []
    for basis in (np.eye(3), box.rotation):
        for i in range(3):
            z = basis[:, i]
            x = basis[:, (i + 1) % 3]
            y = np.cross(z, x)
            out.append(np.stack((x, y, z), axis=1))
    return out


def fit_round(points, kind, min_thickness=0.001, prefer_local=0.02):
    """Best capsule or cylinder, trying the local axes and the box axes."""
    hull, _ = safe_hull(points, min_thickness)
    verts = hull.verts
    fits = [_round_fit_on_axis(verts, rot, kind) for rot in _axis_candidates(verts, min_thickness)]
    best = min(fits, key=lambda f: f.volume)
    local = [f for f in fits[:3]]
    local_best = min(local, key=lambda f: f.volume)
    if local_best.volume <= best.volume * (1.0 + prefer_local):
        best = local_best
    r = max(best.params['radius'], min_thickness * 0.5)
    best.params['radius'] = r
    if kind == 'CAPSULE':
        best.params['height'] = max(best.params['height'], 2 * r)
    else:
        best.params['height'] = max(best.params['height'], min_thickness)
    best.volume = primitive_volume(kind, best.params)
    return best


def fit_primitive(points, kind, min_thickness=0.001):
    if kind == 'BOX':
        return fit_box(points, min_thickness)
    if kind == 'SPHERE':
        return fit_sphere(points, min_thickness)
    if kind in ('CAPSULE', 'CYLINDER'):
        return fit_round(points, kind, min_thickness)
    raise ValueError(kind)


def fit_auto(points, min_thickness=0.001):
    """Try every primitive and return (best_fit, {kind: fit}). Smallest volume wins."""
    fits = {k: fit_primitive(points, k, min_thickness) for k in PRIMITIVES}
    smallest = min(f.volume for f in fits.values())
    # Anything within 1 % of the tightest counts as a tie; ties go to the
    # cheaper, simpler shape in this order.
    for kind in ('SPHERE', 'BOX', 'CAPSULE', 'CYLINDER'):
        if fits[kind].volume <= smallest * 1.01:
            return fits[kind], fits
    return min(fits.values(), key=lambda f: f.volume), fits


# --------------------------------------------------------------------------
# Primitive meshes (centred on the origin, round shapes along +Z)
# --------------------------------------------------------------------------

def box_mesh(size):
    hx, hy, hz = (float(s) * 0.5 for s in size)
    verts = [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz),
             (-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]
    faces = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return verts, faces


def _ring(radius, z, segments):
    return [(radius * math.cos(2 * math.pi * i / segments), radius * math.sin(2 * math.pi * i / segments), z)
            for i in range(segments)]


def _bridge(faces, a, b, segments):
    for i in range(segments):
        j = (i + 1) % segments
        faces.append((a + i, a + j, b + j, b + i))


def _rings_mesh(rings, segments, bottom_cap=None, top_cap=None):
    """Build a closed mesh from stacked rings. Caps are either a pole point or a flat face."""
    verts, faces = [], []
    starts = []
    for ring in rings:
        starts.append(len(verts))
        verts.extend(ring)
    for s0, s1 in zip(starts, starts[1:]):
        _bridge(faces, s0, s1, segments)
    if bottom_cap == 'FLAT':
        faces.append(tuple(reversed(range(starts[0], starts[0] + segments))))
    elif bottom_cap is not None:
        p = len(verts)
        verts.append(bottom_cap)
        for i in range(segments):
            faces.append((starts[0] + (i + 1) % segments, starts[0] + i, p))
    if top_cap == 'FLAT':
        faces.append(tuple(range(starts[-1], starts[-1] + segments)))
    elif top_cap is not None:
        p = len(verts)
        verts.append(top_cap)
        for i in range(segments):
            faces.append((starts[-1] + i, starts[-1] + (i + 1) % segments, p))
    return verts, faces


def sphere_mesh(radius, segments=ROUND_SEGMENTS, rings=8):
    r = float(radius)
    ring_list = []
    for k in range(1, rings):
        phi = math.pi * k / rings
        ring_list.append(_ring(r * math.sin(phi), -r * math.cos(phi), segments))
    return _rings_mesh(ring_list, segments, bottom_cap=(0.0, 0.0, -r), top_cap=(0.0, 0.0, r))


def capsule_mesh(radius, height, segments=ROUND_SEGMENTS, cap_rings=4):
    r = float(radius)
    half_mid = max(float(height) * 0.5 - r, 0.0)
    ring_list = []
    for k in range(1, cap_rings + 1):           # bottom hemisphere up to the equator
        phi = (math.pi / 2) * k / cap_rings
        ring_list.append(_ring(r * math.sin(phi), -half_mid - r * math.cos(phi), segments))
    for k in range(0, cap_rings):               # top hemisphere from the equator
        phi = (math.pi / 2) * (cap_rings - k) / cap_rings
        ring_list.append(_ring(r * math.sin(phi), half_mid + r * math.cos(phi), segments))
    verts, faces = _rings_mesh(ring_list, segments, bottom_cap=(0.0, 0.0, -half_mid - r),
                               top_cap=(0.0, 0.0, half_mid + r))
    return verts, faces


def cylinder_mesh(radius, height, segments=ROUND_SEGMENTS):
    h = float(height) * 0.5
    return _rings_mesh([_ring(float(radius), -h, segments), _ring(float(radius), h, segments)], segments,
                       bottom_cap='FLAT', top_cap='FLAT')


def primitive_mesh(kind, params):
    if kind == 'BOX':
        return box_mesh(params['size'])
    if kind == 'SPHERE':
        return sphere_mesh(params['radius'])
    if kind == 'CAPSULE':
        return capsule_mesh(params['radius'], params['height'])
    if kind == 'CYLINDER':
        return cylinder_mesh(params['radius'], params['height'])
    raise ValueError(kind)


def params_from_bounds(kind, lo, hi, scale=(1.0, 1.0, 1.0)):
    """Shape size from a local bounding box and a (possibly uneven) scale.

    This is how an edited collision object is read back: its mesh bounds give
    the size, so artists can scale or edit it freely. Returns (params, exact)
    where exact is False when the shape can't follow an uneven stretch.
    """
    dims = (np.asarray(hi, dtype=np.float64) - np.asarray(lo, dtype=np.float64)) * np.abs(np.asarray(scale, dtype=np.float64))
    sx, sy, sz = (abs(float(scale[i])) for i in range(3))
    if kind == 'BOX':
        return {'size': tuple(float(d) for d in dims)}, True
    if kind == 'SPHERE':
        return {'radius': float(max(dims)) * 0.5}, _close(sx, sy) and _close(sy, sz)
    if kind in ('CAPSULE', 'CYLINDER'):
        r = float(max(dims[0], dims[1])) * 0.5
        h = float(dims[2])
        if kind == 'CAPSULE':
            h = max(h, 2 * r)
        # Stretching along the axis just makes it longer; only a squashed
        # cross-section (oval) can't be represented.
        return {'radius': r, 'height': h}, _close(sx, sy)
    raise ValueError(kind)


def _close(a, b, rel=1e-3):
    return abs(a - b) <= rel * max(abs(a), abs(b), 1e-9)
