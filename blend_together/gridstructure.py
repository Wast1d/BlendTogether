# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage and merge embedded Multires grids on private topology snapshots."""

from contextlib import contextmanager

import bmesh
import bpy
import numpy as np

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


def _labels(bm, vertices, faces):
    # Fallback for callers without the topology merger's integer identities.
    coords = [vertices.setdefault(tuple(v.co), len(vertices)) for v in bm.verts]
    if len(set(coords)) != len(coords):
        raise ValueError("Ambiguous Multires vertices")
    ids, loops, starts = [], [], [0]
    for face in bm.faces:
        ring = tuple(coords[v.index] for v in face.verts)
        first = ring.index(min(ring))
        ids.append(faces.setdefault(ring[first:] + ring[:first], len(faces)))
        loops.extend(ring)
        starts.append(len(loops))
    return ids, loops, starts


class _Grid:
    """Track only integer addresses. Fetch Blender's loop wrappers on demand."""

    def __init__(self, obj, bm, identities, table, *, seed=None):
        self.obj = obj
        self.seed = seed
        self.bm = bm
        if table is None:
            table = _labels(bm, *identities)
        self.ids, self.loops, self.starts = (np.asarray(a, dtype=np.int32) for a in table)
        self.widths = np.diff(self.starts)
        if (len(self.ids) != len(bm.faces) or len(self.widths) != len(self.ids)
                or len(self.loops) != len(obj.data.loops) or self.starts[0] != 0
                or self.starts[-1] != len(self.loops) or np.any(self.widths < 3)
                or self.ids.min() < 0 or self.loops.min() < 0):
            raise ValueError("Invalid Multires face map")
        bm.faces.ensure_lookup_table()

    def index(self, num_faces):
        self.rows = np.full(num_faces, -1, np.int32)
        indices = np.arange(len(self.ids), dtype=np.int32)
        self.rows[self.ids] = indices
        if not np.array_equal(self.rows[self.ids], indices):
            raise ValueError("Ambiguous Multires face")

    def write(self):
        self.bm.to_mesh(self.obj.data)
        self.obj.data.update()

    def changed(self, base, size):
        touched = np.zeros(size, dtype=bool)
        for before, after in ((base, self), (self, base)):
            removed = after.rows[before.ids] < 0
            touched[before.loops[np.repeat(removed, before.widths)]] = True
        return touched

    def transfer(self, source, mask):
        """Copy whole rings in native order. Resolve mixed rims per corner."""
        starts = self.starts[:-1]
        rows = np.flatnonzero(np.logical_or.reduceat(mask, starts))
        if not rows.size:
            return
        take = source.rows[self.ids[rows]]
        if (take.min() < 0 or not np.array_equal(source.widths[take], self.widths[rows])):
            raise ValueError("Incompatible Multires donor face")
        whole = np.logical_and.reduceat(mask, starts)[rows]
        whole &= self.loops[starts[rows]] == source.loops[source.starts[take]]
        target, donor = self.bm.faces, source.bm.faces
        for i, j in zip(rows[whole].tolist(), take[whole].tolist()):
            for dest, old in zip(target[i].loops, donor[j].loops):
                dest.copy_from(old)
        for i, j in zip(rows[~whole].tolist(), take[~whole].tolist()):
            a, b = source.starts[j:j + 2]
            corners = dict(zip(source.loops[a:b], donor[j].loops))
            for k, loop in enumerate(target[i].loops, int(starts[i])):
                if mask[k]:
                    loop.copy_from(corners[self.loops[k]])

    def inherit(self, base, touched, detail):
        # A topology edit often leaves most of the sculpt untouched.
        # Reuse the native grids outside the patch. Give affected corners
        # a blank displacement copied from Blender's template.
        changed = touched[self.loops]
        missing = np.logical_or.reduceat(changed, self.starts[:-1])
        if missing.any():
            blank = bmesh.new(use_operators=False)
            try:
                blank.from_mesh(self.seed)
                corner = next(iter(next(iter(blank.faces)).loops))
                for i in np.flatnonzero(missing).tolist():
                    for loop in self.bm.faces[i].loops:
                        loop.copy_from(corner)
            finally:
                blank.free()
        self.transfer(base, ~changed)
        self.write()
        # Verify the full donor in its own frame before accepting this
        # prediction. Otherwise Blender reshapes it from the real payload.
        if not sculpt._apply(self.obj, detail, verify=True):
            return True
        self.bm.clear()
        self.bm.from_mesh(self.obj.data)
        self.bm.faces.ensure_lookup_table()
        return False

    def verify_untouched(self, base, touched, detail):
        if self.seed and self.inherit(base, touched, detail):
            return
        # A concurrent sculpt on a retained *or removed* region cannot be
        # silently overwritten. Put the old grids back at unaffected corners
        # and compare the entire donor surface in its own topology.
        self.transfer(base, ~touched[self.loops])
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
def _seed(detail, cages):
    # Subdividing four full cages creates the same zero grid per corner.
    # Ask Blender to allocate a template once and copy the native MDisps
    # layer, without guessing its size or accessing internal pointers.
    level = detail["topology"][1]
    if not level or any("a:crease_vert" in g or "a:crease_edge" in g for g in cages):
        yield None
        return
    with sculpt.temporary(bpy.data.meshes.new(".BlendTogether-template")) as obj:
        obj.data.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
        sculpt._check(obj, level)
        mod = obj.modifiers.new("Template", "MULTIRES")
        sculpt._subdivide(obj, mod, level)
        yield obj.data


