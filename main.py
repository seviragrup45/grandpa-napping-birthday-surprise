#!/usr/bin/env python3
"""Deterministically render 'Grandpa Napping Through His Own Birthday Surprise'.

Uses only the Python 3 standard library. Renders internally at 2048x2048 with
a custom software rasterizer, downsamples 2x to 1024x1024 RGB, and writes a
compressed PNG to /output/entry.png (or $MAKEFUN_OUTPUT_DIR/entry.png).
"""

from __future__ import annotations

import math
import os
import random
import struct
import zlib
from pathlib import Path

OUT_SIZE = 1024
SCALE = 2
W = OUT_SIZE * SCALE  # 2048
H = OUT_SIZE * SCALE  # 2048

Color = tuple[int, int, int]
Point = tuple[float, float]

# Warm espresso ink outline for crisp storybook contrast without harsh pure black
INK: Color = (44, 26, 18)
SOFT_INK: Color = (78, 48, 34)
CREAM_HL: Color = (255, 248, 228)


def clamp_byte(v: float) -> int:
    if v <= 0:
        return 0
    if v >= 255:
        return 255
    return int(v)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def lerp_color(c1: Color, c2: Color, t: float) -> Color:
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def scale_color(c: Color, factor: float) -> Color:
    return (
        clamp_byte(c[0] * factor),
        clamp_byte(c[1] * factor),
        clamp_byte(c[2] * factor),
    )


def bezier_quad(p0: Point, p1: Point, p2: Point, steps: int = 24) -> list[Point]:
    pts: list[Point] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append(
            (
                mt * mt * p0[0] + 2.0 * mt * t * p1[0] + t * t * p2[0],
                mt * mt * p0[1] + 2.0 * mt * t * p1[1] + t * t * p2[1],
            )
        )
    return pts


def bezier_cubic(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = 28) -> list[Point]:
    pts: list[Point] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        pts.append(
            (
                mt * mt * mt * p0[0]
                + 3.0 * mt * mt * t * p1[0]
                + 3.0 * mt * t * t * p2[0]
                + t * t * t * p3[0],
                mt * mt * mt * p0[1]
                + 3.0 * mt * mt * t * p1[1]
                + 3.0 * mt * t * t * p2[1]
                + t * t * t * p3[1],
            )
        )
    return pts


def ellipse_polygon(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    angle: float = 0.0,
    segments: int = 44,
) -> list[Point]:
    ca = math.cos(angle)
    sa = math.sin(angle)
    pts: list[Point] = []
    step = math.tau / segments
    for i in range(segments):
        a = i * step
        lx = math.cos(a) * rx
        ly = math.sin(a) * ry
        pts.append((cx + lx * ca - ly * sa, cy + lx * sa + ly * ca))
    return pts


def rounded_rect_polygon(
    x: float,
    y: float,
    w: float,
    h: float,
    r: float,
    corner_segs: int = 8,
) -> list[Point]:
    r = max(0.0, min(r, w * 0.5, h * 0.5))
    if r == 0.0:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    pts: list[Point] = []
    corners = [
        (x + w - r, y + r, -math.pi * 0.5, 0.0),
        (x + w - r, y + h - r, 0.0, math.pi * 0.5),
        (x + r, y + h - r, math.pi * 0.5, math.pi),
        (x + r, y + r, math.pi, math.pi * 1.5),
    ]
    for cx, cy, a0, a1 in corners:
        for i in range(corner_segs + 1):
            a = a0 + (a1 - a0) * (i / corner_segs)
            pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    return pts


def _scanline_spans(pts: list[Point], h: int) -> dict[int, list[tuple[int, int]]]:
    """Compute horizontal scanline spans for a polygon (even-odd rule)."""
    n = len(pts)
    if n < 3:
        return {}
    min_y = max(0, int(math.floor(min(p[1] for p in pts))))
    max_y = min(h - 1, int(math.ceil(max(p[1] for p in pts))))
    if max_y < min_y:
        return {}
    edges: list[tuple[float, float, float, float]] = []
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        if y1 == y2:
            continue
        if y1 > y2:
            x1, y1, x2, y2 = x2, y2, x1, y1
        edges.append((y1, y2, x1, (x2 - x1) / (y2 - y1)))
    if not edges:
        return {}
    spans: dict[int, list[tuple[int, int]]] = {}
    for yy in range(min_y, max_y + 1):
        sy = yy + 0.5
        xs: list[float] = []
        for y1, y2, x1, inv_s in edges:
            if y1 <= sy < y2:
                xs.append(x1 + (sy - y1) * inv_s)
        if len(xs) >= 2:
            xs.sort()
            row_spans: list[tuple[int, int]] = []
            for i in range(0, len(xs) - 1, 2):
                a, b = int(round(xs[i])), int(round(xs[i + 1]))
                if b > a:
                    row_spans.append((a, b))
            if row_spans:
                spans[yy] = row_spans
    return spans


def _intersect_span(a0: int, a1: int, b0: int, b1: int) -> tuple[int, int] | None:
    lo = a0 if a0 > b0 else b0
    hi = a1 if a1 < b1 else b1
    return (lo, hi) if hi > lo else None


