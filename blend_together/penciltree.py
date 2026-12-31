# SPDX-License-Identifier: GPL-3.0-or-later
"""Grease Pencil layer hierarchy and masks. Drawing geometry stays independent."""

import bpy

# Blender 4.3 stores GP names in 64-byte buffers, including the terminator.
NAME_BYTES = 63 if bpy.app.version < (4, 4, 0) else 127
_MAX_GROUPS = 128
_MAX_DEPTH = 16
_FLAGS = ("hide", "lock", "use_masks", "use_onion_skinning")


def _tree(data):
    # Blender 4.3/4.4 do not expose sibling links. A nonempty group's first
    # descendant gives its exact stacking position in the flattened layer list.
    if not hasattr(data.layer_groups[0], "prev_node"):
        rows, seen = [], set()
        for layer in data.layers:
            node, branch = layer, []
            while node and node.name not in seen:
                parent = node.parent_group
                branch.append([node.name, parent.name if parent else ""])
                seen.add(node.name)
                node = parent
            rows.extend(reversed(branch))
        if len(rows) != len(data.layers) + len(data.layer_groups):
            raise ValueError("Empty Grease Pencil groups require Blender 4.5 or later")
        return rows

    # The separate layers and layer_groups collections lose the ordering
    # between types. Recover it from Blender's actual sibling chain.
    children = {}
    for node in (*data.layers, *data.layer_groups):
        parent = node.parent_group
        prev = node.prev_node
        children.setdefault(parent.name if parent else "", {})[prev.name if prev else ""] = node.name
    rows = []

    def visit(parent):
        siblings = children.pop(parent, {})
        name = ""
        while name in siblings:
            name = siblings.pop(name)
            rows.append([name, parent])
            visit(name)

    visit("")
    if len(rows) != len(data.layers) + len(data.layer_groups):
        raise ValueError("Invalid Grease Pencil layer order")
    return rows


def capture(data, state):
    if data.layer_groups:
        if len(data.layer_groups) > _MAX_GROUPS:
            raise ValueError("Too many Grease Pencil groups")
        state["tree"] = rows = _tree(data)
        for i, (name, _) in enumerate(rows):
            group = data.layer_groups.get(name)
            if group:
                props = {k: getattr(group, k) for k in _FLAGS}
                if hasattr(group, "color_tag"):
                    props["color_tag"] = group.color_tag
                state[f"g:{i}"] = props
    masks = {}
    for layer in data.layers:
        if layer.mask_layers or layer.use_masks:
            masks[layer.name] = [layer.use_masks, [[m.name, m.hide, m.invert] for m in layer.mask_layers]]
    if masks:
        # Keep the dependency graph atomic. Concurrent edits to different
        # mask lists must never create a cycle on the receiving client.
        state["masks"] = masks
    validate(state)


def _masks(masks, layers):
    if not isinstance(masks, dict) or not masks or masks.keys() - layers:
        raise ValueError("Invalid masked Grease Pencil layer")
    visiting, done = set(), set()

    def walk(name):
        if name in visiting:
            raise ValueError("Cyclic Grease Pencil masks")
        if name in done or name not in masks:
            return
        visiting.add(name)
        entry = masks[name]
        if (not isinstance(entry, list) or len(entry) != 2 or type(entry[0]) is not bool
                or not isinstance(entry[1], list) or not (entry[0] or entry[1])
                or len(entry[1]) > len(layers)):
            raise ValueError("Invalid Grease Pencil masks")
        if entry[1] and bpy.app.version < (5, 2, 0):
            raise ValueError("Grease Pencil masks require Blender 5.2 or later")
        targets = set()
        for row in entry[1]:
            if (not isinstance(row, list) or len(row) != 3 or not isinstance(row[0], str)
                    or row[0] not in layers or row[0] in targets
                    or type(row[1]) is not bool or type(row[2]) is not bool):
                raise ValueError("Invalid Grease Pencil mask binding")
            targets.add(row[0])
            walk(row[0])
        visiting.remove(name)
        done.add(name)

    for name in masks:
        walk(name)


