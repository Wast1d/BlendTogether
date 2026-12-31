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


def _pick(base, left, right):
    if left == base or left == right:
        return right
    if right == base:
        return left
    raise ValueError("Conflicting topology metadata")


def _metadata(versions):
    """Merge controls on stable relative keys, never their layout or dependencies."""
    base, left, right = versions
    names = base["shape_layout"]
    if any(v["shape_layout"] != names or v.keys() != base.keys() for v in versions):
        raise ValueError("Shape key layout changed")
    expected = 2 + 2 * len(names) if names else 1
    if len(base) != expected:
        raise ValueError("Unexpected shape key metadata")
    if not names:
        return base
    for v in versions:
        shapes._settings(v["shape_settings"])
        if v["shape_settings"] != base["shape_settings"]:
            raise ValueError("Shape key evaluation changed")
    if not base["shape_settings"]["relative"] and (base != left or base != right):
        raise ValueError("Cannot rebase absolute shape key controls")
    result = base.copy()
    for i in range(len(names)):
        props, value = f"shape:{i}", f"shape_value:{i}"
        for v in versions:
            shapes._validate(v[props], v[value], len(names))
            if v[props]["relative"] != base[props]["relative"]:
                raise ValueError("Shape key dependency changed")
        result[props] = {k: _pick(base[props][k], left[props][k], right[props][k])
                         for k in base[props]}
        result[value] = _pick(base[value], left[value], right[value])
        # A tighter range on the opposite branch can make a valid slider
        # value invalid. Reject the bundle before Blender clamps the value.
        shapes._validate(result[props], result[value], len(names))
    return result


def _identity(geometry):
    topology = geometry["topology"]
    counts = topology["counts"]
    return [counts, sha256(mesh.column_bytes(topology["data"], mesh._topology_bytes(counts))).hexdigest()]


def _skin(skins, meshes, plan, result):
    original = skins[0]
    groups = original["groups"]
    for skin, geometry in zip(skins, meshes):
        if (skin["groups"] != groups or skin["modifiers"] != original["modifiers"]
                or skin["layout"] != _identity(geometry)
                or set(skin) != {"groups", "layout", "modifiers", *("group/" + n for n in groups)}):
            raise ValueError("Incompatible skin layout")
    output = {"groups": groups, "modifiers": original["modifiers"], "layout": _identity(result)}
    total = 0
    streams = [rig._weight_blocks(s, len(surface.rows["POINT"])) for s, surface in zip(skins, plan.states)]
    dtype = np.dtype([("vertex", "<u4"), ("weight", "<f4")])
    for blocks in zip(*streams, strict=True):
        name = blocks[0][0]
        lock = _pick(*(block[1] for block in blocks))
        # Work only on this group's members. A dense points x groups array
        # can exceed memory even for a sparse, small character rig.
        pairs = [np.frombuffer(raw, dtype) for _, _, raw in blocks]
        ids = [s.rows["POINT"][pair["vertex"]] for s, pair in zip(plan.states, pairs)]
        points, indices = np.unique(np.concatenate(ids), return_inverse=True)
        weights = np.full((3, len(points)), -1, "<f4")
        for values, source, pair in zip(weights, topo._split(indices.ravel(), [len(a) for a in ids]), pairs):
            values[source] = pair["weight"]
        before, x, y = weights
        destination = plan.final.index["POINT"][points]
        removed = destination < 0
        for source, values in zip(plan.states[1:], (x, y)):
            if np.any(removed & (source.index["POINT"][points] >= 0) & (values != before)):
                raise ValueError("Deleted vertex painted concurrently")
        if np.any(~removed & (x != before) & (y != before) & (x != y)):
            raise ValueError("Conflicting vertex weights")
        value = np.where(x == before, y, x)
        selected = np.flatnonzero(~removed & (value >= 0))
        total += len(selected)
        if total > rig._MAX_WEIGHTS:
            raise ValueError("Too many merged weights")
        selected = selected[np.argsort(destination[selected])]
        data = np.empty(len(selected), dtype)
        data["vertex"], data["weight"] = destination[selected], value[selected]
        output["group/" + name] = [lock, len(data), mesh._pack(data)]
    return output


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
        controls = _metadata(metadata)
        layout = topo.common_layout(layouts)
        plan = topo.Plan(meshes, layout, keys)
        count = plan.topology["counts"][0]
        shapes._layout(controls["shape_layout"], count)
        if count * len(keys[0]) * 12 > topo._LAYER_LIMIT:
            return None
        geometry = plan.encode()
        geometry.update(controls)
        result = {key: geometry}
        for topic in bundles[0].keys() - {key}:
            values = [b[topic] for b in bundles]
            if topic.startswith("skin/"):
                result[topic] = _skin(values, meshes, plan, geometry)
            elif topic.startswith("multires/"):
                from . import gridstructure
                # The native grid transfer can reuse exact polygon IDs when
                # all matching points also have unambiguous Basis positions.
                tables = None
                if not plan.moved and not plan.keyed_ids:
                    tables = tuple(s.face_map() for s in (*plan.states, plan.final))
                result[topic] = gridstructure.merge(geometry, *meshes[1:], *values[1:],
                                                    plan.faces(), meshes[0], values[0], face_maps=tables)
                if result[topic] is None:
                    return None
            else:
                return None
        return result
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, OverflowError):
        return None
