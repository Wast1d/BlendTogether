# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene adapter. All data access happens on Blender's main thread."""

import math
import time
import uuid

import bpy
from mathutils import Matrix

from . import animation, curves, editmesh, lattice, mesh, rig, sculpt, shaders, textures
from . import compositor, editstructure, editweights, live, nodegroups, physics, shared
from .modifiers import apply_modifiers, capture_modifiers

if bpy.app.version < (4, 3, 0):
    from . import pencil_legacy as pencil
    PENCIL = "GPENCIL"
else:
    from . import pencil
    PENCIL = "GREASEPENCIL"

APPLY_ERRORS = (KeyError, AttributeError, RuntimeError, TypeError, ValueError, IndexError, OverflowError)
OBJECT = ("rotation_mode", "location", "rotation_euler", "rotation_quaternion",
          "rotation_axis_angle", "scale", "color", "hide_render", "display_type",
          "show_in_front", "empty_display_type", "empty_display_size")
LIGHT = ("type", "color", "energy", "use_shadow", "shadow_soft_size", "angle",
         "shape", "size", "size_y", "spot_size", "spot_blend", "spread")
CAMERA = ("type", "lens", "sensor_fit", "sensor_width", "sensor_height", "shift_x",
          "shift_y", "ortho_scale", "clip_start", "clip_end", "display_size")
DOF = ("use_dof", "focus_distance", "aperture_fstop", "aperture_blades", "aperture_ratio",
       "aperture_rotation", "focus_subtarget")
TRANSFORM = OBJECT[:6]
DATA = {"MESH": "meshes", "LIGHT": "lights", "CAMERA": "cameras", "ARMATURE": "armatures",
        "LATTICE": "lattices", "CURVE": "curves", "FONT": "curves", PENCIL: None}


def pencil_busy(name):
    # A paint session can stay open. Active strokes are protected separately
    # by Session.modal_state. Never replace points owned by Edit or Sculpt.
    return any(o.type == PENCIL and o.data.name == name and
               o.mode not in {"OBJECT", "PAINT_GPENCIL", "PAINT_GREASE_PENCIL"}
               for o in bpy.data.objects)


def plain(v):
    if isinstance(v, (int, float, str)):
        if isinstance(v, float) and not math.isfinite(v):
            raise ValueError("Non-finite property")
        return v
    return [plain(x) for x in v]


def read(owner, keys):
    return {k: plain(getattr(owner, k)) for k in keys if hasattr(owner, k)}


def write(owner, keys, values):
    for k in keys:
        if k not in values or not hasattr(owner, k):
            continue
        v = values[k]
        if plain(getattr(owner, k)) == v:
            continue
        setattr(owner, k, v)


def local(block):
    return block and not block.library and block.is_editable and not block.override_library


def block_name(name):
    limit = bpy.types.ID.bl_rna.properties["name"].length_max or 64
    if not isinstance(name, str) or not name or "\0" in name or len(name.encode()) >= limit:
        raise ValueError("Invalid data-block name")
    return name


def _bone_cycles(entries, state):
    # Reject every requested attachment in a cycle before assigning even
    # its first ordinary object parent. Parent links form a functional graph.
    done = set()
    for _, key, _ in entries:
        path = {}
        while key and key not in done:
            if key in path:
                yield from list(path)[path[key]:]
                break
            path[key] = len(path)
            fields = state.get("object/" + key)
            target = fields.get("parent") if isinstance(fields, dict) else None
            if isinstance(target, list) and target:
                target = target[0]
            key = target if isinstance(target, str) else None
        done.update(path)


class _MissingBone(ValueError):
    """Retry a child assignment when its deferred rig arrives."""


def _attach(obj, parent, bone, inverse):
    # Blender clears the inverse on some parent changes. Set it last.
    if obj.parent != parent:
        if obj.parent_type == "BONE":
            obj.parent_type = "OBJECT"
        obj.parent = parent
    kind = "BONE" if bone else "OBJECT"
    if obj.parent_type != kind:
        obj.parent_type = kind
    if obj.parent_bone != bone:
        obj.parent_bone = bone
    expected = plain(inverse)
    if plain(obj.matrix_parent_inverse) != expected:
        obj.matrix_parent_inverse = inverse
    if (obj.parent != parent or obj.parent_type != kind or obj.parent_bone != bone
            or plain(obj.matrix_parent_inverse) != expected):
        raise ValueError("Blender refused parent change")


def _apply_parent(obj, fields, objects):
    if "parent" not in fields:
        return
    target = fields["parent"]
    if obj.parent_type not in {"OBJECT", "BONE"}:
        if isinstance(target, list):
            raise ValueError("Cannot replace a local special parent")
        return
    bone = ""
    if isinstance(target, list):
        if len(target) != 3 or "inverse" in fields:
            raise ValueError("Invalid bone parent")
        target, bone, values = target
        rig._name(bone)
    else:
        values = fields["inverse"]
    if not isinstance(target, str) or "\0" in target or (bone and not target):
        raise ValueError("Invalid parent")
    parent = objects.get(target)
    if bone and (not parent or parent.type != "ARMATURE" or not local(parent.data)
                 or parent.data.is_editmode or bone not in parent.data.bones):
        raise _MissingBone("Missing or unavailable parent bone")
    if target and not parent:
        raise ValueError("Missing parent")
    if (not isinstance(values, list) or len(values) != 4
            or any(not isinstance(row, list) or len(row) != 4
                   or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 3.4028235e38
                          for v in row) for row in values)):
        raise ValueError("Invalid parent inverse")
    if (obj.parent == parent and (obj.parent_type == "BONE") == bool(bone)
            and obj.parent_bone == bone and plain(obj.matrix_parent_inverse) == values):
        return
    # Read the live chain. Earlier assignments in this batch may not have
    # reached the evaluated dependency graph yet.
    seen = {obj.session_uid}
    current = parent
    while current:
        if current.session_uid in seen:
            raise ValueError("Cyclic parent")
        seen.add(current.session_uid)
        current = current.parent
    previous = (obj.parent, obj.parent_bone if obj.parent_type == "BONE" else "",
                obj.matrix_parent_inverse.copy())
    try:
        _attach(obj, parent, bone, Matrix(values))
    except APPLY_ERRORS:
        _attach(obj, *previous)
        raise