def validate(state):
    """Check all relationships before touching any Blender layer or frame."""
    layers = set(state["layout"])
    fields = set()
    if "masks" in state:
        _masks(state["masks"], layers)
        fields.add("masks")
    if "tree" not in state:
        return fields
    rows = state["tree"]
    if not isinstance(rows, list) or not len(layers) < len(rows) <= len(layers) + _MAX_GROUPS:
        raise ValueError("Invalid Grease Pencil group count")
    fields.add("tree")
    stack = [""]
    seen, groups, used = set(), set(), set()
    names = []
    tag = bpy.types.GreasePencilLayerGroup.bl_rna.properties.get("color_tag")
    for i, row in enumerate(rows):
        if (not isinstance(row, list) or len(row) != 2 or not isinstance(row[0], str)
                or not row[0] or "\0" in row[0] or len(row[0].encode()) > NAME_BYTES
                or row[0] in seen or not isinstance(row[1], str) or row[1] not in stack):
            raise ValueError("Invalid Grease Pencil group hierarchy")
        name, parent = row
        seen.add(name)
        used.add(parent)
        while stack[-1] != parent:
            stack.pop()
        if name in layers:
            names.append(name)
            continue
        if len(stack) > _MAX_DEPTH:
            raise ValueError("Too many nested Grease Pencil groups")
        stack.append(name)
        groups.add(name)
        key = f"g:{i}"
        props = state.get(key)
        if (not isinstance(props, dict) or any(type(props.get(k)) is not bool for k in _FLAGS)
                or props.keys() - set(_FLAGS) != ({"color_tag"} if tag else set())
                or tag and props["color_tag"] not in tag.enum_items.keys()):
            raise ValueError("Invalid Grease Pencil group settings")
        fields.add(key)
    if names != state["layout"] or (groups - used and bpy.app.version < (4, 5, 0)):
        raise ValueError("Incompatible Grease Pencil hierarchy")
    return fields


def _layout(data, state):
    """Retain surviving layers, drawings, groups and editor-local selection."""
    layers, groups = data.layers, data.layer_groups
    active = layers.active.name if layers.active else None
    active_group = groups.active.name if groups.active else None
    layout = state["layout"]
    rows = state.get("tree", [[name, ""] for name in layout])
    wanted = {name for name, _ in rows} - set(layout)
    # Detach groups first so an inversion of parent and child cannot ever
    # create a transient cycle. Removing a group must not erase its layers.
    for name in reversed(groups.keys()):
        group = groups[name]
        if group.parent_group:
            groups.move_to_layer_group(group, None)
    for name in groups.keys():
        if name not in wanted:
            groups.remove(groups[name], keep_children=True)
    for name in layers.keys():
        if name not in layout:
            layers.remove(layers[name])
    for name, parent in rows:
        dest = groups[parent] if parent else None
        collection = groups if name in wanted else layers
        node = collection.get(name)
        if not node:
            if name in wanted:
                node = groups.new(name, parent_group=dest)
            else:
                node = layers.new(name, set_active=False, layer_group=dest)
        elif node.parent_group != dest:
            collection.move_to_layer_group(node, dest)
        if wanted or layers.keys() != layout:
            collection.move_top(node)
    if active_group and active_group in groups:
        groups.active = groups[active_group]
    elif layout:
        layers.active = layers[active] if active in layout else layers[0]


def apply(data, state, current):
    layout = state["layout"] != current["layout"] or state.get("tree") != current.get("tree")
    masks = state.get("masks") != current.get("masks")
    if data.animation_data and (layout or masks):
        raise ValueError("Coordinate changes to animated Grease Pencil layers locally")
    selected = {}
    if masks or layout:
        for layer in data.layers:
            bindings = layer.mask_layers
            if bindings:
                index = bindings.active_mask_index
                if 0 <= index < len(bindings):
                    selected[layer.name] = bindings[index].name
                for _ in range(len(bindings)):
                    bindings.remove(bindings[-1])
    if layout:
        _layout(data, state)
    for i, (name, _) in enumerate(state.get("tree", ())):
        key = f"g:{i}"
        if key in state and (layout or state[key] != current.get(key)):
            group = data.layer_groups[name]
            for k, value in state[key].items():
                if getattr(group, k) != value:
                    setattr(group, k, value)
    if masks or layout:
        for layer in data.layers:
            enabled, rows = state.get("masks", {}).get(layer.name, (False, ()))
            for i, (target, hide, invert) in enumerate(rows):
                mask = layer.mask_layers.add(data.layers[target])
                mask.hide, mask.invert = hide, invert
                if selected.get(layer.name) == target:
                    layer.mask_layers.active_mask_index = i
            if layer.use_masks != enabled:
                layer.use_masks = enabled
