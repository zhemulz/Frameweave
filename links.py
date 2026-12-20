"""FrameWeave relationship tools: keep-world parenting and safe transform drivers."""

import math
import uuid

import bpy
from bpy.props import CollectionProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty
from mathutils import Matrix


class LinkError(ValueError):
    """A rejected link that can be shown in Blender's status line."""


_AXES = (
    ("LX", "位置 X", "局部位置 X"),
    ("LY", "位置 Y", "局部位置 Y"),
    ("LZ", "位置 Z", "局部位置 Z"),
    ("RX", "旋转 X", "局部欧拉角 X（弧度）"),
    ("RY", "旋转 Y", "局部欧拉角 Y（弧度）"),
    ("RZ", "旋转 Z", "局部欧拉角 Z（弧度）"),
    ("SX", "缩放 X", "局部缩放 X"),
    ("SY", "缩放 Y", "局部缩放 Y"),
    ("SZ", "缩放 Z", "局部缩放 Z"),
)
_PATHS = {"L": "location", "R": "rotation_euler", "S": "scale"}
_LABELS = {item[0]: item[1] for item in _AXES}
_INDEX = {"X": 0, "Y": 1, "Z": 2}
_XFORMS = frozenset((
    "location", "rotation_euler", "rotation_quaternion", "rotation_axis_angle", "scale",
    "delta_location", "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
))


def _spec(channel):
    if channel not in _LABELS:
        raise LinkError("只能连接位置、欧拉旋转或缩放的单个轴。")
    return _PATHS[channel[0]], _INDEX[channel[1]]


def _ensure_channel(obj, channel):
    path, index = _spec(channel)
    if path == "rotation_euler" and obj.rotation_mode in {"QUATERNION", "AXIS_ANGLE"}:
        raise LinkError(f"「{obj.name}」当前不是欧拉旋转。请换一个属性，或自行切换旋转模式。")
    return path, index


def _ensure_object(context, obj, *, editable):
    if context.mode != "OBJECT":
        raise LinkError("请先回到物体模式。")
    if not isinstance(obj, bpy.types.Object) or context.view_layer.objects.get(obj.name) != obj:
        raise LinkError("连接对象必须在当前视图层内。")
    if editable and (not obj.is_editable or obj.library is not None or obj.override_library is not None):
        raise LinkError("不能修改链接库对象或库覆盖对象。")


def _id_references(item, *, collections=()):
    """Inspect constraint/modifier/node pointer targets without evaluating code."""
    for prop in item.bl_rna.properties:
        if prop.type != "POINTER" or prop.identifier == "rna_type":
            continue
        # Avoid traversing non-ID struct pointers and generic parents/owners.
        fixed_type = prop.fixed_type
        rna_type = getattr(bpy.types, fixed_type.identifier, None) if fixed_type else None
        if not isinstance(rna_type, type) or not issubclass(rna_type, bpy.types.ID):
            continue
        ref = getattr(item, prop.identifier, None)
        if isinstance(ref, bpy.types.ID):
            yield ref
    for name in collections:
        for member in getattr(item, name, ()):
            yield from _id_references(member)


def _driver_dependencies(owner):
    anim = getattr(owner, "animation_data", None)
    if anim is None:
        return
    for fcurve in anim.drivers:
        driver = fcurve.driver
        if driver is None:
            continue
        if driver.type == "SCRIPTED" and not driver.is_simple_expression:
            raise LinkError(f"「{owner.name}」有自定义脚本驱动，无法安全确认连接是否会产生循环。")
        for variable in driver.variables:
            for target in variable.targets:
                if target.id is not None and target.id != owner:
                    yield target.id


