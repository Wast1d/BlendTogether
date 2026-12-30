# SPDX-License-Identifier: GPL-3.0-or-later
"""Mesh shape keys. Coordinates use the same per-vertex merge as the base mesh."""

import math
import uuid

import bpy
import numpy as np

_MAX_KEYS = 512
_MAX_POINTS = 8_000_000
_INTERPOLATION = set(bpy.types.ShapeKey.bl_rna.properties["interpolation"].enum_items.keys())


def _name(value):
    return isinstance(value, str) and "\0" not in value and len(value.encode("utf8")) <= 63


def _number(value):
    return type(value) in (float, int) and -1e9 <= value <= 1e9 and math.isfinite(value)


def _layout(names, count):
    if (not isinstance(names, list) or len(names) > _MAX_KEYS
            or len(names) * count > _MAX_POINTS or (names and not count)
            or any(not name or not _name(name) for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("Invalid or oversized shape key layout")


def _settings(settings):
    if (not isinstance(settings, dict) or set(settings) != {"relative", "eval_time"}
            or type(settings["relative"]) is not bool or not _number(settings["eval_time"])
            or not 0 <= settings["eval_time"] <= 1048574):
        raise ValueError("Invalid shape key evaluation settings")


def _validate(props, value, total):
    fields = {"slider_min", "slider_max", "relative", "interpolation", "mute", "group", "locked"}
    if (not isinstance(props, dict) or set(props) != fields
            or not _number(props["slider_min"]) or not _number(props["slider_max"])
            or not _number(value) or not -10 <= props["slider_min"] < props["slider_max"] <= 10
            or not props["slider_min"] <= value <= props["slider_max"]
            or type(props["relative"]) is not int or not 0 <= props["relative"] < total
            or not isinstance(props["interpolation"], str) or props["interpolation"] not in _INTERPOLATION
            or type(props["mute"]) is not bool or type(props["locked"]) is not bool
            or not _name(props["group"])):
        raise ValueError("Invalid shape key settings")


def _guard(keys):
    if keys.library or keys.override_library or not keys.is_editable:
        raise ValueError("Linked shape keys stay local")
    if not keys.use_relative and any(abs(k.frame - 10 * i) > 0.001 for i, k in enumerate(keys.key_blocks)):
        raise ValueError("Custom absolute shape key timing stays local")


def _points(key):
    return key.points if hasattr(key, "points") else key.data


def capture(data, state, previous=None):
    from . import mesh
    keys = data.shape_keys
    names = list(keys.key_blocks.keys()) if keys else []
    state["shape_layout"] = names
    if not names:
        return
    _guard(keys)
    count = len(data.vertices)
    _layout(names, count)
    state["shape_settings"] = {"relative": keys.use_relative, "eval_time": keys.eval_time}
    _settings(state["shape_settings"])
    indices = {n: i for i, n in enumerate(names)}
    previous = previous if isinstance(previous, dict) else {}
    for i, key in enumerate(keys.key_blocks):
        props = {"slider_min": key.slider_min, "slider_max": key.slider_max,
                 "relative": indices.get(key.relative_key.name, 0) if key.relative_key else 0,
                 "interpolation": key.interpolation, "mute": key.mute,
                 "group": key.vertex_group, "locked": getattr(key, "lock_shape", False)}
        _validate(props, key.value, len(names))
        state[f"shape:{i}"] = props
        state[f"shape_value:{i}"] = key.value
        points = _points(key)
        if len(points) != count:
            raise ValueError("Shape key point count differs from base mesh")
        # _position_blocks can retain this column as an immutable cache entry.
        coords = np.empty(3 * count, "<f4")
        points.foreach_get("co", coords)
        if not np.isfinite(coords).all():
            raise ValueError("Non-finite shape coordinates")
        mesh._position_blocks(state, coords, previous, f"kp:{i}:")


def prepare(data, owners, state, previous, count, rebuild):
    """Check all blocks before any changes to geometry, modifiers or keys."""
    from . import mesh
    keys = data.shape_keys
    names = state.get("shape_layout", [])
    _layout(names, count)
    if not keys and not names:
        if any(k.startswith(("shape:", "shape_value:", "kp:", "shape_settings")) for k in state):
            raise ValueError("Missing shape key layout")
        return None
    if keys:
        _guard(keys)
        if "shape_layout" not in state:
            raise ValueError("Missing shape key layout on a keyed mesh")
    if not owners or any(o.mode != "OBJECT" or o.library or o.override_library or not o.is_editable
                         for o in owners):
        raise ValueError("Shape keys require editable mesh owners in Object Mode")
    owner = owners[0]
    old = list(keys.key_blocks.keys()) if keys else []
    if keys and (rebuild or not names) and (keys.animation_data or len(keys.keys())):
        raise ValueError("Cannot clear animated or customized shape keys")
    # Blender retargets F-curves and drivers during an RNA rename. A same-count
    # reorder could silently move existing animation to a different shape.
    if keys and keys.animation_data and names[:len(old)] != old:
        raise ValueError("Animated shape keys can only be appended to the existing layout")
    if names:
        _settings(state.get("shape_settings"))
        if keys and not state["shape_settings"]["relative"] and any(
                abs(block.frame - 10 * i) > 0.001 for i, block in enumerate(keys.key_blocks)):
            raise ValueError("Custom absolute shape key timing stays local")
    incremental = (not rebuild and previous is not None and names == old == previous.get("shape_layout"))
    coords = {}
    chunks = (count + mesh.CHUNK - 1) // mesh.CHUNK
    for i in range(len(names)):
        _validate(state.get(f"shape:{i}"), state.get(f"shape_value:{i}"), len(names))
        fields = [f"kp:{i}:{j}" for j in range(chunks)]
        if incremental and all(state.get(k) == previous[k] for k in fields):
            continue
        buf = np.empty(3 * count, "<f4")
        for j, field in enumerate(fields):
            part = buf[j*3*mesh.CHUNK:(j+1)*3*mesh.CHUNK]
            part[:] = np.frombuffer(mesh._unpack(state.get(field), part.nbytes), "<f4")
        if not np.isfinite(buf).all():
            raise ValueError("Non-finite shape coordinates")
        coords[i] = buf
    expected = len(names) * (chunks + 2) + bool(names)
    if sum(k.startswith(("shape:", "shape_value:", "kp:", "shape_settings")) for k in state) != expected:
        raise ValueError("Unexpected shape key fields")
    return owner, coords, owner.active_shape_key.name if owner.active_shape_key else None


def preserve_removed(data, state, previous, rebuild):
    """Keep displaced shape data recoverable, once per destructive update."""
    keys = data.shape_keys
    if not keys:
        return
    old = list(keys.key_blocks.keys())
    names = state["shape_layout"]
    missing = set(old) - set(names)
    if not missing:
        return
    if len(names) >= len(old) and not rebuild:
        # A plain rename retains all data and does not merit a duplicate mesh.
        if previous is None:
            previous = {}
            capture(data, previous)
        if all(state.get(k) == v for k, v in previous.items()
               if k.startswith(("shape:", "shape_value:", "kp:"))):
            return
    backup = data.copy()
    backup.use_fake_user = True
    backup.name = "BT Backup - " + data.name


def apply(plan, state):
    if plan is None:
        return
    owner, coords, active = plan
    names = state["shape_layout"]
    keys = owner.data.shape_keys
    if not names:
        if keys:
            owner.shape_key_clear()
        return
    # Retain named blocks where possible. If a key disappears in the middle,
    # remove that key rather than overwriting the next one's animation paths.
    if keys and len(keys.key_blocks) > len(names):
        removed = [b for b in keys.key_blocks if b.name not in names]
        excess = len(keys.key_blocks) - len(names)
        for key in reversed(removed[-excess:]):
            owner.shape_key_remove(key)
    keys = owner.data.shape_keys
    old = list(keys.key_blocks) if keys else []
    for key, name in zip(old, names):
        if key.name != name:
            key.name = ".BT-" + uuid.uuid4().hex
    for i, name in enumerate(names):
        if i >= len(old):
            owner.shape_key_add(name=name, from_mix=False)
        elif old[i].name != name:
            old[i].name = name
    keys = owner.data.shape_keys
    blocks = list(keys.key_blocks)
    keys.use_relative = state["shape_settings"]["relative"]
    keys.eval_time = state["shape_settings"]["eval_time"]
    for i, key in enumerate(blocks):
        props = state[f"shape:{i}"]
        lo, hi = props["slider_min"], props["slider_max"]
        if lo >= key.slider_max:
            key.slider_max = hi
        key.slider_min, key.slider_max = lo, hi
        key.interpolation = props["interpolation"]
        key.vertex_group = props["group"]
        key.mute = props["mute"]
        if hasattr(key, "lock_shape"):
            key.lock_shape = props["locked"]
        key.relative_key = blocks[props["relative"]]
        key.value = state[f"shape_value:{i}"]
        if i in coords:
            _points(key).foreach_set("co", coords[i])
    if active in names:
        owner.active_shape_key_index = names.index(active)
    keys.update_tag()
    owner.update_tag()
