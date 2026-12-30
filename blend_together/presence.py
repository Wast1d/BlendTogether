# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-room overlays. Never create scene objects, read keys or move a camera."""

import hashlib
import time

import bpy
from mathutils import Quaternion, Vector

from . import views

EDITORS = {"VIEW_3D": bpy.types.SpaceView3D, "TEXT_EDITOR": bpy.types.SpaceTextEditor,
           "NODE_EDITOR": bpy.types.SpaceNodeEditor, "IMAGE_EDITOR": bpy.types.SpaceImageEditor}
PALETTE = ((0.15, 0.84, 1, 1), (1, 0.54, 0.16, 1), (0.82, 0.52, 1, 1),
           (0.27, 0.99, 0.60, 1), (1, 0.36, 0.54, 1), (1, 0.86, 0.27, 1))


def color(uid):
    return PALETTE[int.from_bytes(hashlib.sha256(uid.encode()).digest()[:2], "big") % len(PALETTE)]


def editor_key(space):
    # Names are local matching keys. Do not transmit file paths, source, or
    # keystrokes, including for text blocks that contain scripts.
    if space.type == "TEXT_EDITOR":
        block = space.text
    elif space.type == "IMAGE_EDITOR":
        block = space.image
    elif space.type == "NODE_EDITOR":
        block = space.edit_tree
    else:
        return None
    if not block:
        return None
    names = [space.type, block.name]
    if space.type == "NODE_EDITOR":
        names.append(space.tree_type)
        if getattr(block, "is_embedded_data", True):
            owner = space.id
            names.extend((type(owner).__name__, getattr(owner, "name", "")))
    return hashlib.sha256("\0".join(names).encode()).hexdigest()[:32]


def editor_sample(space, region, xy, scale):
    target = editor_key(space)
    if not target:
        return {}
    sample = dict(editor=space.type, target=target)
    if space.type == "TEXT_EDITOR":
        block = space.text
        sample["caret"] = [block.select_end_line_index, block.select_end_character]
        # Send the mouse relative to the insertion point in font units.
        # This keeps the pointer separate from the caret when the view scrolls.
        if space.visible_lines > 0:
            anchor = space.region_location_from_cursor(*sample["caret"])
            unit = max(1.0, space.font_size * (scale or 1.0))
            offset = [(a - b) / unit for a, b in zip(xy, anchor)]
            if all(abs(n) < 1e5 for n in offset):
                sample["offset"] = offset
    else:
        unit = (scale or 1.0) if space.type == "NODE_EDITOR" else 1.0
        sample["xy"] = [value / unit for value in region.view2d.region_to_view(*xy)]
    return sample


def editor_position(space, region, payload, scale, *, mouse=False):
    if (payload.get("editor") != space.type or
            payload.get("target") != editor_key(space)):
        return None
    if space.type == "TEXT_EDITOR":
        line, column = payload["caret"]
        if line >= len(space.text.lines) or column > len(space.text.lines[line].body):
            return None
        xy = space.region_location_from_cursor(line, column)
        if mouse:
            if "offset" not in payload:
                return None
            unit = max(1.0, space.font_size * (scale or 1.0))
            xy = [a + unit * b for a, b in zip(xy, payload["offset"])]
    else:
        unit = (scale or 1.0) if space.type == "NODE_EDITOR" else 1.0
        x, y = payload["xy"]
        xy = region.view2d.view_to_region(x * unit, y * unit, clip=False)
    if 0 <= xy[0] < region.width and 0 <= xy[1] < region.height:
        return tuple(xy)
    return None


def view_pose(rv, eye, space=None):
    rotation = rv.view_matrix.inverted().to_quaternion().normalized()
    distance = max(0.001, float(rv.view_distance))
    if rv.view_perspective == "CAMERA":
        focus = Vector(eye) + rotation @ Vector((0, 0, -distance))
    else:
        focus = rv.view_location
    result = dict(rotation=list(rotation), distance=distance, focus=list(focus),
                  ortho=not rv.is_perspective)
    if rv.view_perspective == "CAMERA":
        camera = getattr(space, "camera", None) or bpy.context.scene.camera
        if camera and camera.type == "CAMERA":
            result["lens"] = max(1.0, min(250.0, camera.data.lens))
            if camera.data.type == "ORTHO":
                result["distance"] = camera.data.ortho_scale * result["lens"] / 72
    elif space:
        result["lens"] = space.lens
    return result


