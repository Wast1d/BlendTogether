# SPDX-License-Identifier: GPL-3.0-or-later
"""Optimistic replication. No Blender imports: exercise races with plain Python.

server is the last acknowledged state. wanted includes unpublished local edits.
A patch in flight is never assumed to have succeeded. Each incoming revision
is folded into both copies before retrying against the new head.
"""

from . import layerwire

MISSING = object()


def difference(before, after):
    changes, remove = {}, {}
    for topic, new in after.items():
        old = before.get(topic)
        if old is new:
            continue
        if old is None:
            changes[topic] = new
        elif new != old:
            delta = {k: v for k, v in new.items() if old.get(k, MISSING) != v}
            if delta:
                changes[topic] = delta
            deleted = old.keys() - new.keys()
            if deleted:
                remove[topic] = sorted(deleted)
    return dict(changes=changes, remove=remove, drop=sorted(before.keys() - after.keys()))


def updated(state, patch):
    result = state.copy()
    for topic in patch.get("drop", []):
        result.pop(topic, None)
    for topic, keys in patch.get("remove", {}).items():
        fields = result.get(topic, {}).copy()
        for key in keys:
            fields.pop(key, None)
        result[topic] = fields
    for topic, fields in patch.get("changes", {}).items():
        result[topic] = {**result.get(topic, {}), **fields}
    return result


def _flat(key, value):
    """Split only the wire representation. The relay can retain individual
    strokes and a late joiner can reconstruct a complete ordered drawing."""
    if not key.startswith("pencil/"):
        return value
    fields = {}
    for name, block in value.items():
        if name.startswith("f:"):
            fields[name] = {"type": block["type"]}
            prefix = "s" + name[1:] + ":"
            for i, row in enumerate(block["strokes"]):
                fields[prefix + str(i)] = row
        else:
            fields[name] = block
    return fields


def _drawing(fields):
    result, strokes = {}, {}
    for name, value in fields.items():
        if name.startswith("s:"):
            frame, _, index = name.rpartition(":")
            if not index.isascii() or not index.isdecimal() or len(index) > 5 or str(int(index)) != index:
                raise ValueError("Invalid Grease Pencil stroke index")
            strokes.setdefault("f" + frame[1:], {})[int(index)] = value
        else:
            result[name] = value
    for name, value in result.items():
        if not name.startswith("f:"):
            continue
        rows = strokes.pop(name, {})
        if not isinstance(value, dict) or set(value) != {"type"} or (rows and max(rows) >= len(rows)):
            raise ValueError("Invalid Grease Pencil frame or missing stroke. Update all clients.")
        result[name] = {"type": value["type"], "strokes": [rows[i] for i in range(len(rows))]}
    if strokes:
        raise ValueError("Grease Pencil stroke without a keyframe")
    return result


def _welcome(state):
    result = state.copy()
    for topic, value in state.items():
        # A local snapshot (used by offline drivers) is already nested.
        if topic.startswith("pencil/") and not any(
                k.startswith("f:") and isinstance(v, dict) and "strokes" in v for k, v in value.items()):
            result[topic] = _drawing(value)
    return result


def _stroke_identity(row):
    # Geometry blocks are immutable strings in both modern and legacy rows.
    if isinstance(row, dict):
        return row.get("points")
    if isinstance(row, list) and len(row) == 4:
        return row[2]
    return row


def stroke_indices(old, new):
    """Map new strokes to surviving old ones, keeping selection local."""
    positions = {}
    for i in reversed(range(len(old))):
        positions.setdefault(_stroke_identity(old[i]), []).append(i)
    indices = []
    for row in new:
        candidates = positions.get(_stroke_identity(row))
        indices.append(candidates.pop() if candidates else None)
    # A point edit changes the packed geometry. Retain the old index unless
    # another stroke has already claimed it by exact geometry.
    used = set(indices)
    for i, index in enumerate(indices):
        if index is None and i < len(old) and i not in used:
            indices[i] = i
    return indices


