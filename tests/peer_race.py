# SPDX-License-Identifier: GPL-3.0-or-later
"""Two clients must both submit a patch before either can poll the relay."""
import time

import bpy

import blender_advanced as p
from blend_together import ui


def barrier(name):
    p.signal(name)
    p.wait(name, False)


def start(**options):
    assert bpy.app.background and not bpy.data.filepath
    bpy.context.view_layer.update()
    if not p.host:
        p.wait("ready", False)
    room = ui.active = p.session = p.Session("127.0.0.1", int(p.port), p.role, p.token, p.host, **options)
    p.until("initial state", lambda: room.replica and room.replica.revision == 1)
    if p.host:
        p.signal("ready")
    p.until("peers", lambda: len(room.peers) == 2)
    assert not room.adapter.warnings, room.adapter.warnings
    return room


def race(tag, fn):
    room = p.session
    barrier(tag + "-start")
    revision = room.replica.revision
    fn()
    bpy.context.view_layer.update()
    room.next_capture = 0
    room.process([], time.monotonic(), force=False)
    assert not room.adapter.warnings, room.adapter.warnings
    assert room.replica.waiting, (p.role, tag, room.adapter.warnings)
    barrier(tag + "-sent")
    p.until(tag, lambda: room.replica.revision >= revision + 2 and
            not room.replica.waiting and not room.replica.pending or room.replica.conflicts)
    assert not room.deferred and not room.replica.conflicts, (tag, room.deferred.keys(),
                                                              room.replica.conflicts)
    assert not room.adapter.failures, room.adapter.failures
    assert not room.adapter.warnings, room.adapter.warnings
    assert room.replica.revision == revision + 2, (tag, room.replica.revision, revision)
    barrier(tag + "-end")
