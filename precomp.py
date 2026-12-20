# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Collection Instance precompositions and atomic scene time rebasing."""

from collections import defaultdict
from dataclasses import dataclass
import math
import struct
import uuid

import bpy
from idprop.types import IDPropertyGroup
from mathutils import Matrix

from . import engine as e

TOKEN = "_frameweave_precomp_v1"
ORIGIN = "_frameweave_precomp_origin_v1"
DURATION = "_frameweave_precomp_span_v1"
TIME_NODES = {"GeometryNodeInputSceneTime", "GeometryNodeSimulationInput",
              "GeometryNodeSimulationOutput", "GeometryNodeBake"}
TIME_CONSTRAINTS = {"CAMERA_SOLVER", "OBJECT_SOLVER", "FOLLOW_TRACK"}
TIME_MODS = {"NODES", "CLOTH", "FLUID", "DYNAMIC_PAINT", "PARTICLE_SYSTEM",
             "SOFT_BODY", "MESH_CACHE", "MESH_SEQUENCE_CACHE", "OCEAN"}


def source(o):
    if (o and o.type == 'EMPTY' and o.instance_type == 'COLLECTION'
            and o.instance_collection and o.get(TOKEN)
            and o.instance_collection.get(TOKEN) == o.get(TOKEN)):
        return o.instance_collection
    return None


def is_precomp(o):
    return source(o) is not None


def origin(scope):
    if scope is None:
        return 0.
    if not source(scope):
        raise e.Guard("当前预合成的实例已失效")
    t = float(scope.get(ORIGIN, math.nan))
    if not math.isfinite(t):
        raise e.Guard("预合成的局部时间原点已损坏")
    return t


def duration(scope):
    if not source(scope):
        raise e.Guard("当前预合成的实例已失效")
    d = float(scope.get(DURATION, math.nan))
    if not math.isfinite(d) or d < 1.:
        raise e.Guard("预合成的源时长已损坏")
    return d


def to_scene(scope, frame):
    return float(frame) if scope is None else float(frame) + origin(scope) - 1.


def to_local(scope, frame):
    return float(frame) if scope is None else float(frame) - origin(scope) + 1.


def scope_objects(scene, scope=None):
    if scope is None:
        return sorted(scene.objects, key=lambda o: o.name.casefold())
    col = source(scope)
    if col is None:
        raise e.Guard("预合成的源集合已失效")
    return sorted(col.all_objects, key=lambda o: o.name.casefold())


def _all_parents():
    out = defaultdict(list)
    for data in bpy.data.collections:
        for c in data.children:
            out[c].append(data)
    for sc in bpy.data.scenes:
        for c in sc.collection.children:
            out[c].append(sc.collection)
    return out


def _all_consumers():
    out = defaultdict(list)
    for o in bpy.data.objects:
        if o.instance_type == 'COLLECTION' and o.instance_collection:
            out[o.instance_collection].append(o)
    return out


def _contains(scene, target):
    pending, seen = [scene.collection], set()
    while pending:
        col = pending.pop()
        if col == target:
            return True
        if col in seen:
            continue
        seen.add(col)
        pending.extend(col.children)
        pending.extend(o.instance_collection for o in col.objects
                       if o.instance_type == 'COLLECTION' and o.instance_collection)
    return False


def _unique_scene(scene, col, parents=None, consumers=None):
    # Direct-owner uniqueness is not enough: an ordinary ancestor may be linked
    # twice, or instanced a second time within the same scene.
    if parents is None:
        parents = _all_parents()
    if consumers is None:
        consumers = _all_consumers()
    visited=set()
    while col != scene.collection:
        if col in visited:
            raise e.Guard("集合的祖先关系有循环")
        visited.add(col)
        links=parents[col]
        uses=consumers[col]
        if len(links)+len(uses)!=1:
            raise e.Guard(f"集合「{col.name}」必须只有一条当前场景路径；它或其父集合被共享")
        if links:
            col=links[0]
        else:
            carrier=uses[0]
            if source(carrier)!=col or len(carrier.users_collection)!=1:
                raise e.Guard(f"集合「{col.name}」经由共享或非织帧实例进入场景")
            col=carrier.users_collection[0]


