# SPDX-License-Identifier: GPL-3.0-or-later
"""Extrude both ends of a dense keyed and weighted surface over loopback."""
import os
from pathlib import Path
import sys
import time

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from peer_race import p, barrier, start, race
from blend_together import editmesh, editweights, mesh, register, rig, sculpt, unregister


def run():
    # Keep eight free vertex slots for the two native face extrusions.
    cuts = 498 if os.getenv("BT_DENSE_MAX") == "1" else 317
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=cuts, y_subdivisions=cuts, size=6)
    obj = bpy.context.object
    data = obj.data
    topic, skin, detail = "mesh/" + data.name, "skin/" + obj.name, "multires/" + obj.name
    n = len(data.vertices)
    assert n > 100_000
    multires = os.getenv("BT_DENSE_GRIDS") == "1"
    if multires:
        mod = obj.modifiers.new("Relief", "MULTIRES")
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
        coords = sculpt._coords(obj)
        coords[len(coords) // 2, 2] += 0.05
        sculpt.reshape(obj, mod, coords)
    obj.shape_key_add(name="Basis")
    smile = obj.shape_key_add(name="Smile", from_mix=False)
    smile.data[n // 2].co.z = 0.125
    obj.vertex_groups.new(name="Skin").add(list(range(n)), 0.375, "REPLACE")
    room = start()
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bpy.context.view_layer.update()
    room.process([], time.monotonic())
    assert not room.replica.waiting
    sign = 1 if p.host else -1

    def extrude():
        key = data.shape_keys.key_blocks["Smile"]
        if p.host:
            key.slider_min = -0.5
            key.value = 0.25
            obj.vertex_groups["Skin"].lock_weight = True
        else:
            key.slider_max = 1.5
            key.vertex_group = "Skin"
        bm = bmesh.from_edit_mesh(data)
        bm.faces.ensure_lookup_table()
        face = bm.faces[-1 if p.host else 0]
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(data)
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
        # Each operation also creates a standard layer missing on its peer.
        bm = bmesh.from_edit_mesh(data)
        assert all(v.co.z == sign for v in bm.faces.active.verts)
        if p.host:
            layer = bm.verts.layers.float.new(".sculpt_mask")
            for v in bm.faces.active.verts:
                v[layer] = 0.75
        else:
            for edge in bm.faces.active.edges:
                edge.seam = True
        bmesh.update_edit_mesh(data, destructive=True)

    t = time.perf_counter()
    race("dense", extrude)
    print(p.role, n, "vertices, Multires", multires, "seconds", round(time.perf_counter() - t, 3), flush=True)
    state = room.replica.server
    assert obj.mode == "EDIT" and len(bmesh.from_edit_mesh(data).verts) == n + 8
    key = data.shape_keys.key_blocks["Smile"]
    assert key.slider_min == -0.5 and key.value == 0.25 and key.slider_max == 1.5
    assert key.vertex_group == "Skin" and obj.vertex_groups["Skin"].lock_weight
    print(p.role, "Dense control changes preserved", flush=True)
    assert editmesh.capture(data) == state[topic]
    assert editweights.capture(obj, state[topic]) == state[skin]
    if multires:
        assert sculpt.capture(obj, state[detail]) == state[detail]
    barrier("live")
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == state[topic]
    assert rig.capture_skin(obj) == state[skin]
    assert state[skin]["group/Skin"][1] == n + 8
    positions = np.empty((n + 8, 3), "<f4")
    data.vertices.foreach_get("co", positions.ravel())
    assert np.count_nonzero(positions[:, 2] == -1) == np.count_nonzero(positions[:, 2] == 1) == 4
    mask = np.empty(n + 8, "<f4")
    data.attributes[".sculpt_mask"].data.foreach_get("value", mask)
    assert np.array_equal(mask, np.where(positions[:, 2] == 1, 0.75, 0.0))
    seams = [e for e in data.edges if e.use_seam]
    assert len(seams) == 4 and all(positions[v, 2] == -1 for e in seams for v in e.vertices)
    assert data.shape_keys.key_blocks[1].data[n // 2].co.z == 0.125
    if multires:
        assert sculpt.capture(obj, state[detail]) == state[detail]
        surface = sculpt._coords(obj)
        np.save(p.folder / (p.role + ".npy"), surface)
        barrier("grids")
        assert np.allclose(surface, np.load(p.folder / (p.other + ".npy")), rtol=2e-6, atol=1e-6)
    barrier("ok")
    print(p.role, n + 8, "dense topology vertices round-tripped", flush=True)


register()
try:
    run()
finally:
    unregister()
