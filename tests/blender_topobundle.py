# SPDX-License-Identifier: GPL-3.0-or-later
"""Three-way rebase tests with stable relative keys and sparse memberships."""

from pathlib import Path
import sys
from unittest.mock import Mock, patch

import bmesh
import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import editmesh, editweights, mesh, rig, sync, topobundle

KEY, SKIN = "mesh/Cube", "skin/Cube"
OWNER = {"object/Cube": {"kind": "MESH", "data": "Cube"}}


def sample(obj):
    geometry = editmesh.capture(obj.data)
    return {KEY: geometry, SKIN: editweights.capture(obj, geometry)}


def branch(direction, active=0, amount=1):
    bpy.ops.mesh.primitive_cube_add()
    obj = bpy.context.object
    obj.shape_key_add(name="Basis")
    obj.shape_key_add(name="Smile", from_mix=False)
    obj.active_shape_key_index = active
    obj.vertex_groups.new(name="Skin").add([0, 1, 2, 4], 0.25, "REPLACE")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_mode(type="FACE")
    bpy.ops.mesh.select_all(action="DESELECT")
    base = sample(obj)
    bm = bmesh.from_edit_mesh(obj.data)
    face = max(bm.faces, key=lambda f: direction * f.calc_center_median().z)
    face.select_set(True)
    bm.faces.active = face
    bmesh.update_edit_mesh(obj.data)
    if direction:
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, direction * amount)}) == {"FINISHED"}
    else:
        bm.verts.ensure_lookup_table()
        bm.verts[0][bm.verts.layers.deform.active][0] = 0.75
    result = sample(obj)
    bpy.ops.object.mode_set(mode="OBJECT")
    return base, result


def rebase(base, ours, theirs, expected):
    def welcome(seq, value):
        return dict(client="new", revision=seq, state={**value, **OWNER})

    replica = sync.Replica(welcome(1, base), mesh)
    replica.observe(base, ours)
    assert replica.outgoing()
    replica.resume(welcome(2, theirs))
    assert not replica.conflicts, replica.conflicts
    assert replica.wanted == {**expected, **OWNER}
    assert replica.outgoing()
    # Test the normal incremental retry path against the very same inputs.
    peer = sync.Replica(dict(welcome(1, base), client="remote"), mesh)
    peer.observe(base, theirs)
    receiver = sync.Replica(welcome(1, base), mesh)
    receiver.observe(base, ours)
    receiver.outgoing()
    receiver.receive(dict(peer.outgoing(), client="remote", revision=2))
    receiver.receive(dict(type="retry", seq=1, revision=2))
    assert not receiver.conflicts and receiver.wanted == replica.wanted
    assert receiver.outgoing()


def run():
    assert bpy.app.background
    for active in (0, 1):
        base, left = branch(-1, active)
        other, right = branch(1, active)
        assert base == other
        combined = topobundle.merge(KEY, (base, left, right))
        assert combined is not None, active
        assert combined == topobundle.merge(KEY, (base, right, left))
        assert combined[KEY]["topology"]["counts"] == [16, 28, 14, 56]
        rebase(base, left, right, combined)
        rebase(base, right, left, combined)
        # Both sides edit the same end. No partial key/skin assignment.
        _, overlap = branch(1, active, 2)
        assert topobundle.merge(KEY, (base, overlap, right)) is None
        client = sync.Replica(dict(client="a", revision=1, state={**base, **OWNER}), mesh)
        client.observe(base, overlap)
        client.resume(dict(client="b", revision=2, state={**right, **OWNER}))
        assert client.wanted == {**right, **OWNER} and KEY in client.conflicts
        assert client.recovery[KEY] == overlap[KEY]
        stale = {**left, SKIN: base[SKIN]}
        assert topobundle.merge(KEY, (base, stale, right)) is None

    base, left = branch(1)
    rename_race(base, left)
    _, painted = branch(0)
    final = topobundle.merge(KEY, (base, left, painted))
    assert final and final[KEY] == left[KEY]
    _, _, raw = next(rig._weight_blocks(final[SKIN], 12))
    assert dict(rig._PAIR.iter_unpack(raw))[0] == 0.75
    rebase(base, left, painted, final)
    rebase(base, painted, left, final)
    # The first mask and a weight edit can arrive together on reconnection.
    mask = ["POINT", "FLOAT", mesh._pack(np.array([0.75] + [0] * 7, "<f4"))]
    masked = painted | {KEY: painted[KEY] | {"a:.sculpt_mask": mask}}
    expected = topobundle.merge(KEY, (base, left, masked))
    assert expected and expected[SKIN] == final[SKIN]
    values = np.frombuffer(mesh._unpack(expected[KEY]["a:.sculpt_mask"][2], 12 * 4), "<f4")
    assert values[0] == 0.75 and not values[1:].any()
    rebase(base, left, masked, expected)
    rebase(base, masked, left, expected)
    same_name_race(base, left, painted, final)
    print("Bundled topology, non-Basis keys, weight-only races, resume and conflict recovery passed")


