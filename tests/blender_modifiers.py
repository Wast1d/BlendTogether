# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless tests for mesh modifier replication and untouched local modifiers."""

import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together.modifiers import MODIFIERS, apply_modifiers, capture_modifiers


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def linked(name, data=None):
    target = bpy.data.objects.new(name, data)
    bpy.context.scene.collection.objects.link(target)
    return target


def reject(obj, stack):
    before = capture_modifiers(obj)
    try:
        apply_modifiers(obj, stack)
    except ValueError:
        pass
    else:
        raise AssertionError(f"Bad modifier packet accepted: {stack}")
    assert capture_modifiers(obj) == before


def families(obj):
    target = linked("Target", obj.data.copy())
    origin = linked("Origin")
    curve = linked("Guide", bpy.data.curves.new("Guide", "CURVE"))
    cage = linked("Cage", bpy.data.lattices.new("Cage"))
    texture = bpy.data.textures.new("Noise", type="CLOUDS")
    props = {
        "BEVEL": dict(width=0.25, segments=3),
        "MIRROR": dict(use_axis=[True, False, True], mirror_object=origin),
        "SOLIDIFY": dict(thickness=0.125, use_flip_normals=True),
        "SUBSURF": dict(levels=2, render_levels=3),
        "ARRAY": dict(count=3, use_object_offset=True, offset_object=origin, start_cap=target),
        "SMOOTH": dict(iterations=2, factor=0.125),
        "DECIMATE": dict(ratio=0.875, delimit={"UV", "SEAM"}),
        "TRIANGULATE": dict(min_vertices=5),
        "WEIGHTED_NORMAL": dict(weight=25),
        "LATTICE": dict(object=cage, strength=0.375),
        "BOOLEAN": dict(object=target, operation="UNION"),
        "CURVE": dict(object=curve, deform_axis="NEG_Z"),
        "SHRINKWRAP": dict(target=target, offset=0.125, wrap_method="PROJECT", use_project_z=True),
        "SIMPLE_DEFORM": dict(deform_method="BEND", origin=origin, factor=0.5, limits=[0.25, 0.75]),
        "CAST": dict(cast_type="CUBOID", factor=0.625, object=origin),
        "DISPLACE": dict(texture=texture, strength=0.25, texture_coords="OBJECT", texture_coords_object=origin),
        "WELD": dict(mode="CONNECTED", merge_threshold=0.125),
        "WIREFRAME": dict(thickness=0.125, use_boundary=True),
        "SCREW": dict(object=origin, steps=6, screw_offset=0.25),
        "MASK": dict(invert_vertex_group=True, threshold=0.75),
        "CORRECTIVE_SMOOTH": dict(factor=0.25),
        "LAPLACIANSMOOTH": dict(lambda_factor=0.125, use_x=False),
        "BUILD": dict(frame_start=5, frame_duration=12),
        "WARP": dict(object_from=origin, object_to=target, strength=0.5),
        "WAVE": dict(speed=0.25, start_position_object=origin),
        "UV_WARP": dict(object_from=origin, object_to=target, rotation=0.5),
        "NORMAL_EDIT": dict(target=origin, mix_factor=0.25),
        "VERTEX_WEIGHT_EDIT": dict(vertex_group="Root", use_add=True),
        "VERTEX_WEIGHT_MIX": dict(vertex_group_a="Root", mask_texture=texture),
        "VERTEX_WEIGHT_PROXIMITY": dict(vertex_group="Root", target=origin),
    }
    assert set(props) == set(MODIFIERS)
    obj.vertex_groups.new(name="Root")
    for kind, values in props.items():
        mod = obj.modifiers.new(kind.title(), kind)
        mod.show_viewport = False
        for key, value in values.items():
            setattr(mod, key, value)
        state = wire(capture_modifiers(obj))
        assert values.keys() <= state[0]["props"].keys(), kind
        obj.modifiers.clear()
        apply_modifiers(obj, state)
        assert capture_modifiers(obj) == state, kind
        for key, value in values.items():
            actual = getattr(obj.modifiers[0], key)
            if isinstance(value, list):
                actual = list(actual)
            assert actual == value, (kind, key, actual, value)
        apply_modifiers(obj, [])
        assert not obj.modifiers
    return cage


def evaluated_x(obj):
    bpy.context.view_layer.update()
    return obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.vertices[0].co.x


