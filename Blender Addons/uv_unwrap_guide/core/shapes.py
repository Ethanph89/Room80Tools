"""Recognise simple shapes (flat panels, boxes, cylinders, balls) and suggest the standard cuts for them."""

from dataclasses import dataclass, field

import numpy as np

from . import topology

UP = np.array([0.0, 0.0, 1.0])

SIDE_NAMES = (
    (np.array([0.0, 1.0, 0.0]), "back"),
    (np.array([0.0, -1.0, 0.0]), "front"),
    (np.array([-1.0, 0.0, 0.0]), "left"),
    (np.array([1.0, 0.0, 0.0]), "right"),
    (np.array([0.0, 0.0, -1.0]), "bottom"),
    (np.array([0.0, 0.0, 1.0]), "top"),
)


def side_name(direction):
    d = np.asarray(direction, float)
    if np.linalg.norm(d) < 1e-9:
        return "side"
    return max(SIDE_NAMES, key=lambda s: float(s[0] @ d))[1]


@dataclass
class Part:
    """One connected piece of the mesh (faces connected through shared edges)."""

    index: int
    faces: np.ndarray
    verts: np.ndarray
    area: float
    kind: str = "complex"           # flat, curved, box, cylinder, sphere, complex
    caps: int = 0
    axis: np.ndarray = None
    frame: np.ndarray = None
    long: bool = False
    upright: bool = False
    closed: bool = False
    holes: int = 0
    cut_mask: np.ndarray = field(default=None, repr=False)
    cut_note: str = ""

    def describe(self):
        """A few words, e.g. 'a cylinder with two caps, upright'."""
        if self.kind == "flat":
            text = "a flat panel"
        elif self.kind == "curved":
            text = "a curved panel"
        elif self.kind == "box":
            text = "a long box (plank or beam)" if self.long else "a box"
        elif self.kind == "cylinder":
            if self.caps == 2:
                text = "a cylinder with two caps"
            elif self.caps == 1:
                text = "a cup shape (one closed end)"
            else:
                text = "an open tube"
            if self.upright:
                text += ", upright"
            elif self.axis is not None and abs(float(self.axis @ UP)) < 0.3:
                text += ", lying down"
        elif self.kind == "sphere":
            text = "a ball shape"
        else:
            text = "a complex shape"
            if self.holes:
                text += f" with {self.holes} hole{'s' if self.holes > 1 else ''} (like a handle)"
        return text

    @property
    def icon(self):
        return {
            "flat": "MESH_PLANE",
            "curved": "MESH_PLANE",
            "box": "MESH_CUBE",
            "cylinder": "MESH_CYLINDER",
            "sphere": "MESH_UVSPHERE",
        }.get(self.kind, "MESH_MONKEY")


def find_parts(md):
    """Split the mesh into connected parts and classify each one."""
    pairs = md.loop_pairs
    labels, count = topology.connected_components(md.nf, md.loop_face[pairs[:, 0]], md.loop_face[pairs[:, 1]])
    order = np.argsort(labels, kind="stable")
    bounds = np.searchsorted(labels[order], np.arange(count + 1))
    loop_label = labels[md.loop_face]
    loop_order = np.argsort(loop_label, kind="stable")
    loop_bounds = np.searchsorted(loop_label[loop_order], np.arange(count + 1))
    topo = topology.region_topology(md, np.zeros(md.ne, bool))
    parts = []
    for i in range(count):
        faces = order[bounds[i]:bounds[i + 1]]
        verts = np.unique(md.loop_vert[loop_order[loop_bounds[i]:loop_bounds[i + 1]]])
        part = Part(index=i, faces=faces, verts=verts, area=float(md.face_area[faces].sum()))
        regions = np.unique(topo.face_region[faces])
        part.closed = bool((topo.boundaries[regions] == 0).all())
        part.holes = int(topo.genus[regions].sum())
        classify(md, part)
        parts.append(part)
    parts.sort(key=lambda p: -p.area)
    for i, p in enumerate(parts):
        p.index = i
    return parts


