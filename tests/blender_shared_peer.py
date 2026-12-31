# SPDX-License-Identifier: GPL-3.0-or-later
"""Live two-way notes, playhead and camera settings. Run through duet.py."""
from pathlib import Path
import sys
import time

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from peer_race import race
from blend_together import mesh, register, shaders, ui, unregister


def layer_race(room, cube):
    """Both artists create the same sparse layers before either can poll."""
    bpy.ops.object.select_all(action="DESELECT")
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.context.view_layer.update()
    room.process([], time.monotonic())
    assert not room.replica.waiting
    i = 0 if peer.host else -1

    def initialize():
        bm = bmesh.from_edit_mesh(cube.data)
        bm.loops.layers.uv.new("New UV")
        bm.verts.layers.float_color.new("Paint")
        bm.loops.layers.color.new("Tint")
        bm.edges.layers.float.new("crease_edge")
        bm.verts.ensure_lookup_table()
        bm.faces.ensure_lookup_table()
        bm.edges.ensure_lookup_table()
        loop = next(iter(bm.faces[i].loops))
        loop[bm.loops.layers.uv["New UV"]].uv = (0, 0.75) if peer.host else (0.5, 0)
        loop[bm.loops.layers.color["Tint"]] = (1, 0, 0, 1) if peer.host else (0, 0, 1, 1)
        bm.verts[i][bm.verts.layers.float_color["Paint"]] = (
            (2, 1, 0, 0.5) if peer.host else (0, 1, 0, 1))
        bm.edges[i].seam = True
        bm.edges[i][bm.edges.layers.float["crease_edge"]] = 0.75
        bmesh.update_edit_mesh(cube.data, destructive=True)

    race("new-layers", initialize)
    assert cube.mode == "EDIT"
    bm = bmesh.from_edit_mesh(cube.data)
    uv = bm.loops.layers.uv["New UV"]
    tint = bm.loops.layers.color["Tint"]
    paint = bm.verts.layers.float_color["Paint"]
    crease = bm.edges.layers.float["crease_edge"]
    loops = [loop for face in bm.faces for loop in face.loops]
    assert {tuple(loop[uv].uv) for loop in loops} == {(0, 0), (0, 0.75), (0.5, 0)}
    assert {tuple(loop[tint]) for loop in loops} == {(1, 1, 1, 1), (1, 0, 0, 1), (0, 0, 1, 1)}
    assert {tuple(v[paint]) for v in bm.verts} == {(1, 1, 1, 1), (2, 1, 0, 0.5), (0, 1, 0, 1)}
    assert sum(e.seam for e in bm.edges) == 2
    assert sum(e[crease] for e in bm.edges) == 1.5
    bpy.ops.object.mode_set(mode="OBJECT")
    state = room.replica.server["mesh/" + cube.data.name]
    actual = mesh.capture(cube.data)
    assert {k: v for k, v in state.items() if k.startswith("a:")} == {
        k: v for k, v in actual.items() if k.startswith("a:")}
    print(peer.role, "Same-name UV, corner color, point color, crease and seam creation passed")


