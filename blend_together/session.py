# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive Blender from a timer and optionally supervise an isolated relay."""

import ipaddress
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import bpy

from . import mesh, scene, sync, wire
from .relay import check_visual, ProtocolError


def address(value, fingerprint=""):
    ip = ipaddress.IPv4Address(value.strip())
    if ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        raise ValueError("Choose a specific loopback, LAN or VPN IPv4 address")
    if ip.is_reserved or int(ip) < (1 << 24):
        raise ValueError("Invalid host address")
    if not (ip.is_private or ip in ipaddress.ip_network("100.64.0.0/10") or fingerprint):
        raise ValueError("Use a pinned TLS invitation for public connections")
    return str(ip)


class Host:
    def __init__(self, ip, port, token, tls=False):
        self.log = tempfile.TemporaryFile()
        self.fingerprint = ""
        self.tls = tls or not ipaddress.ip_address(ip).is_loopback
        try:
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-u", str(Path(__file__).with_name("relay.py")),
                 "--bind", ip, "--port", str(port), "--watch-stdin", *(["--tls"] if self.tls else [])],
                stdout=self.log, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
                env={**os.environ, "BLEND_TOGETHER_TOKEN": token},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except BaseException:
            self.log.close()
            raise

    def ready(self):
        exited = self.process.poll() is not None
        # The child shares this file offset. Never seek before it writes READY.
        if not exited and os.fstat(self.log.fileno()).st_size == 0:
            return False
        self.log.seek(0)
        line = self.log.read(65536).decode(errors="replace").strip()
        if exited:
            raise ConnectionError(line or "Relay failed to start")
        for status in line.splitlines():
            if status.startswith("READY "):
                parts = status.split()
                if self.tls:
                    if len(parts) != 3 or len(parts[2]) != 64:
                        raise ConnectionError("Missing server certificate")
                    self.fingerprint = parts[2]
                return True
        return False

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=2)
        finally:
            self.log.close()


