# SPDX-License-Identifier: GPL-3.0-or-later
"""Armature rest rigs, pose channels, common constraints and sparse skin weights.

Only the structural edit pass requires Blender operators. The skeleton is one
atomic field; each pose channel, constraint stack and vertex group is separate.
The owner object must be linked before applying incoming data.
"""

from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import math
from struct import Struct

import bpy
import numpy as np
from mathutils import Matrix

from . import mesh

_MAX_BONES = 4096
_MAX_WEIGHTS = 4_000_000
_PAIR = Struct("<If")
_RIG = ("pose_position", "display_type", "show_names", "show_axes", "show_bone_custom_shapes")
_BONE = """
    use_inherit_rotation use_envelope_multiply use_deform inherit_scale
    use_local_location use_relative_parent envelope_distance envelope_weight
    head_radius tail_radius bbone_segments bbone_x bbone_z
""".split()
_POSE = """
    lock_location lock_rotation lock_rotation_w lock_rotations_4d lock_scale
    lock_ik_x lock_ik_y lock_ik_z use_ik_limit_x use_ik_limit_y use_ik_limit_z
    ik_min_x ik_max_x ik_min_y ik_max_y ik_min_z ik_max_z ik_stiffness_x
    ik_stiffness_y ik_stiffness_z ik_stretch ik_rotation_weight ik_linear_weight
    bbone_rollin bbone_rollout bbone_curveinx bbone_curveinz
    bbone_curveoutx bbone_curveoutz bbone_easein bbone_easeout bbone_scalein bbone_scaleout
    custom_shape_scale_xyz custom_shape_translation custom_shape_rotation_euler
    custom_shape_wire_width use_custom_shape_bone_size
""".split()
_ROT = {"QUATERNION": "rotation_quaternion", "AXIS_ANGLE": "rotation_axis_angle"}
_ROT_MODES = set(bpy.types.PoseBone.bl_rna.properties["rotation_mode"].enum_items.keys())
_CONSTRAINTS = {
    "IK", "COPY_LOCATION", "COPY_ROTATION", "COPY_SCALE", "COPY_TRANSFORMS",
    "LIMIT_LOCATION", "LIMIT_ROTATION", "LIMIT_SCALE", "LIMIT_DISTANCE",
    "DAMPED_TRACK", "TRACK_TO", "LOCKED_TRACK", "CHILD_OF", "STRETCH_TO",
}
_CONSTRAINT_SETTINGS = """
    subtarget pole_subtarget space_subtarget influence owner_space target_space mute
    iterations chain_count pole_angle weight orient_weight use_tail reference_axis
    use_location use_rotation use_stretch ik_type limit_mode distance use_bbone_shape
    head_tail use_offset use_add euler_order mix_mode use_transform_limit use_make_uniform
    power track_axis up_axis lock_axis use_target_z
    remove_target_shear rest_length bulge volume keep_axis inverse_matrix
""".split() + [
    prefix + axis for axis in "xyz" for prefix in (
        "lock_location_", "lock_rotation_", "use_", "invert_", "min_", "max_",
        "use_min_", "use_max_", "use_limit_", "use_location_", "use_rotation_", "use_scale_"
    )
]
_TARGETS = ("target", "pole_target", "space_object")
_SKIN = """
    show_viewport show_render show_in_editmode show_on_cage use_bone_envelopes
    use_vertex_groups use_deform_preserve_volume use_multi_modifier vertex_group invert_vertex_group
""".split()


def _guard(obj, kind):
    if (obj.type != kind or obj.data.is_editmode or any(
        block.library or not block.is_editable or block.override_library for block in (obj, obj.data)
    )):
        raise ValueError(f"{kind} requires local data outside Edit Mode")


def _name(name):
    if not isinstance(name, str) or not name or "\0" in name or len(name.encode()) > 63:
        raise ValueError("Invalid bone, group or constraint name")
    return name


