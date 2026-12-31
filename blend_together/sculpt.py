# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish Dyntopo checkpoints and Multires surfaces via Blender's native operators."""

from contextlib import contextmanager
import hashlib

import bpy
import numpy as np

from . import mesh, shapes

MAX_VERTS = 2_000_000
MAX_LEVELS = 8
OPTIONS = ("uv_smooth", "quality", "boundary_smooth", "use_creases", "use_custom_normals",
           "show_only_control_edges", "use_sculpt_base_mesh")
LEVELS = ("levels", "render_levels", "sculpt_levels")


def capture_dynamic(obj, previous):
    """Flush a finished stroke without toggling Dyntopo or leaving Sculpt Mode."""
    if (obj != bpy.context.active_object or obj.mode != "SCULPT"
            or not obj.use_dynamic_topology_sculpting):
        raise ValueError("Select the active Dyntopo sculpt")
    data = obj.data
    if (obj.library or obj.override_library or not obj.is_editable or data.shape_keys
            or data.users - int(data.use_fake_user) != 1
            or any(m.type in {"ARMATURE", "MULTIRES"}
                   or (m.type == "HOOK" and len(m.vertex_indices)) for m in obj.modifiers)):
        raise ValueError("Publish Dyntopo to send a protected mesh")
    # flush_edits is a global Blender operation. Never force it while the
    # user has another editor open, a stroke in progress or a render running.
    observer = {"BLEND_TOGETHER_OT_observe_pointer", "blend_together.observe_pointer"}
    if (bpy.app.is_job_running("RENDER")
            or any(op.bl_idname not in observer for w in bpy.context.window_manager.windows
                   for op in w.modal_operators)
            or any(other != obj and other.mode != "OBJECT" for other in bpy.data.objects)
            or not bpy.ops.ed.flush_edits.poll()):
        raise ValueError("Waiting for other Blender edits before sampling Dyntopo")
    if "FINISHED" not in bpy.ops.ed.flush_edits() or not obj.use_dynamic_topology_sculpting:
        raise ValueError("Cannot sample Dyntopo safely")
    # Only this read is allowed on the active sculpt. Keep the usual owner
    # guard for imports, which must wait until the sculptor leaves Dyntopo.
    return mesh.capture(data, previous, owner_index={})


def finish_dyntopo(obj):
    """Flush the live sculpt BMesh to the base mesh without leaving Sculpt Mode."""
    if obj != bpy.context.active_object or obj.mode != "SCULPT" or not obj.use_dynamic_topology_sculpting:
        raise ValueError("Select the active Dyntopo sculpt")
    if not bpy.ops.sculpt.dynamic_topology_toggle.poll():
        raise ValueError("Finish the current operation before publishing Dyntopo")
    if "FINISHED" not in bpy.ops.sculpt.dynamic_topology_toggle():
        raise RuntimeError("Blender did not commit dynamic topology")
    bpy.context.view_layer.update()
    if obj.use_dynamic_topology_sculpting:
        raise RuntimeError("Still editing dynamic topology")


def modifier(obj):
    return next((m for m in obj.modifiers if m.type == "MULTIRES"), None)


def _check_keys(data):
    keys = data.shape_keys
    if keys:
        shapes._guard(keys)
        shapes._layout(list(keys.key_blocks.keys()), len(data.vertices))
        if not keys.use_relative or not keys.key_blocks:
            raise ValueError("Multires requires relative shape keys")


def _check(obj, level):
    if (obj.type != "MESH" or obj.library or obj.data.library or
            obj.data.is_editmode or obj.data.users - int(obj.data.use_fake_user) != 1):
        raise ValueError("Multires requires a local single-user mesh")
    _check_keys(obj.data)
    if any(m.type != "MULTIRES" for m in obj.modifiers) or len(obj.modifiers) > 1:
        raise ValueError("Use a standalone Multires modifier")
    mod = modifier(obj)
    if mod and mod.is_external:
        raise ValueError("Pack external Multires displacements first")
    if type(level) is not int or not 0 <= level <= MAX_LEVELS:
        raise ValueError("Unsupported Multires level count")
    data = obj.data
    if not data.polygons or len(data.loops) * (4 ** max(level - 1, 0)) > MAX_VERTS:
        raise ValueError("Multires needs a surface within the resolution limit")


