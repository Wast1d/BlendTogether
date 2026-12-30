# SPDX-License-Identifier: GPL-3.0-or-later
"""Native physics settings only. Point caches, baking and file paths stay local."""

import bpy


_WORLD = "enabled time_scale substeps_per_frame solver_iterations use_split_impulse"
_RIGID = """
    type mesh_source enabled collision_shape kinematic use_deform mass use_deactivation
    use_start_deactivated deactivate_linear_velocity deactivate_angular_velocity
    linear_damping angular_damping friction restitution use_margin collision_margin
    collision_collections
"""
_CLOTH = """
    mass gravity air_damping pin_stiffness quality time_scale bending_model
    vertex_group_mass vertex_group_shrink shrink_min shrink_max
    tension_damping compression_damping shear_damping bending_damping
    tension_stiffness tension_stiffness_max compression_stiffness compression_stiffness_max
    shear_stiffness shear_stiffness_max bending_stiffness bending_stiffness_max
    vertex_group_structural_stiffness vertex_group_shear_stiffness vertex_group_bending
    use_sewing_springs sewing_force_max use_dynamic_mesh
    use_pressure use_pressure_volume uniform_pressure_force target_volume
    pressure_factor fluid_density vertex_group_pressure
"""
_CONTACT = """
    use_collision distance_min friction damping collision_quality impulse_clamp
    use_self_collision self_distance_min self_friction vertex_group_self_collisions
    vertex_group_object_collisions self_impulse_clamp
"""
_SOFT = """
    friction mass vertex_group_mass gravity speed vertex_group_goal goal_min goal_max
    goal_default goal_spring goal_friction pull push damping spring_length aero plastic
    bend shear vertex_group_spring collision_type ball_size ball_stiff ball_damp
    error_threshold step_min step_max choke use_auto_step use_goal use_edges
    use_stiff_quads use_edge_collision use_face_collision aerodynamics_type use_self_collision
"""
_COLLISION = """
    damping_factor damping_random friction_factor friction_random permeability
    use_particle_kill stickiness thickness_inner thickness_outer damping absorption
    cloth_friction use_culling use_normal
"""
_LIMITS = {"quality": 40, "collision_quality": 25, "step_min": 500, "step_max": 500,
           "substeps_per_frame": 100, "solver_iterations": 100}


def _fields(cls, names):
    props = cls.bl_rna.properties
    return {k: props[k] for k in names.split() if k in props and not props[k].is_readonly}


_SCENE = _fields(bpy.types.Scene, "use_gravity gravity")
_SIMULATION = _fields(bpy.types.RigidBodyWorld, _WORLD)
_BODY = _fields(bpy.types.RigidBodyObject, _RIGID)
_MODIFIERS = {"CLOTH": _fields(bpy.types.ClothSettings, _CLOTH),
              "SOFT_BODY": _fields(bpy.types.SoftBodySettings, _SOFT),
              "COLLISION": _fields(bpy.types.CollisionSettings, _COLLISION)}
_FLAGS = _fields(bpy.types.Modifier, "show_render show_viewport")
_CLOTH_CONTACT = _fields(bpy.types.ClothCollisionSettings, _CONTACT)


def _read(item, fields):
    values = {}
    for key in fields:
        value = getattr(item, key)
        values[key] = value if isinstance(value, (str, bool, int, float)) else list(value)
    return values


def _write(item, fields, values):
    current = _read(item, fields)
    for k in fields:
        if current[k] != values[k]:
            setattr(item, k, values[k])


def _validate(fields, values, obj=None):
    if not isinstance(values, dict) or values.keys() != fields.keys():
        raise ValueError("Invalid or incompatible physics fields")
    for key, prop in fields.items():
        value = values[key]
        if prop.type == "ENUM":
            if not isinstance(value, str) or value not in prop.enum_items.keys():
                raise ValueError("Invalid physics option")
        elif prop.type == "STRING":
            if not isinstance(value, str) or "\0" in value or len(value.encode()) > 63:
                raise ValueError("Invalid physics vertex group")
            if value and value not in obj.vertex_groups:
                raise ValueError("Missing physics vertex group")
        else:
            if prop.array_length and (not isinstance(value, list) or len(value) != prop.array_length):
                raise ValueError("Invalid physics vector")
            for n in value if prop.array_length else (value,):
                if prop.type == "BOOLEAN":
                    if type(n) is not bool:
                        raise ValueError("Invalid physics switch")
                elif (type(n) not in (int, float) or prop.type == "INT" and type(n) is not int
                      or not prop.hard_min <= n <= prop.hard_max
                      or not abs(n) <= _LIMITS.get(key, 1e9)):
                    raise ValueError(f"Invalid or excessive physics setting {key}")


def _editable(item):
    if item.library or item.override_library or not item.is_editable:
        raise ValueError("Linked physics settings stay local")


def _check_cache(item):
    cache = getattr(item, "point_cache", None)
    if cache and (cache.is_baked or cache.is_baking or cache.use_external or cache.use_disk_cache):
        raise ValueError("Physics with a baked, baking or external cache stays local")


def _operator(operator, **kwargs):
    if not operator.poll() or operator(**kwargs) != {"FINISHED"}:
        raise ValueError("Blender refused this physics operation")


def capture_world(scene):
    result = _read(scene, _SCENE)
    result["world"] = _read(scene.rigidbody_world, _SIMULATION) if scene.rigidbody_world else None
    return result


