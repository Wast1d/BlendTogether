# SPDX-License-Identifier: GPL-3.0-or-later
"""Receive an animated or Multires cage on an existing, idle Object Mode owner."""

import bmesh
import bpy

from . import editmesh, editstructure, gridstructure, mesh, rig, sculpt


def _transfer(source, target):
    bm = bmesh.new()
    try:
        bm.from_mesh(source)
        bm.to_mesh(target)
        target.update()
    finally:
        bm.free()


def replace(obj, state, old, skin, detail):
    data = obj.data
    mod = sculpt.modifier(obj)
    if (obj.mode != "OBJECT" or not obj.is_editable or obj.override_library or
            not data.is_editable or data.override_library or data.users - int(data.use_fake_user) != 1
            or bool(mod) != bool(detail) or mod and (
                detail["topology"][1] != mod.total_levels or detail["name"] != mod.name)):
        raise ValueError("Need one idle owner with matching embedded Multires levels")
    if mod:
        sculpt._check(obj, mod.total_levels)
    else:
        sculpt._check_keys(data)
    mesh._check_topology_change(data, [obj], staged_grids=True)
    editmesh._limits(state, bool(data.shape_keys))
    if (old != mesh.capture(data, old) or state["shape_layout"] != old["shape_layout"] or
            any(state.get(k) != old.get(k) for k in state.keys() | old.keys() if k.startswith("shape"))):
        raise ValueError("Receive changes to the shape key layout and settings separately")
    prior = rig.capture_skin(obj)
    if bool(prior) != bool(skin) or skin and (
            prior["groups"] != skin["groups"] or prior["modifiers"] != skin["modifiers"] or
            any(prior["group/" + k][0] != skin["group/" + k][0] for k in skin["groups"])):
        raise ValueError("Receive vertex group layout changes separately")
    if mod and any(detail["settings"].get(k) != getattr(mod, k)
           for k in sculpt.OPTIONS + sculpt.LEVELS if hasattr(mod, k)):
        raise ValueError("Receive display and subdivision settings separately")
    with editstructure._stage(obj, state, skin) as staged:
        mapping = editstructure._mapping(data, staged.data, False)
        editmesh._local_layers(data, staged.data, mapping)
        if mod:
            gridstructure.stage(staged, detail)
        # Rehearse on an independent copy. Keep the original ID, modifiers,
        # animation paths, materials and key UIDs when transferring the grids.
        trial = data.copy()
        try:
            _transfer(staged.data, trial)
            if not editmesh._equivalent(mesh.capture(trial, state, owner_index={}), state, mesh._counts(trial)):
                raise ValueError("Native conversion changed the cage")
        finally:
            bpy.data.meshes.remove(trial, do_unlink=False)
        restore = data.copy()
        try:
            _transfer(staged.data, data)
            obj.update_tag()
            if rig.capture_skin(obj) != skin or mod and mod.total_levels != detail["topology"][1]:
                raise ValueError("Multires topology replacement lost skin or levels")
        except Exception:
            _transfer(restore, data)
            obj.update_tag()
            raise
        finally:
            bpy.data.meshes.remove(restore, do_unlink=False)
