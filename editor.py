# SPDX-License-Identifier: GPL-3.0-or-later
import math,bpy,gpu,blf,bisect
from bpy.props import StringProperty, FloatProperty, BoolProperty, IntProperty
from gpu_extras.batch import batch_for_shader
from . import engine as e
from . import ops
import json
from . import timeline_ui as ui
from . import scope_ui as su, precomp as pc

C_PANEL=(.042,.054,.072,1); C_LABEL=(.075,.090,.115,1); C_SEL=(.14,.20,.26,1)
C_TEXT=(.82,.87,.92,1); C_DIM=(.48,.56,.65,1); C_LINE=(.15,.18,.22,1)
C_BAR=(.16,.52,.43,1); C_ACT=(.24,.73,.56,1); C_ACC=(.99,.65,.28,1)
LIVE={}
def rect(shader,x0,y0,x1,y1,color):
    if x1<=x0 or y1<=y0:return
    verts=[(x0,y0),(x1,y0),(x1,y1),(x0,y1)]
    b=batch_for_shader(shader,'TRIS',{'pos':verts},indices=[(0,1,2),(0,2,3)])
    shader.bind();shader.uniform_float("color",color);b.draw(shader)
def diamond(shader,x,y,r,col):
    verts=[(x,y+r),(x+r,y),(x,y-r),(x-r,y)]
    b=batch_for_shader(shader,'TRIS',{'pos':verts},indices=[(0,1,2),(0,2,3)])
    shader.bind();shader.uniform_float('color',col);b.draw(shader)
def label(x,y,s,size=12,col=C_TEXT,limit=0):
    blf.size(0,size);blf.color(0,*col)
    if limit and blf.dimensions(0,s)[0]>limit:
        while s and blf.dimensions(0,s+'…')[0]>limit:s=s[:-1]
        s+='…'
        if blf.dimensions(0,s)[0]>limit:return
    blf.position(0,x,y,0);blf.draw(0,s)

def frame_at(s,x):return s.lo+(x-s.left)/s.px
def x_at(s,f):return s.left+(f-s.lo)*s.px
def read_axis(s):
    r=s.reg;left=getattr(s,"left",0)
    lo=r.view2d.region_to_view(int(left),0)[0];hi=r.view2d.region_to_view(r.width,0)[0]
    if hi>lo:
        s.left=float(int(left));s.lo=float(lo);s.hi=float(hi);s.px=(r.width-s.left)/(hi-lo)
def apply_axis(s,c,lo,hi):
    # Keep the built-in time cursor, native key display and overlay grid on one
    # View2D mapping. Native zoom's delta is in timeline units, pan is pixels.
    r=s.reg;w=max(2,r.width);left=int(s.left)
    target=(hi-lo)*w/max(1,w-left)
    with c.temp_override(window=s.win,area=s.area,region=r):
        for _ in range(2):
            x0=r.view2d.region_to_view(0,0)[0];x1=r.view2d.region_to_view(w,0)[0]
            if abs((x1-x0)-target)<.02:break
            bpy.ops.view2d.zoom(deltax=((x1-x0)-target)*.4995,deltay=0)
        x0=r.view2d.region_to_view(0,0)[0];x1=r.view2d.region_to_view(w,0)[0];u=max(1e-8,(x1-x0)/w)
        desired=lo-left*target/w;d=round((desired-x0)/u)
        if d:bpy.ops.view2d.pan(deltax=d,deltay=0)
    read_axis(s)
def nice(w):
    p=10**math.floor(math.log10(max(w,1e-9)))
    return max(1,next((v*p for v in (1,2,2.5,5,10) if v*p>=w),10*p))
def all_ranges(sc,s=None):
    from . import audio_rows
    if s is not None and su.active(s,sc) is not None:return [e.view(o) for o in su.scoped_layers(s,sc)]
    return [e.view(o) for o in e.owned(sc)]+[audio_rows.timing(o) for o in audio_rows.list_rows(sc)]
def fit(s,sc,rs):
    base_a,base_b=su.scope_baseline(s,sc)
    a=min([base_a]+[v[0] for v in rs]);b=max([base_b]+[v[1] for v in rs])
    m=max(3,(b-a)*.07);s.lo=a-m;s.hi=b+m
def material_props(o):
    from . import extras_media as m
    if not o or not o.active_material:return []
    cx,_,_=m._material_controls(o)
    tree=o.active_material.node_tree
    ad=tree.animation_data if tree else None
    if not ad:return []
    cs=list(e.allcurves(ad.action,ad.action_slot));out=[]
    for key,socket in cx.items():
        if not socket or m._socket_reason(tree,socket):continue
        p=socket.path_from_id('default_value');matches=[fc for fc in cs if fc.data_path==p]
        if matches:out.append(('材质 · 不透明度' if key=='OPACITY' else '材质 · 色彩','MAT::'+p,matches))
    return out

def rot_path(o):
    if o.rotation_mode=='QUATERNION':return 'rotation_quaternion'
    if o.rotation_mode=='AXIS_ANGLE':return 'rotation_axis_angle'
    return 'rotation_euler'
