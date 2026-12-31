# SPDX-License-Identifier: GPL-3.0-or-later
"""Active Action channels for legacy and slotted Blender animation.

One channel is one replication field. Slots are addressed via their owning
data-block, never a remote Action name. Only numeric built-in paths are allowed.
An unsupported active action is left alone, including its supported channels.
"""

import math
import re

import bpy

from . import rig, shaders

_TRANSFORMS = {"location", "scale", "rotation_quaternion", "rotation_euler", "rotation_axis_angle"}
# Keep the animation whitelist aligned with the pose fields that the rig
# adapter actually serializes. Blender versions may expose different controls.
_POSE_FIELDS = frozenset(k for k in rig._POSE if k in bpy.types.PoseBone.bl_rna.properties
                         and bpy.types.PoseBone.bl_rna.properties[k].is_animatable)
_FIELDS = {
    "OBJECT": _TRANSFORMS | {"delta_location", "delta_scale", "delta_rotation_euler",
                             "delta_rotation_quaternion", "color", "hide_render", "hide_viewport"},
    "CAMERA": {"lens", "sensor_width", "sensor_height", "shift_x", "shift_y",
               "ortho_scale", "clip_start", "clip_end", "dof.focus_distance",
               "dof.aperture_fstop", "dof.aperture_rotation", "dof.aperture_ratio"},
    "LIGHT": {"color", "energy", "shadow_soft_size", "angle", "size", "size_y",
              "spot_size", "spot_blend", "spread"},
    "MATERIAL": {"diffuse_color", "metallic", "roughness", "specular_intensity", "specular_color"},
    "WORLD": {"color"},
    "KEY": {"eval_time"},
    "NODETREE": set(),
}
_NAME = r'\["((?:[^"\\\x00]|\\["\\])+)"\]'
_BONE = re.compile(r"pose\.bones" + _NAME + r"\.(\w+)")
_CONSTRAINT = re.compile(r"(?:pose\.bones" + _NAME + r"\.)?constraints" + _NAME + r"\.influence")
_SHAPE = re.compile(r"key_blocks" + _NAME + r"\.value")
_SOCKET = re.compile(r"nodes" + _NAME + r"\.(?:inputs|outputs)\[(?:0|[1-9]\d{0,3})\]\.default_value")
_MAX_CURVES = 8192
_MAX_POINTS = 200_000
_FRAME_LIMIT = 1_048_574


def _enum(cls, name):
    return frozenset(cls.bl_rna.properties[name].enum_items.keys())


_CURVE_ENUMS = [_enum(bpy.types.FCurve, k) for k in ("extrapolation", "auto_smoothing")]
_POINT_ENUMS = [_enum(bpy.types.Keyframe, k) for k in
                ("type", "interpolation", "easing", "handle_left_type", "handle_right_type")]


def _allowed(owner, path):
    kind = owner.id_type
    if path in _FIELDS.get(kind, ()):
        return True
    if kind == "OBJECT":
        bone = _BONE.fullmatch(path)
        return bool((bone and (bone[2] in _TRANSFORMS or bone[2] in _POSE_FIELDS))
                    or _CONSTRAINT.fullmatch(path))
    if kind == "KEY":
        return bool(_SHAPE.fullmatch(path))
    if kind == "NODETREE" and owner.type == "SHADER":
        match = _SOCKET.fullmatch(path)
        if match:
            node = owner.nodes.get(bpy.utils.unescape_identifier(match[1]))
            return bool(node and node.bl_idname in shaders._TYPES)
    return False


def _validate_target(owner, path, index):
    if len(path) > 500 or not _allowed(owner, path):
        raise ValueError(f"Unsupported animation path {path[:80]}")
    try:
        prop = owner.path_resolve(path, False)
        value = owner.path_resolve(path)
    except (ValueError, KeyError) as exc:
        raise ValueError(f"Missing animation target {path[:80]}") from exc
    if prop.rna_type not in (bpy.types.FloatProperty, bpy.types.IntProperty, bpy.types.BoolProperty):
        raise ValueError("Non-numeric animation target")
    count = 1 if isinstance(value, (float, int)) else len(value)
    if not 0 <= index < count:
        raise ValueError("Invalid animation channel index")


def _channels(owner):
    """Return a legacy Action or only this owner's channel bag."""
    ad = owner.animation_data
    if not ad or not ad.action:
        return None
    action = ad.action
    if action.library or not action.is_editable or action.override_library or ad.use_tweak_mode:
        raise ValueError("Linked actions and NLA tweak mode are unsupported")
    if not hasattr(action, "slots"):
        if action.users - int(action.use_fake_user) > 1:
            raise ValueError("Shared animation channels require single-user actions")
        return action
    slot = ad.action_slot
    if not slot:
        if action.slots:
            raise ValueError("Select an action slot")
        return None
    if any(user != owner for user in slot.users()):
        raise ValueError("Shared animation channels require single-user slots")
    if not action.layers or not action.layers[0].strips:
        return None
    if len(action.layers) != 1 or len(action.layers[0].strips) != 1:
        raise ValueError("Multiple action layers or strips are unsupported")
    strip = action.layers[0].strips[0]
    if strip.type != "KEYFRAME":
        raise ValueError("Expected a keyframe strip")
    return strip.channelbag(slot)


