# SPDX-License-Identifier: GPL-3.0-or-later
"""Run in Blender with -b --factory-startup --python-exit-code 1."""

import copy
import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import animation, rig, session, sync


def roundtrip(source, target):
    state = json.loads(json.dumps(animation.capture(source), allow_nan=False))
    assert state
    animation.apply(target, state)
    actual = animation.capture(target)
    assert actual == state, (actual, state)
    return state


def rejects(owner, state):
    try:
        animation.apply(owner, state)
    except ValueError:
        return
    raise AssertionError("Invalid animation update accepted")


def channels():
    obj = bpy.data.objects["Cube"]
    other = bpy.data.objects.new("Replica", None)
    bpy.context.scene.collection.objects.link(other)
    assert animation.capture(other) is None
    for frame, x in [(1, 0), (12, -4), (30, 7)]:
        obj.location = (x, x / 2, 1)
        obj.keyframe_insert(data_path="location", frame=frame, group="Animation")
    obj.keyframe_insert(data_path="hide_render", frame=11)
    fc = animation._channels(obj).fcurves.find("location", index=0)
    fc.extrapolation = "LINEAR"
    point = fc.keyframe_points[0]
    point.handle_right_type = "FREE"
    point.handle_right = (2.5, 1.25)
    point.type = "EXTREME"
    point = fc.keyframe_points[1]
    point.interpolation = "ELASTIC"
    point.easing = "EASE_IN_OUT"
    point.amplitude = 0.125
    point.period = 0.75
    fc.update()
    initial = roundtrip(obj, other)
    for frame in (0, 3, 10, 15, 42):
        bpy.context.scene.frame_set(frame)
        assert tuple(other.location) == tuple(obj.location), frame

    # Disjoint channels can be merged, with unchanged channel identities retained.
    before_y = animation._channels(other).fcurves.find("location", index=1).as_pointer()
    obj.location.x = 5
    obj.keyframe_insert(data_path="location", index=0, frame=10)
    other.scale.z = 2
    other.keyframe_insert(data_path="scale", index=2, frame=1)
    left, right = animation.capture(obj), animation.capture(other)
    conflicts = set()
    merged = sync.merge("animation/Cube", initial, left, right, conflicts, None)
    assert not conflicts and merged["0:location"] == left["0:location"] and "2:scale" in merged
    animation.apply(other, merged)
    assert animation.capture(other) == merged
    assert animation._channels(other).fcurves.find("location", index=1).as_pointer() == before_y
    obj.keyframe_delete(data_path="location", index=0, frame=12)
    roundtrip(obj, other)
    assert "2:scale" not in animation.capture(other)
    stable = animation.capture(other)
    for bad in ("0:animation_data.action.name", "0:location[0]", "4:location",
                '0:["custom_property"]', '0:pose.bones["Missing"].scale'):
        rejects(other, {bad: stable["0:location"]})
    for k, invalid in ((0, float("nan")), (6, float("inf")), (10, "UNKNOWN")):
        bad = copy.deepcopy(stable)
        bad["0:location"][-1][0][k] = invalid
        rejects(other, bad)
        assert animation.capture(other) == stable
    action = other.animation_data.action
    animation.apply(other, None)
    assert animation.capture(other) is None and action.use_fake_user
    modifier = fc.modifiers.new("NOISE")
    rejects(obj, None)
    assert fc.modifiers[0] == modifier
    fc.modifiers.remove(modifier)


def pose_and_keys():
    bpy.ops.object.armature_add()
    arm = bpy.context.object
    bone = arm.pose.bones[0]
    bone.name = 'Arm "L" / 目'
    other = bpy.data.objects.new("Pose replica", arm.data.copy())
    bpy.context.scene.collection.objects.link(other)
    bpy.context.view_layer.update()
    bone.rotation_quaternion.y = 0.25
    bone.keyframe_insert(data_path="rotation_quaternion", frame=6)
    constraint = bone.constraints.new("LIMIT_ROTATION")
    constraint.name = "Limit"
    other.pose.bones[0].constraints.new("LIMIT_ROTATION").name = constraint.name
    constraint.keyframe_insert(data_path="influence", frame=6)
    roundtrip(arm, other)

    a, b = [bpy.data.objects.new(n, bpy.data.meshes.new(n)) for n in ("A", "B")]
    for obj in (a, b):
        obj.shape_key_add(name="Basis")
        obj.shape_key_add(name="Blink")
    key = a.data.shape_keys.key_blocks["Blink"]
    key.value = 0.25
    key.keyframe_insert(data_path="value", frame=2)
    roundtrip(a.data.shape_keys, b.data.shape_keys)


