# SPDX-License-Identifier: GPL-3.0-or-later
"""Native BMesh edit transaction tests."""

import copy
import json
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmesh, mesh, topomerge


def edit(direction=1, operation="extrude"):
    data = bpy.context.object.data
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(data)
    face = max(bm.faces, key=lambda f: direction * f.calc_center_median().z)
    face.select_set(True)
    bm.faces.active = face
    bmesh.update_edit_mesh(data, destructive=False)
    if operation == "extrude":
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, direction)}) == {"FINISHED"}
    elif operation == "delete":
        assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}
    elif operation == "move":
        assert bpy.ops.transform.translate(value=(0, 0, direction * 0.5)) == {"FINISHED"}
    state = editmesh.capture(data)
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == state
    return state


def test_layers(data):
    color = data.color_attributes.new(name="Paint", type="FLOAT_COLOR", domain="POINT")
    for p, c in zip(data.vertices, color.data):
        c.color = (float(p.co.z > 0), 0.125, 0.5, 1)
    data.edges[0].use_seam = True
    base = mesh.capture(data)
    top = edit(1)
    mesh.apply(data, base, top)
    bottom = edit(-1)
    mesh.apply(data, base, bottom)
    result = topomerge.merge(base, top, bottom)
    assert result is not None
    mesh.apply(data, result, base)
    assert mesh.capture(data) == result
    assert data.edges[0].use_seam
    color = data.color_attributes["Paint"]
    for p, c in zip(data.vertices, color.data):
        assert tuple(c.color) == (float(p.co.z > 0), 0.125, 0.5, 1)
    mesh.apply(data, base, result)

    # Moving one UV on a retained face survives extrusion and face reordering.
    low = min(data.polygons, key=lambda p: p.center.z)
    i = low.loop_start
    point = data.loops[i].vertex_index
    data.uv_layers[0].uv[i].vector = (0.25, 0.375)
    uv = mesh.capture(data)
    mesh.apply(data, base, uv)
    result = topomerge.merge(base, top, uv)
    assert result is not None
    mesh.apply(data, result, base)
    low = min(data.polygons, key=lambda p: p.center.z)
    loop = next(i for i in low.loop_indices if data.loops[i].vertex_index == point)
    assert tuple(data.uv_layers[0].uv[loop].vector) == (0.25, 0.375)
    mesh.apply(data, base, result)
    assert topomerge.merge(base, edit(-1, "delete"), uv) is None
    print("Corner UVs, per-point colors and edge seams preserved across topology changes")


def run():
    assert bpy.app.background and not bpy.data.filepath
    data = bpy.context.object.data
    base = mesh.capture(data)
    cases = {}
    for name in ("extrude", "delete", "move"):
        for direction in (1, -1):
            state = edit(direction, name)
            cases[name, direction] = json.loads(json.dumps(state))
            mesh.apply(data, base, state)
            assert mesh.capture(data) == base

    def merged(a, b, counts):
        result = topomerge.merge(base, a, b)
        assert result is not None, (a.keys(), b.keys())
        assert result == topomerge.merge(base, b, a)
        assert result["topology"]["counts"] == counts
        mesh.preflight(data, result, base)
        mesh.apply(data, result, base)
        assert mesh.capture(data) == result
        bpy.ops.object.mode_set(mode="EDIT")
        assert editmesh.capture(data) == result
        bpy.ops.object.mode_set(mode="OBJECT")
        assert mesh.capture(data) == result
        coords = [tuple(v.co) for v in data.vertices]
        mesh.apply(data, base, result)
        assert mesh.capture(data) == base
        return coords

    top = cases["extrude", 1]
    bottom = cases["extrude", -1]
    points = merged(top, bottom, [16, 28, 14, 56])
    assert sorted(p[2] for p in points) == [-2] * 4 + [-1] * 4 + [1] * 4 + [2] * 4
    points = merged(top, cases["move", -1], [12, 20, 10, 40])
    assert sorted(p[2] for p in points) == [-1.5] * 4 + [1] * 4 + [2] * 4
    merged(top, cases["delete", -1], [12, 20, 9, 36])
    merged(cases["delete", 1], cases["delete", -1], [8, 12, 4, 16])
    assert topomerge.merge(base, top, cases["delete", 1]) is None
    assert topomerge.merge(base, top, cases["move", 1]) is None
    assert topomerge.merge(base, top, top) is None
    assert topomerge.merge(base, top, {**bottom, "shape_layout": ["Basis"]}) is None
    assert topomerge.merge(base, top, {**bottom, "p:0": "invalid"}) is None
    bad = copy.deepcopy(top)
    bad["topology"]["counts"] = [900000000, 20, 10, 40]
    assert topomerge.merge(base, bad, bottom) is None
    bad = copy.deepcopy(top)
    topology = bad["topology"]
    raw = mesh._read_indices(topology, topology["counts"]).copy()
    raw[0] = raw[1]
    topology["data"] = mesh._pack(raw)
    assert topomerge.merge(base, bad, bottom) is None
    points = np.frombuffer(mesh._unpack(base["p:0"], 8*12), dtype="<f4").reshape(-1, 3).copy()
    points[0] = points[1]
    assert topomerge.merge({**base, "p:0": mesh._pack(points)}, top, bottom) is None
    assert topomerge.merge(base, top, {**bottom, "p:99": bottom["p:0"]}) is None
    print("Opposite extrusions, deletions and moves round-tripped through native Edit Mode")
    test_layers(data)


run()
