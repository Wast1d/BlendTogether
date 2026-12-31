# SPDX-License-Identifier: GPL-3.0-or-later
"""Simultaneous native topology operations on a single sculpted, keyed, weighted mesh."""
from pathlib import Path
import sys
import time

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from peer_race import p, barrier, start, race
from blend_together import editmesh, editweights, mesh, rig, sculpt, register, unregister


def run():
    model = bpy.context.object
    data = model.data
    mod = model.modifiers.new("Surface", "MULTIRES")
    for _ in range(2):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    coords = sculpt._coords(model)
    coords[11, 2] += 0.125
    coords[35, 0] += 0.25
    sculpt.reshape(model, mod, coords)
    mod.levels = mod.render_levels = mod.sculpt_levels = 2
    model.shape_key_add(name="Basis")
    smile = model.shape_key_add(name="Smile", from_mix=False)
    smile.data[1].co.x += 0.25
    model.vertex_groups.new(name="Skin").add(list(range(8)), 0.25, "REPLACE")
    room = start()
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.context.view_layer.update()
    room.process([], time.monotonic())
    assert not room.replica.waiting, room.replica.submitted
    sign = 1 if p.host else -1

    def select_end():
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(data)
        face = max(bm.faces, key=lambda f: sign * f.calc_center_median().z)
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(data)

    def extrude():
        if p.host:
            mod.levels = 0
        else:
            mod.render_levels = 1
        select_end()
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
        bm = bmesh.from_edit_mesh(data)
        for vertex in bm.verts:
            if vertex.co.z == 2 * sign:
                vertex[bm.verts.layers.deform.active][0] = 0.75 if p.host else 0.5
        if p.host:
            mask = bm.verts.layers.float.new(".sculpt_mask")
            for v in bm.verts:
                if v.co.z == 2:
                    v[mask] = 0.75
        else:
            for e in bm.edges:
                if all(v.co.z == -2 for v in e.verts):
                    e.seam = True
        bmesh.update_edit_mesh(data, destructive=True)

    def remove():
        if p.host:
            mod.sculpt_levels = 1
        else:
            mod.levels = 2
        select_end()
        assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}

    def check(faces):
        assert model.mode == "EDIT" and model.active_shape_key_index == 0
        bm = bmesh.from_edit_mesh(data)
        assert len(bm.faces) == faces and len(bm.verts) == 16
        for direction in (-1, 1):
            end = [v for v in bm.verts if v.co.z == 2 * direction]
            assert len(end) == 4
            weight = 0.75 if direction > 0 else 0.5
            assert all(v[bm.verts.layers.deform.active][0] == weight for v in end)
        state = room.replica.server
        assert editmesh.capture(data) == state["mesh/" + data.name]
        assert editweights.capture(model) == state["skin/" + model.name]
        detail = state["multires/" + model.name]
        assert sculpt.capture(model, detail) == detail

    def add_layer():
        bm = bmesh.from_edit_mesh(data)
        if p.host:
            uv = bm.loops.layers.uv.new("Detail UV")
            for face in bm.faces:
                for loop in face.loops:
                    loop[uv].uv = (0.25, 0.75)
        else:
            paint = bm.verts.layers.float_color.new("Paint")
            for vertex in bm.verts:
                vertex[paint] = (0.125, 0.5, 0.75, 1)
        bmesh.update_edit_mesh(data, destructive=True)

    def verify_layers():
        check(14)
        bm = bmesh.from_edit_mesh(data)
        uv = bm.loops.layers.uv["Detail UV"]
        paint = bm.verts.layers.float_color["Paint"]
        assert all(tuple(loop[uv].uv) == (0.25, 0.75) for f in bm.faces for loop in f.loops)
        assert all(tuple(v[paint]) == (0.125, 0.5, 0.75, 1) for v in bm.verts)
        assert sum(v[bm.verts.layers.float[".sculpt_mask"]] for v in bm.verts) == 3.0
        assert sum(e.seam for e in bm.edges) == 4

    race("extrude", extrude)
    check(14)
    assert (mod.levels, mod.render_levels, mod.sculpt_levels) == (0, 1, 2)
    race("protected-layers", add_layer)
    verify_layers()
    print(p.role, "Protected UV, colors, seams and sculpt masks passed", flush=True)
    race("delete", remove)
    check(12)
    assert (mod.levels, mod.render_levels, mod.sculpt_levels) == (2, 1, 1)
    print(p.role, "Independent Multires display levels survived both topology races", flush=True)
    barrier("live")
    bpy.ops.object.mode_set(mode="OBJECT")
    state = room.replica.server
    assert mesh.capture(data) == state["mesh/" + data.name]
    assert rig.capture_skin(model) == state["skin/" + model.name]
    detail = state["multires/" + model.name]
    assert sculpt.capture(model, detail) == detail
    assert len(data.shape_keys.key_blocks["Smile"].data) == 16
    surface = sculpt._coords(model)
    np.save(p.folder / (p.role + ".npy"), surface)
    barrier("surface")
    assert np.allclose(surface, np.load(p.folder / (p.other + ".npy")), atol=2e-6)
    # Only the editing artist re-enters Edit Mode. The Object Mode peer
    # already owns displacement grids, so a plain topology rebuild is unsafe.
    start_rev = room.replica.revision
    if p.host:
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(data)
        face = min(bm.faces, key=lambda f: (f.calc_center_median().x, abs(f.calc_center_median().z)))
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(data)
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (-1, 0, 0)}) == {"FINISHED"}
        bpy.context.view_layer.update()
        room.process([], time.monotonic())
    p.until("mixed modes", lambda: room.replica.revision >= start_rev + 1 and not room.replica.waiting)
    assert model.mode == ("EDIT" if p.host else "OBJECT")
    barrier("mixed")
    if p.host:
        bpy.ops.object.mode_set(mode="OBJECT")
    state = room.replica.server
    assert len(data.vertices) == 20
    assert mesh.capture(data) == state["mesh/" + data.name]
    assert rig.capture_skin(model) == state["skin/" + model.name]
    detail = state["multires/" + model.name]
    assert sculpt.capture(model, detail) == detail
    barrier("ok")
    print(p.role, "live concurrent extrusion and deletion with keys, weights and Multires passed")


register()
try:
    run()
finally:
    unregister()
