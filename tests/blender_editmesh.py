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
    bpy.ops.object.mode_set(mode="EDIT")
    rejected(data)
    bpy.ops.object.mode_set(mode="OBJECT")
    assert set(bpy.data.meshes) == datablocks
    print("Edit mesh publishing tests passed")


run()