def parent_scope(scene, o):
    if not o:
        return None
    memberships = list(o.users_collection)
    parents, consumers = _all_parents(), _all_consumers()
    found = set()
    for col in memberships:
        pending, seen = [col], set()
        while pending:
            data = pending.pop()
            if data in seen:
                continue
            seen.add(data)
            used = [owner for owner in consumers[data] if source(owner) == data]
            if used:
                found.update(owner for owner in used
                             if any(_contains(scene,parent) for parent in owner.users_collection))
            else:
                pending.extend(parents[data])
    if len(found) == 1:
        return next(iter(found))
    if found:
        raise e.Guard("对象同时属于多个预合成")
    return None


@dataclass
class Graph:
    objects: list
    collections: list
    carriers: list
    expected_users: dict
    scope_of_object: dict


def _inventory(scene, root, parent, owner=None):
    parents, consumers = _all_parents(), _all_consumers()
    seen_cols, seen_objects = set(), set()
    graph = Graph([], [], [], {}, {})

    def children(col, expected_parent, expected_owner, scope):
        if col in seen_cols:
            raise e.Guard("发现重复集合或循环实例")
        if col.library or col.override_library:
            raise e.Guard(f"集合「{col.name}」不是可编辑本地数据")
        if list(parents[col]) != ([expected_parent] if expected_parent else []):
            raise e.Guard(f"集合「{col.name}」还有别处引用，不能作为私有预合成")
        if list(consumers[col]) != ([expected_owner] if expected_owner else []):
            raise e.Guard(f"集合「{col.name}」已被外部实例使用")
        if not expected_owner and col.get(TOKEN):
            raise e.Guard(f"集合「{col.name}」带有其他预合成标记")
        if col.hide_render or col.hide_viewport:
            raise e.Guard(f"集合「{col.name}」处于全局隐藏，请先显示集合")
        seen_cols.add(col)
        graph.collections.append(col)
        graph.expected_users[col] = {x for x in (expected_parent, expected_owner) if x}
        for o in col.objects:
            if o in seen_objects or list(o.users_collection) != [col]:
                raise e.Guard(f"对象「{o.name}」跨集合使用，请先做独立副本")
            if o.library or o.override_library:
                raise e.Guard(f"对象「{o.name}」不是可编辑本地数据")
            seen_objects.add(o)
            graph.objects.append(o)
            graph.expected_users[o] = {col}
            graph.scope_of_object[o] = scope
            sub = source(o)
            if sub:
                if not e.view(o):
                    raise e.Guard(f"预合成「{o.name}」的可见区间已损坏")
                origin(o)
                duration(o)
                graph.carriers.append(o)
                children(sub,None,o,o)
            elif o.instance_type != 'NONE' or o.get(TOKEN):
                raise e.Guard(f"对象「{o.name}」包含非织帧实例或失效的预合成")
        for child in col.children:
            children(child,col,None,scope)

    children(root,parent,owner,owner)
    _unique_scene(scene,root,parents,consumers)
    if not graph.objects:
        raise e.Guard("不能把空集合收为预合成")
    refs = bpy.data.user_map(subset=set(graph.collections+graph.objects))
    preserved = set(graph.objects+graph.collections)
    if owner:
        preserved.add(owner)
    for ident, users in refs.items():
        allowed = graph.expected_users[ident]
        for user in sorted(users,key=lambda id: id.name):
            # Scene base references can remain cached after unlinking; scene cameras
            # are separately rejected and other scene memberships were counted.
            if isinstance(user,bpy.types.Scene) and user==scene:
                continue
            if user in allowed or (ident in seen_objects and user in preserved):
                continue
            if isinstance(user,bpy.types.Collection) and user in allowed:
                continue
            raise e.Guard(f"「{ident.name}」还被外部数据「{user.name}」引用")
    for o in graph.objects:
        p = o.parent
        if p and (p not in seen_objects or graph.scope_of_object[p] != graph.scope_of_object[o]):
            raise e.Guard(f"对象「{o.name}」的父级不在同一预合成")
    # Objects that depend on an outside object through constraints or modifier
    # targets would still sample that target at scene time after a body move.
    object_refs = bpy.data.user_map(subset=set(bpy.data.objects))
    dependent = set(graph.objects)
    if owner:
        dependent.add(owner)
    for target, users in object_refs.items():
        for user in users & dependent:
            if target == user:
                continue
            if target not in seen_objects or user not in seen_objects:
                raise e.Guard(f"对象「{user.name}」依赖合成外的「{target.name}」")
            if graph.scope_of_object[target] != graph.scope_of_object[user]:
                raise e.Guard(f"对象「{user.name}」与「{target.name}」存在跨预合成依赖")
    return graph


