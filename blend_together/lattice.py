# SPDX-License-Identifier: GPL-3.0-or-later
"""Lattice cages. Read live edit coordinates, apply only in Object Mode.

One point is one merge field. Dimensions change the interpretation of every
point, so the session merges 'layout' changes atomically. Selection stays local.
"""

import math

import bpy
import numpy as np


_AXES = ("points_u", "points_v", "points_w")
_INTERP = ("interpolation_type_u", "interpolation_type_v", "interpolation_type_w")
_MODES = frozenset(bpy.types.Lattice.bl_rna.properties[_INTERP[0]].enum_items.keys())
_MAX_POINTS = 32_000
_MAX_GROUPS = 256
_MAX_WEIGHTS = 250_000


class _Snapshot(dict):
    """The array belongs to this snapshot only and never appears in JSON."""
    __slots__ = ("points",)


def _guard(data):
    if (not isinstance(data, bpy.types.Lattice) or not data.is_editable or data.library
            or data.override_library or data.is_evaluated or data.shape_keys):
        raise ValueError("Lattices need editable local data without shape keys")


def _layout(data):
    return [getattr(data, k) for k in _AXES]


def _size(layout):
    if (not isinstance(layout, list) or len(layout) != 3
            or any(type(n) is not int or not 1 <= n <= 64 for n in layout)
            or math.prod(layout) > _MAX_POINTS):
        raise ValueError("Invalid or oversized lattice resolution")
    return math.prod(layout)


def _owner(data):
    owners = [o for o in bpy.data.objects if o.type == "LATTICE" and o.data == data]
    if len(owners) > 1 and any(o.vertex_groups for o in owners):
        raise ValueError("Weighted lattices need single-user data")
    return owners[0] if len(owners) == 1 else None


def _groups(data, obj):
    if not obj or not obj.vertex_groups:
        return []
    if len(obj.vertex_groups) > _MAX_GROUPS:
        raise ValueError("Too many lattice groups")
    groups = [[g.name, g.lock_weight, []] for g in obj.vertex_groups]
    count = 0
    for i, point in enumerate(data.points):
        for weight in point.groups:
            count += 1
            if (count > _MAX_WEIGHTS or not 0 <= weight.group < len(groups)
                    or not 0 <= weight.weight <= 1):
                raise ValueError("Invalid or oversized lattice weights")
            groups[weight.group][2].append([i, weight.weight])
    return sorted(groups, key=lambda group: group[0])


def capture(data, previous=None):
    """Read the edit cage directly without committing the artist's edit session."""
    _guard(data)
    layout = _layout(data)
    n = _size(layout)
    if n != len(data.points):
        raise ValueError("Lattice resolution differs from Blender point count")
    owner = _owner(data)
    fields = {"layout": layout, "outside": data.use_outside,
              "mask": data.vertex_group, "groups": _groups(data, owner)}
    for k in _INTERP:
        fields[k] = getattr(data, k)
    coords = np.empty((n, 3), dtype=np.float32)
    weights = np.empty(n, dtype=np.float32)
    data.points.foreach_get("co_deform", coords.ravel())
    data.points.foreach_get("weight_softbody", weights)
    if (not np.isfinite(coords).all() or np.abs(coords).max() > 1e12 or
            not np.isfinite(weights).all() or weights.min() < 0 or weights.max() > 100):
        raise ValueError("Invalid lattice coordinates or soft-body weights")
    points = np.column_stack((coords, weights))
    # Avoid creating thousands of Python lists on every sample during a drag.
    if isinstance(previous, _Snapshot) and layout == previous.get("layout"):
        changed = np.flatnonzero(np.any(previous.points != points, axis=1))
        if not len(changed) and all(previous.get(k) == v for k, v in fields.items()):
            return previous
        result = _Snapshot(previous)
        result.update(fields)
        for i in changed:
            result[f"p:{i}"] = points[i].tolist()
    else:
        result = _Snapshot(fields)
        result.update((f"p:{i}", row) for i, row in enumerate(points.tolist()))
    result.points = points
    return result


def _name(value):
    return (isinstance(value, str) and "\0" not in value and len(value.encode()) <= 63)


