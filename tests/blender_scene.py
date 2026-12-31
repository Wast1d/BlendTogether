# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the adapter, the operators, data isolation and lifecycle on factory data."""

from pathlib import Path
import sys
import time

import bpy
from mathutils import Matrix

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blend_together
from blend_together import scene, ui, wire, sync
from blend_together.session import address


def test_scene():
    scene_data = bpy.context.scene
    adapter = scene.Scene(scene_data)
    first = adapter.capture({}, full=True)
    adapter.apply(first, first.keys(), first)
    assert not adapter.failures, adapter.failures
    assert first == adapter.capture({}, full=True)
    cube = bpy.data.objects["Cube"]
    cube.modifiers.new("Symmetry", "MIRROR").use_axis = (True, False, True)
    cube.modifiers.new("Rim", "BEVEL").width = 0.125
    cube.parent = bpy.data.objects["Camera"]
    cube.location = (1, 2, 3)
    cube.name = "Stone / 木"
    if bpy.types.ID.bl_rna.properties["name"].length_max > 128:
        cube.name = "Stone " + "x" * 140
    wanted = adapter.capture(first, full=True)
    assert wanted["object/Cube"]["name"] == cube.name
    delta = sync.difference(first, wanted)
    assert wire.encode(delta)
    assert sync.updated(first, delta) == wanted
    adapter.apply(first, ["object/Cube"], wanted)
    assert not adapter.failures, adapter.failures
    assert cube.name == "Cube" and not cube.modifiers and not cube.parent
    adapter.apply(wanted, ["object/Cube"], first)
    assert not adapter.failures, adapter.failures
    assert cube.modifiers["Rim"].width == 0.125 and cube.parent == bpy.data.objects["Camera"]
    assert cube.location.z == 3
    adapter.apply(first, ["object/Cube"], wanted)
    bpy.ops.object.mode_set(mode="EDIT")
    assert adapter.capture(first, full=True)["mesh/Cube"] == first["mesh/Cube"]
    bpy.ops.object.mode_set(mode="OBJECT")
    adapter.apply({}, ["object/Cube"], first)
    assert "Cube" not in scene_data.objects and cube.use_fake_user
    adapter.apply(first, ["object/Cube"], {})
    assert scene_data.objects["Cube"] == cube and not cube.use_fake_user
    cube.shape_key_add(name="Basis")
    assert adapter.capture({}, full=True)["mesh/Cube"]["shape_layout"] == ["Basis"]
    cube.shape_key_clear()
    assert "mesh/Cube" in adapter.capture({}, full=True)
    for ip in ("0.0.0.0", "224.0.0.1", "8.8.8.8", "localhost"):
        try:
            address(ip)
        except ValueError:
            continue
        raise AssertionError(ip)
    assert address("100.78.1.4") == "100.78.1.4"


