# SPDX-License-Identifier: GPL-3.0-or-later
"""Optimistic replication. No Blender imports: exercise races with plain Python.

server is the last acknowledged state. wanted includes unpublished local edits.
A patch in flight is never assumed to have succeeded. Each incoming revision
is folded into both copies before retrying against the new head.
"""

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


def merge_drawing(base, local, remote):
    # Existing strokes keep their positions in the list. Only treat a new
    # tail as an append if both peers retained the complete original prefix.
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
    if left[:n] != original or right[:n] != original:
        return None
    return {**remote, "strokes": right + left[n:]}


def merge(topic, base, local, remote, conflicts, geometry):
    if local == base or local == remote:
        return remote
    if remote == base:
        return local
    # Deletion vs edit, concurrent creations and connectivity changes cannot
    # be composed field by field. The first accepted version stays visible.
    is_mesh = topic.startswith(("mesh/", "multires/"))
    structural = ("topology",) if is_mesh else {
        "texture": ("layout",), "skin": ("layout", "groups"), "rig": ("rest",),
        "lattice": ("layout",), "curve": ("layout",), "font": ("layout",), "pencil": ("layout",),
    }.get(topic.partition("/")[0], ())
    if (base is None or local is None or remote is None or
            any(base.get(k) != local.get(k) or base.get(k) != remote.get(k)
                for k in structural)):
        conflicts.add(topic)
        return remote
    merged = remote.copy()
    for key in local.keys() | base.keys():
        original = base.get(key, MISSING)
        ours = local.get(key, MISSING)
        theirs = remote.get(key, MISSING)
        if ours == original or ours == theirs:
            continue
        if original != theirs:
            if topic.startswith("pencil/") and key.startswith("f:"):
                drawing = merge_drawing(original, ours, theirs)
                if drawing is not None:
                    merged[key] = drawing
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
    return merged


class Replica:
    def __init__(self, welcome, geometry):
        self.client = welcome["client"]
        self.revision = welcome["revision"]
        self.server = welcome["state"]
        self.wanted = self.server.copy()
        self.geometry = geometry
        self.seq = 0
        self.waiting = None
        self.conflicts = set()
        self.pending = set()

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
        patch = difference({k: self.server[k] for k in self.pending if k in self.server},
                           {k: self.wanted[k] for k in self.pending if k in self.wanted})
        if not any(patch.values()):
            self.pending.clear()
            return None
        self.seq += 1
        self.waiting = self.seq
        return dict(type="patch", seq=self.seq, base=self.revision, **patch)

    def receive(self, message):
        if message["type"] == "retry":
            if message["seq"] != self.waiting or message["revision"] != self.revision:
                raise ValueError("Unexpected retry")
            self.waiting = None
            return set()
        if message["type"] != "patch" or message["revision"] != self.revision + 1:
            raise ValueError("Revision gap. Rejoin to resynchronize.")
        before = self.server
        self.server = updated(before, message)
        self.revision += 1
        affected = message["changes"].keys() | message["remove"].keys() | set(message["drop"])
        if message["client"] == self.client:
            if self.waiting != message["seq"]:
                raise ValueError("Unexpected acknowledgement")
            self.waiting = None
            for key in affected:
                if self.wanted.get(key) == self.server.get(key):
                    self.pending.discard(key)
            return set()
        changed = set()
        for key in affected:
            local = self.wanted.get(key)
            final = merge(key, before.get(key), local, self.server.get(key),
                          self.conflicts, self.geometry)
            if final != local:
                changed.add(key)
                if final is None:
                    self.wanted.pop(key, None)
                else:
                    self.wanted[key] = final
        return changed