def align(rv, pose, space=None):
    # Called only by the explicit 'Match view' button. Exit local camera
    # framing first, so even Lock Camera to View cannot move the scene camera.
    if rv.lock_rotation or "rotation" not in pose:
        raise ValueError("This view is locked or unavailable")
    rv.view_perspective = "ORTHO" if pose["ortho"] else "PERSP"
    if "lens" in pose:
        if space is None:
            space = next((a.spaces.active for a in bpy.context.screen.areas
                          if a.type == "VIEW_3D" and a.spaces.active.region_3d == rv), None)
        if space:
            space.lens = pose["lens"]
    rv.view_rotation = Quaternion(pose["rotation"]).normalized()
    rv.view_location = pose["focus"]
    rv.view_distance = pose["distance"]
    # Blender refreshes the projection on the next area redraw.


def contains(rect, x, y):
    return (rect.width > 1 and rect.height > 1 and rect.x <= x < rect.x + rect.width
            and rect.y <= y < rect.y + rect.height)


def region_at(window, x, y):
    for area in window.screen.areas:
        if area.type not in EDITORS or not contains(area, x, y):
            continue
        # The sidebar and tool shelf may overlap a WINDOW region.
        if any(r.type != "WINDOW" and contains(r, x, y) for r in area.regions):
            return None
        for region in area.regions:
            if region.type == "WINDOW" and contains(region, x, y):
                return area, region, (x - region.x, y - region.y)
    return None