def _validate_groups(groups, n):
    if not isinstance(groups, list) or len(groups) > _MAX_GROUPS:
        raise ValueError("Invalid lattice groups")
    seen = set()
    count = 0
    for row in groups:
        if not isinstance(row, list) or len(row) != 3:
            raise ValueError("Invalid lattice group descriptor")
        name, locked, pairs = row
        if (not _name(name) or not name or name in seen or type(locked) is not bool
                or not isinstance(pairs, list)):
            raise ValueError("Invalid lattice group")
        seen.add(name)
        count += len(pairs)
        if count > _MAX_WEIGHTS:
            raise ValueError("Too many lattice weights")
        last = -1
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError("Invalid lattice group assignment")
            index, value = pair
            if (type(index) is not int or not last < index < n
                    or type(value) not in (int, float) or not 0 <= value <= 1):
                raise ValueError("Invalid lattice point weight")
            last = index


def _write_groups(obj, groups):
    active = obj.vertex_groups.active
    active_name = active.name if active else None
    names = {name for name, _, _ in groups}
    for group in list(obj.vertex_groups):
        if group.name not in names:
            obj.vertex_groups.remove(group)
    for name, locked, pairs in groups:
        group = obj.vertex_groups.get(name) or obj.vertex_groups.new(name=name)
        group.remove(list(range(len(obj.data.points))))
        by_weight = {}
        for index, value in pairs:
            by_weight.setdefault(value, []).append(index)
        for value, indices in by_weight.items():
            group.add(indices, value, "REPLACE")
        group.lock_weight = locked
    if active_name and active_name in obj.vertex_groups:
        obj.vertex_groups.active_index = obj.vertex_groups[active_name].index


def apply(data, state, previous=None):
    """Apply a merged snapshot. 'previous' must be a fresh local capture."""
    _guard(data)
    if data.is_editmode:
        raise ValueError("Return to Object Mode to receive lattice changes")
    if not isinstance(state, dict):
        raise ValueError("Invalid lattice snapshot")
    n = _size(state.get("layout"))
    if (len(state) != n + 4 + len(_INTERP) or type(state.get("outside")) is not bool
            or not _name(state.get("mask"))
            or any(not isinstance(state.get(k), str) or state[k] not in _MODES for k in _INTERP)):
        raise ValueError("Invalid lattice settings")
    owner = _owner(data)
    groups = state.get("groups")
    _validate_groups(groups, n)
    if groups and (not owner or owner.mode != "OBJECT" or not owner.is_editable):
        raise ValueError("Weighted lattices require a single editable owner in Object Mode")
    if owner and (owner.library or owner.override_library or not owner.is_editable):
        raise ValueError("Cannot edit a linked lattice owner")

    # Validate all incoming points before a resize can discard local data.
    resized = _layout(data) != state["layout"] or len(data.points) != n
    reset = resized or data.use_outside != state["outside"]
    incremental = (not reset and isinstance(previous, _Snapshot)
                   and previous.get("layout") == state["layout"])
    points = previous.points.copy() if incremental else np.empty((n, 4), dtype=np.float32)
    dirty = []
    weight_changed = not incremental
    for i in range(n):
        key = f"p:{i}"
        point = state.get(key)
        if incremental and point == previous[key]:
            continue
        if (not isinstance(point, list) or len(point) != 4
                or any(type(v) not in (int, float) or not abs(v) <= 1e12 for v in point)
                or not 0 <= point[3] <= 100):
            raise ValueError("Invalid lattice point")
        if incremental and point[3] != previous[key][3]:
            weight_changed = True
        dirty.append(i)
        points[i] = point

    if resized:
        # Shrink axes first to avoid Blender's automatic point-count clamp.
        for key, size in sorted(zip(_AXES, state["layout"]), key=lambda pair: pair[1] > getattr(data, pair[0])):
            if getattr(data, key) != size:
                setattr(data, key, size)
        if len(data.points) != n or _layout(data) != state["layout"]:
            raise ValueError("Blender refused this lattice resolution")
    for key in _INTERP:
        if getattr(data, key) != state[key]:
            setattr(data, key, state[key])
    if data.use_outside != state["outside"]:
        data.use_outside = state["outside"]
    if dirty:
        if len(dirty) < 16:
            for i in dirty:
                data.points[i].co_deform = points[i, :3]
        else:
            data.points.foreach_set("co_deform", points[:, :3].copy().ravel())
        if weight_changed:
            # Scalar RNA assignment clamps zero to 0.01. Bulk writes preserve it.
            data.points.foreach_set("weight_softbody", points[:, 3].copy())
    if owner and (resized or groups != _groups(data, owner)):
        _write_groups(owner, groups)
    if data.vertex_group != state["mask"]:
        data.vertex_group = state["mask"]
    data.update_tag()