def _dependencies(owner):
    yield from _driver_dependencies(owner)
    if isinstance(owner, bpy.types.Object):
        if owner.parent is not None:
            yield owner.parent
        if owner.instance_type == "COLLECTION" and owner.instance_collection is not None:
            yield owner.instance_collection
        for constraint in owner.constraints:
            yield from _id_references(constraint, collections=("targets",))
        if owner.type == "ARMATURE" and owner.pose:
            for bone in owner.pose.bones:
                for constraint in bone.constraints:
                    yield from _id_references(constraint, collections=("targets",))
        for modifier in owner.modifiers:
            yield from _id_references(modifier)
            if modifier.type == "NODES":
                for key in modifier.keys():
                    value = modifier.get(key)
                    if isinstance(value, bpy.types.ID):
                        yield value
        if owner.data is not None:
            yield owner.data
    elif isinstance(owner, bpy.types.Collection):
        yield from owner.objects
        yield from owner.children
    elif isinstance(owner, bpy.types.NodeTree):
        for node in owner.nodes:
            yield from _id_references(node)
            for socket in node.inputs:
                ref = getattr(socket, "default_value", None)
                if isinstance(ref, bpy.types.ID):
                    yield ref
    else:
        for attr in ("shape_keys", "node_tree"):
            ref = getattr(owner, attr, None)
            if isinstance(ref, bpy.types.ID):
                yield ref


def _validate_pair(context, child, source):
    _ensure_object(context, child, editable=True)
    _ensure_object(context, source, editable=False)
    if child == source:
        raise LinkError("对象不能连接到自身。")
    todo = [source]
    seen = set()
    while todo:
        current = todo.pop()
        if current == child:
            raise LinkError("这条连接会形成循环；不能连接到自身的子级或依赖对象。")
        key = current.as_pointer()
        if key not in seen:
            seen.add(key)
            todo.extend(_dependencies(current))


def _action_curves(action, slot_handle):
    if action is None:
        return
    if getattr(action, "is_action_legacy", False) or not hasattr(action, "layers"):
        yield from getattr(action, "fcurves", ())
    else:
        for layer in action.layers:
            for strip in layer.strips:
                for bag in getattr(strip, "channelbags", ()):
                    if not slot_handle or bag.slot_handle == slot_handle:
                        yield from bag.fcurves


def _nla_curves(strips):
    for strip in strips:
        yield from _action_curves(strip.action, getattr(strip, "action_slot_handle", 0))
        yield from _nla_curves(strip.strips)


def _animation_curves(obj):
    anim = obj.animation_data
    if anim is not None:
        yield from _action_curves(anim.action, getattr(anim, "action_slot_handle", 0))
        for track in anim.nla_tracks:
            yield from _nla_curves(track.strips)
        # In NLA tweak mode Blender temporarily stores the original active action.
        saved_action = getattr(anim, "action_tweak_storage", None)
        slot_handle = getattr(anim, "action_slot_handle_tweak_storage", 0)
        yield from _action_curves(saved_action, slot_handle)


def _driver_curve(obj, path, index):
    anim = obj.animation_data
    return anim.drivers.find(path, index=index) if anim is not None else None


def _world(context, obj):
    return obj.evaluated_get(context.evaluated_depsgraph_get()).matrix_world.copy()


def _matrix_matches(left, right):
    return all(
        math.isclose(left[row][col], right[row][col], rel_tol=2e-5, abs_tol=2e-5)
        for row in range(4) for col in range(4)
    )


def _world_controlled(obj):
    return (any(not c.mute and c.influence != 0.0 for c in obj.constraints)
            or (obj.rigid_body is not None and obj.rigid_body.type == "ACTIVE"))


def parent_keep_world(context, child, target):
    """Used by both the layer overlay's drag and the native object picker."""
    _validate_pair(context, child, target)
    if child.parent == target and child.parent_type == "OBJECT":
        return
    if child.parent is not None and child.parent_type != "OBJECT":
        raise LinkError("已有骨骼或顶点父级，不能直接替换。")
    if _world_controlled(child):
        raise LinkError("目标有启用的约束或活动刚体，无法保证改父级时保持姿态。")
    context.view_layer.update()
    old_world = _world(context, child)
    old_parent = child.parent
    old_type = child.parent_type
    old_inverse = child.matrix_parent_inverse.copy()
    inherited = (_world(context, old_parent) @ old_inverse) if old_parent else Matrix.Identity(4)
    try:
        new_inverse = _world(context, target).inverted() @ inherited
    except ValueError as exc:
        raise LinkError("父级的变换不可逆（通常是缩放轴为 0）。") from exc
    try:
        child.parent = target
        child.parent_type = "OBJECT"
        child.matrix_parent_inverse = new_inverse
        context.view_layer.update()
        if not _matrix_matches(_world(context, child), old_world):
            raise LinkError("不能无损保留当前世界姿态，已取消改父级。")
    except Exception as exc:
        child.parent = old_parent
        child.parent_type = old_type
        child.matrix_parent_inverse = old_inverse
        context.view_layer.update()
        if isinstance(exc, LinkError):
            raise
        raise LinkError(f"无法设置父级：{exc}") from exc


