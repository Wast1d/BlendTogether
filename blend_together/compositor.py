# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene compositing for embedded trees (4.x), groups (5.x) and effect stacks.

The layout is the unit of structural conflict. Each node value and each
destination socket's link otherwise merges independently. No arbitrary node
classes, file outputs, expressions, file loads or named scene lookups.
"""

from graphlib import TopologicalSorter

import bpy

from . import nodegroups, shaders

_TYPES = {"NodeFrame", "NodeReroute", "NodeGroupInput", "NodeGroupOutput"}
_TYPES.update("CompositorNode" + suffix for suffix in """
    AlphaOver AntiAliasing Bilateralblur Blur BokehBlur BokehImage BoxMask
    BrightContrast ChannelMatte ChromaMatte ColorBalance ColorCorrection
    ColorMatte ColorSpill CombineColor CombineXYZ Composite ConvertColorSpace
    ConvertToDisplay CornerPin Crop CurveRGB CurveVec DBlur Defocus Denoise
    Despeckle DiffMatte DilateErode Displace DistanceMatte DoubleEdgeMask
    EllipseMask Exposure Filter Flip Gamma Glare HueCorrect HueSat IDMask Image
    ImageCoordinates Inpaint Invert Keying Kuwahara Lensdist Levels LumaMatte
    MapRange MapUV MapValue Math MixRGB Normal Normalize Pixelate Posterize
    PremulKey RGB RGBToBW RLayers Rotate Scale SceneTime SeparateColor
    SeparateXYZ SetAlpha Split SplitViewer SunBeams Switch Tonemap Transform
    Translate ValToRGB Value VecBlur Viewer Zcombine
""".split())
_TYPES.update("ShaderNode" + suffix for suffix in """
    Blackbody Clamp CombineColor CombineXYZ FloatCurve Gamma MapRange Math Mix
    MixRGB Normal RGB RGBCurve RGBToBW SeparateColor SeparateXYZ ValToRGB Value
    VectorCurve VectorMath VectorRotate
""".split())
_OUTPUTS = {"CompositorNodeValue", "CompositorNodeRGB", "CompositorNodeNormal",
            "ShaderNodeValue", "ShaderNodeRGB", "ShaderNodeNormal"}
_SOCKETS = {"NodeSocketColor", "NodeSocketVector", "NodeSocketFloat", "NodeSocketInt",
            "NodeSocketBool"}
_COMMON = "label location width hide mute use_custom_color color show_options show_preview".split()
# UI shortcuts are editor-local. White points are derived from temperature/tint.
_SKIP = {"ui_shortcut", "input_whitepoint", "output_whitepoint"}
_PROPS = {}
_MAX_NODES = 512
_MAX_FIELDS = 65536


def _properties(node):
    """Use only the built-in type's own numeric and enum controls, plus UI fields."""
    kind = node.bl_idname
    if kind not in _PROPS:
        keys = _COMMON.copy()
        if kind == "NodeFrame":
            keys.append("height")
        for prop in node.bl_rna.properties:
            key = prop.identifier
            if (key in bpy.types.Node.bl_rna.properties or key in _SKIP or prop.is_readonly
                    or "Deprecated" in prop.description
                    or (kind == "CompositorNodeImage" and key in {"layer", "view"})):
                continue
            if prop.type in {"FLOAT", "INT", "BOOLEAN", "ENUM"}:
                keys.append(key)
        _PROPS[kind] = tuple(keys)
    return _PROPS[kind]


def _graphs(scene):
    if hasattr(scene, "compositor_effects"):
        return [(effect, effect.node_group) for effect in scene.compositor_effects]
    if hasattr(scene, "compositing_node_group"):
        group = scene.compositing_node_group
        return [(None, group)] if group else []
    return [(None, scene.node_tree)] if scene.use_nodes and scene.node_tree else []