def apply_world(scene, state):
    """Run after object physics so world creation and removal respect membership."""
    if scene != bpy.context.scene or not isinstance(state, dict) or "world" not in state:
        raise ValueError("Expected the active scene's physics settings")
    _editable(scene)
    _validate(_SCENE, {k: v for k, v in state.items() if k != "world"})
    world = scene.rigidbody_world
    desired = state["world"]
    if desired is not None:
        _validate(_SIMULATION, desired)
    if capture_world(scene) == state:
        return
    if world:
        _check_cache(world)
    if desired is None and world:
        if any(c and (c.all_objects or c.children) for c in (world.collection, world.constraints)):
            raise ValueError("Cannot remove a nonempty rigid body world")
        _operator(bpy.ops.rigidbody.world_remove)
    elif desired is not None:
        if not world:
            _operator(bpy.ops.rigidbody.world_add)
        _write(scene.rigidbody_world, _SIMULATION, desired)
    _write(scene, _SCENE, state)


def capture(obj):
    """Share rigid bodies and a single modifier per supported simulation type."""
    if obj.type != "MESH":
        return None
    state = {"rigid": _read(obj.rigid_body, _BODY) if obj.rigid_body else None}
    for i, mod in enumerate(obj.modifiers):
        if mod.type not in _MODIFIERS:
            continue
        if mod.type in state or not mod.settings:
            raise ValueError("Expected one initialized modifier per physics type")
        item = {"name": mod.name, "index": i, "flags": _read(mod, _FLAGS),
                "settings": _read(mod.settings, _MODIFIERS[mod.type])}
        if mod.type == "CLOTH":
            item["contacts"] = _read(mod.collision_settings, _CLOTH_CONTACT)
        state[mod.type] = item
    return state if state["rigid"] or len(state) > 1 else None


def _plan(obj, state):
    if state is None:
        state = {"rigid": None}
    if not isinstance(state, dict) or "rigid" not in state or state.keys() - {"rigid", *_MODIFIERS}:
        raise ValueError("Invalid physics state")
    if state["rigid"] is not None:
        _validate(_BODY, state["rigid"])
    current = capture(obj) or {"rigid": None}
    if state["rigid"] != current["rigid"]:
        _check_cache(bpy.context.scene.rigidbody_world)
        if obj.name not in bpy.context.view_layer.objects:
            bpy.context.view_layer.update()
        if obj.name not in bpy.context.view_layer.objects or len(obj.users_scene) != 1:
            raise ValueError("Rigid bodies require one active scene and view layer")
    seen, order = set(), set()
    for kind, fields in _MODIFIERS.items():
        before, item = current.get(kind), state.get(kind)
        if before and item != before:
            mod = obj.modifiers[before["name"]]
            _check_cache(mod)
            if not item and ((kind == "CLOTH" and (mod.settings.rest_shape_key or mod.collision_settings.collection))
                             or (kind == "SOFT_BODY" and mod.settings.collision_collection)):
                raise ValueError("Keep the modifier with local physics references")
        if kind not in state:
            continue
        expected = {"name", "index", "flags", "settings"}
        if kind == "CLOTH":
            expected.add("contacts")
        if not isinstance(item, dict) or item.keys() != expected:
            raise ValueError("Invalid physics modifier")
        name, index = item["name"], item["index"]
        if (not isinstance(name, str) or not name or "\0" in name or len(name.encode()) > 63
                or name in seen or name in obj.modifiers and obj.modifiers[name].type != kind
                or type(index) is not int or not 0 <= index < 32 or index in order):
            raise ValueError("Invalid physics modifier name or order")
        seen.add(name)
        order.add(index)
        _validate(_FLAGS, item["flags"])
        _validate(fields, item["settings"], obj)
        if kind == "CLOTH":
            _validate(_CLOTH_CONTACT, item["contacts"], obj)
    return state, current


def apply(obj, state):
    """Restore settings on the editable object. Never switch modes or bake."""
    _editable(obj)
    if obj.type != "MESH" or obj.mode != "OBJECT":
        raise ValueError("Physics requires an editable mesh in Object Mode")
    state, current = _plan(obj, state)
    if state == current:
        return
    if state["rigid"] != current["rigid"]:
        body = state["rigid"]
        with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj],
                                       selected_editable_objects=[obj]):
            if body is None:
                _operator(bpy.ops.rigidbody.object_remove)
            else:
                if not obj.rigid_body:
                    _operator(bpy.ops.rigidbody.object_add, type=body["type"])
                _write(obj.rigid_body, _BODY, body)
    for kind in _MODIFIERS:
        if kind in current and kind not in state:
            obj.modifiers.remove(obj.modifiers[current[kind]["name"]])
    for kind in sorted(state.keys() - {"rigid"}, key=lambda k: state[k]["index"]):
        item = state[kind]
        if kind in current:
            mod = obj.modifiers[current[kind]["name"]]
            if mod.name != item["name"]:
                mod.name = item["name"]
        else:
            mod = obj.modifiers.new(item["name"], kind)
        _write(mod, _FLAGS, item["flags"])
        _write(mod.settings, _MODIFIERS[kind], item["settings"])
        if kind == "CLOTH":
            _write(mod.collision_settings, _CLOTH_CONTACT, item["contacts"])
        index = obj.modifiers.find(mod.name)
        destination = min(len(obj.modifiers) - 1, item["index"])
        if index != destination:
            obj.modifiers.move(index, destination)
    obj.update_tag()
