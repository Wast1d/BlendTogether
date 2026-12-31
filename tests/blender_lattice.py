# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless lattice regression. Exercise real Blender deformation and edit data."""

import json
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import lattice, sync


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def cage(name):
    bpy.ops.object.add(type="LATTICE")
    obj = bpy.context.object
    obj.name = name
    obj.scale = (2, 2, 2)
    return obj


def deform(mesh_object, target):
    mod = mesh_object.modifiers.new("Warp", "LATTICE")
    mod.object = target


def positions(obj):
    bpy.context.view_layer.update()
    mesh = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    coords = np.empty(3 * len(mesh.vertices), np.float32)
    mesh.vertices.foreach_get("co", coords)
    return coords


def checked_copy(source, receiver, previous=None):
    state = lattice.capture(source.data)
    lattice.apply(receiver.data, wire(state), previous)
    actual = lattice.capture(receiver.data)
    assert state == actual, [(k, v, actual.get(k)) for k, v in state.items() if v != actual.get(k)][:4]
    return actual


def rejects(data, state):
    before = lattice.capture(data)
    try:
        lattice.apply(data, state, before)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid snapshot accepted")
    assert before == lattice.capture(data)


def test_lattice():
    cube = bpy.context.object
    initial = positions(cube)
    copy = cube.copy()
    copy.data = cube.data.copy()
    bpy.context.collection.objects.link(copy)
    receiver = cage("Replica")
    source = cage("Lattice / 仕上げ")
    deform(cube, source)
    deform(copy, receiver)
    d = source.data
    d.points_u, d.points_v, d.points_w = 4, 3, 5
    d.interpolation_type_u = "KEY_LINEAR"
    d.interpolation_type_v = "KEY_CATMULL_ROM"
    d.interpolation_type_w = "KEY_CARDINAL"
    d.use_outside = True
    d.points[0].co_deform.x += 0.375
    d.points[2].weight_softbody = 0.25
    state = checked_copy(source, receiver)
    assert not np.allclose(positions(cube), initial)
    assert np.allclose(positions(cube), positions(copy))

    # Capture a native transform before leaving Edit Mode, without changing mode.
    d.use_outside = False
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.lattice.select_all(action="SELECT")
    assert bpy.ops.transform.translate(value=(0.5, 0, 0)) == {"FINISHED"}
    assert d.is_editmode and source.mode == "EDIT"
    edited = lattice.capture(d)
    assert edited["p:0"][0] != state["p:0"][0]
    rejects(d, state)
    state = checked_copy(source, receiver, state)
    assert bpy.context.active_object == source and source.mode == "EDIT"
    bpy.ops.object.mode_set(mode="OBJECT")
    assert lattice.capture(d) == state
    assert np.allclose(positions(cube), positions(copy))

    # A single point edit sends a single field and preserves local selection.
    receiver.data.points[2].select = True
    before = lattice.capture(d)
    assert lattice.capture(d, before) is before
    d.points[1].co_deform.y += 0.75
    edited = lattice.capture(d, before)
    delta = sync.difference({"lattice/a": before}, {"lattice/a": edited})
    assert list(delta["changes"]["lattice/a"]) == ["p:1"]
    state = checked_copy(source, receiver, state)
    assert receiver.data.points[2].select

    # Disjoint control points can merge even within a single cage.
    d.points[0].co_deform.z += 0.25
    receiver.data.points[3].co_deform.z -= 0.75
    left, right = lattice.capture(d), lattice.capture(receiver.data)
    conflicts = set()
    merged = sync.merge("lattice/a", state, left, right, conflicts, None)
    assert not conflicts and merged["p:0"] == left["p:0"] and merged["p:3"] == right["p:3"]
    lattice.apply(d, merged, left)
    lattice.apply(receiver.data, merged, right)
    assert lattice.capture(d) == lattice.capture(receiver.data) == merged

    # Masks, sparse weights, locked groups and removal of an old group.
    group = source.vertex_groups.new(name="Falloff")
    group.add([0, 1, 5], 0.75, "REPLACE")
    group.lock_weight = True
    d.vertex_group = group.name
    state = checked_copy(source, receiver)
    assert receiver.vertex_groups["Falloff"].weight(5) == 0.75
    d.vertex_group = ""
    source.vertex_groups.remove(group)
    d.points[2].weight_softbody = 0.5
    checked_copy(source, receiver, state)
    assert not receiver.vertex_groups
    assert np.allclose(positions(cube), positions(copy))

    for dims in ((2, 2, 2), (1, 1, 1), (3, 4, 2)):
        d.points_u, d.points_v, d.points_w = dims
        state = checked_copy(source, receiver)
    for bad in ({"layout": [64, 64, 64]}, {"layout": [0, 3, 2]},
                {"interpolation_type_v": "WRONG"}, {"outside": 1},
                {"p:0": [float("nan"), 1, 2, 0]}, {"p:0": [1, 2, 3, -1]},
                {"mask": "hidden\0name"}, {"groups": [["broken", False, [[99, 0.1]]]]},
                {"groups": [None]}, {"groups": [["broken", False, [None]]]},
                {"interpolation_type_u": []}, {"p:22": None}):
        rejects(receiver.data, state | bad)
    receiver.shape_key_add(name="Basis")
    try:
        lattice.apply(receiver.data, state)
    except ValueError:
        pass
    else:
        raise AssertionError("Expected shape-key guard")