def _animated(ident):
    ad = getattr(ident,'animation_data',None)
    return ad and (ad.action or len(ad.drivers) or any(len(t.strips) for t in ad.nla_tracks))


def _guard_native_sources(o):
    if o.type in {'CAMERA','SPEAKER'}:
        raise e.Guard(f"「{o.name}」是摄像机或扬声器，请保留在主时间线")
    if (o.rigid_body or o.rigid_body_constraint or len(o.particle_systems)
            or any(m.type in TIME_MODS for m in o.modifiers)):
        raise e.Guard(f"「{o.name}」使用依赖场景时间的修改器或模拟，不能安全重排")
    constraints=list(o.constraints)
    if o.pose:
        for bone in o.pose.bones:
            constraints.extend(bone.constraints)
    if any(x.type in TIME_CONSTRAINTS for x in constraints):
        raise e.Guard(f"「{o.name}」使用依赖场景时间的跟踪约束")
    data=o.data
    ids=[x for x in (data,getattr(data,'shape_keys',None),
                     *[slot.material for slot in o.material_slots]) if x]
    visited=set()
    while ids:
        ident=ids.pop()
        if ident in visited:
            continue
        visited.add(ident)
        if _animated(ident):
            raise e.Guard(f"「{o.name}」含数据、形态键或材质动画，暂不安全重排")
        tree=getattr(ident,'node_tree',None)
        if tree:
            ids.append(tree)
        if isinstance(ident,bpy.types.NodeTree):
            for node in ident.nodes:
                if node.bl_idname in TIME_NODES:
                    raise e.Guard(f"「{o.name}」的节点读取场景时间")
                subgroup=getattr(node,'node_tree',None)
                if subgroup:
                    ids.append(subgroup)
                image=getattr(node,'image',None)
                if image and image.source in {'MOVIE','SEQUENCE'}:
                    raise e.Guard(f"「{o.name}」使用影片或序列纹理，暂不能安全重排")


def _single_parent(scene, col):
    if not col or not isinstance(col,bpy.types.Collection):
        raise e.Guard("请选择一个场景中的集合")
    links=_all_parents()[col]
    if len(links)!=1:
        raise e.Guard("集合必须只有一个父级，不能使用场景根集合或共享集合")
    parent=links[0]
    if not _contains(scene,parent):
        raise e.Guard("所选集合不在当前场景")
    # A direct headless caller should not accidentally reveal an excluded/holdout collection.
    tree=set()
    collected=[col]
    while collected:
        child=collected.pop()
        tree.add(child)
        collected.extend(x for x in child.children if x not in tree)
    for vl in scene.view_layers:
        pending=[vl.layer_collection]
        while pending:
            lc=pending.pop()
            if (lc.collection in tree and
                    (lc.exclude or lc.hide_viewport or lc.holdout or lc.indirect_only)):
                raise e.Guard(f"集合「{lc.collection.name}」有隐藏、排除或遮罩设置")
            pending.extend(lc.children)
    return parent


def _window(o):
    return e.pairs(o)['window'][1]


