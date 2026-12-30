# SPDX-License-Identifier: GPL-3.0-or-later
"""One in-memory Blend Together room. Run directly with Python 3.11+.

The token authenticates peers but TCP is unencrypted. Keep the listener on
loopback, or bind to a private VPN address shared only with trusted artists.
"""

import argparse
import asyncio
import json
import os
import re
import secrets
import socket
import struct
import sys
import threading
from contextlib import suppress

PROTOCOL = 1
MAX_FRAME = 64 * 1024 * 1024
MAX_STATE = MAX_FRAME - 64 * 1024  # reserve room for welcome and peer metadata
MAX_PEERS = 32
MAX_HELLO = 4096
MAX_TOPICS = 100_000
MAX_FIELDS = 200_000
HELLO_TIMEOUT = 8
IO_TIMEOUT = 30


class ProtocolError(ValueError):
    """Safe to send to an untrusted client."""


def encode(value):
    try:
        return json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("Invalid JSON value") from exc


def frame(message):
    data = encode(message)
    if len(data) > MAX_FRAME:
        raise ProtocolError("Frame too large")
    return struct.pack("!I", len(data)) + data


async def receive(reader, limit=MAX_FRAME):
    # Idle clients are allowed. Once a frame starts it must finish promptly.
    first = await reader.readexactly(1)
    async with asyncio.timeout(IO_TIMEOUT):
        size = struct.unpack("!I", first + await reader.readexactly(3))[0]
        if not 0 < size <= limit:
            raise ProtocolError("Invalid frame size")
        data = await reader.readexactly(size)
    try:
        message = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ProtocolError("Invalid JSON") from exc
    if not isinstance(message, dict):
        raise ProtocolError("Expected a JSON object")
    return message


def string(value, limit, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not value and not empty):
        raise ProtocolError("Invalid string or length")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ProtocolError("Invalid Unicode") from exc
    return value


def counter(value):
    if type(value) is not int or not 0 <= value < 2**63:
        raise ProtocolError("Expected a non-negative integer")
    return value


class Peer:
    """FIFO writes without making the whole room wait for a slow client."""

    def __init__(self, name, writer):
        self.id = secrets.token_hex(8)
        self.name = name
        self.writer = writer
        self.presence = None
        self.flushing = None

    def send(self, data):
        if self.writer.is_closing():
            return
        transport = self.writer.transport
        if transport.get_write_buffer_size() + len(data) > 2 * (MAX_FRAME + 4):
            transport.abort()
            return
        try:
            self.writer.write(data)
        except OSError:
            transport.abort()
            return
        if self.flushing is None and transport.get_write_buffer_size():
            self.flushing = asyncio.create_task(self.flush())

    async def flush(self):
        try:
            async with asyncio.timeout(IO_TIMEOUT):
                await self.writer.drain()
        except OSError:
            self.writer.transport.abort()
        finally:
            self.flushing = None