def rename_race(base, left):
    initial = {**base, **OWNER}
    target = {"object/Cube": {"kind": "MESH", "data": "Renamed"},
              "mesh/Renamed": base[KEY], SKIN: base[SKIN]}
    for resume in (True, False):
        replica = sync.Replica(dict(client="A", revision=1, state=initial), mesh)
        replica.observe(initial, {**left, **OWNER})
        patch = replica.outgoing()
        if resume:
            replica.resume(dict(client="A2", revision=2, state=target))
        else:
            peer = sync.Replica(dict(client="B", revision=1, state=initial), mesh)
            peer.observe(initial, target)
            replica.receive(dict(peer.outgoing(), client="B", revision=2))
            replica.receive(dict(type="retry", revision=2, seq=patch["seq"]))
        assert replica.wanted == target and replica.outgoing() is None
        assert KEY in replica.conflicts and replica.recovery[KEY] == left[KEY]


def same_name_race(base, extruded, painted, merged):
    """The owner is stable when both artists rename the mesh to the same name."""
    initial = {**base, **OWNER}
    moved = "mesh/Creature"

    def rename(state):
        return {"object/Cube": {"kind": "MESH", "data": "Creature"},
                moved: state[KEY], SKIN: state[SKIN]}

    _, overlap = branch(1, amount=2)
    for before, local, remote, expected, conflict in (
            (initial, extruded, base, extruded, False),
            (initial, base, extruded, extruded, False),
            (initial, extruded, painted, merged, False),
            (initial, painted, extruded, merged, False),
            (initial, overlap, extruded, extruded, True),
            # Two independent creations have no ancestor. Keep the winning
            # geometry and weights together, retaining a local recovery copy.
            ({}, extruded, base, base, True)):
        ours, theirs = rename(local), rename(remote)
        for resume in (False, True):
            replica = sync.Replica(dict(client="A", revision=1, state=before), mesh)
            replica.observe(before, ours)
            request = replica.outgoing()
            if resume:
                replica.resume(dict(client="A2", revision=2, state=theirs))
            else:
                peer = sync.Replica(dict(client="B", revision=1, state=before), mesh)
                peer.observe(before, theirs)
                replica.receive(dict(peer.outgoing(), client="B", revision=2))
                replica.receive(dict(type="retry", revision=2, seq=request["seq"]))
            assert replica.wanted == rename(expected)
            assert replica.wanted[SKIN]["layout"] == topobundle._identity(replica.wanted[moved])
            assert (moved in replica.conflicts) == conflict
            if conflict:
                assert replica.recovery[moved] == local[KEY] and replica.recovery[SKIN] == local[SKIN]
            else:
                assert not replica.recovery
            retry = replica.outgoing()
            if retry:
                receiver = sync.Replica(dict(client="B", revision=2, state=theirs), mesh)
                receiver.receive(dict(retry, client=replica.client, revision=3))
                assert receiver.server == replica.wanted
            else:
                assert replica.wanted == theirs
    print("Matching mesh renames, weight races and recovery passed after retries and reconnects")


def animated_owner():
    from blend_together import objectstructure
    base, result = branch(1)
    target = bpy.context.object
    mesh.apply(target.data, base[KEY], result[KEY], base[SKIN])
    rig.apply_skin(target, base[SKIN])
    keys = target.data.shape_keys
    keys.key_blocks[1].keyframe_insert(data_path="value", frame=1)
    action = keys.animation_data.action
    objectstructure.replace(target, result[KEY], base[KEY], result[SKIN], None)
    assert keys == target.data.shape_keys and keys.animation_data.action == action
    assert mesh.capture(target.data) == result[KEY] and rig.capture_skin(target) == result[SKIN]


def recovery_grids():
    from blend_together import live, sculpt
    import numpy as np
    obj = bpy.context.object
    mod = obj.modifiers.new("Detail", "MULTIRES")
    assert bpy.ops.object.multires_subdivide(modifier=mod.name) == {"FINISHED"}
    coords = sculpt._coords(obj)
    coords[11, 2] += 0.125
    sculpt.reshape(obj, mod, coords)
    detail = sculpt.capture(obj)
    name = live.backup(obj.data.name, mesh.capture(obj.data), detail=detail)
    backup = bpy.data.meshes[name]
    assert backup.use_fake_user and backup.users == 1
    with sculpt.temporary(backup, remove=False) as copy:
        clone = copy.modifiers.new("Detail", "MULTIRES")
        assert clone.total_levels == 1
        clone.levels = 1
        assert np.allclose(sculpt._coords(copy), coords, atol=2e-6)
    print("Recoverable displaced Multires surface passed")


