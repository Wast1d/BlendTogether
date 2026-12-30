"""Run in Blender with --background --factory-startup --python-exit-code 1."""

import json
import sys
from pathlib import Path

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import shaders  # noqa: E402


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False, sort_keys=True))


def assert_equal(expected, actual):
    difference = [(k, expected.get(k), actual.get(k))
                  for k in expected.keys() | actual.keys() if expected.get(k) != actual.get(k)]
    assert not difference, difference[:10]


def roundtrip(material, target):
    state = wire(shaders.capture(material))
    shaders.apply(target, state)
    assert_equal(state, shaders.capture(target))


def material_graph():
    material = bpy.data.materials.new("Stone")
    target = bpy.data.materials.new("Stone replica")
    material.diffuse_color = (0.25, 0.3, 0.2, 1)
    if bpy.app.version < (5, 0, 0):
        roundtrip(material, target)
        material.use_nodes = True
    tree = material.node_tree
    nodes = tree.nodes
    surface = nodes.get("Principled BSDF")
    surface.inputs["Metallic"].default_value = 0.75
    frame = nodes.new("NodeFrame")
    frame.name = "Frame/🌍/parent"
    frame.label = "Texture"
    frame.location = (43, 210)
    frame.shrink = False
    frame.height = 230
    outer = nodes.new("NodeFrame")
    frame.parent = outer
    noise = nodes.new("ShaderNodeTexNoise")
    noise.parent = frame
    noise.location = (-175, -3)
    noise.noise_dimensions = "4D"
    noise.inputs["W"].default_value = 31.0
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.name = "A/link/B"
    ramp.color_ramp.interpolation = "CONSTANT"
    ramp.color_ramp.elements.new(0.35).color = (0.4, 0.21, 0.07, 0.7)
    ramp.color_ramp.elements.new(0.35).color = (0.75, 0.71, 0.02, 0.4)
    curve = nodes.new("ShaderNodeRGBCurve")
    curve.mapping.curves[2].points.new(0.21, 0.63).handle_type = "VECTOR"
    curve.mapping.update()
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = bpy.data.images.new("Local only", width=16, height=16)
    tex.image_user.frame_offset = 12
    tex.interpolation = "Closest"
    coord = nodes.new("ShaderNodeTexCoord")
    coord.object = bpy.data.objects["Cube"]
    number = nodes.new("ShaderNodeValue")
    number.outputs[0].default_value = -43
    reroute = nodes.new("NodeReroute")
    tree.links.new(coord.outputs["Object"], noise.inputs["Vector"])
    tree.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
    tree.links.new(ramp.outputs[0], reroute.inputs[0])
    tree.links.new(reroute.outputs[0], curve.inputs["Color"])
    tree.links.new(curve.outputs[0], surface.inputs["Base Color"])
    tree.links.new(number.outputs[0], surface.inputs["Roughness"]).is_muted = True
    roundtrip(material, target)

    # Concurrent edits to different inputs on the very same node.
    base = shaders.capture(material)
    remote_surface = target.node_tree.nodes[surface.name]
    remote_surface.select = True
    address = remote_surface.as_pointer()
    surface.inputs["IOR"].default_value = 1.8
    remote_surface.inputs["Metallic"].default_value = 0.9
    changes = [{k: v for k, v in shaders.capture(m).items() if base.get(k) != v}
               for m in (material, target)]
    assert len(changes[0]) == len(changes[1]) == 1
    assert changes[0].keys().isdisjoint(changes[1])
    merged = base | changes[0] | changes[1]
    shaders.apply(material, merged)
    shaders.apply(target, merged)
    assert_equal(merged, shaders.capture(material))
    assert_equal(merged, shaders.capture(target))
    assert remote_surface.as_pointer() == address and remote_surface.select

    # Delete one node, move another, replace a link and shrink the ramp.
    nodes.remove(number)
    noise.name = "Noise/renamed"
    noise.parent = None
    frame.parent = None
    outer.parent = frame
    noise.location = (170, 12)
    tree.links.new(tex.outputs["Color"], surface.inputs["Base Color"])
    ramp.color_ramp.elements.remove(ramp.color_ramp.elements[1])
    curve.mapping.curves[2].points.remove(curve.mapping.curves[2].points[1])
    curve.mapping.update()
    roundtrip(material, target)
    roundtrip(material, target)

    # Untrusted names cannot be used to address arbitrary RNA properties.
    state = shaders.capture(material)
    state["node/Script"] = "ShaderNodeScript"
    state["node/Evil"] = "GeometryNodeInputPosition"
    state["name"] = "should not change"
    state[shaders._prefix(tex.name) + "filepath"] = "//untrusted"
    state[shaders._prefix(tex.name) + "image"] = "unknown"
    state[shaders._prefix(ramp.name) + "ramp"] = [[0.35, [0.2]], [1, False]]
    state[shaders._prefix(curve.name) + "curves"] = ["invalid"]
    shaders.apply(target, state)
    assert target.name == "Stone replica"
    assert not target.node_tree.nodes.get("Script")
    assert not target.node_tree.nodes.get("Evil")
    assert target.node_tree.nodes[tex.name].image == tex.image
    assert_equal(shaders.capture(material), shaders.capture(target))


def group_graph():
    group = bpy.data.node_groups.new("Surface", "ShaderNodeTree")
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(name="Roughness", in_out=direction, socket_type="NodeSocketFloat")
    target = group.copy()
    src = group.nodes.new("NodeGroupInput")
    dst = group.nodes.new("NodeGroupOutput")
    math = group.nodes.new("ShaderNodeMath")
    math.operation = "MULTIPLY"
    math.inputs[1].default_value = 2.0
    group.links.new(src.outputs[0], math.inputs[0])
    group.links.new(math.outputs[0], dst.inputs[0])
    state = wire(shaders.capture_tree(group))
    shaders.apply_tree(target, state)
    assert_equal(state, shaders.capture_tree(target))

    mat = bpy.data.materials.new("Group user")
    if bpy.app.version < (5, 0, 0):
        mat.use_nodes = True
    instance = mat.node_tree.nodes.new("ShaderNodeGroup")
    instance.node_tree = group
    instance.inputs[0].default_value = 0.15
    mat.node_tree.links.new(instance.outputs[0], mat.node_tree.nodes["Principled BSDF"].inputs["Roughness"])
    roundtrip(mat, bpy.data.materials.new("Replica"))

    recursive = group.nodes.new("ShaderNodeGroup")
    state = shaders.capture_tree(group)
    state[shaders._prefix(recursive.name) + "node_tree"] = group.name
    shaders.apply_tree(group, state)
    assert recursive.node_tree is None


def builtin_graph():
    material = bpy.data.materials.new("All nodes")
    if bpy.app.version < (5, 0, 0):
        material.use_nodes = True
    for kind in sorted(shaders._TYPES):
        if hasattr(bpy.types, kind):
            material.node_tree.nodes.new(kind)
    roundtrip(material, bpy.data.materials.new("All nodes replica"))


if __name__ == "__main__":
    material_graph()
    group_graph()
    builtin_graph()
    print("Shader Editor tests passed")
