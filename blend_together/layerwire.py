# SPDX-License-Identifier: GPL-3.0-or-later
"""Split large mesh layers into independently replaceable relay fields.

In memory, adapters still see a single validated buffer per UV, color, mask
or weight layer. Positions already have their own chunk layout. A transform never needs
to decode an attribute. The relay can assemble a full snapshot for late joins.
"""

from collections import OrderedDict

SIZE = 4096
_LIMIT = 16 * 1024**2
_chunks = OrderedDict()
_whole = {}
_used = 0


def _split(packed, n, mesh):
    """Cache only locally generated encodings, indexed in both directions.

    Acknowledgements and later deltas can reuse the same immutable parts.
    Never accept a peer-supplied hash as proof that any bytes match.
    """
    global _used
    key = (n, packed)
    if key in _chunks:
        _chunks.move_to_end(key)
        return _chunks[key][0]
    raw = mesh.column_bytes(packed, n)
    parts = tuple(mesh._pack(raw[i:i + SIZE]) for i in range(0, n, SIZE))
    size = 512 + len(packed) + sum(96 + len(part) for part in parts)
    if size <= _LIMIT:
        while _used + size > _LIMIT:
            (count, _), (old, cost) = _chunks.popitem(last=False)
            _whole.pop((count, old), None)
            _used -= cost
        _chunks[key] = (parts, size)
        _whole[(n, parts)] = packed
        _used += size
    return parts


def layers(fields, skin=False):
    prefix = "group/" if skin else "a:"
    result = set()
    for name in fields:
        if name.startswith(prefix):
            result.add(name)
        elif name.startswith("q:"):
            _, _, suffix = name[2:].partition(":")
            if not suffix:
                raise ValueError("Invalid attribute block")
            result.add(prefix + suffix)
    return result


def _weight_sizes(state, mesh):
    # Sparse memberships are sorted pairs of uint32 index and float32
    # weight. A 4 KiB field always contains complete records.
    from . import rig
    counts = state["layout"][0]
    mesh._topology_bytes(counts)
    sizes, total = {}, 0
    for key, layer in state.items():
        if not key.startswith("group/"):
            continue
        if not isinstance(layer, list) or len(layer) != 3:
            raise ValueError("Invalid group header")
        locked, count, packed = layer
        if (type(locked) is not bool or type(count) is not int or not 0 <= count <= counts[0]
                or not isinstance(packed, str) or len(sizes) >= rig._MAX_BONES):
            raise ValueError("Invalid group size")
        total += count
        if total > rig._MAX_WEIGHTS:
            raise ValueError("Too many memberships")
        sizes[key] = count * rig._PAIR.size
    return sizes


def _sizes(state, mesh):
    counts = state["topology"]["counts"]
    total = mesh._topology_bytes(counts) + 12 * counts[0]
    sizes = {}
    for key, layer in state.items():
        if not key.startswith("a:"):
            continue
        if not isinstance(layer, list) or len(layer) != 3 or not all(isinstance(s, str) for s in layer):
            raise ValueError("Invalid attribute header")
        domain, kind, _ = layer
        if not mesh._supported(key[2:], domain, kind) or len(sizes) >= 128:
            raise ValueError("Unsupported attribute")
        n = mesh._attr_layout(counts, domain, kind)[-1]
        total += n
        if total > mesh._MAX_BYTES:
            raise ValueError("Oversized attribute data")
        sizes[key] = n
    return sizes


def flatten(state, names, mesh, skin=False):
    if not names or not state:
        return state
    sizes = _weight_sizes(state, mesh) if skin else _sizes(state, mesh)
    prefix_len = 6 if skin else 2
    flat = state.copy()
    for key in names:
        n = sizes.get(key, 0)
        if n <= SIZE:
            continue
        domain, kind, packed = state[key]
        parts = _split(packed, n, mesh)
        flat[key] = [domain, kind, parts[0]]
        for index, part in enumerate(parts[1:], 1):
            flat[f"q:{index}:{key[prefix_len:]}"] = part
    return flat


def expand(state, mesh, names=None, skin=False):
    # A welcome contains only wire fields. On an incremental update, the
    # untouched layers are already in memory as complete packed buffers.
    chunks = {key for key in state if key.startswith("q:")}
    if names is None:
        names = layers(state, skin)
    if not names and not chunks:
        return state
    result = state.copy()
    sizes = _weight_sizes(state, mesh) if skin else _sizes(state, mesh)
    prefix_len = 6 if skin else 2
    for key in names:
        n = sizes.get(key, 0)
        if n <= SIZE:
            continue
        domain, kind, first = state[key]
        parts = [first]
        for offset in range(SIZE, n, SIZE):
            field = f"q:{offset // SIZE}:{key[prefix_len:]}"
            if field not in result:
                raise ValueError("Missing attribute block")
            chunks.remove(field)
            parts.append(result.pop(field))
        if not all(isinstance(part, str) for part in parts):
            raise ValueError("Invalid attribute block")
        packed = _whole.get((n, tuple(parts)))
        if packed is None:
            raw = bytearray()
            for part in parts:
                raw.extend(mesh._unpack(part, min(SIZE, n - len(raw))))
            packed = mesh._pack(raw)
        result[key] = [domain, kind, packed]
    if chunks:
        raise ValueError("Unexpected attribute block")
    return result
