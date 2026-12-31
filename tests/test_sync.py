# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulate reordered editing and acknowledgments with no Blender installation."""

import unittest

from blend_together import sync


class ReplicaTests(unittest.TestCase):
    def setUp(self):
        self.initial = {"material/Stone": {"color": "white", "rough": 1}}
        self.rep = sync.Replica(dict(client="me", revision=7, state=self.initial), None)

    def test_axis_merge_with_shared_reference_frame(self):
        base = {"location": [0, 0, 0], "parent": "root"}
        left = dict(base, location=[1, 2, 0])
        right = dict(base, location=[4, 0, 3])
        conflicts = set()
        result = sync.merge("object/Cube", base, left, right, conflicts, None)
        self.assertEqual(result["location"], [4, 2, 3])
        self.assertEqual(conflicts, {"object/Cube"})
        renamed = dict(right, parent="new")
        self.assertEqual(sync.merge("object/Cube", base, left, renamed, set(), None), renamed)

    def test_notes_lines_and_structural_collision(self):
        base = {"count": 2, "0": "a", "1": "b"}
        left, right = {**base, "0": "c"}, {**base, "1": "d"}
        conflicts = set()
        result = sync.merge("notes/Notes", base, left, right, conflicts, None)
        self.assertEqual(result, {"count": 2, "0": "c", "1": "d"})
        self.assertFalse(conflicts)
        shortened = {"count": 1, "0": "a"}
        self.assertEqual(sync.merge("notes/Notes", base, shortened, right, conflicts, None), right)
        self.assertEqual(conflicts, {"notes/Notes"})

    def test_offline_changes_and_lost_ack(self):
        first = {"material/Stone": {"color": "blue", "rough": 1}}
        last = {"material/Stone": {"color": "red", "rough": 1}}
        self.rep.observe(self.initial, first)
        sent = self.rep.outgoing()
        self.rep.observe(first, last)
        fresh = {"material/Stone": {"color": "blue", "rough": 0.25}}
        changed = self.rep.resume(dict(client="new", revision=9, state=fresh, receipt=[sent["seq"], 8]))
        self.assertEqual(changed, {"material/Stone"})
        self.assertFalse(self.rep.conflicts)
        self.assertEqual(self.rep.wanted["material/Stone"], {"color": "red", "rough": 0.25})
        retry = self.rep.outgoing()
        self.assertEqual(retry["changes"], {"material/Stone": {"color": "red"}})
        self.rep.receive(dict(type="ack", seq=retry["seq"], revision=10))
        self.assertEqual(self.rep.server, self.rep.wanted)
        self.assertFalse(self.rep.pending)

    def test_disconnect_before_delivery_and_reject_invalid_acks(self):
        self.rep.observe(self.initial, {})
        packet = self.rep.outgoing()
        with self.assertRaises(ValueError):
            self.rep.receive(dict(type="ack", seq=packet["seq"]+1, revision=8))
        with self.assertRaises(ValueError):
            self.rep.resume(dict(client="new", revision=6, state={}))
        self.rep.resume(dict(client="new", revision=7, state=self.initial))
        retry = self.rep.outgoing()
        self.assertEqual(retry["drop"], ["material/Stone"])
        self.rep.receive(dict(type="ack", seq=retry["seq"], revision=8))
        self.assertEqual(self.rep.server, {})

    def test_roundtrip(self):
        for state in ({}, {"a": {}}, {"material/Stone": {"a": None}}, self.initial):
            self.assertEqual(sync.updated(self.initial, sync.difference(self.initial, state)), state)

    def test_rebase(self):
        local = {"material/Stone": {"color": "blue", "rough": 1}}
        self.rep.observe(self.initial, local)
        attempt = self.rep.outgoing()
        self.assertEqual(attempt["base"], 7)
        self.assertIsNone(self.rep.outgoing())
        self.rep.receive(dict(type="patch", client="other", revision=8, seq=4,
                              changes={"material/Stone": {"rough": 0.3}}, remove={}, drop=[]))
        self.rep.receive(dict(type="retry", seq=attempt["seq"], revision=8))
        retry = self.rep.outgoing()
        self.assertEqual(retry["base"], 8)
        self.assertEqual(retry["changes"], {"material/Stone": {"color": "blue"}})
        self.assertEqual(self.rep.wanted["material/Stone"], {"color": "blue", "rough": 0.3})
        self.assertFalse(self.rep.conflicts)

    def test_edit_while_waiting(self):
        first = {"material/Stone": {"color": "red"}}
        second = {"material/Stone": {"color": "orange"}}
        self.rep.observe(self.initial, first)
        sent = self.rep.outgoing()
        self.rep.observe(first, second)
        self.rep.receive(dict(sent, revision=8, client="me"))
        self.assertEqual(self.rep.server, first)
        self.assertEqual(self.rep.outgoing()["changes"], second)

    def test_same_field(self):
        self.rep.observe(self.initial, {"material/Stone": {"color": "red", "rough": 0}})
        changed = self.rep.receive(dict(type="patch", client="other", revision=8, seq=4,
                                       changes={"material/Stone": {"color": "blue"}}, remove={}, drop=[]))
        self.assertEqual(changed, {"material/Stone"})
        self.assertEqual(self.rep.conflicts, changed)
        self.assertEqual(self.rep.wanted["material/Stone"], {"color": "blue", "rough": 0})

    def test_topology_is_atomic(self):
        old = {"topology": 1, "x": 1}
        new = {"topology": 2, "x": 2}
        conflicts = set()
        result = sync.merge("mesh/Stone", old, dict(old, x=3), new, conflicts, None)
        self.assertEqual(result, new)
        self.assertEqual(conflicts, {"mesh/Stone"})

    def test_cancel_during_inflight_move(self):
        first = {"material/Stone": {"color": "preview", "rough": 1}}
        self.rep.observe(self.initial, first)
        sent = self.rep.outgoing()
        self.rep.observe(first, self.initial)
        self.assertIsNone(self.rep.outgoing())
        self.rep.receive(dict(sent, revision=8, client="me"))
        restore = self.rep.outgoing()
        self.assertEqual(restore["changes"], {"material/Stone": {"color": "white"}})
        self.rep.receive(dict(restore, revision=9, client="me"))
        self.assertFalse(self.rep.pending)
        self.assertIsNone(self.rep.outgoing())
        self.assertEqual(self.rep.server, self.initial)

    def test_dropped_topic_is_retired_and_can_return(self):
        self.rep.observe(self.initial, {})
        delete = self.rep.outgoing()
        self.assertEqual(delete["drop"], ["material/Stone"])
        self.rep.receive(dict(delete, revision=8, client="me"))
        self.assertFalse(self.rep.pending)
        self.rep.observe({}, self.initial)
        self.assertEqual(self.rep.outgoing()["changes"], self.initial)

    def test_topology_change_beats_concurrent_point(self):
        for topic in ("lattice/Cage", "curve/Path", "font/Title"):
            original = {"layout": [2, 2, 2], "p:1": 0}
            changed = {"layout": [3, 2, 2], "p:1": 1}
            conflicts = set()
            self.assertEqual(sync.merge(topic, original, {**original, "p:1": 2},
                                        changed, conflicts, None), changed)
            self.assertEqual(conflicts, {topic})

    def test_new_grease_pencil_keyframe_append_race(self):
        base = {"layout": ["Ink"]}
        key = "f:0:1"
        left = {**base, key: {"type": "KEYFRAME", "strokes": ["mine"]}}
        right = {**base, key: {"type": "KEYFRAME", "strokes": ["theirs"]}}
        conflicts = set()
        result = sync.merge("pencil/Board", base, left, right, conflicts, None)
        self.assertEqual(result[key]["strokes"], ["theirs", "mine"])
        self.assertFalse(conflicts)
        self.assertEqual(right[key]["strokes"], ["theirs"])

    def test_grease_pencil_erase_cannot_resurrect_strokes(self):
        base = {"layout": ["Ink"], "f:0:1": {"type": "KEYFRAME", "strokes": ["old"]}}
        local = {**base, "f:0:1": {"type": "KEYFRAME", "strokes": ["old", "new"]}}
        for remote in ({"layout": ["Ink"]}, {"layout": []},
                       {**base, "f:0:1": {"type": "KEYFRAME", "strokes": []}}):
            conflicts = set()
            self.assertEqual(sync.merge("pencil/A", base, local, remote, conflicts, None), remote)
            self.assertEqual(conflicts, {"pencil/A"})

    def test_gap(self):
        with self.assertRaises(ValueError):
            self.rep.receive(dict(type="patch", revision=10))