def images(scene):
    """Image dependencies of a successfully captured graph, keyed for textures."""
    return {node.image.name: node.image
            for _, tree in _graphs(scene) if tree
            for node in tree.nodes
            if node.bl_idname == "CompositorNodeImage" and node.image and not node.image.library}


def _controls(node):
    if node.bl_idname == "NodeReroute":
        return
    for direction, sockets in (("i/", node.inputs), ("o/", node.outputs)):
        if direction == "o/" and node.bl_idname not in _OUTPUTS:
            continue
        for socket in sockets:
            if socket.bl_idname == "NodeSocketVirtual" or not hasattr(socket, "default_value"):
                continue
            if socket.type not in {"VALUE", "RGBA", "VECTOR", "INT", "BOOLEAN", "MENU", "ROTATION"}:
                raise ValueError("Unsupported compositor socket " + socket.type)
            yield direction + shaders._sid(socket), socket


def _snapshot(tree, scene):
    if (not nodegroups._local(tree) or tree.type != "COMPOSITING" or tree.animation_data
            or len(tree.nodes) > _MAX_NODES or len(tree.interface.items_tree) > 64):
        raise ValueError("Unavailable, animated or oversized compositor")
    # The 5.0-5.2 native creation operator can retain a spare user count.
    # Check actual owners before refusing an otherwise ordinary graph.
    if (not tree.is_embedded_data and tree.users - int(tree.use_fake_user) > 1
            and (scene.user_of_id(tree) != 1 or bpy.data.user_map(subset={tree})[tree] != {scene})):
        raise ValueError("Shared compositor node group")
    for item in tree.interface.items_tree:
        if item.item_type != "SOCKET" or item.socket_type not in _SOCKETS:
            raise ValueError("Unsupported compositor interface")
    layout = [nodegroups._layout(tree)[1], {}]
    fields = {}
    if hasattr(tree, "allow_usage_in_scene_compositor_effect"):
        fields["allow_effect"] = tree.allow_usage_in_scene_compositor_effect
    for node in tree.nodes:
        kind = node.bl_idname
        if kind not in _TYPES or node.keys() or (kind == "NodeFrame" and node.text):
            raise ValueError("Unsupported compositor node " + kind)
        if kind == "CompositorNodeRLayers" and node.scene != scene:
            raise ValueError("External Render Layers scene")
        layout[1][node.name] = kind
        prefix = shaders._prefix(node.name)
        fields[prefix + "parent"] = node.parent.name if node.parent else ""
        if kind == "CompositorNodeImage":
            if node.has_layers or node.has_views or (node.image and node.image.library):
                raise ValueError("Unsupported compositor image")
            fields[prefix + "image"] = node.image.name if node.image else ""
        for key in _properties(node):
            fields[prefix + key] = shaders._value(getattr(node, key))
        for key, socket in _controls(node):
            fields[prefix + key] = shaders._default(socket)
        if hasattr(node, "color_ramp"):
            for key in shaders._RAMP:
                fields[prefix + key] = getattr(node.color_ramp, key)
            fields[prefix + "ramp"] = shaders._ramp(node.color_ramp)
        if isinstance(getattr(node, "mapping", None), bpy.types.CurveMapping):
            for key in shaders._CURVE:
                fields[prefix + key] = shaders._value(getattr(node.mapping, key))
            fields[prefix + "curves"] = shaders._curves(node.mapping)

    for link in tree.links:
        if not link.is_valid or link.to_socket.is_multi_input:
            raise ValueError("Unsupported compositor link")
        key = shaders._prefix(link.to_node.name) + "link/" + shaders._sid(link.to_socket)
        fields[key] = [link.from_node.name, shaders._sid(link.from_socket), link.is_muted]
    return layout, fields


def _effect_inputs(effect):
    # A native 5.3 group can declare its first input as Socket_0 even when
    # Blender lists the outputs first. Resolve the local ID by position.
    for i, socket in enumerate(effect.node_group.interface.items_tree):
        if socket.in_out == "INPUT":
            entry = getattr(effect.properties.inputs, socket.identifier, None)
            if entry is None or not hasattr(entry, "value"):
                raise ValueError("Unsupported effect input")
            yield "input/" + str(i), entry


