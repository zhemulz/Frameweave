# SPDX-License-Identifier: GPL-3.0-or-later
"""Frameweave-owned audio rows. The strips and audio remain native VSE data."""

import math

import bpy
from bpy.props import EnumProperty, FloatProperty, StringProperty

from . import engine

TAG = "_frameweave_audio_v1"

# Blender 5.3 uses the first column; earlier Blender releases expose the second.
_PROPS = {
    "content_start": "frame_start",
    "content_end": "frame_duration",
    "content_duration": "frame_duration",
    "left_handle": "frame_final_start",
    "right_handle": "frame_final_end",
    "left_handle_offset": "frame_offset_start",
    "right_handle_offset": "frame_offset_end",
}


def _top(editor):
    return editor.strips if hasattr(editor, "strips") else editor.sequences


def _get(strip, prop):
    if hasattr(strip, prop):
        return getattr(strip, prop)
    if prop == "content_end":
        return math.ceil(strip.frame_start + strip.frame_duration)
    return getattr(strip, _PROPS[prop])


def _set(strip, prop, value):
    name = prop if hasattr(strip, prop) else _PROPS[prop]
    setattr(strip, name, value)


def _owned(strip):
    return strip.type == 'SOUND' and strip.get(TAG, False) == True  # ID bools may deserialize as 1.


def timing(strip):
    """Inclusive timing used by Frameweave; Blender's right handle is exclusive."""
    return int(_get(strip, "left_handle")), int(_get(strip, "right_handle")) - 1


def list_rows(scene):
    editor = scene.sequence_editor
    if not editor:
        return []
    return sorted((st for st in _top(editor) if _owned(st)),
                  key=lambda st: (st.channel, timing(st)[0], st.name.casefold()))


def _channel_locked(editor, number):
    return any(ch.lock for i, ch in enumerate(editor.channels)
               if getattr(ch, "number", i) == number)


def _has_strip_animation(scene, strip):
    ad = scene.animation_data
    if not ad:
        return False
    path = strip.path_from_id()
    def matches(fcurve):
        return fcurve.data_path.startswith(path + ".") or fcurve.data_path.startswith(path + "[")
    if any(matches(fc) for fc in ad.drivers):
        return True
    if any(matches(fc) for fc in engine.allcurves(ad.action, ad.action_slot)):
        return True
    def nla_has(st):
        if st.type == 'CLIP':
            return any(matches(fc) for fc in engine.allcurves(st.action, st.action_slot))
        return any(nla_has(child) for child in st.strips) if st.type == 'META' else False
    return any(nla_has(st) for track in ad.nla_tracks for st in track.strips)


def _frame(value):
    if not math.isfinite(value) or abs(value - round(value)) > 1e-4:
        raise ValueError("音频边界必须是整帧")
    result = round(value)
    if not -1048500 <= result <= 1048500:
        raise ValueError("超出音频帧范围")
    return result


def _snapshot(strip):
    return tuple(_get(strip, p) for p in ("content_start", "left_handle", "right_handle",
                                        "left_handle_offset", "right_handle_offset", "content_duration"))


def _restore(strip, snapshot):
    raw, left, right, *_ = snapshot
    if _get(strip, "content_start") != raw:
        _set(strip, "content_start", raw)
    if _get(strip, "right_handle") <= left:
        _set(strip, "right_handle", right)
    if _get(strip, "left_handle") != left:
        _set(strip, "left_handle", left)
    if _get(strip, "right_handle") != right:
        _set(strip, "right_handle", right)


def apply(scene, strip_name, start, end, kind):
    """Move / trim an owned top-level audio clip without shuffling other VSE strips."""
    if scene is None or not scene.is_editable:
        return False, "场景不可编辑"
    editor = scene.sequence_editor
    if not editor:
        return False, "找不到音频条"
    strips = _top(editor)
    strip = strips.get(strip_name)
    if not strip or not _owned(strip):
        return False, "找不到织帧导入的音频条（嵌套片段请在序列编辑器中编辑）"
    if strip.lock or _channel_locked(editor, strip.channel):
        return False, "声音条或所在频道已锁定"
    if not strip.sound:
        return False, "找不到音频数据"
    if len(getattr(strip, "connections", ())) or len(getattr(strip, "retiming_keys", ())):
        return False, "声音条含连接或重定时，请在序列编辑器中编辑"
    try:
        a, b = _frame(start), _frame(end)
    except (TypeError, ValueError, OverflowError) as exc:
        return False, str(exc)
    old_a, old_b = timing(strip)
    da, db = a - old_a, b - old_b
    if b < a:
        return False, "音频至少保留一帧，入点不能超过出点"
    if kind == 'move':
        if da != db:
            return False, "整体移动不能改变声音条长度"
        if da and _has_strip_animation(scene, strip):
            return False, "声音条已有参数动画，请在序列编辑器中整体移动"
    elif kind == 'in':
        if db:
            return False, "剪入只能调整入点"
    elif kind == 'out':
        if da:
            return False, "剪出只能调整出点"
    else:
        return False, "未知的音频编辑方式"
    if not (da or db):
        return True, None

    src_left = math.ceil(_get(strip, "content_start"))
    src_end = _get(strip, "content_end") - 1
    if kind == 'move':
        src_left += da
        src_end += da
        try:
            _frame(_get(strip, "content_start") + da)
        except ValueError as exc:
            return False, str(exc)
    if a < src_left or b > src_end:
        return False, f"超出源音频范围（第 {src_left} 至 {src_end} 帧）"
    channel = strip.channel
    if any(other != strip and other.channel == channel and a <= timing(other)[1] and timing(other)[0] <= b
           for other in strips):
        return False, "此位置与同频道的片段重叠，未改变任何片段"

    before = _snapshot(strip)
    try:
        if kind == 'move':
            _set(strip, "content_start", before[0] + da)
        else:
            _set(strip, "left_handle" if kind == 'in' else "right_handle", a if kind == 'in' else b + 1)
        after = _snapshot(strip)
        unchanged_source = after[5] == before[5] and abs(after[0] - before[0] - (da if kind == 'move' else 0)) < 1e-4
        preserved_trim = kind != 'move' or all(abs(after[i] - before[i]) < 1e-4 for i in (3, 4))
        if timing(strip) != (a, b) or strip.channel != channel or not unchanged_source or not preserved_trim:
            raise ValueError("Blender 无法保持该声音条的源位置")
    except (TypeError, ValueError, RuntimeError) as exc:
        _restore(strip, before)
        return False, str(exc)
    return True, None


class FW_OT_EditAudio(bpy.types.Operator):
    bl_idname = "fw.edit_audio"
    bl_label = "调整声音条区间"
    bl_description = "调整织帧导入的原生声音条，不移动任何相邻片段"
    bl_options = {'REGISTER', 'UNDO'}

    obj: StringProperty(name="声音条", options={'SKIP_SAVE'})
    start: FloatProperty(name="入点", precision=0, min=-1048500, max=1048500)
    end: FloatProperty(name="出点", precision=0, min=-1048500, max=1048500)
    kind: EnumProperty(items=[('move', "整体移动", ""), ('in', "剪入", ""), ('out', "剪出", "")])

    def execute(self, context):
        ok, reason = apply(context.scene, self.obj, self.start, self.end, self.kind)
        if not ok:
            self.report({'WARNING'}, reason)
            return {'CANCELLED'}
        if context.area:
            context.area.tag_redraw()
        return {'FINISHED'}


CLASSES = [FW_OT_EditAudio]

