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

        import bmesh
        for _ in range(9):
            duplicate = cube.copy()
            duplicate.data = cube.data.copy()
            bpy.context.scene.collection.objects.link(duplicate)
        bpy.context.view_layer.update()
        state = adapter.capture({}, full=True)
        with patch.object(scene.mesh, "capture", wraps=scene.mesh.capture) as read:
            for i in range(5):
                adapter.next_audit = 0
                state = adapter.capture(state, full=(i == 4), rolling=True)
                assert read.call_count == 2 * (i + 1), read.call_count
            assert len({call.args[0].name for call in read.call_args_list}) == 10

        bpy.ops.object.select_all(action="DESELECT")
        cube.select_set(True)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.context.view_layer.update()
        state = adapter.capture(state, full=True)
        bm = bmesh.from_edit_mesh(cube.data)
        bm.verts.ensure_lookup_table()
        adapter.next_audit = time.monotonic() + 30
        with patch.object(scene.shaders, "capture", side_effect=AssertionError("shader rescan in Edit Mode")):
            for n in range(3):
                bm.verts[0].co.z = n + 4
                bmesh.update_edit_mesh(cube.data, destructive=False)
                bpy.context.view_layer.update()
                current = adapter.capture(state, rolling=True)
                assert current["mesh/Cube"] != state["mesh/Cube"]
                state = current
        bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        bpy.app.handlers.depsgraph_update_post.remove(ui.mark_changes)
        ui.active = None
    print("Dependency notifications, motion cache, audit and invalidation passed")


run()
