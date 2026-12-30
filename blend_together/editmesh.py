# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange small base meshes in Edit Mode between operators on the main thread.

Never flush the editor into the original mesh. BMesh.copy can refresh transient
element indices, so the caller must defer while a modal operator is running.
"""

import bmesh
import bpy
import numpy as np

from . import mesh

_MAX_VERTS = 50_000
_MAX_FACES = 50_000
_MAX_EDGES = 100_000
_MAX_LOOPS = 200_000
_MAX_LAYER_BYTES = 16 * 1024**2


def _check(data, bm):
    verts, edges, faces = len(bm.verts), len(bm.edges), len(bm.faces)
    if verts > _MAX_VERTS or edges > _MAX_EDGES or faces > _MAX_FACES:
        raise ValueError("Large mesh edits are shared after leaving Edit Mode")
    if (data.has_custom_normals or bm.verts.layers.deform or bm.verts.layers.skin
            or bm.verts.layers.shape or len(data.attributes) > 64):
        raise ValueError("Unsupported custom data on edit mesh")
    for ob in bpy.data.objects:
        if ob.type == "MESH" and ob.data == data and (
                ob.vertex_groups or any(m.type == "MULTIRES" for m in ob.modifiers)):
            raise ValueError("Vertex groups or Multires require leaving Edit Mode")

    # A non-manifold mesh can have arbitrarily many loops per edge.
    loops = sum(len(f.verts) for f in bm.faces)
    if loops > _MAX_LOOPS:
        raise ValueError("Large mesh edits are shared after leaving Edit Mode")
    counts = [verts, edges, faces, loops]
    layer_bytes = 0
    for attr in data.attributes:
        if attr.is_required:
            continue
        if attr.domain == "CORNER" and attr.data_type == "BOOLEAN" and (
                attr.name.startswith((".vs.", ".es.", ".pn."))):
            # Blender constructs these local selection/pinning layers on entry.
            layer_bytes += loops
        elif mesh._supported(attr.name, attr.domain, attr.data_type):
            layer_bytes += mesh._attr_layout(counts, attr.domain, attr.data_type)[-1]
        else:
            raise ValueError(f"Unsupported edit mesh attribute {attr.name}")
    if layer_bytes > _MAX_LAYER_BYTES:
        raise ValueError("Heavy mesh layers are shared after leaving Edit Mode")


def _editor(data):
    if (not isinstance(data, bpy.types.Mesh) or not data.is_editmode
            or not data.is_editable or data.library or data.override_library or data.shape_keys):
        raise ValueError("Expected a local edit mesh without shape keys")
    observer = {"BLEND_TOGETHER_OT_observe_pointer", "blend_together.observe_pointer"}
    if any(op.bl_idname not in observer for w in bpy.context.window_manager.windows
           for op in w.modal_operators):
        raise ValueError("Waiting for the active operator to finish")
    return bmesh.from_edit_mesh(data)


def _copy(bm, target):
    temporary = bm.copy()
    try:
        temporary.to_mesh(target)
    finally:
        temporary.free()


def capture(data, previous=None):
    """Read an edit mesh without changing selection, mode or the base data."""
    bm = _editor(data)
    _check(data, bm)
    scratch = bpy.data.meshes.new(".BlendTogether-edit")
    try:
        _copy(bm, scratch)
        return mesh.capture(scratch, previous)
    finally:
        bpy.data.meshes.remove(scratch)


def _limits(state):
    if not state or state.get("shape_layout") or any(k.startswith(("kp:", "shape")) and
            k != "shape_layout" for k in state):
        raise ValueError("Keyed mesh changes require Object Mode")
    counts = state["topology"]["counts"]
    mesh._topology_bytes(counts)
    limits = (_MAX_VERTS, _MAX_EDGES, _MAX_FACES, _MAX_LOOPS)
    if any(n > limit for n, limit in zip(counts, limits)):
        raise ValueError("Large mesh changes require Object Mode")
    total = 0
    for name, value in state.items():
        if name.startswith("a:"):
            domain, kind, packed = value
            if not mesh._supported(name[2:], domain, kind):
                raise ValueError("Unsupported edit mesh layer")
            total += mesh._attr_layout(counts, domain, kind)[-1]
    if total > _MAX_LAYER_BYTES:
        raise ValueError("Heavy mesh changes require Object Mode")
    return counts


def can_apply(data, state, previous):
    """Check eligibility only. apply validates the payload before writing."""
    try:
        bm = _editor(data)
        _check(data, bm)
        _limits(state)
        return bool(previous and not previous.get("shape_layout"))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError):
        return False


def _positions(bm, state, previous):
    # The caller captured previous from the live editor in this same timer tick.
    # Check coordinates of affected blocks again before assigning any point.
    count = len(bm.verts)
    bm.verts.ensure_lookup_table()
    edits = []
    for start in range(0, count, mesh.CHUNK):
        key = f"p:{start // mesh.CHUNK}"
        if state[key] == previous[key]:
            continue
        size = min(mesh.CHUNK, count - start) * 12
        old, new = (np.frombuffer(mesh._unpack(s[key], size), "<f4").reshape(-1, 3)
                    for s in (previous, state))
        if not np.isfinite(new).all():
            raise ValueError("Non-finite mesh positions")
        for i in np.flatnonzero((old != new).any(axis=1)):
            vertex = bm.verts[start + int(i)]
            if tuple(vertex.co) != tuple(old[i]):
                raise ValueError("Stale edit mesh snapshot")
            edits.append((vertex, tuple(new[i])))
    return edits


_LAYER = {"FLOAT2": "uv", "BYTE_COLOR": "color", "FLOAT_COLOR": "float_color",
          "FLOAT": "float", "INT": "int"}
_FLAGS = {"sharp_face": "smooth", "sharp_edge": "smooth", ".uv_seam": "seam",
          "uv_seam": "seam", "material_index": "material_index"}


def _layout(state):
    return {k: v[:2] for k, v in state.items() if k.startswith("a:")}


def _attributes(bm, state, previous, counts):
    if not any(k.startswith("a:") and v != previous.get(k) for k, v in state.items()):
        return []
    edits, loops = [], None
    attrs = mesh._read_attributes(state, counts, previous)
    sequences = {"POINT": bm.verts, "EDGE": bm.edges, "FACE": bm.faces, "CORNER": bm.loops}
    for name, (domain, kind, prop, values) in attrs.items():
        if values is None:
            continue
        seq = sequences[domain]
        layer = None
        if name not in _FLAGS:
            layer = getattr(seq.layers, _LAYER[kind])[name]
        if domain == "CORNER":
            if loops is None:
                loops = [loop for face in bm.faces for loop in face.loops]
            seq = loops
        else:
            seq.ensure_lookup_table()
        _, dtype, width = mesh._FORMAT[kind]
        old = mesh._unpack(previous["a:" + name][2], values.nbytes)
        old = np.frombuffer(old, dtype).reshape(-1, width)
        new = values.reshape(-1, width)
        for i in np.flatnonzero((old != new).any(axis=1)):
            item = seq[int(i)]
            value = new[i].tolist() if width > 1 else new[i, 0].item()
            edits.append((item, layer, kind, _FLAGS.get(name), value))
    return edits


def _write_attributes(edits):
    for item, layer, kind, field, value in edits:
        if field:
            setattr(item, field, not value if field == "smooth" else value)
        elif kind == "FLOAT2":
            item[layer].uv = value
        else:
            item[layer] = value


def _matches(before, after):
    """Match only unambiguous survivors. Never send or guess another artist's selection."""
    lookup = {}
    for i, key in enumerate(after):
        lookup[key] = i if key not in lookup else None
    result, seen = {}, set()
    for i, key in enumerate(before):
        target = lookup.get(key)
        if target is None:
            continue
        if key in seen:
            result.pop(target, None)
        else:
            result[target] = i
            seen.add(key)
    return {i: j for j, i in result.items()}


