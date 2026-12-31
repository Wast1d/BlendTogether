# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Grids on merged Edit Mode cages must match sequential Blender edits."""

from pathlib import Path
import sys
import tempfile

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmultires, gridstructure, mesh, sculpt


def points(state):
    return mesh._read_positions(None, [state["topology"][2]], state, None).reshape(-1, 3)


def compare(actual, expected):
    assert actual["topology"] == expected["topology"]
    assert actual["settings"] == expected["settings"]
    np.testing.assert_allclose(points(actual), points(expected), rtol=2e-6, atol=1e-6)


def ring_map(data):
    return {tuple(tuple(data.vertices[i].co) for i in p.vertices): p.index for p in data.polygons}


def face_maps(*rings):
    """Simulate the dense topology merger's shared integer identities."""
    vertices, faces, maps = {}, {}, []
    for snapshot in rings:
        ids, loops, starts = [], [], [0]
        for polygon in snapshot:
            ring = tuple(vertices.setdefault(v, len(vertices)) for v in polygon)
            first = ring.index(min(ring))
            key = ring[first:] + ring[:first]
            ids.append(faces.setdefault(key, len(faces)))
            loops.extend(ring)
            starts.append(len(loops))
        maps.append(tuple(np.asarray(column, dtype=np.int32) for column in (ids, loops, starts)))
    return maps