def _set_effect(effect, flags):
    effect.enable_for_render = flags["render"]
    effect.enable_for_preview = flags["preview"]
    for key, entry in _effect_inputs(effect):
        shaders._set(entry, "value", flags[key])
        if shaders._value(entry.value) != flags[key]:
            raise ValueError("Incompatible compositor effect value")


def _animated_effects(scene):
    # Blender 5.3 keys effect overrides on the Scene, outside the node tree.
    # Detaching an effect would leave these curves with unresolved paths.
    data = scene.animation_data
    if not data or not hasattr(scene, "compositor_effects"):
        return False

    def targets_effect(curves):
        return any(f.data_path.startswith("compositor_effects[") for f in curves)

    if targets_effect(data.drivers):
        return True
    owners = [data]
    strips = [s for track in data.nla_tracks for s in track.strips]
    while strips:
        strip = strips.pop()
        strips.extend(strip.strips)
        owners.append(strip)
    for owner in owners:
        if not owner.action:
            continue
        for layer in owner.action.layers:
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", ()):
                    if bag.slot_handle == owner.action_slot_handle and targets_effect(bag.fcurves):
                        return True
    return False


def capture(scene):
    """Return None only for an absent compositor. Never publish a partial graph."""
    graphs = _graphs(scene)
    if not graphs:
        return None
    if _animated_effects(scene):
        raise ValueError("Animated compositor effects are local")
    state = {"layout": [], "render": scene.render.use_compositing}
    for i, (effect, tree) in enumerate(graphs):
        layout, fields = _snapshot(tree, scene)
        state["layout"].append([effect.name if effect else "", *layout])
        if effect:
            fields["preview"] = effect.enable_for_preview
            fields["render"] = effect.enable_for_render
            for key, entry in _effect_inputs(effect):
                fields[key] = shaders._value(entry.value)
        state.update((f"{i}/{k}", v) for k, v in fields.items())
    _validate(scene, state)
    return state


def _valid(value, depth=0):
    if isinstance(value, list):
        return depth < 3 and len(value) <= 1024 and all(_valid(x, depth + 1) for x in value)
    return (type(value) is bool or nodegroups._text(value, 4096)
            or (type(value) in (float, int) and abs(value) <= 3.403e38))


