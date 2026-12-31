# SPDX-License-Identifier: GPL-3.0-or-later
"""Synchronize Blender base meshes. All Blender calls must run on the main thread.

For identical topology, three-way merges compare position components and
individual attribute channels. The wire format remains a flat dictionary.
Selections, UV pinning, active layers and modifier output are local.
"""

from base64 import b64decode, b64encode
from collections import OrderedDict
from hashlib import blake2b
import zlib

import bpy
import numpy as np

from . import shapes


CHUNK = 256
_MAX_BYTES = 192 * 1024**2  # Total uncompressed payload per mesh.
_MAX_UVS = 8
_CACHE_BYTES = 64 * 1024**2
_cache = OrderedDict()
_cache_bytes = 0
# A separate bounded cache of original native columns. Keys are immutable
# compressed strings emitted locally. No peer can install unverified bytes.
_COLUMNS_BYTES = 64 * 1024**2
_columns = OrderedDict()
_columns_bytes = 0

# Standard Blender attributes with a fixed domain and storage type.
_STANDARD = {
    ".sculpt_mask": ("POINT", "FLOAT"),
    ".sculpt_face_set": ("FACE", "INT"),
    "material_index": ("FACE", "INT"),
    "sharp_face": ("FACE", "BOOLEAN"),
    "sharp_edge": ("EDGE", "BOOLEAN"),
    ".uv_seam": ("EDGE", "BOOLEAN"),  # Blender 4.2
    "uv_seam": ("EDGE", "BOOLEAN"),
    "crease_edge": ("EDGE", "FLOAT"),
    "crease_vert": ("POINT", "FLOAT"),
    "bevel_weight_edge": ("EDGE", "FLOAT"),
    "bevel_weight_vert": ("POINT", "FLOAT"),
}
_FORMAT = {
    "FLOAT": ("value", "<f4", 1),
    "INT": ("value", "<i4", 1),
    "BOOLEAN": ("value", "?", 1),
    "FLOAT2": ("vector", "<f4", 2),
    "FLOAT_COLOR": ("color", "<f4", 4),
    "BYTE_COLOR": ("color_srgb", "<f4", 4),
}
_DOMAINS = ("POINT", "EDGE", "FACE", "CORNER")


def _pack(raw):
    # Reuse compressed geometry between ticks. Never trust a peer-supplied digest.
    global _cache_bytes
    key = blake2b(raw, digest_size=24).digest()
    encoded = _cache.get(key)
    if encoded is not None:
        _cache.move_to_end(key)
        return encoded
    encoded = b64encode(zlib.compress(raw, 1)).decode("ascii")
    cost = len(encoded) + 200
    if cost <= _CACHE_BYTES:
        while _cache_bytes + cost > _CACHE_BYTES:
            _cache_bytes -= len(_cache.popitem(last=False)[1]) + 200
        _cache[key] = encoded
        _cache_bytes += cost
    return encoded


def _remember(key, values):
    global _columns_bytes
    if values.nbytes < CHUNK * 4 or values.nbytes > _COLUMNS_BYTES or key in _columns:
        return
    size = values.nbytes + 512
    size += sum(len(s) + 80 for s in key) if isinstance(key, tuple) else len(key)
    if size > _COLUMNS_BYTES:
        return
    while _columns_bytes + size > _COLUMNS_BYTES:
        _columns_bytes -= _columns.popitem(last=False)[1][1]
    # The caller may still own the array behind a flattened view. A later
    # sculpt move must not mutate bytes stored under an earlier wire key.
    if not values.flags.owndata:
        values = values.copy()
    values.flags.writeable = False
    _columns[key] = (values, size)
    _columns_bytes += size


def _cached(key, values):
    entry = _columns.get(key)
    if entry:
        old = entry[0]
        if old.dtype == values.dtype and old.shape == values.shape:
            _columns.move_to_end(key)
            return old
    return None


def _column(values, previous):
    if values.nbytes < CHUNK * 4:
        return _pack(values)
    if type(previous) is str:
        old = _cached(previous, values)
        # Match the raw representation too, including the sign of zero.
        if old is not None and np.array_equal(old.view("u1"), values.view("u1")):
            return previous
    packed = _pack(values)
    _remember(packed, values)
    return packed


