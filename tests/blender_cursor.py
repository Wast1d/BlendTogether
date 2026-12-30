# SPDX-License-Identifier: GPL-3.0-or-later
"""Test pointer routing, editor mapping, scaling and the native passive operator."""

from pathlib import Path
import sys
from types import SimpleNamespace

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import presence, register, scene, unregister, ui
from blend_together.relay import check_visual
from blend_together.session import Session


def test_editors():
    region = SimpleNamespace(width=800, height=400)
    text = bpy.data.texts.new("Editor")
    text.write("stay private\n1234567")
    text.cursor_set(1, character=3)
    space = SimpleNamespace(type="TEXT_EDITOR", text=text, visible_lines=10, font_size=16,
                            region_location_from_cursor=lambda line, col: (12 + 8*col, 80 - 12*line))
    packet = check_visual(presence.editor_sample(space, region, (52, 100), 1))
    assert "private" not in repr(packet) and "Editor" not in repr(packet)
    assert packet["caret"] == [1, 3] and packet["offset"] == [1, 2]
    assert presence.editor_position(space, region, packet, 1, mouse=True) == (52, 100)
    space.region_location_from_cursor = lambda line, col: (100 + 16*col, 240 - 24*line)
    assert presence.editor_position(space, region, packet, 2) == (148, 216)
    assert presence.editor_position(space, region, packet, 2, mouse=True) == (180, 280)
    text.clear()
    assert presence.editor_position(space, region, packet, 1) is None
    target = SimpleNamespace(name="Local block")
    for kind in ("NODE_EDITOR", "IMAGE_EDITOR"):
        space = SimpleNamespace(type=kind, id=target, tree_type="ShaderNodeTree",
                                edit_tree=target, image=target)
        region.view2d = SimpleNamespace(region_to_view=lambda x, y: (2*x + 12, 2*y - 8))
        packet = check_visual(presence.editor_sample(space, region, (20, 44), 2))
        assert "Local block" not in repr(packet)
        region.view2d = SimpleNamespace(view_to_region=lambda x, y, clip: (x+10, y+5))
        expected = (36, 45) if kind == "NODE_EDITOR" else (62, 85)
        assert presence.editor_position(space, region, packet, 1) == expected
        target.name = "Different data"
        assert presence.editor_position(space, region, packet, 1) is None
        target.name = "Local block"


def test_context_and_lens():
    ctx = bpy.context
    material, world = ctx.object.active_material, ctx.scene.world
    world.name = material.name

    def editor(owner, tree):
        return SimpleNamespace(type="NODE_EDITOR", tree_type=tree.bl_idname, id=owner, edit_tree=tree)

    assert presence.editor_key(editor(material, material.node_tree)) != presence.editor_key(
        editor(world, world.node_tree))
    group = bpy.data.node_groups.new("Shared", "ShaderNodeTree")
    assert presence.editor_key(editor(material, group)) == presence.editor_key(editor(material.copy(), group))
    space = next(a.spaces.active for a in ctx.screen.areas if a.type == "VIEW_3D")
    camera = ctx.scene.camera
    camera.data.lens = 18
    ctx.view_layer.update()
    world = camera.matrix_world.copy()
    source = SimpleNamespace(view_matrix=world.inverted(), view_distance=10,
                             view_perspective="CAMERA", is_perspective=True)
    pose = presence.view_pose(source, list(world.translation))
    presence.align(space.region_3d, pose, space)
    assert space.lens == 18 and camera.matrix_world == world


def test_observer():
    ctx = bpy.context
    room = SimpleNamespace(adapter=scene.Scene(ctx.scene))
    room.tracker = presence.Tracker(room)
    ui.active = room
    settings = ctx.window_manager.blend_together
    window = ctx.window
    win = window.as_pointer()
    try:
        # Even in a factory background process the window manager can register
        # a passive event observer. It must not be mistaken for an edit tool.
        with ctx.temp_override(window=window):
            assert bpy.ops.blend_together.observe_pointer("EXEC_DEFAULT") == {"RUNNING_MODAL"}
            assert bpy.ops.blend_together.observe_pointer("EXEC_DEFAULT") == {"CANCELLED"}
        assert room.tracker.windows == {win}
        assert Session.modal_state(ctx.window_manager) == (False, False)
        assert any(o.bl_idname == "BLEND_TOGETHER_OT_observe_pointer" for o in window.modal_operators)
        observer = SimpleNamespace(tracker=room.tracker, window=win)
        for event in (SimpleNamespace(type="MOUSEMOVE", mouse_x=5, mouse_y=5),
                      SimpleNamespace(type="A", unicode="a"),
                      SimpleNamespace(type="ESC")):
            assert presence.BT_OT_observe_pointer.modal(observer, ctx, event) == {"PASS_THROUGH"}
        assert room.tracker.mouse == (win, 5, 5)
        presence.BT_OT_observe_pointer.modal(observer, ctx, SimpleNamespace(type="WINDOW_DEACTIVATE"))
        assert room.tracker.mouse is None
        area = next(a for a in ctx.screen.areas if a.type == "VIEW_3D")
        header = next(r for r in area.regions if r.type == "HEADER")
        assert presence.region_at(window, header.x+3, header.y+3) is None
        assert "point" not in room.tracker.sample({win: window}, settings)
        settings.share_view = settings.share_pointer = False
        assert room.tracker.sample({win: window}, settings) == {}
        room.visual = {"caret": [0, 0]}
        room.tracker.update(settings)
        assert not room.visual
    finally:
        room.tracker.close()
        ui.active = None


assert bpy.app.background
register()
try:
    test_editors()
    test_context_and_lens()
    test_observer()
finally:
    unregister()
print("Pointer observer, privacy, text, image and node projections passed")
