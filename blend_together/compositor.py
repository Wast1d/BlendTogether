# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene compositing for embedded trees (4.x), groups (5.x) and effect stacks.

The layout is the unit of structural conflict. Each node value and each
destination socket's link otherwise merges independently. No arbitrary node
classes, file outputs, expressions, file loads or named scene lookups.
"""

from graphlib import TopologicalSorter

import bpy

from . import nodegroups, shaders

_TYPES = {"NodeFrame", "NodeReroute", "NodeGroupInput", "NodeGroupOutput", "CompositorNodeGroup"}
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
_MAX_GROUPS = 32
_MAX_DEPTH = 8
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


def _walk(root):
    """Number unique trees in breadth-first order. Never expand an instance twice."""
    trees, bindings, indices = [root], [], {root: 0}
    references = 0
    for tree in trees:
        children = {}
        for node in sorted((n for n in tree.nodes if n.bl_idname == "CompositorNodeGroup"),
                           key=lambda n: n.name):
            references += 1
            if references > _MAX_GROUPS or not node.node_tree or node.node_tree == root:
                raise ValueError("Missing or excessive compositor groups")
            if node.node_tree not in indices:
                indices[node.node_tree] = len(trees)
                trees.append(node.node_tree)
            children[node.name] = indices[node.node_tree]
        bindings.append(children)
    return trees, bindings


def _order(bindings):
    """Children before parents, including references across branches."""
    return tuple(TopologicalSorter({i: refs.values() for i, refs in enumerate(bindings)}).static_order())


def _expanded_size(rows, bindings):
    # Bound expanded instances, not just unique IDs. Small acyclic graphs
    # can still expand exponentially when a branch is instanced repeatedly.
    sizes = {}
    for i in _order(bindings):
        nodes, groups, depth = len(rows[i][3]), 0, 0
        for child in bindings[i].values():
            n, g, d = sizes[child]
            nodes += n
            groups += g + 1
            depth = max(depth, d + 1)
        if groups > _MAX_GROUPS or depth > _MAX_DEPTH:
            raise ValueError("Too many nested compositor instances")
        sizes[i] = nodes, groups, depth
    return sizes[0][0]


def images(scene):
    """Image dependencies of a successfully captured graph, keyed for textures."""
    return {node.image.name: node.image
            for _, root in _graphs(scene) if root for tree in _walk(root)[0]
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


def _snapshot(root, scene, *, subtree=False):
    # Controls belong to the owning tree, overrides to each instance.
    # Subtree comparisons are read-only and run only after both full roots
    # were checked. Ownership is meaningful over the complete graph.
    layout, fields = _snapshot_tree(root, scene, nested=subtree)
    if "CompositorNodeGroup" not in layout[1].values():
        return layout, fields
    trees, bindings = _walk(root)
    counts = [0] * len(trees)
    children = []
    for parent, refs in enumerate(bindings):
        for name, i in refs.items():
            counts[i] += 1
            if counts[i] == 1:
                child, controls = _snapshot_tree(trees[i], scene, nested=True)
                children.append([parent, name, *child])
                fields.update((f"g{i}/{k}", v) for k, v in controls.items())
            else:
                children.append([parent, name, i])
    # Count direct RNA references, not paths. All real users must be
    # accounted for here, including when a group is used at several depths.
    for i, tree in enumerate(trees[1:], 1):
        if not subtree and tree.users - int(tree.use_fake_user) != counts[i]:
            raise ValueError("External owner of nested compositor group")
    layout.append(children)
    return layout, fields


def _snapshot_tree(tree, scene, *, nested=False):
    if (not nodegroups._local(tree) or tree.type != "COMPOSITING" or tree.animation_data
            or len(tree.nodes) > _MAX_NODES or len(tree.interface.items_tree) > 64):
        raise ValueError("Unavailable, animated or oversized compositor")
    # The 5.0-5.2 native creation operator can retain a spare user count.
    # Check actual owners before refusing an otherwise ordinary graph.
    if (not nested and not tree.is_embedded_data and tree.users - int(tree.use_fake_user) > 1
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


def _split(layout, fields):
    """Reject missing children, duplicate bindings and non-canonical paths."""
    sockets, nodes, *extra = layout
    children = extra[0] if extra else []
    if (not isinstance(children, list) or len(children) > _MAX_GROUPS
            or (extra and not children)):
        raise ValueError("Invalid nested compositor layout")
    rows = [(None, None, sockets, nodes)]
    if not children:
        if not isinstance(nodes, dict) or "CompositorNodeGroup" in nodes.values():
            raise ValueError("Invalid compositor nodes or missing nested group")
        return rows, [fields], [{}]
    bindings = [{}]
    for child in children:
        if not isinstance(child, list) or len(child) not in (3, 4):
            raise ValueError("Invalid compositor group")
        parent, name = child[:2]
        if (type(parent) is not int or not 0 <= parent < len(rows)
                or not isinstance(name, str) or name in bindings[parent]):
            raise ValueError("Invalid compositor group parent")
        if len(child) == 3:
            index = child[2]
            if type(index) is not int or not 0 < index < len(rows):
                raise ValueError("Invalid compositor instance")
        else:
            index = len(rows)
            rows.append(child)
            bindings.append({})
        bindings[parent][name] = index
    expected = []
    for i, (_, _, _, types) in enumerate(rows):
        if (not isinstance(types, dict) or len(types) > _MAX_NODES
                or not all(isinstance(k, str) for k in types)):
            raise ValueError("Invalid compositor nodes")
        expected.extend((i, name) for name in sorted(types) if types[name] == "CompositorNodeGroup")
    if expected != [(r[0], r[1]) for r in children]:
        raise ValueError("Missing or unexpected compositor group")
    parts = [{} for _ in rows]
    indices = {f"g{i}": i for i in range(1, len(rows))}
    for key, value in fields.items():
        if key.startswith("g"):
            prefix, _, key = key.partition("/")
            if prefix not in indices or not key:
                raise ValueError("Unknown compositor group")
            parts[indices[prefix]][key] = value
        else:
            parts[0][key] = value
    return rows, parts, bindings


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
        if not isinstance(row, list) or len(row) not in (3, 4):
            raise ValueError("Invalid compositor layout")
        name, *layout = row
        if not nodegroups._text(name, 63) or bool(name) != stack or name in seen:
            raise ValueError("Incompatible compositor layout")
        seen.add(name)
        if stack and any(type(values.get(k)) is not bool for k in ("preview", "render")):
            raise ValueError("Invalid compositor flags")
        rows, parts, bindings = _split(layout, values)
        count += _expanded_size(rows, bindings)
        if count > _MAX_NODES:
            raise ValueError("Too many compositor nodes")
        for i_tree, ((_, _, sockets, nodes), values) in enumerate(zip(rows, parts)):
            embedded = legacy and i_tree == 0
            if not isinstance(sockets, list) or len(sockets) > 64 or (embedded and sockets):
                raise ValueError("Invalid compositor interface")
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
                    if (stack and not i_tree and not nodegroups._valid_option(
                            kind, "default_value", values.get(f"input/{i}"))):
                        raise ValueError("Invalid compositor effect value")
            parents, links = TopologicalSorter(), TopologicalSorter()
            for key, kind in nodes.items():
                if (not key or not nodegroups._text(key, limit) or not isinstance(kind, str)
                        or kind not in _TYPES or not hasattr(bpy.types, kind)
                        or (embedded and kind in ("NodeGroupInput", "NodeGroupOutput"))
                        or (not embedded and kind == "CompositorNodeComposite")):
                    raise ValueError("Unsupported compositor node")
                parent = values.get(shaders._prefix(key) + "parent")
                if not isinstance(parent, str) or (parent and nodes.get(parent) != "NodeFrame"):
                    raise ValueError("Invalid compositor frame")
                if parent:
                    parents.add(key, parent)
            for key, spec in values.items():
                if key.startswith("g"):
                    raise ValueError("Unexpected compositor group field")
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


def _rename_group(tree, scene, key, types, preview):
    """Reuse a uniquely renamed private branch with identical content."""
    existing = {n.name for n in tree.nodes if n.bl_idname == "CompositorNodeGroup"}
    wanted = {name for name, kind in types.items() if kind == "CompositorNodeGroup"}
    removed = existing - wanted
    if len(removed) == 1 and wanted - existing == {key}:
        node = tree.nodes[removed.pop()]
        if _snapshot(node.node_tree, scene, subtree=True) == _snapshot(preview, scene, subtree=True):
            return node
    return None


def _survivors(previous, old, rows, parts, bindings, scene):
    """Keep local IDs on unchanged instances when groups split or coalesce."""
    # Each non-root group has at least one incoming edge. Any additional
    # edge means the graph contains a repeated reference.
    if old == bindings or not any(sum(map(len, refs)) >= len(refs) for refs in (old, bindings)):
        return {}
    # Only match through surviving node paths. A later instance can carry
    # the original definition even when the first becomes an independent copy.
    pairs = [(0, 0)]
    matched, snapshots = {}, {}
    for parent, target in pairs:
        for name, i in bindings[target].items():
            src = old[parent].get(name)
            if src is None or (src, i) in pairs:
                continue
            pairs.append((src, i))
            tree = previous[src]
            if i in matched or tree in matched.values():
                continue
            if src not in snapshots:
                snapshots[src] = _snapshot_tree(tree, scene, nested=True)
            if snapshots[src] == (rows[i][2:], parts[i]):
                matched[i] = tree
    return matched


def _build(root, scene, layout, fields, created, preview=None):
    rows, parts, bindings = _split(layout, fields)
    # Resolve by the local parent node, never by the data-block's name.
    # This keeps unrelated groups and other scenes completely untouched.
    previous, old_bindings = _walk(root)
    checked = _walk(preview)[0] if preview and len(rows) > 1 else None
    survivors = _survivors(previous, old_bindings, rows, parts, bindings, scene) if checked else {}
    trees, assigned = [root], {root, *survivors.values()}
    renames = {}
    for i, (parent, key, _, _) in enumerate(rows[1:], 1):
        if i in survivors:
            trees.append(survivors[i])
            continue
        tree = trees[parent]
        node = tree.nodes.get(key) if tree else None
        if not node and tree and checked:
            node = _rename_group(tree, scene, key, rows[parent][3], checked[i])
            if node:
                renames[parent] = (node, key)
        child = node.node_tree if node and node.bl_idname == "CompositorNodeGroup" else None
        # A newly single-user copy must not overwrite the other instance.
        # Conversely, keep a surviving instance if the first one was renamed.
        if checked and (not child or child in assigned):
            child = next((node.node_tree for j, parent in enumerate(trees) if parent
                          for node in parent.nodes if bindings[j].get(node.name) == i
                          and node.bl_idname == "CompositorNodeGroup" and node.node_tree not in assigned), None)
        trees.append(child)
        if child:
            assigned.add(child)
    # A detached branch can retain references to a group that is also
    # reachable from the new root. Never edit that group's old data in place.
    detached = set(previous) - assigned
    if detached:
        for i in reversed(_order(old_bindings)):
            if previous[i] in detached:
                detached.update(previous[j] for j in old_bindings[i].values())
    order = _order(bindings)
    for i in reversed(order):
        if not trees[i] or trees[i] in detached:
            trees[i] = bpy.data.node_groups.new("Compositor Group", "CompositorNodeTree")
            created.append(trees[i])
    for i in order:
        if i in renames:
            node, name = renames[i]
            if node.id_data == trees[i]:
                node.name = name
        instances = {name: trees[child] for name, child in bindings[i].items()}
        _build_tree(trees[i], scene, rows[i][2:], parts[i], instances)
    if _snapshot(root, scene) != (layout, fields):
        raise ValueError("Incompatible compositor node, setting or link")


def _build_tree(tree, scene, layout, fields, bindings):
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
        if name in bindings and node.node_tree != bindings[name]:
            node.node_tree = bindings[name]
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
    created = []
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
            _build(tree, scene, layout, fields, created)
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
            for i, (preview, _, layout, fields, flags) in enumerate(pending):
                effect, current = graphs[i]
                _build(current, scene, layout, fields, created, preview)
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
        # Parents precede children, so unlinking a discarded preview releases
        # its children before we inspect their user counts.
        for child in created:
            if not child.users:
                bpy.data.node_groups.remove(child)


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
    child_trees = {}
    for key, old in before.items():
        value = state[key]
        if key == "layout" or old == value:
            continue
        index, _, field = key.partition("/")
        tree = None
        if field.startswith("g"):
            prefix, _, field = field.partition("/")
            if index not in child_trees:
                child_trees[index] = _walk(graphs[int(index)][1])[0]
            tree = child_trees[index][int(prefix[1:])]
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
            node = (tree or graphs[int(index)][1]).nodes[name]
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
