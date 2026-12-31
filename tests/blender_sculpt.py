# SPDX-License-Identifier: GPL-3.0-or-later
"""Run native Dyntopo and Multires operators in a factory background instance."""

from pathlib import Path
import sys
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import layerwire, mesh, scene, sculpt, sync


def flood(obj):
    # Background Blender needs a real undo stack before sculpt operators.
    bpy.ops.ed.undo_push(message="Before dynamic sculpt")
    bpy.ops.object.mode_set(mode="SCULPT")
    assert bpy.ops.sculpt.dynamic_topology_toggle() == {"FINISHED"}
    assert obj.use_dynamic_topology_sculpting
    refine(7)


def refine(resolution):
    context = bpy.context
    context.tool_settings.sculpt.detail_type_method = "CONSTANT"
    context.tool_settings.sculpt.constant_detail_resolution = resolution
    area = next(a for a in context.screen.areas if a.type == "VIEW_3D")
    region = next(r for r in area.regions if r.type == "WINDOW")
    with context.temp_override(area=area, region=region):
        assert bpy.ops.sculpt.detail_flood_fill() == {"FINISHED"}


def test_dynamic():
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2)
    obj = bpy.context.object
    replica = obj.data.copy()
    adapter = scene.Scene(bpy.context.scene)
    key = "mesh/" + obj.data.name
    before = adapter.capture({}, full=True)
    flood(obj)
    # A busy operator, unsupported layout or failed native flush must keep
    # the last complete outgoing state until the sculptor can retry.
    from unittest.mock import patch
    with patch.object(sculpt, "capture_dynamic", side_effect=RuntimeError("busy")):
        blocked = adapter.capture(before, full=True)
        assert blocked[key] == before[key] and adapter.warnings[key] == "busy"
    protected = before | {"skin/" + obj.name: {"groups": ["Skin"]}}
    with patch.object(sculpt, "capture_dynamic") as sample:
        assert adapter.capture(protected, full=True)[key] == before[key] and not sample.called
    pending = adapter.capture(before, full=True)
    assert obj.mode == "SCULPT" and obj.use_dynamic_topology_sculpting
    assert pending[key] != before[key] and key not in adapter.warnings, adapter.warnings
    assert pending[key]["topology"]["counts"][0] > 42
    mesh.apply(replica, pending[key], before[key])
    assert mesh.capture(replica) == pending[key]
    for _ in range(3):
        assert adapter.capture(pending, full=True)[key] == pending[key]
    adapter.next_audit = float("inf")
    with patch.object(sculpt, "capture_dynamic", wraps=sculpt.capture_dynamic) as sample:
        assert adapter.capture(pending, rolling=True)[key] == pending[key] and not sample.called
    try:
        mesh.apply(obj.data, before[key], pending[key])
    except ValueError:
        pass
    else:
        raise AssertionError("Incoming geometry reached active Dyntopo")
    refine(11)
    second = adapter.capture(pending, full=True)
    assert obj.mode == "SCULPT" and obj.use_dynamic_topology_sculpting
    assert second[key]["topology"]["counts"][0] > pending[key]["topology"]["counts"][0]
    mesh.apply(replica, second[key], pending[key])
    assert mesh.capture(replica) == second[key]
    pending = second
    sculpt.finish_dyntopo(obj)
    after = adapter.capture(pending)
    assert not adapter.pending_sculpts and key not in adapter.warnings
    assert len(obj.data.vertices) > 42 and after[key] != before[key]
    # Blender 4.x can reorder vertices on exit. Validate the actual shape
    # before applying the final native vertex order.
    assert sorted(tuple(v.co) for v in obj.data.vertices) == sorted(tuple(v.co) for v in replica.vertices)
    mesh.apply(replica, after[key], pending[key])
    assert mesh.capture(replica) == after[key]
    print("Dyntopo checkpoint", len(replica.vertices), "vertices", flush=True)
    bpy.ops.object.mode_set(mode="OBJECT")


def weighted_dynamic():
    from unittest.mock import patch
    from blend_together import rig

    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2)
    obj = bpy.context.object
    obj.vertex_groups.new(name="Solid").add(list(range(42)), 0.375, "REPLACE")
    obj.vertex_groups.new(name="Side").add([v.index for v in obj.data.vertices if v.co.x > 0],
                                           0.5, "REPLACE")
    obj.vertex_groups["Solid"].lock_weight = True
    adapter = scene.Scene(bpy.context.scene)
    geometry, skin = "mesh/" + obj.data.name, "skin/" + obj.name
    base = adapter.capture({}, full=True)
    flood(obj)
    # Index-based hooks cannot follow a remeshed vertex by identity.
    hook = obj.modifiers.new("Pinned", "HOOK")
    hook.show_viewport = False
    hook.vertex_indices_set([0])
    try:
        protected = adapter.capture(base, full=True)
        assert protected[skin] == base[skin] and protected[geometry] == base[geometry]
        assert geometry in adapter.warnings
    finally:
        obj.modifiers.remove(hook)
    for resolution in (7, 11, 6):
        if resolution != 7:
            refine(resolution)
        for failure in ({"side_effect": ValueError("unavailable")}, {"return_value": base[skin]}):
            with patch.object(rig, "capture_skin", **failure):
                blocked = adapter.capture(base, full=True)
            assert blocked[skin] == base[skin] and blocked[geometry] == base[geometry]
            assert geometry in adapter.warnings
        current = adapter.capture(base, full=True)
        assert current[geometry] != base[geometry] and geometry not in adapter.warnings, adapter.warnings
        assert obj.mode == "SCULPT" and obj.use_dynamic_topology_sculpting
        assert current[skin] == rig.capture_skin(obj)
        assert current[skin]["layout"][0] == current[geometry]["topology"]["counts"]
        assert current[skin]["group/Solid"][:2] == [True, len(obj.data.vertices)]
        assert 0 < current[skin]["group/Side"][1] < len(obj.data.vertices)
        base = current
    sculpt.finish_dyntopo(obj)
    bpy.ops.object.mode_set(mode="OBJECT")
    final = adapter.capture(base, full=True)
    assert final[skin] == rig.capture_skin(obj) and final[geometry] == mesh.capture(obj.data)
    print("Atomic weighted Dyntopo retry, refinement and decimation passed")


