# SPDX-License-Identifier: GPL-3.0-or-later
"""Bounded non-blocking TCP transport. The Blender timer is our event loop."""

import errno
import hashlib
import ipaddress
import json
import re
import secrets
import select
import socket
import ssl
import struct
import time

PROTOCOL = 6
LIMIT = 256 * 1024 * 1024
BUDGET = 2 * 1024 * 1024
HEADER = struct.Struct("!I")
WOULD_BLOCK = (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError)


def encode(message):
    data = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > LIMIT:
        raise ValueError("Update exceeds 256 MiB. Reduce the scene and start a new room.")
    return HEADER.pack(len(data)) + data


class CertificateError(ConnectionError):
    """Terminal identity errors must never trigger automatic retries."""


class Channel:
    def __init__(self, address, port, name, token, version, fingerprint="", *, compact=False, resume=None):
        ip = ipaddress.IPv4Address(address)
        host = str(ip)
        if not isinstance(fingerprint, str) or (fingerprint and not re.fullmatch(r"[a-f0-9]{64}", fingerprint)):
            raise ValueError("Invalid room certificate fingerprint")
        if not ip.is_loopback and not fingerprint:
            raise ValueError("Network rooms require a TLS certificate fingerprint")
        self.fingerprint = fingerprint
        self.handshaking = bool(fingerprint)
        self.buffer = bytearray()
        self.pending = bytearray()
        self.write_size = 0
        self.send(dict(type="hello", protocol=PROTOCOL, name=name, token=token, version=version,
                       compact=compact, resume=resume))
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setblocking(False)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.connecting = True
        self.started = self.last_read = time.monotonic()
        try:
            result = self.sock.connect_ex((host, port))
        except OSError:
            self.sock.close()
            raise
        if result not in (0, errno.EWOULDBLOCK, errno.EINPROGRESS, errno.EALREADY, 10035):
            self.close()
            raise ConnectionError(f"Connection failed ({result})")

    def send(self, message):
        frame = encode(message)
        if len(self.pending) + len(frame) > LIMIT + 8192:
            raise ConnectionError("Outbound queue full")
        self.pending.extend(frame)

    def _connect(self):
        if time.monotonic() - self.started > 8:
            raise TimeoutError("Connection or TLS handshake timed out")
        if self.connecting:
            _, writable, failed = select.select([], [self.sock], [self.sock], 0)
            if not writable and not failed:
                return False
            if failed or self.sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                raise ConnectionError("Cannot reach relay. Check IP and port.")
            if self.fingerprint:
                # The invitation pins this exact ephemeral certificate in place
                # of a public CA chain. Never send credentials before matching it.
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.check_hostname = False
                context.verify_mode = ssl.CERT_NONE
                self.sock = context.wrap_socket(self.sock, do_handshake_on_connect=False)
            self.connecting = False
        if self.handshaking:
            try:
                self.sock.do_handshake()
            except WOULD_BLOCK:
                return False
            der = self.sock.getpeercert(binary_form=True)
            if not der or not secrets.compare_digest(hashlib.sha256(der).hexdigest(), self.fingerprint):
                raise CertificateError("Room certificate mismatch. Ask the host for a fresh invitation.")
            self.handshaking = False
        return True

    def flush(self):
        if self.connecting or self.handshaking:
            try:
                if not self._connect():
                    return False
            except BaseException:
                self.close()
                raise
        if self.pending:
            try:
                # OpenSSL requires a retry with the same data and length.
                if not self.write_size:
                    self.write_size = min(len(self.pending), BUDGET)
                sent = self.sock.send(memoryview(self.pending)[:self.write_size])
                if not sent:
                    raise ConnectionError("Relay stopped accepting data")
                del self.pending[:sent]
                self.write_size = 0
            except WOULD_BLOCK:
                pass
        return True

    def poll(self):
        self.decoded_bytes = 0
        if not self.flush():
            return []
        messages = []
        budget = BUDGET
        while budget > 0 and len(messages) < 64:
            if len(self.buffer) >= HEADER.size:
                size, = HEADER.unpack_from(self.buffer)
                if not 0 < size <= LIMIT:
                    raise ValueError("Invalid frame size")
                end = HEADER.size + size
                if len(self.buffer) >= end:
                    msg = json.loads(str(memoryview(self.buffer)[HEADER.size:end], "utf-8"))
                    del self.buffer[:end]
                    if not isinstance(msg, dict):
                        raise ValueError("Invalid message")
                    self.decoded_bytes += end
                    messages.append(msg)
                    continue
            try:
                data = self.sock.recv(min(65536, budget))
            except WOULD_BLOCK:
                break
            if not data:
                if messages:
                    break
                raise ConnectionError("Relay closed the connection")
            self.last_read = time.monotonic()
            budget -= len(data)
            self.buffer.extend(data)
        return messages

    def close(self):
        self.sock.close()
        self.pending.clear()
        self.buffer.clear()
