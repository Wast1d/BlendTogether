# SPDX-License-Identifier: GPL-3.0-or-later
"""Two Blender instances exchange a native flood fill and Multires displacements."""

import sys
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blender_sculpt import flood
from blend_together import sculpt, register, unregister, ui


def run():
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2)
    sphere = bpy.context.object
    cube = bpy.data.objects["Cube"]
    if not peer.host:
        peer.wait("ready", False)
    session = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host, 0.09)
    peer.session = ui.active = session
    peer.until("initial state", lambda: session.replica and session.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
        peer.until("other artist", lambda: len(session.peers) == 2)
        flood(sphere)
        session.process([], 0)
        assert session.adapter.pending_sculpts and not session.replica.waiting
        assert bpy.ops.blend_together.publish_sculpt() == {"FINISHED"}
        bpy.ops.object.mode_set(mode="OBJECT")
        assert len(sphere.data.vertices) > 42
        peer.wait("received")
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
        peer.signal("received")
        peer.until("Multires", lambda: sculpt.modifier(cube) and sculpt.modifier(cube).total_levels == 2)
        coords = sculpt._coords(cube)
        assert len(coords) == 98 and np.isclose(coords[0, 0], 0.625, atol=1e-5)
        coords[2, 1] = 0.75
        sculpt.reshape(cube, sculpt.modifier(cube), coords)
        session.adapter.refresh.add("multires/Cube")
        peer.signal("surface")
        peer.wait("ok")
    assert not session.adapter.failures
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "Dyntopo and Multires collaboration passed", flush=True)


register()
try:
    run()
finally:
    unregister()
