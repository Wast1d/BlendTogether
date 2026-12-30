# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless Blender 4.2 Grease Pencil regression test."""

import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import pencil_legacy as pencil, sync


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def copy(source, target, previous=None):
    state = pencil.capture(source)
    pencil.apply(target, wire(state), previous)
    bpy.context.view_layer.update()
    result = pencil.capture(target)
    assert result == state, [k for k in state if result.get(k) != state[k]]
    return result


def drawing(name):
    data = pencil.blocks().new(name)
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    assert obj.type == "GPENCIL"
    return obj


def stroke(frame, offset=0):
    line = frame.strokes.new()
    line.points.add(count=3)
    line.points[0].co = (1 + offset, 0, 0)
    line.points[1].co = (1 + offset, 1, 0.25)
    line.points[2].co = (offset, 1, 0)
    line.points[1].pressure = 0.75
    line.points[2].strength = 0.5
    line.points[0].vertex_color = (1, 0.25, 0, 1)
    line.points[1].uv_rotation = 0.75
    line.use_cyclic = True
    line.material_index = 1
    line.line_width = 23
    line.start_cap_mode = "FLAT"
    line.vertex_color_fill = (0, 0, 1, 0.5)
    line.points.update()
    return line


def test_drawings():
    source, target = drawing("Sketch"), drawing("Replica")
    d, t = source.data, target.data
    for name in ("Ink", "Red"):
        material = bpy.data.materials.new(name)
        bpy.data.materials.create_gpencil_data(material)
        d.materials.append(material)
        t.materials.append(material)
    d.stroke_depth_order = "3D"
    d.pixel_factor = 1.5
    layer = d.layers.new("Traits / 漢")
    layer.opacity = 0.5
    layer.line_change = 2
    layer.location.z = 0.25
    layer.blend_mode = "MULTIPLY"
    frame = layer.frames.new(1)
    frame.keyframe_type = "BREAKDOWN"
    line = stroke(frame)
    extra = stroke(frame, 2)
    later = layer.frames.new(12)
    stroke(later, 3)
    layer2 = d.layers.new("Overlay")
    layer2.frames.new(-3)
    before = copy(d, t)
    # A real evaluated drawing must be visible at the current timeline frame.
    evaluated = target.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    assert len(evaluated.layers[0].active_frame.strokes) == 2

    t.layers.active = t.layers[0]
    t.layers[0].select = True
    replica = t.layers[0].frames[0]
    replica.select = True
    replica.strokes[1].select = True
    line.points[0].co.z += 0.25
    after = copy(d, t, before)
    patch_set = sync.difference({"pencil/a": before}, {"pencil/a": after})
    assert list(patch_set["changes"]["pencil/a"]) == ["f:0:1"]
    assert t.layers.active.info == layer.info and t.layers[0].select
    assert replica.select and replica.strokes[1].select

    # A peer inserts a stroke before our selected stroke and then erases it.
    replica.strokes[1].points[0].select = True
    inserted = wire(after)
    inserted["f:0:1"]["strokes"].insert(0, inserted["f:0:12"]["strokes"][0])
    with patch.object(pencil.mesh, "_unpack", side_effect=AssertionError("decoded a survivor")):
        pencil.apply(t, inserted)
        assert replica.strokes[2].select and replica.strokes[2].points[0].select
        assert not replica.strokes[1].select
        pencil.apply(t, after)
        assert replica.strokes[1].select and replica.strokes[1].points[0].select

    # Distinct keyframes merge. The second peer also sends edits back to the first.
    line.points[0].strength = 0.375
    t.layers[0].frames[1].strokes[0].points[0].pressure = 0.125
    left, right = pencil.capture(d), pencil.capture(t)
    conflicts = set()
    merged = sync.merge("pencil/Sketch", after, left, right, conflicts, None)
    assert not conflicts and merged["f:0:1"] == left["f:0:1"] and merged["f:0:12"] == right["f:0:12"]
    pencil.apply(d, merged, left)
    pencil.apply(t, merged, right)
    assert pencil.capture(t) == pencil.capture(d) == merged

    bpy.context.view_layer.objects.active = target
    target.select_set(True)
    bpy.ops.ed.undo_push(message="Prepare drawing")
    assert bpy.ops.object.mode_set(mode="PAINT_GPENCIL") == {"FINISHED"}
    frame.strokes.remove(line)
    copy(d, t)
    assert replica.strokes[0].select
    extra.points.pop()
    copy(d, t)
    extra.points.add(count=3)
    copy(d, t)
    assert target.mode == "PAINT_GPENCIL"
    bpy.ops.object.mode_set(mode="OBJECT")

    t.layers.active.lock = True
    layer.info = "New Ink"
    copy(d, t)
    assert t.layers.active.info == layer.info and t.layers.active.lock and t.layers.active.select
    d.layers.move(layer2, "DOWN")
    layer2.info = "New name"
    layer.frames.remove(later)
    copy(d, t)
    assert t.layers.active.info == layer.info

    def rejects(bad):
        original = pencil.capture(t)
        try:
            pencil.apply(t, bad)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid Grease Pencil snapshot accepted")
        assert pencil.capture(t) == original

    before = pencil.capture(d)
    for changes in ({"layout": ["Ink", "Ink"]}, {"f:1:0": {}}, {"f:5:0": before["f:1:1"]},
                    {"settings": None}, {"l:0": None}, {"stray": 1}):
        rejects(before | changes)
    for key, value in (("material_index", 99), ("material_index", -1),
                       ("vertex_color_fill", [1]), ("line_width", 3000),
                       ("hardness", float("nan")), ("use_cyclic", 1)):
        bad = wire(before)
        bad["l:0"]["hide"] = True
        bad["f:1:1"]["strokes"][0]["props"][key] = value
        rejects(bad)
    for key, value in (("points", "corrupt"), ("count", 0), ("count", 999999)):
        bad = wire(before)
        bad["f:1:1"]["strokes"][0][key] = value
        rejects(bad)
    with patch.object(pencil, "_MAX_PER_STROKE", 1):
        try:
            pencil.capture(t)
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized stroke accepted")

    frame.strokes.remove(extra)
    copy(d, t)
    d.layers.remove(layer)
    d.layers.remove(layer2)
    copy(d, t)
    assert not t.layers


def test_builtin():
    for kind in ("EMPTY", "STROKE", "MONKEY"):
        assert bpy.ops.object.gpencil_add(type=kind) == {"FINISHED"}
        source = bpy.context.object.data
        replica = drawing("Copy of " + kind).data
        for mat in source.materials:
            replica.materials.append(mat)
        copy(source, replica)


if __name__ == "__main__" and bpy.app.version < (4, 3, 0):
    assert bpy.app.background
    test_drawings()
    test_builtin()
    print("Legacy strokes, selection, erasure, layers, keyframes and validation passed")
