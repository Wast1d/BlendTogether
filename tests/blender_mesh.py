# SPDX-License-Identifier: GPL-3.0-or-later
"""Run from Blender with --background --factory-startup --python-exit-code 1."""

import json
from pathlib import Path
import sys
import zlib
from base64 import b64encode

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


def packed(data):
    return b64encode(zlib.compress(data)).decode()


def run():
    ob = bpy.context.object
    source = ob.data
    source.materials.append(bpy.data.materials.new("Second"))
    source.polygons[0].material_index = 1
    source.vertex_paint_mask_ensure()
    source.attributes[".sculpt_mask"].data[2].value = 0.75
    source.attributes.new(".sculpt_face_set", "INT", "FACE").data[0].value = 2
    source.color_attributes.new("Tint", "BYTE_COLOR", "CORNER").data[2].color = (0.25, 0.3, 0.8, 1)
    source.color_attributes.new("Paint", "FLOAT_COLOR", "POINT").data[0].color = (0.25, 0.4, 0.9, 1)
    source.uv_layers[0].uv[0].vector = (0.125, 0.25)
    source.edges[0].use_seam = True

    target = bpy.data.meshes.new("Receiver")
    for mat in source.materials:
        target.materials.append(mat)
    materials = list(target.materials)
    empty = mesh.capture(target)
    state = json.loads(json.dumps(mesh.capture(source), allow_nan=False))
    mesh.apply(target, state)
    assert mesh.capture(target) == state
    assert target.polygons[0].material_index == 1
    assert target.attributes[".sculpt_mask"].data[2].value == 0.75
    assert target.uv_layers[0].uv[0].vector[0] == 0.125
    assert target.edges[0].use_seam
    assert list(target.materials) == materials

    # Malformed frames must leave existing geometry and layers alone.
    for bad in (
        {"p:0": packed(bytes(100_000))},
        {"p:0": packed(np.full(24, np.nan, dtype="<f4"))},
        {"a:position": state["a:UVMap"]},
        {"a:.sculpt_mask": ["POINT", "FLOAT", packed(np.full(8, 2, "<f4"))]},
        {"topology": {"counts": [2**35, 0, 0, 0], "data": ""}},
        {"topology": {"counts": [2, 1, 0, 0], "data": packed(np.array([1, 2], "<i4"))}},
    ):
        rejected(mesh.apply, target, state | bad)
        assert mesh.capture(target) == state

    # Different axes can merge even within one vertex. A tie only affects
    # the axis both artists actually changed.
    source.vertices[0].co.x = 2.5
    source.vertices[3].co.z = 4
    local = mesh.capture(source)
    target.vertices[0].co.y = -7
    target.vertices[1].co.x = 8
    remote = mesh.capture(target)
    merged = mesh.merge_chunk(state["p:0"], local["p:0"], remote["p:0"])
    assert not mesh.merge_positions(state["p:0"], local["p:0"], remote["p:0"])[1]
    source.vertices[0].co.y = -4
    second, conflict = mesh.merge_positions(state["p:0"], mesh.capture(source)["p:0"], remote["p:0"])
    assert conflict and second == merged
    result = state | {"p:0": merged}
    bpy.ops.object.mode_set(mode="SCULPT")
    assert ob.mode == "SCULPT"
    rejected(mesh.apply, source, empty)
    mesh.apply(source, result, mesh.capture(source))
    assert mesh.capture(source) == result
    bpy.ops.object.mode_set(mode="OBJECT")
    assert source.vertices[0].co.x == 2.5 and source.vertices[0].co.y == -7
    assert source.vertices[1].co.x == 8
    assert source.vertices[3].co.z == 4

    # Dropped layers and changed topology, including wire geometry and empty mesh.
    mesh.apply(target, {k: v for k, v in state.items() if not k.startswith("a:")})
    assert not target.uv_layers and not target.color_attributes
    wire = bpy.data.meshes.new("Wire")
    wire.from_pydata([(i, 0, 0) for i in range(520)], [(0, 1)], [])
    wire_state = mesh.capture(wire)
    assert sum(map(mesh.is_position, wire_state)) == 3
    mesh.apply(target, wire_state)
    assert mesh.capture(target) == wire_state
    wire.vertices[515].co.y = 42
    updated = mesh.capture(wire, wire_state)
    assert [key for key, value in updated.items() if wire_state[key] != value] == ["p:2"]
    mesh.apply(target, updated, wire_state)
    assert mesh.capture(target) == updated
    mesh.apply(target, empty)
    assert mesh.capture(target) == empty
    assert list(target.materials) == materials

    ob.vertex_groups.new(name="Skin")
    rejected(mesh.apply, source, wire_state)
    ob.shape_key_add(name="Basis")
    assert mesh.capture(source)["shape_layout"] == ["Basis"]
    print("Mesh collaboration tests passed")


run()
