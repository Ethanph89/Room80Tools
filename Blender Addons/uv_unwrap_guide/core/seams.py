"""Seam suggestions.

Each suggestion is a *group* of edges with one plain-language reason. Groups are listed in priority order; a group
only "claims" the edges that no earlier accepted group already covers, so the counts the user sees are what that
group adds. The last two groups (cuts so every piece can lie flat, and cuts that reduce stretch) depend on what the
user accepted above them, so they are recomputed whenever a choice changes.
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from . import shapes, topology

HIDDEN_DIRECTIONS = {
    "DOWN": np.array([0.0, 0.0, -1.0]),
    "BACK": np.array([0.0, 1.0, 0.0]),
    "UP": np.array([0.0, 0.0, 1.0]),
    "FRONT": np.array([0.0, -1.0, 0.0]),
    "LEFT": np.array([-1.0, 0.0, 0.0]),
    "RIGHT": np.array([1.0, 0.0, 0.0]),
}
HIDDEN_WORDS = {"DOWN": "down", "BACK": "backwards", "UP": "up", "FRONT": "forwards", "LEFT": "left", "RIGHT": "right"}

# Radians of (1-ring smoothed) angle deficit above which a spot gets a stretch-relief cut.
SENSITIVITY = {"LOW": 1.3, "MEDIUM": 0.9, "HIGH": 0.6}

INDEPENDENT = ("existing", "uv_islands", "hard", "material", "shape", "hidden", "quality")
DEPENDENT = ("opening", "stretch")
ORDER = INDEPENDENT + DEPENDENT

GROUP_INFO = {
    "existing": (
        "Your existing seams",
        "Seams already marked on the mesh. Keep them unless you want to start fresh.",
        (0.80, 0.80, 0.80),
    ),
    "uv_islands": (
        "Current UV layout",
        "Where the mesh's current UV layout is cut (like Blender's Seams from Islands).",
        (0.65, 0.45, 0.95),
    ),
    "hard": (
        "Hard edges",
        "Sharp edges already split the mesh in a game, so seams here are free.",
        (1.00, 0.25, 0.20),
    ),
    "material": (
        "Material borders",
        "Each material is a separate surface in Godot, so seams here are free.",
        (1.00, 0.82, 0.10),
    ),
    "shape": (
        "Shape cuts",
        "Standard cuts for the shapes we recognised, placed on the hidden side.",
        (0.10, 0.85, 1.00),
    ),
    "hidden": (
        "Hidden areas",
        "Faces pointing {dirs} are rarely seen, so seams around them stay out of sight.",
        (0.35, 0.45, 1.00),
    ),
    "quality": (
        "Stretch fixes",
        "Short cuts the stretch check suggested, so stretched pieces can relax.",
        (1.00, 0.45, 0.85),
    ),
    "opening": (
        "Needed to lie flat",
        "Closed or tube-shaped pieces need a cut to flatten, like peeling an orange.",
        (1.00, 0.55, 0.00),
    ),
    "stretch": (
        "Less stretch",
        "Short cuts at pointy spots (box corners, cone tips) so they open up instead of stretching.",
        (0.30, 1.00, 0.35),
    ),
}


@dataclass
class Settings:
    hidden: list = field(default_factory=lambda: [("DOWN", HIDDEN_DIRECTIONS["DOWN"]), ("BACK", HIDDEN_DIRECTIONS["BACK"])])
    sensitivity: str = "MEDIUM"

    @classmethod
    def from_keys(cls, hidden_keys, sensitivity="MEDIUM"):
        order = [k for k in HIDDEN_DIRECTIONS if k in set(hidden_keys)]
        return cls([(k, HIDDEN_DIRECTIONS[k]) for k in order], sensitivity)

    def hidden_words(self):
        words = [HIDDEN_WORDS[k] for k, _ in self.hidden]
        if not words:
            return "away from the viewer"
        if len(words) == 1:
            return words[0]
        return ", ".join(words[:-1]) + " or " + words[-1]


@dataclass
class Group:
    gid: str
    mask: np.ndarray
    default_on: bool = True
    required: bool = False
    note: str = ""
    details: list = field(default_factory=list)
    reason: str = ""

    @property
    def label(self):
        return GROUP_INFO[self.gid][0]

    @property
    def color(self):
        return GROUP_INFO[self.gid][2]


@dataclass
class Resolution:
    claims: dict
    final: np.ndarray
    pieces: int
    not_flat: int
    dependent: dict


# --------------------------------------------------------------------------------------------------------- costs
def edge_costs(md, hard, hidden):
    """How much we'd rather *not* cut each edge: long, visible, smooth edges are expensive."""
    length = np.maximum(md.edge_len, 1e-6 * max(md.bbox_diag, 1e-6))
    if hidden:
        h = np.max(np.stack([np.clip(md.edge_normal @ d, 0.0, 1.0) for _, d in hidden]), axis=0)
    else:
        h = np.full(md.ne, 0.5)
    visibility = 1.0 + 3.0 * (1.0 - h)
    feature = np.ones(md.ne)
    feature[hard] *= 0.35
    feature[md.manifold & (md.dihedral > np.radians(40))] *= 0.6
    feature[md.manifold & ~md.convex & (md.dihedral > np.radians(10))] *= 0.7
    return length * visibility * feature


