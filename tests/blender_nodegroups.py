# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct groups from JSON without a preinstalled interface or modifier."""

import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import modifiers, nodegroups, shaders


def wire(value):
    return json.loads(json.dumps(value, sort_keys=True, allow_nan=False))


def install(states):
    failures = {}
    rows = [("group/" + name, name, wire(state)) for name, state in states.items()]
    nodegroups.apply_all(rows, failures)
    assert not failures, failures
    for name, state in states.items():
        actual = nodegroups.capture(bpy.data.node_groups[name])
        diff = [(k, state.get(k), actual.get(k)) for k in state.keys() | actual.keys()
                if state.get(k) != actual.get(k)]
        assert not diff, (name, diff[:6])


def count(obj):
    bpy.context.view_layer.update()
    return len(obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.vertices)


def socket(tree, name, typ="Float", direction="INPUT"):
    return tree.interface.new_socket(name=name, in_out=direction, socket_type="NodeSocket" + typ)


def geometry():
    cube = bpy.data.objects["Cube"]
    mat = cube.active_material
    group = bpy.data.node_groups.new("Live Geometry", "GeometryNodeTree")
    socket(group, "Geometry", "Geometry")
    radius = socket(group, "Radius")
    radius.default_value = 1.5
    radius.min_value, radius.max_value = 0.1, 10.0
    radius.description = "Uniform radius"
    socket(group, "Geometry", "Geometry", "OUTPUT")
    inputs = group.nodes.new("NodeGroupInput")
    ico = group.nodes.new("GeometryNodeMeshIcoSphere")
    ico.inputs["Subdivisions"].default_value = 2
    coat = group.nodes.new("GeometryNodeSetMaterial")
    coat.inputs["Material"].default_value = mat
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(inputs.outputs["Radius"], ico.inputs["Radius"])
    group.links.new(ico.outputs["Mesh"], coat.inputs["Geometry"])
    group.links.new(coat.outputs[0], output.inputs[0])
    mod = cube.modifiers.new("Demo", "NODES")
    mod.node_group = group
    settings = wire(modifiers.capture_modifiers(cube))
    assert "node_flags" in settings[0]
    key = next(iter(settings[0]["inputs"]))
    settings[0]["inputs"][key] = 2.5
    modifiers.apply_modifiers(cube, settings)
    assert count(cube) == 42
    groups, materials = {}, {}
    nodegroups.collect(cube, groups, materials)
    assert groups[group.name] == group and materials[mat.name] == mat
    states = {name: wire(nodegroups.capture(tree)) for name, tree in groups.items()}
    cube.modifiers.clear()
    bpy.data.node_groups.remove(group)
    install(states)
    modifiers.apply_modifiers(cube, settings)
    assert wire(modifiers.capture_modifiers(cube)) == settings
    assert count(cube) == 42
    mesh = cube.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
    assert abs(mesh.vertices[0].co.length - 2.5) < 0.001
    assert mesh.materials[mesh.polygons[0].material_index].original == mat
    # In-place default and link edits keep the node and modifier alive.
    replica = cube.modifiers["Demo"]
    group = replica.node_group
    ico = group.nodes["Ico Sphere"]
    addr = ico.as_pointer()
    before = states[group.name]
    before[shaders._prefix(ico.name) + "i/Subdivisions"] = 3
    install(states)
    assert count(cube) == 162
    assert group.nodes["Ico Sphere"].as_pointer() == addr
    # Reject an unsupported importer before changing the local graph.
    for field, value in (("node/Bad", "GeometryNodeImportOBJ"),
                         ("node/" + "x" * 100, "GeometryNodeMeshCube"),
                         (shaders._prefix(ico.name) + "link/Radius", ["Unknown", "Missing", False]),
                         (shaders._prefix(ico.name) + "i/Subdivisions", 100000)):
        invalid = {**before, field: value}
        failures = {}
        nodegroups.apply_all([("group/Live Geometry", group.name, invalid)], failures)
        assert failures and nodegroups.capture(group) == before
    modifiers.apply_modifiers(cube, [])
    assert not cube.modifiers and count(cube) == 8


def nested_geometry():
    inner = bpy.data.node_groups.new("Inner", "GeometryNodeTree")
    socket(inner, "Geometry", "Geometry", "OUTPUT")
    ico = inner.nodes.new("GeometryNodeMeshIcoSphere")
    target = inner.nodes.new("NodeGroupOutput")
    inner.links.new(ico.outputs[0], target.inputs[0])
    group = bpy.data.node_groups.new("Outer", "GeometryNodeTree")
    socket(group, "Geometry", "Geometry", "OUTPUT")
    src = group.nodes.new("GeometryNodeGroup")
    src.node_tree = inner
    result = group.nodes.new("NodeGroupOutput")
    join = group.nodes.new("GeometryNodeJoinGeometry")
    other = group.nodes.new("GeometryNodeMeshCube")
    group.links.new(src.outputs[0], join.inputs[0])
    group.links.new(other.outputs[0], join.inputs[0])
    group.links.new(join.outputs[0], result.inputs[0])
    states = {tree.name: wire(nodegroups.capture(tree)) for tree in (group, inner)}
    bpy.data.node_groups.remove(group)
    bpy.data.node_groups.remove(inner)
    install(states)
    cube = bpy.data.objects["Cube"]
    cube.modifiers.new("Nested", "NODES").node_group = bpy.data.node_groups["Outer"]
    assert count(cube) == 20
    groups = {}
    nodegroups.collect(cube, groups, {})
    assert set(groups) == set(states)
    cube.modifiers.clear()