def _mapping(old, new, same):
    if same:
        return {domain: {i: i for i in range(count)}
                for domain, count in zip(mesh._DOMAINS, mesh._counts(old))}
    vertices = _matches((tuple(v.co) for v in old.vertices), (tuple(v.co) for v in new.vertices))
    edges = _matches((tuple(sorted(vertices.get(i, -1) for i in edge.vertices)) for edge in old.edges),
                     (tuple(sorted(edge.vertices)) for edge in new.edges))
    faces = _matches((tuple(sorted(vertices.get(i, -1) for i in p.vertices)) for p in old.polygons),
                     (tuple(sorted(p.vertices)) for p in new.polygons))
    corners = {}
    for i, j in faces.items():
        dest = {new.loops[k].vertex_index: k for k in new.polygons[j].loop_indices}
        for k in old.polygons[i].loop_indices:
            corners[k] = dest[vertices[old.loops[k].vertex_index]]
    return {"POINT": vertices, "EDGE": edges, "FACE": faces, "CORNER": corners}


def _local_layers(source, target, mapping):
    for attr in source.attributes:
        if attr.data_type != "BOOLEAN":
            continue
        if attr.name.startswith((".pn.", ".es.", ".vs.")):
            if attr.name[4:] not in target.uv_layers:
                continue
        elif not attr.name.startswith((".hide_", ".select_", ".uv_select_")):
            continue
        field = target.attributes.get(attr.name)
        if field is None:
            field = target.attributes.new(attr.name, "BOOLEAN", attr.domain)
        values = np.empty(len(attr.data), "?")
        attr.data.foreach_get("value", values)
        mapped = np.zeros(len(field.data), "?")
        for i in np.flatnonzero(values):
            j = mapping[attr.domain].get(int(i))
            if j is not None:
                mapped[j] = True
        field.data.foreach_set("value", mapped)
    if source.uv_layers.active and source.uv_layers.active.name in target.uv_layers:
        target.uv_layers.active = target.uv_layers[source.uv_layers.active.name]


