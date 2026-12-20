# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {"name":"Frameweave · 织帧时间轴","author":"Frameweave Project","version":(1,3,0),"blender":(4,5,0),"location":"Timeline, Dope Sheet and NLA headers | N-panel: 织帧","description":"以图层方式编排物体的出入点、关键帧和运动","category":"Animation"}
import bpy
from bpy.props import PointerProperty,IntProperty,BoolProperty,EnumProperty
from . import engine,ops,editor
from importlib import import_module
extras=[]
for name in ('curves','extras_media','links','audio_rows','camera_tracks','scope_ui','outliner_drag'):
    try: extras.append(import_module('.'+name,__package__))
    except ModuleNotFoundError as ex:
        if ex.name!=__package__+'.'+name: raise
def render_controls(l,c):
    row=l.row(align=True);row.operator('fw.editor',text="打开 / 关闭图层时间轴",icon='NLA')
    row=l.row(align=True);row.operator('fw.add_layers',text='添加所选物体',icon='ADD')
    row.prop(c.scene,'fw_length',text='长度')
    l.prop_search(c.scene,'fw_picked',c.scene,'objects',text='当前层')
    l.operator('fw.refresh_cameras',text='刷新自动机位',icon='CAMERA_DATA')
    l.operator('fw.pack_collection',text='集合 → 预合成',icon='OUTLINER_COLLECTION')
    from . import camera_tracks
    note=camera_tracks.status(c.scene)
    if note:l.label(text=note,icon='ERROR')
    o=ops.pick(c)
    if o:
        a,b=engine.view(o);l.label(text="%s  |  %g – %g 帧"%(o.name,a,b))
        l.prop(c.scene,'fw_follow')
        row=l.row(align=True)
        for cmd,txt in [('TRIM_IN','播放头裁入'),('TRIM_OUT','播放头裁出')]:row.operator('fw.head',text=txt).cmd=cmd
        row=l.row(align=True)
        for cmd,txt in [('TO_IN','入点对齐'),('TO_OUT','出点对齐')]:row.operator('fw.head',text=txt).cmd=cmd
        row=l.row(align=True)
        for cmd,txt in [('LEFT','左移 1 帧'),('RIGHT','右移 1 帧')]:row.operator('fw.head',text=txt).cmd=cmd
        row=l.row(align=True);row.operator('fw.remove_layer',text='移出织帧（保留物体）',icon='REMOVE')
def more(l,c):
    l.prop(c.scene,'fw_filter');r=l.row(align=True)
    for val,txt in [('LINEAR','线性'),('SMOOTH','平滑'),('CONSTANT','保持')]:r.operator('fw.ease_keys',text=txt).kind=val
    r=l.row(align=True)
    for val,txt in [('IN','缓入'),('OUT','缓出')]:r.operator('fw.ease_keys',text=txt).kind=val
    for m in extras:
        fn=getattr(m,'draw_ui',None) or getattr(m,'draw_controls',None)
        if fn:fn(l.box(),c)
class FW_PT_Dope(bpy.types.Panel):
    bl_label="织帧 · 图层时间轴";bl_idname="FW_PT_Dope";bl_space_type="DOPESHEET_EDITOR";bl_region_type="UI";bl_category="织帧"
    def draw(self,c):render_controls(self.layout,c);more(self.layout,c)
class FW_PT_Nla(bpy.types.Panel):
    bl_label="织帧 · 图层时间轴";bl_idname="FW_PT_Nla";bl_space_type="NLA_EDITOR";bl_region_type="UI";bl_category="织帧"
    def draw(self,c):render_controls(self.layout,c);more(self.layout,c)
class FW_PT_Viewport(bpy.types.Panel):
    bl_label="织帧";bl_idname="FW_PT_Viewport";bl_space_type="VIEW_3D";bl_region_type="UI";bl_category="织帧"
    def draw(self,c):
        l=self.layout;l.label(text="从时间轴 / 摄影表顶栏进入织帧")
        row=l.row(align=True);row.operator('fw.add_layers',text='所选物体 → 图层');row.prop(c.scene,'fw_length',text='帧数')
        for m in extras:
            fn=getattr(m,'draw_ui',None) or getattr(m,'draw_controls',None)
            if fn:fn(l.box(),c)
def header(self,c):self.layout.operator('fw.editor',text='织帧',icon='NLA',depress=c.area.as_pointer() in editor.LIVE)
def headers():return [bpy.types.DOPESHEET_HT_header,bpy.types.NLA_HT_header]
def allclasses():return ops.CLASSES+editor.CLASSES+[cls for m in extras for cls in m.CLASSES]+[FW_PT_Dope,FW_PT_Nla,FW_PT_Viewport]
def register():
    for k in allclasses():bpy.utils.register_class(k)
    bpy.types.Scene.fw_picked=PointerProperty(type=bpy.types.Object,name='当前层')
    bpy.types.Scene.fw_length=IntProperty(name="默认时长",default=24,min=1,max=100000)
    bpy.types.Scene.fw_follow=BoolProperty(name="平移时跟随对象关键帧",default=True,description="移动图层时同步当前物体独占 Action 的关键帧；关闭则只移动显隐范围")
    bpy.types.Scene.fw_filter=EnumProperty(name="通道",items=[('ALL','全部',''),('POS','位置',''),('ROT','旋转',''),('SCA','缩放','')],default='ALL')
    for m in extras:
        if hasattr(m,'setup'):m.setup()
    for h in headers():h.append(header)
    editor.setup()
def unregister():
    for h in headers():h.remove(header)
    editor.teardown()
    if editor.before_load in bpy.app.handlers.load_pre:bpy.app.handlers.load_pre.remove(editor.before_load)
    for m in reversed(extras):
        if hasattr(m,'teardown'):m.teardown()
    for p in ('fw_picked','fw_length','fw_follow','fw_filter'):delattr(bpy.types.Scene,p)
    for k in reversed(allclasses()):bpy.utils.unregister_class(k)


