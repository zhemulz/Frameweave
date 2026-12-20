# SPDX-License-Identifier: GPL-3.0-or-later
"""Independent per-composition navigation for the Frameweave timeline."""
import bpy
from bpy.props import StringProperty
from . import precomp as pc
from . import precomp_flow as flow
from . import engine as e
from . import ops
ROOT=0

def key(o):
    return int(o.session_uid) if o is not None else ROOT
def label(o,sc):
    col=pc.source(o) if o is not None else None
    return col.name if col is not None else sc.name
def children(sc,o):
    return [v for v in pc.scope_objects(sc,o) if pc.is_precomp(v)]
def tree(sc):
    out={ROOT:(None,None)}
    def visit(parent):
        for o in children(sc,parent):
            k=key(o)
            if k in out:continue
            out[k]=(o,key(parent))
            visit(o)
    visit(None)
    return out
def active(s,sc):
    k=getattr(s,'scope_key',ROOT)
    return tree(sc).get(k,(None,None))[0] if k else None
def resolve(s,sc,target):
    return tree(sc).get(target)
def back(s,sc):
    row=resolve(s,sc,getattr(s,'scope_key',ROOT))
    return row[1] if row and row[1]!=None else ROOT
def local(s,sc,f):
    return pc.to_local(active(s,sc),f) if getattr(s,'scope_key',ROOT) else f
def scoped_layers(s,sc):
    o=active(s,sc)
    return e.order_layers([x for x in pc.scope_objects(sc,o) if e.STATE in x and e.view(x)]) if o else e.layer_order(sc)
def scope_baseline(s,sc):
    o=active(s,sc)
    if o is None:return (float(sc.frame_start),float(sc.frame_end))
    origin=pc.to_scene(o,1)
    frames=[f for x in scoped_layers(s,sc) for f in e.view(x)]
    length=max(1,pc.duration(o))
    return min([origin]+frames),max([origin+length-1]+frames)
def install_state(s):
    s.scope_key=ROOT;s.scope_views={}
    s.flow_open=False;s.flow_hover=(-1,-1);s.flow_key=None;s.flow_pages=(0,0)

def switch(s,c,target):
    from . import editor as ed
    sc=c.scene; model=tree(sc)
    if target not in model:return False
    old=getattr(s,'scope_key',ROOT)
    if old==target:
        s.flow_open=False;ed.refresh(s);return True
    here=model.get(old,(None,None))[0]
    there=model[target][0]
    s.scope_views[old]={
        'lo':pc.to_local(here,s.lo),'hi':pc.to_local(here,s.hi),
        'frame':pc.to_local(here,sc.frame_current_final),
        'expanded':set(s.expanded),'filters':dict(s.prop_filters),'scroll':s.scroll,
        'picked':key(ops.pick(c)),
    }
    s.scope_key=target; s.flow_open=False;s.drag=None;s.pending_fit=None
    s.marked=set();s.active_audio=''
    if hasattr(s,'delete_marks'):s.delete_marks={}
    if hasattr(s,'delete_focus'):s.delete_focus=False
    v=s.scope_views.get(target)
    if v:
        s.expanded=set(v['expanded']);s.prop_filters=dict(v['filters']);s.scroll=v['scroll']
        picked=next((x for x in scoped_layers(s,sc) if key(x)==v['picked']),None)
        c.scene.fw_picked=picked
        ed.apply_axis(s,c,pc.to_scene(there,v['lo']),pc.to_scene(there,v['hi']))
        ed.sethead(c,pc.to_scene(there,v['frame']))
    else:
        s.expanded=set();s.prop_filters={};s.scroll=0;c.scene.fw_picked=None
        ed.fit(s,sc,[])
        ed.apply_axis(s,c,s.lo,s.hi)
        if there is not None:ed.sethead(c,pc.to_scene(there,1))
    ed.refresh(s)
    return True

def flow_model(s,sc):
    data=tree(sc)
    current=getattr(s,'scope_key',ROOT)
    if current not in data:current=ROOT
    obj,mama=data[current]
    pair=lambda x:(x,label(data[x][0],sc))
    before=pair(mama) if mama is not None else None
    branches=[pair(x) for x,(o,parent) in data.items() if parent==current]
    siblings=[pair(x) for x,(o,parent) in data.items() if x!=current and parent==mama]
    return flow.layout(s.width,s.height,s.unit,before,pair(current),branches,siblings,
                       child_offset=s.flow_pages[0],sibling_offset=s.flow_pages[1])
def show_flow(s,c):
    if s.flow_open:flow.draw(s,c,flow_model(s,c.scene))
