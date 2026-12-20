# SPDX-License-Identifier: GPL-3.0-or-later
"""Frameweave's normalized Bézier segment tools and transactional curve canvas."""

from dataclasses import dataclass
import math
from pathlib import Path

import bpy
import blf
import gpu
from gpu_extras.batch import batch_for_shader
from bpy.props import EnumProperty
from bpy.app.handlers import persistent

from . import engine, curve_theme

EPS = 0.001
MODES = [('VALUE', '数值曲线', '直接拖动 Bézier 控制柄'),
         ('SPEED', '速度曲线', '拖动缓动影响范围与瞬时速度')]
# Each coordinate is relative to the selected segment's time / displacement.
PRESETS = {
    'LINEAR': ('匀速', (1/3, 1/3, 2/3, 2/3)),
    'EASE': ('缓入缓出', (.42, 0., .58, 1.)),
    'EASE_IN': ('缓入', (.42, 0., 1-EPS, 1-1.72*EPS)),
    'EASE_OUT': ('缓出', (EPS, 1.72*EPS, .58, 1.)),
    'STRONG': ('强缓动', (.58, 0., .60, 1.)),
    'BACK': ('回弹', (.36, -.22, .64, 1.22)),
}
PRESET_ITEMS = [(code, value[0], value[0]) for code, value in PRESETS.items()]


def clamp(value, lo, hi):
    return min(hi, max(lo, value))


def xy(a):
    return float(a.x), float(a.y)


@dataclass
class Segment:
    curve: object
    index: int
    frame: float
    end_frame: float
    value: float
    end_value: float
    scale: float
    handles: tuple
    interpolation: str

    @property
    def length(self):
        return self.end_frame - self.frame

    @property
    def gain(self):
        return (self.end_value - self.value) / self.scale

    @property
    def flat(self):
        return self.end_value == self.value


def snapshot(curve, index):
    k0, k1 = curve.keyframe_points[index:index+2]
    f0, v0 = xy(k0.co)
    f1, v1 = xy(k1.co)
    if f1-f0 <= .0100001:
        raise ValueError('两个关键帧的时间过于接近')
    rh, lh = xy(k0.handle_right), xy(k1.handle_left)
    # Keep displacement signed so a shape transfers correctly to falling curves.
    # A flat interval uses a neutral amplitude for direct handle editing.
    scale = v1-v0 if v1 != v0 else max(abs(rh[1]-v0), abs(lh[1]-v0), 1.0)
    gain = (v1-v0)/scale
    base = (1/3, gain/3, 2/3, gain*2/3)
    if k0.interpolation == 'BEZIER':
        raw_x1 = max(0., (rh[0]-f0)/(f1-f0))
        raw_x2 = max(0., (f1-lh[0])/(f1-f0))
        # Blender clips each handle to the segment width, shortening its Y
        # projection proportionally. Opposing handles may cross in time.
        correction1, correction2 = max(1., raw_x1), max(1., raw_x2)
        x1 = clamp(raw_x1/correction1, 0., 1.)
        x2 = clamp(1.-raw_x2/correction2, 0., 1.)
        base = (x1, (rh[1]-v0)/scale/correction1,
                x2, gain + (lh[1]-v1)/scale/correction2)
    if not all(math.isfinite(a) for a in (*base, f0, f1, v0, v1, scale)):
        raise ValueError('曲线含不可表示的数值')
    return Segment(curve, index, f0, f1, v0, v1, scale, base, k0.interpolation)


def context_graph(ctx):
    return (ctx.area is not None and ctx.area.type == 'GRAPH_EDITOR'
            and ctx.space_data is not None and ctx.space_data.mode == 'FCURVES')


def continuous_property(owner, fc):
    try:
        prop = owner.path_resolve(fc.data_path)
        if not isinstance(prop, (str, bytes)) and hasattr(prop, "__getitem__"):
            prop = prop[fc.array_index]
        return isinstance(prop, float)
    except (AttributeError, ValueError, TypeError, IndexError, KeyError):
        return False


def valid_key_spacing(keys):
    # RNA's FCurve.update() sorts and merges keys within Blender's 0.01f tolerance.
    # Refuse such an F-Curve before any setter can destroy a subframe key.
    return all(float(keys[i+1].co.x)-float(keys[i].co.x) > .0100001
               for i in range(len(keys)-1))


