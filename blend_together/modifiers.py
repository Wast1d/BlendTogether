# SPDX-License-Identifier: GPL-3.0-or-later
"""Mesh modifier replication. Keep local-only stack entries as ordering anchors.

Only Blender's built-in fields below can be assigned. Object references resolve
within the active scene, after object creation. Existing Geometry Nodes groups
use a separate graph topic. File paths and bake settings stay local.
"""

import math

import bpy
from mathutils import Matrix

from . import nodegroups

_FLAGS = "show_render show_in_editmode show_on_cage show_viewport"
_WEIGHTS = "vertex_group invert_vertex_group"
_TEXTURE = "texture texture_coords uv_layer texture_coords_object texture_coords_bone"
_MASK = ("mask_constant mask_vertex_group invert_mask_vertex_group mask_texture "
         "mask_tex_use_channel mask_tex_mapping mask_tex_uv_layer mask_tex_map_object mask_tex_map_bone")

# Use explicitly named RNA classes so an incoming packet can be validated
# without creating a temporary Blender object or changing the existing stack.
_DEFS = {
    "BEVEL": ("Bevel", "affect offset_type width segments profile limit_method angle_limit "
              "edge_weight vertex_weight use_clamp_overlap harden_normals material loop_slide mark_seam "
              "mark_sharp face_strength_mode miter_outer miter_inner spread vmesh_method", _WEIGHTS),
    "MIRROR": ("Mirror", "mirror_object use_axis use_bisect_axis use_bisect_flip_axis use_clip "
               "use_mirror_merge use_mirror_vertex_groups merge_threshold bisect_threshold "
               "use_mirror_u use_mirror_v use_mirror_udim mirror_offset_u mirror_offset_v offset_u offset_v"),
    "SOLIDIFY": ("Solidify", "solidify_mode thickness offset use_even_offset use_rim use_rim_only "
                 "thickness_clamp use_thickness_angle_clamp thickness_vertex_group use_flip_normals "
                 "edge_crease_inner edge_crease_outer edge_crease_rim material_offset material_offset_rim "
                 "shell_vertex_group rim_vertex_group use_quality_normals use_flat_faces "
                 "nonmanifold_thickness_mode nonmanifold_boundary_mode nonmanifold_merge_threshold "
                 "bevel_convex", _WEIGHTS),
    "SUBSURF": ("Subsurf", "subdivision_type levels render_levels show_only_control_edges uv_smooth "
                "quality boundary_smooth use_creases use_custom_normals use_limit_surface"),
    "ARRAY": ("Array", "count use_relative_offset relative_offset_displace use_constant_offset "
              "constant_offset_displace use_merge_vertices use_merge_vertices_cap merge_threshold "
              "use_object_offset offset_object start_cap end_cap offset_u offset_v"),
    "SMOOTH": ("Smooth", "factor iterations use_x use_y use_z", _WEIGHTS),
    "DECIMATE": ("Decimate", "decimate_type ratio iterations angle_limit use_collapse_triangulate "
                 "use_symmetry symmetry_axis vertex_group_factor use_dissolve_boundaries delimit", _WEIGHTS),
    "TRIANGULATE": ("Triangulate", "quad_method ngon_method min_vertices keep_custom_normals"),
    "EDGE_SPLIT": ("EdgeSplit", "split_angle use_edge_angle use_edge_sharp"),
    # Target and bone assignment can reset the center and inverse transform.
    "HOOK": ("Hook", "object subtarget center matrix_inverse strength falloff_type falloff_radius "
             "use_falloff_uniform vertex_indices", _WEIGHTS),
    "UV_PROJECT": ("UVProject", "uv_layer projector_count projectors aspect_x aspect_y scale_x scale_y"),
    "WEIGHTED_NORMAL": ("WeightedNormal", "mode weight thresh keep_sharp use_face_influence", _WEIGHTS),
    "LATTICE": ("Lattice", "object strength", _WEIGHTS),
    "BOOLEAN": ("Boolean", "operation operand_type object collection solver double_threshold "
                "use_self use_hole_tolerant material_mode"),
    "CURVE": ("Curve", "object deform_axis", _WEIGHTS),
    "SHRINKWRAP": ("Shrinkwrap", "wrap_method wrap_mode target auxiliary_target offset project_limit "
                   "use_project_x use_project_y use_project_z subsurf_levels use_negative_direction "
                   "use_positive_direction use_invert_cull cull_face", _WEIGHTS),
    # Angle and factor are aliases for one RNA value.
    "SIMPLE_DEFORM": ("SimpleDeform", "deform_method origin deform_axis factor limits lock_x lock_y lock_z",
                      _WEIGHTS),
    "CAST": ("Cast", "cast_type object use_x use_y use_z use_radius_as_size use_transform factor "
             "radius size", _WEIGHTS),
    "DISPLACE": ("Displace", "mid_level strength direction space", _TEXTURE, _WEIGHTS),
    "WELD": ("Weld", "mode merge_threshold loose_edges", _WEIGHTS),
    "WIREFRAME": ("Wireframe", "thickness thickness_vertex_group offset use_replace use_boundary "
                  "use_even_offset use_relative_offset use_crease crease_weight material_offset", _WEIGHTS),
    "SCREW": ("Screw", "object steps render_steps iterations axis angle screw_offset merge_threshold "
              "use_normal_flip use_normal_calculate use_object_screw_offset use_merge_vertices "
              "use_smooth_shade use_stretch_u use_stretch_v"),
    "MASK": ("Mask", "mode armature use_smooth threshold", _WEIGHTS),
    "CORRECTIVE_SMOOTH": ("CorrectiveSmooth", "factor iterations scale smooth_type use_only_smooth "
                          "use_pin_boundary", _WEIGHTS),
    "LAPLACIANSMOOTH": ("LaplacianSmooth", "use_x use_y use_z use_volume_preserve use_normalized "
                        "lambda_factor lambda_border iterations", _WEIGHTS),
    "BUILD": ("Build", "frame_start frame_duration use_reverse use_random_order seed"),
    "WARP": ("Warp", "object_from bone_from object_to bone_to strength falloff_type falloff_radius "
             "use_volume_preserve", _WEIGHTS, _TEXTURE),
    "WAVE": ("Wave", "use_x use_y use_cyclic use_normal use_normal_x use_normal_y use_normal_z "
             "time_offset lifetime damping_time falloff_radius start_position_x start_position_y "
             "start_position_object speed height width narrowness", _WEIGHTS, _TEXTURE),
    "UV_WARP": ("UVWarp", "axis_u axis_v center offset scale rotation object_from bone_from "
                "object_to bone_to uv_layer", _WEIGHTS),
    "NORMAL_EDIT": ("NormalEdit", "mode offset mix_mode mix_factor mix_limit no_polynors_fix target "
                    "use_direction_parallel", _WEIGHTS),
    "VERTEX_WEIGHT_EDIT": ("VertexWeightEdit", "vertex_group falloff_type invert_falloff normalize "
                           "use_add use_remove default_weight add_threshold remove_threshold", _MASK),
    "VERTEX_WEIGHT_MIX": ("VertexWeightMix", "vertex_group_a vertex_group_b invert_vertex_group_a "
                          "invert_vertex_group_b default_weight_a default_weight_b mix_mode mix_set "
                          "normalize", _MASK),
    "VERTEX_WEIGHT_PROXIMITY": ("VertexWeightProximity", "vertex_group proximity_mode proximity_geometry "
                                "target min_dist max_dist falloff_type invert_falloff normalize", _MASK),
}

