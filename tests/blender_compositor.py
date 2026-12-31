# SPDX-License-Identifier: GPL-3.0-or-later
"""Background compositor round trips on Blender 4.2+, including 5.3 effects."""

import json
from pathlib import Path
import sys
import tempfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import compositor, mesh, sync, textures  # noqa: E402


def wire(value):
    return json.loads(json.dumps(value, sort_keys=True, allow_nan=False))


def create(scene, name="Main"):
    if hasattr(scene, "node_tree"):
        scene.use_nodes = True
        tree = scene.node_tree
        output = next(n for n in tree.nodes if n.bl_idname == "CompositorNodeComposite")
    else:
        tree = bpy.data.node_groups.new(name, "CompositorNodeTree")
        tree.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
        output = tree.nodes.new("NodeGroupOutput")
        if hasattr(scene, "compositor_effects"):
            scene.compositor_effects.new(name).node_group = tree
        else:
            scene.compositing_node_group = tree
    return tree, output


def first(scene):
    if hasattr(scene, "compositor_effects"):
        return scene.compositor_effects[0].node_group
    if hasattr(scene, "compositing_node_group"):
        return scene.compositing_node_group
    return scene.node_tree


def transfer(source, target):
    state = wire(compositor.capture(source))
    compositor.apply(target, state)
    assert compositor.capture(target) == state
    return state


def reject(target, state):
    before = compositor.capture(target)
    counts = len(bpy.data.scenes), len(bpy.data.node_groups)
    try:
        compositor.apply(target, state)
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid graph accepted")
    assert before == compositor.capture(target)
    assert counts == (len(bpy.data.scenes), len(bpy.data.node_groups))


def native_defaults(source, target):
    """Exercise Blender's own initialization including input socket IDs."""
    if hasattr(source, "compositor_effects"):
        bpy.ops.scene.add_compositor_effect()
        bpy.ops.scene.new_compositor_effect_node_group()
        effect = source.compositor_effects[0]
        extra = first(source).interface.new_socket(
            name="Strength", in_out="INPUT", socket_type="NodeSocketFloat")
        getattr(effect.properties.inputs, extra.identifier).value = 1.5
    elif hasattr(source, "compositing_node_group"):
        bpy.ops.node.new_compositing_node_group()
        source.compositing_node_group = bpy.data.node_groups[-1]
    else:
        source.use_nodes = True
    transfer(source, target)
    if hasattr(source, "compositor_effects"):
        getattr(effect.properties.inputs, extra.identifier).value = 0.125
        transfer(source, target)
        # A local scene can animate unrelated properties without blocking the
        # compositor. Effect overrides are on the scene's action in 5.3.
        target["unrelated"] = 1.0
        target.keyframe_insert('["unrelated"]', frame=1)
        assert compositor.capture(target) == compositor.capture(source)
        slot = target.compositor_effects[0]
        socket = first(target).interface.items_tree[-1]
        control = getattr(slot.properties.inputs, socket.identifier)
        control.keyframe_insert("value", frame=1)

        def protected(request):
            try:
                compositor.apply(target, request)
            except ValueError:
                pass
            else:
                raise AssertionError("Overwrote a locally animated compositor effect")
            assert slot == target.compositor_effects[0] and control.value == 0.125

        protected(None)
        protected(compositor.capture(source))
        data = target.animation_data
        action = data.action
        data.action = None
        data.nla_tracks.new().strips.new("Local animation", 1, action)
        protected(None)
        target.animation_data_clear()
        control.driver_add("value")
        protected(None)
        target.compositor_effects.clear()
        reject(target, compositor.capture(source))
        target.animation_data_clear()
    compositor.apply(source, None)
    compositor.apply(target, None)


def image_transfer(source, target, node):
    original = node.image
    name = original.name
    original.pixels[0:4] = (1, 0, 0, 1)
    original.update()
    graph = wire(compositor.capture(source))
    assert compositor.images(source) == {name: original}
    payload = wire(textures.capture(original))
    # Simulate another workstation where this image does not yet exist.
    original.name = "Source copy"
    reject(target, graph)
    received = textures.apply(name, payload)
    assert received.packed_file and not received.filepath
    compositor.apply(target, graph)
    assert compositor.images(target) == {name: received}
    assert first(target).nodes[node.name].image == received
    assert textures.capture(received) == payload
    # An incoming paint stroke must keep the compositor's image reference.
    original.pixels[1] = 0.75
    original.update()
    changed = wire(textures.capture(original))
    assert changed != payload
    assert textures.apply(name, changed, payload) == received
    assert textures.capture(first(target).nodes[node.name].image) == changed
    assert compositor.capture(target) == graph
    node.image = received


