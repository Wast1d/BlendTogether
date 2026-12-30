# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless shape key and weighted topology transactions."""

import json
from pathlib import Path
import sys
import tempfile

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import animation, mesh, rig, sync


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def expect_rejection(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("Expected validation failure")


def weighted():
    source = bpy.context.object
    group = source.vertex_groups.new(name="Skin")
    group.add([0, 2, 3], 0.75, "REPLACE")
    group.lock_weight = True
    array = source.modifiers.new("Expand", "ARRAY")
    array.count = 3
    target = source.copy()
    target.data = source.data.copy()
    bpy.context.collection.objects.link(target)
    before = mesh.capture(target.data)
    before_skin = rig.capture_skin(target)
    assert bpy.ops.object.modifier_apply(modifier="Expand") == {"FINISHED"}
    state, skin = wire(mesh.capture(source.data)), wire(rig.capture_skin(source))
    assert len(source.data.vertices) == 24 and skin["group/Skin"][1] == 9
    for bad in (None, before_skin, skin | {"groups": []}, skin | {"group/Skin": [True, 1, "bad"]}):
        expect_rejection(mesh.preflight, target.data, state, before, bad)
        expect_rejection(mesh.apply, target.data, state, before, bad)
        assert mesh.capture(target.data) == before and rig.capture_skin(target) == before_skin
        assert target.modifiers["Expand"].count == 3
    mesh.preflight(target.data, state, before, skin)
    target.modifiers.remove(target.modifiers["Expand"])
    mesh.apply(target.data, state, before, skin)
    assert mesh.capture(target.data) == state and rig.capture_skin(target) == skin
    rig.apply_skin(target, skin)
    assert rig.capture_skin(target) == skin


def evaluated(obj):
    bpy.context.view_layer.update()
    result = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    coords = np.empty(3 * len(result.vertices), "<f4")
    result.vertices.foreach_get("co", coords)
    return coords


def destructive_changes():
    bpy.ops.mesh.primitive_cube_add()
    source = bpy.context.object
    target = source.copy()
    target.data = source.data.copy()
    bpy.context.collection.objects.link(target)
    target.data.name = "Keyed"
    bare = mesh.capture(source.data)
    initial = set(bpy.data.meshes)
    source.shape_key_add(name="Basis", from_mix=False)
    shape = source.shape_key_add(name="Local", from_mix=False)
    shape.data[3].co.z = 4
    mesh.apply(target.data, mesh.capture(source.data), bare)
    shape.name = "Renamed"
    mesh.apply(target.data, mesh.capture(source.data))
    shape.value = 0.125
    mesh.apply(target.data, mesh.capture(source.data), mesh.capture(target.data))
    keyed = mesh.capture(target.data)
    assert keyed["shape_layout"] == ["Basis", "Renamed"]
    source.shape_key_remove(shape)
    basis = mesh.capture(source.data)
    mesh.preflight(target.data, basis, keyed)
    expect_rejection(mesh.apply, target.data, basis | {"kp:0:0": "bad"}, keyed)
    assert set(bpy.data.meshes) == initial and mesh.capture(target.data) == keyed
    mesh.apply(target.data, basis, keyed)
    first, = set(bpy.data.meshes) - initial
    assert first.use_fake_user and first.name.startswith("BT Backup - Keyed")
    assert mesh.capture(first) == keyed and mesh.capture(target.data) == basis
    mesh.apply(target.data, bare, basis)
    second, = set(bpy.data.meshes) - initial - {first}
    assert second.use_fake_user and mesh.capture(second) == basis
    assert mesh.capture(first) == keyed and target.data.shape_keys is None
    mesh.apply(target.data, bare, bare)
    assert set(bpy.data.meshes) == initial | {first, second}


def shapes():
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=4)
    src = bpy.context.object
    target = bpy.data.objects.new("Receiver", bpy.data.meshes.new("Receiver data"))
    bpy.context.collection.objects.link(target)
    src.shape_key_add(name="Basis", from_mix=False)
    key = src.shape_key_add(name="Lid 左", from_mix=False)
    key.data[0].co.z = 3.5
    key.slider_min, key.slider_max, key.value = -2, 4, 1.25
    key.interpolation = "KEY_CARDINAL"
    other = src.shape_key_add(name="Nested", from_mix=False)
    other.relative_key = key
    other.data[300].co.x += 2.5
    other.value = 0.5
    other.vertex_group = "Face"
    if hasattr(other, "lock_shape"):
        other.lock_shape = True

    def send():
        before = mesh.capture(target.data)
        state = wire(mesh.capture(src.data))
        mesh.preflight(target.data, state, before)
        mesh.apply(target.data, state, before)
        actual = mesh.capture(target.data)
        assert state == actual, [k for k in state if state[k] != actual.get(k)]
        assert np.allclose(evaluated(src), evaluated(target), atol=1e-5)
        return state

    initial = send()
    target.active_shape_key_index = 2
    key.data[0].co.x = -1.25
    changed = mesh.capture(src.data)
    delta = sync.difference({"mesh/Test": initial}, {"mesh/Test": changed})
    assert list(delta["changes"]["mesh/Test"]) == ["kp:1:0"]
    target.data.shape_keys.key_blocks[1].data[1].co.x = 2.25
    remote = mesh.capture(target.data)
    conflicts = set()
    merged = sync.merge("mesh/Test", initial, changed, remote, conflicts, mesh)
    assert not conflicts
    mesh.apply(src.data, merged, changed)
    mesh.apply(target.data, merged, remote)
    assert mesh.capture(src.data) == mesh.capture(target.data) == merged
    assert target.active_shape_key.name == "Nested"
    props = merged["shape:1"]
    for bad in ({"shape_layout": ["Basis"] * 3}, {"shape_layout": []},
                {"shape:1": props | {"relative": 3}}, {"shape_value:1": 1000},
                {"kp:1:0": mesh._pack(np.full(3 * mesh.CHUNK, np.nan, "<f4"))},
                {"kp:1:0": "corrupt"}, {"shape:1": props | {"slider_min": 20}}):
        expect_rejection(mesh.apply, target.data, merged | bad, merged)
        assert mesh.capture(target.data) == merged

    key.name = "Blink"
    other.mute = True
    send()
    src.data.shape_keys.use_relative = False
    src.data.shape_keys.eval_time = 5
    send()
    src.data.shape_keys.use_relative = True
    src.shape_key_remove(other)
    send()
    src.shape_key_clear()
    assert send()["shape_layout"] == []
    src.shape_key_add(name="Basis")
    smile = src.shape_key_add(name="Smile")
    smile.data[3].co.z = 4
    smile.value = 0.25
    smile.keyframe_insert(data_path="value", frame=1)
    smile.value = 0.75
    smile.keyframe_insert(data_path="value", frame=5)
    send()
    action = wire(animation.capture(src.data.shape_keys))
    animation.apply(target.data.shape_keys, action)
    assert animation.capture(target.data.shape_keys) == action
    bpy.context.scene.frame_set(5)
    assert target.data.shape_keys.key_blocks["Smile"].value == 0.75
    assert np.allclose(evaluated(src), evaluated(target))
    # A safe append preserves the existing F-curve. Reorder and rename must
    # reject before Blender can redirect animation paths to the wrong key.
    src.shape_key_add(name="Frown", from_mix=False)
    stable = send()
    assert animation.capture(target.data.shape_keys) == action
    meshes = set(bpy.data.meshes)
    for names in (["Basis", "Frown", "Smile"], ["Basis", "New", "Frown"]):
        changed = stable | {"shape_layout": names}
        expect_rejection(mesh.preflight, target.data, changed, stable)
        expect_rejection(mesh.apply, target.data, changed, stable)
        assert mesh.capture(target.data) == stable
        assert animation.capture(target.data.shape_keys) == action
        assert set(bpy.data.meshes) == meshes
    # A rejected deletion must preserve the existing animation.
    src.shape_key_clear()
    expect_rejection(mesh.apply, target.data, mesh.capture(src.data))
    assert animation.capture(target.data.shape_keys) == action
    expected = mesh.capture(target.data)
    bpy.context.preferences.filepaths.file_preview_type = "NONE"
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as folder:
        path = str(Path(folder) / "keyed.blend")
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        backups = [m for m in bpy.data.meshes if m.name.startswith("BT Backup - Keyed")]
        assert len(backups) == 2 and all(m.use_fake_user for m in backups)
        assert any("Renamed" in m.shape_keys.key_blocks
                   and m.shape_keys.key_blocks["Renamed"].data[3].co.z == 4 for m in backups)
        restored = bpy.data.objects["Receiver"].data
        assert mesh.capture(restored) == expected
        assert animation.capture(restored.shape_keys) == action


if __name__ == "__main__":
    assert bpy.app.background and not bpy.data.filepath
    weighted()
    destructive_changes()
    shapes()
    print("Shape keys, animation, saved geometry and weighted modifier application passed")