def _identity(data):
    # Hash native connectivity directly. Building wire blocks only to
    # immediately unpack them wastes both CPU time and transient buffers.
    counts = mesh._counts(data)
    indices = np.empty(mesh._topology_bytes(counts) // 4, "<i4")
    mesh._indices(data, indices, "foreach_get")
    return [counts, hashlib.sha256(indices).hexdigest()]


def _signature(topology):
    # Derive from uncompressed connectivity so zlib revisions can differ.
    indices = mesh.column_bytes(topology["data"], mesh._topology_bytes(topology["counts"]))
    return [topology["counts"], hashlib.sha256(indices).hexdigest()]


@contextmanager
def temporary(data, *, remove=True):
    """Use only owned data. No user selection, active layer or mode changes."""
    obj = bpy.data.objects.new(".BlendTogether-surface", data)
    try:
        bpy.context.scene.collection.objects.link(obj)
        yield obj
    finally:
        bpy.data.objects.remove(obj, do_unlink=True)
        if remove and not data.users:
            bpy.data.meshes.remove(data)


def _coords(obj):
    bpy.context.view_layer.update()
    evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
    data = evaluated.data
    if not 0 < len(data.vertices) <= MAX_VERTS:
        raise ValueError("Multires vertex limit exceeded")
    positions = np.empty((len(data.vertices), 3), "<f4")
    data.vertices.foreach_get("co", positions.ravel())
    if not np.isfinite(positions).all():
        raise ValueError("Non-finite Multires coordinates")
    return positions


def _clone(proxy, mod):
    clone = proxy.modifiers.new(mod.name, "MULTIRES")
    for key in OPTIONS:
        if hasattr(mod, key):
            setattr(clone, key, getattr(mod, key))
    if clone.total_levels != mod.total_levels:
        raise ValueError("Failed to read Multires grids")
    clone.levels = mod.total_levels
    return clone


def _surface(obj, mod):
    if obj.mode == "OBJECT" and mod.show_viewport and mod.levels == mod.total_levels:
        return _coords(obj)
    # Sculpt mode exposes the base cage in the evaluated mesh. Make a private
    # copy with its own displacement grids and evaluate it at full detail.
    with temporary(obj.data.copy()) as proxy:
        _clone(proxy, mod)
        return _coords(proxy)


def _cage(data):
    count = len(data.vertices)
    if not 0 < count <= MAX_VERTS:
        raise ValueError("Multires cage vertex limit exceeded")
    values = np.empty(3 * count, "<f4")
    data.vertices.foreach_get("co", values)
    if not np.isfinite(values).all():
        raise ValueError("Non-finite Multires cage")
    if data.shape_keys:
        basis = np.empty_like(values)
        shapes._points(data.shape_keys.reference_key).foreach_get("co", basis)
        if not np.array_equal(basis, values):
            raise ValueError("Multires cage differs from the reference shape")
    return values


def _reference(state, cage):
    if "cage" not in state:
        return None
    raw = mesh._unpack(state["cage"], cage.nbytes)
    frame = np.frombuffer(raw, "<f4")
    if not np.isfinite(frame).all():
        raise ValueError("Non-finite reference cage")
    return None if np.array_equal(frame, cage) else frame


def _set_cage(data, positions):
    # Call only on temporary data or a single-user mesh in Object Mode.
    data.vertices.foreach_set("co", positions)
    if data.shape_keys:
        shapes._points(data.shape_keys.reference_key).foreach_set("co", positions)
        data.shape_keys.update_tag()
    data.update()


def _isolate_basis(obj):
    # Evaluate grids independently of the current sliders, animation and
    # local active key. Never send these transient view settings to peers.
    if obj.data.shape_keys:
        obj.active_shape_key_index = 0
        obj.show_only_shape_key = True


def _stable_blocks(state, points, previous):
    # A native reshape round trip can shift individual coordinates by a
    # handful of float32 ULPs. Don't echo those changes to the other clients.
    old = previous if previous.get("topology") == state["topology"] else {}
    mesh._position_blocks(state, points.ravel(), old)
    for start in range(0, len(points), mesh.CHUNK):
        key = f"p:{start // mesh.CHUNK}"
        if key not in old or state[key] == old[key]:
            continue
        block = points[start:start + mesh.CHUNK].ravel()
        prior = np.frombuffer(mesh._unpack(old[key], block.nbytes), "<f4")
        same = np.isclose(block, prior, rtol=5e-7, atol=2e-7)
        if same.all():
            state[key] = old[key]
        elif same.any():
            state[key] = mesh._pack(np.where(same, prior, block))


def _capture(obj, mod, previous, *, private=False):
    """Express the displaced surface in the room's original cage frame.

    Moving a cage point changes the evaluated positions of many subdivided
    vertices, but not their displacement grids. Holding the frame constant
    lets native Blender apply the moving cage separately from sculpt edits.
    """
    identity = _identity(obj.data)
    if not previous or previous["topology"][0] != identity:
        previous = {}
    cage = _cage(obj.data)
    frame = _reference(previous, cage)
    state = {"name": mod.name,
             "cage": previous.get("cage") or mesh._pack(cage),
             "settings": {key: getattr(mod, key) for key in OPTIONS + LEVELS if hasattr(mod, key)}}
    if private:
        _isolate_basis(obj)
        if frame is not None:
            _set_cage(obj.data, frame)
        mod.levels = mod.total_levels
        points = _coords(obj)
    elif frame is None and not obj.data.shape_keys:
        points = _surface(obj, mod)
    else:
        with temporary(obj.data.copy()) as proxy:
            _clone(proxy, mod)
            _isolate_basis(proxy)
            if frame is not None:
                _set_cage(proxy.data, frame)
            points = _coords(proxy)
    state["topology"] = [identity, mod.total_levels, len(points)]
    _stable_blocks(state, points, previous)
    return state


def capture(obj, previous=None):
    mod = modifier(obj)
    if not mod:
        return None
    if obj.mode == "EDIT":
        from . import editmultires
        return editmultires.capture(obj, previous)
    _check(obj, mod.total_levels)
    return _capture(obj, mod, previous)


def reshape(obj, mod, positions):
    """Write coordinates through the Multires API, never flattening the cage."""
    if obj.mode != "OBJECT":
        raise ValueError("Return to Object Mode for Multires changes")
    if _coords(obj).shape != positions.shape:
        raise ValueError("Multires surface has different vertex count")
    _reshape_checked(obj, mod, positions)


def _reshape_checked(obj, mod, positions):
    """Write immediately after checking the evaluated surface dimensions."""
    with temporary(bpy.data.meshes.new(".BlendTogether-high")) as source:
        source.data.vertices.add(len(positions))
        source.data.vertices.foreach_set("co", positions.ravel())
        source.data.update()
        bpy.context.view_layer.update()
        with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj, source],
                                       selected_editable_objects=[obj, source]):
            if "FINISHED" not in bpy.ops.object.multires_reshape(modifier=mod.name):
                raise ValueError("Multires reshape failed")
    obj.data.update()
    bpy.context.view_layer.update()