def rows(op,c):
    children=[]
    active=ops.pick(c);depth_cache={}
    for o in su.scoped_layers(op,c.scene):
        dep=0;p=o.parent
        while p and dep<4:
            dep+=1;p=p.parent
        children.append(('OBJ',o,None,dep))
        if o.name in op.expanded:
            seen={}
            filt=getattr(op,'prop_filters',{}).get(o.name,c.scene.fw_filter)
            rot=rot_path(o)
            for key in {'TRANSFORMS':('location',rot,'scale'),'POS':('location',),'ROT':(rot,),'SCA':('scale',)}.get(filt,()):
                seen[key]=[]
            for fc in ops.filtered(o,'ALL' if filt=='TRANSFORMS' else filt):
                seen.setdefault(fc.data_path,[]).append(fc)
            ranked={'location':0,rot:1,'scale':2}
            for k,cc in sorted(seen.items(),key=lambda v:(ranked.get(v[0],10),v[0])):
                children.append(('PROP',o,(k,cc),dep+1))
            if filt in {'ALL','TRANSFORMS'}:
                for nm,k,cc in material_props(o):children.append(('PROP',o,(k,cc,nm),dep+1))
    result=children
    from . import audio_rows
    return result if su.active(op,c.scene) is not None else result+[('AUDIO',st,None,0) for st in audio_rows.list_rows(c.scene)] 
def atrow(s,y):
    idx=int(math.floor((s.height-s.top-y)/s.rh))
    if idx<0 or idx>=getattr(s,"nvis",999999):return None
    idx+=s.scroll
    return s.rows[idx] if idx<len(s.rows) else None
def range_of(s,o):
    if isinstance(o,bpy.types.Object):a,b=e.view(o)
    else:
        from . import audio_rows
        a,b=audio_rows.timing(o)
    if s.drag and s.drag['kind'] in {'move','in','out'} and o.name in s.drag['spans'] and s.drag.get('audio',False)==(not isinstance(o,bpy.types.Object)):
        d=s.drag;oa,ob=d['spans'][o.name]
        return oa+(d['a2']-d['a']),ob+(d['b2']-d['b'])
    return a,b
def frame_keys(row):
    if row[0]!='PROP':return []
    ks={}
    for c in row[2][1]:
        for k in c.keyframe_points:ks[k.co.x]=ks.get(k.co.x,False) or k.select_control_point
    return sorted(ks.items())
def draw(s):
    c=bpy.context
    if not c.area or c.area.as_pointer()!=s.arid or c.region.type!='WINDOW':return
    ui.draw_timeline(s,c)
    su.show_flow(s,c) if getattr(s,'flow_open',False) else None
    s.draw_count+=1
def sethead(c,num):
    c.scene.frame_set(int(max(-1048500,min(1048500,round(num)))))
def refresh(s):s.area.tag_redraw()
def key_change(o,path,src,dst):
    e.common(o)
    if ui.native_states(o,'OBJ',e)[1]:raise e.Guard('图层已锁定')
    if path.startswith('MAT::'):
        cs=next((cc for nm,key,cc in material_props(o) if key==path),[])
        if not cs:return False
    else:
        if not o.animation_data:return False
        cs=[fc for fc in e.editable_action_curves(o,None) if fc.data_path==path]
    hits=[]
    for fc in cs:
        if fc.lock or fc.mute: raise e.Guard("通道已锁定")
        moved=[k for k in fc.keyframe_points if abs(k.co.x-src)<.001]
        if moved and abs(dst-src)>.001 and any(abs(k.co.x-dst)<.001 for k in fc.keyframe_points):
            raise e.Guard("目标帧已有关键帧，未覆盖")
        hits+= [(fc,k) for k in moved]
    for fc,k in hits:
        d=dst-src;lx,ly=k.handle_left;rx,ry=k.handle_right
        k.co.x=dst;k.handle_left=(lx+d,ly);k.handle_right=(rx+d,ry)
    for fc in cs:fc.update()
    return bool(hits)
def _remember_delete_selection(s, sc, clicked):
    # Keep a per-overlay snapshot. Scene/Outliner selection is not a delete target, and
    # if an object is replaced by a different object of the same name, its UID must not match.
    saved = s.delete_marks
    marks = {}
    for name in s.marked:
        obj = sc.objects.get(name)
        if obj is not None and (obj == clicked or saved.get(name) == obj.session_uid):
            marks[name] = obj.session_uid
    s.delete_marks = marks
    s.delete_focus = 'OBJ'


def _delete_timeline_selection(s, c, event):
    if event.value != 'PRESS' or getattr(event, 'is_repeat', False):
        return {'RUNNING_MODAL'}
    if s.drag:
        s.notice = '请先结束拖动，再移除图层。'
    elif event.shift or event.ctrl or event.alt or getattr(event, 'oskey', False):
        s.notice = '用不带修饰键的 Delete 移除图层。'
    elif s.delete_focus == 'AUDIO':
        s.notice = 'Delete 不会移除音频；请在 Blender 的视频序列编辑器中处理音轨。'
    elif s.delete_focus == 'PROP':
        s.notice = 'Delete 不会删除关键帧或属性；要移除图层，请先点选对象行。'
    elif s.delete_focus != 'OBJ' or not s.delete_marks:
        s.notice = '先点选对象图层；Shift 可加选，再按 Delete。'
    else:
        requested = [(name, s.delete_marks[name]) for name in sorted(s.delete_marks)
                     if name in s.marked]
        if not requested:
            s.notice = '没有选中的对象图层。'
        else:
            result = bpy.ops.fw.detach_timeline_layers(layers=json.dumps(requested, ensure_ascii=False))
            if result == {'FINISHED'}:
                # Undoable scene data and the transient selection are intentionally separate.
                gone = {name for name, uid in requested
                        if (obj := e.find_layer(c.scene,name)) is not None and obj.session_uid == uid
                        and e.STATE not in obj}
                s.marked.difference_update(gone)
                s.expanded.difference_update(gone)
                for name in gone:
                    s.delete_marks.pop(name, None)
                    s.prop_filters.pop(name, None)
                if not s.delete_marks:
                    s.delete_focus = None
                s.notice = f'已移除 {len(gone)} 个对象图层，保留原物体和动画。' if len(gone) == len(requested) else '移除未全部完成；可用 Ctrl+Z 撤销本次改动。'
            else:
                try:
                    _preflight_detach(c, [list(entry) for entry in requested])
                except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
                    s.notice = str(exc)
                else:
                    s.notice = 'Blender 未能移除所选图层。'
    refresh(s)
    return {'RUNNING_MODAL'}


