# SPDX-License-Identifier: GPL-3.0-or-later
"""Drive Blender from a timer and optionally supervise an isolated relay."""

import ipaddress
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import bpy

from . import mesh, scene, sync, wire
from .relay import check_visual, ProtocolError


# Recover identities only in the same live Blender scene and relay instance.
# The cache contains no credentials, scene contents or user properties.
_REJOIN = {}


def _animated_field(domain, name, path, sample):
    """Match an allowed RNA path to its serialized topic and nested field."""
    animation = scene.animation
    topic = domain.removesuffix("_tree") + "/" + name
    if domain == "keys":
        topic = "mesh/" + sample.get("object/" + name, {}).get("data", "")
        if path == "eval_time":
            return topic, ("shape_settings", "eval_time")
        key = animation._SHAPE.fullmatch(path)
        if key:
            names = sample[topic]["shape_layout"]
            index = names.index(bpy.utils.unescape_identifier(key[1]))
            return topic, ("shape_value:" + str(index),)
    elif domain == "object":
        bone = animation._BONE.fullmatch(path)
        if bone:
            topic = "rig/" + name
            suffix = "/" + bpy.utils.unescape_identifier(bone[1])
            if bone[2].startswith("rotation_"):
                return topic, ("rotation" + suffix, 1)
            if bone[2] in animation._POSE_FIELDS:
                return topic, ("pose" + suffix, bone[2])
            return topic, (bone[2] + suffix,)
        constraint = animation._CONSTRAINT.fullmatch(path)
        if constraint:
            field = "constraints"
            if constraint[1]:
                topic = "rig/" + name
                field += "/" + bpy.utils.unescape_identifier(constraint[1])
            target = bpy.utils.unescape_identifier(constraint[2])
            for i, row in enumerate(sample[topic][field] or ()):
                if row["name"] == target:
                    return topic, (field, i, "props", "influence")
    elif domain == "camera" and path.startswith("dof."):
        return topic, ("dof", path[4:])
    elif domain.endswith("_tree") and animation._SOCKET.fullmatch(path):
        tree = scene.Scene.animation_owner(domain + "/" + name, {})
        if tree:
            socket = tree.path_resolve(path.rsplit(".", 1)[0])
            prefix = scene.shaders._prefix(socket.node.name)
            side = "o/" if socket.is_output else "i/"
            return topic, (prefix + side + scene.shaders._sid(socket),)
    return topic, (path,)


def _actions(state, touched):
    """Limit channel lookups to owners whose data can actually be rewritten."""
    actions = set()
    keys = False
    for topic in touched:
        kind, _, name = topic.partition("/")
        if kind in {"camera", "light", "object", "material"}:
            actions.add("anim/" + topic)
        if kind in {"material", "emitter", "world", "group"}:
            actions.add("anim/" + kind + "_tree/" + name)
        elif kind == "rig":
            actions.add("anim/object/" + name)
        elif kind == "mesh" and state.get(topic, {}).get("shape_layout"):
            keys = True
    if keys:
        actions.update(k for k in state if k.startswith("anim/keys/"))
    return actions