def _erase_strokes(original, left, right):
    """Combine exact ordered deletions with a second deletion or pure append.

    A complete clear, duplicated source geometry, reorder, partial stroke
    edit or missing common anchor remains a conflict. Never use positional
    selection fallbacks to infer identity after erasure.
    """
    if not left or not right:
        return None
    positions = {}
    for i, row in enumerate(original):
        key = _stroke_identity(row)
        if not isinstance(key, str) or key in positions:
            return None
        positions[key] = i
    keep = set(range(len(original)))
    tail = []
    for rows in (left, right):
        if len(rows) >= len(original):
            if rows[:len(original)] != original:
                return None
            tail = rows[len(original):]
            for row in tail:
                key = _stroke_identity(row)
                if not isinstance(key, str) or key in positions:
                    return None
            continue
        indices = []
        for row in rows:
            key = _stroke_identity(row)
            i = positions.get(key) if isinstance(key, str) else None
            if i is None or original[i] != row or (indices and i <= indices[-1]):
                return None
            indices.append(i)
        keep.intersection_update(indices)
    if not keep:
        return None
    return [row for i, row in enumerate(original) if i in keep] + tail


def merge_drawing(base, local, remote, conflicts, topic):
    if not all(isinstance(d, dict) and isinstance(d.get("strokes"), list)
               for d in (local, remote)):
        return None
    if local.get("type") != remote.get("type"):
        return None
    if base is MISSING:
        original = []
    elif (isinstance(base, dict) and isinstance(base.get("strokes"), list)
          and base.get("type") == local.get("type")):
        original = base["strokes"]
    else:
        return None
    left, right = local["strokes"], remote["strokes"]
    n = len(original)
    if len(left) < n or len(right) < n:
        rows = _erase_strokes(original, left, right)
        return None if rows is None else {**remote, "strokes": rows}
    for rows in (left, right):
        if rows[:n] != original and any(
                src is not None and src != i for i, src in enumerate(stroke_indices(original, rows))):
            return None
    result = right.copy()
    for i, old in enumerate(original):
        if left[i] == old or left[i] == right[i]:
            continue
        if right[i] != old:
            conflicts.add(topic)
        else:
            result[i] = left[i]
    if left[n:] != right[n:]:
        result.extend(left[n:])
    return {**remote, "strokes": result}


def merge_levels(total, before, left, right):
    """Reconcile display levels only. Other options can change the surface."""
    keys = ("levels", "render_levels", "sculpt_levels")
    settings = (before, left, right)
    if (type(total) is not int or total < 0
            or not all(isinstance(s, dict) for s in settings)
            or not before.keys() == left.keys() == right.keys()
            or any(not before[k] == left[k] == right[k] for k in before if k not in keys)
            or any(type(s.get(k)) is not int or not 0 <= s[k] <= total
                   for s in settings for k in keys)):
        return None, True
    result = right.copy()
    collision = False
    for key in keys:
        if left[key] == before[key] or left[key] == right[key]:
            continue
        if right[key] != before[key]:
            collision = True
        else:
            result[key] = left[key]
    return result, collision