def get_segments(ctx, *, graph=True):
    if graph and not context_graph(ctx):
        raise ValueError('请在普通曲线编辑器中打开，不要在驱动器模式使用')
    o = ctx.active_object
    ad = o.animation_data if o else None
    if not ad or not ad.action:
        raise ValueError('活动物体没有可编辑的 Action')
    action = ad.action
    if o.library or o.override_library or action.library or action.override_library:
        raise ValueError('曲线画布仅支持本地物体与本地 Action')
    if ad.use_tweak_mode:
        raise ValueError('请先退出 NLA 微调模式')
    if action.users-int(action.use_fake_user)>1:
        raise ValueError('这个 Action 被共享；请先复制为单用户 Action')
    fc_all = engine.allcurves(action, ad.action_slot)
    editable = getattr(ctx, 'editable_fcurves', None) if graph else None
    visible = None if editable is None else {f.as_pointer() for f in editable}
    focused = getattr(ctx, 'active_editable_fcurve', None) if graph else None
    focus_id = focused.as_pointer() if focused else 0
    pairs = []
    skipped = 0
    for fc in fc_all:
        ptr = fc.as_pointer()
        if visible is not None and ptr not in visible:
            continue
        keys = fc.keyframe_points
        if len(keys) < 2:
            continue
        adjacent = [i for i in range(len(keys)-1)
                    if keys[i].select_control_point and keys[i+1].select_control_point]
        if not adjacent:
            continue
        if (fc.lock or fc.mute or fc.hide or len(fc.modifiers) or len(fc.sampled_points)
                or (fc.group and (fc.group.lock or fc.group.mute))
                or not continuous_property(o, fc) or not valid_key_spacing(keys)):
            skipped += len(adjacent)
            continue
        for i in adjacent:
            if i == 0 and fc.extrapolation == 'LINEAR':
                skipped += 1
                continue
            try:
                pairs.append(snapshot(fc, i))
            except ValueError:
                skipped += 1
    if not pairs:
        if skipped:
            raise ValueError('选区不可编辑；请检查锁定、修改器、离散属性、过近的关键帧或首段线性外推')
        raise ValueError('请在活动物体的一条曲线上，选中相邻区间的两个关键帧')
    frame = ctx.scene.frame_current_final
    pairs.sort(key=lambda s: (int(s.curve.as_pointer() != focus_id),
                              max(s.frame-frame, frame-s.end_frame, 0.0),
                              s.curve.data_path, s.curve.array_index, s.frame))
    return o, pairs, skipped


def same_segments(a, b):
    def signature(seg):
        return (seg.curve.as_pointer(), seg.index, seg.frame, seg.end_frame, seg.value,
                seg.end_value, seg.scale, seg.handles, seg.interpolation)
    return sorted(map(signature, a)) == sorted(map(signature, b))


def preset_handles(seg, preset):
    x1, y1, x2, y2 = PRESETS[preset][1]
    return (x1, y1*seg.gain, x2, y2*seg.gain)


def adapt_handles(reference, target, handles):
    # If source and destination disagree on whether the endpoints are flat,
    # transfer deviations from the chord, keeping both destination keys exact.
    x1, y1, x2, y2 = handles
    d = target.gain - reference.gain
    return x1, y1+d*x1, x2, y2+d*x2


def bezier_points(seg, handles, mode, count=100):
    x1, y1, x2, y2 = handles
    g = seg.gain
    for j in range(count+1):
        t = j/count
        n = 1.-t
        x = 3*n*n*t*x1 + 3*n*t*t*x2 + t*t*t
        if mode == 'VALUE':
            y = 3*n*n*t*y1 + 3*n*t*t*y2 + t*t*t*g
        else:
            dx = n*n*x1 + 2*n*t*(x2-x1) + t*t*(1.-x2)
            dy = n*n*y1 + 2*n*t*(y2-y1) + t*t*(g-y2)
            y = dy/max(dx, 1e-10)
        yield x, y


def grips(seg, handles, mode):
    x1, y1, x2, y2 = handles
    if mode == 'SPEED':
        return (x1, y1/max(x1, EPS)), (x2, (seg.gain-y2)/max(1.-x2, EPS))
    return (x1, y1), (x2, y2)


def move_grip(seg, handles, mode, i, x, y):
    x1, y1, x2, y2 = handles
    if i == 0:
        x1 = clamp(x, EPS, 1.-EPS)
        y1 = y*x1 if mode == 'SPEED' else y
    else:
        x2 = clamp(x, EPS, 1.-EPS)
        y2 = seg.gain-y*(1.-x2) if mode == 'SPEED' else y
    return x1, y1, x2, y2


def validate_handles(h):
    x1, y1, x2, y2 = h
    if (not all(map(math.isfinite, h)) or not (0. <= x1 <= 1. and 0. <= x2 <= 1.)
            or max(abs(y1), abs(y2)) > 100000.):
        raise ValueError('控制柄超出可编辑范围')


def key_snapshot(k):
    return (k.interpolation, k.handle_left_type, k.handle_right_type,
            xy(k.handle_left), xy(k.handle_right))


