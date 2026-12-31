# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Edit Mode users can receive sculpted detail despite moving cage points."""

from pathlib import Path
import sys
import tempfile

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmultires, mesh, sculpt, sync


def unchanged(a, b):
    assert a == b, [k for k in a.keys() | b.keys() if a.get(k) != b.get(k)]


def check_level_conflicts(base):
    topic = "multires/Cube"
    settings = base["settings"].copy()
    local = base | {"settings": settings | {"levels": 2, "render_levels": 0}}
    remote = base | {"settings": settings | {"levels": 3, "sculpt_levels": 1}}
    for left, right, accepted in ((local, remote, 3), (remote, local, 2)):
        conflicts = set()
        result = sync.merge(topic, base, left, right, conflicts, mesh)
        assert conflicts == {topic}
        expected = settings | {"levels": accepted, "render_levels": 0, "sculpt_levels": 1}
        assert result == base | {"settings": expected}
    assert local["settings"]["sculpt_levels"] == settings["sculpt_levels"]
    assert remote["settings"]["render_levels"] == settings["render_levels"]
    # Never carry malformed levels or a change to the evaluation rules
    # into the other user's settings.
    for patch in ({"levels": -1}, {"levels": 4}, {"levels": True},
                  {"quality": settings["quality"] % 10 + 1}):
        bad = local | {"settings": local["settings"] | patch}
        conflicts = set()
        assert sync.merge(topic, base, bad, remote, conflicts, mesh) == remote
        assert conflicts == {topic}
    assert settings == base["settings"] and settings["levels"] == 1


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
    check_level_conflicts(base)
    from unittest.mock import patch
    with patch.object(sculpt, "_coords", wraps=sculpt._coords) as read_surface:
        assert sculpt._apply(target, base, verify=True)
        assert read_surface.call_count == 2  # once before reshape, once to verify.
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


