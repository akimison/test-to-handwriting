# coding: utf-8
"""公式手写化（混合方案，C-1）+ 随机性总控接入。

MathJax 的 SVG 里每个字形都是 <path data-c="<hex>" d="...">，位置与缩放由父级
<g transform> 链累加决定，所以不需要自己排版：
  1. 有手写字体字形 -> 用手写字形（真笔迹），垂直按印刷字形墨迹中心对齐，
     水平保持 MathJax 原点（字距不变）；
  2. 字体没有、但笔画表里有 -> 按笔画直接画；
  3. 都没有 -> 印刷轮廓细化出中轴，再按笔宽/起收笔/抖动重描（restroke）；
  4. <rect>（分式线、根号线）-> 带轻微倾斜的笔画线，两端圆头。

覆盖判定必须与该字号 .notdef 掩码逐字节比较：只判「墨迹>0」会把 .notdef 方框
误当成有字形（实测 Caveat 把 ∫∑∏√π 全画成方框）。

随机性：rnd = randomness.resolve() 的结果，rnd['formula'] 里每个 knob 都是
「已乘 level 的 sigma」。level=1 时与阶段 C 输出等价。
"""
import math
import os
import random
import re
import unicodedata

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

from handnote.strokes import COMPOSITES, PEN_STROKES, pen_layer

TAG = re.compile(r'<(/?)([A-Za-z]\w*)([^>]*?)(/?)>')
ATTR = re.compile(r'([\w:-]+)="([^"]*)"')
TR = re.compile(r'(\w+)\s*\(([^)]*)\)')
SKIP = {'title', 'desc', 'style', 'defs', 'metadata'}

_TOK = re.compile(r'([MmLlHhVvCcSsQqTtAaZz])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)')
_ARGC = {'M': 2, 'L': 2, 'T': 2, 'H': 1, 'V': 1, 'C': 6, 'S': 4, 'Q': 4, 'A': 7, 'Z': 0}

MANUAL = {
    0x2212: '-', 0x22C5: '.', 0x2032: "'", 0x2033: '"', 0x2016: '|', 0x2223: '|',
    0x2217: '*', 0x2218: 'o', 0x2219: '.', 0x2216: '\\', 0x2215: '/',
    0x00B7: '.', 0x22C6: '.', 0x2236: ':', 0x2237: '::',
}

IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_F = {'rot_deg': 2.0, 'scale': 0.03, 'shift_em': 0.012, 'baseline_em': 0.0,
      'size': 0.0, 'slant': 0.0, 'bar_slope': 0.012, 'pen_amp': 0.008,
      'restroke_gain': 1.0}


def base_char(cp):
    if cp in MANUAL:
        return MANUAL[cp]
    n = unicodedata.normalize('NFKC', chr(cp))
    return n if len(n) == 1 else chr(cp)


def compose(P, C):
    a, b, c, d, e, f = P
    A, B, Cc, D, E, F = C
    return (a * A + c * B, b * A + d * B, a * Cc + c * D, b * Cc + d * D,
            a * E + c * F + e, b * E + d * F + f)


def apply(M, x, y):
    a, b, c, d, e, f = M
    return (a * x + c * y + e, b * x + d * y + f)


def parse_transform(text):
    M = IDENT
    for name, args in TR.findall(text or ''):
        nums = [float(v) for v in re.split(r'[,\s]+', args.strip()) if v]
        if not nums:
            continue
        if name == 'translate':
            M = compose(M, (1, 0, 0, 1, nums[0], nums[1] if len(nums) > 1 else 0.0))
        elif name == 'scale':
            sx = nums[0]
            sy = nums[1] if len(nums) > 1 else sx
            M = compose(M, (sx, 0, 0, sy, 0, 0))
        elif name == 'matrix' and len(nums) == 6:
            M = compose(M, tuple(nums))
    return M


