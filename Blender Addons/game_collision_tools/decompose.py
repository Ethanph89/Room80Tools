# SPDX-License-Identifier: GPL-3.0-or-later
"""Split a concave mesh into a handful of convex pieces ("simple concave" collision).

Two backends:
- CoACD (bundled wheel, MIT licence): collision-aware convex decomposition.
  Best results; used whenever it can be imported.
- Built-in: greedy plane splitting. Always available (pure Python + numpy),
  rougher, used when CoACD isn't available for this computer.
"""

import heapq

import numpy as np

from . import geometry

BACKENDS = ('AUTO', 'COACD', 'BUILTIN')


def coacd_status():
    """(available, message). Importing loads CoACD's native library, so only call when needed."""
    try:
        import coacd  # noqa: F401  (provided by the bundled wheel)
    except Exception as exc:  # ImportError, OSError from the DLL, ...
        return False, "CoACD is not available on this computer ({})".format(exc.__class__.__name__)
    version = "unknown version"
    try:
        from importlib import metadata
        version = metadata.version("coacd")
    except Exception:
        pass
    return True, "CoACD {}".format(version)


def decompose(verts, tris, max_parts=16, concavity=0.05, part_points=32, backend='AUTO'):
    """Return (pieces, backend_used). Each piece is an (N, 3) array of points whose hull is one convex part."""
    verts = np.ascontiguousarray(verts, dtype=np.float64)
    tris = np.ascontiguousarray(tris, dtype=np.int32).reshape(-1, 3)
    if backend in ('AUTO', 'COACD'):
        ok, msg = coacd_status()
        if ok:
            return _coacd(verts, tris, max_parts, concavity, part_points), 'COACD'
        if backend == 'COACD':
            raise RuntimeError(msg)
    return builtin_decompose(verts, tris, max_parts, concavity), 'BUILTIN'


def _coacd(verts, tris, max_parts, concavity, part_points):
    import coacd
    try:
        coacd.set_log_level("error")
    except Exception:
        pass
    mesh = coacd.Mesh(verts, tris)
    parts = coacd.run_coacd(
        mesh,
        threshold=float(max(0.01, min(1.0, concavity))),
        max_convex_hull=int(max_parts) if max_parts and max_parts > 0 else -1,
        preprocess_mode="auto",
        # Lighter search than CoACD's defaults: about 5x faster on game props
        # (Suzanne: 111 s -> 20 s) with practically the same fit.
        preprocess_resolution=30,
        resolution=1000,
        mcts_nodes=10,
        mcts_iterations=50,
        mcts_max_depth=2,
        decimate=True,
        max_ch_vertex=int(max(4, part_points)),
        merge=True,
        seed=0,
    )
    return [np.asarray(p[0], dtype=np.float64) for p in parts if len(p[0]) >= 4]


# --------------------------------------------------------------------------
# Built-in fallback
# --------------------------------------------------------------------------

def _loose_parts(verts, tris):
    """Split into connected pieces (union-find over triangle corners)."""
    n = len(verts)
    parent = np.arange(n)

    def find(i):
        root = i
        while parent[root] != root:
            root = parent[root]
        while parent[i] != root:
            parent[i], i = root, parent[i]
        return root

    for a, b, c in tris:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    roots = np.array([find(i) for i in range(n)])
    used = np.unique(tris) if len(tris) else np.arange(n)
    parts = []
    for r in np.unique(roots[used]):
        vids = used[roots[used] == r]
        remap = -np.ones(n, dtype=np.int64)
        remap[vids] = np.arange(len(vids))
        mask = remap[tris[:, 0]] >= 0
        parts.append((verts[vids], remap[tris[mask]]))
    return parts


def _edges(tris):
    e = np.concatenate((tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]))
    e.sort(axis=1)
    return np.unique(e, axis=0)


class _Part:
    __slots__ = ("verts", "tris", "edges", "hull_volume", "split")

    def __init__(self, verts, tris, min_thickness):
        self.verts = verts
        self.tris = tris
        self.edges = _edges(tris) if len(tris) else np.zeros((0, 2), dtype=np.int64)
        hull, _ = geometry.safe_hull(verts, min_thickness)
        self.hull_volume = hull.volume if hull else 0.0
        self.split = None   # (gain, normal, offset), filled lazily


def _half_mesh(verts, tris, normal, offset, keep_negative):
    """One side of a plane cut, with the cut face filled so the piece stays closed."""
    import bmesh
    bm = bmesh.new()
    try:
        bverts = [bm.verts.new(v) for v in verts]
        for t in tris:
            try:
                bm.faces.new([bverts[i] for i in t])
            except ValueError:
                pass  # duplicate or degenerate triangle
        geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
        res = bmesh.ops.bisect_plane(bm, geom=geom, dist=1e-7, plane_co=normal * offset, plane_no=normal,
                                     clear_outer=keep_negative, clear_inner=not keep_negative)
        cut = [e for e in res['geom_cut'] if isinstance(e, bmesh.types.BMEdge)]
        if cut:
            bmesh.ops.triangle_fill(bm, use_beauty=True, use_dissolve=False, edges=cut, normal=normal)
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.verts.index_update()
        out_v = np.array([v.co[:] for v in bm.verts], dtype=np.float64).reshape(-1, 3)
        out_t = np.array([[v.index for v in f.verts] for f in bm.faces], dtype=np.int64).reshape(-1, 3)
        return out_v, out_t
    finally:
        bm.free()


