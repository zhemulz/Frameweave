# SPDX-License-Identifier: GPL-3.0-or-later
"""Small original 16-unit, centered timeline icons for Blender's pixel draw pass."""

from functools import lru_cache
from math import cos, hypot, pi, sin

import gpu
from gpu_extras.batch import batch_for_shader


class _Shape:
    def __init__(self):
        self.verts = []

    def triangle(self, a, b, c):
        self.verts.extend(((a[0], a[1], 0.0), (b[0], b[1], 0.0), (c[0], c[1], 0.0)))

    def fill(self, *points):
        for i in range(1, len(points) - 1):
            self.triangle(points[0], points[i], points[i + 1])

    def dot(self, x, y, r=1.1):
        pts = _arc(x, y, r, r, 0, 360, 12)
        for a, b in zip(pts, pts[1:]):
            self.triangle((x, y), a, b)

    def path(self, *points, width=1.45, closed=False):
        if len(points) < 2:
            return
        count = len(points)
        pairs = [(points[i], points[(i + 1) % count]) for i in range(count if closed else count - 1)]
        normals = []
        for a, b in pairs:
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = hypot(dx, dy)
            if length < 1e-7:
                return
            normals.append((-dy / length, dx / length))
        half = width * 0.5
        outer, inner = [], []
        for i, (x, y) in enumerate(points):
            if not closed and i == 0:
                nx, ny = normals[0]
                x += ny * half * .28
                y -= nx * half * .28
                factor = half
            elif not closed and i == count - 1:
                nx, ny = normals[-1]
                x -= ny * half * .28
                y += nx * half * .28
                factor = half
            else:
                first, second = normals[i - 1], normals[i]
                nx, ny = first[0] + second[0], first[1] + second[1]
                length = hypot(nx, ny)
                if length < 1e-6:
                    nx, ny = second
                else:
                    nx, ny = nx / length, ny / length
                projection = max(.62, nx * second[0] + ny * second[1])
                factor = half / projection
            outer.append((x + nx * factor, y + ny * factor))
            inner.append((x - nx * factor, y - ny * factor))
        for i in range(len(pairs)):
            j = (i + 1) % count
            self.triangle(inner[i], inner[j], outer[j])
            self.triangle(inner[i], outer[j], outer[i])

    def ring(self, x, y, r, width=1.4):
        self.path(*_arc(x, y, r, r, 0, 360, 20)[:-1], width=width, closed=True)

    def rect(self, x, y, w, h, width=1.4):
        self.path((x, y), (x + w, y), (x + w, y + h), (x, y + h), width=width, closed=True)


def _arc(x, y, rx, ry, start, end, steps=9):
    r = pi / 180.0
    angles = ((start + (end - start) * i / steps) * r for i in range(steps + 1))
    return tuple((x + rx * cos(a), y + ry * sin(a)) for a in angles)


ICON_NAMES = (
    "eye", "eye_off", "lock", "lock_open", "solo", "sound", "mute", "film", "image",
    "cube", "camera", "light", "empty", "stopwatch", "diamond", "parent", "chevron_down",
    "chevron_right", "plus", "frame_all", "close", "search", "sliders", "graphs", "prev",
    "next", "file", "fit", "snap", "expand", "collapse", "reset", "options",
)


