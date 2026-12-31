# SPDX-License-Identifier: GPL-3.0-or-later
"""Native headless tests for protected topology edits, including different local key UIDs."""

from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import animation, editkeys, editmesh, editstructure, editweights, mesh, rig


def make_peer(keyed, weighted, remote):
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    if keyed:
        obj.shape_key_add(name="Basis")
        if remote:
            # Matching names alone cannot repair a foreign CD_SHAPEKEY UID.
            obj.shape_key_remove(obj.shape_key_add(name="Removed"))
        mouth = obj.shape_key_add(name="Mouth", from_mix=False)
        smile = obj.shape_key_add(name="Smile 左", from_mix=False)
        smile.relative_key = mouth
        mouth.data[0].co.y += 0.125
        smile.data[1].co.x += 0.25
        smile.value = 0.375
        smile.keyframe_insert(data_path="value", frame=1)
        obj.active_shape_key_index = 2 if remote else 1
    if weighted:
        for name in (("Z", "A") if remote else ("A", "Z")):
            g = obj.vertex_groups.new(name=name)
            g.add([0, 2, 4], 0.25 if name == "Z" else 0.5, "REPLACE")
            g.add([1], 0.0, "REPLACE")
        obj.vertex_groups.active_index = 1
    return obj


def read(obj, previous=None):
    bm = bmesh.from_edit_mesh(obj.data)
    state = editstructure.capture(obj.data, bm, previous)
    return state, editweights.capture(obj, state)


def reject(obj, new, old):
    state, skin = new
    previous, old_skin = old
    try:
        editstructure.apply(obj.data, state, previous, skin, old_skin)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid topology accepted")
    assert read(obj) == old and obj.mode == "EDIT"


def apply(obj, new, old):
    state, skin = new
    previous, old_skin = old
    bm = bmesh.from_edit_mesh(obj.data)
    active = obj.active_shape_key_index, obj.vertex_groups.active_index
    assert editstructure.can_apply(obj.data, state, previous, skin, old_skin)
    editstructure.apply(obj.data, state, previous, skin, old_skin)
    assert bm.is_wrapped and bm.is_valid and obj.mode == "EDIT"
    assert (obj.active_shape_key_index, obj.vertex_groups.active_index) == active
    assert read(obj, state) == new


def check_selection(bm):
    assert bm.faces.active and bm.faces.active.calc_center_median().z == -1.0
    assert any(loop[bm.loops.layers.uv.active].pin_uv for loop in bm.faces.active.loops)
    assert bm.select_history.active and bm.select_history.active.select
    assert tuple(bm.select_history.active.co) == (1, 1, 1)
    assert any(v.hide for v in bm.verts)


