"""Measure a UV layout: islands, stretch, texel density, overlaps, flipped faces and pieces outside 0-1."""

from dataclasses import dataclass, field

import numpy as np

from . import topology

GOOD, SLIGHT, BAD = "GOOD", "SLIGHT", "BAD"

# Thresholds on the per-triangle distortion log2(max(shape ratio, area ratio)).
GOOD_MEAN, GOOD_P90 = 0.08, 0.20
SLIGHT_MEAN, SLIGHT_P90 = 0.20, 0.45


@dataclass
class Island:
    index: int
    faces: np.ndarray
    area3d: float
    area_uv: float
    density: float          # pixels per metre at the given texture size
    mean: float             # area weighted mean distortion
    p90: float              # 90th percentile distortion
    flipped: int
    outside: bool
    bbox: np.ndarray        # (2, 2): min, max
    verdict: str = GOOD

    def verdict_text(self):
        if self.verdict == GOOD:
            return "Good"
        if self.verdict == SLIGHT:
            return "a little stretched"
        return "stretched"


@dataclass
class Report:
    labels: np.ndarray                  # island per face
    islands: list
    tri_distortion: np.ndarray          # per loop triangle
    tri_area3d: np.ndarray
    tri_area_uv: np.ndarray             # signed
    overlaps: list = field(default_factory=list)   # pairs of island indices
    tex_size: int = 1024

    @property
    def counts(self):
        c = {GOOD: 0, SLIGHT: 0, BAD: 0}
        for isl in self.islands:
            c[isl.verdict] += 1
        return c

    @property
    def flipped(self):
        return sum(i.flipped for i in self.islands)

    @property
    def outside(self):
        return [i for i in self.islands if i.outside]

    def density_stats(self):
        """Area weighted mean density and the relative spread (max deviation of 90% of the area)."""
        d = np.array([i.density for i in self.islands if i.area3d > 0])
        w = np.array([i.area3d for i in self.islands if i.area3d > 0])
        if len(d) == 0 or w.sum() <= 0:
            return 0.0, 0.0
        mean = float((d * w).sum() / w.sum())
        dev = np.abs(d / max(mean, 1e-12) - 1.0)
        order = np.argsort(dev)
        cum = np.cumsum(w[order]) / w.sum()
        spread = float(dev[order][min(np.searchsorted(cum, 0.9), len(dev) - 1)])
        return mean, spread

    @property
    def used_fraction(self):
        return float(sum(abs(i.area_uv) for i in self.islands))


def uv_islands(md, uv):
    cont = md.uv_continuous(uv)
    f = md.edge_face[cont]
    return topology.connected_components(md.nf, f[:, 0], f[:, 1])


def triangle_metrics(md, uv):
    """Per loop-triangle 3D area, signed UV area and singular values of the 3D->UV map."""
    t = md.tris
    p0, p1, p2 = (md.co_w[md.loop_vert[t[:, i]]] for i in range(3))
    q0, q1, q2 = (uv[t[:, i]] for i in range(3))
    e1 = p1 - p0
    e2 = p2 - p0
    cross = np.cross(e1, e2)
    area3d = 0.5 * np.linalg.norm(cross, axis=1)
    l1 = np.linalg.norm(e1, axis=1)
    x = e1 / np.maximum(l1, 1e-20)[:, None]
    nrm = cross / np.maximum(2 * area3d, 1e-20)[:, None]
    y = np.cross(nrm, x)
    ax, bx, by = l1, (e2 * x).sum(1), (e2 * y).sum(1)
    d1 = q1 - q0
    d2 = q2 - q0
    area_uv = 0.5 * (d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])
    # J @ [[ax, bx], [0, by]] = [d1 d2]  ->  J = [d1 d2] @ inv
    inv_det = 1.0 / np.where(np.abs(ax * by) > 1e-20, ax * by, 1e-20)
    j00 = d1[:, 0] / np.maximum(ax, 1e-20)
    j10 = d1[:, 1] / np.maximum(ax, 1e-20)
    j01 = (d2[:, 0] * ax - d1[:, 0] * bx) * inv_det
    j11 = (d2[:, 1] * ax - d1[:, 1] * bx) * inv_det
    e = (j00 + j11) / 2
    f = (j00 - j11) / 2
    g = (j10 + j01) / 2
    h = (j10 - j01) / 2
    qq = np.sqrt(e * e + h * h)
    rr = np.sqrt(f * f + g * g)
    s1 = qq + rr
    s2 = np.abs(qq - rr)
    return area3d, area_uv, s1, s2


