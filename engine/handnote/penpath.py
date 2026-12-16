# coding: utf-8
"""笔画序列笔迹渲染（借鉴 sjvasquez/handwriting-synthesis 的表示与采样思路）。

handwriting-synthesis 的核心表示是：笔迹 = 笔画序列，每一步是 (抬笔标志, dx, dy)，
模型输出的是「下一步相对位移的混合高斯分布」，并用 bias 控制采样锐度
（bias 越大越接近均值、越工整）。我们没有 torch 也没有它的权重，但可以借三件事：

1. **表示**：把字形拆成笔画序列（单线），渲染时按笔走，而不是贴一个字体轮廓。
   单线来源 = Hershey 单线字体（已导出成 data/hershey.json，ASCII + 希腊全覆盖）。
2. **相关噪声**：真实书写里相邻步长是相关的（LSTM 隐状态带来的），不是逐点独立
   高斯。这里用 AR(1) 过程近似：n_i = rho*n_{i-1} + sqrt(1-rho^2)*eps，
   再叠一层低频抖动（rho 更大）模拟手腕漂移。
3. **bias 旋钮**：沿用它「越大越工整」的语义，noise_scale = 10 / bias，
   默认 bias = 10 / randomness.level，于是 level=1 恰好等于「语料本身的统计量」。

统计量全部来自它自带的真实手写语料（IAM，6000 条），见 data/handstats.json：
  step_len / turn_rad / stroke_len / strokes_per_char / slant_deg /
  baseline_drift / advance_per_char / pen_gap。
"""
import json
import math
import random

from PIL import Image, ImageDraw

from handnote.paths import data_path

# 单线字体优先级：gothitt（斜体单线，最接近数学斜体）> scripts/scriptc（手写体）
# > rowmans/rowmand（罗马）> gothgrt。希腊走 greeks/greekc。
FONT_CHAIN = ('gothitt', 'scripts', 'scriptc', 'rowmans', 'rowmand', 'gothgrt')
GREEK_CHAIN = ('greeks', 'greekc')

# Hershey 单位 -> em 的换算。默认 1 单位 = 0.0333em（21 单位 ≈ 0.7em），
# 但与 Segoe Print 实测对比（EM=118，12 个字符 x-height/cap 高）单线字形偏小 3%，
# 所以取 0.0343：墨迹高度比中位数 0.971 -> 1.0。
UNIT_PER_EM = 0.0343

# 可读性上限：最近邻字形辨识实测（experiments/out/penpath-confusability.json，75 个
# 字符 × 3 次采样）——noise 1.0 → 0.929、1.2 → 0.893、1.4 → 0.800、1.6 → 0.716。
# 1.6 时出现 a→n、e→o、Q→o、S→s、[→f 这类真错读，所以把笔迹抖动倍率夹在 1.3。
# 随机性总控的 level 仍然照常作用于字号/行距/字距/公式排版等项，只是不把笔迹抖到不可辨。
NOISE_MAX = 1.3

_cache = {}


def load_hershey(path=None):
    p = path or data_path('hershey.json')
    if p not in _cache:
        with open(p, encoding='utf-8') as f:
            _cache[p] = json.load(f)['fonts']
    return _cache[p]


def load_handstats(path=None):
    p = path or data_path('handstats.json')
    if p not in _cache:
        with open(p, encoding='utf-8') as f:
            _cache[p] = json.load(f)
    return _cache[p]


def greek_key(ch):
    """希腊字母 -> Hershey 字体里的 ASCII 键。

    Hershey 的希腊区按 charcode 连续排列，但 Unicode 希腊区有两个「洞」：
    U+03A2（保留）与 U+03C2（final sigma），Hershey 里没有对应字形，必须跳过，
    否则从 σ 之后全部错位一位（实测 ω 会落到空字形上）。
    校验依据：greeks 的 by_code 里 'a'=627、'w'=649（=627+22），
    而按「跳过 0x3C2」的下标，ψ 正好是第 22 个；大写同理 'A'=527、'W'=549。
    """
    cp = ord(ch)
    if 0x391 <= cp <= 0x3A9:
        return chr(ord('A') + (cp - 0x391) - (1 if cp > 0x3A2 else 0))
    if 0x3B1 <= cp <= 0x3C9:
        return chr(ord('a') + (cp - 0x3B1) - (1 if cp > 0x3C2 else 0))
    return None



