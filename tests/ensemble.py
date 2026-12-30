# SPDX-License-Identifier: GPL-3.0-or-later
"""Run real loopback clients with Python 3.11+ and a headless Blender build.

    python tests/ensemble.py /path/to/blender [keyed identity reconnect ...]
"""

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

SCENARIOS = ("keyed", "object_only", "identity", "reconnect", "palette",
             "concurrent", "simultaneous", "mesh_vertices", "mesh_topology")
LOCAL = "127.0.0.1"
SCRIPT = Path(__file__).resolve()


def launch(blender, scenario):
    count = 3 if scenario in ("concurrent", "simultaneous", "mesh_vertices") else 2
    with tempfile.TemporaryDirectory() as work:
        with socket.socket() as test:
            test.bind((LOCAL, 0))
            port = str(test.getsockname()[1])
        env = dict(os.environ, BT_TEST_TOKEN=secrets.token_urlsafe(24))
        processes = []
        try:
            for i in range(count):
                args = [blender, "-b", "--factory-startup", "--online-mode", "--python-exit-code", "1",
                        "--python", str(SCRIPT), "--", "ensemble", scenario, work, str(i), str(count), port]
                processes.append(subprocess.Popen(args, env=env))
            end = time.monotonic() + 100
            while any(p.poll() is None for p in processes):
                if time.monotonic() > end or any(p.poll() not in (0, None) for p in processes):
                    raise AssertionError(f"{scenario} terminated before all the checks")
                time.sleep(0.1)
            assert all(p.returncode == 0 for p in processes)
            # Also compare the order of concurrently appended strokes. Each
            # participant having the right set would still allow divergence.
            results = [json.loads((Path(work) / f"{i}.json").read_text()) for i in range(count)]
            assert all(r == results[0] for r in results), (scenario, results)
            print(f"{scenario} passed on {count} Blender processes", flush=True)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)


