# SPDX-License-Identifier: GPL-3.0-or-later
"""Drop an encrypted connection after delivery, before the sender reads its ACK."""
from pathlib import Path
import sys
import time

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as p
from blend_together import editmesh, register, ui, unregister


def run():
    # A local playhead change during the outage must not conceal unrelated
    # edits to animated data or publish the evaluated camera and light.
    scene = bpy.context.scene
    camera = scene.camera.data
    light = bpy.data.lights["Light"]
    for frame, lens, focus, energy in ((1, 50, 3, 500), (15, 80, 5, 800)):
        camera.lens = lens
        camera.dof.focus_distance = focus
        light.energy = energy
        camera.keyframe_insert(data_path="lens", frame=frame)
        camera.keyframe_insert(data_path="dof.focus_distance", frame=frame)
        light.keyframe_insert(data_path="energy", frame=frame)
    scene.frame_set(1)
    if not p.host:
        p.wait("ready", False)
    cert = p.folder / "certificate"
    room = p.session = ui.active = p.Session(
        "127.0.0.1", int(p.port), p.role, p.token, p.host,
        fingerprint="" if p.host else cert.read_text(), tls=True)
    p.until("initial state", lambda: room.replica and room.replica.revision == 1)
    if p.host:
        cert.write_text(room.fingerprint)
        p.signal("ready")
    p.until("members and pong", lambda: len(room.peers) == 2 and room.latency is not None)
    data = bpy.context.object.data
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    bm.verts.ensure_lookup_table()
    room.process([], time.monotonic())
    initial = room.replica.client
    pin = room.fingerprint
    p.signal("edit")
    p.wait("edit", False)
    if not p.host:
        bm.verts[0].co.x = 2
        bmesh.update_edit_mesh(data, destructive=False)
        room.process([], time.monotonic())
        assert room.replica.waiting
        p.wait("committed", False)
        # Discard the unread ACK, but retain the scene and in-flight transaction.
        room.link.sock.close()
        room.tick()
        assert room.reconnecting == 1 and not room.link
        p.signal("offline")
        scene.frame_set(15)
        camera.shift_y = 0.125
        camera.dof.aperture_fstop = 8
        light.color = (0.25, 0.5, 0.75)
        bm.verts[0].co.x = 8
        bm.verts[-1].co.z = 9
        bmesh.update_edit_mesh(data, destructive=False)
        p.wait("remote", False)
    else:
        p.until("first edit", lambda: bm.verts[0].co.x == 2)
        p.signal("committed")
        p.wait("offline")
        p.until("disconnected", lambda: len(room.peers) == 1)
        camera.clip_end = 333
        light.shadow_soft_size = 1.5
        bm.verts[0].co.y = 7
        bmesh.update_edit_mesh(data, destructive=False)
        room.process([], time.monotonic())
        p.until("remote edit", lambda: room.replica.revision == 3)
        p.signal("remote")
    p.until("restored", lambda: room.replica.revision >= 4 and len(room.peers) == 2 and
            not room.replica.waiting and not room.replica.pending and room.latency is not None)
    assert (room.replica.client == initial) == p.host
    assert pin and pin == room.fingerprint
    assert not room.reconnecting and not room.replica.conflicts and not room.deferred
    assert room.replica.revision == 4 and data.is_editmode
    assert tuple(bm.verts[0].co[:2]) == (8, 7) and bm.verts[-1].co.z == 9
    assert room.replica.server["mesh/" + data.name] == editmesh.capture(data)
    assert camera.shift_y == 0.125 and camera.dof.aperture_fstop == 8, (
        p.role, camera.shift_y, camera.dof.aperture_fstop)
    assert tuple(light.color) == (0.25, 0.5, 0.75) and light.shadow_soft_size == 1.5
    assert camera.clip_end == 333
    assert room.replica.server["camera/" + camera.name]["lens"] == 50
    assert room.replica.server["camera/" + camera.name]["dof"]["focus_distance"] == 3
    assert room.replica.server["light/" + light.name]["energy"] == 500
    assert camera.lens == (50 if p.host else 80)
    assert camera.dof.focus_distance == (3 if p.host else 5)
    assert light.energy == (500 if p.host else 800)
    # Editing a second, static member of the same DOF settings at the new
    # frame must not leak the evaluated focus distance into the room either.
    p.signal("resumed")
    p.wait("resumed", False)
    if not p.host:
        camera.dof.aperture_ratio = 2
        room.process([], time.monotonic())
    p.until("second camera edit", lambda: room.replica.revision >= 5 and not room.replica.waiting)
    assert room.replica.revision == 5 and not room.replica.pending
    assert camera.dof.aperture_ratio == 2 and camera.dof.focus_distance == (3 if p.host else 5)
    assert room.replica.server["camera/" + camera.name]["dof"]["focus_distance"] == 3
    p.signal("ok")
    p.wait("ok", False)
    print(p.role, "TLS resume, lost ACK and offline mesh edits passed", flush=True)


register()
try:
    run()
finally:
    unregister()