def delayed_weight(new_group=False, rename=False):
    """A weight-only packet may arrive mid-extrusion, before the cage is sampled."""
    from blend_together.session import Session
    obj = bpy.context.object
    obj.vertex_groups.new(name="Skin").add([0], 0.25, "REPLACE")
    room = Session("127.0.0.1", 9045, "Artist", "test-token")
    room.link = Mock(pending=False)
    try:
        room.process([dict(type="welcome", client="A", peers={}, revision=0, state={})], 0.1)
        replica = room.replica
        room.process([dict(type="ack", seq=replica.waiting, revision=1)], 0.2)
        bpy.ops.object.mode_set(mode="EDIT")
        room.process([], 0.3)
        assert not replica.waiting
        prior = replica.server
        other = sync.Replica(dict(client="B", revision=replica.revision, state=prior), mesh)
        pairs = rig._PAIR.pack(0, 0.25) + rig._PAIR.pack(1, 0.75)
        weights = {**prior[SKIN], "group/Skin": [False, 2, mesh._pack(pairs)]}
        if new_group:
            weights["groups"] = ["Extra", "Skin"]
            weights["group/Extra"] = [False, 0, mesh._pack(b"")]
        other.observe(prior, {**prior, SKIN: weights})
        msg = dict(other.outgoing(), client="B", revision=replica.revision + 1)
        bpy.ops.mesh.select_mode(type="FACE")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(obj.data)
        face = max(bm.faces, key=lambda f: f.calc_center_median().z)
        face.select_set(True)
        bm.faces.active = face
        bmesh.update_edit_mesh(obj.data)
        assert bpy.ops.mesh.extrude_region_move(
            TRANSFORM_OT_translate={"value": (0, 0, 1)}) == {"FINISHED"}
        room.process([msg], 1.0, dragging=True)
        assert set(room.deferred) == {SKIN}
        if rename:
            from blend_together import live
            # Confirm the transform and rename the data before the next
            # capture. Retrying a failed backup must keep the original owner.
            bpy.ops.object.mode_set(mode="OBJECT")
            obj.data.name = "Moved"
            original = obj.data
            local = mesh.capture(original), rig.capture_skin(obj)
            assert len(original.vertices) == 12
            with patch.object(live, "backup", side_effect=ValueError("Busy recovery")) as backup:
                room.process([], 1.1)
                room.process([], 1.2)
                assert backup.call_count == 1
                assert obj.data == original and (mesh.capture(obj.data), rig.capture_skin(obj)) == local
                assert {"object/Cube", "mesh/Moved", KEY, SKIN} <= room.deferred.keys()
                assert not replica.submitted and not room.adapter.recoveries
            room.process([], 5.0)
            assert not room.deferred and not room.adapter.failures and not replica.submitted
            assert obj.data.name == "Cube" and rig.capture_skin(obj) == weights
            assert len(obj.data.vertices) == 8 and list(room.adapter.recoveries) == ["mesh/Moved"]
            saved = bpy.data.meshes[room.adapter.recoveries["mesh/Moved"]]
            proxy = bpy.data.objects.new("Check recovery", saved)
            try:
                assert (mesh.capture(saved), rig.capture_skin(proxy)) == local
            finally:
                bpy.data.objects.remove(proxy, do_unlink=False)
            print("Deferred weight with a renamed mesh and recovery retry passed")
            return
        room.adapter.dirty.add(obj.data.name)
        room.process([], 1.1, force=False)
        if new_group:
            assert set(room.deferred) == {KEY, SKIN} and replica.submitted is None
            assert replica.wanted[SKIN]["layout"] == topobundle._identity(replica.wanted[KEY])
            bpy.ops.object.mode_set(mode="OBJECT")
            room.process([], 1.2)
            assert KEY in replica.conflicts and KEY in room.adapter.recoveries
            assert not room.deferred and not room.adapter.failures
            return
        assert not room.deferred and not replica.conflicts and not room.adapter.failures
        assert {KEY, SKIN} <= replica.submitted["changes"].keys()
        assert replica.wanted[SKIN]["layout"] == topobundle._identity(replica.wanted[KEY])
        assert sample(obj)[SKIN] == replica.wanted[SKIN]
        assert len(bm.verts) == 12
        bm.verts.ensure_lookup_table()
        assert bm.verts[1][bm.verts.layers.deform.active][0] == 0.75
        print("Weight-only packet during a native extrusion passed")
    finally:
        room.close()


run()
bpy.ops.wm.read_factory_settings(use_empty=False)
delayed_weight()
bpy.ops.wm.read_factory_settings(use_empty=False)
delayed_weight(True)
bpy.ops.wm.read_factory_settings(use_empty=False)
delayed_weight(rename=True)
bpy.ops.wm.read_factory_settings(use_empty=False)
animated_owner()
bpy.ops.wm.read_factory_settings(use_empty=False)
recovery_grids()
