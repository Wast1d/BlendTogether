# SPDX-License-Identifier: GPL-3.0-or-later
"""Run on Blender's headless factory file with --python-exit-code 1."""

import copy
import json
from pathlib import Path
import sys

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from blend_together import mesh, rig, sync


def wire(value):
    return json.loads(json.dumps(value, allow_nan=False))


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError("Invalid rig change accepted")


def activate(obj):
    for other in bpy.context.selected_objects:
        other.select_set(False)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def armature(name):
    obj = bpy.data.objects.new(name, bpy.data.armatures.new(name))
    bpy.context.collection.objects.link(obj)
    return obj


def build():
    obj = armature("Performer")
    activate(obj)
    bpy.ops.object.mode_set(mode="EDIT")
    root = obj.data.edit_bones.new("Root")
    root.head, root.tail = (0, 0, 0), (0, 0, 1)
    root.roll = 0.21
    arm = obj.data.edit_bones.new("Arm/左")
    arm.head, arm.tail = (0, 0, 1), (0.25, 0.125, 2)
    arm.parent, arm.use_connect = root, True
    arm.roll = -0.5
    control = obj.data.edit_bones.new("Control")
    control.head, control.tail = (0, 0, 2), (0, 0, 3)
    control.use_deform = False
    rejected(rig.capture, obj)
    bpy.ops.object.mode_set(mode="OBJECT")
    obj.data.show_names = True
    obj.pose.bones["Root"].rotation_mode = "XYZ"
    obj.pose.bones["Root"].rotation_euler.z = 0.125
    obj.pose.bones["Root"].location.x = 0.75
    obj.pose.bones["Arm/左"].ik_min_x = -0.2
    obj.pose.bones["Control"].lock_scale[0] = True
    ik = obj.pose.bones["Arm/左"].constraints.new("IK")
    ik.target, ik.subtarget = obj, "Control"
    ik.chain_count = 2
    ik.influence = 0.625
    ctrl = obj.pose.bones["Control"]
    ctrl.custom_shape = bpy.data.objects["Cube"]
    ctrl.custom_shape_transform = obj.pose.bones["Root"]
    ctrl.custom_shape_scale_xyz = (0.25, 0.5, 1)
    ctrl.rotation_mode = "AXIS_ANGLE"
    ctrl.rotation_axis_angle = (0.2, 1, 0, 0)
    copy_location = ctrl.constraints.new("COPY_LOCATION")
    copy_location.target = bpy.data.objects["Light"]
    copy_location.use_y = False
    ctrl.constraints.new("LIMIT_ROTATION").use_limit_y = True
    bpy.context.view_layer.update()
    return obj


def rig_case():
    obj = build()
    dst = armature("Receiver")
    src = wire(rig.capture(obj))
    src["constraints/Arm/左"][0]["refs"]["target"] = dst.name
    selected_before = set(bpy.context.selected_objects)
    rig.apply(dst, src)
    assert bpy.context.mode == "OBJECT" and bpy.context.object == obj
    assert set(bpy.context.selected_objects) == selected_before
    assert len(dst.data.bones) == 3
    assert dst.data.bones["Arm/左"].parent.name == "Root"
    assert dst.data.bones["Arm/左"].use_connect
    assert dst.pose.bones["Arm/左"].constraints[0].target == dst
    assert dst.pose.bones["Control"].constraints[0].target == bpy.data.objects["Light"]
    received = rig.capture(dst)
    assert rig._same_rest(received["rest"], src["rest"])
    for k in src.keys() - {"rest"}:
        assert src[k] == received[k], (k, src[k], received[k])

    # A pose-only edit must leave active pose mode intact.
    activate(dst)
    bpy.ops.object.mode_set(mode="POSE")
    src["location/Root"][2] = 1.25
    src["constraints/Control"].reverse()
    rig.apply(dst, src)
    assert bpy.context.mode == "POSE" and dst.pose.bones["Root"].location.z == 1.25
    assert dst.pose.bones["Control"].constraints[0].type == "LIMIT_ROTATION"
    changed = copy.deepcopy(src)
    changed["rest"]["Control"][3][2] = 3.25
    rejected(rig.apply, dst, changed)
    assert bpy.context.mode == "POSE"
    bpy.ops.object.mode_set(mode="OBJECT")

    # Invalid parents, references and constraints must fail before structural edits.
    for which in ("cycle", "missing", "unknown", "bad_length", "pose"):
        invalid = copy.deepcopy(changed)
        if which == "cycle":
            invalid["rest"]["Root"][0] = "Arm/左"
        elif which == "missing":
            invalid["constraints/Arm/左"][0]["refs"]["target"] = "Missing"
        elif which == "unknown":
            invalid["constraints/Arm/左"][0]["type"] = "SCRIPT"
        elif which == "pose":
            invalid["location/Root"][2] = float("nan")
        else:
            invalid["rest"]["Root"][3] = [0, 0, 0]
        before = rig.capture(dst)
        rejected(rig.apply, dst, invalid)
        assert before == rig.capture(dst)

    # Bone removal, rest update and explicit clearing of a constraint stack.
    changed["constraints/Arm/左"] = []
    del changed["rest"]["Control"]
    changed["rest"]["Arm/左"][3][2] = 2.5
    rig.apply(dst, changed)
    assert len(dst.data.bones) == 2 and not dst.pose.bones["Arm/左"].constraints
    assert abs(dst.data.bones["Arm/左"].tail_local.z - 2.5) < 1e-5
    return obj


