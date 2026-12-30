# SPDX-License-Identifier: GPL-3.0-or-later
"""Run only with -b --factory-startup. Uses a disposable project inside the checkout."""

from base64 import b64encode
import json
from pathlib import Path
import sys
import tempfile
import zlib

import bpy
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blend_together import textures, sync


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
    changed = sync.difference({"image/a": snapshot}, {"image/a": left})
    assert list(changed["changes"]["image/a"]) == ["t:0:0"]
    conflicts = set()
    merged = sync.merge("image/a", snapshot, left, right, conflicts, None)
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
        expected = dict([test_file_transfer(folder), test_paint()])
        for floating in (True, False):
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
