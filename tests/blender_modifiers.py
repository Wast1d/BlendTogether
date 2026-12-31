# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless tests for mesh modifier replication and untouched local modifiers."""

import json
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Matrix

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
        "EDGE_SPLIT": dict(split_angle=0.25, use_edge_sharp=False),
        "HOOK": dict(object=origin, center=[0.25, 0.5, 0.75], strength=0.875, vertex_group="Root"),
        "UV_PROJECT": dict(uv_layer="UVMap", aspect_x=1.5, scale_y=0.5, projector_count=3),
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


def evaluated(obj):
    bpy.context.view_layer.update()
    data = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    return (np.asarray([tuple(v.co) for v in data.vertices]),
            np.asarray([tuple(uv.vector) for uv in data.uv_layers["UVMap"].uv]))


def bindings(obj):
    origin = bpy.data.objects["Origin"]
    camera = bpy.data.objects["Camera"]
    base, uv = evaluated(obj)
    hook = obj.modifiers.new("Handles", "HOOK")
    hook.object = origin
    hook.center = (0.25, 0.5, 0.75)
    hook.vertex_indices_set([7, 0, 3])
    hook.matrix_inverse = Matrix.Translation((0.25, -0.75, 0.5))
    origin.location = (1, 0, 0)
    expected = base.copy()
    expected[[0, 3, 7]] += (1.25, -0.75, 0.5)
    assert np.allclose(evaluated(obj)[0], expected)
    project = obj.modifiers.new("Project", "UV_PROJECT")
    project.uv_layer = "UVMap"
    project.projector_count = 3
    project.projectors[0].object = camera
    project.projectors[2].object = origin
    project.aspect_y = 1.5
    split = obj.modifiers.new("Split", "EDGE_SPLIT")
    split.split_angle = 0.125
    coords, projected = evaluated(obj)
    assert len(coords) == 24 and not np.allclose(uv, projected)
    stack = wire(capture_modifiers(obj))
    assert stack[0]["props"]["vertex_indices"] == [0, 3, 7]
    assert stack[1]["props"]["projectors"] == ["Camera", None, "Origin"]
    obj.modifiers.clear()
    apply_modifiers(obj, stack)
    assert capture_modifiers(obj) == stack
    actual, mapped = evaluated(obj)
    assert np.allclose(actual, coords) and np.allclose(mapped, projected)

    # Rebinding the object normally resets Blender's stored Hook transform.
    revised = wire(stack)
    revised[0]["props"].update(object="Camera", vertex_indices=[1, 2])
    revised[1]["props"].update(projector_count=1, projectors=["Origin"])
    apply_modifiers(obj, revised)
    assert capture_modifiers(obj) == revised
    apply_modifiers(obj, stack)
    assert capture_modifiers(obj) == stack
    assert np.allclose(evaluated(obj)[1], projected)
    for index, key, bad in [
            (0, "object", obj.name), (0, "object", "missing"),
            (0, "vertex_indices", [-1]), (0, "vertex_indices", [8]),
            (0, "vertex_indices", [1, 1]), (0, "vertex_indices", [2, 1]),
            (0, "vertex_indices", [True]), (0, "vertex_indices", [0.5]),
            (0, "matrix_inverse", [[0.0] * 4] * 3),
            (0, "matrix_inverse", [[float("nan")] * 4] * 4),
            (1, "projectors", [None]), (1, "projectors", [None, "missing", None]),
            (1, "projectors", [None, obj.name, None]), (1, "projector_count", 11),
            (2, "split_angle", -1.0)]:
        invalid = wire(stack)
        invalid[index]["props"][key] = bad
        invalid[0]["props"]["strength"] = 0.875
        reject(obj, invalid)

    group = {"name": "Handles", "kind": "HOOK", "props": dict(stack[0]["props"])}
    group["props"].update(vertex_group="Root", vertex_indices=[])
    obj.vertex_groups["Root"].add([2, 5], 0.5, "REPLACE")
    apply_modifiers(obj, [group])
    expected = base.copy()
    expected[[2, 5]] += (0.625, -0.375, 0.25)
    assert np.allclose(evaluated(obj)[0], expected)
    # A custom falloff remains a local stack anchor.
    hook = obj.modifiers["Handles"]
    hook.falloff_type = "CURVE"
    assert "props" not in capture_modifiers(obj)[0]
    reject(obj, [group])
    apply_modifiers(obj, [])
    assert list(obj.modifiers) == [hook]
    obj.modifiers.clear()
    print("Hook bindings, UV projectors and split geometry passed")


def indexed_cage():
    data = bpy.data.meshes.new("Dense cage")
    obj = linked("Dense handles", data)
    data.vertices.add(250_001)
    data.update()
    hook = obj.modifiers.new("Dense hook", "HOOK")
    hook.show_viewport = False
    hook.vertex_indices_set(list(range(250_001)))
    assert "props" not in capture_modifiers(obj)[0]
    hook.vertex_indices_set(list(range(250_000)))
    stack = wire(capture_modifiers(obj))
    obj.modifiers.clear()
    apply_modifiers(obj, stack)
    assert capture_modifiers(obj) == stack
    reject(obj, [dict(stack[0], props=dict(stack[0]["props"], vertex_indices=list(range(250_001))))])
    data.clear_geometry()
    assert "props" not in capture_modifiers(obj)[0]
    reject(obj, stack)
    data.vertices.add(4)
    data.update()
    stack[0]["props"]["vertex_indices"] = [0, 3]
    apply_modifiers(obj, stack)
    assert capture_modifiers(obj) == stack
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(data)
    print("Dense Hook, stale indices and membership recovery passed")


def reordered_hook(obj):
    hook = obj.modifiers.new("Sort", "HOOK")
    hook.vertex_indices_set([2, 4, 5, 7])
    original = {tuple(obj.data.vertices[i].co) for i in hook.vertex_indices}
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    assert bpy.ops.mesh.sort_elements(type="REVERSE", elements={"VERT"}) == {"FINISHED"}
    assert "props" not in capture_modifiers(obj)[0]
    bpy.ops.object.mode_set(mode="OBJECT")
    stack = wire(capture_modifiers(obj))
    obj.modifiers.clear()
    apply_modifiers(obj, stack)
    assert {tuple(obj.data.vertices[i].co) for i in obj.modifiers[0].vertex_indices} == original
    obj.modifiers.clear()
    print("Hook membership survived native vertex renumbering")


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
bindings(cube)
indexed_cage()
mixed_stack(cube)
compatible_solver(cube)
node_inputs(cube)
reordered_hook(cube)
print(f"Passed {len(MODIFIERS)} modifier families, evaluated Lattice, mixed stack and Geometry Nodes inputs")