def run_artist():
    import bpy
    sys.path.insert(0, str(SCRIPT.parents[1]))
    from blend_together import register, ui, unregister
    from blend_together.scene import pencil
    from blend_together.session import Session
    from blend_together.wire import Channel

    assert bpy.app.background and bpy.app.online_access and not bpy.data.filepath
    scenario, work, artist, size, port = sys.argv[-5:]
    folder, me, count = Path(work), int(artist), int(size)
    host = me == 0
    legacy = bpy.app.version < (4, 3, 0)
    room = None
    result = {}

    def until(check, label, pump=True):
        end = time.monotonic() + 35
        while not check():
            if time.monotonic() > end:
                revision = room and room.replica and room.replica.revision
                raise AssertionError((scenario, me, label, revision, room and room.deferred.keys()))
            if room and pump:
                room.tick()
                assert not room.adapter.failures, room.adapter.failures
                if room.replica:
                    assert not room.replica.conflicts, room.replica.conflicts
            time.sleep(0.01)

    def signal(label):
        (folder / f"{me}-{label}").touch()

    def wait(i, label, pump=True):
        until(lambda: (folder / f"{i}-{label}").exists(), label, pump)

    def barrier(label, pump=True):
        signal(label)
        for i in range(count):
            if i != me:
                wait(i, label, pump)

    def pause(channel):
        # Let the real relay queue welcome + peer changes while our main
        # thread is busy. The first client poll must preserve the newer list.
        channel.decoded_bytes = 0
        channel.flush()
        return []

    def connect():
        nonlocal room
        room = ui.active = Session(LOCAL, int(port), f"artist{me}", os.environ["BT_TEST_TOKEN"], host)
        if scenario == "simultaneous" and me == 1:
            with patch.object(Channel, "poll", pause):
                until(lambda: room.link and not room.link.pending, "send hello")
                wait(2, "third", False)
        until(lambda: room.replica and room.replica.revision >= 1, "join")

    def revision(n):
        until(lambda: room.replica.revision >= n and not room.replica.waiting
              and not room.replica.pending, f"revision {n}")
        assert room.replica.revision == n, (scenario, me, room.replica.revision, n)

    def verify(names):
        visible = sorted(bpy.context.scene.objects.keys())
        shared = sorted(v["name"] for k, v in room.replica.server.items() if k.startswith("object/"))
        assert visible == shared == sorted(names), (scenario, me, visible, shared)
        now = room.adapter.capture(room.observed, full=True)
        assert not now.keys() - room.replica.server.keys(), now.keys() - room.replica.server.keys()
        assert not room.adapter.failures, room.adapter.failures
        assert not room.replica.conflicts, room.replica.conflicts
        assert not room.deferred, room.deferred.keys()
        result.update(revision=room.replica.revision, visible=visible)

    def check_members():
        expected = {f"artist{i}" for i in range(count)}
        until(lambda: len(room.peers) == count and len(room.presence) == count - 1, "artist list")
        assert set(room.peers.values()) == expected, room.peers
        assert room.peers[room.replica.client] == f"artist{me}"
        assert set(room.presence) == room.peers.keys() - {room.replica.client}

    def race(tag, change):
        barrier(tag + "-start", pump=False)
        before = room.replica.revision
        change()
        bpy.context.view_layer.update()
        room.process([], time.monotonic())
        assert room.replica.waiting, (tag, me)
        # Nobody may read another artist's update until all submitted their
        # own transaction against the same base revision.
        barrier(tag + "-sent", pump=False)
        revision(before + count)
        barrier(tag + "-ack")
        assert not room.replica.conflicts, room.replica.conflicts

    def append(data, offset):
        frame = data.layers["Ink"].frames[0]
        if legacy:
            stroke = frame.strokes.new()
            stroke.points.add(count=3)
        else:
            frame.drawing.add_strokes([3])
            stroke = frame.drawing.strokes[-1]
        for j, p in enumerate(stroke.points):
            pos = (offset, j * 0.25, 0)
            if legacy:
                p.co, p.strength, p.pressure = pos, 0.875, 0.1
            else:
                p.position, p.opacity, p.radius = pos, 0.875, 0.1
        if legacy:
            stroke.points.update()
        else:
            frame.drawing.tag_positions_changed()
        data.update_tag()
        bpy.context.view_layer.update()

    def prepare():
        if host and scenario in {"concurrent", "palette"}:
            data = pencil.blocks().new("Page")
            obj = bpy.data.objects.new("Sketch", data)
            bpy.context.scene.collection.objects.link(obj)
            for name in ("InkBlack", "InkBlue"):
                mat = bpy.data.materials.new(name)
                bpy.data.materials.create_gpencil_data(mat)
                data.materials.append(mat)
            data.layers.new("Ink", set_active=True).frames.new(1)
            append(data, 1)
        if scenario in {"keyed", "object_only"}:
            cube = bpy.data.objects["Cube"]
            cube.shape_key_add(name="Basis")
            cube.shape_key_add(name="Smile")
            bpy.context.view_layer.update()
        if not host:
            wait(0, "ready", False)
        if me == 2:
            wait(0 if scenario == "simultaneous" else 1, "second", False)
        connect()
        if host:
            signal("ready")
            if scenario == "simultaneous":
                until(lambda: len(room.peers) == 2, "second artist")
                signal("second")
        else:
            signal("second" if me == 1 else "third")
        check_members()
        barrier("initial")

    def keyed():
        nonlocal room
        object_name, mesh_name = ("Cube", "Face") if scenario == "keyed" else ("Face", "Cube")

        def check_keys():
            data = bpy.context.scene.objects[object_name].data
            assert data.name == mesh_name and len(data.vertices) == 8
            assert len(bpy.data.meshes) == 1 and len(bpy.data.shape_keys) == 1
            assert data.shape_keys.key_blocks.keys() == ["Basis", "Smile"]

        n = room.replica.revision
        verify({"Cube", "Camera", "Light"})
        if host:
            cube = bpy.data.objects["Cube"]
            (cube.data if scenario == "keyed" else cube).name = "Face"
            bpy.context.view_layer.update()
        revision(n + 1)
        barrier("renamed")
        verify({object_name, "Camera", "Light"})
        check_keys()
        barrier("save", pump=False)
        if not host:
            ui.stop()
            room = None
            path = str(folder / "guest.blend")
            bpy.context.preferences.filepaths.file_preview_type = "NONE"
            assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
            assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
            check_keys()

    def identity():
        n = room.replica.revision
        if host:
            bpy.data.objects.remove(bpy.data.objects["Cube"], do_unlink=True)
            bpy.context.view_layer.update()
        revision(n + 1)
        barrier("deleted")
        verify({"Camera", "Light"})
        if host:
            bpy.ops.mesh.primitive_cube_add(size=3, location=(3, 0, 0))
            bpy.context.view_layer.update()
        revision(n + 2)
        barrier("recreated")
        verify({"Camera", "Light", "Cube"})
        cube = bpy.context.scene.objects["Cube"]
        assert tuple(cube.location) == (3, 0, 0)
        assert len(cube.data.vertices) == 8 and abs(cube.data.vertices[0].co.x) == 1.5
        if not host:
            archive = [o for o in bpy.data.objects if o.name not in bpy.context.scene.objects]
            assert len(archive) == 1 and archive[0].use_fake_user
            assert archive[0].data != cube.data and abs(archive[0].data.vertices[0].co.x) == 1

    def reconnect():
        nonlocal room
        n = room.replica.revision
        if host:
            bpy.data.objects["Cube"].name = "One"
            bpy.context.view_layer.update()
        revision(n + 1)
        assert "One" in bpy.context.scene.objects
        barrier("first")
        if host:
            wait(1, "offline")
            until(lambda: len(room.peers) == 1, "guest left")
            bpy.data.objects["One"].name = "Two"
            bpy.data.objects.remove(bpy.data.objects["Light"], do_unlink=True)
            bpy.context.view_layer.update()
            revision(n + 2)
            signal("edited")
        else:
            ui.stop()
            room = None
            signal("offline")
            wait(0, "edited", False)
            connect()
        check_members()
        barrier("again")
        verify({"Camera", "Two"})
        # The rejoined client must still be able to edit the renamed object.
        if not host:
            bpy.context.scene.objects["Two"].location.y = 7
            bpy.context.view_layer.update()
        revision(n + 3)
        barrier("resettled")
        verify({"Camera", "Two"})
        assert bpy.context.scene.objects["Two"].location.y == 7

    def drawing_race():
        data = pencil.blocks()["Page"]
        assert [m.name for m in data.materials] == ["InkBlack", "InkBlue"]

        def strokes():
            frame = data.layers["Ink"].frames[0]
            return frame.strokes if legacy else frame.drawing.strokes

        def edit_and_append():
            if host:
                point = strokes()[0].points[0]
                if legacy:
                    point.co.x = 3
                    strokes()[0].points.update()
                else:
                    point.position.x = 3
                    data.layers["Ink"].frames[0].drawing.tag_positions_changed()
                data.update_tag()
            else:
                append(data, 12)

        if scenario == "concurrent":
            race("append", lambda: append(data, 10 * (me + 1)))

            def transform():
                bpy.data.objects["Cube"].location[me] = me + 1

            race("xyz", transform)
            assert list(bpy.data.objects["Cube"].location) == [1, 2, 3]
            expected = [1, 10, 20, 30]
        else:
            race("edit_and_append", edit_and_append)
            expected = [3, 12]
        offsets = [(s.points[0].co if legacy else s.points[0].position).x for s in strokes()]
        assert offsets[0] == expected[0] and sorted(offsets) == expected, offsets
        assert room.replica.server["pencil/Page"] == pencil.capture(data)
        result["offsets"] = offsets
        verify({"Camera", "Light", "Cube", "Sketch"})

    def same_mesh():
        import bmesh
        from blend_together import editmesh, mesh
        data = bpy.data.objects["Cube"].data
        topic = "mesh/Cube"
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bm = bmesh.from_edit_mesh(data)
        bm.verts.ensure_lookup_table()
        chosen = bm.verts[me + 1]
        chosen.select_set(True)
        bm.select_history.add(chosen)
        bmesh.update_edit_mesh(data, destructive=False)
        bpy.context.view_layer.update()
        room.process([], time.monotonic())
        assert not room.replica.waiting and not room.adapter.warnings, room.adapter.warnings
        barrier("all-in-editor")

        def verify_edit():
            assert bpy.context.mode == "EDIT_MESH" and data.is_editmode
            assert not room.deferred and not room.adapter.failures, (room.deferred, room.adapter.failures)
            state = editmesh.capture(data)
            assert room.replica.server[topic] == state, [k for k in state if
                                                        room.replica.server[topic].get(k) != state[k]]
            assert not room.replica.pending and not room.replica.waiting
            return state

        def positions():
            bm.verts.ensure_lookup_table()
            bm.verts[me + 1].co.x = 5 + me
            bm.verts[0].co[me] = 10 + me
            bmesh.update_edit_mesh(data, destructive=False)

        def uv():
            uv_map = bm.loops.layers.uv.active
            corner = list(bm.faces)[0].loops[me]
            corner[uv_map].uv = (0.25, 0.125 * (me + 1))
            corner[uv_map].pin_uv = True
            bmesh.update_edit_mesh(data, destructive=False)

        def surface(action):
            bpy.ops.mesh.select_mode(type="FACE")
            bpy.ops.mesh.select_all(action="DESELECT")
            local = bmesh.from_edit_mesh(data)
            sign = 1 if host else -1
            face = max(local.faces, key=lambda f: sign * f.calc_center_median().z)
            face.select_set(True)
            local.faces.active = face
            bmesh.update_edit_mesh(data, destructive=False)
            if action == "extrude":
                assert bpy.ops.mesh.extrude_region_move(
                    TRANSFORM_OT_translate={"value": (0, 0, sign)}) == {"FINISHED"}
            else:
                assert bpy.ops.mesh.delete(type="ONLY_FACE") == {"FINISHED"}

        if scenario == "mesh_vertices":
            race("points", positions)
            verify_edit()
            bm.verts.ensure_lookup_table()
            assert tuple(bm.verts[0].co) == (10, 11, 12)
            assert [v.co.x for v in list(bm.verts)[1:4]] == [5, 6, 7]
            assert bm.select_history.active == chosen and chosen.select
            race("uv", uv)
            verify_edit()
            uv_map = bm.loops.layers.uv.active
            loops = list(bm.faces)[0].loops
            for i in range(3):
                assert tuple(loops[i][uv_map].uv) == (0.25, 0.125 * (i + 1))
                assert loops[i][uv_map].pin_uv == (i == me)
            assert bm.select_history.active == chosen and chosen.select
            # Keep two recipients in Edit Mode for a preview and an Esc restore.
            barrier("preview")
            original_y = bm.verts[1].co.y
            n = room.replica.revision
            if host:
                chosen.co.y = 42
                bmesh.update_edit_mesh(data, destructive=False)
                room.process([], time.monotonic(), dragging=True)
                assert room.replica.waiting
            revision(n + 1)
            assert bm.verts[1].co.y == 42
            barrier("preview seen", pump=False)
            # Deliver a second artist's edit mid-transform. The host must not
            # write to the live BMesh until Esc, and Esc must keep their edit.
            if host:
                with patch.object(room, "modal_state", return_value=(True, False)):
                    revision(n + 2)
                    assert topic in room.deferred and bm.verts[2].co.z != 17
                chosen.co.y = original_y
                bmesh.update_edit_mesh(data, destructive=False)
                room.process([], time.monotonic())
            elif me == 1:
                bm.verts[2].co.z = 17
                bmesh.update_edit_mesh(data, destructive=False)
                room.process([], time.monotonic())
            revision(n + 3)
            assert bm.verts[1].co.y == original_y and bm.verts[2].co.z == 17
        else:
            race("extrude", lambda: surface("extrude"))
            verify_edit()
            bm = bmesh.from_edit_mesh(data)
            assert (len(bm.verts), len(bm.edges), len(bm.faces)) == (16, 28, 14)
            assert sorted(set(v.co.z for v in bm.verts)) == [-2, -1, 1, 2]
            race("delete", lambda: surface("delete"))
            verify_edit()
            bm = bmesh.from_edit_mesh(data)
            assert len(bm.faces) == 12
        final = verify_edit()
        barrier("verify in Edit Mode")
        bpy.ops.object.mode_set(mode="OBJECT")
        assert mesh.capture(data) == final
        result.update(revision=room.replica.revision, geometry=final)

    register()
    try:
        prepare()
        if scenario in {"keyed", "object_only"}:
            keyed()
        elif scenario in {"mesh_vertices", "mesh_topology"}:
            same_mesh()
        elif scenario == "identity":
            identity()
        elif scenario == "reconnect":
            reconnect()
        elif scenario in {"palette", "concurrent"}:
            drawing_race()
        else:
            assert scenario == "simultaneous"
            check_members()
            revision(1)
            verify({"Camera", "Light", "Cube"})
        (folder / f"{me}.json").write_text(json.dumps(result))
        barrier("done", pump=False)
    finally:
        unregister()


if __name__ == "__main__":
    if "--" in sys.argv and "ensemble" in sys.argv:
        run_artist()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("blender")
        parser.add_argument("scenarios", nargs="*", metavar="SCENARIO")
        options = parser.parse_args()
        for test in options.scenarios or SCENARIOS:
            if test not in SCENARIOS:
                parser.error(f"Unknown scenario {test!r}")
            launch(options.blender, test)
