# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless shape key round trips through real wrapped edit meshes."""
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import animation, editkeys, mesh, sync


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("Invalid live shape key update was accepted")


def changes(before, after):
    return {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}


def enter(obj, index):
    obj.active_shape_key_index = index
    if obj.mode != "EDIT":
        assert bpy.ops.object.mode_set(mode="EDIT") == {"FINISHED"}
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    return bm


def apply(obj, bm, state, previous):
    data = obj.data
    selected = obj.active_shape_key_index
    assert editkeys.can_apply(data, bm, state, previous)
    plan = editkeys.prepare(data, bm, state, previous)
    editkeys.apply(data, bm, plan)
    assert bm.is_valid and bm.is_wrapped and data.is_editmode and obj.active_shape_key_index == selected
    actual = editkeys.capture(data, bm, previous)
    assert actual == state, changes(actual, state)


def branch(obj, old, index, axis, distance):
    bm = enter(obj, index)
    data = obj.data
    v = bm.verts[0]
    v.co[axis] += distance
    bmesh.update_edit_mesh(data, destructive=False)
    before = [tuple(v[layer]) for layer in bm.verts.layers.shape.values()]
    state = editkeys.capture(data, bm, old)
    assert [tuple(v[layer]) for layer in bm.verts.layers.shape.values()] == before
    assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
    assert mesh.capture(data) == state
    mesh.apply(data, old, state)
    return state


def merge(old, left, right):
    conflicts = set()
    merged = sync.merge("mesh/Live", old, left, right, conflicts, mesh)
    assert not conflicts and merged == sync.merge("mesh/Live", old, right, left, conflicts, mesh)
    return merged


def simultaneous():
    obj = bpy.context.object
    data = obj.data
    basis = obj.shape_key_add(name="Basis")
    mouth = obj.shape_key_add(name="Mouth", from_mix=False)
    smile = obj.shape_key_add(name="Smile 左", from_mix=False)
    mouth.data[0].co.x += 0.25
    smile.data[0].co.y += 0.5
    smile.relative_key = mouth
    weights = obj.vertex_groups.new(name="Skin")
    weights.add([0], 0.75, "REPLACE")
    detail = obj.modifiers.new("Detail", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=detail.name, mode="CATMULL_CLARK") == {"FINISHED"}
    before = mesh.capture(data)
    blocks = set(bpy.data.shape_keys)
    meshes = set(bpy.data.meshes)
    # Different artists have different active shape keys on the same vertex.
    left = branch(obj, before, 1, 0, 0.5)
    right = branch(obj, before, 2, 1, 0.25)
    assert changes(left, before) == {"kp:1:0", "kp:2:0"}
    assert changes(right, before) == {"kp:2:0"}
    state = merge(before, left, right)
    state["shape_value:2"] = 0.375
    state["shape:2"] = dict(state["shape:2"], slider_min=-1.0, mute=True)
    for i, current in ((1, left), (2, right)):
        bm = enter(obj, i)
        v = bm.verts[0]
        v.select_set(True)
        bm.select_history.add(v)
        v.co[i-1] += 0.5 if i == 1 else 0.25
        assert editkeys.capture(data, bm, before) == current
        apply(obj, bm, state, current)
        assert v.select and bm.select_history.active == v
        assert smile.mute and smile.value == 0.375 and smile.slider_min == -1
        # Switching the local active key flushes offsets. There must be no
        # duplicate propagation of any relative component.
        other = enter(obj, 3-i)
        assert editkeys.capture(data, other) == state
        assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
        assert mesh.capture(data) == state
        if i == 1:
            mesh.apply(data, before, state)
    assert set(bpy.data.shape_keys) == blocks and set(bpy.data.meshes) == meshes
    assert detail.total_levels == 1 and weights.weight(0) == 0.75

    # A basis change and a relative key change can coexist at one vertex.
    base = branch(obj, state, 0, 2, 0.25)
    right = branch(obj, state, 2, 1, 0.125)
    assert {"p:0", "kp:0:0", "kp:1:0", "kp:2:0"} == changes(state, base)
    merged = merge(state, base, right)
    bm = enter(obj, 0)
    bm.verts[0].co.z += 0.25
    assert editkeys.capture(data, bm, state) == base
    apply(obj, bm, merged, base)
    assert tuple(bm.verts[0].co) == tuple(bm.verts[0][bm.verts.layers.shape[basis.name]])
    assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
    assert mesh.capture(data) == merged

    # Invalid updates are rejected before any key is written.
    bm = enter(obj, 2)
    for bad in (dict(shape_layout=["Basis"]), {"kp:2:0": "bad"}, {"shape_value:2": 1e4},
                {"kp:1:0": mesh._pack(np.full(len(bm.verts)*3, np.nan, "<f4"))},
                {"shape:2": dict(merged["shape:2"], relative=0)}, {"p:0": "invalid"}):
        reject(editkeys.prepare, data, bm, merged | bad, merged)
        assert editkeys.capture(data, bm, merged) == merged
    bm.verts[0].co.x += 0.125
    reject(editkeys.prepare, data, bm, base, merged)
    bm.verts[0].co.x -= 0.125
    inactive = bm.verts.layers.shape[mouth.name]
    bm.verts[0][inactive].x += 0.125
    reject(editkeys.prepare, data, bm, base, merged)
    bm.verts[0][inactive].x -= 0.125
    assert editkeys.capture(data, bm) == merged
    bm.verts.new((1, 2, 3))
    assert not editkeys.can_apply(data, bm, merged, merged)
    reject(editkeys.capture, data, bm, merged)
    assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
    print("Different active shapes, nested relative keys, switches and stale update checks passed")


