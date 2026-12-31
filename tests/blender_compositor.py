# SPDX-License-Identifier: GPL-3.0-or-later
"""Background compositor round trips on Blender 4.2+, including 5.3 effects."""

import json
from pathlib import Path
import sys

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
