# SPDX-License-Identifier: GPL-3.0-or-later
"""Synchronize Blender base meshes. All Blender calls must run on the main thread.

Topology is an atomic field. Position blocks can be merged per vertex ONLY
when all three states have identical topology. Attributes merge per layer.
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
_CACHE_BYTES = 64 * 1024**2
_cache = OrderedDict()
_cache_bytes = 0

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
    """Keep local edits to vertices untouched by the server, including all XYZ."""
    if None in (base, local, remote):
        return remote, True
    blocks = [_unpack(v, CHUNK * 12, exact=False) for v in (base, local, remote)]
    if len(set(map(len, blocks))) != 1 or len(blocks[0]) % 12:
        return remote, True
    a, b, c = (np.frombuffer(raw, "<f4").reshape(-1, 3) for raw in blocks)
    if not all(np.isfinite(v).all() for v in (a, b, c)):
        raise ValueError("Non-finite mesh positions")
    changed = (c != a).any(axis=1)
    overlap = changed & (a != b).any(axis=1) & (b != c).any(axis=1)
    return _pack(np.where(changed[:, None], c, b)), bool(overlap.any())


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
    if op == "foreach_get" and e and ".edge_verts" in mesh.attributes and (
        not n or (".corner_vert" in mesh.attributes and ".corner_edge" in mesh.attributes)
    ):
        # Match Blender's exact C buffer formats to avoid Python conversions per
        # index (on Windows, np.int32 can expose a C long instead of a C int).
        mesh.attributes[".edge_verts"].data.foreach_get("value", buffer[:e].view("i"))
        if n:
            mesh.attributes[".corner_vert"].data.foreach_get("value", buffer[e:e+n].view("i"))
            mesh.attributes[".corner_edge"].data.foreach_get("value", buffer[e+n:e+2*n].view("i"))
            mesh.polygons.foreach_get("loop_start", buffer[e+2*n:].view("I"))
        return
    for data, key, values in (
        (mesh.edges, "vertices", buffer[:e]),
        (mesh.loops, "vertex_index", buffer[e:e+n]),
        (mesh.loops, "edge_index", buffer[e+n:e+2*n]),
        (mesh.polygons, "loop_start", buffer[e+2*n:]),
    ):
        if len(values):
            getattr(data, op)(key, values)


def _topology(mesh):
    counts = _counts(mesh)
    data = np.empty(_topology_bytes(counts) // 4, "<i4")
    _indices(mesh, data, "foreach_get")
    return {"counts": counts, "data": _pack(data)}


def _attr_layout(counts, domain, kind):
    prop, dtype, width = _FORMAT[kind]
    count = counts[_DOMAINS.index(domain)] * width
    return prop, dtype, count, count * np.dtype(dtype).itemsize


def capture(mesh, previous=None, owner_index=None):
    """Return a JSON-safe, flat snapshot. Compression cache is content-addressed."""
    _owners(mesh, owner_index)
    result = {"topology": _topology(mesh)}
    counts = result["topology"]["counts"]
    positions = np.empty(3 * counts[0], "<f4")
    if len(positions):
        mesh.vertices.foreach_get("co", positions)
        if not np.isfinite(positions).all():
            raise ValueError("Non-finite mesh positions")
        for start in range(0, counts[0], CHUNK):
            result[f"p:{start // CHUNK}"] = _pack(positions[3*start:3*(start+CHUNK)])
    size = _topology_bytes(counts) + positions.nbytes
    layers = 0
    for attr in mesh.attributes:
        domain, kind = attr.domain, attr.data_type
        if not _supported(attr.name, domain, kind):
            continue
        prop, dtype, count, nbytes = _attr_layout(counts, domain, kind)
        size += nbytes
        layers += 1
        if size > _MAX_BYTES or layers > 128:
            raise ValueError("Mesh attributes exceed transfer limits")
        values = np.empty(count, dtype)
        if count:
            attr.data.foreach_get(prop, values)
            if not np.isfinite(values).all():
                raise ValueError("Non-finite mesh attribute")
        result["a:" + attr.name] = [domain, kind, _pack(values)]
    shapes.capture(mesh, result)
    return result


def _read_indices(topology, counts):
    raw = _unpack(topology.get("data"), _topology_bytes(counts))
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
        if size > _MAX_BYTES or len(attributes) >= 128 or uvs > 8:
            raise ValueError("Mesh attributes exceed transfer limits")
        values = None
        if previous is None or previous.get(key) != value:
            values = np.frombuffer(_unpack(packed, nbytes), dtype)
            if not np.isfinite(values).all():
                raise ValueError("Non-finite mesh attribute")
            if name == "material_index" and count and (values.min() < 0 or values.max() > 32766):
                raise ValueError("Invalid material index")
            if name == ".sculpt_mask" and count and (values.min() < 0 or values.max() > 1):
                raise ValueError("Invalid sculpt mask")
        attributes[name] = (domain, kind, prop, values)
    return attributes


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


def _check_topology_change(mesh, owners):
    if any(ob.mode != "OBJECT" for ob in owners):
        raise ValueError("Return to Object Mode to receive topology changes")
    if any(m.type == "MULTIRES" for ob in owners for m in ob.modifiers):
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
    current = previous["topology"] if previous is not None else _topology(mesh)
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
    elif _counts(mesh) != counts:
        raise ValueError("Stale mesh snapshot")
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