def analyse(md, uv, tex_size=1024):
    """Full report of a UV layout. ``uv`` is an (nl, 2) array."""
    labels, count = uv_islands(md, uv)
    area3d, area_uv, s1, s2 = triangle_metrics(md, uv)
    tri_island = labels[md.tri_face] if len(md.tri_face) else np.zeros(0, np.int64)
    isl_a3 = np.bincount(tri_island, weights=area3d, minlength=count)
    isl_auv = np.bincount(tri_island, weights=np.abs(area_uv), minlength=count)
    isl_signed = np.bincount(tri_island, weights=area_uv, minlength=count)
    scale = np.sqrt(isl_auv / np.maximum(isl_a3, 1e-20))
    sc = np.maximum(scale[tri_island], 1e-20)
    n1 = s1 / sc
    n2 = s2 / sc
    shape = n1 / np.maximum(n2, 1e-9)
    area_ratio = np.maximum(n1 * n2, 1e-9)
    distortion = np.log2(np.maximum.reduce([shape, area_ratio, 1.0 / area_ratio, np.ones_like(shape)]))
    distortion = np.minimum(distortion, 8.0)
    valid = area3d > 1e-14
    distortion[~valid] = 0.0

    # Flipped: triangles whose UV winding disagrees with the rest of their island.
    island_sign = np.sign(isl_signed)
    island_sign[island_sign == 0] = 1
    tiny = 1e-12
    flipped_tri = valid & (np.abs(area_uv) > tiny) & (np.sign(area_uv) != island_sign[tri_island])

    face_order = np.argsort(labels, kind="stable")
    bounds = np.searchsorted(labels[face_order], np.arange(count + 1))
    tri_order = np.argsort(tri_island, kind="stable")
    tri_bounds = np.searchsorted(tri_island[tri_order], np.arange(count + 1))
    loop_island = labels[md.loop_face]
    lmin = np.full((count, 2), np.inf)
    lmax = np.full((count, 2), -np.inf)
    np.minimum.at(lmin, loop_island, uv)
    np.maximum.at(lmax, loop_island, uv)

    islands = []
    for i in range(count):
        tris = tri_order[tri_bounds[i]:tri_bounds[i + 1]]
        w = area3d[tris]
        dist = distortion[tris]
        if w.sum() > 0:
            mean = float((dist * w).sum() / w.sum())
            o = np.argsort(dist)
            cum = np.cumsum(w[o]) / w.sum()
            p90 = float(dist[o][min(np.searchsorted(cum, 0.9), len(o) - 1)])
        else:
            mean = p90 = 0.0
        density = float(tex_size * np.sqrt(isl_auv[i] / isl_a3[i])) if isl_a3[i] > 0 else 0.0
        outside = bool((lmin[i] < -1e-4).any() or (lmax[i] > 1 + 1e-4).any())
        isl = Island(i, face_order[bounds[i]:bounds[i + 1]], float(isl_a3[i]), float(isl_auv[i]), density, mean,
                     p90, int(flipped_tri[tris].sum()), outside, np.stack([lmin[i], lmax[i]]))
        if mean < GOOD_MEAN and p90 < GOOD_P90:
            isl.verdict = GOOD
        elif mean < SLIGHT_MEAN and p90 < SLIGHT_P90:
            isl.verdict = SLIGHT
        else:
            isl.verdict = BAD
        islands.append(isl)

    report = Report(labels, islands, distortion, area3d, area_uv, tex_size=tex_size)
    report.overlaps = find_overlaps(md, uv, labels, count, lmin, lmax)
    return report