def _with_evaluation(state, reference, touched, previous=None):
    """Substitute only evaluated components, without mutating either snapshot."""
    result = state
    for action in _actions(state, touched):
        curves = state.get(action)
        if not curves or action not in reference:
            continue
        _, domain, name = action.split("/", 2)
        for channel, values in curves.items():
            if (not isinstance(values, list) or len(values) != 5 or values[2]
                    or values != reference[action].get(channel)):
                continue  # Muted, changed or newly keyed.
            index, _, path = channel.partition(":")
            try:
                topic, fields = _animated_field(domain, name, path, state)
                if topic not in touched:
                    continue
                old, new = state[topic], reference[topic]
                if old is new:
                    continue
                if domain == "keys" and old["shape_layout"] != new["shape_layout"]:
                    continue
                if fields[0].startswith("constraints") and len(fields) > 1:
                    if old[fields[0]][fields[1]]["name"] != new[fields[0]][fields[1]]["name"]:
                        continue
                if fields[0].startswith("rotation/"):
                    mode = old[fields[0]][0]
                    if (mode != new[fields[0]][0]
                            or scene.rig._ROT.get(mode, "rotation_euler") != path.rsplit(".", 1)[1]):
                        continue
                for field in fields:
                    old, new = old[field], new[field]
                if isinstance(old, list):
                    axis = int(index)
                    fields += (axis,)
                    old, new = old[axis], new[axis]
                if old == new or not isinstance(old, (int, float)) or not isinstance(new, (int, float)):
                    continue
                if previous is not None:
                    prior = previous[topic]
                    for field in fields:
                        prior = prior[field]
                    if old != prior:
                        continue  # The artist explicitly changed this channel.
            except scene.APPLY_ERRORS:
                # A renamed, removed or reconfigured owner needs a real diff.
                continue
            if result is state:
                result = state.copy()
            if result[topic] is state[topic]:
                result[topic] = state[topic].copy()
            node, prior = result[topic], state[topic]
            for field in fields[:-1]:
                if node[field] is prior[field]:
                    node[field] = prior[field].copy()
                node, prior = node[field], prior[field]
            node[fields[-1]] = new
    return result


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
        self.fingerprint = ""
        self.tls = tls or not ipaddress.ip_address(ip).is_loopback
        self.status = b""
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-u", str(Path(__file__).with_name("relay.py")),
             "--bind", ip, "--port", str(port), "--watch-stdin", *(["--tls"] if self.tls else [])],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
            env={**os.environ, "BLEND_TOGETHER_TOKEN": token},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        # Drain the child pipe without blocking the main thread. The reader
        # never accesses Blender, even on shutdown. No shared log file to lock.
        self.reader = threading.Thread(target=self._read_status, daemon=True)
        try:
            self.reader.start()
        except BaseException:
            self.process.stdin.close()
            self.process.terminate()
            self.process.wait()
            self.process.stdout.close()
            raise

    def _read_status(self):
        started = False
        with self.process.stdout as pipe:
            while line := pipe.readline(4096):
                if not started:
                    self.status = (self.status + line)[-65536:]
                    started = line.startswith(b"READY ")

    def ready(self):
        if self.process.poll() is not None:
            self.reader.join(timeout=0.1)
            raise ConnectionError(self.status.decode(errors="replace").strip() or "Relay failed to start")
        for status in self.status.decode(errors="replace").splitlines():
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
            self.reader.join(timeout=1)