def run():
    sc = bpy.context.scene
    if peer.host:
        notes = bpy.data.texts.new("Notes")
        notes.write("first\nsecond")
        sc.render.fps = 60
        cube = bpy.data.objects["Cube"]
        cube.keyframe_insert(data_path="location", index=0, frame=1)
        cube.location.x = 2
        cube.keyframe_insert(data_path="location", index=0, frame=31)
        cube.shape_key_add(name="Basis")
        blink = cube.shape_key_add(name='Blink "L"')
        cube.shape_key_add(name="Smile")
        bsdf = cube.active_material.node_tree.nodes["Principled BSDF"]
        tint = bsdf.inputs["Base Color"]
        constraint = cube.constraints.new("COPY_SCALE")
        constraint.target = sc.camera
        bpy.ops.object.armature_add()
        bone = bpy.context.object.pose.bones[0]
        bone.name = 'Bone "A"'
        for frame, amount in ((1, 0.25), (31, 0.75)):
            blink.value = amount
            blink.keyframe_insert(data_path="value", frame=frame)
            tint.default_value[0] = amount
            tint.keyframe_insert(data_path="default_value", index=0, frame=frame)
            constraint.influence = amount
            constraint.keyframe_insert(data_path="influence", frame=frame)
            bone.location.x = amount
            bone.keyframe_insert(data_path="location", index=0, frame=frame)
            bone.rotation_quaternion.y = amount
            bone.keyframe_insert(data_path="rotation_quaternion", index=2, frame=frame)
        sc.frame_set(21)
        sc.camera.data.dof.focus_object = cube
    else:
        peer.wait("ready", False)
    room = ui.active = peer.session = peer.Session(
        "127.0.0.1", int(peer.port), peer.role, peer.token, peer.host,
        share_timeline=True, share_render=True, share_notes=True)
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("joins", lambda: len(room.peers) == 2)
    assert sc.frame_current == 21 and sc.render.fps == 60
    assert sc.camera.data.dof.focus_object == bpy.data.objects["Cube"]
    assert bpy.data.objects["Cube"].constraints[0].target == sc.camera
    cube = bpy.data.objects["Cube"]
    keys = cube.data.shape_keys.key_blocks
    bone = bpy.data.objects["Armature"].pose.bones[0]
    bsdf = cube.active_material.node_tree.nodes["Principled BSDF"]
    tint = bsdf.inputs["Base Color"]
    initial = room.replica.server
    text = bpy.data.texts["Notes"]
    assert text.as_string() == "first\nsecond"
    peer.signal("pause")
    peer.wait("pause", False)
    text.from_string("host\nsecond" if peer.host else "first\nguest")
    if not peer.host:
        sc.frame_set(38, subframe=0.5)
        cube.location.y = 5
        keys["Smile"].value = 0.5
        bone.location.y = 2
        bone.rotation_quaternion.z = 0.125
        cube.constraints[0].use_y = False
        tint.default_value[2] = 0.125
        bsdf.inputs["Roughness"].default_value = 0.25
        sc.render.fps = 30
    room.process([], time.monotonic())
    peer.signal("queued")
    peer.wait("queued", False)
    peer.until("independent lines and playhead", lambda: text.as_string() == "host\nguest"
               and sc.frame_current == 38 and sc.frame_subframe == 0.5 and sc.render.fps == 30
               and bpy.data.objects["Cube"].location.y == 5
               and not room.replica.waiting and not room.replica.pending)
    assert cube.location.x == 2
    assert keys["Smile"].value == 0.5 and keys['Blink "L"'].value == 0.75
    assert tuple(bone.location[:2]) == (0.75, 2)
    assert tuple(bone.rotation_quaternion[2:]) == (0.75, 0.125)
    assert not cube.constraints[0].use_y and cube.constraints[0].influence == 0.75
    assert tint.default_value[0] == 0.75 and tint.default_value[2] == 0.125
    assert bsdf.inputs["Roughness"].default_value == 0.25
    # Each packet includes the edited members of the vectors and stacks
    # without changing stored values for the evaluated axes.
    state = room.replica.server
    assert state["object/Cube"]["location"][0] == initial["object/Cube"]["location"][0]
    assert (state["object/Cube"]["constraints"][0]["props"]["influence"]
            == initial["object/Cube"]["constraints"][0]["props"]["influence"])
    assert state["mesh/Cube"]["shape_value:1"] == initial["mesh/Cube"]["shape_value:1"]
    pose = "rig/Armature"
    loc, rot = "location/" + bone.name, "rotation/" + bone.name
    assert state[pose][loc][0] == initial[pose][loc][0]
    assert state[pose][rot][1][2] == initial[pose][rot][1][2]
    material = "material/" + cube.active_material.name
    socket = shaders._prefix(bsdf.name) + "i/" + shaders._sid(tint)
    assert state[material][socket][0] == initial[material][socket][0]
    room.process([], time.monotonic())
    assert not room.replica.waiting and not room.replica.pending
    assert not room.replica.conflicts, room.replica.conflicts
    assert not room.adapter.failures, room.adapter.failures
    layer_race(room, cube)
    peer.signal("ok")
    peer.wait("ok", False)


register()
try:
    run()
finally:
    unregister()
