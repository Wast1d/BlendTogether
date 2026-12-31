# SPDX-License-Identifier: GPL-3.0-or-later
"""Two background Blenders. Simulate only the modal flag, since there is no mouse."""

from pathlib import Path
import sys
import time
from types import SimpleNamespace

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blend_together import animation, register, ui, unregister


def modal(*ids):
    ops = [SimpleNamespace(bl_idname=name) for name in ids]
    return SimpleNamespace(windows=[SimpleNamespace(modal_operators=ops)])


def bendy_bones(room):
    scene = bpy.context.scene
    if peer.host:
        bpy.ops.object.armature_add()
        arm = bpy.context.object
        arm.name = "Ribbon"
        bone = arm.pose.bones[0]
        bone.bone.bbone_segments = 4
        for frame, amount in ((1, 0.125), (12, 0.75)):
            bone.bbone_scalein[2] = bone.ik_stretch = amount
            bone.keyframe_insert(data_path="bbone_scalein", index=2, frame=frame)
            bone.keyframe_insert(data_path="ik_stretch", frame=frame)
        scene.frame_set(1)
        peer.until("guest scale", lambda: bone.bbone_scalein[0] == 2.5)
        bone.bbone_scalein[1] = 1.5
        bpy.context.view_layer.update()
        peer.wait("host-scale")
    else:
        peer.until("animated rig", lambda: "anim/object/Ribbon" in room.replica.server)
        arm = bpy.data.objects["Ribbon"]
        bone = arm.pose.bones[0]
        scene.frame_set(12)
        assert bone.ik_stretch == bone.bbone_scalein[2] == 0.75
        bone.bbone_scalein[0] = 2.5
        bpy.context.view_layer.update()
        peer.until("host scale", lambda: bone.bbone_scalein[1] == 1.5)
        peer.signal("host-scale")
    peer.until("rig settled", lambda: not room.replica.waiting and not room.replica.pending)
    assert bone.bone.bbone_segments == 4
    assert bone.ik_stretch == bone.bbone_scalein[2] == (0.125 if peer.host else 0.75)
    assert room.replica.server["anim/object/Ribbon"] == animation.capture(arm)
    pose = room.replica.server["rig/Ribbon"]["pose/" + bone.name]
    assert pose["ik_stretch"] == 0.125 and pose["bbone_scalein"] == [2.5, 1.5, 0.125]
    print(peer.role, "live Bendy Bone and IK animation with separate playheads passed", flush=True)


def run():
    assert bpy.app.background
    cube = bpy.data.objects["Cube"]
    light = bpy.data.objects["Light"]
    if not peer.host:
        peer.wait("ready", False)
    room = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host)
    peer.session = ui.active = room
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("other artist", lambda: len(room.peers) == 2 and room.presence)
    sample = room.modal_state
    assert sample(modal("TRANSFORM_OT_translate")) == (True, False)
    assert sample(modal("SCULPT_OT_brush_stroke")) == (False, True)
    assert sample(modal("TRANSFORM_OT_rotate", "MESH_OT_bevel")) == (False, True)
    if peer.host:
        # Keep the gesture open across real network acknowledgements.
        original = cube.location.copy()
        env = modal("TRANSFORM_OT_translate")
        room.modal_state = lambda wm: sample(env)
        for i in range(1, 7):
            assert bpy.ops.transform.translate(value=(0.25, 0, 0)) == {"FINISHED"}
            peer.wait("move" + str(i))
            assert room.was_dragging and cube.location.x == i / 4
        peer.until("deferred edit", lambda: "object/Light" in room.deferred)
        assert light.location.y != 7
        # Simulate Esc restoring the local transform. Final sample must bypass
        # the timer, even if a preview has only just been sent.
        cube.location = original
        room.next_capture = time.monotonic() + 10
        env = modal()
        room.tick()
        assert not room.deferred and light.location.y == 7
        peer.wait("restored")
        cube.scale = (1, 2, 1)
        cube.rotation_euler.z = 0.75
        bpy.context.view_layer.update()
        peer.wait("final")
    else:
        for i in range(1, 7):
            peer.until("preview", lambda: cube.location.x == i / 4)
            peer.signal("move" + str(i))
        light.location.y = 7
        bpy.context.view_layer.update()
        peer.until("cancel", lambda: cube.location.x == 0)
        peer.signal("restored")
        peer.until("final", lambda: cube.scale.y == 2 and cube.rotation_euler.z == 0.75)
        peer.signal("final")
    bendy_bones(room)
    peer.until("settled", lambda: not room.replica.waiting and not room.replica.pending)
    assert not room.replica.conflicts and not room.adapter.failures
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "Motion previews, deferred edit, cancel and final transform passed", flush=True)


register()
try:
    run()
finally:
    unregister()
