# SPDX-License-Identifier: GPL-3.0-or-later
"""Theme-aware Frameweave channel layout and timeline drawing."""
import math, re
import bpy, blf, gpu
from gpu_extras.batch import batch_for_shader

def rgba(value):
    v=tuple(value); return (*v[:3],1.0)
def mix(a,b,f):
    return (*(x+(y-x)*f for x,y in zip(a[:3],b[:3])),1.)
def contrast(col):
    return (.05,.05,.05,1) if sum(x*y for x,y in zip(col,(.2126,.7152,.0722)))>.58 else (.98,.98,.98,1)
def geometry(s,c):
    scale=min(3.,max(.70,float(c.preferences.system.ui_scale)))
    w=s.reg.width;h=s.reg.height
    limit=max(0,w-50*scale)
    left=min(max(90*scale,min(getattr(s,'split_pref',268.)*scale,w*.51)),limit)
    s.unit=scale;s.left=float(int(left));s.width=w;s.height=h
    s.rh=max(14,round(22*scale));s.top=round((49 if h>=125*scale else 25)*scale)
    s.foot=round((28 if h>=125*scale else 13)*scale)
    s.col_w=17*scale;s.compact=s.left<192*scale
    s.named_x=(57 if not s.compact else 42)*scale
    s.depth_dx=10*scale
    s.left_controls={'eye':10*scale,'lock':27*scale}
    s.link_x=s.left-13*scale if s.left>=140*scale else None
    s.name_end=s.left-(25 if s.link_x is not None else 6)*scale
    s.toolbar=[]
    for i,(act,ico,tip) in enumerate((('close','close','退出织帧 · Esc'),('menu','options','时间轴操作'),('fit','frame_all','适配全部图层 · Home'),('add','plus','把选中的 Blender 物体添加为图层'))):
        x=s.left-(10+i*20)*scale
        if x>float(75*scale):s.toolbar.append((act,ico,tip,x))
    return scale

def palette(c):
    t=c.preferences.themes[0];u=t.user_interface
    anim=t.nla_editor if c.area.type=='NLA_EDITOR' else t.dopesheet_editor
    sp=anim.space;bg=rgba(sp.back);header=rgba(sp.header)
    ink=rgba(u.panel_text); bright=rgba(sp.text_hi)
    if sum(abs(x-y) for x,y in zip(ink[:3],bg[:3]))<.75:ink=contrast(bg)
    dark=sum(bg[:3])/3<.5; pivot=(1,1,1,1) if dark else (0,0,0,1)
    accent=rgba(u.wcol_tool.inner_sel)
    keysel=rgba(t.nla_editor.strips_selected)
    return {'bg':bg,'gutter':mix(bg,pivot,.045),'ruler':mix(header,pivot,.065),
            'row':mix(bg,pivot,.021),'alt':mix(bg,pivot,.05),'props':mix(bg,pivot,.009),
            'grid':mix(bg,pivot,.095),'major':mix(bg,pivot,.155),'divider':mix(bg,pivot,.21),
            'sel':mix(bg,accent,.31),'focus':mix(bg,accent,.19),'hover':mix(bg,pivot,.12),
            'text':ink,'hot':bright if dark else ink,'dim':mix(ink,bg,.35),'faint':mix(ink,bg,.58),
            'accent':accent,'key':mix(ink,bg,.25),'keysel':keysel,
            'orange':rgba(u.icon_object),'green':rgba(u.icon_object_data),
            'aqua':rgba(t.nla_editor.sound_strips_selected),'blue':rgba(u.axis_z),
            'link':rgba(u.link),'curve':rgba(u.axis_y),'separator':rgba(u.editor_border)}

def timecode(f,fps):
    nominal=max(1,round(fps)); n=abs(int(f)); seconds,frame=divmod(n,nominal)
    minutes,second=divmod(seconds,60);hour,minute=divmod(minutes,60)
    return ('−' if f<0 else '')+f'{hour:02}:{minute:02}:{second:02}:{frame:02}'

