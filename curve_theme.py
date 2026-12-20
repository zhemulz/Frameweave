# SPDX-License-Identifier: GPL-3.0-or-later
"""Theme adaptation for Frameweave's custom Graph Editor canvas."""

import math

import bpy


def rgb(color, default=(.25, .25, .25)):
    if color is None:
        return default
    return tuple(float(v) for v in color[:3])


def rgba(color, alpha=1.0):
    return (*rgb(color), alpha)


def mix(a, b, t):
    return tuple(x+(y-x)*t for x,y in zip(a,b))


def _linear(value):
    return value/12.92 if value <= .04045 else ((value+.055)/1.055)**2.4


def luminance(c):
    r,g,b = map(_linear,c)
    return .2126*r + .7152*g + .0722*b


def contrast(a, b):
    a,b = sorted((luminance(a), luminance(b)))
    return (b+.05)/(a+.05)


def ink(color, background, minimum=4.5):
    """Stay near the user theme, but remain readable on extreme custom themes."""
    if contrast(color, background) >= minimum:
        return color
    black, white = (0.,)*3, (1.,)*3
    target = black if contrast(black,background) > contrast(white,background) else white
    lo, hi = 0., 1.
    for _ in range(10):
        mid = (lo+hi)*.5
        if contrast(mix(color,target,mid),background) >= minimum:
            hi = mid
        else:
            lo = mid
    return mix(color,target,hi)


def ui_metrics():
    sys = bpy.context.preferences.system
    base = float(sys.ui_scale) or 1.0
    line = float(sys.pixel_size) or 1.0
    return min(3.,max(.75,base)), min(3.,max(1.,line))


def palette(curve_axis=None):
    theme = bpy.context.preferences.themes[0]
    ui, graph = theme.user_interface, theme.graph_editor
    space = graph.space
    tool = ui.wcol_tool
    panel = rgb(getattr(ui,'panel_back',None), rgb(space.header))
    header = rgb(getattr(ui,'panel_header',None),panel)
    plot = rgb(space.back)
    text = ink(rgb(getattr(ui,'panel_text',None),rgb(space.text_hi)),panel)
    title = ink(rgb(getattr(ui,'panel_title',None),text),header)
    quiet = ink(mix(text,panel,.32), panel, 4.0)
    tick = ink(rgb(space.text), panel, 4.0)
    primary = rgb(tool.inner)
    selected = rgb(tool.inner_sel)
    outline = ink(rgb(tool.outline),panel, 1.3)
    plot_ink = ink(rgb(space.text_hi),plot,3.)
    # Blend toward the actual Blender grid; zero and outer border are distinct.
    grid = mix(plot, rgb(graph.grid), .60)
    if contrast(grid,plot) < 1.14:
        grid = mix(plot, plot_ink, .15)
    axis = getattr(ui, 'axis_'+curve_axis, None) if curve_axis else None
    source = rgb(axis, rgb(ui.link))
    curve = ink(source, plot, 3.1)
    node = ink(rgb(graph.vertex_select),plot,3.2)
    node_active = ink(rgb(graph.vertex_active),plot,4.5)
    return {k: rgba(v) for k,v in dict(
        panel=panel, header=header, plot=plot, text=text, title=title, quiet=quiet,
        tick=tick, separator=mix(panel,text,.18), outline=outline,
        dialog_edge=mix(panel,text,.30), button=primary, chosen=selected,
        button_text=ink(rgb(tool.text),primary), selected_text=ink(rgb(tool.text_sel),selected),
        hover_button=mix(primary,text,.13), hover_chosen=mix(selected,rgb(tool.text_sel),.16),
        zero=mix(plot,plot_ink,.40), grid=grid, curve=curve,
        original=mix(plot,mix(plot_ink,curve,.40),.46),
        grip=node, grip_active=node_active, grip_line=mix(plot,node,.62),
    ).items()} | {'scrim':rgba(rgb(ui.editor_border),.28)}


def nice_ticks(low, high, target=5):
    span=high-low
    if not math.isfinite(span) or span <= 0.:
        return ()
    rough=span/max(2,target)
    unit=10.**math.floor(math.log10(rough))
    step=next(c*unit for c in (1., 2., 2.5, 5., 10.) if c*unit >= rough)
    first=int(math.ceil(low/step - 1.e-8))
    last=int(math.floor(high/step + 1.e-8))
    return tuple(i*step for i in range(first,last+1))

