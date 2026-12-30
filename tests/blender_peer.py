# SPDX-License-Identifier: GPL-3.0-or-later
"""Companion to duet.py. Both processes run the real session pump."""

import os
from pathlib import Path
import sys
import time

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blend_together
from blend_together.session import Session

role, path, port = sys.argv[-3:]
host = role == "host"
folder = Path(path)
other = "guest" if host else "host"
token = os.environ["BT_TEST_TOKEN"]
session = None


def signal(key):
    (folder / (role + "-" + key)).touch()


def wait(key, pump=True):
    until(key, lambda: (folder / (other + "-" + key)).exists(), pump)


def until(label, condition, pump=True):
    end = time.monotonic() + (45 if label in ("ready", "initial state") else 18)
    while not condition():
        if pump:
            session.tick()
            assert not session.adapter.failures, session.adapter.failures
        if time.monotonic() > end:
            if session:
                print(role, "revision", session.replica and session.replica.revision,
                      "deferred", session.deferred.keys(), "warnings", session.adapter.warnings,
                      "connected", bool(session.link), "queue", len(session.inbox))
            raise AssertionError(f"{role} timed out waiting for {label}")
        time.sleep(0.01)


def run():
    global session
    cube = bpy.data.objects["Cube"]
    mat = cube.active_material
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if host:
        cube.location.x = 2.5
        mat.node_tree.nodes.new("ShaderNodeTexNoise").name = "Stone"
        bpy.data.lights["Light"].energy = 1123
        bpy.data.cameras["Camera"].lens = 80
    else:
        wait("ready", False)
    session = Session("127.0.0.1", int(port), role, token, host, 0.08)
    until("initial state", lambda: session.replica and session.replica.revision >= 1)
    if host:
        signal("ready")
    until("presence", lambda: len(session.peers) == 2 and session.presence)
    assert cube.location.x == 2.5 and mat.node_tree.nodes["Stone"]
    assert bpy.data.lights["Light"].energy == 1123 and bpy.data.cameras["Camera"].lens == 80
    bpy.ops.object.mode_set(mode="SCULPT")
    until("other artist sculpting", lambda: list(session.presence.values())[0][1] == "SCULPT"
          and session.last_presence[1] == "SCULPT" and not session.link.pending)
    signal("pause")
    wait("pause", False)
    # Both processes edit a different vertex *in the same compressed block*,
    # different properties of one BSDF and separate objects at the same revision.
    if host:
        cube.data.vertices[0].co.z = -5
        bsdf.inputs["Roughness"].default_value = 0.375
        bpy.data.objects["Light"].location.y = 5
    else:
        cube.data.vertices[1].co.x = -3
        bsdf.inputs["Metallic"].default_value = 0.625
        bpy.data.objects["Camera"].location.x = 4
    cube.data.update()
    base = session.replica.revision
    session.process([], time.monotonic())
    assert session.replica.waiting is not None
    signal("queued")
    wait("queued", False)
    until("merged race", lambda: session.replica.revision >= base + 2 and not session.replica.waiting)
    assert cube.data.vertices[0].co.z == -5 and cube.data.vertices[1].co.x == -3
    assert bsdf.inputs["Roughness"].default_value == 0.375
    assert bsdf.inputs["Metallic"].default_value == 0.625
    assert bpy.data.objects["Camera"].location.x == 4 and bpy.data.objects["Light"].location.y == 5
    assert not session.replica.conflicts, session.replica.conflicts
    bpy.ops.object.mode_set(mode="OBJECT")
    signal("race")
    wait("race")
    if host:
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, location=(3, 0, 0))
        sphere = bpy.context.object
        sphere.name = "Quiet Moon"
        sphere.modifiers.new("Rim", "BEVEL").width = 0.125
        m = bpy.data.materials.new("Moon paint")
        if bpy.app.version < (5, 0, 0):
            m.use_nodes = True
        sphere.data.materials.append(m)
        sphere.parent = cube
        signal("created")
        wait("received")
        sphere.name = "Renamed Moon"
        wait("renamed")
        bpy.data.objects.remove(sphere, do_unlink=True)
        wait("removed")
    else:
        wait("created")
        until("creation", lambda: bpy.data.objects.get("Quiet Moon"))
        sphere = bpy.data.objects["Quiet Moon"]
        assert len(sphere.data.vertices) == 42 and sphere.parent == cube
        assert sphere.modifiers["Rim"].width == 0.125 and sphere.active_material.name == "Moon paint"
        signal("received")
        until("rename", lambda: sphere.name == "Renamed Moon")
        signal("renamed")
        until("unlink", lambda: "Renamed Moon" not in bpy.context.scene.objects)
        assert sphere.use_fake_user
        signal("removed")
    signal("ok")
    wait("ok", False)
    print(role, "OK at revision", session.replica.revision, flush=True)


blend_together.register()
try:
    run()
finally:
    if session:
        session.close()
    blend_together.unregister()
