# SPDX-License-Identifier: GPL-3.0-or-later
"""Run real geometry, deformation, animation and physics updates through duet.py."""
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blend_together import register, ui, unregister


def seed(cube):
    cube.shape_key_add(name="Basis")
    smile = cube.shape_key_add(name="Smile")
    smile.data[3].co.z = 3
    smile.value = 0.25
    smile.keyframe_insert(data_path="value", frame=1)
    smile.value = 0.75
    smile.keyframe_insert(data_path="value", frame=11)
    bpy.context.scene.frame_set(1)
    bpy.ops.mesh.primitive_cube_add(location=(4, 0, 0))
    second = bpy.context.object
    second.name = "Generator"
    group = bpy.data.node_groups.new("Live Sphere", "GeometryNodeTree")
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(name="Geometry", in_out=direction, socket_type="NodeSocketGeometry")
    source = group.nodes.new("GeometryNodeMeshIcoSphere")
    source.name = "Sphere"
    source.inputs["Subdivisions"].default_value = 2
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(source.outputs[0], output.inputs[0])
    second.modifiers.new("Generate", "NODES").node_group = group
    assert bpy.ops.rigidbody.object_add(type="PASSIVE") == {"FINISHED"}
    second.rigid_body.friction = 0.75
    bpy.context.scene.gravity.z = -7.5
    bpy.context.view_layer.update()


def evaluated(obj):
    return len(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.vertices)


def run():
    cube = bpy.context.scene.objects["Cube"]
    if peer.host:
        seed(cube)
    else:
        peer.wait("ready", False)
    room = ui.active = peer.session = peer.Session(
        "127.0.0.1", int(peer.port), peer.role, peer.token, peer.host, share_timeline=True)
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("guest joins", lambda: len(room.peers) == 2)
    generator = bpy.context.scene.objects["Generator"]
    assert evaluated(generator) == 42
    assert generator.rigid_body.type == "PASSIVE" and generator.rigid_body.friction == 0.75
    assert bpy.context.scene.gravity.z == -7.5
    smile = cube.data.shape_keys.key_blocks["Smile"]
    assert smile.data[3].co.z == 3 and smile.value == 0.25
    assert cube.data.shape_keys.animation_data.action
    peer.signal("prepared")
    peer.wait("prepared")
    if not peer.host:
        generator.modifiers["Generate"].node_group.nodes["Sphere"].inputs["Subdivisions"].default_value = 3
        generator.rigid_body.friction = 0.5
        bpy.context.scene.gravity.z = -6
        smile.data[3].co.z = 2
        cube.data.update()
        bpy.context.scene.frame_set(11)
        bpy.context.view_layer.update()
        peer.wait("verified")
    else:
        peer.until("live edits", lambda: evaluated(generator) == 162
                   and generator.rigid_body.friction == 0.5 and bpy.context.scene.gravity.z == -6
                   and bpy.context.scene.frame_current == 11 and smile.value == 0.75
                   and smile.data[3].co.z == 2)
        peer.signal("verified")
    assert not room.replica.conflicts, room.replica.conflicts
    assert not room.adapter.failures, room.adapter.failures
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "live Geometry Nodes, shape animation and physics passed", flush=True)


register()
try:
    run()
finally:
    unregister()
