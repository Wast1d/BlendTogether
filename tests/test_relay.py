# SPDX-License-Identifier: GPL-3.0-or-later
"""Integration tests with real TCP streams. Blender is not required."""

import asyncio
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

# Import the standalone script without loading the extension's bpy imports.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blend_together"))
import relay

sys.path.pop(0)

TOKEN = "room token for tests"
HELLO = dict(type="hello", protocol=6, token=TOKEN, version="4.5", name="Léa")


class Client:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    def send(self, **message):
        self.writer.write(relay.frame(message))

    async def expect(self, kind):
        result = await asyncio.wait_for(relay.receive(self.reader), 5)
        if result.get("type") != kind:
            raise AssertionError(f"Expected {kind}, got {result}")
        return result


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.room = relay.Room(TOKEN)
        self.server = await asyncio.start_server(self.room.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.clients = []

    async def connect(self):
        client = Client(*await asyncio.open_connection("127.0.0.1", self.port))
        self.clients.append(client)
        return client

    async def join(self, **kwargs):
        client = await self.connect()
        client.send(**{**HELLO, **kwargs})
        welcome = await client.expect("welcome")
        self.assertEqual((await client.expect("peers"))["peers"], welcome["peers"])
        return client, welcome

    async def test_first_artist_seeds_and_expired_cursor_is_not_replayed(self):
        a, host = await self.join()
        self.assertTrue(host["seed"])
        a.send(type="presence", object="Cube", mode="OBJECT", visual={"point": [0, 0, 1], "hit": True})
        async with asyncio.timeout(3):
            while not self.room.peers[host["client"]].presence:
                await asyncio.sleep(0.01)
        self.room.peers[host["client"]].presence_at -= 9
        b, guest = await self.join(name="Alex")
        self.assertFalse(guest["seed"])
        self.assertEqual(guest["room"], host["room"])
        a.send(type="patch", seq=1, base=0, changes={"x": {"value": 1}})
        await b.expect("patch")

    async def asyncTearDown(self):
        self.server.close()
        for client in self.clients:
            client.writer.close()
            await client.writer.wait_closed()
        async with asyncio.timeout(3):
            await self.server.wait_closed()
            while self.room.connections:
                await asyncio.sleep(0.01)

    async def test_compact_delivery_heartbeat_and_rejoin_receipt(self):
        host, first = await self.join(compact=True)
        other, _ = await self.join()
        await host.expect("peers")
        large = {"texture/a": {"pixels": "x" * 200_000}}
        host.send(type="patch", seq=7, base=0, changes=large)
        ack = await host.expect("ack")
        self.assertEqual(ack, {"type": "ack", "seq": 7, "revision": 1})
        self.assertLess(len(relay.frame(ack)), 64)
        self.assertEqual((await other.expect("patch"))["changes"], large)
        host.send(type="ping", id=3)
        self.assertEqual(await host.expect("pong"), {"type": "pong", "id": 3})
        resume = {"client": first["client"], "room": first["room"]}
        _, welcome = await self.join(compact=True, resume=resume)
        self.assertEqual(welcome["receipt"], [7, 1])
        self.assertEqual(welcome["state"], large)
        wrong = await self.connect()
        wrong.send(**HELLO, resume=dict(resume, room="changed"))
        self.assertIn("Room changed", (await wrong.expect("error"))["message"])

    async def test_auth_version_and_handshake(self):
        for bad in (dict(token="wrong"), dict(protocol=1), dict(protocol=3), dict(protocol=4), dict(protocol=5),
                    dict(name=""), dict(version="4")):
            guest = await self.connect()
            guest.send(**{**HELLO, **bad})
            self.assertNotIn(TOKEN, str(await guest.expect("error")))
            self.assertEqual(await guest.reader.read(1), b"")
        self.assertIsNone(self.room.version)
        host, _ = await self.join()
        host.writer.close()
        await host.writer.wait_closed()
        guest = await self.connect()
        guest.send(**{**HELLO, "version": "5.0"})
        self.assertIn("4.5", (await guest.expect("error"))["message"])

    async def test_presence_and_leave(self):
        a, host = await self.join()
        a.send(type="presence", object="Bûche", mode="SCULPT")
        b, guest = await self.join(name="Alex")
        self.assertEqual(guest["peers"], {host["client"]: "Léa", guest["client"]: "Alex"})
        await a.expect("peers")
        presence = await b.expect("presence")
        self.assertEqual(presence["client"], host["client"])
        self.assertEqual(presence["object"], "Bûche")
        b.send(type="presence", object="", mode="OBJECT")
        self.assertEqual((await a.expect("presence"))["mode"], "OBJECT")
        a.writer.close()
        self.assertEqual((await b.expect("peers"))["peers"], {guest["client"]: "Alex"})
        self.assertEqual(self.room.revision, 0)

    async def test_visual_presence_is_ephemeral(self):
        a, host = await self.join()
        visual = dict(eye=[0, 0, 5], corners=[[x, y, 4] for x in (-1, 1) for y in (-1, 1)],
                      rotation=[1, 0, 0, 0], focus=[0, 0, 0], distance=5, ortho=False,
                      point=[0, 0, 1], hit=True)
        a.send(type="presence", object="Ink", mode="PAINT_GREASE_PENCIL", visual=visual)
        b, guest = await self.join(name="Alex")
        self.assertEqual(guest["state"], {})
        await a.expect("peers")
        msg = await b.expect("presence")
        self.assertEqual(msg["client"], host["client"])
        self.assertEqual(msg["visual"], visual)
        a.send(type="presence", object="", mode="OBJECT", visual={})
        self.assertEqual((await b.expect("presence"))["visual"], {})
        self.assertEqual(self.room.revision, 0)
        self.assertEqual(self.room.state, {})

    def test_presence_field_limits(self):
        for invalid in (
            {"point": [0, 0, float("nan")], "hit": True},
            {"point": [0, 0, 1], "hit": 1},
            {"point": [0, 0, 1], "hit": True, "extra": "never forward"},
            {"eye": [0, 0, 0], "corners": [[1, 1, 1]] * 5},
            {"editor": "TEXT_EDITOR", "target": "a" * 32, "caret": [-1, 1]},
            {"editor": "TEXT_EDITOR", "target": "a" * 32, "caret": [0, 0], "text": "private"},
            {"editor": "IMAGE_EDITOR", "target": "file.png", "xy": [0, 0]},
            {"editor": "NODE_EDITOR", "target": "b" * 32, "xy": [0, 1e15]},
            {"focus": [1, 0, 1]}, [], 1, None,
        ):
            with self.assertRaises(relay.ProtocolError):
                relay.check_visual(invalid)

    async def test_race_rebase_and_late_join(self):
        a, left = await self.join()
        b, right = await self.join()
        await a.expect("peers")
        a.send(type="patch", seq=1, base=0, changes={"mat": {"roughness": 0.3}})
        b.send(type="patch", seq=4, base=0, changes={"mesh": {"v": [0.0, 3.0, 1.0]}})
        committed = await a.expect("patch")
        self.assertEqual(committed, await b.expect("patch"))
        self.assertEqual(committed["revision"], 1)
        if committed["client"] == left["client"]:
            retry, seq, changes = b, 4, {"mesh": {"v": [0.0, 3.0, 1.0]}}
        else:
            self.assertEqual(committed["client"], right["client"])
            retry, seq, changes = a, 1, {"mat": {"roughness": 0.3}}
        self.assertEqual(await retry.expect("retry"), dict(type="retry", seq=seq, revision=1))
        retry.send(type="patch", seq=seq, base=1, changes=changes)
        committed = await b.expect("patch")
        self.assertEqual(committed, await a.expect("patch"))
        self.assertEqual(committed["revision"], 2)
        _, late = await self.join()
        self.assertEqual(late["revision"], 2)
        self.assertEqual(
            late["state"], {"mat": {"roughness": 0.3}, "mesh": {"v": [0.0, 3.0, 1.0]}}
        )

    async def test_frame_fragmentation_and_coalescing(self):
        guest = await self.connect()
        hello = relay.frame(HELLO)
        patch_one = relay.frame(dict(type="patch", base=0, seq=1, changes={"a": {"b": 4}}))
        patch_two = relay.frame(dict(type="patch", base=1, seq=2, drop=["a"]))
        guest.writer.write(hello[:2])
        await asyncio.sleep(0.01)
        guest.writer.write(hello[2:] + patch_one + patch_two)
        await guest.expect("welcome")
        await guest.expect("peers")
        self.assertEqual((await guest.expect("patch"))["revision"], 1)
        self.assertEqual((await guest.expect("patch"))["drop"], ["a"])
        self.assertEqual(self.room.state, {})

    async def test_four_artists_submit_in_parallel(self):
        artists = []
        for index in range(4):
            user, welcome = await self.join(name=f"Artist {index}")
            for other, _ in artists:
                await other.expect("peers")
            artists.append((user, welcome["client"]))

        async def edit(user, client_id):
            revision = completed = 0
            while completed < 5:
                user.send(
                    type="patch", seq=completed, base=revision,
                    changes={"shared": {client_id: completed + 1}},
                )
                while True:
                    reply = await relay.receive(user.reader)
                    if reply["type"] == "retry":
                        self.assertEqual(reply["revision"], revision)
                        break
                    self.assertEqual(reply["type"], "patch")
                    self.assertEqual(reply["revision"], revision + 1)
                    revision += 1
                    if reply["client"] == client_id:
                        completed += 1
                        break

        async with asyncio.timeout(10):
            await asyncio.gather(*(edit(*artist) for artist in artists))
        _, late = await self.join()
        self.assertEqual(late["revision"], 20)
        self.assertEqual(late["state"]["shared"], {key: 5 for _, key in artists})

    async def test_large_data_and_removal(self):
        host, _ = await self.join()
        big_topic, big_field = "🎨" * 128, "é" * 512
        changes = {big_topic: {big_field: "x" * 500_000, "gone": 1}, "drop": {"x": None}}
        host.send(type="patch", base=0, seq=1, changes=changes)
        self.assertEqual((await host.expect("patch"))["changes"], changes)
        self.assertGreaterEqual(self.room.total, len(relay.encode(self.room.state)))
        host.send(
            type="patch", base=1, seq=2, remove={big_topic: ["gone", "missing"]},
            changes={big_topic: {big_field: None}}, drop=["drop"],
        )
        self.assertEqual((await host.expect("patch"))["revision"], 2)
        _, late = await self.join()
        self.assertEqual(late["state"], {big_topic: {big_field: None}})
        self.assertGreaterEqual(self.room.total, len(relay.encode(self.room.state)))

    async def test_atomic_size_limit(self):
        host, _ = await self.join()
        host.send(type="patch", seq=1, base=0, changes={"x": {"keep": True}})
        await host.expect("patch")
        original_size = self.room.total
        with patch.object(relay, "MAX_STATE", 128):
            host.send(
                type="patch", seq=2, base=1, changes={"y": {"v": "#" * 200}}, drop=["x"]
            )
            self.assertIn("too large", (await host.expect("error"))["message"])
        self.assertEqual(self.room.total, original_size)
        self.assertEqual(self.room.state, {"x": {"keep": True}})
        self.assertEqual(self.room.revision, 1)

    async def test_reject_invalid_frames(self):
        for data in (
            struct.pack("!I", relay.MAX_HELLO + 1),
            struct.pack("!I", 0),
            struct.pack("!I", 2) + b"[]",
            struct.pack("!I", 1) + b"\xff",
        ):
            client = await self.connect()
            client.writer.write(data)
            await client.expect("error")
        self.assertFalse(self.room.peers)

    async def test_invalid_patch_never_commits(self):
        for invalid in (
            dict(drop=[{}]), dict(changes={"x": 42}), dict(remove={"x": [{}]}),
            dict(changes={"x": {"y" * 513: None}}), dict(base=True),
            dict(changes={"x": {"value": float("inf")}}), dict(changes={"x": {"k": "\ud800"}}),
        ):
            client, _ = await self.join()
            data = json.dumps({**dict(type="patch", base=0, seq=0), **invalid}).encode()
            client.writer.write(struct.pack("!I", len(data)) + data)
            await client.expect("error")
            self.assertEqual(self.room.state, {})
            self.assertEqual(self.room.revision, 0)

    async def test_progress_extends_read_timeout_but_stalls_are_bounded(self):
        reader = asyncio.StreamReader()
        packet = relay.frame({"type": "ping", "id": 8})
        with patch.object(relay, "IO_TIMEOUT", 0.3):
            reader.feed_data(packet[:5])
            read = asyncio.create_task(relay.receive(reader))
            for part in (packet[5:10], packet[10:20], packet[20:]):
                await asyncio.sleep(0.13)
                reader.feed_data(part)
            self.assertEqual(await read, {"type": "ping", "id": 8})
            reader.feed_data(packet[:5])
            with self.assertRaises(TimeoutError):
                await relay.receive(reader)

    async def test_idle_handshake_timeout(self):
        with patch.object(relay, "HELLO_TIMEOUT", 0.05):
            guest = await self.connect()
            self.assertEqual(await asyncio.wait_for(guest.reader.read(1), 3), b"")


class LaunchTests(unittest.TestCase):
    def test_watch_and_exclusive_bind(self):
        command = [sys.executable, str(ROOT / "blend_together" / "relay.py"), "--watch-stdin"]
        env = {**os.environ, "BLEND_TOGETHER_TOKEN": TOKEN}
        with subprocess.Popen(
            [*command, "--port", "0"], env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                line = process.stdout.readline()
                self.assertTrue(line.startswith("READY 127.0.0.1:"), line)
                port = line.strip().rsplit(":", 1)[-1]
                second = subprocess.run(
                    [*command, "--port", port], env=env, input="", text=True,
                    capture_output=True, timeout=5,
                )
                self.assertNotEqual(second.returncode, 0)
                self.assertNotIn("READY", second.stdout)
                self.assertNotIn(TOKEN, line + second.stderr)
                # Exiting the host must stop the room even if a guest hasn't
                # finished its handshake yet.
                with socket.create_connection(("127.0.0.1", int(port)), timeout=5) as guest:
                    guest.sendall(relay.frame(HELLO))
                    self.assertTrue(guest.recv(4))
                    with socket.create_connection(("127.0.0.1", int(port)), timeout=5):
                        process.stdin.close()
                        self.assertEqual(process.wait(5), 0)
                self.assertEqual(process.stderr.read(), "")
            finally:
                if process.poll() is None:
                    process.kill()


if __name__ == "__main__":
    unittest.main()
