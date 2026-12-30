# SPDX-License-Identifier: GPL-3.0-or-later
"""Classic curves and text. Geometry is sampled outside Edit Mode.

Each control point is an independent field. Rebuild only when the spline types
or point counts change. Text and character formatting are one editing unit.
References resolve by local name and never cause file access.
"""

import math

import bpy

_CURVE = """
    resolution_u render_resolution_u offset extrude bevel_depth bevel_resolution
    bevel_mode bevel_factor_start bevel_factor_end bevel_factor_mapping_start
    bevel_factor_mapping_end use_fill_caps use_map_taper taper_radius_mode
    twist_mode twist_smooth use_radius use_path use_path_follow use_path_clamp
    use_stretch use_deform_bounds path_duration eval_time
""".split()
_TEXT = """
    align_x align_y overflow size small_caps_scale space_line space_word
    space_character shear offset_x offset_y underline_position underline_height
""".split()
_FONTS = ("font", "font_bold", "font_italic", "font_bold_italic")
_BOX = ("x", "y", "width", "height")
_FORMAT = ("use_bold", "use_italic", "use_underline", "use_small_caps", "material_index", "kerning")
_SPLINE = ("use_cyclic_u", "use_smooth", "material_index", "resolution_u",
           "tilt_interpolation", "radius_interpolation")
_NURBS = ("order_u", "use_endpoint_u", "use_bezier_u")
_HANDLES = {item.value for item in bpy.types.BezierSplinePoint.bl_rna.properties["handle_left_type"].enum_items}
_TYPES = ("POLY", "NURBS", "BEZIER")
_MAX_POINTS = 32_768
_MAX_TEXT = 8192
_MAX_SPLINES = 1024
_MAX_RESOLUTION = 256


def _check_data(data):
    if (not isinstance(data, bpy.types.Curve) or isinstance(data, bpy.types.SurfaceCurve)
            or data.is_editmode or data.shape_keys or not data.is_editable
            or data.library or data.override_library):
        raise ValueError("Curves require local data outside Edit Mode without shape keys")
    if data.bevel_mode == "PROFILE":
        raise ValueError("Custom bevel profiles are local")
    if isinstance(data, bpy.types.TextCurve) and len(data.text_boxes) != 1:
        raise ValueError("Multiple text boxes are local")


def _layout(data):
    if isinstance(data, bpy.types.TextCurve):
        return ["FONT", []]
    result = []
    count = 0
    for spline in data.splines:
        n = spline.point_count_u
        count += n
        if (len(result) >= _MAX_SPLINES or not n or count > _MAX_POINTS or
                spline.type not in _TYPES or spline.point_count_v > 1):
            raise ValueError("Unsupported or oversized spline layout")
        result.append([spline.type, n])
    return ["CURVE", result]


def _points(spline):
    return spline.bezier_points if spline.type == "BEZIER" else spline.points


def _columns(kind):
    if kind == "BEZIER":
        return (("co", 3), ("radius", 1), ("tilt", 1), ("handle_left_type", 1),
                ("handle_right_type", 1), ("handle_left", 3), ("handle_right", 3))
    return (("co", 4), ("radius", 1), ("tilt", 1))


def _rows(elements, fields):
    """Use bulk RNA access instead of Python attribute reads per control point."""
    count = len(elements)
    if not count:
        return []
    columns = []
    for key, width in fields:
        block = [0] * (count * width)
        elements.foreach_get(key, block)
        columns.extend(block[i::width] for i in range(width))
    return list(map(list, zip(*columns)))


def _write_rows(elements, rows, fields):
    if not rows:
        return
    i = 0
    for key, width in fields:
        if width == 1:
            block = [row[i] for row in rows]
        else:
            block = [x for row in rows for x in row[i:i + width]]
        elements.foreach_set(key, block)
        i += width


def _read(block, names):
    return {key: getattr(block, key) for key in names}


def _name(block):
    return block.name if block else ""


def capture(data):
    """Return a JSON-safe, flat state for a Curve or TextCurve data-block."""
    _check_data(data)
    state = _read(data, _CURVE)
    state["layout"] = _layout(data)
    state["fill"] = [data.dimensions, data.fill_mode]
    state["bevel_object"] = _name(data.bevel_object)
    state["taper_object"] = _name(data.taper_object)
    if isinstance(data, bpy.types.TextCurve):
        if len(data.body) > _MAX_TEXT:
            raise ValueError("Text longer than 8192 characters")
        state.update(_read(data, _TEXT))
        state.update({key: _name(getattr(data, key)) for key in (*_FONTS, "follow_curve")})
        state["box"] = _read(data.text_boxes[0], _BOX)
        state["content"] = [data.body, _rows(data.body_format, [(k, 1) for k in _FORMAT])]
    else:
        for i, spline in enumerate(data.splines):
            fields = _SPLINE + (_NURBS if spline.type == "NURBS" else ())
            state[f"s/{i}"] = _read(spline, fields)
            rows = _rows(_points(spline), _columns(spline.type))
            state.update({f"p/{i}/{j}": row for j, row in enumerate(rows)})
    _validate(state, state["layout"][0])
    return state


def _numeric(value):
    return type(value) in (float, int) and math.isfinite(value) and abs(value) <= 1e9


def _validate_fields(owner, names, values):
    props = owner.bl_rna.properties
    for key in names:
        p = props[key]
        value = values[key]
        if p.type == "BOOLEAN":
            ok = type(value) is bool
        elif p.type == "ENUM":
            ok = isinstance(value, str) and value in p.enum_items.keys()
        else:
            ok = (_numeric(value) and (p.type == "FLOAT" or type(value) is int)
                  and p.hard_min <= value <= p.hard_max)
        if not ok:
            raise ValueError(f"Invalid curve property {key}")


