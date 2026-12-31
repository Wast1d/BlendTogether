# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure two opposing native extrusions on copies of a dense Blender grid."""
from pathlib import Path
import sys
import time

import bmesh
import bpy
import numpy as np

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
root = Path(args[0]).resolve() if args else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from blend_together import editmesh, editstructure, editweights, mesh, rig, sculpt, topobundle

KEY, SKIN, DETAIL = "mesh/Grid", "skin/Grid", "multires/Grid"


def sample(obj, previous):
    state = editmesh.capture(obj.data, previous[KEY])
    result = {KEY: state, SKIN: editweights.capture(obj, state)}
    if DETAIL in previous:
        result[DETAIL] = sculpt.capture(obj, previous[DETAIL])
    return result


def branch(original, previous, sign):
    bpy.ops.object.select_all(action="DESELECT")
    obj = original.copy()
    obj.data = original.data.copy()
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    obj.active_shape_key_index = 0
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    bm = bmesh.from_edit_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    face = bm.faces[0 if sign < 0 else -1]
    face.select_set(True)
    bm.faces.active = face
    bmesh.update_edit_mesh(obj.data)
    assert bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
    return obj, sample(obj, previous)


def measure_capture(obj, detail):
    """Time one dirty geometry sample, including the other protected topics."""
    from statistics import median
    from blend_together import scene

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    adapter = scene.Scene(bpy.context.scene)
    before = adapter.capture({}, full=True)
    assert not adapter.warnings, adapter.warnings
    bm = bmesh.from_edit_mesh(obj.data)
    bm.faces.ensure_lookup_table()
    bm.faces[0].select_set(True)
    bm.faces.active = bm.faces[0]
    bmesh.update_edit_mesh(obj.data)
    assert bpy.ops.mesh.extrude_region_move(
        TRANSFORM_OT_translate={"value": (0, 0, 1)}) == {"FINISHED"}
    bpy.context.view_layer.update()
    geometry = "mesh/" + obj.data.name
    weights = "skin/" + obj.name
    relief = "multires/" + obj.name
    expected = adapter.capture(before, full=True)
    n = expected[geometry]["topology"]["counts"][0]
    assert n == before[geometry]["topology"]["counts"][0] + 4
    assert expected[weights]["group/Skin"][1] == n
    if detail:
        assert expected[relief]["topology"][0] == expected[weights]["layout"]
    times = []
    for _ in range(6):
        adapter.dirty.add(obj.data.name)
        adapter.next_audit = float("inf")
        start = time.perf_counter()
        actual = adapter.capture(before, rolling=True)
        times.append((time.perf_counter() - start) * 1000)
        assert not adapter.warnings, adapter.warnings
        for key in (geometry, weights, relief):
            assert actual.get(key) == expected.get(key)
    assert obj.mode == "EDIT"
    adapter.edit_buffer.clear()
    bpy.ops.object.mode_set(mode="OBJECT")
    print("Cage sample", root.name, n, "vertices, Multires", detail,
          "median ms", round(median(times[1:]), 1), "samples", [round(n, 1) for n in times[1:]])


def measure_levels(obj):
    """Time applying an isolated display change through the scene adapter."""
    from statistics import median
    from blend_together.scene import Scene

    topic = "multires/" + obj.name
    bpy.ops.object.mode_set(mode="EDIT")
    adapter = Scene(bpy.context.scene)
    previous = sculpt.capture(obj)
    times = []
    for i in range(8):
        settings = previous["settings"] | {"levels": i % 2}
        current = previous | {"settings": settings}
        assert previous != current
        start = time.perf_counter()
        adapter.apply({topic: current}, {topic}, {topic: previous})
        times.append((time.perf_counter() - start) * 1000)
        assert not adapter.failures and obj.mode == "EDIT"
        assert sculpt.capture(obj, current) == current
        previous = current
    print("Display change", root.name, len(obj.data.vertices), "vertices ms",
          round(median(times[1:]), 3), "samples", [round(n, 3) for n in times[1:]])
    bpy.ops.object.mode_set(mode="OBJECT")


def run(cuts, detail):
    assert bpy.app.background and not bpy.data.filepath
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=cuts, y_subdivisions=cuts, size=6)
    obj = bpy.context.object
    if detail:
        mod = obj.modifiers.new("Relief", "MULTIRES")
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
        coords = sculpt._coords(obj)
        coords[len(coords) // 2, 2] += 0.05
        sculpt.reshape(obj, mod, coords)
    obj.shape_key_add(name="Basis")
    smile = obj.shape_key_add(name="Smile", from_mix=False)
    count = len(obj.data.vertices)
    smile.data[count // 2].co.z = 0.125
    obj.vertex_groups.new(name="Skin").add(list(range(count)), 0.375, "REPLACE")
    if "--levels" in args:
        assert detail
        return measure_levels(obj)
    if "--capture" in args:
        return measure_capture(obj, detail)
    base = {KEY: mesh.capture(obj.data), SKIN: rig.capture_skin(obj)}
    if detail:
        base[DETAIL] = sculpt.capture(obj)
    _, left = branch(obj, base, -1)
    bpy.ops.object.mode_set(mode="OBJECT")
    recipient, right = branch(obj, base, 1)
    from statistics import median
    from unittest.mock import patch
    samples = []
    baseline = None
    for _ in range(6 if "--repeat" in args else 1):
        # Count native high-surface reprojections without retaining the
        # input buffers or any temporary Blender objects in a mock.
        reshapes = 0
        native = sculpt._reshape_checked

        def counted(*args):
            nonlocal reshapes
            reshapes += 1
            return native(*args)

        with patch.object(sculpt, "_reshape_checked", counted):
            started = time.perf_counter()
            result = topobundle.merge(KEY, (base, left, right))
            samples.append(time.perf_counter() - started)
        assert result is not None
        if baseline is not None:
            assert result == baseline
        baseline = result
    duration = median(samples[1:] or samples)
    print("Native reshapes per last merge", reshapes, "times ms",
          [round(t * 1000, 1) for t in samples])
    print("Dense merge", root.name, count, "vertices, Multires", detail, "ms", round(duration * 1000, 1),
          "merged", result is not None, flush=True)
    assert result is not None
    assert result[KEY]["topology"]["counts"][0] == count + 8
    started = time.perf_counter()
    editstructure.apply(recipient.data, result[KEY], right[KEY], result[SKIN], right[SKIN],
                        result.get(DETAIL))
    print("Dense receive ms", round((time.perf_counter() - started) * 1000, 1), flush=True)
    assert recipient.mode == "EDIT" and sample(recipient, result) == result
    bpy.ops.object.mode_set(mode="OBJECT")
    assert mesh.capture(recipient.data) == result[KEY]
    assert rig.capture_skin(recipient) == result[SKIN]
    positions = np.empty((count + 8, 3), "<f4")
    recipient.data.vertices.foreach_get("co", positions.ravel())
    assert np.count_nonzero(positions[:, 2] == -1) == np.count_nonzero(positions[:, 2] == 1) == 4
    assert recipient.data.shape_keys.key_blocks[1].data[count // 2].co.z == 0.125
    assert len(result[SKIN]["groups"]) == 1 and result[SKIN]["group/Skin"][1] == count + 8
    if detail:
        assert sculpt.capture(recipient, result[DETAIL]) == result[DETAIL]
    print("Dense native merge and readback passed", flush=True)


if __name__ == "__main__":
    run(int(args[1]) if len(args) > 1 else 225, "--multires" in args)