# ------------------------------------------------------------------------------------------------------- overlaps
def _orient(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_cross(a, b, eps):
    """Any proper crossing between segment sets a (m,4) and b (n,4)."""
    step = max(1, 2_000_000 // max(len(b), 1))
    for s in range(0, len(a), step):
        aa = a[s:s + step]
        p1x, p1y, p2x, p2y = (aa[:, k][:, None] for k in range(4))
        q1x, q1y, q2x, q2y = (b[:, k][None, :] for k in range(4))
        d1 = _orient(p1x, p1y, p2x, p2y, q1x, q1y)
        d2 = _orient(p1x, p1y, p2x, p2y, q2x, q2y)
        d3 = _orient(q1x, q1y, q2x, q2y, p1x, p1y)
        d4 = _orient(q1x, q1y, q2x, q2y, p2x, p2y)
        if ((d1 * d2 < -eps) & (d3 * d4 < -eps)).any():
            return True
    return False


def _point_in_tris(pt, tri_uv, eps):
    a, b, c = tri_uv[:, 0], tri_uv[:, 1], tri_uv[:, 2]
    x, y = pt
    d1 = _orient(a[:, 0], a[:, 1], b[:, 0], b[:, 1], x, y)
    d2 = _orient(b[:, 0], b[:, 1], c[:, 0], c[:, 1], x, y)
    d3 = _orient(c[:, 0], c[:, 1], a[:, 0], a[:, 1], x, y)
    pos = (d1 > eps) & (d2 > eps) & (d3 > eps)
    neg = (d1 < -eps) & (d2 < -eps) & (d3 < -eps)
    return bool((pos | neg).any())


def find_overlaps(md, uv, labels, count, lmin, lmax, max_pairs=20000):
    """Pairs of islands whose UV areas overlap."""
    if count < 2 or len(md.tris) == 0:
        return []
    cont = md.uv_continuous(uv)
    side = ~cont[md.loop_edge]
    seg_loops = np.nonzero(side)[0]
    seg = np.concatenate([uv[seg_loops], uv[md.loop_next[seg_loops]]], axis=1)
    seg_island = labels[md.loop_face[seg_loops]]
    s_order = np.argsort(seg_island, kind="stable")
    s_bounds = np.searchsorted(seg_island[s_order], np.arange(count + 1))
    tri_island = labels[md.tri_face]
    t_order = np.argsort(tri_island, kind="stable")
    t_bounds = np.searchsorted(tri_island[t_order], np.arange(count + 1))
    tri_uv = uv[md.tris]

    eps_box = 1e-6
    overlap_x = (lmin[:, 0][:, None] < lmax[:, 0][None, :] - eps_box) & (lmin[:, 0][None, :] < lmax[:, 0][:, None] - eps_box)
    overlap_y = (lmin[:, 1][:, None] < lmax[:, 1][None, :] - eps_box) & (lmin[:, 1][None, :] < lmax[:, 1][:, None] - eps_box)
    cand = np.argwhere(np.triu(overlap_x & overlap_y, 1))[:max_pairs]
    size = float(max((lmax - lmin).max(), 1e-6))
    eps = 1e-12 * size * size
    out = []
    for i, j in cand.tolist():
        a = seg[s_order[s_bounds[i]:s_bounds[i + 1]]]
        b = seg[s_order[s_bounds[j]:s_bounds[j + 1]]]
        hit = len(a) and len(b) and _segments_cross(a, b, eps)
        if not hit:
            for x, y in ((i, j), (j, i)):
                tx = t_order[t_bounds[x]:t_bounds[x + 1]]
                ty = t_order[t_bounds[y]:t_bounds[y + 1]]
                if len(tx) == 0 or len(ty) == 0:
                    continue
                k = tx[np.argmax(np.abs(_tri_area(tri_uv[tx])))]
                if _point_in_tris(tri_uv[k].mean(0), tri_uv[ty], eps):
                    hit = True
                    break
        if hit:
            out.append((i, j))
    return out


def _tri_area(t):
    d1 = t[:, 1] - t[:, 0]
    d2 = t[:, 2] - t[:, 0]
    return 0.5 * (d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0])


# ------------------------------------------------------------------------------------------------- stretch cuts
def stretch_fix_cuts(md, uv, report, cost, max_islands=12):
    """One cut per badly stretched island: from its worst spot to the island's edge."""
    mask = np.zeros(md.ne, bool)
    details = []
    labels = report.labels
    cont = md.uv_continuous(uv)
    adjacency = md.adjacency()
    cost_l = cost.tolist()
    # Per-vertex stretch (area weighted) and curvature.
    tri_v = md.loop_vert[md.tris]
    w = np.repeat(report.tri_area3d, 3)
    vs = np.bincount(tri_v.ravel(), weights=np.repeat(report.tri_distortion, 3) * w, minlength=md.nv)
    vw = np.bincount(tri_v.ravel(), weights=w, minlength=md.nv)
    vstretch = vs / np.maximum(vw, 1e-20)
    deficit = np.abs(md.vertex_deficit())
    bad = sorted((i for i in report.islands if i.verdict == "BAD"), key=lambda i: -i.mean)[:max_islands]
    for isl in bad:
        in_isl = labels == isl.index
        f0 = np.maximum(md.edge_face[:, 0], 0)
        inner = cont & in_isl[f0]
        f1_in = in_isl[np.maximum(md.edge_face[:, 1], 0)] & md.manifold
        border = (md.edge_count > 0) & ~cont & (in_isl[f0] | f1_in)
        on_border = np.zeros(md.nv, bool)
        on_border[md.edge_verts[border].ravel()] = True
        verts = np.unique(md.loop_vert[in_isl[md.loop_face]])
        interior = verts[~on_border[verts]]
        if len(interior) == 0:
            continue
        s1 = vstretch[interior] / max(float(vstretch[interior].max()), 1e-9)
        s2 = deficit[interior] / max(float(deficit[interior].max()), 1e-9)
        start = int(interior[np.argmax(s1 + 1.5 * s2)])
        allowed = bytearray(inner.astype(np.uint8).tobytes())
        target = bytearray(on_border.astype(np.uint8).tobytes())
        path = topology.shortest_path(adjacency, [start], target, allowed, cost_l)
        if path:
            mask[path] = True
            details.append(f"Piece {isl.index + 1} ({len(isl.faces)} faces): a cut of {len(path)} "
                           f"edge{'s' if len(path) != 1 else ''} from its most stretched spot.")
    return mask, details


# --------------------------------------------------------------------------------------------------- game stats
def engine_vertex_count(md, uv):
    """Roughly how many vertices a game engine will create: one per unique position + UV + normal."""
    if md.nl == 0:
        return 0
    cols = [md.loop_vert[:, None].astype(np.float64)]
    if uv is not None:
        cols.append(np.round(uv * 1e5))
    if md.corner_normals is not None:
        cols.append(np.round(md.corner_normals * 1e4))
    key = np.concatenate(cols, axis=1)
    return int(len(np.unique(key, axis=0)))