def test_sculpt_races():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=45, y_subdivisions=45)
    data = bpy.context.object.data
    topic = "mesh/" + data.name
    base = mesh.capture(data)
    key = "a:.sculpt_mask"
    counts = base["topology"]["counts"]

    def mask(updates):
        values = np.zeros(counts[0], "<f4")
        for index, value in updates.items():
            values[index] = value
        return {**base, key: ["POINT", "FLOAT", mesh._pack(values)]}

    def resume(old, ours, theirs, expected, conflict=False):
        def welcome(snapshot, revision):
            wire = layerwire.flatten(snapshot, layerwire.layers(snapshot), mesh)
            return dict(client="artist", revision=revision, state={topic: wire})

        client = sync.Replica(welcome(old, 1), mesh)
        client.observe({topic: old}, {topic: ours})
        assert client.outgoing()
        client.resume(welcome(theirs, 2))
        assert client.wanted[topic] == expected
        assert client.conflicts == ({topic} if conflict else set())
        assert client.recovery == ({topic: ours} if conflict else {})
        mesh.apply(data, expected)
        assert mesh.capture(data) == expected

    a, b = mask({0: 0.125}), mask({2000: 0.375})
    both = mask({0: 0.125, 2000: 0.375})
    for left, right in ((a, b), (b, a)):
        resume(base, left, right, both)
        resume(left, base, both, right)
        resume(left, both, base, right)
    resume(base, a, mask({0: 0.5}), mask({0: 0.5}), True)
    resume(a, mask({0: 0.5}), base, base, True)
    resume(a, base, mask({0: 0.5}), mask({0: 0.5}), True)

    def sets(*ids):
        values = np.ones(counts[2], "<i4")
        values[:len(ids)] = ids
        return ["FACE", "INT", mesh._pack(values)]

    # Both sides allocate 3 and 4, while 2 already exists. The new 4
    # overlaps and keeps its ID. Only the disjoint 3 needs a new number.
    name = "a:.sculpt_face_set"
    old = sets(2)
    left, right = sets(2, 3, 1, 4), sets(2, 1, 3, 4, 2)
    result = mesh.merge_attribute(name, old, left, right, counts)
    assert result == (sets(2, 5, 3, 4, 2), False)
    assert mesh.merge_attribute(name, old, left, None, counts) == (None, True)
    assert mesh.merge_attribute(name, None, sets(0, 3), right, counts) == (right, True)
    high = sets(2, 1, 3, 2147483646)
    assert mesh.merge_attribute(name, old, left, high, counts) == (high, True)
    print("Sculpt layer reconnect, clear, conflict recovery and face set ID races passed")


def test_multires():
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    target = bpy.data.objects.new("Other sculpt", obj.data.copy())
    bpy.context.scene.collection.objects.link(target)
    mod = obj.modifiers.new("Detail", "MULTIRES")
    for _ in range(3):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    points = sculpt._coords(obj)
    points[0, 0] += 0.125
    points[290, 2] += 0.25
    sculpt.reshape(obj, mod, points)
    mod.levels = 1
    state = sculpt.capture(obj)
    assert state["topology"][1:] == [3, len(points)]
    bpy.ops.object.mode_set(mode="SCULPT")
    assert sculpt.capture(obj) == state
    bpy.ops.object.mode_set(mode="OBJECT")
    selection = bpy.context.selected_objects[:]
    sculpt.apply(target, state)
    assert bpy.context.active_object == obj and selection == bpy.context.selected_objects[:]
    copy = sculpt.modifier(target)
    assert copy.total_levels == 3 and copy.levels == 1
    assert len(target.data.vertices) == 8
    assert np.allclose(points, sculpt._surface(target, copy), atol=2e-6)
    points[100, 1] -= 0.15
    mod.levels = 3
    sculpt.reshape(obj, mod, points)
    sculpt.apply(target, sculpt.capture(obj))
    assert np.allclose(points, sculpt._coords(target), atol=2e-6)
    for invalid in ({"p:0": "not a block"}, {"topology": [[], 12, 1]}):
        try:
            sculpt.apply(target, state | invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid surface accepted")
    assert not any(o.name.startswith(".BlendTogether") for o in bpy.data.objects)
    print("Multires reshape and sculpt-mode capture passed", flush=True)


if __name__ == "__main__":
    test_dynamic()
    weighted_dynamic()
    test_multires()
    test_sculpt_races()
