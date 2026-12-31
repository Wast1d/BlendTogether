# SPDX-License-Identifier: GPL-3.0-or-later
"""Run via duet.py to check live lattice edits, Bézier curves and formatted text."""

import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix

sys.path.insert(0, str(Path(__file__).resolve().parent))
import blender_advanced as peer
from blender_lattice import cage, deform, positions, lattice
from peer_race import race, barrier
from blend_together import register, ui, unregister


def seed(cube):
    obj = cage("Cage")
    data = obj.data
    data.interpolation_type_u = data.interpolation_type_v = data.interpolation_type_w = "KEY_LINEAR"
    obj.vertex_groups.new(name="Falloff").add([0, 5], 0.5, "REPLACE")
    deform(cube, obj)

    ink = bpy.data.materials.new("Ink")
    accent = bpy.data.materials.new("Accent")
    curve = bpy.data.curves.new("Ribbon data", "CURVE")
    text = bpy.data.curves.new("Title data", "FONT")
    for name, data in (("Ribbon", curve), ("Title", text)):
        bpy.context.scene.collection.objects.link(bpy.data.objects.new(name, data))
        data.materials.append(ink)
        data.materials.append(accent)

    curve.dimensions = "3D"
    curve.bevel_depth = 0.0625
    spline = curve.splines.new("BEZIER")
    spline.bezier_points.add(2)
    for point, co in zip(spline.bezier_points, ((-2, 0, 0), (0, 1, 2), (2, 0, 0))):
        point.co = co
        point.handle_left_type = point.handle_right_type = "AUTO"
    spline.material_index = 1

    text.body = "Blend À"
    text.align_x = "CENTER"
    text.size = 0.75
    text.body_format[0].use_bold = True
    text.body_format[1].use_italic = True
    text.body_format[2].material_index = 1
    bpy.context.view_layer.update()


def check_objects(cube):
    modifier = cube.modifiers["Warp"]
    assert modifier.type == "LATTICE" and modifier.object == bpy.data.objects["Cage"]
    for name in ("Ribbon", "Title"):
        assert list(bpy.data.objects[name].data.materials) == [
            bpy.data.materials["Ink"], bpy.data.materials["Accent"]]
    curve = bpy.data.objects["Ribbon"].data
    assert curve.dimensions == "3D" and curve.bevel_depth == 0.0625
    spline = curve.splines[0]
    assert spline.type == "BEZIER" and spline.material_index == 1
    assert len(spline.bezier_points) == 3
    assert tuple(spline.bezier_points[1].co) == (0, 1, 2)
    assert spline.bezier_points[1].handle_right_type == "AUTO"
    text = bpy.data.objects["Title"].data
    assert text.body == "Blend À" and text.align_x == "CENTER" and text.size == 0.75
    assert text.body_format[0].use_bold and text.body_format[1].use_italic
    assert text.body_format[2].material_index == 1


def start_edit(obj, shift=False):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    if shift:
        bpy.ops.lattice.select_all(action="SELECT")
        assert bpy.ops.transform.translate(value=(0.5, 0, 0)) == {"FINISHED"}


def corner(obj, index, offset):
    assert obj.mode == "EDIT" and obj.data.is_editmode
    bpy.ops.lattice.select_all(action="DESELECT")
    obj.data.points[index].select = True
    assert bpy.ops.transform.translate(value=offset) == {"FINISHED"}


def shared_cage(session, obj, cube, initial, final):
    data = obj.data
    topic = "lattice/" + data.name
    peer.until("settled cage", lambda: not session.replica.waiting and not session.replica.pending
               and session.replica.server[topic]["p:0"][0] == -0.25)
    index = 0 if peer.host else 7
    move = (0, 0, 0.5) if peer.host else (0, 0.25, 0)
    race("corners", lambda: corner(obj, index, move))
    assert obj.mode == "EDIT" and data.is_editmode
    assert [i for i, p in enumerate(data.points) if p.select] == [index]
    assert np.allclose(positions(cube), final.ravel())
    assert lattice.capture(data) == session.replica.server[topic]

    # Different axes of the same point also commute.
    move = (0.25, 0, 0) if peer.host else (0, -0.25, 0)
    race("same-point", lambda: corner(obj, 0, move))
    final[(initial == -1).all(axis=1), :2] += (0.25, -0.25)
    assert obj.mode == "EDIT" and data.is_editmode and data.points[0].select
    assert np.allclose(positions(cube), final.ravel())
    assert lattice.capture(data) == session.replica.server[topic]
    barrier("live-check")

    # Group membership still requires Object Mode. Keep a second local edit
    # made while the incoming group is pending, then apply both on mode exit.
    if peer.host:
        bpy.ops.object.mode_set(mode="OBJECT")
        obj.vertex_groups["Falloff"].add([7], 0.625, "REPLACE")
        data.update_tag()
        bpy.context.view_layer.update()
    else:
        peer.until("deferred weights", lambda: topic in session.deferred)
        assert obj.mode == "EDIT" and len(lattice.capture(data)["groups"][0][2]) == 2
        corner(obj, 7, (0, 0, 0.125))
        bpy.ops.object.mode_set(mode="OBJECT")
    final[(initial == 1).all(axis=1), 2] += 0.125
    peer.until("accepted weights", lambda: not session.deferred and
               len(lattice.capture(data)["groups"][0][2]) == 3)
    assert obj.vertex_groups["Falloff"].weight(7) == 0.625