def load_map(path=None):
    """data/stroke_map.json：经 chamfer 自校验的「字符 -> (字体, 键)」映射。

    没有它时按算术规则猜（希腊按 charcode 偏移、ASCII 按自身），有它时以校验结果为准：
    实测 115/115 字符映射成功，chamfer 均值 0.046、p95 0.089（归一化到 1 的字形框）。
    """
    p = path or data_path('stroke_map.json')
    if p not in _cache:
        try:
            with open(p, encoding='utf-8') as f:
                _cache[p] = json.load(f).get('map') or {}
        except (OSError, ValueError):
            _cache[p] = {}
    return _cache[p]


def advance_em(ch, fonts=None, chain=None, greek_chain=None):
    """字符的步进宽度（em）。没有字形时返回 None。"""
    g, _n = find_glyph(ch, fonts, chain, greek_chain)
    if g is None:
        return None
    return float(g.get('w', 16)) * UNIT_PER_EM


def find_glyph(ch, fonts=None, chain=None, greek_chain=None, use_map=True):
    """返回 (字形 dict, 字体名) 或 (None, None)。"""
    fonts = fonts or load_hershey()
    chain = chain or FONT_CHAIN
    greek_chain = greek_chain or GREEK_CHAIN
    if use_map:
        m = load_map().get(ch)
        if m:
            g = (fonts.get(m['font']) or {}).get('glyphs', {}).get(m['key'])
            if g and g.get('strokes'):
                return g, m['font']
    gk = greek_key(ch)
    if gk is not None:
        for name in greek_chain:
            g = (fonts.get(name) or {}).get('glyphs', {}).get(gk)
            if g and g.get('strokes'):
                return g, name
    if ord(ch) < 0x80:
        for name in chain:
            g = (fonts.get(name) or {}).get('glyphs', {}).get(ch)
            if g and g.get('strokes'):
                return g, name
    return None, None


def has_glyph(ch, fonts=None, chain=None, greek_chain=None):
    if is_cjk(ch) and hanzi_medians(ch):
        return True
    from handnote import glyphs as _glyphs
    if _glyphs.script_role(ch)[0]:
        return True
    if ch in _stroke_table():
        return True
    g, _n = find_glyph(ch, fonts, chain, greek_chain)
    return g is not None


def _stroke_table():
    from handnote.strokes import PEN_STROKES
    return PEN_STROKES


# ---------------------------------------------------------------- 汉字中轴笔画
# 数据来源：hanzi-writer-data 2.0.1（由 Make Me a Hanzi 的中位线数据派生，
# 授权见 data/hanzi_ARPHICPL.txt）。每个汉字 = 若干笔，每笔 = 一串 [x,y] 中轴点，
# 坐标系 1024 方格（x 0..1024，y 0..1024，y 向下，基线大约在 900）。
# 这里不抄字形轮廓，只取「书写中轴」当笔迹序列，与 Hershey 走同一条笔画渲染管线。
_hanzi_cache = None


def is_cjk(ch):
    cp = ord(ch)
    return (0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF
            or 0xF900 <= cp <= 0xFAFF or 0x20000 <= cp <= 0x2FA1F
            or 0x30000 <= cp <= 0x323AF)


def load_hanzi():
    global _hanzi_cache
    if _hanzi_cache is None:
        p = data_path('hanzi_medians.json')
        try:
            with open(p, encoding='utf-8') as f:
                _hanzi_cache = json.load(f)
        except (OSError, ValueError):
            _hanzi_cache = {}
    return _hanzi_cache


def hanzi_medians(ch):
    return load_hanzi().get(ch)


HANZI_EM = 1024.0
HANZI_BASE = 900.0
HANZI_SCALE = 0.94     # 墨迹占 em 的比例（对标 BoLeHuaiShuti 汉字约 0.82em 高）


