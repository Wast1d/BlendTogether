# SPDX-License-Identifier: GPL-3.0-or-later
"""One in-memory Blend Together room. Run directly with Python 3.11+.

Plaintext is limited to loopback. For a network room use --tls, then share
the certificate fingerprint and room token privately with trusted artists.
"""

import argparse
import asyncio
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import suppress

PROTOCOL = 6
MAX_FRAME = 256 * 1024 * 1024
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
    # Do not disconnect a slow upload that is still making progress.
    # Bound both inactivity and the total duration of a partial frame.
    first = await reader.readexactly(1)
    async with asyncio.timeout(300):
        async with asyncio.timeout(IO_TIMEOUT):
            size = struct.unpack("!I", first + await reader.readexactly(3))[0]
        if not 0 < size <= limit:
            raise ProtocolError("Invalid frame size")
        data = bytearray()
        while len(data) < size:
            async with asyncio.timeout(IO_TIMEOUT):
                part = await reader.read(min(262144, size - len(data)))
            if not part:
                raise asyncio.IncompleteReadError(bytes(data), size)
            data.extend(part)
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


def check_visual(data):
    """Bounded, ephemeral coordinates only. Nothing here enters the scene log."""
    def vector(v, size, limit=1e12):
        return (isinstance(v, list) and len(v) == size and
                all(type(x) in (float, int) and -limit <= x <= limit for x in v))

    if not isinstance(data, dict):
        raise ProtocolError("Invalid presence")
    if not data:
        return data
    keys = set(data)
    valid = set()
    if "eye" in keys:
        corners = data.get("corners")
        if not (vector(data["eye"], 3) and isinstance(corners, list) and len(corners) == 4 and
                all(vector(v, 3) for v in corners)):
            raise ProtocolError("Invalid view")
        valid.update(("eye", "corners"))
        if "rotation" in keys:
            q = data["rotation"]
            distance = data.get("distance")
            if not (vector(q, 4, 1.01) and 0.98 < sum(n*n for n in q) < 1.02 and
                    vector(data.get("focus"), 3) and type(distance) in (float, int)
                    and 0.000001 <= distance <= 1e10 and type(data.get("ortho")) is bool):
                raise ProtocolError("Invalid view pose")
            valid.update(("rotation", "focus", "distance", "ortho"))
            if "lens" in data:
                if type(data["lens"]) not in (int, float) or not 1 <= data["lens"] <= 250:
                    raise ProtocolError("Invalid view lens")
                valid.add("lens")
    if "point" in keys:
        if not vector(data["point"], 3) or type(data.get("hit")) is not bool:
            raise ProtocolError("Invalid world pointer")
        valid.update(("point", "hit"))
    if "editor" in keys:
        target = data.get("target")
        if (data["editor"] not in ("TEXT_EDITOR", "IMAGE_EDITOR", "NODE_EDITOR")
                or not isinstance(target, str) or not re.fullmatch("[a-f0-9]{32}", target)):
            raise ProtocolError("Invalid editor")
        valid.update(("target", "editor"))
        if data["editor"] == "TEXT_EDITOR":
            caret = data.get("caret")
            if not (vector(caret, 2, 10000000) and all(type(n) is int and n >= 0 for n in caret)):
                raise ProtocolError("Invalid text cursor")
            valid.add("caret")
            if "offset" in keys:
                if not vector(data["offset"], 2, 1e5):
                    raise ProtocolError("Invalid text mouse offset")
                valid.add("offset")
        else:
            if not vector(data.get("xy"), 2, 1e9):
                raise ProtocolError("Invalid editor coordinates")
            valid.add("xy")
    if valid != keys or ("point" in keys and "editor" in keys):
        raise ProtocolError("Unexpected presence fields")
    return data


class Peer:
    """FIFO writes without making the whole room wait for a slow client."""

    def __init__(self, name, writer):
        self.id = secrets.token_hex(8)
        self.name = name
        self.writer = writer
        self.compact = False
        self.presence = None
        self.presence_at = 0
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
            async with asyncio.timeout(300):
                while True:
                    before = self.writer.transport.get_write_buffer_size()
                    try:
                        async with asyncio.timeout(IO_TIMEOUT):
                            await self.writer.drain()
                        break
                    except TimeoutError:
                        if self.writer.transport.get_write_buffer_size() >= before:
                            raise
        except OSError:
            self.writer.transport.abort()
        finally:
            self.flushing = None