def _camera_delete_roles(obj):
    """Allow the normal Camera eye toggle without ignoring locks or damaged NLA."""
    e.common(obj)
    roles = e.roles(obj)
    if set(roles) != {'anchor', 'window'} or e.STATE not in obj or any(len(t.strips) != 1 for t,s in roles.values()):
        raise e.Guard('相机的织帧 NLA 辅助轨已被改动。')
    anchor_track, anchor = roles['anchor']
    window_track, window = roles['window']
    if window_track.lock:
        raise e.Guard('相机图层已锁定，请解锁后再移除。')
    if anchor_track.mute or anchor.mute or window.mute:
        raise e.Guard('相机的 NLA 辅助条已被手动静音，请先恢复。')
    return roles


def _safe_delete_strip(obj, st):
    if st.use_animated_time or st.modifiers:
        return False
    if not st.use_animated_influence:
        return not st.fcurves
    # Blender generates a single zero influence key when FrameWeave neutralizes
    # a Camera strip. Its x coordinate can remain at the original In after trim.
    if not e.is_camera_timing(obj) or not math.isclose(st.influence, 0., abs_tol=1e-6):
        return False
    if not st.fcurves:
        return True
    if len(st.fcurves) != 1:
        return False
    f = st.fcurves[0]
    if (f.data_path != 'influence' or f.array_index != 0 or f.modifiers or f.sampled_points
            or len(f.keyframe_points) != 1):
        return False
    k = f.keyframe_points[0]
    return math.isfinite(k.co.x) and math.isclose(k.co.y, 0., abs_tol=1e-6)


def _detach_delete_layer(obj):
    if obj.type != 'CAMERA':
        e.detach(obj)
        return
    # e.detach protects all muted tracks for normal edits. The Camera window
    # mute is the user-facing eye control, so bypass it only during this detach.
    track = _camera_delete_roles(obj)['window'][0]
    if not track.mute:
        e.detach(obj)
        return
    track.mute = False
    try:
        e.detach(obj)
    except Exception:
        try:
            track.mute = True
        except ReferenceError:
            pass  # Blender already removed that track; retain the batch undo step.
        raise


def _preflight_detach(c, entries):
    if not isinstance(entries, list) or not entries:
        raise e.Guard('没有选中的对象图层。')
    selected = []
    seen = set()
    for entry in entries:
        if (not isinstance(entry, list) or len(entry) != 2 or not isinstance(entry[0], str)
                or type(entry[1]) is not int or entry[0] in seen):
            raise e.Guard('图层选择已经失效；请重新选择。')
        name, uid = entry
        seen.add(name)
        obj = e.find_layer(c.scene,name)
        if obj is None or obj.session_uid != uid:
            raise e.Guard(f'「{name}」已改名、已移除或不是当初选中的对象，请重新选择。')
        if len(obj.users_scene) != 1 and not (not len(obj.users_scene) and pc.parent_scope(c.scene,obj) is not None):
            raise e.Guard(f'「{name}」已被多个场景共享，移除将影响其他场景。')
        try:
            roles = _camera_delete_roles(obj) if obj.type == 'CAMERA' else e.pairs(obj)
            state = list(obj[e.STATE])
            if len(state) != 2 or any(type(flag) not in (int, bool) or flag not in (0, 1) for flag in state):
                raise e.Guard('图层的原始可见性记录已被改动。')
            # Only auto-created NLA visibility actions may be treated as disposable.
            # A user may have added extra slots, curves, or animation to these tracks.
            for role, (_, st) in roles.items():
                action = st.action
                if (action is None or action.library or action.override_library
                        or len(action.slots) != 1 or len(action.layers) != 1
                        or len(action.layers[0].strips) != 1
                        or len(action.layers[0].strips[0].channelbags) != 1
                        or not _safe_delete_strip(obj,st)):
                    raise e.Guard('织帧的 NLA 辅助轨已被改动，保留该轨及其动画。')
                curves = list(e.allcurves(action, st.action_slot))
                expected_value = 1.0 if role == 'anchor' else 0.0
                if (len(curves) != 2 or {f.data_path for f in curves} != e.VIS
                        or any(f.array_index != 0 or f.modifiers or f.sampled_points
                               or len(f.keyframe_points) != 2
                               or any(abs(k.co.x-x) > .001 or abs(k.co.y-expected_value) > .001
                                      or k.interpolation != 'CONSTANT'
                                      for k, x in zip(f.keyframe_points, (0.0, 100.0)))
                               for f in curves)):
                    raise e.Guard('织帧的 NLA 辅助动画已被改动，保留原动作。')
        except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
            raise e.Guard(f'「{name}」：{exc}') from exc
        selected.append(obj)
    return selected


