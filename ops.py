# SPDX-License-Identifier: GPL-3.0-or-later
import bpy, math, bisect
from bpy.props import IntProperty,FloatProperty,StringProperty,EnumProperty,BoolProperty,PointerProperty
from . import engine as e

def pick(c):
    o=c.scene.fw_picked
    return o if o and e.find_layer(c.scene,o.name)==o and e.view(o) else None

def selected_only(c):
    return [o for o in c.selected_objects if o and o.name in c.scene.objects]

class FW_OT_Add(bpy.types.Operator):
    bl_idname="fw.add_layers"; bl_label="所选物体 → 图层"; bl_options={'REGISTER','UNDO'}
    def execute(self,c):
        objs=selected_only(c); a=c.scene.frame_current; b=a+c.scene.fw_length-1
        made=[];skip=[]
        for o in objs:
            try:e.create(o,a,b);made.append(o)
            except (RuntimeError,ValueError,TypeError) as err:skip.append(o.name+"："+str(err))
        note=''
        if made:c.scene.fw_picked=made[0];note=e.redraw(c)
        msg="新增 %d 层"%len(made)
        if note:msg+='；'+note
        if skip:msg+="；已跳过 "+skip[0]+(" 等 %d 个"%len(skip) if len(skip)>1 else "")
        self.report({'INFO'} if made else {'WARNING'},msg if objs else "先在视口或大纲里选择物体")
        return {'FINISHED'} if made else {'CANCELLED'}