class Canvas:
    """Fast scanline RGB software rasterizer backed by a bytearray."""

    def __init__(self, width: int, height: int, bg: Color = (245, 224, 185)) -> None:
        self.w = width
        self.h = height
        self.stride = width * 3
        self.buf = bytearray(bytes(bg) * (width * height))

    def _fill_span(self, y: int, x0: int, x1: int, col_b: bytes) -> None:
        if y < 0 or y >= self.h:
            return
        if x0 < 0:
            x0 = 0
        if x1 > self.w:
            x1 = self.w
        if x1 <= x0:
            return
        off = y * self.stride
        self.buf[off + x0 * 3 : off + x1 * 3] = col_b * (x1 - x0)

    def _blend_span(self, y: int, x0: int, x1: int, r: int, g: int, b: int, alpha_256: int) -> None:
        if y < 0 or y >= self.h or alpha_256 <= 0:
            return
        if x0 < 0:
            x0 = 0
        if x1 > self.w:
            x1 = self.w
        if x1 <= x0:
            return
        inv = 256 - alpha_256
        buf = self.buf
        idx = y * self.stride + x0 * 3
        end = y * self.stride + x1 * 3
        ar = r * alpha_256
        ag = g * alpha_256
        ab = b * alpha_256
        while idx < end:
            buf[idx] = (buf[idx] * inv + ar) >> 8
            buf[idx + 1] = (buf[idx + 1] * inv + ag) >> 8
            buf[idx + 2] = (buf[idx + 2] * inv + ab) >> 8
            idx += 3

    def fill_rect(self, x: float, y: float, w: float, h: float, color: Color, alpha: float = 1.0) -> None:
        x0 = max(0, int(math.floor(x)))
        x1 = min(self.w, int(math.ceil(x + w)))
        y0 = max(0, int(math.floor(y)))
        y1 = min(self.h, int(math.ceil(y + h)))
        if x1 <= x0 or y1 <= y0 or alpha <= 0:
            return
        if alpha >= 1.0:
            row = bytes(color) * (x1 - x0)
            stride = self.stride
            buf = self.buf
            xs = x0 * 3
            xe = x1 * 3
            for yy in range(y0, y1):
                off = yy * stride
                buf[off + xs : off + xe] = row
        else:
            r, g, b = color
            a256 = int(alpha * 256)
            for yy in range(y0, y1):
                self._blend_span(yy, x0, x1, r, g, b, a256)

    def fill_linear_gradient_v(
        self, x: float, y: float, w: float, h: float, c_top: Color, c_bot: Color
    ) -> None:
        x0 = max(0, int(math.floor(x)))
        x1 = min(self.w, int(math.ceil(x + w)))
        y0 = max(0, int(math.floor(y)))
        y1 = min(self.h, int(math.ceil(y + h)))
        if x1 <= x0 or y1 <= y0:
            return
        span = x1 - x0
        denom = max(1.0, h - 1.0)
        stride = self.stride
        buf = self.buf
        xs = x0 * 3
        xe = x1 * 3
        for yy in range(y0, y1):
            col = lerp_color(c_top, c_bot, (yy - y) / denom)
            off = yy * stride
            buf[off + xs : off + xe] = bytes(col) * span

    def fill_polygon(self, pts: list[Point], color: Color, alpha: float = 1.0) -> None:
        if len(pts) < 3 or alpha <= 0.0:
            return
        spans = _scanline_spans(pts, self.h)
        col_b = bytes(color)
        r, g, b = color
        a256 = int(alpha * 256)
        fill_span = self._fill_span
        blend_span = self._blend_span
        if a256 >= 256:
            for yy, row in spans.items():
                for x0, x1 in row:
                    fill_span(yy, x0, x1, col_b)
        else:
            for yy, row in spans.items():
                for x0, x1 in row:
                    blend_span(yy, x0, x1, r, g, b, a256)

    def fill_polygon_clipped(
        self, pts: list[Point], clip_spans: dict[int, list[tuple[int, int]]], color: Color, alpha: float = 1.0
    ) -> None:
        """Fill polygon strictly inside an existing clip polygon's scanline mask."""
        if len(pts) < 3 or alpha <= 0.0 or not clip_spans:
            return
        spans = _scanline_spans(pts, self.h)
        col_b = bytes(color)
        r, g, b = color
        a256 = int(alpha * 256)
        fill_span = self._fill_span
        blend_span = self._blend_span
        for yy, row in spans.items():
            crow = clip_spans.get(yy)
            if not crow:
                continue
            for x0, x1 in row:
                for c0, c1 in crow:
                    inter = _intersect_span(x0, x1, c0, c1)
                    if inter:
                        if a256 >= 256:
                            fill_span(yy, inter[0], inter[1], col_b)
                        else:
                            blend_span(yy, inter[0], inter[1], r, g, b, a256)

    def fill_circle(self, cx: float, cy: float, r: float, color: Color, alpha: float = 1.0) -> None:
        if r <= 0 or alpha <= 0.0:
            return
        y0 = max(0, int(math.floor(cy - r)))
        y1 = min(self.h - 1, int(math.ceil(cy + r)))
        r2 = r * r
        col_b = bytes(color)
        cr, cg, cb = color
        a256 = int(alpha * 256)
        fill_span = self._fill_span
        blend_span = self._blend_span
        for yy in range(y0, y1 + 1):
            dy = (yy + 0.5) - cy
            rem = r2 - dy * dy
            if rem <= 0:
                continue
            dx = math.sqrt(rem)
            x0, x1 = int(round(cx - dx)), int(round(cx + dx))
            if a256 >= 256:
                fill_span(yy, x0, x1, col_b)
            else:
                blend_span(yy, x0, x1, cr, cg, cb, a256)

    def fill_ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        color: Color,
        angle: float = 0.0,
        alpha: float = 1.0,
    ) -> None:
        if rx <= 0 or ry <= 0 or alpha <= 0.0:
            return
        if abs(angle) < 1e-4:
            y0 = max(0, int(math.floor(cy - ry)))
            y1 = min(self.h - 1, int(math.ceil(cy + ry)))
            col_b = bytes(color)
            cr, cg, cb = color
            a256 = int(alpha * 256)
            fill_span = self._fill_span
            blend_span = self._blend_span
            inv_ry2 = 1.0 / (ry * ry)
            for yy in range(y0, y1 + 1):
                dy = (yy + 0.5) - cy
                t = 1.0 - dy * dy * inv_ry2
                if t <= 0:
                    continue
                dx = rx * math.sqrt(t)
                x0, x1 = int(round(cx - dx)), int(round(cx + dx))
                if a256 >= 256:
                    fill_span(yy, x0, x1, col_b)
                else:
                    blend_span(yy, x0, x1, cr, cg, cb, a256)
        else:
            segs = max(28, min(64, int(max(rx, ry) * 0.25)))
            self.fill_polygon(ellipse_polygon(cx, cy, rx, ry, angle, segs), color, alpha)

    def fill_outlined_ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        fill: Color,
        stroke: Color = INK,
        stroke_w: float = 7.0,
        angle: float = 0.0,
    ) -> None:
        self.fill_ellipse(cx, cy, rx + stroke_w, ry + stroke_w, stroke, angle)
        self.fill_ellipse(cx, cy, rx, ry, fill, angle)

    def fill_outlined_circle(
        self,
        cx: float,
        cy: float,
        r: float,
        fill: Color,
        stroke: Color = INK,
        stroke_w: float = 7.0,
    ) -> None:
        self.fill_circle(cx, cy, r + stroke_w, stroke)
        self.fill_circle(cx, cy, r, fill)

    def fill_rounded_rect(
        self, x: float, y: float, w: float, h: float, r: float, color: Color, alpha: float = 1.0
    ) -> None:
        self.fill_polygon(rounded_rect_polygon(x, y, w, h, r, 8), color, alpha)

    def fill_outlined_rounded_rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        r: float,
        fill: Color,
        stroke: Color = INK,
        stroke_w: float = 7.0,
    ) -> None:
        self.fill_rounded_rect(x - stroke_w, y - stroke_w, w + stroke_w * 2, h + stroke_w * 2, r + stroke_w, stroke)
        self.fill_rounded_rect(x, y, w, h, r, fill)

    def draw_capsule(
        self, x1: float, y1: float, x2: float, y2: float, width: float, color: Color, alpha: float = 1.0
    ) -> None:
        r = width * 0.5
        if r <= 0.0 or alpha <= 0.0:
            return
        dx, dy = x2 - x1, y2 - y1
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            self.fill_circle(x1, y1, r, color, alpha)
            return
        nx, ny = -dy / dist * r, dx / dist * r
        poly = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
        self.fill_polygon(poly, color, alpha)
        self.fill_circle(x1, y1, r, color, alpha)
        self.fill_circle(x2, y2, r, color, alpha)

    def stroke_polyline(
        self, pts: list[Point], width: float, color: Color, closed: bool = False, alpha: float = 1.0
    ) -> None:
        n = len(pts)
        if n < 2 or alpha <= 0.0:
            return
        end = n if closed else n - 1
        for i in range(end):
            p1, p2 = pts[i], pts[(i + 1) % n]
            self.draw_capsule(p1[0], p1[1], p2[0], p2[1], width, color, alpha)

    def stroke_polyline_clipped(
        self,
        pts: list[Point],
        width: float,
        color: Color,
        clip_spans: dict[int, list[tuple[int, int]]],
        alpha: float = 1.0,
    ) -> None:
        """Stroke a polyline strictly inside a clip mask (for clean plaid/stripes)."""
        r = width * 0.5
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            dx, dy = x2 - x1, y2 - y1
            dist = math.hypot(dx, dy)
            if dist < 1e-3:
                continue
            nx, ny = -dy / dist * r, dx / dist * r
            poly = [(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)]
            self.fill_polygon_clipped(poly, clip_spans, color, alpha)

    def fill_outlined_polygon(
        self, pts: list[Point], fill: Color, stroke: Color = INK, stroke_w: float = 7.0
    ) -> None:
        self.fill_polygon(pts, fill)
        self.stroke_polyline(pts, stroke_w, stroke, closed=True)

    def draw_radial_glow(
        self,
        cx: float,
        cy: float,
        radius: float,
        color: Color,
        max_alpha: float,
        power: float = 1.6,
        additive: bool = False,
    ) -> None:
        if radius <= 0 or max_alpha <= 0:
            return
        x0 = max(0, int(math.floor(cx - radius)))
        x1 = min(self.w, int(math.ceil(cx + radius)))
        y0 = max(0, int(math.floor(cy - radius)))
        y1 = min(self.h, int(math.ceil(cy + radius)))
        if x1 <= x0 or y1 <= y0:
            return
        cr, cg, cb = color
        inv_r = 1.0 / radius
        buf = self.buf
        stride = self.stride
        r2 = radius * radius
        for yy in range(y0, y1):
            dy = (yy + 0.5) - cy
            dy2 = dy * dy
            if dy2 >= r2:
                continue
            max_dx = math.sqrt(r2 - dy2)
            lx0 = max(x0, int(math.floor(cx - max_dx)))
            lx1 = min(x1, int(math.ceil(cx + max_dx)))
            off = yy * stride + lx0 * 3
            for xx in range(lx0, lx1):
                dx = (xx + 0.5) - cx
                d = math.sqrt(dx * dx + dy2) * inv_r
                if d < 1.0:
                    a = max_alpha * ((1.0 - d) ** power)
                    if additive:
                        nr = buf[off] + int(cr * a)
                        ng = buf[off + 1] + int(cg * a)
                        nb = buf[off + 2] + int(cb * a)
                        buf[off] = 255 if nr > 255 else nr
                        buf[off + 1] = 255 if ng > 255 else ng
                        buf[off + 2] = 255 if nb > 255 else nb
                    else:
                        ia = 1.0 - a
                        buf[off] = int(buf[off] * ia + cr * a)
                        buf[off + 1] = int(buf[off + 1] * ia + cg * a)
                        buf[off + 2] = int(buf[off + 2] * ia + cb * a)
                off += 3

    def apply_vignette(self, color: Color, strength: float = 0.24) -> None:
        buf = self.buf
        stride = self.stride
        cr, cg, cb = color
        cx, cy = self.w * 0.5, self.h * 0.48
        inv_rx, inv_ry = 1.0 / (self.w * 0.72), 1.0 / (self.h * 0.72)
        for yy in range(0, self.h, 2):
            dy = (yy - cy) * inv_ry
            dy2 = dy * dy
            row_off = yy * stride
            row_off2 = (yy + 1) * stride
            for xx in range(0, self.w, 2):
                dx = (xx - cx) * inv_rx
                d2 = dx * dx + dy2
                if d2 > 0.38:
                    t = min(1.0, (d2 - 0.38) / 1.02)
                    a = strength * t * t
                    ia = 1.0 - a
                    idx = row_off + xx * 3
                    buf[idx] = int(buf[idx] * ia + cr * a)
                    buf[idx + 1] = int(buf[idx + 1] * ia + cg * a)
                    buf[idx + 2] = int(buf[idx + 2] * ia + cb * a)
                    buf[idx + 3] = int(buf[idx + 3] * ia + cr * a)
                    buf[idx + 4] = int(buf[idx + 4] * ia + cg * a)
                    buf[idx + 5] = int(buf[idx + 5] * ia + cb * a)
                    idx2 = row_off2 + xx * 3
                    buf[idx2] = int(buf[idx2] * ia + cr * a)
                    buf[idx2 + 1] = int(buf[idx2 + 1] * ia + cg * a)
                    buf[idx2 + 2] = int(buf[idx2 + 2] * ia + cb * a)
                    buf[idx2 + 3] = int(buf[idx2 + 3] * ia + cr * a)
                    buf[idx2 + 4] = int(buf[idx2 + 4] * ia + cg * a)
                    buf[idx2 + 5] = int(buf[idx2 + 5] * ia + cb * a)

    def downsample_2x(self) -> bytearray:
        out_w, out_h = self.w // 2, self.h // 2
        out = bytearray(out_w * out_h * 3)
        buf = self.buf
        stride = self.stride
        out_stride = out_w * 3
        for y in range(out_h):
            r0 = (y * 2) * stride
            r1 = r0 + stride
            dst = y * out_stride
            for x in range(out_w):
                s = x * 6
                i0, i1 = r0 + s, r1 + s
                out[dst] = (buf[i0] + buf[i0 + 3] + buf[i1] + buf[i1 + 3]) >> 2
                out[dst + 1] = (buf[i0 + 1] + buf[i0 + 4] + buf[i1 + 1] + buf[i1 + 4]) >> 2
                out[dst + 2] = (buf[i0 + 2] + buf[i0 + 5] + buf[i1 + 2] + buf[i1 + 5]) >> 2
                dst += 3
        return out


def encode_png(width: int, height: int, rgb: bytes | bytearray) -> bytes:
    """Encode RGB buffer into a valid PNG using Sub filtering and zlib."""
    stride = width * 3
    raw = bytearray((stride + 1) * height)
    dst = 0
    for y in range(height):
        raw[dst] = 1  # Sub filter
        dst += 1
        src = y * stride
        raw[dst] = rgb[src]
        raw[dst + 1] = rgb[src + 1]
        raw[dst + 2] = rgb[src + 2]
        dst += 3
        for x in range(3, stride):
            raw[dst] = (rgb[src + x] - rgb[src + x - 3]) & 0xFF
            dst += 1

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


# ---------------------------------------------------------------------------
# Reusable Illustration Components
# ---------------------------------------------------------------------------

def draw_gaze_eye(
    c: Canvas,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    target: Point,
    angle: float = 0.0,
    pupil_r: float = 15.0,
    iris_col: Color = (68, 48, 34),
    glasses_col: Color | None = None,
) -> None:
    """Expressive eye whose pupil locks directly onto the gag (target point)."""
    if glasses_col is not None:
        c.fill_outlined_circle(cx, cy, max(rx, ry) + 6, (254, 252, 246), glasses_col, 8)
    else:
        c.fill_outlined_ellipse(cx, cy, rx, ry, (254, 252, 246), INK, 6, angle)

    dx = target[0] - cx
    dy = target[1] - cy
    dist = math.hypot(dx, dy) or 1.0
    max_ox = max(2.0, rx - pupil_r - 3.0)
    max_oy = max(2.0, ry - pupil_r - 4.0)
    px = cx + (dx / dist) * min(max_ox, dist * 0.045)
    py = cy + (dy / dist) * min(max_oy, dist * 0.045)

    c.fill_circle(px, py, pupil_r, iris_col)
    c.fill_circle(px, py, pupil_r * 0.56, (30, 20, 16))
    c.fill_circle(px + pupil_r * 0.32, py - pupil_r * 0.34, pupil_r * 0.32, (255, 255, 255))


