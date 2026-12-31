# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-way merge of small meshes edited on separate parts of the surface.

No persistent IDs are written to the file. On an unchanged topology the array
index identifies a vertex. Across a topology edit, require a unique, exact
position match for every retained point. Never guess by distance.
"""

import numpy as np

from . import mesh

_LIMIT = (100_000, 200_000, 100_000, 400_000)
_LAYER_LIMIT = 32 * 1024**2


def _check_size(counts, layout):
    mesh._topology_bytes(counts)
    if any(n > limit for n, limit in zip(counts, _LIMIT)):
        raise ValueError("Topology merge exceeds edit mesh limits")
    if len(layout) > 64 or sum(mesh._attr_layout(counts, *spec)[-1]
                               for spec in layout.values()) > _LAYER_LIMIT:
        raise ValueError("Topology merge exceeds attribute limits")


def _layout(state):
    if state.get("shape_layout") != []:
        raise ValueError("Shape key layout requires exclusive topology changes")
    topology = state["topology"]
    if set(topology) != {"counts", "data"}:
        raise ValueError("Unrecognized mesh topology")
    counts = topology["counts"]
    _check_size(counts, {})
    blocks = {f"p:{n // mesh.CHUNK}" for n in range(0, counts[0], mesh.CHUNK)}
    result = {}
    for name, value in state.items():
        if name.startswith("a:"):
            domain, kind, _ = value
            if not mesh._supported(name[2:], domain, kind):
                raise ValueError("Unsupported attribute")
            result[name] = (domain, kind)
        elif name not in ("topology", "shape_layout") and name not in blocks:
            raise ValueError("Unrecognized mesh data")
    return result


def _edge(a, b):
    return (a, b) if a < b else (b, a)


def _corners(faces):
    return {(face, vertex): None for face, vertices in faces.items() for vertex in vertices}


class _Snapshot:
    def __init__(self, state, layout, face_ids, base=None, identities=None):
        self.topology = state["topology"]
        counts = self.topology["counts"]
        _check_size(counts, layout)
        nv, ne, nf, nc = counts
        self.structural = base is not None and self.topology != base.topology
        if not nv:
            raise ValueError("Empty mesh")
        position = mesh._read_positions(None, counts, state, None).reshape(nv, 3)
        coords = list(map(tuple, position.tolist()))
        if identities is not None:
            coords = [(*point, identity) for point, identity in zip(coords, identities, strict=True)]
        if len(set(coords)) != nv:
            raise ValueError("Coincident vertices")
        self.layers = {None: position}
        for name, (_, kind, _, values) in mesh._read_attributes(state, counts, None).items():
            self.layers["a:" + name] = values.reshape(-1, mesh._FORMAT[kind][2])

        if base is not None and not self.structural:
            self.rows = base.rows
            self.touched = {key for key, xyz in zip(self.rows["POINT"], coords) if key != xyz}
            return

        points = dict.fromkeys(coords)
        if base is not None:
            old = base.rows["POINT"]
            if old.keys() - points.keys() and points.keys() - old.keys():
                # Deleting some old points and introducing others simultaneously
                # is indistinguishable from a move followed by re-indexing.
                raise ValueError("Ambiguous vertex correspondence")
            # A position swap can look like two retained vertices trading all
            # their incident faces. Never transfer local edits across that swap.
            retained = [k for k in old if k in points]
            if retained != [k for k in points if k in old]:
                raise ValueError("Changed order of retained vertices")

        indices = mesh._read_indices(self.topology, counts).tolist()
        pairs = [(coords[indices[i]], coords[indices[i+1]]) for i in range(0, ne * 2, 2)]
        edges = {_edge(a, b): (a, b) for a, b in pairs}
        if len(edges) != ne or any(a == b for a, b in edges):
            raise ValueError("Invalid edges")

        start = ne * 2
        corners = indices[start:start+nc]
        edge_ids = indices[start+nc:start+nc*2]
        offsets = indices[start+nc*2:] + [nc]
        faces, unique = {}, set()
        for i in range(nf):
            lo, hi = offsets[i:i+2]
            vertices = tuple(coords[v] for v in corners[lo:hi])
            members = frozenset(vertices)
            if len(members) != len(vertices) or members in unique:
                raise ValueError("Ambiguous polygon")
            unique.add(members)
            for j, a in enumerate(vertices):
                b = vertices[(j + 1) % len(vertices)]
                if _edge(a, b) != _edge(*pairs[edge_ids[lo+j]]):
                    raise ValueError("Inconsistent loop edge")
            # A cyclic rotation of the corner list keeps the face identity.
            # Winding reversal is a real change. Intern identities so hashing
            # a loop remains constant time even for very large n-gons.
            first = vertices.index(min(vertices))
            key = vertices[first:] + vertices[:first]
            faces[face_ids.setdefault(key, len(face_ids))] = vertices
        self.rows = {"POINT": points, "EDGE": edges, "FACE": faces, "CORNER": _corners(faces)}
        if base is not None:
            self.touched = base.rows["POINT"].keys() ^ points.keys()
            for domain in ("EDGE", "FACE"):
                before, after = base.rows[domain], self.rows[domain]
                for key in before.keys() ^ after.keys():
                    self.touched.update(after.get(key) or before[key])
            if not self.touched:
                raise ValueError("Pure re-indexing")


def _point_order(old, a, b):
    # A previous rebase may have inserted vertices before some still-live
    # indices. Keep each branch's surviving sequence as a subsequence so that
    # another editor can rebase again against either accepted snapshot.
    result = {}
    keep = old.keys() & a.keys() & b.keys()
    left = (p for p in a if p in keep or p not in old)
    right = (p for p in b if p in keep or p not in old)
    for anchor in old:
        if anchor not in keep:
            continue
        for stream in (left, right):
            for point in stream:
                if point == anchor:
                    break
                result[point] = None
        result[anchor] = None
    result.update(dict.fromkeys(left))
    result.update(dict.fromkeys(right))
    return result


def _combine(base, left, right):
    if not left.structural:
        return right.rows
    if not right.structural:
        return left.rows
    # Stable original order first, then a deterministic order for each patch.
    rows = {"POINT": _point_order(base.rows["POINT"], left.rows["POINT"], right.rows["POINT"])}
    for domain in ("EDGE", "FACE"):
        old, a, b = (s.rows[domain] for s in (base, left, right))
        kept = {k: v for k, v in old.items() if k in a and k in b}
        for patch in (a, b):
            kept.update((k, v) for k, v in patch.items() if k not in old)
        rows[domain] = kept
    rows["CORNER"] = _corners(rows["FACE"])
    return rows


def _remap(rows, keys):
    indices = {k: i for i, k in enumerate(rows)}
    return np.fromiter((indices.get(k, -1) for k in keys), dtype=np.intp, count=len(keys))


def _merge_layers(states, rows, layout, extra=()):
    fields = {None: "POINT", **{k: spec[0] for k, spec in layout.items()}, **dict.fromkeys(extra, "POINT")}
    for domain in mesh._DOMAINS:
        names = [name for name, d in fields.items() if d == domain]
        if not names:
            continue
        old, left, right = (s.rows[domain] for s in states)
        final = rows[domain]
        removed = old.keys() - final.keys()
        # Deleting a face must not quietly discard a simultaneous UV edit.
        for state in states[1:]:
            source = state.rows[domain]
            check = removed & source.keys()
            if check:
                prev, idx = _remap(old, check), _remap(source, check)
                for name in names:
                    if not np.array_equal(states[0].layers[name][prev], state.layers[name][idx]):
                        raise ValueError("Deletion conflicts with an attribute edit")

        i, j, k = (_remap(src, final) for src in (old, left, right))
        kept = i >= 0
        if not np.array_equal(kept, (j >= 0) & (k >= 0)) or np.any((j < 0) & (k < 0)):
            raise ValueError("Ambiguous element")
        new_left = k < 0
        new_right = j < 0
        for name in names:
            base, a, b = (s.layers[name] for s in states)
            values = np.empty((len(final), base.shape[1]), dtype=base.dtype)
            values[new_left] = a[j[new_left]]
            values[new_right] = b[k[new_right]]
            before, x, y = base[i[kept]], a[j[kept]], b[k[kept]]
            changed = (y != before).any(axis=1)
            if np.any(changed & (x != before).any(axis=1) & (x != y).any(axis=1)):
                raise ValueError("Concurrent edits on the same element")
            values[kept] = np.where(changed[:, None], y, x)
            yield name, values


def _encode(states, rows, layout, extra=(), keyed_ids=False):
    counts = [len(rows[d]) for d in mesh._DOMAINS]
    _check_size(counts, layout)
    if not counts[0]:
        raise ValueError("Refusing to erase all vertices")
    verts = {v: i for i, v in enumerate(rows["POINT"])}
    edge_ids = {e: i for i, e in enumerate(rows["EDGE"])}
    edges = [verts[v] for pair in rows["EDGE"].values() for v in pair]
    corners, links, offsets = [], [], []
    for face in rows["FACE"].values():
        offsets.append(len(corners))
        for i, a in enumerate(face):
            corners.append(verts[a])
            links.append(edge_ids[_edge(a, face[(i+1) % len(face)])])
    data = np.asarray(edges + corners + links + offsets, dtype="<i4")
    result = {"shape_layout": [], "topology": {"counts": counts, "data": mesh._pack(data)}}
    for name, values in _merge_layers(states, rows, layout, extra):
        if name is None:
            if not keyed_ids and len(set(map(tuple, values.tolist()))) != counts[0]:
                raise ValueError("Merge creates coincident vertices")
            for start in range(0, counts[0], mesh.CHUNK):
                result[f"p:{start // mesh.CHUNK}"] = mesh._pack(values[start:start+mesh.CHUNK])
        elif name in extra:
            mesh._position_blocks(result, values.ravel(), {}, name)
        else:
            result[name] = [*layout[name], mesh._pack(values.ravel())]
    return result


def merge(base, local, remote):
    """Return a merged mesh or None when the existing conflict policy should apply.

    Call only for plain meshes with no external skin or Multires dependencies.
    The receiving adapter still runs normal Blender preflight before applying.
    """
    try:
        layout = _layout(base)
        if _layout(local) != layout or _layout(remote) != layout:
            return None
        face_ids = {}
        original = _Snapshot(base, layout, face_ids)
        a = _Snapshot(local, layout, face_ids, original)
        b = _Snapshot(remote, layout, face_ids, original)
        if not (a.structural or b.structural) or not a.touched.isdisjoint(b.touched):
            return None
        if a.touched and b.touched and min(a.touched) > min(b.touched):
            a, b = b, a
        rows = _combine(original, a, b)
        return _encode((original, a, b), rows, layout)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
        return None
