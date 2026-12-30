# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional scene channels. No file paths, executable settings or arbitrary IDs."""
import math

import bpy

RENDER = {
    "resolution_x": (4, 16384), "resolution_y": (4, 16384),
    "resolution_percentage": (1, 200), "pixel_aspect_x": (1, 200),
    "pixel_aspect_y": (1, 200), "fps": (1, 1000), "fps_base": (0.01, 120),
    "film_transparent": (0, 1),
}
RANGE = {"frame_start": (0, 1048574), "frame_end": (0, 1048574), "frame_step": (1, 1048574)}
MAX_TEXT = 256 * 1024
MAX_LINES = 8192


def checked(owner, fields, values):
    for name, (low, high) in fields.items():
        value = values[name]
        if (type(value) is not type(getattr(owner, name)) or not low <= value <= high
                or not math.isfinite(value)):
            raise ValueError(f"Outside shared range for {name}")


def render(scene, values=None):
    if values is None:
        values = {k: getattr(scene.render, k) for k in RENDER}
        values.update({k: getattr(scene, k) for k in RANGE})
        apply = False
    else:
        apply = True
    checked(scene.render, RENDER, values)
    checked(scene, RANGE, values)
    if values["frame_end"] < values["frame_start"]:
        raise ValueError("Invalid frame range")
    if apply:
        for target, keys in ((scene.render, RENDER), (scene, RANGE)):
            for name in keys:
                if getattr(target, name) != values[name]:
                    setattr(target, name, values[name])
    return values


def playhead(scene, values=None):
    if values is None:
        return {"frame": scene.frame_current, "subframe": scene.frame_subframe}
    frame, offset = values["frame"], values["subframe"]
    if (type(frame) is not int or abs(frame) > 1048574 or
            type(offset) not in (int, float) or not 0 <= offset < 1):
        raise ValueError("Invalid playhead")
    if (scene.frame_current, scene.frame_subframe) != (frame, offset):
        scene.frame_set(frame, subframe=offset)


def note_block():
    text = bpy.data.texts.get("Notes")
    if text:
        if (text.filepath or text.library or text.use_module or not text.is_editable
                or getattr(text, "is_in_memory", True) is False):
            raise ValueError("Use a local internal text named Notes with Register disabled")
        for screen in bpy.data.screens:
            for area in screen.areas:
                for space in area.spaces:
                    if (space.type == "TEXT_EDITOR" and space.text == text
                            and getattr(space, "use_live_edit", False)):
                        raise ValueError("Disable Live Edit before sharing Notes")
    return text


def check_text(body):
    if (not isinstance(body, str) or "\0" in body or "\r" in body
            or len(body.encode()) > MAX_TEXT or body.count("\n") >= MAX_LINES):
        raise ValueError("Notes must fit in 256 KiB and 8192 lines")


def notes():
    text = note_block()
    if not text:
        return None
    body = text.as_string()
    check_text(body)
    lines = body.split("\n")
    return {"count": len(lines), **{str(i): line for i, line in enumerate(lines)}}


def apply_notes(values, backup):
    count = values["count"]
    if type(count) is not int or not 1 <= count <= MAX_LINES or len(values) != count + 1:
        raise ValueError("Invalid Notes layout")
    lines = [values[str(i)] for i in range(count)]
    if not all(isinstance(s, str) and "\n" not in s for s in lines):
        raise ValueError("Invalid Notes lines")
    body = "\n".join(lines)
    check_text(body)
    text = note_block()
    if text is None:
        text = bpy.data.texts.new("Notes")
    elif text.as_string() == body:
        return
    elif backup and text.as_string():
        saved = text.copy()
        saved.name = "Notes (before joining)"
        saved.use_fake_user = True
    endpoints = [(text.current_line_index, text.current_character),
                 (text.select_end_line_index, text.select_end_character)]
    # Only ever assign plain text. No operators or execution context.
    text.from_string(body)
    selection = []
    for row, col in endpoints:
        row = min(row, count - 1)
        selection.extend((row, min(col, len(lines[row]))))
    text.select_set(*selection)
