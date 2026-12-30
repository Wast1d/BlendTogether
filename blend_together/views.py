# SPDX-License-Identifier: GPL-3.0-or-later
"""Read the sender's working view and draw transient overlays in receiver pixels."""

import math

import bpy
from mathutils import Vector

_CORNERS = ((-1, -1), (1, -1), (1, 1), (-1, 1))
_DARK = (0.008, 0.012, 0.024, 0.92)


def _valid(v):
    return len(v) == 3 and all(math.isfinite(x) and abs(x) <= 1e9 for x in v)


def _plane(origin, ray, through, normal):
    denom = normal.dot(ray)
    if abs(denom) > 1e-6:
        t = normal.dot(through - origin) / denom
        if t >= 0:
            return origin + t * ray
    return None


def _placement(context, rv3d, origin, ray, forward, distance):
    scene = context.scene
    tools = scene.tool_settings
    obj = context.active_object
    pencil = (obj and obj.type in {"GPENCIL", "GREASEPENCIL"} and
              obj.mode in {"PAINT_GPENCIL", "PAINT_GREASE_PENCIL"})
    placement = tools.gpencil_stroke_placement_view3d if pencil else None
    if not pencil or placement == "SURFACE":
        try:
            deps = context.evaluated_depsgraph_get()
            hit, point, normal, _, target, _ = scene.ray_cast(deps, origin, ray, distance=distance)
            if hit and (not target or target.visible_get()):
                if pencil:
                    point += normal * tools.gpencil_surface_offset
                return point, True
        except RuntimeError:
            pass  # The depsgraph can become unavailable between two modal events.
    if pencil:
        # Project onto the drawing plane even if a solid mesh sits in front.
        # Snapping to another stroke is only approximated by this plane.
        lock = tools.gpencil_sculpt.lock_axis
        through = scene.cursor.location if placement == "CURSOR" else obj.matrix_world.translation
        normal = forward
        if lock == "CURSOR":
            normal = scene.cursor.matrix.col[2].xyz
        elif lock in {"AXIS_X", "AXIS_Y", "AXIS_Z"}:
            normal = obj.matrix_world.col["XYZ".index(lock[-1])].xyz.normalized()
        point = _plane(origin, ray, through, normal)
        if point is not None:
            return point, False
    # Empty space has no unique depth. Preserve the exact cursor ray at the
    # sender's pivot, with a fallback for a camera whose pivot is behind it.
    point = _plane(origin, ray, rv3d.view_location, forward)
    if point is None or (point - origin).length_squared < 1e-10:
        point = origin + ray * max(0.1, rv3d.view_distance)
    return point, False


def _sample(context, region, rv3d, xy):
    world = rv3d.view_matrix.inverted()
    projection = rv3d.window_matrix.inverted()
    forward = -world.col[2].xyz.normalized()
    eye = world.translation.copy()

    def unproject(u, v, depth):
        p = projection @ Vector((u, v, depth, 1.0))
        return p.xyz / p.w

    # A short wire camera, sized relative to the sender's zoom. Its top edge
    # and up marker follow view roll, even when the recipient orbits the scene.
    frame = [unproject(u, v, 0) for u, v in _CORNERS]
    if rv3d.is_perspective:
        depth = max(0.01, rv3d.view_distance * 0.12)
        corners = [world @ (p * (-depth / p.z)) for p in frame]
    else:
        span = (frame[1] - frame[0]).length
        if rv3d.view_perspective != "CAMERA":
            # A parallel projection has no finite eye. Use a virtual viewpoint.
            eye = rv3d.view_location - forward * (span * 0.55)
        corners = [eye + world.to_3x3() @ Vector((p.x * 0.12, p.y * 0.12, -span * 0.1))
                   for p in frame]
    if not all(_valid(v) for v in (eye, *corners)):
        return {}
    result = {"eye": list(eye), "corners": [list(c) for c in corners]}
    if xy is None or not (0 <= xy[0] < region.width and 0 <= xy[1] < region.height):
        return result

    # Unproject both clipping planes. Starting at the actual near plane avoids
    # picking a surface behind an orthographic render camera.
    u, v = 2 * xy[0] / region.width - 1, 2 * xy[1] / region.height - 1
    near = unproject(u, v, -1)
    # A distant far clip can round to infinity in a float projection.
    far = projection @ Vector((u, v, 1, 1))
    origin = world @ near
    ray = (world.to_3x3() @ near).normalized() if rv3d.is_perspective else forward
    distance = (far.xyz / far.w - near).length if far.w > 1e-10 else 1e9
    point, hit = _placement(context, rv3d, origin, ray, forward, distance)
    if _valid(point):
        result.update(point=list(point), hit=hit)
    return result


def sample(context, region, rv3d, xy):
    """Return a JSON-ready view. xy is in WINDOW-region pixels or None."""
    if not region or not rv3d or region.width <= 0 or region.height <= 0:
        return {}
    try:
        return _sample(context, region, rv3d, xy)
    except (ValueError, ZeroDivisionError, ReferenceError, OverflowError):
        return {}  # Window resized, projection singular or editor just closed.


def _project(region, matrix, position):
    clip = matrix @ Vector((*position, 1.0))
    if clip.w <= 1e-6 or abs(clip.z) > clip.w:
        return None
    x = (1 + clip.x / clip.w) * region.width * 0.5
    y = (1 + clip.y / clip.w) * region.height * 0.5
    if math.isfinite(x) and math.isfinite(y):
        return x, y
    return None


def _visible(region, xy):
    return xy is not None and 0 <= xy[0] < region.width and 0 <= xy[1] < region.height


