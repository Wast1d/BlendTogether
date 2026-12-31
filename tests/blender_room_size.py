# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the actual non-blocking Blender transport and child relay above 64 MiB."""
from contextlib import ExitStack
from pathlib import Path
import secrets
import sys
import time

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import relay, session, sync, textures, wire


def wait(fn):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.001)
    raise AssertionError("Loopback transfer stalled")


def run(stress=False):
    assert bpy.app.background and wire.LIMIT == relay.MAX_FRAME == 256 * 1024**2
    token = secrets.token_hex(32)
    with ExitStack() as cleanup:
        host = session.Host("127.0.0.1", 0, token, tls=stress)
        cleanup.callback(host.close)
        wait(host.ready)
        port = int(host.status.split(b"READY 127.0.0.1:")[1].split()[0])
        clients = []

        def client(name):
            channel = wire.Channel("127.0.0.1", port, name, token, "%d.%d" % bpy.app.version[:2],
                                   fingerprint=host.fingerprint, compact=True)
            cleanup.callback(channel.close)
            clients.append(channel)
            return channel

        def receive(channel, kind):
            def poll():
                result = None
                for peer in clients:
                    for msg in peer.poll():
                        assert msg["type"] != "error" or kind == "error", msg.get("message")
                        if peer == channel and msg["type"] == kind:
                            result = msg
                return result
            return wait(poll)

        sender = client("Sender")
        assert receive(sender, "welcome")["revision"] == 0
        if stress:
            chunk = "G" * (1024 * 1024)
            fields = {str(i): chunk for i in range(255)}
            sender.send(dict(type="patch", seq=1, base=0, changes={"large": fields}))
            count = len(sender.pending)
            assert count > 255 * 1024**2
            assert receive(sender, "ack")["revision"] == 1
            print("TLS 255 MiB accepted", count, flush=True)
            late = client("Late")
            hello = receive(late, "welcome")
            assert hello["revision"] == 1 and hello["state"] == {"large": fields}
            del hello
            print("TLS 255 MiB late join identical", flush=True)
            sender.send(dict(type="patch", seq=2, base=1, changes={"large": {"extra": chunk}}))
            result = receive(sender, "error")
            assert "Room too large" in result["message"], result["message"]
            clients.remove(sender)
            print("Overflow refused", result["message"], flush=True)
            late.send(dict(type="patch", seq=1, base=1, changes={"large": {"1": "ok"}}))
            assert receive(late, "ack")["revision"] == 2
            print("Room intact after overflow", flush=True)
            return
        source = bpy.data.images.new("Noise", width=4096, height=4096, alpha=True)
        pixels = np.random.default_rng(42).random(len(source.pixels), dtype=np.float32)
        source.pixels.foreach_set(pixels)
        source.update()
        del pixels
        fields = textures.capture(source)
        topic = "texture/Noise"
        sender.send(dict(type="patch", seq=1, base=0, changes={topic: fields}))
        count = len(sender.pending)
        assert count > 64 * 1024**2
        assert receive(sender, "ack")["revision"] == 1
        late = client("Late")
        welcome = receive(late, "welcome")
        assert welcome["revision"] == 1 and welcome["state"] == {topic: fields}
        replica = textures.apply("Replica", welcome["state"][topic])
        assert replica.packed_file and textures.capture(replica) == fields
        del welcome
        source.pixels[0] = 1.0 - source.pixels[0]
        source.update()
        after = textures.capture(source, fields)
        delta = sync.difference({topic: fields}, {topic: after})["changes"]
        assert list(delta[topic]) == ["t:0:0"]
        sender.send(dict(type="patch", seq=2, base=1, changes=delta))
        incremental = len(sender.pending)
        assert incremental < 96 * 1024
        msg = receive(late, "patch")
        assert msg["revision"] == 2 and msg["changes"] == delta
        updated = {**fields, **msg["changes"][topic]}
        assert textures.apply("Replica", updated, fields) == replica
        assert textures.capture(replica) == after
        print("Large room OK", count, "bytes, late join, packed RGBA and delta", incremental)


if __name__ == "__main__":
    run("--stress-tls" in sys.argv)
