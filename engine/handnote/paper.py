# coding: utf-8
"""纸张背景生成：白纸 / 横线 / 方格 / 点阵。

背景图会被 Handright 原样复制成页面底图，手写笔画再叠在上面，
所以纸张线条直接画进背景即可。
"""
from PIL import Image, ImageColor, ImageDraw

_NAMED = {
    "white": (255, 255, 255),
    "black": (0, 0, 0),
    "cream": (251, 248, 241),
}


def parse_color(value, default=(255, 255, 255)):
    if value is None:
        return default
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        return tuple(int(v) for v in value[:3])
    s = str(value).strip()
    if s.lower() in _NAMED:
        return _NAMED[s.lower()]
    if s.startswith("#"):
        h = s[1:]
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(ImageColor.getrgb(s)[:3])


def load_background(path, size_px, mode="cover", opacity=1.0):
    """把自定义图片铺成纸张底图（RGB）。mode: cover/contain/tile/stretch。"""
    w, h = int(size_px[0]), int(size_px[1])
    im = Image.open(path)
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
        bg.alpha_composite(im)
        im = bg.convert("RGB")
    else:
        im = im.convert("RGB")
    mode = (mode or "cover").lower()
    if mode == "cover":
        k = max(w / im.width, h / im.height)
        nw, nh = max(1, int(round(im.width * k))), max(1, int(round(im.height * k)))
        im2 = im.resize((nw, nh), Image.LANCZOS)
        x0 = (nw - w) // 2
        y0 = (nh - h) // 2
        out = im2.crop((x0, y0, x0 + w, y0 + h))
    elif mode == "contain":
        k = min(w / im.width, h / im.height)
        nw, nh = max(1, int(round(im.width * k))), max(1, int(round(im.height * k)))
        im2 = im.resize((nw, nh), Image.LANCZOS)
        out = Image.new("RGB", (w, h), (255, 255, 255))
        out.paste(im2, ((w - nw) // 2, (h - nh) // 2))
    elif mode == "stretch":
        out = im.resize((w, h), Image.LANCZOS)
    else:  # tile
        out = Image.new("RGB", (w, h), (255, 255, 255))
        for yy in range(0, h, im.height):
            for xx in range(0, w, im.width):
                out.paste(im, (xx, yy))
    if opacity < 1.0:
        white = Image.new("RGB", (w, h), (255, 255, 255))
        out = Image.blend(white, out, max(0.0, float(opacity)))
    return out


def make_paper(
        size_px,
        style="ruled",
        paper_color=(255, 255, 255),
        line_color=(185, 198, 214),
        line_width_px=1,
        row_pitch_px=None,
        first_baseline_px=None,
        n_rows=0,
        grid_px=None,
        margin_line_px=None,
        margin_line_color=(214, 120, 120),
        background=None,
):
    """生成一张纸张背景图（RGB）。

    row_pitch_px / first_baseline_px / n_rows 用来让横线与文字行对齐：
    横线画在每行文字的基线位置。
    """
    w, h = int(size_px[0]), int(size_px[1])
    if background:
        # 自定义底图可选再叠纸张线（style != blank 时照画）
        img = load_background(background.get("path"), (w, h),
                              mode=background.get("mode", "cover"),
                              opacity=background.get("opacity", 1.0))
    else:
        img = Image.new("RGB", (w, h), tuple(paper_color))
    d = ImageDraw.Draw(img)
    lw = max(1, int(line_width_px))
    style = (style or "blank").lower()

    if style == "ruled":
        pitch = int(row_pitch_px or 0)
        y0 = int(first_baseline_px or 0)
        if pitch > 0:
            for i in range(int(n_rows)):
                yy = y0 + i * pitch
                if 0 <= yy < h:
                    d.line([(0, yy), (w, yy)], fill=tuple(line_color), width=lw)
    elif style in ("grid", "dotted"):
        step = int(grid_px or row_pitch_px or 0)
        if step > 0:
            if style == "grid":
                x = step
                while x < w:
                    d.line([(x, 0), (x, h)], fill=tuple(line_color), width=lw)
                    x += step
                y = step
                while y < h:
                    d.line([(0, y), (w, y)], fill=tuple(line_color), width=lw)
                    y += step
            else:
                r = max(1, lw)
                y = step
                while y < h:
                    x = step
                    while x < w:
                        d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(line_color))
                        x += step
                    y += step
    elif style != "blank":
        raise ValueError("未知纸张样式: %s（可选 blank/ruled/grid/dotted）" % style)

    if margin_line_px:
        x = int(margin_line_px)
        if 0 < x < w:
            d.line([(x, 0), (x, h)], fill=tuple(margin_line_color), width=lw)
    return img