def constraint_case():
    obj = armature("Follow")
    dst = armature("New controls")
    activate(obj)
    bpy.ops.object.mode_set(mode="EDIT")
    for i, kind in enumerate(sorted(rig._CONSTRAINTS)):
        bone = obj.data.edit_bones.new(kind)
        bone.head, bone.tail = (i, 0, 0), (i, 0, 1)
    bpy.ops.object.mode_set(mode="OBJECT")
    for pose in obj.pose.bones:
        constraint = pose.constraints.new(pose.name)
        constraint.influence = 0.375
        if hasattr(constraint, "target"):
            constraint.target = bpy.data.objects["Light"]
    bpy.context.view_layer.update()
    state = wire(rig.capture(obj))
    rig.apply(dst, state)
    bpy.context.view_layer.update()
    received = rig.capture(dst)
    for k in state.keys() - {"rest"}:
        assert state[k] == received[k], (k, state[k], received[k])
    # Never clear a locally unsupported constraint stack.
    keep = dst.pose.bones["IK"].constraints.new("FLOOR")
    state["constraints/IK"] = []
    rig.apply(dst, state)
    assert keep.name in dst.pose.bones["IK"].constraints


def skin_case(obj):
    src = bpy.data.objects["Cube"]
    dst = bpy.data.objects.new("Skin replica", src.data.copy())
    bpy.context.collection.objects.link(dst)
    assert rig.capture_skin(dst) is None
    src.vertex_groups.new(name="Root").add([0, 1, 4], 0.75, "REPLACE")
    src.vertex_groups.new(name="Arm/左").add([0, 1, 4], 0.25, "REPLACE")
    src.vertex_groups["Root"].lock_weight = True
    src.vertex_groups.new(name="Empty")
    mod = src.modifiers.new("Skeleton", "ARMATURE")
    mod.object = obj
    mod.use_deform_preserve_volume = True
    state = wire(rig.capture_skin(src))
    rig.apply_skin(dst, state)
    assert rig.capture_skin(dst) == state
    assert dst.modifiers["Skeleton"].object == obj
    assert dst.vertex_groups["Root"].weight(0) == 0.75
    # Sparse updates and reindexing after a vertex group is deleted.
    src.vertex_groups["Arm/左"].add([1], 0.5, "REPLACE")
    src.vertex_groups["Arm/左"].remove([4])
    src.vertex_groups.remove(src.vertex_groups["Root"])
    next_state = wire(rig.capture_skin(src))
    rig.apply_skin(dst, next_state)
    assert rig.capture_skin(dst) == next_state
    assert dst.vertex_groups["Arm/左"].weight(1) == 0.5
    for which in ("layout", "compressed", "wrong_type", "large"):
        invalid = copy.deepcopy(state)
        if which == "layout":
            invalid["layout"][1] = "other"
        elif which == "compressed":
            invalid["group/Root"][2] = "corrupt"
        elif which == "wrong_type":
            invalid["modifiers"][0]["target"] = "Light"
        else:
            invalid["group/Root"][1] = 9999999
        rejected(rig.apply_skin, dst, invalid)
        assert rig.capture_skin(dst) == next_state
    activate(dst)
    bpy.ops.object.mode_set(mode="EDIT")
    rejected(rig.apply_skin, dst, state)
    bpy.ops.object.mode_set(mode="OBJECT")
    rig.apply_skin(dst, None)
    assert rig.capture_skin(dst) is None


