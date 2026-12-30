# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Edit Mode users can receive sculpted detail despite moving cage points."""

from pathlib import Path
import sys
import tempfile

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmultires, mesh, sculpt


def unchanged(a, b):
    assert a == b, [k for k in a.keys() | b.keys() if a.get(k) != b.get(k)]


def run():
    assert bpy.app.background and not bpy.data.filepath
    obj = bpy.context.object
    target = bpy.data.objects.new("Detail target", obj.data.copy())
    bpy.context.scene.collection.objects.link(target)
    mod = obj.modifiers.new("Detail", "MULTIRES")
    for _ in range(3):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    surface = sculpt._coords(obj)
    surface[0, 0] += 0.125
    surface[290, 2] += 0.25
    sculpt.reshape(obj, mod, surface)
    mod.levels = 1
    base = sculpt.capture(obj)
    sculpt.apply(target, base)
    unchanged(sculpt.capture(target, base), base)
    # A remote sculptor changes two details while we change our base cage.
    other = sculpt.modifier(target)
    other.levels = other.total_levels
    high = sculpt._coords(target)
    high[38, 2] -= 0.125
    high[290, 2] += 0.25
    sculpt.reshape(target, other, high)
    other.levels = 2
    update = sculpt.capture(target, base)
    obj.vertex_groups.new(name="Weights").add([1], 0.5, "REPLACE")
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.verts[1].co.x += 0.25
    bm.verts[3].co.z -= 0.5
    bm.faces[0].loops[0][bm.loops.layers.uv.active].pin_uv = True
    bm.verts[1].hide_set(True)
    bm.verts[3].select_set(True)
    bm.select_history.add(bm.verts[3])
    bm.faces.active = bm.faces[2]
    bmesh.update_edit_mesh(obj.data, destructive=False)
    local = [tuple(v.co) for v in bm.verts]
    unchanged(sculpt.capture(obj, base), base)
    assert editmultires.can_apply(obj, update)
    # Corrupted detail must fail on the private proxy without damaging the editor.
    for bad in ({"p:0": "broken"}, {"cage": "invalid"}, {"topology": [base["topology"][0], 4, len(high)]}):
        try:
            sculpt.apply(obj, update | bad)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid Multires update was accepted")
        unchanged(sculpt.capture(obj, base), base)
    sculpt.apply(obj, update)
    assert bpy.context.mode == "EDIT_MESH" and bpy.context.edit_object == obj
    assert obj.data.is_editmode and mod.levels == 2 and mod.total_levels == 3
    assert local == [tuple(v.co) for v in bm.verts]
    assert bm.verts[1][bm.verts.layers.deform.active][0] == 0.5 and bm.verts[1].hide
    assert bm.faces[0].loops[0][bm.loops.layers.uv.active].pin_uv
    assert bm.select_history.active == bm.verts[3] and bm.faces.active == bm.faces[2]
    for _ in range(3):
        unchanged(sculpt.capture(obj, update), update)
        sculpt.apply(obj, update)
    # Exit only for the test. The artist must see the displaced surface
    # transformed by the latest cage, not the sender's previous positions.
    bpy.ops.object.mode_set(mode="OBJECT")
    unchanged(sculpt.capture(obj, update), update)
    target.data.vertices.foreach_set("co", np.asarray(local, dtype="<f4").ravel())
    target.data.update()
    expected = sculpt._surface(target, other)
    assert not np.allclose(expected, high)
    assert np.allclose(sculpt._surface(obj, mod), expected, atol=2e-6)
    unchanged(sculpt.capture(target, update), update)
    # Late join while already working with the moved cage.
    newcomer = bpy.data.objects.new("Newcomer", bpy.data.meshes.new("New cage"))
    bpy.context.scene.collection.objects.link(newcomer)
    mesh.apply(newcomer.data, mesh.capture(target.data))
    sculpt.apply(newcomer, update)
    assert np.allclose(sculpt._surface(newcomer, sculpt.modifier(newcomer)), expected, atol=2e-6)
    # Repeated re-evaluation at an extraordinary vertex must not accumulate
    # drift or re-publish floating point roundoff as new sculpt strokes.
    for _ in range(3):
        unchanged(sculpt.capture(newcomer, update), update)
        sculpt.apply(newcomer, update)
        assert [tuple(v.co) for v in newcomer.data.vertices] == local
    assert not any(o.name.startswith(".BlendTogether") for o in bpy.data.objects)
    assert not any(m.name.startswith(".BlendTogether") for m in bpy.data.meshes)
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "grids.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        restored = bpy.data.objects["Cube"]
        assert np.allclose(sculpt._surface(restored, sculpt.modifier(restored)), expected, atol=2e-6)
        assert restored.vertex_groups["Weights"].weight(1) == 0.5
    print("Edit Mode Multires, concurrent cage and sculpt, corrupt updates and persistence passed")


run()
