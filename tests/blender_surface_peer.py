# SPDX-License-Identifier: GPL-3.0-or-later
"""Two Blender instances exchange a native flood fill and Multires displacements."""

import sys
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blender_sculpt import flood, refine
from peer_race import race
from blend_together import mesh, rig, sculpt, register, unregister, ui


def mask_race(session, sphere):
    bpy.ops.ed.undo_push(message="First sculpt layer")
    bpy.ops.object.mode_set(mode="SCULPT")
    data = sphere.data
    topic = "mesh/" + data.name
    assert ".sculpt_mask" not in data.attributes and ".sculpt_face_set" not in data.attributes
    index = min if peer.host else max
    corner = index(range(len(data.vertices)), key=lambda i: sum(data.vertices[i].co))
    area = next(a for a in bpy.context.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")

    def paint():
        data.vertex_paint_mask_ensure()
        data.attributes[".sculpt_mask"].data[corner].value = 1.0
        data.update()
        with bpy.context.temp_override(area=area, region=region):
            assert bpy.ops.sculpt.face_sets_create(mode="MASKED") == {"FINISHED"}

    race("first-mask", paint)
    assert sphere.mode == "SCULPT" and mesh.capture(data) == session.replica.server[topic]
    assert sum(v.value for v in data.attributes[".sculpt_mask"].data) == 2.0
    values = [f.value for f in data.attributes[".sculpt_face_set"].data]
    assert set(values) == {1, 2, 3}, values

    def clear_or_paint():
        if peer.host:
            with bpy.context.temp_override(area=area, region=region):
                assert bpy.ops.paint.mask_flood_fill(mode="VALUE", value=0.0) == {"FINISHED"}
            assert ".sculpt_mask" not in data.attributes
        else:
            layer = data.attributes[".sculpt_mask"]
            next(v for v in layer.data if v.value == 0.0).value = 0.375
            data.update()

    race("clear-mask", clear_or_paint)
    assert sphere.mode == "SCULPT" and mesh.capture(data) == session.replica.server[topic]
    assert sum(v.value for v in data.attributes[".sculpt_mask"].data) == 0.375
    assert [f.value for f in data.attributes[".sculpt_face_set"].data] == values
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(data) == session.replica.server[topic]
    print(peer.role, "Concurrent first sculpt masks and distinct face sets passed", flush=True)


def run():
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2)
    sphere = bpy.context.object
    cube = bpy.data.objects["Cube"]
    sphere.vertex_groups.new(name="Solid").add(list(range(42)), 0.375, "REPLACE")
    sphere.vertex_groups["Solid"].lock_weight = True
    sphere.vertex_groups.new(name="Side").add([v.index for v in sphere.data.vertices if v.co.x > 0],
                                              0.5, "REPLACE")
    if not peer.host:
        peer.wait("ready", False)
    session = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host, 0.09)
    peer.session = ui.active = session
    peer.until("initial state", lambda: session.replica and session.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
    peer.until("other artist", lambda: len(session.peers) == 2)
    mask_race(session, sphere)
    def check_weights():
        skin = session.replica.server["skin/" + sphere.name]
        assert skin == rig.capture_skin(sphere)
        count = len(sphere.data.vertices)
        assert skin["group/Solid"][:2] == [True, count]
        assert 0 < skin["group/Side"][1] < count
        index = sphere.vertex_groups["Solid"].index
        assert all(any(g.group == index and g.weight == 0.375 for g in v.groups)
                   for v in sphere.data.vertices)

    if peer.host:
        flood(sphere)
        peer.wait("received")
        assert sphere.mode == "SCULPT" and sphere.use_dynamic_topology_sculpting
        assert session.adapter.pending_sculpts
        first = len(sphere.data.vertices)
        refine(11)
        peer.wait("refined")
        assert len(sphere.data.vertices) > first
        assert sphere.mode == "SCULPT" and sphere.use_dynamic_topology_sculpting
        print("Two live Dyntopo refinements without leaving Sculpt Mode passed", flush=True)
        assert bpy.ops.blend_together.publish_sculpt() == {"FINISHED"}
        bpy.ops.object.mode_set(mode="OBJECT")
        assert len(sphere.data.vertices) > 42
        bpy.context.view_layer.objects.active = cube
        mod = cube.modifiers.new("Detail", "MULTIRES")
        for _ in range(2):
            assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
        coords = sculpt._coords(cube)
        coords[0, 0] += 0.125
        sculpt.reshape(cube, mod, coords)
        peer.wait("surface")
        peer.until("returned surface", lambda: sculpt._coords(cube)[2, 1] > 0.69)
        assert np.isclose(sculpt._coords(cube)[0, 0], 0.625, atol=1e-5)
    else:
        peer.until("Dyntopo", lambda: len(sphere.data.vertices) > 42)
        assert len(sphere.data.polygons) > 80
        assert mesh.capture(sphere.data) == session.replica.server["mesh/" + sphere.data.name]
        assert any(v.value > 0.0 for v in sphere.data.attributes[".sculpt_mask"].data)
        assert {f.value for f in sphere.data.attributes[".sculpt_face_set"].data} == {1, 2, 3}
        check_weights()
        first = len(sphere.data.vertices)
        peer.signal("received")
        peer.until("Dyntopo again", lambda: len(sphere.data.vertices) > first)
        assert mesh.capture(sphere.data) == session.replica.server["mesh/" + sphere.data.name]
        assert any(v.value > 0.0 for v in sphere.data.attributes[".sculpt_mask"].data)
        assert {f.value for f in sphere.data.attributes[".sculpt_face_set"].data} == {1, 2, 3}
        check_weights()
        peer.signal("refined")
        peer.until("Multires", lambda: sculpt.modifier(cube) and sculpt.modifier(cube).total_levels == 2)
        coords = sculpt._coords(cube)
        assert len(coords) == 98 and np.isclose(coords[0, 0], 0.625, atol=1e-5)
        coords[2, 1] = 0.75
        sculpt.reshape(cube, sculpt.modifier(cube), coords)
        session.adapter.refresh.add("multires/Cube")
        peer.signal("surface")
        peer.wait("ok")
    check_weights()
    print(peer.role, "Live Dyntopo weights, locking and final native ordering passed", flush=True)
    assert not session.adapter.failures
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "Dyntopo and Multires collaboration passed", flush=True)


register()
try:
    run()
finally:
    unregister()