def effect_edits(source, target):
    """Names are effect labels, never an instruction to replace a local group."""
    local = target.compositor_effects[0]
    original = local.node_group
    pointer = local.as_pointer()
    original["project_note"] = "local"
    local.show_expanded = False
    unrelated = bpy.data.node_groups.new("Pass 19", "CompositorNodeTree")
    unrelated.nodes.new("CompositorNodeRGB")
    groups = len(bpy.data.node_groups)
    for i in range(20):
        source.compositor_effects[0].name = f"Pass {i}"
        source.compositor_effects[0].enable_for_preview = bool(i % 2)
        if i == 9:
            # A simultaneous label change takes the full compatibility path.
            first(source).nodes["Render"].label = "Revised lights"
        transfer(source, target)
        assert len(bpy.data.node_groups) == groups
        assert target.compositor_effects[0].as_pointer() == pointer
        assert first(target) == original and original["project_note"] == "local"
        assert not local.show_expanded
    assert bpy.data.node_groups.get("Pass 19") == unrelated and len(unrelated.nodes) == 1
    assert unrelated.users == 0
    invalid = wire(compositor.capture(target))
    invalid["layout"][0][0] = "x" * 64
    reject(target, invalid)
    assert first(target) == original


def reordered(state):
    result = {"layout": state["layout"][::-1], "render": state["render"]}
    for key, value in state.items():
        if key.startswith(("0/", "1/")):
            result[str(1 - int(key[0])) + key[1:]] = value
    return result


def nested_group(tree, name):
    """Build the input first so socket IDs differ on the other client."""
    child = bpy.data.node_groups.new(name, "CompositorNodeTree")
    child.interface.new_socket(name="Image", in_out="INPUT", socket_type="NodeSocketColor")
    child.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    child.interface.new_socket(name="Stops", in_out="INPUT", socket_type="NodeSocketFloat")
    start = child.nodes.new("NodeGroupInput")
    end = child.nodes.new("NodeGroupOutput")
    grade = child.nodes.new("CompositorNodeExposure")
    grade.name = "Exposure"
    child.links.new(start.outputs[0], grade.inputs[0])
    child.links.new(start.outputs[1], grade.inputs["Exposure"])
    child.links.new(grade.outputs[0], end.inputs[0])
    node = tree.nodes.new("CompositorNodeGroup")
    node.name = name
    node.node_tree = child
    node.inputs["Stops"].default_value = 0.375
    return node