class BT_OT_observe_pointer(bpy.types.Operator):
    """Observe mouse coordinates only in this Blender window."""
    bl_idname = "blend_together.observe_pointer"
    bl_label = "BlendTogether pointer"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        from . import ui
        if not ui.active or not getattr(ui.active, "tracker", None):
            return {"CANCELLED"}
        self.tracker = ui.active.tracker
        self.window = context.window.as_pointer()
        if self.window in self.tracker.windows:
            return {"CANCELLED"}
        self.tracker.windows.add(self.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if self.tracker.closed:
            return {"CANCELLED", "PASS_THROUGH"}
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE", "LEFTMOUSE", "PEN", "ERASER"}:
            self.tracker.mouse = self.window, event.mouse_x, event.mouse_y
        elif event.type == "WINDOW_DEACTIVATE":
            if self.tracker.mouse and self.tracker.mouse[0] == self.window:
                self.tracker.mouse = None
        return {"PASS_THROUGH"}

    def cancel(self, context):
        if hasattr(self, "tracker"):
            self.tracker.windows.discard(self.window)


class BT_OT_match_view(bpy.types.Operator):
    """Match this artist's view once, without moving the render camera"""
    bl_idname = "blend_together.match_view"
    bl_label = "Match view"
    bl_options = {"INTERNAL"}
    peer: bpy.props.StringProperty(options={"SKIP_SAVE"})

    def execute(self, context):
        from . import ui
        if not ui.active or context.area.type != "VIEW_3D":
            return {"CANCELLED"}
        space = context.space_data
        try:
            if space.lock_object or space.lock_cursor or space.region_quadviews:
                raise ValueError("Unlock the view and leave Quad View first")
            align(space.region_3d, ui.active.visuals.get(self.peer, {}), space)
        except (ValueError, RuntimeError) as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        context.area.tag_redraw()
        return {"FINISHED"}


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in EDITORS:
                area.tag_redraw()


class Tracker:
    def __init__(self, room):
        self.room = room
        self.next_sample = self.next_watch = 0
        self.last_draw = self.sharing = None
        self.closed = False
        self.mouse = None
        self.view = None
        self.windows = set()
        self.handlers = []
        self.cached = None

    def start(self):
        if not bpy.app.background:
            for space in EDITORS.values():
                token = space.draw_handler_add(self.draw, (), "WINDOW", "POST_PIXEL")
                self.handlers.append((space, token))

    def close(self):
        self.closed = True
        self.room = None
        for space, token in self.handlers:
            try:
                space.draw_handler_remove(token, "WINDOW")
            except (ValueError, ReferenceError, RuntimeError):
                pass
        self.handlers.clear()
        if not bpy.app.background:
            redraw()

    def sample(self, windows, settings):
        result = {}
        if not settings.share_view and not settings.share_pointer:
            return result
        target = None
        if self.mouse:
            key, x, y = self.mouse
            window = windows.get(key)
            target = region_at(window, x, y) if window else None
        xy = None
        if target:
            area, region, pos = target
            if area.type == "VIEW_3D":
                self.view = (key, area.as_pointer(), region.as_pointer())
                if settings.share_pointer:
                    xy = pos
            elif settings.share_pointer:
                scale = bpy.context.preferences.system.ui_scale
                result.update(editor_sample(area.spaces.active, region, pos, scale))
        if not settings.share_view and xy is None:
            return result
        candidates = [(window, area, region) for window in windows.values()
                      for area in window.screen.areas if area.type == "VIEW_3D"
                      for region in area.regions if region.type == "WINDOW"]
        if not candidates:
            return result
        window, area, region = next((items for items in candidates if
                                    tuple(i.as_pointer() for i in items) == self.view), candidates[0])
        with bpy.context.temp_override(window=window, area=area, region=region):
            rv = bpy.context.region_data or area.spaces.active.region_3d
            # Keep moving cursors responsive but avoid picking dense meshes
            # 25 times per second while both the mouse and view are stationary.
            key = (region.as_pointer(), region.width, region.height, xy, bpy.context.mode,
                   tuple(tuple(row) for row in rv.perspective_matrix))
            now = time.monotonic()
            if self.cached and self.cached[0] == key and now < self.cached[1]:
                raw = self.cached[2]
            else:
                raw = views.sample(bpy.context, region, rv, xy)
                self.cached = (key, now + 0.25, raw)
            if settings.share_view and "eye" in raw:
                result.update(eye=raw["eye"], corners=raw["corners"])
                result.update(view_pose(rv, raw["eye"], area.spaces.active))
            if xy is not None and "point" in raw:
                result.update(point=raw["point"], hit=raw["hit"])
        return result

    def update(self, settings):
        if self.closed:
            return
        now = time.monotonic()
        wm = bpy.context.window_manager
        sharing = (settings.share_view, settings.share_pointer)
        paused = bpy.app.background or wm.is_interface_locked or bpy.app.is_job_running("RENDER")
        if paused or sharing != self.sharing:
            self.room.visual = {}
            self.cached = None
            self.next_sample = 0
            self.sharing = sharing
        if paused:
            return
        changed = (self.room.visual_revision, settings.show_views, settings.show_pointers)
        if changed != self.last_draw:
            redraw()
            self.last_draw = changed
        if now < self.next_sample:
            return
        self.next_sample = now + 0.04
        try:
            windows = {w.as_pointer(): w for w in wm.windows}
            if now >= self.next_watch:
                self.next_watch = now + 1
                self.windows.intersection_update(windows)
                for key in windows.keys() - self.windows:
                    with bpy.context.temp_override(window=windows[key]):
                        bpy.ops.blend_together.observe_pointer("EXEC_DEFAULT")
            self.room.visual = self.sample(windows, settings)
            self.room.adapter.warnings.pop("Pointer", None)
        except (ReferenceError, RuntimeError, TypeError, ValueError, AttributeError, IndexError) as exc:
            self.room.visual = {}
            self.room.adapter.warnings["Pointer"] = str(exc)

    def draw(self):
        if self.closed:
            return
        ctx = bpy.context
        settings = ctx.window_manager.blend_together
        space = ctx.space_data
        if not settings.show_views and not settings.show_pointers:
            return
        if space.type == "VIEW_3D" and not space.overlay.show_overlays:
            return
        for uid, payload in list(self.room.visuals.items()):
            if uid not in self.room.peers:
                continue
            name = self.room.peers[uid].replace("\n", " ")[:32]
            tint = color(uid)
            try:
                if space.type == "VIEW_3D":
                    views.draw(ctx, payload, name, tint,
                               settings.show_views and "eye" in payload,
                               settings.show_pointers and "point" in payload)
                elif settings.show_pointers:
                    scale = ctx.preferences.system.ui_scale
                    xy = editor_position(space, ctx.region, payload, scale)
                    if space.type == "TEXT_EDITOR":
                        pointer = editor_position(space, ctx.region, payload, scale, mouse=True)
                        if pointer:
                            views.marker(pointer, "" if xy else name, tint)
                        if xy:
                            line, column = payload["caret"]
                            views.caret(xy, space.font_size * scale,
                                        f"{name}  {line + 1} · {column + 1}", tint)
                    elif xy:
                        views.marker(xy, name, tint)
            except (ReferenceError, RuntimeError, TypeError, ValueError, AttributeError, IndexError) as exc:
                self.room.adapter.warnings["Overlay"] = str(exc)