def _mask_bytes(mask):
    return bytearray(np.asarray(mask, bool).astype(np.uint8).tobytes())


# --------------------------------------------------------------------------------------------- independent groups
def group_existing(md):
    return Group("existing", md.seam & (md.edge_count > 0), default_on=True)


def group_uv_islands(md):
    mask = np.zeros(md.ne, bool)
    if md.uv is not None:
        mask = md.manifold & ~md.uv_continuous(md.uv)
    return Group("uv_islands", mask, default_on=False)


def group_hard(md, hard):
    mask = hard & md.manifold
    g = Group("hard", mask, default_on=True)
    if mask.any():
        f = md.edge_face[md.manifold & ~mask]
        labels, count = topology.connected_components(md.nf, f[:, 0], f[:, 1])
        sizes = np.bincount(labels, minlength=count)
        tiny = sizes <= 2
        # Shattered: lots of 1-2 face pieces covering a good share of the mesh, or many very small pieces.
        if (tiny.sum() > 8 and sizes[tiny].sum() > 0.3 * md.nf) or (count > 20 and md.nf / count < 6):
            g.default_on = False
            g.note = "Off: would make lots of tiny pieces"
    return g


def group_material(md):
    mask = np.zeros(md.ne, bool)
    m = md.manifold
    if m.any() and len(np.unique(md.material)) > 1:
        mask[m] = md.material[md.edge_face[m, 0]] != md.material[md.edge_face[m, 1]]
    return Group("material", mask, default_on=True)


def group_shape(md, parts, cost, settings):
    mask = np.zeros(md.ne, bool)
    details = []
    for part in parts:
        pm = shapes.shape_cuts(md, part, cost, settings.hidden)
        if pm.any():
            mask |= pm
            details.append(f"Part {part.index + 1} ({part.kind}): {part.cut_note}.")
    return Group("shape", mask, default_on=True, details=details)


def group_hidden(md, parts, settings):
    mask = np.zeros(md.ne, bool)
    details = []
    clean = True
    regions_found = 0
    f0 = np.maximum(md.edge_face[:, 0], 0)
    f1 = np.maximum(md.edge_face[:, 1], 0)
    for part in parts:
        if part.kind != "complex":
            continue
        in_part = np.zeros(md.nf, bool)
        in_part[part.faces] = True
        for key, d in settings.hidden:
            sel = np.zeros(md.nf, bool)
            sel[part.faces] = md.face_normal[part.faces] @ d > 0.7
            if not sel.any():
                continue
            join = md.manifold & sel[f0] & sel[f1]
            labels, count = topology.connected_components(md.nf, f0[join], f1[join])
            for c in np.unique(labels[sel]).tolist():
                comp = sel & (labels == c)
                area = md.face_area[comp].sum()
                if area < 0.03 * part.area or area > 0.5 * part.area:
                    continue
                border = md.manifold & in_part[f0] & in_part[f1] & (comp[f0] != comp[f1])
                if not border.any():
                    continue
                length = md.edge_len[border].sum()
                if length * length / max(area, 1e-12) > 40.0:
                    clean = False
                mask |= border
                regions_found += 1
                details.append(f"Part {part.index + 1}: {int(comp.sum())} faces pointing {HIDDEN_WORDS[key]}.")
    g = Group("hidden", mask, default_on=clean and 0 < regions_found <= 3, details=details)
    g.reason = GROUP_INFO["hidden"][1].format(dirs=settings.hidden_words())
    if mask.any() and not g.default_on:
        g.note = "Off: would make odd-shaped pieces"
    return g


# ----------------------------------------------------------------------------------------------- dependent groups
def _slit_ends(md, verts, hidden):
    x = md.co_w[verts]
    c = x.mean(0)
    if len(verts) > 2:
        w, v = np.linalg.eigh(np.cov((x - c).T))
        axis = v[:, -1]
    else:
        axis = np.array([0.0, 0.0, 1.0])
    p = (x - c) @ axis
    p = p / max(float(np.abs(p).max()), 1e-12)
    if hidden:
        h = np.max(np.stack([md.vert_normal[verts] @ d for _, d in hidden]), axis=0)
    else:
        h = np.zeros(len(verts))
    s = int(verts[np.argmax(-p + 0.6 * h)])
    t = int(verts[np.argmax(p + 0.6 * h)])
    if s == t:
        t = int(verts[np.argmax(np.linalg.norm(x - md.co_w[s], axis=1))])
    return s, t


