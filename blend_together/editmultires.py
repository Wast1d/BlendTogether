# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange embedded Multires grids without leaving the user's Edit Mode."""

from contextlib import contextmanager

import bmesh
import bpy

from . import mesh, sculpt


def _check(obj, state=None):
    if (obj.type != "MESH" or obj.mode != "EDIT" or obj.library or obj.override_library
            or not obj.is_editable or obj.data.library or obj.data.override_library
            or not obj.data.is_editable or not obj.data.is_editmode
            or obj.data.users - int(obj.data.use_fake_user) != 1):
        raise ValueError("Multires needs an editable single-user cage")
    sculpt._check_keys(obj.data)
    mod = sculpt.modifier(obj)
    if not mod or mod.is_external or len(obj.modifiers) != 1:
        raise ValueError("Use a standalone Multires modifier with embedded grids")
    if mod.total_levels > sculpt.MAX_LEVELS:
        raise ValueError("Unsupported Multires level count")
    observer = {"BLEND_TOGETHER_OT_observe_pointer", "blend_together.observe_pointer"}
    if any(op.bl_idname not in observer for w in bpy.context.window_manager.windows
           for op in w.modal_operators):
        raise ValueError("Waiting for the active operator to finish")
    bm = bmesh.from_edit_mesh(obj.data)
    # Native edits resize the BMesh before the original Mesh. Snapshot its
    # current layers on a copy rather than requiring the previous cage size.
    if obj.data.shape_keys and (
            list(bm.verts.layers.shape.keys()) != list(obj.data.shape_keys.key_blocks.keys())):
        raise ValueError("Multires shape key layout changed")
    if not bm.faces or len(bm.verts) > sculpt.MAX_VERTS:
        raise ValueError("Unsupported Multires cage")
    if state is not None:
        signature, level, n = state["topology"]
        counts = signature[0]
        mesh._topology_bytes(counts)
        if (type(level) is not int or level != mod.total_levels or
                type(n) is not int or not 0 < n <= sculpt.MAX_VERTS or
                counts[:3] != [len(bm.verts), len(bm.edges), len(bm.faces)]):
            raise ValueError("Multires topology or level changes require Object Mode")
    return bm, mod


def can_apply(obj, state):
    if not state:
        return False
    try:
        _check(obj, state)
        return True
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


@contextmanager
def _snapshot(obj, bm):
    # to_mesh carries Blender's hidden MDisps layer, including the artist's
    # sculpted detail. Do not construct this mesh from public attributes.
    keyed = bool(obj.data.shape_keys)
    data = obj.data.copy() if keyed else bpy.data.meshes.new(".BlendTogether-grids")
    try:
        if keyed:
            # Blender flushes relative-key offsets into the BMesh on export.
            # Use a private copy and retain the key UIDs of the original.
            trial = bm.copy()
            try:
                trial.to_mesh(data)
            finally:
                trial.free()
        else:
            bm.to_mesh(data)
        yield data
    finally:
        bpy.data.meshes.remove(data, do_unlink=False)


def capture(obj, previous=None):
    bm, mod = _check(obj)
    with _snapshot(obj, bm) as data:
        return capture_snapshot(data, mod, previous)


def capture_snapshot(data, mod, previous):
    """Sample grids from the same private export as the cage and keys."""
    with sculpt.temporary(data, remove=False) as proxy:
        sculpt._check(proxy, mod.total_levels)
        clone = sculpt._clone(proxy, mod)
        for key in sculpt.LEVELS:
            setattr(clone, key, getattr(mod, key))
        return sculpt._capture(proxy, clone, previous, private=True)


def _commit(obj, bm, source, target):
    # Retain the local selection, hidden points, active face and history.
    # A complete source mesh remains available in case of a failed import.
    domains = {bmesh.types.BMVert: 0, bmesh.types.BMEdge: 1, bmesh.types.BMFace: 2}
    for elements in (bm.verts, bm.edges, bm.faces):
        elements.index_update()
    history = [(domains[type(e)], e.index) for e in bm.select_history]
    active = bm.faces.active.index if bm.faces.active else None
    mode = bm.select_mode.copy()
    active_key = obj.active_shape_key_index if source.shape_keys else 0

    def load(snapshot):
        bm.clear()
        bm.from_mesh(snapshot, use_shape_key=bool(snapshot.shape_keys), shape_key_index=active_key)
        bm.select_mode = mode
        sequences = (bm.verts, bm.edges, bm.faces)
        for elements in sequences:
            elements.ensure_lookup_table()
        bm.faces.active = bm.faces[active] if active is not None else None
        bm.select_history.clear()
        for domain, index in history:
            bm.select_history.add(sequences[domain][index])
        bm.normal_update()
        bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=True)

    try:
        load(target)
    except Exception:
        load(source)
        raise


def _display_only(mod, state, previous):
    """Update view, render and sculpt levels without rebuilding identical grids."""
    if (not previous or previous.keys() != state.keys()
            or previous["settings"] == state["settings"]
            or any(state[k] != previous[k] for k in state if k != "settings")
            or mod.name != previous["name"]):
        return False
    from .sync import merge_levels

    actual = {k: getattr(mod, k) for k in sculpt.OPTIONS + sculpt.LEVELS if hasattr(mod, k)}
    if actual != previous["settings"]:
        return False
    settings, collision = merge_levels(mod.total_levels, actual, actual, state["settings"])
    if collision or settings is None:
        return False
    try:
        for k in sculpt.LEVELS:
            if settings[k] != actual[k]:
                setattr(mod, k, settings[k])
        if any(getattr(mod, k) != settings[k] for k in sculpt.LEVELS):
            raise ValueError("Incompatible Multires display levels")
    except Exception:
        for k in sculpt.LEVELS:
            if getattr(mod, k) != actual[k]:
                setattr(mod, k, actual[k])
        raise
    return True


def apply(obj, state, previous=None):
    """Stage reshaping on a private proxy, then transfer just its grid changes."""
    if not state:
        raise ValueError("Multires removal requires Object Mode")
    bm, mod = _check(obj, state)
    if _display_only(mod, state, previous):
        bpy.context.view_layer.update()
        return
    with _snapshot(obj, bm) as source, sculpt.temporary(source.copy()) as target:
        clone = sculpt._clone(target, mod)
        changed = sculpt._apply(target, state)
        if changed:
            if mesh.capture(source, owner_index={}) != mesh.capture(target.data, owner_index={}):
                raise ValueError("Multires reshape changed the base cage")
            _commit(obj, bm, source, target.data)
        mod.name = clone.name
        for key in sculpt.OPTIONS + sculpt.LEVELS:
            if hasattr(mod, key) and getattr(mod, key) != getattr(clone, key):
                setattr(mod, key, getattr(clone, key))
    bpy.context.view_layer.update()