def _f32(x):
    try:
        return struct.unpack('f',struct.pack('f',x))[0]
    except (OverflowError,struct.error):
        raise e.Guard("关键帧超出 Blender 可写范围") from None


def _raw_set(strip, start, end):
    # Match native strip body translation, without trimming or sliding its source.
    if start >= strip.frame_end_raw:
        strip.frame_end_raw=end
    if end <= strip.frame_start_raw:
        strip.frame_start_raw=start
    strip.frame_start_raw=start
    strip.frame_end_raw=end
    if abs(strip.frame_start_raw-start)>.005 or abs(strip.frame_end_raw-end)>.005:
        raise e.Guard("Blender 拒绝新的 NLA 范围")


def _points(fc):
    return tuple((tuple(k.co),tuple(k.handle_left),tuple(k.handle_right)) for k in fc.keyframe_points)


def _set_points(fc, pts, delta):
    for i,(co,left,right) in enumerate(pts):
        k=fc.keyframe_points[i]
        k.co=(co[0]+delta,co[1])
        k.handle_left=(left[0]+delta,left[1])
        k.handle_right=(right[0]+delta,right[1])
    fc.update()
    if len(fc.keyframe_points)!=len(pts):
        raise e.Guard("重排导致 Blender 合并关键帧，已取消")


@dataclass
class Plan:
    tracks: list
    actions: list
    objects: list
    anchors: list


def _plan(objects, carriers, delta):
    tracks,actions,anchors=[],[],[]
    for o in objects:
        e.common(o)
        _guard_native_sources(o)
        ad=o.animation_data
        owns=e.view(o)
        managed=set()
        if owns:
            managed={t.as_pointer() for t,_ in e.pairs(o).values()}
        elif e.STATE in o or e.roles(o):
            raise e.Guard(f"「{o.name}」的可见区间不完整")
        if not ad:
            continue
        if len(ad.drivers):
            raise e.Guard(f"「{o.name}」有驱动器，无法保证重排后保持原样")
        if ad.action:
            action=ad.action
            if (action.library or action.override_library or
                    action.users-int(action.use_fake_user)>1 or not ad.action_slot or action.use_frame_range):
                raise e.Guard(f"「{o.name}」的 Action 共享、链接或固定了帧范围")
            for fc in e.allcurves(action,ad.action_slot):
                if fc.lock or (fc.group and fc.group.lock) or len(fc.modifiers) or len(fc.sampled_points):
                    raise e.Guard(f"「{o.name}」有锁定、采样或带修改器的 F 曲线")
                pts=_points(fc)
                last=-math.inf
                for pos,hl,hr in pts:
                    x=pos[0]+delta
                    if not all(math.isfinite(p) for p in (*pos,*hl,*hr)) or not -1048500<=x<=1048500:
                        raise e.Guard(f"「{o.name}」的关键帧超出可编辑范围")
                    rounded=_f32(x)
                    if rounded-last<=.010001:
                        raise e.Guard(f"「{o.name}」有太接近的关键帧，无法无损重排")
                    last=rounded
                actions.append((fc,pts))
        for tr in ad.nla_tracks:
            if owns and tr==e.roles(o)['anchor'][0]:
                # Anchor is unbounded HOLD visibility; its phase is immaterial.
                continue
            rows=[]
            if len(tr.strips) and tr.lock:
                raise e.Guard(f"「{o.name}」的 NLA 轨道已锁定")
            for strip in tr.strips:
                if tr.as_pointer() not in managed and (
                      strip.type!='CLIP' or strip.use_animated_influence or
                      strip.use_animated_time or len(strip.fcurves) or len(strip.modifiers)):
                    raise e.Guard(f"「{o.name}」有特殊 NLA 控制，无法保证往返时间映射")
                a,b=float(strip.frame_start_raw),float(strip.frame_end_raw)
                e.limit(a+delta,b+delta)
                if _f32(b+delta)-_f32(a+delta)<=0.:
                    raise e.Guard(f"「{o.name}」的 NLA 片段无法无损重排")
                rows.append((strip,a,b))
            if rows:
                tracks.append(rows)
    for c in carriers:
        a=origin(c)
        if not -1048500<=a+delta<=1048500:
            raise e.Guard("局部时间原点超出可编辑范围")
        anchors.append((c,a))
    return Plan(tracks,actions,objects,anchors)