def draw_sweat_drop(c: Canvas, cx: float, cy: float, size: float, angle: float = 0.0) -> None:
    ca, sa = math.cos(angle), math.sin(angle)

    def xf(lx: float, ly: float) -> Point:
        return (cx + lx * ca - ly * sa, cy + lx * sa + ly * ca)

    pts = [
        xf(0, -size),
        xf(size * 0.62, size * 0.12),
        xf(size * 0.48, size * 0.62),
        xf(0, size * 0.82),
        xf(-size * 0.48, size * 0.62),
        xf(-size * 0.62, size * 0.12),
    ]
    c.fill_outlined_polygon(pts, (148, 218, 244), (48, 92, 126), 5)
    c.fill_ellipse(*xf(-size * 0.18, size * 0.16), size * 0.14, size * 0.24, (238, 252, 255), angle + 0.3)


def draw_party_hat(
    c: Canvas,
    cx: float,
    base_y: float,
    width: float,
    height: float,
    angle: float,
    base_color: Color,
    accent_color: Color,
    pom_color: Color,
    pattern: str = "stripes",
    stroke_w: float = 7.0,
) -> None:
    ca, sa = math.cos(angle), math.sin(angle)

    def xform(lx: float, ly: float) -> Point:
        return (cx + lx * ca - ly * sa, base_y + lx * sa + ly * ca)

    hw = width * 0.5
    cone = [xform(-hw, 0), xform(hw, 0), xform(0, -height)]
    clip = _scanline_spans(cone, c.h)
    c.fill_polygon(cone, base_color)

    if pattern == "stripes":
        for t0, t1 in [(0.18, 0.34), (0.48, 0.64), (0.76, 0.88)]:
            band = [
                xform(-hw * 1.1, -height * t0),
                xform(hw * 1.1, -height * t0),
                xform(hw * 1.1, -height * t1),
                xform(-hw * 1.1, -height * t1),
            ]
            c.fill_polygon_clipped(band, clip, accent_color)
    elif pattern == "dots":
        for lx, ly, dr in [
            (-hw * 0.38, -height * 0.22, width * 0.088),
            (hw * 0.28, -height * 0.24, width * 0.088),
            (-hw * 0.10, -height * 0.48, width * 0.082),
            (hw * 0.18, -height * 0.58, width * 0.070),
            (-hw * 0.02, -height * 0.76, width * 0.062),
        ]:
            px, py = xform(lx, ly)
            c.fill_polygon_clipped(ellipse_polygon(px, py, dr, dr, 0.0, 22), clip, accent_color)

    # Volume shading right side & bright rim highlight left side
    shade = [xform(hw * 0.06, 0), xform(hw * 1.1, 0), xform(0, -height * 1.05)]
    c.fill_polygon_clipped(shade, clip, (36, 18, 12), alpha=0.16)
    hl_p0, hl_p1 = xform(-hw * 0.70, -height * 0.14), xform(-hw * 0.16, -height * 0.76)
    c.stroke_polyline_clipped([hl_p0, hl_p1], width * 0.06, CREAM_HL, clip, alpha=0.72)

    c.stroke_polyline(cone, stroke_w, INK, closed=True)

    # Fluffy scalloped base trim
    trim_r = width * 0.088
    for i in range(6):
        t = i / 5.0
        px, py = xform(lerp(-hw * 0.90, hw * 0.90, t), 4)
        c.fill_outlined_circle(px, py, trim_r, pom_color, INK, stroke_w * 0.62)

    # Fluffy tip pom-pom
    tx, ty = xform(0, -height - width * 0.04)
    c.fill_outlined_circle(tx, ty, width * 0.17, pom_color, INK, stroke_w * 0.85)
    c.fill_circle(tx - width * 0.045, ty - width * 0.045, width * 0.07, scale_color(pom_color, 1.15))


def draw_shush_hand(
    c: Canvas, cx: float, cy: float, scale: float, angle: float, skin: Color, stroke_w: float = 6.5
) -> None:
    """Cute illustrated hand with raised index finger pressed gently to lips."""
    ca, sa = math.cos(angle), math.sin(angle)

    def pt(lx: float, ly: float) -> Point:
        return (cx + lx * scale * ca - ly * scale * sa, cy + lx * scale * sa + ly * scale * ca)

    # Index finger silhouette + fill
    c.draw_capsule(*pt(0, 6), *pt(0, -82), 34 * scale + stroke_w * 2, INK)
    c.draw_capsule(*pt(0, 6), *pt(0, -82), 34 * scale, skin)
    c.fill_ellipse(*pt(0, -78), 10 * scale, 11 * scale, (254, 232, 218), angle)
    # Soft knuckle crease
    c.draw_capsule(*pt(-8, -36), *pt(8, -36), 3.5 * scale, SOFT_INK)

    # Palm
    c.fill_outlined_ellipse(*pt(0, 32), 40 * scale, 38 * scale, skin, INK, stroke_w, angle)
    # Three neatly curled fingers
    for fx, fy, rx, ry in [(-28, 22, 16, 19), (28, 22, 16, 19), (34, 42, 15, 17)]:
        c.fill_outlined_ellipse(*pt(fx, fy), rx * scale, ry * scale, skin, INK, stroke_w * 0.82, angle)
    # Tucked thumb
    c.fill_outlined_ellipse(*pt(-30, 42), 20 * scale, 14 * scale, skin, INK, stroke_w * 0.78, angle + 0.35)


def draw_flat_hand(
    c: Canvas, cx: float, cy: float, scale: float, angle: float, skin: Color, stroke_w: float = 6.0
) -> None:
    """Open hand held flat against mouth or waving gently 'keep it down!'."""
    ca, sa = math.cos(angle), math.sin(angle)

    def pt(lx: float, ly: float) -> Point:
        return (cx + lx * scale * ca - ly * scale * sa, cy + lx * scale * sa + ly * scale * ca)

    for lx, ly, length in [(-31, -24, 46), (-11, -38, 56), (11, -38, 56), (31, -24, 44)]:
        p0, p1 = pt(lx, ly + length * 0.5), pt(lx, ly - length * 0.5)
        c.draw_capsule(p0[0], p0[1], p1[0], p1[1], 23 * scale + stroke_w * 2, INK)
        c.draw_capsule(p0[0], p0[1], p1[0], p1[1], 23 * scale, skin)
    c.draw_capsule(*pt(-38, 16), *pt(-64, -10), 23 * scale + stroke_w * 2, INK)
    c.draw_capsule(*pt(-38, 16), *pt(-64, -10), 23 * scale, skin)
    c.fill_outlined_ellipse(*pt(0, 18), 44 * scale, 40 * scale, skin, INK, stroke_w, angle)


def draw_sleeved_arm(
    c: Canvas,
    p0: Point,
    p1: Point,
    p2: Point,
    width: float,
    sleeve_col: Color,
    cuff_col: Color | None = None,
    stroke_w: float = 8.0,
) -> None:
    """Seamless two-segment bent arm with zero ugly elbow ring seams!"""
    pts = [p0, p1, p2]
    c.stroke_polyline(pts, width + stroke_w * 2, INK)
    c.stroke_polyline(pts, width, sleeve_col)
    if cuff_col is not None:
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        d = math.hypot(dx, dy) or 1.0
        ux, uy = dx / d, dy / d
        c.draw_capsule(p2[0] - ux * 16, p2[1] - uy * 16, p2[0] - ux * 4, p2[1] - uy * 4, width + 4, INK)
        c.draw_capsule(p2[0] - ux * 14, p2[1] - uy * 14, p2[0] - ux * 6, p2[1] - uy * 6, width - 8, cuff_col)


def draw_background(c: Canvas) -> None:
    # Sunlit warm honey-cream living-room wall
    c.fill_linear_gradient_v(0, 0, W, 1340, (249, 227, 184), (232, 190, 128))
    for x in range(0, W, 108 * 2):
        c.fill_rect(x, 0, 108, 1340, (226, 183, 121), alpha=0.55)

    # Big warm lamp/sun halo directly behind Grandpa's head so he acts as focal bullseye!
    c.draw_radial_glow(1024, 650, 1120, (255, 246, 218), 0.56, power=1.45)

    # Subtle cozy low-contrast wainscoting paneling
    c.fill_linear_gradient_v(0, 1260, W, 320, (168, 110, 68), (128, 78, 44))
    c.fill_rect(0, 1240, W, 36, (196, 140, 88))
    c.fill_rect(0, 1235, W, 8, (112, 68, 38))
    c.fill_rect(0, 1274, W, 8, (94, 54, 30))
    for px in range(0, W, 196):
        c.fill_rect(px + 22, 1304, 152, 224, (146, 92, 54))
        c.fill_rect(px + 30, 1312, 136, 208, (160, 104, 62))
        c.fill_rect(px + 18, 1300, 160, 6, (104, 62, 34))
        c.fill_rect(px + 18, 1522, 160, 6, (190, 134, 84))

    # Baseboard
    c.fill_rect(0, 1556, W, 52, (112, 68, 38))
    c.fill_rect(0, 1550, W, 8, (184, 128, 80))

    # Warm honey-oak floor planks
    c.fill_linear_gradient_v(0, 1606, W, 442, (196, 136, 82), (148, 96, 52))
    for py in [1670, 1742, 1824, 1916, 2012]:
        c.fill_rect(0, py, W, 5, (118, 72, 38))
    for y0, y1, xs in [
        (1606, 1670, [320, 980, 1610]),
        (1670, 1742, [190, 740, 1340, 1890]),
        (1742, 1824, [520, 1120, 1740]),
        (1824, 1916, [260, 860, 1480]),
        (1916, 2048, [640, 1260, 1820]),
    ]:
        for sx in xs:
            c.fill_rect(sx, y0, 5, y1 - y0, (118, 72, 38))

    # Soft braided rug centered beneath Grandpa's armchair
    c.fill_ellipse(1024, 1838, 765, 200, (82, 46, 24), alpha=0.32)
    c.fill_outlined_ellipse(1024, 1818, 725, 184, (202, 82, 58), SOFT_INK, 5)
    c.fill_ellipse(1024, 1818, 628, 156, (238, 190, 82))
    c.fill_ellipse(1024, 1818, 530, 130, (74, 134, 122))
    c.fill_ellipse(1024, 1818, 428, 102, (244, 226, 190))
    c.fill_ellipse(1024, 1818, 326, 76, (202, 82, 58))
    c.fill_ellipse(1024, 1818, 218, 50, (238, 190, 82))


