# coding: utf-8
"""公式管线：TeX 标记 -> MathJax 矢量 SVG -> 控制点抖动 -> 栅格化掩膜。

实测依据（logs/2026-12-14-math-plan.md 与 experiments/_probe/probe_formula.py）：
- MathJax 用 fontCache:'none'，每个字形都是内联 <path d=...>，数学符号不再依赖任何字体 cmap；
- 抖动在矢量控制点上做：按 <path>（=单个字形）绕自身质心做相似变换 + 微量逐点噪声，
  再给整个公式加一点倾斜；像素位移 warp 会让笔画变糊，故不采用；
- 把 SVG 的 width/height 改写成 pt 后，PyMuPDF 栅格化尺寸可控（实测误差 <=1px）；
- 公式在 Handright 版面里的位置靠「占位符 + 运行时 monkeypatch _draw_char」取得，不改上游源码。
"""
import json
import math
import os
import re
import shutil
import subprocess

import numpy as np
from PIL import Image

from handnote import glyphs
from handnote.paths import font_path

PLACEHOLDER = "\ue000"
BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "formula_svg.js")

_TOKEN = re.compile(r'([MmLlHhVvCcSsQqTtAaZz])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)')
_ARGC = {'M': 2, 'L': 2, 'T': 2, 'H': 1, 'V': 1, 'C': 6, 'S': 4, 'Q': 4, 'A': 7, 'Z': 0}
_END_CHARS = set("，。》？；：’”】｝、！％）,.>?;:]}!%)′″℃℉")
_WORD = re.compile(r"[A-Za-z0-9_]+(?:[._\-'’][A-Za-z0-9_]+)*")
_OPEN = set("（《「『【〔〈“‘([{")

_DISPLAY = re.compile(r'(?<!\\)\$\$(.+?)(?<!\\)\$\$', re.S)
_INLINE = re.compile(r'(?<!\\)\$(?!\$)(.+?)(?<!\\)\$(?!\$)', re.S)

# 引擎侧符号替换表：MathJax 对这些符号走 <text>（依赖字体）或直接报错
_SYMBOL_SUBS = [
    ('℃', r'^{\circ}\mathrm{C}'),
    ('ℝ', r'\mathbb{R}'), ('ℕ', r'\mathbb{N}'), ('ℚ', r'\mathbb{Q}'),
    ('ℤ', r'\mathbb{Z}'), ('ℂ', r'\mathbb{C}'),
]


class FormulaUnavailable(Exception):
    pass


def substitute_symbols(tex):
    """把引擎侧符号表落到 TeX 上。

    ‰ 特别处理：MathJax 没有 \\permil 这个宏，直接写会被逐字母画成
    "\\permil" 七个字形（实测 data-c=5C 70 65 72 6D 69 6C）；
    而 \\textperthousand 在 math 模式报 "only supported in math mode"。
    唯一可靠写法是 \\text{‰}（走 <text> 节点，栅格化后有墨迹，只是不参与抖动）。
    """
    tex = tex.replace(r'\textperthousand', '‰')
    tex = tex.replace(r'\text{‰}', '‰')
    # 裸 % 在 TeX 里是注释符：\text{%} 实测栅格化墨迹为 0（整段被吃掉）。
    # 只转义未转义的 %，\% 保持原样。
    tex = re.sub(r'(?<!\\)%', r'\\%', tex)
    for a, b in _SYMBOL_SUBS:
        tex = tex.replace(a, b)
    return re.sub('‰+', lambda m: r'\text{%s}' % m.group(0), tex)


# ---------------------------------------------------------------- 标记解析
def parse_segments(text):
    """把含 $...$ / $$...$$ 的文本切成 [文本段, 公式段, ...]。"""
    segs = []
    i, n = 0, len(text)
    while i < n:
        m = _DISPLAY.search(text, i)
        m2 = _INLINE.search(text, i)
        if m and m2:
            cand = m if m.start() <= m2.start() else m2
        else:
            cand = m or m2
        if not cand:
            segs.append({'kind': 'text', 'text': text[i:]})
            break
        if cand.start() > i:
            segs.append({'kind': 'text', 'text': text[i:cand.start()]})
        segs.append({'kind': 'formula', 'tex': cand.group(1).strip(),
                     'display': cand is m})
        i = cand.end()
    return [s for s in segs if s['kind'] != 'text' or s['text']]


