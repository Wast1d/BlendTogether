# SPDX-License-Identifier: GPL-3.0-or-later
"""Two real editors, 250,000 points, one patch per participant and no mode switch."""
from pathlib import Path
import sys
import time

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as p
from blend_together import editmesh, live, mesh, register, ui, unregister, wire


def run():
    assert bpy.app.background and not bpy.data.filepath
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=499, y_subdivisions=499)
    ob = bpy.context.object
    data = ob.data
    topic = "mesh/" + data.name
    assert len(data.vertices) == 250000
    if not p.host:
        p.wait("ready", False)
    room = ui.active = p.session = p.Session("127.0.0.1", int(p.port), p.role, p.token, p.host)
    p.until("initial state", lambda: room.replica and room.replica.revision == 1)
    if p.host:
        p.signal("ready")
    p.until("two peers", lambda: len(room.peers) == 2)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    bm.verts.ensure_lookup_table()
    chosen = bm.verts[0 if p.host else -1]
    bm.select_history.clear()
    bm.select_history.add(chosen)
    room.process([], time.monotonic())
    assert not room.adapter.warnings and not room.replica.waiting, room.adapter.warnings
    p.signal("edit")
    p.wait("edit", False)
    chosen.co.z = 3 if p.host else 7
    bmesh.update_edit_mesh(data, destructive=False)
    frozen = room.observed[topic]
    t = time.perf_counter()
    preview = live.preview(data, frozen)
    elapsed = time.perf_counter() - t
    assert preview != frozen and sum(preview[k] != frozen[k] for k in frozen) == 1
    t = time.perf_counter()
    room.process([], time.monotonic())
    sent = time.perf_counter() - t
    outgoing = room.replica.submitted
    assert outgoing and len(outgoing["changes"][topic]) == 1
    assert len(wire.encode(outgoing)) < 6000
    p.signal("queued")
    p.wait("queued", False)
    p.until("both points", lambda: room.replica.revision == 3 and not room.replica.pending
            and not room.replica.waiting)
    assert data.is_editmode and bm.select_history.active == chosen
    assert bm.verts[0].co.z == 3 and bm.verts[-1].co.z == 7
    assert not room.deferred and not room.replica.conflicts and not room.adapter.failures
    assert editmesh.capture(data) == room.replica.server[topic]
    p.signal("done")
    p.wait("done", False)
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == room.replica.server[topic]
    p.signal("ok")
    print(p.role, "250k cage passed, preview ms", round(elapsed * 1000, 3),
          "commit ms", round(sent * 1000, 3), "patch bytes", len(wire.encode(outgoing)), flush=True)


register()
try:
    run()
finally:
    unregister()
