# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless classic curve and text geometry integration tests."""

import json
from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import curves, sync


def wire(data):
    return json.loads(json.dumps(curves.capture(data), allow_nan=False))


def new(kind="CURVE"):
    data = bpy.data.curves.new("Replica", kind)
    obj = bpy.data.objects.new("Replica", data)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def check_state(source, target):
    expected = wire(source)
    current = wire(target)
    differences = [(k, expected.get(k), current.get(k)) for k in expected.keys() | current.keys()
                   if expected.get(k) != current.get(k)]
    assert not differences, differences[:4]


def geometry(obj):
    bpy.context.view_layer.update()
    ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    evaluated = ev.to_mesh()
    try:
        coords = np.empty(3 * len(evaluated.vertices), dtype=np.float32)
        evaluated.vertices.foreach_get("co", coords)
        return coords
    finally:
        ev.to_mesh_clear()


def rejects(target, new_state):
    before = wire(target)
    try:
        curves.apply(target, new_state, before)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid data was accepted")
    assert before == wire(target)


def curve_test():
    bpy.ops.curve.primitive_bezier_curve_add()
    obj = bpy.context.object
    target = new()
    data = obj.data
    data.resolution_u = 10
    data.bevel_resolution = 2
    data.bevel_depth = 0.1
    data.use_fill_caps = True
    data.bevel_factor_start = 0.05
    data.use_path_follow = True
    bezier = data.splines[0]
    bezier.bezier_points.add(2)
    for i, point in enumerate(bezier.bezier_points):
        point.co = (i, i * i * 0.5, 0.125 * i)
        point.radius = 1 + i * 0.25
        point.tilt = i / 3
        point.handle_left_type = point.handle_right_type = ("VECTOR", "AUTO", "ALIGNED", "FREE")[i]
    point.handle_right = (4, 5, 0)
    point.handle_left = (2.5, 5, 0)
    for kind in ("POLY", "NURBS"):
        spline = data.splines.new(kind)
        spline.points.add(4)
        for i, p in enumerate(spline.points):
            p.co = (i, 1 + i / 2, i % 2, 1 + i * 0.125)
            p.radius = 1.5
        spline.use_cyclic_u = kind == "POLY"
        if kind == "NURBS":
            spline.order_u = 3
            spline.use_endpoint_u = True
            spline.resolution_u = 5
    initial = wire(data)
    curves.apply(target.data, initial)
    check_state(data, target.data)
    expected = geometry(obj)
    assert len(expected) > 0 and np.allclose(expected, geometry(target))
    pts = target.data.splines[1].points
    pts[0].select = True
    ptr = pts[0].as_pointer()
    data.splines[1].points[2].radius = 3.5
    left = wire(data)
    assert sync.difference({"curve/X": initial}, {"curve/X": left})["changes"] == {
        "curve/X": {"p/1/2": left["p/1/2"]}}
    pts[1].co.x += 1
    right = wire(target.data)
    conflicts = set()
    merged = sync.merge("curve/X", initial, left, right, conflicts, None)
    assert not conflicts
    curves.apply(target.data, merged, right)
    assert pts[0].select and pts[0].as_pointer() == ptr
    assert pts[1].co.x == 2 and pts[2].radius == 3.5
    curves.apply(data, merged, left)
    check_state(data, target.data)
    bpy.ops.curve.primitive_bezier_circle_add()
    bevel = bpy.context.object
    data.bevel_mode = "OBJECT"
    data.bevel_object = bevel
    data.taper_object = bevel
    curves.apply(target.data, wire(data))
    check_state(data, target.data)
    assert target.data.bevel_object == bevel and target.data.taper_object == bevel
    current = wire(target.data)
    for patch in ({"bevel_object": target.name}, {"taper_object": "Missing"},
                  {"layout": ["CURVE", [["BEZIER", -5]]]}, {"layout": ["CURVE", [["POLY", 500000]]]},
                  {"p/1/1": [0, 0, float("inf"), 1, 1, 1]}, {"fill": ["2D", "FULL"]},
                  {"bevel_mode": "PROFILE"}, {"p/0/1": [0] * 5 + [999] * 8}):
        rejects(target.data, current | patch)
    data.bevel_mode = "ROUND"
    data.bevel_object = None
    data.taper_object = None
    data.splines.clear()
    data.dimensions = "2D"
    data.fill_mode = "BOTH"
    curves.apply(target.data, wire(data))
    check_state(data, target.data)
    return bevel


def text_test(path):
    source, target = new("FONT"), new("FONT")
    data = source.data
    data.body = "Étoiles — 12\n你好 !"
    data.body_format[0].use_bold = True
    data.body_format[3].use_italic = True
    data.body_format[3].kerning = 0.25
    data.body_format[6].use_small_caps = True
    data.body_format[7].use_underline = True
    data.align_x = "CENTER"
    data.align_y = "BOTTOM"
    data.extrude = 0.125
    data.shear = 0.3
    data.text_boxes[0].width = 16
    data.text_boxes[0].x = 0.25
    curves.apply(target.data, wire(data))
    check_state(data, target.data)
    assert np.allclose(geometry(source), geometry(target))
    data.follow_curve = path
    curves.apply(target.data, wire(data))
    assert target.data.follow_curve == path
    check_state(data, target.data)
    current = wire(target.data)
    for patch in ({"font": "missing"}, {"content": ["123", []]}, {"content": ["x", [[1]]]},
                  {"box": {"width": -1}}, {"layout": ["CURVE", []]}):
        rejects(target.data, current | patch)
    data.body = ""
    curves.apply(target.data, wire(data))
    check_state(data, target.data)


def guards():
    bpy.ops.curve.primitive_bezier_curve_add()
    obj = bpy.context.object
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        curves.capture(obj.data)
    except ValueError:
        pass
    else:
        raise AssertionError("Edit Mode must be deferred")
    bpy.ops.object.mode_set(mode="OBJECT")
    obj.shape_key_add(name="Basis")
    try:
        curves.capture(obj.data)
    except ValueError:
        pass
    else:
        raise AssertionError("Shape key geometry must remain local")


if __name__ == "__main__":
    text_test(curve_test())
    guards()
    print("Classic Bezier, NURBS, poly, bevel, taper and formatted text passed")
