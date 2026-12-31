# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange sparse vertex weights on the live edit cage, keyed by group name.

The wire snapshot is identical to rig.capture_skin. A group can have millions
of members, so temporary dense arrays cover only one window of vertex IDs.
"""
from functools import lru_cache
from hashlib import sha256

import bmesh
import bpy
import numpy as np

from . import mesh, rig

_PAIR = np.dtype([("vertex", "<u4"), ("weight", "<f4")])
_WINDOW = 65536


def _editor(obj):
    if (obj.type != "MESH" or obj.mode != "EDIT" or not obj.data.is_editmode
            or any(block.library or block.override_library or not block.is_editable
                   for block in (obj, obj.data))):
        raise ValueError("Weights require a local editable mesh")
    if obj.data.users > 1 and any(o != obj and o.data == obj.data for o in bpy.data.objects):
        raise ValueError("Live weights need a single-user mesh")
    observer = {"BLEND_TOGETHER_OT_observe_pointer", "blend_together.observe_pointer"}
    if any(op.bl_idname not in observer for w in bpy.context.window_manager.windows
           for op in w.modal_operators):
        raise ValueError("Waiting for the active operator to finish")
    return bmesh.from_edit_mesh(obj.data)


@lru_cache(maxsize=2)
def _digest(packed, size):
    # The cache key is the entire encoded connectivity, not a peer's hash.
    return sha256(mesh.column_bytes(packed, size)).hexdigest()


def _identity(bm, geometry):
    if geometry is not None:
        # Only reuse geometry from the current local capture. Never take
        # correspondence information from the skin supplied by a peer.
        topo = geometry["topology"]
        counts = topo["counts"]
        size = mesh._topology_bytes(counts)
        if counts[:3] != [len(bm.verts), len(bm.edges), len(bm.faces)]:
            raise ValueError("Stale edit mesh dimensions")
        packed = topo["data"]
        # Cap retained keys at 8 MiB total. Avoid a full SHA-256 scan on
        # every brush movement when only positions or weights changed.
        digest = _digest if len(packed) <= 4 * 1024**2 else _digest.__wrapped__
        return [counts, digest(packed, size)]
    temporary = bpy.data.meshes.new(".BlendTogether-weights")
    try:
        # Exporting a keyed BMesh can flush pending shape offsets. Sample
        # a private copy if the caller did not pass the geometry snapshot.
        if bm.verts.layers.shape:
            copy = bm.copy()
            try:
                copy.to_mesh(temporary)
            finally:
                copy.free()
        else:
            bm.to_mesh(temporary)
        return rig._identity(temporary)
    finally:
        bpy.data.meshes.remove(temporary, do_unlink=False)


def capture(obj, geometry=None):
    """Read weights from BMesh, not obj.data.vertices which can be stale."""
    bm = _editor(obj)
    return _capture(obj, bm, geometry)


def _capture(obj, bm, geometry, layout=None):
    mods = rig._skin_modifiers(obj)
    groups = list(obj.vertex_groups)
    if not groups and not mods:
        return None
    if len(groups) > rig._MAX_BONES or len(mods) > 32:
        raise ValueError("Too many vertex groups or armature modifiers")
    state = {"groups": sorted(g.name for g in groups), "modifiers": mods,
             "layout": layout if layout is not None else _identity(bm, geometry)}
    blocks = [bytearray() for g in groups]
    layer = bm.verts.layers.deform.active
    if layer is not None and groups:
        total = 0
        pack = rig._PAIR.pack
        write = [block.extend for block in blocks]
        n = len(groups)
        for index, vertex in enumerate(bm.verts):
            weights = vertex[layer]
            if not weights:
                continue
            total += len(weights)
            if total > rig._MAX_WEIGHTS:
                raise ValueError("Too many edit weights")
            for number, value in weights.items():
                if not 0 <= number < n or not 0 <= value <= 1:
                    raise ValueError("Invalid edit weight")
                write[number](pack(index, value))
    for group, raw in zip(groups, blocks):
        state["group/" + group.name] = [group.lock_weight, len(raw) // rig._PAIR.size, mesh._pack(raw)]
    return state


def _check(obj, bm, state, previous, geometry):
    layout = _identity(bm, geometry)
    if previous is not None and previous["layout"] != layout:
        raise ValueError("Skin changes need stable edit mesh topology")
    if state is not None and state["layout"] != layout:
        raise ValueError("Incompatible skin connectivity")
    if (state["modifiers"] if state else []) != rig._skin_modifiers(obj):
        raise ValueError("Change Armature modifiers in Object Mode")
    return layout


def can_apply(obj, state, previous=None, geometry=None):
    """Scheduling check only. Validate every weight before any local mutation."""
    try:
        _check(obj, _editor(obj), state, previous, geometry)
        return True
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


def _windows(count, *blocks):
    """Use -1 for no membership. A zero-weight membership must round-trip."""
    records = [np.frombuffer(raw, _PAIR) for raw in blocks]
    start = [0] * len(records)
    for offset in range(0, count, _WINDOW):
        end = min(offset + _WINDOW, count)
        stop = [int(a["vertex"].searchsorted(np.uint32(end))) for a in records]
        if stop == start:
            continue
        values = np.full((len(records), end - offset), -1, "<f4")
        for i, data in enumerate(records):
            rows = data[start[i]:stop[i]]
            values[i, rows["vertex"] - offset] = rows["weight"]
        yield offset, values
        start = stop


def _decoded(state, count):
    if state is None:
        return {}
    if not isinstance(state.get("groups"), list) or not isinstance(state.get("modifiers"), list):
        raise ValueError("Incomplete skin")
    return {name: raw for name, _, raw in rig._weight_blocks(state, count)}


def apply(obj, state, previous=None, geometry=None):
    """Update memberships and lock flags without leaving the user's edit session."""
    bm = _editor(obj)
    layout = _check(obj, bm, state, previous, geometry)
    count = layout[0][0]
    current = _capture(obj, bm, geometry, layout)
    if previous is not None and current != previous:
        raise ValueError("Stale edit weight snapshot")
    if current == state:
        return
    after = _decoded(state, count)
    before = _decoded(current, count)
    groups = obj.vertex_groups
    active = groups.active.name if groups.active else None
    # Blender remaps the deform layer when deleting a group. Resolve every
    # index again afterwards, including those for previously existing groups.
    for name in before.keys() - after.keys():
        groups.remove(groups[name])
    for name in after:
        if name not in groups:
            groups.new(name=name)
        groups[name].lock_weight = state["group/" + name][0]
    if active and active in groups:
        groups.active_index = groups[active].index
    changed = [name for name, raw in after.items() if raw != before.get(name, b"")]
    if changed:
        layer = bm.verts.layers.deform.verify()
        bm.verts.ensure_lookup_table()
        for name in changed:
            index = groups[name].index
            for offset, (old, new) in _windows(count, before.get(name, b""), after[name]):
                for i in np.flatnonzero(old != new):
                    weights = bm.verts[offset + int(i)][layer]
                    if new[i] < 0:
                        del weights[index]
                    else:
                        weights[index] = float(new[i])
    bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    obj.update_tag()


