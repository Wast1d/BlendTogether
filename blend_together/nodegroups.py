# SPDX-License-Identifier: GPL-3.0-or-later
"""Data-only shader and geometry group transfer. Apply children before users."""

import math

import bpy

from . import shaders

_TREES = {"ShaderNodeTree": shaders._TYPES, "GeometryNodeTree": shaders._GEOMETRY}
_SCALARS = {"NodeSocketBool", "NodeSocketInt", "NodeSocketFloat"}
_VECTORS = {"NodeSocketColor": 4, "NodeSocketVector": 3, "NodeSocketRotation": 3}
_REFS = {"NodeSocketObject": "objects", "NodeSocketImage": "images",
         "NodeSocketMaterial": "materials", "NodeSocketCollection": "collections"}
_SOCKETS = _SCALARS | _VECTORS.keys() | _REFS.keys() | {"NodeSocketGeometry", "NodeSocketShader"}
_FLAGS = ("hide_value", "hide_in_modifier", "force_non_field")
_OPTIONS = ("description", "subtype", "min_value", "max_value", *_FLAGS, "default_input", "default_value")
_ERRORS = (ValueError, KeyError, TypeError, RuntimeError, OverflowError, AttributeError, IndexError)

# Bound direct generator settings; connected fields are evaluated by Blender.
_LIMITS = {
    "GeometryNodeMeshIcoSphere": {"Subdivisions": 6},
    "GeometryNodeMeshGrid": {"Vertices X": 512, "Vertices Y": 512},
    "GeometryNodeMeshCube": {"Vertices X": 128, "Vertices Y": 128, "Vertices Z": 128},
    "GeometryNodeMeshUVSphere": {"Segments": 512, "Rings": 512},
    "GeometryNodeMeshCircle": {"Vertices": 8192},
    "GeometryNodeMeshLine": {"Count": 100000},
    "GeometryNodeSubdivideMesh": {"Level": 4},
    "GeometryNodeSubdivisionSurface": {"Level": 4},
    "GeometryNodeDuplicateElements": {"Amount": 128},
    "GeometryNodePoints": {"Count": 100000},
}
for _kind in ("GeometryNodeMeshCone", "GeometryNodeMeshCylinder"):
    _LIMITS[_kind] = {"Vertices": 512, "Side Segments": 128, "Fill Segments": 128}


def _local(group):
    return group and not group.library and group.is_editable and not group.override_library


def _check(group):
    allowed = _TREES.get(group.bl_idname)
    if not allowed or not _local(group) or group.is_embedded_data:
        raise ValueError("Group needs a local editable node tree")
    if len(group.nodes) > 1024 or len(group.interface.items_tree) > 128:
        raise ValueError("Group exceeds transfer limits")
    for item in group.interface.items_tree:
        if item.item_type != "SOCKET" or item.socket_type not in _SOCKETS:
            raise ValueError("Unsupported group panel or socket")
    for node in group.nodes:
        if node.bl_idname not in allowed:
            raise ValueError("Unsupported group node " + node.bl_idname)


def can_bind(group):
    """Only create or remove modifiers for ordinary, supported node trees."""
    if not group or group.type != "GEOMETRY":
        return False
    seen, pending = set(), [group]
    try:
        while pending:
            tree = pending.pop()
            if tree.name in seen:
                continue
            seen.add(tree.name)
            _check(tree)
            pending.extend(n.node_tree for n in tree.nodes
                           if n.bl_idname == "GeometryNodeGroup" and n.node_tree)
    except ValueError:
        return False
    return any(s.in_out == "OUTPUT" and s.socket_type == "NodeSocketGeometry"
               for s in group.interface.items_tree)


def collect(obj, groups, materials):
    """Find nested local geometry groups and their material dependencies."""
    def material(value):
        if isinstance(value, bpy.types.Material) and _local(value):
            materials[value.name] = value

    def visit(group):
        if not _local(group) or group.type != "GEOMETRY" or group.name in groups:
            return
        groups[group.name] = group
        for item in group.interface.items_tree:
            if item.item_type == "SOCKET" and item.socket_type == "NodeSocketMaterial":
                material(item.default_value)
        for node in group.nodes:
            if node.bl_idname == "GeometryNodeGroup":
                visit(node.node_tree)
            elif node.bl_idname == "GeometryNodeInputMaterial":
                material(node.material)
            for socket in node.inputs:
                if socket.type == "MATERIAL" and hasattr(socket, "default_value"):
                    material(socket.default_value)

    for modifier in obj.modifiers:
        if modifier.type == "NODES" and modifier.node_group:
            visit(modifier.node_group)
            # Material inputs overridden on a modifier may never appear on
            # the group's sockets or in the base object's material slots.
            props = getattr(modifier, "properties", None)
            for socket in modifier.node_group.interface.items_tree:
                if (socket.item_type != "SOCKET" or socket.in_out != "INPUT" or
                        socket.socket_type != "NodeSocketMaterial"):
                    continue
                if props is not None and hasattr(props, "inputs"):
                    entry = getattr(props.inputs, socket.identifier, None)
                    material(getattr(entry, "value", None))
                else:
                    material(modifier.get(socket.identifier))