def draw_bunting(c: Canvas) -> None:
    # Slightly higher, graceful arc so Grandpa's rising Zzz sit in clean luminous air!
    def qpt(t: float) -> Point:
        mt = 1.0 - t
        return (
            mt * mt * (-40) + 2 * mt * t * 1024 + t * t * 2088,
            mt * mt * 96 + 2 * mt * t * 308 + t * t * 96,
        )

    rope = [qpt(i / 44.0) for i in range(45)]
    c.stroke_polyline(rope, 10, (118, 68, 38))
    c.stroke_polyline(rope, 5, (238, 208, 152))

    colors = [
        (229, 86, 74),   # coral red
        (246, 192, 54),  # sunny gold
        (56, 156, 154),  # bright teal
        (248, 234, 202), # cream
        (102, 178, 118), # fresh sage
        (238, 138, 68),  # tangerine
    ]
    num_flags = 13
    for i in range(num_flags):
        t0 = 0.04 + i * (0.92 / num_flags)
        t1 = t0 + (0.92 / num_flags) * 0.84
        tm = (t0 + t1) * 0.5
        p0, p1, pm = qpt(t0), qpt(t1), qpt(tm)
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        ln = math.hypot(dx, dy)
        nx, ny = -dy / ln, dx / ln
        tip = (pm[0] + nx * 124, pm[1] + ny * 124)
        col = colors[i % len(colors)]
        c.fill_outlined_polygon([p0, p1, tip], col, INK, 6)
        c.fill_circle(pm[0] + nx * 56, pm[1] + ny * 56, 9, scale_color(col, 1.22))


def draw_balloon(
    c: Canvas, cx: float, cy: float, rx: float, ry: float, angle: float, color: Color, string_target: Point
) -> None:
    ca, sa = math.cos(angle), math.sin(angle)
    kx = cx - sa * (ry + 8)
    ky = cy + ca * (ry + 8)
    string_pts = bezier_cubic(
        (kx, ky),
        (kx + math.sin(cx * 0.02) * 32, ky + 95),
        (string_target[0] - math.sin(cx * 0.02) * 28, string_target[1] - 78),
        string_target,
        steps=24,
    )
    c.stroke_polyline(string_pts, 5, (94, 62, 46))

    knot = [(kx, ky - 8), (kx - 15 * ca, ky + 16 * ca), (kx + 15 * ca, ky + 16 * ca)]
    c.fill_outlined_polygon(knot, scale_color(color, 0.82), INK, 5)
    c.fill_outlined_ellipse(cx, cy, rx, ry, color, INK, 7, angle)

    shx = cx + rx * 0.16 * ca - ry * 0.18 * sa
    shy = cy + rx * 0.16 * sa + ry * 0.18 * ca
    c.fill_ellipse(shx, shy, rx * 0.80, ry * 0.80, scale_color(color, 0.86), angle, alpha=0.55)
    hx = cx - rx * 0.10 * ca + ry * 0.10 * sa
    hy = cy - rx * 0.10 * sa - ry * 0.10 * ca
    c.fill_ellipse(hx, hy, rx * 0.72, ry * 0.72, color, angle)

    gx = cx - rx * 0.36 * ca + ry * 0.32 * sa
    gy = cy - rx * 0.36 * sa - ry * 0.32 * ca
    c.fill_ellipse(gx, gy, rx * 0.18, ry * 0.34, (255, 250, 240), angle - 0.35, alpha=0.80)
    gx2 = cx - rx * 0.22 * ca - ry * 0.08 * sa
    gy2 = cy - rx * 0.22 * sa + ry * 0.08 * ca
    c.fill_circle(gx2, gy2, rx * 0.08, (255, 250, 240), alpha=0.68)


def draw_streamers_behind_balloons(c: Canvas) -> None:
    streamers = [
        ([(42, 18), (195, 195), (65, 365), (218, 520)], (232, 86, 74)),
        ([(470, 0), (595, 145), (485, 255), (610, 385)], (246, 196, 58)),
        ([(1998, 22), (1855, 195), (1975, 370), (1825, 535)], (62, 166, 162)),
        ([(1570, 0), (1448, 138), (1565, 248), (1445, 375)], (232, 92, 108)),
    ]
    for pts, col in streamers:
        curve = bezier_cubic(pts[0], pts[1], pts[2], pts[3], steps=32)
        c.stroke_polyline(curve, 20, INK)
        c.stroke_polyline(curve, 12, col)


def draw_balloons_corners(c: Canvas) -> None:
    # Tightly clustered outer top corners framing Grandpa cleanly!
    draw_balloon(c, 342, 195, 106, 126, 0.22, (246, 196, 56), (270, 525))
    draw_balloon(c, 168, 152, 118, 140, -0.18, (232, 86, 72), (210, 530))
    draw_balloon(c, 456, 98, 90, 108, 0.34, (64, 168, 164), (365, 445))
    draw_balloon(c, 68, 348, 94, 112, -0.26, (242, 136, 152), (160, 650))

    draw_balloon(c, 1712, 192, 106, 126, -0.22, (62, 166, 162), (1785, 525))
    draw_balloon(c, 1882, 150, 120, 142, 0.16, (232, 86, 72), (1838, 530))
    draw_balloon(c, 1592, 100, 90, 108, -0.32, (246, 196, 56), (1695, 445))
    draw_balloon(c, 1982, 352, 94, 112, 0.26, (112, 184, 122), (1890, 650))


def draw_dad_left(c: Canvas) -> None:
    """Dad leaning wide-eyed behind left wingback, grounded down the side edge!"""
    skin: Color = (242, 192, 158)
    shirt: Color = (58, 92, 134)
    cuff: Color = (232, 224, 206)
    hair_col: Color = (92, 58, 38)
    grandpa_target: Point = (1036.0, 765.0)

    # Smooth rounded shoulders & torso extending neatly past left edge behind Grandma
    shoulder_l = bezier_quad((0, 910), (110, 725), (272, 742), 14)
    shoulder_r = bezier_quad((398, 748), (496, 780), (528, 960), 12)
    torso = shoulder_l + [(398, 748)] + shoulder_r + [(520, 1480), (0, 1480)]
    c.fill_outlined_polygon(torso, shirt, INK, 8)
    # Shirt collar & neat modest tie peek
    c.fill_outlined_polygon([(272, 742), (398, 758), (344, 888)], (248, 242, 230), INK, 6)
    c.fill_outlined_polygon([(328, 774), (354, 778), (344, 878)], (202, 76, 62), INK, 5)

    hx, hy = 352.0, 628.0
    tilt = 0.20
    ca, sa = math.cos(tilt), math.sin(tilt)

    def dp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    # Neck
    c.fill_outlined_rounded_rect(282, 710, 92, 86, 26, skin, INK, 7)

    # Ears & hair back
    c.fill_outlined_ellipse(*dp(-132, 0), 28, 38, skin, INK, 7, tilt)
    c.fill_outlined_ellipse(*dp(132, 0), 28, 38, skin, INK, 7, tilt)
    c.fill_outlined_ellipse(*dp(0, -68), 140, 108, hair_col, INK, 8, tilt)

    # Head
    c.fill_outlined_ellipse(hx, hy, 128, 144, skin, INK, 8, tilt)
    # Clean swept hair fringe
    c.fill_outlined_ellipse(*dp(-22, -108), 118, 52, hair_col, INK, 7, tilt - 0.14)
    c.fill_ellipse(*dp(58, -96), 72, 40, hair_col, tilt + 0.25)

    # Panicked wide eyes locked directly on Grandpa!
    for side in (-1, 1):
        ex, ey = dp(side * 46, -12)
        draw_gaze_eye(c, ex, ey, 34, 40, grandpa_target, tilt, 15.0)
        eb0, eb1, eb2 = dp(side * 22, -68), dp(side * 52, -92), dp(side * 82, -66)
        c.stroke_polyline(bezier_quad(eb0, eb1, eb2, 12), 14, hair_col)

    # Nervous sweat drop on temple!
    draw_sweat_drop(c, *dp(-102, -48), 22, -0.25)

    # Blush & nose
    c.draw_radial_glow(*dp(-78, 30), 38, (236, 122, 112), 0.44)
    c.draw_radial_glow(*dp(78, 30), 38, (236, 122, 112), 0.44)
    c.fill_outlined_ellipse(*dp(2, 20), 21, 23, (228, 162, 130), INK, 6, tilt)

    # Seamless bent sleeves coming UP from Dad's shoulders to BOTH hands over mouth!
    draw_sleeved_arm(c, (158, 868), (168, 762), dp(-48, 82), 70, shirt, cuff, 8)
    draw_sleeved_arm(c, (445, 922), (464, 792), dp(58, 88), 70, shirt, cuff, 8)
    draw_flat_hand(c, *dp(-38, 66), 0.90, tilt + 0.56, skin, 6.0)
    draw_flat_hand(c, *dp(42, 66), 0.90, tilt - 0.56, skin, 6.0)

    # Striped blue & gold party hat
    draw_party_hat(
        c,
        *dp(-6, -138),
        width=168,
        height=225,
        angle=tilt - 0.16,
        base_color=(52, 146, 178),
        accent_color=(248, 206, 72),
        pom_color=(242, 102, 84),
        pattern="stripes",
        stroke_w=7.0,
    )