def _cut_graph(md, allowed_mask, boundary_mask, cost):
    """Cuts that turn a piece with handles into a disk: complement of a max-cost spanning tree, pruned."""
    ids = np.nonzero(allowed_mask)[0]
    order = ids[np.argsort(-cost[ids], kind="stable")]
    parent = {}

    def find(x):
        root = x
        while parent.get(root, root) != root:
            root = parent[root]
        while parent.get(x, x) != root:
            parent[x], x = root, parent[x]
        return root

    in_tree = np.zeros(md.ne, bool)
    for e, (a, b) in zip(order.tolist(), md.edge_face[order].tolist()):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
            in_tree[e] = True
    graph = (allowed_mask & ~in_tree) | boundary_mask
    deg = np.bincount(md.edge_verts[graph].ravel(), minlength=md.nv)
    alive = graph.copy()
    adjacency = md.adjacency()
    queue = np.nonzero(deg == 1)[0].tolist()
    while queue:
        v = queue.pop()
        if deg[v] != 1:
            continue
        for u, e in adjacency[v]:
            if alive[e]:
                if boundary_mask[e]:
                    break
                alive[e] = False
                deg[v] -= 1
                deg[u] -= 1
                if deg[u] == 1:
                    queue.append(u)
                break
    return np.nonzero(alive & ~boundary_mask)[0].tolist()


def opening_cuts(md, base_cut, cost, settings, max_rounds=4):
    """Cuts that turn every piece into a topological disk, so it can be flattened."""
    cut = base_cut.copy()
    added = np.zeros(md.ne, bool)
    details = []
    adjacency = md.adjacency()
    cost_l = cost.tolist()
    f0 = np.maximum(md.edge_face[:, 0], 0)
    f1 = np.maximum(md.edge_face[:, 1], 0)
    has2 = md.edge_face[:, 1] >= 0
    for _ in range(max_rounds):
        topo = topology.region_topology(md, cut)
        bad = np.nonzero(~topo.is_disk())[0]
        if len(bad) == 0:
            break
        free = md.manifold & ~topo.full_cut
        reg0 = topo.face_region[f0]
        reg1 = np.where(has2, topo.face_region[f1], -1)
        loop_region = topo.face_region[md.loop_face]
        progress = False
        for r in bad.tolist():
            in_region = (reg0 == r) & (md.edge_count > 0)
            allowed_mask = free & in_region
            if not allowed_mask.any():
                continue
            nfaces = int(topo.faces[r])
            genus = int(topo.genus[r])
            nb = int(topo.boundaries[r])
            path = None
            if genus > 0:
                boundary_mask = topo.full_cut & (md.edge_count > 0) & ((reg0 == r) | (reg1 == r))
                path = _cut_graph(md, allowed_mask, boundary_mask, cost)
                why = "has a hole through it (like a handle or ring)"
            elif nb == 0:
                verts = np.unique(md.loop_vert[loop_region == r])
                s, t = _slit_ends(md, verts, settings.hidden)
                target = bytearray(md.nv)
                target[t] = 1
                path = topology.shortest_path(adjacency, [s], target, _mask_bytes(allowed_mask), cost_l)
                why = "is closed all round (like a ball or a sealed box)"
            elif nb >= 2:
                path = shapes.connect_loops(md, topo.boundary_loops(r), _mask_bytes(allowed_mask), cost)
                why = "is open at both ends, like a tube" if nb == 2 else f"has {nb} separate openings"
            if path:
                path = list(path)
                added[path] = True
                cut[path] = True
                progress = True
                details.append(f"A piece with {nfaces} face{'s' if nfaces != 1 else ''} {why}.")
        if not progress:
            break
    return added, details