def classify(md, part):
    faces = part.faces
    n = md.face_normal[faces]
    a = md.face_area[faces]
    total = a.sum()
    if total <= 1e-12 or len(faces) == 0:
        part.kind = "complex"
        return part

    mean = (n * a[:, None]).sum(0) / total
    if np.linalg.norm(mean) > 0.985:
        part.kind = "flat"
        return part

    if _try_box(md, part, n, a, total):
        return part

    m = np.einsum("i,ij,ik->jk", a, n, n) / total
    w, v = np.linalg.eigh(m)
    axis = v[:, 0]
    t = n @ axis
    side = np.abs(t) < 0.35
    cap = np.abs(t) > 0.9
    side_frac = a[side].sum() / total
    cap_frac = a[cap].sum() / total
    full_wrap = False
    if side.sum() >= 3:
        e1 = np.cross(axis, UP if abs(axis @ UP) < 0.9 else np.array([1.0, 0.0, 0.0]))
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(axis, e1)
        ang = np.sort(np.arctan2(n[side] @ e2, n[side] @ e1))
        gaps = np.diff(np.concatenate([ang, [ang[0] + 2 * np.pi]]))
        full_wrap = gaps.max() < np.radians(100)

    if side_frac > 0.2 and side_frac + cap_frac > 0.85:
        if full_wrap:
            part.kind = "cylinder"
            part.caps = int(a[t > 0.9].sum() > 0.01 * total) + int(a[t < -0.9].sum() > 0.01 * total)
            if axis @ UP < 0:
                axis = -axis
            part.axis = axis
            part.upright = abs(float(axis @ UP)) > 0.9
            return part
        if cap_frac < 0.05 and not part.closed:
            part.kind = "curved"
            return part

    if w[0] > 0.2 and part.closed and _is_ball(md, faces, n, a, total):
        part.kind = "sphere"
        return part
    part.kind = "complex"
    return part


def _is_ball(md, faces, n, a, total):
    """Every face points away from the centre, sits at about the same distance from it, and there are no sharp
    creases (which rules out cones and capsules with flat ends)."""
    in_part = np.zeros(md.nf, bool)
    in_part[faces] = True
    edges = md.manifold & in_part[np.maximum(md.edge_face[:, 0], 0)]
    if edges.any() and md.dihedral[edges].max() > np.radians(40):
        return False
    centers = md.face_center[faces]
    c = (centers * a[:, None]).sum(0) / total
    r = centers - c
    rn = np.linalg.norm(r, axis=1)
    if rn.max() <= 1e-12:
        return False
    radial = (n * (r / np.maximum(rn, 1e-12)[:, None])).sum(1)
    radial_mean = float((radial * a).sum() / total)
    mean_r = float((rn * a).sum() / total)
    spread = float(np.sqrt(((rn - mean_r) ** 2 * a).sum() / total)) / max(mean_r, 1e-12)
    return radial_mean > 0.95 and spread < 0.2


def _try_box(md, part, n, a, total):
    faces = part.faces
    i = int(np.argmax(a))
    u1 = n[i]
    perp = np.abs(n @ u1) < 0.1
    if not perp.any():
        return False
    j = int(np.argmax(np.where(perp, a, -1.0)))
    u2 = n[j] - (n[j] @ u1) * u1
    if np.linalg.norm(u2) < 1e-6:
        return False
    u2 /= np.linalg.norm(u2)
    u3 = np.cross(u1, u2)
    frame = np.stack([u1, u2, u3])
    d = n @ frame.T
    aligned = (np.abs(d) > 0.98).any(1)
    if a[aligned].sum() / total < 0.7:
        return False
    proj = md.co_w[part.verts] @ frame.T
    extents = proj.max(0) - proj.min(0)
    tol = 0.02 * max(float(extents.max()), 1e-9)
    present = 0
    centers = md.face_center[faces]
    for k in range(3):
        for s in (1.0, -1.0):
            sel = d[:, k] * s > 0.98
            if a[sel].sum() > 0.005 * total:
                present += 1
                off = centers[sel] @ frame[k]
                if off.max() - off.min() > tol:
                    return False
    if present < 5:
        return False

    part.kind = "box"
    part.frame = frame
    order = np.argsort(-extents)
    if extents[order[0]] > 1.6 * extents[order[1]]:
        axis = frame[order[0]]
        part.long = True
    else:
        axis = frame[int(np.argmax(np.abs(frame @ UP)))]
    if axis @ UP < 0:
        axis = -axis
    part.axis = axis
    part.upright = abs(float(axis @ UP)) > 0.9
    return True