class Room:
    def __init__(self, token):
        if not token:
            raise ValueError("A room token is required")
        self.token = token.encode("utf-8")
        self.room_id = secrets.token_hex(16)
        self.version = None
        self.revision = 0
        self.connections = 0
        self.peers = {}
        self.receipts = {}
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
        resume = hello.get("resume")
        if resume is not None:
            if not isinstance(resume, dict) or resume.get("room") != self.room_id:
                raise ProtocolError("Room changed. Rejoin explicitly.")
            prior = string(resume.get("client"), 32)
        peer = Peer(string(hello.get("name"), 64), writer)
        peer.compact = hello.get("compact") is True
        peer.send(frame({
            "type": "welcome",
            "room": self.room_id,
            "seed": not self.peers and not self.revision,
            "receipt": self.receipts.get(prior) if resume is not None else None,
            "client": peer.id,
            "revision": self.revision,
            "state": self.state,
            "peers": {**self.members(), peer.id: peer.name},
        }))
        self.version = version
        self.peers[peer.id] = peer
        self.announce()
        for other in self.peers.values():
            if time.monotonic() - other.presence_at > 8:
                other.presence = None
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
            string(topic, 320)
            state.pop(topic, None)
            total -= sizes.pop(topic, 0)
        # Keep sender order in snapshots, including shader trees.
        for topic in dict.fromkeys((*changes, *remove)):
            string(topic, 320)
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
        if message.get("type") == "ping":
            peer.send(frame({"type": "pong", "id": counter(message.get("id"))}))
            return
        if message.get("type") == "presence":
            peer.presence = frame({
                "type": "presence",
                "client": peer.id,
                "object": string(message.get("object"), 255, empty=True),
                "mode": string(message.get("mode"), 32, empty=True),
                "visual": check_visual(message.get("visual", {})),
            })
            peer.presence_at = time.monotonic()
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
        deliver = not peer.compact or len(self.peers) > 1
        update = frame({
            "type": "patch",
            "client": peer.id,
            "seq": seq,
            "revision": self.revision + 1,
            "changes": changes,
            "remove": remove,
            "drop": drop,
        }) if deliver else None
        self.apply(changes, remove, drop)
        # A committed sender already has every byte. Only return the
        # sequence and revision, even for the initial multi-megabyte scene.
        self.receipts.pop(peer.id, None)
        self.receipts[peer.id] = [seq, self.revision]
        if len(self.receipts) > 256:
            del self.receipts[next(iter(self.receipts))]
        if update is not None:
            self.broadcast(update, exclude=peer if peer.compact else None)
        if peer.compact:
            peer.send(frame({"type": "ack", "seq": seq, "revision": self.revision}))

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


def openssl_path():
    # Use absolute PATH entries only. Never search the currently open project.
    candidates = []
    if os.name == "nt":
        root = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git"
        for variant in ("mingw64", "usr"):
            candidates.append(root / variant / "bin" / "openssl.exe")
    name = "openssl.exe" if os.name == "nt" else "openssl"
    for folder in os.get_exec_path():
        if os.path.isabs(folder):
            candidates.append(Path(folder) / name)
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    raise OSError("TLS hosting requires OpenSSL on PATH or Git for Windows")


def tls_identity():
    """Load a fresh keypair, then remove the private files before listening."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    env = os.environ.copy()
    env.pop("BLEND_TOGETHER_TOKEN", None)
    with tempfile.TemporaryDirectory(prefix="blend-together-") as tmp:
        try:
            subprocess.run(
                [str(openssl_path()), "req", "-x509", "-newkey", "rsa:2048",
                 "-sha256", "-nodes", "-days", "1", "-batch", "-subj", "/CN=BlendTogether",
                 "-keyout", "private.pem", "-out", "room.pem"],
                cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, timeout=15, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.SubprocessError as exc:
            raise OSError("OpenSSL could not create the room certificate") from exc
        cert = Path(tmp) / "room.pem"
        context.load_cert_chain(cert, Path(tmp) / "private.pem")
        der = ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))
    return context, hashlib.sha256(der).hexdigest()


async def serve(args, token):
    room = Room(token)
    family, kind, _, _, address = socket.getaddrinfo(
        args.bind, args.port, type=socket.SOCK_STREAM
    )[0]
    options = {}
    suffix = ""
    if args.tls:
        context, fingerprint = tls_identity()
        options = dict(ssl=context, ssl_handshake_timeout=HELLO_TIMEOUT, ssl_shutdown_timeout=2)
        suffix = " " + fingerprint
    elif not ipaddress.ip_address(address[0]).is_loopback:
        raise OSError("Network rooms require --tls")
    with socket.socket(family, kind) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(address)
        listener.setblocking(False)
        async with await asyncio.start_server(room.handle, sock=listener, **options) as server:
            stopped = asyncio.Event()
            if args.watch_stdin:
                threading.Thread(
                    target=watch_parent, args=(asyncio.get_running_loop(), stopped),
                    daemon=True,
                ).start()
            host, port, *_ = listener.getsockname()
            print(f"READY {host}:{port}{suffix}", flush=True)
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
    parser.add_argument("--tls", action="store_true", help="Generate a fresh room certificate with OpenSSL")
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
