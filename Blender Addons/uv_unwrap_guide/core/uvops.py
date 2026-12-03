"""UV edits done directly on numpy arrays: orient islands, straighten them, and scale them to a texel density."""

import numpy as np

from . import uvmetrics

AXES = {
    "Z": np.array([0.0, 0.0, 1.0]),
    "X": np.array([1.0, 0.0, 0.0]),
    "Y": np.array([0.0, 1.0, 0.0]),
}


def up_vector(md, up_key):
    if up_key in AXES:
        return AXES[up_key]
    # "LONGEST": the longest side of the object's world-space bounding box.
    ext = md.co_w.max(0) - md.co_w.min(0) if md.nv else np.ones(3)
    v = np.zeros(3)
    v[int(np.argmax(ext))] = 1.0
    return v


def _rotate(uv, centre, angle):
    c, s = np.cos(angle), np.sin(angle)
    d = uv - centre
    return np.stack([c * d[:, 0] - s * d[:, 1], s * d[:, 0] + c * d[:, 1]], axis=1) + centre


def _dominant_offset(uv_a, uv_b):
    """Angle (radians, in [-45deg, 45deg)) that best aligns these UV edges with the U/V axes, and how sure we are."""
    d = uv_b - uv_a
    length = np.linalg.norm(d, axis=1)
    keep = length > 1e-9
    if not keep.any():
        return 0.0, 0.0
    ang = np.arctan2(d[keep, 1], d[keep, 0])
    w = length[keep]
    z = (w * np.exp(4j * ang)).sum() / w.sum()
    return float(np.angle(z) / 4.0), float(abs(z))


def orient_islands(md, uv, up_key="Z", snap=True, snap_limit_deg=15.0, labels=None):
    """Rotate every UV island so the model's 'up' points up (+V) in UV space.

    Islands that face straight up or down (where 'up' is undefined) use the model's back (+Y) as up instead, like
    looking down from above. With ``snap``, islands whose edges are nearly straight are then turned the last few
    degrees so their edges line up exactly with U and V. Returns ``(new_uv, rotated_count)``.
    """
    uv = uv.copy()
    if labels is None:
        labels, count = uvmetrics.uv_islands(md, uv)
    else:
        count = int(labels.max()) + 1 if len(labels) else 0
    up = up_vector(md, up_key)
    fallback = np.array([0.0, 1.0, 0.0]) if abs(up[2]) > 0.5 else np.array([0.0, 0.0, 1.0])
    loop_island = labels[md.loop_face]
    order = np.argsort(loop_island, kind="stable")
    bounds = np.searchsorted(loop_island[order], np.arange(count + 1))
    edge_island = np.full(md.ne, -1, np.int64)
    used = md.edge_count > 0
    edge_island[used] = labels[md.edge_face[used, 0]]
    rotated = 0
    for i in range(count):
        loops = order[bounds[i]:bounds[i + 1]]
        if len(loops) < 3:
            continue
        x = md.co_w[md.loop_vert[loops]]
        u = uv[loops]
        xc = x - x.mean(0)
        ucen = u.mean(0)
        uc = u - ucen
        b, *_ = np.linalg.lstsq(xc, uc, rcond=None)   # (3, 2): 3D direction -> UV direction
        scale = np.sqrt(max(np.abs(np.linalg.det(b.T @ b)), 1e-30)) ** 0.5
        if scale < 1e-12:
            continue
        v = up @ b
        if np.linalg.norm(v) < 0.35 * scale:
            v = fallback @ b
            if np.linalg.norm(v) < 0.2 * scale:
                continue
        angle = np.pi / 2 - np.arctan2(v[1], v[0])
        new = _rotate(u, ucen, angle)
        if snap:
            # Use this island's interior and border edges, measured on the rotated UVs.
            e_ids = np.nonzero(edge_island == i)[0]
            if len(e_ids):
                l0 = md.edge_loop[e_ids, 0]
                tmp = uv.copy()
                tmp[loops] = new
                off, conf = _dominant_offset(tmp[l0], tmp[md.loop_next[l0]])
                if conf > 0.5 and abs(off) < np.radians(snap_limit_deg):
                    new = _rotate(new, ucen, -off)
        uv[loops] = new
        rotated += 1
    return uv, rotated