class Style:
    """一份「笔迹风格」：从真实语料统计量里按种子采样一次，整篇共用。

    对应 handwriting-synthesis 的 style priming —— 用一段样本笔迹的统计量决定后续
    风格。我们没有隐状态可用，就把语料统计量当风格先验，每个种子抽一份固定值，
    于是同一篇里所有字形共享倾斜/漂移/笔宽，而不是每个字各抽各的。
    """

    def __init__(self, seed=0, level=1.0, bias=None, stats=None, noise=None, weight=1.0):
        st = stats or load_handstats()
        self.stats = st
        rng = random.Random('style-%s' % seed)
        self.level = max(0.0, float(level))
        if bias is None:
            bias = 10.0 / max(self.level, 0.1)
        self.bias = max(1.0, min(60.0, float(bias)))
        self.noise = 10.0 / self.bias          # level=1 -> 1.0（语料本身）
        if noise is not None:                  # 随机性总控直接给倍率时走这里
            self.noise = max(0.0, float(noise))
        self.noise = min(self.noise, NOISE_MAX)   # 可读性天花板
        self.slant_deg = rng.gauss(st['slant_deg']['mean'], st['slant_deg']['std'] * 0.6)
        self.step_cv = st['step_len']['std'] / max(1e-6, st['step_len']['mean'])
        self.turn_sigma = st['turn_rad']['p']['50']
        self.stroke_len_p50 = st['stroke_len']['p']['50']
        self.gap_p50 = st['pen_gap']['p']['50']
        self.adv_cv = st['advance_per_char']['std'] / max(1e-6, st['advance_per_char']['mean'])
        self.drift = st['normalized']['baseline_drift_over_step']['p']['50']
        self.pressure = rng.gauss(1.0, 0.06)   # 整篇的用力轻重
        self.weight = max(0.3, min(3.0, float(weight)))  # 笔画粗细倍率（粗细可调）

    def as_dict(self):
        return {'bias': round(self.bias, 3), 'noise': round(self.noise, 4),
                'slant_deg': round(self.slant_deg, 3), 'step_cv': round(self.step_cv, 4),
                'turn_sigma': round(self.turn_sigma, 4), 'adv_cv': round(self.adv_cv, 4),
                'drift': round(self.drift, 3), 'pressure': round(self.pressure, 4),
                'weight': round(self.weight, 3)}


def styles_for(rnd, seed=0, classes=None, formula=False, weight=1.0):
    """按随机性总控的分类 level 生成一组 Style（整篇共用，对应 style priming）。

    level=1 时 noise=1.0，正好等于 IAM 语料本身的步长/转角统计量；
    level=2 时 noise=2.0（比真人潦草一倍），level=0 时完全对齐。
    formula=True 时再乘公式 level（randomness.classes.formula），对应「公式单独调节」。
    weight 为笔画粗细倍率。
    """
    classes = classes or ("hanzi", "letter", "symbol")
    levels = (rnd or {}).get("levels") or {}
    top = (rnd or {}).get("level", 1.0)
    flv = float(levels.get("formula", top)) if formula else 1.0
    out = {}
    for cls in classes:
        lv = levels.get(cls, top) * flv
        out[cls] = Style("%s-%s-%s" % ("formula" if formula else "body", seed, cls),
                         level=lv, weight=weight)
    return out


def _ar1(n, rho, sigma, rng):
    """AR(1) 相关噪声：n_i = rho*n_{i-1} + sqrt(1-rho^2)*eps。"""
    if n <= 0:
        return []
    s = sigma * math.sqrt(max(0.0, 1.0 - rho * rho))
    out = []
    v = rng.gauss(0, sigma)
    for _ in range(n):
        v = rho * v + rng.gauss(0, s)
        out.append(v)
    return out


def _chaikin(pts, iters=1):
    """Chaikin 细分：把 Hershey 的折线拐角磨圆，避免笔画看起来「分段折线」。"""
    closed = len(pts) > 2 and pts[0] == pts[-1]
    core = pts[:-1] if closed else pts
    for _ in range(iters):
        if len(core) < 3:
            break
        out = []
        n = len(core)
        for i in range(n - 1):
            x0, y0 = core[i]
            x1, y1 = core[i + 1]
            out.append((0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1))
            out.append((0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1))
        if closed:
            x0, y0 = core[-1]
            x1, y1 = core[0]
            out.append((0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1))
            out.append((0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1))
            out.append(out[0])
        else:
            out.insert(0, core[0])
            out.append(core[-1])
        core = out
    return core


def _resample(pts, step):
    out = [pts[0]]
    for i in range(1, len(pts)):
        x0, y0 = pts[i - 1]
        x1, y1 = pts[i]
        d = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(d / step))
        for k in range(1, n + 1):
            t = k / n
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
    return out


