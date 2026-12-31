# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only mesh transform previews and recoverable local conflict copies."""
from itertools import islice

import bmesh
import bpy
import numpy as np

from . import mesh, rig


PREVIEW = 64 * mesh.CHUNK


def preview(data, old, sample=0):
    """Observe vertex motion. Never change indices or flush a modal BMesh."""
    if not data.is_editmode or data.shape_keys or old.get("shape_layout"):
        return old
    bm = bmesh.from_edit_mesh(data)
    count, edges, faces, _ = old["topology"]["counts"]
    if (not count or count > 250_000 or (len(bm.verts), len(bm.edges), len(bm.faces)) !=
            (count, edges, faces)):
        return old
    # Extruding or dissolving can leave indices unset. Wait for a complete
    # nonmodal sample rather than guessing which vertex the tool is moving.
    # Bound the cost of each modal sample on a dense cage. Always refresh
    # the active vertex first, then cycle through contiguous block ranges.
    begin = (sample % ((count + PREVIEW - 1) // PREVIEW)) * PREVIEW
    active = bm.select_history.active
    if isinstance(active, bmesh.types.BMVert) and 0 <= active.index < count:
        begin = (begin + active.index // PREVIEW * PREVIEW) % (
            ((count + PREVIEW - 1) // PREVIEW) * PREVIEW)
    end = min(begin + PREVIEW, count)
    coords = np.empty((end - begin, 3), dtype="<f4")
    for i, vertex in enumerate(islice(bm.verts, begin, end)):
        if vertex.index != begin + i:
            return old
        coords[i] = vertex.co
    if not np.isfinite(coords).all():
        return old
    result = old
    for start in range(0, len(coords), mesh.CHUNK):
        key = f"p:{(begin + start) // mesh.CHUNK}"
        blob = mesh._pack(coords[start:start+mesh.CHUNK])
        if old.get(key) != blob:
            if result is old:
                result = old.copy()
            result[key] = blob
    return result


def backup(name, fields, skin=None, detail=None):
    """Keep base geometry, deformation layers and embedded Multires grids."""
    source = bpy.data.meshes.get(name)
    data = bpy.data.meshes.new("BT Conflict - " + name)
    try:
        if source:
            for material in source.materials:
                data.materials.append(material)
        # Blender creates shape keys and vertex groups through an object.
        owner = bpy.data.objects.new(".BT-recovery", data) if fields.get("shape_layout") or skin or detail else None
        try:
            mesh.apply(data, fields)
            if skin and skin["layout"] == rig._identity(data):
                rig._apply_weights(owner, list(rig._weights(owner, skin)), {})
            if detail:
                from . import gridstructure
                gridstructure.stage(owner, detail)
        finally:
            if owner:
                bpy.data.objects.remove(owner, do_unlink=False)
        data.use_fake_user = True
        return data.name
    except Exception:
        bpy.data.meshes.remove(data)
        raise
