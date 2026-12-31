# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage and merge embedded Multires grids on private topology snapshots."""

from contextlib import contextmanager

import bmesh
import bpy

from . import mesh, sculpt


def stage(target, detail):
    """Populate an unlinked, caller-owned cage without changing the artist's mode."""
    if (target.type != "MESH" or target.mode != "OBJECT" or target.users_collection
            or target.modifiers or not detail):
        raise ValueError("Expected a private cage without modifiers")
    before = mesh.capture(target.data, owner_index={})
    objects = bpy.context.scene.collection.objects
    objects.link(target)
    try:
        sculpt._apply(target, detail, verify=True)
        mod = sculpt.modifier(target)
        if mod.name != detail["name"] or any(
                getattr(mod, key) != detail["settings"][key] for key in sculpt.OPTIONS + sculpt.LEVELS
                if key in detail["settings"] and hasattr(mod, key)):
            raise ValueError("Incompatible Multires settings")
        if mesh.capture(target.data, before, owner_index={}) != before:
            raise ValueError("Multires reconstruction changed the base cage")
    finally:
        objects.unlink(target)
    return target


class _Grid:
    """Index the oriented faces of one stripped-down Multires proxy."""

    def __init__(self, obj, bm, identities):
        self.obj = obj
        self.bm = bm
        coords = [tuple(v.co) for v in bm.verts]
        if len(set(coords)) != len(coords):
            raise ValueError("Ambiguous Multires vertices")
        self.ids = []
        self.rows = {}
        for face in bm.faces:
            ring = tuple(coords[v.index] for v in face.verts)
            start = ring.index(min(ring))
            key = ring[start:] + ring[:start]
            identity = identities.setdefault(key, len(identities))
            if identity in self.rows:
                raise ValueError("Ambiguous Multires face")
            self.ids.append(identity)
            # Avoid repeated linked-list walks on large n-gons.
            self.rows[identity] = (ring, tuple(face.loops), start)

    def write(self):
        self.bm.to_mesh(self.obj.data)
        self.obj.data.update()

    def changed(self, base):
        touched = set()
        for identity in self.rows.keys() ^ base.rows.keys():
            ring, _, _ = self.rows.get(identity) or base.rows[identity]
            touched.update(ring)
        return touched

    def verify_untouched(self, base, touched, detail):
        # A concurrent sculpt on a retained *or removed* region cannot be
        # silently overwritten. Put the old grids back at unaffected corners
        # and compare the entire donor surface in its own topology.
        for identity in self.rows.keys() & base.rows.keys():
            ring, loops, start = self.rows[identity]
            _, old, offset = base.rows[identity]
            for i, loop in enumerate(loops):
                if ring[i] not in touched:
                    loop.copy_from(old[(i + offset - start) % len(ring)])
        self.write()
        # A previous cage move can predate the structural patch. Donor
        # displacement grids were published in the room's original frame,
        # which may differ from both the old and the merged cage positions.
        frame = sculpt._reference(detail, sculpt._cage(self.obj.data))
        if frame is not None:
            sculpt._set_cage(self.obj.data, frame)
        n = detail["topology"][2]
        points = mesh._read_positions(None, [n], detail, None).reshape(-1, 3)
        sculpt.modifier(self.obj).levels = detail["topology"][1]
        sculpt._verify_surface(self.obj, points)


@contextmanager
def _grid(geometry, detail, identities, *, blank=False):
    # BMLoop.copy_from copies every loop layer. Keep these private BMeshes
    # identical in layout, with only native MDisps on the corner domain.
    cage = {k: v for k, v in geometry.items()
            if k in {"topology", "a:crease_vert", "a:crease_edge"} or k.startswith("p:")}
    cage["shape_layout"] = []
    level = detail["topology"][1]
    with sculpt.temporary(bpy.data.meshes.new(".BlendTogether-grids")) as obj:
        mesh.apply(obj.data, cage)
        if blank:
            sculpt._check(obj, level)
            mod = obj.modifiers.new(detail["name"], "MULTIRES")
            for key in sculpt.OPTIONS:
                if key in detail["settings"] and hasattr(mod, key):
                    setattr(mod, key, detail["settings"][key])
            sculpt._subdivide(obj, mod, level)
            for key in sculpt.LEVELS:
                setattr(mod, key, detail["settings"][key])
        else:
            sculpt._apply(obj, detail, verify=True)
        bm = bmesh.new()
        try:
            bm.from_mesh(obj.data)
            yield _Grid(obj, bm, identities)
        finally:
            bm.free()