def dense():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=225, y_subdivisions=225)
    obj = bpy.context.object
    data = obj.data
    obj.shape_key_add(name="Basis")
    eye = obj.shape_key_add(name="Lid", from_mix=False)
    obj.shape_key_add(name="Brow", from_mix=False)
    group = obj.vertex_groups.new(name="Skin")
    group.add([0, 1, 2], 0.75, "REPLACE")
    eye.value = 0.5
    eye.keyframe_insert(data_path="value", frame=1)
    eye.value = 0.75
    eye.keyframe_insert(data_path="value", frame=8)
    bpy.context.scene.frame_set(1)
    curve = animation.capture(data.shape_keys)
    actions = set(bpy.data.actions)
    original = mesh.capture(data)
    assert len(data.vertices) > 50_000
    bm = enter(obj, 1)
    with patch.object(mesh, "_pack", wraps=mesh._pack) as encode:
        assert editkeys.capture(data, bm, original) == original
        assert encode.call_count == 0
        bm.verts[-1].co.x += 0.25
        first = editkeys.capture(data, bm, original)
        assert encode.call_count == 1, encode.call_count
    assert changes(first, original) == {f"kp:1:{(len(bm.verts)-1)//mesh.CHUNK}"}
    bm.verts[0].co.z += 0.5
    second = editkeys.capture(data, bm, first)
    bm.verts[0].co.z -= 0.5
    apply(obj, bm, second, first)
    assert bm.verts[0][bm.verts.layers.deform.active][group.index] == 0.75
    assert animation.capture(data.shape_keys) == curve and set(bpy.data.actions) == actions
    name = obj.name
    bpy.context.preferences.filepaths.file_preview_type = "NONE"
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
        path = str(Path(folder) / "keyed.blend")
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        restored = bpy.data.objects[name]
        if restored.mode == "EDIT":
            assert editkeys.capture(restored.data, bmesh.from_edit_mesh(restored.data)) == second
            assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
        assert mesh.capture(restored.data) == second
        assert animation.capture(restored.data.shape_keys) == curve
        assert restored.vertex_groups["Skin"].weight(0) == 0.75
    print("Dense live shape key changes, sparse updates, weights, animation and file reload passed")


assert bpy.app.background and not bpy.data.filepath
simultaneous()
dense()
