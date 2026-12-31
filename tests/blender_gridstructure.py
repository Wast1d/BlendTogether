# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Grids on merged Edit Mode cages must match sequential Blender edits."""

from pathlib import Path
import sys
import tempfile

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmultires, gridstructure, mesh, sculpt


def points(state):
    return mesh._read_positions(None, [state["topology"][2]], state, None).reshape(-1, 3)


def compare(actual, expected):
    assert actual["topology"] == expected["topology"]
    assert actual["settings"] == expected["settings"]
    np.testing.assert_allclose(points(actual), points(expected), rtol=2e-6, atol=1e-6)


def ring_map(data):
    return {tuple(tuple(data.vertices[i].co) for i in p.vertices): p.index for p in data.polygons}


def branch(original, previous, signs, delete):
    obj = original.copy()
    obj.data = original.data.copy()
    bpy.context.scene.collection.objects.link(obj)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    for sign in signs:
        bpy.ops.mesh.select_mode(type="FACE")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(obj.data)
        face = max(bm.faces, key=lambda f: sign * f.calc_center_median().z)
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(obj.data, destructive=False)
        if delete:
            assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}
        else:
            assert bpy.ops.mesh.extrude_region_move(
                TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
    with editmultires._snapshot(obj, bmesh.from_edit_mesh(obj.data)) as data:
        geometry = mesh.capture(data, owner_index={})
        rings = ring_map(data)
    detail = sculpt.capture(obj, previous)
    assert obj.mode == "EDIT"
    # Exit only to switch between independent local simulations.
    bpy.ops.object.mode_set(mode="OBJECT")
    compare(sculpt.capture(obj), detail)
    return obj, geometry, detail, rings


def exercise(original, delete, anchor):
    base = mesh.capture(original.data)
    initial = sculpt.capture(original, anchor)
    assert initial["cage"] == anchor["cage"] != base["p:0"]
    artist, left, local, a = branch(original, initial, (1,), delete)
    _, right, remote, b = branch(original, initial, (-1,), delete)
    _, final, reference, rings = branch(original, initial, (1, -1), delete)
    faces = [(0, a[f]) if f in a else (1, b[f]) for f in rings]
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = artist
    artist.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    editor = bmesh.from_edit_mesh(artist.data)
    before = [tuple(v.co) for v in editor.verts]

    # Replacing a retained or deleted region must never erase a sculpt.
    altered = local | {"p:0": mesh._pack(points(local) + np.float32(0.05))}
    for bad, order in ((altered, faces), (local, faces[::-1])):
        assert gridstructure.merge(final, left, right, bad, remote, order, base, initial) is None
    merged = gridstructure.merge(final, left, right, local, remote, faces, base, initial)
    compare(merged, reference)
    reverse = [(1 - side, i) for side, i in faces]
    compare(gridstructure.merge(final, right, left, remote, local, reverse, base, initial), merged)

    data = bpy.data.meshes.new("Staged mesh")
    target = bpy.data.objects.new("Staging", data)
    try:
        mesh.apply(data, final)
        target.vertex_groups.new(name="Weights").add([0], 0.375, "REPLACE")
        try:
            gridstructure.stage(target, initial)
        except ValueError:
            pass
        else:
            raise AssertionError("Mismatched Multires topology accepted")
        assert not target.users_collection and not target.modifiers
        assert gridstructure.stage(target, merged) == target
        assert not target.users_collection
        assert mesh.capture(data) == final
        assert before == [tuple(v.co) for v in editor.verts]
        assert bpy.context.edit_object == artist and bpy.context.mode == "EDIT_MESH"

        # Exercise the actual BMesh import with the old Multires still live.
        editor.clear()
        editor.from_mesh(data, use_shape_key=True, shape_key_index=0)
        editor.normal_update()
        bmesh.update_edit_mesh(artist.data, loop_triangles=True, destructive=True)
        compare(sculpt.capture(artist), reference)
        assert artist.mode == "EDIT" and artist.data.is_editmode
    finally:
        bpy.data.objects.remove(target, do_unlink=True)
        bpy.data.meshes.remove(data)

    bpy.ops.object.mode_set(mode="OBJECT")
    compare(sculpt.capture(artist), reference)
    assert artist.vertex_groups["Weights"].weight(0) == 0.375
    assert mesh.capture(artist.data) == final
    assert not any(o.name.startswith(".BlendTogether") for o in bpy.data.objects)
    assert not any(m.name.startswith(".BlendTogether") for m in bpy.data.meshes)
    return artist.name, reference


def run():
    assert bpy.app.background and not bpy.data.filepath
    original = bpy.context.object
    mod = original.modifiers.new("Detail", "MULTIRES")
    for _ in range(2):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    surface = sculpt._coords(original)
    # Include every rim and extraordinary vertex. Copying an entire face from
    # either artist would lose detail along the opposite extrusion's border.
    surface += np.random.default_rng(42).uniform(-0.2, 0.2, surface.shape).astype("<f4")
    sculpt.reshape(original, mod, surface)
    mod.levels = 1
    anchor = sculpt.capture(original)
    original.data.vertices[2].co.x += 0.125
    original.data.update()
    original.shape_key_add(name="Basis")
    smile = original.shape_key_add(name="Smile")
    smile.data[0].co.x += 0.25
    smile.value = 0.375
    original.active_shape_key_index = 0
    original.vertex_groups.new(name="Weights").add([0], 0.375, "REPLACE")
    results = [exercise(original, delete, anchor) for delete in (False, True)]
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "structure.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        for name, reference in results:
            artist = bpy.data.objects[name]
            compare(sculpt.capture(artist), reference)
            assert artist.vertex_groups["Weights"].weight(0) == 0.375
            assert artist.data.shape_keys.key_blocks["Smile"].value == 0.375
    print("Multires opposite extrusions, deletions, keys, weights, conflicts and persistence passed")


run()