class FW_OT_DetachTimelineLayers(bpy.types.Operator):
    bl_idname = 'fw.detach_timeline_layers'
    bl_label = '移除织帧图层（保留物体和动画）'
    bl_description = '仅移除选中的对象图层及其织帧辅助可见性轨；保留 Blender 物体、动作、关键帧与原生音轨'
    bl_options = {'UNDO', 'INTERNAL'}

    layers: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

    def execute(self, c):
        try:
            selected = _preflight_detach(c, json.loads(self.layers))
        except (ValueError, RuntimeError, TypeError, AttributeError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}

        try:
            for obj in selected:
                _detach_delete_layer(obj)
        except (ValueError, RuntimeError, TypeError, AttributeError, ReferenceError) as exc:
            # Once mutation starts, FINISHED preserves an undo step even if Blender
            # unexpectedly fails part way through. Normal guards are all checked above.
            self.report({'WARNING'}, f'未能移除全部图层：{exc}。可用 Ctrl+Z 撤销本次改动。')
        else:
            self.report({'INFO'}, f'已移除 {len(selected)} 个图层，保留物体和原动画。')
        active = c.scene.fw_picked
        if active is not None and active in selected and e.STATE not in active:
            c.scene.fw_picked = None
        e.redraw(c)
        return {'FINISHED'}


class FW_OT_MoveKey(bpy.types.Operator):
    bl_idname="fw.move_key";bl_label="移动通道关键帧";bl_options={'REGISTER','UNDO'}
    obj:StringProperty();path:StringProperty();src:FloatProperty();dest:FloatProperty()
    def execute(self,c):
        try:ok=key_change(e.find_layer(c.scene,self.obj),self.path,self.src,self.dest)
        except (ValueError,RuntimeError) as ex:self.report({'WARNING'},str(ex));return {'CANCELLED'}
        if ok:e.redraw(c)
        return {'FINISHED'} if ok else {'CANCELLED'}

