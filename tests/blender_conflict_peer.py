# SPDX-License-Identifier: GPL-3.0-or-later
"""A real same-axis conflict preserves an offline mesh for the losing peer."""
from pathlib import Path
import sys
import time

import bmesh
import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blend_together import editmesh, register, ui, unregister


def run():
    cube = bpy.context.object
    protected = bpy.data.objects.new("Protected", cube.data.copy())
    bpy.context.scene.collection.objects.link(protected)
    protected.shape_key_add(name="Basis")
    protected.shape_key_add(name="Expression")
    protected.vertex_groups.new(name="Skin").add([0], 0.125, "REPLACE")
    if not peer.host:
        peer.wait("ready", False)
    room = ui.active = peer.session = peer.Session(
        "127.0.0.1", int(peer.port), peer.role, peer.token, peer.host)
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("artists", lambda: len(room.peers) == 2)
    data = bpy.context.object.data
    topic = "mesh/" + data.name
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(data)
    bm.verts.ensure_lookup_table()
    room.process([], time.monotonic())
    peer.signal("edit")
    peer.wait("edit", False)
    n = room.replica.revision
    value = 5 if peer.host else 7
    bm.verts[0].co.x = value
    bm.verts[1 if peer.host else 2].co.y = value
    bmesh.update_edit_mesh(data, destructive=False)
    room.process([], time.monotonic())
    assert room.replica.waiting
    peer.signal("queued")
    peer.wait("queued", False)
    peer.until("two edits", lambda: room.replica.revision >= n + 2 and
               not room.replica.pending and not room.replica.waiting)
    assert bm.verts[1].co.y == 5 and bm.verts[2].co.y == 7
    assert data.is_editmode and editmesh.capture(data) == room.replica.server[topic]
    assert not room.deferred and not room.adapter.failures
    winner = bm.verts[0].co.x
    assert winner in (5, 7)
    if winner != value:
        assert room.replica.conflicts == {topic}
        backup = bpy.data.meshes[room.adapter.recoveries[topic]]
        assert backup.use_fake_user and backup.vertices[0].co.x == value
        assert not any(o.data == backup for o in bpy.data.objects)
        assert not any(backup.name in name for name in room.replica.server)
    else:
        assert not room.replica.conflicts and not room.adapter.recoveries
    peer.signal("winner-" + str(int(winner)))
    peer.signal("compared")
    peer.wait("compared")
    assert (peer.folder / (peer.other + "-winner-" + str(int(winner)))).exists(), (
        peer.role, winner, room.replica.revision, list(peer.folder.iterdir()))
    bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.object.select_all(action="DESELECT")
    protected.select_set(True)
    bpy.context.view_layer.objects.active = protected
    protected.active_shape_key_index = 1
    bpy.ops.object.mode_set(mode="EDIT")
    room.process([], time.monotonic())
    n = room.replica.revision
    peer.signal("keyed")
    peer.wait("keyed", False)
    keyed = bmesh.from_edit_mesh(protected.data)
    keyed.verts.ensure_lookup_table()
    layer = keyed.verts.layers.deform.active
    keyed.verts[0].co.x = value
    keyed.verts[0][layer][0] = value / 8
    bmesh.update_edit_mesh(protected.data, destructive=False)
    bpy.context.view_layer.update()
    room.process([], time.monotonic())
    assert room.replica.waiting
    peer.signal("keyed-sent")
    peer.wait("keyed-sent", False)
    peer.until("keyed conflict", lambda: room.replica.revision >= n + 1 and
               not room.replica.waiting and not room.replica.pending)
    assert not room.deferred and not room.adapter.failures and protected.mode == "EDIT"
    assert keyed.verts[0].co.x == keyed.verts[0][layer][0] * 8
    key = "mesh/" + protected.data.name
    if keyed.verts[0].co.x != value:
        assert {key, "skin/" + protected.name} <= room.replica.conflicts
        copy = bpy.data.meshes[room.adapter.recoveries[key]]
        assert copy.use_fake_user and copy.shape_keys.key_blocks["Expression"].data[0].co.x == value
        assert copy.vertices[0].groups[0].weight == value / 8
        assert not any(o.data == copy for o in bpy.data.objects)
        assert not any(copy.name in k for k in room.replica.server)
    else:
        assert key not in room.adapter.recoveries
    bpy.ops.object.mode_set(mode="OBJECT")
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "live conflict and local backup passed", flush=True)


register()
try:
    run()
finally:
    unregister()
