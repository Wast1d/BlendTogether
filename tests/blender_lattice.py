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


if __name__ == "__main__":
    test_lattice()
    print("Lattice edit capture, deformation, merge, weights and validation passed")