def modifier_bindings(session):
    # The receiver creates these objects and their bindings before the
    # incoming geometry has been written to the empty local mesh.
    if peer.host:
        bpy.ops.mesh.primitive_cube_add()
        obj = bpy.context.object
        obj.name = "Projected"
        pin = bpy.data.objects.new("Handle", None)
        bpy.context.scene.collection.objects.link(pin)
        hook = obj.modifiers.new("Pin", "HOOK")
        hook.object = pin
        hook.vertex_indices_set([0, 3, 7])
        hook.matrix_inverse = Matrix.Translation((0.125, -0.5, 0.25))
        proj = obj.modifiers.new("Project", "UV_PROJECT")
        proj.uv_layer = "UVMap"
        proj.projector_count = 2
        proj.projectors[0].object = bpy.data.objects["Camera"]
        proj.projectors[1].object = pin
        obj.modifiers.new("Sharp", "EDGE_SPLIT").split_angle = 0.125
        bpy.context.view_layer.update()
        peer.wait("projected")
    else:
        peer.until("projected cube", lambda: "Projected" in bpy.data.objects and
                   len(bpy.data.objects["Projected"].modifiers) == 3)
        obj = bpy.data.objects["Projected"]
        pin = bpy.data.objects["Handle"]
        peer.signal("projected")

    def verify(tag):
        bpy.context.view_layer.update()
        data = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
        xyz = np.asarray([tuple(v.co) for v in data.vertices])
        uv = np.asarray([tuple(elt.vector) for elt in data.uv_layers["UVMap"].uv])
        assert len(xyz) == 24 and len(uv) == 24
        packed = np.concatenate((xyz, uv), axis=1)
        np.save(peer.folder / (tag + peer.role + ".npy"), packed)
        barrier(tag)
        assert np.allclose(packed, np.load(peer.folder / (tag + peer.other + ".npy")), atol=1e-6)
        return packed

    peer.until("stack acknowledgement", lambda: not session.replica.waiting and not session.replica.pending)
    hooked, project, split = obj.modifiers
    assert hooked.object == pin and list(hooked.vertex_indices) == [0, 3, 7]
    assert project.projectors[1].object == pin and split.type == "EDGE_SPLIT"
    before = verify("projected-before")

    def adjust():
        if peer.host:
            pin.location.y = 0.375
        else:
            hooked.vertex_indices_set([1, 5])
            hooked.strength = 0.25
            project.projector_count = 1
            project.scale_y = 0.5
            obj.update_tag()

    race("modify-projection", adjust)
    assert list(hooked.vertex_indices) == [1, 5] and hooked.strength == 0.25
    assert project.projector_count == 1 and project.scale_y == 0.5 and pin.location.y == 0.375
    after = verify("projected-after")
    assert not np.allclose(before[:, :3], after[:, :3])
    assert not np.allclose(before[:, 3:], after[:, 3:])
    print(peer.role, "live Hook membership, projector slots and split geometry passed", flush=True)


def run():
    cube = bpy.data.objects["Cube"]
    initial = positions(cube).reshape(-1, 3)
    shifted = initial + (0.5, 0, 0)
    final = shifted.copy()
    final[(initial == -1).all(axis=1), 2] += 0.5
    final[(initial == 1).all(axis=1), 1] += 0.25

    if not peer.host:
        peer.wait("ready", False)
    session = peer.Session("127.0.0.1", int(peer.port), peer.role, peer.token, peer.host, 0.08)
    peer.session = ui.active = session
    peer.until("initial state", lambda: session.replica and session.replica.revision >= 1)
    if peer.host:
        peer.signal("ready")
        peer.until("other artist", lambda: len(session.peers) == 2)
        seed(cube)
        # The guest cannot exit Edit Mode until this deformation reaches us.
        peer.until("live deformation", lambda: np.allclose(positions(cube), shifted.ravel()))
        obj = bpy.data.objects["Cage"]
        start_edit(obj)
    else:
        peer.until("new objects", lambda: all(name in bpy.data.objects for name in
                                             ("Cage", "Ribbon", "Title")) and "Warp" in cube.modifiers)
        check_objects(cube)
        obj = bpy.data.objects["Cage"]
        start_edit(obj, shift=True)
    shared_cage(session, obj, cube, initial, final)

    peer.until("combined deformation", lambda: not session.deferred and
               np.allclose(positions(cube), final.ravel()))
    check_objects(cube)
    # Share a topology change and a UV edit after the operators finish, while
    # the host is still editing the mesh and the guest sees the lattice stack.
    if peer.host:
        import bmesh
        bpy.ops.object.select_all(action="DESELECT")
        cube.select_set(True)
        bpy.context.view_layer.objects.active = cube
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        assert bpy.ops.mesh.subdivide(number_cuts=1) == {"FINISHED"}
        bm = bmesh.from_edit_mesh(cube.data)
        first = next(iter(bm.faces)).loops[0]
        first[bm.loops.layers.uv.active].uv = (0.3125, 0.6875)
        bmesh.update_edit_mesh(cube.data)
        bpy.context.view_layer.update()
        peer.wait("mesh")
        assert cube.mode == "EDIT"
        bpy.ops.object.mode_set(mode="OBJECT")
    else:
        peer.until("live subdivision", lambda: len(cube.data.vertices) == 26 and
                   tuple(cube.data.uv_layers[0].uv[0].vector) == (0.3125, 0.6875))
        assert len(cube.data.polygons) == 24 and cube.modifiers["Warp"].object == obj
        peer.signal("mesh")
    modifier_bindings(session)
    assert not session.adapter.failures and not session.replica.conflicts
    if not peer.host:
        peer.wait("ok")
    peer.signal("ok")
    peer.wait("ok", False)
    print(peer.role, "live weighted edit cage, deferred groups, curve and formatted text passed", flush=True)


if __name__ == "__main__":
    register()
    try:
        run()
    finally:
        unregister()