def _fill(bm, seed, data, blank):
    # Import the template first to establish the hidden loop layer.
    bm.from_mesh(seed)
    vertices = tuple(bm.verts)
    template = next(iter(bm.faces))
    corner = next(iter(template.loops))
    bm.from_mesh(data)
    if not blank:
        for face in bm.faces:
            if face != template:
                for loop in face.loops:
                    loop.copy_from(corner)
    for v in vertices:
        bm.verts.remove(v)
    if blank:
        # Every corner will be assigned during the merge. Materialize
        # this BMesh just once after all its native grids are populated.
        bm.verts.index_update()
    else:
        bm.to_mesh(data)
        data.update()


def _modifier(obj, detail, *, subdivide=False):
    mod = obj.modifiers.new(detail["name"], "MULTIRES")
    for key in sculpt.OPTIONS:
        if key in detail["settings"] and hasattr(mod, key):
            setattr(mod, key, detail["settings"][key])
    level = detail["topology"][1]
    if subdivide:
        sculpt._subdivide(obj, mod, level)
    if mod.total_levels != level:
        raise ValueError("Unexpected Multires level count")
    for key in sculpt.LEVELS:
        setattr(mod, key, detail["settings"][key])
    return mod


@contextmanager
def _grid(geometry, detail, identities, seed, table, *, blank=False, donor=False):
    # BMLoop.copy_from copies every loop layer. Keep these private BMeshes
    # identical in layout, with only native MDisps on the corner domain.
    level = detail["topology"][1]
    with sculpt.temporary(bpy.data.meshes.new(".BlendTogether-grids")) as obj:
        if seed:
            topology = geometry["topology"]
            counts = topology["counts"]
            indices = mesh._read_indices(topology, counts)
            positions = mesh._read_positions(None, counts, geometry, None)
            mesh._build(obj.data, counts, indices, positions)
            # A context manager would otherwise retain these decoded arrays
            # for the entire four-way operation.
            del indices, positions
            if obj.data.validate():
                raise ValueError("Invalid Multires cage connectivity")
            obj.data.update(calc_edges_loose=True)
            sculpt._check(obj, level)
            layout = bmesh.new(use_operators=False)
            try:
                _fill(layout, seed, obj.data, blank or donor)
                if blank or donor:
                    yield _Grid(obj, layout, identities, table, seed=seed if donor else None)
                    return
            finally:
                layout.free()
        else:
            cage = {k: v for k, v in geometry.items()
                    if k in {"topology", "a:crease_vert", "a:crease_edge"} or k.startswith("p:")}
            cage["shape_layout"] = []
            mesh.apply(obj.data, cage)
        if blank:
            sculpt._check(obj, level)
            _modifier(obj, detail, subdivide=True)
        else:
            sculpt._apply(obj, detail, verify=True)
        bm = bmesh.new(use_operators=False)
        try:
            bm.from_mesh(obj.data)
            yield _Grid(obj, bm, identities, table)
        finally:
            bm.free()


