# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage protected topology replacements without flushing the user's Edit Mode."""

from contextlib import contextmanager

import bmesh
import bpy
import numpy as np

from . import editkeys, editmesh, editmultires, editweights, mesh, rig, sculpt, shapes


def _owner(data, bm):
    if data.shape_keys:
        return editkeys._context(data, bm)[0]
    if bm.verts.layers.shape:
        raise ValueError("Missing shape keys on the base mesh")
    obj = bpy.context.edit_object
    if not obj or obj.data != data:
        obj = next((o for o in bpy.data.objects if o.data == data and o.mode == "EDIT"), None)
    if not obj or obj.library or obj.override_library or not obj.is_editable:
        raise ValueError("No editable owner for the live mesh")
    return obj


def _check_basis(state):
    count = state["topology"]["counts"][0]
    for i in range((count + mesh.CHUNK - 1) // mesh.CHUNK):
        if state[f"p:{i}"] != state[f"kp:0:{i}"]:
            raise ValueError("Base mesh and basis positions disagree")


def capture(data, bm, previous=None, *, on_structure=None):
    """Export the active cage and its relative keys in canonical Object Mode space."""
    if not bm.is_wrapped or not data.is_editmode or not bm.is_valid:
        raise ValueError("Expected a live edit mesh")
    matched = previous and previous["topology"]["counts"][:3] == [
        len(bm.verts), len(bm.edges), len(bm.faces)]
    editmesh._check(data, bm, previous if matched else None)
    obj = _owner(data, bm)
    with editmultires._snapshot(obj, bm) as snapshot:
        if matched and previous["topology"]["counts"][3] != len(snapshot.loops):
            editmesh._check(data, bm)
        state = mesh.capture(snapshot, previous, owner_index={})
        if on_structure and previous and previous["topology"] != state["topology"]:
            on_structure(snapshot)
    if state["shape_layout"] != list(bm.verts.layers.shape.keys()) or (
            previous and state["shape_layout"] != previous["shape_layout"]):
        raise ValueError("Changing shape key layout requires Object Mode")
    if data.shape_keys:
        _check_basis(state)
    if previous and previous["topology"] != state["topology"]:
        if data.users - int(data.use_fake_user) != 1:
            raise ValueError("Live topology needs a single-user cage")
        if data.shape_keys and not data.shape_keys.use_relative:
            raise ValueError("Changing absolute keyed topology requires Object Mode")
    return state


def _check(data, state, previous, skin, old_skin, detail):
    bm = editmesh._editor(data)
    if not previous or data.users - int(data.use_fake_user) != 1:
        raise ValueError("Live topology needs a captured single-user cage")
    editmesh._check(data, bm, previous)
    obj = _owner(data, bm)
    counts = editmesh._limits(state, bool(data.shape_keys))
    names = list(bm.verts.layers.shape.keys())
    if names != state["shape_layout"] or names != previous["shape_layout"]:
        raise ValueError("Changing shape key layout requires Object Mode")
    if names:
        shapes._layout(names, counts[0])
        if (not data.shape_keys.use_relative or not state["shape_settings"]["relative"]
                or any(state[f"shape:{i}"]["relative"] != previous[f"shape:{i}"]["relative"]
                       for i in range(len(names)))):
            raise ValueError("Changing key relationships requires Object Mode")
        _check_basis(state)
    groups = sorted(g.name for g in obj.vertex_groups)
    mods = rig._skin_modifiers(obj)
    for weights, expected in ((skin, counts), (old_skin, previous["topology"]["counts"])):
        if bool(groups or mods) != (weights is not None) or (
                weights is not None and (weights["groups"] != groups or weights["modifiers"] != mods
                                         or weights["layout"][0] != expected)):
            raise ValueError("Topology changes need the complete matching skin")
    mod = sculpt.modifier(obj)
    if bool(mod) != (detail is not None) or (mod and (
            mod.is_external or len(obj.modifiers) != 1 or detail["topology"][0][0] != counts
            or detail["topology"][1] != mod.total_levels)):
        raise ValueError("Topology changes need matching embedded Multires grids")
    return obj, bm


def can_apply(data, state, previous, skin=None, old_skin=None, detail=None):
    """Scheduling check only. The disposable reconstruction validates all columns."""
    try:
        _check(data, state, previous, skin, old_skin, detail)
        return True
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


def _resize_keys(data, state):
    # A fresh set of keys gets fresh internal UIDs. If the artist previously
    # deleted or reordered a key, importing those layers could duplicate keys
    # on exiting Edit Mode. Keep a copy with the real UIDs and resize its
    # existing keys through Blender's native conversion before filling them.
    cage = bpy.data.meshes.new(".BlendTogether-cage")
    trial = bmesh.new()
    try:
        plain = {k: v for k, v in state.items() if not k.startswith(("shape", "kp:"))}
        mesh.apply(cage, plain)
        data.clear_geometry()
        data.vertices.add(len(data.shape_keys.key_blocks[0].data))
        trial.from_mesh(data)
        old_count = len(trial.verts)
        # Import before deletion. BMesh otherwise reuses freed slots in a
        # different order, invalidating point indices and the weight layout.
        trial.from_mesh(cage)
        # Importing a new attribute can reallocate the custom data of all
        # vertices. Acquire fresh wrappers only after the new layers exist.
        bmesh.ops.delete(trial, geom=trial.verts[:old_count], context="VERTS")
        trial.to_mesh(data)
        if mesh._topology(data) != state["topology"]:
            raise ValueError("Keyed conversion changed the topology")
    finally:
        trial.free()
        bpy.data.meshes.remove(cage)


@contextmanager
def _stage(obj, state, skin):
    data = obj.data.copy() if obj.data.shape_keys else bpy.data.meshes.new(".BlendTogether-remote")
    target = bpy.data.objects.new(".BlendTogether-remote", data)
    try:
        if data.shape_keys:
            _resize_keys(data, state)
        mesh.apply(data, state)
        # Mesh.vertices.add() selects new elements. A completely deselected
        # source has no .select_* layers to overwrite those defaults.
        for name in list(data.attributes.keys()):
            if name.startswith(".select_"):
                data.attributes.remove(data.attributes[name])
        if skin is not None:
            if skin["layout"] != rig._identity(data):
                raise ValueError("Stale skin connectivity")
            # BMesh deform layer entries are numeric. Use local group order
            # even if the artist who sent the edit sorted groups differently.
            order = {g.name: g.index for g in obj.vertex_groups}
            decoded = sorted(rig._weights(target, skin), key=lambda row: order[row[0]])
            rig._apply_weights(target, decoded, {})
            if list(target.vertex_groups.keys()) != list(order):
                raise ValueError("Could not retain local group indices")
        yield target
    finally:
        bpy.data.objects.remove(target, do_unlink=True)
        bpy.data.meshes.remove(data, do_unlink=False)


class _Remap:
    """Only unambiguous survivors get a target index. -1 means no match."""

    def __init__(self, count, same):
        self.indices = np.arange(count, dtype="<i4") if same else np.full(count, -1, "<i4")

    def get(self, index):
        if index is None or index < 0 or index >= len(self.indices):
            return None
        value = int(self.indices[index])
        return value if value >= 0 else None


def _labels(rows):
    # Compare complete rows as byte strings. Avoid hashing individual Python
    # tuples (or allocating a tuple for each loop on a dense cage).
    packed = np.ascontiguousarray(rows).view(f"V{rows.shape[1] * rows.itemsize}")
    return np.unique(packed.ravel(), return_inverse=True)[1].ravel()


def _pairs(labels, split):
    """Match only signatures appearing exactly once on each side."""
    before, after = labels[:split], labels[split:]
    total = np.bincount(labels)
    left = np.bincount(before, minlength=len(total))
    unique = (left == 1) & (total == 2)
    lookup = np.empty(len(total), "<i4")
    lookup[after] = np.arange(len(after), dtype="<i4")
    indices = np.flatnonzero(unique[before])
    return indices, lookup[before[indices]]


def _vertices(source, target, points):
    split = len(points)
    coords = np.empty((split + len(target.vertices), 3), "<f4")

    def read(a, b):
        a.foreach_get("co", coords[:split].ravel())
        b.foreach_get("co", coords[split:].ravel())
        coords[coords == 0] = 0  # Canonicalize signed zeros.

    read(source.vertices, target.vertices)
    labels = _labels(coords)
    old, new = _pairs(labels, split)
    points[old] = new
    # Extruding a non-basis shape may create duplicate basis coordinates.
    # Refine ambiguous rows by every shape, with bounded temporary storage
    # even when hundreds of relative keys are present.
    if (len(old) == min(split, len(target.vertices)) or not source.shape_keys
            or not target.shape_keys or len(source.shape_keys.key_blocks) < 2):
        return
    a, b = source.shape_keys.key_blocks, target.shape_keys.key_blocks
    if list(a.keys()) != list(b.keys()):
        return
    old = np.flatnonzero(points < 0)
    unused = np.ones(len(target.vertices), "?")
    unused[new] = False
    new = np.flatnonzero(unused)
    subset = np.concatenate((old, new + split))
    rows = np.empty((len(subset), 4), "<i4")
    rows[:, 0] = labels[subset]
    for i in range(1, len(a)):
        read(shapes._points(a[i]), shapes._points(b[i]))
        rows[:, 1:] = coords.view("<i4")[subset]
        rows[:, 0] = _labels(rows)
    left, right = _pairs(rows[:, 0], len(old))
    points[old[left]] = new[right]


def _connectivity(data):
    counts = mesh._counts(data)
    _, e, _, n = counts
    ids = np.empty(mesh._topology_bytes(counts) // 4, "<i4")
    mesh._indices(data, ids, "foreach_get")
    starts = ids[2*e + 2*n:]
    return (ids[:2*e].reshape(-1, 2), ids[2*e:2*e+n], starts,
            np.diff(starts, append=np.int32(n)))


def _mapping(source, target, same):
    """Map local selection, hidden points and UV pins without guessing indices."""
    result = {k: _Remap(n, same) for k, n in zip(mesh._DOMAINS, mesh._counts(source))}
    if same or not len(source.vertices) or not len(target.vertices):
        return result
    points, edges, faces, corners = (result[k].indices for k in mesh._DOMAINS)
    _vertices(source, target, points)
    ea, va, sa, wa = _connectivity(source)
    eb, vb, sb, wb = _connectivity(target)
    rows = np.concatenate((points[ea], eb))
    rows.sort(axis=1)
    left, right = _pairs(_labels(rows), len(ea))
    edges[left] = right
    # Group faces by corner count instead of padding every face to the
    # width of the largest n-gon. Sort vertex IDs to ignore winding changes,
    # retaining the permutation to remap the corresponding UV corners.
    for width in np.intersect1d(wa, wb):
        a, b = np.flatnonzero(wa == width), np.flatnonzero(wb == width)
        offset = np.arange(width, dtype="<i4")
        p = points[va[sa[a, None] + offset]]
        q = vb[sb[b, None] + offset]
        i, j = np.argsort(p, axis=1), np.argsort(q, axis=1)
        rows = np.concatenate((np.take_along_axis(p, i, 1), np.take_along_axis(q, j, 1)))
        left, right = _pairs(_labels(rows), len(a))
        faces[a[left]] = b[right]
        corners[sa[a[left], None] + i[left]] = sb[b[right], None] + j[right]
    return result


def _verify(obj, bm, state, skin, *, weight_owner=None):
    with editmultires._snapshot(obj, bm) as check:
        actual = mesh.capture(check, state, owner_index={})
        if not editmesh._equivalent(actual, state, mesh._counts(check)):
            raise ValueError("Edit mesh would lose data during conversion")
    if editweights._capture(weight_owner or obj, bm, state) != skin:
        raise ValueError("Edit mesh would lose weights during conversion")


def _options(mod):
    return {k: getattr(mod, k) for k in ("name",) + sculpt.OPTIONS + sculpt.LEVELS if hasattr(mod, k)}


def _controls(obj, geometry, weights, settings, metadata):
    """Update object-owned controls only after staging the new mesh data."""
    if metadata:
        shapes.apply((obj, {}, None), geometry)
    for group in obj.vertex_groups:
        lock = weights["group/" + group.name][0]
        if group.lock_weight != lock:
            group.lock_weight = lock
    if settings:
        mod = sculpt.modifier(obj)
        for key, value in settings.items():
            if getattr(mod, key) != value:
                setattr(mod, key, value)
    obj.update_tag()


def _commit(obj, bm, source, target, mapping, state, previous, skin, old_skin):
    domains = {bmesh.types.BMVert: "POINT", bmesh.types.BMEdge: "EDGE", bmesh.types.BMFace: "FACE"}
    for seq in (bm.verts, bm.edges, bm.faces):
        seq.index_update()
    history = [(domains[type(e)], e.index) for e in bm.select_history]
    face = bm.faces.active.index if bm.faces.active else None
    mode = bm.select_mode.copy()
    active = obj.active_shape_key_index if source.shape_keys else 0
    metadata = any(k.startswith("shape") and v != previous[k] for k, v in state.items())
    mod = sculpt.modifier(obj)
    options = _options(mod) if mod else {}
    new_options = _options(sculpt.modifier(target)) if mod else {}

    def load(snapshot, geometry, weights, settings, remap):
        bm.clear()
        bm.from_mesh(snapshot, use_shape_key=bool(snapshot.shape_keys), shape_key_index=active)
        bm.select_mode = mode
        sequences = {"POINT": bm.verts, "EDGE": bm.edges, "FACE": bm.faces}
        for seq in sequences.values():
            seq.ensure_lookup_table()
        index = mapping["FACE"].get(face) if remap else face
        bm.faces.active = bm.faces[index] if index is not None else None
        bm.select_history.clear()
        for domain, i in history:
            j = mapping[domain].get(i) if remap else i
            if j is not None:
                bm.select_history.add(sequences[domain][j])
        bm.normal_update()
        bmesh.update_edit_mesh(obj.data, loop_triangles=True, destructive=True)
        _controls(obj, geometry, weights, settings, metadata)

    try:
        load(target.data, state, skin, new_options, True)
        _verify(obj, bm, state, skin)
    except Exception:
        load(source, previous, old_skin, options, False)
        raise


def layer_owner(data, bm, state, previous):
    """Check that the only layout difference is in supported attributes."""
    if (data.users - int(data.use_fake_user) != 1
            or state["topology"] != previous["topology"]
            or state["shape_layout"] != previous["shape_layout"]):
        raise ValueError("Layer replacement requires an unchanged single-user cage")
    if data.shape_keys:
        plain = [{k: v for k, v in snapshot.items() if not k.startswith("a:")}
                 for snapshot in (state, previous)]
        owner, _ = editkeys._compatible(data, bm, *plain)
        _check_basis(state)
        return owner
    if state["shape_layout"]:
        raise ValueError("Missing local shape keys")
    return _owner(data, bm)


def apply_layers(data, bm, state, previous):
    """Change UVs, colors or native layers without rebuilding displacement grids."""
    obj = layer_owner(data, bm, state, previous)
    with editmultires._snapshot(obj, bm) as source:
        # Keep Blender's hidden Multires grids, shape UIDs, UV pins, weights
        # and selection intact. Only the supported attributes are replaced.
        skin = editweights._capture(obj, bm, previous)
        target = bpy.data.objects.new(".BlendTogether-layers", source.copy())
        copy = target.data
        try:
            mesh.apply(copy, state, previous)
            trial = bmesh.new()
            try:
                trial.from_mesh(copy, use_shape_key=bool(data.shape_keys),
                                shape_key_index=obj.active_shape_key_index if data.shape_keys else 0)
                # The private copy has the live deform indices but doesn't
                # necessarily have an object with the matching group names.
                _verify(target, trial, state, skin, weight_owner=obj)
            finally:
                trial.free()
            _commit(obj, bm, source, target, _mapping(source, copy, True),
                    state, previous, skin, skin)
        finally:
            bpy.data.objects.remove(target, do_unlink=True)
            bpy.data.meshes.remove(copy, do_unlink=False)


def apply(data, state, previous, skin=None, old_skin=None, detail=None):
    """Validate a complete merged cage, weights and grids, then update the live editor."""
    obj, bm = _check(data, state, previous, skin, old_skin, detail)
    with editmultires._snapshot(obj, bm) as source:
        if (mesh.capture(source, previous, owner_index={}) != previous
                or editweights._capture(obj, bm, previous) != old_skin):
            raise ValueError("Stale protected edit mesh snapshot")
        with _stage(obj, state, skin) as target:
            mapping = _mapping(source, target.data, previous["topology"] == state["topology"])
            editmesh._local_layers(source, target.data, mapping)
            if detail is not None:
                from . import gridstructure
                gridstructure.stage(target, detail)
            trial = bmesh.new()
            try:
                trial.from_mesh(target.data, use_shape_key=bool(data.shape_keys),
                                shape_key_index=obj.active_shape_key_index if data.shape_keys else 0)
                # The staging object deliberately has no Armature modifiers.
                staged_skin = skin | {"modifiers": []} if skin and skin["groups"] else None
                _verify(target, trial, state, staged_skin)
            finally:
                trial.free()
            _commit(obj, bm, source, target, mapping, state, previous, skin, old_skin)
