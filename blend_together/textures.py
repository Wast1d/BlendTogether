# SPDX-License-Identifier: GPL-3.0-or-later
"""Exchange static RGBA images as bounded, independently editable pixel tiles.

Only the original Blender instance reads its existing image source. No source path
or encoded PNG/EXR is sent. The receiver builds a packed image from raw pixels.
Call on Blender's main thread, after a texture paint stroke has completed.
"""

from base64 import b64decode, b64encode
from collections import OrderedDict
import zlib

import bpy
import numpy as np


TILE = 128
MAX_ENCODED = 96 * 1024**2
_CACHE_BYTES = 160 * 1024**2  # one uncompressible 4K RGBA frame, raw + encoded
_cache = OrderedDict()
_cache_size = 0
_MARKER = "_blend_together_packed_pixels"


def _compress(raw):
    return b64encode(zlib.compress(raw, 1)).decode("ascii")


def _pack(raw, previous=None):
    """Reuse unchanged compressed tiles. Only local pixels populate this cache."""
    global _cache_size
    # The dictionary verifies byte equality, even for equal hash values.
    # This avoids a full digest pass on each timer visit to a large image.
    encoded = _cache.get(raw)
    if encoded is not None:
        _cache.move_to_end(raw)
        return encoded
    # Several active textures can evict each other's tiles between scans.
    # Compare against the bounded previous block before compressing again.
    # Reuse requires exact equality, including bytes at partial tile edges.
    if previous is not None:
        try:
            if _unpack(previous, len(raw)) == raw:
                return previous
        except ValueError:
            pass  # A bad prior snapshot must not prevent a fresh local capture.
    encoded = _compress(raw)
    cost = len(raw) + len(encoded) + 200
    if cost > _CACHE_BYTES:
        return encoded
    while _cache_size + cost > _CACHE_BYTES:
        source, value = _cache.popitem(last=False)
        _cache_size -= len(source) + len(value) + 200
    _cache[raw] = encoded
    _cache_size += cost
    return encoded


def clear_cache():
    global _cache_size
    _cache.clear()
    _cache_size = 0


def _unpack(data, nbytes):
    if not isinstance(data, str) or len(data) > 2 * nbytes + 128:
        raise ValueError("Invalid texture tile")
    stream = zlib.decompressobj()
    try:
        raw = stream.decompress(b64decode(data, validate=True), nbytes + 1)
    except (zlib.error, ValueError) as exc:
        raise ValueError("Corrupt texture tile") from exc
    if len(raw) != nbytes or stream.unused_data or stream.unconsumed_tail or not stream.eof:
        raise ValueError("Incorrect texture tile size")
    return raw


def _tiles(width, height):
    for y in range(0, height, TILE):
        for x in range(0, width, TILE):
            yield f"t:{x}:{y}", (slice(y, y + TILE), slice(x, x + TILE))


def _validate_layout(layout):
    if not isinstance(layout, list) or len(layout) != 5:
        raise ValueError("Invalid texture layout")
    w, h, floating, color, alpha = layout
    limit = 2048 if floating else 4096
    if (type(w) is not int or type(h) is not int or type(floating) is not bool
            or not 1 <= w <= limit or not 1 <= h <= limit):
        raise ValueError(f"Texture needs 1 to {limit} pixels per axis")
    spaces = bpy.types.ColorManagedInputColorspaceSettings.bl_rna.properties["name"]
    if not isinstance(color, str) or color not in spaces.enum_items.keys():
        raise ValueError("Unsupported texture color space")
    if alpha not in ("PREMUL", "STRAIGHT", "CHANNEL_PACKED", "NONE"):
        raise ValueError("Unsupported texture alpha mode")
    return w, h, floating, color, alpha


