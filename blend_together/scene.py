# SPDX-License-Identifier: GPL-3.0-or-later
"""Scene adapter. All data access happens on Blender's main thread."""

import math
import time
import uuid

import bpy
from mathutils import Matrix

from . import animation, curves, editmesh, lattice, mesh, rig, sculpt, shaders, textures
from .modifiers import apply_modifiers, capture_modifiers

if bpy.app.version < (4, 3, 0):
    from . import pencil_legacy as pencil
    PENCIL = "GPENCIL"
else:
    from . import pencil
    PENCIL = "GREASEPENCIL"

OBJECT = ("rotation_mode", "location", "rotation_euler", "rotation_quaternion",
          "rotation_axis_angle", "scale", "color", "hide_render", "display_type",
          "show_in_front", "empty_display_type", "empty_display_size")
LIGHT = ("type", "color", "energy", "use_shadow", "shadow_soft_size", "angle",
         "shape", "size", "size_y", "spot_size", "spot_blend", "spread")
CAMERA = ("type", "lens", "sensor_fit", "sensor_width", "sensor_height", "shift_x",
          "shift_y", "ortho_scale", "clip_start", "clip_end", "display_size")
DOF = ("use_dof", "focus_distance", "aperture_fstop", "aperture_blades", "aperture_ratio")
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


def shader_groups(tree, result):
    if not tree:
        return
    for node in tree.nodes:
        group = getattr(node, "node_tree", None)
        if group and group.type == "SHADER" and local(group) and group.name not in result:
            result[group.name] = group
            shader_groups(group, result)


