# SPDX-License-Identifier: GPL-3.0-or-later
"""Race edits to different shape layers, weights and Multires detail over TCP."""
from pathlib import Path
import sys
import time

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as p
from blend_together import editmesh, editweights, mesh, rig, sculpt, register, ui, unregister


def run():
    assert bpy.app.background and not bpy.data.filepath
    model = bpy.context.object
    combined = model.modifiers.new("Combined", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=combined.name) == {"FINISHED"}
    points = sculpt._coords(model)
    points[11, 2] += 0.125
    sculpt.reshape(model, combined, points)
    for name in ("Basis", "Smile", "Blink"):
        model.shape_key_add(name=name, from_mix=False)
    model.vertex_groups.new(name="Skin").add([0, 1, 2], 0.125, "REPLACE")
    bpy.ops.mesh.primitive_cube_add(location=(4, 0, 0))
    detail = bpy.context.object
    mod = detail.modifiers.new("Detail", "MULTIRES")
    for _ in range(2):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    detail.vertex_groups.new(name="Cage").add([1], 0.25, "REPLACE")
    bpy.context.view_layer.update()
    if not p.host:
        p.wait("ready", False)
    room = ui.active = p.session = p.Session("127.0.0.1", int(p.port), p.role, p.token, p.host)
    p.until("initial state", lambda: room.replica and room.replica.revision == 1)
    if p.host:
        p.signal("ready")
    p.until("peers", lambda: len(room.peers) == 2)

    def barrier(name):
        p.signal(name)
        p.wait(name, False)

    def edit(obj):
        bpy.ops.object.select_all(action="DESELECT")
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bm = bmesh.from_edit_mesh(obj.data)
        bm.verts.ensure_lookup_table()
        bpy.context.view_layer.update()
        room.process([], time.monotonic())
        assert not room.replica.waiting, room.replica.submitted
        assert not room.adapter.warnings, room.adapter.warnings
        return bm

    def race(tag, fn):
        barrier(tag + "-start")
        n = room.replica.revision
        fn()
        bpy.context.view_layer.update()
        room.process([], time.monotonic())
        assert room.replica.waiting, (p.role, tag, room.adapter.warnings)
        barrier(tag + "-sent")
        p.until(tag, lambda: room.replica.revision >= n + 2 and
                not room.replica.waiting and not room.replica.pending)
        assert not room.deferred and not room.replica.conflicts, (tag, room.deferred.keys(),
                                                                  room.replica.conflicts)
        assert not room.adapter.failures, room.adapter.failures
        assert room.replica.revision == n + 2, (tag, room.replica.revision, n)
        barrier(tag + "-end")

    active_key = 1 if p.host else 2
    model.active_shape_key_index = active_key
    model.show_only_shape_key = True
    keyed = edit(model)

    def keys_and_weights():
        keyed.verts[0].co[active_key] = 4 + active_key
        layer = keyed.verts.layers.deform.active
        keyed.verts[active_key][layer][0] = active_key / 4
        bmesh.update_edit_mesh(model.data, destructive=False)

    race("keys", keys_and_weights)
    assert model.mode == "EDIT" and model.active_shape_key_index == active_key
    data = model.data
    shapes = keyed.verts.layers.shape
    for i, name in enumerate(("Smile", "Blink"), 1):
        vert = keyed.verts[0]
        assert (vert.co if i == active_key else vert[shapes[name]])[i] == 4 + i
        assert keyed.verts[i][keyed.verts.layers.deform.active][0] == i / 4
    assert editmesh.capture(data) == room.replica.server["mesh/" + data.name]
    assert editweights.capture(model) == room.replica.server["skin/" + model.name]
    combined_state = room.replica.server["multires/" + model.name]
    assert sculpt.capture(model, combined_state) == combined_state
    barrier("keys-live")
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == room.replica.server["mesh/" + data.name]
    assert rig.capture_skin(model) == room.replica.server["skin/" + model.name]
    assert sculpt.capture(model, combined_state) == combined_state
    bpy.context.view_layer.objects.active = detail
    bpy.ops.object.select_all(action="DESELECT")
    detail.select_set(True)
    topic = "multires/" + detail.name
    initial_x = detail.data.vertices[1].co.x
    if not p.host:
        cage = edit(detail)
    else:
        room.process([], time.monotonic())

    original = room.replica.server[topic]

    def sculpt_and_move():
        if p.host:
            coords = sculpt._coords(detail)
            coords[35, 0] += 0.25
            sculpt.reshape(detail, mod, coords)
            mod.render_levels = 1
        else:
            cage.verts[1].co.x += 0.125
            bmesh.update_edit_mesh(detail.data, destructive=False)
            mod.levels = 0

    race("grids", sculpt_and_move)
    if not p.host:
        assert detail.mode == "EDIT"
    state = room.replica.server[topic]
    assert mod.levels == 0 and mod.render_levels == 1
    assert state["p:0"] != original["p:0"] and state["cage"] == original["cage"]
    assert sculpt.capture(detail, state) == state
    if p.host:
        cage = edit(detail)
    else:
        cage = bmesh.from_edit_mesh(detail.data)
        cage.verts.ensure_lookup_table()

    def move_both():
        cage.verts[2 if p.host else 3].co.y = 1.25 if p.host else 1.5
        bmesh.update_edit_mesh(detail.data, destructive=False)
        if p.host:
            mod.levels = 2
        else:
            mod.sculpt_levels = 1

    race("cage", move_both)
    assert (mod.levels, mod.render_levels, mod.sculpt_levels) == (2, 1, 1)
    final = room.replica.server[topic]
    assert final == state | {"settings": final["settings"]}
    state = final
    assert detail.mode == "EDIT" and cage.verts[2].co.y == 1.25 and cage.verts[3].co.y == 1.5
    assert cage.verts[1].co.x == initial_x + 0.125
    assert cage.verts[1][cage.verts.layers.deform.active][0] == 0.25
    assert editmesh.capture(detail.data) == room.replica.server["mesh/" + detail.data.name]
    assert sculpt.capture(detail, state) == state
    barrier("grids-live")
    bpy.ops.object.mode_set(mode="OBJECT")
    assert sculpt.capture(detail, state) == state
    evaluated = sculpt._coords(detail)
    np.save(p.folder / (p.role + ".npy"), evaluated)
    barrier("surface")
    assert np.allclose(evaluated, np.load(p.folder / (p.other + ".npy")), atol=2e-6)
    barrier("ok")
    print(p.role, "Concurrent Multires viewport, sculpt and render levels passed", flush=True)
    print(p.role, "live keys, weights, Multires sculpt and concurrent cage changes passed", flush=True)


register()
try:
    run()
finally:
    unregister()
