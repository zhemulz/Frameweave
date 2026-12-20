# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit Alt+drag from a selected Outliner object to a Frameweave time ruler.

Native Blender drag payloads are not exposed via RNA. This separate gesture
takes a checked Outliner object selection and leaves unmodified drags alone.
"""
import json
import math

import bpy
from bpy.props import IntProperty, StringProperty
from bpy.app.handlers import persistent
import gpu
from gpu_extras.batch import batch_for_shader

from . import engine as e, editor

CLASSES=[]
_ACTIVE={}


def _is_live(win,s):
    return (not s.closed and s.win==win and s.area in list(win.screen.areas)
            and s.area.type==s.area_type and not getattr(s,'scope_key',0)
            and not getattr(s,'flow_open',False))


def _targets(win):
    if win is None:
        return []
    return [s for s in list(editor.LIVE.values()) if _is_live(win,s)]


def target_at(win,x,y):
    for s in _targets(win):
        dx,dy=x-s.reg.x,y-s.reg.y
        if (s.drag is None and s.left <= dx < s.reg.width
                and s.foot <= dy < min(s.reg.height,s.height-24*s.unit)
                and s.px > 0):
            frame=math.floor(editor.frame_at(s,dx)+.5)
            if -1048500<=frame<=1048500:
                return s,int(frame)
    return None


def _ids(ctx):
    return tuple(dict.fromkeys(getattr(ctx,'selected_ids',()) or ()))


def _selected_source(ctx,px,py):
    ids = _ids(ctx)
    if not ids or any(not isinstance(o,bpy.types.Object) for o in ids):
        return ()
    reg=ctx.region
    x=px-reg.x
    y=py-reg.y
    if not (0<=x<reg.width and 2<=y<reg.height-2):
        return ()
    original=set(ids)
    layer=ctx.view_layer
    native=list(layer.objects)
    scene_selection={o for o in native if o.select_get(view_layer=layer)}
    active_obj=layer.objects.active
    active_collection=layer.active_layer_collection
    # The native box operator can identify a row by reversible subtraction.
    # Restrict to rows already in the user's selection. Restore the exact
    # native selection before returning, even on rejected probe.
    options=dict(xmin=x,xmax=x+1,ymin=y-1,ymax=y+1, wait_for_input=False)
    removed=set()
    try:
        result=bpy.ops.outliner.select_box('EXEC_DEFAULT',False,mode='SUB',**options)
        removed=original-set(_ids(ctx))
        if removed:
            bpy.ops.outliner.select_box('EXEC_DEFAULT',False,mode='ADD',**options)
        restored=set(_ids(ctx))
        if result!={'FINISHED'} or len(removed)!=1 or restored!=original:
            return ()
    except (ValueError,RuntimeError,TypeError):
        if removed:
            try:
                bpy.ops.outliner.select_box('EXEC_DEFAULT',False,mode='ADD',**options)
            except (ValueError,RuntimeError,TypeError):
                pass
        return ()
    finally:
        # In particular, a selected object suppressed by the Outliner's filter
        # won't be in selected_ids. Preserve the actual native selection/active IDs.
        for o in native:
            previous=o in scene_selection
            if o.select_get(view_layer=layer)!=previous:
                o.select_set(previous,view_layer=layer)
        if layer.objects.active!=active_obj:
            layer.objects.active=active_obj
        if active_collection and layer.active_layer_collection!=active_collection:
            layer.active_layer_collection=active_collection
    first=next(iter(removed))
    scene=ctx.scene
    return tuple(o for o in (first,*(o for o in ids if o!=first))
                 if scene.objects.get(o.name)==o)


def add_drop(scene, objects, frame):
    end=frame+int(scene.fw_length)-1
    e.limit(frame,end)
    valid,rejected=[],[]
    for o in tuple(dict.fromkeys(objects)):
        if scene.objects.get(o.name)!=o:
            rejected.append((o.name,"对象不在主合成"))
            continue
        try:
            e.check_new(o)
        except (RuntimeError,ValueError,TypeError) as exc:
            rejected.append((o.name,str(exc)))
        else:
            valid.append(o)
    had_ad={o:o.animation_data is not None for o in valid}
    done=[]
    try:
        for o in valid:
            e.create(o,frame,end)
            done.append(o)
    except (RuntimeError,ValueError,TypeError) as exc:
        for o in reversed(done):
            e.detach(o)
        for o in valid:
            if not had_ad[o] and o.animation_data:
                ad=o.animation_data
                if not ad.action and not len(ad.drivers) and not len(ad.nla_tracks):
                    o.animation_data_clear()
        if isinstance(exc,e.Guard):
            raise
        raise e.Guard(f"没有创建图层：{exc}") from exc
    return done,rejected


def marker(op):
    s=op.target
    c=bpy.context
    if (not s or op.closed or not c.area or not c.region or c.region.type!='WINDOW'
            or s.area!=c.area or s.reg!=c.region):
        return
    x=editor.x_at(s,op.frame)
    if x<s.left or x>s.reg.width:
        return
    color=tuple(c.preferences.themes[0].user_interface.wcol_tool.inner_sel)
    shader=gpu.shader.from_builtin('UNIFORM_COLOR')
    shader.bind()
    shader.uniform_float('color',color)
    batch_for_shader(shader,'LINES',{'pos':[(x,s.foot),(x,s.height-26*s.unit)]}).draw(shader)


class FW_OT_OutlinerDropCommit(bpy.types.Operator):
    bl_idname='fw.outliner_drop_commit'
    bl_label='从大纲拖入织帧图层'
    bl_options={'UNDO','INTERNAL'}
    ids: StringProperty(options={'HIDDEN','SKIP_SAVE'})
    frame: IntProperty(options={'HIDDEN','SKIP_SAVE'})

    def execute(self,ctx):
        try:
            raw=json.loads(self.ids)
            if not isinstance(raw,list) or not 0<len(raw)<=10000:
                raise e.Guard('没有可加入的对象')
            objects=[]
            for name,uid in raw:
                o=ctx.scene.objects.get(name)
                if o is None or o.session_uid!=uid:
                    raise e.Guard('拖动期间有对象被移除或改名，没有创建图层')
                objects.append(o)
            made,skipped=add_drop(ctx.scene,objects,self.frame)
        except (ValueError,RuntimeError,TypeError,ReferenceError) as exc:
            self.report({'WARNING'},str(exc))
            return {'CANCELLED'}
        if not made:
            details=skipped[0][1] if skipped else '没有可加入的对象'
            self.report({'WARNING'},details)
            return {'CANCELLED'}
        ctx.scene.fw_picked=made[0]
        e.redraw(ctx)
        msg=f'第 {self.frame} 帧添加 {len(made)} 个图层'
        if skipped:
            msg+=f'；跳过 {len(skipped)} 个（{skipped[0][1]}）'
        self.report({'INFO'},msg)
        return {'FINISHED'}


class Drag:
    def __init__(self,driver,win,scene,objects,x,y):
        self.driver=driver
        self.win=win
        self.wid=win.as_pointer()
        self.scene=scene
        self.payload=[(o.name,int(o.session_uid)) for o in objects]
        self.press=(x,y)
        self.moved=False
        self.target=None
        self.frame=0
        self.closed=False
        self.handles=[]
        if not bpy.app.background:
            try:
                for cls in (bpy.types.SpaceDopeSheetEditor,bpy.types.SpaceNLA):
                    h=cls.draw_handler_add(marker,(self,),'WINDOW','POST_PIXEL')
                    self.handles.append((cls,h))
            except (ValueError,RuntimeError):
                self.close()
                raise
        _ACTIVE[self.wid]=self
        if not bpy.app.background and not bpy.app.timers.is_registered(_reap):
            bpy.app.timers.register(_reap,first_interval=.8)

    def close(self):
        if self.closed:
            return
        self.closed=True
        _ACTIVE.pop(self.wid,None)
        for cls,h in self.handles:
            try:
                cls.draw_handler_remove(h,'WINDOW')
            except (ValueError,ReferenceError,RuntimeError):
                pass
        if self.target:
            try:
                self.target.area.tag_redraw()
            except ReferenceError:
                pass

    def event(self,ctx,event):
        if (ctx.scene!=self.scene or not _is_live(self.win,self.driver)
                or event.type=='WINDOW_DEACTIVATE'):
            self.close()
            return None
        if event.type in {'ESC','RIGHTMOUSE'} and event.value=='PRESS':
            self.close()
            return {'RUNNING_MODAL'}
        if event.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE'}:
            self.moved |= max(abs(event.mouse_x-self.press[0]),abs(event.mouse_y-self.press[1]))>=6
            result=target_at(self.win,event.mouse_x,event.mouse_y) if self.moved else None
            prev=self.target
            if result:
                self.target,self.frame=result
            else:
                self.target=None
            if prev:
                prev.area.tag_redraw()
            if self.target and self.target!=prev:
                self.target.area.tag_redraw()
            return {'RUNNING_MODAL'}
        if event.type=='LEFTMOUSE' and event.value=='RELEASE':
            result=target_at(self.win,event.mouse_x,event.mouse_y) if self.moved else None
            self.close()
            if result:
                s,frame=result
                bpy.ops.fw.outliner_drop_commit('EXEC_DEFAULT',True,
                           ids=json.dumps(self.payload),frame=frame)
                s.area.tag_redraw()
            return {'RUNNING_MODAL'}
        # Do not allow an unrelated action, e.g. Delete, during this gesture.
        return {'RUNNING_MODAL'}


def _outliner_at(win,x,y):
    for area in win.screen.areas:
        if area.type!='OUTLINER':
            continue
        for reg in area.regions:
            if (reg.type=='WINDOW' and reg.x<=x<reg.x+reg.width
                    and reg.y<=y<reg.y+reg.height):
                return area,reg
    return None


def route_from_timeline(s,ctx,event):
    """Observe the real pre-inside timeline modal event without a new keymap."""
    win=ctx.window
    if not win:
        return None
    current=_ACTIVE.get(win.as_pointer())
    if current is not None:
        if current.driver!=s:
            return None
        return current.event(ctx,event)
    if (event.type!='LEFTMOUSE' or event.value!='PRESS' or not event.alt
            or event.shift or event.ctrl or event.oskey
            or getattr(s,'drag',None) is not None or not _is_live(win,s)):
        return None
    x,y=event.mouse_x,event.mouse_y
    hit=_outliner_at(win,x,y)
    if hit is None:
        return None
    try:
        with ctx.temp_override(window=win,area=hit[0],region=hit[1]):
            if (ctx.mode!='OBJECT' or ctx.space_data.display_mode not in {'VIEW_LAYER','SCENES'}):
                return None
            objects=_selected_source(ctx,x,y)
        if not objects:
            return None
        Drag(s,win,ctx.scene,objects,x,y)
        return {'RUNNING_MODAL'}
    except (ValueError,TypeError,RuntimeError,ReferenceError):
        return None


def _reap():
    for d in list(_ACTIVE.values()):
        try:
            alive=_is_live(d.win,d.driver)
        except ReferenceError:
            alive=False
        if not alive:
            d.close()
    return .8 if _ACTIVE else None


@persistent
def _before_load(_):
    for s in list(_ACTIVE.values()):
        s.close()


def setup():
    if _before_load not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_before_load)


def teardown():
    _before_load(None)
    if bpy.app.timers.is_registered(_reap):
        bpy.app.timers.unregister(_reap)
    if _before_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_before_load)


CLASSES=[FW_OT_OutlinerDropCommit]