def apply(obj, state, previous=None):
    if obj.mode == "EDIT":
        from . import editmultires
        editmultires.apply(obj, state, previous)
        return
    if obj.mode != "OBJECT" or bpy.context.mode != "OBJECT":
        raise ValueError("Return to Object Mode for Multires changes")
    if not state:
        if modifier(obj):
            raise ValueError("Remove Multires locally to discard displacements")
        return
    _apply(obj, state)


def _subdivide(obj, mod, level):
    with bpy.context.temp_override(active_object=obj, object=obj, selected_objects=[obj],
                                   selected_editable_objects=[obj]):
        for _ in range(level - mod.total_levels):
            if "FINISHED" not in bpy.ops.object.multires_subdivide(modifier=mod.name):
                raise ValueError("Multires subdivision failed")
    if mod.total_levels != level:
        raise ValueError("Unexpected Multires level count")
    mod.levels = level


def _close_surface(actual, expected, *, rtol, atol):
    # Bound NumPy's temporary tolerance and difference arrays on large grids.
    block = 32768
    return actual.shape == expected.shape and all(
        np.allclose(actual[i:i + block], expected[i:i + block], rtol=rtol, atol=atol)
        for i in range(0, len(actual), block))


def _verify_surface(obj, points):
    if not _close_surface(_coords(obj), points, rtol=2e-6, atol=1e-6):
        raise ValueError("Multires detail differs on the staged surface")


def _apply(obj, state, *, verify=False):
    signature, level, n = state["topology"]
    _check(obj, level)
    if signature != _identity(obj.data) or type(n) is not int or not 0 < n <= MAX_VERTS:
        raise ValueError("Incompatible Multires base topology")
    mod = modifier(obj)
    if mod and mod.total_levels > level:
        raise ValueError("Cannot discard local higher levels")
    settings = state["settings"]
    if any(type(settings[k]) is not int or not 0 <= settings[k] <= level for k in LEVELS):
        raise ValueError("Invalid Multires display levels")
    if type(settings.get("quality")) is not int or not 1 <= settings["quality"] <= 10:
        raise ValueError("Invalid Multires quality")
    points = mesh._read_positions(None, [n], state, None).reshape(-1, 3)
    cage = _cage(obj.data)
    frame = _reference(state, cage)
    if not mod:
        mod = obj.modifiers.new("Multires", "MULTIRES")
    mod.name = state["name"]
    for k in OPTIONS:
        if k in settings and hasattr(mod, k):
            setattr(mod, k, settings[k])
    shown = mod.show_viewport
    active, pinned = obj.active_shape_key_index, obj.show_only_shape_key
    try:
        _isolate_basis(obj)
        mod.show_viewport = True
        _subdivide(obj, mod, level)
        if frame is not None:
            # Reshape exactly once, in the reference frame. Reprojecting
            # through a second high surface loses detail at extraordinary
            # vertices. Edit Mode always reaches here with a private proxy.
            _set_cage(obj.data, frame)
        if level:
            surface = _coords(obj)
            if surface.shape != points.shape:
                raise ValueError("Multires surface has different vertex count")
            if not _close_surface(surface, points, rtol=5e-7, atol=2e-7):
                del surface
                # The current evaluated surface was just checked above.
                # Reading every coordinate again costs a full dense buffer.
                _reshape_checked(obj, mod, points)
                if verify:
                    _verify_surface(obj, points)
                return True
        elif verify:
            _verify_surface(obj, points)
        return False
    finally:
        if frame is not None:
            _set_cage(obj.data, cage)
        if obj.data.shape_keys:
            obj.active_shape_key_index = active
            obj.show_only_shape_key = pinned
        if mod.show_viewport != shown:
            mod.show_viewport = shown
        for k in LEVELS:
            desired = min(settings[k], mod.total_levels)
            if getattr(mod, k) != desired:
                setattr(mod, k, desired)