def walk(svg):
    """按文档顺序返回 [(tag, attrs, 累计变换矩阵)]；跳过 title/desc/style/defs。"""
    out, stack, skipdepth = [], [IDENT], 0
    for m in TAG.finditer(svg):
        close, tag, raw, selfclose = m.group(1), m.group(2), m.group(3), m.group(4)
        if skipdepth:
            if close and tag in SKIP:
                skipdepth -= 1
            elif (not close) and (not selfclose) and tag in SKIP:
                skipdepth += 1
            continue
        if close:
            if len(stack) > 1:
                stack.pop()
            continue
        if tag in SKIP:
            if not selfclose:
                skipdepth += 1
            continue
        attrs = dict(ATTR.findall(raw))
        M = compose(stack[-1], parse_transform(attrs.get('transform', '')))
        out.append((tag, attrs, M))
        if not selfclose:
            stack.append(M)
    return out


def viewbox(svg):
    m = re.search(r'viewBox="([^"]+)"', svg)
    if not m:
        raise ValueError('SVG 缺少 viewBox')
    v = [float(x) for x in re.split(r'[,\s]+', m.group(1).strip()) if x]
    return v[0], v[1], v[2], v[3]


def ink_bbox(mask):
    a = np.asarray(mask) > 0
    if not a.any():
        return None
    ys = np.where(a.any(axis=1))[0]
    xs = np.where(a.any(axis=0))[0]
    return int(xs[0]), int(ys[0]), int(xs[-1]) + 1, int(ys[-1]) + 1


def path_points(d, M, minx, miny, ppu, n_sub=8):
    """把 path 的 d 展平成像素坐标点列，返回 (点列, 是否含弧)。"""
    toks = [(m.group(1), m.group(2)) for m in _TOK.finditer(d or '')]
    i, n = 0, len(toks)
    cx = cy = sx = sy = 0.0
    lastc = None
    cmd = None
    pts = []
    has_arc = False

    def num():
        nonlocal i
        v = float(toks[i][1])
        i += 1
        return v

    def emit(p):
        x, y = apply(M, p[0], p[1])
        pts.append(((x - minx) * ppu, (y - miny) * ppu))

    def quad(p0, c, p1):
        for k in range(n_sub + 1):
            t = k / n_sub
            u = 1 - t
            emit((u * u * p0[0] + 2 * u * t * c[0] + t * t * p1[0],
                  u * u * p0[1] + 2 * u * t * c[1] + t * t * p1[1]))

    def cubic(p0, c1, c2, p1):
        for k in range(n_sub + 1):
            t = k / n_sub
            u = 1 - t
            emit((u ** 3 * p0[0] + 3 * u * u * t * c1[0] + 3 * u * t * t * c2[0] + t ** 3 * p1[0],
                  u ** 3 * p0[1] + 3 * u * u * t * c1[1] + 3 * u * t * t * c2[1] + t ** 3 * p1[1]))

    while i < n:
        if toks[i][0]:
            cmd = toks[i][0]
            i += 1
            if cmd in 'Zz':
                cx, cy = sx, sy
                lastc = None
                continue
        if cmd is None:
            i += 1
            continue
        up = cmd.upper()
        rel = cmd.islower()
        if up == 'A':
            has_arc = True
            for _ in range(7):
                if i < n and not toks[i][0]:
                    num()
            continue
        k = _ARGC[up]
        if i + k > n or any(t[0] for t in toks[i:i + k]):
            break
        a = [num() for _ in range(k)]

        def P(j):
            return (cx + a[j], cy + a[j + 1]) if rel else (a[j], a[j + 1])

        if up == 'M':
            p = P(0)
            emit(p)
            sx, sy = p
            cx, cy = p
            cmd = 'l' if rel else 'L'
            lastc = None
            continue
        if up == 'L':
            p1 = P(0)
            emit((cx, cy)); emit(p1)
            cx, cy = p1
            lastc = None
        elif up == 'H':
            x = (cx + a[0]) if rel else a[0]
            emit((cx, cy)); emit((x, cy))
            cx = x
            lastc = None
        elif up == 'V':
            y = (cy + a[0]) if rel else a[0]
            emit((cx, cy)); emit((cx, y))
            cy = y
            lastc = None
        elif up == 'T':
            p1 = P(0)
            c = (2 * cx - lastc[0], 2 * cy - lastc[1]) if lastc else (cx, cy)
            quad((cx, cy), c, p1)
            cx, cy = p1
            lastc = c
        elif up == 'Q':
            c = P(0); p1 = P(2)
            quad((cx, cy), c, p1)
            cx, cy = p1
            lastc = c
        elif up == 'S':
            p1 = P(2)
            c1 = (2 * cx - lastc[0], 2 * cy - lastc[1]) if lastc else (cx, cy)
            c2 = P(0)
            cubic((cx, cy), c1, c2, p1)
            cx, cy = p1
            lastc = c2
        elif up == 'C':
            c1 = P(0); c2 = P(2); p1 = P(4)
            cubic((cx, cy), c1, c2, p1)
            cx, cy = p1
            lastc = c2
    return pts, has_arc