def shader():
    material = bpy.data.objects["Cube"].active_material
    group = bpy.data.node_groups.new("Surface", "ShaderNodeTree")
    # Leave an intentional identifier gap and create inputs before outputs.
    group.interface.remove(socket(group, "Discard"))
    socket(group, "Gain").default_value = 0.375
    socket(group, "Value", direction="OUTPUT")
    inputs = group.nodes.new("NodeGroupInput")
    outputs = group.nodes.new("NodeGroupOutput")
    group.links.new(inputs.outputs[0], outputs.inputs[0])
    graph = material.node_tree
    node = graph.nodes.new("ShaderNodeGroup")
    node.name = "Gain"
    node.node_tree = group
    node.inputs[0].default_value = 0.25
    graph.links.new(node.outputs[0], graph.nodes["Principled BSDF"].inputs["Roughness"])
    state = wire(shaders.capture(material))
    states = {group.name: wire(nodegroups.capture(group))}
    graph.nodes.remove(node)
    bpy.data.node_groups.remove(group)
    install(states)
    shaders.apply(material, state)
    assert wire(shaders.capture(material)) == state
    node = graph.nodes["Gain"]
    assert node.inputs[0].default_value == 0.25
    assert node.outputs[0].links[0].to_socket.name == "Roughness"
    group = node.node_tree
    addr = node.inputs[0].identifier
    states["Surface"]["layout"][1][1][0] = "Strength"
    install(states)
    assert node.inputs[0].name == "Strength" and node.inputs[0].identifier == addr
    assert node.outputs[0].is_linked
    # Unsupported local interfaces must not be discarded by an incoming graph.
    group.interface.new_panel("Local panel")
    failures = {}
    nodegroups.apply_all([("group/Surface", group.name, states["Surface"])], failures)
    assert failures and any(s.item_type == "PANEL" for s in group.interface.items_tree)


def failed_replay():
    cube = bpy.data.objects["Cube"]
    group = bpy.data.node_groups.new("Keep graph", "GeometryNodeTree")
    socket(group, "Mesh", "Geometry", "OUTPUT")
    socket(group, "Radius")
    ico = group.nodes.new("GeometryNodeMeshIcoSphere")
    join = group.nodes.new("GeometryNodeJoinGeometry")
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(ico.outputs[0], join.inputs[0])
    group.links.new(join.outputs[0], output.inputs[0])
    cube.modifiers.new("Remote", "NODES").node_group = group
    settings = wire(modifiers.capture_modifiers(cube))
    cube.modifiers.clear()
    local = cube.modifiers.new("Keep modifier", "BEVEL")
    for inputs in ({"@1": "invalid"}, {"@44": 2.0}):
        invalid = wire(settings)
        invalid[0]["inputs"] = inputs
        try:
            modifiers.apply_modifiers(cube, invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid modifier input table was accepted")
        assert list(cube.modifiers) == [local]
    cube.modifiers.clear()

    # Each invalid proposal would delete the local cube, rename a socket,
    # then fail when realizing a link. No live nodes may change or disappear.
    proposed = wire(nodegroups.capture(group))
    proposed["layout"][1][1][0] = "Changed"
    keep = group.nodes.new("GeometryNodeMeshCube")
    original = wire(nodegroups.capture(group))
    names = set(bpy.data.node_groups.keys())
    for node in (join, output):
        invalid = wire(proposed)
        key = next(k for k in invalid if k.startswith(shaders._prefix(node.name) + "link/"))
        if node == join:
            invalid[key][0][1] = "Unknown"
        else:
            invalid[key][1] = "Unknown"
        failures = {}
        nodegroups.apply_all([("group/Keep graph", group.name, invalid)], failures)
        assert failures and set(bpy.data.node_groups.keys()) == names
        assert wire(nodegroups.capture(group)) == original and group.nodes.get(keep.name) == keep
    install({group.name: proposed})
    assert set(bpy.data.node_groups.keys()) == names


def override_material():
    cube = bpy.data.objects["Cube"]
    mat = bpy.data.materials.new("Override")
    owner = bpy.data.node_groups.new("Coatings", "GeometryNodeTree")
    socket(owner, "Geometry", "Geometry")
    socket(owner, "Paint", "Material")
    socket(owner, "Geometry", "Geometry", "OUTPUT")
    mod = cube.modifiers.new("Paint", "NODES")
    mod.show_viewport = False
    mod.node_group = owner
    settings = wire(modifiers.capture_modifiers(cube))
    key = next(iter(settings[0]["inputs"]))
    settings[0]["inputs"][key] = mat.name
    modifiers.apply_modifiers(cube, settings)
    assert modifiers.capture_modifiers(cube) == settings
    groups, materials = {}, {}
    nodegroups.collect(cube, groups, materials)
    assert materials[mat.name] == mat
    cube.modifiers.clear()
    modifiers.apply_modifiers(cube, settings)
    assert modifiers.capture_modifiers(cube) == settings
    cube.modifiers.clear()


def builtin_nodes():
    # Keep unsupported plug-in nodes and file readers outside the allowlist.
    graph = bpy.data.node_groups.new("Geometry library", "GeometryNodeTree")
    for kind in sorted(shaders._GEOMETRY):
        if hasattr(bpy.types, kind):
            graph.nodes.new(kind)
    assert len(graph.nodes) >= 180
    state = wire(nodegroups.capture(graph))
    install({"Geometry replica": state})
    print("Default node roundtrip", len(graph.nodes))


assert bpy.app.background and not bpy.data.filepath
geometry()
nested_geometry()
shader()
failed_replay()
override_material()
builtin_nodes()
print("Recreated native shader groups, nested geometry graphs and modifiers")
