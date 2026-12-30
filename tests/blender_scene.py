# SPDX-License-Identifier: GPL-3.0-or-later
"""Test the adapter, the operators, data isolation and lifecycle on factory data."""

from pathlib import Path
import sys
import time

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import blend_together
from blend_together import scene, ui, wire, sync
from blend_together.session import address


def test_scene():
    scene_data = bpy.context.scene
    adapter = scene.Scene(scene_data)
    first = adapter.capture({}, full=True)
    adapter.apply(first, first.keys(), first)
    assert not adapter.failures, adapter.failures
    assert first == adapter.capture({}, full=True)
    cube = bpy.data.objects["Cube"]
    cube.modifiers.new("Symmetry", "MIRROR").use_axis = (True, False, True)
    cube.modifiers.new("Rim", "BEVEL").width = 0.125
    cube.parent = bpy.data.objects["Camera"]
    cube.location = (1, 2, 3)
    cube.name = "Stone / 木"
    if bpy.types.ID.bl_rna.properties["name"].length_max > 128:
        cube.name = "Stone " + "x" * 140
    wanted = adapter.capture(first, full=True)
    assert wanted["object/Cube"]["name"] == cube.name
    delta = sync.difference(first, wanted)
    assert wire.encode(delta)
    assert sync.updated(first, delta) == wanted
    adapter.apply(first, ["object/Cube"], wanted)
    assert not adapter.failures, adapter.failures
    assert cube.name == "Cube" and not cube.modifiers and not cube.parent
    adapter.apply(wanted, ["object/Cube"], first)
    assert not adapter.failures, adapter.failures
    assert cube.modifiers["Rim"].width == 0.125 and cube.parent == bpy.data.objects["Camera"]
    assert cube.location.z == 3
    adapter.apply(first, ["object/Cube"], wanted)
    bpy.ops.object.mode_set(mode="EDIT")
    assert adapter.capture(first, full=True)["mesh/Cube"] == first["mesh/Cube"]
    bpy.ops.object.mode_set(mode="OBJECT")
    adapter.apply({}, ["object/Cube"], first)
    assert "Cube" not in scene_data.objects and cube.use_fake_user
    adapter.apply(first, ["object/Cube"], {})
    assert scene_data.objects["Cube"] == cube and not cube.use_fake_user
    cube.shape_key_add(name="Basis")
    assert adapter.capture({}, full=True)["mesh/Cube"]["shape_layout"] == ["Basis"]
    cube.shape_key_clear()
    assert "mesh/Cube" in adapter.capture({}, full=True)
    for ip in ("0.0.0.0", "224.0.0.1", "8.8.8.8", "localhost"):
        try:
            address(ip)
        except ValueError:
            continue
        raise AssertionError(ip)
    assert address("100.78.1.4") == "100.78.1.4"


def test_registration():
    import socket
    settings = bpy.context.window_manager.blend_together
    with socket.socket() as test:
        test.bind(("127.0.0.1", 0))
        settings.port = test.getsockname()[1]
    settings.nickname = "Test"
    assert bpy.ops.blend_together.connect(host=True) == {"FINISHED"}
    end = time.monotonic() + 15
    while not (ui.active.replica and ui.active.replica.revision):
        assert time.monotonic() < end
        assert ui.tick(), ui.failure
        time.sleep(0.02)
    assert not ui.active.adapter.failures, ui.active.adapter.failures
    process = ui.active.host.process
    assert bpy.ops.blend_together.leave() == {"FINISHED"}
    assert process.poll() is not None
    assert ui.active is None


blend_together.register()
try:
    test_scene()
    test_registration()
finally:
    blend_together.unregister()
assert not bpy.app.timers.is_registered(ui.tick)
assert ui.mark_changes not in bpy.app.handlers.depsgraph_update_post
print("Scene, relay lifecycle and registration passed")