def _stroke_pass(im, strokes_px, em, rng, st, nz, width_px, slant, ay):
    """把若干条像素坐标折线当作笔迹画出来（Hershey 与汉字中轴共用）。

    每条笔：Chaikin 磨圆 → 重采样 → 整笔小仿射 + AR(1) 高频/低频噪声 + 压感变宽。
    ``im`` 直接原地绘制；返回实际画出的笔数。
    """
    d = ImageDraw.Draw(im)
    step = max(1.5, em * 0.035)
    w0 = float(width_px) if width_px else max(2.0, em * 0.062 * st.pressure * st.weight)
    w0 = min(w0, max(2.0, em * 0.18))   # 粗细上限：避免把字糊成墨团
    tan = math.tan(math.radians(st.slant_deg if slant is None else slant))
    n_strokes = 0
    for s in strokes_px:
        if len(s) < 2:
            continue
        # 先磨圆拐角（折线直接画会有明显棱角），再按步长重采样
        pts = _resample(_chaikin(s, 2), step)
        n = len(pts)
        if n < 2:
            continue
        cx = sum(p[0] for p in pts) / n
        cy = sum(p[1] for p in pts) / n
        # 每笔一套整体仿射（旋转/缩放/平移），幅度取自语料的 turn/step 离散度
        rot = rng.gauss(0, 0.030 * nz)
        sc = 1.0 + rng.gauss(0, 0.028 * nz)
        tx = rng.gauss(0, em * 0.012 * nz)
        ty = rng.gauss(0, em * 0.012 * nz)
        ct, sn = math.cos(rot), math.sin(rot)
        hi_x = _ar1(n, 0.72, step * 0.34 * nz, rng)
        hi_y = _ar1(n, 0.72, step * 0.34 * nz, rng)
        lo_x = _ar1(n, 0.96, em * 0.020 * nz, rng)
        lo_y = _ar1(n, 0.96, em * 0.020 * nz, rng)
        pr = _ar1(n, 0.85, 0.10 * nz, rng)
        q = []
        for i, (x, y) in enumerate(pts):
            ux, uy = (x - cx) * sc, (y - cy) * sc
            ux, uy = ux * ct - uy * sn + cx + tx, ux * sn + uy * ct + cy + ty
            ux += hi_x[i] + lo_x[i]
            uy += hi_y[i] + lo_y[i]
            ux += -tan * (uy - ay)          # 整篇共享的倾斜（相对基线）
            q.append((ux, uy))
        for i in range(1, n):
            t = i / (n - 1)
            head = min(1.0, t / 0.14) if n > 6 else 1.0
            tail = min(1.0, (1.0 - t) / 0.20) if n > 6 else 1.0
            taper = 0.55 + 0.45 * min(head, tail) ** 0.6
            wd = max(1.6, w0 * taper * (1.0 + pr[i]))
            d.line((q[i - 1][0], q[i - 1][1], q[i][0], q[i][1]), fill=255, width=int(round(wd)))
            r = wd / 2.0
            d.ellipse((q[i][0] - r, q[i][1] - r, q[i][0] + r, q[i][1] + r), fill=255)
        n_strokes += 1
    return n_strokes


def _render_hanzi(ch, em, rng, st, width_px=None, jitter=True, slant=None):
    """汉字：取 hanzi-writer-data 的书写中轴，按 1024 方格缩放并落在字体基线上。"""
    med = hanzi_medians(ch)
    if not med:
        return None
    nz = st.noise if jitter else 0.0
    scale = em * HANZI_SCALE / HANZI_EM
    pad = int(em * 1.1) + 8
    W = int(math.ceil(em)) + 2 * pad
    H = int(math.ceil(em * 1.2)) + 2 * pad
    im = Image.new('L', (max(8, W), max(8, H)), 0)
    # 图层锚点：ax = 字框左边缘，ay = 基线；字形在 em 方格内水平居中
    ax = float(pad)
    off_x = pad + (em - HANZI_EM * scale) / 2.0
    ay = float(pad) + HANZI_BASE * scale
    # 注意：hanzi-writer-data 的 y 轴向上（与 Make Me a Hanzi 的 SVG 变换一致），
    # 画到 PIL 上要翻转 y；否则整页汉字上下颠倒（实测第一版就是倒的）。
    strokes_px = []
    for s in med:
        if len(s) < 2:
            continue
        strokes_px.append([(off_x + p[0] * scale, ay + (HANZI_BASE - p[1]) * scale) for p in s])
    n_strokes = _stroke_pass(im, strokes_px, em, rng, st, nz, width_px, slant, ay)
    if not im.getbbox():
        return None
    return im, ax, ay, {'font': 'hanzi-median', 'strokes': n_strokes, 'w': None}