@lru_cache(maxsize=len(ICON_NAMES))
def _mesh(name):
    p = _Shape()
    if name == "eye":
        p.path((-6.1, 0), (-4.4, 1.75), (-2.3, 2.9), (0, 3.25), (2.3, 2.9), (4.4, 1.75),
               (6.1, 0), (4.4, -1.75), (2.3, -2.9), (0, -3.25), (-2.3, -2.9), (-4.4, -1.75), closed=True)
        p.dot(0, 0, 1.5)
    elif name == "eye_off":
        p.path((-2.2, 2.83), (0, 3.25), (2.3, 2.9), (4.4, 1.75), (6.1, 0), (4.4, -1.75), (3.65, -2.14))
        p.path((1.9, -3.00), (0, -3.25), (-2.3, -2.9), (-4.4, -1.75), (-6.1, 0), (-4.4, 1.75), (-3.8, 2.0))
        p.path((-5.45, 5.15), (5.45, -5.15), width=1.65)
    elif name == "lock":
        p.path((-2.75, -.15), (-2.75, 2.0), *_arc(0, 2.0, 2.75, 2.65, 160, 0), (2.75, -.15), width=1.45)
        p.fill((-4.05, -4.5), (4.05, -4.5), (4.05, .5), (-4.05, .5))
    elif name == "lock_open":
        p.path((-2.65, .1), (-2.65, 2.0), *_arc(0, 2.0, 2.65, 2.65, 160, 22), width=1.45)
        p.rect(-3.95, -4.55, 7.9, 4.75)
    elif name == "solo":
        p.ring(0, 0, 4.25, width=1.45)
        p.dot(0, 0, 1.45)
    elif name in ("sound", "mute"):
        p.fill((-6.0, -2.35), (-3.5, -2.35), (-3.5, 2.35), (-6.0, 2.35))
        p.fill((-3.75, -2.35), (-.3, -5.0), (-.3, 5.0), (-3.75, 2.35))
        if name == "sound":
            p.path(*_arc(.1, 0, 3.1, 3.0, -47, 47, 5), width=1.35)
            p.path(*_arc(.1, 0, 5.6, 5.35, -47, 47, 7), width=1.35)
        else:
            p.path((2.2, 2.45), (6.0, -2.45))
            p.path((2.2, -2.45), (6.0, 2.45))
    elif name == "film":
        p.rect(-5.9, -4.75, 11.8, 9.5)
        p.path((-3.15, -4.4), (-3.15, 4.4), width=1.25)
        p.path((3.15, -4.4), (3.15, 4.4), width=1.25)
        for y in (-1.65, 1.65):
            p.path((-5.6, y), (-3.15, y), width=1.2)
            p.path((3.15, y), (5.6, y), width=1.2)
    elif name == "image":
        p.rect(-5.75, -4.45, 11.5, 8.9)
        p.path((-5.5, -2.8), (-2.05, .65), (.45, -1.7), (2.52, -.10), (5.55, -2.55), width=1.3)
        p.dot(2.05, 2.25, .95)
    elif name == "cube":
        p.path((0, 5.8), (5.2, 2.95), (5.2, -2.95), (0, -5.8), (-5.2, -2.95), (-5.2, 2.95), closed=True)
        p.path((-5.05, 2.85), (0, 0), (5.05, 2.85), width=1.3)
        p.path((0, -.1), (0, -5.6), width=1.35)
    elif name == "camera":
        p.rect(-6.0, -3.65, 7.65, 7.3)
        p.path((1.65, 1.73), (5.9, 4.0), (5.9, -4.0), (1.65, -1.73), width=1.4)
        p.dot(-2.17, 0, 1.0)
    elif name == "light":
        p.path((-1.75, -2.5), (-1.75, -1.5), (-2.85, -.35), (-3.45, 1.02), (-3.1, 2.45),
               (-1.85, 3.65), (0, 4.0), (1.85, 3.65), (3.1, 2.45), (3.45, 1.02), (2.85, -.35),
               (1.75, -1.5), (1.75, -2.5), closed=True, width=1.35)
        p.path((-1.45, -4.6), (1.45, -4.6), width=1.45)
        p.path((-6.0, 1.2), (-5.05, 1.2), width=1.25)
        p.path((5.05, 1.2), (6.0, 1.2), width=1.25)
        p.path((0, 5.65), (0, 6.25), width=1.25)
    elif name == "empty":
        p.path((-.05, -5.45), (-.05, 5.85))
        p.path((-5.50, -2.94), (5.50, 2.94))
        p.path((-5.50, 2.94), (5.50, -2.94))
    elif name == "stopwatch":
        p.ring(0, -.95, 4.55, width=1.45)
        p.path((0, 3.62), (0, 5.5), width=1.45)
        p.path((-1.8, 5.75), (1.8, 5.75), width=1.5)
        p.path((3.65, 2.15), (4.85, 3.38), width=1.45)
        p.path((0, -.95), (0, 1.65), width=1.5)
    elif name == "diamond":
        p.fill((-5.25, 0), (0, -5.25), (5.25, 0), (0, 5.25))
    elif name == "parent":
        p.path((-.75, -3.65), (-2.18, -5.15), (-3.35, -5.5), (-4.68, -4.94),
               (-5.35, -3.74), (-5.12, -2.38), (-2.65, .08), (-1.35, .55), (-.05, .11))
        p.path((.75, 3.65), (2.18, 5.15), (3.35, 5.5), (4.68, 4.94),
               (5.35, 3.74), (5.12, 2.38), (2.65, -.08), (1.35, -.55), (.05, -.11))
        p.path((-1.95, -1.95), (1.95, 1.95), width=1.55)
    elif name == "chevron_down":
        p.path((-3.6, 1.85), (0, -1.7), (3.6, 1.85), width=1.75)
    elif name == "chevron_right":
        p.path((-1.85, 3.6), (1.7, 0), (-1.85, -3.6), width=1.75)
    elif name == "plus":
        p.path((-4.6, 0), (4.6, 0), width=1.7)
        p.path((0, -4.6), (0, 4.6), width=1.7)
    elif name == "frame_all":
        for x in (-1, 1):
            for y in (-1, 1):
                p.path((x * 2.35, y * 5.5), (x * 5.6, y * 5.5), (x * 5.6, y * 2.3))
        p.path((-2.8, 0), (2.8, 0), width=1.5)
        p.path((-2.8, -1.15), (-2.8, 1.15), width=1.45)
        p.path((2.8, -1.15), (2.8, 1.15), width=1.45)
    elif name == "close":
        p.path((-3.9, -3.9), (3.9, 3.9), width=1.65)
        p.path((-3.9, 3.9), (3.9, -3.9), width=1.65)
    elif name == "search":
        p.ring(-1.25, 1.25, 3.85, width=1.45)
        p.path((1.68, -1.68), (5.35, -5.35), width=1.8)
    elif name == "sliders":
        for y, x in ((3.85, -1.6), (0, 2.10), (-3.85, -.25)):
            p.path((-5.55, y), (5.55, y), width=1.2)
            p.path((x, y - 1.46), (x, y + 1.46), width=2.15)
    elif name == "graphs":
        p.path((-5.5, 4.85), (-5.5, -4.65), (5.55, -4.65), width=1.3)
        p.path((-4.0, -2.25), (-.8, -.65), (1.4, 2.6), (4.65, 3.4), width=1.45)
        p.dot(-.8, -.65, .86)
        p.dot(4.65, 3.4, .86)
    elif name in ("prev", "next"):
        d = -1.0 if name == "prev" else 1.0
        p.fill((-2.9 * d, -4.2), (-2.9 * d, 4.2), (2.4 * d, 0))
        p.path((4.65 * d, -4.3), (4.65 * d, 4.3), width=1.5)
    elif name == "file":
        p.path((-4.1, -5.55), (4.1, -5.55), (4.1, 2.25), (1.0, 5.55), (-4.1, 5.55), width=1.45, closed=True)
        p.path((.95, 5.4), (.95, 2.12), (4.0, 2.12), width=1.25)
        p.path((-1.95, -.6), (1.85, -.6), width=1.15)
        p.path((-1.95, -2.6), (1.85, -2.6), width=1.15)
    elif name == "fit":
        p.path((-5.65, -3.15), (-5.65, 3.15))
        p.path((5.65, -3.15), (5.65, 3.15))
        p.path((-3.75, 0), (3.75, 0), width=1.45)
        p.path((-1.42, -2.15), (-3.75, 0), (-1.42, 2.15), width=1.35)
        p.path((1.42, -2.15), (3.75, 0), (1.42, 2.15), width=1.35)
    elif name == "snap":
        p.path((-4.1, 4.65), (-4.1, -.5), *_arc(0, -.5, 4.1, 4.2, 200, 360, 10), (4.1, 4.65), width=1.55)
        p.path((-5.0, 2.35), (-3.2, 2.35), width=1.4)
        p.path((3.2, 2.35), (5.0, 2.35), width=1.4)
    elif name in ("expand", "collapse"):
        # Paired vertical chevrons, apart for expand and facing in for collapse.
        d = 1.0 if name == "expand" else -1.0
        p.path((-3.7, 3.00 - d * 1.65), (0, 3.00 + d * 1.9), (3.7, 3.00 - d * 1.65), width=1.55)
        p.path((-3.7, -3.00 + d * 1.65), (0, -3.00 - d * 1.9), (3.7, -3.00 + d * 1.65), width=1.55)
    elif name == "reset":
        p.path(*_arc(0, 0, 4.7, 4.7, 161, 465, 16), width=1.5)
        p.path((-4.6, 4.8), (-4.6, 1.28), (-1.30, 1.28), width=1.55)
    elif name == "options":
        for x in (-4.05, 0, 4.05):
            p.dot(x, 0, 1.2)
    return tuple(p.verts)


_GPU_BATCHES = {}


def icon(shader, name, x, y, size, col):
    """Draw centered at (x, y), using a flat UNIFORM_COLOR shader and the caller's blend/scissor state.

    Size is the complete 16-unit box in screen pixels, not a radius. Scale it by the caller's
    current UI factor for HiDPI; the same GPU mesh is reused at every size.
    """
    if name not in ICON_NAMES or size <= 0:
        return False
    batch = _GPU_BATCHES.get(name)
    if batch is None:
        batch = batch_for_shader(shader, "TRIS", {"pos": _mesh(name)})
        _GPU_BATCHES[name] = batch
    with gpu.matrix.push_pop():
        gpu.matrix.translate((float(x), float(y), 0.0))
        gpu.matrix.scale_uniform(float(size) / 16.0)
        shader.bind()
        shader.uniform_float("color", col if len(col) == 4 else (*col, 1.0))
        batch.draw(shader)
    return True


def clear_gpu_cache():
    """Release cached geometry when the owning add-on unregisters."""
    _GPU_BATCHES.clear()
