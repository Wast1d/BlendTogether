# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender 4.2 Grease Pencil drawings. Exclude annotations and tools' local state."""

import bpy
import numpy as np

from . import mesh, sync

_DATA = ("stroke_depth_order", "stroke_thickness_space", "pixel_factor", "zdepth_offset")
_LAYER = ("opacity", "hide", "line_change", "tint_factor", "tint_color", "blend_mode",
          "location", "rotation", "scale", "use_lights", "vertex_paint_opacity", "pass_index")
_STROKE = ("material_index", "display_mode", "use_cyclic", "start_cap_mode", "end_cap_mode",
           "is_nofill_stroke", "line_width", "hardness", "aspect", "uv_translation",
           "uv_rotation", "uv_scale", "vertex_color_fill")
_POINT = (("co", 3), ("pressure", 1), ("strength", 1), ("uv_rotation", 1), ("vertex_color", 4))
_MAX_LAYERS = 128
_MAX_FRAMES = 4096
_MAX_STROKES = 16384
_MAX_POINTS = 500_000
_MAX_PER_STROKE = 8192


def blocks():
    return bpy.data.grease_pencils


def _guard(data):
    if (bpy.app.version >= (4, 3, 0) or not isinstance(data, bpy.types.GreasePencil)
            or data.is_annotation or data.is_evaluated or not data.is_editable
            or data.library or data.override_library or data.use_curve_edit):
        raise ValueError("Expected editable Blender 4.2 Grease Pencil drawings")
    for owner in bpy.data.objects:
        if owner.type == "GPENCIL" and owner.data == data and owner.vertex_groups:
            raise ValueError("Weighted Grease Pencil drawings stay local")


def _read(item, fields):
    result = {}
    for key in fields:
        value = getattr(item, key)
        result[key] = value if isinstance(value, (int, float, str)) else list(value)
    return result


def _check(cls, fields, values):
    if not isinstance(values, dict) or values.keys() != set(fields):
        raise ValueError("Invalid Grease Pencil settings")
    for name in fields:
        value = values[name]
        prop = cls.bl_rna.properties[name]
        if prop.type == "ENUM":
            if not isinstance(value, str) or value not in prop.enum_items.keys():
                raise ValueError("Invalid Grease Pencil option")
        elif prop.type == "BOOLEAN":
            if type(value) is not bool:
                raise ValueError("Invalid Grease Pencil toggle")
        else:
            if prop.array_length and (not isinstance(value, list) or len(value) != prop.array_length):
                raise ValueError("Invalid Grease Pencil vector")
            for number in value if prop.array_length else (value,):
                if (type(number) not in (int, float) or prop.type == "INT" and type(number) is not int
                        or not prop.hard_min <= number <= prop.hard_max or abs(number) > 1e9):
                    raise ValueError("Invalid Grease Pencil value")


def _check_stroke(data, props):
    _check(bpy.types.GPencilStroke, _STROKE, props)
    if not 0 <= props["material_index"] < max(1, len(data.materials)):
        raise ValueError("Missing Grease Pencil material slot")


def _write(item, fields, props):
    current = _read(item, fields)
    for name in fields:
        if current[name] != props[name]:
            setattr(item, name, props[name])


def _channels(points, buf, method):
    start = 0
    for name, width in _POINT:
        getattr(points, method)(name, buf[start:start + width].ravel())
        start += width


def _check_points(buf):
    if (not np.isfinite(buf).all() or np.abs(buf[:3]).max() > 1e9
            or buf[3].min() < 0 or buf[3].max() > 1e4 or np.abs(buf[5]).max() > 1.571
            or buf[4].min() < 0 or buf[4].max() > 1 or buf[6:].min() < 0 or buf[6:].max() > 1):
        raise ValueError("Invalid Grease Pencil point values")