class Scene:
    def __init__(self, scene, share_textures=False):
        self.share_textures = share_textures
        self.refresh = set()
        self.pending_sculpts = set()
        self.edit_meshes = set()
        self.next_images = self.next_surface = 0
        self.uid = scene.session_uid
        self.moved = set()
        self.rescan = False
        self.next_audit = 0
        self.ids = {}
        self.unlinked = {}
        self.dirty = set()
        self.warnings = {}
        self.failures = {}

    def scene(self):
        scene = bpy.context.scene
        if not scene or scene.session_uid != self.uid:
            raise RuntimeError("Scene changed. Join again from the intended scene.")
        return scene

    def identify(self, obj):
        # Local UIDs survive renames without adding properties to user objects.
        if obj.session_uid not in self.ids:
            key = obj.name
            if key in self.ids.values():
                key = uuid.uuid4().hex
            self.ids[obj.session_uid] = key
        return self.ids[obj.session_uid]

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
                action("keys", name, obj.data.shape_keys)
                key, detail = "skin/" + name, "multires/" + name
                if obj.data.is_editmode or obj.use_dynamic_topology_sculpting:
                    keep(key)
                    keep(detail)
                    continue
                if obj.vertex_groups or any(m.type == "ARMATURE" for m in obj.modifiers):
                    if (full or key not in previous or key in self.refresh or
                            obj.data.name in self.dirty or obj.mode == "WEIGHT_PAINT"):
                        sample(key, rig.capture_skin, obj)
                    else:
                        keep(key)
                if sculpt.modifier(obj):
                    if (full or detail not in previous or detail in self.refresh or
                            now >= self.next_surface and (obj.mode == "SCULPT" or obj.data.name in self.dirty)):
                        sample(detail, sculpt.capture, obj)
                    else:
                        keep(detail)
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
                sample(key, textures.capture, image)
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

    def motion(self, previous, topics=(), dragging=False):
        # Only read existing data. Blender owns the live edit cage during a drag.
        keys = self.moved.union(topics)
        self.moved.clear()
        active = bpy.context.view_layer.objects.active
        selected = getattr(bpy.context, "selected_objects", None) if dragging else None
        for obj in selected or (active,):
            if not obj:
                continue
            if obj.mode == "EDIT" and obj.type == "LATTICE":
                keys.add("lattice/" + obj.data.name)
            elif obj.mode == "OBJECT" and obj.session_uid in self.ids:
                keys.add("object/" + self.ids[obj.session_uid])
        result = previous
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
            elif key.startswith("lattice/"):
                data = bpy.data.lattices.get(key[8:])
                if not local(data):
                    self.rescan = True
                    continue
                try:
                    value = lattice.capture(data, old)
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
                    self.apply_block("lattice", topic[8:], state[topic], previous[topic])
            except (KeyError, AttributeError, RuntimeError, TypeError, ValueError, IndexError) as exc:
                self.failures[topic] = str(exc) or "Unsupported change"
        bpy.context.view_layer.update()
        return True

    def capture(self, previous, full=False, force=False, topics=()):
        scene = self.scene()
        now = time.monotonic()
        if (previous and not full and not force and not self.rescan and not self.refresh
                and not self.dirty and not self.pending_sculpts and now < self.next_audit):
            return self.motion(previous, topics)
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
        editing = set()
        result, materials, groups, objects = {}, {}, {}, {}
        self.warnings.clear()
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
            if obj.type == "MESH":
                fields["modifiers"] = capture_modifiers(obj)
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
                result[topic] = dict(read(data, CAMERA), dof=read(data.dof, DOF))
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
                        result[topic] = lattice.capture(data, previous.get(topic))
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
                        self.pending_sculpts.add(data.name)
                        self.warnings[topic] = "Publish Dyntopo to send this sculpt"
                        continue
                    editing.add(data.name)
                    if full or data.name in self.dirty or data.name not in self.edit_meshes:
                        try:
                            result[topic] = editmesh.capture(data, previous.get(topic))
                            result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                        except (ValueError, RuntimeError, TypeError) as exc:
                            self.warnings[topic] = str(exc)
                    continue
                if data.name in self.edit_meshes:
                    self.dirty.add(data.name)
                if data.name in self.pending_sculpts:
                    self.dirty.add(data.name)
                    self.pending_sculpts.discard(data.name)
                result[slots] = {"names": [m.name if m else "" for m in data.materials]}
                if not full and topic in previous and data.name not in self.dirty and obj.mode != "SCULPT":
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
            result["group/" + name] = shaders.capture_tree(group)
        self.edit_meshes = editing
        self.capture_extras(result, previous, objects, materials, groups, full)
        self.dirty.clear()
        return result

    def resolve(self, scene, key, values, objects):
        kind = values["kind"]
        name = block_name(values["name"])
        obj = objects.get(key)
        if not obj and key in self.unlinked:
            uid, fake_user = self.unlinked[key]
            archived = next((o for o in bpy.data.objects if o.session_uid == uid), None)
            if archived and archived.type == kind and local(archived):
                obj = archived
                scene.collection.objects.link(obj)
                obj.use_fake_user = fake_user
                del self.unlinked[key]
        if not obj:
            obj = scene.objects.get(name)
            if obj and self.ids.get(obj.session_uid, key) != key:
                if self.ids.get(obj.session_uid) != obj.name:
                    raise ValueError("Object name collision")
        if obj and (not local(obj) or obj.type != kind):
            raise ValueError("Object name already used with a different type or library")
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
            if not data:
                if kind in ("CURVE", "FONT"):
                    data = blocks.new(data_name, kind)
                else:
                    data = blocks.new(data_name, "POINT") if kind == "LIGHT" else blocks.new(data_name)
            if kind in ("CURVE", "FONT") and (isinstance(data, bpy.types.TextCurve) != (kind == "FONT")
                                             or isinstance(data, bpy.types.SurfaceCurve)):
                raise ValueError("Incompatible curve data")
            if not local(data) and (not obj or data != obj.data):
                raise ValueError("Cannot replace linked data")
        if not obj:
            obj = bpy.data.objects.new(name, data)
            scene.collection.objects.link(obj)
        elif data and obj.data != data:
            obj.data = data
        obj.name = name
        self.ids[obj.session_uid] = key
        objects[key] = obj

    def apply_object(self, obj, fields, objects, scene):
        if obj.mode != "OBJECT" and obj.mode != "SCULPT":
            raise ValueError("Object is busy")
        if "parent" in fields and obj.parent_type == "OBJECT":
            target = fields["parent"]
            parent = objects.get(target)
            if target and not parent:
                raise ValueError("Missing parent")
            if parent == obj or (parent and parent in obj.children_recursive):
                raise ValueError("Cyclic parent")
            if obj.parent != parent:
                obj.parent = parent
            if plain(obj.matrix_parent_inverse) != fields["inverse"]:
                obj.matrix_parent_inverse = Matrix(fields["inverse"])
        write(obj, OBJECT, fields)
        if obj.type == "MESH":
            apply_modifiers(obj, fields.get("modifiers"))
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
        phases = ("object", "parent", "texture", "group", "material", "slots", "mesh",
                  "lattice", "curve_slots", "curve", "font", "ink_slots", "pencil",
                  "light", "emitter", "camera", "world", "rig", "skin", "multires", "anim")
        by_type = {phase: [] for phase in phases}
        for topic in sorted(touched):
            kind, _, key = topic.partition("/")
            self.failures.pop(topic, None)
            if kind in by_type:
                by_type[kind].append((topic, key, state.get(topic)))
        by_type["parent"] = by_type["object"]
        for phase in phases:
            for topic, key, values in by_type[phase]:
                try:
                    if phase in ("skin", "multires", "rig"):
                        if key in objects:
                            target = objects[key]
                            if phase == "skin":
                                rig.apply_skin(target, values)
                            elif phase == "multires":
                                sculpt.apply(target, values)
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
                        if phase == "object" and key in objects:
                            obj = objects.pop(key)
                            # Keep a recoverable data-block, never delete from disk or other scenes.
                            self.unlinked[key] = (obj.session_uid, obj.use_fake_user)
                            obj.use_fake_user = True
                            for col in obj.users_collection:
                                if col == scene.collection or (local(col) and
                                        col in scene.collection.children_recursive[:]):
                                    col.objects.unlink(obj)
                        continue
                    if phase == "object":
                        self.resolve(scene, key, values, objects)
                    elif phase == "parent":
                        if topic not in self.failures:
                            self.apply_object(objects[key], values, objects, scene)
                    else:
                        self.apply_block(phase, block_name(key), values, previous.get(topic))
                except (KeyError, AttributeError, RuntimeError, TypeError, ValueError, IndexError) as exc:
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

    def apply_block(self, kind, name, values, previous):
        if kind == "texture":
            if self.share_textures:
                textures.apply(name, values, previous)
        elif kind == "group":
            group = bpy.data.node_groups.get(name)
            if not local(group) or group.type != "SHADER":
                raise ValueError("Missing editable shader group")
            shaders.apply_tree(group, values)
        elif kind == "material":
            mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
            if not local(mat):
                raise ValueError("Linked material")
            shaders.apply(mat, values)
        elif kind in ("lattice", "curve", "font"):
            data = (bpy.data.lattices if kind == "lattice" else bpy.data.curves).get(name)
            if not local(data) or data.is_editmode:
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
                mesh.apply(data, values, previous=previous)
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