def _layout(group):
    sockets = []
    for item in group.interface.items_tree:
        opts = {}
        for attr in _OPTIONS:
            if not hasattr(item, attr):
                continue
            value = getattr(item, attr)
            if attr == "default_value" and item.socket_type in _REFS:
                value = value.name if value else ""
            opts[attr] = shaders._value(value)
        sockets.append([item.name, item.in_out, item.socket_type, opts])
    return [group.bl_idname, sockets]


def capture(group):
    _check(group)
    state = shaders.capture_tree(group)
    state["layout"] = _layout(group)
    _validate(state)
    return state


def _text(x, limit=255):
    return isinstance(x, str) and "\0" not in x and len(x.encode()) <= limit


def _number(x):
    return type(x) in (float, int) and math.isfinite(x) and abs(x) <= 3.403e38


def _valid_option(kind, attr, val):
    if attr in _FLAGS:
        return type(val) is bool
    if attr in ("description", "subtype", "default_input"):
        return _text(val, 4096)
    if attr in ("min_value", "max_value"):
        return _number(val)
    if attr != "default_value":
        return False
    if kind in _REFS:
        return _text(val)
    if kind in _VECTORS:
        return isinstance(val, list) and len(val) == _VECTORS[kind] and all(map(_number, val))
    if kind == "NodeSocketBool":
        return type(val) is bool
    if kind == "NodeSocketInt":
        return type(val) is int and -(2 ** 31) <= val < 2 ** 31
    return kind == "NodeSocketFloat" and _number(val)


def _suffix(key):
    # A node name may itself contain slashes or the substring "link/".
    length, _, rest = key.partition(":")
    if length.isascii() and length.isdecimal() and len(length) <= 3:
        return rest[int(length):]
    return ""


def _structure(state):
    return {key: value for key, value in state.items()
            if key.startswith("node/") or _suffix(key).startswith(("/link/", "/node_tree"))}


def _validate(state):
    family, sockets = state["layout"]
    if family not in _TREES or not isinstance(sockets, list) or len(sockets) > 128:
        raise ValueError("Invalid group interface")
    tag = "geometry_tree" if family == "GeometryNodeTree" else "shader_tree"
    if state.get(tag) != 1:
        raise ValueError("Incompatible graph")
    inputs_started = False
    for name, direction, kind, opts in sockets:
        # Blender enforces outputs before inputs for unpanelled interfaces.
        if direction == "OUTPUT" and inputs_started:
            raise ValueError("Invalid group socket order")
        inputs_started |= direction == "INPUT"
        if (not _text(name) or direction not in ("INPUT", "OUTPUT") or kind not in _SOCKETS
                or (family == "GeometryNodeTree" and kind == "NodeSocketShader")
                or (family == "ShaderNodeTree" and kind in _REFS.keys() | {"NodeSocketGeometry"})
                or not isinstance(opts, dict)
                or any(not _valid_option(kind, attr, value) for attr, value in opts.items())):
            raise ValueError("Invalid group socket")
    refs = set()
    count = 0
    limit = (bpy.types.Node.bl_rna.properties["name"].length_max or 64) - 1
    for field, kind in state.items():
        if not field.startswith("node/"):
            continue
        name = field[5:]
        count += 1
        if (count > 1024 or not name or not _text(name, limit) or kind not in _TREES[family]
                or not hasattr(bpy.types, kind)):
            raise ValueError("Unsupported group node")
        prefix = shaders._prefix(name)
        for socket, maximum in _LIMITS.get(kind, {}).items():
            value = state.get(prefix + "i/" + socket, 0)
            if not _number(value) or value > maximum:
                raise ValueError(f"{socket} exceeds geometry preview limit")
        if kind in ("GeometryNodeGroup", "ShaderNodeGroup"):
            child = state.get(prefix + "node_tree")
            if child:
                if not _text(child):
                    raise ValueError("Invalid nested group name")
                refs.add(child)
    for key, spec in state.items():
        if not _suffix(key).startswith("/link/"):
            continue
        if not isinstance(spec, list) or not spec or len(spec) > 1024:
            raise ValueError("Invalid group connection")
        for edge in spec if isinstance(spec[0], list) else [spec]:
            if (not isinstance(edge, list) or len(edge) != 3 or not _text(edge[0], limit)
                    or "node/" + edge[0] not in state or not _text(edge[1])
                    or type(edge[2]) is not bool):
                raise ValueError("Invalid group connection")
    return family, refs


