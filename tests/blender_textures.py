# SPDX-License-Identifier: GPL-3.0-or-later
"""Run only with -b --factory-startup. Uses a disposable project inside the checkout."""

from base64 import b64encode
import json
from pathlib import Path
from unittest.mock import patch
import sys
import tempfile
import zlib

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blend_together import mesh, textures, sync


def generated(name, floating=False, color=None):
    image = bpy.data.images.new(name, width=259, height=133, float_buffer=floating, alpha=True)
    if color:
        image.colorspace_settings.name = color
    data = np.random.default_rng(42).random(len(image.pixels), dtype=np.float32)
    if floating:
        # Transparent HDR pixels with negative and above-white components.
        data.reshape(-1, 4)[:, :3] = data.reshape(-1, 4)[:, :3] * 4 - 1
    image.pixels.foreach_set(data)
    image.update()
    return image


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def rejects(name, state):
    try:
        textures.apply(name, state)
    except ValueError:
        return
    raise AssertionError("Invalid image was accepted")


def test_file_transfer(folder):
    source = generated("Source")
    source.pack()
    path = folder / "private-original.png"
    path.write_bytes(source.packed_file.data)
    original = bpy.data.images.load(str(path))
    name = original.name
    node = bpy.context.object.active_material.node_tree.nodes.new("ShaderNodeTexImage")
    node.image = original
    initial = textures.capture(original)
    assert str(path) not in json.dumps(initial) and "private-original" not in json.dumps(initial)
    assert textures.capture(source) == initial
    assert textures.apply(name, initial, initial) == original

    first = generated("Sender")
    first.pixels[0] = 0.125
    first.update()
    state = wire(textures.capture(first))
    incoming = textures.apply(name, state, initial)
    assert incoming == node.image and incoming == bpy.data.images[name]
    assert incoming != original and original.use_fake_user
    assert textures.capture(original) == initial and original.filepath == str(path)
    assert path.read_bytes() == source.packed_file.data
    assert not incoming.filepath and incoming.packed_file
    assert textures.capture(incoming) == state
    return name, state


def test_paint():
    source = generated("Paint")
    snapshot = textures.capture(source)
    assert len(snapshot) == 7  # Six tiles, including narrow partial edges.
    assert textures.capture(source, snapshot) is snapshot
    local = textures.apply("Local", snapshot)
    remote = textures.apply("Remote", snapshot)
    local.pixels[0] = 0.25
    local.update()
    remote.pixels[len(remote.pixels) - 1] = 0.75
    remote.update()
    left = textures.capture(local, snapshot)
    right = textures.capture(remote, snapshot)
    topic = "texture/Paint"
    changed = sync.difference({topic: snapshot}, {topic: left})
    assert list(changed["changes"][topic]) == ["t:0:0"]
    conflicts = set()
    with patch.object(textures, "_unpack", wraps=textures._unpack) as unpack:
        merged = sync.merge(topic, snapshot, left, right, conflicts, mesh)
        assert not unpack.called
    assert not conflicts
    assert merged["t:0:0"] == left["t:0:0"]
    assert merged["t:256:128"] == right["t:256:128"]
    assert textures.apply(local.name, wire(merged), previous=left) == local
    assert textures.capture(local) == merged
    local.use_fake_user = True
    assert local.is_dirty  # Expensive PNG re-encoding deferred until save_pre.
    local.pixels[4] = 0.125
    local.update()
    return local.name, textures.capture(local)


def test_eviction():
    image = generated("Cache pressure")
    original = textures.capture(image)
    # Simulate another active texture evicting every raw tile.
    textures.clear_cache()
    with patch.object(textures, "_compress", wraps=textures._compress) as compress:
        assert textures.capture(image, original) is original
        assert not compress.called
        image.pixels[0] = 1.0 - image.pixels[0]
        image.update()
        updated = textures.capture(image, original)
        assert compress.call_count == 1
        assert [k for k in updated if updated[k] != original[k]] == ["t:0:0"]
        # Never reuse unreadable cached data.
        assert textures.capture(image, updated | {"t:256:128": "!"}) == updated
        assert compress.call_count == 2


