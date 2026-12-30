# SPDX-License-Identifier: GPL-3.0-or-later
"""Native headless draw strokes, including a real adaptive sculpt and displacement."""

from pathlib import Path
import sys

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import mesh, sculpt


def draw():
    context = bpy.context
    area = next(a for a in context.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")
    with context.temp_override(area=area, region=region):
        stroke = []
        for i in range(10):
            mouse = (region.width / 2 + i * 2, region.height / 2)
            step = dict(name="test", is_start=i == 0, location=(0.01 * i, 0, 1),
                        mouse=mouse, mouse_event=mouse, pressure=1.0, size=120.0,
                        x_tilt=0, y_tilt=0, time=0.1 * i)
            if "pen_flip" in bpy.types.OperatorStrokeElement.bl_rna.properties:
                step["pen_flip"] = False
            stroke.append(step)
        op = bpy.ops.sculpt.brush_stroke
        options = {"override_location": False} if "override_location" in op.get_rna_type().properties else {}
        assert op(stroke=stroke, **options) == {"FINISHED"}


def test_brush(dynamic):
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=5)
    obj = bpy.context.object
    replica = obj.data.copy()
    initial = mesh.capture(obj.data)
    bpy.ops.ed.undo_push(message="Prepare sculpt")
    bpy.ops.object.mode_set(mode="SCULPT")
    if dynamic:
        bpy.context.tool_settings.sculpt.detail_type_method = "CONSTANT"
        bpy.context.tool_settings.sculpt.constant_detail_resolution = 4
        assert bpy.ops.sculpt.dynamic_topology_toggle() == {"FINISHED"}
    draw()
    if dynamic:
        sculpt.finish_dyntopo(obj)
    state = mesh.capture(obj.data)
    assert state != initial
    assert (initial["topology"] != state["topology"]) == dynamic
    mesh.apply(replica, state, initial)
    assert mesh.capture(replica) == state
    bpy.ops.object.mode_set(mode="OBJECT")
    print("Native brush passed", "Dyntopo" if dynamic else "base", len(replica.vertices), flush=True)


def test_displacement():
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    other = bpy.data.objects.new("Receiver", obj.data.copy())
    bpy.context.scene.collection.objects.link(other)
    mod = obj.modifiers.new("Detail", "MULTIRES")
    for _ in range(5):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    before = sculpt._coords(obj)
    bpy.ops.ed.undo_push(message="Prepare detail")
    bpy.ops.object.mode_set(mode="SCULPT")
    draw()
    bpy.ops.object.mode_set(mode="OBJECT")
    after = sculpt._coords(obj)
    assert np.abs(after - before).max() > 0.0001
    sculpt.apply(other, sculpt.capture(obj))
    assert np.allclose(sculpt._coords(other), after, atol=2e-6)
    print("Native brush passed Multires", len(after), flush=True)


if "override_location" in bpy.ops.sculpt.brush_stroke.get_rna_type().properties:
    test_brush(False)
    test_brush(True)
    test_displacement()
else:
    # Older brush operators can dereference a missing graphics context in -b.
    print("Native stroke replay requires Blender 4.4+. Run blender_sculpt.py for these versions.")
