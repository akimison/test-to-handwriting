# coding: utf-8
"""正文缺字守卫。

手写字体 BoLeHuaiShuti 的 .notdef 是全空白，缺字会静默消失（实测：
° ‰ ℃ 『 』 〔 〕 ～ · ％ 都没有字形）。这里在渲染前把正文里这些字符
换成有字形的近义字符，或换成行内公式交给 MathJax 用矢量路径画出来；
同时把仍然没有字形、又没有替换方案的字符如实报告出来。
"""
import numpy as np
from PIL import Image, ImageDraw

# 正文（不在 $...$ 内）的替换表
TEXT_SUBS = {
    "『": "「", "』": "」",
    "〔": "【", "〕": "】",
    "～": "~",
    "％": "%",
    "°": "$^{\\circ}$",
    "‰": "$\\text{‰}$",
    "℃": "$^{\\circ}\\mathrm{C}$",
    "·": "$\\cdot$",
    "ℝ": "$\\mathbb{R}$", "ℕ": "$\\mathbb{N}$", "ℤ": "$\\mathbb{Z}$",
    "ℚ": "$\\mathbb{Q}$", "ℂ": "$\\mathbb{C}$",
}



# 正文字体缺字、由笔迹（strokes 表/Hershey）补画的符号的统一前进宽度（em）
PEN_FALLBACK_ADV = 0.62
# Unicode 上下标字符（⁰¹²³… ₀₁₂₃…）没有字形，渲染时缩成小号笔迹并上/下沉。
SUPERSCRIPT_MAP = {
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4", "⁵": "5", "⁶": "6", "⁷": "7",
    "⁸": "8", "⁹": "9", "⁺": "+", "⁻": "−", "⁼": "=", "⁽": "(", "⁾": ")", "ⁿ": "n",
    "ⁱ": "i", "ˣ": "x", "ᵏ": "k", "ᵐ": "m", "ᵉ": "e", "ᵃ": "a", "ᵇ": "b",
    "ᶜ": "c", "ᵈ": "d", "ᶠ": "f", "ᵍ": "g", "ʰ": "h", "ʲ": "j", "ˡ": "l", "ᵒ": "o",
    "ᵖ": "p", "ʳ": "r", "ˢ": "s", "ᵗ": "t", "ᵘ": "u", "ᵛ": "v", "ʷ": "w", "ʸ": "y",
    "ᶻ": "z",
}
SUBSCRIPT_MAP = {
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4", "₅": "5", "₆": "6", "₇": "7",
    "₈": "8", "₉": "9", "₊": "+", "₋": "−", "₌": "=", "₍": "(", "₎": ")", "ₙ": "n",
    "ₖ": "k", "ₓ": "x", "ₐ": "a", "ₑ": "e", "ₕ": "h", "ₗ": "l", "ₘ": "m", "ₒ": "o",
    "ₚ": "p", "ₛ": "s", "ₜ": "t", "ᵢ": "i", "ᵣ": "r", "ᵤ": "u", "ᵥ": "v",
}


def script_role(ch):
    """Unicode 上下标字符 -> ('sup'|'sub', 基字符)；不是上下标返回 (None, None)。"""
    if ch in SUPERSCRIPT_MAP:
        return "sup", SUPERSCRIPT_MAP[ch]
    if ch in SUBSCRIPT_MAP:
        return "sub", SUBSCRIPT_MAP[ch]
    return None, None


def has_font_glyph(font, ch):
    """该字符在字体里有没有墨迹（缺字时 getbbox 高度为 0）。"""
    try:
        bb = font.getbbox(ch)
        return (bb[3] - bb[1]) > 0 and (bb[2] - bb[0]) > 0
    except Exception:
        return False


def advance_px(font, ch, font_px=None):
    """与 render._draw_char_pen 一致的字符前进宽度（像素）。

    字体缺字的符号：使用固定 fallback 宽度（与笔迹绘制的返回值相同），
    避免按空字体 bbox 的整格宽度留出大段空白、造成「错位」观感。
    """
    try:
        bb = font.getbbox(ch)
    except Exception:
        bb = (0, 0, 0, 0)
    w = bb[2] - bb[0]
    if not has_font_glyph(font, ch):
        size = font_px or getattr(font, "size", None) or max(1, w)
        role, _ = script_role(ch)
        if role:
            return max(1, int(round(size * glyphs_script_adv())))
        return max(1, int(round(size * PEN_FALLBACK_ADV)))
    return max(0, w)


def glyphs_script_adv():
    return 0.44


def char_ink(font, ch, box=400):
    """字符在该字体下的墨迹像素数（0 = 没有字形或空白）。"""
    img = Image.new("L", (box, box), 255)
    ImageDraw.Draw(img).text((box // 8, box // 8), ch, fill=0, font=font)
    return int((np.asarray(img) < 128).sum())


def scan_missing(text, font):
    """只扫正文段（公式标记里的 TeX 源码交给 MathJax，不看字体）。

    字体缺字但能由笔迹补画的字符（Hershey / strokes 表 / Unicode 上下标）不算缺字，
    否则报告的 missing_in_font / unhandled 会误报。
    """
    from handnote.formula import parse_segments
    from handnote import penpath

    seen, missing = set(), []
    for seg in parse_segments(text):
        if seg["kind"] != "text":
            continue
        for ch in seg["text"]:
            if ch.isspace() or ch in seen:
                continue
            seen.add(ch)
            if char_ink(font, ch) != 0:
                continue
            if penpath.has_glyph(ch):
                continue
            missing.append(ch)
    return missing


def apply_subs(text, subs=None):
    """对正文段做字符替换；公式段原样保留（$...$ / $$...$$）。"""
    subs = TEXT_SUBS if subs is None else subs
    from handnote.formula import parse_segments

    out = []
    for seg in parse_segments(text):
        if seg["kind"] == "text":
            out.append("".join(subs.get(c, c) for c in seg["text"]))
        else:
            out.append(("$$%s$$" if seg["display"] else "$%s$") % seg["tex"])
    return "".join(out)
