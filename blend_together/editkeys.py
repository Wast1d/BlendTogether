# SPDX-License-Identifier: GPL-3.0-or-later
"""Synchronize shape layers of an existing edit cage between operators.

BMVert.co is the locally active shape. Blender propagates its uncommitted
offset to relative keys when exporting the BMesh. Let Blender perform that
calculation on copies, then apply only the changed rows to the real cage.
"""
import bmesh
import bpy
import numpy as np

from . import mesh, shapes


def _context(data, bm):
    keys = data.shape_keys
    if not keys or not data.is_editmode or not bm.is_valid or not bm.is_wrapped:
        raise ValueError("Expected a live keyed edit mesh")
    shapes._guard(keys)
    names = list(keys.key_blocks.keys())
    shapes._layout(names, len(bm.verts))
    if not names or names != list(bm.verts.layers.shape.keys()):
        raise ValueError("Changing shape key layout requires Object Mode")
    if (len(bm.verts), len(bm.edges), len(bm.faces)) != (
            len(data.vertices), len(data.edges), len(data.polygons)):
        raise ValueError("Changing keyed topology requires Object Mode")
    owner = bpy.context.edit_object
    if not owner or owner.data != data or data.users != 1:
        owners = [o for o in bpy.data.objects if o.type == "MESH" and o.data == data
                  and o.mode == "EDIT"]
        if len(owners) != 1:
            raise ValueError("Ambiguous active shape key on shared edit mesh")
        owner = owners[0]
    if (owner.library or owner.override_library or not owner.is_editable
            or not owner.active_shape_key or owner.active_shape_key.name not in names):
        raise ValueError("No editable shape key owner")
    return owner, names


def capture(data, bm, previous=None):
    """Produce canonical Object Mode coordinates without flushing the editor."""
    _, names = _context(data, bm)
    # Exporting a keyed BMesh can overwrite the source shape layers too.
    # An unkeyed target, meanwhile, would export the active key as the basis.
    scratch = data.copy()
    try:
        if scratch.shape_keys == data.shape_keys or scratch.is_editmode:
            raise ValueError("Cannot isolate shape keys for capture")
        trial = bm.copy()
        try:
            trial.to_mesh(scratch)
        finally:
            trial.free()
        state = mesh.capture(scratch, previous, owner_index={})
        if names != state["shape_layout"]:
            raise ValueError("Inconsistent edit mesh shape layers")
        topology = previous.get("topology") if previous else None
        if state["topology"] != topology and state["topology"] != mesh._topology(data):
            raise ValueError("Changing keyed connectivity requires Object Mode")
        return state
    finally:
        bpy.data.meshes.remove(scratch, do_unlink=False)


def _compatible(data, bm, state, previous):
    owner, names = _context(data, bm)
    if (not previous or names != previous["shape_layout"] or names != state["shape_layout"]
            or state["topology"] != previous["topology"]
            or state["topology"]["counts"][0] != len(bm.verts)
            or state.keys() != previous.keys()
            or any(v[:2] != previous[k][:2] for k, v in state.items() if k.startswith("a:"))):
        raise ValueError("Keyed mesh layout changes require Object Mode")
    # New dependencies could change the meaning of pending relative offsets.
    if (state["shape_settings"]["relative"] != previous["shape_settings"]["relative"]
            or any(state[f"shape:{i}"]["relative"] != previous[f"shape:{i}"]["relative"]
                   for i in range(len(names)))):
        raise ValueError("Changing shape key relationships requires Object Mode")
    return owner, len(names)


def can_apply(data, bm, state, previous):
    try:
        _compatible(data, bm, state, previous)
        return True
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


def _coords(blob, count):
    values = np.frombuffer(mesh._unpack(blob, count * 12), "<f4").reshape(-1, 3)
    if not np.isfinite(values).all():
        raise ValueError("Non-finite shape coordinates")
    return values


def prepare(data, bm, state, previous):
    """Validate all affected key chunks before the first live edit."""
    owner, total = _compatible(data, bm, state, previous)
    shapes._settings(state["shape_settings"])
    for i in range(total):
        shapes._validate(state[f"shape:{i}"], state[f"shape_value:{i}"], total)
    metadata = any(k.startswith("shape") and v != previous[k] for k, v in state.items())
    active = owner.active_shape_key_index
    layers = list(bm.verts.layers.shape.values())
    bm.verts.ensure_lookup_table()
    plan = []
    for start in range(0, len(bm.verts), mesh.CHUNK):
        index = start // mesh.CHUNK
        size = min(mesh.CHUNK, len(bm.verts) - start)
        if state[f"p:{index}"] != state[f"kp:0:{index}"]:
            raise ValueError("Base mesh and basis positions disagree")
        fields = [f"kp:{i}:{index}" for i in range(total)]
        changed = {i for i, field in enumerate(fields) if state[field] != previous[field]}
        if not changed:
            continue
        moved = np.zeros(size, dtype=bool)
        target, before = [], []
        for i, field in enumerate(fields):
            new = _coords(state[field], size)
            old = _coords(previous[field], size) if i in changed else new
            target.append(new)
            before.append(old)
            if i in changed:
                moved |= (old.view("u4") != new.view("u4")).any(axis=1)
        offsets = np.flatnonzero(moved)
        for offset in offsets:
            vertex = bm.verts[start + int(offset)]
            if tuple(vertex.co) != tuple(before[active][offset]):
                raise ValueError("Stale active shape snapshot")
            # With a pending active offset, relative layers are canonicalized
            # only on export. Otherwise each layer must still match exactly.
            if vertex.co == vertex[layers[active]] and any(
                    tuple(vertex[layer]) != tuple(before[i][offset]) for i, layer in enumerate(layers)):
                raise ValueError("Stale inactive shape snapshot")
        if offsets.size:
            plan.append((start + offsets, np.stack([values[offsets] for values in target], axis=1)))
    return owner, active, layers, plan, state if metadata else None


def apply(data, bm, plan):
    owner, active, layers, edits, metadata = plan
    if owner.active_shape_key_index != active or not bm.is_valid:
        raise ValueError("Active shape changed during sync")
    for indices, points in edits:
        for index, row in zip(indices, points):
            v = bm.verts[int(index)]
            # Keep the active layer and co identical on the affected row.
            # Otherwise Blender adds the pre-merge active offset a second
            # time when the artist switches keys, saves or leaves Edit Mode.
            for layer, value in zip(layers, row):
                v[layer] = tuple(value)
            v.co = tuple(row[active])
    if edits:
        bm.normal_update()
    bmesh.update_edit_mesh(data, loop_triangles=bool(edits), destructive=False)
    if metadata is not None:
        # Keep the local active key. Even assigning its current index can
        # cause Blender to reconstruct and invalidate the live BMesh.
        shapes.apply((owner, {}, None), metadata)