_MAX_HOOK_INDICES = 250_000
_LIMITS = {"levels": 4, "render_levels": 6, "subsurf_levels": 4, "segments": 64,
           "count": 128, "iterations": 100, "steps": 128, "render_steps": 256}
_OBJECT_TYPES = {
    ("LATTICE", "object"): "LATTICE", ("BOOLEAN", "object"): "MESH", ("CURVE", "object"): "CURVE",
    ("SHRINKWRAP", "target"): "MESH", ("SHRINKWRAP", "auxiliary_target"): "MESH",
    ("MASK", "armature"): "ARMATURE", ("ARRAY", "start_cap"): "MESH", ("ARRAY", "end_cap"): "MESH",
}
_SOCKETS = {"NodeSocketBool", "NodeSocketInt", "NodeSocketFloat", "NodeSocketColor",
            "NodeSocketVector", "NodeSocketRotation"}


def _properties(cls, names):
    props = getattr(bpy.types, cls + "Modifier").bl_rna.properties
    return {key: props[key] for key in names if key in props and not props[key].is_readonly}


_ALLOWED = {kind: " ".join([*fields, _FLAGS]).split() for kind, (_, *fields) in _DEFS.items()}
MODIFIERS = {kind: _properties(cls, _ALLOWED[kind])
             for kind, (cls, *_) in _DEFS.items() if hasattr(bpy.types, cls + "Modifier")}


def _plain(value):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, bpy.types.ID):
        return value.name
    if isinstance(value, Matrix):
        return [list(row) for row in value]
    if isinstance(value, set):
        return sorted(value)
    return list(value)