def _validate(state, kind):
    current, layout = state["layout"]
    if current != kind or not isinstance(layout, list) or len(layout) > _MAX_SPLINES:
        raise ValueError("Incompatible curve layout")
    dimensions, fill = state["fill"]
    valid = {"2D": ("NONE", "FRONT", "BACK", "BOTH"), "3D": ("FULL", "FRONT", "BACK", "HALF")}
    if fill not in valid.get(dimensions, ()):
        raise ValueError("Invalid curve fill")
    _validate_fields(bpy.types.Curve, _CURVE, state)
    if (state["bevel_mode"] == "PROFILE" or
            max(state["resolution_u"], state["render_resolution_u"]) > _MAX_RESOLUTION):
        raise ValueError("Unsupported curve profile or resolution")
    if kind == "FONT":
        _validate_fields(bpy.types.TextCurve, _TEXT, state)
        _validate_fields(bpy.types.TextBox, _BOX, state["box"])
        text, styles = state["content"]
        if (layout or not isinstance(text, str) or "\0" in text or len(text) > _MAX_TEXT
                or not isinstance(styles, list) or len(styles) != len(text)):
            raise ValueError("Invalid text layout")
        for row in styles:
            if (not isinstance(row, list) or len(row) != 6 or not all(type(v) is bool for v in row[:4])
                    or type(row[4]) is not int or not 0 <= row[4] <= 32766
                    or not _numeric(row[5]) or abs(row[5]) > 3200):
                raise ValueError("Invalid character style")
        return
    total = samples = 0
    for i, (spline_type, n) in enumerate(layout):
        if spline_type not in _TYPES or type(n) is not int or not 1 <= n <= _MAX_POINTS - total:
            raise ValueError("Invalid curve point count or spline type")
        total += n
        opts = state[f"s/{i}"]
        _validate_fields(bpy.types.Spline, _SPLINE, opts)
        if spline_type == "NURBS":
            _validate_fields(bpy.types.Spline, _NURBS, opts)
        if opts["resolution_u"] > _MAX_RESOLUTION:
            raise ValueError("Spline resolution exceeds limit")
        samples += n * (1 if spline_type == "POLY" else max(opts["resolution_u"], state["render_resolution_u"]))
        bezier = spline_type == "BEZIER"
        width = 13 if bezier else 6
        radius = 3 if bezier else 4
        for j in range(n):
            row = state[f"p/{i}/{j}"]
            if (not isinstance(row, list) or len(row) != width or not all(map(_numeric, row))
                    or row[radius] < 0 or abs(row[radius + 1]) > 377
                    or (bezier and any(type(t) is not int or t not in _HANDLES for t in row[5:7]))):
                raise ValueError("Invalid curve point or handle")
    cross_section = 4 * (state["bevel_resolution"] + 1) if state["bevel_depth"] else 1
    if samples * cross_section > 4_000_000:
        raise ValueError("Curve tessellation exceeds preview limit")


def _references(data, state):
    refs = {}
    font = isinstance(data, bpy.types.TextCurve)
    keys = ("bevel_object", "taper_object") + (("follow_curve",) + _FONTS if font else ())
    for key in keys:
        name = state[key]
        if not isinstance(name, str) or "\0" in name:
            raise ValueError("Invalid curve reference")
        if key in _FONTS:
            target = bpy.data.fonts.get(name)
            if target is None:
                raise ValueError(f"Missing local font {name}")
        else:
            target = bpy.context.scene.objects.get(name) if name else None
            if name and (not target or target.type != "CURVE"):
                raise ValueError(f"Missing curve object {name}")
            todo = [target] if target else []
            visited = set()
            while todo:
                current = todo.pop().data
                if current == data:
                    raise ValueError("Circular curve reference")
                if current not in visited:
                    visited.add(current)
                    todo.extend(ob for ob in (current.bevel_object, current.taper_object) if ob)
        refs[key] = target
    return refs


def _write(block, names, values):
    for name in names:
        if getattr(block, name) != values[name]:
            setattr(block, name, values[name])


def apply(data, state, previous=None):
    """Apply a complete state. Optional previous must be a fresh local capture."""
    _check_data(data)
    layout = _layout(data)
    try:
        _validate(state, layout[0])
        refs = _references(data, state)
    except (TypeError, AttributeError, IndexError, KeyError, OverflowError) as exc:
        raise ValueError("Malformed curve data") from exc
    data_dimensions, fill = state["fill"]
    if data.dimensions != data_dimensions:
        data.dimensions = data_dimensions
    if data.fill_mode != fill:
        data.fill_mode = fill
    _write(data, _CURVE, state)
    _write(data, refs, refs)
    if isinstance(data, bpy.types.TextCurve):
        _write(data, _TEXT, state)
        _write(data.text_boxes[0], _BOX, state["box"])
        text, formats = state["content"]
        if data.body != text:
            data.body = text
        if not previous or previous.get("content") != state["content"]:
            _write_rows(data.body_format, formats, [(key, 1) for key in _FORMAT])
    else:
        rebuild = layout != state["layout"]
        if rebuild:
            data.splines.clear()
        for i, (kind, n) in enumerate(state["layout"][1]):
            spline = data.splines.new(kind) if rebuild else data.splines[i]
            pts = _points(spline)
            if rebuild and n > 1:
                pts.add(n - 1)
            fields = _SPLINE + (_NURBS if kind == "NURBS" else ())
            settings = state[f"s/{i}"]
            _write(spline, fields, settings)
            keys = [f"p/{i}/{j}" for j in range(n)]
            if rebuild or not previous or any(previous.get(k) != state[k] for k in keys):
                _write_rows(pts, [state[k] for k in keys], _columns(kind))
    data.update_tag()
