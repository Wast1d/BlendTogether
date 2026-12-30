# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless coverage of live BMesh deformation and per-membership merging."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editweights as live, mesh, rig


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("Invalid skin accepted")


def changed(state, name, weights, lock=False):
    updated = deepcopy(state)
    if name not in updated["groups"]:
        updated["groups"] = sorted([*updated["groups"], name])
    raw = b"".join(rig._PAIR.pack(i, value) for i, value in sorted(weights.items()))
    updated["group/" + name] = [lock, len(weights), mesh._pack(raw)]
    return updated


def cube():
    obj = bpy.context.object
    groups = obj.vertex_groups
    groups.new(name="Z").add([0, 1, 2, 4], 0.25, "REPLACE")
    groups.new(name="Skip").add([0, 4], 0.125, "REPLACE")
    groups.new(name="Main/左").add([0, 4], 0.75, "REPLACE")
    groups.active_index = 2
    obj.modifiers.new("Rig", "ARMATURE")
    original = rig.capture_skin(obj)
    geometry = mesh.capture(obj.data)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.select_history.clear()
    active = bm.verts[0]
    active.select_set(True)
    bm.select_history.add(active)
    assert live.capture(obj, geometry) == original == live.capture(obj)
    layer = bm.verts.layers.deform.active
    active[layer][groups["Z"].index] = 0.875
    del bm.verts[1][layer][groups["Z"].index]
    bm.verts[7][layer][groups["Z"].index] = 0
    bmesh.update_edit_mesh(obj.data, destructive=False)
    ours = live.capture(obj, geometry)
    assert ours == changed(original, "Z", {0: 0.875, 2: 0.25, 4: 0.25, 7: 0})
    remote = changed(original, "Z", {0: 0.25, 1: 0.25, 4: 0.75, 5: 1}, lock=True)
    remote = changed(remote, "Main/左", {0: 0.125, 4: 0.75})
    remote = changed(remote, "New", {0: 1, 1: 0.5})
    remote["groups"].remove("Skip")
    del remote["group/Skip"]
    target, conflict = live.merge(original, ours, remote)
    assert not conflict and live.merge(original, remote, ours) == (target, False)
    assert target == changed(remote, "Z", {0: 0.875, 4: 0.75, 5: 1, 7: 0}, lock=True)
    assert live.can_apply(obj, target, ours, geometry)
    live.apply(obj, target, ours, geometry)
    assert obj.mode == "EDIT" and bm.select_history.active == active and active.select
    assert groups.active.name == "Main/左" and groups["Z"].lock_weight
    assert live.capture(obj) == target
    assert active[layer][groups["Main/左"].index] == 0.125
    assert active[layer][groups["New"].index] == 1
    assert 0 not in bm.verts[1][layer] and 0 in bm.verts[7][layer]
    # Two competing writes affect one membership, leaving independent edits intact.
    rival = changed(original, "Z", {0: 0.5, 1: 0.25, 2: 0.25, 4: 1})
    both, conflict = live.merge(original, ours, rival)
    assert conflict and both == changed(rival, "Z", {0: 0.5, 2: 0.25, 4: 1, 7: 0})
    edited = changed(original, "Skip", {3: 0.75})
    assert live.merge(original, edited, remote) == (remote, True)

    for error in ("corrupt", "nan", "wrong-index", "modifier", "topology", "stale"):
        invalid = deepcopy(original)
        if error == "corrupt":
            invalid["group/Z"][2] = "invalid"
        elif error == "nan":
            invalid = changed(original, "Z", {0: float("nan")})
        elif error == "wrong-index":
            invalid = changed(original, "Z", {8: 0.25})
        elif error == "modifier":
            invalid["modifiers"] = []
            assert not live.can_apply(obj, invalid, target)
        elif error == "topology":
            invalid["layout"][1] = "invalid"
            assert not live.can_apply(obj, invalid, target)
        rejected(live.apply, obj, invalid, ours if error == "stale" else target)
        assert live.capture(obj) == target and obj.mode == "EDIT"
    bm.verts.new((1, 3, 5))
    assert not live.can_apply(obj, original, target)
    rejected(live.apply, obj, original, target, geometry)
    bm.verts.remove(list(bm.verts)[-1])
    bmesh.update_edit_mesh(obj.data)
    bpy.ops.object.mode_set(mode="OBJECT")
    assert rig.capture_skin(obj) == target
    return target


def grid():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=260, y_subdivisions=260)
    obj = bpy.context.object
    geometry = mesh.capture(obj.data)
    n = len(obj.data.vertices)
    assert n > 65536
    state = {"groups": [], "modifiers": [], "layout": rig._identity(obj.data)}
    a = changed(state, "Arm", {1: 0.25, 65535: 0.5})
    b = changed(state, "Arm", {65536: 1, n - 1: 0.125})
    final, conflict = live.merge(None, a, b)
    assert not conflict and final == changed(state, "Arm", {1: 0.25, 65535: 0.5, 65536: 1, n - 1: 0.125})
    bpy.ops.object.mode_set(mode="EDIT")
    assert live.capture(obj) is None
    live.apply(obj, final, None, geometry)
    now = time.perf_counter()
    assert live.capture(obj, geometry) == final
    print("Edit weight capture", n, "vertices", round((time.perf_counter() - now) * 1000, 2), "ms")
    live.apply(obj, None, final, geometry)
    assert live.capture(obj, geometry) is None
    live.apply(obj, final, None, geometry)
    assert obj.mode == "EDIT"
    bpy.ops.object.mode_set(mode="OBJECT")
    assert rig.capture_skin(obj) == final
    return obj.name, final


def run():
    assert bpy.app.background and not bpy.data.filepath
    first = cube()
    name, dense = grid()
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "weights.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        assert rig.capture_skin(bpy.data.objects["Cube"]) == first
        assert rig.capture_skin(bpy.data.objects[name]) == dense
    print("Live membership merges, additions, deletion, stale protection and persistence passed")


run()