def _pick(base, local, remote):
    if base == remote:
        return local, False
    return remote, local != base and local != remote


def _merge_group(count, base, local, remote, blocks):
    # Both sides may have created the same group on a previously bare mesh.
    locked, conflict = _pick(base[0] if base else False, local[0], remote[0])
    raw = bytearray()
    for offset, (a, b, c) in _windows(count, *blocks):
        conflict |= bool(((a != b) & (a != c) & (b != c)).any())
        values = np.where(c == a, b, c)
        keep = np.flatnonzero(values >= 0)
        data = np.empty(len(keep), dtype=_PAIR)
        data["vertex"] = keep + offset
        data["weight"] = values[keep]
        raw.extend(data.tobytes())
    return [locked, len(raw) // _PAIR.itemsize, mesh._pack(raw)], conflict


def merge(base, local, remote):
    """Merge a skin by group and vertex ID. Keep the relay value on a tie."""
    if local == base or local == remote:
        return remote, False
    if remote == base:
        return local, False
    if (local is None or remote is None or local["layout"] != remote["layout"]
            or base is not None and base["layout"] != remote["layout"]):
        return remote, True
    counts = remote["layout"][0]
    mesh._topology_bytes(counts)
    count = counts[0]
    base = base or {"groups": [], "modifiers": []}
    states = base, local, remote
    # Validate weights once and keep the original sparse arrays for ties.
    weights = [_decoded(state, count) for state in states]
    mods, conflict = _pick(*(v["modifiers"] for v in states))
    merged = {"layout": remote["layout"], "modifiers": mods, "groups": []}
    total = 0
    for name in sorted(set(local["groups"]) | set(remote["groups"])):
        key = "group/" + name
        old, ours, theirs = (v[key] if name in w else None for v, w in zip(states, weights))
        value, collision = _pick(old, ours, theirs)
        if collision and ours is not None and theirs is not None:
            blocks = [w.get(name, b"") for w in weights]
            value, collision = _merge_group(count, old, ours, theirs, blocks)
        conflict |= collision
        if value is not None:
            total += value[1]
            if total > rig._MAX_WEIGHTS or len(merged["groups"]) >= rig._MAX_BONES:
                return remote, True
            merged["groups"].append(name)
            merged[key] = value
    return merged if merged["groups"] or mods else None, conflict
