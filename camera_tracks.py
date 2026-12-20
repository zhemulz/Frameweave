# SPDX-License-Identifier: GPL-3.0-or-later
"""Native marker compilation for Frameweave's overlapping camera tracks."""
import bisect
import heapq
import math
from uuid import uuid4
import bpy
from bpy.app.handlers import persistent
from . import engine as e

TOKEN='_fw_camera_owner_v1'
BASE='_fw_camera_baseline_v1'
LEDGER='_fw_camera_marks_v1'
_LAST_NOTES={}
_SYNCING=set()

def valid(sc,o):
    return o is not None and o.type=='CAMERA' and sc.objects.get(o.name)==o and not o.hide_render

def owned_mark(sc,m):
    # TimelineMarker does not expose ID properties on Blender 5.3. Match our
    # persisted ledger on frame, exact generated name AND camera datablock.
    record=sc.get(LEDGER,{}) .get(str(m.frame))
    return bool(record and m.name==record.get('name') and m.camera==record.get('camera'))

def manual_markers(sc,managed_ids):
    cameras={}
    for m in sc.timeline_markers:
        if m.as_pointer() not in managed_ids and valid(sc,m.camera):
            cameras.setdefault(m.frame,m.camera)  # Blender's first camera wins ties
    return cameras

def compile_marks(spans, original, base, blocked=()):
    """Return native cut events plus whether each event is a managed shot."""
    if not spans:return {}
    old=sorted(original)
    manual=lambda f: original[old[max(0,bisect.bisect_right(old,f)-1)]] if old else base
    starts={}
    ends=set()
    for rank,(a,b,o) in enumerate(spans):  # end is exclusive already
        starts.setdefault(a,[]).append((rank,b,o))
        ends.add(b)
    first=min(starts)
    blocked=set(blocked)
    native=manual(first-1); cuts={}
    if native and (not old or first<=old[0]):
        # Blender applies the first camera marker before its time. Prevent
        # the first Frameweave shot from leaking into frames before its In.
        cuts[first-1]=(native,False)
    active=[]
    for f in sorted(set(starts)|ends|set(old)|{x+1 for x in blocked}):
        for item in starts.get(f,()):heapq.heappush(active,item)
        while active and active[0][1]<=f:heapq.heappop(active)
        if f in original:native=original[f]
        desired=active[0][2] if active and f not in blocked else manual(f)
        if desired and desired!=native:
            cuts[f]=(desired,bool(active));native=desired
    return cuts

def _native_first(sc,frame):
    return next((m for m in sc.timeline_markers if m.frame==frame and valid(sc,m.camera)),None)

def _prepend(sc,context,frame):
    """Prepend a generated marker without modifying an existing one."""
    if not context:return None
    areas={}
    for w in context.window_manager.windows:
        if w.scene!=sc:continue
        for a in w.screen.areas:
            if a.type in {'DOPESHEET_EDITOR','NLA_EDITOR'} and getattr(a.spaces.active,'show_markers',False):
                # Action/Pose markers are a different collection.
                if getattr(a.spaces.active,'show_local_markers',False) or getattr(a.spaces.active,'show_pose_markers',False):continue
                r=next((r for r in a.regions if r.type=='WINDOW'),None)
                if r:areas[(w.as_pointer(),a.as_pointer())]=(w,a,r)
    if not areas:return None
    scratch=sc.timeline_markers.new('Frameweave temp '+uuid4().hex[:8],frame=frame)
    sp=scratch.as_pointer(); selected={m.as_pointer():bool(m.select) for m in sc.timeline_markers if m!=scratch}
    for m in sc.timeline_markers:
        value=m.as_pointer()==sp
        if m.select!=value:m.select=value
    new=None
    try:
        for w,a,r in areas.values():
            with context.temp_override(window=w,area=a,region=r):
                if not bpy.ops.marker.duplicate.poll():continue
                result=bpy.ops.marker.duplicate('EXEC_DEFAULT',False,frames=0)
            if 'FINISHED' in result:
                new=next((m for m in sc.timeline_markers if m.name==scratch.name and m.as_pointer()!=sp),None)
                if new:break
    except (RuntimeError,TypeError,ReferenceError):pass
    finally:
        sc.timeline_markers.remove(scratch)
        for m in sc.timeline_markers:
            p=m.as_pointer();value=selected.get(p,False)
            if m.select!=value:m.select=value
    return new

def _label(f,o,shot,token):
    # Leave bytes for a durable ownership suffix and for the Unicode prefix.
    prefix='织帧切机 · ' if shot else '织帧回到 · '
    suffix=f' ‹{token}›'
    name=o.name.encode('utf8')[:63-len((prefix+suffix).encode('utf8'))].decode('utf8','ignore')
    return prefix+name+suffix

def marker_text(sc,m):
    if owned_mark(sc,m):
        return m.name.split(' ‹',1)[0].replace('织帧切机 · ','▷ ').replace('织帧回到 · ','↩ ')
    return m.name

def eligible(sc,o):
    if not valid(sc,o) or not e.is_camera_timing(o):return False
    ad=o.animation_data;r=e.roles(o)
    if not ad or not ad.use_nla or ad.use_tweak_mode or any(t.is_solo for t in ad.nla_tracks):return False
    return set(r)=={'anchor','window'} and not any(t.mute or s.mute for t,s in r.values())

