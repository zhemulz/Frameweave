# SPDX-License-Identifier: GPL-3.0-or-later
"""Frameweave: object-layer timing backed by Blender's own NLA evaluator."""
import bpy
import math

TAG = "_frameweave_track_v1"
STATE = "_frameweave_restore_v1"
VIS = {"hide_viewport", "hide_render"}
CAMERA_TIMING = "_frameweave_timing_camera_v1"
class Guard(ValueError):
    pass

def bags(action, slot):
    if not action or not slot: return
    for layer in action.layers:
        for strip in layer.strips:
            if strip.type == 'KEYFRAME':
                bag=strip.channelbag(slot)
                if bag: yield bag

def allcurves(action, slot):
    for bag in bags(action,slot):
        yield from bag.fcurves

def roles(o):
    result={}
    ad=o.animation_data
    if ad:
        for track in ad.nla_tracks:
            for st in track.strips:
                role=st.action.get(TAG) if st.type=='CLIP' and st.action else None
                if role in {'anchor','window'}:
                    if role in result: return {}
                    result[role]=(track,st)
    return result

def view(o):
    r=roles(o)
    if 'window' not in r or 'anchor' not in r: return None
    st=r['window'][1]
    a,b=float(st.frame_start),float(st.frame_end)
    return a,(a if abs(b-a-.25)<.001 else b)

def owned(scene):
    return sorted([o for o in scene.objects if STATE in o and view(o)],key=lambda o:o.name.casefold())

def find_layer(scene,name):
    o=scene.objects.get(name)
    if o:return o
    if not name:return None
    o=bpy.data.objects.get(name)
    if not o or len(o.users_scene):return None
    from . import precomp as p
    return o if p.parent_scope(scene,o) is not None else None

def order_layers(objs):
    objects={o.name:o for o in objs}; cache={}
    def path(o):
        if o.name not in cache:
            parent=o.parent
            cache[o.name]=(path(parent) if parent and parent.name in objects else ())+(o.name.casefold(),)
        return cache[o.name]
    return sorted(objs,key=path)

def layer_order(scene):return order_layers(owned(scene))

def is_camera_timing(o):
    return bool(o and o.type=='CAMERA' and STATE in o and o.get(CAMERA_TIMING,False))

def neutral_camera_strip(st):
    # These two owned strips carry range metadata, but a camera can still
    # be a manually bound native camera (or the fallback between shots).
    st.use_animated_influence=True
    st.influence=0.0

def upgrade_camera(o):
    if not o or o.type!='CAMERA' or is_camera_timing(o) or o.library or o.override_library:return False
    if len(o.users_scene)!=1 or STATE not in o:return False
    r=roles(o)
    if set(r)!={'anchor','window'}:return False
    for role,(tr,st) in r.items():
        if len(tr.strips)!=1 or st.use_animated_influence:return False
        cs=list(allcurves(st.action,st.action_slot))
        if len(cs)!=2 or {fc.data_path for fc in cs}!=VIS:return False
        val=float(role=='anchor')
        for fc in cs:
            if (fc.mute or len(fc.modifiers) or len(fc.sampled_points) or
                    [(tuple(k.co),k.interpolation) for k in fc.keyframe_points]!=[((0.,val),'CONSTANT'),((100.,val),'CONSTANT')]):
                return False
    original=list(o[STATE])
    for _,st in r.values():neutral_camera_strip(st)
    o[CAMERA_TIMING]=True
    o.hide_viewport=bool(original[0]);o.hide_render=bool(original[1]);o.update_tag()
    return True

def blocks_hide(ad):
    if not ad: return False
    if any(d.data_path in VIS for d in ad.drivers): return True
    if any(c.data_path in VIS for c in allcurves(ad.action,ad.action_slot)):return True
    for t in ad.nla_tracks:
        if t.is_solo: return True
        for st in t.strips:
            if st.type!='CLIP': return True
            if any(c.data_path in VIS for c in allcurves(st.action,st.action_slot)):return True
    return False

def common(o):
    if not o or o.library or o.override_library: raise Guard("仅支持本地可编辑物体")
    ad=o.animation_data
    if ad and (not ad.use_nla or ad.use_tweak_mode):raise Guard("请先退出 NLA 微调或启用 NLA")
    if ad and any(t.is_solo for t in ad.nla_tracks): raise Guard("请先取消 NLA 独奏")

def check_new(o):
    common(o)
    if len(o.users_scene)>1:raise Guard('同一物体用于多个场景；请先建立独立副本')
    if STATE in o or roles(o): raise Guard("已有图层，或存在待手动核对的旧记录")
    if blocks_hide(o.animation_data): raise Guard("已有显隐动画、驱动或复杂 NLA 片段，未改动")

def pairs(o):
    common(o)
    r=roles(o)
    if set(r)!={'anchor','window'} or STATE not in o or any(len(t.strips)!=1 for t,s in r.values()):
        raise Guard("轨道已在 NLA 中改变，请保留原工程并手动检查")
    if r['window'][0].lock or any(t.mute or s.mute for t,s in r.values()):raise Guard("图层轨已锁定或静音")
    return r

