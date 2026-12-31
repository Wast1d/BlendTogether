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


def edit(direction=1, operation="extrude", x=0):
    data = bpy.context.object.data
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(data)
    faces = [f for f in bm.faces if abs(f.calc_center_median().x - x) <= 1]
    face = max(faces, key=lambda f: direction * f.calc_center_median().z)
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


def first_layers(data):
    base = mesh.capture(data)
    top = edit(1)
    mesh.apply(data, base, top)
    bottom = min(data.polygons, key=lambda p: p.center.z)
    face_sets = np.ones(6, "<i4")
    face_sets[bottom.index] = 3
    mask = np.array([0.625 if v.co.z < 0 else 0 for v in data.vertices], "<f4")
    painted = base | {
        "a:.sculpt_face_set": ["FACE", "INT", mesh._pack(face_sets)],
        "a:.sculpt_mask": ["POINT", "FLOAT", mesh._pack(mask)],
    }
    result = topomerge.merge(base, top, painted)
    assert result and result == topomerge.merge(base, painted, top)
    mesh.apply(data, result, base)
    assert mesh.capture(data) == result
    for v, value in zip(data.vertices, data.attributes[".sculpt_mask"].data):
        assert value.value == (0.625 if v.co.z < 0 else 0)
    for face, value in zip(data.polygons, data.attributes[".sculpt_face_set"].data):
        assert value.value == (3 if face.center.z < -0.75 else 1)
    mesh.apply(data, base, result)
    assert topomerge.merge(base, edit(-1, "delete"), painted) is None
    mesh.apply(data, base)
    # A new UV map has no unique default for the other branch's new loops.
    uv = ["CORNER", "FLOAT2", mesh._pack(np.ones(48, "<f4"))]
    assert topomerge.merge(base, top, base | {"a:Unwrap": uv}) is None
    face_sets[0] = 0
    bad = painted | {"a:.sculpt_face_set": ["FACE", "INT", mesh._pack(face_sets)]}
    assert topomerge.merge(base, top, bad) is None
    assert topomerge.merge(base, top, painted | {"a:.sculpt_mask": ["POINT", "FLOAT", "bad"]}) is None
    print("New masks and face sets followed the opposite extrusion")


def test_rebase(data):
    # Two disconnected cubes in one mesh permit four independent regions.
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.primitive_cube_add(location=(4, 0, 0))
    bpy.ops.object.mode_set(mode="OBJECT")
    base = mesh.capture(data)
    edits = []
    for x, direction in ((0, 1), (0, -1), (4, 1), (4, -1)):
        patch = edit(direction, x=x)
        edits.append(patch)
        mesh.apply(data, base, patch)
        assert mesh.capture(data) == base

    def rebase(old, pending, accepted, count):
        result = topomerge.merge(old, pending, accepted)
        assert result is not None, (count, old["topology"]["counts"])
        assert result == topomerge.merge(old, accepted, pending)
        assert result["topology"]["counts"] == [16+4*count, 24+8*count, 12+4*count, 48+16*count]
        mesh.preflight(data, result, base)
        mesh.apply(data, result, base)
        assert mesh.capture(data) == result
        bpy.ops.object.mode_set(mode="EDIT")
        assert editmesh.capture(data) == result
        bpy.ops.object.mode_set(mode="OBJECT")
        mesh.apply(data, base, result)
        return result

    # As in the relay, each losing sender rebases against each accepted
    # revision, including the case where B's appended points sort before A's.
    a, b, c, d = edits
    ab = rebase(base, b, a, 2)
    ac = rebase(base, c, a, 2)
    ad = rebase(base, d, a, 2)
    abc = rebase(a, ac, ab, 3)
    abd = rebase(a, ad, ab, 3)
    abcd = rebase(ab, abd, abc, 4)
    mesh.apply(data, abcd, base)
    for x in (0, 4):
        z = [v.co.z for v in data.vertices if abs(v.co.x - x) <= 1]
        assert sorted(z) == [-2] * 4 + [-1] * 4 + [1] * 4 + [2] * 4
    mesh.apply(data, base, abcd)
    print("Three sequential rebases of four concurrent extrusions preserved every island")


def test_mixed_faces():
    # Keep untouched triangles, quads and UVs between two separate n-gons.
    obj = bpy.context.object
    data = obj.data = bpy.data.meshes.new("Rings")
    vertices, faces = [], []
    for i, size in enumerate((5, 3, 4, 17)):
        faces.append(list(range(len(vertices), len(vertices) + size)))
        for theta in np.arange(size) * (2 * np.pi / size):
            vertices.append((i * 4 + np.cos(theta), np.sin(theta), 0.0))
    data.from_pydata(vertices, [], faces)
    data.update()
    uv = data.uv_layers.new(name="UVMap")
    for i, item in enumerate(uv.uv):
        item.vector = (i / 64, 0.5)
    base = mesh.capture(data)
    left = edit(1, x=0)
    mesh.apply(data, base, left)
    right = edit(-1, x=12)
    mesh.apply(data, base, right)
    final = topomerge.merge(base, left, right)
    assert final and final == topomerge.merge(base, right, left)
    mesh.apply(data, final, base)
    assert mesh.capture(data) == final
    # Each extrusion of a disconnected polygon retains the bottom cap.
    assert len(data.vertices) == 51 and len(data.polygons) == 28, final["topology"]["counts"]
    for polygon in data.polygons:
        if 3 <= polygon.center.x <= 9:
            for index in polygon.loop_indices:
                expected = data.loops[index].vertex_index / 64
                assert tuple(data.uv_layers[0].uv[index].vector) == (expected, 0.5)
    print("Triangle, quad and n-gon topology preserved through two native extrusions")


def test_points():
    def state(values):
        data = bpy.data.meshes.new("Points")
        try:
            data.from_pydata([(x, 0, 0) for x in values], [], [])
            data.update()
            return mesh.capture(data)
        finally:
            bpy.data.meshes.remove(data)

    original = state([1, 2, 3, 4])
    a, b = state([1, 2, 3]), state([2, 3, 4])
    assert topomerge.merge(original, a, b) == state([2, 3])
    a, b = state([0, 1, 2, 3, 4]), state([1, 2, 3, 4, 5])
    assert topomerge.merge(original, a, b) == state([0, 1, 2, 3, 4, 5])
    assert topomerge.merge(original, a, state([-0.0, 1, 2, 3, 4])) is None
    # Label IDs must not conflate an edit with the surviving prefix.
    assert topomerge.merge(original, a, state([1, 2, 3, 0])) is None
    bad = {**a, "topology": {"counts": [250_001, 0, 0, 0], "data": ""}}
    assert topomerge.merge(original, bad, b) is None
    print("Loose vertex insertions, deletions, signed zero collision and size guard passed")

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

    # An extrusion combined with an unrelated move on one side leaves no
    # reliable way to distinguish additions from replacements.
    points = np.frombuffer(mesh._unpack(top["p:0"], 12*12), dtype="<f4").reshape(-1, 3).copy()
    points[0, 2] += 0.125
    assert topomerge.merge(base, {**top, "p:0": mesh._pack(points)}, bottom) is None
    points[0, 2] -= 0.125
    points[[0, 2]] = points[[2, 0]]
    assert topomerge.merge(base, {**top, "p:0": mesh._pack(points)}, bottom) is None
    print("Opposite extrusions, deletions and moves round-tripped through native Edit Mode")
    first_layers(data)
    test_rebase(data)
    bpy.ops.wm.read_factory_settings(use_empty=False)
    test_layers(bpy.context.object.data)
    test_mixed_faces()
    test_points()


run()
