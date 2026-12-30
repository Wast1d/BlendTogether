# SPDX-License-Identifier: GPL-3.0-or-later
"""Modern Grease Pencil drawings. One field per layer and per keyframe.

Point columns are packed per stroke so the merge can recognise two artists
appending to the same drawing. Selection and active layer belong to the editor.
Only run between operators, never while a draw or erase tool owns the data.
"""

import math

import bpy
import numpy as np

from . import mesh, sync

_MAX_LAYERS = 128
_MAX_FRAMES = 4096
_MAX_STROKES = 32768
_MAX_POINTS = 500000

# domain-specific attribute types, not arbitrary peer-supplied RNA properties.
_POINT = {"position": "FLOAT_VECTOR", "radius": "FLOAT", "opacity": "FLOAT",
          "vertex_color": "FLOAT_COLOR", "rotation": "FLOAT", "delta_time": "FLOAT",
          "uv_factor": "FLOAT", "uv_rotation": "FLOAT"}
_CURVE = {"material_index": "INT", "cyclic": "BOOLEAN", "start_cap": "INT8",
          "end_cap": "INT8", "softness": "FLOAT", "aspect_ratio": "FLOAT",
          "fill_color": "FLOAT_COLOR", "fill_opacity": "FLOAT", "init_time": "FLOAT",
          "hide_stroke": "BOOLEAN", "fill_id": "INT", "uv_scale": "FLOAT2",
          "uv_translation": "FLOAT2", "uv_rotation": "FLOAT", "u_scale": "FLOAT",
          "u_offset": "FLOAT"}
_DEFAULTS = {"softness": 0.0, "u_scale": 1.0, "u_offset": 0.0, "aspect_ratio": 1.0,
             "init_time": 0.0, "uv_rotation": 0.0, "uv_translation": [0.0, 0.0],
             "uv_scale": [1.0, 1.0], "fill_color": [0.0] * 4}
_LAYOUT = {"FLOAT_VECTOR": ("vector", 3, "<f4"), "FLOAT_COLOR": ("color", 4, "<f4"),
           "FLOAT2": ("vector", 2, "<f4"), "FLOAT": ("value", 1, "<f4"),
           "INT8": ("value", 1, "i1"), "INT": ("value", 1, "<i4"),
           "BOOLEAN": ("value", 1, "?")}
_LAYER = ("hide", "lock", "opacity", "tint_factor", "tint_color", "radius_offset",
          "blend_mode", "use_lights", "translation", "rotation", "scale", "pass_index")


def blocks():
    # 4.3–4.5 keep legacy annotations in bpy.data.grease_pencils.
    return getattr(bpy.data, "grease_pencils_v3", bpy.data.grease_pencils)


def _guard(data):
    kind = getattr(bpy.types, "GreasePencilv3", bpy.types.GreasePencil)
    if (bpy.app.version < (4, 3, 0) or not isinstance(data, kind) or not data.is_editable
            or data.is_evaluated or data.library or data.override_library):
        raise ValueError("Expected editable local Grease Pencil data")
    known = {"tint_color": "FLOAT_COLOR", "radius_offset": "FLOAT", "pass_index": "INT"}
    custom = any(known.get(a.name) != a.data_type for a in data.attributes)
    if data.layer_groups or custom or any(
            ob.type == "GREASEPENCIL" and ob.data == data and ob.vertex_groups
            for ob in bpy.data.objects):
        raise ValueError("Grease Pencil groups, custom layer data and weights are local")
    if len(data.layers) > _MAX_LAYERS:
        raise ValueError("Too many Grease Pencil layers")