def branch(original, previous, signs, delete, *, diagonal=False):
    obj = original.copy()
    obj.data = original.data.copy()
    bpy.context.scene.collection.objects.link(obj)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    for sign in signs:
        bpy.ops.mesh.select_mode(type="FACE")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(obj.data)
        direction = (sign, sign, 0) if diagonal else (0, 0, sign)
        face = max(bm.faces, key=lambda f: f.calc_center_median().dot(direction))
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(obj.data, destructive=False)
        if delete:
            assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}
        else:
            assert bpy.ops.mesh.extrude_region_move(
                TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
    with editmultires._snapshot(obj, bmesh.from_edit_mesh(obj.data)) as data:
        geometry = mesh.capture(data, owner_index={})
        rings = ring_map(data)
    detail = sculpt.capture(obj, previous)
    assert obj.mode == "EDIT"
    # Exit only to switch between independent local simulations.
    bpy.ops.object.mode_set(mode="OBJECT")
    compare(sculpt.capture(obj), detail)
    return obj, geometry, detail, rings


def exercise(original, delete, anchor):
    base = mesh.capture(original.data)
    initial = sculpt.capture(original, anchor)
    assert initial["cage"] == anchor["cage"] != base["p:0"]
    artist, left, local, a = branch(original, initial, (1,), delete)
    _, right, remote, b = branch(original, initial, (-1,), delete)
    _, final, reference, rings = branch(original, initial, (1, -1), delete)
    faces = [(0, a[f]) if f in a else (1, b[f]) for f in rings]
    bpy.ops.object.select_all(action="DESELECT")
    bpy.context.view_layer.objects.active = artist
    artist.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    editor = bmesh.from_edit_mesh(artist.data)
    before = [tuple(v.co) for v in editor.verts]

    # Replacing a retained or deleted region must never erase a sculpt.
    altered = local | {"p:0": mesh._pack(points(local) + np.float32(0.05))}
    for bad, order in ((altered, faces), (local, faces[::-1])):
        assert gridstructure.merge(final, left, right, bad, remote, order, base, initial) is None
    merged = gridstructure.merge(final, left, right, local, remote, faces, base, initial)
    compare(merged, reference)
    maps = face_maps(ring_map(original.data), a, b, rings)
    compare(gridstructure.merge(final, left, right, local, remote, faces, base, initial,
                                face_maps=maps), reference)
    assert gridstructure.merge(final, left, right, altered, remote, faces, base, initial,
                               face_maps=maps) is None
    broken = maps[:-1] + [(maps[-1][0], maps[-1][1], maps[-1][2][:-1])]
    assert gridstructure.merge(final, left, right, local, remote, faces, base, initial,
                               face_maps=broken) is None
    reverse = [(1 - side, i) for side, i in faces]
    compare(gridstructure.merge(final, right, left, remote, local, reverse, base, initial), merged)

    data = bpy.data.meshes.new("Staged mesh")
    target = bpy.data.objects.new("Staging", data)
    try:
        mesh.apply(data, final)
        target.vertex_groups.new(name="Weights").add([0], 0.375, "REPLACE")
        try:
            gridstructure.stage(target, initial)
        except ValueError:
            pass
        else:
            raise AssertionError("Mismatched Multires topology accepted")
        assert not target.users_collection and not target.modifiers
        assert gridstructure.stage(target, merged) == target
        assert not target.users_collection
        assert mesh.capture(data) == final
        assert before == [tuple(v.co) for v in editor.verts]
        assert bpy.context.edit_object == artist and bpy.context.mode == "EDIT_MESH"

        # Exercise the actual BMesh import with the old Multires still live.
        editor.clear()
        editor.from_mesh(data, use_shape_key=True, shape_key_index=0)
        editor.normal_update()
        bmesh.update_edit_mesh(artist.data, loop_triangles=True, destructive=True)
        compare(sculpt.capture(artist), reference)
        assert artist.mode == "EDIT" and artist.data.is_editmode
    finally:
        bpy.data.objects.remove(target, do_unlink=True)
        bpy.data.meshes.remove(data)

    bpy.ops.object.mode_set(mode="OBJECT")
    compare(sculpt.capture(artist), reference)
    assert artist.vertex_groups["Weights"].weight(0) == 0.375
    assert mesh.capture(artist.data) == final
    assert not any(o.name.startswith(".BlendTogether") for o in bpy.data.objects)
    assert not any(m.name.startswith(".BlendTogether") for m in bpy.data.meshes)
    return artist.name, reference


def mixed(original, anchor, delete):
    base = mesh.capture(original.data)
    artist, final, edited, rings = branch(original, anchor, (1,), delete)
    faces = [(0, i) for i in rings.values()]
    # Moving a bottom cage vertex changes the live surface without changing
    # any grid. Reuse the structural donor's actual compressed frame.
    bottom = min(original.data.vertices, key=lambda v: v.co.z)
    coord = tuple(bottom.co)
    moved = next(v for v in artist.data.vertices if tuple(v.co) == coord)
    moved.co.x += 0.125
    artist.data.update()
    result = mesh.capture(artist.data)
    cage = sculpt._cage(original.data)
    cage[3 * bottom.index] += 0.125
    peer = base | {"p:0": mesh._pack(cage)}
    reused = gridstructure.merge(result, final, peer, edited, anchor, faces, base, anchor)
    assert reused == edited and reused["cage"] != result["p:0"]
    reverse = [(1, i) for _, i in faces]
    assert gridstructure.merge(result, peer, final, anchor, edited, reverse, base, anchor) == edited
    # Moving an existing vertex or changing the display resolution must
    # neither discard the extrusion nor reproject its displaced surface.
    display = anchor | {"settings": anchor["settings"] | {"levels": 0}}
    render = edited | {"settings": edited["settings"] | {"render_levels": 0}}
    expected = render | {"settings": render["settings"] | {"levels": 0}}
    assert gridstructure.merge(result, peer, final, display, render, reverse, base, anchor) == expected
    assert gridstructure.merge(result, final, peer, render, display, faces, base, anchor) == expected
    for changes in ({"levels": 2}, {"levels": True}, {"sculpt_levels": 3},
                    {"quality": anchor["settings"]["quality"] + 1}):
        other = edited | {"settings": edited["settings"] | changes}
        assert gridstructure.merge(result, final, peer, other, display, faces, base, anchor) is None
    assert anchor["settings"]["levels"] == 1 and edited["settings"]["levels"] == 1
    assert gridstructure.merge(result, final, peer, edited | {"p:0": "bad"},
                               anchor, faces, base, anchor) is None
    with sculpt.temporary(bpy.data.meshes.new("Moved cage")) as target:
        mesh.apply(target.data, result)
        sculpt._apply(target, reused, verify=True)
        compare(sculpt.capture(target, reused), edited)
        assert mesh.capture(target.data) == result
        np.testing.assert_allclose(sculpt._surface(target, sculpt.modifier(target)),
                                   sculpt._surface(artist, sculpt.modifier(artist)),
                                   rtol=2e-6, atol=2e-6)
    for sign in (-1, 1):
        donor = original.copy()
        donor.data = original.data.copy()
        bpy.context.scene.collection.objects.link(donor)
        sculpt._isolate_basis(donor)
        mod = sculpt.modifier(donor)
        mod.levels = mod.total_levels
        high = sculpt._coords(donor)
        brush = high[:, 2] * sign > 0.6
        assert brush.any()
        high[brush, 0] += 0.04
        high[brush, 2] += 0.025
        sculpt.reshape(donor, mod, high)
        mod.levels = 1
        stroke = sculpt.capture(donor, anchor)
        merged = gridstructure.merge(final, final, base, edited, stroke, faces, base, anchor)
        if sign == 1:
            assert merged is None, "A stroke across the changed rim must not be discarded"
            continue
        _, _, reference, _ = branch(donor, stroke, (1,), delete)
        # Native extrusion can allocate new edges in a different order each
        # time. Require a bijection of displaced points in local space.
        actual, expected = points(merged), points(reference)
        assert merged["topology"] == edited["topology"] and actual.shape == expected.shape
        distance = np.linalg.norm(actual[:, None] - expected[None], axis=-1)
        nearest = np.argmin(distance, axis=1)
        assert len(set(nearest)) == len(actual)
        np.testing.assert_allclose(actual, expected[nearest], rtol=2e-6, atol=2e-6)
        assert np.max(abs(actual - points(edited))) > 0.02


def levels_only(obj, mod):
    """No allocation for display-only changes. Altered grids must still be staged."""
    from unittest.mock import patch
    from blend_together.scene import Scene

    topic = "multires/" + obj.name
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    adapter = Scene(bpy.context.scene)
    before = sculpt.capture(obj)
    after = before | {"settings": before["settings"] | {"levels": 0, "render_levels": 1}}
    with patch.object(editmultires, "_snapshot", wraps=editmultires._snapshot) as snapshot:
        adapter.apply({topic: after}, {topic}, {topic: before})
        assert not adapter.failures and not snapshot.called
        assert mod.levels == 0 and mod.render_levels == 1
        adapter.apply({topic: before}, {topic}, {topic: after})
        assert not adapter.failures and not snapshot.called
        for bad in ({"p:0": "bad"}, {"settings": before["settings"] | {"levels": True}}):
            snapshot.reset_mock()
            adapter.apply({topic: after | bad}, {topic}, {topic: before})
            assert topic in adapter.failures and snapshot.called
    assert obj.mode == "EDIT" and sculpt.capture(obj, before) == before
    bpy.ops.object.mode_set(mode="OBJECT")
    print("Display-only Multires changes skipped staging and malformed grids were rejected")


def inherited():
    """Disjoint extrusions around a localized sculpt need just the base reshape."""
    from unittest.mock import patch

    bpy.ops.mesh.primitive_grid_add(x_subdivisions=16, y_subdivisions=16, size=1)
    original = bpy.context.object
    mod = original.modifiers.new("Relief", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    high = sculpt._coords(original)
    high[np.argmin(np.sum(high ** 2, axis=1)), 2] += 0.125
    sculpt.reshape(original, mod, high)
    initial = sculpt.capture(original)
    base = mesh.capture(original.data)
    obj, left, local, a = branch(original, initial, (1,), False, diagonal=True)
    _, right, remote, b = branch(original, initial, (-1,), False, diagonal=True)
    _, final, reference, rings = branch(original, initial, (1, -1), False, diagonal=True)
    faces = [(0, a[f]) if f in a else (1, b[f]) for f in rings]
    maps = face_maps(ring_map(original.data), a, b, rings)

    def combine(donor):
        return gridstructure.merge(final, left, right, donor, remote, faces, base, initial,
                                   face_maps=maps)

    with patch.object(sculpt, "_reshape_checked", wraps=sculpt._reshape_checked) as reshape:
        compare(combine(local), reference)
        assert reshape.call_count == 1, reshape.call_count
    # Change displacement on the new face. A zero-grid shortcut would
    # silently discard this stroke, so require fallback and check its height.
    changed = sculpt._coords(obj)
    changed[np.argmax(changed[:, 2]), 2] += 0.125
    sculpt.reshape(obj, sculpt.modifier(obj), changed)
    stroke = sculpt.capture(obj, local)
    with patch.object(sculpt, "_reshape_checked", wraps=sculpt._reshape_checked) as reshape:
        result = combine(stroke)
        assert reshape.call_count >= 2
    assert np.isclose(points(result)[:, 2].max(), changed[:, 2].max(), atol=2e-6)
    assert combine(local | {"p:0": "damaged"}) is None
    assert not any(o.name.startswith(".BlendTogether") for o in bpy.data.objects)
    print("Inherited Multires corners, native fallback and damaged donor rejection passed")


def run():
    assert bpy.app.background and not bpy.data.filepath
    original = bpy.context.object
    mod = original.modifiers.new("Detail", "MULTIRES")
    for _ in range(2):
        assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    surface = sculpt._coords(original)
    # Include every rim and extraordinary vertex. Copying an entire face from
    # either artist would lose detail along the opposite extrusion's border.
    surface += np.random.default_rng(42).uniform(-0.2, 0.2, surface.shape).astype("<f4")
    sculpt.reshape(original, mod, surface)
    mod.levels = 1
    anchor = sculpt.capture(original)
    for delete in (False, True):
        mixed(original, anchor, delete)
    original.data.vertices[2].co.x += 0.125
    original.data.update()
    original.shape_key_add(name="Basis")
    smile = original.shape_key_add(name="Smile")
    smile.data[0].co.x += 0.25
    smile.value = 0.375
    original.active_shape_key_index = 0
    original.vertex_groups.new(name="Weights").add([0], 0.375, "REPLACE")
    levels_only(original, mod)
    results = [exercise(original, delete, anchor) for delete in (False, True)]
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "structure.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        for name, reference in results:
            artist = bpy.data.objects[name]
            compare(sculpt.capture(artist), reference)
            assert artist.vertex_groups["Weights"].weight(0) == 0.375
            assert artist.data.shape_keys.key_blocks["Smile"].value == 0.375
    print("Multires extrusions, deletions, concurrent sculpts, keys, weights and persistence passed")


def dense():
    """Run separately with -- --dense. Time the merge after building correspondence."""
    from time import perf_counter

    assert bpy.app.background and not bpy.data.filepath
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=225, y_subdivisions=225, size=3)
    obj = bpy.context.object
    mod = obj.modifiers.new("Detail", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    high = sculpt._coords(obj)
    high[::256, 2] += 0.003
    sculpt.reshape(obj, mod, high)
    initial = sculpt.capture(obj)
    base = mesh.capture(obj.data)
    _, left, local, a = branch(obj, initial, (1,), False, diagonal=True)
    _, right, remote, b = branch(obj, initial, (-1,), False, diagonal=True)
    _, final, reference, rings = branch(obj, initial, (1, -1), False, diagonal=True)
    faces = [(0, a[f]) if f in a else (1, b[f]) for f in rings]
    maps = face_maps(ring_map(obj.data), a, b, rings)
    start = perf_counter()
    merged = gridstructure.merge(final, left, right, local, remote, faces, base, initial,
                                 face_maps=maps)
    elapsed = perf_counter() - start
    compare(merged, reference)
    n = final["topology"]["counts"][0]
    assert n > 50_000 and len(points(merged)) > 200_000
    error = np.max(abs(points(merged) - points(reference)))
    print(f"Multires merge {n} cage points, {len(points(merged))} displaced, "
          f"{elapsed:.3f}s, maximum error {error:.3g}")


if "--dense" in sys.argv:
    dense()
else:
    run()
    inherited()
