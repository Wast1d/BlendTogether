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
        bm.verts[0].co.x = 8
        bm.verts[-1].co.z = 9
        bmesh.update_edit_mesh(data, destructive=False)
        p.wait("remote", False)
    else:
        p.until("first edit", lambda: bm.verts[0].co.x == 2)
        p.signal("committed")
        p.wait("offline")
        p.until("disconnected", lambda: len(room.peers) == 1)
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
    p.signal("ok")
    p.wait("ok", False)
    print(p.role, "TLS resume, lost ACK and offline mesh edits passed", flush=True)


register()
try:
    run()
finally:
    unregister()