class FW_OT_Editor(bpy.types.Operator):
    bl_idname="fw.editor";bl_label="织帧 · 图层时间轴";bl_description="AE 习惯的独立编辑视图；Esc 退出，工程中保留原生 NLA 显隐条"
    @classmethod
    def poll(cls,c):return c.area and c.area.type in {'NLA_EDITOR','DOPESHEET_EDITOR'}
    def invoke(self,c,event):
        self.arid=c.area.as_pointer();self.win=c.window
        if self.arid in LIVE:
            LIVE[self.arid].closed=True;c.area.tag_redraw();return {'CANCELLED'}
        self.area=c.area;self.reg=next((r for r in c.area.regions if r.type=='WINDOW'),None)
        if not self.reg:return {'CANCELLED'}
        self.sp=bpy.types.SpaceNLA if c.area.type=='NLA_EDITOR' else bpy.types.SpaceDopeSheetEditor
        self.area_type=c.area.type
        self.host_space=self.area.spaces.active
        self.old_lock=getattr(self.host_space,'show_locked_time',None)
        if self.old_lock is not None:self.area.spaces.active.show_locked_time=False
        self.old_channels=getattr(self.area.spaces.active,'show_region_channels',None)
        if self.old_channels is not None:self.area.spaces.active.show_region_channels=False
        self.draw_count=0;self.marked=set();self.drag=None;self.expanded=set();self.scroll=0;self.rows=[];self.notice="";self.closed=False
        self.split_pref=268.;self.hover=(-1,-1);self.hover_hint='';self.active_audio='';self.prop_filters={};self.px=1
        self.delete_focus=None;self.delete_marks={}
        su.install_state(self)
        ui.geometry(self,c)
        fit(self,c.scene,all_ranges(c.scene,self))
        self.pending_fit=(self.lo,self.hi);self.fit_retries=2
        from . import camera_tracks
        self.notice=camera_tracks.sync(c.scene,c)
        if c.scene.get(camera_tracks.TOKEN):c.scene.frame_set(c.scene.frame_current,subframe=c.scene.frame_subframe)
        self.handle=self.sp.draw_handler_add(draw,(self,),'WINDOW','POST_PIXEL')
        self.timer=c.window_manager.event_timer_add(.20,window=c.window)
        LIVE[self.arid]=self;c.window_manager.modal_handler_add(self);refresh(self);return {'RUNNING_MODAL'}
    def close(self,c):
        if getattr(self,'released',False):return
        self.released=True
        try:
            if self.old_channels is not None:self.host_space.show_region_channels=self.old_channels
            if self.old_lock is not None:self.host_space.show_locked_time=self.old_lock
        except (ReferenceError,AttributeError):pass
        try:self.sp.draw_handler_remove(self.handle,'WINDOW')
        except (ValueError,ReferenceError):pass
        try:c.window_manager.event_timer_remove(self.timer)
        except (ValueError,ReferenceError):pass
        LIVE.pop(self.arid,None)
        try:self.area.tag_redraw()
        except ReferenceError:pass
    def cancel(self,c):self.close(c)
    def modal(self,c,ev):
        try:
            if self.closed or not self.area or self.area.type!=self.area_type:
                self.close(c);return {'CANCELLED'}
        except ReferenceError:self.close(c);return {'CANCELLED'}
        if ev.type=='TIMER':
            if self.pending_fit and self.reg.width>2:
                lo,hi=self.pending_fit
                ui.geometry(self,c);apply_axis(self,c,lo,hi);refresh(self)
                self.fit_retries-=1
                if self.fit_retries<=0:self.pending_fit=None
            return {'PASS_THROUGH'}
        if getattr(self,'win',None):
            from . import outliner_drag
            routed=outliner_drag.route_from_timeline(self,c,ev)
            if routed is not None:return routed
        x=ev.mouse_x-self.reg.x;y=ev.mouse_y-self.reg.y
        if self.pending_fit and ev.type in {'LEFTMOUSE','MIDDLEMOUSE','WHEELUPMOUSE','WHEELDOWNMOUSE'}:self.pending_fit=None
        inside=(0<=x<self.reg.width and 0<=y<self.reg.height)
        if getattr(self,'flow_open',False) and ev.type=='ESC' and ev.value=='PRESS':
            self.flow_open=False;refresh(self);return {'RUNNING_MODAL'}
        if not inside and not self.drag:
            if ev.type=='MOUSEMOVE' and self.hover!=(-1,-1):
                self.hover=(-1,-1);self.hover_hint='';refresh(self)
            return {'PASS_THROUGH'}
        if hasattr(self,'flow_open') and su.handle_flow(self,c,ev,x,y):refresh(self);return {'RUNNING_MODAL'}
        if ev.type=='DEL':return _delete_timeline_selection(self,c,ev)
        if ev.type=='LEFTMOUSE' and ev.value=='DOUBLE_CLICK' and x<self.left:
            row=atrow(self,y)
            if row and row[0]=='OBJ' and pc.is_precomp(row[1]):
                su.switch(self,c,su.key(row[1]));return {'RUNNING_MODAL'}
        if ev.type=='MOUSEMOVE' and not self.drag and inside:
            prev=self.hover;self.hover=(x,y);self.hover_hint=''
            u=self.unit
            if abs(x-self.left)<=4*u and self.foot<y<self.height-25*u:self.hover_hint='拖动调整图层栏宽度'
            elif y>=self.height-25*u and x<self.left:
                self.hover_hint=next((tip for _,_,tip,bx in self.toolbar if abs(x-bx)<=9*u),'')
            elif self.foot<=y<self.height-self.top:
                row=atrow(self,y)
                if row:
                    typ,o,pr,dep=row
                    if x>=self.left:
                        self.hover_hint='拖关键帧；Shift 多选' if typ=='PROP' else '拖中间移动 · 拖两端修剪 · Shift 强制移动'
                    elif typ!='PROP':
                        if abs(x-self.left_controls['eye'])<8*u:self.hover_hint='静音 / 恢复音轨' if typ=='AUDIO' else '隐藏 / 显示这一图层（含渲染）'
                        elif abs(x-self.left_controls['lock'])<8*u:self.hover_hint='锁定 / 解锁图层编辑'
                        elif self.link_x is not None and abs(x-self.link_x)<9*u and typ=='OBJ':self.hover_hint='拖吸管到另一物体以设置父级'
                        elif x>ui.twist_x(self,dep)+17*u:self.hover_hint=('双击进入预合成 · '+o.name) if pc.is_precomp(o) else o.name
                    elif pr[0] in {'location',rot_path(o),'scale'} and abs(x-ui.prop_indent(self,dep))<8*u:
                        self.hover_hint='点计时表，在播放头添加或移除当前属性的关键帧'
            self.notice=''
            if prev!=self.hover:refresh(self)
            return {'PASS_THROUGH'}
        if not self.drag and inside and y<self.foot and ev.type in {'LEFTMOUSE','RIGHTMOUSE','MIDDLEMOUSE'}:
            return {'PASS_THROUGH'}
        if ev.type=='ESC' and ev.value=='PRESS':
            if self.drag:self.drag=None;refresh(self);return {'RUNNING_MODAL'}
            self.close(c);return {'FINISHED'}
        if ev.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
            sign=1 if ev.type=='WHEELUPMOUSE' else -1
            if ev.shift or x<self.left:self.scroll=max(0,self.scroll-sign*2)
            else:
                raw=frame_at(self,x);span=self.hi-self.lo
                fac=max(3,min(400000,span*(.8 if sign>0 else 1.25)))/span
                apply_axis(self,c,raw+(self.lo-raw)*fac,raw+(self.hi-raw)*fac)
            refresh(self);return {'RUNNING_MODAL'}
        if ev.type=='MIDDLEMOUSE':
            self.drag={'kind':'pan','x':x,'lo':self.lo,'hi':self.hi} if ev.value=='PRESS' else None
            return {'RUNNING_MODAL'}
        if ev.type=='MOUSEMOVE' and self.drag:
            d=self.drag;k=d['kind']
            if k=='split':
                self.split_pref=max(95,min(680,d['pref']+(x-d['x'])/self.unit))
                ui.geometry(self,c);apply_axis(self,c,d['lo'],d['hi'])
            elif k=='pan':
                off=(x-d['x'])/self.px;apply_axis(self,c,d['lo']-off,d['hi']-off)
            elif k=='head':sethead(c,frame_at(self,x))
            elif k=='link':d['mx']=x;d['my']=y
            elif k=='key':d['new']=d['t']+round((x-d['x'])/self.px)
            elif k in {'move','in','out'}:
                n=round((x-d['x'])/self.px)
                d['a2']=d['a']+n if k in {'move','in'} else d['a'];d['b2']=d['b']+n if k in {'move','out'} else d['b']
                short=min(b-a for a,b in d['spans'].values())
                if k=='in':d['a2']=min(d['a2'],d['a']+short)
                if k=='out':d['b2']=max(d['b2'],d['b']-short)
            refresh(self);return {'RUNNING_MODAL'}
        if ev.type=='RIGHTMOUSE' and ev.value=='PRESS':
            if self.drag:
                self.drag=None;refresh(self);return {'RUNNING_MODAL'}
            row=atrow(self,y)
            self.delete_focus=row[0] if row and row[0] in {'PROP','AUDIO'} else None
            if row and row[0] in {'OBJ','PROP'}:c.scene.fw_picked=row[1]
            bpy.ops.wm.call_menu(name='FW_MT_Timeline')
            return {'RUNNING_MODAL'}
        if ev.type=='LEFTMOUSE' and ev.value=='PRESS':
            u=self.unit
            self.delete_focus=None
            if abs(x-self.left)<=4*u and self.foot<y<self.height-25*u:
                self.drag={'kind':'split','x':x,'pref':self.split_pref,'lo':self.lo,'hi':self.hi}
            elif y>=self.height-self.top:
                if x<self.left:
                    action=next((act for act,_,_,bx in self.toolbar if abs(x-bx)<=9*u),None) if y>=self.height-25*u else None
                    if action=='add':
                        if su.active(self,c.scene):bpy.ops.fw.add_scope_object('INVOKE_DEFAULT')
                        else:bpy.ops.fw.add_layers()
                    elif su.active(self,c.scene) and x<=21*u and y<self.height-25*u:
                        su.switch(self,c,su.back(self,c.scene))
                    elif action=='fit':fit(self,c.scene,all_ranges(c.scene,self));apply_axis(self,c,self.lo,self.hi)
                    elif action=='menu':bpy.ops.wm.call_menu(name='FW_MT_Timeline')
                    elif action=='close':self.close(c);return {'FINISHED'}
                else:self.drag={'kind':'head'};sethead(c,frame_at(self,x))
            elif y>self.foot:
                row=atrow(self,y)
                if row:
                    typ,o,pr,dep=row
                    if typ in {'PROP','AUDIO'}:self.delete_focus=typ
                    if typ in {'OBJ','AUDIO'} and x<self.left:
                        state=next((name for name,bx in self.left_controls.items() if abs(x-bx)<8*u),None)
                        if state:
                            bpy.ops.fw.track_control(track=o.name,channel=typ,control=state)
                            refresh(self);return {'RUNNING_MODAL'}
                    if typ!='AUDIO':
                        c.scene.fw_picked=o;self.active_audio=''
                    else:self.active_audio=o.name
                    locked=ui.native_states(o,typ,e)[1] if typ!='PROP' else ui.native_states(o,'OBJ',e)[1]
                    if typ=='OBJ' and not ev.alt:
                        if x<self.left and ev.shift:
                            if o.name in self.marked:self.marked.discard(o.name)
                            else:self.marked.add(o.name)
                        elif o.name not in self.marked or (x<self.left and not ev.shift):self.marked={o.name}
                        if self.link_x is None or x>=self.left or abs(x-self.link_x)>=9*u:
                            _remember_delete_selection(self,c.scene,o)
                    if typ=='OBJ':
                        if x<self.left:
                            if ev.shift:pass
                            elif ev.alt or self.link_x is not None and abs(x-self.link_x)<9*u:
                                if not locked:self.drag={'kind':'link','obj':o.name,'x0':x,'y0':y,'mx':x,'my':y}
                            elif abs(x-ui.twist_x(self,dep))<9*u:
                                if o.name in self.expanded:self.expanded.discard(o.name)
                                else:self.expanded.add(o.name);self.prop_filters[o.name]='TRANSFORMS'
                            elif not ev.alt:
                                try:
                                    if o.visible_get(view_layer=c.view_layer):
                                        if not ev.shift:
                                            for other in c.selected_objects:
                                                if other!=o:other.select_set(False)
                                        o.select_set(o.name in self.marked);c.view_layer.objects.active=o
                                except (RuntimeError,ReferenceError):pass
                        elif not locked:
                            a,b=e.view(o);xa=x_at(self,a);xb=x_at(self,b+1)
                            if xa-4*u<=x<=xb+4*u:
                                # Where a very narrow strip offers no body, Shift forces a move.
                                k='move' if ev.shift else 'in' if abs(x-xa)<6*u and abs(x-xa)<=abs(x-xb) else 'out' if abs(x-xb)<6*u else 'move'
                                spans={ob.name:e.view(ob) for ob in su.scoped_layers(self,c.scene) if ob.name in self.marked};spans[o.name]=(a,b)
                                self.drag={'kind':k,'obj':o.name,'a':a,'b':b,'a2':a,'b2':b,'x':x,'spans':spans}
                    elif typ=='AUDIO' and x>=self.left and not locked:
                        a,b=range_of(self,o);xa=x_at(self,a);xb=x_at(self,b+1)
                        if xa-4*u<=x<=xb+4*u:
                            k='move' if ev.shift else 'in' if abs(x-xa)<6*u and abs(x-xa)<=abs(x-xb) else 'out' if abs(x-xb)<6*u else 'move'
                            self.drag={'kind':k,'obj':o.name,'a':a,'b':b,'a2':a,'b2':b,'x':x,'spans':{o.name:(a,b)},'audio':True}
                    elif typ=='PROP' and x<self.left and not locked:
                        if pr[0] in {'location',rot_path(o),'scale'} and abs(x-ui.prop_indent(self,dep))<8*u:
                            bpy.ops.fw.transform_row_key(obj=o.name,path=pr[0])
                    elif typ=='PROP' and x>self.left and not locked:
                        hits=[(abs(x_at(self,t)-x),t) for t,sel in frame_keys(row) if abs(x_at(self,t)-x)<7*u]
                        if hits:
                            t=min(hits)[1];bpy.ops.fw.key_pick(obj=o.name,frame=t,extend=ev.shift,path=pr[0])
                            self.drag={'kind':'key','obj':o.name,'path':pr[0],'t':t,'new':t,'x':x}
            refresh(self);return {'RUNNING_MODAL'}
        if ev.type=='LEFTMOUSE' and ev.value=='RELEASE':
            if self.drag:
                d=self.drag;self.drag=None;k=d['kind']
                try:
                    if k in {'move','in','out'} and (abs(d['a']-d['a2'])+abs(d['b']-d['b2']))>.001:
                        delta_a=d['a2']-d['a'];delta_b=d['b2']-d['b'];changes=[(nm,a+delta_a,b+delta_b) for nm,(a,b) in d['spans'].items()]
                        if d.get('audio',False):bpy.ops.fw.edit_audio(obj=d['obj'],start=int(d['a2']),end=int(d['b2']),kind=k)
                        else:bpy.ops.fw.batch_ranges(changes=json.dumps(changes),follow=c.scene.fw_follow and k=='move')
                    elif k=='key' and abs(d['t']-d['new'])>.001:bpy.ops.fw.move_key(obj=d['obj'],path=d['path'],src=d['t'],dest=d['new'])
                    elif k=='link':
                        row=atrow(self,y)
                        if inside and x<self.left and row and row[0]=='OBJ' and row[1].name!=d['obj']:
                            link_drop(c,d['obj'],row[1].name)
                except (RuntimeError,ValueError) as ex:self.notice=str(ex)
            refresh(self);return {'RUNNING_MODAL'}
        if ev.value=='PRESS':
            o=ops.pick(c)
            if ev.type=='HOME':fit(self,c.scene,all_ranges(c.scene,self));apply_axis(self,c,self.lo,self.hi)
            elif ev.type in {'LEFT_BRACKET','RIGHT_BRACKET'} and o:
                cmd='TRIM_' if ev.alt else 'TO_';cmd+='IN' if ev.type=='LEFT_BRACKET' else 'OUT'
                bpy.ops.fw.head(cmd=cmd)
            elif ev.type in {'P','R','S','U'} and o and not(ev.ctrl or ev.alt or ev.oskey):
                f={'P':'POS','R':'ROT','S':'SCA','U':'ALL'}[ev.type]
                current=self.prop_filters.get(o.name,'ALL')
                if o.name in self.expanded and current==f and (ev.type=='U' or not ev.shift):
                    self.expanded.remove(o.name)
                else:
                    self.expanded.add(o.name)
                    if ev.shift and o.name in self.prop_filters and current != f:f='TRANSFORMS'
                    self.prop_filters[o.name]=f
            elif ev.type in {'J','K'} and o:
                ts=ops.keytimes(o,self.prop_filters.get(o.name,c.scene.fw_filter));f=c.scene.frame_current_final
                cand=[t for t in ts if t<f-.001] if ev.type=='J' else [t for t in ts if t>f+.001]
                if cand:sethead(c,max(cand) if ev.type=='J' else min(cand))
            elif ev.type=='F9' and o:
                if not ui.native_states(o,'OBJ',e)[1]:bpy.ops.fw.ease_keys(kind='SMOOTH')
            elif ev.type in {'LEFT_ARROW','RIGHT_ARROW'} and not(ev.alt or ev.ctrl or ev.oskey):
                sethead(c,c.scene.frame_current+(-1 if ev.type=='LEFT_ARROW' else 1))
            elif ev.type in {'NUMPAD_PLUS','NUMPAD_MINUS','EQUAL','MINUS'} and not(ev.alt or ev.ctrl or ev.oskey):
                f=c.scene.frame_current_final;fac=.8 if ev.type in {'NUMPAD_PLUS','EQUAL'} else 1.25
                span=self.hi-self.lo
                if span>0:
                    fac=max(3,min(400000,span*fac))/span
                    apply_axis(self,c,f+(self.lo-f)*fac,f+(self.hi-f)*fac)
            elif ev.type=='G' and ev.shift and not(ev.alt or ev.ctrl):bpy.ops.fw.open_curve_editor('INVOKE_DEFAULT')
            else:return {'PASS_THROUGH'}
            refresh(self);return {'RUNNING_MODAL'}
        return {'PASS_THROUGH'}