def _combine(final, base, branches, details, faces):
    if len(final.ids) != len(faces):
        raise ValueError("Missing Multires faces")
    grids = (base, *branches, final)
    num_faces = 1 + max(int(grid.ids.max()) for grid in grids)
    num_verts = 1 + max(int(grid.loops.max()) for grid in grids)
    if (num_faces > sum(len(grid.ids) for grid in grids)
            or num_verts > sum(len(grid.bm.verts) for grid in grids)):
        raise ValueError("Sparse Multires face map")
    for grid in grids:
        grid.index(num_faces)
    sides, taken = np.asarray(faces, dtype=np.int32).T
    if sides.min() < 0 or sides.max() > 1 or taken.min() < 0:
        raise ValueError("Invalid Multires face source")
    for side, branch in enumerate(branches):
        selected = sides == side
        if not np.array_equal(branch.ids[taken[selected]], final.ids[selected]):
            raise ValueError("Incompatible Multires face order")
    touched = [branch.changed(base, num_verts) for branch in branches]
    if np.any(touched[0] & touched[1]):
        raise ValueError("Overlapping Multires patches")
    # A sculpt-only donor can contribute all unaffected corners. Restore
    # its original grids along the opposing patch first, including deleted
    # faces. The whole-surface check below rejects even a shared rim stroke.
    for side in (0, 1):
        if not touched[side].any() and touched[1 - side].any():
            touched[side] = ~touched[1 - side]
    for branch, changed, detail in zip(branches, touched, details):
        branch.verify_untouched(base, changed, detail)
    # Opposite extrusions can own different corners of one preserved face.
    owner = np.zeros(num_verts, dtype=np.uint8)
    owner[touched[0]], owner[touched[1]] = 1, 2
    corners = owner[final.loops]
    for i, source in enumerate((base, *branches)):
        final.transfer(source, corners == i)
    final.write()
    mod = sculpt.modifier(final.obj) or _modifier(final.obj, details[0])
    return sculpt._capture(final.obj, mod, None, private=True)


def merge(final_mesh, local_mesh, remote_mesh, local_detail, remote_detail,
          faces, base_mesh=None, base_detail=None, *, face_maps=None):
    """Merge disjoint patches, returning None on an ambiguous or lossy transfer."""
    try:
        from .sync import merge_levels

        level = base_detail["topology"][1]
        if any(detail["topology"][1] != level or detail["name"] != base_detail["name"]
               for detail in (local_detail, remote_detail)):
            return None
        # The three display levels are independent of the embedded grids.
        # Evaluate at full resolution as usual, then stage the resolved
        # settings with the cage. A settings-only peer can still take the
        # fast path, retaining the structural donor's exact surface blocks.
        settings, collision = merge_levels(level, base_detail["settings"],
                                           local_detail["settings"], remote_detail["settings"])
        if collision or settings is None:
            return None
        base_detail, local_detail, remote_detail = (
            detail | {"settings": settings} for detail in (base_detail, local_detail, remote_detail)
        )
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
        identities = ({}, {})
        a, b, c, d = face_maps if face_maps is not None else (None,) * 4
        with (_seed(base_detail, (base_mesh, local_mesh, remote_mesh, final_mesh)) as seed,
              _grid(base_mesh, base_detail, identities, seed, a) as base,
              _grid(local_mesh, local_detail, identities, seed, b, donor=True) as local,
              _grid(remote_mesh, remote_detail, identities, seed, c, donor=True) as remote,
              _grid(final_mesh, base_detail, identities, seed, d, blank=True) as final):
            result = _combine(final, base, (local, remote), (local_detail, remote_detail), faces)
            return result if result["topology"][0] == sculpt._signature(topology) else None
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RuntimeError, OverflowError):
        return None