def _replace(data, bm, state, previous):
    # Rehearse a structural change on disposable Blender data before invalidating
    # a single live element. Keep a complete local restore point until commit.
    source = bpy.data.meshes.new(".BlendTogether-local")
    target = bpy.data.meshes.new(".BlendTogether-remote")
    try:
        _copy(bm, source)
        if mesh.capture(source) != previous:
            raise ValueError("Stale edit mesh snapshot")
        mesh.apply(target, state)
        same = previous["topology"] == state["topology"]
        mapping = _mapping(source, target, same)
        _local_layers(source, target, mapping)
        trial = bmesh.new()
        check = bpy.data.meshes.new(".BlendTogether-check")
        try:
            trial.from_mesh(target)
            trial.to_mesh(check)
            if mesh.capture(check) != state:
                raise ValueError("Edit mesh would lose data during conversion")
        finally:
            trial.free()
            bpy.data.meshes.remove(check)

        domains = {bmesh.types.BMVert: "POINT", bmesh.types.BMEdge: "EDGE", bmesh.types.BMFace: "FACE"}
        for seq in (bm.verts, bm.edges, bm.faces):
            seq.index_update()
        history = [(domains[type(e)], e.index) for e in bm.select_history]
        active = mapping["FACE"].get(bm.faces.active.index) if bm.faces.active else None
        mode = bm.select_mode.copy()
        try:
            bm.clear()
            bm.from_mesh(target)
            bm.select_mode = mode
            sequences = {"POINT": bm.verts, "EDGE": bm.edges, "FACE": bm.faces}
            for seq in sequences.values():
                seq.ensure_lookup_table()
            bm.faces.active = bm.faces[active] if active is not None else None
            bm.select_history.clear()
            for domain, i in history:
                j = mapping[domain].get(i)
                if j is not None:
                    bm.select_history.add(sequences[domain][j])
            bm.normal_update()
            bmesh.update_edit_mesh(data, loop_triangles=True, destructive=True)
        except Exception:
            bm.clear()
            bm.from_mesh(source)
            bm.select_mode = mode
            bm.normal_update()
            bmesh.update_edit_mesh(data, loop_triangles=True, destructive=True)
            raise
    finally:
        bpy.data.meshes.remove(source)
        bpy.data.meshes.remove(target)


def apply(data, state, previous):
    """Apply a merged snapshot between tools without ever switching modes."""
    bm = _editor(data)
    _check(data, bm)
    counts = _limits(state)
    if not previous or previous.get("shape_layout"):
        raise ValueError("Missing or unsupported edit mesh snapshot")
    if state == previous:
        return
    if state["topology"] != previous["topology"] or _layout(state) != _layout(previous):
        _replace(data, bm, state, previous)
        return
    if counts[:3] != [len(bm.verts), len(bm.edges), len(bm.faces)]:
        raise ValueError("Stale edit mesh dimensions")
    positions = _positions(bm, state, previous)
    attrs = _attributes(bm, state, previous, counts)
    _write_attributes(attrs)
    for vertex, coordinates in positions:
        vertex.co = coordinates
    if positions:
        bm.normal_update()
    bmesh.update_edit_mesh(data, loop_triangles=bool(positions), destructive=False)
