# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless regression tests for scene tools on Blender's factory scene."""

import json
from pathlib import Path
import sys

import bpy
from mathutils import Matrix

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import scene


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def snapshot(adapter):
    bpy.context.view_layer.update()
    return wire(adapter.capture({}, full=True))


def replay(adapter, expected, topics):
    """Apply one network round trip, then read the result from Blender again."""
    before = snapshot(adapter)
    adapter.apply(expected, topics, before)
    assert not adapter.failures, adapter.failures
    actual = snapshot(adapter)
    for topic in topics:
        assert actual.get(topic) == expected.get(topic), (topic, actual.get(topic), expected.get(topic))


def modifiers():
    cube = bpy.data.objects["Cube"]
    # Set non-default values so a missing field or a no-op setter fails the test.
    props = {
        "BEVEL": {"width": 0.125, "segments": 3, "use_clamp_overlap": False},
        "MIRROR": {"use_axis": [False, True, True], "use_clip": True, "merge_threshold": 0.125},
        "SOLIDIFY": {"thickness": 0.25, "offset": 0.5, "use_even_offset": True},
        "SUBSURF": {"subdivision_type": "SIMPLE", "levels": 2, "render_levels": 3},
        "ARRAY": {"count": 3, "use_constant_offset": True, "constant_offset_displace": [0, 0, 3]},
        "SMOOTH": {"factor": 0.25, "iterations": 3, "use_x": False},
        "DECIMATE": {"ratio": 0.625},
        "TRIANGULATE": {"quad_method": "FIXED", "ngon_method": "CLIP", "min_vertices": 5},
        "WEIGHTED_NORMAL": {"weight": 25, "mode": "CORNER_ANGLE", "keep_sharp": True},
    }
    for kind, values in props.items():
        mod = cube.modifiers.new(kind.title(), kind)
        mod.show_viewport = False
        mod.show_render = False
        for key, value in values.items():
            setattr(mod, key, value)
    stack = wire(scene.capture_modifiers(cube))
    assert {item["kind"] for item in stack} == set(props)
    cube.modifiers.clear()
    scene.apply_modifiers(cube, stack)
    assert wire(scene.capture_modifiers(cube)) == stack
    for mod in cube.modifiers:
        assert not mod.show_render and not mod.show_viewport
        for key, expected in props[mod.type].items():
            assert scene.plain(getattr(mod, key)) == expected, (mod.type, key)
    # Reordering should preserve existing modifiers by name.
    reversed_stack = list(reversed(stack))
    scene.apply_modifiers(cube, reversed_stack)
    assert wire(scene.capture_modifiers(cube)) == reversed_stack
    broken = wire(stack)
    next(m for m in broken if m["kind"] == "ARRAY")["props"]["count"] = 100000
    try:
        scene.apply_modifiers(cube, broken)
    except ValueError:
        pass
    else:
        raise AssertionError("Oversized array accepted")
    assert wire(scene.capture_modifiers(cube)) == reversed_stack
    unsupported = cube.modifiers.new("Local warp", "CLOTH")
    assert any(item["kind"] == "CLOTH" for item in scene.capture_modifiers(cube))
    scene.apply_modifiers(cube, [])
    assert cube.modifiers.get("Local warp") == unsupported
    cube.modifiers.clear()


def objects(adapter):
    cube = bpy.data.objects["Cube"]
    root = bpy.context.scene.collection
    parent = bpy.data.objects.new("Locator", None)
    root.objects.link(parent)
    collection = bpy.data.collections.new("Props")
    nested = bpy.data.collections.new("Props / shared")
    root.children.link(collection)
    collection.children.link(nested)
    base = snapshot(adapter)
    collection.objects.link(cube)
    nested.objects.link(cube)
    parent.empty_display_type = "CUBE"
    parent.empty_display_size = 1.75
    parent.location = (1, 0, -2)
    parent.rotation_mode = "AXIS_ANGLE"
    parent.rotation_axis_angle = (0.25, 0, 0, 1)
    cube.parent = parent
    cube.matrix_parent_inverse = Matrix.Translation((-1, 0, 2))
    cube.location = (-0.5, 0.75, 4)
    cube.rotation_mode = "QUATERNION"
    cube.rotation_quaternion = (0.5, -0.5, -0.5, 0.5)
    cube.scale = (-1, 1.25, 2)
    cube.color = (0.75, 0.125, 0.25, 1)
    cube.hide_render = True
    cube.show_in_front = True
    cube.display_type = "WIRE"
    target = snapshot(adapter)
    world = cube.matrix_world.copy()
    topics = {"object/Cube", "object/Locator"}
    replay(adapter, base, topics)
    assert cube.parent is None and len(cube.users_collection) == 1
    replay(adapter, target, topics)
    assert cube.parent == parent and cube.matrix_world == world
    assert {c.name for c in cube.users_collection} == {"Props", "Props / shared", "Collection"}
    assert parent.empty_display_type == "CUBE" and parent.empty_display_size == 1.75
    assert cube.rotation_mode == "QUATERNION" and cube.scale.x == -1
    assert cube.hide_render and cube.show_in_front and cube.display_type == "WIRE"
    cube.rotation_mode = "ZYX"
    cube.rotation_euler = (0.25, -0.125, 0.375)
    euler = snapshot(adapter)
    replay(adapter, base, topics)
    replay(adapter, euler, topics)
    assert cube.rotation_mode == "ZYX" and cube.rotation_euler.y == -0.125