def _validate(scene, state):
    stack = hasattr(scene, "compositor_effects")
    legacy = not stack and not hasattr(scene, "compositing_node_group")
    if (not isinstance(state, dict) or type(state.get("render")) is not bool
            or not isinstance(state.get("layout"), list) or len(state) > _MAX_FIELDS
            or not 1 <= len(state["layout"]) <= (16 if stack else 1)):
        raise ValueError("Invalid compositor state")
    fields = [{} for _ in state["layout"]]
    indices = {str(i) for i in range(len(fields))}
    for key, value in state.items():
        if key in ("layout", "render"):
            continue
        if not nodegroups._text(key, 1024) or not _valid(value):
            raise ValueError("Invalid compositor field")
        index, _, key = key.partition("/")
        if index not in indices:
            raise ValueError("Invalid compositor effect")
        fields[int(index)][key] = value
    limit = (bpy.types.Node.bl_rna.properties["name"].length_max or 64) - 1
    count, seen = 0, set()
    for row, values in zip(state["layout"], fields):
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid compositor layout")
        name, sockets, nodes = row
        if (not nodegroups._text(name, 63) or bool(name) != stack or name in seen
                or not isinstance(sockets, list) or len(sockets) > 64 or (legacy and sockets)
                or not isinstance(nodes, dict)):
            raise ValueError("Incompatible compositor layout")
        seen.add(name)
        if stack and any(type(values.get(k)) is not bool for k in ("preview", "render")):
            raise ValueError("Invalid compositor flags")
        inputs_started = False
        for i, socket in enumerate(sockets):
            if not isinstance(socket, list) or len(socket) != 4:
                raise ValueError("Invalid compositor socket")
            label, direction, kind, opts = socket
            if (not nodegroups._text(label) or direction not in ("INPUT", "OUTPUT")
                    or (inputs_started and direction != "INPUT")
                    or not isinstance(kind, str) or kind not in _SOCKETS or not isinstance(opts, dict)
                    or any(k not in nodegroups._OPTIONS or not nodegroups._valid_option(kind, k, v)
                           for k, v in opts.items())):
                raise ValueError("Invalid compositor interface")
            if direction == "INPUT":
                inputs_started = True
                if stack and not nodegroups._valid_option(kind, "default_value", values.get(f"input/{i}")):
                    raise ValueError("Invalid compositor effect value")
        count += len(nodes)
        if count > _MAX_NODES:
            raise ValueError("Too many compositor nodes")
        parents, links = TopologicalSorter(), TopologicalSorter()
        for key, kind in nodes.items():
            if (not key or not nodegroups._text(key, limit) or not isinstance(kind, str)
                    or kind not in _TYPES or not hasattr(bpy.types, kind)
                    or (legacy and kind in ("NodeGroupInput", "NodeGroupOutput"))
                    or (not legacy and kind == "CompositorNodeComposite")):
                raise ValueError("Unsupported compositor node")
            parent = values.get(shaders._prefix(key) + "parent")
            if not isinstance(parent, str) or (parent and nodes.get(parent) != "NodeFrame"):
                raise ValueError("Invalid compositor frame")
            if parent:
                parents.add(key, parent)
        for key, spec in values.items():
            suffix = nodegroups._suffix(key)
            if not suffix.startswith("/link/"):
                continue
            dest = key.partition(":")[2][:-len(suffix)]
            if (dest not in nodes or not isinstance(spec, list) or len(spec) != 3
                    or not isinstance(spec[0], str) or spec[0] not in nodes
                    or not nodegroups._text(spec[1]) or type(spec[2]) is not bool):
                raise ValueError("Invalid compositor link")
            links.add(dest, spec[0])
        parents.prepare()
        links.prepare()
    return fields


def valid_merge(state):
    """Two legal edits can together create a link or parenting cycle."""
    try:
        _validate(bpy.context.scene, state)
        return True
    except nodegroups._ERRORS:
        return False


def _build(tree, scene, layout, fields):
    sockets, types = layout
    if hasattr(tree, "allow_usage_in_scene_compositor_effect"):
        shaders._set(tree, "allow_usage_in_scene_compositor_effect", fields["allow_effect"])
    if nodegroups._layout(tree)[1] != sockets:
        nodegroups._interface(tree, sockets)
    for node in list(tree.nodes):
        if types.get(node.name) != node.bl_idname:
            tree.nodes.remove(node)
    nodes = {}
    for name, kind in types.items():
        node = tree.nodes.get(name)
        if not node:
            node = tree.nodes.new(kind)
            node.name = name
            node.select = False
        nodes[name] = node
    for name, node in nodes.items():
        parent = nodes.get(fields[shaders._prefix(name) + "parent"])
        if node.parent and node.parent != parent:
            node.parent = None
    for name, node in nodes.items():
        prefix = shaders._prefix(name)
        parent = nodes.get(fields[prefix + "parent"])
        if node.parent != parent:
            node.parent = parent
        if node.bl_idname == "CompositorNodeRLayers" and node.scene != scene:
            node.scene = scene
        if node.bl_idname == "CompositorNodeImage":
            ref = fields[prefix + "image"]
            image = bpy.data.images.get(ref) if ref else None
            if ref and (not image or image.library):
                raise ValueError("Missing local compositor image")
            if node.image != image:
                node.image = image
        for key in _properties(node):
            shaders._set(node, key, fields[prefix + key])
        for key, socket in _controls(node):
            shaders._set_default(socket, fields[prefix + key])
        shaders._apply_special(node, fields, prefix)
    shaders._apply_links(tree, nodes, fields)
    if _snapshot(tree, scene) != (layout, fields):
        raise ValueError("Incompatible compositor node, setting or link")


