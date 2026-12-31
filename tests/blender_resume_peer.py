# SPDX-License-Identifier: GPL-3.0-or-later
"""Drop an encrypted connection after delivery, before the sender reads its ACK."""
from pathlib import Path
import sys
import time
from unittest.mock import patch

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
    if not p.host:
        with patch.object(room, "modal_state", return_value=(False, True)):
            p.until("initial welcome", lambda: room.inbox and room.inbox[0]["type"] == "welcome")
            room.link.last_read -= 36
            room.tick()
            assert room.replica is None and room.inbox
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
    # A full TCP send window can persist without an error, preventing even
    # the next ping from leaving. Keep the receiver's relay alive, simulate
    # a blocked writer and advance only this Blender client's watchdog.
    p.signal("before-stall")
    p.wait("before-stall", False)
    if not p.host:
        previous = room.replica.client
        room.link.flush = lambda: True
        room.ping_at = None
        bm.verts[1].co.x = 11
        bmesh.update_edit_mesh(data, destructive=False)
        room.process([], time.monotonic())
        assert room.replica.waiting and room.link.pending
        room.tick()
        with patch("blend_together.session.time") as clock:
            # One byte of progress across the threshold keeps the transfer
            # alive. No bytes from this simulated upload reach the socket.
            clock.monotonic.return_value = time.monotonic() + 36
            room.link.flush = lambda: room.link.pending.pop() is not None
            room.tick()
            assert room.link and room.link.pending and not room.reconnecting
            room.link.flush = lambda: True
            clock.monotonic.return_value += 36
            room.tick()
        assert room.reconnecting == 1 and not room.link, "Stalled upload was never retried"
        room.resume_at = 0
        # While an operator has the scene locked, a complete welcome can
        # wait in the inbox for longer than the transport timeout.
        with patch.object(room, "modal_state", return_value=(False, True)):
            p.until("queued welcome", lambda: room.inbox and room.inbox[0]["type"] == "welcome")
            restored = room.link
            restored.last_read -= 36
            room.tick()
            assert room.link is restored and room.inbox, "Discarded a queued welcome"
        p.signal("stalled")
    else:
        p.wait("stalled", False)
    p.until("retry upload", lambda: room.replica.revision >= 6 and not room.replica.waiting
            and not room.replica.pending and len(room.peers) == 2 and room.latency is not None)
    if not p.host:
        assert room.replica.client != previous
    assert room.replica.revision == 6 and not room.replica.conflicts and not room.deferred
    assert data.is_editmode and bm.verts[1].co.x == 11
    assert room.replica.server["mesh/" + data.name] == editmesh.capture(data)
    print(p.role, "Stalled TLS upload and delayed welcome recovered", flush=True)
    p.signal("ok")
    p.wait("ok", False)
    print(p.role, "TLS resume, lost ACK and offline mesh edits passed", flush=True)


register()
try:
    run()
finally:
    unregister()