def _merge_tile(encoded, count, floating):
    """Treat the full RGBA pixel as a unit, including its alpha convention."""
    dtype = np.dtype("<f4" if floating else "u1")
    size = count * 4 * dtype.itemsize
    base, local, remote = (np.frombuffer(_unpack(tile, size), dtype).reshape(count, 4)
                           for tile in encoded)
    if floating and not all(np.isfinite(tile).all() for tile in (base, local, remote)):
        raise ValueError("Non-finite texture pixels")
    # Keep the accepted pixel on overlap, but preserve other local brush
    # marks in this tile. Mixing colour and alpha from two artists can
    # produce a colour neither of them painted, especially with linear EXR.
    local_only = (local != base).any(axis=1) & (local != remote).any(axis=1)
    painted = (remote != base).any(axis=1)
    conflict = bool((local_only & painted).any())
    take = local_only & ~painted
    if not take.any():
        return encoded[2], conflict
    result = remote.copy()
    result[take] = local[take]
    # Do not let untrusted wire data populate the local capture cache.
    return _compress(result.tobytes()), conflict


def merge_paint(base, local, remote):
    """Merge matching image layouts, decoding only tiles both clients changed."""
    w, h, floating, _, _ = _validate_layout(base.get("layout"))
    layers = base, local, remote
    count = 1 + ((w + TILE - 1) // TILE) * ((h + TILE - 1) // TILE)
    if any(len(layer) != count or layer.get("layout") != base["layout"] for layer in layers):
        raise ValueError("Incompatible paint layers")
    result = {"layout": base["layout"]}
    conflict = False
    total = 0
    for key, (ys, xs) in _tiles(w, h):
        values = tuple(layer.get(key) for layer in layers)
        original, ours, theirs = values
        if not all(isinstance(value, str) for value in values):
            raise ValueError("Missing or invalid texture tile")
        if ours == original or ours == theirs:
            output = theirs
        elif theirs == original:
            output = ours
        else:
            pixels = min(TILE, w - xs.start) * min(TILE, h - ys.start)
            output, collision = _merge_tile(values, pixels, floating)
            conflict |= collision
        total += len(output)
        if total > MAX_ENCODED:
            return remote, True
        result[key] = output
    return result, conflict


def _check_source(image):
    if (not image.is_editable or image.library or image.override_library
            or image.source not in ("FILE", "GENERATED")
            or image.type not in ("IMAGE", "UV_TEST") or image.is_multiview
            or image.is_stereo_3d or image.use_multiview):
        raise ValueError("Only local single-view still textures are supported")


def _layout(image):
    _check_source(image)
    w, h = image.size
    if image.channels != 4 or w * h * 4 != len(image.pixels):
        raise ValueError("Texture needs an available RGBA buffer")
    floating = image.is_float
    color = image.colorspace_settings.name
    alpha = image.alpha_mode
    # Blender exposes float pixels in scene-linear space with associated alpha,
    # byte pixels in their file space with straight alpha. Packed EXR/PNG must
    # use these buffer conventions to avoid a second conversion after reopening.
    if not image.colorspace_settings.is_data:
        if floating:
            color = "Linear Rec.709"
            if alpha == "STRAIGHT":
                alpha = "PREMUL"
        elif alpha == "PREMUL":
            alpha = "STRAIGHT"
    layout = [w, h, floating, color, alpha]
    _validate_layout(layout)
    return layout


def capture(image, previous=None):
    """Capture a fresh flat snapshot. Never send local paths or packed files."""
    layout = _layout(image)
    w, h, floating, _, _ = layout
    pixels = np.empty((h, w, 4), dtype="<f4")
    image.pixels.foreach_get(pixels.ravel())
    state = {"layout": layout}
    prior = previous if previous and previous.get("layout") == layout else {}
    total = 0
    if not floating:
        np.multiply(pixels, 255, out=pixels)
        np.rint(pixels, out=pixels)
    for key, region in _tiles(w, h):
        tile = pixels[region]
        if not np.isfinite(tile).all():
            raise ValueError("Non-finite texture pixels")
        raw = tile.tobytes() if floating else tile.astype("u1").tobytes()
        state[key] = _pack(raw, prior.get(key))
        total += len(state[key])
        if total > MAX_ENCODED:
            raise ValueError("Texture exceeds 96 MiB encoded limit")
    return previous if state == previous else state


def _decode(state, image=None, previous=None):
    """Validate all pixels and dimensions before touching any existing image."""
    if not isinstance(state, dict):
        raise ValueError("Invalid texture")
    w, h, floating, color, alpha = _validate_layout(state.get("layout"))
    if len(state) != 1 + ((w + TILE - 1) // TILE) * ((h + TILE - 1) // TILE):
        raise ValueError("Missing or unexpected texture tiles")
    pixels = np.empty((h, w, 4), dtype="<f4")
    dtype = np.dtype("<f4" if floating else "u1")
    incremental = (image is not None and previous is not None
                   and previous.get("layout") == state["layout"])
    if incremental:
        image.pixels.foreach_get(pixels.ravel())
    total = 0
    for key, region in _tiles(w, h):
        target = pixels[region]
        encoded = state.get(key)
        if not isinstance(encoded, str):
            raise ValueError("Missing or invalid texture tile")
        total += len(encoded)
        if total > MAX_ENCODED:
            raise ValueError("Texture exceeds 96 MiB encoded limit")
        if incremental and previous.get(key) == encoded:
            continue
        raw = _unpack(encoded, target.size * dtype.itemsize)
        target[:] = np.frombuffer(raw, dtype).reshape(target.shape)
        if floating and not np.isfinite(target).all():
            raise ValueError("Non-finite texture pixels")
        if not floating:
            target /= 255
    return pixels.ravel(), w, h, floating, color, alpha


def _managed(image):
    return (image.get(_MARKER) is True and image.packed_file is not None
            and not image.filepath and not any(p.filepath for p in image.packed_files))


@bpy.app.handlers.persistent
def pack_dirty(*args):
    """save_pre handler. Blender does not repack painted images on save."""
    for image in bpy.data.images:
        if (image.is_dirty and image.is_editable and not image.library
                and not image.override_library and _managed(image)):
            image.pack()


def apply(name, state, previous=None):
    """Apply validated pixels. Optional previous must be a fresh local capture.

    On first remote edit of an existing local image, retain its original data
    under a backup name. All local users are remapped to the packed replica.
    Subsequent strokes update that replica in place. Never call save(), load()
    or unpack() on a remote path.
    """
    limit = bpy.types.ID.bl_rna.properties["name"].length_max or 64
    if not isinstance(name, str) or not name or "\0" in name or len(name.encode()) >= limit:
        raise ValueError("Invalid texture name")
    old = bpy.data.images.get(name)
    if old is not None:
        _check_source(old)
        if previous is not None and previous == state:
            return old
    managed = old is not None and _managed(old)
    reuse = managed and isinstance(state, dict) and _layout(old) == state.get("layout")
    pixels, w, h, floating, color, alpha = _decode(state, old if reuse else None, previous)
    image = old if reuse else bpy.data.images.new(
        "BT received", width=w, height=h, alpha=True, float_buffer=floating)
    try:
        if not reuse:
            image.colorspace_settings.name = color
            image.alpha_mode = alpha
            image[_MARKER] = True
        image.pixels.foreach_set(pixels)
        image.update()
        # Defer expensive re-encoding between strokes when the extension can
        # flush managed images on save. Always pack new images immediately.
        if not reuse or pack_dirty not in bpy.app.handlers.save_pre:
            image.pack()
        if not image.packed_file:
            raise ValueError("Could not pack received texture")
    except (ValueError, RuntimeError, TypeError) as exc:
        if not reuse:
            bpy.data.images.remove(image)
        raise ValueError(f"Failed to apply texture: {exc}") from exc
    if not reuse:
        if old is not None:
            old.name = ("BT previous " if managed else "BT original ") + name
            old.user_remap(image)
            if not managed:
                old.use_fake_user = True
        image.name = name
    return image