def _paint(triangles):
    # All lines, fills and borders use one triangle batch. No global OpenGL
    # line-width settings or scene objects are needed in POST_PIXEL.
    if not triangles:
        return
    import gpu
    from gpu_extras.batch import batch_for_shader

    shader = gpu.shader.from_builtin("SMOOTH_COLOR")
    coords = [(x, y, 0) for _, verts in triangles for x, y in verts]
    colors = [color for color, verts in triangles for _ in verts]
    batch = batch_for_shader(shader, "TRIS", {"pos": coords, "color": colors})
    blend = gpu.state.blend_get()
    depth = gpu.state.depth_test_get()
    try:
        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        batch.draw(shader)
    finally:
        gpu.state.depth_test_set(depth)
        gpu.state.blend_set(blend)


def _line(triangles, a, b, color, width):
    if a is None or b is None:
        return
    a, b = Vector(a), Vector(b)
    delta = b - a
    if delta.length_squared < 1e-6:
        return
    offset = Vector((-delta.y, delta.x)).normalized() * (width * 0.5)
    triangles.append((color, (a - offset, b - offset, b + offset,
                              a - offset, b + offset, a + offset)))


def _box(triangles, x, y, w, h, color):
    a, b, c, d = (x, y), (x + w, y), (x + w, y + h), (x, y + h)
    triangles.append((color, (a, b, c, a, c, d)))


def _finish(region, triangles, xy, name, color, scale):
    """Paint the overlay, keeping a single small identity tag inside its region."""
    import blf

    label = "".join(c for c in name if c.isprintable())
    if len(label) > 30:
        label = label[:14] + "…" + label[-15:]
    if not label or not _visible(region, xy):
        _paint(triangles)
        return
    blf.size(0, round(12 * scale))
    width = blf.dimensions(0, label)[0] + 14 * scale
    height = 21 * scale
    x = min(max(2, region.width - width - 2), xy[0] + 13 * scale)
    y = max(2, xy[1] - 25 * scale)
    _box(triangles, x, y, width, height, _DARK)
    _box(triangles, x, y, 3 * scale, height, color)
    _paint(triangles)
    blf.position(0, round(x + 8 * scale), round(y + 6 * scale), 0)
    blf.color(0, 1, 1, 1, 1)
    blf.draw(0, label)


def _pointer(triangles, xy, color, scale):
    # The tip is the precise point of contact. The ring leaves its center clear.
    x, y = xy
    ring = [(x + 5 * scale * math.cos(i * math.pi / 10),
             y + 5 * scale * math.sin(i * math.pi / 10)) for i in range(20)]
    for shade, width in ((_DARK, 3.5), (color, 1.8)):
        for i, p in enumerate(ring):
            _line(triangles, ring[i - 1], p, shade, scale * width)
    for shade, size in ((_DARK, 1.16), (color, 1.0)):
        s = size * scale
        triangles.append((shade, (xy, (x + 15 * s, y - 5 * s), (x + 6 * s, y - 13 * s))))


def marker(xy, name, color):
    """Draw a peer pointer in any editor's POST_PIXEL callback."""
    region = bpy.context.region
    if bpy.app.background or not region or not _visible(region, xy):
        return
    triangles = []
    scale = max(1.0, bpy.context.preferences.system.ui_scale)
    _pointer(triangles, xy, color, scale)
    _finish(region, triangles, xy, name, color, scale)


def _caret(xy, height, color, scale):
    x, y = xy
    top = (x, y + height)
    triangles = []
    _line(triangles, xy, top, _DARK, 4 * scale)
    _line(triangles, xy, top, color, 2 * scale)
    _box(triangles, x - 2 * scale, top[1] - scale, 4 * scale, 2 * scale, color)
    return triangles


def caret(xy, height, name, color):
    """Mark a Text Editor insertion position from its baseline up in pixels."""
    region = bpy.context.region
    if bpy.app.background or not region or not _visible(region, xy):
        return
    scale = max(1.0, bpy.context.preferences.system.ui_scale)
    _finish(region, _caret(xy, height, color, scale), xy, name, color, scale)


def _overlay(region, rv3d, payload, color, show_view, show_pointer, scale):
    matrix = rv3d.perspective_matrix
    triangles = []
    label = None

    def project(p):
        return _project(region, matrix, p)

    if show_view and payload.get("eye") and len(payload.get("corners", ())) == 4:
        eye = project(payload["eye"])
        corners = [Vector(p) for p in payload["corners"]]
        base = (corners[3] + corners[2]) * 0.5
        side = (corners[2] - corners[3]) * 0.15
        up = base + (corners[3] - corners[0]) * 0.22
        box = [project(p) for p in corners]
        segments = [(box[i - 1], p) for i, p in enumerate(box)] + [(eye, p) for p in box]
        segments.extend(((project(base - side), project(up)), (project(up), project(base + side))))
        if _visible(region, eye) or any(_visible(region, p) for p in box):
            for shade, width in ((_DARK, 3.2), (color, 1.6)):
                for a, b in segments:
                    _line(triangles, a, b, shade, scale * width)
            label = eye if _visible(region, eye) else next(p for p in box if _visible(region, p))
    if show_pointer and payload.get("point"):
        xy = project(payload["point"])
        if _visible(region, xy):
            _pointer(triangles, xy, color, scale)
            label = xy
    return triangles, label


def draw(context, payload, name, color, show_view, show_pointer):
    """Project a peer's pose through this viewport, independent of its zoom."""
    region, rv3d = context.region, context.region_data
    if bpy.app.background or not region or not rv3d:
        return
    scale = max(1.0, context.preferences.system.ui_scale)
    triangles, label = _overlay(region, rv3d, payload, color, show_view, show_pointer, scale)
    if triangles:
        _finish(region, triangles, label, name, color, scale)
