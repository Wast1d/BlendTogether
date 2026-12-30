# SPDX-License-Identifier: GPL-3.0-or-later
"""Loopback-only interoperability tests for the TLS relay and Blender wire client."""

import argparse
import asyncio
import os
from pathlib import Path
import ssl
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from blend_together import relay, wire

TOKEN = "ephemeral TLS test token"
ROOT = Path(__file__).resolve().parents[1]


def receive(channel, kind):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        for message in channel.poll():
            if message["type"] == kind:
                return message
        time.sleep(0.005)
    raise AssertionError(f"Timeout waiting for {kind}")


class TlsTests(unittest.TestCase):
    def test_tls_relay(self):
        command = [sys.executable, str(ROOT / "blend_together" / "relay.py"),
                   "--tls", "--port", "0", "--watch-stdin"]
        env = dict(os.environ, BLEND_TOGETHER_TOKEN=TOKEN)
        with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            sender = receiver = denied = None
            try:
                line = process.stdout.readline()
                self.assertRegex(line, r"^READY 127\.0\.0\.1:\d+ [a-f0-9]{64}\n$")
                _, host, pin = line.split()
                port = int(host.split(":")[1])
                sender = wire.Channel("127.0.0.1", port, "Léa", TOKEN, "5.3", pin)
                self.assertEqual(receive(sender, "welcome")["revision"], 0)
                self.assertIn(sender.sock.version(), ("TLSv1.2", "TLSv1.3"))
                self.assertFalse(sender.sock.getblocking())
                denied = wire.Channel("127.0.0.1", port, "Tom", "invalid", "5.3", pin)
                self.assertEqual(receive(denied, "error")["message"], "Authentication failed")
                # Force multiple transport ticks in both directions.
                changes = {"texture/Stone": {"data": "x" * (wire.BUDGET + 12345)}}
                sender.send(dict(type="patch", seq=1, base=0, changes=changes))
                self.assertEqual(receive(sender, "patch")["changes"], changes)
                receiver = wire.Channel("127.0.0.1", port, "Zoë", TOKEN, "5.3", pin)
                self.assertEqual(receive(receiver, "welcome")["state"], changes)
                process.stdin.close()
                self.assertEqual(process.wait(timeout=8), 0)
                self.assertEqual(process.stderr.read(), "")
            finally:
                for channel in (sender, receiver, denied):
                    if channel:
                        channel.close()
                if process.poll() is None:
                    process.kill()

    def test_invalid_fingerprint_rejected_before_connection(self):
        with patch.object(wire.socket, "socket") as socket:
            for address, pin in (("192.0.2.1", ""), ("127.0.0.1", "x" * 64),
                                 ("127.0.0.1", "f" * 63)):
                with self.assertRaises(ValueError):
                    wire.Channel(address, 9045, "Léa", TOKEN, "5.3", pin)
            socket.assert_not_called()


class AsyncTlsTests(unittest.IsolatedAsyncioTestCase):
    async def test_plaintext_refused_before_bind(self):
        args = argparse.Namespace(bind="0.0.0.0", port=0, tls=False, watch_stdin=False)
        with patch.object(relay.socket, "socket") as sock:
            with self.assertRaisesRegex(OSError, "require --tls"):
                await relay.serve(args, TOKEN)
            sock.assert_not_called()

    async def test_bad_pin_never_sends_token(self):
        context, _ = await asyncio.to_thread(relay.tls_identity)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        received = bytearray()
        finished = asyncio.Event()

        async def handler(reader, writer):
            try:
                while data := await reader.read(1024):
                    received.extend(data)
            except OSError:
                pass  # Some platforms reset a mismatched TLS connection.
            finally:
                writer.close()
                finished.set()

        async with await asyncio.start_server(handler, "127.0.0.1", 0, ssl=context) as server:
            port = server.sockets[0].getsockname()[1]
            channel = wire.Channel("127.0.0.1", port, "Léa", TOKEN, "5.3", "0" * 64)
            try:
                async with asyncio.timeout(6):
                    with self.assertRaisesRegex(ConnectionError, "certificate mismatch"):
                        while True:
                            channel.poll()
                            await asyncio.sleep(0.005)
                    await finished.wait()
                self.assertFalse(received, "The client sent application data before checking the pin")
                self.assertFalse(channel.pending)
            finally:
                channel.close()


if __name__ == "__main__":
    unittest.main()
