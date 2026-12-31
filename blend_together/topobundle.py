# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebase mesh connectivity and its vertex, key and loop data as one change."""

from hashlib import sha256

import numpy as np

from . import mesh, rig, shapes, topomerge as topo


def _keys(state):
    count = state["topology"]["counts"][0]
    names = state["shape_layout"]
    shapes._layout(names, count)
    if count * len(names) * 12 > topo._LAYER_LIMIT:
        raise ValueError("Too many key coordinates for a topology merge")
    result = {}
    chunks = range(0, count, mesh.CHUNK)
    for i in range(len(names)):
        prefix = f"kp:{i}:"
        layer = np.empty((count, 3), "<f4")
        for start in chunks:
            part = layer[start:start+mesh.CHUNK]
            part[:] = np.frombuffer(mesh._unpack(state[prefix + str(start // mesh.CHUNK)],
                                                 part.nbytes), "<f4").reshape(-1, 3)
        if not np.isfinite(layer).all():
            raise ValueError("Invalid shape key coordinates")
        result[prefix] = layer
    if sum(k.startswith("kp:") for k in state) != len(names) * len(chunks):
        raise ValueError("Unexpected key data")
    return result


def _identities(keys):
    # Extruding a non-Basis key can create points coincident only in Basis.
    # Require exact correspondence across every layer in this case.
    columns = np.concatenate(tuple(keys.values()), axis=1)
    return (row.tobytes() for row in columns)


def _identity(geometry):
    topology = geometry["topology"]
    counts = topology["counts"]
    return [counts, sha256(mesh._unpack(topology["data"], mesh._topology_bytes(counts))).hexdigest()]


def _skin(skins, meshes, states, rows, result):
    original = skins[0]
    order = [list(s.rows["POINT"]) for s in states]
    groups = original["groups"]
    for skin, geometry in zip(skins, meshes):
        if (skin["groups"] != groups or skin["modifiers"] != original["modifiers"]
                or skin["layout"] != _identity(geometry)
                or set(skin) != {"groups", "layout", "modifiers", *("group/" + n for n in groups)}):
            raise ValueError("Incompatible skin layout")
    output = {"groups": groups, "modifiers": original["modifiers"], "layout": _identity(result)}
    indices = {k: i for i, k in enumerate(rows["POINT"])}
    total = 0
    streams = [rig._weight_blocks(s, len(o)) for s, o in zip(skins, order)]
    for blocks in zip(*streams, strict=True):
        name, lock, _ = blocks[0]
        if any(locked != lock for _, locked, _ in blocks):
            raise ValueError("Group lock changed")
        base, left, right = ({points[i]: w for i, w in rig._PAIR.iter_unpack(raw)}
                             for points, (_, _, raw) in zip(order, blocks))
        weights = []
        for point in base.keys() | left.keys() | right.keys():
            before, x, y = base.get(point), left.get(point), right.get(point)
            if point not in indices:
                if any(point in s.rows["POINT"] and w != before for s, w in zip(states[1:], (x, y))):
                    raise ValueError("Deleted vertex painted concurrently")
                continue
            if x != before and y != before and x != y:
                raise ValueError("Conflicting vertex weights")
            value = y if x == before else x
            if value is not None:
                weights.append((indices[point], value))
        total += len(weights)
        if total > rig._MAX_WEIGHTS:
            raise ValueError("Too many merged weights")
        data = bytearray()
        for pair in sorted(weights):
            data.extend(rig._PAIR.pack(*pair))
        output["group/" + name] = [lock, len(weights), mesh._pack(data)]
    return output


def _faces(states, rows):
    sources = {}
    for branch, state in enumerate(states[1:]):
        for i, (face, verts) in enumerate(state.rows["FACE"].items()):
            if rows["FACE"].get(face) == verts:
                sources.setdefault(face, (branch, i))
    return [sources[face] for face in rows["FACE"]]


def merge(key, bundles):
    """Return all related topics or None. Never merge partial dependent data."""
    try:
        if not all(b.keys() == bundles[0].keys() for b in bundles):
            return None
        meshes = [b[key] for b in bundles]
        layouts, metadata, keys = [], [], []
        for state in meshes:
            plain = {k: v for k, v in state.items() if not k.startswith(("shape", "kp:"))}
            layouts.append(topo._layout(dict(plain, shape_layout=[])))
            metadata.append({k: v for k, v in state.items() if k.startswith("shape")})
            keys.append(_keys(state))
        if (not layouts[0] == layouts[1] == layouts[2] or
                not metadata[0] == metadata[1] == metadata[2]):
            return None
        layout = layouts[0]
        keyed_ids = any(layers and len({p.tobytes() for p in layers["kp:0:"]}) != len(layers["kp:0:"])
                        for layers in keys)
        face_ids, states = {}, []
        for geometry, layers in zip(meshes, keys):
            shot = topo._Snapshot(geometry, layout, face_ids, states[0] if states else None,
                                  _identities(layers) if keyed_ids else None)
            if layers and not np.array_equal(layers["kp:0:"], shot.layers[None]):
                return None
            shot.layers.update(layers)
            states.append(shot)
        original, a, b = states
        if not (a.structural or b.structural) or not a.touched.isdisjoint(b.touched):
            return None
        if a.touched and b.touched and min(a.touched) > min(b.touched):
            a, b = b, a
        rows = topo._combine(original, a, b)
        count = len(rows["POINT"])
        shapes._layout(metadata[0]["shape_layout"], count)
        if count * len(keys[0]) * 12 > topo._LAYER_LIMIT:
            return None
        geometry = topo._encode(states, rows, layout, keys[0], keyed_ids)
        geometry.update(metadata[0])
        if keyed_ids and len(set(_identities(_keys(geometry)))) != count:
            return None
        result = {key: geometry}
        for topic in bundles[0].keys() - {key}:
            values = [b[topic] for b in bundles]
            if topic.startswith("skin/"):
                result[topic] = _skin(values, meshes, states, rows, geometry)
            elif topic.startswith("multires/"):
                from . import gridstructure
                result[topic] = gridstructure.merge(geometry, *meshes[1:], *values[1:],
                                                    _faces(states, rows), meshes[0], values[0])
                if result[topic] is None:
                    return None
            else:
                return None
        return result
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, OverflowError):
        return None