def _apply(plan, delta):
    mutated_tracks=[]
    mutated_curves=[]
    mutated_anchors=[]
    try:
        for rows in plan.tracks:
            ordered=list(reversed(rows)) if delta>0 else list(rows)
            for strip,a,b in ordered:
                mutated_tracks.append((strip,a,b))
                _raw_set(strip,a+delta,b+delta)
        for fc,pts in plan.actions:
            mutated_curves.append((fc,pts))
            _set_points(fc,pts,delta)
        for carrier,old in plan.anchors:
            mutated_anchors.append((carrier,old))
            carrier[ORIGIN]=old+delta
        for o in plan.objects:
            if o.animation_data and o.animation_data.action:
                o.animation_data.action.update_tag()
            o.update_tag()
    except (ValueError,TypeError,ReferenceError,RuntimeError,OverflowError) as exc:
        for carrier,old in reversed(mutated_anchors):
            carrier[ORIGIN]=old
        for fc,pts in reversed(mutated_curves):
            _set_points(fc,pts,0.)
        for strip,a,b in reversed(mutated_tracks):
            _raw_set(strip,a,b)
        if isinstance(exc,e.Guard):
            raise
        raise e.Guard(f"预合成重排失败：{exc}") from exc


def pack(scene, collection, start=None, end=None):
    """Replace one scene or scope collection link by a native instance carrier."""
    parent=_single_parent(scene,collection)
    graph=_inventory(scene,collection,parent)
    for o in graph.objects:
        _guard_native_sources(o)
    # A child precomp already owns its source: never re-initialize deeper rows.
    direct=list(collection.all_objects)
    ranges=[e.view(o) for o in direct]
    valid=[r for r in ranges if r]
    starts=[x[0] for x in valid]
    ends=[x[1] for x in valid]
    if len(valid)!=len(direct):
        starts.append(scene.frame_start)
        ends.append(scene.frame_end)
    auto_start,auto_end=min(starts),max(ends)
    a=float(auto_start if start is None else start)
    b=float(auto_end if end is None else end)
    e.limit(a,b)
    bare=[o for o in direct if not e.view(o)]
    previously_bare={o for o in bare if o.animation_data is None}
    for o in bare:
        e.check_new(o)
        if o.hide_render or o.hide_viewport:
            raise e.Guard(f"「{o.name}」原有全局隐藏，请先显示再收为预合成")
    # Preflight shared/direct Actions, all key spacing, and authored NLA structures.
    _plan(graph.objects,graph.carriers,0.)
    carrier=bpy.data.objects.new(collection.name+' · 预合成',None)
    token=uuid.uuid4().hex
    added=[]
    linked=False
    try:
        parent.objects.link(carrier)
        linked=True
        carrier.instance_type='COLLECTION'
        carrier.instance_collection=collection
        carrier.location=collection.instance_offset
        carrier.empty_display_type='PLAIN_AXES'
        carrier[TOKEN]=collection[TOKEN]=token
        carrier[ORIGIN]=a
        carrier[DURATION]=b-a+1.
        e.create(carrier,a,b)
        for o in bare:
            e.create(o,a,b)
            added.append(o)
        parent.children.unlink(collection)
        scene.frame_set(scene.frame_current,subframe=scene.frame_subframe)
    except (RuntimeError,ValueError,TypeError,OverflowError) as exc:
        for o in reversed(added):
            e.detach(o)
        # Creating a failed first animation can leave an empty AnimData block.
        # Never remove a pre-existing block, even if it was already empty.
        for o in previously_bare:
            ad=o.animation_data
            if ad and not ad.action and not len(ad.drivers) and not len(ad.nla_tracks):
                o.animation_data_clear()
        if linked and e.view(carrier):
            e.detach(carrier)
        if TOKEN in collection:
            del collection[TOKEN]
        if linked and collection.name not in parent.children:
            parent.children.link(collection)
        bpy.data.objects.remove(carrier,do_unlink=True)
        if isinstance(exc,e.Guard):
            raise
        raise e.Guard(f"无法创建预合成：{exc}") from exc
    return carrier