def nested():
    source = bpy.context.scene
    target = bpy.data.scenes.new("Peer")
    tree, output = create(source)
    outer = nested_group(tree, "Z/Grade")
    inner = nested_group(outer.node_tree, "Subgroup")
    other = nested_group(tree, "A")
    outer.node_tree.links.new(inner.outputs[0], outer.node_tree.nodes["Exposure"].inputs[0])
    tree.links.new(other.outputs[0], outer.inputs[0])
    tree.links.new(outer.outputs[0], output.inputs[0])
    image = inner.node_tree.nodes.new("CompositorNodeImage")
    image.image = bpy.data.images.new("Nested Plate", width=4, height=4, alpha=True)
    inner.node_tree.links.new(image.outputs[0], inner.node_tree.nodes["Exposure"].inputs[0])
    base = transfer(source, target)
    received = first(target).nodes[outer.name]
    child = received.node_tree.nodes[inner.name]
    assert child.node_tree != inner.node_tree and child.node_tree.users == 1
    assert compositor.images(target) == {"Nested Plate": image.image}
    assert child.node_tree.nodes["Exposure"].inputs[0].links[0].from_node.image == image.image
    assert child.inputs["Stops"].default_value == 0.375
    child.node_tree["local"] = 42
    groups = len(bpy.data.node_groups)
    # A fast socket change in one group and another in its sibling.
    inner.inputs["Stops"].default_value = -0.5
    first(target).nodes[other.name].inputs["Stops"].default_value = 1.5
    conflicts = set()
    merged = sync.merge("compositor/Main", base, wire(compositor.capture(source)),
                        wire(compositor.capture(target)), conflicts, mesh)
    assert not conflicts
    for scene in source, target:
        compositor.apply(scene, merged)
        assert compositor.capture(scene) == merged
    assert child.inputs["Stops"].default_value == -0.5
    assert other.inputs["Stops"].default_value == 1.5
    inner.node_tree.nodes["Exposure"].label = "Revised"
    inner.node_tree.interface.items_tree[-1].name = "Compensation"
    updated = transfer(source, target)
    assert child.inputs["Compensation"].default_value == -0.5
    assert child.node_tree["local"] == 42 and len(bpy.data.node_groups) == groups
    assert child.node_tree.nodes["Exposure"].label == "Revised"

    original = received.as_pointer()
    for i in range(10):
        outer.name = f"Grade {i}"
        updated = transfer(source, target)
        assert len(bpy.data.node_groups) == groups
        assert first(target).nodes[outer.name].as_pointer() == original
        assert child.node_tree["local"] == 42

    # Malformed child bindings, unsupported nodes and missing images must not
    # affect the original graph or leave disposable node groups behind.
    for i, bad in ((0, 3), (1, "Missing")):
        invalid = wire(updated)
        invalid["layout"][0][3][-1][i] = bad
        reject(target, invalid)
    invalid = wire(updated)
    invalid["layout"][0][3][-1][3]["Exposure"] = "CompositorNodeOutputFile"
    reject(target, invalid)
    link = next(k for k, v in updated.items() if k.startswith("0/g3/")
                and "/link/" in k and isinstance(v, list) and v[0] == image.name)
    loop = {**updated, link: ["Exposure", "Image", False]}
    assert not compositor.valid_merge(loop)
    reject(target, loop)
    key = next(k for k in updated if k.endswith("/image"))
    reject(target, {**updated, key: "Missing"})
    reject(target, {**updated, "0/g99/node": 0.0})
    external = bpy.data.node_groups.new("External", "CompositorNodeTree")
    duplicate = external.nodes.new("CompositorNodeGroup")
    duplicate.node_tree = child.node_tree
    try:
        compositor.apply(target, None)
    except ValueError:
        pass
    else:
        raise AssertionError("Detached a shared nested compositor")
    bpy.data.node_groups.remove(external)
    assert updated == compositor.capture(target)
    animated = child.node_tree.nodes["Exposure"].inputs["Exposure"]
    animated.keyframe_insert("default_value", frame=1)
    try:
        compositor.apply(target, None)
    except ValueError:
        pass
    else:
        raise AssertionError("Detached an animated nested compositor")
    child.node_tree.animation_data_clear()
    assert updated == compositor.capture(target)
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "compositor.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        restored = bpy.data.scenes["Peer"]
        assert compositor.capture(restored) == updated
        group = first(restored).nodes["Grade 9"].node_tree.nodes["Subgroup"]
        assert group.node_tree["local"] == 42
    print("Nested compositor groups, overrides, renames, images and persistence passed")


def instance(tree, source, name, value):
    node = tree.nodes.new("CompositorNodeGroup")
    node.name = name
    node.node_tree = source.node_tree
    node.inputs["Stops"].default_value = value
    return node