def action_for(o,role,val):
    a=bpy.data.actions.new("织帧 · %s · %s"%(o.name,role)); a[TAG]=role
    slot=a.slots.new(id_type='OBJECT',name=o.name)
    bag=a.layers.new("Visibility").strips.new(type='KEYFRAME').channelbag(slot,ensure=True)
    for path in sorted(VIS):
        c=bag.fcurves.new(path,index=0)
        for f in (0,100):
            k=c.keyframe_points.insert(f,float(val)); k.interpolation='CONSTANT'
    return a,slot

def limit(a,b):
    if not(math.isfinite(a) and math.isfinite(b)) or a < -1048500 or b>1048500 or b<a or b-a>100000:
        raise Guard("出点不能早于入点，跨度不能超过 100000 帧")

def bounds(st,a,b):
    limit(a,b)
    if abs(b-a)<.001:b=a+.25  # single frame on the integer grid; NLA requires positive length
    # Raw boundaries do not auto-trim/stretch each other or change clip offsets.
    # Visibility inside this constant action is independent of source-time remapping.
    old=(st.frame_start_raw,st.frame_end_raw)
    if a>=st.frame_end_raw: st.frame_end_raw=b
    if b<=st.frame_start_raw: st.frame_start_raw=a
    st.frame_start_raw=a
    st.frame_end_raw=b
    if abs(st.frame_start-a)>0.01 or abs(st.frame_end-b)>0.01:
        st.frame_start_raw,st.frame_end_raw=old
        raise Guard("Blender 拒绝了这个区间")
    
def create(o,a,b):
    check_new(o);limit(a,b)
    ad=o.animation_data_create()
    original=[int(o.hide_viewport),int(o.hide_render)]
    added=[];acts=[]
    try:
        for role,val in [('anchor',1),('window',0)]:
            action,slot=action_for(o,role,val);acts.append(action)
            last=list(ad.nla_tracks)
            track=ad.nla_tracks.new(prev=last[-1]) if last else ad.nla_tracks.new();added.append(track)
            track.name="织帧 | 底色·隐藏" if val else "织帧 | 出入点"
            st=track.strips.new("显隐基底" if val else o.name,1,action)
            st.action_slot=slot;st.blend_type='REPLACE'; st.extrapolation='HOLD' if val else 'NOTHING'
            if not val: bounds(st,a,b)
            else: track.lock=True
            if o.type=='CAMERA':neutral_camera_strip(st)
        o[STATE]=original
        if o.type=='CAMERA':o[CAMERA_TIMING]=True
    except Exception:
        for tr in reversed(added): ad.nla_tracks.remove(tr)
        for act in acts:
            if not act.users:bpy.data.actions.remove(act)
        o.hide_viewport=bool(original[0]);o.hide_render=bool(original[1]);raise

def editable_action_curves(o,r):
    ad=o.animation_data
    if not ad.action:return []
    if ad.action.library or ad.action.users-int(ad.action.use_fake_user)>1:raise Guard("对象 Action 被共享或链接；请先单用户化，或关闭“平移时跟随对象关键帧”")
    if ad.action.use_frame_range:raise Guard("Action 使用固定帧范围，请关闭关键帧跟随后再移条")
    return list(allcurves(ad.action,ad.action_slot))

def shift_plan(o,r):
    ad=o.animation_data
    own={t.as_pointer() for t,s in r.values()}
    if any(t.as_pointer() not in own and len(t.strips) for t in ad.nla_tracks):
        raise Guard("已有其他 NLA 片段；关闭关键帧跟随后可只挪显隐条")
    cc=editable_action_curves(o,r)
    if any(c.lock or len(c.sampled_points) or len(c.modifiers) for c in cc):
        raise Guard("有锁定、采样或修改器曲线；关闭关键帧跟随后可只挪显隐条")
    return cc

def translate(cc,delta):
    for c in cc:
        for k in c.keyframe_points:
            x=k.co.x; l=k.handle_left.copy(); h=k.handle_right.copy()
            k.co.x=x+delta;k.handle_left=(l.x+delta,l.y);k.handle_right=(h.x+delta,h.y)
        c.update()

def edit(o,a,b,follow=False):
    r=pairs(o);s=r['window'][1];old=view(o)
    cc=[]
    if follow and abs((b-a)-(old[1]-old[0]))<0.001 and abs(a-old[0])>0.001:cc=shift_plan(o,r)
    bounds(s,a,b)
    if cc: translate(cc,a-old[0])
    o.update_tag()

def detach(o,*,keep_actions=False):
    r=pairs(o); ad=o.animation_data; original=list(o[STATE]); timing=is_camera_timing(o)
    actions=[]
    for role in ('window','anchor'):
        tr,st=r[role];actions.append(st.action);tr.lock=False;ad.nla_tracks.remove(tr)
    del o[STATE]
    for ac in actions:
        if not keep_actions and not ac.users:bpy.data.actions.remove(ac)
    if timing:
        if CAMERA_TIMING in o:del o[CAMERA_TIMING]
    else:o.hide_viewport=bool(original[0]);o.hide_render=bool(original[1])
    o.update_tag()

def redraw(context):
    sc=context.scene
    from . import camera_tracks
    note=camera_tracks.sync(sc,context)
    sc.frame_set(sc.frame_current,subframe=sc.frame_subframe)
    for win in context.window_manager.windows:
        for area in win.screen.areas:
            if area.type in {'DOPESHEET_EDITOR','NLA_EDITOR','GRAPH_EDITOR','VIEW_3D','PROPERTIES','OUTLINER'}:area.tag_redraw()
    return note