def _replace_stack(scene, graphs, pending):
    """Keep local group IDs for surviving effects across stack edits.

    The collection has no move method. Prepare the assignments before clearing
    the slots. Reuse only attached trees with matching content. Never look up
    an unrelated group by name or remove a detached local data-block.
    """
    stack = scene.compositor_effects
    existing = {effect.name: (effect, tree) for effect, tree in graphs}
    new_names = {row[1] for row in pending}
    retained = {}
    for i, (_, name, layout, fields, _) in enumerate(pending):
        previous = existing.get(name)
        if previous is None and i < len(graphs) and graphs[i][0].name not in new_names:
            previous = graphs[i]  # Same position, inside a rename plus insertion.
        if previous and _snapshot(previous[1], scene) == (layout, fields):
            effect, tree = previous
            retained[name] = (tree, effect.is_active, effect.show_expanded, effect.show_node_group_selector)
    stack.clear()
    active = None
    for tree, name, _, _, flags in pending:
        effect = stack.new(name)
        if name in retained:
            tree, was_active, expanded, selector = retained[name]
            effect.show_expanded = expanded
            effect.show_node_group_selector = selector
            if was_active:
                active = effect
        else:
            tree.name = "Compositor"
        effect.node_group = tree
        _set_effect(effect, flags)
    if active:
        stack.active = active


def _install(scene, state, graphs, renames):
    """Check all trees on disposable data before editing anything visible."""
    parts = _validate(scene, state)
    legacy = hasattr(scene, "node_tree")
    pending = []
    probe = None
    try:
        if legacy or hasattr(scene, "compositor_effects"):
            probe = bpy.data.scenes.new(".BlendTogether preview")
        for i, (name, *layout) in enumerate(state["layout"]):
            fields = parts[i]
            if name:
                flags = {k: fields.pop(k) for k in ("render", "preview")}
                for pos, socket in enumerate(layout[0]):
                    if socket[1] == "INPUT":
                        flags[f"input/{pos}"] = fields.pop(f"input/{pos}")
            else:
                flags = None
            if legacy:
                # Blender 4.x only permits Render Layers on an embedded tree.
                probe.use_nodes = True
                tree = probe.node_tree
            else:
                tree = bpy.data.node_groups.new(".BlendTogether preview", "CompositorNodeTree")
            pending.append((tree, name, layout, fields, flags))
            _build(tree, scene, layout, fields)
            if flags:
                effect = probe.compositor_effects.new(name)
                if effect.name != name:
                    raise ValueError("Incompatible compositor effect name")
                effect.node_group = tree
                _set_effect(effect, flags)
        if probe and not legacy:
            probe.compositor_effects.clear()
        if legacy:
            scene.use_nodes = True
            graphs = [(None, scene.node_tree)]
        names = [e.name if e else "" for e, _ in graphs]
        if renames or names == [row[0] for row in state["layout"]]:
            for i, (_, _, layout, fields, flags) in enumerate(pending):
                effect, current = graphs[i]
                _build(current, scene, layout, fields)
                if flags:
                    _set_effect(effect, flags)
            for effect, _, _, name in renames or ():
                effect.name = name
        elif hasattr(scene, "compositor_effects"):
            _replace_stack(scene, graphs, pending)
        else:
            tree = pending[0][0]
            tree.name = "Compositor"
            scene.compositing_node_group = tree
        scene.render.use_compositing = state["render"]
    finally:
        if probe:
            bpy.data.scenes.remove(probe)
        if not legacy:
            for tree, *_ in pending:
                if not tree.users:
                    bpy.data.node_groups.remove(tree)


