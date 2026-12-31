# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless tests of nonmodal mesh publishing, without a network or UI."""
from pathlib import Path
import sys
from unittest.mock import patch

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmesh, mesh


def rejected(data):
    with patch.object(editmesh.mesh, "capture", side_effect=AssertionError("unexpected copy")):
        try:
            editmesh.capture(data)
        except ValueError:
            return
    raise AssertionError("Expected unsupported input to be rejected")


def editor(bm):
    uv = bm.loops.layers.uv.active
    return (
        tuple(tuple(v.co) for v in bm.verts),
        tuple((e, e.select, e.hide) for seq in (bm.verts, bm.edges, bm.faces) for e in seq),
        tuple(bm.select_history), bm.faces.active,
        tuple((tuple(loop[uv].uv), loop[uv].pin_uv) for f in bm.faces for loop in f.loops),
    )


def receive():
    """Exercise the actual edit cage. Selection and pins belong only to this client."""
    ob = bpy.context.object
    data = ob.data
    data.color_attributes.new(name="Red", type="BYTE_COLOR", domain="CORNER")
    data.color_attributes.new(name="Green", type="FLOAT_COLOR", domain="POINT")
    data.attributes.new("crease_edge", "FLOAT", "EDGE").data[0].value = 0.5
    data.attributes.new("material_index", "INT", "FACE").data[0].value = 3
    data.edges[0].use_seam = True
    data.edges[1].use_edge_sharp = True
    data.attributes.new(".sculpt_mask", "FLOAT", "POINT").data[0].value = 0.3
    data.attributes.new(".sculpt_face_set", "INT", "FACE").data[0].value = 12
    source = data.copy()
    source.vertices[0].co.z = 2
    source.attributes[".sculpt_mask"].data[2].value = 0.125
    source.attributes[".sculpt_face_set"].data[2].value = 3
    source.attributes["material_index"].data[2].value = 2
    source.attributes["sharp_face"].data[2].value = False
    source.edges[2].use_seam = True
    source.edges[3].use_edge_sharp = True
    source.attributes["crease_edge"].data[1].value = 0.75
    source.attributes["Red"].data[2].color_srgb = (0.5, 0.75, 0.22, 0.33)
    source.attributes["Green"].data[2].color = (0.58, 0.22, 0.99, 0.33)
    source.uv_layers[0].uv[2].vector = (0.4, 0.51)
    changed = mesh.capture(source)
    raw = bmesh.new()
    raw.from_mesh(source)
    top = max(raw.faces, key=lambda f: f.calc_center_median().z)
    extruded = bmesh.ops.extrude_face_region(raw, geom=[top])
    moved = [v for v in extruded["geom"] if isinstance(v, bmesh.types.BMVert)]
    bmesh.ops.translate(raw, verts=moved, vec=(0, 0, 1))
    raw.to_mesh(source)
    raw.free()
    grown = mesh.capture(source)
    bpy.data.meshes.remove(source)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(data)
    bottom = min(bm.faces, key=lambda f: f.calc_center_median().z)
    bottom.loops[0][bm.loops.layers.uv.active].pin_uv = True
    v = bottom.verts[0]
    v.select_set(True)
    bm.select_history.add(v)
    bm.faces.active = bottom
    hidden = bottom.verts[1]
    hidden.hide = True
    selected_position, hidden_position = tuple(v.co), tuple(hidden.co)
    bmesh.update_edit_mesh(data)
    before = editmesh.capture(data)
    objects = set(bpy.data.meshes)
    assert editmesh.can_apply(data, changed, before)
    with patch.object(editmesh, "_MAX_VERTS", 9):
        assert not editmesh.can_apply(data, grown, before)
    broken = {**changed, "a:UVMap": ["CORNER", "FLOAT2", "broken"]}
    for bad in (broken, {**grown, "p:0": "truncated"}, {**grown, "shape_layout": ["Basis"]}):
        try:
            editmesh.apply(data, bad, before)
        except ValueError:
            pass
        else:
            raise AssertionError("Malformed mesh accepted")
        assert editmesh.capture(data) == before
        assert set(bpy.data.meshes) == objects
        assert v.is_valid and v.select and bm.faces.active == bottom

    # No rebuilding for edits using the same connectivity and layer layout.
    with patch.object(editmesh, "_replace", side_effect=AssertionError("unexpected rebuild")):
        editmesh.apply(data, changed, before)
    assert editmesh.capture(data) == changed
    assert v.is_valid and bm.select_history.active == v
    assert data.vertices[0].co.z != 2
    for incoming, previous in ((grown, changed), (changed, grown)):
        assert editmesh.can_apply(data, incoming, previous)
        editmesh.apply(data, incoming, previous)
        assert ob.mode == "EDIT" and bpy.context.object == ob
        assert len(data.vertices) == 8
        assert editmesh.capture(data) == incoming
        assert set(bpy.data.meshes) == objects
        assert tuple(bm.select_history.active.co) == selected_position
        assert [tuple(p.co) for p in bm.verts if p.hide] == [hidden_position]
        assert bm.faces.active.calc_center_median().z == -1
        assert bm.faces.active.loops[0][bm.loops.layers.uv.active].pin_uv
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == changed
    assert not editmesh.can_apply(data, grown, changed)
    print("Edit mesh position, UV, color, flags, extrude, delete and local selection passed")


