"""A numpy snapshot of a Blender mesh.

Everything the guide needs to reason about a mesh (topology, normals, areas, seams, UVs) is read once with
``foreach_get`` and kept as numpy arrays, so the analysis stays fast on typical game meshes. Nothing here changes
the mesh.
"""

import numpy as np

EPS = 1e-12


def _read(collection, attr, count, dtype, width=1):
    arr = np.empty(count * width, dtype=dtype)
    if count:
        collection.foreach_get(attr, arr)
    return arr.reshape(-1, width) if width > 1 else arr


def _normalize(v):
    n = np.linalg.norm(v, axis=-1)
    out = v / np.maximum(n, EPS)[..., None]
    return out, n


class MeshData:
    """Topology and geometry of one mesh, in object space (``co``) and world space (``co_w``)."""

    def __init__(self, mesh, matrix_world=None, corner_normals=None, uv_index=None):
        me = mesh
        self.nv = nv = len(me.vertices)
        self.ne = ne = len(me.edges)
        self.nf = nf = len(me.polygons)
        self.nl = nl = len(me.loops)

        self.co = _read(me.vertices, "co", nv, np.float32, 3).astype(np.float64)
        m = np.eye(4) if matrix_world is None else np.array(matrix_world, dtype=np.float64)
        self.matrix = m
        self.co_w = self.co @ m[:3, :3].T + m[:3, 3]

        self.edge_verts = _read(me.edges, "vertices", ne, np.int32, 2).astype(np.int64).reshape(-1, 2)
        self.loop_vert = _read(me.loops, "vertex_index", nl, np.int32).astype(np.int64)
        self.loop_edge = _read(me.loops, "edge_index", nl, np.int32).astype(np.int64)
        self.face_start = _read(me.polygons, "loop_start", nf, np.int32).astype(np.int64)
        self.face_total = _read(me.polygons, "loop_total", nf, np.int32).astype(np.int64)
        self.material = _read(me.polygons, "material_index", nf, np.int32).astype(np.int64)
        self.sharp_face = ~_read(me.polygons, "use_smooth", nf, bool)
        self.edge_sharp = _read(me.edges, "use_edge_sharp", ne, bool)
        self.seam = _read(me.edges, "use_seam", ne, bool)

        self.uv_names = [layer.name for layer in me.uv_layers]
        self.uv = None
        if len(me.uv_layers):
            if uv_index is None:
                uv_index = 0
            uv_index = min(max(uv_index, 0), len(me.uv_layers) - 1)
            self.uv = _read(me.uv_layers[uv_index].data, "uv", nl, np.float32, 2).astype(np.float64).reshape(-1, 2)
        self.uv_index = uv_index

        if corner_normals is None and nl:
            try:
                corner_normals = _read(me.corner_normals, "vector", nl, np.float32, 3).astype(np.float64)
            except (AttributeError, RuntimeError):
                corner_normals = None
        self.corner_normals = None if corner_normals is None else np.asarray(corner_normals, np.float64).reshape(-1, 3)

        try:
            me.calc_loop_triangles()
        except AttributeError:
            pass
        nt = len(me.loop_triangles)
        self.tris = _read(me.loop_triangles, "loops", nt, np.int32, 3).astype(np.int64).reshape(-1, 3)
        self.tri_face = _read(me.loop_triangles, "polygon_index", nt, np.int32).astype(np.int64)

        self._adjacency = None
        self._derive()

    # ------------------------------------------------------------------------------------------------ derived data
    def _derive(self):
        nv, ne, nf, nl = self.nv, self.ne, self.nf, self.nl
        lv = self.loop_vert

        self.loop_face = np.repeat(np.arange(nf), self.face_total)
        idx = np.arange(nl)
        last = self.face_start + self.face_total - 1
        nxt = idx + 1
        prv = idx - 1
        if nf:
            nxt[last] = self.face_start
            prv[self.face_start] = last
        self.loop_next = nxt
        self.loop_prev = prv

        # Face normals, areas and centres (Newell's method, so n-gons work).
        def face_vectors(co):
            if nf == 0:
                return np.zeros((0, 3)), np.zeros(0), np.zeros((0, 3))
            p = co[lv]
            q = co[lv[nxt]]
            area_vec = 0.5 * np.add.reduceat(np.cross(p, q), self.face_start, axis=0)
            normal, area = _normalize(area_vec)
            center = np.add.reduceat(p, self.face_start, axis=0) / self.face_total[:, None]
            return normal, area, center

        self.face_normal, self.face_area, self.face_center = face_vectors(self.co_w)
        face_normal_local, face_area_local, _ = face_vectors(self.co)
        self.face_area_local = face_area_local

        # Vertex normals (area weighted), world and object space.
        vn = np.zeros((nv, 3))
        if nl:
            np.add.at(vn, lv, self.face_normal[self.loop_face] * self.face_area[self.loop_face, None])
        self.vert_normal, _ = _normalize(vn)
        vnl = np.zeros((nv, 3))
        if nl:
            np.add.at(vnl, lv, face_normal_local[self.loop_face] * face_area_local[self.loop_face, None])
        self.vert_normal_local, _ = _normalize(vnl)
        self.vert_has_face = np.bincount(lv, minlength=nv) > 0 if nl else np.zeros(nv, bool)

        # Edge -> loops/faces. The first two loops of every edge are kept; more than two means non-manifold.
        cnt = np.bincount(self.loop_edge, minlength=ne) if nl else np.zeros(ne, np.int64)
        order = np.argsort(self.loop_edge, kind="stable")
        starts = np.concatenate(([0], np.cumsum(cnt)[:-1])) if ne else np.zeros(0, np.int64)
        el = np.full((ne, 2), -1, np.int64)
        has1 = cnt >= 1
        has2 = cnt >= 2
        el[has1, 0] = order[starts[has1]]
        el[has2, 1] = order[starts[has2] + 1]
        self.edge_count = cnt
        self.edge_loop = el
        self.edge_face = np.where(el >= 0, self.loop_face[np.maximum(el, 0)] if nl else -1, -1)
        self.manifold = cnt == 2
        self.boundary = cnt == 1
        self.nonmanifold = cnt > 2
        # Consecutive loops sharing an edge (covers non-manifold fans too): used to find connected parts.
        if nl > 1:
            same = self.loop_edge[order[1:]] == self.loop_edge[order[:-1]]
            self.loop_pairs = np.stack([order[:-1][same], order[1:][same]], axis=1)
        else:
            self.loop_pairs = np.zeros((0, 2), np.int64)

        ev = self.edge_verts
        self.edge_len = np.linalg.norm(self.co_w[ev[:, 0]] - self.co_w[ev[:, 1]], axis=1) if ne else np.zeros(0)

        f0 = self.edge_face[:, 0]
        f1 = self.edge_face[:, 1]
        en = np.zeros((ne, 3))
        en[has1] += self.face_normal[f0[has1]]
        en[has2] += self.face_normal[f1[has2]]
        self.edge_normal, _ = _normalize(en)

        # Dihedral angle and convexity of manifold edges.
        self.dihedral = np.zeros(ne)
        self.convex = np.ones(ne, bool)
        m = self.manifold
        if m.any():
            n0 = self.face_normal[f0[m]]
            n1 = self.face_normal[f1[m]]
            self.dihedral[m] = np.arccos(np.clip((n0 * n1).sum(1), -1.0, 1.0))
            d = ((self.face_center[f1[m]] - self.face_center[f0[m]]) * n0).sum(1)
            self.convex[m] = d <= 1e-9

        # Interior corner angles (for curvature).
        if nl:
            p = self.co_w[lv]
            a = self.co_w[lv[prv]] - p
            b = self.co_w[lv[nxt]] - p
            self.corner_angle = np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), (a * b).sum(1))
        else:
            self.corner_angle = np.zeros(0)

        self.bbox_diag = float(np.linalg.norm(self.co.max(0) - self.co.min(0))) if nv else 0.0
        self.total_area = float(self.face_area.sum())

    # -------------------------------------------------------------------------------------------------- helpers
    def corner_pairs(self, edge_mask):
        """For each manifold edge in ``edge_mask``, the two pairs of corners (loops) that meet across it.

        Returns two arrays (a, b): corner a[i] in one face and corner b[i] in the other face sit on the same vertex.
        """
        ids = np.nonzero(edge_mask & self.manifold)[0]
        l1 = self.edge_loop[ids, 0]
        l2 = self.edge_loop[ids, 1]
        nx = self.loop_next
        same = self.loop_vert[l2] == self.loop_vert[l1]
        c2a = np.where(same, l2, nx[l2])
        c2b = np.where(same, nx[l2], l2)
        return np.concatenate([l1, nx[l1]]), np.concatenate([c2a, c2b]), ids

    def hard_edges(self, cos_threshold=0.9995):
        """Edges where the shading normals are split: the game engine duplicates vertices along them."""
        hard = np.zeros(self.ne, bool)
        m = self.manifold
        if not m.any():
            return hard
        if self.corner_normals is not None and len(self.corner_normals) == self.nl:
            a, b, ids = self.corner_pairs(m)
            k = len(ids)
            cn = self.corner_normals
            dots = (cn[a] * cn[b]).sum(1)
            split = (dots[:k] < cos_threshold) | (dots[k:] < cos_threshold)
            hard[ids] = split
        else:
            f0 = self.edge_face[m, 0]
            f1 = self.edge_face[m, 1]
            hard[m] = self.sharp_face[f0] | self.sharp_face[f1]
        hard |= self.edge_sharp & m
        return hard

    def uv_continuous(self, uv, tol=1e-5):
        """Manifold edges whose UVs match on both sides (the edge is inside a UV island)."""
        out = np.zeros(self.ne, bool)
        if uv is None:
            return out
        a, b, ids = self.corner_pairs(self.manifold)
        k = len(ids)
        d = np.abs(uv[a] - uv[b]).max(1)
        out[ids] = (d[:k] < tol) & (d[k:] < tol)
        return out

    def adjacency(self):
        """Vertex adjacency lists ``[[(neighbour, edge), ...], ...]`` for path finding (cached)."""
        if self._adjacency is None:
            adj = [[] for _ in range(self.nv)]
            used = np.nonzero(self.edge_count > 0)[0]
            for e, (a, b) in zip(used.tolist(), self.edge_verts[used].tolist()):
                adj[a].append((b, e))
                adj[b].append((a, e))
            self._adjacency = adj
        return self._adjacency

    def vertex_deficit(self):
        """Angle deficit (2*pi minus the corner angles) per vertex: how 'pointy' the surface is there."""
        total = np.bincount(self.loop_vert, weights=self.corner_angle, minlength=self.nv) if self.nl else np.zeros(self.nv)
        return 2.0 * np.pi - total

    def signature(self):
        return (self.nv, self.ne, self.nf, self.nl)