class _Fonts:
    def __init__(self, path):
        self.path = path
        self.cache = {}
        self.notdef = {}

    def get(self, px):
        k = max(6, int(round(px)))
        if k not in self.cache:
            self.cache[k] = ImageFont.truetype(self.path, k)
        return self.cache[k]

    def has(self, f, ch, key):
        try:
            m = f.getmask(ch)
        except Exception:
            return False
        if m.getbbox() is None:
            return False
        if key not in self.notdef:
            try:
                nd = f.getmask('\uffff')
                self.notdef[key] = (bytes(nd), nd.size)
            except Exception:
                self.notdef[key] = None
        nd = self.notdef[key]
        if nd is not None and bytes(m) == nd[0] and m.size == nd[1]:
            return False
        return True


def _font_layer(f, ch, em):
    W = int(em * 2.6) + 24
    H = int(em * 3.2) + 24
    im = Image.new('L', (W, H), 0)
    ax, ay = em * 0.9, em * 2.2
    ImageDraw.Draw(im).text((ax, ay), ch, font=f, fill=255, anchor='ls')
    return im, ax, ay


def _penpath_layer(ch, em, rng, style, jitter):
    """单线笔画（Hershey）字形图层。

    这是「摆脱印刷体基底」的关键一步：不再贴字体轮廓，而是按笔画序列画线，
    笔画级抖动由 penpath 自己完成（AR(1) 相关噪声 + 每笔仿射 + 起收笔收窄）。
    """
    from handnote import penpath
    if not penpath.has_glyph(ch):
        return None
    got = penpath.render_glyph(ch, em, rng, style=style, jitter=jitter)
    if got is None:
        return None
    im, ax, ay, _info = got
    return im, ax, ay, 'penpath'


def _glyph_layer(ch, em, fonts, rng, jitter, use_pen, pen_amp=0.008,
                 use_penpath=False, pen_style=None):
    if use_penpath:
        lay = _penpath_layer(ch, em, rng, pen_style, jitter)
        if lay is not None:
            return lay
    f = fonts.get(em)
    if fonts.has(f, ch, int(round(em))):
        im, ax, ay = _font_layer(f, ch, em)
        return im, ax, ay, 'font'
    if use_pen and ch in PEN_STROKES:
        im, ox, oy = pen_layer(ch, em, rng=rng, jitter=jitter, amp=pen_amp)
        return im, ox, oy, 'pen'
    return None


def _composite_layer(ch, em, fonts, rng, jitter, use_pen, pen_amp=0.008,
                     use_penpath=False, pen_style=None):
    spec = COMPOSITES[ch]
    kind, base = spec[0], spec[1]
    sub = _glyph_layer(base, em, fonts, rng, jitter, use_pen, pen_amp,
                       use_penpath, pen_style)
    if sub is None:
        return None
    im, ax, ay, _src = sub
    bb = ink_bbox(im)
    if bb is None:
        return None
    w = bb[2] - bb[0]
    if kind == 'repeat':
        n, sp = spec[2], spec[3]
        step = max(w * 0.55, em * sp)
        out = Image.new('L', (int(im.width + step * (n - 1)) + 8, im.height), 0)
        for k in range(n):
            out.paste(im, (int(round(k * step)), 0), im)
        return out, ax, ay, 'composite'
    if kind == 'ringed':
        out = im.copy()
        d = ImageDraw.Draw(out)
        cx = (bb[0] + bb[2]) / 2.0
        cy = (bb[1] + bb[3]) / 2.0
        r = max(em * 0.30, min(w, bb[3] - bb[1]) * 0.42)
        wd = max(2, int(round(em * 0.05)))
        d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=255, width=wd)
        return out, ax, ay, 'composite'
    return None


