# SPDX-License-Identifier: GPL-3.0-or-later
"""Join a compositing scene, then adjust two independent nodes at once."""
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from peer_race import p, barrier, start, race
from blender_compositor import create, first, instance, nested_group
from blend_together import compositor, register, textures, unregister


def run():
    scene = bpy.context.scene
    if p.host:
        tree, target = create(scene)
        source = tree.nodes.new("CompositorNodeImage")
        source.name = "Plate"
        source.image = bpy.data.images.new("Plate", width=8, height=8, alpha=True)
        source.image.pixels[0] = 1.0
        source.image.update()
        light = tree.nodes.new("CompositorNodeExposure")
        light.name = "Exposure"
        grade = tree.nodes.new("CompositorNodeBrightContrast")
        grade.name = "Grade"
        tree.links.new(source.outputs[0], light.inputs[0])
        tree.links.new(light.outputs[0], grade.inputs[0])
        subgraph = nested_group(tree, "Finishing")
        tree.links.new(grade.outputs[0], subgraph.inputs[0])
        copy = instance(tree, subgraph, "Second pass", -0.5)
        tree.links.new(subgraph.outputs[0], copy.inputs[0])
        tree.links.new(copy.outputs[0], target.inputs[0])
        nested = nested_group(subgraph.node_tree, "Foreground")
        instance(tree, nested, "Matte control", 0.125)
        matte = nested.node_tree.nodes.new("CompositorNodeImage")
        matte.name = "Matte"
        matte.image = bpy.data.images.new("Matte", width=4, height=4, alpha=True)
        matte.image.pixels[1] = 1.0
        matte.image.update()
        tint = nested.node_tree.nodes.new("CompositorNodeBrightContrast")
        tint.name = "Grade"
        nested.node_tree.links.new(matte.outputs[0], tint.inputs[0])
        nested.node_tree.links.new(tint.outputs[0], nested.node_tree.nodes["Exposure"].inputs[0])
        outer = subgraph.node_tree
        over = outer.nodes.new("CompositorNodeAlphaOver")
        background, foreground = [s for s in over.inputs if s.type == "RGBA"]
        input_node = next(n for n in outer.nodes if n.bl_idname == "NodeGroupInput")
        outer.links.new(input_node.outputs[0], background)
        outer.links.new(nested.outputs[0], foreground)
        outer.links.new(over.outputs[0], outer.nodes["Exposure"].inputs[0])
    room = start(share_textures=True)
    plate = first(scene).nodes["Plate"].image
    assert plate and plate.pixels[0] == 1.0 and (p.host or plate.packed_file)
    assert compositor.capture(scene) == room.replica.server["compositor/Main"]

    def adjust():
        nodes = first(scene).nodes
        if p.host:
            nodes["Exposure"].inputs["Exposure"].default_value = 1.25
        else:
            nodes["Grade"].inputs["Contrast"].default_value = 0.375
        first(scene).update_tag()

    race("adjust", adjust)
    nodes = first(scene).nodes
    assert nodes["Exposure"].inputs["Exposure"].default_value == 1.25
    assert nodes["Grade"].inputs["Contrast"].default_value == 0.375
    assert compositor.capture(scene) == room.replica.server["compositor/Main"]

    def nested_adjust():
        outer = first(scene).nodes["Finishing"]
        inner = outer.node_tree.nodes["Foreground"]
        image = inner.node_tree.nodes["Matte"].image
        assert image and image.pixels[1] == 1.0 and (p.host or image.packed_file)
        if p.host:
            inner.inputs["Stops"].default_value = 0.75
            outer.node_tree.update_tag()
        else:
            inner.node_tree.nodes["Grade"].inputs["Contrast"].default_value = 0.875
            inner.node_tree.update_tag()

    race("nested", nested_adjust)
    inner = first(scene).nodes["Finishing"].node_tree.nodes["Foreground"]
    assert inner.inputs["Stops"].default_value == 0.75
    assert inner.node_tree.nodes["Grade"].inputs["Contrast"].default_value == 0.875
    assert first(scene).nodes["Grade"].inputs["Contrast"].default_value == 0.375
    assert compositor.capture(scene) == room.replica.server["compositor/Main"]

    def overrides():
        tree = first(scene)
        nodes = tree.nodes
        if p.host:
            nodes["Finishing"].inputs["Stops"].default_value = 0.625
        else:
            nodes["Second pass"].inputs["Stops"].default_value = -0.25
        tree.update_tag()

    race("overrides", overrides)
    nodes = first(scene).nodes
    assert nodes["Finishing"].node_tree == nodes["Second pass"].node_tree
    assert nodes["Finishing"].inputs["Stops"].default_value == 0.625
    assert nodes["Second pass"].inputs["Stops"].default_value == -0.25
    matte = nodes["Matte control"]
    assert matte.node_tree == nodes["Second pass"].node_tree.nodes["Foreground"].node_tree
    assert matte.inputs["Stops"].default_value == 0.125
    assert matte.node_tree.nodes["Grade"].inputs["Contrast"].default_value == 0.875
    assert compositor.capture(scene) == room.replica.server["compositor/Main"]
    print(p.role, "Repeated compositor references and independent overrides passed", flush=True)

    # Paint neighbouring pixels inside the same tile on both the root plate
    # and a nested image. Each response can replace the original data-block.
    def images():
        tree = first(scene)
        inner = tree.nodes["Finishing"].node_tree.nodes["Foreground"]
        return tree.nodes["Plate"].image, inner.node_tree.nodes["Matte"].image

    def paint():
        for image in images():
            image.pixels[4 if p.host else 9] = 1.0
            image.update()
            room.adapter.refresh.add("texture/" + image.name)

    race("paint", paint)
    for image in images():
        assert image.pixels[4] == 1.0 and image.pixels[9] == 1.0
        assert textures.capture(image) == room.replica.server["texture/" + image.name]
    print(p.role, "Same-tile painting of plate and nested matte passed", flush=True)
    barrier("ok")
    print(p.role, "compositor initial join and simultaneous updates passed")


register()
try:
    run()
finally:
    unregister()
