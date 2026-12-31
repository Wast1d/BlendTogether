# SPDX-License-Identifier: GPL-3.0-or-later
"""Run with blender -b --factory-startup --offline-mode --python-exit-code 1 --python tests/bench_ink.py."""
import json
from pathlib import Path
from statistics import median
import sys
import time
from types import SimpleNamespace
import bpy
import numpy as np

assert bpy.app.background and not bpy.data.filepath and not bpy.app.online_access
assert bpy.app.version >= (4, 3, 0), "Benchmark requires modern Grease Pencil"

BASELINE = "--" in sys.argv and sys.argv[-2] == "--baseline"
GROUPED = "--" in sys.argv and "--grouped" in sys.argv[sys.argv.index("--") + 1:]
ROOT = Path(sys.argv[-1]).resolve() if BASELINE else Path(__file__).resolve().parents[1]
assert (ROOT / "blend_together" / "scene.py").is_file()
sys.path.insert(0, str(ROOT))
from blend_together import pencil, mesh, scene, session, sync, wire

TOPIC = 'pencil/Ink'
CLOCK = time.perf_counter_ns
WIDTH = 100
REPEATS = 5


def fill(d, strokes, count, offset):
    d.add_strokes([WIDTH] * count)
    i = np.arange(strokes*WIDTH, dtype='f4') + offset*WIDTH
    angle = i * np.float32(0.03125)
    coords = np.column_stack((i%WIDTH*0.01, np.sin(angle), np.cos(angle)))
    d.attributes['position'].data.foreach_set('vector', coords.ravel())
    for name, values in [('radius', 0.02 + np.sin(angle)*0.01), ('opacity', 0.65 + np.cos(angle)*0.25)]:
        attr = d.attributes.get(name) or d.attributes.new(name,'FLOAT','POINT')
        attr.data.foreach_set('value', values)
    d.tag_positions_changed()


def receiver(baseline):
    # No socket or host. The only connected scene object is the receiver.
    s = session.Session.__new__(session.Session)
    s.adapter = scene.Scene(bpy.context.scene)
    s.last_frame = bpy.context.scene.frame_current_final
    s.link = SimpleNamespace(pending=True)
    s.interval = 0.04
    s.awaiting_seed = False
    s.reconnecting = 0
    s.failed_cages = {}
    s.next_capture = 0
    s.next_full = float('inf')
    s.deferred = {}
    s.observed = s.adapter.capture({}, full=True)
    assert s.observed[TOPIC] == baseline
    s.replica = sync.Replica(dict(client='receiver', revision=1, state=s.observed), mesh)
    return s


def packet(before, after):
    sender = sync.Replica(dict(client='sender', revision=1, state={TOPIC:before}), mesh)
    sender.observe({TOPIC:before}, {TOPIC:after})
    out = sender.outgoing()
    change = out['changes'][TOPIC]
    assert len(change) == 1 and not out['remove'] and not out['drop']
    return wire.encode(out)


def benchmark(total, frames, op):
    source = pencil.blocks().new("Source")
    target = pencil.blocks().new('Ink')
    obj = bpy.data.objects.new('Ink', target)
    bpy.context.scene.collection.objects.link(obj)
    if GROUPED:
        root = source.layer_groups.new("Page")
        inner = source.layer_groups.new("Panel", parent_group=root)
        guide = source.layers.new("Guide", layer_group=root)
        layer = source.layers.new("Lines", layer_group=inner)
        if bpy.app.version >= (5, 2, 0):
            layer.mask_layers.add(guide).invert = True
            layer.use_masks = True
    else:
        layer = source.layers.new('Lines')
    stroke_count = total//frames
    for j in range(frames):
        fill(layer.frames.new(j+1).drawing, stroke_count, stroke_count, j*stroke_count)
    d = layer.frames[0].drawing
    baseline = pencil.capture(source)
    if op == 'edit':
        d.strokes[0].points[0].position=(3.25, 4.5, 2.0)
        d.tag_positions_changed()
    elif op == 'append':
        fill(d, stroke_count+1, 1, 0)
    else:
        layer.opacity=0.75
    samples = []
    orig_apply = pencil.apply
    orig_unpack = mesh._unpack
    marks = []

    def hook(*args, **kwargs):
        marks.append(CLOCK())
        orig_apply(*args, **kwargs)
        marks.append(CLOCK())

    def unpack(*args, **kwargs):
        nonlocal decoded
        decoded += 1
        return orig_unpack(*args, **kwargs)

    for i in range(REPEATS+1):
        pencil.apply(target, baseline)
        bpy.context.view_layer.update()
        s = receiver(baseline)
        marks.clear()
        a = CLOCK()
        edited = pencil.capture(source, baseline)
        b = CLOCK()
        raw = packet(baseline, edited)
        c = CLOCK()
        msg = json.loads(raw[4:])
        msg.update(client='sender', revision=2)
        if not i:
            decoded = 0
            mesh._unpack = unpack
        pencil.apply = hook
        try:
            s.process([msg], time.monotonic(), force=False)
            e = CLOCK()
        finally:
            pencil.apply = orig_apply
            mesh._unpack = orig_unpack
        assert not s.adapter.failures and not s.replica.pending, (s.adapter.failures, s.replica.pending)
        assert s.observed[TOPIC] == edited
        assert len(marks) == 2
        if i:
            samples.append((b-a, c-b, marks[1]-marks[0], e-c))
    results = dict(zip(['capture_ms','encode_ms','apply_ms','receiver_ms'],
                       [round(median(seq)/1e6, 3) for seq in zip(*samples)]))
    data = dict(grouped=GROUPED, strokes=total, frames=frames, action=op, wire_bytes=len(raw), decompressions=decoded, **results)
    print("AUDIT", json.dumps(data), flush=True)
    bpy.data.objects.remove(obj, do_unlink=True)
    pencil.blocks().remove(target)
    pencil.blocks().remove(source)
    # The appended row may already exist in another frame in this fixture.
    if not BASELINE:
        assert decoded <= (0 if op == 'layer' else 1)
        assert len(raw) < 4000


print("Background", bpy.app.version, WIDTH, "points per stroke", REPEATS, "samples after warm-up")
for count, frames in [(1, 1), (100, 1), (1000, 1), (1000, 10)]:
    for action in ('edit', 'append') + (('layer',) if frames > 1 else ()):
        benchmark(count, frames, action)