def combined():
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    target = bpy.data.objects.new("Detail target keyed", obj.data.copy())
    bpy.context.scene.collection.objects.link(target)
    mod = target.modifiers.new("Detail", "MULTIRES")
    with bpy.context.temp_override(active_object=target, object=target, selected_objects=[target],
                                   selected_editable_objects=[target]):
        for _ in range(3):
            assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    surface = sculpt._coords(target)
    surface[0, 0] += 0.125
    surface[290, 2] += 0.25
    sculpt.reshape(target, mod, surface)
    base = sculpt.capture(target)

    obj.vertex_groups.new(name="Weights").add([1], 0.5, "REPLACE")
    obj.shape_key_add(name="Basis")
    smile = obj.shape_key_add(name="Smile")
    smile.data[1].co.x += 0.25
    smile.value = 0.375
    child = obj.shape_key_add(name="Child", from_mix=False)
    child.relative_key = smile
    child.data[2].co.z -= 0.125
    obj.active_shape_key_index = 1
    initial = mesh.capture(obj.data)
    sculpt.apply(obj, base)
    unchanged(mesh.capture(obj.data), initial)
    unchanged(sculpt.capture(obj, base), base)
    assert obj.active_shape_key_index == 1 and not obj.show_only_shape_key

    surface[10, 0] += 0.25
    sculpt.reshape(target, mod, surface)
    update = sculpt.capture(target, base)
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.verts[1].co.x += 0.25
    bmesh.update_edit_mesh(obj.data, destructive=False)
    local_pos = tuple(bm.verts[1].co)
    unchanged(sculpt.capture(obj, base), base)
    with editmultires._snapshot(obj, bm) as copy:
        local = mesh.capture(copy)
    assert editmultires.can_apply(obj, update)
    sculpt.apply(obj, update)
    assert bpy.context.mode == "EDIT_MESH" and obj.active_shape_key_index == 1
    assert tuple(bm.verts[1].co) == local_pos
    assert bm.verts[1][bm.verts.layers.deform.active][0] == 0.5
    with editmultires._snapshot(obj, bm) as copy:
        unchanged(mesh.capture(copy), local)
    unchanged(sculpt.capture(obj, update), update)
    bpy.ops.object.mode_set(mode="OBJECT")
    unchanged(mesh.capture(obj.data), local)
    unchanged(sculpt.capture(obj, update), update)
    assert smile.value == 0.375 and child.relative_key == smile

    # Change Basis too so sculpted detail is received in a different frame.
    obj.active_shape_key_index = 0
    bpy.ops.object.mode_set(mode="EDIT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    bm.verts[2].co.x += 0.5
    bmesh.update_edit_mesh(obj.data, destructive=False)
    unchanged(sculpt.capture(obj, update), update)
    with editmultires._snapshot(obj, bm) as copy:
        local = mesh.capture(copy)
    sculpt.apply(obj, base)
    assert bpy.context.mode == "EDIT_MESH" and obj.active_shape_key_index == 0
    bpy.ops.object.mode_set(mode="OBJECT")
    unchanged(mesh.capture(obj.data), local)
    unchanged(sculpt.capture(obj, base), base)
    obj.active_shape_key_index = 1
    obj.show_only_shape_key = True
    sculpt.apply(obj, update)
    unchanged(mesh.capture(obj.data), local)
    unchanged(sculpt.capture(obj, update), update)
    assert obj.active_shape_key_index == 1 and obj.show_only_shape_key
    print("Combined Multires, shape keys and vertex weights passed")


def structural_capture(keyed):
    """An extrusion must never travel with the previous displacement layout."""
    from unittest.mock import patch
    from blend_together import scene, editmesh, editweights

    bpy.ops.wm.read_factory_settings(use_empty=False)
    obj = bpy.context.object
    mod = obj.modifiers.new("Detail", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    surface = sculpt._coords(obj)
    surface[0, 0] += 0.125
    sculpt.reshape(obj, mod, surface)
    if keyed:
        obj.shape_key_add(name="Basis")
        smile = obj.shape_key_add(name="Smile")
        smile.data[1].co.x += 0.25
    obj.vertex_groups.new(name="Skin").add(list(range(8)), 0.5, "REPLACE")
    bpy.ops.object.mode_set(mode="EDIT")
    adapter = scene.Scene(bpy.context.scene)
    base = adapter.capture({}, full=True)
    geometry, detail, skin = "mesh/Cube", "multires/Cube", "skin/Cube"
    assert not adapter.warnings, adapter.warnings
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    face = bm.faces[0]
    face.select_set(True)
    bm.faces.active = face
    bmesh.update_edit_mesh(obj.data)
    assert bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, 1)}) == {"FINISHED"}
    bpy.context.view_layer.update()
    assert len(bm.verts) == 12
    expected = adapter.capture(base, full=True)
    assert expected[detail]["topology"][0] == expected[skin]["layout"]
    for dirty in (False, True):
        # Both a targeted sample before a notification and a dirty event
        # can arrive between rolling audits.
        adapter.next_audit = float("inf")
        if dirty:
            adapter.dirty.add(obj.data.name)
        with (patch.object(editmesh, "capture", wraps=editmesh.capture) as read_geometry,
              patch.object(editweights, "capture", wraps=editweights.capture) as read_weights,
              patch.object(editmultires, "_snapshot", wraps=editmultires._snapshot) as snapshot):
            state = adapter.capture(base, topics={geometry})
        assert state[geometry] == expected[geometry] and state[skin] == expected[skin]
        print("Edit cage", dirty, "reads", read_geometry.call_count,
              read_weights.call_count, snapshot.call_count, "coherent",
              state[detail]["topology"][0] == state[skin]["layout"], flush=True)
        assert state[detail] == expected[detail]
        assert read_geometry.call_count == read_weights.call_count == 1
        assert snapshot.call_count == int(keyed)  # plain cages reuse the session buffer
        assert obj.mode == "EDIT" and not adapter.warnings
    # A failed grid export must hold back the entire structural change.
    with patch.object(editmultires, "capture_snapshot", side_effect=ValueError("test grid failure")):
        adapter.dirty.add(obj.data.name)
        held = adapter.capture(base)
        assert all(held[key] == base[key] for key in (geometry, skin, detail))
        assert geometry in adapter.warnings
    adapter.dirty.add(obj.data.name)
    retry = adapter.capture(base)
    assert all(retry[key] == expected[key] for key in (geometry, skin, detail))
    assert not adapter.warnings
    bpy.ops.object.mode_set(mode="OBJECT")
    adapter.edit_buffer.clear()
    print("Atomic Multires topology sampling passed")


run()
combined()
structural_capture(False)
structural_capture(True)
