# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise real dependency notifications and guard against costly rescans."""

from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import scene, ui


def run():
    assert bpy.app.background
    cube = bpy.data.objects["Cube"]
    light = bpy.data.objects["Light"]
    camera = bpy.data.objects["Camera"]
    adapter = scene.Scene(bpy.context.scene)
    bpy.context.view_layer.update()
    baseline = adapter.capture({}, full=True)
    ui.active = SimpleNamespace(adapter=adapter)
    bpy.app.handlers.depsgraph_update_post.append(ui.mark_changes)
    try:
        # Even an unselected light must have a matching editable session UID.
        light.location.x = 11
        cube.rotation_euler.z = 0.75
        bpy.context.view_layer.update()
        assert {"object/Light", "object/Cube"} <= adapter.moved, adapter.moved
        adapter.next_audit = time.monotonic() + 10
        with patch.object(scene.shaders, "capture", side_effect=AssertionError("shader rescan")), \
                patch.object(scene.mesh, "capture", side_effect=AssertionError("mesh rescan")):
            moved = adapter.capture(baseline)
            assert moved["object/Light"]["location"][0] == 11
            assert moved["object/Cube"]["rotation_euler"][2] == 0.75
            assert baseline["object/Light"]["location"][0] != 11
            assert adapter.capture(moved) is moved
            key = "object/Camera"
            remote = {key: {**moved[key], "location": [1, 2, 3]}}
            assert adapter.apply_motion(remote, {key}, moved)
            current = adapter.motion(moved, (key,))
            assert current[key] == remote[key]
            assert tuple(camera.location) == (1, 2, 3)
            # Structural changes must take the regular, validated route.
            remote[key]["name"] = "Renamed"
            assert not adapter.apply_motion(remote, {key}, current)
            assert camera.name == "Camera"
        # Non-motion signals must still invalidate the cache.
        cube.active_material.node_tree.nodes.new("ShaderNodeMath")
        bpy.context.view_layer.update()
        updated = adapter.capture(current)
        assert updated["material/Material"] != current["material/Material"]
        # RNA writes without a dependency notification are picked up by audit.
        camera.data.lens = 95
        adapter.next_audit = 0
        assert adapter.capture(updated)["camera/Camera"]["lens"] == 95
        cube.data.vertices[0].co.x = 4
        cube.data.update()
        bpy.context.view_layer.update()
        assert adapter.capture(updated)["mesh/Cube"] != updated["mesh/Cube"]
    finally:
        bpy.app.handlers.depsgraph_update_post.remove(ui.mark_changes)
        ui.active = None
    print("Dependency notifications, motion cache, audit and invalidation passed")


run()