def jitter_layer(layer, ax, ay, rng, em, on=True, f=None):
    """整字形旋转 + 缩放 + 剪切，返回 (新图层, 变换后的锚点 x, y, 平移 x, y, 统计)。

    关键：锚点必须按同一仿射变换计算。早期版本用 rotate(expand=True) + resize
    却不变换锚点，原点漂移 0.1~0.17em，字形互相压叠、末尾字形看起来像丢了。
    这里先补边，再用 Image.AFFINE 一次完成旋转/缩放/剪切，锚点走同一矩阵。
    """
    f = f or _F
    if not on:
        return layer, ax, ay, 0.0, 0.0, {'rot': 0.0, 'scale': 1.0, 'slant': 0.0}
    rot = rng.gauss(0, f.get('rot_deg', 2.0))
    sc = 1.0 + rng.gauss(0, math.hypot(f.get('scale', 0.03), f.get('size', 0.0)))
    sc = max(0.85, min(1.15, sc))
    sl = f.get('slant', 0.0)
    k = max(-0.25, min(0.25, rng.gauss(0, sl))) if sl > 0 else 0.0
    P = int(em * 0.45) + 10
    big = Image.new('L', (layer.width + 2 * P, layer.height + 2 * P), 0)
    big.paste(layer, (P, P))
    ax2, ay2 = ax + P, ay + P
    cx, cy = big.width / 2.0, big.height / 2.0
    th = math.radians(rot)
    ct, st = math.cos(th), math.sin(th)
    A = sc * (ct - k * st)
    B = sc * (st + k * ct)
    C = -sc * st
    D = sc * ct
    det = A * D - B * C
    if abs(det) < 1e-6:
        return big, ax2, ay2, 0.0, 0.0, {'rot': rot, 'scale': sc, 'slant': k}
    ia, ib = D / det, -B / det
    ic, id_ = -C / det, A / det
    data = (ia, ib, cx - (ia * cx + ib * cy), ic, id_, cy - (ic * cx + id_ * cy))
    out = big.transform(big.size, Image.AFFINE, data, resample=Image.BICUBIC)
    dx, dy = ax2 - cx, ay2 - cy
    nax = cx + A * dx + B * dy
    nay = cy + C * dx + D * dy
    sh = f.get('shift_em', 0.012)
    return (out, nax, nay, rng.gauss(0, em * sh), rng.gauss(0, em * sh),
            {'rot': rot, 'scale': sc, 'slant': k})


def _pad_image(im, pad):
    if pad <= 0:
        return im
    out = Image.new(im.mode, (im.width + 2 * pad, im.height + 2 * pad), 0)
    out.paste(im, (pad, pad))
    return out


def comp(canvas, layer, x, y):
    x = int(round(x))
    y = int(round(y))
    sx0 = max(0, -x)
    sy0 = max(0, -y)
    sx1 = min(layer.width, canvas.width - x)
    sy1 = min(layer.height, canvas.height - y)
    if sx1 <= sx0 or sy1 <= sy0:
        return
    sub = layer.crop((sx0, sy0, sx1, sy1))
    region = canvas.crop((x + sx0, y + sy0, x + sx1, y + sy1))
    canvas.paste(ImageChops.lighter(region, sub), (x + sx0, y + sy0))


