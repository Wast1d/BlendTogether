# SPDX-License-Identifier: GPL-3.0-or-later
"""Modern Grease Pencil probes on native Blender data, including erasure."""

from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import pencil, sync


def reject(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("Invalid Grease Pencil input accepted")


def state(data):
    return json.loads(json.dumps(pencil.capture(data), allow_nan=False))


def copy(source, target, previous=None):
    value = state(source)
    pencil.apply(target, value, previous)
    actual = state(target)
    assert value == actual, [k for k in value if actual.get(k) != value[k]]
    assert pencil.capture(target, actual) is actual
    return value


def line(drawing, length, offset):
    drawing.add_strokes([length])
    stroke = drawing.strokes[-1]
    stroke.material_index = 1
    stroke.cyclic = True
    stroke.start_cap = 1
    stroke.end_cap = 0
    stroke.fill_opacity = 0.5
    stroke.fill_color = (1, 0.25, 0.75, 1)
    stroke.softness = 0.25
    stroke.aspect_ratio = 1.25
    stroke.time_start = 2.5
    for i, point in enumerate(stroke.points):
        point.position = (offset + i, 0.25 * i, i ** 2)
        point.radius = 0.0625 * (i + 1)
        point.opacity = 0.75
        point.vertex_color = (1, 0.5, 0.25, 1)
        point.rotation = 0.5
        point.delta_time = 0.5 * i
    drawing.tag_positions_changed()


def test_wire_replication():
    key, topic = "f:0:1", "pencil/Ink"

    def snapshot(*strokes):
        return {topic: {"layout": ["Lines"], key: {"type": "KEYFRAME", "strokes": list(strokes)}}}

    def join(name, stored, revision):
        return sync.Replica(dict(client=name, state=json.loads(json.dumps(stored)),
                                 revision=revision), None)

    stored = {}
    original = snapshot("A", "B", "C")
    host = join("A", stored, 0)
    host.observe({}, original)
    stored = sync.updated(stored, host.outgoing())
    peers = [join(name, stored, 1) for name in "ABC"]
    assert all(p.server == original for p in peers)
    revision = 1
    for changes, expected in (
        ([snapshot("a", "B", "C"), snapshot("A", "b", "C"), snapshot("A", "B", "C", "D")],
         snapshot("a", "b", "C", "D")),
        ([snapshot("a", "b", "C", "D", v) for v in "EFG"],
         snapshot("a", "b", "C", "D", "E", "F", "G")),
    ):
        for client, value in zip(peers, changes):
            client.observe(client.server, value)
        attempts = [p.outgoing() for p in peers]
        for client, offer in zip(peers, attempts):
            if offer["base"] < revision:
                client.receive(dict(type="retry", seq=offer["seq"], revision=revision))
                offer = client.outgoing()
            assert offer["base"] == revision
            assert len(offer["changes"][topic]) == 1
            assert next(iter(offer["changes"][topic])).startswith("s:")
            revision += 1
            stored = sync.updated(stored, offer)
            for p in peers:
                p.receive(dict(offer, client=client.client, revision=revision))
        assert not any(p.conflicts or p.pending for p in peers)
        assert all(p.server == p.wanted == expected for p in peers)
        assert join("Late", stored, revision).server == expected
    # Erase an entire drawing, including all flattened stroke fields.
    peers[0].observe(expected, snapshot())
    stored = sync.updated(stored, peers[0].outgoing())
    assert join("Last", stored, revision + 1).server == snapshot()


def test_selection_and_cache():
    data = pencil.blocks().new("Source selection")
    target = pencil.blocks().new("Selection")
    drawing = data.layers.new("Ink").frames.new(1).drawing
    for i in range(3):
        line(drawing, 4, i)
    before = copy(data, target)
    dst = target.layers[0].frames[0].drawing
    for stroke in dst.strokes:
        for point in stroke.points:
            point.select = False
    dst.strokes[1].points[0].select = True
    drawing.remove_strokes(indices=[0])
    after = state(data)
    with patch.object(pencil.mesh, "_unpack", side_effect=AssertionError("decoded a survivor")):
        pencil.apply(target, after)
        assert dst.strokes[0].points[0].select and not dst.strokes[1].points[0].select
    pencil.apply(target, before)
    assert dst.strokes[1].points[0].select and not dst.strokes[0].points[0].select
    props = deepcopy(before)
    props["l:0"]["opacity"] = 0.125
    with patch.object(pencil.mesh, "_unpack", side_effect=AssertionError("decoded unchanged frame")):
        pencil.apply(target, props)
    assert state(target) == props
    # Even a claimed previous snapshot cannot authorize malformed input.
    bad = deepcopy(before)
    bad["f:0:1"]["strokes"][0][2] = "malformed"
    reject(pencil.apply, target, bad, bad)
    assert state(target) == props


def test_cached_capture():
    data = pencil.blocks().new("Cached")
    d = data.layers.new("Layer").frames.new(1).drawing
    for i in range(3):
        line(d, 5, i)
    old = pencil.capture(data)
    with patch.object(pencil.mesh, "_pack", side_effect=AssertionError("repacked unchanged strokes")):
        assert pencil.capture(data, old) is old
    # Change just the middle row, then a stroke property, then append.
    for edit in (lambda: setattr(d.strokes[1].points[0], "radius", 0.125),
                 lambda: setattr(d.strokes[0], "cyclic", False),
                 lambda: line(d, 5, 3)):
        edit()
        with patch.object(pencil.mesh, "_pack", wraps=pencil.mesh._pack) as pack:
            updated = pencil.capture(data, old)
            assert pack.call_count == 1
        assert updated != old and updated == pencil.capture(data)
        old = updated
    d.resize_strokes([1, 3, 5, 2])
    assert pencil.capture(data, old) == pencil.capture(data)


def test_cached_replay():
    src = pencil.blocks().new("Sender")
    dst = pencil.blocks().new("Receiver")
    drawing = src.layers.new("Layer").frames.new(1).drawing
    for i in range(5):
        line(drawing, 4, i)
    copy(src, dst)
    previous = pencil.capture(dst)
    line(drawing, 4, 9)
    expected = state(src)
    with patch.object(pencil.mesh, "_pack", side_effect=AssertionError("repacked during replay")), \
            patch.object(pencil.mesh, "_unpack", wraps=pencil.mesh._unpack) as unpack:
        pencil.apply(dst, expected, previous)
        assert unpack.call_count == 1
    assert state(dst) == expected
    # A stale snapshot never hides intervening Blender writes.
    previous = pencil.capture(dst)
    dst.layers[0].frames[0].drawing.strokes[2].points[0].radius = 3.125
    with patch.object(pencil.mesh, "_pack", wraps=pencil.mesh._pack) as pack:
        pencil.apply(dst, expected, previous)
        assert pack.call_count == 1
    assert state(dst) == expected
    # Neither a modified local snapshot nor a peer-supplied list can
    # introduce malformed data by comparing equal to a cached frame.
    for field in ("blob", "boolean"):
        forged = pencil.capture(dst)
        row = forged["f:0:1"]["strokes"][0]
        if field == "blob":
            row[2] = "not encoded geometry"
        else:
            row[3]["cyclic"] = 1
        reject(pencil.apply, dst, forged, forged)
        assert state(dst) == expected


def native_brush():
    # Earlier releases expose the operator with no executable background
    # callback. On 5.3+, replay a real brush and check the new timing/UV data.
    bpy.ops.object.grease_pencil_add(type="STROKE", location=(0, 0, 0))
    data = bpy.context.object.data
    target = pencil.blocks().new("Brush recipient")
    before = copy(data, target)
    bpy.ops.ed.undo_push(message="Prepare Grease Pencil")
    bpy.ops.object.mode_set(mode="PAINT_GREASE_PENCIL")
    context = bpy.context
    area = next(a for a in context.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")
    with context.temp_override(area=area, region=region):
        stroke = []
        for i in range(10):
            mouse = (region.width / 2 + i * 5, region.height / 2 + i * 2)
            step = dict(name="test", is_start=i == 0, location=(0.1 * i, 0, 0),
                        mouse=mouse, mouse_event=mouse, pressure=1.0, size=120.0,
                        x_tilt=0, y_tilt=0, time=0.1 * i)
            if "pen_flip" in bpy.types.OperatorStrokeElement.bl_rna.properties:
                step["pen_flip"] = False
            stroke.append(step)
        assert bpy.ops.grease_pencil.brush_stroke(stroke=stroke) == {"FINISHED"}
    after = copy(data, target, before)
    diff = sync.difference(before, after)["changes"]
    assert len(diff) == 1
    key, frame = next(iter(diff.items()))
    assert frame["strokes"][:-1] == before[key]["strokes"]
    assert frame["strokes"][-1][0] > 1
    bpy.ops.object.mode_set(mode="OBJECT")
    print("Native Grease Pencil brush append and replay passed")


def run():
    assert bpy.app.background
    blocks = pencil.blocks()
    bpy.ops.object.grease_pencil_add(type="MONKEY")
    monkey = bpy.context.object.data
    target = blocks.new("Receiver")
    obj = bpy.data.objects.new("Receiver", target)
    bpy.context.scene.collection.objects.link(obj)
    for mat in monkey.materials:
        target.materials.append(mat)
    previous = copy(monkey, target)
    assert len(target.layers) == 2

    data = blocks.new("Ink")
    for mat in monkey.materials:
        data.materials.append(mat)
    data.stroke_depth_order = "3D"
    layer = data.layers.new("Encre : é")
    layer.opacity = 0.75
    layer.blend_mode = "MULTIPLY"
    layer.tint_color = (0.25, 0.5, 0.75)
    layer.tint_factor = 0.5
    layer.translation = (1, 0, 3)
    layer.scale = (1.5, 1, 2)
    layer.radius_offset = 0.0125
    layer.pass_index = 2
    layer.frames.new(-7)
    frame = layer.frames.new(9)
    frame.keyframe_type = "BREAKDOWN"
    line(frame.drawing, 4, 2)
    line(frame.drawing, 3, 5)
    layer = data.layers.new("Overlay")
    line(layer.frames.new(1).drawing, 1, 2)
    previous = copy(data, target, previous)
    dst = target.layers[0].frames[1].drawing
    stroke = dst.strokes[0]
    assert stroke.cyclic and stroke.material_index == 1
    assert tuple(stroke.fill_color) == (1, 0.25, 0.75, 1)
    point = stroke.points[2]
    assert tuple(point.position) == (4, 0.5, 4)
    assert tuple(point.vertex_color) == (1, 0.5, 0.25, 1)
    assert point.radius == 0.1875 and point.opacity == 0.75

    # Active layer, keyframe selection and local point selection must survive.
    target.layers.active = target.layers[1]
    target.layers[0].frames[1].select = True
    point.select = False
    assert state(target) == previous
    src = data.layers[0].frames[1].drawing
    src.strokes[0].points[0].position.x = 14
    src.strokes[0].points[1].radius = 0.5
    line(src, 2, 8)
    changed = copy(data, target, previous)
    assert set(sync.difference(previous, changed)["changes"]) == {"f:0:9"}
    assert target.layers.active.name == "Overlay" and target.layers[0].frames[1].select
    assert not target.layers[0].frames[1].drawing.strokes[0].points[2].select

    # The other participant erases, resizes and reorders layers, then clears.
    dst = target.layers[0].frames[1].drawing
    dst.remove_strokes(indices=[1])
    dst.resize_strokes([2, 3])
    previous = copy(target, data, changed)
    assert [len(s.points) for s in data.layers[0].frames[1].drawing.strokes] == [2, 3]
    target.layers[0].frames[1].drawing.remove_strokes()
    target.layers[0].frames.remove(-7)
    target.layers.move_top(target.layers[0])
    previous = copy(target, data, previous)
    assert data.layers[0].name == "Overlay"
    assert not len(data.layers[1].frames[0].drawing.strokes)

    # Guard the entire operation, including errors in a later frame.
    for value in ([-1, ["position"], "", {}], [1, ["position"], "invalid", {}],
                  [1, ["position"], "", {"material_index": -1}]):
        malformed = deepcopy(previous)
        malformed["l:0"]["opacity"] = 0.125
        malformed["f:1:9"]["strokes"].append(value)
        reject(pencil.apply, data, malformed, previous)
        assert state(data) == previous
    with patch.object(pencil, "_MAX_POINTS", 0):
        reject(pencil.capture, data)
    data.layers[0].frames[0].drawing.attributes.new("Keep local", "FLOAT", "POINT")
    reject(pencil.apply, data, state(monkey))
    assert "Keep local" in data.layers[0].frames[0].drawing.attributes
    target.layers.remove(target.layers[0])
    copy(target, monkey)
    target.layers.remove(target.layers[0])
    copy(target, monkey)
    assert len(monkey.layers) == 0
    print("Modern Grease Pencil, native sample, layer order, keyframes, changes and erasure passed")


if bpy.app.version >= (4, 3, 0):
    test_wire_replication()
    test_selection_and_cache()
    test_cached_capture()
    test_cached_replay()
    run()
    if bpy.app.version >= (5, 3, 0):
        native_brush()
else:
    print("Use the legacy Grease Pencil test on Blender 4.2")