def capture(data, previous=None, *, _buffers=None):
    """Frame fields contain ordered lists so concurrent append-only edits can merge."""
    _guard(data)
    if len(data.layers) > _MAX_LAYERS:
        raise ValueError("Too many Grease Pencil layers")
    state = {"layout": list(data.layers.keys()), "settings": _read(data, _DATA)}
    _check(bpy.types.GreasePencil, _DATA, state["settings"])
    frames = strokes = points = 0
    for i, layer in enumerate(data.layers):
        if layer.mask_layers or layer.parent:
            raise ValueError("Masked or parented Grease Pencil layers stay local")
        state[f"l:{i}"] = _read(layer, _LAYER)
        _check(bpy.types.GPencilLayer, _LAYER, state[f"l:{i}"])
        frames += len(layer.frames)
        if frames > _MAX_FRAMES:
            raise ValueError("Too many Grease Pencil frames")
        for frame in layer.frames:
            strokes += len(frame.strokes)
            if strokes > _MAX_STROKES:
                raise ValueError("Too many Grease Pencil strokes")
            lines = []
            key = f"f:{i}:{frame.frame_number}"
            for line in frame.strokes:
                n = len(line.points)
                points += n
                if line.has_edit_curve or not 1 <= n <= _MAX_PER_STROKE or points > _MAX_POINTS:
                    raise ValueError("Unsupported or oversized Grease Pencil stroke")
                buf = np.empty((10, n), dtype="<f4")
                _channels(line.points, buf, "foreach_get")
                _check_points(buf)
                props = _read(line, _STROKE)
                _check_stroke(data, props)
                blob = mesh._pack(buf)
                if _buffers is not None:
                    _buffers[blob] = buf
                lines.append({"props": props, "count": n, "points": blob})
            block = {"type": frame.keyframe_type, "strokes": lines}
            state[key] = previous[key] if previous and previous.get(key) == block else block
    return state


def _validate(data, state, buffers):
    layout = state.get("layout") if isinstance(state, dict) else None
    if (not isinstance(layout, list) or len(layout) > _MAX_LAYERS
            or any(not isinstance(n, str) or not n or "\0" in n or len(n.encode()) > 127 for n in layout)
            or len(set(layout)) != len(layout) or len(state) > 2 + len(layout) + _MAX_FRAMES):
        raise ValueError("Invalid Grease Pencil layout")
    _check(bpy.types.GreasePencil, _DATA, state.get("settings"))
    allowed = {"layout", "settings"}
    frames = [{} for _ in layout]
    for i in range(len(layout)):
        allowed.add(f"l:{i}")
        _check(bpy.types.GPencilLayer, _LAYER, state.get(f"l:{i}"))
    types = bpy.types.GPencilFrame.bl_rna.properties["keyframe_type"].enum_items.keys()
    strokes = points = 0
    for key, block in state.items():
        if key in allowed:
            continue
        parts = key.split(":") if isinstance(key, str) else []
        if len(parts) != 3 or len(key) > 20 or parts[0] != "f":
            raise ValueError("Invalid Grease Pencil field")
        index, number = int(parts[1]), int(parts[2])
        if (key != f"f:{index}:{number}" or not 0 <= index < len(layout) or abs(number) > 1048574
                or not isinstance(block, dict) or block.keys() != {"type", "strokes"}
                or block["type"] not in types or not isinstance(block["strokes"], list)):
            raise ValueError("Invalid Grease Pencil frame")
        strokes += len(block["strokes"])
        if strokes > _MAX_STROKES:
            raise ValueError("Too many Grease Pencil strokes")
        decoded = []
        frames[index][number] = (block, decoded)
        # Validate even equivalent values (True compares equal to 1). The
        # cached local buffers below avoid re-decoding unchanged frames.
        for line in block["strokes"]:
            if (not isinstance(line, dict) or line.keys() != {"props", "points", "count"}
                    or type(line["count"]) is not int or not 1 <= line["count"] <= _MAX_PER_STROKE):
                raise ValueError("Invalid Grease Pencil stroke")
            _check_stroke(data, line["props"])
            n = line["count"]
            points += n
            if points > _MAX_POINTS:
                raise ValueError("Too many Grease Pencil points")
            blob = line["points"]
            if not isinstance(blob, str):
                raise ValueError("Invalid Grease Pencil block")
            buf = buffers.get(blob)
            if buf is None or buf.shape != (10, n):
                buf = np.frombuffer(mesh._unpack(blob, n * 40), dtype="<f4").reshape((10, n))
                _check_points(buf)
            decoded.append(buf)
    return frames