def _shared(m):
    # These variants need custom profiles, binding caches or unbounded fit
    # calculations. Preserve them on the receiving side like a local modifier.
    return (m.type in MODIFIERS
            and not (m.type == "ARRAY" and m.fit_type != "FIXED_COUNT")
            and not (m.type == "HOOK" and len(m.vertex_indices) > _MAX_HOOK_INDICES)
            and not (m.type == "BEVEL" and m.profile_type == "CUSTOM")
            and not (m.type == "CORRECTIVE_SMOOTH" and m.rest_source == "BIND")
            and getattr(m, "falloff_type", None) != "CURVE")


_GN_FLAGS = ("show_viewport", "show_render", "show_in_editmode")


def _sockets(m, shared=False):
    # Socket identifiers are taken exclusively from the local group interface.
    properties = getattr(m, "properties", None)
    for socket in m.node_group.interface.items_tree:
        if (socket.item_type != "SOCKET" or socket.in_out != "INPUT"
                or (socket.socket_type not in _SOCKETS and not
                    (shared and socket.socket_type in nodegroups._REFS))):
            continue
        key = socket.identifier
        if properties is not None and hasattr(properties, "inputs"):
            # Blender 5.x exposes a typed interface instead of modifier ID properties.
            entry = getattr(properties.inputs, key, None)
            if getattr(entry, "type", None) == "VALUE" and hasattr(entry, "value"):
                yield socket, entry, _plain(entry.value)
        elif key in m and not m.get(key + "_use_attribute", False):
            yield socket, None, _plain(m[key])


def _input_key(socket, shared):
    return "@" + str(socket.index) if shared else socket.identifier


def _hook_indices(obj, modifier):
    # Native sorting or welding may reorder memberships or map several
    # indices to one point. Blender only remaps them on exiting Edit Mode.
    raw = modifier.vertex_indices
    if not len(raw):
        return []
    if obj.use_dynamic_topology_sculpting or obj.data.is_editmode:
        return None
    indices = sorted(set(raw))
    if indices[0] < 0 or indices[-1] >= len(obj.data.vertices):
        return None  # Stale bindings after a mesh replacement.
    return indices


def capture_modifiers(obj):
    if obj.type != "MESH":
        return None
    stack = []
    for m in obj.modifiers:
        item = {"name": m.name, "kind": m.type}
        if _shared(m):
            if m.type == "HOOK":
                indices = _hook_indices(obj, m)
                if indices is None:
                    stack.append(item)
                    continue
            item["props"] = {k: _plain(getattr(m, k)) for k in MODIFIERS[m.type]}
            if m.type == "HOOK":
                item["props"]["vertex_indices"] = indices
            elif m.type == "UV_PROJECT":
                item["props"]["projectors"] = [_plain(slot.object) for slot in m.projectors]
        elif m.type == "NODES" and m.node_group:
            item["group"] = m.node_group.name
            shared = nodegroups.can_bind(m.node_group)
            if shared:
                item["node_flags"] = {key: getattr(m, key) for key in _GN_FLAGS}
            item["inputs"] = {_input_key(s, shared): v for s, _, v in _sockets(m, shared)}
        stack.append(item)
    return stack


def _reference(obj, kind, key, cls, value):
    if value is None:
        return None
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError(f"Invalid {kind} reference")
    if cls == "Object":
        result = bpy.context.scene.objects.get(value)
        expected = _OBJECT_TYPES.get((kind, key))
        if result == obj or (result and expected and result.type != expected):
            raise ValueError(f"Invalid {kind} target {value}")
    elif cls == "Collection":
        result = bpy.data.collections.get(value)
        if result and obj.name in result.all_objects:
            raise ValueError("Boolean collection contains owner")
    elif cls == "Texture":
        result = bpy.data.textures.get(value)
    else:
        raise ValueError("Unsupported modifier reference")
    if result is None:
        raise ValueError(f"Missing {kind} target {value}")
    return result


def _numeric(value, key):
    if type(value) not in (int, float) or abs(value) > 3.40282347e38 or not math.isfinite(value):
        raise ValueError(f"Invalid modifier number for {key}")
    if key in _LIMITS and value > _LIMITS[key]:
        raise ValueError(f"Modifier {key} exceeds preview limit {_LIMITS[key]}")


