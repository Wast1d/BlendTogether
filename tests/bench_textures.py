# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare warm texture scans under identical headless Blender builds."""
from pathlib import Path
import statistics
import sys
import time

import bpy
import numpy as np

args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
root = Path(args[0]).resolve() if args and args[0] != "--pressure" else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from blend_together import textures


def measure(size):
    source = bpy.data.images.new("Noise", width=size, height=size, alpha=True)
    pixels = np.random.default_rng(42).random(len(source.pixels), dtype=np.float32)
    source.pixels.foreach_set(pixels)
    source.update()
    del pixels
    state = textures.capture(source)
    for action in ("unchanged", "one tile"):
        samples = []
        for i in range(7):
            if action == "one tile":
                source.pixels[i] = 1.0 - source.pixels[i]
                source.update()
            start = time.perf_counter()
            result = textures.capture(source, state)
            samples.append(1000 * (time.perf_counter() - start))
            if action == "unchanged":
                assert result is state
            else:
                assert [k for k in result if result[k] != state[k]] == ["t:0:0"]
            state = result
        print(root.name, size, action, round(statistics.median(samples), 2), "ms", flush=True)
    bpy.data.images.remove(source)


def pressure():
    """Alternate two noisy 4K images, larger together than the raw tile cache."""
    size = 4096
    images = []
    for seed in range(2):
        image = bpy.data.images.new("Noise", width=size, height=size, alpha=True)
        pixels = np.random.default_rng(seed).random(len(image.pixels), dtype=np.float32)
        image.pixels.foreach_set(pixels)
        image.update()
        del pixels
        images.append(image)
    snapshots = [textures.capture(image) for image in images]
    samples = []
    for i in range(10):
        image = images[i % 2]
        image.pixels[4 * i] = 1.0 - image.pixels[4 * i]
        image.update()
        previous = snapshots[i % 2]
        start = time.perf_counter()
        result = textures.capture(image, previous)
        samples.append(round(1000 * (time.perf_counter() - start), 2))
        assert [k for k in result if result[k] != previous[k]] == ["t:0:0"]
        snapshots[i % 2] = result
    print(root.name, "alternating 4K reads", statistics.median(samples), "ms", samples, flush=True)
    for image in images:
        bpy.data.images.remove(image)


assert bpy.app.background and not bpy.data.filepath
if "--pressure" in args:
    pressure()
else:
    measure(2048)
    if textures.MAX_ENCODED >= 90 * 1024**2:
        measure(4096)