class Session:
    def __init__(self, ip, port, name, token, host=False, interval=0.04,
                 share_textures=False, fingerprint="", tls=False, *, share_render=False,
                 share_timeline=False, share_notes=False):
        if not bpy.app.online_access:
            raise RuntimeError("Enable Allow Online Access in Preferences > System")
        if bpy.context.mode != "OBJECT":
            raise RuntimeError("Start a session in Object Mode")
        if not name.strip() or not token.strip():
            raise ValueError("Enter a display name and room token")
        self.fingerprint = "" if host else fingerprint
        self.ip, self.port, self.name, self.token = address(ip, self.fingerprint), port, name.strip(), token
        self.adapter = scene.Scene(bpy.context.scene, share_textures, share_render=share_render,
                                   share_timeline=share_timeline, share_notes=share_notes)
        self.room_key = None
        self.reconnecting = 0
        self.resume_at = self.next_ping = 0
        self.ping_id = 0
        self.write_wait = None
        self.ping_at = self.latency = None
        self.awaiting_seed = False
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
        self.failed_cages = {}
        self.host = Host(self.ip, port, token, tls) if host else None

    def close(self):
        self.adapter.edit_buffer.clear()
        if self.adapter.share_textures:
            scene.textures.clear_cache()
        if self.room_key and self.replica and self.replica.revision:
            _REJOIN[self.room_key] = (
                self.adapter.ids.copy(), self.adapter.unlinked.copy(),
                {k for k in self.replica.server if k.startswith("object/")})
            if len(_REJOIN) > 8:
                del _REJOIN[next(iter(_REJOIN))]
        if self.tracker:
            self.tracker.close()
            self.tracker = None
        if self.link:
            self.link.close()
        if self.host:
            self.host.close()
        self.token = ""

    def cages(self, keys, current):
        """Keep topology-dependent topics together across pauses and failures."""
        def changed(key, field):
            before = self.deferred.get(key, self.observed.get(key))
            return before is not None and any(s.get(key, {}).get(field) != before.get(field)
                                              for s in (current, self.replica.wanted))

        if not any(k.startswith(("skin/", "multires/")) or
                   k.startswith("mesh/") and changed(k, "topology") or
                   k.startswith("object/") and changed(k, "data") for k in keys):
            return {}
        states = self.observed, current, self.replica.wanted
        result = {}
        for state in states:
            for topic, fields in state.items():
                if not topic.startswith("object/") or fields.get("kind") != "MESH":
                    continue
                mesh_key = "mesh/" + fields["data"]
                owner = topic[7:]
                related = {mesh_key, "skin/" + owner, "multires/" + owner}
                if topic not in keys and related.isdisjoint(keys):
                    continue
                # The artist can rename the mesh while a weight-only packet
                # waits for a transform to finish. Reconcile both data names
                # and the binding before observe() can publish either half.
                if changed(topic, "data"):
                    prior = self.deferred.get(topic, self.observed.get(topic))
                    if prior.get("kind") == "MESH":
                        mesh_key = "mesh/" + prior["data"]
                        related.add(topic)
                        for item in (prior, *(s.get(topic, {}) for s in states)):
                            if item.get("kind") == "MESH":
                                related.update(("mesh/" + item["data"], "slots/" + item["data"]))
                elif not changed(mesh_key, "topology"):
                    continue
                result.setdefault(mesh_key, set()).update(
                    k for k in related if k in self.deferred or any(k in s for s in states))
        return result

    def unblocked(self, keys, current, now, dragging):
        groups = self.cages(keys, current)
        for group in groups.values():
            keys.update(group)
        ready = {k for k in keys if not dragging and not self.busy(k, current)}
        for key, group in groups.items():
            mode, until = self.failed_cages.get(key, (None, 0))
            if not group <= ready or (mode == bpy.context.mode and now < until):
                ready.difference_update(group)
            else:
                self.failed_cages.pop(key, None)
        for k in keys - ready:
            self.deferred.setdefault(k, self.observed.get(k))
        return ready

    def process(self, messages, now, *, force=True, dragging=False):
        # Acknowledgements should neither force a full sample nor postpone
        # the next one. Coalesce newer local edits behind one in-flight patch.
        if (self.replica and not force and now < self.next_capture and
                all(m["type"] in ("retry", "ack") or (m["type"] == "patch" and
                    m["client"] == self.replica.client) for m in messages)):
            for msg in messages:
                self.acknowledge_physics(msg)
                self.replica.receive(msg)
            self.publish()
            return
        touched = set()
        # Read before applying incoming updates. Only sample motion during a
        # transform, then reconcile any remote edits after confirm or cancel.
        restoring = bool(self.reconnecting and messages and messages[0]["type"] == "welcome")
        full = not dragging and (restoring or now >= self.next_full)
        if self.replica and self.awaiting_seed:
            if not any(m["type"] == "patch" for m in messages):
                self.next_capture = now + self.interval
                return
            self.awaiting_seed = False
        elif self.replica:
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
                current = self.adapter.capture(self.observed, full=full, topics=motion, rolling=not restoring,
                                               force=force or (frame != self.last_frame and
                                                               any(k.startswith("anim/") for k in self.observed)))
            # Compare unkeyed edits in the room's reference frame. Keep the
            # actual sampled values for the next local scan, including when a
            # reconnect coincides with a local playhead change.
            sampled = current
            if current is not self.observed and any(k.startswith("anim/") for k in current):
                changed = {k for k, v in current.items() if self.observed.get(k) is not v}
                prior = self.observed if frame == self.last_frame else None
                self.observed = _with_evaluation(self.observed, self.replica.wanted, changed)
                current = _with_evaluation(current, self.replica.wanted, changed, prior)
            self.last_frame = frame
            ready = self.unblocked(set(self.deferred), current, now, dragging)
            grouped = {}
            if ready:
                base_state = {**self.observed, **self.deferred}
                base_state = {k: v for k, v in base_state.items() if v is not None}
                grouped = self.replica.structures(base_state, current, self.replica.wanted, ready, ready)
                ready.update(grouped)
            for key in ready:
                base = self.deferred.pop(key, None)
                final = (grouped[key] if key in grouped else
                         self.replica.reconcile(key, base, current.get(key), self.replica.wanted.get(key)))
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
            self.observed = sampled
        before = self.replica.server if self.replica else None
        for msg in messages:
            kind = msg["type"]
            if kind == "welcome":
                if self.replica:
                    if not restoring or msg is not messages[0]:
                        raise ValueError("Duplicate welcome")
                    if self.room_key != (self.adapter.uid, msg.get("room")):
                        raise ValueError("Room changed. Rejoin explicitly.")
                    if self.replica.waiting and msg.get("receipt") == [self.replica.waiting,
                                                                       self.replica.revision + 1]:
                        self.acknowledge_physics({"type": "ack"})
                    touched.update(self.replica.resume(msg))
                    self.reconnecting = 0
                    self.next_ping = 0
                    if not self.peers:
                        self.peers = msg["peers"]
                    continue
                self.replica = sync.Replica(msg, mesh)
                if not self.peers:
                    self.peers = msg["peers"]
                if msg.get("room"):
                    self.room_key = (self.adapter.uid, msg["room"])
                    saved = _REJOIN.pop(self.room_key, None)
                    if saved and msg["revision"]:
                        self.adapter.ids, self.adapter.unlinked, managed = saved
                        self.adapter.used_ids.update(self.adapter.ids.values())
                        touched.update(managed - self.replica.server.keys())
                self.observed = self.adapter.capture({}, full=True)
                if msg["revision"] == 0:
                    self.awaiting_seed = not msg.get("seed", True)
                    if not self.awaiting_seed:
                        self.replica.observe({}, self.observed)
                else:
                    touched.update(self.replica.server)
            elif kind in ("retry", "patch", "ack"):
                self.awaiting_seed = False
                self.acknowledge_physics(msg)
                touched.update(self.replica.receive(msg))
        if not self.replica:
            return
        touched = self.unblocked(touched, self.observed, now, dragging) - self.deferred.keys()
        # Save at most one local base mesh per affected topic in this
        # session. A recovery data-block stays out of all scene collections.
        recovery = self.replica.recovery
        for key in touched & recovery.keys():
            if key not in touched or key not in recovery:
                continue  # An earlier member of this bundle was handled.
            if key.startswith(("skin/", "multires/")):
                owner = key.partition("/")[2]
                name = self.observed.get("object/" + owner, {}).get("data")
                if not name:
                    continue
                topic = "mesh/" + name
            else:
                topic = key
                owner = next((k[7:] for k, v in self.observed.items() if k.startswith("object/")
                              and v.get("kind") == "MESH" and v.get("data") == topic[5:]), "")
            skin, detail = "skin/" + owner, "multires/" + owner
            if topic not in self.adapter.recoveries:
                try:
                    fields = recovery.get(topic, self.observed.get(topic))
                    weights = recovery.get(skin, self.observed.get(skin))
                    grids = recovery.get(detail, self.observed.get(detail))
                    self.adapter.recoveries[topic] = scene.live.backup(topic[5:], fields, weights, grids)
                    self.adapter.failures.pop("recovery/" + topic, None)
                except scene.APPLY_ERRORS as exc:
                    self.adapter.failures["recovery/" + topic] = str(exc)
                    self.failed_cages[topic] = (bpy.context.mode, now + 3)
                    # A rename may also be about to rebind the owner to a
                    # different mesh. Preserve its current data until a full
                    # recovery copy has actually been made.
                    blocked = {topic, skin, detail}
                    for group in self.cages(touched, self.observed).values():
                        if not blocked.isdisjoint(group):
                            blocked.update(group)
                    for k in blocked & touched:
                        self.deferred.setdefault(k, self.observed.get(k))
                        touched.remove(k)
                    continue
            for k in (topic, skin, detail):
                recovery.pop(k, None)
        # A partial camera, material or pose update may carry values from
        # another artist's frame. Preserve the local evaluation on readback.
        applied = _with_evaluation(self.replica.wanted, self.observed, touched, before) if touched else None
        if touched and self.adapter.apply_motion(applied, touched, self.observed):
            self.observed = self.adapter.readback(applied, touched, self.observed)
        elif touched:
            self.adapter.apply(applied, touched, self.observed)
            if self.adapter.failures:
                for key, group in self.cages(touched, self.observed).items():
                    if not group.isdisjoint(self.adapter.failures):
                        self.failed_cages[key] = (bpy.context.mode, now + 3)
                        for topic in group:
                            self.deferred.setdefault(topic, self.observed.get(topic))
            self.adapter.refresh.update(touched)
            for key in touched:
                if key.startswith(("mesh/", "slots/")):
                    self.adapter.dirty.add(key.partition("/")[2])
            # Preserve the shared Multires reference cage during readback,
            # including a late join after someone has moved the base mesh.
            prior = self.observed.copy()
            for key in touched:
                if key.startswith("multires/") and key not in self.adapter.failures and key in self.replica.wanted:
                    prior[key] = self.replica.wanted[key]
            self.observed = self.adapter.capture(prior)
            self.last_frame = bpy.context.scene.frame_current_final
        self.publish()
        self.next_capture = now + self.interval
        if full:
            self.next_full = now + 3

    def acknowledge_physics(self, msg):
        if msg["type"] == "ack" and self.replica.submitted:
            msg = dict(self.replica.submitted, client=self.replica.client)
        if msg["type"] != "patch" or msg["client"] != self.replica.client:
            return
        for topic, fields in msg["changes"].items():
            if topic.startswith("physics/"):
                managed = self.adapter.managed_physics.setdefault(topic[8:], set())
                managed.update(k for k, v in fields.items() if v)
                managed.difference_update(msg["remove"].get(topic, []))
        for topic in msg["drop"]:
            if topic.startswith("physics/"):
                self.adapter.managed_physics.pop(topic[8:], None)

    def publish(self):
        if not self.link.pending:
            held = self.replica.pending.intersection(self.deferred)
            self.replica.pending.difference_update(held)
            try:
                patch = self.replica.outgoing()
            finally:
                self.replica.pending.update(held)
            if patch:
                self.link.send(patch)
                self.flush()

    def busy(self, key, current=None):
        previous = current if current is not None else self.observed
        kind, _, name = key.partition("/")
        if kind in {"pencil", "ink_slots"}:
            return scene.pencil_busy(name)
        if kind in {"lattice", "curve", "font", "curve_slots"}:
            data = (bpy.data.lattices if kind == "lattice" else bpy.data.curves).get(name)
            if kind == "lattice" and data and data.is_editmode:
                return key in self.adapter.warnings or not scene.lattice.can_apply(
                    data, self.replica.wanted.get(key), previous.get(key))
            return bool(data and data.is_editmode)
        if kind in ("slots", "mesh"):
            data = bpy.data.meshes.get(name)
            if data and data.is_editmode:
                if kind != "mesh" or key in self.adapter.warnings or key not in self.replica.wanted:
                    return True
                if ("slots/" + name in self.replica.wanted and
                        self.replica.wanted["slots/" + name] != self.observed.get("slots/" + name)):
                    return True
                old, new = previous.get(key), self.replica.wanted[key]
                if old and old["topology"] != new["topology"] and scene.editmesh.protected(data):
                    owner = self.adapter.edit_owners.get(name)
                    if not owner:
                        return True
                    skin, detail = "skin/" + owner, "multires/" + owner
                    return not scene.editstructure.can_apply(data, new, old, self.replica.wanted.get(skin),
                                                             previous.get(skin), self.replica.wanted.get(detail))
                return not scene.editmesh.can_apply(data, new, old)
            if data and (any(
                    o.data == data and (o.use_dynamic_topology_sculpting or
                    (o.mode != "OBJECT" and any(m.type == "MULTIRES" for m in o.modifiers)))
                    for o in bpy.data.objects if o.type == "MESH")):
                return True
            if data and kind == "mesh" and self.replica.wanted.get(key, {}).get("topology") != (
                    self.observed.get(key, {}).get("topology")):
                return any(o.data == data and o.mode != "OBJECT" for o in bpy.data.objects)
        if kind in {"rig", "skin", "multires", "physics"}:
            if kind in {"skin", "multires"}:
                obj = self.adapter.lookup("object/" + name, self.observed)
                if obj and obj.type == "MESH" and obj.data.is_editmode:
                    base = "mesh/" + obj.data.name
                    prior, wanted = previous.get(base), self.replica.wanted.get(base)
                    if not prior or not wanted or base in self.adapter.warnings:
                        return True
                    if prior["topology"] != wanted["topology"]:
                        return self.busy(base, previous)
                    state = self.replica.wanted.get(key)
                    if kind == "skin":
                        return not scene.editweights.can_apply(obj, state, self.observed.get(key), prior)
                    from . import editmultires
                    return not editmultires.can_apply(obj, state)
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
        if current == self.last_presence and (self.visual or not self.last_visual) and (now < self.next_visual or
                (self.visual == self.last_visual and (not self.visual or now < self.heartbeat))):
            return
        try:
            sample = check_visual(self.visual)
        except ProtocolError:
            sample = {}
        self.link.send(dict(type="presence", object=current[0], mode=current[1], visual=sample))
        self.flush()
        self.last_presence = current
        self.last_visual = sample.copy()
        self.next_visual, self.heartbeat = now + 0.04, now + 2.5

    def flush(self):
        try:
            self.link.flush()
        except OSError as exc:
            self.interrupted(time.monotonic(), exc)

    def interrupted(self, now, exc):
        # Only a transient I/O failure in an established room is resumable.
        # Authentication, certificate, protocol and scene errors are terminal.
        if (isinstance(exc, wire.CertificateError) or not self.room_key or not self.replica
                or not self.replica.revision or self.reconnecting >= 6):
            raise exc
        if self.link:
            self.link.close()
        self.link = None
        self.write_wait = None
        self.resume_at = now + min(0.5 * 2**self.reconnecting, 8)
        self.reconnecting += 1
        self.inbox.clear()
        self.backlog = 0
        self.peers.clear()
        self.presence.clear()
        self.visuals.clear()
        self.visual_at.clear()
        self.visual_revision += 1
        self.last_presence = None
        self.ping_at = self.latency = None

    def tick(self):
        now = time.monotonic()
        if not bpy.app.online_access:
            raise RuntimeError("Online access disabled")
        self.adapter.scene()
        # A modal tool or render can hold a fully received welcome or seed
        # for minutes. Only time out a missing frame, not its application.
        if self.awaiting_seed and not self.inbox and now - max(
                self.started, self.link.last_read if self.link else 0) > 305:
            raise TimeoutError("The first artist did not send the scene. Rejoin to retry.")
        if not self.replica and not self.inbox and now - (self.link.last_read if self.link else self.started) > 35:
            stage = "starting the relay" if not self.link else "waiting for room data"
            raise TimeoutError(f"Timed out {stage}")
        if self.reconnecting and now < self.resume_at:
            return
        if not self.link:
            if self.host and not self.host.ready():
                return
            version = ".".join(map(str, bpy.app.version[:2]))
            if self.host:
                self.fingerprint = self.host.fingerprint
            resume = (dict(room=self.room_key[1], client=self.replica.client)
                      if self.reconnecting else None)
            try:
                self.link = wire.Channel(self.ip, self.port, self.name, self.token, version,
                                         self.fingerprint, compact=True, resume=resume)
            except OSError as exc:
                return self.interrupted(now, exc)
        try:
            pending = len(self.link.pending)
            messages = self.link.poll()
            # Pings wait behind outbound frames. A half-open socket can
            # otherwise strand local edits forever, even if presence keeps
            # arriving. Measure write progress, not the total upload time.
            if not self.link.pending:
                self.write_wait = None
            elif self.write_wait is None or len(self.link.pending) < pending:
                self.write_wait = now
            elif now - self.write_wait > 35:
                raise TimeoutError("Upload to relay stalled")
            if self.reconnecting and not self.inbox and now - self.link.last_read > 35:
                raise TimeoutError("Timed out resuming the session")
            if self.ping_at is not None and now - max(self.ping_at, self.link.last_read) > 35:
                raise TimeoutError("No response from relay")
        except OSError as exc:
            return self.interrupted(now, exc)
        if self.inbox or any(m["type"] in ("welcome", "retry", "patch", "ack") for m in messages):
            self.backlog += self.link.decoded_bytes
            if self.backlog > 2 * (wire.LIMIT + wire.HEADER.size):
                raise ConnectionError("Too many pending changes. Rejoin to refresh.")
        for msg in messages:
            kind = msg["type"]
            if kind == "error":
                raise ConnectionError(msg["message"])
            if kind == "pong":
                if self.ping_at is not None and msg.get("id") == self.ping_id:
                    self.latency = round(1000 * (now - self.ping_at))
                    self.ping_at = None
            elif kind == "peers":
                self.peers = msg["peers"]
                self.presence = {k: v for k, v in self.presence.items() if k in self.peers}
            elif kind == "presence":
                self.presence[msg["client"]] = (msg["object"], msg["mode"])
                self.receive_visual(msg["client"], msg.get("visual", {}), now)
            elif kind in ("welcome", "retry", "patch", "ack"):
                self.inbox.append(msg)
            else:
                raise ValueError("Unknown relay message")
        for uid, seen in list(self.visual_at.items()):
            if (self.replica and uid not in self.peers) or now - seen > 8:
                self.receive_visual(uid, {}, now)
        wm = bpy.context.window_manager
        paused = wm.is_interface_locked or bpy.app.is_job_running("RENDER")
        if paused:
            self.visual = {}
        if self.reconnecting and not self.inbox:
            return
        if self.replica and not self.reconnecting and not self.link.pending:
            if self.ping_at is None and now >= self.next_ping:
                self.ping_id += 1
                self.link.send(dict(type="ping", id=self.ping_id))
                self.ping_at, self.next_ping = now, now + 5
                self.flush()
            if not self.link:
                return
            self.send_presence(now)
            if not self.link:
                return
        if paused:
            return
        dragging, blocked = self.modal_state(wm)
        if blocked or (dragging and (not self.replica or self.reconnecting)):
            return
        mode = bpy.context.mode
        finished = self.was_dragging and not dragging
        if self.inbox or (self.replica and (now >= self.next_capture or finished or mode != self.last_mode)):
            edit_finished = finished and mode == self.last_mode == "EDIT_MESH"
            if edit_finished:
                # A cancel may not tag the final position as dirty. Sample
                # every edit cage, without forcing a global shader scan.
                self.adapter.dirty.update(self.adapter.edit_meshes)
                self.next_capture = 0
            self.process(self.inbox, now, force=(finished and not edit_finished) or mode != self.last_mode,
                         dragging=dragging)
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
        if dragging and bpy.context.mode not in {"OBJECT", "EDIT_LATTICE", "EDIT_MESH"}:
            return False, True
        return dragging, False
