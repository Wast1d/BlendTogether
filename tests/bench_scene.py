# SPDX-License-Identifier: GPL-3.0-or-later
"""Background CPU benchmark on factory data. No listener or network required."""

import json
from pathlib import Path
import statistics
import sys
import time
from types import SimpleNamespace

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import mesh, scene, sync, ui


def bench(fn, repeats):
    times = []
    for i in range(repeats):
        start = time.perf_counter()
        fn(i)
        times.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(times), 3)


def run():
    assert bpy.app.background and not bpy.data.filepath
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
    adapter = scene.Scene(scene_data)
    start = time.perf_counter()
    before = adapter.capture({}, full=True)
    results = {"objects": len(scene_data.objects), "init_ms": round(1000 * (time.perf_counter() - start), 3)}
    room = sync.Replica(dict(client="a", revision=1, state=before), mesh)

    def update(i):
        nonlocal before
        cube.location.x = i + 1
        if hasattr(adapter, "mark_object"):
            adapter.mark_object(cube, transform=True)
        after = adapter.capture(before)
        room.observe(before, after)
        patch = room.outgoing()
        assert list(patch["changes"]) == ["object/Cube"], patch["changes"].keys()
        assert patch["changes"]["object/Cube"]["location"][0] == i + 1
        room.receive(dict(patch, revision=room.revision + 1, client="a"))
        before = after

    results["one_move_ms"] = bench(update, 15)
    results["idle_ms"] = bench(lambda i: adapter.capture(before), 15)
    results["full_scan_ms"] = bench(lambda i: adapter.capture(before, full=True), 3)
    # Include real dependency-graph notifications, evaluation and the post-
    # commit readback, independently of the direct capture numbers above.
    ui.active = SimpleNamespace(adapter=adapter)
    bpy.app.handlers.depsgraph_update_post.append(ui.mark_changes)
    try:
        def evaluate(i):
            nonlocal before
            cube.location.x = 50 + i
            bpy.context.view_layer.update()
            after = adapter.capture(before)
            room.observe(before, after)
            patch = room.outgoing()
            assert patch["changes"] == {"object/Cube": {"location": [50 + i, 0, 0]}}
            room.receive(dict(patch, revision=room.revision + 1, client="a"))
            before = after

        results["with_depsgraph_ms"] = bench(evaluate, 30)
        if hasattr(adapter, "apply_motion"):
            def incoming(i):
                nonlocal before
                key = "object/Cube"
                new = {key: {**before[key], "location": [100 + i, 0, 0]}}
                assert adapter.apply_motion(new, {key}, before)
                before = adapter.motion(before, (key,))
                assert before[key]["location"][0] == 100 + i

            results["receive_ms"] = bench(incoming, 30)
    finally:
        bpy.app.handlers.depsgraph_update_post.remove(ui.mark_changes)
        ui.active = None
    print("BENCH", json.dumps(results), flush=True)


run()