def camera(adapter):
    data = bpy.data.cameras["Camera"]
    base = snapshot(adapter)
    data.type = "ORTHO"
    data.ortho_scale = 3.25
    data.shift_x = -0.125
    data.shift_y = 0.25
    data.clip_start = 0.25
    data.clip_end = 350
    data.lens = 85
    data.sensor_fit = "VERTICAL"
    data.sensor_height = 22
    data.dof.use_dof = True
    data.dof.focus_distance = 1.75
    data.dof.aperture_fstop = 2
    data.dof.aperture_blades = 7
    data.dof.aperture_ratio = 1.5
    target = snapshot(adapter)
    replay(adapter, base, {"camera/Camera"})
    replay(adapter, target, {"camera/Camera"})
    assert data.type == "ORTHO" and data.ortho_scale == 3.25 and data.shift_x == -0.125
    assert data.dof.use_dof and data.dof.aperture_blades == 7 and data.dof.focus_distance == 1.75


def shading(adapter):
    world = bpy.context.scene.world
    tree = world.node_tree
    data = bpy.data.objects["Cube"].data
    extra = bpy.data.materials.new("Copper")
    extra.diffuse_color = (0.875, 0.25, 0.125, 1)
    data.materials.append(extra)
    base = snapshot(adapter)
    tint = tree.nodes.new("ShaderNodeRGB")
    tint.name = "Sky tint"
    tint.outputs[0].default_value = (0.25, 0.5, 0.125, 1)
    background = tree.nodes["Background"]
    tree.links.new(tint.outputs[0], background.inputs["Color"])
    background.inputs["Strength"].default_value = 1.25
    data.materials[0], data.materials[1] = data.materials[1], data.materials[0]
    data.materials.append(None)
    extra.diffuse_color = (0.625, 0.125, 0.25, 1)
    topics = {"world/" + world.name, "slots/" + data.name, "material/Copper"}
    target = snapshot(adapter)
    replay(adapter, base, topics)
    assert len(data.materials) == 2 and "Sky tint" not in tree.nodes
    replay(adapter, target, topics)
    assert data.materials[0] == extra and data.materials[2] is None
    assert extra.diffuse_color[0] == 0.625
    assert background.inputs["Color"].links[0].from_node == tree.nodes["Sky tint"]
    assert background.inputs["Strength"].default_value == 1.25


def lights(adapter):
    # A type change requires reacquiring Blender's concrete Light subclass.
    variants = {
        "AREA": {"shape": "RECTANGLE", "size": 4, "size_y": 3, "spread": 1.5},
        "SUN": {"angle": 0.125},
        "SPOT": {"spot_size": 0.75, "spot_blend": 0.375, "shadow_soft_size": 0.25},
        "POINT": {"shadow_soft_size": 0.75},
    }
    snapshots = {}
    for i, (kind, vals) in enumerate(variants.items()):
        bpy.data.lights["Light"].type = kind
        light = bpy.data.lights["Light"]
        light.energy = 120 + 100 * i
        light.color = (0.5, 0.25, 0.75)
        light.use_shadow = bool(i % 2)
        for key, value in vals.items():
            setattr(light, key, value)
        snapshots[kind] = snapshot(adapter)
        # Blender keeps inactive subtype values alive after switching. Reset them
        # to ensure each incoming payload must actually write the new subtype.
        for key in vals:
            light.property_unset(key)
        if kind == "AREA":
            light.size = 0.5
            light.shape = "DISK"
        if kind == "SPOT":
            light.spot_blend = 0.75
        if kind == "SUN":
            light.angle = 0.75
    for i, (kind, vals) in enumerate(variants.items()):
        replay(adapter, snapshots[kind], {"light/Light"})
        light = bpy.data.lights["Light"]
        assert light.type == kind and light.energy == 120 + 100 * i
        assert light.use_shadow == bool(i % 2)
        for key, value in vals.items():
            assert getattr(light, key) == value, (kind, key)


if __name__ == "__main__":
    assert bpy.app.background, "Run this suite headlessly"
    adapter = scene.Scene(bpy.context.scene)
    modifiers()
    objects(adapter)
    camera(adapter)
    shading(adapter)
    lights(adapter)
    print("Scene tools passed: nine modifiers, transforms, collections, camera, world, slots and lights")