def link_drop(c,source,target):
    from . import links
    return bpy.ops.fw.drop_parent(source=source,target=target)
@bpy.app.handlers.persistent
def before_load(_):
    teardown()
def setup():
    if before_load not in bpy.app.handlers.load_pre:bpy.app.handlers.load_pre.append(before_load)
def teardown():
    for obj in list(LIVE.values()):
        obj.closed=True
        try:obj.close(bpy.context)
        except Exception:pass
class FW_OT_Batch(bpy.types.Operator):
    bl_idname='fw.batch_ranges';bl_label='移动或裁剪所选图层';bl_options={'UNDO','INTERNAL'}
    changes:StringProperty();follow:BoolProperty()
    def execute(self,c):
        change=[]
        try:
            for name,a,b in json.loads(self.changes):
                o=e.find_layer(c.scene,name);r=e.pairs(o);e.limit(a,b);old=e.view(o)
                if self.follow:e.shift_plan(o,r)
                change.append((o,a,b,old))
        except (ValueError,RuntimeError,TypeError) as err:self.report({'WARNING'},str(err));return {'CANCELLED'}
        groups=[entry for entry in change if pc.is_precomp(entry[0])]
        if groups:
            if len(change)!=1:
                self.report({'WARNING'},'预合成和内层动画请一次移动一组，不与其他图层混合');return {'CANCELLED'}
            o,a,b,old=groups[0]
            move=abs((b-a)-(old[1]-old[0]))<.001 and abs(a-old[0])>.001
            try:pc.edit(c.scene,o,a,b,move=move)
            except (ValueError,RuntimeError,TypeError) as err:
                self.report({'WARNING'},str(err));return {'CANCELLED'}
            e.redraw(c);return {'FINISHED'}
        done=[]
        try:
            for o,a,b,old in change:e.edit(o,a,b,self.follow);done.append((o,old))
        except (ValueError,RuntimeError,TypeError) as err:
            for ob,old in reversed(done):e.edit(ob,*old,self.follow)
            self.report({'WARNING'},str(err));return {'CANCELLED'}
        notes=[]
        if self.follow:
            from . import extras_media as media
            for o,a,b,old in change:
                if abs((b-a)-(old[1]-old[0]))<.001:
                    moved,why=media.shift_movie_with_layer(o,a-old[0])
                    if why:notes.append(why)
        if notes:self.report({'WARNING'},notes[0])
        e.redraw(c);return {'FINISHED'}