def instances():
    """Each shared tree has one definition and distinct per-instance defaults."""
    source = bpy.context.scene
    target = bpy.data.scenes.new("Instances")
    tree, output = create(source)
    left = nested_group(tree, "Left")
    right = instance(tree, left, "Right", -1.5)
    inner = nested_group(left.node_tree, "Inside")
    plate = instance(tree, inner, "Plate", 1.0)
    image = inner.node_tree.nodes.new("CompositorNodeImage")
    image.image = bpy.data.images.new("Plate image", width=4, height=4, alpha=True)
    inner.node_tree.links.new(image.outputs[0], inner.node_tree.nodes["Exposure"].inputs[0])
    left.node_tree.links.new(inner.outputs[0], left.node_tree.nodes["Exposure"].inputs[0])
    tree.links.new(plate.outputs[0], left.inputs[0])
    tree.links.new(left.outputs[0], right.inputs[0])
    tree.links.new(right.outputs[0], output.inputs[0])
    base = transfer(source, target)
    rows = base["layout"][0][-1]
    assert len(rows) == 4 and rows[2:] == [[0, "Right", 1], [1, "Inside", 2]]
    assert len([k for k in base if k.endswith("/image")]) == 1
    assert compositor.images(target) == {"Plate image": image.image}
    received = first(target)
    grade = received.nodes["Left"].node_tree
    nested_tree = received.nodes["Plate"].node_tree
    assert grade != left.node_tree and grade == received.nodes["Right"].node_tree
    assert nested_tree != inner.node_tree and nested_tree == grade.nodes["Inside"].node_tree
    assert grade.users == nested_tree.users == 2
    assert received.nodes["Right"].inputs["Stops"].default_value == -1.5
    assert received.nodes["Plate"].inputs["Stops"].default_value == 1.0
    assert grade.nodes["Inside"].inputs["Stops"].default_value == 0.375
    grade["project_note"] = "local"
    nested_tree.use_fake_user = True
    groups = len(bpy.data.node_groups)

    # Editing a nested definition through one reference updates every
    # instance, without overwriting an independent override on another.
    right.inputs["Stops"].default_value = 1.5
    nested_tree.nodes["Exposure"].inputs["Exposure"].default_value = -0.75
    conflicts = set()
    merged = sync.merge("compositor/Main", base, wire(compositor.capture(source)),
                        wire(compositor.capture(target)), conflicts, mesh)
    assert not conflicts
    for scene in source, target:
        compositor.apply(scene, merged)
        assert compositor.capture(scene) == merged
        main = first(scene).nodes
        assert main["Right"].inputs["Stops"].default_value == 1.5
        for key in ("Left", "Right"):
            child = main[key].node_tree.nodes["Inside"].node_tree
            assert child == main["Plate"].node_tree
            assert child.nodes["Exposure"].inputs["Exposure"].default_value == -0.75
    left.node_tree.interface.items_tree[-1].name = "Stops renamed"
    for i in range(6):
        right.name = "A" if i % 2 == 0 else "Right"
        current = transfer(source, target)
        assert received.nodes[right.name].node_tree == grade
        assert received.nodes[right.name].inputs["Stops renamed"].default_value == 1.5
        assert grade["project_note"] == "local" and len(bpy.data.node_groups) == groups
    assert current["layout"][0][-1][2:] == rows[2:]

    # A bad alias, self-cycle, cross-branch cycle or missing dependency
    # must neither change the live graph nor strand preview data.
    for ref in (0, 1, 3, -1, True, 1.5, "2", None):
        invalid = wire(current)
        invalid["layout"][0][-1][-1][-1] = ref
        assert not compositor.valid_merge(invalid)
        reject(target, invalid)
    invalid = wire(current)
    invalid["layout"][0][-1][1][3]["Back"] = "CompositorNodeGroup"
    invalid["layout"][0][-1].append([2, "Back", 1])
    assert not compositor.valid_merge(invalid)
    reject(target, invalid)
    invalid = wire(current)
    invalid["layout"][0][-1].append(rows[-1])
    reject(target, invalid)
    for _ in range(3):
        invalid = wire(current)
        invalid[next(k for k in invalid if k.endswith("/image"))] = "Missing"
        reject(target, invalid)
    assert compositor.capture(target) == current

    # Split the first alphabetical entry. The unchanged instance must
    # retain its own local ID even when it comes later in the layout.
    split = left.node_tree.copy()
    left.node_tree = split
    split.nodes["Exposure"].label = "Split"
    transfer(source, target)
    separate = received.nodes["Left"].node_tree
    assert separate != grade and separate.nodes["Exposure"].label == "Split"
    assert received.nodes["Right"].node_tree == grade
    assert separate.nodes["Inside"].node_tree == nested_tree
    assert not grade.nodes["Exposure"].label and nested_tree.users == 4
    left.node_tree = right.node_tree
    # A detached branch is now an external owner, even without scene users.
    try:
        compositor.capture(source)
    except ValueError:
        pass
    else:
        raise AssertionError("Detached external owner was ignored")
    bpy.data.node_groups.remove(split)
    inner.node_tree.nodes["Exposure"].label = "New"
    final = transfer(source, target)
    assert separate.users == 0 and separate.nodes["Inside"].node_tree == nested_tree
    assert not nested_tree.nodes["Exposure"].label
    assert received.nodes["Right"].node_tree == received.nodes["Left"].node_tree == grade
    fresh = received.nodes["Plate"].node_tree
    assert fresh != nested_tree and fresh == grade.nodes["Inside"].node_tree
    assert fresh.nodes["Exposure"].label == "New"
    # A renamed parent can hold a reference also used outside its branch.
    # Reuse it instead of leaving a new orphan for every label change.
    wrapper = nested_group(tree, "Wrapper")
    instance(wrapper.node_tree, inner, "Via alias", -0.75)
    transfer(source, target)
    held = received.nodes["Wrapper"].node_tree
    groups = len(bpy.data.node_groups)
    for i in range(6):
        wrapper.name = f"Wrapper {i}"
        final = transfer(source, target)
        assert received.nodes[wrapper.name].node_tree == held
        assert held.nodes["Via alias"].node_tree == fresh
        assert len(bpy.data.node_groups) == groups
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "instances.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        target = bpy.data.scenes["Instances"]
        assert compositor.capture(target) == final
        restored = first(target)
        assert restored.nodes["Left"].node_tree == restored.nodes["Right"].node_tree
        assert restored.nodes["Left"].node_tree["project_note"] == "local"
    print("Repeated compositor instances, split, rejoin and external isolation passed")