def scale_to_density(md, uv, target, tex_size, labels=None):
    """Scale every island about its centre so it has ``target`` pixels per metre. Returns the new UVs."""
    uv = uv.copy()
    if labels is None:
        labels, count = uvmetrics.uv_islands(md, uv)
    else:
        count = int(labels.max()) + 1 if len(labels) else 0
    area3d, area_uv, _, _ = uvmetrics.triangle_metrics(md, uv)
    tri_island = labels[md.tri_face]
    a3 = np.bincount(tri_island, weights=area3d, minlength=count)
    auv = np.bincount(tri_island, weights=np.abs(area_uv), minlength=count)
    current = tex_size * np.sqrt(auv / np.maximum(a3, 1e-30))
    factor = np.where((a3 > 0) & (current > 0), target / np.maximum(current, 1e-30), 1.0)
    loop_island = labels[md.loop_face]
    cnt = np.bincount(loop_island, minlength=count)
    cx = np.bincount(loop_island, weights=uv[:, 0], minlength=count) / np.maximum(cnt, 1)
    cy = np.bincount(loop_island, weights=uv[:, 1], minlength=count) / np.maximum(cnt, 1)
    centre = np.stack([cx, cy], axis=1)[loop_island]
    uv = centre + (uv - centre) * factor[loop_island, None]
    return uv


def needed_fraction(md, target, tex_size):
    """Share of the 0-1 UV square this mesh needs at ``target`` px/m (before packing gaps)."""
    return float(md.total_area * (target / float(tex_size)) ** 2)


def grid_islands(md, labels, count=None):
    """Islands made only of quads where every inner vertex joins four quads: Follow Active Quads can straighten
    these into perfect rectangles."""
    if count is None:
        count = int(labels.max()) + 1 if len(labels) else 0
    quad = md.face_total == 4
    all_quads = np.bincount(labels, weights=(~quad).astype(float), minlength=count) == 0
    face_count = np.bincount(labels, minlength=count)
    out = []
    loop_island = labels[md.loop_face]
    for i in np.nonzero(all_quads & (face_count >= 2))[0].tolist():
        loops = np.nonzero(loop_island == i)[0]
        verts, valence = np.unique(md.loop_vert[loops], return_counts=True)
        # Inner vertices of a quad grid touch 4 faces; border ones 1-2 (or 3 at concave corners).
        if (valence > 4).any():
            continue
        out.append(i)
    return out


def rectangle_for_quad(md, uv, face):
    """UVs that turn one quad into a rectangle with its real proportions, keeping its centre and rough rotation."""
    s = md.face_start[face]
    loops = np.arange(s, s + 4)
    p = md.co_w[md.loop_vert[loops]]
    q = uv[loops]
    w = 0.5 * (np.linalg.norm(p[1] - p[0]) + np.linalg.norm(p[3] - p[2]))
    h = 0.5 * (np.linalg.norm(p[2] - p[1]) + np.linalg.norm(p[0] - p[3]))
    uv_w = 0.5 * (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[3] - q[2]))
    uv_h = 0.5 * (np.linalg.norm(q[2] - q[1]) + np.linalg.norm(q[0] - q[3]))
    k = (uv_w + uv_h) / max(w + h, 1e-12)
    if k <= 0:
        k = 1.0
    w, h = w * k, h * k
    first = q[1] - q[0]
    ang = np.round(np.arctan2(first[1], first[0]) / (np.pi / 2)) * (np.pi / 2)
    corners = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]])
    # Keep the winding of the current UVs.
    if uvmetrics._tri_area(q[None, :3])[0] < 0:
        corners[:, 1] *= -1
    c, sn = np.cos(ang), np.sin(ang)
    rot = corners @ np.array([[c, sn], [-sn, c]])
    return loops, rot + q.mean(0)