class FW_OT_DropParent(bpy.types.Operator):
    bl_idname='fw.drop_parent';bl_label='拖拽关联父级';bl_options={'UNDO','INTERNAL'}
    source:StringProperty();target:StringProperty()
    def execute(self,c):
        from . import links
        try:links.parent_keep_world(c,c.scene.objects.get(self.source),c.scene.objects.get(self.target))
        except links.LinkError as err:self.report({'WARNING'},str(err));return {'CANCELLED'}
        e.redraw(c)
        return {'FINISHED'}
class FW_OT_TransformRowKey(bpy.types.Operator):
    bl_idname='fw.transform_row_key';bl_label='切换当前帧的变换关键帧';bl_options={'UNDO','INTERNAL'}
    obj:StringProperty();path:StringProperty()
    def execute(self,c):
        o=e.find_layer(c.scene,self.obj)
        try:
            e.common(o)
            if self.path not in {'location',rot_path(o),'scale'}:raise e.Guard('这里只能给基础变换打帧')
            if ui.native_states(o,'OBJ',e)[1]:raise e.Guard('图层已锁定')
            ad=o.animation_data;frame=c.scene.frame_current_final
            if any(fc.data_path==self.path for fc in ad.drivers):raise e.Guard('属性由驱动器控制')
            for track in ad.nla_tracks:
                for st in track.strips:
                    if st.type!='CLIP' or any(fc.data_path==self.path for fc in e.allcurves(st.action,st.action_slot)):
                        raise e.Guard('属性由其他 NLA 动画控制')
            curves=[fc for fc in e.editable_action_curves(o,None) if fc.data_path==self.path]
            if any(fc.lock or fc.mute or fc.modifiers or len(fc.sampled_points) for fc in curves):
                raise e.Guard('至少一个分量有锁、静音、取样或修改器')
            hits=[(fc,k) for fc in curves for k in fc.keyframe_points if abs(k.co.x-frame)<.001]
            if hits:
                for fc,k in hits:fc.keyframe_points.remove(k,fast=True)
                for fc in curves:fc.update()
            elif not o.keyframe_insert(data_path=self.path,frame=frame,group='Object Transforms'):
                raise e.Guard('Blender 拒绝打帧')
            e.redraw(c)
        except (ValueError,RuntimeError,AttributeError) as ex:
            self.report({'WARNING'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}
class FW_OT_TrackControl(bpy.types.Operator):
    bl_idname='fw.track_control';bl_label='切换图层控件';bl_options={'UNDO','INTERNAL'}
    track:StringProperty();channel:StringProperty();control:StringProperty()
    def execute(self,c):
        try:
            if self.channel=='AUDIO':
                from . import audio_rows
                strip=next((st for st in audio_rows.list_rows(c.scene) if st.name==self.track),None)
                if not strip:raise e.Guard('没有可编辑的音频层')
                if self.control=='eye':strip.mute=not strip.mute
                elif self.control=='lock':strip.lock=not strip.lock
                else:return {'CANCELLED'}
            elif self.channel=='OBJ':
                o=e.find_layer(c.scene,self.track);e.common(o)
                roles=e.roles(o)
                if e.STATE not in o or set(roles)!={'anchor','window'} or any(len(t.strips)!=1 for t,_ in roles.values()):
                    raise e.Guard('该对象的织帧轨道已在 NLA 中被改动')
                track,strip=roles['window']
                if self.control=='eye':
                    if roles['anchor'][0].mute or roles['anchor'][1].mute or strip.mute:raise e.Guard('请先恢复在 NLA 中手动静音的显隐轨')
                    track.mute=not track.mute
                elif self.control=='lock':track.lock=not track.lock
                else:return {'CANCELLED'}
                o.update_tag()
            else:return {'CANCELLED'}
        except (ValueError,RuntimeError,AttributeError) as ex:
            self.report({'WARNING'},str(ex));return {'CANCELLED'}
        e.redraw(c);return {'FINISHED'}
class FW_MT_Timeline(bpy.types.Menu):
    bl_label='织帧时间轴'
    def draw(self,c):
        l=self.layout
        l.operator('fw.add_layers',text='添加所选物体',icon='ADD')
        l.operator('fw.import_visual',text='导入图片 / 视频',icon='IMAGE_DATA')
        l.operator('fw.import_audio',text='导入音频',icon='SOUND')
        l.operator('fw.refresh_cameras',text='刷新自动机位',icon='CAMERA_DATA')
        l.operator('fw.pack_collection',text='集合 → 预合成',icon='OUTLINER_COLLECTION')
        l.separator()
        l.operator('fw.open_curve_editor',text='速度 / 数值曲线',icon='GRAPH')
        l.prop(c.scene,'fw_follow',text='移动时带上关键帧')
        l.prop(c.space_data,'show_seconds',text='标尺显示秒')
        l.separator()
        l.operator('fw.editor',text='返回 Blender 时间轴',icon='NLA')
CLASSES=[FW_OT_MoveKey,FW_OT_Batch,FW_OT_DetachTimelineLayers,FW_OT_DropParent,FW_OT_TransformRowKey,FW_OT_TrackControl,FW_MT_Timeline,FW_OT_Editor]

