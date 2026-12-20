# SPDX-License-Identifier: GPL-3.0-or-later
"""Frameweave media and material controls, backed by native Blender data."""

import math
import os
from pathlib import Path

import aud
import bpy
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty,
    StringProperty,
)
from bpy_extras.io_utils import ImportHelper
from mathutils import Vector

from . import audio_rows, engine

_VISUAL_FILTER = "*.png;*.jpg;*.jpeg;*.webp;*.tga;*.bmp;*.tif;*.tiff;*.exr;*.hdr;*.dds;*.mp4;*.mov;*.mkv;*.webm;*.avi;*.m4v;*.mpeg;*.mpg"
_AUDIO_FILTER = "*.wav;*.mp3;*.ogg;*.flac;*.m4a;*.aac;*.aif;*.aiff;*.opus"
_MEDIA_TAG = "_fw_media_plane"
_NODE_TAG = "_fw_media_role"


def _file_paths(operator):
    if operator.files and operator.directory:
        return [Path(bpy.path.abspath(operator.directory)) / entry.name for entry in operator.files]
    if operator.filepath:
        return [Path(bpy.path.abspath(operator.filepath))]
    return []


def _node(tree, kind, label, x, y, role=None):
    node = tree.nodes.new(kind)
    node.label = label
    node.location = (x, y)
    if role:
        node[_NODE_TAG] = role
    return node


def _one_role(tree, role, kind):
    nodes = [node for node in tree.nodes if node.get(_NODE_TAG) == role and node.bl_idname == kind]
    return nodes[0] if len(nodes) == 1 else None


def _new_media_material(image, name):
    mat = bpy.data.materials.new(f"织帧素材 | {name}")
    try:
        # Blender 5.3 enables nodes for new materials by default. The assignment
        # is only needed on versions that still create non-node materials.
        if not mat.node_tree:
            mat.use_nodes = True
        tree = mat.node_tree
        tree.nodes.clear()
        mat[_MEDIA_TAG] = True
        if hasattr(mat, "surface_render_method"):
            mat.surface_render_method = 'DITHERED'
        elif hasattr(mat, "blend_method"):
            mat.blend_method = 'HASHED'
        tex = _node(tree, 'ShaderNodeTexImage', "原始素材", -720, 130, "image")
        tex.image = image
        tex.extension = 'CLIP'
        tint = _node(tree, 'ShaderNodeMixRGB', "色彩乘色", -390, 210, "tint")
        tint.blend_type = 'MULTIPLY'
        tint.inputs[0].default_value = 1
        tint.inputs[2].default_value = (1, 1, 1, 1)
        opacity = _node(tree, 'ShaderNodeMath', "素材 Alpha × 不透明度", -390, -115, "opacity")
        opacity.operation = 'MULTIPLY'
        opacity.use_clamp = True
        opacity.inputs[1].default_value = 1
        emission = _node(tree, 'ShaderNodeEmission', "自发光 · 不受灯光影响", -105, 210)
        transparent = _node(tree, 'ShaderNodeBsdfTransparent', "透过背景", -105, -30)
        mix = _node(tree, 'ShaderNodeMixShader', "合并透明度", 135, 150)
        out = _node(tree, 'ShaderNodeOutputMaterial', "渲染输出", 360, 150)
        link = tree.links.new
        link(tex.outputs['Color'], tint.inputs[1])
        link(tint.outputs[0], emission.inputs['Color'])
        link(tex.outputs['Alpha'], opacity.inputs[0])
        link(opacity.outputs[0], mix.inputs[0])
        link(transparent.outputs[0], mix.inputs[1])
        link(emission.outputs[0], mix.inputs[2])
        link(mix.outputs[0], out.inputs['Surface'])
        return mat, tex
    except Exception:
        bpy.data.materials.remove(mat)
        raise


def _new_plane(name, w, h, longest):
    scale = longest / max(w, h)
    x, y = w * scale / 2, h * scale / 2
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([(-x, -y, 0), (x, -y, 0), (x, y, 0), (-x, y, 0)], [], [(0, 1, 2, 3)])
    mesh.update()
    uv = mesh.uv_layers.new(name="UVMap")
    for i, xy in enumerate(((0, 0), (1, 0), (1, 1), (0, 1))):
        uv.uv[i].vector = xy
    return mesh