def _owned_root(scene,carrier):
    if not source(carrier) or len(carrier.users_collection)!=1:
        raise e.Guard("预合成实例无效或被链接到多个集合")
    parent=carrier.users_collection[0]
    if not _contains(scene,parent):
        raise e.Guard("预合成不属于当前场景")
    refs=bpy.data.user_map(subset={carrier}).get(carrier,set())
    if any(user not in (scene,parent) for user in refs):
        raise e.Guard(f"外层实例「{carrier.name}」还被其他数据引用")
    return source(carrier),parent


def edit(scene,carrier,start,end,*,move=False):
    """Arguments always use scene frames. Trim exposes; move also rebases source."""
    col,parent=_owned_root(scene,carrier)
    start,end=float(start),float(end)
    e.limit(start,end)
    a,b=e.view(carrier) or (None,None)
    if a is None:
        raise e.Guard("外层可见区间已损坏")
    if not move:
        _inventory(scene,col,None,carrier)
        e.edit(carrier,start,end,follow=False)
        return
    d=start-a
    if abs((end-b)-d)>.001:
        raise e.Guard("移动预合成时必须保持外层长度，裁切请使用修剪")
    if abs(d)<.0001:
        return
    graph=_inventory(scene,col,None,carrier)
    plan=_plan([carrier]+graph.objects,[carrier]+graph.carriers,d)
    _apply(plan,d)


def _scene_has_custom_ref(scene, target):
    # Blender's user_map also sees harmless view-layer/selection state, so
    # detect explicit user-defined Scene references rather than assuming all
    # same-Scene references are disposable. Ignore only Frameweave's picker.
    pending=[v for k,v in scene.items() if k!='fw_picked']
    while pending:
        value=pending.pop()
        if isinstance(value,bpy.types.ID):
            if value==target:
                return True
        elif isinstance(value,IDPropertyGroup):
            pending.extend(value.values())
        elif isinstance(value,(tuple,list)):
            pending.extend(value)
    return False


def unpack(scene,carrier):
    """Restore the collection link, retaining its currently visible placement and timing."""
    if _scene_has_custom_ref(scene,carrier):
        raise e.Guard("当前场景的自定义属性仍引用该预合成，不能拆开")
    col,parent=_owned_root(scene,carrier)
    _inventory(scene,col,None,carrier)
    ad=carrier.animation_data
    expected=Matrix.Translation(col.instance_offset)
    basis=carrier.matrix_basis
    matrix_wrong=any(abs(basis[i][j]-expected[i][j])>1.e-5 for i in range(4) for j in range(4))
    if (carrier.parent or len(carrier.constraints) or matrix_wrong or
            (ad and (ad.action or len(ad.drivers) or len(ad.nla_tracks)!=2))):
        raise e.Guard("外层实例还有独立变换或动画；拆开会改变原来的构图")
    e.pairs(carrier)
    outer=e.view(carrier)
    for o in col.all_objects:
        inner=e.view(o)
        if inner is None or inner[0]<outer[0]-.001 or inner[1]>outer[1]+.001:
            raise e.Guard("外层裁剪了内层；为保留当前可见结果，请先扩展外层范围")
    try:
        parent.children.link(col)
        e.detach(carrier)
    except (RuntimeError,ValueError,TypeError) as exc:
        if col.name in parent.children:
            parent.children.unlink(col)
        raise e.Guard(f"无法拆开预合成：{exc}") from exc
    del col[TOKEN]
    bpy.data.objects.remove(carrier,do_unlink=True)
    scene.frame_set(scene.frame_current,subframe=scene.frame_subframe)
    return col

