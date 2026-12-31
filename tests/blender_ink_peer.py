# SPDX-License-Identifier: GPL-3.0-or-later
"""Two real Grease Pencil editors. Run via duet.py."""

from pathlib import Path
import sys
import time

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from peer_race import race
from blend_together import register, ui, unregister
from blend_together.scene import pencil

LEGACY = bpy.app.version < (4, 3, 0)
PAINT = "PAINT_GPENCIL" if LEGACY else "PAINT_GREASE_PENCIL"
TOPIC = "pencil/Board"


def stroke(frame, offset):
    if LEGACY:
        line = frame.strokes.new()
        line.points.add(count=3)
        line.line_width = 16
    else:
        frame.drawing.add_strokes([3])
        line = frame.drawing.strokes[-1]
    line.material_index = 1
    for i, p in enumerate(line.points):
        pos = (offset + i, 0, i * 0.125)
        if LEGACY:
            p.co, p.strength, p.pressure = pos, 0.5, 0.75
        else:
            p.position, p.opacity, p.radius = pos, 0.5, 0.125
        p.vertex_color = (1, 0, 0.25, 1)
    if LEGACY:
        line.points.update()
    else:
        frame.drawing.tag_positions_changed()
    frame.id_data.update_tag()
    bpy.context.view_layer.update()


def first(data):
    return next(f for f in data.layers["Ink"].frames if f.frame_number == 1)


def lines(data):
    frame = first(data)
    return frame.strokes if LEGACY else frame.drawing.strokes


def offsets(data):
    return [int((s.points[0].co if LEGACY else s.points[0].position).x) for s in lines(data)]


def seed():
    data = pencil.blocks().new("Board")
    obj = bpy.data.objects.new("Shared drawing", data)
    bpy.context.scene.collection.objects.link(obj)
    for name in ("Charcoal", "Ochre"):
        mat = bpy.data.materials.new(name)
        bpy.data.materials.create_gpencil_data(mat)
        ink = mat.grease_pencil
        for prop in ("show_stroke", "show_fill"):
            if prop in ink.bl_rna.properties:
                setattr(ink, prop, True)
        ink.color = (0.25, 0.125, 0, 1)
        ink.fill_color = (1, 0.75, 0.125, 1)
        data.materials.append(mat)
    if LEGACY:
        layer = data.layers.new("Ink", set_active=True)
    else:
        folder = data.layer_groups.new("Pages")
        group = data.layer_groups.new("Panel", parent_group=folder)
        guide = data.layers.new("Guide", layer_group=folder)
        layer = data.layers.new("Ink", set_active=True, layer_group=group)
        if bpy.app.version >= (5, 2, 0):
            layer.mask_layers.add(guide).invert = True
            layer.use_masks = True
    layer.opacity = 0.75
    stroke(layer.frames.new(1), 0)