def defaults_and_stale():
    import numpy as np
    data = bpy.context.object.data
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    initial = editmesh.capture(data)
    layer = "a:.uv_seam" if bpy.app.version < (4, 3, 0) else "a:uv_seam"
    absent = np.zeros(len(bm.edges), "?")
    incoming = {**initial, layer: ["EDGE", "BOOLEAN", mesh._pack(absent)]}
    editmesh.apply(data, incoming, initial)
    assert editmesh.capture(data) in (initial, incoming)
    bm.verts.ensure_lookup_table()
    before = editmesh.capture(data)
    coords = np.array([v.co[:] for v in bm.verts], "<f4")
    coords[:, 0] += 5
    bm.verts[-1].co.x += 8
    local = editmesh.capture(data)
    try:
        editmesh.apply(data, {**before, "p:0": mesh._pack(coords)}, before)
    except ValueError:
        pass
    else:
        raise AssertionError("Overwrote unobserved simultaneous edits")
    assert editmesh.capture(data) == local
    bpy.ops.object.mode_set(mode="OBJECT")


def run():
    ob = bpy.context.object
    data = ob.data
    target = bpy.data.meshes.new(".BlendTogether-edit")
    replica = bpy.data.objects.new("Receiver", target)
    bpy.context.scene.collection.objects.link(replica)
    original = mesh.capture(data)
    rejected(data)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    datablocks = set(bpy.data.meshes)
    base = tuple(tuple(v.co) for v in data.vertices)

    def publish(previous):
        before = editor(bm)
        state = editmesh.capture(data, previous)
        assert editor(bm) == before and ob.mode == "EDIT"
        assert set(bpy.data.meshes) == datablocks and bpy.context.object == ob
        assert tuple(tuple(v.co) for v in data.vertices) == base
        mesh.apply(target, state, mesh.capture(target))
        assert mesh.capture(target) == state
        return state

    assert publish(original) == original
    with patch.object(editmesh, "_MAX_VERTS", 2):
        rejected(data)
    with patch.object(mesh, "capture", side_effect=RuntimeError("test")):
        try:
            editmesh.capture(data)
        except RuntimeError as err:
            assert str(err) == "test"
        else:
            raise AssertionError("capture should fail")
    assert set(bpy.data.meshes) == datablocks

    bpy.ops.mesh.select_all(action="DESELECT")
    v = next(iter(bm.verts))
    v.select_set(True)
    bm.select_history.add(v)
    loop = next(iter(bm.faces)).loops[0]
    uv = loop[bm.loops.layers.uv.active]
    uv.uv = (0.25, 0.125)
    uv.pin_uv = True
    bmesh.update_edit_mesh(data, destructive=False)
    state = publish(original)
    assert state["a:UVMap"] != original["a:UVMap"]
    assert tuple(target.uv_layers[0].uv[0].vector) == (0.25, 0.125)

    # Cut the four vertical edges as a ring without invoking the 3D View modal.
    ring = [e for e in bm.edges if e.verts[0].co.z != e.verts[1].co.z]
    bmesh.ops.subdivide_edges(bm, edges=ring, cuts=1, use_grid_fill=True)
    bmesh.update_edit_mesh(data)
    state = publish(state)
    assert len(target.vertices) == 12 and len(target.polygons) == 10

    bpy.ops.mesh.select_all(action="DESELECT")
    bpy.ops.mesh.select_mode(type="FACE")
    top = max(bm.faces, key=lambda f: f.calc_center_median().z)
    top.select_set(True)
    bm.faces.active = top
    bmesh.update_edit_mesh(data)
    bpy.ops.mesh.extrude_region_move(TRANSFORM_OT_translate={"value": (0, 0, 1)})
    state = publish(state)
    assert len(target.vertices) == 16 and max(v.co.z for v in target.vertices) == 2
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.bevel(offset=0.1, segments=2)
    state = publish(state)
    count = len(target.vertices)
    assert count > 16
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.subdivide(number_cuts=1)
    state = publish(state)
    assert len(target.vertices) > count

    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    evaluated = replica.evaluated_get(depsgraph).data
    assert [tuple(v.co) for v in evaluated.vertices] == [tuple(v.co) for v in bm.verts]
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == state
    assert set(bpy.data.meshes) == datablocks

    attr = data.attributes.new("Local", "FLOAT", "POINT")
    bpy.ops.object.mode_set(mode="EDIT")
    rejected(data)
    bpy.ops.object.mode_set(mode="OBJECT")
    data.attributes.remove(data.attributes["Local"])
    ob.shape_key_add(name="Basis")
    keyed = mesh.capture(data)
    bpy.ops.object.mode_set(mode="EDIT")
    assert editmesh.capture(data, keyed) == keyed
    bpy.ops.object.mode_set(mode="OBJECT")
    assert set(bpy.data.meshes) == datablocks
    print("Edit mesh publishing tests passed")


run()
bpy.ops.wm.read_factory_settings(use_empty=False)
receive()
bpy.ops.wm.read_factory_settings(use_empty=False)
defaults_and_stale()
