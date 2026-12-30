# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish Dyntopo checkpoints and Multires surfaces via Blender's native operators."""

from contextlib import contextmanager
import hashlib

import bpy
import numpy as np

from . import mesh

MAX_VERTS = 2_000_000
MAX_LEVELS = 8
OPTIONS = ("uv_smooth", "quality", "boundary_smooth", "use_creases", "use_custom_normals",
           "show_only_control_edges", "use_sculpt_base_mesh")
LEVELS = ("levels", "render_levels", "sculpt_levels")


def finish_dyntopo(obj):
    """Flush the live sculpt BMesh to the base mesh without leaving Sculpt Mode."""
    if obj != bpy.context.active_object or obj.mode != "SCULPT" or not obj.use_dynamic_topology_sculpting:
        raise ValueError("Select the active Dyntopo sculpt")
    if not bpy.ops.sculpt.dynamic_topology_toggle.poll():
        raise ValueError("Finish the current operation before publishing Dyntopo")
    if "FINISHED" not in bpy.ops.sculpt.dynamic_topology_toggle():
        raise RuntimeError("Blender did not commit dynamic topology")
    bpy.context.view_layer.update()
    if obj.use_dynamic_topology_sculpting:
        raise RuntimeError("Still editing dynamic topology")


def modifier(obj):
    return next((m for m in obj.modifiers if m.type == "MULTIRES"), None)


def _check(obj, level):
    if (obj.type != "MESH" or obj.library or obj.data.library or obj.data.shape_keys or
            obj.data.is_editmode or obj.data.users - int(obj.data.use_fake_user) != 1):
        raise ValueError("Multires requires a local single-user mesh without shape keys")
    if any(m.type != "MULTIRES" for m in obj.modifiers) or len(obj.modifiers) > 1:
        raise ValueError("Use a standalone Multires modifier")
    mod = modifier(obj)
    if mod and mod.is_external:
        raise ValueError("Pack external Multires displacements first")
    if type(level) is not int or not 0 <= level <= MAX_LEVELS:
        raise ValueError("Unsupported Multires level count")
    data = obj.data
    if not data.polygons or len(data.loops) * (4 ** max(level - 1, 0)) > MAX_VERTS:
        raise ValueError("Multires needs a surface within the resolution limit")


def _identity(data):
    topology = mesh._topology(data)
    # Derive from uncompressed connectivity so zlib revisions can differ.
    indices = mesh._unpack(topology["data"], mesh._topology_bytes(topology["counts"]))
    return [topology["counts"], hashlib.sha256(indices).hexdigest()]


@contextmanager
def temporary(data):
    """Use only owned data. No user selection, active layer or mode changes."""
    obj = bpy.data.objects.new(".BlendTogether-surface", data)
    try:
        bpy.context.scene.collection.objects.link(obj)
        yield obj
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)
        if not data.users:
            bpy.data.meshes.remove(data)


def _coords(obj):
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    data = evaluated.data
    if not 0 < len(data.vertices) <= MAX_VERTS:
        raise ValueError("Multires vertex limit exceeded")
    positions = np.empty((len(data.vertices), 3), "<f4")
    data.vertices.foreach_get("co", positions.ravel())
    if not np.isfinite(positions).all():
        raise ValueError("Non-finite Multires coordinates")
    return positions


def _surface(obj, mod):
    if obj.mode == "OBJECT" and mod.show_viewport and mod.levels == mod.total_levels:
        return _coords(obj)
    # Sculpt mode exposes the base cage in the evaluated mesh. Make a private
    # copy with its own displacement grids and evaluate it at full detail.
    with temporary(obj.data.copy()) as proxy:
        clone = proxy.modifiers.new("Multires", "MULTIRES")
        for key in OPTIONS:
            if hasattr(mod, key):
                setattr(clone, key, getattr(mod, key))
        if clone.total_levels != mod.total_levels:
            raise ValueError("Failed to read Multires grids")
        clone.levels = mod.total_levels
        return _coords(proxy)


def capture(obj):
    mod = modifier(obj)
    if not mod:
        return None
    _check(obj, mod.total_levels)
    state = {"name": mod.name,
             "settings": {key: getattr(mod, key) for key in OPTIONS + LEVELS if hasattr(mod, key)}}
    positions = _surface(obj, mod)
    state["topology"] = [_identity(obj.data), mod.total_levels, len(positions)]
    for start in range(0, len(positions), mesh.CHUNK):
        state[f"p:{start // mesh.CHUNK}"] = mesh._pack(positions[start:start + mesh.CHUNK])
    return state


def reshape(obj, mod, positions):
    """Write coordinates through the Multires API, never flattening the cage."""
    if obj.mode != "OBJECT":
        raise ValueError("Return to Object Mode for Multires changes")
    if _coords(obj).shape != positions.shape:
        raise ValueError("Multires surface has different vertex count")
    with temporary(bpy.data.meshes.new(".BlendTogether-high")) as source:
        source.data.vertices.add(len(positions))
        source.data.vertices.foreach_set("co", positions.ravel())
        source.data.update()
        bpy.context.view_layer.update()
        with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj, source],
                                       selected_editable_objects=[obj, source]):
            if "FINISHED" not in bpy.ops.object.multires_reshape(modifier=mod.name):
                raise ValueError("Multires reshape failed")
    obj.data.update()
    bpy.context.view_layer.update()


def apply(obj, state):
    if obj.mode != "OBJECT" or bpy.context.mode != "OBJECT":
        raise ValueError("Return to Object Mode for Multires changes")
    if not state:
        if modifier(obj):
            raise ValueError("Remove Multires locally to discard displacements")
        return
    signature, level, n = state["topology"]
    _check(obj, level)
    if signature != _identity(obj.data) or type(n) is not int or not 0 < n <= MAX_VERTS:
        raise ValueError("Incompatible Multires base topology")
    mod = modifier(obj)
    if mod and mod.total_levels > level:
        raise ValueError("Cannot discard local higher levels")
    settings = state["settings"]
    if any(type(settings[k]) is not int or not 0 <= settings[k] <= level for k in LEVELS):
        raise ValueError("Invalid Multires display levels")
    if type(settings.get("quality")) is not int or not 1 <= settings["quality"] <= 10:
        raise ValueError("Invalid Multires quality")
    points = mesh._read_positions(None, [n], state, None).reshape(-1, 3)
    if not mod:
        mod = obj.modifiers.new("Multires", "MULTIRES")
    mod.name = state["name"]
    for k in OPTIONS:
        if k in settings and hasattr(mod, k):
            setattr(mod, k, settings[k])
    shown = mod.show_viewport
    try:
        mod.show_viewport = True
        with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj],
                                       selected_editable_objects=[obj]):
            for _ in range(level - mod.total_levels):
                if "FINISHED" not in bpy.ops.object.multires_subdivide(modifier=mod.name):
                    raise ValueError("Multires subdivision failed")
        if mod.total_levels != level:
            raise ValueError("Unexpected Multires level count")
        mod.levels = level
        if level and not np.array_equal(_coords(obj), points):
            reshape(obj, mod, points)
    finally:
        mod.show_viewport = shown
        for k in LEVELS:
            setattr(mod, k, min(settings[k], mod.total_levels))