def clear_parent_keep_world(context, child):
    _ensure_object(context, child, editable=True)
    if child.parent is None:
        raise LinkError("当前对象没有父级。")
    if child.parent_type != "OBJECT" or _world_controlled(child):
        raise LinkError("当前父级或约束类型不支持无损解除。")
    if (any(f.data_path in _XFORMS for f in _animation_curves(child))
            or (child.animation_data and any(f.data_path in _XFORMS for f in child.animation_data.drivers))):
        raise LinkError("对象已有变换动画或驱动，解除父级会改写其局部变换。")
    context.view_layer.update()
    old_world = _world(context, child)
    old_parent = child.parent
    old_inverse = child.matrix_parent_inverse.copy()
    old_components = {path: tuple(getattr(child, path)) for path in _XFORMS}
    try:
        child.parent = None
        child.matrix_parent_inverse = Matrix.Identity(4)
        child.matrix_world = old_world
        context.view_layer.update()
        if not _matrix_matches(_world(context, child), old_world):
            raise LinkError("无法无损保留当前姿态，通常是父级产生了剪切。")
    except Exception as exc:
        child.parent = old_parent
        child.matrix_parent_inverse = old_inverse
        for path, value in old_components.items():
            setattr(child, path, value)
        context.view_layer.update()
        if isinstance(exc, LinkError):
            raise
        raise LinkError(f"无法解除父级：{exc}") from exc


def _ownership_index(obj, channel):
    return next((index for index, x in enumerate(obj.frameweave_link_owners) if x.channel == channel), None)


def _has_identity_curve(curve):
    points = curve.keyframe_points
    return (curve.extrapolation == "LINEAR" and not curve.modifiers and not curve.sampled_points
            and not curve.mute and not curve.lock
            and len(points) == 2
            and all(tuple(point.co) == (float(i), float(i)) and point.interpolation == "LINEAR"
                    for i, point in enumerate(points)))


def add_transform_link(context, child, source, destination_axis, source_axis,
                       *, gain=1.0, offset=0.0):
    """Add a single local scalar driver: source × gain + offset (radians for rotation)."""
    _validate_pair(context, child, source)
    dst_path, dst_index = _ensure_channel(child, destination_axis)
    src_path, src_index = _ensure_channel(source, source_axis)
    if not all(math.isfinite(value) and abs(value) <= 1e6 for value in (gain, offset)):
        raise LinkError("倍率和偏移必须是 ±1,000,000 内的有限数字。")
    if _driver_curve(child, dst_path, dst_index) is not None:
        raise LinkError("该通道已有驱动；没有覆盖。")
    if any(f.data_path == dst_path and f.array_index == dst_index for f in _animation_curves(child)):
        raise LinkError("该通道已有关键帧或 NLA 动画；没有覆盖。")
    if child.animation_data is not None and child.animation_data.use_tweak_mode:
        raise LinkError("请先退出 NLA 条带编辑模式。")
    src_rna = f"{src_path}[{src_index}]"
    token = "fw_" + uuid.uuid4().hex
    expression = f"{token} * ({gain:.17g}) + ({offset:.17g})"
    owners = child.frameweave_link_owners
    stale = _ownership_index(child, destination_axis)
    original_count = len(owners)
    made_curve = False
    try:
        curve = child.driver_add(dst_path, dst_index)
        made_curve = True
        if not isinstance(curve, bpy.types.FCurve):
            raise LinkError("Blender 没有返回预期的单轴驱动。")
        driver = curve.driver
        driver.type = "SCRIPTED"
        var = driver.variables.new()
        var.type = "SINGLE_PROP"
        var.name = token
        var.targets[0].id_type = "OBJECT"
        var.targets[0].id = source
        var.targets[0].data_path = src_rna
        driver.expression = expression
        if not driver.is_simple_expression:
            raise LinkError("Blender 未识别该表达式为安全的简单表达式。")
        curve.keyframe_points.clear()
        for i in (0, 1):
            point = curve.keyframe_points.insert(i, i)
            point.interpolation = "LINEAR"
        curve.extrapolation = "LINEAR"
        curve.update()
        record = owners.add()
        record.channel = destination_axis
        record.source = source
        record.source_path = src_rna
        record.token = token
        record.expression = expression
        context.view_layer.update()
        if stale is not None:
            owners.remove(stale)
    except Exception as exc:
        if made_curve:
            child.driver_remove(dst_path, dst_index)
        while len(owners) > original_count:
            owners.remove(len(owners) - 1)
        if isinstance(exc, LinkError):
            raise
        raise LinkError(f"无法创建驱动：{exc}") from exc


