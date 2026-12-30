# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene transactions, opt-in channels, local recovery and identity checks."""
import copy
import json
from pathlib import Path
import sys
import tempfile

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import scene, shared, sync


def reset(**options):
    bpy.ops.wm.read_factory_settings(use_empty=False)
    return scene.Scene(bpy.context.scene, **options), bpy.context.object


def shot(adapter):
    bpy.context.view_layer.update()
    return json.loads(json.dumps(adapter.capture({}, full=True), allow_nan=False))


def replay(adapter, before, state):
    delta = sync.difference(before, state)
    topics = set(delta["changes"]) | set(delta["drop"]) | set(delta["remove"])
    adapter.apply(sync.updated(before, delta), topics, before)
    return topics


def prepare(case):
    adapter, cube = reset()
    if case == "apply":
        cube.modifiers.new("Expand", "ARRAY").count = 3
        cube.vertex_groups.new(name="Skin").add([0, 2, 3], 0.75, "REPLACE")
    elif case == "convert":
        bpy.ops.object.text_add()
        cube.parent = bpy.context.object
    elif case == "swap":
        bpy.ops.mesh.primitive_cube_add(location=(3, 0, 0))
        bpy.context.object.name = "Second"
        bpy.context.object.parent = cube
    elif case == "rename":
        cube.shape_key_add(name="Basis")
        cube.shape_key_add(name="Smile").data[1].co.x = 2.5
    return adapter, cube, shot(adapter)


def transact(case):
    host, cube, base = prepare(case)
    if case == "apply":
        assert bpy.ops.object.modifier_apply(modifier="Expand") == {"FINISHED"}
    elif case == "convert":
        assert bpy.ops.object.convert(target="MESH") == {"FINISHED"}
    elif case == "swap":
        cube.name = "Temporary"
        bpy.context.object.name = "Cube"
        cube.name = "Second"
    elif case == "replace":
        bpy.data.objects.remove(cube, do_unlink=True)
        bpy.ops.mesh.primitive_ico_sphere_add()
        bpy.context.object.name = "Cube"
    elif case == "rename":
        cube.data.name = "Face"
    state = shot(host)
    guest, cube, local = prepare(case)
    assert base == local and base != state
    if case in {"rename", "apply"}:
        bad = copy.deepcopy(state)
        if case == "rename":
            del bad["mesh/Face"]
        else:
            del bad["skin/Cube"]
        replay(guest, local, bad)
        assert guest.failures and shot(guest) == local, (case, guest.failures)
        guest.failures.clear()
    replay(guest, local, state)
    actual = shot(guest)
    assert not guest.failures, (case, guest.failures)
    assert state == actual, (case, [k for k in state.keys() | actual.keys() if state.get(k) != actual.get(k)])
    if case == "rename":
        with tempfile.TemporaryDirectory() as folder:
            target = str(Path(folder) / "rename.blend")
            bpy.context.preferences.filepaths.file_preview_type = "NONE"
            bpy.ops.wm.save_as_mainfile(filepath=target, check_existing=False)
            bpy.ops.wm.open_mainfile(filepath=target, load_ui=False)
            data = bpy.data.objects["Cube"].data
            assert data.name == "Face" and len(data.vertices) == 8
            assert data.shape_keys.key_blocks["Smile"].data[1].co.x == 2.5
    print(case, "scene integrity passed")