class FW_OT_Remove(bpy.types.Operator):
    bl_idname="fw.remove_layer"; bl_label="移出织帧（保留物体）";bl_options={'REGISTER','UNDO'}
    @classmethod
    def poll(cls,c):return pick(c) is not None
    def execute(self,c):
        try:e.detach(pick(c));c.scene.fw_picked=None;e.redraw(c)
        except (ValueError,RuntimeError) as ex:self.report({'WARNING'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}

def edit_times(c,o,a,b,follow):
    from . import precomp as pc
    old=e.view(o) if o else None
    if o and pc.is_precomp(o):
        move=old is not None and abs((b-a)-(old[1]-old[0]))<.001 and abs(a-old[0])>.001
        return pc.edit(c.scene,o,a,b,move=move)
    return e.edit(o,a,b,follow)

class FW_OT_Edit(bpy.types.Operator):
    bl_idname="fw.edit_range";bl_label="编辑图层区间";bl_options={'REGISTER','UNDO'}
    obj:StringProperty(); start:FloatProperty();end:FloatProperty();follow:BoolProperty()
    def execute(self,c):
        o=e.find_layer(c.scene,self.obj)
        try:
            old=e.view(o) if o else None
            edit_times(c,o,self.start,self.end,self.follow);c.scene.fw_picked=o
            if self.follow and old and abs((self.end-self.start)-(old[1]-old[0]))<.001:
                from .extras_media import shift_movie_with_layer
                _,why=shift_movie_with_layer(o,self.start-old[0])
                if why:self.report({'WARNING'},why)
            e.redraw(c)
        except (ValueError,RuntimeError,TypeError) as ex:self.report({'WARNING'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}

CMDS=[('TRIM_IN','裁入点',''),('TRIM_OUT','裁出点',''),('TO_IN','入点移到此帧',''),('TO_OUT','出点移到此帧',''),('LEFT','向左 1 帧',''),('RIGHT','向右 1 帧','')]
class FW_OT_Head(bpy.types.Operator):
    bl_idname="fw.head";bl_label="对齐播放头";bl_options={'REGISTER','UNDO'}
    cmd:EnumProperty(items=CMDS)
    @classmethod
    def poll(cls,c):return pick(c) is not None
    def execute(self,c):
        o=pick(c);a,b=e.view(o);p=c.scene.frame_current;d=b-a;v=self.cmd
        ab={'TRIM_IN':(p,b),'TRIM_OUT':(a,p),'TO_IN':(p,p+d),'TO_OUT':(p-d,p),'LEFT':(a-1,b-1),'RIGHT':(a+1,b+1)}[v]
        try:
            follow=c.scene.fw_follow and v not in {'TRIM_IN','TRIM_OUT'}
            edit_times(c,o,*ab,follow)
            if follow:
                from .extras_media import shift_movie_with_layer
                _,why=shift_movie_with_layer(o,ab[0]-a)
                if why:self.report({'WARNING'},why)
            e.redraw(c)
        except (ValueError,RuntimeError) as ex:self.report({'WARNING'},str(ex));return {'CANCELLED'}
        return {'FINISHED'}

def filtered(o,filt):
    ad=o.animation_data if o else None
    if not ad:return []
    cc=list(e.allcurves(ad.action,ad.action_slot))
    if filt=='ALL':return cc
    paths={'POS':('location','delta_location'),'ROT':('rotation_euler','rotation_quaternion','rotation_axis_angle','delta_rotation_euler','delta_rotation_quaternion'),'SCA':('scale','delta_scale')}[filt]
    return [c for c in cc if c.data_path.rsplit('.',1)[-1] in paths]

def keytimes(o,f):
    return sorted(set(float(k.co.x) for c in filtered(o,f) for k in c.keyframe_points))

class FW_OT_Ease(bpy.types.Operator):
    bl_idname="fw.ease_keys";bl_label="设置所选关键帧缓动";bl_options={'REGISTER','UNDO'}
    kind:EnumProperty(items=[('LINEAR','线性',''),('SMOOTH','平滑缓入缓出',''),('IN','缓入',''),('OUT','缓出',''),('CONSTANT','保持','')])
    def execute(self,c):
        o=pick(c) or c.active_object
        if not o:self.report({'WARNING'},"先选图层");return {'CANCELLED'}
        try:e.common(o);e.editable_action_curves(o,None) if o.animation_data else None
        except ValueError as ex:self.report({'WARNING'},str(ex));return {'CANCELLED'}
        n=0
        for fc in filtered(o,c.scene.fw_filter):
            if fc.lock or fc.mute: continue
            for k in fc.keyframe_points:
                if not k.select_control_point:continue
                kind=self.kind
                if kind in {'LINEAR','CONSTANT'}:k.interpolation=kind
                elif kind=='SMOOTH':
                    k.interpolation='BEZIER'; k.handle_left_type='AUTO_CLAMPED';k.handle_right_type='AUTO_CLAMPED'
                else:
                    k.interpolation='SINE';k.easing='EASE_IN' if kind=='IN' else 'EASE_OUT'
                n+=1
            fc.update()
        self.report({'INFO'} if n else {'WARNING'},"已更新 %d 个关键帧"%n if n else "先在曲线编辑器选关键帧，或在织帧内点击菱形")
        if n:e.redraw(c)
        return {'FINISHED'} if n else {'CANCELLED'}

class FW_OT_Graph(bpy.types.Operator):
    bl_idname="fw.graph";bl_label="原生数值曲线编辑器"
    def execute(self,c):
        return bpy.ops.fw.open_curve_editor()

class FW_OT_KeyPick(bpy.types.Operator):
    bl_idname="fw.key_pick";bl_label="选择同帧关键帧";bl_options={'UNDO','INTERNAL'}
    obj:StringProperty();frame:FloatProperty();extend:BoolProperty();path:StringProperty()
    def execute(self,c):
        o=e.find_layer(c.scene,self.obj)
        if not o:return {'CANCELLED'}
        curves=[(fc.data_path,fc) for fc in filtered(o,c.scene.fw_filter)]
        from .editor import material_props
        curves.extend((path,fc) for _,path,cc in material_props(o) for fc in cc)
        for path,fc in curves:
            for k in fc.keyframe_points:
                hit=abs(k.co.x-self.frame)<.01 and (not self.path or path==self.path)
                if hit or not self.extend:k.select_control_point=hit;k.select_left_handle=hit;k.select_right_handle=hit
        c.scene.fw_picked=o
        return {'FINISHED'}

CLASSES=[FW_OT_Add,FW_OT_Remove,FW_OT_Edit,FW_OT_Head,FW_OT_Ease,FW_OT_Graph,FW_OT_KeyPick]

