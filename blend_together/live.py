# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only mesh transform previews and recoverable local conflict copies."""
import bmesh
import bpy
import numpy as np

from . import mesh


def preview(data, old):
    """Observe vertex motion. Never change indices or flush a modal BMesh."""
    if not data.is_editmode or data.shape_keys or old.get("shape_layout"):
        return old
    bm = bmesh.from_edit_mesh(data)
    count, edges, faces, _ = old["topology"]["counts"]
    if (not count or count > 20_000 or (len(bm.verts), len(bm.edges), len(bm.faces)) !=
            (count, edges, faces)):
        return old
    # Extruding or dissolving can leave indices unset. Wait for a complete
    # nonmodal sample rather than guessing which vertex the tool is moving.
    coords = np.empty((count, 3), dtype="<f4")
    for i, vertex in enumerate(bm.verts):
        if vertex.index != i:
            return old
        coords[i] = vertex.co
    if not np.isfinite(coords).all():
        return old
    result = old
    for start in range(0, count, mesh.CHUNK):
        key = f"p:{start // mesh.CHUNK}"
        blob = mesh._pack(coords[start:start+mesh.CHUNK])
        if old.get(key) != blob:
            if result is old:
                result = old.copy()
            result[key] = blob
    return result


def backup(name, fields):
    """Keep local base geometry without adding an object to the shared scene."""
    source = bpy.data.meshes.get(name)
    data = bpy.data.meshes.new("BT Conflict - " + name)
    try:
        if source:
            for material in source.materials:
                data.materials.append(material)
        mesh.apply(data, fields)
        data.use_fake_user = True
        return data.name
    except Exception:
        bpy.data.meshes.remove(data)
        raise
