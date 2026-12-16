# coding: utf-8
"""随机性总控：全局 level + 分类（汉字 / 字母 / 符号）各自的潦草度。

为什么分类：阶段 D 的实测里，正文与公式共用一个 level，结果汉字/字母偏潦草而
符号偏整洁（符号在公式里由 MathJax 精确定位，且笔画表/骨架重描本身扰动很小）。
潦草度后续会是重要指标并要求多级可调，所以这里先把「类别」这一维做出来：

    randomness:
      level: 2.0                       # 全局默认（未在 classes 里给出的类别用它）
      classes: {hanzi: 1.2, letter: 1.5, symbol: 2.6}
      body: {...}                      # 单项覆盖（未乘 level 的原始值）
      formula: {...}                   # 单项覆盖（未乘 level 的原始值）

每个类别的实际 sigma = 默认值(或覆盖值) × 该类别 level。
level = 1 时与阶段 C 的参数一致；level = 0 时该类别完全对齐（印刷感）。
"""
LEVEL_MIN, LEVEL_MAX = 0.0, 3.0
CLASSES = ("hanzi", "letter", "symbol")
# 公式单独一维：formula 的 level 与 hanzi/letter/symbol 相乘（公式里汉字/字母/符号
# 各自的扭动受两者共同控制）。formula=1 时行为与阶段 G 完全一致。
LEVEL_KEYS = CLASSES + ("formula",)

BODY_DEFAULTS = {
    "line_spacing_sigma": 1.0 / 32.0,   # × font_px（上游默认）
    "font_size_sigma": 1.0 / 64.0,
    "word_spacing_sigma": 1.0 / 32.0,
    "perturb_x_sigma": 1.0 / 32.0,
    "perturb_y_sigma": 1.0 / 32.0,
    "perturb_theta_sigma": 0.07,        # 弧度，绝对值（上游默认）
}

FORMULA_DEFAULTS = {
    "rot_deg": 2.0,        # 每个字形绕自身中心的旋转（度）
    "scale": 0.03,         # 每个字形的缩放
    "shift_em": 0.012,     # 每个字形的 x/y 平移（em）
    "baseline_em": 0.0,    # 每个字形的基线漂移（em）
    "size": 0.0,           # 额外的字号变化
    "slant": 0.0,          # 剪切（模拟连笔倾斜）
    "bar_slope": 0.012,    # 分式线/根号线的倾斜
    "pen_amp": 0.008,      # 笔画表逐点抖动（em）
    "restroke_gain": 1.0,  # 骨架重描内部扰动倍率
}


class RandomnessError(Exception):
    pass


def _num(value, label, lo=0.0, hi=10.0):
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise RandomnessError("%s 必须是数字: %r" % (label, value))
    if not (lo <= n <= hi):
        raise RandomnessError("%s 必须在 %s~%s 之间: %s" % (label, lo, hi, n))
    return n


def classify(ch):
    """字符 -> 'hanzi' | 'letter' | 'symbol'。

    汉字（含 CJK 扩展区）单独一类；其余「字母数字」归 letter（拉丁、希腊、数字、
    数学斜体等，isalnum 为真）；标点、运算符、定界符、箭头等一律归 symbol。
    顺序很重要：汉字的 isalnum 也为真，必须先判。
    """
    if not ch:
        return "symbol"
    cp = ord(ch[0])
    if (0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF
            or 0xF900 <= cp <= 0xFAFF or 0x20000 <= cp <= 0x2FA1F):
        return "hanzi"
    if ch[0].isalnum():
        return "letter"
    return "symbol"


def resolve(raw=None):
    raw = raw or {}
    if not isinstance(raw, dict):
        raise RandomnessError("randomness 必须是对象")
    level = _num(raw.get("level", 1.0), "randomness.level", LEVEL_MIN, LEVEL_MAX)
    levels = {c: level for c in LEVEL_KEYS}
    cls_raw = raw.get("classes") or {}
    if not isinstance(cls_raw, dict):
        raise RandomnessError("randomness.classes 必须是对象")
    for k, v in cls_raw.items():
        if k not in LEVEL_KEYS:
            raise RandomnessError("randomness.classes 未知键: %s（可选 %s）"
                                  % (k, "/".join(LEVEL_KEYS)))
        if v is not None:
            levels[k] = _num(v, "randomness.classes.%s" % k, LEVEL_MIN, LEVEL_MAX)
    body = dict(BODY_DEFAULTS)
    fml = dict(FORMULA_DEFAULTS)
    for k, v in (raw.get("body") or {}).items():
        if k not in body:
            raise RandomnessError("randomness.body 未知键: %s" % k)
        if v is not None:
            body[k] = _num(v, "randomness.body.%s" % k, 0.0, 1.0)
    for k, v in (raw.get("formula") or {}).items():
        if k not in fml:
            raise RandomnessError("randomness.formula 未知键: %s" % k)
        if v is not None:
            fml[k] = _num(v, "randomness.formula.%s" % k, 0.0, 1.0)
    # body / formula 保持「未乘 level 的原始值」，乘法在取用时按类别做。
    return {"level": level, "levels": levels, "body": body, "formula": fml}


def _lv(rnd, cls):
    if cls is None:
        return rnd["level"]
    return rnd["levels"].get(cls, rnd["level"])


def body_sigmas(rnd, font_px, cls=None):
    """返回某一类别正文各项 sigma（像素 / 弧度）。cls=None 表示用全局 level。"""
    b = rnd["body"]
    lv = _lv(rnd, cls)
    return {
        "line_spacing_sigma": b["line_spacing_sigma"] * lv * font_px,
        "font_size_sigma": b["font_size_sigma"] * lv * font_px,
        "word_spacing_sigma": b["word_spacing_sigma"] * lv * font_px,
        "perturb_x_sigma": b["perturb_x_sigma"] * lv * font_px,
        "perturb_y_sigma": b["perturb_y_sigma"] * lv * font_px,
        "perturb_theta_sigma": b["perturb_theta_sigma"] * lv,
    }


def formula_level(rnd):
    return float((rnd.get("levels") or {}).get("formula", rnd.get("level", 1.0)))


def formula_knobs(rnd, cls=None):
    """返回某一类别公式各项 knob（已乘该类别 level × 公式 level）。"""
    f = rnd["formula"]
    lv = _lv(rnd, cls) * formula_level(rnd)
    return {k: v * lv for k, v in f.items()}


def clamp_body(sigmas, font_px, line_px):
    """防止扰动把版面打散：行距扰动不能吃掉行距与字号的差（上游会抛 LayoutError）。"""
    out = dict(sigmas)
    clamped = {}
    lim_line = max(0.0, (line_px - font_px) / 3.0)
    if out["line_spacing_sigma"] > lim_line:
        clamped["line_spacing_sigma"] = [round(out["line_spacing_sigma"], 3), round(lim_line, 3)]
        out["line_spacing_sigma"] = lim_line
    lim = font_px * 0.12
    for k in ("font_size_sigma", "word_spacing_sigma", "perturb_x_sigma", "perturb_y_sigma"):
        if out[k] > lim:
            clamped[k] = [round(out[k], 3), round(lim, 3)]
            out[k] = lim
    if out["perturb_theta_sigma"] > 0.35:
        clamped["perturb_theta_sigma"] = [round(out["perturb_theta_sigma"], 4), 0.35]
        out["perturb_theta_sigma"] = 0.35
    return out, clamped
