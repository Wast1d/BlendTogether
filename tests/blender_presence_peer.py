# SPDX-License-Identifier: GPL-3.0-or-later
"""Two background clients. Drive the real sampling path with known window positions."""

from pathlib import Path
import sys
from types import SimpleNamespace

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blend_together import presence, register, ui, unregister, views
from blend_together.relay import check_visual


def run():
    assert bpy.app.background
    if not peer.host:
        peer.wait("ready", False)
    ctx = bpy.context
    room = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host)
    peer.session = ui.active = room
    tracker = room.tracker = presence.Tracker(room)
    tracker.start()
    assert not tracker.handlers  # no GPU drawing in background
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("presence", lambda: len(room.peers) == 2 and room.presence)
    other = next(iter(room.presence))
    assert room.peers[other] == peer.other
    start = room.replica.revision
    config = ctx.window_manager.blend_together
    win = ctx.window.as_pointer()
    windows = {win: ctx.window}
    area = next(a for a in ctx.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")
    rv = area.spaces.active.region_3d
    camera = ctx.scene.camera
    matrix = camera.matrix_world.copy()
    initial = {o.name for o in ctx.scene.objects}
    # The simulated motion uses Blender's real viewport and evaluated geometry.
    xy = region.width // 2, region.height // 2
    event = SimpleNamespace(type="MOUSEMOVE", mouse_x=region.x + xy[0], mouse_y=region.y + xy[1])
    observer = SimpleNamespace(window=win, tracker=tracker)
    assert presence.BT_OT_observe_pointer.modal(observer, ctx, event) == {"PASS_THROUGH"}
    assert presence.region_at(ctx.window, *tracker.mouse[1:])[-1] == xy
    room.visual = check_visual(tracker.sample(windows, config))
    assert room.visual["hit"] is True, room.visual
    peer.until("3D pointer", lambda: "point" in room.visuals.get(other, {}))
    remote = room.visuals[other]
    assert len(remote["corners"]) == 4 and len(remote["rotation"]) == 4
    projected = views._project(region, rv.perspective_matrix, remote["point"])
    assert (Vector(projected) - Vector(xy)).length < 0.1
    assert views._overlay(region, rv, remote, presence.color(other), False, True, 1)[0]
    peer.signal("seen")
    peer.wait("seen")
    if peer.host:
        config.share_view = False
        room.visual = tracker.sample(windows, config)
        assert set(room.visual) == {"point", "hit"}
        peer.wait("pointer-only")
        config.share_pointer = False
        room.visual = tracker.sample(windows, config)
        assert not room.visual
        peer.wait("hidden")
        peer.until("caret", lambda: "caret" in room.visuals.get(other, {}))
        msg = room.visuals[other]
        assert msg["caret"] == [1, 3] and msg["editor"] == "TEXT_EDITOR"
        assert "secret" not in repr(msg)
        # Native text layout is unavailable without a draw pass. Supply a
        # deterministic layout on this end to check line/column projection.
        block = bpy.data.texts.new("Notes")
        block.write("different\nabc123")
        space = SimpleNamespace(type="TEXT_EDITOR", text=block,
                                region_location_from_cursor=lambda line, col: (12 + 8*col, 80 - 12*line))
        assert presence.editor_position(space, region, msg, 1) == (36, 68)
        block.name = "Unrelated"
        assert presence.editor_position(space, region, msg, 1) is None
        peer.signal("read")
        peer.until("view only", lambda: "editor" not in room.visuals.get(other, {}) and
                   "rotation" in room.visuals.get(other, {}))
        msg = room.visuals[other]
        assert "point" not in msg
        with ctx.temp_override(window=ctx.window, area=area, region=region):
            rv.view_location = (6, 3, 5)
            assert bpy.ops.blend_together.match_view(peer=other) == {"FINISHED"}
            assert (rv.view_location - Vector(msg["focus"])).length < 1e-4
        peer.signal("matched")
    else:
        peer.until("pointer only", lambda: set(room.visuals.get(other, {})) == {"point", "hit"})
        peer.signal("pointer-only")
        peer.until("hidden", lambda: other not in room.visuals)
        peer.signal("hidden")
        text_area = next(a for a in ctx.screen.areas if a.type == "PROPERTIES")
        text_area.type = "TEXT_EDITOR"
        text = text_area.spaces.active
        text.text = bpy.data.texts.new("Notes")
        text.text.write("a secret kept locally\nabc123")
        text.text.cursor_set(1, character=3)
        r = next(r for r in text_area.regions if r.type == "WINDOW")
        tracker.mouse = win, r.x + r.width//2, r.y + r.height//2
        room.visual = tracker.sample(windows, config)
        assert room.visual["caret"] == [1, 3]
        peer.wait("read")
        config.share_pointer = False
        room.visual = tracker.sample(windows, config)
        assert "editor" not in room.visual and "eye" in room.visual
        peer.wait("matched")

    assert camera.matrix_world == matrix
    assert {o.name for o in ctx.scene.objects} == initial
    assert room.replica.revision == start, (room.replica.revision, start)
    assert not room.adapter.failures
    peer.signal("ok")
    if peer.host:
        peer.wait("ok", False)
        peer.until("departure", lambda: other not in room.peers)
        assert other not in room.visuals and other not in room.presence
    else:
        peer.wait("ok", False)
    print(peer.role, "camera, pointer, caret, privacy and scene isolation passed", flush=True)


register()
try:
    run()
finally:
    unregister()