def test_bone_parenting():
    adapter = scene.Scene(bpy.context.scene)
    bpy.ops.object.armature_add()
    arm = bpy.context.object
    arm.name = "Rig"
    root = arm.data.bones[0]
    root.name = 'Base "R" / 目'
    bpy.ops.object.mode_set(mode="EDIT")
    tip = arm.data.edit_bones.new("Tip")
    tip.parent = arm.data.edit_bones[0]
    tip.head, tip.tail = (0, 0, 1), (0, 1, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    arm.location = (1, 2, 3)
    arm.rotation_euler.z = 0.125
    arm.pose.bones[0].location.x = 0.5
    prop = bpy.data.objects.new("Held", None)
    bpy.context.scene.collection.objects.link(prop)
    topic = "object/Held"

    def snapshot():
        bpy.context.view_layer.update()
        return adapter.capture({}, full=True)

    def verify(state, world):
        assert not adapter.failures, adapter.failures
        assert snapshot()[topic] == state[topic]
        assert prop.matrix_world == world

    free = snapshot()
    prop.parent = arm
    prop.parent_type = "BONE"
    prop.parent_bone = arm.data.bones[0].name
    prop.location = (-1, 0.5, 0.25)
    prop.matrix_parent_inverse = Matrix.Translation((4, -2, 1)) @ Matrix.Rotation(0.25, 4, "Z")
    attached = snapshot()
    world = prop.matrix_world.copy()
    assert wire.encode(sync.difference(free, attached))
    prop.parent_bone = "Tip"
    prop.matrix_parent_inverse = Matrix.Translation((-3, 0.25, 0.5))
    second = snapshot()
    second_world = prop.matrix_world.copy()
    assert world != second_world
    adapter.apply(attached, {topic}, second)
    verify(attached, world)
    adapter.apply(second, {topic}, attached)
    verify(second, second_world)
    assert prop.parent_bone == "Tip"
    ref = second[topic]["parent"]
    for invalid in (["Rig", "Absent", ref[2]], ["Camera", "Tip", ref[2]],
                    ["Gone", "Tip", ref[2]], ["Rig", "Tip", [[0]]],
                    ["Rig", "Tip", [[float("inf")] * 4] * 4], ["Rig", "Tip"]):
        adapter.apply({topic: second[topic] | {"parent": invalid}}, {topic}, second)
        assert topic in adapter.failures
        assert prop.matrix_world == second_world and snapshot()[topic] == second[topic]
    adapter.apply(attached, {topic}, second)
    verify(attached, world)
    arm_topic = "object/Rig"
    adapter.apply({arm_topic: attached[arm_topic] | {"parent": "Held"}}, {arm_topic}, attached)
    assert "Cyclic parent" in adapter.failures[arm_topic]
    assert not arm.parent and prop.matrix_world == world
    adapter.apply(attached, {arm_topic}, attached)
    verify(attached, world)
    # Going from bone to object parenting on the same armature must reset
    # parent_type even though the object pointer is unchanged.
    ordinary = free[topic] | {"parent": "Rig"}
    adapter.apply({topic: ordinary}, {topic}, attached)
    assert prop.parent == arm and prop.parent_type == "OBJECT" and not prop.parent_bone
    adapter.apply(attached, {topic}, free)
    verify(attached, world)
    adapter.apply(free, {topic}, attached)
    assert not prop.parent and not prop.parent_bone and prop.parent_type == "OBJECT"
    assert snapshot()[topic] == free[topic]
    cycle = {arm_topic: attached[arm_topic] | {"parent": "Held"}, topic: attached[topic]}
    adapter.apply(cycle, set(cycle), free)
    assert all(adapter.failures[k] == "Cyclic parent" for k in cycle)
    assert not arm.parent and not prop.parent
    adapter.apply(free, set(cycle), free)
    # A deferred rest-bone update can be the only topic received on retry.
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode="EDIT")
    arm.data.edit_bones.remove(arm.data.edit_bones["Tip"])
    bpy.ops.object.mode_set(mode="OBJECT")
    adapter.apply(second, {topic}, free)
    assert topic in adapter.pending_parents and not prop.parent
    adapter.apply(second, {"rig/Rig"}, free)
    assert not adapter.pending_parents and prop.parent == arm
    verify(second, second_world)
    print("Deferred bone parent restored after the rig arrived")
    bpy.data.objects.remove(prop, do_unlink=True)
    data = arm.data
    bpy.data.objects.remove(arm, do_unlink=True)
    bpy.data.armatures.remove(data)
    bpy.context.view_layer.objects.active = bpy.data.objects["Cube"]
    print("Bone attachments, inverse transforms, invalid targets, cycles and removal passed")


def test_registration():
    import socket
    settings = bpy.context.window_manager.blend_together
    with socket.socket() as test:
        test.bind(("127.0.0.1", 0))
        settings.port = test.getsockname()[1]
    settings.nickname = "Test"
    assert bpy.ops.blend_together.connect(host=True) == {"FINISHED"}
    end = time.monotonic() + 15
    while not (ui.active.replica and ui.active.replica.revision):
        assert time.monotonic() < end
        assert ui.tick(), ui.failure
        time.sleep(0.02)
    assert not ui.active.adapter.failures, ui.active.adapter.failures
    process = ui.active.host.process
    assert bpy.ops.blend_together.leave() == {"FINISHED"}
    assert process.poll() is not None
    assert ui.active is None


blend_together.register()
try:
    test_scene()
    test_bone_parenting()
    test_registration()
finally:
    blend_together.unregister()
assert not bpy.app.timers.is_registered(ui.tick)
assert ui.mark_changes not in bpy.app.handlers.depsgraph_update_post
print("Scene, relay lifecycle and registration passed")