def shared_channels():
    host, cube = reset(share_timeline=True, share_render=True, share_notes=True)
    sc = bpy.context.scene
    original = shot(host)
    clone = sc.camera.copy()
    clone.data = clone.data.copy()
    sc.collection.objects.link(clone)
    sc.camera = clone
    clone.data.dof.focus_object = cube
    clone.data.lens = 87
    sc.render.resolution_x, sc.render.resolution_y, sc.render.fps = 352, 480, 60
    sc.frame_set(21, subframe=0.25)
    cube.constraints.new("COPY_LOCATION").target = clone
    text = bpy.data.texts.new("Notes")
    text.write("Équipe\n二")
    private = bpy.data.texts.new("Private.py")
    private.write("outside")
    state = shot(host)
    assert "outside" not in repr(state)
    assert "notes/Notes" in state, host.warnings
    guest, cube = reset(share_timeline=True, share_render=True, share_notes=True)
    before = shot(guest)
    assert original == before
    text = bpy.data.texts.new("Notes")
    text.write("local")
    replay(guest, before, state)
    assert not guest.failures, guest.failures
    sc = bpy.context.scene
    assert sc.camera.data.dof.focus_object == cube and sc.camera.data.lens == 87
    assert cube.constraints[0].target == sc.camera
    assert cube.matrix_world.translation == sc.camera.matrix_world.translation
    assert (sc.render.resolution_x, sc.render.resolution_y, sc.render.fps) == (352, 480, 60)
    assert (sc.frame_current, sc.frame_subframe) == (21, 0.25)
    assert bpy.data.texts["Notes (before joining)"].as_string() == "local"
    assert text.as_string() == "Équipe\n二"
    assert shared.notes() == state["notes/Notes"]
    private, _ = reset()
    default = shot(private)
    optional = {"scene/playhead", "scene/render", "notes/Notes"}
    assert optional.isdisjoint(default)
    private.apply(state, optional, default)
    assert not private.failures and shot(private) == default and "Notes" not in bpy.data.texts
    protected = bpy.data.texts.new("Notes")
    protected.filepath = "//example.py"
    protected.write("local only")
    opt = scene.Scene(bpy.context.scene, share_notes=True)
    assert "notes/Notes" not in shot(opt) and opt.warnings
    opt.apply(state, ["notes/Notes"], default)
    assert opt.failures and protected.as_string() == "local only"


def private_physics():
    from blend_together import physics
    adapter, cube = reset()
    cube.modifiers.new("Private cloth", "CLOTH")
    original = shot(adapter)
    other = cube.copy()
    other.data = cube.data.copy()
    bpy.context.collection.objects.link(other)
    other.modifiers.clear()
    bpy.context.view_layer.objects.active = other
    assert bpy.ops.rigidbody.object_add() == {"FINISHED"}
    state = {"physics/Cube": physics.capture(other)}
    adapter.apply(state, state, original)
    assert not adapter.failures, adapter.failures
    assert cube.rigid_body and cube.modifiers["Private cloth"]
    adapter.apply({}, state, shot(adapter))
    assert not adapter.failures, adapter.failures
    assert not cube.rigid_body and cube.modifiers["Private cloth"]


def graph():
    host, cube = reset()
    start = shot(host)
    mod = cube.modifiers.new("Demo", "NODES")
    group = bpy.data.node_groups.new("Live Geometry", "GeometryNodeTree")
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(name="Geometry", in_out=direction, socket_type="NodeSocketGeometry")
    source = group.nodes.new("GeometryNodeMeshIcoSphere")
    source.inputs["Subdivisions"].default_value = 2
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(source.outputs[0], output.inputs[0])
    mod.node_group = group
    state = shot(host)
    guest, cube = reset()
    replay(guest, start, state)
    assert not guest.failures, guest.failures
    assert len(cube.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.vertices) == 42
    cube.modifiers.new("Keep me", "BEVEL")
    bad = copy.deepcopy(state)
    bad["group/Live Geometry"]["layout"] = ["unsupported", []]
    guest.apply(bad, {"group/Live Geometry", "object/Cube"}, shot(guest))
    assert "group/Live Geometry" in guest.failures
    assert "Keep me" in cube.modifiers and "Demo" in cube.modifiers


assert bpy.app.background and not bpy.data.filepath
for scenario in ("apply", "convert", "swap", "replace", "rename"):
    transact(scenario)
shared_channels()
private_physics()
graph()
print("Scene and optional collaboration channels passed")