class Session:
    def __init__(self, ip, port, name, token, host=False, interval=0.04,
                 share_textures=False, fingerprint="", tls=False):
        if not bpy.app.online_access:
            raise RuntimeError("Enable Allow Online Access in Preferences > System")
        if bpy.context.mode != "OBJECT":
            raise RuntimeError("Start a session in Object Mode")
        if not name.strip() or not token.strip():
            raise ValueError("Enter a display name and room token")
        self.fingerprint = "" if host else fingerprint
        self.ip, self.port, self.name, self.token = address(ip, self.fingerprint), port, name.strip(), token
        self.adapter = scene.Scene(bpy.context.scene, share_textures)
        self.last_frame = bpy.context.scene.frame_current_final
        self.interval = interval
        self.started = time.monotonic()
        self.next_capture = self.next_full = 0
        self.was_dragging = False
        self.last_mode = bpy.context.mode
        self.last_presence = None
        self.presence = {}
        self.tracker = None
        self.visual = {}
        self.last_visual = {}
        self.visuals = {}
        self.visual_at = {}
        self.visual_revision = 0
        self.next_visual = self.heartbeat = 0
        self.peers = {}
        self.replica = None
        self.observed = {}
        self.inbox = []
        self.backlog = 0
        self.link = None
        self.deferred = {}
        self.host = Host(self.ip, port, token, tls) if host else None

    def close(self):
        if self.tracker:
            self.tracker.close()
            self.tracker = None
        if self.link:
            self.link.close()
        if self.host:
            self.host.close()
        self.token = ""

    def process(self, messages, now, *, force=True, dragging=False):
        # Acknowledgements should neither force a full sample nor postpone
        # the next one. Coalesce newer local edits behind one in-flight patch.
        if (self.replica and not force and now < self.next_capture and
                all(m["type"] == "retry" or (m["type"] == "patch" and
                    m["client"] == self.replica.client) for m in messages)):
            for msg in messages:
                self.replica.receive(msg)
            self.publish()
            return
        touched = set()
        # Read before applying incoming updates. Only sample motion during a
        # transform, then reconcile any remote edits after confirm or cancel.
        full = not dragging and now >= self.next_full
        if self.replica:
            motion = set()
            for msg in messages:
                if msg["type"] != "patch" or msg["client"] == self.replica.client:
                    continue
                for topic in msg["changes"].keys() | msg["remove"].keys() | set(msg["drop"]):
                    if (topic in self.observed and topic in msg["changes"] and topic not in msg["remove"]
                            and (topic.startswith("lattice/") or
                                 topic.startswith("object/") and
                                 msg["changes"][topic].keys() <= set(scene.TRANSFORM))):
                        motion.add(topic)
                    else:
                        self.adapter.refresh.add(topic)
                        if topic.startswith("mesh/"):
                            self.adapter.dirty.add(topic[5:])
            frame = bpy.context.scene.frame_current_final
            if dragging:
                current = self.adapter.motion(self.observed, motion, dragging=True)
            else:
                self.adapter.dirty.update(k[5:] for k in self.deferred if k.startswith("mesh/"))
                self.adapter.refresh.update(self.deferred)
                current = self.adapter.capture(self.observed, full=full, topics=motion,
                                               force=force or frame != self.last_frame)
            # Timeline evaluation isn't a new edit to every animated transform.
            if frame != self.last_frame:
                for key in current:
                    if key.startswith("anim/"):
                        _, domain, name = key.split("/", 2)
                        for section in (domain.removesuffix("_tree"), "rig" if domain == "object" else ""):
                            target = section + "/" + name
                            if target in current and target in self.observed:
                                self.observed[target] = current[target]
                self.last_frame = frame
            for key, base in list(self.deferred.items()):
                if dragging or self.busy(key):
                    continue
                del self.deferred[key]
                final = sync.merge(key, base, current.get(key), self.replica.wanted.get(key),
                                   self.replica.conflicts, mesh)
                if final is None:
                    self.replica.wanted.pop(key, None)
                else:
                    self.replica.wanted[key] = final
                self.replica.pending.add(key)
                touched.add(key)
                if key in current:
                    self.observed[key] = current[key]
                else:
                    self.observed.pop(key, None)
            if current is not self.observed:
                if self.deferred:
                    old = {k: v for k, v in self.observed.items() if k not in self.deferred}
                    new = {k: v for k, v in current.items() if k not in self.deferred}
                    self.replica.observe(old, new)
                else:
                    self.replica.observe(self.observed, current)
                self.observed = current
        for msg in messages:
            kind = msg["type"]
            if kind == "welcome":
                if self.replica:
                    raise ValueError("Duplicate welcome")
                self.replica = sync.Replica(msg, mesh)
                self.peers = msg["peers"]
                self.observed = self.adapter.capture({}, full=True)
                if msg["revision"] == 0:
                    self.replica.observe({}, self.observed)
                else:
                    touched.update(self.replica.server)
            elif kind in ("retry", "patch"):
                touched.update(self.replica.receive(msg))
        if not self.replica:
            return
        for key in list(touched):
            if dragging or self.busy(key):
                self.deferred.setdefault(key, self.observed.get(key))
                touched.remove(key)
        if touched and self.adapter.apply_motion(self.replica.wanted, touched, self.observed):
            self.observed = self.adapter.motion(self.observed, touched)
        elif touched:
            self.adapter.apply(self.replica.wanted, touched, self.observed)
            self.adapter.refresh.update(touched)
            for key in touched:
                if key.startswith(("mesh/", "slots/")):
                    self.adapter.dirty.add(key.partition("/")[2])
            self.observed = self.adapter.capture(self.observed)
        self.publish()
        self.next_capture = now + self.interval
        if full:
            self.next_full = now + 3

    def publish(self):
        if not self.link.pending:
            patch = self.replica.outgoing()
            if patch:
                self.link.send(patch)
                self.link.flush()

    def busy(self, key):
        kind, _, name = key.partition("/")
        if kind in {"pencil", "ink_slots"}:
            return scene.pencil_busy(name)
        if kind in {"lattice", "curve", "font", "curve_slots"}:
            data = (bpy.data.lattices if kind == "lattice" else bpy.data.curves).get(name)
            return bool(data and data.is_editmode)
        if kind in ("slots", "mesh"):
            data = bpy.data.meshes.get(name)
            if data and (data.is_editmode or any(
                    o.data == data and (o.use_dynamic_topology_sculpting or
                    (o.mode != "OBJECT" and any(m.type == "MULTIRES" for m in o.modifiers)))
                    for o in bpy.data.objects if o.type == "MESH")):
                return True
            if data and kind == "mesh" and self.replica.wanted.get(key, {}).get("topology") != (
                    self.observed.get(key, {}).get("topology")):
                return any(o.data == data and o.mode != "OBJECT" for o in bpy.data.objects)
        if kind in {"rig", "skin", "multires"}:
            if kind == "multires" and bpy.context.mode != "OBJECT":
                return True
            if kind == "rig" and bpy.context.mode != "OBJECT":
                if self.replica.wanted.get(key, {}).get("rest") != self.observed.get(key, {}).get("rest"):
                    return True
            for obj in bpy.context.scene.objects:
                if self.adapter.ids.get(obj.session_uid) == name:
                    return obj.mode not in (("OBJECT", "POSE") if kind == "rig" else ("OBJECT",))
        if kind == "anim" and name.startswith("object/") and ("rig/" + name[7:]) in self.deferred:
            return True
        if kind == "object":
            target = self.adapter.lookup(key, self.observed)
            if target:
                return target.mode != "OBJECT"
            for obj in bpy.context.scene.objects:
                if self.adapter.ids.get(obj.session_uid) == name and obj.mode != "OBJECT":
                    return True
        return False

    def receive_visual(self, uid, visual, now):
        try:
            visual = check_visual(visual)
        except ProtocolError:
            visual = {}
        if visual:
            self.visual_at[uid] = now
            if self.visuals.get(uid) != visual:
                self.visuals[uid] = visual
                self.visual_revision += 1
        else:
            self.visual_at.pop(uid, None)
            if self.visuals.pop(uid, None) is not None:
                self.visual_revision += 1

    def send_presence(self, now):
        obj = bpy.context.view_layer.objects.active
        current = (obj.name if obj else "", obj.mode if obj else "OBJECT")
        # A single replaceable sample, independent of edits and acknowledgements.
        if current == self.last_presence and (now < self.next_visual or
                (self.visual == self.last_visual and (not self.visual or now < self.heartbeat))):
            return
        try:
            sample = check_visual(self.visual)
        except ProtocolError:
            sample = {}
        self.link.send(dict(type="presence", object=current[0], mode=current[1], visual=sample))
        self.link.flush()
        self.last_presence = current
        self.last_visual = sample.copy()
        self.next_visual, self.heartbeat = now + 0.04, now + 2.5

    def tick(self):
        now = time.monotonic()
        if not bpy.app.online_access:
            raise RuntimeError("Online access disabled")
        self.adapter.scene()
        if not self.replica and now - self.started > 35:
            stage = "starting the relay" if not self.link else "waiting for room data"
            raise TimeoutError(f"Timed out {stage}")
        if not self.link:
            if self.host and not self.host.ready():
                return
            version = ".".join(map(str, bpy.app.version[:2]))
            if self.host:
                self.fingerprint = self.host.fingerprint
            self.link = wire.Channel(self.ip, self.port, self.name, self.token, version,
                                     **({"fingerprint": self.fingerprint} if self.fingerprint else {}))
        messages = self.link.poll()
        if self.inbox or any(m["type"] in ("welcome", "retry", "patch") for m in messages):
            self.backlog += self.link.decoded_bytes
            if self.backlog > 128 * 1024**2:
                raise ConnectionError("Too many pending changes. Rejoin to refresh.")
        for msg in messages:
            kind = msg["type"]
            if kind == "error":
                raise ConnectionError(msg["message"])
            if kind == "peers":
                self.peers = msg["peers"]
                self.presence = {k: v for k, v in self.presence.items() if k in self.peers}
            elif kind == "presence":
                self.presence[msg["client"]] = (msg["object"], msg["mode"])
                self.receive_visual(msg["client"], msg.get("visual", {}), now)
            elif kind in ("welcome", "retry", "patch"):
                self.inbox.append(msg)
            else:
                raise ValueError("Unknown relay message")
        for uid, seen in list(self.visual_at.items()):
            if (self.replica and uid not in self.peers) or now - seen > 8:
                self.receive_visual(uid, {}, now)
        if self.replica and not self.link.pending:
            self.send_presence(now)
        wm = bpy.context.window_manager
        if wm.is_interface_locked or bpy.app.is_job_running("RENDER"):
            return
        dragging, blocked = self.modal_state(wm)
        if blocked or (dragging and not self.replica):
            return
        mode = bpy.context.mode
        finished = self.was_dragging and not dragging
        if self.inbox or (self.replica and (now >= self.next_capture or finished or mode != self.last_mode)):
            self.process(self.inbox, now, force=finished or mode != self.last_mode, dragging=dragging)
            self.inbox.clear()
            self.backlog = 0
            self.last_mode = mode
        self.was_dragging = dragging

    @staticmethod
    def modal_state(wm):
        # Do not write to Blender while a modal tool owns the data. Object
        # transforms and edit cages can be read safely without committing them.
        editing = ("SCULPT_OT_", "MESH_OT_", "OBJECT_OT_", "PAINT_OT_",
                   "NODE_OT_", "CURVE_OT_", "UV_OT_", "VIEW3D_OT_edit_mesh",
                   "GREASE_PENCIL_OT_", "GPENCIL_OT_")
        dragging = False
        for window in wm.windows:
            for op in window.modal_operators:
                if op.bl_idname.startswith(editing):
                    return False, True
                if op.bl_idname.startswith("TRANSFORM_OT_"):
                    dragging = True
        if dragging and bpy.context.mode not in {"OBJECT", "EDIT_LATTICE"}:
            return False, True
        return dragging, False