def remove_transform_link(context, child, destination_axis):
    """Only remove an unmodified driver with matching FrameWeave provenance."""
    _ensure_object(context, child, editable=True)
    dst_path, dst_index = _spec(destination_axis)
    index = _ownership_index(child, destination_axis)
    if index is None:
        raise LinkError("不是 FrameWeave 创建的连接。")
    owners = child.frameweave_link_owners
    record = owners[index]
    curve = _driver_curve(child, dst_path, dst_index)
    if curve is not None:
        driver = curve.driver
        if (driver.type != "SCRIPTED" or driver.use_self
                or driver.expression != record.expression or len(driver.variables) != 1
                or not _has_identity_curve(curve)):
            raise LinkError("驱动已被手动修改，未删除；可在 Blender 的驱动编辑器里处理。")
        variable = driver.variables[0]
        if (variable.type != "SINGLE_PROP" or variable.name != record.token
                or variable.targets[0].id != record.source
                or variable.targets[0].data_path != record.source_path
                or variable.targets[0].use_fallback_value):
            raise LinkError("驱动来源已被手动修改，未删除。")
        if not child.driver_remove(dst_path, dst_index):
            raise LinkError("Blender 未能删除该驱动。")
    owners.remove(index)
    context.view_layer.update()


def _current_child(context):
    picked = getattr(context.scene, "fw_picked", None)
    if picked is not None and context.view_layer.objects.get(picked.name) == picked:
        return picked
    return context.object


class FRAMEWEAVE_PG_link_owner(bpy.types.PropertyGroup):
    channel: StringProperty()
    source: PointerProperty(type=bpy.types.Object)
    source_path: StringProperty()
    token: StringProperty()
    expression: StringProperty()


class FRAMEWEAVE_PG_link_settings(bpy.types.PropertyGroup):
    source: PointerProperty(name="来源对象", type=bpy.types.Object, options={"SKIP_SAVE"})
    destination_axis: EnumProperty(name="驱动属性", items=_AXES, default="LX", options={"SKIP_SAVE"})
    source_axis: EnumProperty(name="来源属性", items=_AXES, default="LX", options={"SKIP_SAVE"})
    gain: FloatProperty(name="倍率", description="输出 = 来源 × 倍率 + 偏移", default=1.0, min=-1e6, max=1e6, options={"SKIP_SAVE"})
    offset: FloatProperty(name="偏移", description="局部变换的偏移；角度通道使用弧度", default=0.0, min=-1e6, max=1e6, options={"SKIP_SAVE"})


