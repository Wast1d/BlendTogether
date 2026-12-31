# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless Edit Mode round trips. Pass -- path/to/checkout to compare revisions."""
import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

import bmesh
import bpy

root = Path(sys.argv[-1]).resolve() if "--" in sys.argv else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from blend_together import mesh, scene, sync, ui, wire


def bench(fn):
    times = []
    for i in range(12):
        start = time.perf_counter()
        fn(i)
        if i:
            times.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(times), 3)


def measure(before, sample, label, results):
    room = sync.Replica(dict(client="a", revision=0, state={}), mesh)

    def transfer():
        patch = room.outgoing()
        encoded = wire.encode(patch)
        if hasattr(room, "sent_state"):
            ack = dict(type="ack", revision=room.revision + 1, seq=patch["seq"])
        else:
            ack = dict(patch, revision=room.revision + 1, client="a")
        results[label + "_ack_bytes"] = len(wire.encode(ack))
        room.receive(ack)
        assert not room.waiting and not room.pending
        return patch, len(encoded)

    room.observe({}, before)
    transfer()

    def update(i):
        nonlocal before
        after = sample(before, i)
        room.observe(before, after)
        patch, size = transfer()
        assert len(patch["changes"]) == 1
        topic = next(iter(patch["changes"]))
        assert topic.startswith("mesh/") and room.server[topic] == after[topic] != before[topic]
        results[label + "_bytes"] = size
        before = after

    results[label + "_ms"] = bench(update)


def run():
    assert bpy.app.background and not bpy.data.filepath
    results = {"blender": bpy.app.version_string, "source": root.name}
    scene_data = bpy.context.scene
    cube = bpy.data.objects["Cube"]
    for i in range(250):
        obj = cube.copy()
        obj.data = cube.data.copy()
        scene_data.collection.objects.link(obj)
        if i % 5 == 0:
            obj.active_material = cube.active_material.copy()
            for _ in range(6):
                obj.active_material.node_tree.nodes.new("ShaderNodeMath")
    bpy.context.view_layer.update()
    bpy.ops.object.select_all(action="DESELECT")
    cube.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    data = cube.data
    bm = bmesh.from_edit_mesh(data)
    bm.verts.ensure_lookup_table()
    bpy.context.view_layer.update()
    adapter = scene.Scene(scene_data)
    start = adapter.capture({}, full=True)
    results["objects"] = len(scene_data.objects)
    # Isolate regular edit ticks between scheduled audits. Include actual
    # dependency graph notifications and Blender's view layer update.
    adapter.next_audit = time.monotonic() + 300
    ui.active = SimpleNamespace(adapter=adapter)
    bpy.app.handlers.depsgraph_update_post.append(ui.mark_changes)
    try:
        def edit(old, i):
            bm.verts[0].co.x = i + 2
            bmesh.update_edit_mesh(data, destructive=False)
            bpy.context.view_layer.update()
            return adapter.capture(old)

        measure(start, edit, "edit", results)
    finally:
        bpy.app.handlers.depsgraph_update_post.remove(ui.mark_changes)
        ui.active = None
        bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.mesh.primitive_grid_add(x_subdivisions=200, y_subdivisions=200)
    grid = bpy.context.object.data
    key = "mesh/" + grid.name
    results["corners"] = len(grid.loops)

    def uv(old, i):
        grid.uv_layers[0].uv[12345].vector = ((i + 1) / 16, 0.125)
        return {key: mesh.capture(grid, old[key])}

    measure({key: mesh.capture(grid)}, uv, "uv", results)
    print("LIVE BENCH", json.dumps(results))


run()