def roundtrip(keyed, weighted):
    left = make_peer(keyed, weighted, False)
    right = make_peer(keyed, weighted, True)
    ids = set(bpy.data.meshes), set(bpy.data.objects), set(bpy.data.shape_keys)
    if keyed:
        action = animation.capture(right.data.shape_keys)
    left.select_set(True)
    bpy.context.view_layer.objects.active = left
    assert bpy.ops.object.mode_set(mode="EDIT") == {"FINISHED"}
    assert right.mode == "EDIT"
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    a, b = [bmesh.from_edit_mesh(o.data) for o in (left, right)]
    old = read(left)
    assert old == read(right)
    face = max(a.faces, key=lambda f: f.calc_center_median().z)
    face.select_set(True)
    a.faces.active = face
    bmesh.update_edit_mesh(left.data)
    assert bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, 1)}) == {"FINISHED"}
    assert len(a.verts) == 12 and len(b.verts) == 8
    if weighted:
        a.verts.ensure_lookup_table()
        a.verts[-1][a.verts.layers.deform.active][left.vertex_groups["A"].index] = 0.875
        left.vertex_groups["A"].lock_weight = True
    if keyed:
        left.data.shape_keys.key_blocks["Mouth"].slider_min = -0.5
    new = read(left, old[0])
    if keyed and weighted:
        # The extrusion was performed on the first non-Basis key. The other
        # editor works on its animated dependent key with a different UID
        # and a reversed vertex group order.
        from blend_together import topobundle
        mouth = right.data.shape_keys.key_blocks["Mouth"]
        mouth.slider_max = 2.0
        mouth.value = 0.25
        right.vertex_groups["Z"].lock_weight = True
        local = read(right)
        bundles = [{"mesh/Cage": g, "skin/Artist": w} for g, w in (old, new, local)]
        merged = topobundle.merge("mesh/Cage", bundles)
        assert merged and merged["mesh/Cage"]["shape:1"]["slider_min"] == -0.5
        assert merged["mesh/Cage"]["shape:1"]["slider_max"] == 2.0
        assert merged["mesh/Cage"]["shape_value:1"] == 0.25
        assert all(merged["skin/Artist"]["group/" + k][0] for k in ("A", "Z"))
        both = merged["mesh/Cage"], merged["skin/Artist"]
        apply(left, both, new)
        old, new = local, both
        print("Animated non-Basis extrusion with independent group locks passed")
    state, skin = new
    b.faces.active = min(b.faces, key=lambda f: f.calc_center_median().z)
    b.faces.active.loops[0][b.loops.layers.uv.active].pin_uv = True
    v = next(v for v in b.verts if tuple(v.co) == (1, 1, 1))
    v.select_set(True)
    b.select_history.add(v)
    next(v for v in b.verts if v.co.z == -1).hide_set(True)
    check_selection(b)

    reject(right, (state | {"p:0": "not-coordinates"}, skin), old)
    if weighted:
        reject(right, (state, None), old)
        reject(right, (state, skin | {"layout": [skin["layout"][0], "invalid"]}), old)
        reject(right, (state, skin | {"group/A": [False, 1, "bad"]}), old)
    if keyed:
        reject(right, (state | {"kp:2:0": "invalid"}, skin), old)
        assert not editkeys.can_apply(right.data, b, state, old[0])
    # Force a late failure after the wrapped BMesh was replaced.
    verify = editstructure._verify

    def fail_commit(obj, *args):
        if obj == right:
            raise ValueError("Simulated verification failure")
        verify(obj, *args)

    with patch.object(editstructure, "_verify", fail_commit):
        reject(right, new, old)
    check_selection(b)
    apply(right, new, old)
    check_selection(b)
    assert old[0]["topology"]["counts"] == [8, 12, 6, 24]
    if keyed:
        # A regular coordinate update must work while the original Mesh
        # still stores the pre-extrusion vertex count.
        p = next(v for v in b.verts if v.co.z == -1)
        p.co.x += 0.125
        changed = read(right, state)
        assert editkeys.capture(right.data, b, state) == changed[0]
        plan = editkeys.prepare(left.data, a, changed[0], state)
        editkeys.apply(left.data, a, plan)
        assert read(left) == changed
        new = changed

    # Delete a face in the opposite direction. No local selection should
    # become 'select all' because of default attributes on a staging mesh.
    bpy.ops.mesh.reveal(select=False)
    bpy.ops.mesh.select_all(action="DESELECT")
    b.faces.active.select_set(True)
    bmesh.update_edit_mesh(right.data)
    assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}
    assert len(a.faces) == 10 and len(b.faces) == 9
    final = read(right, new[0])
    apply(left, final, new)
    assert not any(e.select for seq in (a.verts, a.edges, a.faces) for e in seq)
    assert ids == (set(bpy.data.meshes), set(bpy.data.objects), set(bpy.data.shape_keys))
    if keyed:
        assert action == animation.capture(right.data.shape_keys)
    names = [obj.name for obj in (left, right)]
    if keyed and weighted:
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
            path = str(Path(folder) / "topology.blend")
            assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
            assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        if bpy.data.objects[names[0]].mode == "EDIT":
            for name in names:
                assert read(bpy.data.objects[name]) == final
    if bpy.data.objects[names[0]].mode == "EDIT":
        assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
    for name in names:
        obj = bpy.data.objects[name]
        assert mesh.capture(obj.data) == final[0]
        assert rig.capture_skin(obj) == final[1]
        if keyed:
            assert animation.capture(obj.data.shape_keys) == action
    print("Edit topology passed", keyed, weighted, flush=True)


