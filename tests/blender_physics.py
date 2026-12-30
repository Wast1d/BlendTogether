# SPDX-License-Identifier: GPL-3.0-or-later
"""Native headless physics settings. No baking, disk cache or network."""

import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import physics


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def copy(source, target):
    state = wire(physics.capture(source))
    physics.apply(target, state)
    actual = physics.capture(target)
    assert state == actual, (state, actual)
    physics.apply(target, state)
    return state


def rejects(fn, obj, bad):
    try:
        fn(obj, bad)
    except ValueError:
        return
    raise AssertionError("Invalid physics update accepted")


def rigid(source, target):
    sc = bpy.context.scene
    original = physics.capture_world(sc)
    assert not sc.rigidbody_world
    assert bpy.ops.rigidbody.object_add(type="ACTIVE") == {"FINISHED"}
    world = sc.rigidbody_world
    assert world and source.rigid_body
    world.time_scale = 0.75
    world.solver_iterations = 15
    world.substeps_per_frame = 12
    world.use_split_impulse = True
    sc.gravity.z = -7.5
    desired = wire(physics.capture_world(sc))
    world.time_scale = 1
    sc.gravity.z = -5
    physics.apply_world(sc, desired)
    assert physics.capture_world(sc) == desired
    rejects(physics.apply_world, sc, original)
    rejects(physics.apply_world, sc, desired | {"gravity": [0, 0, float("nan")]})
    assert physics.capture_world(sc) == desired
    body = source.rigid_body
    body.mass = 3.25
    body.collision_shape = "BOX"
    body.use_margin = True
    body.collision_margin = 0.05
    body.linear_damping = 0.25
    body.friction = 0.75
    body.collision_collections[3] = True
    initial = copy(source, target)
    assert bpy.context.active_object == source and not target.select_get()
    assert target.rigid_body.type == "ACTIVE"
    assert target.rigid_body.mass == 3.25 and target.rigid_body.collision_collections[3]
    assert target in list(world.collection.objects)
    # Verify both bodies actually participate in Blender's Bullet simulation.
    sc.frame_set(1)
    z = target.matrix_world.translation.z
    for frame in range(2, 9):
        sc.frame_set(frame)
    assert target.matrix_world.translation.z < z
    assert abs(source.matrix_world.translation.z - target.matrix_world.translation.z) < 1e-5
    sc.frame_set(1)
    for value in ({"type": "DYNAMIC"}, {"mass": -1}, {"collision_collections": [True]},
                  {"friction": float("inf")}, {"path": "/tmp/test"}):
        rejects(physics.apply, target, {"rigid": initial["rigid"] | value})
        assert physics.capture(target) == initial
    body.type = "PASSIVE"
    body.collision_shape = "MESH"
    copy(source, target)
    assert target.rigid_body.type == "PASSIVE"
    assert bpy.ops.rigidbody.object_remove() == {"FINISHED"}
    copy(source, target)
    assert not target.rigid_body
    physics.apply_world(sc, original)
    assert physics.capture_world(sc) == original
    physics.apply_world(sc, desired)
    assert physics.capture_world(sc) == desired
    physics.apply_world(sc, original)


def modifiers(source, target):
    for obj in (source, target):
        obj.vertex_groups.new(name="Pins").add([0, 2], 0.5, "REPLACE")
        obj.modifiers.new("Local Anchor", "BEVEL")
    for kind in ("CLOTH", "SOFT_BODY", "COLLISION"):
        sim = source.modifiers.new("Sim", kind)
        if kind == "CLOTH":
            sim.settings.quality = 7
            sim.settings.mass = 0.625
            sim.settings.tension_stiffness = 25
            sim.settings.vertex_group_mass = "Pins"
            sim.collision_settings.use_self_collision = True
            sim.collision_settings.distance_min = 0.025
        elif kind == "SOFT_BODY":
            sim.settings.mass = 1.5
            sim.settings.goal_default = 0.25
            sim.settings.vertex_group_goal = "Pins"
            sim.settings.use_edges = False
        else:
            sim.settings.thickness_outer = 0.05
            sim.settings.cloth_friction = 4
        sim.show_render = False
        initial = copy(source, target)
        assert target.modifiers["Sim"].type == kind
        assert target.modifiers["Local Anchor"].type == "BEVEL"
        bad = wire(initial)
        bad[kind]["settings"]["filepath"] = "ignored"
        rejects(physics.apply, target, bad)
        bad = wire(initial)
        bad[kind]["name"] = "Local Anchor"
        rejects(physics.apply, target, bad)
        if kind == "CLOTH":
            bad = wire(initial)
            bad[kind]["settings"]["quality"] = 100000
            rejects(physics.apply, target, bad)
        assert physics.capture(target) == initial
        sim.name = "Renamed"
        sim.show_render = True
        copy(source, target)
        assert target.modifiers["Renamed"].type == kind
        source.modifiers.remove(sim)
        copy(source, target)
        assert [m.name for m in target.modifiers] == ["Local Anchor"]


if __name__ == "__main__":
    assert bpy.app.background and not bpy.data.filepath
    cube = bpy.context.object
    replica = cube.copy()
    replica.data = cube.data.copy()
    bpy.context.collection.objects.link(replica)
    replica.location.x = 6
    bpy.context.view_layer.update()
    replica.select_set(False)
    rigid(cube, replica)
    modifiers(cube, replica)
    print("Rigid body world, active and passive bodies, cloth, soft body and collision passed")
