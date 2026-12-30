# SPDX-License-Identifier: GPL-3.0-or-later
"""Live two-way notes, playhead and camera settings. Run through duet.py."""
from pathlib import Path
import sys
import time

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blend_together import register, ui, unregister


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
        sc.frame_set(21)
        sc.camera.data.dof.focus_object = bpy.data.objects["Cube"]
        bpy.data.objects["Cube"].constraints.new("COPY_SCALE").target = sc.camera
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
    text = bpy.data.texts["Notes"]
    assert text.as_string() == "first\nsecond"
    peer.signal("pause")
    peer.wait("pause", False)
    text.from_string("host\nsecond" if peer.host else "first\nguest")
    if not peer.host:
        sc.frame_set(38, subframe=0.5)
        bpy.data.objects["Cube"].location.y = 5
        sc.render.fps = 30
    room.process([], time.monotonic())
    peer.signal("queued")
    peer.wait("queued", False)
    peer.until("independent lines and playhead", lambda: text.as_string() == "host\nguest"
               and sc.frame_current == 38 and sc.frame_subframe == 0.5 and sc.render.fps == 30
               and bpy.data.objects["Cube"].location.y == 5
               and not room.replica.waiting and not room.replica.pending)
    assert bpy.data.objects["Cube"].location.x == 2
    assert not room.replica.conflicts, room.replica.conflicts
    assert not room.adapter.failures, room.adapter.failures
    peer.signal("ok")
    peer.wait("ok", False)


register()
try:
    run()
finally:
    unregister()