# ---------------------------------------------------------------- MathJax 桥
def find_node():
    env = os.environ.get('HANDNOTE_NODE')
    if env and os.path.exists(env):
        return env
    return shutil.which('node')


def convert(items, node=None, timeout=180):
    node = node or find_node()
    if not node:
        raise FormulaUnavailable('找不到 node 可执行文件（可用 HANDNOTE_NODE 指定）')
    if not os.path.exists(BRIDGE):
        raise FormulaUnavailable('缺少桥接脚本 %s' % BRIDGE)
    payload = json.dumps({'items': items}, ensure_ascii=False).encode('utf-8')
    try:
        p = subprocess.run([node, BRIDGE], input=payload, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
    except Exception as e:
        raise FormulaUnavailable('调用 MathJax 桥接失败: %s: %s' % (type(e).__name__, e))
    if p.returncode != 0:
        raise FormulaUnavailable('MathJax 桥接退出码 %d: %s'
                                 % (p.returncode, p.stderr.decode('utf-8', 'replace')[:400]))
    try:
        data = json.loads(p.stdout.decode('utf-8'))
    except Exception as e:
        raise FormulaUnavailable('MathJax 桥接输出不是 JSON: %s' % e)
    if not data.get('ok'):
        raise FormulaUnavailable('MathJax 加载失败: %s' % data.get('loadErrors'))
    return data


# ---------------------------------------------------------------- SVG path
def _parse_path(d):
    """把 path 的 d 解析成 [(命令, [绝对坐标...]), ...]（只保留 M/L/C/Q/Z）。"""
    toks = [(m.group(1), m.group(2)) for m in _TOKEN.finditer(d)]
    i, n = 0, len(toks)
    cx = cy = sx = sy = 0.0
    cmd = None
    segs = []

    def num():
        nonlocal i
        v = float(toks[i][1])
        i += 1
        return v

    while i < n:
        if toks[i][0]:
            cmd = toks[i][0]
            i += 1
            if cmd in ('Z', 'z'):
                segs.append(('Z', []))
                cx, cy = sx, sy
                continue
        if cmd is None:
            i += 1
            continue
        up = cmd.upper()
        rel = cmd.islower()
        if up == 'A':
            for _ in range(7):
                if i < n and not toks[i][0]:
                    num()
            continue
        k = _ARGC[up]
        if i + k > n or any(t[0] for t in toks[i:i + k]):
            break
        args = [num() for _ in range(k)]
        if up == 'H':
            x = (cx + args[0]) if rel else args[0]
            segs.append(('L', [x, cy]))
            cx = x
        elif up == 'V':
            y = (cy + args[0]) if rel else args[0]
            segs.append(('L', [cx, y]))
            cy = y
        else:
            if rel:
                pts = []
                for j in range(0, k, 2):
                    pts.append(cx + args[j])
                    pts.append(cy + args[j + 1])
            else:
                pts = args[:]
            segs.append((up, pts))
            if up == 'M':
                sx, sy = pts[0], pts[1]
            cx, cy = pts[-2], pts[-1]
            if cmd == 'M':
                cmd = 'L'
            elif cmd == 'm':
                cmd = 'l'
    return segs


def _emit_svg(segs):
    parts = []
    for c, pts in segs:
        if c == 'Z':
            parts.append('Z')
        else:
            parts.append(c + ' ' + ' '.join('%.1f' % v for v in pts))
    return ' '.join(parts)


def jitter_svg(svg_text, rng, rot=0.045, scale=0.05, shift=18.0, noise=4.0, slant=0.03):
    """按 <path>（单个字形）整体做相似变换 + 逐点噪声；整式再加一点倾斜。"""
    stats = {'paths': 0, 'parsed': 0, 'skipped': 0}
    k = float(rng.normal(0.0, slant))

    def rep(m):
        stats['paths'] += 1
        segs = _parse_path(m.group(1))
        if not segs:
            stats['skipped'] += 1
            return m.group(0)
        stats['parsed'] += 1
        xs, ys = [], []
        for _c, pts in segs:
            xs.extend(pts[0::2])
            ys.extend(pts[1::2])
        if not xs or not ys:
            stats['skipped'] += 1
            return m.group(0)
        cx = (min(xs) + max(xs)) / 2.0
        cy = (min(ys) + max(ys)) / 2.0
        a = float(rng.normal(0.0, rot))
        s = 1.0 + float(rng.normal(0.0, scale))
        tx = float(rng.normal(0.0, shift))
        ty = float(rng.normal(0.0, shift))
        ca, sa = math.cos(a) * s, math.sin(a) * s
        out = []
        for c, pts in segs:
            new = []
            for j in range(0, len(pts), 2):
                x, y = pts[j] - cx, pts[j + 1] - cy
                nx = ca * x - sa * y + cx + tx + float(rng.normal(0.0, noise))
                ny = sa * x + ca * y + cy + ty + float(rng.normal(0.0, noise))
                nx += k * ny                      # 整式倾斜（y 以基线为 0）
                new.append(nx)
                new.append(ny)
            out.append((c, new))
        return 'd="' + _emit_svg(out) + '"'

    return re.sub(r'd="([^"]+)"', rep, svg_text), stats


def _viewbox(svg_text):
    m = re.search(r'viewBox="([^"]+)"', svg_text)
    if not m:
        raise FormulaUnavailable('SVG 缺少 viewBox')
    return [float(v) for v in m.group(1).split()]


def prepare_svg(svg_text, px_per_unit, canvas_dpi):
    """把 width/height 改写成 pt，使 PyMuPDF 按目标像素尺寸栅格化。"""
    minx, miny, vw, vh = _viewbox(svg_text)
    w_px, h_px = vw * px_per_unit, vh * px_per_unit
    w_pt, h_pt = w_px * 72.0 / canvas_dpi, h_px * 72.0 / canvas_dpi
    s = re.sub(r'\swidth="[^"]*"', ' width="%.4fpt"' % w_pt, svg_text, count=1)
    s = re.sub(r'\sheight="[^"]*"', ' height="%.4fpt"' % h_pt, s, count=1)
    s = re.sub(r'style="[^"]*"', '', s, count=1)
    s = s.replace('currentColor', '#000000')
    return s, w_px, h_px, miny


def raster_mask(svg_text, canvas_dpi):
    """栅格化成 L 掩膜（255 = 墨迹）。"""
    try:
        import pymupdf as _fitz
    except ImportError:
        import fitz as _fitz
    doc = _fitz.open(stream=svg_text.encode('utf-8'), filetype='svg')
    pix = doc[0].get_pixmap(dpi=canvas_dpi, alpha=False)
    img = Image.frombytes('RGB', (pix.width, pix.height), pix.samples).convert('L')
    doc.close()
    arr = np.asarray(img, dtype=np.uint8)
    return Image.fromarray(255 - arr, mode='L')


def build_slot(tex, display, result, *, font_px, canvas_dpi, rng, max_w_px, max_h_px):
    svg = result.get('svg')
    if not svg:
        raise FormulaUnavailable('公式没有 SVG 输出: %s' % tex[:40])
    _minx, _miny, vw, vh = _viewbox(svg)
    ppu = font_px / 1000.0
    w0, h0 = vw * ppu, vh * ppu
    scale = 1.0
    if w0 > max_w_px:
        scale = min(scale, max_w_px / w0)
    if h0 > max_h_px:
        scale = min(scale, max_h_px / h0)
    overflow = scale < 0.35
    scale = max(0.35, scale)
    ppu *= scale
    jsvg, st = jitter_svg(svg, rng)
    s_pt, w_px, h_px, miny = prepare_svg(jsvg, ppu, canvas_dpi)
    mask = raster_mask(s_pt, canvas_dpi)
    return {
        'tex': tex,
        'display': bool(display),
        'mask': mask,
        'w_px': mask.width,
        'h_px': mask.height,
        'baseline_from_top': -miny * ppu,
        'scale': round(scale, 3),
        'overflow': overflow,
        'paths': st['paths'],
        'paths_skipped': st['skipped'],
        'text_nodes': len(re.findall(r'<text', svg)),
        'merror': len(re.findall(r'merror', svg)),
        # 宏名被逐字母画出来（未知宏）的特征：SVG 里出现反斜杠字形 U+005C
        'literal_macro': 'data-c="5C"' in svg,
        'page': None,
        'x': None,
        'baseline_y': None,
    }


def pick_hand_font(explicit=None):
    """公式手写字体：显式值 > HANDNOTE_HAND_FONT > 系统 Segoe Print > 自带 Kalam/Caveat。"""
    cands = [p for p in (explicit, os.environ.get('HANDNOTE_HAND_FONT')) if p]
    cands += [
        os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts', 'segoepr.ttf'),
        os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts', 'segoesc.ttf'),
        font_path('hand', 'Kalam-Regular.ttf'),
        font_path('Caveat-Variable.ttf'),
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return None


def build_slot_hybrid(tex, display, result, *, font_px, canvas_dpi, rng, max_w_px, max_h_px,
                      hand_font, use_restroke=True, use_pen=True, rnd=None,
                      use_penpath=False, pen_style=None, penpath_classes=None):
    """手写化公式掩膜（手写字体字形 + 笔画表 + 骨架重描）。"""
    svg = result.get('svg')
    if not svg:
        raise FormulaUnavailable('公式没有 SVG 输出: %s' % tex[:40])
    _minx, miny, vw, vh = _viewbox(svg)
    ppu = font_px / 1000.0
    w0, h0 = vw * ppu, vh * ppu
    scale = 1.0
    if w0 > max_w_px:
        scale = min(scale, max_w_px / w0)
    if h0 > max_h_px:
        scale = min(scale, max_h_px / h0)
    overflow = scale < 0.35
    scale = max(0.35, scale)
    ppu *= scale
    from handnote import glyphmix
    seed = int(rng.integers(0, 2 ** 31 - 1))
    mask, st = glyphmix.render_hybrid(svg, hand_font, seed, ppu, canvas_dpi,
                                      use_restroke=use_restroke, use_pen=use_pen, rnd=rnd,
                                      use_penpath=use_penpath, pen_style=pen_style,
                                      penpath_classes=penpath_classes)
    # 手写化掩膜四边带 pad（glyphmix 的 PAD，防止手写字形被裁掉）。这里按实际
    # 墨迹框裁回到「印刷墨迹 + 4px」，否则 w_px/h_px 虚胖会让行内公式被误判为
    # 超高而提升成块级、折行过宽、空行过多（stepG 实测）。
    pad_px = int(st.get('pad_px') or 0)
    base_from_top = -miny * ppu + pad_px
    from handnote import glyphmix as _gm
    bb = _gm.ink_bbox(mask)
    if bb:
        x0, y0, x1, y1 = bb
        x0 = max(0, x0 - 4); y0 = max(0, y0 - 4)
        x1 = min(mask.width, x1 + 4); y1 = min(mask.height, y1 + 4)
        mask = mask.crop((x0, y0, x1, y1))
        base_from_top -= y0
    return {
        'tex': tex,
        'display': bool(display),
        'mask': mask,
        'w_px': mask.width,
        'h_px': mask.height,
        'baseline_from_top': base_from_top,
        'scale': round(scale, 3),
        'overflow': overflow,
        'paths': (st['font'] + st['pen'] + st.get('penpath', 0)
                  + st['composite'] + st['restroke']),
        'paths_skipped': st['skipped'],
        'text_nodes': len(re.findall(r'<text', svg)),
        'merror': len(re.findall(r'merror', svg)),
        'literal_macro': 'data-c="5C"' in svg,
        'hybrid': st,
        'hybrid_error': None,
        'page': None,
        'x': None,
        'baseline_y': None,
    }


def build_slot_auto(tex, display, result, *, mode='hybrid', hand_font=None,
                    use_restroke=True, use_pen=True, rnd=None,
                    use_penpath=False, pen_style=None, penpath_classes=None, **kw):
    """hybrid 失败时自动退回旧的矢量抖动路径，并在报告里记下原因。"""
    if mode == 'hybrid' and hand_font and os.path.exists(hand_font):
        try:
            return build_slot_hybrid(tex, display, result, hand_font=hand_font,
                                     use_restroke=use_restroke, use_pen=use_pen,
                                     rnd=rnd, use_penpath=use_penpath,
                                     pen_style=pen_style,
                                     penpath_classes=penpath_classes, **kw)
        except Exception as e:
            slot = build_slot(tex, display, result, **kw)
            slot['hybrid'] = None
            slot['hybrid_error'] = '%s: %s' % (type(e).__name__, e)
            return slot
    slot = build_slot(tex, display, result, **kw)
    slot['hybrid'] = None
    slot['hybrid_error'] = None if mode == 'hybrid' else 'mode=%s' % mode
    return slot


# ---------------------------------------------------------------- 版面计划
def _build_formula_slots(segments, fsegs, results, report, *, font_px, line_px, avail_w,
                         canvas_dpi, rng, mode, hand_font, use_restroke, use_pen, rnd,
                         use_penpath, pen_style, penpath_classes):
    slots, slot_of = [], {}
    for i, seg in enumerate(fsegs):
        result = results.get('f%d' % i) or {}
        if not result.get('ok') or not result.get('svg'):
            reason = result.get('error') or '无 SVG'
            report['degraded'].append({'tex': seg['tex'], 'reason': reason})
            seg['kind'] = 'text'
            seg['text'] = seg['tex']
            continue
        try:
            slot = _make_formula_slot(
                seg, result, font_px=font_px, line_px=line_px, avail_w=avail_w,
                canvas_dpi=canvas_dpi, rng=rng, mode=mode, hand_font=hand_font,
                use_restroke=use_restroke, use_pen=use_pen, rnd=rnd,
                use_penpath=use_penpath, pen_style=pen_style,
                penpath_classes=penpath_classes)
            if not seg['display'] and slot['h_px'] > line_px:
                slot = _make_formula_slot(
                    seg, result, font_px=font_px, line_px=line_px, avail_w=avail_w,
                    canvas_dpi=canvas_dpi, rng=rng, mode=mode, hand_font=hand_font,
                    use_restroke=use_restroke, use_pen=use_pen, rnd=rnd,
                    use_penpath=use_penpath, pen_style=pen_style,
                    penpath_classes=penpath_classes, force_display=True, max_h_px=line_px * 6.0,
                    promoted=True)
        except Exception as e:
            report['degraded'].append({'tex': seg['tex'], 'reason': '%s: %s' % (type(e).__name__, e)})
            seg['kind'] = 'text'
            seg['text'] = seg['tex']
            continue
        slot_of[id(seg)] = slot
        slots.append(slot)
    return slots, slot_of


def _make_formula_slot(seg, result, *, font_px, line_px, avail_w, canvas_dpi, rng, mode,
                       hand_font, use_restroke, use_pen, rnd, use_penpath, pen_style,
                       penpath_classes, max_h_px=None, force_display=False, promoted=False):
    display = bool(seg['display'] or force_display)
    slot = build_slot_auto(
        seg['tex'], display, result, font_px=font_px, canvas_dpi=canvas_dpi, rng=rng,
        max_w_px=avail_w, max_h_px=max_h_px if max_h_px is not None else line_px * (6.0 if display else 1.7),
        mode=mode, hand_font=hand_font, use_restroke=use_restroke, use_pen=use_pen,
        rnd=rnd, use_penpath=use_penpath, pen_style=pen_style,
        penpath_classes=penpath_classes)
    if promoted:
        slot['promoted'] = True
    return slot


class _FlowLine:
    """贪心折行状态与单个字符/单词的追加。"""

    def __init__(self, max_w, word_px, font):
        self.max_w = max_w
        self.word_px = word_px
        self.font = font
        self.lines = []
        self.cur = []
        self.cur_w = 0.0
        self.absorb_to = None

    def width(self, ch):
        return glyphs.advance_px(self.font, ch)

    def flush(self):
        self.lines.append(self.cur)
        self.cur = []
        self.cur_w = 0.0

    def append_char(self, ch):
        if not self.cur and self.absorb_to is not None and ch in _END_CHARS:
            self.lines[self.absorb_to].append(ch)
            return
        w = self.width(ch)
        if self.cur and self.cur_w + w > self.max_w and ch not in _END_CHARS:
            self.flush()
        self.cur.append(ch)
        self.cur_w += w + self.word_px
        if ch not in _END_CHARS:
            self.absorb_to = None

    def append_token(self, token):
        tw = sum(self.width(c) for c in token) + self.word_px * (len(token) - 1)
        if tw > self.max_w - self.word_px:
            self.absorb_to = None
            for c in token:
                if self.cur and self.cur_w + self.width(c) > self.max_w and c not in _END_CHARS:
                    self.flush()
                self.cur.append(c)
                self.cur_w += self.width(c) + self.word_px
            return
        if self.cur and self.cur_w + tw > self.max_w:
            carry = []
            if self.cur and self.cur[-1] in _OPEN:
                carry.append(self.cur.pop())
                self.cur_w -= self.width(carry[-1]) + self.word_px
            if self.cur:
                self.flush()
            for c in carry:
                self.cur.append(c)
                self.cur_w += self.width(c) + self.word_px
        for c in token:
            self.cur.append(c)
            self.cur_w += self.width(c) + self.word_px
        self.absorb_to = None


def _layout_segments(segments, slot_of, flow, font_px, line_px):
    for seg in segments:
        if seg['kind'] == 'text':
            text = seg['text']
            i = 0
            while i < len(text):
                ch = text[i]
                if ch == '\n':
                    flow.flush()
                    flow.absorb_to = None
                    i += 1
                    continue
                match = _WORD.match(text, i)
                if match and match.end() - i > 1:
                    flow.append_token(match.group(0))
                    i = match.end()
                    continue
                flow.append_char(ch)
                i += 1
            continue
        slot = slot_of.get(id(seg))
        if slot is None:
            for ch in seg.get('text', seg['tex']):
                flow.append_char(ch)
            continue
        if slot['display']:
            if flow.cur:
                flow.flush()
            bt = float(slot.get('baseline_from_top') or 0.0)
            h = float(slot.get('h_px') or 0.0)
            blank_before = max(0, int(math.ceil((bt - line_px + font_px) / float(line_px))))
            blank_after = max(0, int(math.ceil((h - bt - font_px * 0.35) / float(line_px))))
            if not flow.lines or flow.lines[-1]:
                flow.lines.append([])
            flow.lines.extend([] for _ in range(blank_before))
            flow.lines.append([PLACEHOLDER])
            if slot.get('promoted'):
                flow.absorb_to = next(
                    (j for j in range(len(flow.lines) - 2, -1, -1) if flow.lines[j]), None)
            else:
                flow.absorb_to = len(flow.lines) - 1
            flow.lines.extend([] for _ in range(blank_after))
            flow.lines.append([])
            continue
        w = slot['w_px']
        if flow.cur and flow.cur_w + w > flow.max_w:
            flow.flush()
        flow.cur.append(PLACEHOLDER)
        flow.cur_w += w + flow.word_px


def plan(text, *, font, font_px, line_px, word_px, canvas_px, margins_px, canvas_dpi,
         rng, node=None, log=None, enabled=True, mode='hybrid', hand_font=None,
         use_restroke=True, use_pen=True, rnd=None, use_penpath=False,
         pen_style=None, penpath_classes=None):
    """返回 (带占位符的文本, slots, 报告)。

    先自己按实测字宽做贪心折行（公式宽度已知），这样 Handright 不会再自行折行，
    公式就不会被挤到行尾后溢出右边距。
    """
    def say(msg):
        if log:
            log(msg)

    segments = parse_segments(text)
    fsegs = [s for s in segments if s['kind'] == 'formula']
    report = {'count': 0, 'formulas': [], 'degraded': [], 'packages': None,
              'mode': mode, 'hand_font': hand_font}
    slots = []
    if not fsegs or not enabled:
        return text, slots, report

    items = [{'id': 'f%d' % i, 'tex': substitute_symbols(s['tex']), 'display': s['display']}
             for i, s in enumerate(fsegs)]
    data = convert(items, node=node)
    report['packages'] = data.get('packages')
    results = data.get('results') or {}

    # 预留 2 个字宽：Handright 在 x > 宽-右边距-字号 时会自行折行，留足余量避免它再折
    avail_w = canvas_px[0] - margins_px['left'] - margins_px['right'] - font_px * 2.0
    slots, slot_of = _build_formula_slots(
        segments, fsegs, results, report, font_px=font_px, line_px=line_px,
        avail_w=avail_w, canvas_dpi=canvas_dpi, rng=rng, mode=mode, hand_font=hand_font,
        use_restroke=use_restroke, use_pen=use_pen, rnd=rnd, use_penpath=use_penpath,
        pen_style=pen_style, penpath_classes=penpath_classes)

    flow = _FlowLine(avail_w, word_px, font)
    _layout_segments(segments, slot_of, flow, font_px, line_px)
    if flow.cur:
        flow.flush()
    out_text = '\n'.join(''.join(line) for line in flow.lines)
    for slot in slots:
        report['formulas'].append({
            'tex': slot['tex'], 'display': slot['display'], 'scale': slot['scale'],
            'w_px': slot['w_px'], 'h_px': slot['h_px'], 'paths': slot['paths'],
            'text_nodes': slot['text_nodes'], 'merror': slot['merror'],
            'overflow': slot['overflow'], 'promoted': bool(slot.get('promoted')),
            'literal_macro': slot['literal_macro'],
            'hybrid': slot.get('hybrid'),
            'hybrid_error': slot.get('hybrid_error'),
        })
    report['count'] = len(slots)
    say('公式 %d 个（降级 %d 个）' % (len(slots), len(report['degraded'])))
    return out_text, slots, report