def column_bytes(packed, size):
    """Reuse a local, immutable column when preparing sparse attribute updates."""
    if type(packed) is not str:
        raise ValueError("Invalid mesh column")
    entry = _columns.get(packed)
    if entry and entry[0].nbytes == size:
        _columns.move_to_end(packed)
        return memoryview(entry[0]).cast("B")
    return memoryview(_unpack(packed, size))


def _unpack(value, limit, exact=True):
    if not isinstance(value, str) or len(value) > limit * 2 + 128:
        raise ValueError("Invalid mesh block")
    stream = zlib.decompressobj()
    try:
        raw = stream.decompress(b64decode(value, validate=True), limit + 1)
    except (zlib.error, ValueError) as exc:
        raise ValueError("Corrupt mesh block") from exc
    if (len(raw) > limit or (exact and len(raw) != limit)
            or not stream.eof or stream.unused_data):
        raise ValueError("Incorrect mesh block size")
    return raw


def is_position(key):
    if key.startswith("kp:"):
        parts = key.split(":")
        return len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit()
    return key.startswith("p:") and key[2:].isdigit()


def merge_chunk(base, local, remote):
    return merge_positions(base, local, remote)[0]


def merge_positions(base, local, remote):
    """Different axes on a single vertex can be edited independently."""
    if None in (base, local, remote):
        return remote, True
    blocks = [_unpack(v, CHUNK * 12, exact=False) for v in (base, local, remote)]
    if len(set(map(len, blocks))) != 1 or len(blocks[0]) % 12:
        return remote, True
    a, b, c = (np.frombuffer(raw, "<f4").reshape(-1, 3) for raw in blocks)
    if not all(np.isfinite(v).all() for v in (a, b, c)):
        raise ValueError("Non-finite mesh positions")
    return _merge_components(a, b, c, local, remote)


def _merge_components(a, b, c, local, remote):
    # Bound temporary masks for large UV and color buffers. Compare each
    # scalar against the shared ancestor, keeping the server on a true tie.
    result = None
    conflict = False
    step = 256 * 1024
    for start in range(0, len(a), step):
        region = slice(start, start + step)
        old, ours, theirs = a[region], b[region], c[region]
        different = (ours != old) & (ours != theirs)
        if not different.any():
            continue
        taken = theirs != old
        conflict |= bool((taken & different).any())
        keep = different & ~taken
        if keep.any():
            if result is None:
                result = c.copy()
            np.copyto(result[region], ours, where=keep)
    if result is None:
        return remote, conflict
    if np.array_equal(result, b):
        return local, conflict
    return _pack(result), conflict


def _distinct_face_sets(old, ours, theirs, packed):
    # Blender allocates a new set after the last ID. Two artists may create
    # the same number on opposite sides. Preserve existing IDs, and preserve
    # common paint when a new set actually overlaps on the two branches.
    last = max(1, int(old.max(initial=1)))
    if ours.max(initial=1) <= last or theirs.max(initial=1) <= last:
        return ours, packed
    indices = np.flatnonzero(ours > last)
    ids = ours[indices]
    common = np.intersect1d(ids, theirs[theirs > last])
    separate = np.setdiff1d(common, ids[theirs[indices] == ids])
    if not len(separate):
        return ours, packed
    maximum = max(int(ours.max()), int(theirs.max()))
    if maximum + len(separate) >= np.iinfo("<i4").max:
        return None, None  # Cannot reserve a new ID and a safe next one for Blender.
    renamed = ours.copy()
    affected = indices[np.isin(ids, separate)]
    renamed[affected] = maximum + 1 + np.searchsorted(separate, ours[affected])
    return renamed, _pack(renamed)


def _new_map(ours, theirs, local, remote, kind):
    """Combine sparse writes on newly allocated blank UV and paint layers."""
    # Unlike a scalar flag, the origin used by a copied or unwrapped map is
    # unknown. Require a strict majority of Blender's blank value on *each*
    # branch. Keep competing coordinates or colors as whole elements.
    width = _FORMAT[kind][2]
    blank = 0 if kind == "FLOAT2" else 1
    left, right = ours.reshape(-1, width), theirs.reshape(-1, width)
    size = len(left)
    local_count = remote_count = 0
    collision = False
    result = None
    step = (256 * 1024) // width
    for start in range(0, size, step):
        region = slice(start, start + step)
        a, b = left[region], right[region]
        painted = np.any(a != blank, axis=1)
        taken = np.any(b != blank, axis=1)
        local_count += np.count_nonzero(painted)
        remote_count += np.count_nonzero(taken)
        if max(local_count, remote_count) * 2 >= size:
            return remote, True
        collision |= bool(np.any(painted & taken & np.any(a != b, axis=1)))
        keep = painted & ~taken
        if keep.any():
            if result is None:
                result = right.copy()
            np.copyto(result[region], a, where=keep[:, None])
    if result is None:
        return remote, collision
    if np.array_equal(result, left):
        return local, collision
    return [*local[:2], _pack(result)], collision


