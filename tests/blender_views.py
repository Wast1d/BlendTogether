# SPDX-License-Identifier: GPL-3.0-or-later
"""Headless 3D presence and overlay geometry. No display or GPU required."""

import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import views

REGION = SimpleNamespace(width=1024, height=768)
CENTER = (512, 384)


def close(x, y, error=0.001):
    assert (Vector(x) - Vector(y)).length < error, (x, y)


def viewport(ortho=False, position=(0, 0, 6), shift=0.0, roll=0.0):
    # Use native Blender camera projection, including lens shift and aspect.
    camera = bpy.data.objects["Camera"]
    camera.data.type = "ORTHO" if ortho else "PERSP"
    camera.data.shift_x = shift
    camera.data.ortho_scale = 8
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    projection = camera.calc_matrix_camera(deps, x=REGION.width, y=REGION.height)
    eye = Vector(position)
    rotation = (-eye).to_track_quat("-Z", "Y").to_matrix().to_4x4()
    world = Matrix.Translation(eye) @ rotation @ Matrix.Rotation(roll, 4, "Z")
    view = world.inverted()
    return SimpleNamespace(
        view_matrix=view, window_matrix=projection, perspective_matrix=projection @ view,
        view_perspective="CAMERA", view_location=Vector((0, 0, 0)),
        view_distance=eye.length, is_perspective=not ortho,
    )


def sample(rv, xy):
    payload = views.sample(bpy.context, REGION, rv, xy)
    assert payload and json.loads(json.dumps(payload, allow_nan=False)) == payload
    close(payload["eye"], rv.view_matrix.inverted().translation)
    assert len(payload["corners"]) == 4
    if "point" in payload:
        close(views._project(REGION, rv.perspective_matrix, payload["point"]), xy, 0.01)
    return payload


def test_picking():
    for ortho in (False, True):
        rv = viewport(ortho)
        hit = sample(rv, CENTER)
        assert hit["hit"]
        close(hit["point"], (0, 0, 1))
        miss = sample(rv, (22, 38))
        assert not miss["hit"]
        assert abs(miss["point"][2]) < 0.001
        assert set(sample(rv, None)) == set(sample(rv, (-1, 0))) == {"eye", "corners"}
        assert views._project(REGION, rv.perspective_matrix, (0, 0, 8)) is None
        assert views._project(REGION, rv.perspective_matrix, (0, 0, -180)) is None
        sample(viewport(ortho, (3, -5, 2), 0.12, 0.4), (524, 445))
        if ortho:
            rv.view_perspective = "ORTHO"
            close(views.sample(bpy.context, REGION, rv, CENTER)["point"], (0, 0, 1))
        else:
            corners = hit["corners"]
            for point, pixel in zip(corners, ((0, 0), (1024, 0), (1024, 768), (0, 768))):
                close(views._project(REGION, rv.perspective_matrix, point), pixel)
    rv = viewport()
    rv.window_matrix = Matrix(((0,) * 4,) * 4)
    assert views.sample(bpy.context, REGION, rv, CENTER) == {}
    assert views.sample(bpy.context, REGION, None, None) == {}


def test_overlay():
    remote = sample(viewport(position=(0, 0, 2)), CENTER)
    local = viewport(position=(6, -6, 3))
    before = len(bpy.data.objects)

    def geometry(view, pointer):
        return views._overlay(REGION, local, remote, (1, 0, 0, 1), view, pointer, 1)

    assert geometry(False, False) == ([], None)
    frustum, camera_label = geometry(True, False)
    pointer, cursor_label = geometry(False, True)
    triangles, label = geometry(True, True)
    assert len(triangles) == len(pointer) + len(frustum) and frustum and pointer
    close(label, cursor_label)
    close(camera_label, views._project(REGION, local.perspective_matrix, remote["eye"]))
    close(label, views._project(REGION, local.perspective_matrix, remote["point"]))
    assert all(len(verts) % 3 == 0 and all(math.isfinite(x) for v in verts for x in v)
               for color, verts in triangles)
    saved = remote
    remote = {"point": saved["point"], "hit": True, "extra": 7}
    assert geometry(True, True) == (pointer, cursor_label)
    remote["point"] = [12, -12, 6]
    assert geometry(False, True) == ([], None)
    remote = saved
    del remote["point"]
    assert geometry(True, True) == (frustum, camera_label)
    assert geometry(False, True) == ([], None)
    assert len(bpy.data.objects) == before


def test_caret_and_state():
    from unittest.mock import Mock

    triangles = views._caret((13, 30), 12, (1, 0, 0, 1), 1)
    assert min(y for x, y in triangles[1][1]) == 30
    assert max(y for x, y in triangles[1][1]) == 42
    # Exercise graphics state cleanup on failures without a GPU context.
    state = Mock()
    state.blend_get.return_value = "NONE"
    state.depth_test_get.return_value = "LESS_EQUAL"
    fake = SimpleNamespace(state=state, shader=Mock())
    batch = Mock()
    batch.draw.side_effect = RuntimeError("draw failed")
    batches = SimpleNamespace(batch_for_shader=Mock(return_value=batch))
    with patch.dict(sys.modules, {"gpu": fake, "gpu_extras.batch": batches}):
        try:
            views._paint(triangles)
        except RuntimeError as err:
            assert str(err) == "draw failed"
        else:
            raise AssertionError("Expected failed draw")
    state.blend_set.assert_called_with("NONE")
    state.depth_test_set.assert_called_with("LESS_EQUAL")


def test_pencil():
    ctx = bpy.context
    mode = "PAINT_GREASE_PENCIL" if bpy.app.version >= (4, 3, 0) else "PAINT_GPENCIL"
    add = bpy.ops.object.grease_pencil_add if bpy.app.version >= (4, 3, 0) else bpy.ops.object.gpencil_add
    add(type="EMPTY", location=(0, 0, 0.5))
    assert bpy.ops.object.mode_set(mode=mode) == {"FINISHED"}
    try:
        rv = viewport()
        tools = ctx.scene.tool_settings
        tools.gpencil_stroke_placement_view3d = "ORIGIN"
        tools.gpencil_sculpt.lock_axis = "VIEW"
        hit = sample(rv, CENTER)
        assert not hit["hit"]
        close(hit["point"], (0, 0, 0.5))
        tools.gpencil_stroke_placement_view3d = "CURSOR"
        ctx.scene.cursor.location = (1, 1, 2)
        close(sample(rv, CENTER)["point"], (0, 0, 2))
        tools.gpencil_sculpt.lock_axis = "AXIS_Z"
        assert abs(sample(viewport(position=(4, 2, 6)), CENTER)["point"][2] - 2) < 0.001
        tools.gpencil_stroke_placement_view3d = "SURFACE"
        close(sample(rv, CENTER)["point"], (0, 0, 1))
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


if __name__ == "__main__":
    assert bpy.app.background and not bpy.data.filepath
    test_picking()
    test_overlay()
    test_caret_and_state()
    test_pencil()
    print("View frustum, surface picking, Grease Pencil planes and overlay geometry passed")