class Room:
    def __init__(self, token):
        if not token:
            raise ValueError("A room token is required")
        self.token = token.encode("utf-8")
        self.version = None
        self.revision = 0
        self.connections = 0
        self.peers = {}
        self.state = {}
        self.sizes = {}
        self.total = 2

    def members(self):
        return {key: peer.name for key, peer in self.peers.items()}

    def broadcast(self, data, exclude=None):
        for peer in self.peers.values():
            if peer is not exclude:
                peer.send(data)

    def announce(self):
        self.broadcast(frame({"type": "peers", "peers": self.members()}))

    def join(self, hello, writer):
        token = string(hello.get("token"), MAX_HELLO)
        if hello.get("type") != "hello" or not secrets.compare_digest(
            token.encode("utf-8"), self.token
        ):
            raise ProtocolError("Authentication failed")
        if counter(hello.get("protocol")) != PROTOCOL:
            raise ProtocolError("Incompatible protocol")
        version = string(hello.get("version"), 16)
        if not re.fullmatch(r"[0-9]+\.[0-9]+", version):
            raise ProtocolError("Invalid Blender version")
        if self.version is not None and version != self.version:
            raise ProtocolError(f"Room requires Blender {self.version}")
        if len(self.peers) >= MAX_PEERS:
            raise ProtocolError("Room is full")
        peer = Peer(string(hello.get("name"), 64), writer)
        peer.send(frame({
            "type": "welcome",
            "client": peer.id,
            "revision": self.revision,
            "state": self.state,
            "peers": {**self.members(), peer.id: peer.name},
        }))
        self.version = version
        self.peers[peer.id] = peer
        self.announce()
        for other in self.peers.values():
            if other.presence:
                peer.send(other.presence)
        return peer

    def apply(self, changes, remove, drop):
        """Stage a transaction. Account for edited fields, not every mesh byte."""
        if not (
            isinstance(changes, dict)
            and isinstance(remove, dict)
            and isinstance(drop, list)
        ):
            raise ProtocolError("Malformed patch")
        state = self.state.copy()
        sizes = self.sizes.copy()
        total = self.total
        for topic in drop:
            string(topic, 128)
            state.pop(topic, None)
            total -= sizes.pop(topic, 0)
        # Keep sender order in snapshots, including shader trees.
        for topic in dict.fromkeys((*changes, *remove)):
            string(topic, 128)
            added = changes.get(topic, {})
            removed = remove.get(topic, [])
            if not isinstance(added, dict) or not isinstance(removed, list):
                raise ProtocolError("Invalid topic patch")
            for key in removed:
                string(key, 512)
            if topic not in state and topic not in changes:
                continue
            obj = state.get(topic, {}).copy()
            # Charge a comma after every field and topic, an upper bound.
            size = sizes.get(topic, len(encode({topic: {}})) - 1)
            for key in dict.fromkeys((*removed, *added)):
                string(key, 512)
                if key in obj:
                    size -= len(encode({key: obj[key]})) - 1
                if key in added:
                    size += len(encode({key: added[key]})) - 1
                    obj[key] = added[key]
                else:
                    obj.pop(key, None)
            if len(obj) > MAX_FIELDS:
                raise ProtocolError("Too many fields")
            total += size - sizes.get(topic, 0)
            state[topic] = obj
            sizes[topic] = size
        if total > MAX_STATE or len(state) > MAX_TOPICS:
            raise ProtocolError("Room too large. Share a smaller scene.")
        self.state, self.sizes, self.total = state, sizes, total
        self.revision += 1

    def dispatch(self, peer, message):
        # No await between checking a revision and queuing the broadcast.
        if message.get("type") == "presence":
            peer.presence = frame({
                "type": "presence",
                "client": peer.id,
                "object": string(message.get("object"), 128, empty=True),
                "mode": string(message.get("mode"), 32, empty=True),
            })
            self.broadcast(peer.presence, exclude=peer)
            return
        if message.get("type") != "patch":
            raise ProtocolError("Unknown message")
        seq = counter(message.get("seq"))
        if counter(message.get("base")) != self.revision:
            peer.send(frame({"type": "retry", "seq": seq, "revision": self.revision}))
            return
        changes = message.get("changes", {})
        remove = message.get("remove", {})
        drop = message.get("drop", [])
        update = frame({
            "type": "patch",
            "client": peer.id,
            "seq": seq,
            "revision": self.revision + 1,
            "changes": changes,
            "remove": remove,
            "drop": drop,
        })
        self.apply(changes, remove, drop)
        self.broadcast(update)

    async def handle(self, reader, writer):
        peer = None
        self.connections += 1
        try:
            if self.connections > MAX_PEERS + 8:
                raise ProtocolError("Too many connections")
            async with asyncio.timeout(HELLO_TIMEOUT):
                hello = await receive(reader, MAX_HELLO)
            peer = self.join(hello, writer)
            while not writer.is_closing():
                message = await receive(reader)
                self.dispatch(peer, message)
                del message
                # readexactly() can consume many buffered frames without
                # yielding. Give other artists a turn between transactions.
                await asyncio.sleep(0)
        except ProtocolError as exc:
            with suppress(OSError):
                writer.write(frame({"type": "error", "message": str(exc)}))
                await asyncio.wait_for(writer.drain(), 2)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            self.connections -= 1
            if peer is not None:
                self.peers.pop(peer.id, None)
                self.announce()
                if peer.flushing:
                    peer.flushing.cancel()
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except OSError:
                writer.transport.abort()


def watch_parent(loop, stopped):
    # Blender closes the pipe when the host stops, even on unexpected exit.
    try:
        while os.read(sys.stdin.fileno(), 4096):
            pass
    except OSError:
        pass
    with suppress(RuntimeError):
        loop.call_soon_threadsafe(stopped.set)


async def serve(args, token):
    room = Room(token)
    family, kind, _, _, address = socket.getaddrinfo(
        args.bind, args.port, type=socket.SOCK_STREAM
    )[0]
    with socket.socket(family, kind) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(address)
        listener.setblocking(False)
        async with await asyncio.start_server(room.handle, sock=listener) as server:
            stopped = asyncio.Event()
            if args.watch_stdin:
                threading.Thread(
                    target=watch_parent, args=(asyncio.get_running_loop(), stopped),
                    daemon=True,
                ).start()
            host, port, *_ = listener.getsockname()
            print(f"READY {host}:{port}", flush=True)
            try:
                await stopped.wait()
            finally:
                server.close()
                # On recent Python versions wait_closed also waits for
                # connections whose handshake coroutine has not started yet.
                if hasattr(server, "abort_clients"):
                    server.abort_clients()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9045)
    parser.add_argument("--watch-stdin", action="store_true", help="Exit on stdin EOF")
    args = parser.parse_args()
    token = os.environ.get("BLEND_TOGETHER_TOKEN")
    if not token:
        parser.error("Set BLEND_TOGETHER_TOKEN before starting the relay")
    if not 0 <= args.port <= 65535:
        parser.error("Invalid port")
    try:
        asyncio.run(serve(args, token))
    except OSError as exc:
        parser.exit(1, f"Could not start relay: {exc}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