def _validate_layout(names):
    if (not isinstance(names, list) or len(names) > _MAX_LAYERS or
            any(not isinstance(n, str) or not n or "\0" in n or len(n.encode()) > 127 for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("Invalid Grease Pencil layer layout")


def _numbers(value, width, lo=-1e12, hi=1e12):
    values = [value] if width == 1 else value
    return (isinstance(values, list) and len(values) == width and
            all(type(v) in (float, int) and lo <= v <= hi and math.isfinite(v) for v in values))


def _layer(fields):
    if not isinstance(fields, dict) or fields.keys() != set(_LAYER):
        raise ValueError("Invalid Grease Pencil layer")
    for key, value in fields.items():
        prop = bpy.types.GreasePencilLayer.bl_rna.properties[key]
        if prop.type == "ENUM":
            valid = value in prop.enum_items.keys()
        elif prop.type == "BOOLEAN":
            valid = type(value) is bool
        elif prop.type == "INT":
            valid = type(value) is int and prop.hard_min <= value <= prop.hard_max
        else:
            valid = _numbers(value, prop.array_length or 1,
                             max(prop.hard_min, -1e12), min(prop.hard_max, 1e12))
        if not valid:
            raise ValueError(f"Invalid Grease Pencil layer {key}")
    return fields


def _check_curves(props):
    if not isinstance(props, dict) or props.keys() - _CURVE.keys():
        raise ValueError("Unknown Grease Pencil stroke property")
    for name, value in props.items():
        kind = _CURVE[name]
        if kind == "BOOLEAN":
            valid = type(value) is bool
        elif kind == "INT8":
            valid = type(value) is int and value in (0, 1)
        elif kind == "INT":
            valid = type(value) is int and -(2**31) <= value < 2**31
            if name == "material_index":
                valid = valid and 0 <= value < 32767
        else:
            valid = _numbers(value, _LAYOUT[kind][1])
        if not valid:
            raise ValueError(f"Invalid Grease Pencil stroke {name}")


def _column(attr):
    prop, width, dtype = _LAYOUT[attr.data_type]
    values = np.empty(len(attr.data) * width, dtype=dtype)
    attr.data.foreach_get(prop, values)
    return values.reshape(-1, width) if width > 1 else values


def _check_points(points, names):
    if not np.isfinite(points).all() or np.abs(points).max() > 1e12:
        raise ValueError("Invalid Grease Pencil coordinates")
    if "radius" in names:
        radius = points[:, 3]
        if radius.min() < 0 or radius.max() > 1e6:
            raise ValueError("Invalid Grease Pencil radius")


class _Strokes(list):
    """Only snapshots retain local columns. Plain JSON lists never do."""
    __slots__ = ("names", "offsets", "values", "curves", "records")

    def __init__(self):
        super().__init__()
        # The public list is editable. Keep a separate copy of the metadata
        # and references to the original immutable packed strings. A modified
        # snapshot is never a source of trusted bytes for the decoder.
        self.records = []

    def store(self, n, names, blob, props):
        self.append([n, names, blob, props])
        metadata = {k: v.copy() if isinstance(v, list) else v for k, v in props.items()}
        self.records.append([n, names.copy(), blob, metadata])

    def changed(self, previous):
        # Compare packed point components in bulk. An ordinary append keeps
        # the previous offsets and needs a new blob only for the new stroke.
        mask = np.ones(len(self.offsets) - 1, dtype=bool)
        if (not isinstance(previous, _Strokes) or not previous
                or previous != previous.records):
            return mask
        common = min(len(previous), len(mask))
        if (previous.names != self.names or previous.curves.keys() != self.curves.keys()
                or not np.array_equal(previous.offsets[:common + 1], self.offsets[:common + 1])):
            return mask
        end = self.offsets[common]
        changes = self.values[:end].view("<i4") != previous.values[:end].view("<i4")
        mask[:common] = np.logical_or.reduceat(changes.ravel(),
                                               self.offsets[:common] * self.values.shape[1])
        for key, column in self.curves.items():
            diff = column[:common] != previous.curves[key][:common]
            mask[:common] |= diff.any(axis=1) if diff.ndim == 2 else diff
        return mask


def _capture_strokes(drawing, counts, buffers, previous):
    if not drawing or drawing.type != "DRAWING" or drawing.user_count > 1:
        raise ValueError("Grease Pencil drawing references and shared drawings are local")
    n = len(drawing.strokes)
    if not n:
        return []
    total = drawing.curve_offsets[n].value
    counts[0] += n
    counts[1] += total
    if counts[0] > _MAX_STROKES or counts[1] > _MAX_POINTS or total < n:
        raise ValueError("Grease Pencil drawing exceeds transfer limits")
    points, curves = {}, {}
    for attr in drawing.attributes:
        name = attr.name
        if name.startswith(".selection"):
            continue
        if name == "curve_type":
            if attr.data_type != "INT8" or not np.all(_column(attr) == 1):
                raise ValueError("Only poly Grease Pencil strokes are supported")
        elif attr.domain == "POINT" and _POINT.get(name) == attr.data_type:
            points[name] = _column(attr)
        elif attr.domain == "CURVE" and _CURVE.get(name) == attr.data_type:
            curves[name] = _column(attr)
        else:
            raise ValueError("Unsupported Grease Pencil attribute " + name)
    names = [name for name in _POINT if name in points]
    if "position" not in names:
        raise ValueError("Missing Grease Pencil position")
    values = np.column_stack([points[k] for k in names])
    _check_points(values, names)
    strokes = _Strokes()
    strokes.names, strokes.values, strokes.curves = names, values, curves
    strokes.offsets = np.empty(n + 1, dtype="<i4")
    drawing.curve_offsets.foreach_get("value", strokes.offsets)
    if strokes.offsets[0] != 0 or np.any(strokes.offsets[1:] <= strokes.offsets[:-1]):
        raise ValueError("Invalid Grease Pencil stroke bounds")
    changed = strokes.changed(previous)
    if buffers is None and not changed.any() and len(previous) == n:
        return previous
    start = 0
    for i in range(n):
        end = int(strokes.offsets[i + 1])
        if changed[i]:
            # Blender adds default UV and timing layers to existing strokes the
            # first time a brush uses them. Keep those older strokes mergeable.
            props = {k: v[i].tolist() for k, v in curves.items()}
            props = {k: v for k, v in props.items() if v != _DEFAULTS.get(k)}
            _check_curves(props)
            used = [k for k in names if k in {"position", "radius", "opacity"}
                    or points[k][start:end].any()]
        else:
            strokes.append(previous[i])
            strokes.records.append(previous.records[i])
            _, used, blob, _ = previous.records[i]
        if changed[i] or buffers is not None:
            rows = (values[start:end] if used == names else
                    np.column_stack([points[k][start:end] for k in used]))
            if changed[i]:
                blob = mesh._pack(rows)
                strokes.store(end - start, used, blob, props)
            if buffers is not None:
                # The range comes from the current drawing, never the network.
                buffers[blob] = (used, rows)
        start = end
    return strokes


def capture(data, previous=None, *, _buffers=None):
    _guard(data)
    layout = data.layers.keys()
    _validate_layout(layout)
    state = {"layout": layout, "depth": data.stroke_depth_order}
    counts = [0, 0]
    frames = 0
    for i, layer in enumerate(data.layers):
        if layer.parent or layer.mask_layers:
            raise ValueError("Parented and masked Grease Pencil layers are local")
        props = {}
        for k in _LAYER:
            v = getattr(layer, k)
            props[k] = v if isinstance(v, (int, float, str)) else list(v)
        state[f"l:{i}"] = _layer(props)
        frames += len(layer.frames)
        if frames > _MAX_FRAMES:
            raise ValueError("Too many Grease Pencil frames")
        for frame in layer.frames:
            key = f"f:{i}:{frame.frame_number}"
            frame_state = previous.get(key) if isinstance(previous, dict) else None
            old = frame_state.get("strokes") if isinstance(frame_state, dict) else None
            value = dict(type=frame.keyframe_type,
                         strokes=_capture_strokes(frame.drawing, counts, _buffers, old))
            if _buffers is None and value == frame_state:
                value = frame_state
            state[key] = value
    return previous if _buffers is None and previous == state else state


def _decode(strokes, budget, buffers):
    if not isinstance(strokes, list) or len(strokes) > budget[0]:
        raise ValueError("Too many Grease Pencil strokes")
    budget[0] -= len(strokes)
    decoded = []
    for row in strokes:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("Malformed Grease Pencil stroke")
        n, names, blob, props = row
        if (type(n) is not int or not 1 <= n <= budget[1] or not isinstance(names, list)
                or not names or len(names) > len(_POINT) or names[0] != "position"
                or names != [k for k in _POINT if k in names]):
            raise ValueError("Invalid Grease Pencil point layout")
        budget[1] -= n
        _check_curves(props)
        if not isinstance(blob, str):
            raise ValueError("Invalid Grease Pencil block")
        # Only trust exact bytes, channel names and counts read from this
        # drawing on the main thread. A remote digest alone is insufficient.
        cached = buffers.get(blob)
        if cached and cached[0] == names and len(cached[1]) == n:
            values = cached[1]
        else:
            width = sum(_LAYOUT[_POINT[k]][1] for k in names)
            values = np.frombuffer(mesh._unpack(blob, n * width * 4), "<f4").reshape(n, width)
            _check_points(values, names)
        decoded.append((names, values, props))
    if not decoded:
        return [], {}
    point_names = {k for names, _, _ in decoded for k in names}
    curve_names = {k for _, _, props in decoded for k in props}
    if point_names & curve_names:
        raise ValueError("Conflicting Grease Pencil domains")
    sizes = [len(v) for _, v, _ in decoded]
    attrs = {}
    for domain, keys, spec, length in (("POINT", point_names, _POINT, sum(sizes)),
                                       ("CURVE", curve_names, _CURVE, len(sizes))):
        for k in keys:
            kind = spec[k]
            _, width, dtype = _LAYOUT[kind]
            default = _DEFAULTS.get(k, {"opacity": 1, "radius": 0.01,
                                        "fill_opacity": 1}.get(k, 0))
            attrs[k] = (domain, kind, np.full((length, width), default, dtype=dtype))
    offset = 0
    for i, (names, values, props) in enumerate(decoded):
        pos = 0
        for k in names:
            column = attrs[k][2]
            width = column.shape[1]
            column[offset:offset + sizes[i]] = values[:, pos:pos + width]
            pos += width
        for k, v in props.items():
            attrs[k][2][i] = v
        offset += sizes[i]
    return sizes, attrs


def _plan(state, current, buffers):
    if not isinstance(state, dict) or state.get("depth") not in ("2D", "3D"):
        raise ValueError("Invalid Grease Pencil state")
    layout = state.get("layout")
    _validate_layout(layout)
    frames = [{} for _ in layout]
    for i in range(len(layout)):
        _layer(state.get(f"l:{i}"))
    fields = state.keys() - {"depth", "layout", *(f"l:{i}" for i in range(len(layout)))}
    if len(fields) > _MAX_FRAMES:
        raise ValueError("Too many Grease Pencil keyframes")
    budget = [_MAX_STROKES, _MAX_POINTS]
    frame_types = bpy.types.GreasePencilFrame.bl_rna.properties["keyframe_type"].enum_items.keys()
    for key in fields:
        tag, index, number = key.split(":")
        i, frame = int(index), int(number)
        value = state[key]
        if (tag != "f" or not 0 <= i < len(layout) or not -1048574 <= frame <= 1048574
                or key != f"f:{i}:{frame}" or not isinstance(value, dict)
                or value.keys() != {"type", "strokes"} or value.get("type") not in frame_types):
            raise ValueError("Invalid Grease Pencil keyframe")
        if current["layout"] == layout and value == current.get(key):
            # Charge unchanged, locally validated geometry to global limits.
            # Numeric equality alone cannot distinguish True from 1.
            for row in value["strokes"]:
                if type(row[0]) is not int:
                    raise ValueError("Invalid Grease Pencil point count")
                if row[3]:
                    _check_curves(row[3])
            rows = current[key]["strokes"]
            budget[0] -= len(rows)
            budget[1] -= sum(row[0] for row in rows)
            if min(budget) < 0:
                raise ValueError("Grease Pencil drawing exceeds transfer limits")
            decoded = None
        else:
            decoded = _decode(value.get("strokes"), budget, buffers)
        frames[i][frame] = (value["type"], decoded)
    return frames


def _selection(drawing, old, new):
    # Blender index-based resizing truncates the tail even if the artist
    # erased the first stroke. Restore surviving selections by stroke.
    attr = drawing.attributes.get(".selection")
    if not attr or not old or not new:
        return None
    by_point = attr.domain == "POINT"
    selected = _column(attr)
    offsets = np.cumsum([0] + [s[0] if by_point else 1 for s in old])
    result = np.zeros(sum(row[0] for row in new) if by_point else len(new), dtype=selected.dtype)
    start = 0
    for i, index in enumerate(sync.stroke_indices(old, new)):
        length = new[i][0] if by_point else 1
        if index is not None:
            n = min(length, old[index][0] if by_point else 1)
            offset = offsets[index]
            result[start:start + n] = selected[offset:offset + n]
        start += length
    return result


def _write(drawing, old, new, sizes, attrs):
    selection = _selection(drawing, old, new)
    count = len(drawing.strokes)
    if count > len(sizes):
        drawing.remove_strokes(indices=list(range(len(sizes), count)))
    if not sizes:
        return
    keep = min(count, len(sizes))
    if keep and any(old[i][0] != sizes[i] for i in range(keep)):
        drawing.resize_strokes(sizes[:keep])
    if len(sizes) > keep:
        drawing.add_strokes(sizes[keep:])
    for name in list(drawing.attributes.keys()):
        if name not in attrs and name in (_POINT.keys() | _CURVE.keys()):
            drawing.attributes.remove(drawing.attributes[name])
    for name, (domain, kind, column) in attrs.items():
        attr = drawing.attributes.get(name)
        if attr and (attr.domain != domain or attr.data_type != kind):
            drawing.attributes.remove(attr)
            attr = None
        if not attr:
            attr = drawing.attributes.new(name, kind, domain)
        attr.data.foreach_set(_LAYOUT[kind][0], column.ravel())
    if selection is not None:
        drawing.attributes[".selection"].data.foreach_set("value", selection)
    drawing.tag_positions_changed()


def apply(data, state, previous=None):
    """Validate all frames and the local drawing before changing any layers."""
    buffers = {}
    current = capture(data, previous, _buffers=buffers)
    planned = _plan(state, current, buffers)
    if state == current:
        return
    layout = state["layout"]
    layers = data.layers
    if data.animation_data and current["layout"] != layout:
        raise ValueError("Coordinate changes to animated Grease Pencil layers locally")
    active = layers.active.name if layers.active else None
    data.stroke_depth_order = state["depth"]
    if current["layout"] != layout:
        for name in current["layout"]:
            if name not in layout:
                layers.remove(layers[name])
        for name in layout:
            if name not in layers:
                layers.new(name, set_active=False)
        if layers.keys() != layout:
            for name in layout:
                layers.move_top(layers[name])
        if layout:
            layers.active = layers.get(active) if active in layout else layers[0]
    for i, name in enumerate(layout):
        layer = layers[name]
        for k, value in state[f"l:{i}"].items():
            if current.get(f"l:{i}", {}).get(k) != value or current["layout"] != layout:
                setattr(layer, k, value)
        frames = layer.frames
        for number in [f.frame_number for f in frames if f.frame_number not in planned[i]]:
            frames.remove(number)
        numbers = {f.frame_number for f in frames}
        for number in sorted(planned[i].keys() - numbers):
            frames.new(number)
        for frame in frames:
            kind, decoded = planned[i][frame.frame_number]
            if decoded is not None:
                frame.keyframe_type = kind
                index = current["layout"].index(name) if name in current["layout"] else None
                old = current.get(f"f:{index}:{frame.frame_number}", {}).get("strokes", [])
                new = state[f"f:{i}:{frame.frame_number}"]["strokes"]
                _write(frame.drawing, old, new, *decoded)
    data.update_tag()