# ------------------------------------------------------------------------------------------------------- cuts
def connect_loops(md, loops, allowed, cost):
    """Join boundary loops with cheapest paths until they form one. Returns the edges used (list)."""
    if len(loops) < 2:
        return []
    adjacency = md.adjacency()
    allowed = allowed.tolist() if hasattr(allowed, "tolist") else allowed
    cost_l = cost.tolist() if hasattr(cost, "tolist") else cost
    loop_of = np.full(md.nv, -1, np.int64)
    for i, verts in enumerate(loops):
        loop_of[verts] = i
    merged = set(loops[0].tolist())
    remaining = set(range(1, len(loops)))
    used = []
    while remaining:
        is_target = np.zeros(md.nv, bool)
        for i in remaining:
            is_target[loops[i]] = True
        is_target[list(merged)] = False
        path = topology.shortest_path(adjacency, list(merged), is_target, allowed, cost_l)
        if not path:
            break
        used.extend(path)
        for e in path:
            allowed[e] = False
            merged.update(md.edge_verts[e].tolist())
        reached = {int(loop_of[v]) for v in merged if loop_of[v] in remaining}
        if not reached:
            break
        for i in reached:
            remaining.discard(i)
            merged.update(loops[i].tolist())
    return used


def shape_cuts(md, part, cost, hidden_dirs):
    """The standard cuts for a recognised shape. Sets ``part.cut_mask`` and ``part.cut_note``."""
    mask = np.zeros(md.ne, bool)
    part.cut_mask = mask
    if part.kind not in ("box", "cylinder", "sphere"):
        return mask

    in_part = np.zeros(md.nf, bool)
    in_part[part.faces] = True
    f0 = md.edge_face[:, 0]
    f1 = md.edge_face[:, 1]
    both = md.manifold & in_part[np.maximum(f0, 0)] & in_part[np.maximum(f1, 0)]

    if part.kind == "sphere":
        d = UP
        names = [k for k, _ in hidden_dirs]
        if hidden_dirs and not ("DOWN" in names or "UP" in names):
            d = hidden_dirs[0][1]
        centre = (md.face_center[part.faces] * md.face_area[part.faces, None]).sum(0) / max(part.area, 1e-12)
        upper = np.zeros(md.nf, bool)
        upper[part.faces] = (md.face_center[part.faces] - centre) @ d > 0
        ring = both & (upper[np.maximum(f0, 0)] != upper[np.maximum(f1, 0)])
        mask |= ring
        part.cut_note = "a ring around the middle, so it opens as two halves (balls always stretch a little)"
        return mask

    axis = part.axis
    is_cap = np.zeros(md.nf, bool)
    is_cap[part.faces] = np.abs(md.face_normal[part.faces] @ axis) > 0.7
    ring = both & (is_cap[np.maximum(f0, 0)] != is_cap[np.maximum(f1, 0)])
    side_face = in_part & ~is_cap
    open_end = (md.boundary | md.nonmanifold) & side_face[np.maximum(f0, 0)]
    ends = topology.edge_components(md, ring | open_end)
    allowed = both & side_face[np.maximum(f0, 0)] & side_face[np.maximum(f1, 0)]
    path = connect_loops(md, ends, allowed.copy(), cost)
    mask |= ring
    mask[path] = True

    caps = len(topology.edge_components(md, ring))
    bits = []
    if caps:
        bits.append("rings around the ends" if part.kind == "box" else
                    ("rings around both caps" if caps >= 2 else "a ring around the cap"))
    if path:
        side = side_name(md.edge_normal[path].mean(0))
        if part.kind == "box":
            bits.append(f"one cut down a corner on the {side} so the sides stay together as one strip")
        else:
            bits.append(f"one straight seam down the {side} side")
    part.cut_note = " and ".join(bits)
    return mask