def collection_case():
    obj = build()
    root = obj.data.collections.new("Controls / 主")
    left = obj.data.collections.new("Left", parent=root)
    child = obj.data.collections.new("Finger", parent=left)
    obj.data.collections.new("Right", parent=root)
    obj.data.collections.new("Empty")
    left.assign(obj.data.bones["Root"])
    child.assign(obj.data.bones["Root"])
    child.assign(obj.data.bones["Arm/左"])
    dst = armature("Organized")
    src = wire(rig.capture(obj))
    rig.apply(dst, src)
    data = dst.data
    cols = data.collections_all
    assert rig.capture(dst)["collections"] == src["collections"]
    assert set(data.bones["Root"].collections.keys()) == {"Left", "Finger"}
    assert cols["Finger"].parent == cols["Left"] and not cols["Empty"].bones
    activate(dst)
    bpy.ops.object.mode_set(mode="POSE")
    data.bones.active = data.bones["Root"]
    pose = dst.pose.bones["Root"]
    selected = pose if hasattr(pose, "select") else pose.bone
    selected.select = True
    pose.keyframe_insert(data_path="location", index=0, frame=3)
    action = dst.animation_data.action
    cols["Left"]["private"] = 17
    cols["Left"].is_expanded = True
    data.collections.active = cols["Finger"]
    # Turn a descendant into an ancestor and replace an unrelated branch.
    child.parent = None
    root.parent = child
    child.child_number = 0
    left.is_visible = False
    right = obj.data.collections_all["Right"]
    right.is_solo = True
    right.child_number = 0
    right.assign(obj.data.bones["Control"])
    child.unassign(obj.data.bones["Root"])
    obj.data.collections.remove(obj.data.collections["Empty"])
    obj.data.collections.new("Unused", parent=child)
    src = wire(rig.capture(obj))
    rig.apply(dst, src)
    assert rig.capture(dst)["collections"] == src["collections"]
    assert cols["Controls / 主"].parent == cols["Finger"]
    assert cols["Right"].child_number == 0 and cols["Right"].is_solo
    assert not cols["Left"].is_visible and cols["Left"]["private"] == 17
    assert data.collections.active == cols["Finger"] and cols["Left"].is_expanded
    assert data.bones.active.name == "Root" and selected.select
    assert dst.mode == "POSE" and dst.animation_data.action == action
    bpy.ops.object.mode_set(mode="OBJECT")

    before = rig.capture(dst)
    # A legacy sender cannot erase local categories. No structure changes
    # are allowed to strand custom data, shared owners or animation curves.
    rig.apply(dst, {k: v for k, v in src.items() if k != "collections"})
    assert rig.capture(dst) == before
    for invalid in (
        None, [], {}, [["Root", "", True]],
        [["X", "X", True, False, []]], [["X", "gone", True, False, []]],
        [["X", "", True, False, []]] * 2, [["X", "", 1, False, []]],
        [["X", "", True, False, ["Root", "Root"]]], [["X", "", True, False, ["absent"]]],
        [[str(i), "", True, False, []] for i in range(513)],
        [[str(i), str(i - 1) if i else "", True, False, []] for i in range(33)],
    ):
        changed = copy.deepcopy(src)
        changed["rest"]["Control"][3][2] = 4
        changed["collections"] = invalid
        rejected(rig.apply, dst, changed)
        assert rig.capture(dst) == before
    changed = copy.deepcopy(src)
    changed["collections"][0][2] = False
    sibling = dst.copy()
    bpy.context.collection.objects.link(sibling)
    rejected(rig.apply, dst, changed)
    assert "collections" not in rig.capture(dst)
    bpy.data.objects.remove(sibling, do_unlink=True)
    assert rig.capture(dst) == before
    cols["Left"].keyframe_insert(data_path="is_visible", frame=3)
    assert "collections" not in rig.capture(dst)
    rejected(rig.apply, dst, changed)
    assert not cols["Left"].is_visible and data.animation_data.action
    data.animation_data_clear()
    assert rig.capture(dst) == before
    del cols["Left"]["private"]
    rig.apply(dst, src | {"collections": []})
    assert not data.collections_all and not data.collections.active
    assert not data.bones["Root"].collections and dst.animation_data.action == action
    print("Bone collection hierarchy, selection, protected data and legacy senders passed")