def merge(topic, base, local, remote, conflicts, geometry, *, allow_topology=True):
    if local == base or local == remote:
        return remote
    if remote == base:
        return local
    if topic.startswith("skin/") and geometry is not None:
        from . import editweights
        result, collision = editweights.merge(base, local, remote)
        if collision:
            conflicts.add(topic)
        return result
    # Deletion vs edit, concurrent creations and connectivity changes cannot
    # be composed field by field. The first accepted version stays visible.
    is_mesh = topic.startswith(("mesh/", "multires/"))
    structural = ("topology", "shape_layout", "cage") if is_mesh else {
        "compositor": ("layout",), "group": ("layout",), "notes": ("count",), "object": ("kind",),
        "texture": ("layout",), "skin": ("layout", "groups"), "rig": ("rest",),
        "lattice": ("layout",), "curve": ("layout",), "font": ("layout",), "pencil": ("layout", "tree"),
    }.get(topic.partition("/")[0], ())
    if (base is None or local is None or remote is None or
            any(base.get(k) != local.get(k) or base.get(k) != remote.get(k)
                for k in structural)):
        if (allow_topology and geometry is not None and topic.startswith("mesh/")
                and all(v and not v.get("shape_layout") and isinstance(v.get("topology"), dict)
                        for v in (base, local, remote))):
            from . import topomerge
            combined = topomerge.merge(base, local, remote)
            if combined is not None:
                return combined
        conflicts.add(topic)
        return remote
    if topic.startswith("texture/") and geometry is not None:
        from . import textures
        result, collision = textures.merge_paint(base, local, remote)
        if collision:
            conflicts.add(topic)
        return result
    merged = remote.copy()
    new_layer = False
    for key in local.keys() | base.keys():
        original = base.get(key, MISSING)
        ours = local.get(key, MISSING)
        theirs = remote.get(key, MISSING)
        if ours == original or ours == theirs:
            continue
        if original != theirs:
            if topic.startswith("rig/") and key == "collections" and geometry is not None:
                from . import rig
                groups = rig.merge_collections(original, ours, theirs, base.get("rest"))
                if groups is not None:
                    merged[key] = groups
                    continue
            if topic.startswith("multires/") and key == "settings":
                layout = base.get("topology")
                total = layout[1] if isinstance(layout, list) and len(layout) == 3 else None
                levels, collision = merge_levels(total, original, ours, theirs)
                if collision:
                    conflicts.add(topic)
                if levels is not None:
                    merged[key] = levels
                continue
            lattice_point = topic.startswith("lattice/") and key.startswith("p:")
            object_vector = (topic.startswith("object/") and key in ("location", "scale")
                             and all(base.get(k) == local.get(k) == remote.get(k)
                                     for k in ("parent", "inverse", "rotation_mode")))
            if ((lattice_point or object_vector)
                    and all(isinstance(v, list) and len(v) == (4 if lattice_point else 3) and
                            all(type(n) in (float, int) for n in v)
                            for v in (original, ours, theirs))):
                axes = theirs.copy()
                for i, value in enumerate(ours):
                    if value == original[i] or value == theirs[i]:
                        continue
                    if theirs[i] != original[i]:
                        conflicts.add(topic)
                    else:
                        axes[i] = value
                merged[key] = axes
                continue
            if topic.startswith("pencil/") and key.startswith("f:"):
                drawing = merge_drawing(original, ours, theirs, conflicts, topic)
                if drawing is not None:
                    merged[key] = drawing
                    continue
            if (topic.startswith("mesh/") and key.startswith("a:") and geometry is not None
                    and all(isinstance(v, list) or v is MISSING for v in (original, ours, theirs))):
                layers = [None if v is MISSING else v for v in (original, ours, theirs)]
                value, collision = geometry.merge_attribute(key, *layers, base["topology"]["counts"])
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
                if collision:
                    conflicts.add(topic)
                continue
            if (is_mesh and geometry.is_position(key) and
                    all(isinstance(v, str) for v in (original, ours, theirs))):
                merged[key], collision = geometry.merge_positions(original, ours, theirs)
                if collision:
                    conflicts.add(topic)
                continue
            conflicts.add(topic)
            continue
        if ours is MISSING:
            merged.pop(key, None)
        else:
            merged[key] = ours
            if (topic.startswith("mesh/") and key.startswith("a:") and
                    (not isinstance(original, list) or not isinstance(ours, list)
                     or original[:2] != ours[:2])):
                new_layer = True
    if new_layer and geometry is not None and not geometry.valid_layer_layout(merged):
        # Both artists can legally create their eighth UV map. Do not send
        # a ninth map or apply just half a rename. Preserve other edits and
        # let the regular conflict path retain the artist's original layers.
        conflicts.add(topic)
        merged = {k: v for k, v in merged.items() if not k.startswith("a:")}
        merged.update((k, v) for k, v in remote.items() if k.startswith("a:"))
    if topic.startswith("compositor/") and geometry is not None:
        from . import compositor
        if not compositor.valid_merge(merged):
            conflicts.add(topic)
            return remote
    return merged