def group_limits():
    """Accept eight levels and 32 children, reject an extra level or child."""
    source = bpy.context.scene
    target = bpy.data.scenes.new("Bounds")
    root, output = create(source)
    tree = root
    for level in range(8):
        node = nested_group(tree, "L/" + str(level))
        tree.links.new(node.outputs[0], output.inputs[0])
        tree = node.node_tree
        output = tree.nodes["Exposure"]
    deepest = tree
    node.inputs["Stops"].default_value = 1.125
    state = transfer(source, target)
    assert len(state["layout"][0][-1]) == 8

    def over_limit(parent):
        extra = nested_group(parent, "Excess")
        try:
            compositor.capture(source)
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized compositor graph accepted")
        parent.nodes.remove(extra)
        assert compositor.capture(source) == compositor.capture(target)

    over_limit(deepest)
    # A shallow first occurrence must not hide a ninth level on another
    # path. Check counts after expansion rather than distinct node trees.
    extra = nested_group(root, "Short")
    alias = instance(extra.node_tree, root.nodes["L/0"], "Deep", 0.0)

    def rejected():
        try:
            compositor.capture(source)
        except ValueError:
            return
        raise AssertionError("Exceeded expanded graph limits")

    rejected()
    extra.node_tree.nodes.remove(alias)
    root.nodes.remove(extra)
    aliases = [instance(root, root.nodes["L/0"], f"Duplicate {i}", 0.0) for i in range(3)]
    transfer(source, target)  # Four instances of eight groups each.
    fifth = instance(root, root.nodes["L/0"], "Fifth", 0.0)
    rejected()
    root.nodes.remove(fifth)
    padding = [deepest.nodes.new("NodeReroute") for _ in range(106)]
    rejected()  # Fewer than 150 unique nodes but over 512 expanded nodes.
    for unused in padding:
        deepest.nodes.remove(unused)
    for duplicate in aliases:
        root.nodes.remove(duplicate)
    transfer(source, target)
    print("Expanded compositor instance depth and size limits passed")
    for i in range(24):
        nested_group(root, f"Branch {i:02}")
    state = transfer(source, target)
    assert len(state["layout"][0][-1]) == 32
    over_limit(root)
    node.inputs["Stops"].default_value = -0.75
    transfer(source, target)
    obj = first(target)
    for level in range(8):
        last = obj.nodes["L/" + str(level)]
        obj = last.node_tree
    assert last.inputs["Stops"].default_value == -0.75
    print("Compositor 8 levels and 32 subgroups passed")