def deform(obj, cage):
    cage.scale = (3, 3, 3)
    start = evaluated_x(obj)
    mod = obj.modifiers.new("Cage deform", "LATTICE")
    mod.object = cage
    mod.strength = 0.5
    stack = wire(capture_modifiers(obj))
    obj.modifiers.clear()
    apply_modifiers(obj, stack)
    assert obj.modifiers[0].object == cage
    # The modifier can arrive before the cage's control points.
    for point in cage.data.points:
        point.co_deform.x += 0.125
    moved = evaluated_x(obj)
    assert abs(moved - start - 0.1875) < 1e-5, (start, moved)
    obj.modifiers.clear()
    apply_modifiers(obj, stack)
    assert abs(evaluated_x(obj) - moved) < 1e-5
    for bad in ["missing", "Origin", obj.name, 42]:
        invalid = wire(stack)
        invalid[0]["props"]["object"] = bad
        reject(obj, [{"name": "First", "kind": "BEVEL", "props": {}}] + invalid)
    for field, value in [("strength", float("nan")), ("filepath", "file"), ("show_render", 1)]:
        invalid = wire(stack)
        invalid[0]["props"][field] = value
        reject(obj, invalid)
    stack[0]["props"]["object"] = None
    apply_modifiers(obj, stack)
    assert obj.modifiers[0].object is None
    obj.modifiers.clear()


def mixed_stack(obj):
    bevel = obj.modifiers.new("Edges", "BEVEL")
    rig = obj.modifiers.new("Armature", "ARMATURE")
    rig.use_deform_preserve_volume = True
    array = obj.modifiers.new("To length", "ARRAY")
    array.fit_type = "FIT_LENGTH"
    array.fit_length = 1.5
    obj.modifiers.new("Coat", "SOLIDIFY")
    stack = wire(capture_modifiers(obj))
    assert "props" not in stack[1] and "props" not in stack[2]
    stack[0]["props"]["width"] = 0.125
    stack[0], stack[3] = stack[3], stack[0]
    apply_modifiers(obj, stack)
    assert capture_modifiers(obj) == stack
    assert bevel.width == 0.125
    # A peer without our local modifiers can reorder its own shared entries.
    smooth = {"name": "Smooth", "kind": "SMOOTH", "props": {}}
    apply_modifiers(obj, [stack[3], smooth, stack[0]])
    assert list(obj.modifiers.keys()) == ["Edges", "Armature", "To length", "Smooth", "Coat"]
    reject(obj, [{"name": rig.name, "kind": "BEVEL", "props": {}}])
    reject(obj, [{"name": "Too many", "kind": "ARRAY", "props": {"count": 100000}}])
    reject(obj, [{"name": "Bad", "kind": "MIRROR", "props": {"use_axis": [True]}}])
    apply_modifiers(obj, [])
    assert list(obj.modifiers) == [rig, array]
    assert rig.use_deform_preserve_volume and array.fit_length == 1.5
    obj.modifiers.clear()


def compatible_solver(obj):
    mod = obj.modifiers.new("Cut", "BOOLEAN")
    state = wire(capture_modifiers(obj))
    for alias in ("FAST", "FLOAT"):
        state[0]["props"]["solver"] = alias
        apply_modifiers(obj, state)
        assert mod.solver in {"FLOAT", "FAST"}
    obj.modifiers.clear()


def node_inputs(obj):
    group = bpy.data.node_groups.new("Shared group", "GeometryNodeTree")
    inputs = {}
    for kind, value in [("Float", 0.25), ("Int", 7), ("Bool", True), ("Vector", [0.25, 0.5, 1.0]),
                        ("Color", [1.0, 0.5, 0.25, 1.0]), ("Rotation", [0.25, 0.0, 0.0])]:
        socket = group.interface.new_socket(name=kind, in_out="INPUT", socket_type="NodeSocket" + kind)
        inputs[socket.identifier] = value
    group.interface.new_socket(name="Private", in_out="INPUT", socket_type="NodeSocketString")
    group.interface.new_socket(name="Mesh", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    nodes = obj.modifiers.new("Geometry", "NODES")
    nodes.show_viewport = False
    nodes.node_group = group
    state = wire(capture_modifiers(obj))
    assert state[0]["inputs"].keys() == inputs.keys()
    state[0]["inputs"] = inputs
    apply_modifiers(obj, state)
    assert capture_modifiers(obj) == state
    invalid = wire(state)
    invalid[0]["inputs"][next(iter(inputs))] = "invalid"
    reject(obj, invalid)
    invalid[0]["group"] = "Unrelated group"
    apply_modifiers(obj, invalid)
    assert capture_modifiers(obj) == state
    apply_modifiers(obj, [])
    assert nodes.node_group == group
    obj.modifiers.clear()


cube = bpy.data.objects["Cube"]
deform(cube, families(cube))
mixed_stack(cube)
compatible_solver(cube)
node_inputs(cube)
print(f"Passed {len(MODIFIERS)} modifier families, evaluated Lattice, mixed stack and Geometry Nodes inputs")
