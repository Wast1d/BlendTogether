# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-way merge of meshes edited on separate parts of the surface.

No persistent IDs are written to the file. On an unchanged topology the array
index identifies a vertex. Across a topology edit, require a unique, exact
position match for every retained point. Never guess by distance.
"""

import numpy as np

from . import mesh

_LIMIT = (250_000, 500_000, 250_000, 1_000_000)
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


def common_layout(layouts):
    """Missing standard layers have native defaults, unlike UV and color maps."""
    base, left, right = layouts
    if base == left == right:
        return base
    combined = {**base, **left, **right}
    for key, spec in combined.items():
        if all(layer.get(key) == spec for layer in layouts):
            continue
        name = key[2:]
        if mesh._STANDARD.get(name) != spec or any(
                key in layer and layer[key] != spec for layer in layouts):
            raise ValueError("Incompatible mesh layers")
        if key in base and name != ".sculpt_mask":
            raise ValueError("Layer removed while editing topology")
        if name == ".sculpt_face_set" and key in left and key in right:
            raise ValueError("Ambiguous new face sets")
    return combined


def _labels(rows):
    """Intern complete equal rows. Never match geometric elements by distance."""
    if not len(rows):
        return np.empty(0, "<i4")
    if rows.shape[1] > 8:
        packed = np.ascontiguousarray(rows).view(f"V{rows.shape[1] * rows.itemsize}")
        return np.unique(packed.ravel(), return_inverse=True)[1].ravel().astype("<i4")
    order = np.lexsort(rows.T[::-1])
    ordered = rows[order]
    ids = np.empty(len(rows), "<i4")
    ids[order[0]] = 0
    ids[order[1:]] = np.cumsum(np.any(ordered[1:] != ordered[:-1], axis=1), dtype="<i4")
    return ids


def _inverse(labels, n):
    """Element ID to local index. Missing elements have the sentinel -1."""
    result = np.full(n, -1, "<i4")
    indices = np.arange(len(labels), dtype="<i4")
    result[labels] = indices
    if not np.array_equal(result[labels], indices):
        raise ValueError("Ambiguous element correspondence")
    return result


def _split(rows, lengths):
    return np.split(rows, np.cumsum(lengths)[:-1])


def _positions(layers):
    # A non-Basis extrusion can create several vertices at one Basis point.
    # Refine identities by all relative keys only in that case.
    columns = np.concatenate([s[None] for s in layers])
    lengths = [len(s[None]) for s in layers]
    ids = _labels(columns)
    keyed = False
    if "kp:0:" in layers[0]:
        keyed = any(np.bincount(part).max(initial=0) > 1 for part in _split(ids, lengths))
        if keyed:
            for field in layers[0]:
                if field and field.startswith("kp:") and field != "kp:0:":
                    coords = np.concatenate([s[field] for s in layers])
                    coords[coords == 0] = 0  # Canonicalize signed zeros.
                    ids = _labels(np.column_stack((ids, coords.view("<i4"))))
    return _split(ids, lengths), keyed


def _faces(states):
    """Intern oriented polygons and give each corner a rotation-stable ID."""
    starts = np.concatenate([s.starts[:-1] + offset for s, offset in
                             zip(states, np.cumsum([0] + [len(s.loops) for s in states[:-1]]))])
    widths = np.concatenate([np.diff(s.starts) for s in states])
    loops = np.concatenate([s.loops for s in states])
    faces = np.empty(len(starts), "<i4")
    corners = np.empty(len(loops), "<i4")
    members = np.empty(len(starts), "<i4")
    # Group by polygon width once. Padding to the largest n-gon is unbounded.
    order = np.argsort(widths, kind="stable")
    sizes, offsets = np.unique(widths[order], return_index=True)
    identity = corner = 0
    for width, ids in zip(sizes, np.split(order, offsets[1:])):
        span = np.arange(width, dtype="<i4")
        indices = starts[ids, None] + span
        rings = loops[indices]
        sorted_rows = np.sort(rings, axis=1)
        if np.any(sorted_rows[:, 1:] == sorted_rows[:, :-1]):
            raise ValueError("Repeated vertex in a polygon")
        members[ids] = identity + _labels(sorted_rows)
        first = np.argmin(rings, axis=1).astype("<i4")[:, None]
        rotation = (span + first) % width
        labels = _labels(np.take_along_axis(rings, rotation, axis=1))
        faces[ids] = identity + labels
        corners[indices] = corner + labels[:, None] * width + (span - first) % width
        identity += len(ids)
        corner += len(ids) * int(width)
    sizes = [len(s.starts) - 1 for s in states]
    for state, group, face, loop in zip(states, _split(members, sizes), _split(faces, sizes),
                                        _split(corners, [len(s.loops) for s in states])):
        # Two faces with the same members are ambiguous even with opposite winding.
        _inverse(group, len(faces))
        state.rows["FACE"] = face
        state.rows["CORNER"] = loop


class _Surface:
    @classmethod
    def read(cls, topology, points):
        self = cls()
        counts = topology["counts"]
        nv, ne, nf, nc = counts
        raw = mesh._read_indices(topology, counts)
        self.rows = {"POINT": points}
        self.pairs = points[raw[:2*ne]].reshape(-1, 2)
        self.loops = points[raw[2*ne:2*ne+nc]]
        self.links = raw[2*ne+nc:2*ne+2*nc]
        self.starts = np.empty(nf + 1, "<i4")
        self.starts[:-1] = raw[2*ne+2*nc:]
        self.starts[-1] = nc
        if not nv or np.any(self.pairs[:, 0] == self.pairs[:, 1]):
            raise ValueError("Empty cage or invalid edges")
        if nc:
            following = np.roll(self.loops, -1)
            following[self.starts[1:] - 1] = self.loops[self.starts[:-1]]
            a, b = self.pairs[self.links].T
            if not np.all(((a == self.loops) & (b == following)) |
                          ((b == self.loops) & (a == following))):
                raise ValueError("Inconsistent loop edge")
        return self

    def face_map(self):
        return self.rows["FACE"], self.loops, self.starts


def _changed(base, branch):
    """Return all incident point IDs of the patch, rejecting pure reordering."""
    before, after = base.index, branch.index
    retained = before["POINT"][branch.rows["POINT"]]
    kept = retained[retained >= 0]
    if ((len(kept) < len(retained) and len(kept) < len(base.rows["POINT"])) or
            np.any(kept[1:] <= kept[:-1])):
        raise ValueError("Ambiguous or reordered points")
    touched = (before["POINT"] >= 0) != (after["POINT"] >= 0)
    for source, other in ((base, after), (branch, before)):
        touched[source.pairs[other["EDGE"][source.rows["EDGE"]] < 0].ravel()] = True
        changed = other["FACE"][source.rows["FACE"]] < 0
        touched[source.loops[np.repeat(changed, np.diff(source.starts))]] = True
    if not touched.any():
        raise ValueError("Pure re-indexing")
    return touched


def _point_order(parts, selectors):
    # Preserve the surviving sequence of both branches on repeated rebases.
    # Place each new point before its next surviving original point.
    old, left, right = parts
    keep, add_left, add_right = selectors
    anchors = old.rows["POINT"][keep]
    a, b = left.rows["POINT"], right.rows["POINT"]
    indices = np.concatenate((a[add_left], b[add_right], anchors))
    if not len(anchors):
        return indices
    next_anchor = []
    for state, added in ((left, add_left), (right, add_right)):
        reference = state.index["POINT"][anchors]
        next_anchor.append(np.searchsorted(reference, np.flatnonzero(added)))
    next_anchor.append(np.arange(len(anchors)))
    return indices[np.argsort(np.concatenate(next_anchor), kind="stable")]


def _combine(parts):
    base, a, b = parts
    final = _Surface()
    final.rows = {}
    for domain in ("POINT", "EDGE", "FACE"):
        old, left, right = (s.rows[domain] for s in parts)
        masks = ((a.index[domain][old] >= 0) & (b.index[domain][old] >= 0),
                 base.index[domain][left] < 0, base.index[domain][right] < 0)
        if domain == "POINT":
            final.rows[domain] = _point_order(parts, masks)
            continue
        final.rows[domain] = np.concatenate([s.rows[domain][m] for s, m in zip(parts, masks)])
        if domain == "EDGE":
            final.pairs = np.concatenate([s.pairs[m] for s, m in zip(parts, masks)])
            continue
        widths = [np.diff(s.starts) for s in parts]
        take = [np.repeat(m, w) for m, w in zip(masks, widths)]
        final.starts = np.empty(len(final.rows["FACE"]) + 1, "<i4")
        final.starts[0] = 0
        final.starts[1:] = np.cumsum(np.concatenate([w[m] for w, m in zip(widths, masks)]))
        final.loops = np.concatenate([s.loops[m] for s, m in zip(parts, take)])
        final.rows["CORNER"] = np.concatenate([s.rows["CORNER"][m] for s, m in zip(parts, take)])
        final.links = np.concatenate([s.rows["EDGE"][s.links[m]] for s, m in zip(parts, take)])
    return final


class Plan:
    """One exact correspondence for geometry, attributes, keys, skin and grids."""

    def __init__(self, meshes, layout, keys=()):
        self.layout = layout
        self.layers = []
        for i, state in enumerate(meshes):
            counts = state["topology"]["counts"]
            _check_size(counts, layout)
            if not counts[0]:
                raise ValueError("Empty cage")
            position = mesh._read_positions(None, counts, state, None).reshape(-1, 3)
            fields = {None: position}
            for name, (_, kind, _, values) in mesh._read_attributes(state, counts, None).items():
                fields["a:" + name] = values.reshape(-1, mesh._FORMAT[kind][2])
            for field, (domain, kind) in layout.items():
                if field in fields:
                    if (field == "a:.sculpt_face_set" and field not in meshes[0]
                            and fields[field].min(initial=1) < 1):
                        raise ValueError("Unexpected initial face set")
                    continue
                default = 1 if field == "a:.sculpt_face_set" else 0
                _, dtype, width = mesh._FORMAT[kind]
                shape = counts[mesh._DOMAINS.index(domain)], width
                fields[field] = np.broadcast_to(np.array(default, dtype), shape)
            if keys:
                if keys[i] and not np.array_equal(keys[i]["kp:0:"], position):
                    raise ValueError("Inconsistent Basis")
                fields.update(keys[i])
            self.layers.append(fields)

        points, self.keyed_ids = _positions(self.layers)
        n = max(int(col.max()) for col in points) + 1
        self.states = []
        surfaces = []
        changed = []
        for i, (state, ids) in enumerate(zip(meshes, points)):
            _inverse(ids, n)
            if i and state["topology"] == meshes[0]["topology"]:
                self.states.append(surfaces[0])
                continue
            surface = _Surface.read(state["topology"], ids)
            self.states.append(surface)
            surfaces.append(surface)
        if len(surfaces) < 2:
            raise ValueError("Expected a connectivity change")
        pairs = np.concatenate([s.pairs for s in surfaces])
        pairs.sort(axis=1)
        edges = _labels(pairs)
        for surface, ids in zip(surfaces, _split(edges, [len(s.pairs) for s in surfaces])):
            surface.rows["EDGE"] = ids
        _faces(surfaces)
        self.sizes = {d: max(int(s.rows[d].max(initial=-1)) for s in surfaces) + 1 for d in mesh._DOMAINS}
        for s in surfaces:
            s.index = {d: _inverse(s.rows[d], self.sizes[d]) for d in mesh._DOMAINS}

        base, a, b = self.states
        self.moved = False
        for branch, vertex_ids in zip((a, b), points[1:]):
            if branch is base:
                touched = np.zeros(n, "?")
                touched[points[0][points[0] != vertex_ids]] = True
                self.moved = bool(touched.any())
            else:
                touched = _changed(base, branch)
            changed.append(touched)
        if np.any(changed[0] & changed[1]):
            raise ValueError("Overlapping topology edits")
        if len(surfaces) == 2:
            self.final = surfaces[1]
            self.topology = meshes[1 if a is self.final else 2]["topology"]
        else:
            if np.argmax(changed[0]) > np.argmax(changed[1]):
                a, b = b, a
            final = self.final = _combine((base, a, b))
            counts = [len(final.rows[d]) for d in mesh._DOMAINS]
            _check_size(counts, layout)
            if not counts[0]:
                raise ValueError("Refusing to erase all vertices")
            final.index = {d: _inverse(final.rows[d], self.sizes[d]) for d in mesh._DOMAINS}
            points, edges = final.index["POINT"], final.index["EDGE"]
            indices = np.concatenate((points[final.pairs].ravel(), points[final.loops],
                                      edges[final.links], final.starts[:-1]))
            if np.any(indices < 0):
                raise ValueError("Missing edge or vertex")
            self.topology = {"counts": counts, "data": mesh._pack(indices)}

    def faces(self):
        final = self.final
        ids = final.rows["FACE"]
        side = np.full(len(ids), -1, "<i4")
        index = side.copy()
        for i, s in enumerate(self.states[1:]):
            source = s.index["FACE"][ids]
            valid = np.flatnonzero((source >= 0) & (side < 0))
            same_start = (s.loops[s.starts[source[valid]]] == final.loops[final.starts[valid]])
            take = valid[same_start]
            side[take], index[take] = i, source[take]
        if np.any(side < 0):
            raise ValueError("Cannot map Multires loops")
        return list(zip(side.tolist(), index.tolist()))

    def _merge_layers(self):
        for domain in mesh._DOMAINS:
            names = [name for name in self.layers[0]
                     if self.layout.get(name, ("POINT",))[0] == domain]
            if not names:
                continue
            old, left, right = (s.index[domain] for s in self.states)
            final = self.final.rows[domain]
            missing = (old >= 0) & (self.final.index[domain] < 0)
            for layer, source in zip(self.layers[1:], (left, right)):
                check = missing & (source >= 0)
                if check.any():
                    for name in names:
                        if not np.array_equal(self.layers[0][name][old[check]], layer[name][source[check]]):
                            raise ValueError("Deleted element was edited concurrently")
            i, j, k = old[final], left[final], right[final]
            kept = i >= 0
            if not np.array_equal(kept, (j >= 0) & (k >= 0)) or np.any((j < 0) & (k < 0)):
                raise ValueError("Ambiguous element")
            for name in names:
                base, a, b = (s[name] for s in self.layers)
                values = np.empty((len(final), base.shape[1]), dtype=base.dtype)
                values[k < 0] = a[j[k < 0]]
                values[j < 0] = b[k[j < 0]]
                before, x, y = base[i[kept]], a[j[kept]], b[k[kept]]
                changed = (y != before).any(axis=1)
                if np.any(changed & (x != before).any(axis=1) & (x != y).any(axis=1)):
                    raise ValueError("Concurrent edits on the same element")
                values[kept] = np.where(changed[:, None], y, x)
                yield name, values

    def encode(self):
        result = {"shape_layout": [], "topology": self.topology}
        coords = {}
        for name, values in self._merge_layers():
            if name is None or name.startswith("kp:"):
                coords[name] = values
                mesh._position_blocks(result, values.ravel(), {}, name or "p:")
            else:
                result[name] = [*self.layout[name], mesh._pack(values.ravel())]
        if self.moved or self.keyed_ids:
            ids, keyed = _positions([coords])
            if keyed and not self.keyed_ids:
                raise ValueError("Merge creates coincident vertices")
            _inverse(ids[0], len(ids[0]))
        return result


def merge(base, local, remote):
    """Merge a plain mesh, declining ambiguous or overlapping changes."""
    try:
        layout = common_layout([_layout(s) for s in (base, local, remote)])
        return Plan((base, local, remote), layout).encode()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError):
        return None