def channel_name(o,label):
    # Artist-provided leading track number is rendered by the index column.
    return re.sub(r'^\d{1,3}[\s._·・\-]+','',label).strip() or label

def prop_indent(s,dep):
    return s.named_x+min(dep,4)*s.depth_dx
def twist_x(s,dep):
    return prop_indent(s,dep)
def strip_tint(kind,o,p,active):
    if kind=='AUDIO':raw=p['aqua']
    else:
        t=getattr(o,'type','')
        if t=='CAMERA':raw=p['blue']
        elif t=='LIGHT':raw=p['orange']
        elif t=='EMPTY':raw=p['key']
        elif o.get('_fw_media_plane'):raw=p['blue']
        else:raw=p['green']
    amt=.50 if active else .26
    return mix(p['bg'],raw,amt),mix(p['bg'],raw,min(.9,amt+.25))
def native_states(o,kind,e):
    if kind=='AUDIO':return bool(getattr(o,'mute',False)),bool(getattr(o,'lock',False))
    r=e.roles(o).get('window')
    return (bool(r[0].mute or r[1].mute),bool(r[0].lock)) if r else (False,False)

def draw_timeline(s,c):
    from . import editor as ed
    from . import engine as e, ops, camera_tracks, scope_ui as su, precomp as pc
    from .timeline_icons import icon
    r=c.region;geometry(s,c);ed.read_axis(s)
    scope=su.active(s,c.scene);offset=pc.to_scene(scope,0) if scope is not None else 0
    s.rows=ed.rows(s,c)
    u=s.unit;p=palette(c);sc=c.scene
    g=gpu.shader.from_builtin('UNIFORM_COLOR');R=lambda a,b,x,y,col:ed.rect(g,a,b,x,y,col)
    L=lambda x,y,txt,size,col,limit=0:ed.label(x,y,txt,max(7,round(size*u)),col,limit)
    I=lambda name,x,y,size,col:icon(g,name,x,y,size*u,col)
    pix=max(1,round(u));w=s.width;h=s.height;left=s.left;top=h-s.top;foot=s.foot
    nvis=max(0,int((h-s.top-foot)//s.rh));s.nvis=nvis
    s.scroll=min(s.scroll,max(0,len(s.rows)-max(1,nvis)))
    act=ops.pick(c); mx,my=getattr(s,'hover',(-1,-1))
    active_audio=getattr(s,'active_audio','')
    fps=sc.render.fps/max(.001,sc.render.fps_base)
    nativehead=ed.x_at(s,sc.frame_current_final)
    selected_s=next((ob.name for typ,ob,_,_ in s.rows if typ=='OBJ' and ob==act),'')
    seq=[row for row in s.rows if row[0] in {'OBJ','AUDIO'}]
    numbers={(typ,o.name):i+1 for i,(typ,o,_,_) in enumerate(seq)}
    gpu.state.blend_set('ALPHA')
    try:
        R(0,0,w,h,p['bg']);R(0,0,left,h,p['gutter'])
        R(0,top,w,h,p['ruler'])
        for j,row in enumerate(s.rows[s.scroll:s.scroll+nvis]):
            ty=top-j*s.rh;by=ty-s.rh
            kind,o,pr,dep=row
            is_active=(active_audio==o.name if kind=='AUDIO' else not active_audio and (o.name==selected_s or o.name in s.marked))
            R(0,by,w,ty,p['props'] if kind=='PROP' else p['row' if (j+s.scroll)%2==0 else 'alt'])
            if is_active:
                R(0,by,left,ty,p['focus' if kind=='PROP' else 'sel'])
                R(left,by,w,ty,mix(p['bg'],p['accent'],.085 if kind=='PROP' else .135))
                if kind!='PROP':R(0,by,2*u,ty,p['accent'])
            elif by<=my<ty and mx<left:R(0,by,left,ty,p['hover'])
            R(0,by,w,by+1,p['grid'])
        # Preview/work area + scene range shading, drawn only on the time side.
        a0,b0=su.scope_baseline(s,sc) if scope is not None else (sc.frame_preview_start,sc.frame_preview_end) if sc.use_preview_range else (sc.frame_start,sc.frame_end)
        shade=(*p['separator'][:3],.16)
        start=ed.x_at(s,a0);end=ed.x_at(s,b0+1)
        R(left,foot,min(w,max(left,start)),top,shade);R(max(left,min(w,end)),foot,w,top,shade)
        span=(s.hi-s.lo)
        if s.px>0 and span>0:
            if c.space_data.show_seconds:
                step=max(1.,fps*ed.nice(52*u/s.px/fps)) if s.px*fps < 55*u else ed.nice(52*u/s.px)
            else:step=ed.nice(52*u/s.px)
            minor=step/(5 if (step/5)>=1 else 2)
            if minor*s.px>=7*u:
                f=math.floor((s.lo-offset)/minor)*minor+offset
                for i in range(min(1000,int((s.hi-f)/minor)+2)):
                    xp=ed.x_at(s,f+i*minor)
                    if left+1<=xp<w-1:R(round(xp),h-8*u,round(xp)+1,h-4*u,p['major'])
            first=math.floor((s.lo-offset)/step)*step+offset
            for i in range(min(400,int((s.hi-first)/step)+2)):
                f=first+i*step;xp=round(ed.x_at(s,f))
                if left+1<=xp<w-1:
                    R(xp,foot,xp+1,top,p['grid']);R(xp,h-10*u,xp+1,h-4*u,p['divider'])
                    if xp<nativehead-31*u or xp>nativehead+15*u:
                        frame=f-offset
                        fmt=f'{frame/fps:g}s' if c.space_data.show_seconds else f'{frame:g}'
                        if xp+27*u<w:L(xp+4*u,h-19*u,fmt,10,p['dim'])
        if s.top>30*u:
            # Marker/schedule band can be scrubbed; these are the native scene markers.
            div=h-26*u;R(left,div,w,div+1,p['grid'])
            ra=max(left,min(w,start));rb=max(left,min(w,end))
            R(ra,top+2*u,rb,top+4*u,mix(p['ruler'],p['accent'],.59))
            marker_right=left
            for m in (sorted(sc.timeline_markers,key=lambda m:m.frame) if scope is None else []):
                xp=ed.x_at(s,m.frame)
                if not (left+6*u<xp<w-6*u):continue
                col=p['accent'] if m.select else p['dim'];I('diamond',xp,top+10*u,8,col)
                if xp>=marker_right and xp+22*u<w:
                    txt=camera_tracks.marker_text(sc,m);L(xp+7*u,top+7*u,txt,9,col,min(95*u,w-xp-9*u))
                    marker_right=xp+min(105*u,9*u+len(txt)*9*u)
        tc=timecode(sc.frame_current_final-offset,fps)
        L(8*u,h-19*u,tc,12,p['hot'],max(10,(s.toolbar[-1][3]-11*u if s.toolbar else s.left)-8*u))
        if not s.compact and s.left>300*u:
            L(100*u,h-19*u,f'{sc.frame_current:g} F',9,p['dim'],s.left-197*u)
        for acti,glyph,tip,x in s.toolbar:
            yy=h-12*u
            if abs(x-mx)<9*u and abs(yy-my)<10*u:R(x-9*u,yy-9*u,x+9*u,yy+9*u,p['hover'])
            I(glyph,x,yy,13,p['text'])
        if s.top>30*u:
            hr=top+12*u
            R(0,h-26*u,left,h-25*u,p['grid'])
            for glyph,x in s.left_controls.items():I(glyph,x,hr,10,p['dim'])
            if scope is not None:
                L(7*u,top+7*u,'‹',15,p['hot'])
                L(22*u,top+8*u,su.label(scope,sc)+' · 局部',10,p['text'],max(8,s.name_end-22*u))
            else:L(s.named_x-4*u,top+8*u,'图层 / 属性' if not s.compact else '图层',10,p['dim'],max(8,s.name_end-s.named_x))
            if s.link_x is not None:
                I('parent',s.link_x,hr,11,p['dim'])
        R(35*u,foot,35*u+1,top,p['grid'])
        if s.link_x is not None:R(s.link_x-11*u,foot,s.link_x-11*u+1,top,p['grid'])
        R(left-1,foot,left, h,p['divider'])
        if abs(mx-left)<4*u and foot<my<h-26*u:R(left-2*u,foot,left,top,p['accent'])
        R(0,top,w,top+1,p['divider'])
        if not s.rows and nvis:
            L(12*u,top-18*u,'未添加图层',11,p['dim'],s.name_end-12*u)
            L(left+16*u,top-18*u,'在 3D 视图选择物体，然后点 ＋',11,p['dim'],max(10,w-left-22*u))
        for j,(kind,o,pr,dep) in enumerate(s.rows[s.scroll:s.scroll+nvis]):
            ty=top-j*s.rh;by=ty-s.rh;cy=(by+ty)/2
            is_active=(active_audio==o.name if kind=='AUDIO' else not active_audio and (o.name==selected_s or o.name in s.marked))
            iy=prop_indent(s,dep);text_y=cy-4*u
            if kind=='PROP':
                name=pr[2] if len(pr)>2 else {'location':'位置','rotation_euler':'旋转','rotation_quaternion':'四元数旋转','rotation_axis_angle':'轴角旋转','scale':'缩放'}.get(pr[0],pr[0])
                R(iy-8*u,by,iy-8*u+1,ty,p['divider']);R(iy-8*u,cy,iy-3*u,cy+1,p['divider'])
                text_x=iy+12*u; can_value=s.left>=230*u and s.name_end-text_x>70*u
                cur=sc.frame_current_final
                keyed=any(abs(t-cur)<.01 for t,_ in ed.frame_keys(('PROP',o,pr,dep)))
                I('stopwatch',iy,cy,10,p['accent'] if keyed else p['dim'] if pr[0] in {'location',ed.rot_path(o),'scale'} else p['faint'])
                L(text_x,text_y,name,11,p['text'],max(8,s.name_end-text_x-(58*u if can_value else 0)))
                if can_value:
                    raw=getattr(o,pr[0],None) if pr[0] in {'location',ed.rot_path(o),'scale'} else None
                    vals=list(raw) if raw is not None else [fc.evaluate(cur) for fc in pr[1]]
                    if pr[0]=='rotation_euler':vals=[math.degrees(v) for v in vals]
                    # Compact previews are intentionally read-only; detailed editing remains in Blender.
                    value=('/'.join(f'{v:.2g}' for v in vals[:3])) if vals else ''
                    L(s.name_end-54*u,text_y,value,9,p['accent'] if keyed else p['dim'],54*u)
                for t,sel in ed.frame_keys(('PROP',o,pr,dep)):
                    if s.drag and s.drag['kind']=='key' and o.name==s.drag['obj'] and pr[0]==s.drag['path'] and abs(t-s.drag['t'])<.001:t=s.drag['new']
                    x=ed.x_at(s,t)
                    if left+6*u<x<w-6*u:
                        ed.diamond(g,x,cy,5.2*u,p['separator'])
                        ed.diamond(g,x,cy,4.0*u,p['keysel'] if sel else p['key'])
                continue
            muted,locked=native_states(o,kind,e)
            for key,x in s.left_controls.items():
                if abs(x-mx)<8*u and by<my<ty:R(x-7*u,by+3*u,x+7*u,ty-3*u,p['hover'])
                if key=='eye':sym=('mute' if muted else 'sound') if kind=='AUDIO' else ('eye_off' if muted else 'eye');col=p['dim'] if muted else p['text']
                else:sym='lock' if locked else 'lock_open';col=p['keysel'] if locked else p['faint']
                I(sym,x,cy,11,col)
            if not s.compact:L(39*u,text_y,f'{numbers[(kind,o.name)]:02}',9,p['dim'],14*u)
            typ=getattr(o,'type','');glyph={'MESH':'cube','CAMERA':'camera','LIGHT':'light','EMPTY':'empty'}.get(typ,'empty')
            if kind=='AUDIO':glyph='sound'
            elif pc.is_precomp(o):glyph='file'
            elif o.get('_fw_media_plane')=='MOVIE':glyph='film'
            elif o.get('_fw_media_plane')=='IMAGE':glyph='image'
            if kind=='OBJ':I('chevron_down' if o.name in s.expanded else 'chevron_right',iy,cy,9,p['dim'])
            I(glyph,iy+13*u,cy,12,p['aqua'] if kind=='AUDIO' else p['orange'] if typ in {'EMPTY','CAMERA','LIGHT'} else p['green'])
            L(iy+23*u,text_y,channel_name(o,o.name),11,p['dim'] if muted else p['hot'] if is_active else p['text'],max(6,s.name_end-iy-21*u))
            if s.link_x is not None and kind=='OBJ':
                I('parent',s.link_x,cy,11,p['accent'] if o.parent else p['faint'])
            a,b=ed.range_of(s,o);x0=ed.x_at(s,a);x1=ed.x_at(s,b+1)
            if x1<left or x0>w:continue
            low,high=by+4*u,ty-4*u
            l=max(x0,left+1);rr=min(w-2*u,x1);rr=max(l,min(w-2*u,max(rr,l+2*u)))
            fill,edge=strip_tint(kind,o,p,is_active)
            if muted:fill=mix(fill,p['bg'],.64);edge=mix(edge,p['bg'],.48)
            # Native-style thin outline plus nearer edge "grips"; no glowing blocks.
            if rr>l:
                R(l,low,rr,high,edge);R(l+1,low+1,rr-1,high-1,fill)
                if is_active:R(l+1,high-u,rr-1,high,edge)
                for xp in (x0,x1):
                    if left+4*u<=xp<=w-4*u:
                        kx=max(l,min(rr-1,xp));R(kx,low,kx+1,high,edge)
                if rr-l>57*u:L(l+7*u,text_y,f'{a-offset:g}  ›  {b-offset:g}',9,contrast(fill),rr-l-14*u)
        if s.drag and s.drag['kind']=='link':
            d=s.drag;b=batch_for_shader(g,'LINES',{'pos':[(d['x0'],d['y0']),(d['mx'],d['my'])]})
            g.bind();g.uniform_float('color',p['accent']);b.draw(g)
            tr=ed.atrow(s,d['my'])
            if tr and tr[0]=='OBJ' and tr[1].name!=d['obj'] and 0<=d['mx']<left:
                hy=top-(s.rows.index(tr)-s.scroll)*s.rh
                R(0,hy-1,left,hy,p['accent'])
        if s.top>30*u:
            # Keep Blender's own horizontal scroller at the bottom; the status sits above it.
            R(0,12*u,w,foot,p['ruler']);R(0,foot-1,w,foot,p['divider'])
            hint=getattr(s,'hover_hint','')
            note=getattr(s,'notice','')
            L(8*u,15*u,note or hint or (f'局部帧 {sc.frame_current-offset:g}  ·  场景帧 {sc.frame_current:g}  ·  Tab 关系图' if scope is not None else f'{len(seq)} 图层    ·    {fps:g} fps    ·    Alt 拖入大纲物体'),9,p['keysel'] if note else p['dim'],max(10,w-16*u))
    finally:gpu.state.blend_set('NONE')


