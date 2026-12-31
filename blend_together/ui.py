# SPDX-License-Identifier: GPL-3.0-or-later

import re
import secrets
import textwrap
import time
import traceback

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, FloatProperty, IntProperty, PointerProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup, WindowManager

from . import presence, sculpt, textures
from .session import Session, address

active = None
failure = ""
redraw_at = 0


def tr(en, fr):
    return fr if bpy.app.translations.locale.startswith("fr") else en


def redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in {"VIEW_3D", "NODE_EDITOR"}:
                for region in area.regions:
                    if region.type == "UI":
                        region.tag_redraw()


@persistent
def stop(*args):
    global active
    running, active = active, None
    if running:
        running.close()


@persistent
def clear_edit_buffer(*args):
    if active:
        active.adapter.edit_buffer.clear()


@persistent
def mark_changes(scene, depsgraph):
    if not active:
        return
    adapter = active.adapter
    for change in depsgraph.updates:
        # Updates reference evaluated objects, whose session UIDs differ from
        # the source IDs captured from the editable scene.
        block = change.id.original
        if isinstance(block, bpy.types.Mesh):
            adapter.dirty.add(block.name)
        elif isinstance(block, bpy.types.Key):
            data = block.user
            if isinstance(data, bpy.types.Mesh):
                adapter.dirty.add(data.name)
        elif isinstance(block, bpy.types.Text) and adapter.share_notes:
            adapter.refresh.add("notes/Notes")
        elif block.bl_rna.identifier in {"GreasePencil", "GreasePencilv3"}:
            adapter.refresh.add("pencil/" + block.name)
        elif isinstance(block, bpy.types.Lattice):
            adapter.moved.add("lattice/" + block.name)
        elif isinstance(block, bpy.types.Object):
            if block.type == "MESH" and change.is_updated_geometry:
                adapter.dirty.add(block.data.name)
            elif block.type in {"GPENCIL", "GREASEPENCIL"} and change.is_updated_geometry:
                adapter.refresh.add("pencil/" + block.data.name)
            elif block.type == "LATTICE" and change.is_updated_geometry:
                adapter.moved.add("lattice/" + block.data.name)
            # Blender tags every object for shading after a BMesh export.
            # Actual materials and node trees have separate notifications.
            # Leave an unflagged edit to the scheduled scene audit.
            if (adapter.edit_meshes and change.is_updated_shading and not change.is_updated_geometry
                    and not change.is_updated_transform and block.session_uid in adapter.ids):
                continue
            if not (block.type == "MESH" and block.mode == "EDIT" and change.is_updated_geometry
                    and block.data.name in adapter.edit_meshes):
                adapter.mark_object(block, transform=change.is_updated_transform or block.type == "LATTICE")
        elif isinstance(block, (bpy.types.Curve, bpy.types.Material, bpy.types.NodeTree,
                                bpy.types.Collection, bpy.types.Armature, bpy.types.Light,
                                bpy.types.Camera, bpy.types.Action, bpy.types.World)):
            adapter.rescan = True


def tick():
    global failure, redraw_at
    if not active:
        return None
    try:
        settings = bpy.context.window_manager.blend_together
        active.interval = settings.interval
        if active.tracker:
            active.tracker.update(settings)
        active.tick()
        if time.monotonic() >= redraw_at:
            redraw()
            redraw_at = time.monotonic() + 0.4
        return min(0.016, active.interval / 3)
    except Exception as exc:
        traceback.print_exc()
        failure = str(exc) or type(exc).__name__
        stop()
        redraw()
        return None


class BT_Settings(PropertyGroup):
    nickname: StringProperty(name="Name", default="Artist", maxlen=64, options={"SKIP_SAVE"})
    ip: StringProperty(name="IPv4", default="127.0.0.1", maxlen=15, options={"SKIP_SAVE"})
    port: IntProperty(name="Port", min=1024, max=65535, default=9045, options={"SKIP_SAVE"})
    token: StringProperty(name="Token", subtype="PASSWORD", maxlen=128, options={"SKIP_SAVE"})
    fingerprint: StringProperty(name="TLS fingerprint", maxlen=64, options={"SKIP_SAVE"})
    public_ip: StringProperty(name="Public IPv4", maxlen=15, options={"SKIP_SAVE"})
    share_textures: BoolProperty(name="Share textures", default=True, options={"SKIP_SAVE"})
    share_render: BoolProperty(name="Share output size, FPS & range", options={"SKIP_SAVE"})
    share_timeline: BoolProperty(name="Share timeline position", options={"SKIP_SAVE"})
    share_notes: BoolProperty(name="Share internal text Notes", options={"SKIP_SAVE"},
                              description="Share only the internal Notes text with everyone in this room")
    share_view: BoolProperty(name="Share my view", default=True, options={"SKIP_SAVE"})
    share_pointer: BoolProperty(name="Share pointer and text cursor", default=True, options={"SKIP_SAVE"})
    show_views: BoolProperty(name="Show views", default=True, options={"SKIP_SAVE"})
    show_pointers: BoolProperty(name="Show pointers", default=True, options={"SKIP_SAVE"})
    interval: FloatProperty(name="Update interval", subtype="TIME", default=0.04,
                            min=0.02, max=3, precision=2, options={"SKIP_SAVE"})