def handle_flow(s,c,ev,x,y):
    """Return True when the local flow view consumed the interaction."""
    if ev.type=='TAB' and ev.value=='PRESS' and not any(getattr(ev,z,False) for z in ('ctrl','alt','oskey')):
        if not s.drag:
            if not s.flow_open:s.flow_key=s.scope_key;s.flow_pages=(0,0);s.flow_hover=(x,y)
            s.flow_open=not s.flow_open
        return True
    if not s.flow_open:return False
    if ev.type=='ESC' and ev.value=='PRESS':s.flow_open=False;return True
    if ev.type=='MOUSEMOVE':s.flow_hover=(x,y);return True
    model=flow_model(s,c.scene)
    if ev.type=='LEFTMOUSE' and ev.value=='PRESS':
        k=flow.pick(model,x,y)
        if k is not None:switch(s,c,k)
        elif not flow.contains(model,x,y):s.flow_open=False
    elif ev.type=='RIGHTMOUSE' and ev.value=='PRESS':s.flow_open=False
    elif ev.type in {'WHEELUPMOUSE','WHEELDOWNMOUSE'}:
        offsets=flow.scroll(model,x,y,-1 if ev.type=='WHEELUPMOUSE' else 1)
        if offsets is not None:s.flow_pages=offsets
    elif ev.value=='PRESS' and ev.type in {'RET','NUMPAD_ENTER'}:
        if s.flow_key is not None:switch(s,c,s.flow_key)
    elif ev.value=='PRESS' and ev.type in {'LEFT_ARROW','RIGHT_ARROW','UP_ARROW','DOWN_ARROW'}:
        now=next((n for n in model.nodes if n.key==s.flow_key),None)
        if now:
            vec={'LEFT_ARROW':(-1,0),'RIGHT_ARROW':(1,0),'UP_ARROW':(0,1),'DOWN_ARROW':(0,-1)}[ev.type]
            center=lambda r:((r[0]+r[2])/2,(r[1]+r[3])/2)
            ox,oy=center(now.rect);opts=[]
            for n in model.nodes:
                if now.key==n.key:continue
                nx,ny=center(n.rect);dx=nx-ox;dy=ny-oy;forward=dx*vec[0]+dy*vec[1]
                if forward>0:opts.append((forward+2*abs(dx*vec[1]-dy*vec[0]),n.key))
            if opts:s.flow_key=min(opts)[1]
    return True

class FW_OT_PackCollection(bpy.types.Operator):
    bl_idname='fw.pack_collection'
    bl_label='集合 → 预合成'
    bl_description='把独占集合包装为可进入的真实集合实例，保留内部动画和局部时间'
    bl_options={'REGISTER','UNDO'}
    collection:StringProperty(name='集合')
    def invoke(self,c,event):
        from . import editor as ed
        s=ed.LIVE.get(c.area.as_pointer()) if c.area else None
        inner=active(s,c.scene) if s else None
        if inner:
            source=pc.source(inner);child=next(iter(source.children),None) if source else None
            self.collection=child.name if child else ''
        elif c.view_layer.active_layer_collection.collection!=c.scene.collection:
            self.collection=c.view_layer.active_layer_collection.collection.name
        return c.window_manager.invoke_props_dialog(self,width=350)
    def draw(self,c):
        self.layout.prop_search(self,'collection',bpy.data,'collections')
        self.layout.label(text='按原有动画时间保留内部节奏；共享集合会被保护。')
    def execute(self,c):
        collection=bpy.data.collections.get(self.collection)
        if collection is None:self.report({'WARNING'},'先选择一个本地集合');return {'CANCELLED'}
        try:obj=pc.pack(c.scene,collection)
        except (ValueError,RuntimeError,TypeError) as ex:
            self.report({'WARNING'},str(ex));return {'CANCELLED'}
        c.scene.fw_picked=obj;e.redraw(c)
        self.report({'INFO'},'已创建预合成：双击图层打开，Tab 看上下级')
        return {'FINISHED'}
class FW_OT_AddScopeObject(bpy.types.Operator):
    bl_idname='fw.add_scope_object'
    bl_label='添加预合成物体图层'
    bl_options={'REGISTER','UNDO'}
    obj:StringProperty(name='预合成内物体')
    def draw(self,c):self.layout.prop_search(self,'obj',bpy.data,'objects')
    def invoke(self,c,event):return c.window_manager.invoke_props_dialog(self,width=340)
    def execute(self,c):
        from . import editor as ed
        s=ed.LIVE.get(c.area.as_pointer()) if c.area else None
        here=active(s,c.scene) if s else None
        obj=bpy.data.objects.get(self.obj)
        if here is None or obj is None or obj not in pc.scope_objects(c.scene,here) or len(obj.users_scene):
            self.report({'WARNING'},'请选择这个预合成内部未共享的物体');return {'CANCELLED'}
        try:
            a=c.scene.frame_current;e.create(obj,a,a+c.scene.fw_length-1)
        except (ValueError,RuntimeError) as ex:
            self.report({'WARNING'},str(ex));return {'CANCELLED'}
        c.scene.fw_picked=obj;e.redraw(c);return {'FINISHED'}
CLASSES=[FW_OT_PackCollection,FW_OT_AddScopeObject]