def stretch_cuts(md, base_cut, cost, settings, max_per_piece=6, max_total=60):
    """Short cuts from pointy/saddle spots to the nearest existing cut."""
    mask = np.zeros(md.ne, bool)
    threshold = SENSITIVITY.get(settings.sensitivity, SENSITIVITY["MEDIUM"])
    full = np.asarray(base_cut, bool) | ~md.manifold
    used = md.edge_count > 0
    on_cut = np.zeros(md.nv, bool)
    on_cut[md.edge_verts[full & used].ravel()] = True
    interior = md.vert_has_face & ~on_cut
    k = np.where(interior, md.vertex_deficit(), 0.0)
    inner = md.edge_verts[used & ~full]
    ks = k.copy()
    np.add.at(ks, inner[:, 0], k[inner[:, 1]])
    np.add.at(ks, inner[:, 1], k[inner[:, 0]])
    cand = np.nonzero(interior & (np.abs(ks) > threshold))[0]
    if len(cand) == 0:
        return mask, []
    cand = cand[np.argsort(-np.abs(ks[cand]), kind="stable")]

    topo = topology.region_topology(md, base_cut)
    vreg = np.zeros(md.nv, np.int64)
    vreg[md.loop_vert] = topo.face_region[md.loop_face]
    adjacency = md.adjacency()
    allowed = _mask_bytes(md.manifold & ~full)
    target = _mask_bytes(on_cut)
    cost_l = cost.tolist()
    relieved = np.zeros(md.nv, bool)
    per_piece = Counter()
    total = 0
    for v in cand.tolist():
        if total >= max_total:
            break
        if relieved[v] or target[v]:
            continue
        r = int(vreg[v])
        if per_piece[r] >= max_per_piece:
            continue
        path = topology.shortest_path(adjacency, [v], target, allowed, cost_l)
        if not path:
            continue
        ring = {v}
        for e in path:
            mask[e] = True
            allowed[e] = 0
            a, b = md.edge_verts[e].tolist()
            target[a] = 1
            target[b] = 1
            ring.update((a, b))
        frontier = set(ring)
        for _ in range(2):
            nxt = set()
            for x in frontier:
                nxt.update(u for u, _e in adjacency[x])
            ring |= nxt
            frontier = nxt
        relieved[list(ring)] = True
        per_piece[r] += 1
        total += 1
    details = []
    if total:
        details.append(f"{total} pointy or strongly curved spot{'s' if total != 1 else ''} "
                       f"get{'s' if total == 1 else ''} a short cut.")
    return mask, details


# -------------------------------------------------------------------------------------------------------- planner
class SeamPlanner:
    """Holds every suggestion for one mesh and resolves them against the user's accept/reject choices."""

    def __init__(self, md, hard, settings=None):
        self.md = md
        self.hard = np.asarray(hard, bool)
        self.parts = shapes.find_parts(md)
        self.quality = Group("quality", np.zeros(md.ne, bool), default_on=True)
        self._dep_cache = {}
        self.update_settings(settings or Settings())

    def update_settings(self, settings):
        md = self.md
        self.settings = settings
        self.cost = edge_costs(md, self.hard, settings.hidden)
        self.groups = {
            "existing": group_existing(md),
            "uv_islands": group_uv_islands(md),
            "hard": group_hard(md, self.hard),
            "material": group_material(md),
            "shape": group_shape(md, self.parts, self.cost, settings),
            "hidden": group_hidden(md, self.parts, settings),
            "quality": self.quality,
        }
        for gid, g in self.groups.items():
            if not g.reason:
                g.reason = GROUP_INFO[gid][1]
        self._dep_cache = {}

    def set_quality_cuts(self, mask, details):
        self.quality.mask = np.asarray(mask, bool) & (self.md.edge_count > 0)
        self.quality.details = list(details)
        self._dep_cache = {}

    def resolve(self, accept):
        md = self.md
        claims = {}
        claimed = np.zeros(md.ne, bool)
        for gid in INDEPENDENT:
            g = self.groups[gid]
            claims[gid] = g.mask & ~claimed
            if accept.get(gid, g.default_on):
                claimed |= g.mask
        key = (claimed.tobytes(), bool(accept.get("opening", True)), self.settings.sensitivity)
        if key not in self._dep_cache:
            if len(self._dep_cache) > 32:
                self._dep_cache.clear()
            open_mask, open_details = opening_cuts(md, claimed, self.cost, self.settings)
            base = claimed | open_mask if accept.get("opening", True) else claimed
            stretch_mask, stretch_details = stretch_cuts(md, base, self.cost, self.settings)
            self._dep_cache[key] = (
                Group("opening", open_mask, default_on=True, required=True, details=open_details,
                      reason=GROUP_INFO["opening"][1]),
                Group("stretch", stretch_mask, default_on=True, details=stretch_details,
                      reason=GROUP_INFO["stretch"][1]),
            )
        opening, stretch = self._dep_cache[key]
        dependent = {"opening": opening, "stretch": stretch}
        for gid in DEPENDENT:
            g = dependent[gid]
            claims[gid] = g.mask & ~claimed
            if accept.get(gid, g.default_on):
                claimed |= g.mask
        topo = topology.region_topology(md, claimed)
        not_flat = int((~topo.is_disk()).sum())
        return Resolution(claims, claimed & (md.edge_count > 0), topo.count, not_flat, dependent)

    def group(self, gid, resolution=None):
        if gid in self.groups:
            return self.groups[gid]
        if resolution is not None:
            return resolution.dependent[gid]
        return None