def merge_attribute(key, base, local, remote, counts):
    """Merge a supported attribute on unchanged topology, including UV and color channels."""
    topology_bytes = _topology_bytes(counts)
    layers = (base, local, remote)
    present = [v for v in layers if v is not None]
    if (not key.startswith("a:") or not present or
            any(not isinstance(v, list) or len(v) != 3 or
                not all(isinstance(s, str) for s in v) for v in present)):
        raise ValueError("Invalid mesh layer")
    name = key[2:]
    # A missing mask means unmasked, including after Blender's clear mask
    # operator removes the attribute. Native first face sets start from ID 1.
    # Only use implicit backgrounds on first creation. A dropped map
    # competing with paint is still a deletion conflict. Material indices
    # can refer to competing slot lists and require a shared ancestor.
    first = base is None and local is not None and remote is not None and name != "material_index"
    first_sets = name == ".sculpt_face_set" and first
    if len(present) != 3 and name != ".sculpt_mask" and not first:
        return remote, True
    if any(v[:2] != present[0][:2] for v in present[1:]):
        return remote, True
    domain, kind = present[0][:2]
    if not _supported(name, domain, kind):
        raise ValueError("Unsupported mesh layer")
    _, dtype, count, nbytes = _attr_layout(counts, domain, kind)
    if topology_bytes + 12 * counts[0] + nbytes > _MAX_BYTES:
        raise ValueError("Mesh attributes exceed transfer limits")
    default = 1 if first_sets else 0
    a, b, c = (_decode_attribute(name, v[2], dtype, count, nbytes) if v is not None else
               np.broadcast_to(np.array(default, dtype), (count,)) for v in layers)
    if first and kind in {"FLOAT2", "FLOAT_COLOR", "BYTE_COLOR"}:
        return _new_map(b, c, local, remote, kind)
    ours, theirs = local and local[2], remote and remote[2]
    if name == ".sculpt_face_set":
        if first_sets and (b.min(initial=1) < 1 or c.min(initial=1) < 1):
            return remote, True
        b, ours = _distinct_face_sets(a, b, c, ours)
        if b is None:
            return remote, True
    blob, conflict = _merge_components(a, b, c, ours, theirs)
    return ([domain, kind, blob] if blob is not None else None), conflict


def _owners(mesh, owner_index=None):
    if mesh.is_editmode or mesh.library or not mesh.is_editable or mesh.override_library:
        raise ValueError("Mesh requires editable base geometry outside Edit Mode")
    owners = (owner_index.get(mesh.session_uid, ()) if owner_index is not None else
              [ob for ob in bpy.data.objects if ob.type == "MESH" and ob.data == mesh])
    for ob in owners:
        if ob.use_dynamic_topology_sculpting:
            raise ValueError("Publish Dyntopo or leave Sculpt Mode to send the new topology")
    return owners


def _supported(name, domain, kind):
    if name in _STANDARD:
        return (domain, kind) == _STANDARD[name]
    if (not name or name.startswith(".") or "\0" in name
            or len(name.encode("utf8")) > 63 or name in {"position", "id", "normal"}):
        return False
    return ((domain == "CORNER" and kind == "FLOAT2")
            or (domain in {"POINT", "CORNER"} and kind in {"FLOAT_COLOR", "BYTE_COLOR"}))


def _counts(mesh):
    return [len(mesh.vertices), len(mesh.edges), len(mesh.polygons), len(mesh.loops)]


def _topology_bytes(counts):
    if (not isinstance(counts, list) or len(counts) != 4
            or any(type(n) is not int or n < 0 for n in counts)):
        raise ValueError("Invalid mesh dimensions")
    vertices, edges, faces, loops = counts
    size = 4 * (2 * edges + 2 * loops + faces)
    if (size + vertices * 12 > _MAX_BYTES or faces * 3 > loops
            or bool(faces) != bool(loops) or (edges and vertices < 2)
            or (loops and not edges)):
        raise ValueError("Invalid or oversized mesh")
    return size