def _validated(obj, kind, key, value, prop):
    if key == "matrix_inverse":
        if (not isinstance(value, list) or len(value) != 4
                or any(not isinstance(row, list) or len(row) != 4 for row in value)):
            raise ValueError("Invalid Hook inverse matrix")
        for row in value:
            for v in row:
                _numeric(v, key)
                if not prop.hard_min <= v <= prop.hard_max:
                    raise ValueError("Out-of-range Hook inverse matrix")
        # Assigning nested lists directly to RNA transposes the matrix.
        return Matrix(value)
    if prop.type == "POINTER":
        return _reference(obj, kind, key, prop.fixed_type.identifier, value)
    if prop.type == "ENUM":
        # The floating-point Boolean solver was renamed after Blender 4.2.
        if kind == "BOOLEAN" and key == "solver" and value in ("FAST", "FLOAT"):
            return "FLOAT" if "FLOAT" in prop.enum_items else "FAST"
        if key == "falloff_type" and value == "CURVE":
            raise ValueError("Custom falloff curves are local")
        if prop.is_enum_flag:
            if not isinstance(value, list) or not all(isinstance(v, str) and v in prop.enum_items for v in value):
                raise ValueError(f"Invalid modifier flags for {key}")
            return set(value)
        if not isinstance(value, str) or value not in prop.enum_items:
            raise ValueError(f"Invalid modifier option for {key}")
    elif prop.type == "STRING":
        if not isinstance(value, str) or "\0" in value or (prop.length_max and len(value.encode()) >= prop.length_max):
            raise ValueError(f"Invalid modifier text for {key}")
    else:
        if prop.array_length and (not isinstance(value, list) or len(value) != prop.array_length):
            raise ValueError(f"Invalid modifier vector for {key}")
        for v in value if prop.array_length else [value]:
            if prop.type == "BOOLEAN":
                if type(v) is not bool:
                    raise ValueError(f"Invalid modifier switch for {key}")
            else:
                _numeric(v, key)
                if prop.type == "INT" and type(v) is not int:
                    raise ValueError(f"Expected modifier integer for {key}")
                # The default Build seed is zero despite its RNA minimum of one.
                if not prop.hard_min <= v <= prop.hard_max and v != prop.default:
                    raise ValueError(f"Out-of-range modifier value for {key}")
    return value


def _input_value(owner, socket, key, old, new):
    if socket.socket_type in nodegroups._REFS:
        if new is not None:
            if not isinstance(new, str) or not new or "\0" in new:
                raise ValueError("Invalid group input reference")
            new = getattr(bpy.data, nodegroups._REFS[socket.socket_type]).get(new)
            if new is None or new == owner:
                raise ValueError("Missing or circular group input")
    elif isinstance(old, list):
        if not isinstance(new, list) or len(new) != len(old):
            raise ValueError("Invalid group input dimensions")
        for number in new:
            _numeric(number, key)
    elif type(new) is not type(old):
        raise ValueError("Invalid group input type")
    elif type(new) is not bool:
        _numeric(new, key)
        if type(new) is int and not -(2 ** 31) <= new < 2 ** 31:
            raise ValueError("Invalid group input integer")
    return new


def _check_inputs(obj, group, spec):
    # A missing modifier has no local input properties yet. Validate against
    # the complete receiving interface before removing any other stack entry.
    inputs = spec.get("inputs", {})
    sockets = {_input_key(s, True): s for s in group.interface.items_tree
               if s.item_type == "SOCKET" and s.in_out == "INPUT" and
               (s.socket_type in _SOCKETS or s.socket_type in nodegroups._REFS)}
    if not isinstance(inputs, dict) or inputs.keys() - sockets.keys():
        raise ValueError("Invalid or outdated group input table")
    for key, new in inputs.items():
        socket = sockets[key]
        _input_value(obj, socket, key, _plain(socket.default_value), new)


def _node_plan(m, item, shared=False):
    if not m.node_group or m.node_group.name != item.get("group"):
        return []
    inputs = item.get("inputs", {})
    if not isinstance(inputs, dict):
        raise ValueError("Invalid group input table")
    changes = []
    for socket, entry, old in _sockets(m, shared):
        key = _input_key(socket, shared)
        if key not in inputs or inputs[key] == old:
            continue
        new = _input_value(m.id_data, socket, key, old, inputs[key])
        changes.append((socket.identifier, entry, new))
    return changes