def _render_strokes(ch, em, rng, st, width_px=None, jitter=True, slant=None):
    """把 strokes.py 的 0..1 方框笔画表画成单线笔迹图层（数学符号用）。"""
    table = _stroke_table()
    strokes = table.get(ch)
    if not strokes:
        return None
    nz = st.noise if jitter else 0.0
    pad = int(em * 0.6) + 8
    W = int(math.ceil(em * 1.1)) + 2 * pad
    H = int(math.ceil(em * 1.3)) + 2 * pad
    ax = float(pad) + em * 0.5
    ay = float(pad) + em * 0.95
    im = Image.new('L', (max(8, W), max(8, H)), 0)
    strokes_px = []
    for s in strokes:
        if len(s) < 2:
            continue
        strokes_px.append([(pad + x * em, ay + (y - 1.0) * em) for x, y in s])
    n_strokes = _stroke_pass(im, strokes_px, em, rng, st, nz, width_px, slant, ay)
    if not im.getbbox():
        return None
    return im, ax, ay, {'font': 'strokes', 'strokes': n_strokes, 'w': None}


def _render_script(base, role, em, rng, st, width_px=None, jitter=True, slant=None):
    """Unicode 上下标：把基字符按 0.58em 缩小，放到抬高（上标）或下沉（下标）的位置。

    返回的图层按「整角 em 宽 + 行高」的坐标系建，基线锚点 ay 给的是行基线；
    调用方（render._draw_char_pen）按 script_role 对齐墨迹到上/下位置。
    """
    sub_em = max(8.0, em * 0.58)
    got = render_glyph(base, sub_em, rng, style=st, width_px=width_px,
                       jitter=jitter, slant=slant)
    if got is None:
        return None
    lay, sax, say, _info = got
    pad = int(em * 0.6) + 8
    W = int(math.ceil(em * 1.1)) + 2 * pad
    H = int(math.ceil(em * 1.3)) + 2 * pad
    out = Image.new('L', (max(8, W), max(8, H)), 0)
    ax = float(pad) + em * 0.5
    ay = float(pad) + em * 0.95
    # 把小图层贴进大画布：上标基线上移 0.42em，下标基线下移 0.16em
    dy = (-0.42 * em) if role == 'sup' else (0.16 * em)
    ox = int(round(ax - sax))
    oy = int(round(ay + dy - say))
    out.paste(lay, (ox, oy), lay)
    if not out.getbbox():
        return None
    return out, ax, ay, {'font': 'script-' + role, 'strokes': 0, 'w': None, 'script': role}


def render_glyph(ch, em, rng, *, style=None, fonts=None, chain=None, greek_chain=None,
                 width_px=None, jitter=True, slant=None):
    """把一个字符渲染成单线笔迹图层。

    返回 (L 图, ax, ay, info) 或 None。ax/ay 是「字形原点 / 基线」在图层里的像素位置，
    与 glyphmix 里字体图层的锚点语义一致。汉字走 hanzi-writer-data 的中轴笔画，
    其余字符走 Hershey 单线字体。
    """
    st = style or Style(0, 1.0)
    from handnote import glyphs as _glyphs
    role, base = _glyphs.script_role(ch)
    if role:
        return _render_script(base, role, em, rng, st, width_px=width_px,
                              jitter=jitter, slant=slant)
    if is_cjk(ch) and hanzi_medians(ch):
        return _render_hanzi(ch, em, rng, st, width_px=width_px, jitter=jitter, slant=slant)
    g, fname = find_glyph(ch, fonts, chain, greek_chain)
    if g is None:
        # Hershey 没有、手写字体也缺的数学符号：用 strokes.py 的手写笔画表
        # （⊂ ∈ ≠ ≥ ≤ ± ∓ − · × ÷ ≈ → ← ↔ 等），按同一 _stroke_pass 画成单线笔迹。
        table = _stroke_table()
        if ch in table:
            return _render_strokes(ch, em, rng, st, width_px=width_px,
                                   jitter=jitter, slant=slant)
        return None
    nz = st.noise if jitter else 0.0
    unit = em * UNIT_PER_EM                # Hershey 单位 -> px（cap 高 21 单位 ≈ 0.7em）
    cap = float(g.get('cap', -12)); base = float(g.get('base', 9)); bottom = float(g.get('bottom', 21))
    pad = int(em * 0.6) + 8
    W = int(math.ceil(float(g.get('w', 16)) * unit)) + 2 * pad
    H = int(math.ceil((bottom - cap) * unit)) + 2 * pad
    ax = float(pad)
    ay = float(pad) + (base - cap) * unit   # 基线在图层里的 y
    im = Image.new('L', (max(8, W), max(8, H)), 0)
    strokes_px = []
    for s in g['strokes']:
        if len(s) < 2:
            continue
        strokes_px.append([(ax + p[0] * unit, ay + (p[1] - base) * unit) for p in s])
    n_strokes = _stroke_pass(im, strokes_px, em, rng, st, nz, width_px, slant, ay)
    return im, ax, ay, {'font': fname, 'strokes': n_strokes, 'w': g.get('w')}
