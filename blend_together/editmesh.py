# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish small base meshes in Edit Mode between operators on the main thread.

Never flush the editor into the original mesh. BMesh.copy can refresh transient
element indices, so the caller must defer while a modal operator is running.
"""

import bmesh
import bpy

from . import mesh

_MAX_VERTS = 50_000
_MAX_FACES = 50_000
_MAX_EDGES = 100_000
_MAX_LOOPS = 200_000
_MAX_LAYER_BYTES = 16 * 1024**2


def _check(data, bm):
    verts, edges, faces = len(bm.verts), len(bm.edges), len(bm.faces)
    if verts > _MAX_VERTS or edges > _MAX_EDGES or faces > _MAX_FACES:
        raise ValueError("Large mesh edits are shared after leaving Edit Mode")
    if (data.has_custom_normals or bm.verts.layers.deform or bm.verts.layers.skin
            or bm.verts.layers.shape or len(data.attributes) > 64):
        raise ValueError("Unsupported custom data on edit mesh")
    for ob in bpy.data.objects:
        if ob.type == "MESH" and ob.data == data and (
                ob.vertex_groups or any(m.type == "MULTIRES" for m in ob.modifiers)):
            raise ValueError("Vertex groups or Multires require leaving Edit Mode")

    # A non-manifold mesh can have arbitrarily many loops per edge.
    loops = sum(len(f.verts) for f in bm.faces)
    if loops > _MAX_LOOPS:
        raise ValueError("Large mesh edits are shared after leaving Edit Mode")
    counts = [verts, edges, faces, loops]
    layer_bytes = 0
    for attr in data.attributes:
        if attr.is_required:
            continue
        if attr.domain == "CORNER" and attr.data_type == "BOOLEAN" and (
                attr.name.startswith((".vs.", ".es.", ".pn."))):
            # Blender constructs these local selection/pinning layers on entry.
            layer_bytes += loops
        elif mesh._supported(attr.name, attr.domain, attr.data_type):
            layer_bytes += mesh._attr_layout(counts, attr.domain, attr.data_type)[-1]
        else:
            raise ValueError(f"Unsupported edit mesh attribute {attr.name}")
    if layer_bytes > _MAX_LAYER_BYTES:
        raise ValueError("Heavy mesh layers are shared after leaving Edit Mode")


def capture(data, previous=None):
    """Read an edit mesh without changing selection, mode or the base data."""
    if (not isinstance(data, bpy.types.Mesh) or not data.is_editmode
            or not data.is_editable or data.library or data.override_library or data.shape_keys):
        raise ValueError("Expected a local edit mesh without shape keys")
    observer = {"BLEND_TOGETHER_OT_observe_pointer", "blend_together.observe_pointer"}
    if any(op.bl_idname not in observer for w in bpy.context.window_manager.windows
           for op in w.modal_operators):
        raise ValueError("Waiting for the active operator to finish")
    bm = bmesh.from_edit_mesh(data)
    _check(data, bm)
    scratch = bpy.data.meshes.new(".BlendTogether-edit")
    try:
        temporary = bm.copy()
        try:
            temporary.to_mesh(scratch)
        finally:
            temporary.free()
        return mesh.capture(scratch, previous)
    finally:
        bpy.data.meshes.remove(scratch)
