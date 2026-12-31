# SPDX-License-Identifier: GPL-3.0-or-later
"""Second duet.py scenario. Exchange a skinned model, animation and painted image."""

import os
from pathlib import Path
import sys
import time

import bpy
from mathutils import Matrix

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blend_together
from blend_together import animation
from blend_together.session import Session


role, path, port = sys.argv[-3:]
host = role == "host"
folder = Path(path)
other = "guest" if host else "host"
token = os.environ["BT_TEST_TOKEN"]
session = None


def signal(key):
    (folder / (role + "-" + key)).touch()


def until(label, condition, pump=True):
    timeout = 45 if label in ("ready", "initial state") else 18
    end = time.monotonic() + int(os.environ.get("BT_TEST_TIMEOUT", timeout))
    while not condition():
        if pump:
            session.tick()
            assert not session.adapter.failures, session.adapter.failures
        if time.monotonic() > end:
            if session:
                print(role, "revision", session.replica and session.replica.revision,
                      "deferred", session.deferred.keys(), "warnings", session.adapter.warnings)
            raise AssertionError(f"{role} timed out waiting for {label}")
        time.sleep(0.01)


def wait(key, pump=True):
    until(key, lambda: (folder / (other + "-" + key)).exists(), pump)


def seed(cube):
    # The guest starts with no armature, skin, image or animation data.
    bpy.ops.object.armature_add()
    arm = bpy.context.object
    arm.name = "Performer"
    arm.data.name = "Performer data"
    arm.data.bones[0].name = "Root"
    arm.pose.bones["Root"].location.x = 0.25
    prop = bpy.data.objects.new("Microphone", None)
    bpy.context.scene.collection.objects.link(prop)
    prop.parent = arm
    prop.parent_type = "BONE"
    prop.parent_bone = "Root"
    prop.matrix_parent_inverse = Matrix.Translation((-0.125, 0.25, 0.5))
    prop.location = (2, 1, 0.5)
    group = cube.vertex_groups.new(name="Root")
    group.add([0, 1], 0.75, "REPLACE")
    cube.modifiers.new("Deform", "ARMATURE").object = arm

    cube.location.x = 4
    cube.keyframe_insert(data_path="location", index=0, frame=21)
    cube.location.x = 1
    cube.keyframe_insert(data_path="location", index=0, frame=1)
    image = bpy.data.images.new("Paint", width=132, height=64, alpha=True)
    image.pixels[0] = 1
    image.update()
    tree = cube.active_material.node_tree
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.name = "Pigment"
    tex.image = image
    tree.links.new(tex.outputs["Color"], tree.nodes["Principled BSDF"].inputs["Base Color"])
    bpy.context.view_layer.update()


def painted(cube):
    # A received image can replace the locally generated data-block.
    return cube.active_material.node_tree.nodes["Pigment"].image


def curve(cube):
    return animation._channels(cube).fcurves.find("location", index=0)


def verify_attachment():
    arm = bpy.data.objects["Performer"]
    prop = bpy.data.objects["Microphone"]
    bone = arm.pose.bones["Root"]
    assert prop.parent == arm and prop.parent_type == "BONE" and prop.parent_bone == bone.name
    inverse = Matrix.Translation((-0.125, 0.25, 0.5))
    assert prop.matrix_parent_inverse == inverse
    expected = arm.matrix_world @ bone.matrix @ Matrix.Translation((0, bone.length, 0))
    assert prop.matrix_world == expected @ inverse @ prop.matrix_basis


def verify(cube):
    verify_attachment()
    arm = bpy.data.objects["Performer"]
    assert arm.type == "ARMATURE" and len(arm.data.bones) == 1
    assert arm.pose.bones["Root"].location.x == 0.25
    assert cube.modifiers["Deform"].object == arm
    assert cube.vertex_groups["Root"].weight(0) == 0.75
    fc = curve(cube)
    assert len(fc.keyframe_points) == 2
    assert fc.evaluate(1) == 1 and fc.evaluate(21) == 4
    image = painted(cube)
    assert image.name == "Paint" and tuple(image.size) == (132, 64)
    assert image.pixels[0] == 1 and image.pixels[4 * 130] == 0
    assert cube.active_material.node_tree.nodes["Pigment"].outputs["Color"].is_linked
    if not host:
        assert image.packed_file and not image.filepath


def edited(cube):
    return (len(curve(cube).keyframe_points) == 3 and curve(cube).evaluate(11) == -2
            and bpy.data.objects["Performer"].pose.bones["Root"].location.x == 0.5
            and cube.vertex_groups["Root"].weight(0) == 0.125
            and painted(cube).pixels[4 * 130] == 1)


def run():
    global session
    cube = bpy.data.objects["Cube"]
    if host:
        seed(cube)
    else:
        wait("ready", False)
    pin = "" if host else (folder / "certificate").read_text()
    session = Session("127.0.0.1", int(port), role, token, host, 0.08,
                      share_textures=True, fingerprint=pin, tls=True)
    until("initial state", lambda: session.replica and session.replica.revision >= 1)
    verify(cube)
    if host:
        (folder / "certificate").write_text(session.fingerprint)
        signal("ready")
        until("animation, pose, skin and paint from guest", lambda: edited(cube))
        # Change a separate tile after receiving the guest's stroke.
        image = painted(cube)
        assert image.packed_file and image.pixels[0] == 1
        image.pixels[1] = 1
        image.update()
        wait("confirmed")
    else:
        bpy.data.objects["Performer"].pose.bones["Root"].location.x = 0.5
        cube.vertex_groups["Root"].add([0], 0.125, "REPLACE")
        cube.location.x = -2
        cube.keyframe_insert(data_path="location", index=0, frame=11)
        cube.location.x = 1
        image = painted(cube)
        image.pixels[4 * 130] = 1
        image.update()
        bpy.context.view_layer.update()
        until("host paint reply", lambda: painted(cube).pixels[1] == 1)
        signal("confirmed")
    assert edited(cube)
    verify_attachment()
    signal("pose-ready")
    wait("pose-ready")
    prop = bpy.data.objects["Microphone"]
    if not host:
        prop.parent = None
        prop.location = (-4, -3, 0.25)
        bpy.context.view_layer.update()
        wait("detached")
    else:
        until("detach prop", lambda: prop.parent is None and prop.location.x == -4)
        signal("detached")
    assert tuple(prop.matrix_world.translation) == (-4, -3, 0.25)
    assert prop.parent_type == "OBJECT" and not prop.parent_bone
    signal("free")
    wait("free")
    if host:
        prop.parent = bpy.data.objects["Performer"]
        prop.parent_type = "BONE"
        prop.parent_bone = "Root"
        prop.matrix_parent_inverse = Matrix.Translation((-0.125, 0.25, 0.5))
        bpy.context.view_layer.update()
        wait("attached")
    else:
        until("reattach prop", lambda: prop.parent_type == "BONE")
        signal("attached")
    verify_attachment()
    print(role, "Live bone attachment on join, pose change and detachment passed", flush=True)
    assert painted(cube).pixels[0] == 1 and painted(cube).pixels[1] == 1
    assert not session.replica.conflicts, session.replica.conflicts
    signal("ok")
    wait("ok", False)
    print(role, "advanced collaboration passed at revision", session.replica.revision, flush=True)


if __name__ == "__main__":
    blend_together.register()
    try:
        run()
    finally:
        if session:
            session.close()
        blend_together.unregister()