def _raster_element(root, tag, attrs, M, ppu, canvas_dpi):
    from handnote.formula import prepare_svg, raster_mask
    parts = []
    for k, v in attrs.items():
        if k == 'transform':
            continue
        parts.append('%s="%s"' % (k, v))
    parts.append('transform="matrix(%g %g %g %g %g %g)"' % M)
    el = '<%s %s/>' % (tag, ' '.join(parts))
    s = root + '<g stroke="currentColor" fill="currentColor" stroke-width="0">' + el + '</g></svg>'
    sp, _a, _b, _c = prepare_svg(s, ppu, canvas_dpi)
    return raster_mask(sp, canvas_dpi)


def _stat(v):
    if not v:
        return {'n': 0, 'mean': 0.0, 'std': 0.0, 'min': 0.0, 'max': 0.0}
    a = np.asarray(v, dtype=float)
    return {'n': int(a.size), 'mean': round(float(a.mean()), 4), 'std': round(float(a.std()), 4),
            'min': round(float(a.min()), 4), 'max': round(float(a.max()), 4)}


class _Ar1Stream:
    """AR(1) 序列发生器：x_i = rho*x_{i-1} + sqrt(1-rho^2)*eps。

    借自 handwriting-synthesis：真实书写里相邻笔画的落点高度是相关的（隐状态带来的
    惯性），不是逐点独立高斯。公式里按字形出现顺序（= 阅读顺序）串成一条，于是
    同一行符号的基线会一起缓慢上下漂移，而不是各抖各的——这正是手写公式的样子。
    """

    def __init__(self, rng, rho, sigma):
        self.rng = rng
        self.rho = max(0.0, min(0.999, rho))
        self.sigma = sigma
        self.v = rng.gauss(0, sigma) if sigma else 0.0

    def next(self):
        if not self.sigma:
            return 0.0
        s = self.sigma * math.sqrt(max(0.0, 1.0 - self.rho * self.rho))
        self.v = self.rho * self.v + self.rng.gauss(0, s)
        return self.v


def _style_for(pen_style, cls):
    if pen_style is None:
        return None
    if isinstance(pen_style, dict):
        return pen_style.get(cls) or pen_style.get('default')
    return pen_style


def _draw_bar(canvas, attrs, M, minx, miny, ppu, PAD, rng, jitter, bar_slope):
    rx = float(attrs.get('x', 0)); ry = float(attrs.get('y', 0))
    rw = float(attrs.get('width', 0)); rh = float(attrs.get('height', 0))
    corners = [apply(M, rx, ry), apply(M, rx + rw, ry),
               apply(M, rx, ry + rh), apply(M, rx + rw, ry + rh)]
    pxs = [(p[0] - minx) * ppu + PAD for p in corners]
    pys = [(p[1] - miny) * ppu + PAD for p in corners]
    x0, x1 = min(pxs), max(pxs)
    y0, y1 = min(pys), max(pys)
    cy = (y0 + y1) / 2.0
    wpx = max(3, int(round(y1 - y0)))
    slope = 0.0
    if jitter:
        slope = rng.gauss(0, bar_slope) * (x1 - x0)
        x0 += rng.gauss(0, 2.0 * max(0.5, bar_slope / 0.012))
        x1 += rng.gauss(0, 2.0 * max(0.5, bar_slope / 0.012))
        cy += rng.gauss(0, 1.2 * max(0.5, bar_slope / 0.012))
    d = ImageDraw.Draw(canvas)
    d.line((x0, cy, x1, cy + slope), fill=255, width=wpx)
    r = wpx / 2.0
    d.ellipse((x0 - r, cy - r, x0 + r, cy + r), fill=255)
    d.ellipse((x1 - r, cy + slope - r, x1 + r, cy + slope + r), fill=255)


def _raster_path_or_none(root, tag, attrs, M, ppu, canvas_dpi, PAD):
    gm = _raster_element(root, tag, attrs, M, ppu, canvas_dpi)
    if ink_bbox(gm) is None:
        return None
    return _pad_image(gm, PAD)