def write_segments(pairs, shapes, linear=False):
    """Apply once, preserving frame/value and existing neighbor Bézier geometry."""
    by_curve = {}
    for s, h in zip(pairs, shapes, strict=True):
        validate_handles(h)
        ptr = s.curve.as_pointer()
        if ptr not in by_curve:
            by_curve[ptr] = (s.curve, {})
        by_curve[ptr][1][s.index] = (s, h)

    rollback = []
    try:
        for fc, edits in by_curve.values():
            keys = list(fc.keyframe_points)
            if not valid_key_spacing(keys) or (0 in edits and fc.extrapolation == 'LINEAR'):
                raise ValueError('曲线有过近的关键帧，或首段启用了线性外推')
            before = [key_snapshot(k) for k in keys]
            rollback.append((fc, before))
            if linear:
                for i in edits:
                    keys[i].interpolation = 'LINEAR'
            else:
                # Free the selected sides only. A formerly aligned opposite
                # handle can move or steer the edited side when RNA updates.
                for i, (s, h) in edits.items():
                    a, b = keys[i], keys[i+1]
                    a.interpolation = 'BEZIER'
                    a.handle_right_type = 'FREE'
                    b.handle_left_type = 'FREE'
                    if i-1 not in edits and a.handle_left_type == 'ALIGNED':
                        a.handle_left_type = 'FREE'
                        a.handle_left = before[i][3]
                    if i+1 not in edits and b.handle_right_type == 'ALIGNED':
                        b.handle_right_type = 'FREE'
                        b.handle_right = before[i+1][4]
                for i, (s, (x1, y1, x2, y2)) in edits.items():
                    keys[i].handle_right = (s.frame+x1*s.length, s.value+y1*s.scale)
                    keys[i+1].handle_left = (s.frame+x2*s.length, s.value+y2*s.scale)
            fc.update()
            # Reacquire key RNA after each update: Blender may reallocate the key array.
            # Auto smoothing can extend across the whole curve. Freeze only the
            # untouched automatic sides that would otherwise change their geometry.
            pending = [(i+1, 'left', before[i+1][3]) for i in range(len(keys)-1)
                       if i not in edits and before[i][0] == 'BEZIER']
            pending += [(i, 'right', before[i][4]) for i in range(len(keys)-1)
                        if i not in edits and before[i][0] == 'BEZIER']
            if fc.extrapolation == 'LINEAR':
                pending += [(0, 'left', before[0][3]),
                            (len(keys)-1, 'right', before[-1][4])]
            while pending:
                next_pending = []
                for i, side, orig in pending:
                    k = fc.keyframe_points[i]
                    key = 'handle_'+side
                    if math.dist(xy(getattr(k, key)), orig) <= 2.e-6:
                        next_pending.append((i, side, orig))
                    else:
                        setattr(k, key+'_type', 'FREE')
                        setattr(k, key, orig)
                if len(next_pending) == len(pending):
                    break
                pending = next_pending
                fc.update()
    except (ValueError, TypeError, RuntimeError, OverflowError):
        for fc, before in reversed(rollback):
            for k, (interp, left, right, hl, hr) in zip(fc.keyframe_points, before):
                k.interpolation = interp
                k.handle_left_type = left
                k.handle_right_type = right
                k.handle_left = hl
                k.handle_right = hr
            fc.update()
        raise


def commit(ctx, owner, pairs, shapes, linear=False):
    write_segments(pairs, shapes, linear)
    owner.animation_data.action.update_tag()
    owner.update_tag()
    engine.redraw(ctx)


def report_applied(op, pairs, skipped):
    op.report({'INFO'}, '已应用到 %d 段%s' %
              (len(pairs), '，跳过 %d 段' % skipped if skipped else ''))


