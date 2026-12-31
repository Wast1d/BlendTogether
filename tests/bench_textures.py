# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare warm texture scans under identical headless Blender builds."""
from pathlib import Path
import statistics
import sys
import time

import bpy
import numpy as np

root = Path(sys.argv[-1]).resolve() if "--" in sys.argv else Path(__file__).resolve().parents[1]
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


assert bpy.app.background and not bpy.data.filepath
measure(2048)
if textures.MAX_ENCODED >= 90 * 1024**2:
    measure(4096)