class BT_OT_connect(Operator):
    bl_idname = "blend_together.connect"
    bl_label = "BlendTogether"
    bl_options = {"INTERNAL"}
    host: BoolProperty(default=False, options={"SKIP_SAVE"})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        box = self.layout.column(align=True)
        box.label(text=tr("Use a saved working copy.", "Travaillez sur une copie sauvegardée."), icon="INFO")
        box.label(text=tr("Shared edits change local data.", "Les éditions partagées modifient les données locales."))
        box.label(text=tr("Keep the invitation secret. Only invite trusted artists.",
                          "Invitation secrète, réservée aux personnes de confiance."))
        cfg = context.window_manager.blend_together
        if cfg.share_view or cfg.share_pointer:
            box.label(text=tr("Your enabled view and pointer are shared.",
                              "Vue et pointeur partagés selon vos réglages."), icon="HIDE_OFF")
        if cfg.share_notes:
            box.label(text=tr("Everyone in this room can read Notes.",
                              "Tout le salon peut lire le texte Notes."), icon="INFO")
        if cfg.share_textures:
            box.label(text=tr("Referenced shader images will be shared.",
                              "Les images des shaders seront partagées."))
        if self.host and not cfg.ip.startswith("127."):
            box.prop(cfg, "public_ip", text=tr("Invite IP (optional)", "IP publique (facultatif)"))
        if self.host:
            box.label(text=tr("Host from this scene and generate a new token.",
                              "Héberger cette scène avec un nouveau jeton."))
        else:
            box.label(text=tr("Room state replaces matching data on join.",
                              "Les données homonymes seront remplacées à la connexion."))

    def execute(self, context):
        global active, failure
        if active:
            return {"CANCELLED"}
        cfg = context.window_manager.blend_together
        token = secrets.token_urlsafe(24) if self.host else cfg.token
        try:
            if self.host and cfg.public_ip:
                address(cfg.public_ip, "host")
            active = Session(cfg.ip, cfg.port, cfg.nickname, token, self.host, cfg.interval,
                             cfg.share_textures, cfg.fingerprint, share_render=cfg.share_render,
                             share_timeline=cfg.share_timeline, share_notes=cfg.share_notes)
            active.tracker = presence.Tracker(active)
            active.tracker.start()
            if not bpy.app.timers.is_registered(tick):
                bpy.app.timers.register(tick, first_interval=0.02)
        except Exception as exc:
            stop()
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        cfg.token = ""
        failure = ""
        return {"FINISHED"}


class BT_OT_leave(Operator):
    bl_idname = "blend_together.leave"
    bl_label = "Disconnect"
    bl_options = {"INTERNAL"}

    def invoke(self, context, event):
        if active and active.host:
            return context.window_manager.invoke_confirm(
                self, event, title=tr("End the room for everyone?", "Fermer le salon pour tous ?"),
                message=tr("Save your copies before leaving.", "Sauvegardez vos copies avant de quitter."))
        return self.execute(context)

    def execute(self, context):
        stop()
        redraw()
        return {"FINISHED"}


class BT_OT_copy(Operator):
    bl_idname = "blend_together.copy_invite"
    bl_label = "Copy private invitation"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        if not active:
            return {"CANCELLED"}
        ip = context.window_manager.blend_together.public_ip if active.fingerprint else ""
        context.window_manager.clipboard = (
            f"bt2|{ip or active.ip}|{active.port}|{active.fingerprint}|{active.token}")
        self.report({"INFO"}, tr("Invitation copied. Share privately.", "Invitation copiée. À transmettre en privé."))
        return {"FINISHED"}


class BT_OT_paste(Operator):
    bl_idname = "blend_together.paste_invite"
    bl_label = "Paste invitation"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        cfg = context.window_manager.blend_together
        try:
            scheme, ip, port, pin, token = context.window_manager.clipboard.strip().split("|", 4)
            ip, port = address(ip, pin), int(port)
            if (not ip.startswith("127.") or pin) and not re.fullmatch(r"[a-f0-9]{64}", pin):
                raise ValueError()
            if scheme != "bt2" or not 1024 <= port <= 65535 or not 1 <= len(token) <= 128:
                raise ValueError()
        except ValueError:
            self.report({"ERROR"}, tr("Invalid invitation", "Invitation invalide"))
            return {"CANCELLED"}
        cfg.ip, cfg.port, cfg.token, cfg.fingerprint = ip, port, token, pin
        return {"FINISHED"}