def collection_merge():
    rest = {"Root": [], "Hand": [], "Foot": []}

    def merge(a, b, conflict=False):
        original = {"collections": base, "rest": rest}
        errors = set()
        result = sync.merge("rig/Artist", original, original | {"collections": a},
                            original | {"collections": b}, errors, mesh)
        assert bool(errors) == conflict
        return result["collections"]

    base = [["Main", "", True, False, ["Root"]], ["Other", "", True, False, []]]
    left = [["Main", "", False, False, ["Hand"]], base[1]]
    right = [["Main", "", True, True, ["Foot", "Root"]], base[1]]
    expected = [["Main", "", False, True, ["Foot", "Hand"]], base[1]]
    assert merge(left, right) == merge(right, left) == expected
    # Combine a new parent and a paint on a retained collection. A competing
    # deletion or a second layout goes to the first accepted version.
    layout = [base[1], ["Main", "Other", True, False, ["Root"]]]
    moved = [base[1], ["Main", "Other", False, False, ["Hand"]]]
    assert merge(layout, left) == merge(left, layout) == moved
    removed = [base[1]]
    assert merge(removed, left, True) == left and merge(left, removed, True) == removed
    assert merge(layout, removed, True) == removed
    assert merge(removed, layout, True) == layout
    assert merge(right, [["Main"]], True) == [["Main"]]
    child = ["Thumb", "Main", True, False, ["Hand"]]
    toe = ["Toe", "Other", True, False, ["Foot"]]
    l, r = [base[0], child, base[1]], [*base, toe]
    assert merge(l, r) == merge(r, l) == [*l, toe]
    # The same child name cannot end up under two parents.
    duplicate = [*base, ["Thumb", "Other", True, False, ["Hand"]]]
    assert merge(l, duplicate, True) == duplicate
    # Individually valid moves can join into a disconnected cycle.
    base = [["A", "", True, False, []], ["X", "A", True, False, []],
            ["B", "", True, False, []], ["Y", "B", True, False, []]]
    l = [base[0], base[2], base[3], ["X", "Y", True, False, []]]
    r = [base[0], base[1], ["Y", "X", True, False, []], base[2]]
    assert merge(l, r, True) == r and merge(r, l, True) == l
    print("Independent membership, display flags, parent changes and conflicts passed")


def collection_reorganization():
    # Moving an ancestor under one of its former descendants and removing
    # several neighboring branches used to crash Blender on the next removal.
    active = armature("Organize")
    activate(active)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = active.data.edit_bones.new("Joint")
    bone.tail.z = 1
    bpy.ops.object.mode_set(mode="OBJECT")
    before = rig.capture(active)
    for pairs in (
        "c- fc gc nc jc mj oj dj bj kc ac ec le ie hc",
        "g- ig hg d- a- ea ka ck bc fc ja",
    ):
        tree = [[name, "" if parent == "-" else parent, True, False, ["Joint"]]
                for name, parent in pairs.split()]
        rig.apply(active, before | {"collections": tree})
        assert rig.capture(active)["collections"] == tree
        if "n" in active.data.collections_all:
            active.data.collections.active = active.data.collections_all["j"]
    assert active.data.collections.active.name == "j"

    # A local tree beyond the depth budget should leave pose channels usable.
    parent = None
    for i in range(33):
        parent = active.data.collections.new(f"Deep {i}", parent=parent)
    snapshot = rig.capture(active)
    assert "collections" not in snapshot and "pose/Joint" in snapshot


def collection_save():
    import tempfile
    obj = build()
    root = obj.data.collections.new("Rig")
    nested = obj.data.collections.new("Animation", parent=root)
    nested.assign(obj.data.bones["Root"])
    nested.is_solo = True
    dst = armature("Reload")
    src = wire(rig.capture(obj))
    rig.apply(dst, src)
    dst.pose.bones["Root"].keyframe_insert(data_path="location", frame=2)
    with tempfile.TemporaryDirectory() as work:
        path = str(Path(work) / "collections.blend")
        bpy.context.preferences.filepaths.file_preview_type = "NONE"
        assert bpy.ops.wm.save_as_mainfile(filepath=path, check_existing=False) == {"FINISHED"}
        assert bpy.ops.wm.open_mainfile(filepath=path, load_ui=False) == {"FINISHED"}
        dst = bpy.data.objects["Reload"]
        assert rig.capture(dst)["collections"] == src["collections"]
        assert dst.animation_data.action
    print("Bone collections and pose animation survived file reload")


skin_case(rig_case())
constraint_case()
collection_case()
collection_merge()
collection_reorganization()
collection_save()
print("Armature, pose, constraints and skin tests passed")