class FW_OT_CurvePreset(bpy.types.Operator):
    bl_idname = 'fw.curve_preset'
    bl_label = '应用曲线预设'
    bl_description = '将缓动预设应用于选中相邻关键帧之间的区间，不改变关键帧帧号或数值'
    bl_options = {'UNDO'}
    preset: EnumProperty(items=PRESET_ITEMS, default='EASE')

    def execute(self, ctx):
        try:
            owner, pairs, skipped = get_segments(ctx, graph=context_graph(ctx))
            commit(ctx, owner, pairs, [preset_handles(s, self.preset) for s in pairs],
                   linear=self.preset == 'LINEAR')
        except (ValueError, RuntimeError, TypeError, OverflowError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        report_applied(self, pairs, skipped)
        return {'FINISHED'}


class FW_OT_OpenCurveEditor(bpy.types.Operator):
    bl_idname = 'fw.open_curve_editor'
    bl_label = '打开织帧曲线编辑器'
    bl_description = '在当前区域打开 Graph Editor，优先编辑织帧当前图层的 Action'

    def execute(self, ctx):
        if not ctx.area:
            return {'CANCELLED'}
        picked = getattr(ctx.scene, 'fw_picked', None)
        if picked is not None:
            layer = ctx.view_layer
            viewport = ctx.space_data if ctx.area.type == 'VIEW_3D' else None
            if (layer.objects.get(picked.name) != picked or picked.hide_select
                    or not picked.visible_get(view_layer=layer, viewport=viewport)):
                self.report({'WARNING'}, f'当前图层「{picked.name}」不可见或不可选，请先显示或解锁该物体')
                return {'CANCELLED'}
            previous_active = layer.objects.active
            was_selected = picked.select_get(view_layer=layer)
            try:
                picked.select_set(True, view_layer=layer)
                if not picked.select_get(view_layer=layer):
                    raise RuntimeError('图层未能选中')
                layer.objects.active = picked
                if layer.objects.active != picked:
                    raise RuntimeError('图层未能激活')
            except (RuntimeError, TypeError, ValueError):
                if not was_selected:
                    picked.select_set(False, view_layer=layer)
                layer.objects.active = previous_active
                self.report({'WARNING'}, f'无法激活当前图层「{picked.name}」，未切换到其他物体')
                return {'CANCELLED'}
        ctx.area.type = 'GRAPH_EDITOR'
        ctx.area.spaces.active.mode = 'FCURVES'
        ctx.area.spaces.active.show_region_ui = True
        return {'FINISHED'}



def rect(ax, ay, bx, by):
    return ax, ay, bx, by


def contains(box, pos):
    return box[0] <= pos[0] <= box[2] and box[1] <= pos[1] <= box[3]


def fx(n):
    # Also avoid negative zero in ordinary tick labels.
    return '0' if abs(n) < 1.e-9 else f'{n:.4g}'


def geometry(w, h):
    dpi, stroke = curve_theme.ui_metrics()
    # Full-sized widgets when there is room. Compact in a split/multi-pane area,
    # but keep labels readable instead of matching a very large preference blindly.
    u = min(dpi, max(.8, min(w/550., h/350.)))
    # Blender draws its native Y ruler above POST_PIXEL handlers. Keep its
    # own gutter separate so those ticks do not look like our canvas labels.
    left_pad, right_pad = 35*u, 11*u
    wid, hei = min(870*u, w-left_pad-right_pad), min(576*u, h-20*u)
    l, b = left_pad+(w-left_pad-right_pad-wid)/2, (h-hei)/2
    r, t = l+wid, b+hei
    result = {
        'panel': rect(l,b,r,t),
        'graph': rect(l+65*u, b+65*u, r-23*u, t-104*u),
        'header': rect(l,b+hei-54*u,r,t),
        'VALUE': rect(r-205*u,t-36*u,r-110*u,t-12*u),
        'SPEED': rect(r-110*u,t-36*u,r-15*u,t-12*u),
        'apply': rect(r-87*u,b+9*u,r-15*u,b+33*u),
        'cancel': rect(r-155*u,b+9*u,r-92*u,b+33*u),
        'can_draw': w >= 365 and h >= 252,
        'scale': u,
        'stroke': stroke,
    }
    start = l+(64 if wid > 500*u else 15)*u
    result['preset_label'] = start-l > 20*u
    width = (r-15*u-start-5*4*u)/len(PRESETS)
    for i, code in enumerate(PRESETS):
        x = start+i*(width+4*u)
        result[code] = rect(x,t-84*u,x+width,t-60*u)
    return result


_FONT = None
_FONT_PATHS = (
    'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/simhei.ttf',
    '/System/Library/Fonts/PingFang.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
)
_LIVE = {}


def font_id():
    global _FONT
    if _FONT is None:
        _FONT = (0, None)
        for path in _FONT_PATHS:
            if Path(path).is_file():
                try:
                    font = blf.load(path)
                    if font >= 0:
                        _FONT = font, path
                        break
                except RuntimeError:
                    pass
    return _FONT[0]


def label(txt, x, y, size=13, color=(.85,.90,1.,1.), align='L'):
    f = font_id()
    blf.size(f, size)
    if align != 'L':
        x -= blf.dimensions(f, txt)[0] * (1 if align == 'R' else .5)
    blf.color(f, *color)
    blf.position(f, x, y, 0)
    blf.draw(f, txt)


def fit(txt, width, size):
    font = font_id()
    blf.size(font, size)
    original = txt
    while txt and blf.dimensions(font, txt + '…')[0] > width:
        txt = txt[:-1]
    return txt if txt == original else txt + '…'


def color_shape(shader, mode, verts, color):
    shader.bind()
    shader.uniform_float('color', color)
    batch_for_shader(shader, mode, {'pos': verts}).draw(shader)


def fill(shader, box, color):
    l,b,r,t = box
    color_shape(shader,'TRIS',[(l,b),(r,b),(r,t),(r,t),(l,t),(l,b)],color)


def line(shader, verts, color, width=1):
    gpu.state.line_width_set(width)
    color_shape(shader, 'LINE_STRIP', verts, color)
    gpu.state.line_width_set(1.)


def diamond(shader, point, radius, color):
    x,y = point
    color_shape(shader, 'TRIS',
                [(x-radius,y),(x,y-radius),(x+radius,y),
                 (x-radius,y),(x+radius,y),(x,y+radius)], color)


def smooth_line(shader, viewport, verts, color, width):
    if shader is None:
        basic = gpu.shader.from_builtin('UNIFORM_COLOR')
        line(basic, verts, color, width)
        return
    shader.bind()
    shader.uniform_float('viewportSize', viewport)
    shader.uniform_float('lineWidth', width)
    shader.uniform_float('color', color)
    batch_for_shader(shader, 'LINE_STRIP', {'pos': verts}).draw(shader)


def rounded(shader, box, radius, fill_color, border_color=None, stroke=1.):
    l,b,r,t = box
    radius=max(0.,min(radius,(r-l)/2,(t-b)/2))
    if radius <= .25:
        fill(shader,box,fill_color)
        if border_color:
            line(shader,[(l,b),(r,b),(r,t),(l,t),(l,b)],border_color)
        return
    corners=((r-radius,b+radius,-90.),(r-radius,t-radius,0.),
             (l+radius,t-radius,90.),(l+radius,b+radius,180.))
    edge=[]
    for x,y,phase in corners:
        for i in range(5):
            a=math.radians(phase+i*22.5)
            edge.append((x+radius*math.cos(a),y+radius*math.sin(a)))
    center=(.5*(l+r),.5*(b+t))
    shape=[center]+edge+[edge[0]]
    color_shape(shader,'TRI_FAN',shape,fill_color)
    if border_color:
        line(shader,edge+[edge[0]],border_color,stroke)


def mode_axis(seg):
    path = seg.curve.data_path.rsplit('.',1)[-1]
    if path in {'location','delta_location','scale','delta_scale',
                'rotation_euler','delta_rotation_euler'} and 0 <= seg.curve.array_index <= 2:
        return 'xyz'[seg.curve.array_index]
    return None


def short_label(seg):
    fc=seg.curve
    path=fc.data_path.rsplit('.',1)[-1]
    name={'location':'位置', 'delta_location':'增量位置', 'scale':'缩放',
          'rotation_euler':'旋转', 'rotation_quaternion':'四元数旋转', 
          'delta_scale':'增量缩放', 'delta_rotation_euler':'增量旋转'}.get(path,path)
    axis=mode_axis(seg)
    ch=axis.upper() if axis else str(fc.array_index)
    if path != fc.data_path and fc.data_path.startswith('pose.bones['):
        bone=fc.data_path.split('"]',1)[0].partition('["')[2]
        if bone:
            name=bone+' / '+name
    return name+' '+ch


def button(shader, pal, box, caption, u, *, selected=False, hover=False, enabled=True):
    l,b,r,t=box
    item=pal[('hover_chosen' if hover else 'chosen') if selected else
             ('hover_button' if hover else 'button')]
    text=pal['selected_text' if selected else 'button_text']
    if not enabled:
        item=curve_theme.rgba(curve_theme.mix(item[:3],pal['panel'][:3],.42))
        text=curve_theme.rgba(curve_theme.ink(pal['quiet'][:3],item[:3],3.1))
    rounded(shader,box,3.4*u,item,pal['outline'])
    size=max(11,round(12*u))
    label(fit(caption,r-l-7*u,size),(l+r)/2,(b+t)/2-size*.36,size,text,'C')



class FW_OT_CurveCanvas(bpy.types.Operator):
    bl_idname = 'fw.curve_canvas'
    bl_label = '织帧曲线画布'
    bl_description = '在曲线编辑器的交互画布上拖动缓动手柄，确认后才写入 Action'
    bl_options = {'UNDO', 'BLOCKING'}
    mode: EnumProperty(items=MODES, default='VALUE')

    @classmethod
    def poll(cls, ctx):
        if not context_graph(ctx):
            cls.poll_message_set('请在曲线编辑器的 F 曲线模式中打开')
            return False
        return True

    def invoke(self, ctx, event):
        reg = next((r for r in ctx.area.regions if r.type == 'WINDOW'), None)
        if reg is None or not geometry(reg.width, reg.height)['can_draw']:
            self.report({'WARNING'}, '绘图区域太小，请放大曲线编辑器（Ctrl+空格）')
            return {'CANCELLED'}
        if ctx.area.as_pointer() in _LIVE:
            self.report({'WARNING'}, '当前区域已有织帧曲线画布')
            return {'CANCELLED'}
        try:
            self.owner, self.pairs, self.skipped = get_segments(ctx)
        except (ValueError, RuntimeError, TypeError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        self.seg = self.pairs[0]
        self.handles = self.seg.handles
        self.preset = None
        self.changed = False
        self.drag = None
        self.frozen = None
        self.hover = None
        self.area_ptr = ctx.area.as_pointer()
        self.region_ptr = reg.as_pointer()
        self.handle = None
        self.closed = False
        self.handle = bpy.types.SpaceGraphEditor.draw_handler_add(self.render_canvas, (), 'WINDOW', 'POST_PIXEL')
        _LIVE[self.area_ptr] = self
        ctx.window_manager.modal_handler_add(self)
        ctx.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def close(self):
        if getattr(self, 'closed', True):
            return
        self.closed = True
        _LIVE.pop(self.area_ptr, None)
        if self.handle is not None:
            try:
                bpy.types.SpaceGraphEditor.draw_handler_remove(self.handle, 'WINDOW')
            except (ValueError, ReferenceError, RuntimeError):
                pass
            self.handle = None

    def cancel(self, ctx):
        self.close()
        if ctx.area:
            ctx.area.tag_redraw()

    def limits(self):
        if self.frozen is not None:
            return self.frozen
        vals = [p[1] for p in bezier_points(self.seg, self.handles, self.mode)]
        vals += [p[1] for p in grips(self.seg, self.handles, self.mode)]
        vals.extend((0., self.seg.gain))
        lo, hi = min(vals), max(vals)
        span = max(hi-lo, .45)
        if hi == lo:
            lo, hi = lo-.25, hi+.25
        return lo-.16*span, hi+.19*span

    def points(self, layout):
        l,b,r,t = layout['graph']
        lo, hi = self.limits()
        def project(x,y):
            fraction = clamp((y-lo)/(hi-lo),0.,1.)
            if self.seg.scale < 0:
                fraction = 1.-fraction
            return l+x*(r-l), b+fraction*(t-b)
        return project

    def finish(self, ctx):
        self.cancel(ctx)
        if not self.changed:
            return {'CANCELLED'}
        try:
            owner, now, skipped = get_segments(ctx)
            if (owner.as_pointer() != self.owner.as_pointer()
                    or not same_segments(now, self.pairs)):
                raise ValueError('画布打开后，活动 Action 或选区已变化；未写入')
            if self.preset:
                handles = [preset_handles(s,self.preset) for s in now]
            else:
                handles = [adapt_handles(self.seg,s,self.handles) for s in now]
            commit(ctx, owner, now, handles, linear=self.preset=='LINEAR')
            report_applied(self, now, skipped)
        except (ValueError, RuntimeError, TypeError, OverflowError, ReferenceError) as exc:
            self.report({'WARNING'}, str(exc))
            return {'CANCELLED'}
        return {'FINISHED'}

    def modal(self, ctx, event):
        if self.closed:
            return {'CANCELLED'}
        if (not context_graph(ctx) or ctx.area.as_pointer() != self.area_ptr):
            self.cancel(ctx)
            return {'CANCELLED'}
        reg = next((r for r in ctx.area.regions if r.as_pointer()==self.region_ptr), None)
        if reg is None:
            self.cancel(ctx)
            return {'CANCELLED'}
        if event.type in {'ESC','RIGHTMOUSE'} and event.value == 'PRESS':
            self.cancel(ctx)
            return {'CANCELLED'}
        if event.type in {'RET','NUMPAD_ENTER'} and event.value == 'PRESS':
            return self.finish(ctx)
        if event.type in {'V','S'} and event.value == 'PRESS':
            self.mode = 'VALUE' if event.type=='V' else 'SPEED'
            self.drag, self.frozen = None, None
            ctx.area.tag_redraw()
            return {'RUNNING_MODAL'}
        layout = geometry(reg.width, reg.height)
        if not layout['can_draw']:
            return {'RUNNING_MODAL'}
        cur = event.mouse_x-reg.x, event.mouse_y-reg.y
        hovered = next((key for key in ('VALUE','SPEED','apply','cancel',*PRESETS)
                        if contains(layout[key],cur)),None)
        if hovered != self.hover:
            self.hover = hovered
            ctx.area.tag_redraw()
        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            if contains(layout['apply'],cur):
                return self.finish(ctx)
            if contains(layout['cancel'],cur):
                self.cancel(ctx)
                return {'CANCELLED'}
            for mode in ('VALUE','SPEED'):
                if contains(layout[mode],cur):
                    self.mode = mode
            for preset in PRESETS:
                if contains(layout[preset],cur):
                    self.preset = preset
                    self.handles = preset_handles(self.seg,preset)
                    self.changed = True
            point = self.points(layout)
            distances = [math.dist(point(x,y),cur) for x,y in grips(self.seg,self.handles,self.mode)]
            if min(distances) <= 13*layout['scale']:
                # Retain the initial click offset, so off-center clicks don't jump.
                i = distances.index(min(distances))
                x,y = point(*grips(self.seg,self.handles,self.mode)[i])
                self.frozen = self.limits()
                self.drag = i, cur[0]-x, cur[1]-y
            ctx.area.tag_redraw()
        elif event.type == 'LEFTMOUSE' and event.value == 'RELEASE':
            self.drag, self.frozen = None, None
            ctx.area.tag_redraw()
        elif event.type in {'MOUSEMOVE','INBETWEEN_MOUSEMOVE'} and self.drag:
            i, ox, oy = self.drag
            l,b,r,t = layout['graph']
            lo, hi = self.limits()
            x = (cur[0]-ox-l)/(r-l)
            fraction = clamp((cur[1]-oy-b)/(t-b),0.,1.)
            if self.seg.scale < 0:
                fraction = 1.-fraction
            y = lo+fraction*(hi-lo)
            self.handles = move_grip(self.seg,self.handles,self.mode,i,x,y)
            self.preset = None
            self.changed = True
            ctx.area.tag_redraw()
        return {'RUNNING_MODAL'}

    def render_canvas(self):
        if self.closed or bpy.context.region is None or bpy.context.area is None:
            return
        reg = bpy.context.region
        if reg.as_pointer() != self.region_ptr or bpy.context.area.as_pointer() != self.area_ptr:
            return
        pos = geometry(reg.width,reg.height)
        u=pos['scale']
        stroke=pos['stroke']
        l,b,r,t=pos['panel']
        pal=curve_theme.palette(mode_axis(self.seg))
        if not pos['can_draw']:
            label('区域太小，Esc 关闭画布',12,15,round(13*u),pal['text'])
            return
        shader=gpu.shader.from_builtin('UNIFORM_COLOR')
        try:
            poly=gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
        except (ValueError, RuntimeError):
            poly=None
        _,_,vw,vh=gpu.state.viewport_get()
        def trace(points, color, width=1.):
            smooth_line(poly, (vw,vh), points, color, width)
        small=max(10,round(11*u))
        regular=max(11,round(12*u))
        title=max(14,round(15*u))
        gpu.state.blend_set('ALPHA')
        try:
            fill(shader,rect(0,0,reg.width,reg.height),pal['scrim'])
            rounded(shader,rect(l+2*u,b-3*u,r+2*u,t-3*u),6*u,
                    curve_theme.rgba(pal['dialog_edge'][:3],.20))
            rounded(shader,pos['panel'],6*u,pal['panel'],pal['dialog_edge'])
            # Native-like title area and a compact segmented editor mode toggle.
            expand=1.3*u
            fill(shader,rect(l+expand,t-51*u,r-expand,t-5*u),pal['header'])
            line(shader,[(l+1,t-54*u),(r-1,t-54*u)],pal['separator'])
            label('织帧 · 缓动曲线',l+15*u,t-23*u,title,pal['title'])
            seg=self.seg
            info=(f'{self.owner.name}  ·  {short_label(seg)}  ·  '
                  f'{fx(seg.frame)}–{fx(seg.end_frame)} 帧  /  {len(self.pairs)} 段')
            if self.skipped:
                info+=f'  ·  跳过 {self.skipped} 段'
            top_width=(r-l-32*u) if (r-l)>490*u else (r-l-27*u)
            label(fit(info,top_width,small),l+15*u,t-44*u,small,pal['quiet'])
            for key, caption in (('VALUE','数值曲线'),('SPEED','速度曲线')):
                button(shader,pal,pos[key],caption,u,selected=key==self.mode,hover=self.hover==key)

            if pos['preset_label']:
                label('预设',l+15*u,t-76*u,regular,pal['quiet'])
            for key,(name,_) in PRESETS.items():
                button(shader,pal,pos[key],name,u,selected=key==self.preset,hover=self.hover==key)
            unit='速度 · 数值／帧' if self.mode=='SPEED' else '数值'
            if seg.interpolation not in {'BEZIER','LINEAR'}:
                unit+='   /   转换为 Bézier 的预览'
            x0,y0,x1,y1=pos['graph']
            label(fit(unit,x1-x0,small),x0,y1+6*u,small,pal['quiet'])

            lo,hi=self.limits()
            point=self.points(pos)
            fill(shader,pos['graph'],pal['plot'])
            if self.mode=='VALUE':
                offset,factor=seg.value,seg.scale
            else:
                offset,factor=0.,seg.scale/seg.length
            low,high=sorted((offset+lo*factor,offset+hi*factor))
            yt=curve_theme.nice_ticks(low,high,max(3,min(7,int((y1-y0)/(45*u)))))
            for actual in yt:
                y=point(0,(actual-offset)/factor)[1]
                line(shader,[(x0,y),(x1,y)],pal['grid'])
                label(fx(actual),x0-7*u,y-small*.35,small,pal['tick'],'R')
            xt=curve_theme.nice_ticks(seg.frame,seg.end_frame,max(3,min(7,int((x1-x0)/(74*u)))))
            step=max(0.,65*u/(x1-x0)*seg.length)
            xt=(seg.frame,*(v for v in xt if seg.frame+step < v < seg.end_frame-step),seg.end_frame)
            for f in xt:
                x=point((f-seg.frame)/seg.length,lo)[0]
                line(shader,[(x,y0),(x,y1)],pal['grid'])
                label(fx(f),x,y0-15*u,small,pal['tick'],'C')
            if self.mode=='SPEED' and lo<0<hi:
                trace([point(0,0),point(1,0)],pal['zero'],stroke)

            if self.changed:
                trace([point(x,y) for x,y in bezier_points(seg,seg.handles,self.mode)],
                      pal['original'],max(1.,stroke))
            curve=list(bezier_points(seg,self.handles,self.mode))
            trace([point(x,y) for x,y in curve],pal['curve'],max(1.65,1.32*stroke))
            for j,(grip,end) in enumerate(zip(grips(seg,self.handles,self.mode),(curve[0],curve[-1]))):
                gp,ep=point(*grip),point(*end)
                trace([ep,gp],pal['grip_line'],max(1.,stroke))
                diamond(shader,ep,3.9*u,pal['curve'])
                active=self.drag and self.drag[0]==j
                diamond(shader,gp,6.6*u if active else 5.1*u,pal['plot'])
                diamond(shader,gp,5.3*u if active else 4.1*u,pal['grip_active'] if active else pal['grip'])
            line(shader,[(x0,y0),(x1,y0),(x1,y1),(x0,y1),(x0,y0)],pal['separator'])

            line(shader,[(l+1,b+41*u),(r-1,b+41*u)],pal['separator'])
            tip=('拖动控制柄调整形状' if self.mode=='VALUE' else '横向调整影响范围，纵向调整速度')
            if r-l > 610*u:
                tip+='  ·  '+('回车应用，Esc 取消' if self.changed else 'V / S 切换视图')
            label(fit(tip,r-l-177*u,regular),l+15*u,b+17*u,regular,pal['quiet'])
            button(shader,pal,pos['cancel'],'取消',u,hover=self.hover=='cancel')
            button(shader,pal,pos['apply'],'应用',u,selected=self.changed,hover=self.hover=='apply',enabled=self.changed)
        finally:
            gpu.state.line_width_set(1.)
            gpu.state.blend_set('NONE')



def draw_controls(layout, ctx):
    if not context_graph(ctx):
        layout.operator('fw.open_curve_editor',text='打开缓动曲线',icon='GRAPH')
        return
    col=layout.column(align=True)
    col.label(text='选中相邻两个关键帧')
    row=col.row(align=True)
    row.operator('fw.curve_canvas',text='数值曲线').mode='VALUE'
    row.operator('fw.curve_canvas',text='速度曲线').mode='SPEED'
    layout.separator()
    layout.label(text='缓动预设')
    flow=layout.column_flow(columns=2,align=True)
    for code,(name,_) in PRESETS.items():
        flow.operator('fw.curve_preset',text=name).preset=code



class FW_PT_CurveEditor(bpy.types.Panel):
    bl_idname = 'FW_PT_curve_editor'
    bl_label = '缓动曲线'
    bl_category = '织帧'
    bl_space_type = 'GRAPH_EDITOR'
    bl_region_type = 'UI'

    @classmethod
    def poll(cls,ctx):
        return context_graph(ctx)

    def draw(self,ctx):
        draw_controls(self.layout,ctx)


@persistent
def _close_before_load(_):
    for op in tuple(_LIVE.values()):
        op.close()


def setup():
    if _close_before_load not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_close_before_load)


def teardown():
    global _FONT
    _close_before_load(None)
    if _close_before_load in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_close_before_load)
    if _FONT and _FONT[1]:
        try:
            blf.unload(_FONT[1])
        except RuntimeError:
            pass
    _FONT = None


CLASSES = [FW_OT_CurvePreset,FW_OT_OpenCurveEditor,FW_OT_CurveCanvas,FW_PT_CurveEditor]