def bendy_bones():
    bpy.ops.object.armature_add()
    arm = bpy.context.object
    bone = arm.pose.bones[0]
    bone.name = 'Control "R" / 目'
    bone.bone.bbone_segments = 4
    other = bpy.data.objects.new("Bendy replica", arm.data.copy())
    bpy.context.scene.collection.objects.link(other)
    bpy.context.view_layer.update()
    props = bone.bl_rna.properties
    fields = [k for k in rig._POSE if hasattr(bone, k) and props[k].is_animatable]
    assert {"bbone_scalein", "bbone_rollin", "ik_stretch", "ik_max_y"} <= set(fields)
    for frame, amount in ((1, 0.125), (12, 0.75)):
        bone.location.x = amount
        bone.keyframe_insert(data_path="location", index=0, frame=frame)
        for field in fields:
            if field == "bbone_scalein":
                # Only one axis is animated. A local change to another axis
                # must still reach a peer whose playhead is on another frame.
                bone.bbone_scalein[2] = amount
                bone.keyframe_insert(data_path=field, index=2, frame=frame)
                continue
            value = (frame == 12 if props[field].type == "BOOLEAN" else
                     -amount if field.startswith("ik_min_") else amount)
            if props[field].array_length:
                value = [value] * props[field].array_length
            setattr(bone, field, value)
            assert bone.keyframe_insert(data_path=field, frame=frame)
    channels = roundtrip(arm, other)
    topic, action = "rig/" + arm.name, "anim/object/" + arm.name
    field = "pose/" + bone.name
    for frame in (1, 5, 12):
        bpy.context.scene.frame_set(frame)
        state = rig.capture(arm)
        assert rig.capture(other)[field] == state[field]
        if frame == 1:
            initial = {topic: state, action: channels}
    assert initial[topic][field]["ik_stretch"] != state[field]["ik_stretch"]
    bone.bbone_scalein[0] = 2.5
    latest = {topic: rig.capture(arm), action: channels}
    expected = copy.deepcopy(initial[topic][field])
    expected["bbone_scalein"][0] = 2.5
    filtered = session._with_evaluation(latest, initial, {topic})
    assert filtered[topic][field] == expected
    assert latest[topic][field]["bbone_scalein"][2] == 0.75
    assert initial[topic][field]["bbone_scalein"][0] != 2.5
    bad = {f'0:{bone.path_from_id()}["custom"]': next(iter(channels.values()))}
    rejects(other, bad)
    assert animation.capture(other) == channels
    print("Bendy Bone, IK and pose control animation passed", len(fields), "properties")


def material_and_camera():
    src, dst = [bpy.data.materials.new(name) for name in ("Stone", "Stone B")]
    if bpy.app.version < (5, 0, 0):
        src.use_nodes = dst.use_nodes = True
    src.keyframe_insert(data_path="diffuse_color", frame=1)
    roundtrip(src, dst)
    roughness = src.node_tree.nodes["Principled BSDF"].inputs["Roughness"]
    roughness.default_value = 0.3
    roughness.keyframe_insert(data_path="default_value", frame=12)
    roundtrip(src.node_tree, dst.node_tree)
    for blocks, field, args in [(bpy.data.cameras, "dof.aperture_fstop", ()),
                                (bpy.data.lights, "energy", ("POINT",)),
                                (bpy.data.worlds, "color", ())]:
        a, b = [blocks.new(name, *args) for name in ("A", "B")]
        a.keyframe_insert(data_path=field, frame=1)
        roundtrip(a, b)


def slots():
    if not hasattr(bpy.types, "ActionSlot"):
        return
    one, two = [bpy.data.objects.new(name, None) for name in ("One", "Two")]
    one.keyframe_insert(data_path="scale", frame=4)
    action = one.animation_data.action
    ad = two.animation_data_create()
    ad.action = action
    ad.action_slot = action.slots.new("OBJECT", "Two")
    two.keyframe_insert(data_path="location", frame=2)
    state = animation.capture(one)
    before = animation.capture(two)
    assert state.keys() != before.keys()
    animation.apply(two, state)
    assert animation.capture(one) == animation.capture(two) == state
    animation.apply(two, None)
    assert animation.capture(one) == state and animation.capture(two) is None


channels()
pose_and_keys()
bendy_bones()
material_and_camera()
slots()
print("Animation tests passed")