def _read_point(p):
    return [*p.co, *p.handle_left, *p.handle_right, p.back, p.amplitude, p.period,
            p.type, p.interpolation, p.easing, p.handle_left_type, p.handle_right_type]


def capture(owner):
    """Return flat JSON-safe F-curves or None when no active channels exist."""
    data = _channels(owner)
    if not data or not data.fcurves:
        return None
    if len(data.fcurves) > _MAX_CURVES:
        raise ValueError("Too many animation channels")
    state = {}
    count = 0
    for curve in data.fcurves:
        if curve.modifiers or curve.sampled_points or curve.driver:
            raise ValueError("Unsupported modified or sampled F-curve")
        _validate_target(owner, curve.data_path, curve.array_index)
        count += len(curve.keyframe_points)
        if count > _MAX_POINTS:
            raise ValueError("Too many keyframes")
        key = f"{curve.array_index}:{curve.data_path}"
        group = curve.group.name if curve.group else ""
        points = [_read_point(p) for p in curve.keyframe_points]
        if any(not all(math.isfinite(x) for x in p[:9]) for p in points):
            raise ValueError("Non-finite animation data")
        state[key] = [curve.extrapolation, curve.auto_smoothing, curve.mute, group, points]
    return state


def _enums(values, choices):
    return all(isinstance(v, str) and v in allowed for v, allowed in zip(values, choices))


def _validate(owner, state):
    if not isinstance(state, dict) or not state or len(state) > _MAX_CURVES:
        raise ValueError("Invalid animation state")
    total = 0
    for key, channel in state.items():
        if not isinstance(key, str) or not re.fullmatch(r"[0-9]:.+", key, re.DOTALL):
            raise ValueError("Invalid channel name")
        _validate_target(owner, key[2:], int(key[0]))
        if (not isinstance(channel, list) or len(channel) != 5
                or not _enums(channel[:2], _CURVE_ENUMS) or type(channel[2]) is not bool
                or not isinstance(channel[3], str) or "\0" in channel[3]
                or len(channel[3].encode()) >= 64 or not isinstance(channel[4], list)):
            raise ValueError("Invalid F-curve")
        total += len(channel[4])
        if total > _MAX_POINTS:
            raise ValueError("Too many keyframes")
        last_frame = -math.inf
        for p in channel[4]:
            if (not isinstance(p, list) or len(p) != 14
                    or not all(type(x) in (float, int) and abs(x) <= 3.4028234e38 for x in p[:9])
                    or not _enums(p[9:], _POINT_ENUMS) or p[7] < 0
                    or not last_frame < p[0] or abs(p[0]) > _FRAME_LIMIT):
                raise ValueError("Invalid keyframe")
            last_frame = p[0]


def _write_curve(owner, data, curve, channel):
    extrapolation, smoothing, mute, group, points = channel
    if (curve.group.name if curve.group else "") != group:
        curve.group = (data.groups.get(group) or data.groups.new(group)) if group else None
    curve.extrapolation = extrapolation
    curve.auto_smoothing = smoothing
    curve.mute = mute
    keys = curve.keyframe_points
    if len(keys) != len(points):
        keys.clear()
        if points:
            keys.add(len(points))
    for p, values in zip(keys, points):
        p.co = values[:2]
        p.back, p.amplitude, p.period = values[6:9]
        p.type, p.interpolation, p.easing, p.handle_left_type, p.handle_right_type = values[9:]
        p.handle_left = values[2:4]
        p.handle_right = values[4:6]
    curve.update_autoflags(owner)
    curve.update()


def apply(owner, state):
    """Update an owner's active slot in place. Validate the entire update first."""
    if owner.library or not owner.is_editable or owner.override_library:
        raise ValueError("Animation owner is not locally editable")
    current = capture(owner)
    if current == state:
        return
    ad = owner.animation_data
    if ad and ad.use_tweak_mode:
        raise ValueError("Exit NLA tweak mode before editing animation")
    if state is None:
        # Keep the action recoverable without clearing local NLA tracks or drivers.
        if ad.action.users == 1:
            ad.action.use_fake_user = True
        ad.action = None
        owner.update_tag()
        return
    _validate(owner, state)
    if not ad:
        ad = owner.animation_data_create()
    if not ad.action:
        ad.action = bpy.data.actions.new(owner.name + "Action")
    data = _channels(owner)
    if data is None:
        first = next(iter(state))
        ad.action.fcurve_ensure_for_datablock(owner, first[2:], index=int(first[0]))
        data = _channels(owner)
    existing = {f"{c.array_index}:{c.data_path}": c for c in data.fcurves}
    for key, curve in existing.items():
        if key not in state:
            data.fcurves.remove(curve)
    for key, channel in state.items():
        if current and current.get(key) == channel:
            continue
        curve = existing.get(key) or data.fcurves.new(key[2:], index=int(key[0]))
        _write_curve(owner, data, curve, channel)
    ad.action.update_tag()
    owner.update_tag()
