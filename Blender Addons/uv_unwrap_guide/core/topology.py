"""Graph helpers: connected components, the topology of the pieces a set of cuts produces, and shortest paths."""

import heapq
from dataclasses import dataclass, field

import numpy as np

INF = float("inf")


def connected_components(n, a, b):
    """Label the connected components of an undirected graph with ``n`` nodes and edges ``(a[i], b[i])``.

    Vectorised hook-and-jump union-find, fast enough for meshes with hundreds of thousands of elements.
    Returns ``(labels, count)`` with labels in ``0..count-1``.
    """
    parent = np.arange(n, dtype=np.int64)
    if n == 0:
        return parent, 0
    a = np.asarray(a, np.int64)
    b = np.asarray(b, np.int64)
    if len(a):
        while True:
            pa = parent[a]
            pb = parent[b]
            diff = pa != pb
            if not diff.any():
                break
            pa = pa[diff]
            pb = pb[diff]
            np.minimum.at(parent, np.maximum(pa, pb), np.minimum(pa, pb))
            while True:
                pp = parent[parent]
                if np.array_equal(pp, parent):
                    break
                parent = pp
    uniq, labels = np.unique(parent, return_inverse=True)
    return labels.astype(np.int64), len(uniq)


@dataclass
class Topology:
    """The pieces (regions) a mesh falls into when cut along ``cut`` edges, and what shape each piece is."""

    face_region: np.ndarray            # region index per face
    count: int
    faces: np.ndarray                  # F per region
    edges: np.ndarray                  # E per region (cut edges count once per side)
    verts: np.ndarray                  # V per region (vertices split by cuts count once per side)
    boundaries: np.ndarray             # number of boundary loops per region
    corner_group: np.ndarray           # per loop: which split vertex it belongs to
    group_vert: np.ndarray             # mesh vertex of every split vertex
    group_region: np.ndarray           # region of every split vertex
    boundary_comp: np.ndarray          # per split vertex: boundary loop id, -1 if not on a boundary
    boundary_region: np.ndarray        # per boundary loop id: region
    full_cut: np.ndarray = field(repr=False, default=None)

    @property
    def euler(self):
        return self.verts - self.edges + self.faces

    @property
    def genus(self):
        return np.maximum(0, (2 - self.euler - self.boundaries) // 2)

    def is_disk(self):
        return (self.euler == 1) & (self.boundaries == 1)

    def boundary_loops(self, region):
        """Mesh vertex sets of every boundary loop of one region."""
        loops = []
        ids = np.nonzero(self.boundary_region == region)[0]
        for c in ids.tolist():
            groups = np.nonzero(self.boundary_comp == c)[0]
            loops.append(np.unique(self.group_vert[groups]))
        return loops


def region_topology(md, cut):
    """Work out the pieces the mesh would unwrap into if cut along ``cut`` (plus open borders and non-manifold edges).

    A piece can be flattened without tearing only if it is a topological disk: Euler characteristic 1 and exactly one
    boundary loop. Closed shells have no boundary, tubes have two, and handles lower the Euler characteristic.
    """
    full_cut = np.asarray(cut, bool) | ~md.manifold
    join = md.manifold & ~full_cut
    f = md.edge_face[join]
    labels, count = connected_components(md.nf, f[:, 0], f[:, 1])

    faces = np.bincount(labels, minlength=count)
    e_inside = np.bincount(labels[md.edge_face[join, 0]], minlength=count)
    side_loops = np.nonzero(full_cut[md.loop_edge])[0]
    e_sides = np.bincount(labels[md.loop_face[side_loops]], minlength=count)
    edges = e_inside + e_sides

    ca, cb, _ = md.corner_pairs(join)
    corner_group, ngroups = connected_components(md.nl, ca, cb)
    group_region = np.zeros(ngroups, np.int64)
    group_region[corner_group] = labels[md.loop_face]
    group_vert = np.zeros(ngroups, np.int64)
    group_vert[corner_group] = md.loop_vert
    verts = np.bincount(group_region, minlength=count)

    ga = corner_group[side_loops]
    gb = corner_group[md.loop_next[side_loops]]
    blab, nb = connected_components(ngroups, ga, gb)
    on_boundary = np.zeros(ngroups, bool)
    on_boundary[ga] = True
    on_boundary[gb] = True
    comp_ids, boundary_comp_compact = np.unique(blab[on_boundary], return_inverse=True)
    boundary_comp = np.full(ngroups, -1, np.int64)
    boundary_comp[on_boundary] = boundary_comp_compact
    boundary_region = np.zeros(len(comp_ids), np.int64)
    boundary_region[boundary_comp[on_boundary]] = group_region[on_boundary]
    boundaries = np.bincount(boundary_region, minlength=count) if len(comp_ids) else np.zeros(count, np.int64)

    return Topology(labels, count, faces, edges, verts, boundaries, corner_group, group_vert, group_region,
                    boundary_comp, boundary_region, full_cut)


def shortest_path(adjacency, sources, is_target, allowed, cost):
    """Cheapest edge path from any source vertex to the nearest target vertex.

    ``allowed`` and ``cost`` are indexable per edge, ``is_target`` per vertex. Returns a list of edge indices, or
    ``None`` if no target can be reached.
    """
    dist = {}
    prev = {}
    heap = []
    src = set(sources)
    for s in src:
        dist[s] = 0.0
        heap.append((0.0, s))
    heapq.heapify(heap)
    while heap:
        d, v = heapq.heappop(heap)
        if d > dist.get(v, INF):
            continue
        if is_target[v] and v not in src:
            path = []
            while v in prev:
                e, u = prev[v]
                path.append(e)
                v = u
            return path
        for u, e in adjacency[v]:
            if not allowed[e]:
                continue
            nd = d + cost[e]
            if nd < dist.get(u, INF):
                dist[u] = nd
                prev[u] = (e, v)
                heapq.heappush(heap, (nd, u))
    return None


def edge_components(md, mask):
    """Group the edges in ``mask`` into connected chains/loops. Returns a list of vertex-index arrays."""
    ids = np.nonzero(mask)[0]
    if len(ids) == 0:
        return []
    ev = md.edge_verts[ids]
    labels, count = connected_components(md.nv, ev[:, 0], ev[:, 1])
    verts = np.unique(ev.ravel())
    out = []
    lab = labels[verts]
    for c in np.unique(lab).tolist():
        out.append(verts[lab == c])
    return out
