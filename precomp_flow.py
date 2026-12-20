# SPDX-License-Identifier: GPL-3.0-or-later
"""View-only, region-local mini-flowchart geometry and drawing for FrameWeave."""

from dataclasses import dataclass
from math import hypot, isfinite

import gpu
from gpu_extras.batch import batch_for_shader


@dataclass(frozen=True)
class FlowNode:
    key: object
    label: str
    role: str
    rect: tuple


@dataclass(frozen=True)
class FlowGroup:
    role: str
    title: str
    rect: tuple
    total: int
    offset: int
    shown: int


@dataclass(frozen=True)
class FlowRoute:
    points: tuple
    muted: bool = False


@dataclass(frozen=True)
class FlowModel:
    bounds: tuple
    nodes: tuple
    groups: tuple
    routes: tuple
    unit: float
    wide: bool
    footer: bool
    hidden_groups: tuple = ()


def _inside(rect, x, y):
    return rect[0] <= x < rect[2] and rect[1] <= y < rect[3]


def contains(model, x, y):
    return model is not None and _inside(model.bounds, x, y)


def pick(model, x, y):
    """Return the pointer key of a visible card, or None. Zero is a valid key."""
    if not contains(model, x, y):
        return None
    return next((node.key for node in model.nodes if _inside(node.rect, x, y)), None)


def scroll(model, x, y, delta):
    """Return (child_offset, sibling_offset) for a signed row-wheel delta, or None."""
    if not contains(model, x, y) or not delta:
        return None
    offsets = {"child": 0, "sibling": 0}
    groups = {group.role: group for group in model.groups}
    for role, group in groups.items():
        offsets[role] = group.offset
    target = next((g for g in model.groups if _inside(g.rect, x, y) and 0 < g.shown < g.total), None)
    if target is None:
        return None
    offsets[target.role] = min(target.total - target.shown, max(0, target.offset + int(delta)))
    return offsets["child"], offsets["sibling"]


def _pair(row):
    if not row:
        return None
    key, label = row
    if key is None:
        return None
    # Collapse line breaks/tabs; a card must always remain one physical line.
    return key, " ".join(str(label).split()) or "未命名预合成"


def _fresh(rows, seen):
    result = []
    for raw in rows or ():
        row = _pair(raw)
        if row is not None and row[0] not in seen:
            seen.add(row[0])
            result.append(row)
    return result


def _offset(requested, size, total):
    return min(max(0, total - size), max(0, int(requested))) if size else 0


def _center_y(node):
    return (node.rect[1] + node.rect[3]) * .5


def _wide_routes(parent, current, child_nodes, sibling_nodes, u):
    cx0, _, cx1, _ = current.rect
    cy = _center_y(current)
    routes = []
    if parent:
        px1 = parent.rect[2]
        py = _center_y(parent)
        routes.append(FlowRoute(((px1 + 3*u, py), (cx0 - 3*u, cy))))
        trunk = px1 + (cx0 - px1) * .45
        for sn in sibling_nodes:
            sy = _center_y(sn)
            routes.append(FlowRoute(((px1 + 3*u, py), (trunk, py),
                                     (trunk, sy), (sn.rect[0] - 3*u, sy)), True))
    if child_nodes:
        edge = child_nodes[0].rect[0]
        trunk = cx1 + (edge - cx1) * .52
        for child in child_nodes:
            y = _center_y(child)
            routes.append(FlowRoute(((cx1 + 3*u, cy), (trunk, cy),
                                     (trunk, y), (edge - 3*u, y))))
    return routes


def _compact_routes(panel_l, panel_r, panel_h, parent, current, child_nodes, sibling_nodes, u):
    if panel_h < 87*u:
        return []
    cx0, _, cx1, ctop = current.rect
    cy = _center_y(current)
    routes = []
    if parent:
        x = (cx0 + cx1) * .5
        routes.append(FlowRoute(((x, parent.rect[1] - .75*u), (x, ctop + .45*u))))
    for owner, nodes, muted, lane, edge, direction in (
        (current, child_nodes, False, panel_l + 15*u, 0, -1),
        (parent, sibling_nodes, True, panel_r - 7*u, 2, 1),
    ):
        if owner is None:
            continue
        oy = _center_y(owner)
        for node in nodes:
            ny = _center_y(node)
            routes.append(FlowRoute(((owner.rect[edge] + direction*2*u, oy), (lane, oy),
                                     (lane, ny), (node.rect[edge] + direction*3*u, ny)), muted))
    return routes