def _draw_restroke(canvas, gm, bb, seed, cp, rs_gain):
    from handnote import restroke as _rs
    pad = 40
    cx0 = max(0, bb[0] - pad); cy0 = max(0, bb[1] - pad)
    cx1 = min(gm.width, bb[2] + pad); cy1 = min(gm.height, bb[3] + pad)
    crop = gm.crop((cx0, cy0, cx1, cy1))
    arr, rst = _rs.restroke(crop, 'hy-%s-%04X' % (seed, cp), gain=rs_gain)
    layer = Image.fromarray((arr * 255).astype(np.uint8))
    comp(canvas, layer, cx0, cy0)
    return layer, rst


def render_hybrid(svg, font_path, seed, ppu, canvas_dpi, *, jitter=True,
                  use_restroke=True, use_pen=True, rnd=None,
                  use_penpath=False, pen_style=None, penpath_classes=None):
    """返回 (L 掩膜, 统计)。掩膜尺寸与直接栅格化 MathJax SVG 完全一致。"""
    from handnote.formula import prepare_svg, raster_mask
    from handnote import randomness as _rnd
    if rnd:
        knobs = {c: _rnd.formula_knobs(rnd, c) for c in _rnd.CLASSES}
    else:
        knobs = {c: dict(_F) for c in _rnd.CLASSES}
    class_counts = {c: 0 for c in _rnd.CLASSES}

    s_pt, _w, _h, _miny = prepare_svg(svg, ppu, canvas_dpi)
    print_mask = raster_mask(s_pt, canvas_dpi)
    m = re.match(r'\s*(<svg\b[^>]*>)', svg, re.S)
    if not m:
        raise ValueError('SVG 缺少根 <svg>')
    root = m.group(1)
    minx, miny, _vw, _vh = viewbox(svg)
    rng = random.Random(seed)
    PAD = 160
    mask_full = print_mask.size
    canvas = Image.new('L', (mask_full[0] + 2 * PAD, mask_full[1] + 2 * PAD), 0)
    fonts = _Fonts(font_path)
    report = {'font': 0, 'pen': 0, 'composite': 0, 'restroke': 0, 'bar': 0,
              'printed': 0, 'skipped': 0, 'restroked': [], 'pen_chars': [],
              'penpath': 0, 'penpath_chars': [],
              'printed_chars': [], 'skipped_chars': [], 'font_name': os.path.basename(font_path),
              'glyphs': 0, 'restroke_gate_fail': 0}
    wob = {c: _Ar1Stream(rng, 0.90, 1.0) for c in _rnd.CLASSES}
    st_rot, st_scale, st_slant, st_shift, st_base = [], [], [], [], []
    bar_slope = knobs['symbol'].get('bar_slope', 0.012)

    for tag, attrs, M in walk(svg):
        if tag == 'rect':
            try:
                _draw_bar(canvas, attrs, M, minx, miny, ppu, PAD, rng, jitter, bar_slope)
            except ValueError:
                continue
            report['bar'] += 1
            continue

        if tag == 'path' and 'data-c' in attrs:
            try:
                cp = int(attrs['data-c'], 16)
            except ValueError:
                cp = 0x3F
            ch = base_char(cp)
            cls = _rnd.classify(chr(cp)) if cp >= 0x20 else 'symbol'
            fk = knobs[cls]
            class_counts[cls] += 1
            pen_amp = fk.get('pen_amp', 0.008)
            base_em = fk.get('baseline_em', 0.0)
            rs_gain = fk.get('restroke_gain', 1.0)
            det = abs(M[0] * M[3] - M[1] * M[2])
            s_tot = math.sqrt(det) if det > 0 else 1.0
            em = 1000.0 * s_tot * ppu
            ox, oy = apply(M, 0.0, 0.0)
            px = (ox - minx) * ppu + PAD
            py = (oy - miny) * ppu + PAD
            report['glyphs'] += 1

            pts, has_arc = path_points(attrs.get('d', ''), M, minx, miny, ppu)
            if pts:
                pts = [(p[0] + PAD, p[1] + PAD) for p in pts]
            gm = None
            if pts and not has_arc:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                gx0, gx1, gy0, gy1 = min(xs), max(xs), min(ys), max(ys)
            else:
                gm = _raster_element(root, 'path', attrs, M, ppu, canvas_dpi)
                bb = ink_bbox(gm)
                if bb is None:
                    report['skipped'] += 1
                    report['skipped_chars'].append('U+%04X(%s)' % (cp, ch))
                    continue
                gm = _pad_image(gm, PAD)
                gx0, gy0, gx1, gy1 = ink_bbox(gm)
            print_cy = (gy0 + gy1) / 2.0

            pp_on = bool(use_penpath) and (penpath_classes is None or cls in penpath_classes)
            pst = _style_for(pen_style, cls)
            lay = None
            if ch in COMPOSITES:
                lay = _composite_layer(ch, em, fonts, rng, jitter, use_pen, pen_amp, pp_on, pst)
            if lay is None:
                lay = _glyph_layer(ch, em, fonts, rng, jitter, use_pen, pen_amp, pp_on, pst)

            if lay is not None:
                layer, ax, ay, src = lay
                layer, ax2, ay2, jx, jy, jst = jitter_layer(layer, ax, ay, rng, em, jitter, fk)
                lb = ink_bbox(layer)
                if lb is None:
                    report['skipped'] += 1
                    report['skipped_chars'].append('U+%04X(%s)' % (cp, ch))
                    continue
                lcy = (lb[1] + lb[3]) / 2.0
                if jitter and base_em > 0:
                    w = wob[cls]
                    w.sigma = em * base_em
                    by = w.next()
                else:
                    by = 0.0
                x_off = px - ax2 + jx
                y_off = print_cy - lcy + jy + by
                comp(canvas, layer, x_off, y_off)
                report[src] += 1
                if src == 'pen':
                    report['pen_chars'].append('U+%04X' % cp)
                elif src == 'penpath':
                    report['penpath_chars'].append('U+%04X' % cp)
                st_rot.append(jst['rot']); st_scale.append(jst['scale']); st_slant.append(jst['slant'])
                st_shift.append(jx / em if em else 0.0); st_base.append(by / em if em else 0.0)
                continue

            if gm is None:
                gm = _raster_element(root, 'path', attrs, M, ppu, canvas_dpi)
                gm = _pad_image(gm, PAD)
            bb = ink_bbox(gm)
            if bb is None:
                report['skipped'] += 1
                report['skipped_chars'].append('U+%04X(%s)' % (cp, ch))
                continue
            if use_restroke:
                _, rst = _draw_restroke(canvas, gm, bb, seed, cp, rs_gain)
                if any(not s['gate_ok'] for s in rst):
                    report['restroke_gate_fail'] += 1
                report['restroke'] += 1
                report['restroked'].append('U+%04X(%s)' % (cp, ch))
            else:
                comp(canvas, gm, 0, 0)
                report['printed'] += 1
                report['printed_chars'].append('U+%04X(%s)' % (cp, ch))
            continue

        if tag in ('path', 'text', 'use', 'image', 'polygon', 'circle', 'line'):
            gm = _raster_element(root, tag, attrs, M, ppu, canvas_dpi)
            if ink_bbox(gm) is None:
                continue
            comp(canvas, _pad_image(gm, PAD), 0, 0)
            report['printed'] += 1

    report['restroked'] = sorted(set(report['restroked']))
    report['pen_chars'] = sorted(set(report['pen_chars']))
    report['penpath_chars'] = sorted(set(report['penpath_chars']))
    report['printed_chars'] = sorted(set(report['printed_chars']))
    report['skipped_chars'] = sorted(set(report['skipped_chars']))
    report['jitter_stats'] = {
        'rot_deg': _stat(st_rot), 'scale': _stat(st_scale), 'slant': _stat(st_slant),
        'shift_em': _stat(st_shift), 'baseline_em': _stat(st_base),
    }
    report['knobs'] = {c: {k: round(float(v), 5) for k, v in knobs[c].items()}
                      for c in _rnd.CLASSES}
    report['class_counts'] = class_counts
    report['pad_px'] = PAD
    report['print_size'] = list(mask_full)
    return canvas, report