def _cut(verts, edges, normal, offset):
    """Points of each side of a plane, plus where edges cross it."""
    side = verts @ normal - offset
    left = side <= 0
    a, b = edges[:, 0], edges[:, 1]
    crossing = left[a] != left[b]
    ca, cb = a[crossing], b[crossing]
    da, db = side[ca], side[cb]
    t = (da / np.where(np.abs(da - db) > 1e-12, da - db, 1e-12))[:, None]
    cut_points = verts[ca] + (verts[cb] - verts[ca]) * t
    return left, crossing, cut_points


def _split_part(part, min_thickness):
    """Find the plane that removes the most empty hull volume. Returns (gain, normal, offset)."""
    v = part.verts
    if len(v) < 8 or part.hull_volume <= 0:
        return (0.0, None, None)
    sample = v
    if len(v) > 4000:
        sample = v[np.random.default_rng(7).choice(len(v), 4000, replace=False)]
    centred = sample - sample.mean(axis=0)
    _, vecs = np.linalg.eigh(np.cov(centred.T))
    axes = [vecs[:, i] for i in range(3)] + [np.eye(3)[i] for i in range(3)]
    best = (0.0, None, None)
    for n in axes:
        proj = v @ n
        lo, hi = float(proj.min()), float(proj.max())
        if hi - lo < min_thickness * 2:
            continue
        for frac in (0.25, 0.4, 0.5, 0.6, 0.75):
            offset = lo + (hi - lo) * frac
            left, _, cut_points = _cut(v, part.edges, n, offset)
            if left.all() or not left.any():
                continue
            vol = 0.0
            ok = True
            for pts in (v[left], v[~left]):
                hull, _ = geometry.safe_hull(np.concatenate((pts, cut_points)) if len(cut_points) else pts,
                                             min_thickness)
                if hull is None:
                    ok = False
                    break
                vol += hull.volume
            if not ok:
                continue
            gain = 1.0 - vol / part.hull_volume
            if gain > best[0]:
                best = (gain, n, offset)
    return best


def _apply_split(part, normal, offset, min_thickness):
    children = []
    for keep_negative in (True, False):
        if len(part.tris):
            v, t = _half_mesh(part.verts, part.tris, normal, offset, keep_negative)
        else:  # a bare point cloud (merged leftovers): just split the points
            side = part.verts @ normal - offset
            v, t = part.verts[(side <= 0) == keep_negative], np.zeros((0, 3), dtype=np.int64)
        if len(v) >= 4:
            children.append(_Part(v, t, min_thickness))
    return children


def builtin_decompose(verts, tris, max_parts=16, concavity=0.05, min_thickness=None):
    """Greedy plane splitting: keep cutting the piece where a cut saves the most empty space.

    A cut is only made if it removes at least ~2x `concavity` of that piece's hull
    volume, so convex-enough pieces are left alone.
    """
    verts = np.asarray(verts, dtype=np.float64)
    tris = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    if len(verts) == 0:
        return []
    if min_thickness is None:
        min_thickness = max(geometry.diagonal(verts) * 1e-3, 1e-4)
    max_parts = max(1, int(max_parts))
    min_gain = max(0.02, 2.0 * float(concavity))

    no_tris = np.zeros((0, 3), dtype=np.int64)
    if len(tris):
        parts = [_Part(v, t, min_thickness) for v, t in _loose_parts(verts, tris)]
    else:
        parts = [_Part(verts, no_tris, min_thickness)]
    # Too many loose pieces already: keep the biggest, merge the rest into one hull.
    parts.sort(key=lambda p: -p.hull_volume)
    if len(parts) > max_parts:
        keep, rest = parts[:max_parts - 1], parts[max_parts - 1:]
        merged = np.concatenate([p.verts for p in rest])
        parts = keep + [_Part(merged, no_tris, min_thickness)]

    heap = []
    counter = 0
    for p in parts:
        p.split = _split_part(p, min_thickness)
        heapq.heappush(heap, (-(p.split[0] * p.hull_volume), counter, p))
        counter += 1
    finished = []
    while heap and len(heap) + len(finished) < max_parts:
        _, _, p = heapq.heappop(heap)
        gain, normal, offset = p.split
        if normal is None or gain < min_gain:
            finished.append(p)
            continue
        for child in _apply_split(p, normal, offset, min_thickness):
            child.split = _split_part(child, min_thickness)
            heapq.heappush(heap, (-(child.split[0] * child.hull_volume), counter, child))
            counter += 1
    finished.extend(item[2] for item in heap)
    return [p.verts for p in finished if len(p.verts) >= 4]