def run():
    assert bpy.app.background
    if peer.host:
        seed()
    else:
        peer.wait("ready", False)
    room = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host)
    peer.session = ui.active = room
    peer.until("initial state", lambda: room.replica and room.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("peer", lambda: len(room.peers) == 2 and room.presence)
    obj = bpy.data.objects["Shared drawing"]
    data = obj.data
    assert offsets(data) == [0] and data.layers["Ink"].opacity == 0.75
    assert lines(data)[0].material_index == 1
    if not LEGACY:
        assert data.layers["Ink"].parent_group.parent_group.name == "Pages"
        if bpy.app.version >= (5, 2, 0):
            assert data.layers["Ink"].mask_layers["Guide"].invert
    ink = data.materials[1].grease_pencil
    assert ink and tuple(ink.fill_color) == (1, 0.75, 0.125, 1)
    if "show_fill" in ink.bl_rna.properties:
        assert getattr(ink, "show_fill")
    else:
        assert ink.is_fill_visible
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    assert bpy.ops.object.mode_set(mode=PAINT) == {"FINISHED"}
    peer.until("both artists painting", lambda: list(room.presence.values())[0][1] == PAINT
               and room.last_presence[1] == PAINT and not room.replica.waiting)
    if peer.host:
        peer.until("guest stroke", lambda: offsets(data) == [0, 5])
        p = lines(data)[1].points[2]
        assert list(p.vertex_color) == [1, 0, 0.25, 1]
        assert (p.strength if LEGACY else p.opacity) == 0.5
        if LEGACY:
            first(data).strokes.remove(lines(data)[0])
        else:
            first(data).drawing.remove_strokes(indices=[0])
        ink.color = (0.75, 0.25, 1, 1)
        data.update_tag()
        bpy.context.view_layer.update()
        peer.until("frame", lambda: "Notes" in data.layers and len(data.layers["Notes"].frames))
        assert data.layers["Notes"].frames[0].frame_number == 9
    else:
        stroke(first(data), 5)
        peer.until("host erasure", lambda: offsets(data) == [5] and ink.color[0] == 0.75)
        stroke(data.layers.new("Notes").frames.new(9), 30)

    peer.until("sync", lambda: not room.replica.waiting and not room.replica.pending
               and room.replica.server[TOPIC] == pencil.capture(data))
    assert obj.mode == PAINT
    peer.signal("pause")
    peer.wait("pause", False)
    start = room.replica.revision
    if not LEGACY:
        if peer.host:
            data.layer_groups["Pages"].use_onion_skinning = False
        elif bpy.app.version >= (5, 2, 0):
            data.layers["Ink"].mask_layers["Guide"].hide = True
    stroke(first(data), 10 if peer.host else 20)
    room.process([], time.monotonic())
    assert room.replica.waiting
    peer.signal("queued")
    peer.wait("queued", False)
    peer.until("concurrent drawing", lambda: room.replica.revision >= start + 2 and
               sorted(offsets(data)) == [5, 10, 20] and not room.replica.waiting)
    assert room.replica.server[TOPIC] == pencil.capture(data)
    assert not room.replica.conflicts, room.replica.conflicts
    if not LEGACY:
        assert not data.layer_groups["Pages"].use_onion_skinning
        if bpy.app.version >= (5, 2, 0):
            mask = data.layers["Ink"].mask_layers["Guide"]
            assert mask.hide and mask.invert and data.layers["Ink"].use_masks
        print(peer.role, "live nested Grease Pencil groups and versioned masks passed", flush=True)
    # The entire stroke is erased while another editor draws at the end.
    def erase(offset):
        index = offsets(data).index(offset)
        if LEGACY:
            first(data).strokes.remove(lines(data)[index])
        else:
            first(data).drawing.remove_strokes(indices=[index])
        data.update_tag()

    for name, operation, expected in (
        ("erase-append", lambda: erase(5) if peer.host else stroke(first(data), 40), [10, 20, 40]),
        ("append-erase", lambda: stroke(first(data), 50) if peer.host else erase(10), [20, 40, 50]),
        ("erase-erase", lambda: erase(20 if peer.host else 40), [50]),
    ):
        race(name, operation)
        assert sorted(offsets(data)) == expected and obj.mode == PAINT
        assert room.replica.server[TOPIC] == pencil.capture(data)
    print(peer.role, "live concurrent whole-stroke erasure and drawing passed", flush=True)
    peer.signal("combined")
    peer.wait("combined")
    if not peer.host:
        data.layers.remove(data.layers["Notes"])
        if LEGACY:
            for s in list(lines(data)):
                first(data).strokes.remove(s)
        else:
            first(data).drawing.remove_strokes()
        data.update_tag()
        bpy.context.view_layer.update()
        peer.wait("cleared")
    else:
        peer.until("guest erase", lambda: not lines(data) and "Notes" not in data.layers)
        peer.signal("cleared")
    assert obj.mode == PAINT and not room.adapter.failures
    bpy.ops.object.mode_set(mode="OBJECT")
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "live Grease Pencil join, paint, concurrent strokes, colors and erasure passed", flush=True)


register()
try:
    run()
finally:
    unregister()