def _indices(mesh, buffer, op):
    e = 2 * len(mesh.edges)
    n = len(mesh.loops)
    if e and ".edge_verts" in mesh.attributes and (
        not n or (".corner_vert" in mesh.attributes and ".corner_edge" in mesh.attributes)
    ):
        # Match Blender's exact C buffer formats to avoid Python conversions per
        # index (on Windows, np.int32 can expose a C long instead of a C int).
        getattr(mesh.attributes[".edge_verts"].data, op)("value", buffer[:e].view("i"))
        if n:
            getattr(mesh.attributes[".corner_vert"].data, op)("value", buffer[e:e+n].view("i"))
            getattr(mesh.attributes[".corner_edge"].data, op)("value", buffer[e+n:e+2*n].view("i"))
            getattr(mesh.polygons, op)("loop_start", buffer[e+2*n:].view("I"))
        return
    for data, key, values in (
        (mesh.edges, "vertices", buffer[:e]),
        (mesh.loops, "vertex_index", buffer[e:e+n]),
        (mesh.loops, "edge_index", buffer[e+n:e+2*n]),
        (mesh.polygons, "loop_start", buffer[e+2*n:]),
    ):
        if len(values):
            getattr(data, op)(key, values)


def _topology(mesh, previous=None):
    counts = _counts(mesh)
    data = np.empty(_topology_bytes(counts) // 4, "<i4")
    _indices(mesh, data, "foreach_get")
    prior = previous.get("data") if isinstance(previous, dict) else None
    return {"counts": counts, "data": _column(data, prior)}


def _attr_layout(counts, domain, kind):
    prop, dtype, width = _FORMAT[kind]
    count = counts[_DOMAINS.index(domain)] * width
    return prop, dtype, count, count * np.dtype(dtype).itemsize


def _position_blocks(result, positions, previous, prefix="p:"):
    stride = CHUNK * 3
    if len(positions) <= stride:
        result[prefix + "0"] = _column(positions, previous.get(prefix + "0"))
        return
    keys = [f"{prefix}{i // stride}" for i in range(0, len(positions), stride)]
    packed = tuple(previous.get(k) for k in keys)
    old = _cached(packed, positions) if all(type(v) is str for v in packed) else None
    if old is not None:
        # One bulk comparison replaces one hash per block when only a few
        # vertices moved. An edited tail block need not have CHUNK vertices.
        diff = positions.view("u4") != old.view("u4")
        result.update(zip(keys, packed))
        if not diff.any():
            return
        changed = np.flatnonzero(np.logical_or.reduceat(diff, np.arange(0, len(diff), stride)))
    else:
        changed = range(len(keys))
    for i in changed:
        result[keys[i]] = _pack(positions[i*stride:(i+1)*stride])
    _remember(tuple(result[k] for k in keys), positions)


def capture(mesh, previous=None, owner_index=None):
    """Read fresh native arrays. Only reuse compressed data after a byte comparison."""
    _owners(mesh, owner_index)
    previous = previous if isinstance(previous, dict) else {}
    result = {"topology": _topology(mesh, previous.get("topology"))}
    counts = result["topology"]["counts"]
    positions = np.empty(3 * counts[0], "<f4")
    if len(positions):
        mesh.vertices.foreach_get("co", positions)
        if not np.isfinite(positions).all():
            raise ValueError("Non-finite mesh positions")
        _position_blocks(result, positions, previous)
    size = _topology_bytes(counts) + positions.nbytes
    layers = uvs = 0
    for attr in mesh.attributes:
        domain, kind = attr.domain, attr.data_type
        if not _supported(attr.name, domain, kind):
            continue
        prop, dtype, count, nbytes = _attr_layout(counts, domain, kind)
        size += nbytes
        layers += 1
        # Generic FLOAT2 attributes can bypass Blender's UV creation
        # limit. Do not send a layout that a receiver cannot apply.
        uvs += kind == "FLOAT2"
        if size > _MAX_BYTES or layers > 128 or uvs > _MAX_UVS:
            raise ValueError("Mesh attributes exceed transfer limits")
        values = np.empty(count, dtype)
        if count:
            attr.data.foreach_get(prop, values)
            if not np.isfinite(values).all():
                raise ValueError("Non-finite mesh attribute")
        key = "a:" + attr.name
        layer = previous.get(key)
        prior = layer[2] if isinstance(layer, list) and len(layer) == 3 else None
        result[key] = [domain, kind, _column(values, prior)]
    shapes.capture(mesh, result, previous)
    return result


def _read_indices(topology, counts):
    raw = column_bytes(topology.get("data"), _topology_bytes(counts))
    data = np.frombuffer(raw, "<i4")
    vertices, edges, faces, loops = counts
    if len(data) and data.min() < 0:
        raise ValueError("Negative mesh index")
    offset = edges * 2 + loops
    if offset and data[:offset].max() >= vertices:
        raise ValueError("Invalid vertex index")
    if faces:
        starts = data[offset+loops:]
        if (data[offset:offset+loops].max() >= edges or starts[0] != 0
                or starts[-1] > loops - 3 or (np.diff(starts) < 3).any()):
            raise ValueError("Invalid face layout")
    return data


def _read_positions(mesh, counts, state, previous):
    n = counts[0]
    # Complete reads are frequent during topology reconciliation. Match
    # every encoded block against the exact tuple produced locally. Sparse
    # reads still start from the recipient's live coordinates.
    if previous is None and CHUNK < n <= _COLUMNS_BYTES // 12:
        packed = tuple(state.get(f"p:{i}") for i in range((n + CHUNK - 1) // CHUNK))
        if all(type(block) is str for block in packed):
            entry = _columns.get(packed)
            if entry and entry[0].dtype == "<f4" and entry[0].shape == (3 * n,):
                if not np.isfinite(entry[0]).all():
                    raise ValueError("Non-finite mesh positions")
                _columns.move_to_end(packed)
                return entry[0].copy()
    result = None
    for start in range(0, n, CHUNK):
        key = f"p:{start // CHUNK}"
        if key not in state:
            raise ValueError("Missing position block")
        if previous is not None and previous.get(key) == state[key]:
            continue
        if result is None:
            result = np.empty(n * 3, "<f4")
            if previous is not None:
                mesh.vertices.foreach_get("co", result)
        block = result[3*start:3*(start+CHUNK)]
        block[:] = np.frombuffer(_unpack(state[key], block.nbytes), "<f4")
        if not np.isfinite(block).all():
            raise ValueError("Non-finite mesh positions")
    return result


def _decode_attribute(name, packed, dtype, count, nbytes):
    values = np.frombuffer(column_bytes(packed, nbytes), dtype)
    if not np.isfinite(values).all():
        raise ValueError("Non-finite mesh attribute")
    if dtype == "?" and count and values.view("u1").max() > 1:
        raise ValueError("Invalid boolean mesh attribute")
    if name == "material_index" and count and (values.min() < 0 or values.max() > 32766):
        raise ValueError("Invalid material index")
    if name == ".sculpt_mask" and count and (values.min() < 0 or values.max() > 1):
        raise ValueError("Invalid sculpt mask")
    return values


def _read_attributes(state, counts, previous):
    size = _topology_bytes(counts) + 12 * counts[0]
    attributes = {}
    uvs = 0
    for key, value in state.items():
        if not key.startswith("a:"):
            continue
        name = key[2:]
        if (not isinstance(value, list) or len(value) != 3
                or not all(isinstance(s, str) for s in value)):
            raise ValueError("Invalid mesh layer")
        domain, kind, packed = value
        if not _supported(name, domain, kind):
            raise ValueError("Unsupported mesh layer")
        prop, dtype, count, nbytes = _attr_layout(counts, domain, kind)
        size += nbytes
        uvs += kind == "FLOAT2"
        if size > _MAX_BYTES or len(attributes) >= 128 or uvs > _MAX_UVS:
            raise ValueError("Mesh attributes exceed transfer limits")
        values = None
        if previous is None or previous.get(key) != value:
            values = _decode_attribute(name, packed, dtype, count, nbytes)
        attributes[name] = (domain, kind, prop, values)
    return attributes


def valid_layer_layout(state):
    """Check the combined domains and limits without decoding layer data."""
    try:
        _read_attributes(state, state["topology"]["counts"], state)
    except (ValueError, KeyError, TypeError, IndexError):
        return False
    return True


def _build(mesh, counts, indices, positions):
    v, e, f, n = counts
    if v:
        mesh.vertices.add(v)
        mesh.vertices.foreach_set("co", positions)
    if e:
        mesh.edges.add(e)
    if n:
        mesh.loops.add(n)
        mesh.polygons.add(f)
    _indices(mesh, indices, "foreach_set")


def _check_topology_change(mesh, owners, *, staged_grids=False):
    if any(ob.mode != "OBJECT" for ob in owners):
        raise ValueError("Return to Object Mode to receive topology changes")
    if not staged_grids and any(m.type == "MULTIRES" for ob in owners for m in ob.modifiers):
        raise ValueError("Cannot change topology underneath Multires grids")
    if mesh.has_custom_normals or len(mesh.skin_vertices):
        raise ValueError("Topology replacement would discard local mesh data")
    for attr in mesh.attributes:
        if (not attr.is_required and not attr.name.startswith((".select_", ".uv_select_"))
                and not _supported(attr.name, attr.domain, attr.data_type)):
            raise ValueError(f"Topology replacement would discard {attr.name}")


def _prepare(mesh, state, previous, skin):
    owners = _owners(mesh)
    topology = state.get("topology")
    if not isinstance(topology, dict):
        raise ValueError("Missing mesh topology")
    counts = topology.get("counts")
    _topology_bytes(counts)
    if previous is not None:
        # A stale caller must never suppress validation or replace intervening
        # local edits. Compare the native columns before skipping any blocks.
        if (not isinstance(previous, dict) or
                previous != capture(mesh, previous, {mesh.session_uid: owners})):
            raise ValueError("Stale mesh snapshot")
        current = previous["topology"]
    else:
        current = _topology(mesh)
    rebuild = current != topology
    shape_plan = shapes.prepare(mesh, owners, state, previous, counts[0], rebuild)
    weights = indices = None
    if rebuild:
        _check_topology_change(mesh, owners)
        previous = None
        indices = _read_indices(topology, counts)
        if any(o.vertex_groups for o in owners):
            if len(owners) != 1:
                raise ValueError("Weighted topology requires a single-user mesh")
            from . import rig
            weights = rig.validate_rebuild(owners[0], skin, counts, indices)
    positions = _read_positions(mesh, counts, state, previous)
    attributes = _read_attributes(state, counts, previous)
    remove = []
    for attr in mesh.attributes:
        layout = (attr.domain, attr.data_type)
        if _supported(attr.name, *layout):
            if attributes.get(attr.name, ())[:2] != layout:
                remove.append(attr.name)
        elif attr.name in attributes:
            raise ValueError(f"Conflicting local attribute {attr.name}")
    if rebuild:
        # Validate duplicates and corner/edge correspondence before changing user data.
        probe = bpy.data.meshes.new(".BlendTogether-check")
        try:
            _build(probe, counts, indices, positions)
            if probe.validate():
                raise ValueError("Invalid mesh connectivity")
        finally:
            bpy.data.meshes.remove(probe)
    return owners, counts, rebuild, indices, positions, attributes, remove, shape_plan, weights


def preflight(mesh, state, previous=None, skin=None):
    """Run all checks before a topology operation can remove a local modifier."""
    _prepare(mesh, state, previous, skin)


def apply(mesh, state, previous=None, skin=None):
    """Apply merged state. Optional previous must be a fresh capture of this mesh."""
    (owners, counts, rebuild, indices, positions, attributes,
     remove, shape_plan, weights) = _prepare(mesh, state, previous, skin)
    # Avoid an otherwise redundant depsgraph and GPU invalidation.
    if previous is not None and state == previous:
        return
    # Backups only belong to a validated commit, never to preflight.
    shapes.preserve_removed(mesh, state, previous, rebuild)
    if rebuild:
        if mesh.shape_keys:
            owners[0].shape_key_clear()
        mesh.clear_geometry()
        _build(mesh, counts, indices, positions)
    else:
        if positions is not None:
            mesh.vertices.foreach_set("co", positions)
        for name in remove:
            mesh.attributes.remove(mesh.attributes[name])
    for name, (domain, kind, prop, values) in attributes.items():
        if values is None:
            continue
        layer = mesh.attributes.get(name)
        if layer is None:
            layer = mesh.attributes.new(name=name, type=kind, domain=domain)
        if len(values):
            layer.data.foreach_set(prop, values)
    if weights is not None:
        from . import rig
        rig._apply_weights(owners[0], weights, {})
    shapes.apply(shape_plan, state)
    mesh.update(calc_edges_loose=rebuild)
    mesh.update_gpu_tag()