def _interface(group, sockets):
    # Leave unchanged sockets intact. Blender maintains external links and
    # local modifier IDs when an interface item is moved or renamed in place.
    api = group.interface
    for pos, (name, direction, kind, options) in enumerate(sockets):
        candidates = [s for s in list(api.items_tree)[pos:]
                      if s.in_out == direction and s.socket_type == kind]
        item = next((s for s in candidates if s.name == name), None)
        if item is None:
            names = {row[0] for row in sockets[pos + 1:] if row[1:3] == [direction, kind]}
            item = next((s for s in candidates if s.name not in names), None)
        if item is None:
            item = api.new_socket(name=name, in_out=direction, socket_type=kind)
        if item.position != pos:
            api.move(item, pos)
        item = api.items_tree[pos]
        if item.in_out != direction or item.socket_type != kind:
            raise ValueError("Incompatible interface order")
        if item.name != name:
            item.name = name
        for attr in _OPTIONS:
            if attr not in options or not hasattr(item, attr):
                continue
            val = options[attr]
            if attr == "default_value" and kind in _REFS:
                ref = getattr(bpy.data, _REFS[kind]).get(val) if val else None
                if (ref or not val) and item.default_value != ref:
                    item.default_value = ref
            else:
                shaders._set(item, attr, val)
    while len(api.items_tree) > len(sockets):
        api.remove(api.items_tree[-1])


def _build(tree, state, change_layout):
    if change_layout:
        _interface(tree, state["layout"][1])
    shaders.apply_tree(tree, state)


def _checked_build(tree, state, change_layout, expected):
    _build(tree, state, change_layout)
    # Native node construction can silently skip a missing socket or an
    # unavailable type. Verify actual links, including multi-input order.
    if _structure(shaders.capture_tree(tree)) != expected:
        raise ValueError("Incompatible node or socket in group")


def apply_all(rows, failures):
    """Apply (topic, name, state) triples in dependency order, preserving orphans."""
    pending = {key: (topic, state) for topic, key, state in rows if state is not None}
    active, done = set(), set()

    def install(name):
        if name in active or len(active) >= 32:
            raise ValueError("Recursive or excessively nested group")
        if name in done or name not in pending:
            return
        topic, state = pending[name]
        active.add(name)
        created = False
        try:
            if not name or not _text(name, (bpy.types.ID.bl_rna.properties["name"].length_max or 64) - 1):
                raise ValueError("Invalid group name")
            family, refs = _validate(state)
            tree = bpy.data.node_groups.get(name)
            if tree:
                _check(tree)
                if tree.bl_idname != family:
                    raise ValueError("Group name collision")
            for ref in refs:
                install(ref)
                child = bpy.data.node_groups.get(ref)
                if not child or child.bl_idname != family or (tree and child.contains_tree(tree)):
                    raise ValueError("Missing or recursive nested group")
            expected = _structure(state)
            if not tree:
                tree = bpy.data.node_groups.new(name, family)
                created = True
                _checked_build(tree, state, True, expected)
            else:
                layout_changed = _layout(tree) != state["layout"]
                if layout_changed or _structure(shaders.capture_tree(tree)) != expected:
                    # Rehearse structural changes on an isolated copy. A
                    # malformed socket must not first remove local nodes or
                    # interface items. Skip the copy for ordinary value edits.
                    scratch = tree.copy()
                    try:
                        _checked_build(scratch, state, layout_changed, expected)
                    finally:
                        bpy.data.node_groups.remove(scratch)
                _build(tree, state, layout_changed)
            done.add(name)
            failures.pop(topic, None)
        except _ERRORS:
            if created and not tree.users:
                bpy.data.node_groups.remove(tree)
            raise
        finally:
            active.discard(name)

    for name, (topic, _) in pending.items():
        try:
            install(name)
        except _ERRORS as exc:
            failures[topic] = str(exc) or "Unsupported node group"