def _source_movie_fps(path):
    clip = None
    try:
        clip = bpy.data.movieclips.load(str(path))
        return clip.fps
    except (RuntimeError, OSError):
        return 0.0
    finally:
        if clip and clip.users == 0:
            bpy.data.movieclips.remove(clip)


def import_plane(context, path, *, longest=2.0, face_camera=True, add_layer=True, pack=False):
    """Load one local image/movie. Creation is atomic; a bad file leaves no objects."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("文件不存在")
    scene = context.scene
    collection = context.collection if context.collection and context.collection.is_editable else scene.collection
    image = mesh = obj = mat = None
    try:
        image = bpy.data.images.load(str(path), check_existing=False)
        width, height = image.size[:]
        if min(width, height) <= 0:
            raise ValueError("Blender 无法读取素材尺寸")
        is_movie = image.source == 'MOVIE'
        duration = image.frame_duration if is_movie else 0
        if is_movie and duration < 1:
            raise ValueError("Blender 无法读取视频帧数")
        if pack and not is_movie:
            image.pack()
        mesh = _new_plane(path.stem, width, height, longest)
        obj = bpy.data.objects.new(path.stem, mesh)
        collection.objects.link(obj)
        obj.location = scene.cursor.location
        if face_camera and scene.camera:
            obj.rotation_mode = 'QUATERNION'
            obj.rotation_quaternion = scene.camera.matrix_world.to_quaternion()
        mat, tex = _new_media_material(image, path.stem)
        mesh.materials.append(mat)
        obj[_MEDIA_TAG] = 'MOVIE' if is_movie else 'IMAGE'
        start = scene.frame_current
        if is_movie:
            tex.image_user.frame_duration = duration
            tex.image_user.frame_start = start
            tex.image_user.use_auto_refresh = True
            tex.image_user.use_cyclic = False
            obj["_fw_source_fps"] = _source_movie_fps(path)
        if add_layer:
            # The visibility layer expects a span of at least one difference frame.
            end = start + max(1, duration - 1) if is_movie else max(start + 1, scene.frame_end)
            engine.create(obj, start, end)
        return obj
    except Exception:
        if obj:
            bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and not mesh.users:
            bpy.data.meshes.remove(mesh)
        if mat and not mat.users:
            bpy.data.materials.remove(mat)
        if image and not image.users:
            bpy.data.images.remove(image)
        raise


def _top_strips(editor):
    return editor.strips if hasattr(editor, "strips") else editor.sequences


def import_sound(scene, path, *, start, first_channel=1):
    """Place a native SOUND strip without displacing existing VSE strips."""
    path = Path(path)
    if not path.is_file():
        raise ValueError("文件不存在")
    # Compute duration before choosing a channel so Blender never has to shuffle
    # an overlapping strip or move the imported sound away from the playhead.
    try:
        length = aud.Sound.file(str(path)).length
    except (RuntimeError, aud.error) as exc:
        raise ValueError("Blender 无法解码此音频") from exc
    if not math.isfinite(length) or length <= 0:
        raise ValueError("无法读取音频时长")
    editor = scene.sequence_editor
    made_editor = editor is None
    if made_editor:
        editor = scene.sequence_editor_create()
    strips = _top_strips(editor)
    strip = None
    try:
        max_channel = strips.bl_rna.functions["new_sound"].parameters["channel"].hard_max
        unavailable = {channel.number for channel in editor.channels if channel.lock or channel.mute}
        fps = scene.render.fps / scene.render.fps_base
        end = start + max(1, math.ceil(length * fps))
        busy = {s.channel for s in strips if audio_rows.timing(s)[0] < end and audio_rows.timing(s)[1] >= start}
        channel = next((i for i in range(max(1, first_channel), max_channel + 1)
                        if i not in busy and i not in unavailable), None)
        if channel is None:
            raise ValueError("从指定频道起没有可用的音频位置")
        strip = strips.new_sound(path.stem, str(path), channel, start)
        if strip.channel != channel or audio_rows.timing(strip)[0] != start:
            raise ValueError("Blender 拒绝了指定的音频位置")
        strip[audio_rows.TAG] = True
        return strip
    except Exception:
        if strip:
            sound = strip.sound
            strips.remove(strip)
            if sound and not sound.users:
                bpy.data.sounds.remove(sound)
        if made_editor and not len(strips):
            scene.sequence_editor_clear()
        raise


def _active_slots(obj):
    return obj.material_slots if obj and hasattr(obj, "material_slots") else ()


def _shared_material(obj, mat):
    slot = _active_slots(obj)[obj.active_material_index]
    return mat.users > 1 + int(mat.use_fake_user) or (slot.link == 'DATA' and obj.data.users > 1)


def _material_obj(context):
    picked = getattr(context.scene, "fw_picked", None)
    if picked and picked.name in context.scene.objects and engine.view(picked):
        return picked
    return context.active_object


def _socket_reason(tree, socket):
    if socket is None or not socket.enabled:
        return "没有兼容的材质参数"
    if socket.is_linked:
        return "已连接节点，未改动"
    ad = tree.animation_data
    if not ad:
        return None
    path = socket.path_from_id('default_value')
    if any(d.data_path == path for d in ad.drivers):
        return "由驱动器控制，未改动"
    if ad.use_tweak_mode:
        return "请先退出材质的 NLA 微调"
    if ad.action and (not ad.action.is_editable or ad.action.users > 1 + int(ad.action.use_fake_user)):
        return "材质动作被共享或只读，未改动"
    if any(t.is_solo or (not t.mute and any(s.type != 'CLIP' or any(
            c.data_path == path for c in engine.allcurves(s.action, s.action_slot))
            for s in t.strips if not s.mute)) for t in ad.nla_tracks):
        return "参数由 NLA 控制，未改动"
    return None


def _surface_input(tree):
    """Guard: only expose a direct Principled shader shared by both renderers."""
    nodes = [tree.get_output_node(target) for target in ('CYCLES', 'EEVEE')]
    if not nodes[0] or nodes[0] != nodes[1]:
        return None
    surface = nodes[0].inputs.get('Surface')
    if not surface or len(surface.links) != 1:
        return None
    return surface.links[0].from_node


def _material_controls(obj):
    slots = _active_slots(obj)
    mat = obj.active_material if slots else None
    if not mat:
        return {}, "请选择带材质的物体", False
    tree = mat.node_tree
    if not tree or not obj.is_editable:
        return {}, "材质未使用节点，或物体不可编辑", False
    if not mat.is_editable or not tree.is_editable or _shared_material(obj, mat):
        return {}, "材质为共享或只读。请先为此物体建立独立副本", True
    surface = _surface_input(tree)
    if mat.get(_MEDIA_TAG):
        tint = _one_role(tree, 'tint', 'ShaderNodeMixRGB')
        opacity = _one_role(tree, 'opacity', 'ShaderNodeMath')
        # Do not present a disconnected add-on input as a rendered control.
        linked_tint = tint and tint.blend_type == 'MULTIPLY' and any(
            link.to_node.bl_idname == 'ShaderNodeEmission' for link in tint.outputs[0].links)
        if opacity and opacity.operation != 'MULTIPLY':
            return {}, "素材透明度运算已更改，请在着色器编辑器中修改", False
        if surface and surface.bl_idname == 'ShaderNodeMixShader' and opacity \
                and surface.inputs[0].is_linked and surface.inputs[0].links[0].from_node == opacity \
                and linked_tint and any(link.from_node.bl_idname == 'ShaderNodeEmission'
                                        and link.from_node.inputs[0].is_linked
                                        and link.from_node.inputs[0].links[0].from_node == tint
                                        for sk in surface.inputs[1:] for link in sk.links):
            return {'COLOR': tint.inputs[2], 'OPACITY': opacity.inputs[1]}, "", False
        return {}, "素材节点连线已更改，请在着色器编辑器中修改", False
    if surface and surface.bl_idname == 'ShaderNodeBsdfPrincipled':
        return {'COLOR': surface.inputs.get('Base Color'), 'OPACITY': surface.inputs.get('Alpha')}, "", False
    return {}, "仅支持织帧素材或直连输出的原理化材质", False


class FW_OT_ImportVisual(bpy.types.Operator, ImportHelper):
    bl_idname = "fw.import_visual"
    bl_label = "导入图片 / 视频平面"
    bl_description = "在 3D 游标处添加可渲染平面，保留图片 Alpha；视频按一场景帧对应一素材帧播放"
    bl_options = {'REGISTER', 'UNDO'}

    filter_glob: StringProperty(default=_VISUAL_FILTER, options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    longest: FloatProperty(name="长边", default=2.0, min=0.001, soft_max=20, subtype='DISTANCE')
    face_camera: BoolProperty(name="对齐相机朝向", default=True,
                              description="仅旋转，不移动相机或改变平面位置")
    add_layer: BoolProperty(name="创建织帧图层", default=True,
                            description="从播放头开始显示图片或视频")
    spread: BoolProperty(name="多选时横向排开", default=True,
                         description="第一张位于 3D 游标；后续平面沿局部横轴排开，避免重叠闪烁")
    pack: BoolProperty(name="打包静态图片", default=False,
                       description="保存 .blend 时将静态图片嵌入文件；视频继续使用外链")

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.mode == 'OBJECT'

    def draw(self, context):
        for key in ('longest', 'face_camera', 'add_layer', 'spread', 'pack'):
            self.layout.prop(self, key)

    def execute(self, context):
        paths = _file_paths(self)
        made, skipped = [], []
        next_left = 0.0
        for path in paths:
            try:
                obj = import_plane(context, path, longest=self.longest,
                                   face_camera=self.face_camera, add_layer=self.add_layer, pack=self.pack)
                if self.spread:
                    half_width = obj.data.vertices[1].co.x
                    if made:
                        right = Vector((1.0, 0.0, 0.0))
                        if obj.rotation_mode == 'QUATERNION':
                            right = obj.rotation_quaternion @ right
                        center = next_left + half_width + self.longest * .05
                        obj.location += right * center
                        next_left = center + half_width
                    else:
                        next_left = half_width
                made.append(obj)
            except (RuntimeError, ValueError, TypeError, OSError) as exc:
                skipped.append(f"{path.name}：{exc}")
        if not made:
            self.report({'WARNING'}, skipped[0] if skipped else "没有选文件")
            return {'CANCELLED'}
        for old in context.selected_objects:
            old.select_set(False)
        for obj in made:
            if obj.name in context.view_layer.objects:
                obj.select_set(True)
        active = made[-1]
        if active.name in context.view_layer.objects:
            context.view_layer.objects.active = active
        if hasattr(context.scene, "fw_picked"):
            context.scene.fw_picked = active if self.add_layer else None
        engine.redraw(context)
        message = f"已导入 {len(made)} 个平面"
        if skipped:
            self.report({'WARNING'}, f"{message}；跳过 {len(skipped)} 个，{skipped[0]}")
        else:
            self.report({'INFO'}, message)
        return {'FINISHED'}


class FW_OT_ImportAudio(bpy.types.Operator, ImportHelper):
    bl_idname = "fw.import_audio"
    bl_label = "导入音频条"
    bl_description = "从播放头或指定帧添加 Blender 视频序列编辑器声音条，不移动已有条"
    bl_options = {'REGISTER', 'UNDO'}

    filter_glob: StringProperty(default=_AUDIO_FILTER, options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN', 'SKIP_SAVE'})
    use_playhead: BoolProperty(name="从当前帧开始", default=True)
    start_frame: IntProperty(name="开始帧", default=1, min=-1048500, max=1048500)
    first_channel: IntProperty(name="起选频道", default=1, min=1, max=128,
                               description="如果与既有条重叠，改用更高的空闲频道")

    def draw(self, context):
        self.layout.prop(self, "use_playhead")
        if not self.use_playhead:
            self.layout.prop(self, "start_frame")
        self.layout.prop(self, "first_channel")

    def execute(self, context):
        paths = _file_paths(self)
        start = context.scene.frame_current if self.use_playhead else self.start_frame
        made, skipped = [], []
        for path in paths:
            try:
                made.append(import_sound(context.scene, path, start=start, first_channel=self.first_channel))
            except (RuntimeError, ValueError, TypeError, OSError) as exc:
                skipped.append(f"{path.name}：{exc}")
        if not made:
            self.report({'WARNING'}, skipped[0] if skipped else "没有选文件")
            return {'CANCELLED'}
        engine.redraw(context)
        message = f"已在第 {start} 帧放入 {len(made)} 个声音条"
        if not context.scene.render.use_sequencer:
            message += "；当前渲染未启用序列编辑器，直接导出视频前请核对音频输出"
        if skipped:
            message += f"；跳过 {len(skipped)} 个，{skipped[0]}"
        self.report({'WARNING'} if skipped else {'INFO'}, message)
        return {'FINISHED'}


class FW_OT_CopyMaterial(bpy.types.Operator):
    bl_idname = "fw.copy_material"
    bl_label = "为此物体复制材质"
    bl_description = "仅替换当前物体的这个插槽，不影响其他物体，也不改原材质"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = _material_obj(context)
        slots = _active_slots(obj)
        if not slots or not obj.is_editable or not obj.active_material:
            self.report({'WARNING'}, "当前物体的材质不可编辑")
            return {'CANCELLED'}
        slot = slots[obj.active_material_index]
        prior, prev_link, copy, action_copy = slot.material, slot.link, None, None
        try:
            copy = prior.copy()
            copy.name = f"{prior.name} · {obj.name}"
            copy.use_fake_user = False
            ad = copy.node_tree.animation_data if copy.node_tree else None
            if ad and ad.action:
                slot_id = ad.action_slot.identifier if ad.action_slot else None
                action_copy = ad.action.copy()
                action_copy.use_fake_user = False
                ad.action = action_copy
                if slot_id:
                    action_slot = next((s for s in action_copy.slots if s.identifier == slot_id), None)
                    if not action_slot:
                        raise ValueError("无法复制材质动作的插槽")
                    ad.action_slot = action_slot
            slot.link = 'OBJECT'
            slot.material = copy
        except (RuntimeError, TypeError, ValueError) as exc:
            slot.link = prev_link
            slot.material = prior
            if copy and not copy.users:
                bpy.data.materials.remove(copy)
            if action_copy and not action_copy.users:
                bpy.data.actions.remove(action_copy)
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, "已建立独立材质")
        return {'FINISHED'}


class FW_OT_KeyMaterial(bpy.types.Operator):
    bl_idname = "fw.key_material"
    bl_label = "在播放头插入材质关键帧"
    bl_options = {'REGISTER', 'UNDO'}

    field: EnumProperty(items=[('COLOR', "颜色", ""), ('OPACITY', "不透明度", "")])

    def execute(self, context):
        obj = _material_obj(context)
        controls, note, _ = _material_controls(obj)
        sock = controls.get(self.field)
        reason = _socket_reason(obj.active_material.node_tree, sock) if controls else note
        if reason:
            self.report({'WARNING'}, reason)
            return {'CANCELLED'}
        frame = context.scene.frame_current_final
        try:
            if not sock.keyframe_insert(data_path="default_value", frame=frame, group="织帧材质"):
                raise ValueError("Blender 未能插入材质关键帧")
        except (RuntimeError, TypeError, ValueError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f"已在第 {frame:g} 帧设置材质关键帧")
        return {'FINISHED'}


def _movie_node(obj):
    mat = obj.active_material if _active_slots(obj) else None
    if not mat or not mat.get(_MEDIA_TAG) or not mat.node_tree:
        return None
    tex = _one_role(mat.node_tree, 'image', 'ShaderNodeTexImage')
    return tex if tex and tex.image and tex.image.source == 'MOVIE' else None


def _shiftable_movie(obj):
    if obj is None or obj.get(_MEDIA_TAG) != 'MOVIE':
        return None, None
    tex = _movie_node(obj)
    if not tex:
        return None, "未平移视频：找不到原视频纹理"
    controls, reason, _ = _material_controls(obj)
    if not controls:
        return None, "未平移视频：" + reason
    tint = controls["COLOR"].node.inputs[1]
    alpha = controls["OPACITY"].node.inputs[0]
    for socket, output in ((tint, 'Color'), (alpha, 'Alpha')):
        if len(socket.links) != 1 or socket.links[0].from_socket != tex.outputs[output]:
            return None, "未平移视频：原视频纹理的连接已更改"
    tree = tex.id_data
    ad = tree.animation_data
    iu = tex.image_user
    path = iu.path_from_id("frame_start")
    if iu.is_property_readonly("frame_start") or (ad and (
            ad.use_tweak_mode or any(d.data_path == path for d in ad.drivers) or any(
                c.data_path == path for c in engine.allcurves(ad.action, ad.action_slot)) or any(
                strip.type != 'CLIP' or any(c.data_path == path
                    for c in engine.allcurves(strip.action, strip.action_slot))
                for track in ad.nla_tracks for strip in track.strips))):
        return None, "未平移视频：播放起点不可编辑，或已有动画控制"
    return tex, None


def _move_movie_to(tex, start):
    iu = tex.image_user
    bounds = iu.bl_rna.properties["frame_start"]
    if not bounds.hard_min <= start <= bounds.hard_max:
        return False, "未平移视频：超出允许的播放起点"
    old = iu.frame_start
    try:
        iu.frame_start = start
        if iu.frame_start != start:
            iu.frame_start = old
            return False, "未平移视频：Blender 拒绝了播放起点"
    except (RuntimeError, TypeError, ValueError):
        return False, "未平移视频：Blender 拒绝了播放起点"
    return True, None


def shift_movie_with_layer(obj, delta):
    """Follow a whole-layer slide; call after the visibility edit has succeeded.

    (False, None) means not an imported movie or no move. A reason means the
    visibility could move, but we deliberately did not mutate the movie.
    """
    if obj is None or obj.get(_MEDIA_TAG) != 'MOVIE' or abs(delta) < 1e-6:
        return False, None
    if not math.isfinite(delta) or abs(delta - round(delta)) > 1e-4:
        return False, "未平移视频：播放起点必须是整帧"
    tex, reason = _shiftable_movie(obj)
    if not tex:
        return False, reason
    return _move_movie_to(tex, tex.image_user.frame_start + round(delta))


class FW_OT_AlignMovie(bpy.types.Operator):
    bl_idname = "fw.align_movie"
    bl_label = "视频首帧对齐图层入点"
    bl_description = "把视频纹理的第一帧对齐到织帧图层的入点，不改可见区间"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        obj = _material_obj(context)
        edges = engine.view(obj) if obj else None
        tex, reason = _shiftable_movie(obj)
        if not edges or not tex:
            self.report({'WARNING'}, reason or "请使用带织帧图层的独立视频材质")
            return {'CANCELLED'}
        ok, reason = _move_movie_to(tex, round(edges[0]))
        if not ok:
            self.report({'WARNING'}, reason)
            return {'CANCELLED'}
        engine.redraw(context)
        return {'FINISHED'}


def draw_ui(layout, context):
    box = layout.box()
    box.label(text="素材导入", icon='IMAGE_DATA')
    row = box.row(align=True)
    row.operator(FW_OT_ImportVisual.bl_idname, text="图片 / 视频", icon='IMPORT')
    row.operator(FW_OT_ImportAudio.bl_idname, text="音频条", icon='SOUND')
    box = layout.box()
    box.label(text="材质动画", icon='MATERIAL')
    obj = _material_obj(context)
    controls, reason, can_copy = _material_controls(obj)
    if obj:
        box.label(text=obj.name, icon='OBJECT_DATA')
    if reason:
        box.label(text=reason, icon='INFO')
        if can_copy:
            box.operator(FW_OT_CopyMaterial.bl_idname, icon='DUPLICATE')
    for key, label in [('COLOR', "颜色" if obj and obj.get(_MEDIA_TAG) != 'IMAGE'
                         and obj.get(_MEDIA_TAG) != 'MOVIE' else "乘色"),
                       ('OPACITY', "不透明度")]:
        if key not in controls:
            continue
        socket = controls[key]
        note = _socket_reason(obj.active_material.node_tree, socket)
        row = box.row(align=True)
        if note:
            row.enabled = False
            row.label(text=f"{label}：{note}")
        else:
            row.prop(socket, 'default_value', text=label, slider=key == 'OPACITY')
            row.operator(FW_OT_KeyMaterial.bl_idname, text="", icon='KEY_HLT').field = key
    tex = _movie_node(obj)
    if tex:
        box.separator()
        box.label(text="视频播放（显隐剪裁不改起点）")
        allowed_tex, _ = _shiftable_movie(obj)
        if allowed_tex:
            box.prop(tex.image_user, 'frame_start', text="播放起点")
            box.prop(tex.image_user, 'frame_offset', text="素材偏移")
            if engine.view(obj):
                box.operator(FW_OT_AlignMovie.bl_idname, icon='TIME')
        fps = obj.get("_fw_source_fps", 0)
        scene_fps = context.scene.render.fps / context.scene.render.fps_base
        if fps > 0 and abs(fps - scene_fps) > .02:
            box.label(text=f"素材 {fps:.3g} FPS / 场景 {scene_fps:.3g} FPS", icon='ERROR')
            box.label(text="需匹配场景帧率或先转换视频，以免变速")


CLASSES = [FW_OT_ImportVisual, FW_OT_ImportAudio, FW_OT_CopyMaterial, FW_OT_KeyMaterial, FW_OT_AlignMovie]


def setup():
    pass


def teardown():
    pass