def integration():
    from blend_together.scene import Scene
    source = bpy.context.scene
    adapter = Scene(source, share_textures=True)
    tree, _ = create(source)
    image = tree.nodes.new("CompositorNodeImage")
    image.image = bpy.data.images.new("Delayed", width=4, height=4, alpha=True)
    one, two = (tree.nodes.new("CompositorNodeExposure") for _ in range(2))
    base = compositor.capture(source)
    for start, end in ((one, two), (two, one)):
        link = tree.links.new(start.outputs[0], end.inputs[0])
        if start == one:
            local = compositor.capture(source)
        else:
            remote = compositor.capture(source)
        tree.links.remove(link)
    conflicts = set()
    assert sync.merge("compositor/Main", base, local, remote, conflicts, mesh) == remote
    assert "compositor/Main" in conflicts

    before = adapter.capture({}, full=True)
    unsafe = tree.nodes.new("CompositorNodeOutputFile")
    after = adapter.capture(before, full=True)
    assert "compositor/Main" in adapter.warnings
    assert after["texture/Delayed"] == before["texture/Delayed"]
    tree.nodes.remove(unsafe)
    image.image.name = "Original"
    compositor.apply(source, None)
    adapter.apply(before, {"compositor/Main"}, {})
    assert "compositor/Main" in adapter.failures
    adapter.apply(before, {"texture/Delayed"}, {})
    assert not adapter.failures, adapter.failures
    assert compositor.capture(source) == base
    print("Compositor cycle prevention and delayed texture recovery passed")