def _draw(frame, block, decoded, old):
    frame.keyframe_type = block["type"]
    lines = block["strokes"]
    # Preserve unchanged strokes and their local selection, including strokes
    # after erased lines. Rebuild a suffix only if resizing would require a
    # quadratic series of point removals.
    selected = []
    for stroke in frame.strokes:
        point_flags = np.empty(len(stroke.points), dtype="?")
        stroke.points.foreach_get("select", point_flags)
        selected.append((stroke.select, point_flags))
    start = 0
    while start < min(len(old), len(lines)) and old[start] == lines[start]:
        start += 1
    removed = max(0, len(old) - len(lines))
    if removed:
        for stroke in list(frame.strokes)[start:start + removed]:
            frame.strokes.remove(stroke)
    existing = list(frame.strokes)

    for i in range(start, len(lines)):
        line = lines[i]
        if i < len(existing) and line == old[i + removed]:
            continue
        if i < len(existing) and len(existing[i].points) > line["count"]:
            for stroke in existing[i:]:
                frame.strokes.remove(stroke)
            existing = existing[:i]
        stroke = existing[i] if i < len(existing) else frame.strokes.new()
        _write(stroke, _STROKE, line["props"])
        missing = line["count"] - len(stroke.points)
        if missing:
            stroke.points.add(count=missing)
        _channels(stroke.points, decoded[i], "foreach_set")
        stroke.points.update()
    for stroke, src in zip(frame.strokes, sync.stroke_indices(old, lines)):
        flags = np.zeros(len(stroke.points), dtype="?")
        if src is None:
            stroke.select = False
        else:
            stroke.select, prev = selected[src]
            n = min(len(flags), len(prev))
            flags[:n] = prev[:n]
        stroke.points.foreach_set("select", flags)


def apply(data, state, previous=None):
    """Validate all frames and the local drawing before replacing any strokes."""
    _guard(data)
    if (data.use_stroke_edit_mode or data.is_stroke_sculpt_mode
            or data.is_stroke_weight_mode or data.is_stroke_vertex_mode):
        raise ValueError("Finish editing the Grease Pencil drawing first")
    buffers = {}
    current = capture(data, _buffers=buffers)
    frames = _validate(data, state, buffers)
    if state == current:
        return
    names = state["layout"]
    if current["layout"] != names and data.animation_data:
        raise ValueError("Animated Grease Pencil layer structure stays local")
    _write(data, _DATA, state["settings"])
    layers = data.layers
    active = layers.active.info if layers.active else None
    by_name = {n: i for i, n in enumerate(current["layout"])}
    # Handle a rename without destroying lock flags, selection or timing data.
    # A name retained elsewhere is a reorder, so leave that layer untouched.
    for i, (old, new) in enumerate(zip(current["layout"], names)):
        if old not in names and new not in by_name:
            layers[old].info = new
            by_name[new] = i
            if active == old:
                active = new
    for layer in list(layers):
        if layer.info not in names:
            layers.remove(layer)
    for i, name in enumerate(names):
        layer = layers.get(name) or layers.new(name, set_active=False)
        index = layers.find(name)
        for _ in range(abs(index - i)):
            layers.move(layer, "DOWN" if index > i else "UP")
        _write(layer, _LAYER, state[f"l:{i}"])
        existing = {f.frame_number: f for f in layer.frames}
        for number, frame in existing.items():
            if number not in frames[i]:
                layer.frames.remove(frame)
        for number, (block, decoded) in sorted(frames[i].items()):
            before = current.get(f"f:{by_name.get(name)}:{number}")
            if before != block:
                frame = existing.get(number) or layer.frames.new(number)
                _draw(frame, block, decoded, before["strokes"] if before else [])
    if names and (not active or active not in names):
        layers.active = layers[-1]
    elif names and layers.active != layers.get(active):
        layers.active = layers[active]
    data.update_tag()