def test_edit_receive():
    # A grouped edit cage has a separate array of native points. Reading the
    # group's members through these point wrappers used to crash Blender.
    from unittest.mock import patch
    from blend_together import scene

    bpy.ops.wm.read_factory_settings(use_empty=False)
    cube = bpy.context.object
    obj = cage("Live")
    data = obj.data
    data.points_u = data.points_v = data.points_w = 3
    data.use_outside = True
    deform(cube, obj)
    group = obj.vertex_groups.new(name="Falloff")
    group.add([0, 1, 25], 0.75, "REPLACE")
    before = lattice.capture(data)
    blocks = len(bpy.data.lattices)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.lattice.select_all(action="DESELECT")
    data.points[1].select = True
    assert lattice.capture(data, before) is before
    bpy.context.scene.tool_settings.vertex_group_weight = 0.375
    assert bpy.ops.object.vertex_group_assign() == {"FINISHED"}
    # A modal transform may read points but must not flush or mutate groups.
    with patch.object(lattice, "_modal", return_value=True):
        assert lattice.capture(data, before) is before
        assert not lattice.can_apply(data, before, before)
        try:
            lattice.apply(data, before, before)
        except ValueError:
            pass
        else:
            raise AssertionError("Overwrote an active lattice transform")
    adapter = scene.Scene(bpy.context.scene)
    topic = "lattice/" + data.name
    # Free-running motion reads may reuse the last group sample. Incoming
    # changes and audits must sample the current group, even between ticks.
    state = {topic: before}
    assert adapter.motion(state) is state
    current = adapter.motion(state, {topic})[topic]
    assert adapter.capture(state, rolling=True)[topic] == current
    assert adapter.motion({topic: current})[topic] is current
    assert current["groups"] == [["Falloff", False, [[0, 0.75], [1, 0.375], [25, 0.75]]]]
    assert len(bpy.data.lattices) == blocks
    original = positions(cube)
    selection = [point.select for point in data.points]
    updated = wire(current)
    for i in range(len(data.points)):
        updated[f"p:{i}"][0] += 0.25
    updated["p:2"][3] = 0.125
    updated["p:3"][3] = 0.0
    assert lattice.can_apply(data, updated, current)
    lattice.apply(data, updated, current)
    assert lattice.capture(data) == updated
    assert selection == [point.select for point in data.points]
    assert obj.mode == "EDIT" and data.is_editmode and bpy.context.active_object == obj
    edited = positions(cube)
    assert not np.allclose(original, edited)
    for change in ({"layout": [2, 2, 2]}, {"outside": False}, {"groups": []},
                   {"mask": "Falloff"}, {"interpolation_type_v": "KEY_LINEAR"}):
        assert not lattice.can_apply(data, updated | change, updated)
        rejects(data, updated | change)
    rejects(data, updated | {"p:0": [0.0, 0.0, 0.0, 0.5], "p:26": [0, 0, float("inf"), 0]})
    try:
        lattice.apply(data, before, current)
    except ValueError:
        pass
    else:
        raise AssertionError("Applied a stale edit snapshot")
    # Keep a soft-body edit, merge distinct coordinate axes, and choose the
    # accepted value only on the axis that both artists changed.
    point = updated["p:1"]
    left = updated | {"p:1": [2.0, 0.125, point[2], 0.25]}
    right = updated | {"p:1": [3.0, point[1], 0.5, point[3]]}
    conflicts = set()
    merged = sync.merge("lattice/Test", updated, left, right, conflicts, None)
    assert conflicts == {"lattice/Test"}
    assert merged["p:1"] == [3.0, 0.125, 0.5, 0.25]
    assert right["p:1"][1] == point[1]
    assert len(bpy.data.lattices) == blocks and lattice.capture(data) == updated
    bpy.ops.object.mode_set(mode="OBJECT")
    assert lattice.capture(data) == updated
    assert np.allclose(positions(cube), edited)
    print("Live weighted lattice assignments, soft-body weights and axis conflicts passed")


if __name__ == "__main__":
    test_lattice()
    test_edit_receive()
    print("Lattice edit capture, deformation, merge, weights and validation passed")
