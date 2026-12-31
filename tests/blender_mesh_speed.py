# SPDX-License-Identifier: GPL-3.0-or-later
"""Dense mesh snapshots, stale inputs and element-wise layer merges."""

from pathlib import Path
from statistics import median
import sys
import time
from unittest.mock import patch

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import mesh


def rejected(function, *args):
    try:
        function(*args)
    except ValueError:
        return
    raise AssertionError(f"Expected {function.__name__} to reject input")


def merge_layers():
    data = bpy.context.object.data
    data.color_attributes.new("Tint", "FLOAT_COLOR", "POINT")
    data.attributes.new("sharp_edge", "BOOLEAN", "EDGE")
    data.vertex_paint_mask_ensure()
    state = mesh.capture(data)
    counts = state["topology"]["counts"]
    for name in ("UVMap", "Tint", "sharp_edge", ".sculpt_mask"):
        key = "a:" + name
        layer = state[key]
        domain, kind, packed = layer
        _, dtype, count, nbytes = mesh._attr_layout(counts, domain, kind)
        values = np.frombuffer(mesh._unpack(packed, nbytes), dtype)
        assert count >= 4
        ours, theirs, expected = (values.copy() for _ in range(3))
        ours[0] = expected[0] = not values[0] if kind == "BOOLEAN" else 0.125
        theirs[1] = expected[1] = not values[1] if kind == "BOOLEAN" else 0.375
        theirs[-1] = expected[-1] = not values[-1] if kind == "BOOLEAN" else 0.875
        left = [domain, kind, mesh._pack(ours)]
        right = [domain, kind, mesh._pack(theirs)]
        merged, conflict = mesh.merge_attribute(key, layer, left, right, counts)
        assert not conflict and merged == [domain, kind, mesh._pack(expected)]
        if kind != "BOOLEAN":
            ours[-1] = 0.25
            result, conflict = mesh.merge_attribute(key, layer, [domain, kind, mesh._pack(ours)],
                                                    right, counts)
            assert conflict and result == merged
        applied = dict(state, **{key: merged})
        mesh.apply(data, applied, state)
        assert mesh.capture(data) == applied
        mesh.apply(data, state, applied)
        rejected(mesh.merge_attribute, key, layer, left, [domain, kind, "bad"], counts)
        rejected(mesh.merge_attribute, key, layer, left, right, [2**31, 0, 0, 0])
    mask = state["a:.sculpt_mask"]
    for value in (np.nan, 3.0):
        bad = ["POINT", "FLOAT", mesh._pack(np.full(counts[0], value, dtype="<f4"))]
        rejected(mesh.merge_attribute, "a:.sculpt_mask", mask, bad, mask, counts)
    wrong = ["CORNER", "FLOAT2", state["a:UVMap"][2]]
    assert mesh.merge_attribute("a:.sculpt_mask", mask, wrong, mask, counts) == (mask, True)


def timing(fn):
    elapsed = []
    for _ in range(8):
        start = time.perf_counter()
        fn()
        elapsed.append((time.perf_counter() - start) * 1000)
    return round(median(elapsed[1:]), 3)


def immutable_columns():
    count = mesh.CHUNK + 3
    source = np.arange(3 * count, dtype="<f4").reshape(count, 3).copy()
    expected = source.ravel().copy()
    state = {}
    mesh._position_blocks(state, source.ravel(), {})
    source[2] *= -1
    with patch.object(mesh, "_unpack", wraps=mesh._unpack) as decode:
        result = mesh._read_positions(None, [count], state, None)
        assert np.array_equal(result, expected)
        result[4] = -1
        assert np.array_equal(mesh._read_positions(None, [count], state, None), expected)
        assert not decode.called
    # Malformed tails, tuple keys substituted for strings and edits to a
    # cached topology's dimensions must still hit all normal validation.
    rejected(mesh._read_positions, None, [count + 1], state, None)
    rejected(mesh._read_positions, None, [count], state | {"p:1": "bad"}, None)
    rejected(mesh.column_bytes, tuple(state.values()), expected.nbytes)
    state["p:1"] = mesh._pack(np.full(9, np.nan, "<f4"))
    rejected(mesh._read_positions, None, [count], state, None)
    print("Immutable mesh columns and exact block identity passed")


def dense():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=200, y_subdivisions=200)
    data = bpy.context.object.data
    data.color_attributes.new("Tint", "FLOAT_COLOR", "POINT")
    base = mesh.capture(data)
    assert len(data.vertices) > 40000 and "a:UVMap" in base
    with patch.object(mesh, "_pack", wraps=mesh._pack) as encode:
        current = mesh.capture(data, base)
        assert current == base and encode.call_count == 0, encode.call_count
        data.vertices[-1].co.x += 0.25
        edited = mesh.capture(data, current)
        assert encode.call_count == 1, encode.call_count
        assert edited != base
        encode.reset_mock()
        data.uv_layers[0].uv[0].vector = (0.25, 0.75)
        textured = mesh.capture(data, edited)
        assert textured["a:UVMap"] != base["a:UVMap"]
        assert encode.call_count == 1, encode.call_count
    stale = dict(textured)
    stale["topology"] = dict(stale["topology"], data="invalid")
    stale["a:UVMap"] = ["CORNER", "FLOAT2", "invalid"]
    stale["p:0"] = "invalid"
    assert mesh.capture(data, stale) == textured
    rejected(mesh.apply, data, stale, stale)
    rejected(mesh.apply, data, edited, base)
    assert mesh.capture(data) == textured
    with patch.object(mesh, "_unpack", wraps=mesh._unpack) as decode:
        mesh.apply(data, textured, textured)
        assert decode.call_count == 0
        mesh.apply(data, edited, textured)
        assert decode.call_count == 0  # exact UV column already available
        counts = base["topology"]["counts"]
        indices = mesh._read_indices(base["topology"], counts)
        assert len(indices) * 4 == mesh._topology_bytes(counts)
        assert len(mesh._read_positions(None, counts, base, None)) == 3 * counts[0]
        assert decode.call_count == 0
        # The same cached index buffer is invalid with a smaller vertex count.
        rejected(mesh._read_indices, base["topology"], [1, *counts[1:]])
        mesh.apply(data, base, edited)
        assert decode.call_count == 1
    assert mesh.capture(data) == base
    print("Dense mesh", len(data.vertices), "vertices", len(data.loops), "corners",
          "median ms without prior snapshot", timing(lambda: mesh.capture(data)),
          "with snapshot", timing(lambda: mesh.capture(data, base)))
    with patch.object(mesh, "_COLUMNS_BYTES", 1):
        # A cache miss or eviction cannot affect the wire representation.
        mesh._columns.clear()
        mesh._columns_bytes = 0
        assert mesh.capture(data, base) == base
        assert not mesh._columns and mesh._columns_bytes == 0


assert bpy.app.background and not bpy.data.filepath
merge_layers()
immutable_columns()
dense()
print("Mesh buffers, stale snapshot rejection and simultaneous attribute edits passed")