def dense():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=225, y_subdivisions=225)
    obj = bpy.context.object
    data = obj.data
    obj.shape_key_add(name="Basis")
    obj.shape_key_remove(obj.shape_key_add(name="Removed"))
    lid = obj.shape_key_add(name="Lid", from_mix=False)
    lid.data[0].co.z = 0.125
    obj.shape_key_add(name="Blink", from_mix=False).relative_key = lid
    obj.vertex_groups.new(name="Skin").add([1, 2, 3], 0.125, "REPLACE")
    obj.active_shape_key_index = 1
    assert bpy.ops.object.mode_set(mode="EDIT") == {"FINISHED"}
    bm = bmesh.from_edit_mesh(data)
    original = read(obj)
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm.faces.ensure_lookup_table()
    bm.faces[-1].select_set(True)
    bm.faces.active = bm.faces[-1]
    bmesh.update_edit_mesh(data)
    assert bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, 1)}) == {"FINISHED"}
    assert len(bm.verts) > 50_000
    extruded = read(obj, original[0])
    apply(obj, original, extruded)
    apply(obj, extruded, original)
    assert bpy.ops.object.mode_set(mode="OBJECT") == {"FINISHED"}
    assert (mesh.capture(data), rig.capture_skin(obj)) == extruded
    print("Dense edit topology passed", len(data.vertices), flush=True)
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(data)


def layer_roundtrip(keyed, weighted):
    obj = make_peer(keyed, weighted, True)
    data = obj.data
    original = set(bpy.data.meshes), set(bpy.data.objects), set(bpy.data.shape_keys)
    if keyed:
        action = animation.capture(data.shape_keys)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    bpy.ops.mesh.select_all(action="DESELECT")
    bm.faces.active = min(bm.faces, key=lambda f: f.calc_center_median().z)
    bm.faces.active.loops[0][bm.loops.layers.uv.active].pin_uv = True
    v = next(v for v in bm.verts if tuple(v.co) == (1, 1, 1))
    v.select_set(True)
    bm.select_history.add(v)
    next(v for v in bm.verts if v.co.z == -1).hide_set(True)
    # Include a pending offset on a non-Basis relative shape.
    if keyed:
        next(v for v in bm.verts if v.co.x < 0 and v.co.z > 0).co.y += 0.125
    bmesh.update_edit_mesh(data, destructive=False)
    before, skin = read(obj)
    state = before | {
        "a:New UV": ["CORNER", "FLOAT2", mesh._pack(np.tile(np.array([0.75, 0.25], "<f4"), 24))],
        "a:Paint": ["POINT", "FLOAT_COLOR", mesh._pack(np.full(32, 0.125, "<f4"))],
        "a:.sculpt_mask": ["POINT", "FLOAT", mesh._pack(np.full(8, 0.75, "<f4"))],
        "a:crease_edge": ["EDGE", "FLOAT", mesh._pack(np.full(12, 0.25, "<f4"))],
    }
    assert editmesh.can_apply(data, state, before)
    active = obj.active_shape_key_index, obj.vertex_groups.active_index
    verify = editstructure._verify

    def fail_commit(owner, *args, **kwargs):
        if owner == obj:
            raise ValueError("Simulated layer commit failure")
        verify(owner, *args, **kwargs)

    def rejected(invalid):
        try:
            editmesh.apply(data, invalid, before)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid attribute transaction accepted")
        assert read(obj) == (before, skin)
        check_selection(bm)

    rejected(state | {"a:Paint": ["POINT", "FLOAT_COLOR", "damaged"]})
    with patch.object(editstructure, "_verify", fail_commit):
        rejected(state)
    for old, new in ((before, state), (state, before), (before, state)):
        assert editmesh.can_apply(data, new, old)
        editmesh.apply(data, new, old)
        assert read(obj) == (new, skin) and obj.mode == "EDIT"
        assert active == (obj.active_shape_key_index, obj.vertex_groups.active_index)
        check_selection(bm)
    assert original == (set(bpy.data.meshes), set(bpy.data.objects), set(bpy.data.shape_keys))
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == state and rig.capture_skin(obj) == skin
    if keyed:
        assert animation.capture(data.shape_keys) == action
    print("Edit layer additions, removals and rollback passed", keyed, weighted)


assert bpy.app.background and not bpy.data.filepath
dense()
for keys, groups in ((False, False), (False, True), (True, False), (True, True)):
    roundtrip(keys, groups)
    if keys or groups:
        layer_roundtrip(keys, groups)