class Replica:
    def __init__(self, welcome, geometry):
        self.client = welcome["client"]
        self.revision = welcome["revision"]
        self.server = _welcome(welcome["state"])
        for key in self.server:
            if key.startswith(("mesh/", "skin/")):
                self.server[key] = layerwire.expand(self.server[key], geometry, skin=key.startswith("skin/"))
        self.wanted = self.server.copy()
        self.geometry = geometry
        self.seq = 0
        self.waiting = None
        self.submitted = self.sent_state = None
        self.conflicts = set()
        self.pending = set()
        self.recovery = {}

    def reconcile(self, key, base, local, remote, before=None):
        if key.startswith("skin/"):
            conflicts = set()
            result = merge(key, base, local, remote, conflicts, self.geometry)
            if conflicts:
                self.conflicts.update(conflicts)
                if local and local != result:
                    self.recovery.setdefault(key, local)
            return result
        if not key.startswith("mesh/"):
            return merge(key, base, local, remote, self.conflicts, self.geometry)
        if local == base or local == remote:
            return remote
        if remote == base:
            return local
        # A remapped vertex order may also need external weights or Multires
        # grids. Never guess how to reindex those separate channels.
        def protected(state):
            return any(topic.startswith("object/") and fields.get("kind") == "MESH"
                       and fields.get("data") == key[5:]
                       and ("skin/" + topic[7:] in state or "multires/" + topic[7:] in state)
                       for topic, fields in state.items())

        changed = (base and local and remote and
                   (base.get("topology") != local.get("topology")
                    or base.get("topology") != remote.get("topology")))
        safe = not changed or not any(protected(s) for s in (self.server, self.wanted, before or {}))
        conflicts = set()
        result = merge(key, base, local, remote, conflicts, self.geometry, allow_topology=safe)
        if conflicts:
            self.conflicts.update(conflicts)
            if local and local != result:
                self.recovery.setdefault(key, local)
        return result

    def structures(self, before, local, remote, affected, candidates):
        """Resolve related mesh, weights and displacement data before field merges."""
        result = {}
        snapshots = (before, local, remote)
        # Renaming or replacing the data-block moves the mesh topic while
        # skin and grids keep their owner-based names. A simultaneous edit
        # of that owner's old geometry cannot be replayed independently.
        for obj in candidates:
            if not obj.startswith("object/") or before.get(obj, {}).get("kind") != "MESH":
                continue
            refs = [s.get(obj, {}).get("data") for s in snapshots]
            if refs[1] == refs[2] or not refs[0]:
                continue
            owner = obj[7:]
            topics = {"mesh/" + name for name in refs if name}
            topics.update("slots/" + name for name in refs if name)
            topics.update(("skin/" + owner, "multires/" + owner))
            if topics.isdisjoint(affected) and obj not in affected:
                continue
            if any(not any(s.get(k) != before.get(k) for k in topics) and ref == refs[0]
                   for ref, s in zip(refs[1:], snapshots[1:])):
                continue
            current = "mesh/" + (refs[1] or refs[0])
            self.conflicts.add(current)
            for k in (current, "skin/" + owner, "multires/" + owner):
                if k in local:
                    self.recovery.setdefault(k, local[k])
            result.update({k: remote.get(k) for k in topics if any(k in s for s in snapshots)})
            result[obj] = remote.get(obj)
            if refs[2] and all(obj in s for s in snapshots):
                values = merge(obj, before[obj], local[obj], remote[obj], self.conflicts, self.geometry)
                result[obj] = {**values, "data": refs[2]}
        for key in candidates:
            if not key.startswith("mesh/") or key in result:
                continue
            versions = tuple(s.get(key) for s in snapshots)
            if (not all(versions[1:]) or (versions[0] and
                    versions[0].get("topology") == versions[1].get("topology") == versions[2].get("topology"))):
                continue
            owners = [{k[7:] for k, v in state.items() if k.startswith("object/") and
                       v.get("kind") == "MESH" and v.get("data") == key[5:]} for state in snapshots]
            # Both peers can rename the same mesh to the same new name. The
            # mesh topic then has no base, but its owner-based weights and
            # grids still do. Recover the ancestor only for a unique owner
            # whose old mesh disappeared from both branches.
            origin = key
            if not versions[0] and len(owners[1]) == 1 and owners[1] == owners[2]:
                obj = "object/" + next(iter(owners[1]))
                old = before.get(obj, {})
                if old.get("kind") == "MESH" and old.get("data"):
                    prior = "mesh/" + old["data"]
                    if (prior in before and prior not in local and prior not in remote and
                            not any(k != obj and k.startswith("object/") and v.get("kind") == "MESH"
                                    and v.get("data") == old["data"] for k, v in before.items())):
                        origin = prior
                        owners[0] = owners[1]
            names = set.union(*owners)
            topics = {key}
            for owner in names:
                for kind in ("skin/", "multires/"):
                    if any(kind + owner in s for s in snapshots):
                        topics.add(kind + owner)
            if ((len(topics) == 1 and not any(v and v.get("shape_layout") for v in versions))
                    or topics.isdisjoint(affected)):
                continue
            bundles = [{k: s[k] for k in topics if k in s} for s in snapshots]
            base, ours, theirs = bundles
            if origin != key:
                base[key] = before[origin]
            if ours == base or ours == theirs:
                final = theirs
            elif theirs == base:
                final = ours
            else:
                final = None
                if (key in base and self.geometry is not None and owners[0] == owners[1] == owners[2]
                        and len(names) <= 1):
                    from . import topobundle
                    final = topobundle.merge(key, bundles)
                if final is None:
                    self.conflicts.add(key)
                    for k, value in ours.items():
                        self.recovery.setdefault(k, value)
                    final = theirs
            result.update({k: final.get(k) for k in topics})
        return result

    def _integrate(self, before, affected):
        grouped = self.structures(before, self.wanted, self.server, affected, affected | self.pending)
        changed = set()
        for key in affected | grouped.keys():
            local, remote = self.wanted.get(key), self.server.get(key)
            final = (grouped[key] if key in grouped else
                     self.reconcile(key, before.get(key), local, remote, before))
            if final != local:
                changed.add(key)
                if final is None:
                    self.wanted.pop(key, None)
                else:
                    self.wanted[key] = final
            if final != remote:
                self.pending.add(key)
            else:
                self.pending.discard(key)
        return changed

    def observe(self, previous, current):
        # Blender may normalize values or lack a referenced data-block.
        # Publish only fields that actually changed in the local scene.
        patch = difference(previous, current)
        for key in patch["changes"]:
            if key not in self.wanted:
                patch["changes"][key] = current[key]
        # Drop orphaned data from the in-memory room. Only object removals
        # unlink anything in Blender, and the original data remains recoverable.
        patch["drop"] = [t for t in patch["drop"] if t in self.wanted]
        if any(patch.values()):
            self.pending.update(patch["changes"])
            self.pending.update(patch["remove"])
            self.pending.update(patch["drop"])
            self.wanted = updated(self.wanted, patch)

    def outgoing(self):
        if self.waiting is not None or not self.pending:
            return None
        before = {k: _flat(k, self.server[k]) for k in self.pending if k in self.server}
        after = {k: _flat(k, self.wanted[k]) for k in self.pending if k in self.wanted}
        for key in self.pending:
            if not key.startswith(("mesh/", "skin/")):
                continue
            skin = key.startswith("skin/")
            old, new = before.get(key, {}), after.get(key, {})
            names = {k for k in old.keys() | new.keys()
                     if k.startswith("group/" if skin else "a:") and old.get(k) != new.get(k)}
            if key in before:
                before[key] = layerwire.flatten(old, names, self.geometry, key.startswith("skin/"))
            if key in after:
                after[key] = layerwire.flatten(new, names, self.geometry, key.startswith("skin/"))
        patch = difference(before, after)
        if not any(patch.values()):
            self.pending.clear()
            return None
        self.seq += 1
        self.waiting = self.seq
        self.submitted = dict(type="patch", seq=self.seq, base=self.revision, **patch)
        # observe() replaces dictionaries on change. Retain the immutable
        # values actually transmitted even if more edits arrive before ACK.
        self.sent_state = {k: self.wanted.get(k)
                           for k in patch["changes"].keys() | patch["remove"].keys() | set(patch["drop"])}
        return self.submitted

    def _accept(self, seq, revision):
        if (self.submitted is None or seq != self.waiting or revision != self.revision + 1
                or self.submitted["base"] != self.revision):
            raise ValueError("Unexpected compact acknowledgement")
        self.server = self.server.copy()
        for topic, value in self.sent_state.items():
            if value is None:
                self.server.pop(topic, None)
            else:
                self.server[topic] = value
            if self.wanted.get(topic) == value:
                self.pending.discard(topic)
        self.revision = revision
        self.waiting = self.submitted = self.sent_state = None

    def resume(self, welcome):
        """Reconcile a fresh snapshot with local edits made during an outage."""
        fresh = Replica(welcome, self.geometry)
        receipt = welcome.get("receipt")
        if self.waiting is not None and receipt == [self.waiting, self.revision + 1]:
            self._accept(*receipt)
        if fresh.revision < self.revision:
            raise ValueError("Room revision went backwards")
        before, self.server = self.server, fresh.server
        self.client, self.revision = fresh.client, fresh.revision
        self.waiting = self.submitted = self.sent_state = None
        self.pending.clear()
        return self._integrate(before, before.keys() | self.wanted.keys() | self.server.keys())

    def receive(self, message):
        if message["type"] == "ack":
            self._accept(message["seq"], message["revision"])
            return set()
        if message["type"] == "retry":
            if message["seq"] != self.waiting or message["revision"] != self.revision:
                raise ValueError("Unexpected retry")
            self.waiting = self.submitted = self.sent_state = None
            return set()
        if message["type"] != "patch" or message["revision"] != self.revision + 1:
            raise ValueError("Revision gap. Rejoin to resynchronize.")
        before = self.server
        affected = message["changes"].keys() | message["remove"].keys() | set(message["drop"])
        drawings = [k for k in affected if k.startswith("pencil/")]
        meshes = {}
        for key in affected:
            if key.startswith(("mesh/", "skin/")) and key not in message["drop"]:
                skin = key.startswith("skin/")
                names = layerwire.layers(message["changes"].get(key, {}), skin)
                names.update(layerwire.layers(message["remove"].get(key, ()), skin))
                if names:
                    meshes[key] = names
        wire = before.copy() if drawings or meshes else before
        for key, names in meshes.items():
            if key in before:
                wire[key] = layerwire.flatten(before[key], names, self.geometry, key.startswith("skin/"))
        for key in drawings:
            if key in before:
                wire[key] = _flat(key, before[key])
        accepted = updated(wire, message)
        for key in drawings:
            if key in accepted:
                accepted[key] = _drawing(accepted[key])
        for key in meshes:
            if key in accepted:
                accepted[key] = layerwire.expand(accepted[key], self.geometry, meshes[key], key.startswith("skin/"))
        self.server = accepted
        self.revision += 1
        if message["client"] == self.client:
            if self.waiting != message["seq"]:
                raise ValueError("Unexpected acknowledgement")
            self.waiting = self.submitted = self.sent_state = None
            for key in affected:
                if self.wanted.get(key) == self.server.get(key):
                    self.pending.discard(key)
            return set()
        return self._integrate(before, affected)