def _gather(sc):
    tracks=e.layer_order(sc)
    hits=[]
    for o in tracks:
        if not eligible(sc,o):continue
        lo,hi=e.view(o); a=math.ceil(lo-1e-7);b=math.floor(hi+1e-7)+1
        if b>a:hits.append((a,b,o))
    return tracks,hits

def _sync(sc,c=None,upgrade=False):
    if not sc or sc.library or sc.override_library:return ""
    if upgrade:
        for o in e.owned(sc):
            if o.type=='CAMERA' and not e.is_camera_timing(o):
                e.upgrade_camera(o)
    objects,spans=_gather(sc)
    have_tracks=any(e.is_camera_timing(o) for o in objects)
    if not have_tracks and TOKEN not in sc:return ""
    if sc.tool_settings.lock_markers:return '时间标记已锁定，织帧未更新切机位。解锁后点「刷新自动机位」。'
    token=sc.get(TOKEN)
    if not token:
        token=uuid4().hex[:8];sc[TOKEN]=token
        if sc.camera and sc.camera.type=='CAMERA':sc[BASE]=sc.camera
    owned={m.as_pointer():m for m in sc.timeline_markers if owned_mark(sc,m)}
    old=manual_markers(sc,owned)
    base=sc.get(BASE)
    if not valid(sc,base):
        base=next((o for o in sc.objects if o.type=='CAMERA' and valid(sc,o) and not e.is_camera_timing(o)),None)
        if not base and spans:base=spans[0][2]
        if base:sc[BASE]=base
    planned=compile_marks(spans,old,base)
    by_frame={}
    for m in owned.values():by_frame.setdefault(m.frame,[]).append(m)
    blocked=set();writing={}
    # First satisfy, or detect unavailable insertion, for exactly colliding
    # editable user markers. Outside these collisions plain RNA is enough.
    for f,(cam,shot) in planned.items():
        if f not in old:continue
        m=_native_first(sc,f)
        if m and m.as_pointer() in owned:
            writing[f]=m
        else:
            m=_prepend(sc,c,f)
            if m:writing[f]=m
            else:blocked.add(f)
    if blocked:planned=compile_marks(spans,old,base,blocked)
    out={}
    keep=set()
    for f,(cam,shot) in planned.items():
        m=writing.get(f)
        if m is None:
            row=by_frame.get(f)
            m=row[0] if row else sc.timeline_markers.new(_label(f,cam,shot,token),frame=f)
        name=_label(f,cam,shot,token)
        if m.name!=name:m.name=name
        if m.camera!=cam:m.camera=cam
        # Do not alter the active selection of unchanged markers.
        if m.as_pointer() not in owned and m.select:m.select=False
        keep.add(m.as_pointer());out[str(f)]={'name':m.name,'camera':cam}
    for ptr,m in owned.items():
        if ptr not in keep:sc.timeline_markers.remove(m)
    for f,m in writing.items():
        if f not in planned and m.as_pointer() not in owned:sc.timeline_markers.remove(m)
    existing=sc.get(LEDGER,{})
    if out:
        if len(out)!=len(existing) or any((r:=existing.get(f)) is None or r.get('name')!=v['name'] or r.get('camera')!=v['camera'] for f,v in out.items()):
            sc[LEDGER]=out
    elif LEDGER in sc:del sc[LEDGER]
    if not spans and base and not old and sc.camera!=base:sc.camera=base
    if not have_tracks:
        for k in (TOKEN,BASE,LEDGER):
            if k in sc:del sc[k]
    if blocked:
        return '原有机位标记优先：'+'、'.join(str(f) for f in sorted(blocked)[:5])+' 帧与图层重叠。打开有标记栏的时间轴，再刷新自动机位可让图层优先。'
    return ''

def sync(sc,c=None,upgrade=False):
    if not sc:return ''
    key=sc.as_pointer()
    if key in _SYNCING:return ''
    _SYNCING.add(key)
    try:
        note=_sync(sc,c,upgrade)
        if note:_LAST_NOTES[key]=note
        else:_LAST_NOTES.pop(key,None)
        return note
    finally:_SYNCING.discard(key)

def status(sc):return _LAST_NOTES.get(sc.as_pointer(),'')

class FW_OT_RefreshCameras(bpy.types.Operator):
    bl_idname='fw.refresh_cameras'
    bl_label='刷新自动机位'
    bl_description='根据摄像机图层重新生成原生切机位标记，不移动原有标记'
    bl_options={'UNDO','REGISTER'}
    def execute(self,c):
        note=sync(c.scene,c,upgrade=True)
        c.scene.frame_set(c.scene.frame_current,subframe=c.scene.frame_subframe)
        for w in c.window_manager.windows:
            for a in w.screen.areas:a.tag_redraw()
        if note:self.report({'WARNING'},note)
        return {'FINISHED'}

@persistent
def reset_runtime(_):
    _LAST_NOTES.clear()
    _SYNCING.clear()

def setup():
    if reset_runtime not in bpy.app.handlers.load_pre:bpy.app.handlers.load_pre.append(reset_runtime)

def teardown():
    if reset_runtime in bpy.app.handlers.load_pre:bpy.app.handlers.load_pre.remove(reset_runtime)
    reset_runtime(None)

CLASSES=[FW_OT_RefreshCameras]

