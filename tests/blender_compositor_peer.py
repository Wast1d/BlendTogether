# SPDX-License-Identifier: GPL-3.0-or-later
"""Join a compositing scene, then adjust two independent nodes at once."""
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from peer_race import p, barrier, start, race
from blender_compositor import create, first
from blend_together import compositor, register, unregister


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
        tree.links.new(grade.outputs[0], target.inputs[0])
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
    barrier("ok")
    print(p.role, "compositor initial join and simultaneous updates passed")


register()
try:
    run()
finally:
    unregister()