def test_pixel_merge(floating):
    image = generated("Collaboration", floating)
    topic = "texture/" + image.name
    base = textures.capture(image)
    local = textures.apply("Local " + str(floating), base)
    remote = textures.apply("Remote " + str(floating), base)
    width, height = image.size
    last = width * height - 1
    red = (2.5, -0.5, 0.125, 0.75) if floating else (1.0, 0.0, 0.125, 0.75)
    blue = (0.25, 0.5, 1.0, 0.25)

    def paint(target, edits):
        for index, value in edits.items():
            target.pixels[index * 4:index * 4 + 4] = value
        target.update()
        return textures.capture(target)

    # First tile, identical edit, separate tile and bottom-right 3 x 5 tile.
    a = {0: red, 10: red, 128: red, last: red}
    b = {1: blue, 10: red, last - 1: blue}
    left = paint(local, a)
    right = paint(remote, b)
    expected = paint(image, a | b)
    conflicts = set()
    with patch.object(textures, "_unpack", wraps=textures._unpack) as unpack:
        merged = sync.merge(topic, base, left, right, conflicts, mesh)
        assert unpack.call_count == 6  # Decode just the two contested tiles.
    assert merged == expected and not conflicts
    assert sync.merge(topic, base, right, left, conflicts, mesh) == expected
    assert not conflicts

    # A client reconnects after painting offline. Only tiles still different
    # from the relay may be published. A compact acknowledgement ends the race.
    replica = sync.Replica(dict(client=1, revision=2, state={topic: base}), mesh)
    replica.observe(replica.server, {topic: left})
    assert replica.resume(dict(client=3, revision=3, state={topic: right})) == {topic}
    assert not replica.conflicts and replica.wanted[topic] == expected
    packet = replica.outgoing()
    assert packet["changes"][topic].keys() == {"t:0:0", "t:128:0", "t:256:128"}
    replica.receive(dict(type="ack", seq=packet["seq"], revision=4))
    assert replica.server[topic] == expected and not replica.pending

    # Paint different colours and different alpha on the very same pixel.
    # Preserve the accepted RGBA together, and retain every unrelated pixel.
    right = paint(remote, {0: blue})
    expected = paint(image, {0: blue})
    mixed = sync.merge(topic, base, left, right, conflicts, mesh)
    assert conflicts == {topic} and mixed == expected
    assert textures.apply(local.name, wire(mixed), previous=left) == local
    assert textures.capture(local) == expected
    local.use_fake_user = True

    # A corrupted narrow edge tile must not be interpreted as a full tile.
    key = "t:256:128"
    wrong = [left["t:0:0"], "!", None]
    if floating:
        nan = np.full((3, 5, 4), np.nan, dtype="<f4")
        wrong.append(b64encode(zlib.compress(nan.tobytes())).decode())
    for bad in wrong:
        try:
            sync.merge(topic, base, left, right | {key: bad}, set(), mesh)
        except ValueError:
            continue
        raise AssertionError("Invalid paint tile accepted")
    assert textures.capture(local) == expected
    print("Atomic RGBA paint merge, edge tiles, rejoin and conflict checks passed", floating)
    return local.name, mixed


def test_invalid():
    target = generated("Protected")
    valid = textures.capture(target)
    extra = b64encode(zlib.compress(bytes(128 * 128 * 4 + 1))).decode()
    for change in (
        {"layout": [1000000, 1000000, False, "sRGB", "STRAIGHT"]},
        {"layout": [259, 133, False, "/tmp", "STRAIGHT"]},
        {"layout": [259, 133, False, "sRGB", "invalid"]},
        {"t:0:0": extra},
        {"t:0:0": "!"},
        {"t:0:0": None},
        {"path": "unsafe"},
    ):
        rejects(target.name, valid | change)
        assert textures.capture(target) == valid and target.name == "Protected"
    bad = b64encode(zlib.compress(np.array([1.0, np.inf, 0.0, 1.0], dtype="<f4"))).decode()
    rejects("Not created", {"layout": [1, 1, True, "Linear Rec.709", "PREMUL"], "t:0:0": bad})
    assert "Not created" not in bpy.data.images


def test_roundtrip(floating, color):
    image = generated("Generated", floating, color)
    state = wire(textures.capture(image))
    result = textures.apply("Replica " + str(floating) + str(color), state)
    result.use_fake_user = True
    assert result.packed_file and result.is_float == floating
    assert textures.capture(result) == state
    if color:
        assert result.colorspace_settings.name == color
    return result.name, state


def run():
    assert bpy.app.background and not bpy.data.filepath
    # No preview cache writes outside the temporary project in background runs.
    bpy.context.preferences.filepaths.file_preview_type = "NONE"
    bpy.app.handlers.save_pre.append(textures.pack_dirty)
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        folder = Path(folder)
        test_invalid()
        test_eviction()
        expected = dict([test_file_transfer(folder), test_paint()])
        for floating in (True, False):
            name, state = test_pixel_merge(floating)
            expected[name] = state
            for color in ("Non-Color", None):
                name, state = test_roundtrip(floating, color)
                expected[name] = state
        path = str(folder / "roundtrip.blend")
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        for name, state in expected.items():
            image = bpy.data.images[name]
            assert image.packed_file and textures.capture(image) == state, name
    bpy.app.handlers.save_pre.remove(textures.pack_dirty)
    print("Texture tile, paint, packing and project reload tests passed")


if __name__ == "__main__":
    run()