def _plain(value):
    if isinstance(value, (str, int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Non-finite rig property")
        return value
    return [_plain(item) for item in value]


def _read(block, props):
    return {k: _plain(getattr(block, k)) for k in props if hasattr(block, k)}


def _write(block, props, state):
    for k in props:
        if k not in state or not hasattr(block, k):
            continue
        value = _plain(state[k])
        if _plain(getattr(block, k)) != value:
            setattr(block, k, Matrix(value) if k == "inverse_matrix" else value)


def _rest(data):
    result = {}
    for bone in data.bones:
        _, roll = bpy.types.Bone.AxisRollFromMatrix(bone.matrix_local.to_3x3())
        result[bone.name] = [bone.parent.name if bone.parent else "", bool(bone.use_connect),
                             list(bone.head_local), list(bone.tail_local), roll]
    return result


def _finite(n):
    return type(n) in (float, int) and abs(n) <= 1e9


def _validate_rest(rest):
    if not isinstance(rest, dict) or len(rest) > _MAX_BONES:
        raise ValueError("Invalid skeleton size")
    for name, row in rest.items():
        _name(name)
        parent, connected, head, tail, roll = row
        if (not isinstance(parent, str) or (parent and parent not in rest)
                or type(connected) is not bool or (connected and not parent)
                or len(head) != 3 or len(tail) != 3 or not all(_finite(n) for n in [*head, *tail, roll])
                or math.dist(head, tail) < 1e-6):
            raise ValueError("Invalid bone or missing parent")
    checked = set()
    for name, (parent, connected, head, *_) in rest.items():
        if connected and math.dist(head, rest[parent][3]) > 1e-4:
            raise ValueError("Connected bone does not meet its parent")
        chain = set()
        while name and name not in checked:
            if name in chain:
                raise ValueError("Cyclic bone parents")
            chain.add(name)
            name = rest[name][0]
        checked.update(chain)


def _same_rest(current, target):
    if current.keys() != target.keys():
        return False
    for name, (parent, connected, head, tail, roll) in target.items():
        p, c, h, t, r = current[name]
        if (p != parent or c != connected or math.dist(h, head) > 1e-5
                or math.dist(t, tail) > 1e-5 or abs(math.remainder(r - roll, math.tau)) > 1e-5):
            return False
    return True


@contextmanager
def _edit_only(obj, rest):
    context = bpy.context
    layer = context.view_layer
    layer.update()
    if (context.mode != "OBJECT" or obj.mode != "OBJECT" or obj.name not in layer.objects
            or not obj.visible_get() or obj.hide_select):
        raise ValueError("Rest updates need a visible, selectable armature and Object Mode")
    old = layer.objects.active
    selected = [other for other in layer.objects if other.select_get()]
    try:
        # Isolate the target from Blender's multi-object editing behavior.
        for other in selected:
            other.select_set(False)
        obj.select_set(True)
        layer.objects.active = obj
        if not bpy.ops.object.mode_set.poll():
            raise ValueError("Unable to edit armature")
        # Blender evaluates the dependency graph on leaving Edit Mode.
        # Release references to retiring bones before they become dangling IK targets.
        retired = set(obj.data.bones.keys()) - rest.keys()
        detached = []
        if retired:
            for pose in obj.pose.bones:
                for c in pose.constraints:
                    for ref, sub in (("target", "subtarget"), ("pole_target", "pole_subtarget")):
                        if getattr(c, ref, None) == obj and getattr(c, sub, "") in retired:
                            detached.append((c, sub, getattr(c, sub)))
                            setattr(c, sub, "")
        try:
            if "FINISHED" not in bpy.ops.object.mode_set(mode="EDIT"):
                raise ValueError("Unable to edit armature")
        except Exception:
            for c, sub, value in detached:
                setattr(c, sub, value)
            raise
        yield obj.data.edit_bones
    finally:
        if obj.mode == "EDIT":
            bpy.ops.object.mode_set(mode="OBJECT")
        obj.select_set(False)
        for other in selected:
            other.select_set(True)
        layer.objects.active = old


def _update_rest(obj, rest):
    if _same_rest(_rest(obj.data), rest):
        return
    if sum(other.data == obj.data for other in bpy.data.objects) > 1:
        raise ValueError("Rest updates require a single-user armature")
    with _edit_only(obj, rest) as edit:
        for bone in list(edit):
            bone.use_connect = False
            bone.parent = None
        for bone in list(edit):
            if bone.name not in rest:
                edit.remove(bone)
        for name, (_, _, head, tail, roll) in rest.items():
            bone = edit.get(name) or edit.new(name)
            bone.head, bone.tail, bone.roll = head, tail, roll
        for name, (parent, connected, *_) in rest.items():
            if parent:
                edit[name].parent = edit[parent]
                edit[name].use_connect = connected


def _constraints(pose):
    if any(c.type not in _CONSTRAINTS for c in pose.constraints):
        return None  # Preserve mixed stacks including their ordering locally.
    return [
        {"name": c.name, "type": c.type, "props": _read(c, _CONSTRAINT_SETTINGS),
         "refs": {k: getattr(c, k).name if getattr(c, k) else ""
                  for k in _TARGETS if hasattr(c, k)}}
        for c in pose.constraints
    ]


def _target(name):
    if not name:
        return None
    if not isinstance(name, str) or "\0" in name:
        raise ValueError("Invalid rig target")
    target = bpy.context.scene.objects.get(name)
    if target is None:
        raise ValueError(f"Missing rig target {name}")
    return target


def _check_constraints(items):
    if items is None:
        return
    if not isinstance(items, list) or len(items) > 64:
        raise ValueError("Invalid constraint stack")
    names = set()
    for item in items:
        name = _name(item["name"])
        if item["type"] not in _CONSTRAINTS or name in names:
            raise ValueError("Invalid constraint type or duplicate name")
        names.add(name)
        for k in _TARGETS:
            _target(item["refs"].get(k))


def _apply_constraints(pose, items):
    stack = pose.constraints
    if items is None or any(c.type not in _CONSTRAINTS for c in stack):
        return
    wanted = {item["name"]: item["type"] for item in items}
    for c in list(stack):
        if wanted.get(c.name) != c.type:
            stack.remove(c)
    for i, item in enumerate(items):
        name = item["name"]
        c = stack.get(name)
        if c is None:
            c = stack.new(item["type"])
            c.name = name
        if stack.find(name) != i:
            stack.move(stack.find(name), i)
        for k in _TARGETS:
            if hasattr(c, k) and k in item["refs"]:
                target = _target(item["refs"][k])
                if getattr(c, k) != target:
                    setattr(c, k, target)
        _write(c, _CONSTRAINT_SETTINGS, item["props"])


def capture(obj):
    """Snapshot an armature object in Object or Pose Mode."""
    _guard(obj, "ARMATURE")
    state = {"rest": _rest(obj.data), "display": _read(obj.data, _RIG)}
    _validate_rest(state["rest"])
    for bone in obj.data.bones:
        name = bone.name
        pose = obj.pose.bones[name]
        state["bone/" + name] = _read(bone, _BONE)
        state["pose/" + name] = _read(pose, _POSE)
        state["location/" + name] = _plain(pose.location)
        state["scale/" + name] = _plain(pose.scale)
        mode = pose.rotation_mode
        state["rotation/" + name] = [mode, _plain(getattr(pose, _ROT.get(mode, "rotation_euler")))]
        state["shape/" + name] = [
            pose.custom_shape.name if pose.custom_shape else "",
            pose.custom_shape_transform.name if pose.custom_shape_transform else "",
        ]
        state["constraints/" + name] = _constraints(pose)
    return state


def apply(obj, state):
    """Apply a complete merged skeleton, reusing existing pose bones by name."""
    _guard(obj, "ARMATURE")
    rest = state["rest"]
    _validate_rest(rest)
    # Validate channels, dependencies and the complete skeleton before entering
    # Edit Mode, because a failed Edit Mode operation cannot be rolled back.
    if not isinstance(state.get("display"), dict):
        raise ValueError("Missing armature settings")
    for name in rest:
        for key in ("bone/", "pose/"):
            if not isinstance(state.get(key + name), dict):
                raise ValueError("Missing bone settings")
        mode, rotation = state["rotation/" + name]
        channels = (state["location/" + name], state["scale/" + name], rotation)
        if (mode not in _ROT_MODES or len(rotation) != (4 if mode in _ROT else 3)
                or len(channels[0]) != 3 or len(channels[1]) != 3
                or not all(_finite(n) for channel in channels for n in channel)):
            raise ValueError("Invalid pose channels")
        _, control = state.get("shape/" + name, ("", ""))
        if control and control not in rest:
            raise ValueError("Missing custom shape bone")
        _check_constraints(state.get("constraints/" + name))
    _update_rest(obj, rest)
    _write(obj.data, _RIG, state["display"])
    for name in rest:
        bone, pose = obj.data.bones[name], obj.pose.bones[name]
        _write(bone, _BONE, state["bone/" + name])
        _write(pose, _POSE, state["pose/" + name])
        mode, rotation = state["rotation/" + name]
        channels = {"location": state["location/" + name], "scale": state["scale/" + name],
                    "rotation_mode": mode, _ROT.get(mode, "rotation_euler"): rotation}
        _write(pose, channels.keys(), channels)
        if "shape/" + name in state:
            shape, transform = state["shape/" + name]
            if not shape or shape in bpy.data.objects:
                pose.custom_shape = bpy.data.objects.get(shape) if shape else None
            pose.custom_shape_transform = obj.pose.bones.get(transform) if transform else None
        _apply_constraints(pose, state.get("constraints/" + name))
    obj.update_tag()


def _identity(data):
    # Compare raw connectivity so zlib implementation differences are immaterial.
    counts = mesh._counts(data)
    indices = np.empty(mesh._topology_bytes(counts) // 4, "<i4")
    mesh._indices(data, indices, "foreach_get")
    return [counts, sha256(indices).hexdigest()]


def _skin_modifiers(obj):
    return [
        {"name": m.name, "index": i, "target": m.object.name if m.object else "",
         "props": _read(m, _SKIN)}
        for i, m in enumerate(obj.modifiers) if m.type == "ARMATURE"
    ]


def capture_skin(obj):
    """Sparse weights per group, plus armature modifier targets and stack indices."""
    _guard(obj, "MESH")
    modifiers = _skin_modifiers(obj)
    names = [g.name for g in obj.vertex_groups]
    if len(names) > _MAX_BONES or len(modifiers) > 32:
        raise ValueError("Too many vertex groups or armature modifiers")
    if not names and not modifiers:
        return None
    # Group names define weights. Keep the local UI group order and active index.
    state = {"modifiers": modifiers, "groups": sorted(names), "layout": _identity(obj.data)}
    blocks = [bytearray() for _ in names]
    total = 0
    if names:
        for vertex in obj.data.vertices:
            for assignment in vertex.groups:
                if assignment.group >= len(names) or total >= _MAX_WEIGHTS:
                    raise ValueError("Unexpected or oversized skin data")
                blocks[assignment.group].extend(_PAIR.pack(vertex.index, assignment.weight))
                total += 1
    for group, block in zip(obj.vertex_groups, blocks):
        state["group/" + group.name] = [group.lock_weight, len(block) // _PAIR.size, mesh._pack(block)]
    return state


def _weights(obj, state, count=None):
    return _weight_blocks(state, len(obj.data.vertices) if count is None else count)


def _weight_blocks(state, count):
    names = state["groups"]
    if len(names) > _MAX_BONES or len(set(names)) != len(names):
        raise ValueError("Invalid vertex groups")
    total = 0
    for name in names:
        locked, size, packed = state["group/" + _name(name)]
        if type(size) is not int or not 0 <= size <= count or type(locked) is not bool:
            raise ValueError("Invalid group size")
        total += size
        if total > _MAX_WEIGHTS:
            raise ValueError("Too many skin weights")
        raw = mesh._unpack(packed, size * _PAIR.size)
        data = np.frombuffer(raw, dtype=[("vertex", "<u4"), ("weight", "<f4")])
        vertices, weights = data["vertex"], data["weight"]
        if (size and (vertices[-1] >= count or (vertices[1:] <= vertices[:-1]).any()
                      or not np.isfinite(weights).all() or weights.min() < 0 or weights.max() > 1)):
            raise ValueError("Invalid skin weights")
        yield name, locked, raw


def validate_rebuild(obj, state, counts, indices):
    """Check the entire weighted replacement against incoming connectivity."""
    _guard(obj, "MESH")
    if obj.mode != "OBJECT" or not isinstance(state, dict):
        raise ValueError("Topology changes need the complete replacement skin in Object Mode")
    names = state.get("groups")
    if (not isinstance(names, list) or not all(isinstance(n, str) for n in names)
            or not {g.name for g in obj.vertex_groups}.issubset(names)
            or state.get("layout") != [counts, sha256(indices).hexdigest()]):
        raise ValueError("Topology changes require matching vertex groups and connectivity")
    try:
        weights = list(_weights(obj, state, counts[0]))
        _check_skin_modifiers(obj, state)
    except (TypeError, AttributeError, KeyError, IndexError) as exc:
        raise ValueError("Invalid replacement skin") from exc
    return weights


def _apply_weights(obj, decoded, previous):
    groups = obj.vertex_groups
    active = groups.active.name if groups.active else None
    wanted = {name for name, _, _ in decoded}
    for group in list(groups):
        if group.name not in wanted:
            groups.remove(group)
    for name, locked, raw in decoded:
        group = groups.get(name) or groups.new(name=name)
        old = previous.get("group/" + name)
        before = dict(_PAIR.iter_unpack(mesh._unpack(old[2], old[1] * _PAIR.size))) if old else {}
        changes = defaultdict(list)
        for index, value in _PAIR.iter_unpack(raw):
            if before.pop(index, None) != value:
                changes[value].append(index)
        if before:
            group.remove(list(before))
        for value, vertices in changes.items():
            group.add(vertices, value, "REPLACE")
        group.lock_weight = locked
    if active and active in groups:
        groups.active_index = groups[active].index


def _check_skin_modifiers(obj, state):
    mods = state["modifiers"]
    if not isinstance(mods, list) or len(mods) > 32:
        raise ValueError("Too many armature modifiers")
    wanted = set()
    for spec in mods:
        name = _name(spec["name"])
        target = _target(spec["target"])
        current = obj.modifiers.get(name)
        if (name in wanted or (current and current.type != "ARMATURE")
                or (target and target.type != "ARMATURE")
                or type(spec["index"]) is not int or spec["index"] < 0
                or not isinstance(spec["props"], dict)):
            raise ValueError("Invalid armature modifier")
        wanted.add(name)
    return mods, wanted


def apply_skin(obj, state):
    """Requires Object Mode. Use None for removal of a previously shared skin."""
    _guard(obj, "MESH")
    if obj.mode != "OBJECT" or sum(other.data == obj.data for other in bpy.data.objects) > 1:
        raise ValueError("Weights require Object Mode and a single-user mesh")
    if state is None:
        state = {"groups": [], "modifiers": []}
    elif state["layout"] != _identity(obj.data):
        raise ValueError("Skin requires identical mesh connectivity")
    decoded = list(_weights(obj, state))
    mods, wanted = _check_skin_modifiers(obj, state)
    _apply_weights(obj, decoded, capture_skin(obj) or {})
    for m in list(obj.modifiers):
        if m.type == "ARMATURE" and m.name not in wanted:
            obj.modifiers.remove(m)
    for spec in mods:
        name = spec["name"]
        mod = obj.modifiers.get(name) or obj.modifiers.new(name, "ARMATURE")
        mod.object = _target(spec["target"])
        _write(mod, _SKIN, spec["props"])
        position = min(spec["index"], len(obj.modifiers) - 1)
        if obj.modifiers.find(name) != position:
            obj.modifiers.move(obj.modifiers.find(name), position)
    obj.data.update()
    obj.update_tag()