def _renames(graphs, before, state):
    """Return reversible slot renames, or None for a structural change.

    A permutation can look like several renames if the effects have identical
    layouts. Resolve those by name during the checked structural update.
    """
    if not before or not isinstance(state, dict):
        return None
    old, new = before["layout"], state.get("layout")
    if old == new:
        return []
    if not graphs[0][0] or not isinstance(new, list) or len(old) != len(new):
        return None
    taken = {row[0] for row in old}
    changes = []
    for (effect, _), source, target in zip(graphs, old, new):
        if not isinstance(target, list) or source[1:] != target[1:]:
            return None
        name = target[0]
        if source[0] != name:
            if not name or not nodegroups._text(name, 63) or name in taken:
                return None
            taken.add(name)
            changes.append((effect, "name", source[0], name))
    return changes


def _edit_values(scene, graphs, before, state, renames):
    """Apply non-structural changes directly to known RNA fields.

    All targets are resolved from a complete local snapshot before the
    first write. Restore the original values if Blender clamps any update.
    """
    if renames is None or before.keys() != state.keys():
        return False
    changes = []
    for key, old in before.items():
        value = state[key]
        if key == "layout" or old == value:
            continue
        index, _, field = key.partition("/")
        suffix = nodegroups._suffix(field)
        if (key != "render" and field not in ("preview", "render") and not field.startswith("input/")
                and suffix not in ("/location", "/width") and not suffix.startswith(("/i/", "/o/"))):
            return False
        if isinstance(old, str):
            return False  # Menu changes can replace other sockets.
        if not _valid(value) or type(value) is not type(old):
            raise ValueError("Invalid compositor value")
        if isinstance(old, list) and (len(value) != len(old)
                or any(type(a) is not type(b) for a, b in zip(old, value))):
            raise ValueError("Invalid compositor vector")
        if key == "render":
            owner, attr = scene.render, "use_compositing"
        elif field in ("preview", "render"):
            owner, attr = graphs[int(index)][0], "enable_for_" + field
        elif field.startswith("input/"):
            owner = next(entry for k, entry in _effect_inputs(graphs[int(index)][0]) if k == field)
            attr = "value"
        else:
            name = field.partition(":")[2][:-len(suffix)]
            node = graphs[int(index)][1].nodes[name]
            if suffix in ("/location", "/width"):
                owner, attr = node, suffix[1:]
            else:
                owner = next(s for k, s in _controls(node) if k == suffix[1:])
                attr = "default_value"
        changes.append((owner, attr, old, value))
    changes.extend(renames)
    try:
        for owner, attr, old, value in changes:
            setattr(owner, attr, value)
            if shaders._value(getattr(owner, attr)) != value:
                raise ValueError("Compositor value outside local range")
    except nodegroups._ERRORS:
        for owner, attr, old, _ in reversed(changes):
            setattr(owner, attr, old)
        raise
    return True


def apply(scene, values):
    """Install a complete merged state or detach a supported compositor."""
    if not nodegroups._local(scene):
        raise ValueError("Scene is not locally editable")
    graphs = _graphs(scene)
    before = capture(scene)
    if before == values:
        return
    if values is None:
        if hasattr(scene, "compositor_effects"):
            scene.compositor_effects.clear()
        elif hasattr(scene, "compositing_node_group"):
            scene.compositing_node_group = None
        else:
            scene.use_nodes = False
        return
    if not graphs:
        if _animated_effects(scene):
            raise ValueError("Unresolved compositor animation on the scene")
        if getattr(scene, "node_tree", None):
            _snapshot(scene.node_tree, scene)
    try:
        renames = _renames(graphs, before, values)
        if not _edit_values(scene, graphs, before, values, renames):
            _install(scene, values, graphs, renames)
    except nodegroups._ERRORS as exc:
        raise ValueError(f"Cannot apply compositor: {exc}") from exc