def shader_groups(tree, result):
    if not tree:
        return
    for node in tree.nodes:
        group = getattr(node, "node_tree", None)
        if group and group.type == "SHADER" and local(group) and group.name not in result:
            result[group.name] = group
            shader_groups(group, result)


def _compositor_textures(graph):
    return {"texture/" + v for k, v in graph.items()
            if k.endswith("/image") and isinstance(v, str) and v}


class Scene:
    def __init__(self, scene, share_textures=False, *, share_render=False, share_timeline=False,
                 share_notes=False):
        self.share_render = share_render
        self.share_timeline = share_timeline
        self.share_notes = share_notes
        self.backup_notes = True
        self.managed_physics = {}
        self.share_textures = share_textures
        self.refresh = set()
        self.pending_sculpts = set()
        self.edit_meshes = set()
        self.edit_buffer = editmesh.EditBuffer()
        self.edit_owners = {}
        self.preview_tick = 0
        self.recoveries = {}
        self.audit_index = 0
        self.next_images = self.next_surface = 0
        self.uid = scene.session_uid
        self.moved = set()
        self.rescan = False
        self.next_audit = 0
        self.ids = {}
        self.used_ids = set()
        self.unlinked = {}
        self.dirty = set()
        self.warnings = {}
        self.failures = {}
        self.pending_parents = {}

    def scene(self):
        scene = bpy.context.scene
        if not scene or scene.session_uid != self.uid:
            raise RuntimeError("Scene changed. Join again from the intended scene.")
        return scene

    def identify(self, obj):
        # Local UIDs survive renames without adding properties to user objects.
        if obj.session_uid not in self.ids:
            key = obj.name
            if key in self.used_ids:
                key = uuid.uuid4().hex
            self.ids[obj.session_uid] = key
            self.used_ids.add(key)
        return self.ids[obj.session_uid]

    def capture_shared(self, scene, result, previous):
        result["scene/camera"] = {"active": self.identify(scene.camera) if scene.camera else ""}
        if self.share_timeline:
            result["scene/playhead"] = shared.playhead(scene)
        for key, enabled, read_value in (
            ("scene/render", self.share_render, lambda: shared.render(scene)),
            ("notes/Notes", self.share_notes, shared.notes),
        ):
            if not enabled:
                continue
            try:
                value = read_value()
                if value is not None:
                    result[key] = value
                elif key in previous:
                    # Deleting local notes does not delete anyone else's text.
                    result[key] = previous[key]
            except APPLY_ERRORS as exc:
                self.warnings[key] = str(exc)
                if key in previous:
                    result[key] = previous[key]

    def apply_shared(self, scene, key, values, objects):
        if key == "camera":
            ref = values["active"]
            camera = objects.get(ref)
            if ref and (not camera or camera.type != "CAMERA"):
                raise ValueError("Missing scene camera")
            if camera != scene.camera:
                scene.camera = camera
        elif key == "world":
            physics.apply_world(scene, values)
        elif key == "render" and self.share_render:
            shared.render(scene, values)
        elif key == "playhead" and self.share_timeline:
            shared.playhead(scene, values)

    def capture_extras(self, result, previous, objects, materials, groups, full):
        now = time.monotonic()
        images = {}

        def keep(key):
            if key in previous:
                result[key] = previous[key]

        def sample(key, fn, owner):
            try:
                value = fn(owner)
                if value is not None:
                    result[key] = value
            except (ValueError, RuntimeError, TypeError, KeyError) as exc:
                self.warnings[key] = str(exc)
                keep(key)

        def action(kind, name, owner):
            if local(owner) and owner.animation_data:
                sample(f"anim/{kind}/{name}", animation.capture, owner)

        def graph(kind, owner):
            if not owner or not local(owner):
                return
            tree = owner if kind == "group" else owner.node_tree
            if kind not in ("group", "emitter"):
                action(kind, owner.name, owner)
            if tree:
                action(kind + "_tree", owner.name, tree)
                if self.share_textures:
                    for node in tree.nodes:
                        if node.bl_idname in ("ShaderNodeTexImage", "ShaderNodeTexEnvironment") and node.image:
                            images[node.image.name] = node.image

        sample("scene/world", physics.capture_world, self.scene())
        sample("compositor/Main", compositor.capture, self.scene())
        if self.share_textures and "compositor/Main" in result:
            if "compositor/Main" in self.warnings:
                for key in _compositor_textures(result["compositor/Main"]):
                    keep(key)
            else:
                images.update(compositor.images(self.scene()))
        for name, obj in objects.items():
            action("object", name, obj)
            if obj.type == "ARMATURE" and local(obj.data):
                key = "rig/" + name
                if obj.mode == "EDIT":
                    keep(key)
                else:
                    sample(key, rig.capture, obj)
            elif obj.type in ("CAMERA", "LIGHT"):
                action(obj.type.lower(), obj.data.name, obj.data)
                if obj.type == "LIGHT":
                    graph("emitter", obj.data)
            elif obj.type == "MESH" and local(obj.data):
                sample("physics/" + name, physics.capture, obj)
                action("keys", name, obj.data.shape_keys)
                key, detail = "skin/" + name, "multires/" + name
                geometry = "mesh/" + obj.data.name
                structural = previous.get(geometry, {}).get("topology") != result.get(geometry, {}).get("topology")
                if obj.use_dynamic_topology_sculpting or geometry in self.warnings or geometry not in result:
                    if key not in result:
                        keep(key)
                    keep(detail)
                    continue
                if obj.data.is_editmode:
                    if (obj.vertex_groups or key in previous or key in self.refresh
                            or any(m.type == "ARMATURE" for m in obj.modifiers)):
                        if full or structural or key not in previous or key in self.refresh or obj.data.name in self.dirty:
                            sample(key, lambda ob: editweights.capture(ob, result[geometry]), obj)
                        else:
                            keep(key)
                elif obj.vertex_groups or any(m.type == "ARMATURE" for m in obj.modifiers):
                    if (full or structural or key not in previous or key in self.refresh or
                            obj.data.name in self.dirty or obj.mode == "WEIGHT_PAINT"):
                        sample(key, rig.capture_skin, obj)
                    else:
                        keep(key)
                multires = sculpt.modifier(obj)
                if multires and detail not in result:
                    old = previous.get(detail)
                    # In Edit Mode the user moves the cage. A sculpt brush
                    # cannot touch the grids until the mode changes. Reuse
                    # them between actual detail or modifier updates.
                    refresh = (structural or not old or detail in self.refresh or
                               old["name"] != multires.name or old["topology"][1] != multires.total_levels or
                               any(getattr(multires, k, None) != v for k, v in old["settings"].items()))
                    if (refresh or not obj.data.is_editmode and
                            (full or now >= self.next_surface and
                             (obj.mode == "SCULPT" or obj.data.name in self.dirty))):
                        sample(detail, lambda ob: sculpt.capture(ob, old), obj)
                    else:
                        keep(detail)
                if structural and (key in self.warnings or detail in self.warnings):
                    # An old set of grids/weights cannot index the new cage.
                    self.warnings[geometry] = "Waiting for matching vertex groups and Multires detail"
                    for topic in (geometry, key, detail):
                        result.pop(topic, None)
                        keep(topic)
        if now >= self.next_surface:
            self.next_surface = now + 0.6
        for mat in materials.values():
            graph("material", mat)
        for group in groups.values():
            graph("group", group)
        graph("world", self.scene().world)
        for name, image in images.items():
            key = "texture/" + name
            if full or key not in previous or key in self.refresh or (image.is_dirty and now >= self.next_images):
                sample(key, lambda im: textures.capture(im, previous.get(key)), image)
            else:
                keep(key)
        if now >= self.next_images:
            self.next_images = now + 0.8
        self.refresh.clear()

    def mark_object(self, obj, transform=False):
        key = self.ids.get(obj.session_uid)
        if transform and key is not None:
            self.moved.add("object/" + key)
        else:
            self.rescan = True

    def lookup(self, topic, state):
        fields = state.get(topic)
        if fields:
            obj = self.scene().objects.get(fields["name"])
            if local(obj) and self.ids.get(obj.session_uid) == topic.partition("/")[2]:
                return obj
        return None

    def _read_edit(self, data, owner, previous):
        """Read a changed cage and its native grids before releasing the export."""
        from . import editmultires
        topic = "mesh/" + data.name
        sample = {}

        def detail(snapshot):
            if not owner:
                return
            obj = self.lookup("object/" + owner, previous)
            if obj and obj.data == data and sculpt.modifier(obj):
                key = "multires/" + owner
                _, mod = editmultires._check(obj)
                sample[key] = editmultires.capture_snapshot(snapshot, mod, previous.get(key))

        sample[topic] = editmesh.capture(data, previous.get(topic), buffer=self.edit_buffer,
                                         on_structure=detail)
        return sample

    def motion(self, previous, topics=(), dragging=False):
        # Only read existing data. Blender owns the live edit cage during a drag.
        self.scene()  # Validate the scene even if no object lookup is needed.
        keys = self.moved.union(topics)
        sample = self.preview_tick
        self.preview_tick = sample + 1 if dragging else 0
        self.moved.clear()
        active = bpy.context.view_layer.objects.active
        selected = getattr(bpy.context, "selected_objects", None) if dragging else None
        for obj in selected or (active,):
            if not obj:
                continue
            if (obj.mode == "EDIT" and obj.type == "MESH" and dragging
                    and obj.data.name in self.edit_meshes and "mesh/" + obj.data.name not in self.warnings):
                keys.add("mesh/" + obj.data.name)
            elif obj.mode == "EDIT" and obj.type == "LATTICE":
                keys.add("lattice/" + obj.data.name)
            elif obj.mode == "OBJECT" and obj.session_uid in self.ids:
                keys.add("object/" + self.ids[obj.session_uid])
        result = previous
        if self.share_timeline and not dragging:
            playhead = shared.playhead(self.scene())
            if previous.get("scene/playhead") != playhead:
                result = previous.copy()
                result["scene/playhead"] = playhead
        for key in keys:
            old = previous.get(key)
            if old is None:
                self.rescan = True
                continue
            if key.startswith("object/"):
                obj = self.lookup(key, previous)
                if not obj:
                    self.rescan = True
                    continue
                props = read(obj, TRANSFORM)
                if all(old.get(k) == v for k, v in props.items()):
                    continue
                value = {**old, **props}
            elif key.startswith("mesh/"):
                data = bpy.data.meshes.get(key[5:])
                if not local(data):
                    self.rescan = True
                    continue
                try:
                    if data.is_editmode:
                        owner = self.edit_owners.get(data.name)
                        if dragging:
                            value = live.preview(data, old, sample)
                        else:
                            incoming = self._read_edit(data, owner, previous)
                            value = incoming[key]
                            if value["topology"] != old["topology"]:
                                # A targeted read can arrive before Blender's
                                # dirty notification. Never return new indices
                                # with the previous weights or displacement.
                                return self._scan(previous, force=True, prepared=incoming)
                        if not dragging and owner:
                            obj = self.lookup("object/" + owner, previous)
                            skin = "skin/" + owner
                            if obj and (obj.vertex_groups or skin in previous):
                                try:
                                    weights = editweights.capture(obj, value)
                                    self.warnings.pop(skin, None)
                                    if weights != previous.get(skin):
                                        if result is previous:
                                            result = previous.copy()
                                        if weights is None:
                                            result.pop(skin, None)
                                        else:
                                            result[skin] = weights
                                except APPLY_ERRORS as exc:
                                    self.warnings[skin] = str(exc)
                    elif not dragging:
                        value = mesh.capture(data, old)
                        if value["topology"] != old["topology"]:
                            self.dirty.add(data.name)
                            return self._scan(previous, force=True)
                    else:
                        continue
                    self.warnings.pop(key, None)
                except APPLY_ERRORS as exc:
                    self.warnings[key] = str(exc)
                    continue
                if value == old:
                    continue
            elif key.startswith("lattice/"):
                data = bpy.data.lattices.get(key[8:])
                if not local(data):
                    self.rescan = True
                    continue
                try:
                    value = lattice.capture(data, old, reuse_groups=key not in topics)
                except (ValueError, RuntimeError) as exc:
                    self.warnings[key] = str(exc)
                    continue
                if value == old:
                    continue
            else:
                continue
            if result is previous:
                result = previous.copy()
            result[key] = value
        return result

    def readback(self, state, touched, previous):
        # A plain BMesh point assignment is exact float32. Re-exporting the
        # whole cage here would double the cost of each remote point edit.
        # All structural, keyed and attribute changes still use a full readback.
        exact = {}
        for key in touched:
            if key.startswith("mesh/") and key not in self.failures:
                old, new = previous[key], state[key]
                if (not new.get("shape_layout") and old.keys() == new.keys()
                        and all(k.startswith("p:") or v == old[k] for k, v in new.items())):
                    data = bpy.data.meshes.get(key[5:])
                    if data and data.is_editmode:
                        exact[key] = new
        current = self.motion(previous, touched - exact.keys())
        return {**current, **exact} if exact else current

    def apply_motion(self, state, touched, previous):
        # A move never needs to recreate a modifier, reparent or relink an object.
        targets = {}
        for topic in touched:
            old, new = previous.get(topic), state.get(topic)
            if old is None or new is None:
                return False
            if topic.startswith("object/"):
                obj = self.lookup(topic, previous)
                if (not obj or obj.mode != "OBJECT" or old.keys() != new.keys()
                        or any(old[k] != new[k] for k in old.keys() - TRANSFORM)):
                    return False
                targets[topic] = obj
            elif topic.startswith("mesh/"):
                data = bpy.data.meshes.get(topic[5:])
                if not local(data):
                    return False
                if old.get("topology") != new.get("topology") or old.get("shape_layout") != new.get("shape_layout"):
                    return False
                targets[topic] = None
            elif topic.startswith("lattice/") and old.get("layout") == new.get("layout"):
                targets[topic] = None
            else:
                return False
        for topic, obj in targets.items():
            self.failures.pop(topic, None)
            try:
                if obj:
                    write(obj, TRANSFORM, state[topic])
                else:
                    kind, _, name = topic.partition("/")
                    self.apply_block(kind, name, state[topic], previous[topic])
            except APPLY_ERRORS as exc:
                self.failures[topic] = str(exc) or "Unsupported change"
        bpy.context.view_layer.update()
        return True

    @staticmethod
    def _read_dynamic(obj, name, previous):
        topic = "mesh/" + obj.data.name
        skin = "skin/" + name
        groups = sorted(obj.vertex_groups.keys())
        if ("multires/" + name in previous or skin in previous and (
                previous[skin].get("groups") != groups or previous[skin].get("modifiers"))):
            raise ValueError("Publish Dyntopo to update the protected mesh")
        # Adaptive refinement can renumber every vertex. Never combine
        # the new geometry with pre-stroke weights.
        snapshot = sculpt.capture_dynamic(obj, previous.get(topic))
        result = {topic: snapshot}
        if groups:
            weights = rig.capture_skin(obj)
            if (not weights or weights["groups"] != groups or
                    weights["layout"] != sculpt._signature(snapshot["topology"])):
                raise ValueError("Waiting for matching Dyntopo vertex groups")
            result[skin] = weights
        return result

    def capture(self, previous, full=False, force=False, topics=(), *, rolling=False):
        now = time.monotonic()
        active = bpy.context.active_object if self.pending_sculpts else None
        stable_sculpt = (active and active.type == "MESH"
                         and active.use_dynamic_topology_sculpting
                         and self.pending_sculpts == {active.data.name})
        if (previous and not full and not force and not self.rescan
                and (not self.pending_sculpts or stable_sculpt) and now < self.next_audit):
            if not self.refresh and not self.dirty:
                return self.motion(previous, topics)
            # Avoid walking every material, collection and modifier on each
            # brush movement or UV update in an unrelated part of the scene.
            if (self.dirty and self.dirty <= self.edit_meshes
                    and self.refresh <= {"mesh/" + n for n in self.dirty}
                    and all("mesh/" + n in previous and (data := bpy.data.meshes.get(n))
                            and data.is_editmode and previous.get("slots/" + n, {}).get("names") ==
                            [m.name if m else "" for m in data.materials] for n in self.dirty)):
                keys = set(topics) | {"mesh/" + n for n in self.dirty}
                sample = self.motion(previous, keys)
                self.refresh.clear()
                self.dirty.clear()
                return sample
        self.refresh.update(k for k in topics if k.startswith("lattice/"))
        return self._scan(previous, full, force, rolling)

    def _scan(self, previous, full=False, force=False, rolling=False, prepared=None):
        scene = self.scene()
        now = time.monotonic()
        reuse_lattice_groups = rolling and not full and not force and now < self.next_audit
        # Sample one fifth of untouched Object Mode meshes per timer audit.
        # An explicit snapshot still walks every mesh. Geometry notifications,
        # remote edits, mode changes and new objects always take priority.
        if rolling and previous and (full or now >= self.next_audit):
            names = [k[5:] for k in previous if k.startswith("mesh/")]
            self.dirty.update(n for n in names[self.audit_index::5] if n not in self.edit_meshes)
            self.audit_index = (self.audit_index + 1) % 5
        if not rolling or full or now >= self.next_audit:
            self.next_audit = now + 0.6
        self.rescan = False
        self.moved.clear()
        # Build indices once per scan, including off-scene owners of shared meshes.
        owners, memberships = {}, {}
        for col in (scene.collection, *scene.collection.children_recursive):
            label = "" if col == scene.collection else col.name
            for member in col.objects:
                memberships.setdefault(member.session_uid, []).append(label)
        for obj in bpy.data.objects:
            if obj.type == "MESH":
                owners.setdefault(obj.data.session_uid, []).append(obj)
        editing, sculpting = set(), set()
        result, materials, groups, objects = {}, {}, {}, {}
        old_warnings = self.warnings.copy()
        self.warnings.clear()
        self.capture_shared(scene, result, previous)
        for obj in list(scene.objects):
            if not local(obj):
                continue
            name = self.identify(obj)
            objects[name] = obj
            key = "object/" + name
            fields = read(obj, OBJECT)
            fields.update(name=obj.name, kind=obj.type,
                          data=obj.data.name if obj.type in DATA else "")
            if obj.parent_type == "OBJECT":
                fields["parent"] = self.identify(obj.parent) if obj.parent else ""
                fields["inverse"] = plain(obj.matrix_parent_inverse)
            elif obj.parent_type == "BONE":
                parent = obj.parent
                if (local(parent) and parent.type == "ARMATURE" and local(parent.data)
                        and parent.name in scene.objects and obj.parent_bone in parent.data.bones):
                    # Keep armature identity, bone and inverse together for
                    # three-way merges. A bone switch changes the local frame.
                    fields["parent"] = [self.identify(parent), obj.parent_bone, plain(obj.matrix_parent_inverse)]
                else:
                    self.warnings[key] = "Missing or unavailable parent bone"
                    for prop in ("parent", "inverse"):
                        if prop in previous.get(key, {}):
                            fields[prop] = previous[key][prop]
            if obj.type == "MESH":
                fields["modifiers"] = capture_modifiers(obj)
                nodegroups.collect(obj, groups, materials)
            fields["constraints"] = rig._constraints(obj)
            if fields["constraints"] is None:
                self.warnings[key] = "Unsupported constraint stack kept local"
            fields["collections"] = sorted(memberships.get(obj.session_uid, ()))
            result[key] = fields
            for slot in obj.material_slots:
                if local(slot.material):
                    materials[slot.material.name] = slot.material
            if obj.type not in DATA or obj.type == "ARMATURE" or not local(obj.data):
                continue
            data = obj.data
            topic = ("pencil" if obj.type == PENCIL else obj.type.lower()) + "/" + data.name
            if topic in result:
                continue
            if obj.type == "LIGHT":
                result[topic] = read(data, LIGHT)
                if data.node_tree:
                    result["emitter/" + data.name] = shaders.capture_tree(data.node_tree)
                    shader_groups(data.node_tree, groups)
            elif obj.type == "CAMERA":
                focus = data.dof.focus_object
                result[topic] = dict(read(data, CAMERA), dof=read(data.dof, DOF),
                                     focus=self.identify(focus) if focus else "")
            elif obj.type == PENCIL:
                slots = "ink_slots/" + data.name
                if pencil_busy(data.name):
                    for part in (slots, topic):
                        if part in previous:
                            result[part] = previous[part]
                    continue
                result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                try:
                    if full or force or topic in self.refresh or topic not in previous:
                        result[topic] = pencil.capture(data, previous.get(topic))
                    else:
                        result[topic] = previous[topic]
                except (ValueError, RuntimeError, TypeError, KeyError) as exc:
                    self.warnings[topic] = str(exc)
                    if topic in previous:
                        result[topic] = previous[topic]
            elif obj.type in {"CURVE", "FONT", "LATTICE"}:
                if obj.type != "LATTICE":
                    slots = "curve_slots/" + data.name
                    result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                    if data.is_editmode:
                        if topic in previous:
                            result[topic] = previous[topic]
                        continue
                try:
                    if obj.type == "LATTICE":
                        result[topic] = lattice.capture(
                            data, previous.get(topic), reuse_groups=reuse_lattice_groups and topic not in self.refresh)
                    else:
                        result[topic] = curves.capture(data)
                except (ValueError, RuntimeError, TypeError) as exc:
                    self.warnings[topic] = str(exc)
                    if topic in previous:
                        result[topic] = previous[topic]
            else:
                slots = "slots/" + data.name
                if data.is_editmode or obj.use_dynamic_topology_sculpting:
                    for part in (slots, topic):
                        if part in previous:
                            result[part] = previous[part]
                    if obj.use_dynamic_topology_sculpting:
                        sculpting.add(data.name)
                        try:
                            result.update(self._read_dynamic(obj, name, previous))
                            result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                        except APPLY_ERRORS as exc:
                            self.warnings[topic] = str(exc)
                        continue
                    editing.add(data.name)
                    if data.name not in self.edit_meshes and sculpt.modifier(obj):
                        self.refresh.add("multires/" + name)
                    if (full or force or data.name in self.dirty or data.name not in self.edit_meshes
                            or topic in old_warnings):
                        try:
                            if prepared and topic in prepared:
                                result.update(prepared)
                            else:
                                result.update(self._read_edit(data, name, previous))
                            result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                        except (ValueError, RuntimeError, TypeError) as exc:
                            self.warnings[topic] = str(exc)
                    continue
                if data.name in self.edit_meshes:
                    self.dirty.add(data.name)
                if data.name in self.pending_sculpts:
                    self.dirty.add(data.name)
                result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                if ((rolling or not full) and topic in previous and data.name not in self.dirty
                        and obj.mode != "SCULPT" and not (force and data.shape_keys)):
                    if topic in old_warnings:
                        self.warnings[topic] = old_warnings[topic]
                    result[topic] = previous[topic]
                    continue
                try:
                    result[topic] = mesh.capture(data, previous.get(topic), owners)
                except ValueError as exc:
                    self.warnings[topic] = str(exc)
                    if topic in previous:
                        result[topic] = previous[topic]
        for name, mat in materials.items():
            result["material/" + name] = shaders.capture(mat)
            shader_groups(mat.node_tree, groups)
        if local(scene.world) and scene.world.node_tree:
            result["world/" + scene.world.name] = shaders.capture_tree(scene.world.node_tree)
            shader_groups(scene.world.node_tree, groups)
        for name, group in groups.items():
            topic = "group/" + name
            try:
                result[topic] = nodegroups.capture(group)
            except APPLY_ERRORS as exc:
                self.warnings[topic] = str(exc)
                if topic in previous:
                    result[topic] = previous[topic]
        if not editing:
            self.edit_buffer.clear()
        self.edit_meshes = editing
        self.pending_sculpts = sculpting
        self.edit_owners = {ob.data.name: key for key, ob in objects.items()
                            if ob.type == "MESH" and ob.data.name in editing}
        self.capture_extras(result, previous, objects, materials, groups, full)
        self.dirty.clear()
        return result

    def archive(self, scene, key, obj):
        if obj.mode != "OBJECT":
            raise ValueError("Object is busy")
        if any(s != scene for s in obj.users_scene):
            raise ValueError("Cannot archive an object shared with another scene")
        self.unlinked[key] = (obj.session_uid, obj.use_fake_user)
        obj.use_fake_user = True
        for col in obj.users_collection:
            if col == scene.collection or (local(col) and col in scene.collection.children_recursive[:]):
                col.objects.unlink(obj)
        if not obj.users_collection:
            obj.name = ".BT-archive-" + uuid.uuid4().hex

    def stage(self, scene, objects, state, previous, by_type):
        # Validate replacements *before* freeing names, changing slots or removing modifiers.
        users, skins, blocked = {}, {}, set()
        if not by_type["object"] and not by_type["mesh"]:
            return skins, blocked
        for topic, fields in state.items():
            if topic.startswith("object/") and fields.get("kind") == "MESH":
                users.setdefault(fields["data"], []).append(topic[7:])
        for name, keys in users.items():
            if len(keys) == 1:
                skins[name] = state.get("skin/" + keys[0])
        for topic, name, values in by_type["mesh"]:
            if values is None:
                continue
            data = bpy.data.meshes.get(name)
            old = previous.get(topic)
            if data and not data.is_editmode and (not old or old.get("topology") != values.get("topology")
                         or old.get("shape_layout") != values.get("shape_layout")):
                try:
                    owner = users[name][0] if len(users.get(name, [])) == 1 else None
                    obj = objects.get(owner)
                    if (old and old["topology"] != values["topology"] and obj and obj.data == data
                            and (sculpt.modifier(obj) or data.shape_keys and data.shape_keys.animation_data)):
                        from . import objectstructure
                        detail = "multires/" + owner
                        objectstructure.replace(obj, values, old, skins.get(name), state.get(detail))
                        blocked.update((topic, "skin/" + owner, detail))
                    else:
                        mesh.preflight(data, values, old, skins.get(name))
                except APPLY_ERRORS as exc:
                    self.failures[topic] = str(exc)
                    blocked.update((topic, "slots/" + name))
                    for key in users.get(name, []):
                        blocked.update((kind + "/" + key for kind in ("object", "skin", "multires", "physics")))
        renames = {}
        for topic, key, fields in by_type["object"]:
            if topic in blocked:
                continue
            obj = objects.get(key)
            try:
                if fields is None:
                    self.managed_physics.pop(key, None)
                    if obj:
                        self.archive(scene, key, obj)
                        del objects[key]
                    continue
                name = block_name(fields["name"])
                if fields["kind"] == "MESH":
                    data_name = block_name(fields["data"])
                    incoming = state.get("mesh/" + data_name)
                    changing = not obj or obj.type != "MESH" or obj.data.name != data_name
                    if changing and not incoming:
                        raise ValueError("Missing replacement mesh. Kept local geometry.")
                    if changing and not bpy.data.meshes.get(data_name):
                        # A temporary, unlinked owner also validates incoming shape keys.
                        probe = bpy.data.meshes.new(".BT-check")
                        owner = bpy.data.objects.new(".BT-check", probe)
                        try:
                            mesh.preflight(probe, incoming, skin=skins.get(data_name))
                        finally:
                            bpy.data.objects.remove(owner)
                            bpy.data.meshes.remove(probe)
                if obj and obj.name != name:
                    if obj.mode != "OBJECT":
                        raise ValueError("Cannot rename a busy object")
                    renames[key] = name
            except APPLY_ERRORS as exc:
                self.failures[topic] = str(exc)
                blocked.add(topic)
        # Reject a chain ending at an unrelated ID. Swaps and cycles are valid.
        while True:
            free = {objects[k].name for k in renames}
            invalid = [k for k, n in renames.items() if n not in free and bpy.data.objects.get(n)]
            if not invalid:
                break
            for key in invalid:
                del renames[key]
                blocked.add("object/" + key)
                self.failures["object/" + key] = "Object name already in use"
        for key in renames:
            objects[key].name = ".BT-rename-" + uuid.uuid4().hex
        for key, name in renames.items():
            objects[key].name = name
        return skins, blocked

    def resolve(self, scene, key, values, objects, state):
        kind = values["kind"]
        name = block_name(values["name"])
        obj = objects.get(key)
        if not obj and key in self.unlinked:
            uid, fake_user = self.unlinked[key]
            archived = next((o for o in bpy.data.objects if o.session_uid == uid), None)
            if archived and archived.type == kind and local(archived) and not bpy.data.objects.get(name):
                obj = archived
                scene.collection.objects.link(obj)
                obj.use_fake_user = fake_user
                del self.unlinked[key]
        if not obj:
            obj = scene.objects.get(name)
            if obj:
                old_key = self.ids.get(obj.session_uid, key)
                if old_key != key:
                    if old_key != name or "object/" + old_key in state:
                        raise ValueError("Object name collision")
                    objects.pop(old_key, None)
        if obj and not local(obj):
            raise ValueError("Linked object")
        convert = obj and obj.type != kind
        if convert and (kind not in ("MESH", "CURVE", "FONT") or obj.mode != "OBJECT"
                        or any(s != scene for s in obj.users_scene)):
            raise ValueError("Cannot safely convert object")
        if not obj:
            if kind not in DATA and kind != "EMPTY":
                raise ValueError(f"Start with a matching {kind} object")
            if bpy.data.objects.get(name):
                raise ValueError("Object exists outside this scene")
        data = None
        if kind in DATA:
            blocks = pencil.blocks() if kind == PENCIL else getattr(bpy.data, DATA[kind])
            data_name = block_name(values["data"])
            data = blocks.get(data_name)
            if (not data and kind == "MESH" and obj and not convert and local(obj.data)
                    and obj.data.users == 1 and "mesh/" + obj.data.name not in state):
                # A rename should retain the original shape keys, drivers and local references.
                mesh.preflight(obj.data, state["mesh/" + data_name], skin=state.get("skin/" + key))
                data = obj.data
                data.name = data_name
            if not data:
                if kind in ("CURVE", "FONT"):
                    if kind.lower() + "/" + data_name not in state:
                        raise ValueError("Missing replacement curve")
                    data = blocks.new(data_name, kind)
                else:
                    data = blocks.new(data_name, "POINT") if kind == "LIGHT" else blocks.new(data_name)
            if kind in ("CURVE", "FONT") and (isinstance(data, bpy.types.TextCurve) != (kind == "FONT")
                                             or isinstance(data, bpy.types.SurfaceCurve)):
                raise ValueError("Incompatible curve data")
            if not local(data) and (not obj or data != obj.data):
                raise ValueError("Cannot replace linked data")
        if convert:
            if kind in ("CURVE", "FONT"):
                curves.apply(data, state[kind.lower() + "/" + data.name])
            replacement = bpy.data.objects.new(".BT-convert", data)
            old = obj
            active = bpy.context.view_layer.objects.active == old
            selected = old.select_get()
            old.user_remap(replacement)
            old.name = ".BT-original-" + uuid.uuid4().hex
            old.use_fake_user = True
            self.ids.pop(old.session_uid, None)
            obj = replacement
            if obj.name not in scene.objects:
                scene.collection.objects.link(obj)
            bpy.context.view_layer.update()
            if obj.name in bpy.context.view_layer.objects:
                obj.select_set(selected)
                if active:
                    bpy.context.view_layer.objects.active = obj
        elif not obj:
            obj = bpy.data.objects.new(name, data)
            scene.collection.objects.link(obj)
        elif data and obj.data != data:
            if local(obj.data) and obj.data.users == 1:
                obj.data.use_fake_user = True
            obj.data = data
        obj.name = name
        if obj.name != name:
            raise ValueError("Object name collision")
        self.ids[obj.session_uid] = key
        self.used_ids.add(key)
        objects[key] = obj

    def apply_object(self, obj, fields, objects, scene, state=None):
        if obj.mode != "OBJECT" and obj.mode != "SCULPT":
            raise ValueError("Object is busy")
        _apply_parent(obj, fields, objects)
        constraints = fields.get("constraints")
        if constraints is not None:
            if any(c["type"] == "IK" for c in constraints):
                raise ValueError("IK requires a pose bone")
            rig._check_constraints(constraints)
            rig._apply_constraints(obj, constraints)
        write(obj, OBJECT, fields)
        if obj.type == "MESH":
            stack = fields.get("modifiers")
            if any(spec.get("kind") == "NODES" and "group/" + spec.get("group", "") in self.failures
                   for spec in (stack or [])):
                raise ValueError("Geometry Nodes group failed validation. Kept local modifiers.")
            # A joining client may still have an empty mesh. Validate Hook
            # indices against the incoming cage that follows the modifier stack.
            geometry = (state or {}).get("mesh/" + obj.data.name)
            count = geometry["topology"]["counts"][0] if geometry else None
            apply_modifiers(obj, stack, count)
        if fields.get("collections"):
            collections = set()
            for name in fields["collections"]:
                if not name:
                    col = scene.collection
                else:
                    col = bpy.data.collections.get(block_name(name))
                    if not col:
                        col = bpy.data.collections.new(name)
                        scene.collection.children.link(col)
                    if not local(col) or col not in scene.collection.children_recursive[:]:
                        raise ValueError("Collection outside this scene")
                if obj.name not in col.objects:
                    col.objects.link(obj)
                collections.add(col)
            for col in obj.users_collection:
                if col not in collections and (col == scene.collection or
                       (local(col) and col in scene.collection.children_recursive[:])):
                    col.objects.unlink(obj)

    def apply(self, state, touched, previous):
        scene = self.scene()
        objects = {self.identify(o): o for o in scene.objects if local(o)}
        # Create data-blocks first, then resolve references and copy their contents.
        phases = ("object", "texture", "group", "material", "parent", "slots", "mesh",
                  "lattice", "curve_slots", "curve", "font", "ink_slots", "pencil",
                  "light", "emitter", "camera", "world", "rig", "bone_parent", "skin", "multires", "physics", "anim",
                  "notes", "scene", "compositor")
        if (self.share_textures and "compositor/Main" in self.failures and "compositor/Main" in state
                and _compositor_textures(state["compositor/Main"]).intersection(touched)):
            touched = set(touched) | {"compositor/Main"}
        # A rig can arrive later if another editor is holding its rest
        # bones. Retry only the same child and its still-current binding.
        retry = set()
        for topic, (uid, expected) in self.pending_parents.items():
            obj = objects.get(topic[7:])
            fields = state.get(topic)
            if (obj and obj.session_uid == uid and obj.mode == "OBJECT"
                    and "rig/" + expected[0] in touched and isinstance(fields, dict)
                    and fields.get("parent") == expected):
                retry.add(topic)
        if retry:
            touched = set(touched) | retry
        by_type = {phase: [] for phase in phases}
        for topic in sorted(touched):
            self.pending_parents.pop(topic, None)
            kind, _, key = topic.partition("/")
            self.failures.pop(topic, None)
            if kind in by_type:
                by_type[kind].append((topic, key, state.get(topic)))
        # A new armature has no bones until the rig phase builds its rest
        # skeleton. Keep ordinary modifier and object setup in its old phase.
        by_type["parent"], by_type["bone_parent"] = [], []
        for entry in by_type["object"]:
            fields = entry[2]
            binding = fields.get("parent") if isinstance(fields, dict) else None
            phase = "bone_parent" if isinstance(binding, list) else "parent"
            by_type[phase].append(entry)
        skins, blocked = self.stage(scene, objects, state, previous, by_type)
        for key in _bone_cycles(by_type["bone_parent"], state):
            topic = "object/" + key
            if topic in touched:
                blocked.add(topic)
                self.failures[topic] = "Cyclic parent"
        for phase in phases:
            if phase == "group":
                if by_type[phase]:
                    for topic, name, fields in by_type["material"]:
                        try:
                            if fields and not bpy.data.materials.get(block_name(name)):
                                bpy.data.materials.new(name)
                        except APPLY_ERRORS as exc:
                            self.failures[topic] = str(exc)
                    nodegroups.apply_all(by_type[phase], self.failures)
                continue
            for topic, key, values in by_type[phase]:
                if topic in blocked:
                    continue
                try:
                    if phase == "compositor":
                        if key == "Main":
                            compositor.apply(scene, values)
                        continue
                    if phase == "physics":
                        if key in objects and objects[key].type == "MESH" and (values or previous.get(topic)):
                            # An incoming rigid body does not own pre-existing cloth, or vice versa.
                            current = physics.capture(objects[key]) or {}
                            managed = self.managed_physics.get(key, set())
                            desired = dict(values or {"rigid": None})
                            for kind, item in current.items():
                                if item and kind not in managed and not desired.get(kind):
                                    desired[kind] = item
                            physics.apply(objects[key], desired)
                            self.managed_physics[key] = {k for k, v in (values or {}).items() if v}
                        continue
                    if phase in ("skin", "multires", "rig"):
                        if key in objects:
                            target = objects[key]
                            if phase == "skin":
                                if target.data.is_editmode:
                                    editweights.apply(target, values, previous.get(topic),
                                                      previous.get("mesh/" + target.data.name))
                                else:
                                    rig.apply_skin(target, values)
                            elif phase == "multires":
                                sculpt.apply(target, values, previous.get(topic))
                            elif values is not None:
                                rig.apply(target, values)
                        continue
                    if phase == "anim":
                        target = self.animation_owner(key, objects)
                        if target is not None:
                            animation.apply(target, values)
                        elif values is not None:
                            raise ValueError("Animation target missing")
                        continue
                    if values is None:
                        continue
                    if phase == "object":
                        self.resolve(scene, key, values, objects, state)
                    elif phase == "scene":
                        self.apply_shared(scene, key, values, objects)
                    elif phase == "notes":
                        if self.share_notes and key == "Notes":
                            shared.apply_notes(values, self.backup_notes)
                            self.backup_notes = False
                    elif phase == "mesh":
                        data = bpy.data.meshes.get(block_name(key))
                        old = previous.get(topic)
                        if (local(data) and data.is_editmode and old and
                                values["topology"] != old["topology"] and editmesh.protected(data)):
                            owner = self.edit_owners[key]
                            skin, detail = "skin/" + owner, "multires/" + owner
                            blocked.update((skin, detail))
                            editstructure.apply(data, values, old, state.get(skin), previous.get(skin),
                                                state.get(detail))
                        else:
                            self.apply_block(phase, key, values, old, skins.get(key))
                    elif phase == "camera":
                        camera = bpy.data.cameras[block_name(key)]
                        if local(camera):
                            focus = objects.get(values.get("focus"))
                            if values.get("focus") and not focus:
                                raise ValueError("Missing focus object")
                            if camera.dof.focus_object != focus:
                                camera.dof.focus_object = focus
                            self.apply_block(phase, key, values, previous.get(topic))
                    elif phase in ("parent", "bone_parent"):
                        if topic not in self.failures:
                            self.apply_object(objects[key], values, objects, scene, state)
                    else:
                        self.apply_block(phase, block_name(key), values, previous.get(topic))
                except _MissingBone as exc:
                    self.pending_parents[topic] = (objects[key].session_uid, values["parent"])
                    self.failures[topic] = str(exc)
                except APPLY_ERRORS as exc:
                    self.failures[topic] = str(exc) or "Unsupported change"
        bpy.context.view_layer.update()

    @staticmethod
    def animation_owner(key, objects):
        kind, _, name = key.partition("/")
        if kind in ("object", "keys"):
            obj = objects.get(name)
            if kind == "object" or obj is None:
                return obj
            return getattr(obj.data, "shape_keys", None)
        tree = kind.endswith("_tree")
        owner_type = kind.removesuffix("_tree")
        table = {"camera": "cameras", "light": "lights", "emitter": "lights",
                 "material": "materials", "group": "node_groups", "world": "worlds"}[owner_type]
        owner = getattr(bpy.data, table).get(block_name(name))
        if tree and owner and owner_type != "group":
            return owner.node_tree
        return owner

    def apply_block(self, kind, name, values, previous, skin=None):
        if kind == "texture":
            if self.share_textures:
                textures.apply(name, values, previous)
        elif kind == "material":
            mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
            if not local(mat):
                raise ValueError("Linked material")
            shaders.apply(mat, values)
        elif kind in ("lattice", "curve", "font"):
            data = (bpy.data.lattices if kind == "lattice" else bpy.data.curves).get(name)
            if not local(data) or (kind != "lattice" and data.is_editmode):
                raise ValueError("Missing or busy " + kind)
            if kind == "lattice":
                lattice.apply(data, values, previous)
            else:
                curves.apply(data, values, previous)
        elif kind == "pencil":
            data = pencil.blocks().get(name)
            if not local(data) or pencil_busy(name):
                raise ValueError("Missing or busy Grease Pencil")
            pencil.apply(data, values, previous)
        elif kind in ("mesh", "slots", "curve_slots", "ink_slots"):
            if kind == "ink_slots":
                data = pencil.blocks().get(name)
                if pencil_busy(name) or getattr(data, "is_annotation", False):
                    raise ValueError("Unavailable Grease Pencil slots")
            else:
                data = (bpy.data.curves if kind == "curve_slots" else bpy.data.meshes).get(name)
            if kind == "mesh" and local(data) and data.is_editmode:
                editmesh.apply(data, values, previous)
                return
            if not local(data) or getattr(data, "is_editmode", False):
                raise ValueError("Missing or busy geometry")
            if kind != "mesh":
                names = values["names"]
                if len(names) > 256:
                    raise ValueError("Too many material slots")
                refs = [bpy.data.materials[block_name(n)] if n else None for n in names]
                slots = data.materials
                while len(slots) > len(refs):
                    slots.pop(index=len(slots) - 1)
                for i, mat in enumerate(refs):
                    if i >= len(slots):
                        slots.append(mat)
                    elif slots[i] != mat:
                        slots[i] = mat
            else:
                mesh.apply(data, values, previous=previous, skin=skin)
        elif kind == "camera":
            camera = bpy.data.cameras[name]
            if local(camera):
                write(camera, CAMERA, values)
                write(camera.dof, DOF, values["dof"])
        elif kind == "light":
            light = bpy.data.lights[name]
            if local(light):
                write(light, ("type",), values)
                write(bpy.data.lights[name], LIGHT, values)
        elif kind in ("world", "emitter"):
            block = bpy.data.worlds[name] if kind == "world" else bpy.data.lights[name]
            if local(block):
                if not block.node_tree and hasattr(block, "use_nodes"):
                    block.use_nodes = True
                if block.node_tree:
                    shaders.apply_tree(block.node_tree, values)