def draw_mom_right(c: Canvas) -> None:
    """Mom leaning anxiously from right wingback, finger to lips + waving 'quiet!'."""
    skin: Color = (244, 198, 166)
    sweater: Color = (128, 76, 122)
    cuff: Color = (246, 236, 216)
    hair_col: Color = (84, 48, 32)
    grandpa_target: Point = (1036.0, 765.0)

    # Smooth rounded shoulders & torso extending neatly behind Cake Kid & to right edge
    sh_l = bezier_quad((1505, 1085), (1548, 862), (1685, 862), 14)
    sh_r = bezier_quad((1760, 866), (1955, 885), (2068, 1045), 14)
    torso = sh_l + [(1760, 866)] + sh_r + [(2068, 1680), (1495, 1680)]
    c.fill_outlined_polygon(torso, sweater, INK, 8)
    # Modest cream collar & soft neckline
    c.fill_outlined_ellipse(1692, 878, 92, 46, cuff, INK, 6, -0.14)

    hx, hy = 1650.0, 728.0
    tilt = -0.17
    ca, sa = math.cos(tilt), math.sin(tilt)

    def mp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    # Neck
    c.fill_outlined_rounded_rect(1640, 818, 86, 86, 26, skin, INK, 7)

    # Chestnut bob hair
    c.fill_outlined_ellipse(*mp(8, 18), 146, 160, hair_col, INK, 8, tilt)
    c.fill_outlined_ellipse(*mp(52, 90), 108, 94, hair_col, INK, 8, tilt)

    # Ears & head
    c.fill_outlined_ellipse(*mp(-120, 4), 24, 34, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(*mp(120, 4), 24, 34, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(hx, hy, 120, 134, skin, INK, 8, tilt)
    c.fill_outlined_ellipse(*mp(-34, -92), 104, 48, hair_col, INK, 7, tilt - 0.25)
    c.fill_ellipse(*mp(58, -82), 82, 52, hair_col, tilt + 0.35)

    # Rosy cheeks
    c.draw_radial_glow(*mp(-72, 26), 40, (238, 120, 114), 0.48)
    c.draw_radial_glow(*mp(72, 26), 40, (238, 120, 114), 0.48)

    # Surprised wide eyes locked directly onto Grandpa!
    for side in (-1, 1):
        ex, ey = mp(side * 44, -8)
        draw_gaze_eye(c, ex, ey, 30, 36, grandpa_target, tilt, 14.5)
        eb0, eb1, eb2 = mp(side * 20, -56), mp(side * 46, -78), mp(side * 72, -54)
        c.stroke_polyline(bezier_quad(eb0, eb1, eb2, 10), 10, hair_col)

    draw_sweat_drop(c, *mp(98, -42), 20, 0.22)

    # Nose & hushed mouth
    c.fill_outlined_ellipse(*mp(-2, 22), 18, 16, (232, 166, 136), INK, 5, tilt)
    c.fill_outlined_ellipse(*mp(-2, 68), 16, 20, (162, 52, 58), INK, 5, tilt)

    # Right arm gracefully bent up waving "keep it down!" + subtle hush motion arcs!
    draw_sleeved_arm(c, (1868, 962), (1925, 922), (1898, 818), 64, sweater, cuff, 8)
    draw_flat_hand(c, 1892, 782, 0.84, -0.34, skin, 6.0)
    # Motion ticks around waving hand
    c.stroke_polyline(bezier_quad((1952, 742), (1972, 768), (1964, 798), 10), 6, SOFT_INK)
    c.stroke_polyline(bezier_quad((1976, 736), (1998, 768), (1988, 804), 10), 5, SOFT_INK)

    # Left arm bent cleanly up with finger straight to lips ("SHHH!")
    draw_sleeved_arm(c, (1578, 982), (1532, 912), mp(-16, 98), 66, sweater, cuff, 8)
    draw_shush_hand(c, *mp(-4, 68), 0.94, tilt + 0.10, skin, 6.5)

    # Polka-dot teal & gold party hat
    draw_party_hat(
        c,
        *mp(16, -122),
        width=158,
        height=212,
        angle=tilt + 0.24,
        base_color=(56, 152, 148),
        accent_color=(248, 206, 72),
        pom_color=(232, 92, 82),
        pattern="dots",
        stroke_w=7.0,
    )


def draw_armchair_and_grandpa(c: Canvas) -> None:
    cx = 1024.0

    # Ground contact shadow under chair
    c.fill_ellipse(cx, 1798, 608, 122, (46, 26, 16), alpha=0.35)

    # Turned wooden legs
    c.fill_outlined_rounded_rect(584, 1656, 76, 134, 16, (108, 62, 34), INK, 7)
    c.fill_outlined_rounded_rect(1388, 1656, 76, 134, 16, (108, 62, 34), INK, 7)

    chair_main: Color = (44, 112, 108)
    chair_light: Color = (68, 144, 138)
    chair_dark: Color = (28, 76, 74)

    # Wingbacks
    left_wing = [(526, 1122), (496, 680), (546, 514), (658, 452), (748, 512), (748, 1142)]
    right_wing = [(1522, 1122), (1552, 680), (1502, 514), (1390, 452), (1300, 512), (1300, 1142)]
    c.fill_outlined_polygon(left_wing, chair_dark, INK, 9)
    c.fill_outlined_polygon(right_wing, chair_dark, INK, 9)
    c.fill_ellipse(616, 782, 74, 242, chair_main, -0.08)
    c.fill_ellipse(1432, 782, 74, 242, chair_main, 0.08)

    # Plush arched wingback backrest
    c.fill_outlined_rounded_rect(612, 412, 824, 920, 168, chair_main, INK, 9)
    c.fill_ellipse(1024, 516, 345, 92, chair_light, 0.0, alpha=0.52)
    for bx, by in [(790, 628), (1258, 628), (1024, 540), (790, 880), (1258, 880)]:
        c.fill_circle(bx, by, 22, chair_dark, alpha=0.55)
        c.fill_outlined_circle(bx, by, 13, chair_light, INK, 5)
    c.stroke_polyline(bezier_quad((652, 578), (1024, 346), (1396, 578), 30), 12, chair_light)

    # Cream lace antimacassar headrest cloth
    c.fill_outlined_rounded_rect(760, 428, 528, 175, 42, (246, 234, 206), SOFT_INK, 5)
    for lx in range(792, 1265, 58):
        c.fill_circle(lx, 600, 18, (246, 234, 206))

    # Seat base & cushion
    c.fill_outlined_rounded_rect(514, 1262, 1020, 416, 68, chair_dark, INK, 9)
    c.fill_outlined_rounded_rect(612, 1185, 824, 346, 76, chair_main, INK, 8)
    c.fill_ellipse(1024, 1272, 345, 58, chair_light, alpha=0.38)

    # Soft contact shadow behind Grandpa
    c.fill_ellipse(1024, 865, 300, 342, (20, 46, 44), alpha=0.38)

    # Warm golden rim bounce light from the birthday cake on right edge of chair!
    c.draw_radial_glow(1450, 1380, 320, (255, 206, 104), 0.24, power=1.8, additive=True)

    # ---- GRANDPA SLIPPERS & COZY SOCKS ----
    c.fill_ellipse(835, 1796, 124, 36, (44, 24, 14), alpha=0.30)
    c.fill_ellipse(1215, 1796, 124, 36, (44, 24, 14), alpha=0.30)
    c.fill_outlined_rounded_rect(784, 1605, 96, 120, 28, (96, 114, 92), INK, 6)
    c.fill_outlined_rounded_rect(1168, 1605, 96, 120, 28, (96, 114, 92), INK, 6)
    # Corduroy trouser cuffs peeking above socks
    c.fill_outlined_rounded_rect(768, 1582, 128, 62, 22, (118, 92, 68), INK, 6)
    c.fill_outlined_rounded_rect(1152, 1582, 128, 62, 22, (118, 92, 68), INK, 6)
    # Warm brown felt slippers with fluffy cream shearling collars!
    c.fill_outlined_ellipse(835, 1752, 118, 62, (114, 68, 38), INK, 8, -0.18)
    c.fill_outlined_ellipse(835, 1736, 92, 42, (148, 94, 56), INK, 5, -0.18)
    c.fill_outlined_ellipse(825, 1708, 68, 28, (244, 234, 210), INK, 4, -0.18)
    c.fill_outlined_ellipse(1215, 1752, 118, 62, (114, 68, 38), INK, 8, 0.18)
    c.fill_outlined_ellipse(1215, 1736, 92, 42, (148, 94, 56), INK, 5, 0.18)
    c.fill_outlined_ellipse(1225, 1708, 68, 28, (244, 234, 210), INK, 4, 0.18)

    # ---- GRANDPA'S SEAMLESS COZY CARDIGAN TORSO & ARMS ----
    cardigan: Color = (238, 224, 194)
    cardigan_sh: Color = (212, 194, 160)

    # Pass 1: Thick unified INK silhouette for torso + bent arms (ZERO shoulder seam lines!)
    c.fill_ellipse(1024, 1172, 366, 284, INK)
    c.stroke_polyline([(748, 1086), (734, 1244), (912, 1308)], 136, INK)
    c.stroke_polyline([(1300, 1086), (1314, 1244), (1136, 1310)], 136, INK)

    # Pass 2: Smooth unified cardigan fill
    c.fill_ellipse(1024, 1172, 356, 274, cardigan)
    c.fill_ellipse(1024, 1264, 288, 165, cardigan_sh, alpha=0.55)
    c.stroke_polyline([(748, 1086), (734, 1244), (912, 1308)], 118, cardigan)
    c.stroke_polyline([(1300, 1086), (1314, 1244), (1136, 1310)], 118, cardigan)

    # Subtle fabric elbow fold lines (picture-book charm!)
    c.stroke_polyline(bezier_quad((776, 1180), (802, 1212), (792, 1246), 10), 6, SOFT_INK)
    c.stroke_polyline(bezier_quad((1272, 1180), (1246, 1212), (1256, 1246), 10), 6, SOFT_INK)

    # Ribbed cardigan cuffs
    c.draw_capsule(888, 1270, 898, 1338, 108, INK)
    c.draw_capsule(888, 1270, 898, 1338, 92, cardigan_sh)
    c.draw_capsule(1160, 1272, 1150, 1340, 108, INK)
    c.draw_capsule(1160, 1272, 1150, 1340, 92, cardigan_sh)

    # Modest collared shirt V-neck & cozy buttons
    shirt_v = [(942, 965), (1106, 965), (1024, 1165)]
    c.fill_outlined_polygon(shirt_v, (186, 134, 92), INK, 6)
    c.draw_capsule(942, 975, 1008, 1186, 22, (250, 240, 218))
    c.draw_capsule(1106, 975, 1040, 1186, 22, (250, 240, 218))
    c.stroke_polyline([(948, 980), (1024, 1175), (1100, 980)], 7, INK)
    for by in [1202, 1262]:
        c.fill_outlined_circle(1024, by, 13, (112, 72, 42), INK, 4)

    # ---- COZY CLIPPED PLAID LAP BLANKET WITH FRINGE TASSELS ----
    blanket = [
        (648, 1292),
        (824, 1236),
        (1024, 1258),
        (1224, 1236),
        (1400, 1296),
        (1426, 1524),
        (1358, 1656),
        (1176, 1632),
        (1024, 1678),
        (868, 1636),
        (690, 1658),
        (622, 1516),
    ]
    b_clip = _scanline_spans(blanket, c.h)
    c.fill_polygon(blanket, (226, 162, 56))
    # Clipped terracotta & cream plaid stripes (strictly inside contour!)
    for sy in [1365, 1510]:
        pts = bezier_quad((610, sy + 24), (1024, sy - 28), (1440, sy + 22), steps=24)
        c.stroke_polyline_clipped(pts, 48, (194, 84, 56), b_clip)
        c.stroke_polyline_clipped(pts, 14, (248, 234, 200), b_clip)
    for sx in [815, 1024, 1235]:
        pts = bezier_quad((sx - 12, 1220), (sx + 10, 1455), (sx - 6, 1690), steps=18)
        c.stroke_polyline_clipped(pts, 40, (194, 84, 56), b_clip)
        c.stroke_polyline_clipped(pts, 12, (248, 234, 200), b_clip)
    # Soft drape shadows left & right edges + fold curve
    c.stroke_polyline_clipped(
        bezier_quad((662, 1280), (656, 1480), (694, 1660), 16), 44, (112, 58, 24), b_clip, alpha=0.22
    )
    c.stroke_polyline_clipped(
        bezier_quad((1388, 1280), (1394, 1480), (1354, 1660), 16), 44, (112, 58, 24), b_clip, alpha=0.22
    )
    c.stroke_polyline_clipped(
        bezier_quad((735, 1418), (1024, 1478), (1325, 1420), 20), 12, (118, 66, 28), b_clip, alpha=0.50
    )
    # Cream tassel fringe along bottom hem!
    fringe_pts = [(708, 1656), (762, 1648), (816, 1642), (918, 1646), (972, 1662), (1024, 1676), (1076, 1662), (1130, 1646), (1232, 1642), (1286, 1648), (1340, 1656)]
    for fx, fy in fringe_pts:
        c.draw_capsule(fx, fy, fx, fy + 26, 14, INK)
        c.draw_capsule(fx, fy, fx, fy + 24, 8, (246, 234, 204))
    c.stroke_polyline(blanket, 9, INK, closed=True)

    # Rolled wingback armrests flanking Grandpa
    c.fill_outlined_rounded_rect(474, 1070, 224, 240, 105, chair_light, INK, 9)
    c.fill_ellipse(586, 1142, 74, 42, (94, 168, 162), alpha=0.45)
    c.fill_outlined_rounded_rect(1350, 1070, 224, 240, 105, chair_light, INK, 9)
    c.fill_ellipse(1462, 1142, 74, 42, (94, 168, 162), alpha=0.45)
    c.fill_outlined_rounded_rect(490, 1246, 186, 368, 52, chair_main, INK, 9)
    c.fill_outlined_rounded_rect(1372, 1246, 186, 368, 52, chair_main, INK, 9)

    # Grandpa's warm cozy folded hands resting atop the blanket
    c.fill_ellipse(936, 1344, 70, 44, (112, 58, 24), alpha=0.25)
    c.fill_ellipse(1112, 1346, 70, 44, (112, 58, 24), alpha=0.25)
    for hx, hy, ang, sg in [(934, 1326, 0.22, 1), (1112, 1328, -0.22, -1)]:
        c.fill_outlined_ellipse(hx, hy, 68, 48, (244, 196, 164), INK, 7, ang)
        # Cute rounded curled fingers peeking warmly
        for oy in (-18, 0, 18):
            c.fill_outlined_ellipse(hx + 44 * sg, hy + oy, 22, 12, (244, 196, 164), INK, 5, ang)
        # Soft thumb on top
        c.fill_outlined_ellipse(hx + 8 * sg, hy - 28, 26, 14, (244, 196, 164), INK, 5, ang - 0.35 * sg)

    # ---- GRANDPA'S HEAD (hilariously tilted, fast asleep!) ----
    hx, hy = 1036.0, 768.0
    tilt = 0.14
    ca, sa = math.cos(tilt), math.sin(tilt)

    def hp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    # Neck
    c.fill_outlined_rounded_rect(960, 916, 136, 102, 42, (232, 178, 144), INK, 7)

    # Ears
    elx, ely = hp(-214, -4)
    erx, ery = hp(214, -4)
    c.fill_outlined_ellipse(elx, ely, 46, 62, (242, 190, 156), INK, 8, tilt - 0.15)
    c.fill_ellipse(elx + 6, ely, 22, 34, (216, 152, 122), tilt - 0.15)
    c.fill_outlined_ellipse(erx, ery, 46, 62, (242, 190, 156), INK, 8, tilt + 0.15)
    c.fill_ellipse(erx - 6, ery, 22, 34, (216, 152, 122), tilt + 0.15)

    # Fluffy cloud-like white side hair (merged cleanly inside!)
    hair_puffs = [
        (-196, -86, 66), (-216, -22, 56), (196, -86, 66), (216, -22, 56),
        (-146, -158, 62), (146, -158, 62), (-74, -196, 56), (74, -196, 56),
    ]
    for lx, ly, r in hair_puffs:
        c.fill_circle(*hp(lx, ly), r + 7, INK)
    for lx, ly, r in hair_puffs:
        c.fill_circle(*hp(lx, ly), r, (247, 244, 238))

    # Head base
    c.fill_outlined_ellipse(hx, hy, 206, 228, (248, 202, 168), INK, 9, tilt)
    c.fill_ellipse(*hp(-28, -96), 118, 64, (254, 226, 200), tilt, alpha=0.65)
    # Sleepy forehead chuckle lines
    c.stroke_polyline(bezier_quad(hp(-48, -138), hp(0, -148), hp(48, -138), 10), 4, (206, 154, 126))
    # Rosy sleepy cheeks
    c.draw_radial_glow(*hp(-114, 34), 68, (238, 122, 108), 0.56, power=1.5)
    c.draw_radial_glow(*hp(114, 34), 68, (238, 122, 108), 0.56, power=1.5)

    # Full fluffy white beard (two-pass merged contour for pure picture-book polish!)
    beard_puffs = [
        (0, 158, 134, 108), (-112, 114, 92, 82), (112, 114, 92, 82),
        (-164, 58, 64, 66), (164, 58, 64, 66),
        (-72, 208, 86, 74), (72, 208, 86, 74), (0, 238, 92, 68),
    ]
    for lx, ly, rx, ry in beard_puffs:
        c.fill_ellipse(*hp(lx, ly), rx + 7, ry + 7, INK, tilt)
    for lx, ly, rx, ry in beard_puffs:
        c.fill_ellipse(*hp(lx, ly), rx, ry, (248, 245, 240), tilt)
    c.fill_ellipse(*hp(0, 238), 126, 42, (214, 212, 208), tilt, alpha=0.52)

    # Wide open snoring mouth!
    c.fill_outlined_ellipse(*hp(0, 112), 62, 54, (96, 32, 32), INK, 7, tilt)
    c.fill_ellipse(*hp(2, 136), 38, 26, (216, 94, 94), tilt)
    c.fill_ellipse(*hp(0, 74), 36, 16, (252, 248, 240), tilt)

    # Bushy white mustache slightly lifted by the snore!
    c.fill_outlined_ellipse(*hp(-56, 60), 68, 34, (252, 249, 244), INK, 7, tilt - 0.30)
    c.fill_outlined_ellipse(*hp(56, 60), 68, 34, (252, 249, 244), INK, 7, tilt + 0.30)
    c.fill_ellipse(*hp(-52, 58), 58, 26, (252, 249, 244), tilt - 0.30)
    c.fill_ellipse(*hp(52, 58), 58, 26, (252, 249, 244), tilt + 0.30)

    # Round rosy nose
    c.fill_outlined_ellipse(*hp(0, 20), 45, 38, (238, 148, 124), INK, 7, tilt)
    c.fill_ellipse(*hp(-14, 10), 15, 10, (255, 216, 200), tilt - 0.3)

    # Peaceful closed eyes
    for side in (-1, 1):
        p0, p1, p2 = hp(side * 38, -28), hp(side * 78, 8), hp(side * 116, -26)
        c.stroke_polyline(bezier_quad(p0, p1, p2, 18), 11, INK)
        c.draw_capsule(*hp(side * 114, -22), *hp(side * 128, -14), 6, INK)

    # Bushy relaxed white eyebrows
    for side in (-1, 1):
        eb = bezier_quad(hp(side * 32, -82), hp(side * 76, -106), hp(side * 120, -76), 16)
        c.stroke_polyline(eb, 34, INK)
        c.stroke_polyline(eb, 22, (252, 249, 244))

    # Elastic hat string neatly hugging the OUTSIDE LEFT edge of Grandpa's face (NOT crossing his eyes/nose!)
    strap = bezier_quad(hp(-172, -106), hp(-216, 10), hp(-164, 118), steps=18)
    c.stroke_polyline(strap, 7, (226, 214, 192))
    c.stroke_polyline(strap, 3, (124, 106, 88))

    # Party hat SLIPPED hilariously sideways onto Grandpa's left side!
    draw_party_hat(
        c,
        *hp(-124, -158),
        width=218,
        height=282,
        angle=tilt - 0.78,
        base_color=(224, 66, 58),
        accent_color=(248, 202, 62),
        pom_color=(250, 214, 76),
        pattern="stripes",
        stroke_w=8.0,
    )


def draw_grandma_left(c: Canvas) -> None:
    """Sweet Grandma grounded on the left, leaning warmly onto chair wing, shushing!"""
    skin: Color = (246, 198, 166)
    cardigan: Color = (206, 84, 92)
    cuff: Color = (248, 238, 218)
    hair_col: Color = (224, 222, 220)
    grandpa_target: Point = (1036.0, 765.0)

    # Modest dark navy skirt & rounded cardigan extending smoothly to bottom frame!
    skirt = [(142, 1680), (542, 1680), (528, 2065), (118, 2065)]
    c.fill_outlined_polygon(skirt, (62, 74, 98), INK, 8)
    sh_l = bezier_quad((126, 1445), (178, 1176), (345, 1168), 14)
    sh_r = bezier_quad((472, 1178), (586, 1218), (602, 1455), 14)
    torso = sh_l + [(472, 1178)] + sh_r + [(562, 1732), (130, 1732)]
    c.fill_outlined_polygon(torso, cardigan, INK, 8)
    # Cozy cardigan button hem trim
    c.draw_capsule(136, 1720, 556, 1720, 18, scale_color(cardigan, 0.84))
    # Modest cream blouse collar & pearls
    c.fill_outlined_ellipse(416, 1184, 94, 62, cuff, INK, 6, 0.14)
    for px, py in [(360, 1218), (390, 1230), (420, 1234), (450, 1228), (476, 1212)]:
        c.fill_outlined_circle(px, py, 10, (252, 248, 240), INK, 4)

    # Grandma's other hand resting lovingly on the rolled teal wingback arm!
    c.fill_outlined_ellipse(562, 1106, 42, 30, skin, INK, 6, 0.20)
    for ox in (-16, 0, 16):
        c.draw_capsule(552 + ox, 1106, 566 + ox, 1126, 4.5, SOFT_INK)

    hx, hy = 434.0, 1020.0
    tilt = 0.14
    ca, sa = math.cos(tilt), math.sin(tilt)

    def gp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    # Neck
    c.fill_outlined_rounded_rect(376, 1106, 84, 86, 26, skin, INK, 7)

    # Silver bun & hair
    c.fill_outlined_circle(*gp(-58, -142), 62, hair_col, INK, 8)
    c.fill_outlined_ellipse(*gp(0, -60), 138, 112, hair_col, INK, 8, tilt)
    c.fill_outlined_ellipse(*gp(-126, 2), 26, 36, skin, INK, 7, tilt)
    c.fill_outlined_ellipse(*gp(126, 2), 26, 36, skin, INK, 7, tilt)
    c.fill_outlined_ellipse(hx, hy, 124, 138, skin, INK, 8, tilt)
    for lx, ly, r in [(-82, -92, 42), (-32, -108, 46), (26, -106, 46), (76, -86, 40)]:
        c.fill_outlined_circle(*gp(lx, ly), r, hair_col, INK, 6)

    c.draw_radial_glow(*gp(-74, 28), 44, (238, 118, 112), 0.54)
    c.draw_radial_glow(*gp(74, 28), 44, (238, 118, 112), 0.54)

    # Gold-rim glasses with gaze locked RIGHT onto Grandpa!
    for side in (-1, 1):
        ex, ey = gp(side * 46, -8)
        draw_gaze_eye(c, ex, ey, 33, 33, grandpa_target, tilt, 14.5, (58, 46, 40), (196, 148, 62))
        eb0, eb1, eb2 = gp(side * 22, -56), gp(side * 48, -76), gp(side * 76, -56)
        c.stroke_polyline(bezier_quad(eb0, eb1, eb2, 10), 9, (132, 128, 124))
    c.draw_capsule(*gp(-8, -8), *gp(8, -8), 7, (196, 148, 62))

    # Nose & tight hushed O mouth
    c.fill_outlined_ellipse(*gp(2, 26), 20, 18, (234, 168, 138), INK, 6, tilt)
    c.fill_outlined_ellipse(*gp(2, 74), 18, 22, (154, 52, 56), INK, 5, tilt)

    # Seamless cardigan arm raised gracefully to lips!
    draw_sleeved_arm(c, (478, 1288), (528, 1222), gp(22, 106), 68, cardigan, cuff, 8)
    draw_shush_hand(c, *gp(6, 76), 1.02, tilt - 0.12, skin, 6.5)

    # Pink polka-dot party hat
    draw_party_hat(
        c,
        *gp(28, -124),
        width=158,
        height=206,
        angle=tilt + 0.25,
        base_color=(232, 118, 146),
        accent_color=(254, 240, 206),
        pom_color=(246, 206, 84),
        pattern="dots",
        stroke_w=7.0,
    )


def draw_kid_left(c: Canvas) -> None:
    """Adorable little kid grounded lower-left, holding unblown party horn in right hand, shushing!"""
    skin: Color = (246, 202, 168)
    sweater: Color = (84, 146, 102)
    cream: Color = (244, 234, 208)
    hair_col: Color = (146, 92, 48)
    grandpa_target: Point = (1036.0, 765.0)

    # Rounded cozy toddler torso cropped smoothly at bottom edge
    sh_l = bezier_quad((18, 1865), (42, 1656), (178, 1648), 14)
    sh_r = bezier_quad((286, 1654), (398, 1682), (416, 1885), 14)
    torso = sh_l + [(286, 1654)] + sh_r + [(406, 2065), (12, 2065)]
    t_clip = _scanline_spans(torso, c.h)
    c.fill_polygon(torso, sweater)
    for sy in [1728, 1812, 1898, 1984]:
        c.stroke_polyline_clipped(
            bezier_quad((8, sy - 10), (220, sy + 16), (430, sy - 10), 14), 24, cream, t_clip
        )
    c.stroke_polyline(torso, 8, INK, closed=True)
    # Crewneck collar
    c.fill_outlined_ellipse(228, 1654, 74, 42, cream, INK, 6, 0.14)

    hx, hy = 248.0, 1512.0
    tilt = 0.16
    ca, sa = math.cos(tilt), math.sin(tilt)

    def kp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    # Hair back, ears, round head, curly bangs
    c.fill_outlined_ellipse(*kp(-4, -36), 124, 108, hair_col, INK, 8, tilt)
    c.fill_outlined_ellipse(*kp(-112, 6), 24, 30, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(*kp(112, 6), 24, 30, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(hx, hy, 114, 116, skin, INK, 8, tilt)
    for lx, ly, r in [(-72, -74, 38), (-22, -88, 42), (32, -86, 40), (76, -68, 34)]:
        c.fill_outlined_circle(*kp(lx, ly), r, hair_col, INK, 6)

    c.draw_radial_glow(*kp(-66, 22), 38, (240, 126, 116), 0.54)
    c.draw_radial_glow(*kp(66, 22), 38, (240, 126, 116), 0.54)

    # Huge sparkling eyes looking UP toward Grandpa!
    for side in (-1, 1):
        ex, ey = kp(side * 42, -10)
        draw_gaze_eye(c, ex, ey, 30, 34, grandpa_target, tilt, 14.5, (52, 38, 30))
        c.stroke_polyline(
            bezier_quad(kp(side * 20, -56), kp(side * 42, -72), kp(side * 66, -54), 10),
            9,
            hair_col,
        )

    c.fill_outlined_ellipse(*kp(2, 16), 15, 13, (234, 168, 138), INK, 5, tilt)
    c.fill_outlined_ellipse(*kp(2, 54), 14, 16, (162, 56, 58), INK, 5, tilt)

    # Right arm extending slightly forward holding a curled UNBLOWN party blower safely down near chest!
    draw_sleeved_arm(c, (348, 1732), (392, 1762), (376, 1678), 54, sweater, cream, 7)
    hb0 = (376, 1678)
    hb1 = (464, 1632)
    c.draw_capsule(hb0[0], hb0[1], hb1[0], hb1[1], 32, INK)
    c.draw_capsule(hb0[0], hb0[1], hb1[0], hb1[1], 20, (246, 198, 58))
    c.fill_outlined_circle(hb1[0] + 18, hb1[1] - 6, 28, (226, 86, 72), INK, 6)
    c.fill_outlined_circle(hb1[0] + 18, hb1[1] - 6, 13, (246, 198, 58), INK, 4)
    c.fill_outlined_circle(hb0[0], hb0[1], 30, skin, INK, 6)

    # Left arm bent up cleanly in "SHHH!" pose!
    draw_sleeved_arm(c, (118, 1712), (96, 1632), kp(-18, 92), 54, sweater, cream, 7)
    draw_shush_hand(c, *kp(2, 62), 0.78, tilt - 0.14, skin, 6.0)

    # Cute tiny party hat
    draw_party_hat(
        c,
        *kp(-10, -108),
        width=132,
        height=175,
        angle=tilt - 0.22,
        base_color=(244, 184, 52),
        accent_color=(226, 86, 72),
        pom_color=(72, 168, 162),
        pattern="stripes",
        stroke_w=6.5,
    )


def draw_kid_and_cake_right(c: Canvas) -> None:
    """Foreground right: Expressive kid clutching HUGE glowing two-tier birthday cake!"""
    skin: Color = (246, 200, 166)
    shirt: Color = (46, 134, 156)
    cream: Color = (244, 236, 218)
    hair_col: Color = (68, 42, 28)
    grandpa_target: Point = (1036.0, 765.0)

    # Rounded cozy kid torso extending smoothly down behind cake!
    sh_l = bezier_quad((1452, 1525), (1492, 1296), (1638, 1288), 14)
    sh_r = bezier_quad((1752, 1292), (1916, 1322), (1966, 1545), 14)
    torso = sh_l + [(1752, 1292)] + sh_r + [(1986, 2065), (1432, 2065)]
    t_clip = _scanline_spans(torso, c.h)
    c.fill_polygon(torso, shirt)
    for sy in [1365, 1445, 1525, 1605]:
        c.stroke_polyline_clipped(
            bezier_quad((1430, sy + 12), (1700, sy - 10), (1985, sy + 12), 16), 24, cream, t_clip
        )
    c.stroke_polyline(torso, 8, INK, closed=True)
    c.fill_outlined_ellipse(1692, 1298, 74, 38, cream, INK, 6, -0.08)

    # Expressive kid head peeking right above the glowing candles!
    hx, hy = 1692.0, 1178.0
    tilt = -0.12
    ca, sa = math.cos(tilt), math.sin(tilt)

    def kp(lx: float, ly: float) -> Point:
        return (hx + lx * ca - ly * sa, hy + lx * sa + ly * ca)

    c.fill_outlined_ellipse(*kp(0, -34), 132, 114, hair_col, INK, 8, tilt)
    c.fill_outlined_ellipse(*kp(-120, 4), 26, 32, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(*kp(120, 4), 26, 32, skin, INK, 6, tilt)
    c.fill_outlined_ellipse(hx, hy, 120, 124, skin, INK, 8, tilt)
    # Warm golden-orange under-lighting from birthday candles!
    c.draw_radial_glow(*kp(-24, 86), 140, (255, 198, 92), 0.36, additive=True)

    c.fill_outlined_ellipse(*kp(-26, -98), 108, 48, hair_col, INK, 7, tilt - 0.16)
    c.fill_outlined_ellipse(*kp(58, -86), 66, 40, hair_col, INK, 6, tilt + 0.3)

    c.draw_radial_glow(*kp(-72, 26), 42, (240, 122, 112), 0.54)
    c.draw_radial_glow(*kp(72, 26), 42, (240, 122, 112), 0.54)

    # Wide eyes gazing LEFT right at Grandpa!
    for side in (-1, 1):
        ex, ey = kp(side * 44, -10)
        draw_gaze_eye(c, ex, ey, 33, 38, grandpa_target, tilt, 15.5, (44, 32, 24))
        c.stroke_polyline(
            bezier_quad(kp(side * 18, -60), kp(side * 44, -80), kp(side * 70, -58), 10),
            11,
            hair_col,
        )

    c.fill_outlined_ellipse(*kp(-2, 18), 18, 15, (234, 168, 136), INK, 5, tilt)
    # Hilarious tiny hushed "ooo!" mouth holding back a shout!
    c.fill_outlined_ellipse(*kp(-2, 62), 20, 18, (162, 54, 58), INK, 5, tilt)
    c.fill_ellipse(*kp(-2, 54), 12, 6, (252, 248, 240), tilt)

    # Kid's party hat
    draw_party_hat(
        c,
        *kp(20, -118),
        width=156,
        height=205,
        angle=tilt + 0.16,
        base_color=(232, 86, 68),
        accent_color=(248, 208, 74),
        pom_color=(254, 246, 224),
        pattern="stripes",
        stroke_w=7.0,
    )

    # ---- HUGE FOREGROUND BIRTHDAY CAKE ----
    cake_cx = 1565.0
    plate_y = 1858.0

    # Kid's bent sleeves hugging around BOTH sides of the cake naturally from shoulders!
    draw_sleeved_arm(c, (1502, 1468), (1185, 1672), (1216, 1838), 62, shirt, cream, 8)
    draw_sleeved_arm(c, (1896, 1478), (1972, 1684), (1916, 1838), 62, shirt, cream, 8)

    # Warm radiant glow behind candles
    c.draw_radial_glow(cake_cx, 1462, 540, (255, 208, 102), 0.36, power=1.7, additive=True)

    # Cake stand ground shadow & fancy scalloped cream pedestal
    c.fill_ellipse(cake_cx, 1988, 242, 42, (42, 22, 12), alpha=0.40)
    c.fill_outlined_ellipse(cake_cx, 1966, 180, 36, (230, 220, 202), INK, 7)
    c.fill_outlined_rounded_rect(cake_cx - 48, 1872, 96, 98, 24, (246, 238, 224), INK, 7)
    c.fill_outlined_ellipse(cake_cx, plate_y, 388, 76, (224, 214, 196), INK, 8)
    c.fill_outlined_ellipse(cake_cx, plate_y - 12, 364, 62, (252, 248, 238), INK, 6)

    # Kid's hands firmly gripping edges of the scalloped plate!
    c.fill_outlined_ellipse(1216, 1850, 54, 38, skin, INK, 7, 0.25)
    for oy in (-10, 8):
        c.draw_capsule(1234, 1844 + oy, 1258, 1842 + oy, 4.5, SOFT_INK)
    c.fill_outlined_ellipse(1916, 1848, 54, 38, skin, INK, 7, -0.25)
    for oy in (-10, 8):
        c.draw_capsule(1898, 1842 + oy, 1874, 1840 + oy, 4.5, SOFT_INK)

    # Bottom tier (rich chocolate cake with vanilla cream filling)
    t1_x, t1_w, t1_top, t1_bot = cake_cx - 295, 590, 1625, 1825
    c.fill_outlined_ellipse(cake_cx, t1_bot, t1_w * 0.5, 52, (124, 68, 42), INK, 8)
    c.fill_rect(t1_x, t1_top, t1_w, t1_bot - t1_top, (138, 76, 46))
    c.fill_rect(t1_x, t1_top, 112, t1_bot - t1_top, (164, 94, 58))
    c.fill_rect(t1_x + t1_w - 96, t1_top, 96, t1_bot - t1_top, (106, 56, 32))
    c.draw_capsule(t1_x, t1_top, t1_x, t1_bot, 8, INK)
    c.draw_capsule(t1_x + t1_w, t1_top, t1_x + t1_w, t1_bot, 8, INK)
    c.stroke_polyline(
        bezier_quad((t1_x + 4, 1742), (cake_cx, 1796), (t1_x + t1_w - 4, 1742), 26), 28, (252, 232, 188)
    )

    # Strawberry-cream drips on bottom tier
    c.fill_outlined_ellipse(cake_cx, t1_top, t1_w * 0.5 + 8, 54, (246, 172, 182), INK, 8)
    drips = [(-252, 48), (-188, 86), (-118, 54), (-48, 92), (24, 58), (98, 96), (172, 52), (238, 78)]
    for dx, dl in drips:
        c.draw_capsule(cake_cx + dx, t1_top + 6, cake_cx + dx, t1_top + dl, 56, INK)
    for dx, dl in drips:
        c.draw_capsule(cake_cx + dx, t1_top + 6, cake_cx + dx, t1_top + dl, 42, (246, 172, 182))
    c.fill_ellipse(cake_cx, t1_top, t1_w * 0.5 + 2, 46, (252, 194, 202))

    # Whipped cream rosettes around bottom rim
    for i in range(9):
        t = i / 8.0
        rx = lerp(t1_x + 36, t1_x + t1_w - 36, t)
        ry = t1_bot + 16 + math.sin(t * math.pi) * 28
        c.fill_outlined_circle(rx, ry, 28, (254, 246, 230), INK, 6)

    # Top tier (golden vanilla with glossy berry glaze!)
    t2_x, t2_w, t2_top, t2_bot = cake_cx - 196, 392, 1468, 1618
    c.fill_outlined_ellipse(cake_cx, t2_bot, t2_w * 0.5, 40, (238, 224, 194), INK, 7)
    c.fill_rect(t2_x, t2_top, t2_w, t2_bot - t2_top, (248, 234, 204))
    c.fill_rect(t2_x, t2_top, 78, t2_bot - t2_top, (254, 246, 226))
    c.fill_rect(t2_x + t2_w - 72, t2_top, 72, t2_bot - t2_top, (228, 208, 174))
    c.draw_capsule(t2_x, t2_top, t2_x, t2_bot, 8, INK)
    c.draw_capsule(t2_x + t2_w, t2_top, t2_x + t2_w, t2_bot, 8, INK)
    c.fill_outlined_ellipse(cake_cx, t2_top, t2_w * 0.5 + 8, 42, (232, 92, 108), INK, 8)
    for dx, dl in [(-158, 44), (-102, 74), (-42, 48), (18, 78), (82, 46), (144, 68)]:
        c.draw_capsule(cake_cx + dx, t2_top + 6, cake_cx + dx, t2_top + dl, 44, INK)
    for dx, dl in [(-158, 44), (-102, 74), (-42, 48), (18, 78), (82, 46), (144, 68)]:
        c.draw_capsule(cake_cx + dx, t2_top + 6, cake_cx + dx, t2_top + dl, 32, (232, 92, 108))
    c.fill_ellipse(cake_cx, t2_top, t2_w * 0.5 + 2, 34, (244, 118, 132))

    # Colorful sprinkles
    sprinkle_colors = [(248, 206, 62), (72, 176, 172), (254, 248, 232), (232, 92, 82), (124, 192, 118)]
    rng = random.Random(2026)
    for i in range(28):
        sx = cake_cx + rng.uniform(-165, 165)
        sy = t2_top + rng.uniform(-18, 24)
        ang = rng.uniform(0, math.pi)
        c.draw_capsule(
            sx - math.cos(ang) * 9,
            sy - math.sin(ang) * 9,
            sx + math.cos(ang) * 9,
            sy + math.sin(ang) * 9,
            8,
            sprinkle_colors[i % len(sprinkle_colors)],
        )
    for i in range(24):
        sx = cake_cx + rng.uniform(-245, 245)
        sy = t1_top + rng.uniform(14, 34)
        ang = rng.uniform(0, math.pi)
        c.draw_capsule(
            sx - math.cos(ang) * 10,
            sy - math.sin(ang) * 10,
            sx + math.cos(ang) * 10,
            sy + math.sin(ang) * 10,
            9,
            sprinkle_colors[(i + 2) % len(sprinkle_colors)],
        )

    # 5 tall striped birthday candles with bright layered glowing flames
    candle_cols = [
        (68, 172, 168), (246, 196, 64), (232, 92, 82), (98, 178, 112), (146, 118, 188)
    ]
    for i, dx in enumerate([-122, -62, 0, 62, 122]):
        cx = cake_cx + dx
        bot_y = t2_top - 4 + (14 if abs(dx) < 80 else 2)
        h_c = 116 if i == 2 else 102
        top_y = bot_y - h_c
        c.fill_outlined_rounded_rect(cx - 14, top_y, 28, h_c, 8, candle_cols[i], INK, 6)
        for sy in range(int(top_y + 18), int(bot_y - 8), 26):
            c.draw_capsule(cx - 11, sy + 8, cx + 11, sy - 6, 8, (254, 248, 232))
        c.draw_capsule(cx, top_y, cx, top_y - 16, 5, INK)
        fy = top_y - 46
        c.draw_radial_glow(cx, fy, 92, (255, 206, 82), 0.44, power=1.85, additive=True)
        flame_outer = [(cx, fy - 38), (cx + 23, fy + 8), (cx, fy + 30), (cx - 23, fy + 8)]
        c.fill_outlined_polygon(flame_outer, (252, 136, 32), (176, 72, 22), 4)
        c.fill_ellipse(cx, fy + 6, 14, 23, (255, 218, 72))
        c.fill_ellipse(cx, fy + 10, 7, 13, (255, 252, 234))


def draw_confetti(c: Canvas) -> None:
    rng = random.Random(1948)
    palette = [
        (232, 86, 72), (246, 198, 58), (58, 164, 158),
        (244, 138, 156), (104, 182, 118), (254, 244, 214),
    ]
    spots = [
        (110, 425), (235, 315), (370, 415), (510, 355), (585, 245), (155, 595),
        (1920, 430), (1805, 315), (1685, 420), (1545, 345), (1475, 235), (1895, 600),
        (74, 860), (92, 1120), (65, 1365), (1955, 920), (1968, 1180), (1975, 1465),
        (465, 1885), (560, 1955), (690, 1915), (1145, 1968), (1295, 1938), (1965, 1955),
        (760, 295), (960, 225), (1145, 245),
    ]
    for i, (cx, cy) in enumerate(spots):
        col = palette[i % len(palette)]
        ang = rng.uniform(0, math.tau)
        if i % 3 == 0:
            c.fill_outlined_circle(cx, cy, rng.uniform(11, 15), col, INK, 4)
        else:
            w, h = rng.uniform(22, 34), rng.uniform(12, 16)
            ca, sa = math.cos(ang), math.sin(ang)
            hw, hh = w * 0.5, h * 0.5
            poly = [
                (cx - hw * ca + hh * sa, cy - hw * sa - hh * ca),
                (cx + hw * ca + hh * sa, cy + hw * sa - hh * ca),
                (cx + hw * ca - hh * sa, cy + hw * sa + hh * ca),
                (cx - hw * ca - hh * sa, cy - hw * sa + hh * ca),
            ]
            c.fill_outlined_polygon(poly, col, INK, 4)


def draw_z_bold(
    c: Canvas, cx: float, cy: float, size: float, angle: float, fill: Color = (255, 248, 214)
) -> None:
    """Clean, ultra-bold uniform-width Z with crisp rounded espresso outline."""
    ca, sa = math.cos(angle), math.sin(angle)
    hs = size * 0.44

    def xf(lx: float, ly: float) -> Point:
        return (cx + lx * ca - ly * sa, cy + lx * sa + ly * ca)

    path = [xf(-hs, -hs), xf(hs, -hs), xf(-hs, hs), xf(hs, hs)]
    stroke_w = size * 0.25
    outline_w = stroke_w + max(13.0, size * 0.14)
    c.stroke_polyline(path, outline_w, INK)
    c.stroke_polyline(path, stroke_w, fill)


def draw_snore_zzz(c: Canvas) -> None:
    # Warm sunlit cushion glow behind Zzz so they pop instantly against the clean wall!
    c.draw_radial_glow(1248, 488, 200, (255, 248, 222), 0.42, power=1.45)

    # Three bold playful Z's rising cleanly into open space (completely clear of Grandpa's forehead!)
    c.stroke_polyline(bezier_quad((1138, 868), (1162, 846), (1178, 816), 10), 6, SOFT_INK)
    c.stroke_polyline(bezier_quad((1158, 882), (1188, 856), (1208, 822), 10), 5, SOFT_INK)

    draw_z_bold(c, 1188, 608, 68, -0.22, (255, 248, 224))
    draw_z_bold(c, 1244, 488, 94, 0.16, (255, 245, 204))
    draw_z_bold(c, 1344, 352, 128, -0.16, (255, 240, 180))


def render_scene() -> Canvas:
    c = Canvas(W, H, (249, 227, 184))

    # 1. Warm cozy living-room background & braided rug
    draw_background(c)

    # 2. Festive bunting curving high behind Grandpa & streamers behind balloons
    draw_bunting(c)
    draw_streamers_behind_balloons(c)
    draw_balloons_corners(c)
    draw_confetti(c)

    # 3. Back family members leaning from behind wingback
    draw_dad_left(c)
    draw_mom_right(c)

    # 4. Focal center: Wingback armchair + fast-asleep Grandpa
    draw_armchair_and_grandpa(c)

    # 5. Foreground family members grounded cleanly around Grandpa
    draw_grandma_left(c)
    draw_kid_left(c)
    draw_kid_and_cake_right(c)

    # 6. Bold unmistakable Zzz rising cleanly into open space
    draw_snore_zzz(c)

    # 7. Subtle warm vignette focusing attention on the gag
    c.apply_vignette((64, 36, 20), strength=0.25)
    return c


def main() -> None:
    out_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "entry.png"

    canvas = render_scene()
    rgb_1024 = canvas.downsample_2x()
    png_bytes = encode_png(OUT_SIZE, OUT_SIZE, rgb_1024)
    out_path.write_bytes(png_bytes)

    size_bytes = len(png_bytes)
    if size_bytes > 1024 * 1024:
        raise RuntimeError(f"Output PNG exceeds 1 MiB limit: {size_bytes} bytes")
    print(f"Wrote {out_path} ({OUT_SIZE}x{OUT_SIZE} RGB PNG, {size_bytes:,} bytes)")


if __name__ == "__main__":
    main()