def layout(width, height, unit, parent, current, children, siblings, *, child_offset=0, sibling_offset=0):
    """Build a responsive flowchart from parent/current and child/sibling (pointer-key, name) pairs.

    Coordinates are REGION pixels with y increasing upward. Nothing in the model owns or edits
    a Blender datablock. Only shown cards are hit-tested. The two lists scroll independently.
    """
    if not all(isfinite(v) for v in (width, height, unit)):
        width, height, unit = 0., 0., 1.
    width, height = max(0., float(width)), max(0., float(height))
    u = min(3., max(.5, float(unit)))
    # Scale the presentation down only when the region is too short to display a compact card.
    u = min(u, max(.45, height / 80.0))
    margin = min(12*u, height*.06, width*.04)
    usable_w, usable_h = max(0., width - 2*margin), max(0., height - 2*margin)
    current = _pair(current)
    parent = _pair(parent)
    if parent and current and parent[0] == current[0]:
        parent = None
    seen = {row[0] for row in (current, parent) if row is not None}
    child = _fresh(children if current else (), seen)
    sibling = _fresh(siblings if current else (), seen)

    # Horizontal at useful widths, centered and capped on a large editor. Otherwise
    # retain the direction in a vertical tree using separate left-hand guide lanes.
    wide = usable_w >= 485*u and usable_h >= 136*u and current is not None
    w = min(usable_w, (780 if wide else 390)*u)
    l = (width - w)*.5
    inset = min(14*u, w*.065)
    footer = usable_h >= 86*u and w >= 145*u
    footer_h = 25*u if footer else 5*u
    header_h = 33*u if usable_h >= 89*u else min(23*u, usable_h*.38)
    groups, nodes, routes = [], [], []

    if current is None or usable_h < 40*u or usable_w < 72*u:
        h = min(usable_h, 85*u)
        b = (height-h)*.5
        if current is not None and h > 18*u and w > 20*u:
            y0 = b + min(5*u, h*.1)
            y1 = min(b+h, y0+min(h*.5, 22*u))
            nodes.append(FlowNode(current[0], current[1], "current", (l+inset,y0,l+w-inset,y1)))
        return FlowModel((l,b,l+w,b+h),tuple(nodes),(),(),u,False,False)

    if wide:
        short = usable_h < 175*u
        if short:
            header_h, footer_h = 28*u, 19*u
        row, gap, group_header = (24*u,6*u,16*u) if short else (31*u,7*u,22*u)
        available = usable_h - header_h - footer_h - group_header
        c_count = min(len(child), max(1, int((available+gap)//(row+gap))))
        s_count = min(len(sibling), max(0, int((available-row-group_header)//(row+gap))))
        c_depth = c_count*(row+gap)-gap if c_count else 0.
        s_depth = row + group_header + gap + s_count*(row+gap)-gap if s_count else row
        h = min(usable_h, header_h + footer_h + group_header + max(row,c_depth,s_depth))
        b, top = (height-h)*.5, (height+h)*.5
        first_top = top - header_h - group_header
        lane_gap = (40 if w >= 635*u else 29)*u
        cw = (w - 2*inset - 2*lane_gap)/3.
        x0 = l+inset
        x1, x2 = x0+cw+lane_gap, x0+2*(cw+lane_gap)
        main_parent = FlowNode(parent[0], parent[1], "parent", (x0,first_top-row,x0+cw,first_top)) if parent else None
        main_current = FlowNode(current[0], current[1], "current", (x1,first_top-row,x1+cw,first_top))
        nodes.extend(x for x in (main_parent, main_current) if x is not None)
        for role, items, start, gx, gy in (
                ("child",child,child_offset,x2,first_top),
                ("sibling",sibling,sibling_offset,x1,first_top-row-group_header-gap)):
            count = c_count if role == "child" else s_count
            if not count:
                continue
            first = _offset(start,count,len(items))
            counter = f"  {first+1}–{first+count} / {len(items)}" if count < len(items) else f"  {len(items)}"
            title = ("下级预合成" if role == "child" else "同级预合成") + counter
            groups.append(FlowGroup(role,title,(gx,gy-count*(row+gap)+gap,gx+cw,gy+group_header),len(items),first,count))
            for i, data in enumerate(items[first:first+count]):
                y = gy-i*(row+gap)
                nodes.append(FlowNode(data[0],data[1],role,(gx,y-row,gx+cw,y)))
        routes.extend(_wide_routes(main_parent,main_current,
                                   [n for n in nodes if n.role=="child"],
                                   [n for n in nodes if n.role=="sibling"],u))
        hidden = ('sibling',) if sibling and not s_count else ()
        return FlowModel((l,b,l+w,b+h),tuple(nodes),tuple(groups),tuple(routes),u,True,footer,hidden)

    row = (25 if usable_h >= 165*u else 21)*u
    gap = (8 if usable_h >= 165*u else 4)*u
    group_header = (19 if usable_h >= 165*u else 15)*u
    available = usable_h - header_h - footer_h
    # An ultra-short region prioritizes Current, followed by Parent, then Child/Sibling.
    show_parent = parent is not None and available >= 2*row + gap
    baseline = row + (row + gap if show_parent else 0)
    remainder = available - baseline
    c_count, s_count = 0, 0
    dual = bool(child and sibling and w>=218*u)
    if dual:
        per_group = max(0,int((remainder-group_header)//(row+gap)))
        c_count,s_count = min(len(child),per_group), min(len(sibling),per_group)
        body = baseline + (group_header+max(c_count,s_count)*(row+gap) if per_group else 0.)
    else:
        while remainder >= row+gap:
            available_groups = [
                (shown, role, group_header+gap if not shown else gap)
                for shown, role, remaining in ((c_count,"child",len(child)),(s_count,"sibling",len(sibling)))
                if shown < remaining
            ]
            available_groups = [v for v in available_groups if remainder >= row + v[2]]
            if not available_groups:
                break
            _, role, overhead = min(available_groups)
            if role == "child":
                c_count += 1
            else:
                s_count += 1
            remainder -= row+overhead
        body = baseline + sum((group_header+n*(row+gap) for n in (c_count,s_count) if n),0.)
    h = min(usable_h,header_h+footer_h+body)
    b, top = (height-h)*.5, (height+h)*.5
    start = top-header_h
    lead = l+min(max(inset,29*u),w*.25)
    right = l+w-inset
    main_parent = None
    if show_parent:
        main_parent = FlowNode(parent[0],parent[1],"parent",(lead,start-row,right,start))
        nodes.append(main_parent)
        start -= row+gap
    main_current = FlowNode(current[0],current[1],"current",(lead,max(b,start-row),right,start))
    nodes.append(main_current)
    start -= row
    sublead = min(lead+7*u, right-16*u)
    middle = (sublead+right)*.5
    for role, num, items, requested in (
            ("child",c_count,child,child_offset),("sibling",s_count,sibling,sibling_offset)):
        if not num:
            continue
        first_top = start-group_header-gap
        gx0 = middle+5*u if dual and role=="sibling" else sublead
        gx1 = middle-5*u if dual and role=="child" else right
        first = _offset(requested,num,len(items))
        counter = f"  {first+1}–{first+num} / {len(items)}" if num<len(items) else f"  {len(items)}"
        title = ("下级预合成" if role == "child" else "同级预合成")+counter
        groups.append(FlowGroup(role,title,(gx0,first_top-num*(row+gap)+gap,gx1,first_top+group_header),len(items),first,num))
        for i,pair in enumerate(items[first:first+num]):
            y = first_top-i*(row+gap)
            nodes.append(FlowNode(pair[0],pair[1],role,(gx0,y-row,gx1,y)))
        if not dual:
            start -= group_header+num*(row+gap)
    routes.extend(_compact_routes(l,l+w,h,main_parent,main_current,
                                  [n for n in nodes if n.role=="child"],
                                  [n for n in nodes if n.role=="sibling"],u))
    hidden = tuple(role for role,items,count in (('child',child,c_count),('sibling',sibling,s_count)) if items and not count)
    return FlowModel((l,b,l+w,b+h),tuple(nodes),tuple(groups),tuple(routes),u,False,footer,hidden)


def _line(shader, ed, ax, ay, bx, by, thickness, color):
    dx, dy = bx-ax, by-ay
    d = hypot(dx,dy)
    if d < 1e-6:
        return
    q = thickness/(2*d)
    verts = ((ax-dy*q,ay+dx*q), (ax+dy*q,ay-dx*q),
             (bx+dy*q,by-dx*q), (bx-dy*q,by+dx*q))
    if abs(ay-by)<1e-6:
        ed.rect(shader,min(ax,bx),ay-thickness/2,max(ax,bx),ay+thickness/2,color)
    elif abs(ax-bx)<1e-6:
        ed.rect(shader,ax-thickness/2,min(ay,by),ax+thickness/2,max(ay,by),color)
    else:
        shader.bind()
        shader.uniform_float('color',color)
        batch_for_shader(shader,'TRIS',{'pos':verts},indices=((0,1,2),(0,2,3))).draw(shader)


def _route(shader, ed, route, color, u):
    pts = route.points
    for a,b in zip(pts,pts[1:]):
        _line(shader,ed,*a,*b,max(1.,1.2*u),color)
    a, b = pts[-2:]
    d = hypot(b[0]-a[0],b[1]-a[1])
    if d < max(2.,2*u):
        return
    tx,ty = (b[0]-a[0])/d, (b[1]-a[1])/d
    back, side = min(d,5*u), 2.8*u
    verts = (b, (b[0]-tx*back-ty*side,b[1]-ty*back+tx*side),
                (b[0]-tx*back+ty*side,b[1]-ty*back-tx*side))
    shader.bind()
    shader.uniform_float('color',color)
    batch_for_shader(shader,'TRIS',{'pos':verts}).draw(shader)


def draw(s, c, model):
    """Draw after the timeline's normal content in its POST_PIXEL callback."""
    if model is None:
        return
    from . import editor as ed, timeline_ui as ui
    from .timeline_icons import icon
    x0,y0,x1,y1 = model.bounds
    if x1-x0<5 or y1-y0<5:
        return
    p = ui.palette(c)
    g = gpu.shader.from_builtin('UNIFORM_COLOR')
    u = model.unit
    hovered = getattr(s,'flow_hover',None) or (-1,-1)
    focused = getattr(s,'flow_key',None)
    rect = lambda a,b,x,y,col: ed.rect(g,a,b,x,y,col)

    def label(x, y, title, size, color, limit):
        if limit > 4*u:
            ed.label(x,y,title,max(7,round(size*u)),color,limit)

    dim = (0.,0.,0.,.28) if sum(p['bg'][:3])<1.5 else (1.,1.,1.,.21)
    rim = max(1.,u)
    old_blend = getattr(gpu.state,'blend_get',lambda:'NONE')()
    gpu.state.blend_set('ALPHA')
    try:
        rect(0,0,s.width,s.height,dim)
        rect(x0+2*u,max(0,y0-3*u),min(s.width,x1+2*u),y1-3*u,(0.,0.,0.,.24))
        rect(x0,y0,x1,y1,p['separator'])
        rect(x0+rim,y0+rim,x1-rim,y1-rim,p['gutter'])
        hdr = min(30*u,(y1-y0)*.46)
        rect(x0+rim,y1-hdr,x1-rim,y1-rim,p['ruler'])
        inset = min(14*u,(x1-x0)*.065)
        if hdr>=14*u:
            icon(g,'parent',x0+inset+5*u,y1-hdr*.52,11*u,p['dim'])
            label(x0+inset+16*u,y1-hdr*.66,'预合成关系',13,p['text'],x1-x0-2*inset-16*u)
        if (x1-x0)>265*u and hdr>=20*u:
            label(x1-95*u,y1-hdr*.65,'Tab / Esc 关闭',10,p['dim'],85*u)
        if not model.nodes:
            label(x0+inset,y0+(y1-y0)*.27,'没有当前合成。',11,p['dim'],x1-x0-2*inset)
        for rt in model.routes:
            tone = p['faint'] if rt.muted else ui.mix(p['text'],p['accent'],.42)
            _route(g,ed,rt,tone,u)
        for group in model.groups:
            gx,_,ex,gy = group.rect
            label(gx,gy-13*u,group.title,9,p['dim'],ex-gx)
        tags = {'parent':'上级','current':'当前','child':'下级','sibling':'同级'}
        for node in model.nodes:
            nx,ny,ex,ey = node.rect
            active = node.role=='current'
            hover = _inside(node.rect,*hovered)
            chosen = focused is not None and focused==node.key
            edge = p['accent'] if active else (p['text'] if chosen else p['divider'])
            fill = p['sel'] if active else (p['hover'] if hover or chosen else p['row'])
            rect(nx,ny,ex,ey,edge)
            rect(nx+rim,ny+rim,ex-rim,ey-rim,fill)
            if active and ex-nx>=35*u:
                rect(nx+rim,ny+rim,nx+3*u,ey-rim,p['accent'])
            cy=(ny+ey)*.5
            room=ex-nx
            has_icon=room>=42*u
            tag_width=25*u if room>=145*u and node.role in {'parent','current'} else 0.
            if has_icon:
                icon(g,'film',nx+11*u,cy,11*u,p['accent'] if active else p['dim'])
            letters = (20 if has_icon else 5)*u
            label(nx+letters,cy-4*u,node.label,11,p['text'],room-letters-tag_width-5*u)
            if tag_width:
                label(ex-tag_width,cy-3.6*u,tags[node.role],9,p['dim'],tag_width-2*u)
        if model.footer:
            tip = '点击卡片进入 · 滚轮浏览更多' if any(g.shown<g.total for g in model.groups) else '点击卡片进入 · Tab / Esc 关闭'
            if model.hidden_groups:tip = '拉高时间线可见更多分支 · Esc 关闭'
            hovered_node = next((node for node in model.nodes if _inside(node.rect,*hovered)),None)
            if hovered_node is not None:tip = f'{tags[hovered_node.role]}：{hovered_node.label}'
            label(x0+inset,y0+8*u,tip,9,p['dim'],x1-x0-2*inset)
    finally:
        gpu.state.blend_set(old_blend)