def run():
    source = bpy.context.scene
    target = bpy.data.scenes.new("Peer")
    assert transfer(source, target) is None
    assert compositor.images(source) == {}
    native_defaults(source, target)
    tree, output = create(source)
    nodes = tree.nodes
    render = nodes.new("CompositorNodeRLayers")
    render.name = "Render"
    frame = nodes.new("NodeFrame")
    frame.name = "Frame/🌏"
    frame.label = "Grade"
    frame.location = (-500, 300)
    exposure = nodes.new("CompositorNodeExposure")
    exposure.name = "Grade/link/é"
    exposure.parent = frame
    exposure.location = (40, -30)
    exposure.inputs["Exposure"].default_value = 1.25
    adjust = nodes.new("CompositorNodeBrightContrast")
    adjust.inputs["Contrast"].default_value = 0.125
    glare = nodes.new("CompositorNodeGlare")
    if hasattr(glare, "glare_type"):
        glare.glare_type = "FOG_GLOW"
    else:
        glare.inputs["Type"].default_value = "Fog Glow"
    blur = nodes.new("CompositorNodeBlur")
    curves = nodes.new("CompositorNodeCurveRGB")
    curves.mapping.curves[0].points.new(0.5, 0.6)
    curves.mapping.update()
    ramp = nodes.new("CompositorNodeValToRGB" if tree.is_embedded_data else "ShaderNodeValToRGB")
    ramp.color_ramp.elements.new(0.5).color = (0.25, 0.5, 0.75, 1)
    image = nodes.new("CompositorNodeImage")
    image.image = bpy.data.images.new("Local image", width=4, height=4, alpha=True)
    reroute = nodes.new("NodeReroute")
    for a, b in zip((render, exposure, adjust, glare, blur, reroute),
                    (exposure, adjust, glare, blur, reroute, output)):
        tree.links.new(a.outputs["Image"] if a != reroute else a.outputs[0],
                       b.inputs["Image"] if b != reroute else b.inputs[0])
    image_transfer(source, target, image)
    base = transfer(source, target)
    other = first(target)
    assert other.nodes["Render"].scene == target
    assert other.nodes[image.name].image == image.image
    selected = other.nodes[exposure.name]
    selected.select = True
    other.nodes.active = selected
    pointer = selected.as_pointer()
    exposure.inputs["Exposure"].default_value = -0.75
    other.nodes[adjust.name].inputs["Contrast"].default_value = 0.5
    ours, theirs = wire(compositor.capture(source)), wire(compositor.capture(target))
    conflicts = set()
    merged = sync.merge("compositor/Main", base, ours, theirs, conflicts, None)
    assert not conflicts and len(sync.difference({"A": base}, {"A": merged})["changes"]["A"]) == 2
    for scene in (source, target):
        compositor.apply(scene, merged)
        assert compositor.capture(scene) == merged
    assert first(target).nodes[exposure.name].as_pointer() == pointer
    assert selected.select and other.nodes.active == selected
    assert exposure.inputs["Exposure"].default_value == -0.75
    assert adjust.inputs["Contrast"].default_value == 0.5
    exposure.location.x += 8
    exposure.width = 185
    moved = transfer(source, target)
    assert selected.as_pointer() == pointer
    invalid = wire(moved)
    invalid[next(k for k in invalid if k.endswith("/i/Exposure"))] = -1.5
    invalid[next(k for k in invalid if k.endswith("/width"))] = -900.0
    reject(target, invalid)

    # Removal, renaming, socket rewiring and render state.
    nodes.remove(blur)
    adjust.name = "Contrast"
    tree.links.new(adjust.outputs[0], reroute.inputs[0]).is_muted = True
    source.render.use_compositing = False
    state = transfer(source, target)
    assert not target.render.use_compositing
    assert not any(n.bl_idname == "CompositorNodeBlur" for n in other.nodes)
    for bad in ("CompositorNodeOutputFile", "ShaderNodeScript", "UnknownType"):
        invalid = wire(state)
        invalid["layout"][0][2]["Unexpected"] = bad
        reject(target, invalid)
    for suffix, bad in (("/i/Exposure", float("nan")), ("/i/Exposure", "1.5"),
                        ("/image", "Missing"), ("/parent", "Unknown")):
        field = next(k for k in state if k.endswith(suffix))
        reject(target, {**state, field: bad})
    link = next(k for k in state if "/link/" in k and isinstance(state[k], list)
                and state[k][0] == "Render")
    reject(target, {**state, link: ["Render", "Missing", False]})
    reject(target, {**state, link: [exposure.name, "Image", False]})
    reject(target, {**state, "0/base_path": "output"})
    unsafe = other.nodes.new("CompositorNodeOutputFile")
    for request in (None, state):
        try:
            compositor.apply(target, request)
        except ValueError:
            pass
        else:
            raise AssertionError("Overwrote unsupported local graph")
        assert other.nodes.get(unsafe.name) == unsafe
    other.nodes.remove(unsafe)
    assert compositor.capture(target) == state

    if hasattr(source, "compositor_effects"):
        effect_edits(source, target)
        second, final = create(source, "Bloom")
        rgb = second.nodes.new("CompositorNodeRGB")
        rgb.outputs[0].default_value = (1, 0, 0, 1)
        second.links.new(rgb.outputs[0], final.inputs[0])
        source.compositor_effects[0].enable_for_render = False
        source.compositor_effects[1].enable_for_preview = False
        stacked = transfer(source, target)
        assert len(target.compositor_effects) == 2
        assert not target.compositor_effects[1].enable_for_preview
        assert first(target) == other and not target.compositor_effects[0].show_expanded
        assert target.compositor_effects.active.node_group == other
        bloom = target.compositor_effects[1].node_group
        groups = len(bpy.data.node_groups)
        swapped = reordered(stacked)
        compositor.apply(target, swapped)
        assert compositor.capture(target) == swapped
        assert first(target) == bloom and target.compositor_effects.active.node_group == other
        assert len(bpy.data.node_groups) == groups
        conflict = wire(swapped)
        conflict["layout"][1][0] = conflict["layout"][0][0]
        reject(target, conflict)
        source.compositor_effects.remove(source.compositor_effects[0])
        transfer(source, target)
        assert len(target.compositor_effects) == 1
        assert first(target) == bloom and len(bpy.data.node_groups) == groups
        assert other["project_note"] == "local"  # Detached safely, never purged.
    compositor.apply(target, None)
    assert compositor.capture(target) is None
    assert compositor.images(target) == {}
    transfer(source, target)
    print("Compositor tests passed", bpy.app.version_string)


if __name__ == "__main__":
    run()
    bpy.ops.wm.read_factory_settings(use_empty=False)
    integration()
    bpy.ops.wm.read_factory_settings(use_empty=False)
    nested()
    bpy.ops.wm.read_factory_settings(use_empty=False)
    group_limits()
    bpy.ops.wm.read_factory_settings(use_empty=False)
    instances()