class FRAMEWEAVE_OT_parent_keep_world(bpy.types.Operator):
    bl_idname = "frameweave.parent_keep_world"
    bl_label = "设为父级 · 保持姿态"
    bl_description = "以选定对象为当前活动对象的父级，保留当前帧的世界空间姿态"
    bl_options = {"UNDO"}

    child_name: StringProperty(options={"HIDDEN", "SKIP_SAVE"})
    target_name: StringProperty(options={"HIDDEN", "SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.mode == "OBJECT"

    def execute(self, context):
        if self.child_name or self.target_name:
            child = context.view_layer.objects.get(self.child_name)
            source = context.view_layer.objects.get(self.target_name)
        else:
            child = _current_child(context)
            source = context.window_manager.frameweave_link_settings.source
        try:
            parent_keep_world(context, child, source)
        except LinkError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        self.report({"INFO"}, f"「{child.name}」已连接到父级「{source.name}」。")
        return {"FINISHED"}


class FRAMEWEAVE_OT_clear_parent(bpy.types.Operator):
    bl_idname = "frameweave.clear_parent"
    bl_label = "解除父级 · 保持姿态"
    bl_description = "保留当前世界姿态；不会覆盖已有变换动画"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        child = _current_child(context)
        return child is not None and context.mode == "OBJECT" and child.parent is not None

    def execute(self, context):
        try:
            clear_parent_keep_world(context, _current_child(context))
        except LinkError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class FRAMEWEAVE_OT_add_transform_link(bpy.types.Operator):
    bl_idname = "frameweave.add_transform_link"
    bl_label = "连接变换通道"
    bl_description = "建立安全的简单驱动：输出 = 来源 × 倍率 + 偏移，不覆盖动画或已有驱动"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return _current_child(context) is not None and context.mode == "OBJECT"

    def execute(self, context):
        settings = context.window_manager.frameweave_link_settings
        try:
            add_transform_link(context, _current_child(context), settings.source,
                               settings.destination_axis, settings.source_axis,
                               gain=settings.gain, offset=settings.offset)
        except LinkError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class FRAMEWEAVE_OT_remove_transform_link(bpy.types.Operator):
    bl_idname = "frameweave.remove_transform_link"
    bl_label = "解除 FrameWeave 驱动"
    bl_description = "仅删除仍未被手工修改的、由 FrameWeave 创建的驱动"
    bl_options = {"REGISTER", "UNDO"}

    channel: StringProperty(options={"SKIP_SAVE"})

    @classmethod
    def poll(cls, context):
        return _current_child(context) is not None and context.mode == "OBJECT"

    def execute(self, context):
        try:
            remove_transform_link(context, _current_child(context), self.channel)
        except LinkError as exc:
            self.report({"WARNING"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


CLASSES = (FRAMEWEAVE_PG_link_owner, FRAMEWEAVE_PG_link_settings, FRAMEWEAVE_OT_parent_keep_world,
           FRAMEWEAVE_OT_clear_parent, FRAMEWEAVE_OT_add_transform_link, FRAMEWEAVE_OT_remove_transform_link)


def setup():
    bpy.types.Object.frameweave_link_owners = CollectionProperty(type=FRAMEWEAVE_PG_link_owner)
    bpy.types.WindowManager.frameweave_link_settings = PointerProperty(type=FRAMEWEAVE_PG_link_settings, options={"SKIP_SAVE"})


def teardown():
    for typ, name in ((bpy.types.WindowManager, "frameweave_link_settings"),
                      (bpy.types.Object, "frameweave_link_owners")):
        if hasattr(typ, name):
            delattr(typ, name)


def draw_ui(layout, context):
    box = layout.box()
    box.label(text="父级与表达式", icon="LINKED")
    child = _current_child(context)
    if child is None or context.mode != "OBJECT":
        box.label(text="先在物体模式中选择要控制的对象。", icon="INFO")
        return
    settings = context.window_manager.frameweave_link_settings
    box.label(text=f"当前对象：{child.name}", icon="OBJECT_DATA")
    box.prop(settings, "source", text="来源")
    row = box.row(align=True)
    col = row.row(align=True)
    col.enabled = settings.source is not None and settings.source != child
    col.operator("frameweave.parent_keep_world", text="设为父级", icon="LINKED")
    row.operator("frameweave.clear_parent", text="解除父级", icon="UNLINKED")
    if child.parent:
        box.label(text=f"父级：{child.parent.name}")
    box.separator()
    box.label(text="单轴驱动：来源 × 倍率 + 偏移")
    box.prop(settings, "destination_axis")
    box.prop(settings, "source_axis")
    row = box.row(align=True)
    row.prop(settings, "gain")
    row.prop(settings, "offset")
    if settings.destination_axis.startswith("R") or settings.source_axis.startswith("R"):
        box.label(text="欧拉旋转按弧度计算。")
    row = box.row()
    row.enabled = settings.source is not None and settings.source != child
    row.operator("frameweave.add_transform_link", icon="DRIVER")
    for record in child.frameweave_link_owners:
        row = box.row(align=True)
        label = _LABELS.get(record.channel, record.channel)
        source_name = record.source.name if record.source else "（来源已删除）"
        row.label(text=f"{label} ← {source_name}")
        row.operator("frameweave.remove_transform_link", text="", icon="X").channel = record.channel