def _combine(final, base, branches, details, faces):
    if len(final.ids) != len(faces):
        raise ValueError("Missing Multires faces")
    touched = [branch.changed(base) for branch in branches]
    if touched[0] & touched[1]:
        raise ValueError("Overlapping Multires patches")
    # A sculpt-only donor can contribute all unaffected corners. Restore
    # its original grids along the opposing patch first, including deleted
    # faces. The whole-surface check below rejects even a shared rim stroke.
    for side in (0, 1):
        if not touched[side] and touched[1 - side]:
            touched[side] = {point for ring, _, _ in base.rows.values() for point in ring
                             if point not in touched[1 - side]}
    for branch, changed, detail in zip(branches, touched, details):
        branch.verify_untouched(base, changed, detail)
    for identity, (side, index) in zip(final.ids, faces):
        if (side not in (0, 1) or index < 0 or branches[side].ids[index] != identity):
            raise ValueError("Incompatible Multires face order")
        ring, loops, start = final.rows[identity]
        # An extrusion changes the displacement frame at a shared rim.
        # Opposite extrusions can therefore own different corners of one
        # preserved face. Match the entire incident fan, not just its polygon.
        for i, loop in enumerate(loops):
            point = ring[i]
            donor = (branches[0] if point in touched[0] else
                     branches[1] if point in touched[1] else base)
            _, source, offset = donor.rows[identity]
            loop.copy_from(source[(i + offset - start) % len(ring)])
    final.write()
    mod = sculpt.modifier(final.obj)
    return sculpt._capture(final.obj, mod, None, private=True)


def merge(final_mesh, local_mesh, remote_mesh, local_detail, remote_detail,
          faces, base_mesh=None, base_detail=None):
    """Merge disjoint patches, returning None on an ambiguous or lossy transfer."""
    try:
        for detail in (local_detail, remote_detail):
            if (detail["topology"][1] != base_detail["topology"][1]
                    or detail["name"] != base_detail["name"]
                    or detail["settings"] != base_detail["settings"]):
                return None
        # A non-structural peer may only have moved points, weights, keys or
        # UVs. If the merged cage keeps the structural edit's exact index
        # order, retain its original frame and compressed surface verbatim.
        # Stage still verifies reconstruction against that frame before the
        # live BMesh is changed. No corner remap is necessary on this path.
        states = (local_mesh, remote_mesh)
        details = (local_detail, remote_detail)
        topology = final_mesh["topology"]
        counts = topology["counts"]
        for side, donor in enumerate(states):
            other, detail = 1 - side, details[side]
            if (topology == base_mesh["topology"] or donor["topology"] != topology
                    or states[other]["topology"] != base_mesh["topology"]
                    or details[other] != base_detail or not detail.get("cage")
                    or any(donor.get(k) != final_mesh.get(k)
                           for k in ("a:crease_vert", "a:crease_edge"))):
                continue
            signature, level, n = detail["topology"]
            if (signature != sculpt._signature(topology) or len(faces) != counts[2]
                    or type(level) is not int or not 0 <= level <= sculpt.MAX_LEVELS
                    or type(n) is not int or not 0 < n <= sculpt.MAX_VERTS
                    or any(b not in (0, 1) or not 0 <= j < states[b]["topology"]["counts"][2]
                           or (b == side and j != i) for i, (b, j) in enumerate(faces))):
                return None
            mesh._unpack(detail["cage"], 12 * counts[0])
            mesh._read_positions(None, [n], detail, None)
            return detail
        identities = {}
        with (_grid(base_mesh, base_detail, identities) as base,
              _grid(local_mesh, local_detail, identities) as local,
              _grid(remote_mesh, remote_detail, identities) as remote,
              _grid(final_mesh, base_detail, identities, blank=True) as final):
            return _combine(final, base, (local, remote), (local_detail, remote_detail), faces)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, OverflowError):
        return None