def apply_modifiers(obj, stack, vertex_count=None):
    """Validate references and fields first. Never remove an unsupported modifier."""
    if stack is None or obj.type != "MESH":
        return
    if not isinstance(stack, list) or len(stack) > 32:
        raise ValueError("Unsupported modifier stack")
    wanted = {}
    local = {m.name: m for m in obj.modifiers}
    nodes = []
    bind = {}
    seen = set()
    for spec in stack:
        if not isinstance(spec, dict):
            raise ValueError("Invalid modifier")
        name, kind = spec.get("name"), spec.get("kind")
        if (not isinstance(name, str) or not name or "\0" in name or len(name.encode()) > 63
                or name in seen or not isinstance(kind, str) or not kind):
            raise ValueError("Invalid or duplicate modifier name")
        seen.add(name)
        current = local.get(name)
        if "props" not in spec:
            if current and current.type != kind:
                raise ValueError(f"Local modifier name collision: {name}")
            if kind == "NODES" and "node_flags" in spec:
                flags = spec["node_flags"]
                if (not isinstance(flags, dict) or set(flags) != set(_GN_FLAGS)
                        or not all(type(v) is bool for v in flags.values())
                        or not isinstance(spec.get("group"), str)):
                    raise ValueError("Invalid Geometry Nodes settings")
                group = bpy.data.node_groups.get(spec["group"])
                if not nodegroups.can_bind(group):
                    raise ValueError("Missing or unsupported Geometry Nodes group")
                if current and current.node_group and not nodegroups.can_bind(current.node_group):
                    raise ValueError("Local-only Geometry Nodes modifier")
                _check_inputs(obj, group, spec)
                if current and current.node_group == group:
                    nodes.extend((current, *change) for change in _node_plan(current, spec, True))
                bind[name] = (group, spec)
                wanted[name] = (kind, flags)
            elif current:
                if kind == "NODES":
                    nodes.extend((current, *change) for change in _node_plan(current, spec))
                wanted[name] = (kind, None)
            continue
        if current and not _shared(current):
            raise ValueError(f"Local modifier name collision: {name}")
        values = spec["props"]
        if kind not in MODIFIERS or not isinstance(values, dict) or values.keys() - _ALLOWED[kind]:
            raise ValueError(f"Unsupported modifier settings for {kind}")
        # Ignore known fields unavailable in the receiver's version of Blender.
        params = {k: _validated(obj, kind, k, values[k], p)
                  for k, p in MODIFIERS[kind].items() if k in values}
        if kind == "HOOK":
            indices = values.get("vertex_indices")
            count = len(obj.data.vertices) if vertex_count is None else vertex_count
            if (type(count) is not int or count < 0 or "matrix_inverse" not in params
                    or not isinstance(indices, list) or len(indices) > _MAX_HOOK_INDICES
                    or any(type(i) is not int or not 0 <= i < count or i >= 2**31 for i in indices)
                    or any(indices[i - 1] >= indices[i] for i in range(1, len(indices)))):
                raise ValueError("Invalid Hook membership or inverse matrix")
            params["vertex_indices"] = indices
        elif kind == "UV_PROJECT":
            slots = values.get("projectors")
            if not isinstance(slots, list) or len(slots) != params.get("projector_count"):
                raise ValueError("Invalid UV projector list")
            params["projectors"] = [_reference(obj, kind, "projectors", "Object", v) for v in slots]
        if kind == "SCREW" and params.get("iterations", 1) > 16:
            raise ValueError("Screw iterations exceed preview limit")
        wanted[name] = (kind, params)

    for name, m in local.items():
        if ((_shared(m) or (m.type == "NODES" and nodegroups.can_bind(m.node_group)))
                and (name not in wanted or m.type != wanted[name][0])):
            obj.modifiers.remove(m)
    order = list(wanted)
    for index, m in enumerate(obj.modifiers):
        if m.name not in wanted:
            order.insert(index, m.name)
    for name, (kind, params) in wanted.items():
        m = obj.modifiers.get(name) or obj.modifiers.new(name, kind)
        if name in bind:
            group, spec = bind[name]
            if m.node_group != group:
                old_group = m.node_group
                m.node_group = group
                try:
                    nodes.extend((m, *change) for change in _node_plan(m, spec, True))
                except (TypeError, ValueError, RuntimeError):
                    if name in local:
                        m.node_group = old_group
                    else:
                        obj.modifiers.remove(m)
                    raise
        if params is not None:
            for k, value in params.items():
                if k == "vertex_indices":
                    if list(m.vertex_indices) != value:
                        m.vertex_indices_set(value)
                        obj.update_tag()
                elif k == "projectors":
                    for slot, projector in zip(m.projectors, value, strict=True):
                        if slot.object != projector:
                            slot.object = projector
                elif _plain(getattr(m, k)) != _plain(value):
                    setattr(m, k, value)
    # Even absent local anchors may have shifted as their neighbours moved.
    for index, name in enumerate(order):
        old = obj.modifiers.find(name)
        if old != index:
            obj.modifiers.move(old, index)
    for m, key, entry, value in nodes:
        if entry is not None:
            entry.value = value
        elif isinstance(value, list):
            m[key][:] = value
        else:
            m[key] = value
    if nodes:
        obj.update_tag()
