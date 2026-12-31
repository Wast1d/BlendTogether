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


def test_erasure_merge():
    topic, frame = "pencil/Board", "f:0:1"

    def snapshot(strokes):
        return {"layout": ["Ink"], frame: {"type": "KEYFRAME", "strokes": list(strokes)}}

    for old, left, right, expected in (
        ("ABCD", "ABD", "ABCDE", "ABDE"),
        ("ABCD", "AD", "ACD", "AD"),
        ("ABCD", "BD", "BC", "B"),
        ("ABCD", "B", "CD", None),       # no shared anchor
        ("ABCD", "", "ABCDE", None),     # complete clear
        ("ABCD", "ADC", "ABCDE", None),  # reordering
        ("ABBD", "ABD", "ABBDE", None),  # ambiguous survivors
        ("ABCD", "ABD", "ABCDC", None),  # duplicated erased stroke
        ("ABCD", "ABD", "ABcD", None),   # erased stroke edited
    ):
        for ours, theirs in ((left, right), (right, left)):
            conflicts = set()
            merged = sync.merge(topic, snapshot(old), snapshot(ours), snapshot(theirs),
                                conflicts, None)
            assert conflicts == ({topic} if expected is None else set())
            assert merged == snapshot(theirs if expected is None else expected)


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


def test_tree_limits():
    data = pencil.blocks().new("Tree limits")
    parent = None
    for i in range(16):
        parent = data.layer_groups.new("Level " + str(i), parent_group=parent)
    layer = data.layers.new("Leaf", layer_group=parent)
    before = copy(data, pencil.blocks().new("Tree limit target"))
    bad = deepcopy(before)
    bad["tree"][0][0] = bad["tree"][1][1] = "é" * (pencil.penciltree.NAME_BYTES // 2 + 1)
    reject(pencil.apply, data, bad)
    assert state(data) == before
    group = data.layer_groups.new("Too deep", parent_group=parent)
    data.layers.move_to_layer_group(layer, group)
    reject(pencil.capture, data)


def test_hierarchy():
    from tempfile import TemporaryDirectory
    source = pencil.blocks().new("Grouped")
    target = pencil.blocks().new("Grouped target")
    obj = bpy.data.objects.new("Grouped pencil", target)
    bpy.context.scene.collection.objects.link(obj)
    lines = source.layer_groups.new("Lines/Art")
    clean = source.layer_groups.new("Clean", parent_group=lines)
    stroke = source.layers.new("Ink", layer_group=clean)
    line(stroke.frames.new(1).drawing, 3, 10)
    stroke.tint_color = (1, 0, 0)
    stroke.tint_factor = 0.75
    stroke.radius_offset = 0.125
    stroke.pass_index = 9
    bottom = source.layers.new("Base")
    bottom.tint_color = (0, 1, 0)
    bottom.tint_factor = 0.5
    bottom.pass_index = 3
    line(bottom.frames.new(4).drawing, 5, 5)
    source.layers.new("Guide", layer_group=lines)
    lines.hide, clean.lock, clean.use_masks, lines.use_onion_skinning = True, True, False, False
    if hasattr(lines, "color_tag"):
        lines.color_tag = "COLOR3"
    source.layers.new("Overlay")
    empty = source.layer_groups.new("Empty", parent_group=lines)
    if bpy.app.version < (4, 5, 0):
        reject(pencil.capture, source)
        source.layer_groups.remove(empty)
    else:
        source.layer_groups.move_bottom(empty)
    if bpy.app.version >= (5, 2, 0):
        stroke.mask_layers.add(bottom).invert = True
        stroke.mask_layers.add(source.layers["Guide"]).hide = True
        stroke.use_masks = True
    before = copy(source, target)
    assert target.layers["Ink"].parent_group.parent_group.name == "Lines/Art"
    assert target.layer_groups["Lines/Art"].hide and target.layer_groups["Clean"].lock
    if "masks" in before:
        assert target.layers["Ink"].use_masks
        assert target.layers["Ink"].mask_layers[0].invert
        assert target.layers["Ink"].mask_layers[1].hide
    # Invalid trees, settings or masks must not change any drawings.
    for field in ("duplicate", "parent", "flag", "unknown", "mask cycle", "mask reference"):
        bad = deepcopy(before)
        bad["l:0"]["opacity"] = 0.125
        if field == "duplicate":
            bad["tree"][1][0] = bad["tree"][0][0]
        if field == "parent":
            bad["tree"][0][1] = "Clean"
        if field == "flag":
            bad["g:0"]["hide"] = 1
        if field == "unknown":
            bad["g:0"]["select"] = True
        if field == "mask cycle":
            bad["masks"] = {"Base": [True, [["Ink", False, False]]],
                            "Ink": [True, [["Base", False, False]]]}
        if field == "mask reference":
            bad["masks"] = {"Ink": [True, [["Missing", False, False]]]}
        reject(pencil.apply, target, bad)
        assert before == state(target)
    target.layer_groups.active = target.layer_groups["Clean"]
    target.layers["Ink"].frames[0].select = True
    if "masks" in before:
        target.layers["Ink"].mask_layers.active_mask_index = 1
    # Only the group hierarchy changes, not the flattened layer list.
    source.layer_groups.move_to_layer_group(clean, None)
    source.layer_groups.move_bottom(clean)
    regrouped = copy(source, target, before)
    assert regrouped["layout"] == before["layout"] and regrouped["tree"] != before["tree"]
    # Invert the group hierarchy and move a layer across a group boundary.
    source.layer_groups.move_to_layer_group(lines, clean)
    source.layers.move_to_layer_group(bottom, lines)
    source.layers.move_bottom(bottom)
    source.layer_groups.move_bottom(clean)
    source.layer_groups["Lines/Art"].hide = False
    if "masks" in before:
        source.layers["Ink"].mask_layers[0].hide = True
    after = copy(source, target, regrouped)
    assert target.layer_groups.active.name == "Clean"
    assert target.layers["Ink"].frames[0].select
    if "masks" in before:
        assert target.layers["Ink"].mask_layers.active_mask_index == 1
    with TemporaryDirectory() as work:
        path = str(Path(work) / "drawing.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        target = bpy.data.objects["Grouped pencil"].data
        assert state(target) == after
    # Removing groups must preserve retained drawings and local frame selection.
    target.layers.active = target.layers["Ink"]
    flat = pencil.blocks().new("Flat")
    for name in target.layers.keys():
        layer = flat.layers.new(name)
        if name == "Ink":
            line(layer.frames.new(1).drawing, 3, 10)
        if name == "Base":
            line(layer.frames.new(4).drawing, 5, 5)
    copy(flat, target, after)
    assert not target.layer_groups and target.layers.active.name == "Ink"
    assert target.layers["Ink"].frames[0].select and not target.layers["Ink"].mask_layers
    print("Grease Pencil hierarchy, masks, persistence and selection passed")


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
    test_hierarchy()
    test_tree_limits()
    test_erasure_merge()
    test_wire_replication()
    test_selection_and_cache()
    test_cached_capture()
    test_cached_replay()
    run()
    if bpy.app.version >= (5, 3, 0):
        native_brush()
else:
    print("Use the legacy Grease Pencil test on Blender 4.2")