class BT_OT_publish_sculpt(Operator):
    bl_idname = "blend_together.publish_sculpt"
    bl_label = "Publish sculpt and turn off Dyntopo"
    bl_options = {"INTERNAL"}

    def execute(self, context):
        if not active or not context.active_object:
            return {"CANCELLED"}
        try:
            sculpt.finish_dyntopo(context.active_object)
        except (ValueError, RuntimeError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        active.adapter.dirty.add(context.active_object.data.name)
        active.next_capture = 0
        return {"FINISHED"}


def note(layout, message, icon="INFO"):
    for i, line in enumerate(textwrap.wrap(message, width=34)):
        layout.label(text=line, icon=icon if not i else "BLANK1")


def share_options(layout, cfg):
    layout.prop(cfg, "share_view", text=tr("Share my view", "Partager ma vue"))
    layout.prop(cfg, "share_pointer", text=tr("Share pointer & caret", "Partager mes curseurs"))


class BT_Panel:
    bl_label = "BlendTogether"
    bl_region_type = "UI"
    bl_category = "Together"

    def draw(self, context):
        layout = self.layout
        cfg = context.window_manager.blend_together
        if not active:
            if failure:
                note(layout.box(), failure, "ERROR")
            if not bpy.app.online_access:
                note(layout.box(), tr("Enable Allow Online Access in Preferences > System.",
                                      "Autorisez l’accès en ligne dans Préférences > Système."))
            layout.prop(cfg, "nickname", text=tr("Name", "Pseudo"))
            col = layout.column(align=True)
            col.prop(cfg, "ip")
            col.prop(cfg, "port")
            col.prop(cfg, "interval", text=tr("Interval (s)", "Intervalle (s)"))
            layout.prop(cfg, "share_textures", text=tr("Share textures", "Partager les textures"))
            layout.prop(cfg, "share_render", text=tr("Share output & FPS", "Partager format et cadence"))
            layout.prop(cfg, "share_timeline", text=tr("Share playhead", "Partager la tête de lecture"))
            layout.prop(cfg, "share_notes", text=tr("Share text named Notes", "Partager le texte Notes"))
            share_options(layout, cfg)
            if cfg.ip.startswith("127."):
                note(layout, tr("Local only. For a team, enter your VPN IPv4 before hosting.",
                                "Local uniquement. Pour un groupe, indiquez votre IPv4 VPN avant d’héberger."))
            host = layout.row()
            host.enabled = bpy.app.online_access
            host.scale_y = 1.3
            host.operator("blend_together.connect", text=tr("Host a room", "Créer un salon"),
                          icon="NETWORK_DRIVE").host = True
            join = layout.box()
            join.operator("blend_together.paste_invite", text=tr("Paste invitation", "Coller l’invitation"),
                          icon="PASTEDOWN")
            join.prop(cfg, "token", text=tr("Token", "Jeton"))
            if not cfg.ip.startswith("127."):
                join.prop(cfg, "fingerprint", text=tr("TLS pin", "Empreinte TLS"))
            row = join.row()
            row.enabled = bool(cfg.token) and bpy.app.online_access
            row.operator("blend_together.connect", text=tr("Join room", "Rejoindre le salon"),
                         icon="LINKED").host = False
            return
        room = active.replica
        if room:
            box = layout.box()
            syncing = active.reconnecting or room.waiting is not None or active.inbox or active.deferred
            label = tr("Syncing", "Synchronisation") if syncing else tr("Connected", "Connecté")
            if active.reconnecting:
                label = tr("Reconnecting", "Reconnexion") + f" {active.reconnecting}/6"
            box.label(text=f"{label}  ·  r{room.revision}", icon="TIME" if syncing else "CHECKMARK")
            if active.latency is not None:
                box.label(text=tr("Relay round trip", "Aller-retour relais") + f"   {active.latency} ms")
            box.label(text=f"{active.ip}  /  {active.port}")
            box.prop(cfg, "interval", text=tr("Interval (s)", "Intervalle (s)"))
            if active.fingerprint:
                box.label(text=tr("Encrypted · TLS", "Chiffré · TLS"), icon="LOCKED")
            share_options(box, cfg)
            row = box.row(align=True)
            row.prop(cfg, "show_views", text=tr("Views", "Vues"), toggle=True, icon="CAMERA_DATA")
            row.prop(cfg, "show_pointers", text=tr("Pointers", "Curseurs"), toggle=True, icon="CURSOR")
            obj = context.active_object
            if obj and obj.type == "MESH" and obj.mode == "EDIT":
                topic = "mesh/" + obj.data.name
                if topic not in active.deferred and topic not in active.adapter.warnings and topic in room.server:
                    box.label(text=tr("Shared mesh edits", "Maillage en édition partagée"), icon="MESH_DATA")
            if obj and obj.type == "MESH" and obj.use_dynamic_topology_sculpting:
                box.operator("blend_together.publish_sculpt",
                             text=tr("Publish and exit Dyntopo", "Publier et quitter Dyntopo"))
            if active.host and room.revision:
                box.operator("blend_together.copy_invite", text=tr("Copy invitation", "Copier l’invitation"),
                             icon="COPYDOWN")
            layout.label(text=tr("Artists", "Artistes") + f"  ({len(active.peers)})", icon="COMMUNITY")
            people = layout.column(align=True)
            for uid, name in active.peers.items():
                if uid == room.client:
                    people.label(text=name + tr("  (you)", "  (vous)"), icon="USER")
                else:
                    obj, mode = active.presence.get(uid, ("", ""))
                    row = people.row(align=True)
                    row.label(text=f"{name}   {obj}   {mode.title()}", icon="USER")
                    visual = active.visuals.get(uid, {})
                    if context.area.type == "VIEW_3D" and "rotation" in visual:
                        row.operator("blend_together.match_view", text="", icon="VIEW_CAMERA").peer = uid
                    if cfg.show_pointers and "caret" in visual:
                        line, column = visual["caret"]
                        people.label(text=tr("Line", "Ligne") + f" {line + 1}  ·  " +
                                     tr("Column", "Colonne") + f" {column + 1}", icon="TEXT")
            if active.deferred and active.was_dragging:
                note(layout.box(), tr("Incoming edits will apply after the transform.",
                                      "Les modifications arriveront à la fin du geste."))
            elif active.deferred:
                note(layout.box(), tr("Pending changes. Return to Object Mode.",
                                      "Changements en attente. Revenez en mode Objet."))
            if room.conflicts:
                note(layout.box(), tr("Room won concurrent edits on ", "Priorité au salon sur ") +
                     ", ".join(sorted(room.conflicts)[:3]), "ERROR")
            for name in list(active.adapter.recoveries.values())[:3]:
                note(layout.box(), tr("Local mesh copy saved as ", "Copie locale du maillage sous ") + name)
            problems = {**active.adapter.warnings, **active.adapter.failures}
            if problems:
                box = layout.box()
                box.label(text=tr("Skipped", "Ignorés") + f"  ({len(problems)})", icon="ERROR")
                for key, reason in list(problems.items())[:3]:
                    note(box, f"{key} — {reason}")
        else:
            layout.label(text=tr("Connecting…", "Connexion…"), icon="TIME")
        label = tr("End room", "Fermer le salon") if active.host else tr("Leave", "Quitter")
        layout.operator("blend_together.leave", text=label, icon="UNLINKED")


class BT_PT_view(BT_Panel, Panel):
    bl_space_type = "VIEW_3D"


class BT_PT_nodes(BT_Panel, Panel):
    bl_space_type = "NODE_EDITOR"


CLASSES = (BT_Settings, BT_OT_connect, BT_OT_leave, BT_OT_copy, BT_OT_paste,
           BT_OT_publish_sculpt, presence.BT_OT_observe_pointer, presence.BT_OT_match_view,
           BT_PT_view, BT_PT_nodes)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    WindowManager.blend_together = PointerProperty(type=BT_Settings, options={"SKIP_SAVE"})
    for handlers in (bpy.app.handlers.save_pre, bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre):
        handlers.append(clear_edit_buffer)
    bpy.app.handlers.save_pre.append(textures.pack_dirty)
    bpy.app.handlers.load_pre.append(stop)
    bpy.app.handlers.depsgraph_update_post.append(mark_changes)


def unregister():
    stop()
    if bpy.app.timers.is_registered(tick):
        bpy.app.timers.unregister(tick)
    bpy.app.handlers.depsgraph_update_post.remove(mark_changes)
    bpy.app.handlers.load_pre.remove(stop)
    bpy.app.handlers.save_pre.remove(textures.pack_dirty)
    for handlers in (bpy.app.handlers.save_pre, bpy.app.handlers.undo_pre, bpy.app.handlers.redo_pre):
        handlers.remove(clear_edit_buffer)
    del WindowManager.blend_together
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
