# SPDX-License-Identifier: GPL-3.0-or-later
"""Check sparse UV/color patches, rebasing and late joins with the actual relay."""
from pathlib import Path
import json
import sys
from unittest.mock import patch

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import layerwire, mesh, relay, rig, sync, wire

TOPIC = "mesh/Board"


def client(room, name):
    return sync.Replica(dict(client=name, revision=room.revision,
                             state=json.loads(json.dumps(room.state))), mesh)


def accept(room, sender, update):
    room.apply(update["changes"], update["remove"], update["drop"])
    msg = dict(update, revision=room.revision, client=sender.client)
    sender.receive(msg)
    assert not sender.pending and not sender.waiting
    assert client(room, "late").server == sender.server
    return msg


def run():
    assert bpy.app.background and not bpy.data.filepath
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=45, y_subdivisions=45)
    data = bpy.context.object.data
    data.name = "Board"
    data.uv_layers[0].name = "UV:map"
    colors = data.color_attributes.new("Tint", "FLOAT_COLOR", "POINT")
    rng = np.random.default_rng(42)
    colors.data.foreach_set("color", rng.random(4 * len(data.vertices), dtype="f4"))
    first = {TOPIC: mesh.capture(data)}
    base = first[TOPIC]
    room = relay.Room("offline-test")
    alice = client(room, "a")
    alice.observe({}, first)
    initial = alice.outgoing()
    accept(room, alice, initial)
    assert alice.server == first
    # The second client starts cold, as it would in its own Blender process.
    with patch.object(layerwire, "_whole", {}):
        bob = client(room, "b")
    assert bob.server == first
    names = layerwire.layers(room.state[TOPIC])
    assert {"a:UV:map", "a:Tint"} <= names
    # Dropped, truncated or unexpected blocks must not reconstruct a layer.
    for field in ("q:1:Tint", "q:09:Tint", "q:1:Unknown", "all"):
        broken = dict(room.state[TOPIC])
        if field == "all":
            broken = {k: v for k, v in broken.items() if not k.startswith("q:")}
        elif field in broken:
            del broken[field]
        else:
            broken[field] = "bad"
        try:
            layerwire.expand(broken, mesh)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid attribute accepted")

    data.uv_layers[0].uv[1111].vector = (0.25, 0.125)
    one = {TOPIC: mesh.capture(data, base)}
    alice.observe(first, one)
    patch_a = alice.outgoing()
    assert list(patch_a["changes"][TOPIC]) == ["q:2:UV:map"]
    mesh.apply(data, base, one[TOPIC])
    data.uv_layers[0].uv[1112].vector = (0.75, 0.375)
    colors.data[901].color = (0, 0, 1, 1)
    two = {TOPIC: mesh.capture(data, base)}
    bob.observe(first, two)
    pending = bob.outgoing()
    assert set(pending["changes"][TOPIC]) == {"q:2:UV:map", "q:3:Tint"}
    bob.receive(accept(room, alice, patch_a))
    bob.receive(dict(type="retry", seq=pending["seq"], revision=room.revision))
    alice.receive(accept(room, bob, bob.outgoing()))
    assert not alice.conflicts and not bob.conflicts
    assert alice.server == bob.server == alice.wanted
    mesh.apply(data, bob.server[TOPIC], two[TOPIC])
    assert tuple(data.uv_layers[0].uv[1111].vector) == (0.25, 0.125)
    assert tuple(data.uv_layers[0].uv[1112].vector) == (0.75, 0.375)
    assert tuple(colors.data[901].color) == (0, 0, 1, 1)
    data.vertices[0].co.z = 3
    moved = {TOPIC: mesh.capture(data)}
    with patch.object(mesh, "_unpack", side_effect=AssertionError("decoded a layer during motion")):
        bob.observe(bob.server, moved)
        alice.receive(accept_motion(room, bob))
    assert alice.server == moved
    # Delete a large layer, replace the mesh with a small one, then delete it.
    data.color_attributes.remove(data.color_attributes["Tint"])
    for current in ({TOPIC: mesh.capture(data)}, {TOPIC: mesh.capture(bpy.data.meshes["Cube"])}, {}):
        bob.observe(bob.server, current)
        alice.receive(accept(room, bob, bob.outgoing()))
        assert client(room, "late").server == current == alice.server
    print("Sparse UV patch bytes", len(wire.encode(patch_a)), "full layer bytes", len(base["a:UV:map"][2]))


def accept_motion(room, sender):
    message = sender.outgoing()
    assert set(message["changes"][TOPIC]) == {"p:0"}
    room.apply(message["changes"], message["remove"], message["drop"])
    update = dict(message, client=sender.client, revision=room.revision)
    sender.receive(update)
    return update


def weights():
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=255, y_subdivisions=255)
    obj = bpy.context.object
    group = obj.vertex_groups.new(name="Left:arm")
    group.add(list(range(65536)), 0.75, "REPLACE")
    topic = "skin/" + obj.name
    first = {topic: rig.capture_skin(obj)}
    room = relay.Room("weights")
    sender = client(room, "sender")
    sender.observe({}, first)
    accept(room, sender, sender.outgoing())
    remote = client(room, "receiver")
    group.add([65000], 0.25, "REPLACE")
    second = {topic: rig.capture_skin(obj)}
    sender.observe(first, second)
    delta = sender.outgoing()
    assert set(delta["changes"][topic]) == {"q:126:Left:arm"}
    with patch.object(layerwire, "_whole", {}):
        remote.receive(accept(room, sender, delta))
    assert remote.server == second
    print("Weight update bytes", len(wire.encode(delta)), "full group bytes",
          len(first[topic]["group/Left:arm"][2]))
    group.remove(list(range(504, 65536)))
    for current in ({topic: rig.capture_skin(obj)}, {}):
        sender.observe(sender.server, current)
        remote.receive(accept(room, sender, sender.outgoing()))
        assert remote.server == current == client(room, "late").server


run()
weights()
