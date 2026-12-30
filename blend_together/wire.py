# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded non-blocking TCP transport. The Blender timer is our event loop."""

import errno
import ipaddress
import json
import select
import socket
import struct
import time

LIMIT = 64 * 1024 * 1024
BUDGET = 2 * 1024 * 1024
HEADER = struct.Struct("!I")


def encode(message):
    data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > LIMIT:
        raise ValueError("Update exceeds 64 MiB. Reduce the scene and start a new room.")
    return HEADER.pack(len(data)) + data


class Channel:
    def __init__(self, address, port, name, token, version):
        host = str(ipaddress.IPv4Address(address))
        self.buffer = bytearray()
        self.pending = bytearray()
        self.send(dict(type="hello", protocol=1, name=name, token=token, version=version))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.connecting = True
        self.started = time.monotonic()
        result = self.sock.connect_ex((host, port))
        if result not in (0, errno.EWOULDBLOCK, errno.EINPROGRESS, errno.EALREADY, 10035):
            self.close()
            raise ConnectionError(f"Connection failed ({result})")

    def send(self, message):
        frame = encode(message)
        if len(self.pending) + len(frame) > LIMIT + 8192:
            raise ConnectionError("Outbound queue full")
        self.pending.extend(frame)

    def poll(self):
        if self.connecting:
            _, writable, failed = select.select([], [self.sock], [self.sock], 0)
            if not writable and not failed:
                if time.monotonic() - self.started > 8:
                    raise TimeoutError("Connection timed out")
                return []
            self.connecting = False
            if failed or self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                raise ConnectionError("Cannot reach relay. Check IP and port.")
        if self.pending:
            try:
                sent = self.sock.send(memoryview(self.pending)[:BUDGET])
                del self.pending[:sent]
            except BlockingIOError:
                pass
        messages = []
        budget = BUDGET
        while budget > 0 and len(messages) < 64:
            if len(self.buffer) >= HEADER.size:
                size, = HEADER.unpack_from(self.buffer)
                if not 0 < size <= LIMIT:
                    raise ValueError("Invalid frame size")
                end = HEADER.size + size
                if len(self.buffer) >= end:
                    msg = json.loads(self.buffer[HEADER.size:end])
                    del self.buffer[:end]
                    if not isinstance(msg, dict):
                        raise ValueError("Invalid message")
                    messages.append(msg)
                    continue
            try:
                data = self.sock.recv(min(65536, budget))
            except BlockingIOError:
                break
            if not data:
                if messages:
                    break
                raise ConnectionError("Relay closed the connection")
            budget -= len(data)
            self.buffer.extend(data)
        return messages

    def close(self):
        self.sock.close()
        self.pending.clear()
        self.buffer.clear()
