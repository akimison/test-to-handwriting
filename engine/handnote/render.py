# coding: utf-8
"""渲染主流程：文本/公式 -> 手写页面 -> PDF。

公式接入方式（不改上游 Handright 源码）：
1) formula.plan() 先按实测字宽自己做贪心折行，把每个公式换成一个占位符 U+E000
   （该手写字体没有这个字形，.notdef 全空白，不留墨迹），并拿到公式的栅格掩膜；
2) 运行时临时替换 handright._core._draw_page / _draw_char 等内部函数，记录每个占位符
   落在哪一页、哪个坐标，并让 _draw_char 返回公式宽度，版面因此按公式真实宽度推进；
3) 渲染完把掩膜按记录坐标贴回画布页，再统一缩放输出。
"""
import os
import random
import sys
import time
import zlib

import numpy as np
from PIL import Image, ImageFont

from handnote import docx_in, formula, glyphs, paper, pdf_out, penpath, randomness
from handnote.paths import PROJECT_ROOT, VENDOR_DIR
from handnote.units import mm_to_px


def lab_root() -> str:
    return str(PROJECT_ROOT)


def ensure_vendor() -> str:
    """把包内 vendored Handright 放进 sys.path；返回实际使用的目录。"""
    candidates = [os.environ.get("HANDNOTE_VENDOR"), str(VENDOR_DIR)]
    for c in candidates:
        if c and os.path.isdir(os.path.join(c, "handright")):
            if c not in sys.path:
                sys.path.insert(0, c)
            return c
    try:
        import handright  # noqa: F401
        return "(已安装的 handright)"
    except ImportError:
        raise RuntimeError("找不到 Handright：请检查 %s" % VENDOR_DIR)


def stable_seed(seed):
    """把任意种子变成跨进程稳定的整数。

    上游 _Renderer 用 hash(seed)，而 Python 的 str hash 每个进程都不同；
    这里先转成 crc32 整数，布局与扰动就都可复现（不改上游源码）。
    """
    if seed is None:
        return None
    if isinstance(seed, int):
        return seed
    return zlib.crc32(str(seed).encode("utf-8")) & 0xFFFFFFFF


def _apply_ink_weight(page_img, background, ink_rgb, weight):
    """粗细总控的墨迹层处理：只改「与底图不同的墨迹」的 alpha，不碰背景。

    weight>1 膨胀 alpha（加粗），<1 收缩 alpha（变细）。返回新的 RGB 图。
    """
    from PIL import ImageFilter

    page = np.asarray(page_img.convert("RGB"), dtype=np.float32)
    base = np.asarray(background.convert("RGB"), dtype=np.float32)
    ink = np.array(ink_rgb, dtype=np.float32)
    denom = np.maximum(np.abs(base - ink).sum(axis=2), 1.0)
    alpha = np.clip(np.abs(page - base).sum(axis=2) / denom, 0.0, 1.0)
    r = max(1, int(round(abs(weight - 1.0) * 1.8 * (2.0 if weight > 1.0 else 1.2))))
    a8 = Image.fromarray((alpha * 255).astype(np.uint8))
    if weight > 1.0:
        a8 = a8.filter(ImageFilter.MaxFilter(2 * r + 1))
    else:
        a8 = a8.filter(ImageFilter.MinFilter(2 * r + 1))
    a2 = np.asarray(a8, dtype=np.float32)[..., None] / 255.0
    out = base * (1.0 - a2) + ink * a2
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")


def _sigma(value_mm, canvas_dpi):
    return None if value_mm is None else float(value_mm) / 25.4 * canvas_dpi


def _composite(page_img, slots, page_index, ink_rgb, right_px, report):
    """把这一页的公式掩膜按记录坐标贴上去。"""
    w, h = page_img.size
    for slot in slots:
        if slot["page"] != page_index:
            continue
        mask = slot["mask"]
        x = int(round(slot["x"]))
        y = int(round(slot["baseline_y"] - slot["baseline_from_top"]))
        if slot["display"]:
            x = int(round((w - mask.width) / 2.0))
        mx0 = max(0, -x)
        my0 = max(0, -y)
        mx1 = min(mask.width, w - x)
        my1 = min(mask.height, h - y)
        if mx1 <= mx0 or my1 <= my0:
            report["dropped"].append({"tex": slot["tex"], "reason": "完全落在页面外"})
            continue
        if mx0 or my0 or mx1 != mask.width or my1 != mask.height:
            mask = mask.crop((mx0, my0, mx1, my1))
        region = np.asarray(page_img.crop((x + mx0, y + my0,
                                            x + mx0 + mask.width,
                                            y + my0 + mask.height)), dtype=np.int16)
        fmask = np.asarray(mask, dtype=np.int16) > 128
        dist = np.abs(region - np.array(ink_rgb, dtype=np.int16)).sum(axis=2)
        text_ink = dist < 90
        slot["x_final"] = x + mx0
        slot["top"] = y + my0
        slot["text_ink_covered"] = int((text_ink & fmask).sum())
        slot["text_ink_visible"] = int((text_ink & ~fmask).sum())
        ink = Image.new("RGB", mask.size, tuple(ink_rgb))
        page_img.paste(ink, (x + mx0, y + my0), mask)
        slot["placed"] = True
        if x + mask.width > w - right_px + 2:
            report["overflow_right"].append({"tex": slot["tex"], "right_px": x + mask.width})


def _prepare_layout(cfg):
    """计算画布、字号、行距与边距（像素），并生成纸张底图。"""
    lay = cfg["layout"]
    pap = cfg["paper"]
    dpi = lay["dpi"]
    ss = lay["supersample"]
    canvas_dpi = dpi * ss
    w_mm, h_mm = pap["size_mm"]
    canvas_px = (mm_to_px(w_mm, canvas_dpi), mm_to_px(h_mm, canvas_dpi))
    final_px = (mm_to_px(w_mm, dpi), mm_to_px(h_mm, dpi))

    font_px = max(1, mm_to_px(lay["font_size_mm"], canvas_dpi))
    line_px = max(font_px, mm_to_px(lay["line_spacing_mm"], canvas_dpi))
    word_px = mm_to_px(lay["word_spacing_mm"], canvas_dpi)
    margins = {k: mm_to_px(v, canvas_dpi) for k, v in lay["margins_mm"].items()}

    font = ImageFont.truetype(lay["font_path"], font_px)
    ascent, _descent = font.getmetrics()

    first_row_top = margins["top"] + line_px - font_px
    n_rows = max(1, (canvas_px[1] - margins["bottom"] - font_px - first_row_top) // line_px + 1)
    margin_line_px = margins["left"] - mm_to_px(4.0, canvas_dpi) if pap["margin_line"] else None
    background = paper.make_paper(
        canvas_px,
        style=pap["style"],
        paper_color=pap["paper_color"],
        line_color=pap["line_color"],
        line_width_px=mm_to_px(pap["line_width_mm"], canvas_dpi),
        row_pitch_px=line_px,
        first_baseline_px=first_row_top + ascent,
        n_rows=n_rows,
        grid_px=mm_to_px(pap["grid_mm"], canvas_dpi) if pap["grid_mm"] else line_px,
        margin_line_px=margin_line_px,
        margin_line_color=pap["margin_line_color"],
        background=pap.get("background"),
    )
    return {
        "dpi": dpi, "ss": ss, "canvas_dpi": canvas_dpi, "canvas_px": canvas_px,
        "final_px": final_px, "font_px": font_px, "line_px": line_px,
        "word_px": word_px, "margins": margins, "font": font, "ascent": ascent,
        "n_rows": n_rows, "background": background,
    }


def _prepare_sigmas(cfg, font_px, line_px):
    """按字符类别计算正文扰动 sigma，并记录 clamp 结果。"""
    rnd = cfg.get("randomness") or randomness.resolve(None)
    sigmap, clamped = {}, {}
    for cls in randomness.CLASSES:
        s, cl = randomness.clamp_body(randomness.body_sigmas(rnd, font_px, cls),
                                      font_px, line_px)
        sigmap[cls] = s
        if cl:
            clamped[cls] = cl
    base_sig, base_cl = randomness.clamp_body(
        randomness.body_sigmas(rnd, font_px, None), font_px, line_px)
    if base_cl:
        clamped["default"] = base_cl
    sigmap["default"] = base_sig
    return rnd, sigmap, clamped, base_sig


class _PenWriter:
    """单个字符的绘制：优先单线笔迹，否则退回 Handright 的字体轮廓。"""

    def __init__(self, cfg, rnd, state, core):
        body_pen_cfg = cfg.get("body_pen") or {}
        self.enabled = bool(body_pen_cfg.get("enabled"))
        self.classes = tuple(body_pen_cfg.get("classes") or ())
        ink_weight = float(cfg.get("ink_weight", 1.0))
        self.styles = (penpath.styles_for(rnd, seed=cfg["seed"], weight=ink_weight)
                       if self.enabled else None)
        self.counts = {c: 0 for c in randomness.CLASSES}
        self.misses = {}
        self.state = state
        self.core = core

    def draw(self, draw, char, xy, fnt, cls):
        """有单线笔画就按笔迹画，否则退回字体轮廓。返回该字符的前进宽度。"""
        font_has = glyphs.has_font_glyph(fnt, char)
        want_pen = self.enabled and cls in self.classes
        if (want_pen or (not font_has and char.strip())) and penpath.has_glyph(char):
            em = fnt.size
            r = self.state["pen_rng"]
            got = penpath.render_glyph(char, em, r, style=(self.styles or {}).get(cls))
            if got is not None:
                layer, ax, ay, info = got
                asc = fnt.getmetrics()[0]
                try:
                    b = fnt.getbbox(char)
                except Exception:
                    b = (0, 0, max(1, int(em * 0.6)), em)
                if font_has:
                    fw = max(1, int(b[2] - b[0]))
                else:
                    fw = max(1, int(round(em * glyphs.PEN_FALLBACK_ADV)))
                ib = layer.getbbox()
                if ib:
                    pw = ib[2] - ib[0]
                    lim = fw * 1.05
                    if pw > lim:
                        k = lim / pw
                        layer = layer.resize((max(1, int(round(layer.width * k))), layer.height), Image.LANCZOS)
                        ax *= k
                        ib = layer.getbbox()
                if ib:
                    if font_has:
                        dx = xy[0] + b[0] - ib[0]
                        dy = xy[1] + b[1] - ib[1]
                    elif info.get('script'):
                        dx = xy[0] + fw * 0.08 - ib[0]
                        dy = xy[1] + asc - ay
                    else:
                        dx = xy[0] + (fw - (ib[2] - ib[0])) / 2.0 - ib[0]
                        dy = xy[1] + asc * 0.62 - (ib[1] + ib[3]) / 2.0
                    draw.bitmap((int(round(dx)), int(round(dy))), layer, fill=1)
                self.counts[cls] += 1
                return fw
        if cls in self.classes and char.strip():
            self.misses[char] = self.misses.get(char, 0) + 1
        return self.core._draw_char(draw, char, xy, fnt)


class _Hooks:
    """临时替换 Handright 内部函数：记录公式占位符、按类别施加扰动。"""

    def __init__(self, core, slots, sigmap, canvas_px, ascent, pen_writer, state):
        self.core = core
        self.slots = slots
        self.sigmap = sigmap
        self.canvas_px = canvas_px
        self.ascent = ascent
        self.pen = pen_writer
        self.state = state
        self.cmap = np.zeros((canvas_px[1], canvas_px[0]), dtype=np.uint8)
        self.class_id = {c: i + 1 for i, c in enumerate(randomness.CLASSES)}
        self.id_class = {i + 1: c for i, c in enumerate(randomness.CLASSES)}
        self._originals = {}

    def __enter__(self):
        for name in ("_draw_page", "_draw_char", "_flow_layout", "_grid_layout", "_draw_strokes"):
            self._originals[name] = getattr(self.core, name)
        self.core._draw_page = self._draw_page
        self.core._draw_char = self._draw_char
        self.core._flow_layout = self._flow_layout
        self.core._grid_layout = self._grid_layout
        self.core._draw_strokes = self._draw_strokes
        return self

    def __exit__(self, *exc):
        for name, fn in self._originals.items():
            setattr(self.core, name, fn)

    def _draw_page(self, page, t, start, tpl, rand):
        self.state["page"] += 1
        self.cmap[:] = 0
        return self._originals["_draw_page"](page, t, start, tpl, rand)

    def _mark(self, cls, xy, fnt, char):
        if char == formula.PLACEHOLDER:
            return
        try:
            left, top, right, bottom = fnt.getbbox(char)
        except Exception:
            return
        x0 = max(0, int(xy[0] + left) - 2)
        y0 = max(0, int(xy[1] + top) - 2)
        x1 = min(self.canvas_px[0], int(xy[0] + right) + 2)
        y1 = min(self.canvas_px[1], int(xy[1] + bottom) + 2)
        if x1 > x0 and y1 > y0:
            self.cmap[y0:y1, x0:x1] = self.class_id[cls]

    def _class_font(self, tpl, rand, sig):
        fnt = tpl.get_font()
        size = max(round(self.core.gauss(rand, fnt.size, sig["font_size_sigma"])), 1)
        return fnt.font_variant(size=size) if size != fnt.size else fnt

    def _flow_layout(self, draw, x, y, char, tpl, rand):
        cls = randomness.classify(char)
        sig = self.sigmap[cls]
        xy = (round(x), round(self.core.gauss(rand, y, sig["line_spacing_sigma"])))
        fnt = self._class_font(tpl, rand, sig)
        offset = self.pen.draw(draw, char, xy, fnt, cls)
        self._mark(cls, xy, fnt, char)
        self.state["cls_counts"][cls] += 1
        return x + self.core.gauss(rand, tpl.get_word_spacing() + offset,
                                   sig["word_spacing_sigma"])

    def _grid_layout(self, draw, x, y, char, tpl, rand):
        cls = randomness.classify(char)
        sig = self.sigmap[cls]
        xy = (round(self.core.gauss(rand, x, sig["word_spacing_sigma"])),
              round(self.core.gauss(rand, y, sig["line_spacing_sigma"])))
        fnt = self._class_font(tpl, rand, sig)
        self.pen.draw(draw, char, xy, fnt, cls)
        self._mark(cls, xy, fnt, char)
        self.state["cls_counts"][cls] += 1
        return x + tpl.get_word_spacing() + tpl.get_font().size

    def _vote(self, stroke):
        cnt = {}
        n = len(stroke)
        step = max(1, n // 64)
        for i in range(0, n, step):
            sx, sy = stroke[i]
            if 0 <= sx < self.canvas_px[0] and 0 <= sy < self.canvas_px[1]:
                v = int(self.cmap[sy, sx])
                if v:
                    cnt[v] = cnt.get(v, 0) + 1
        if not cnt:
            return "default"
        return self.id_class[max(cnt, key=lambda k: cnt[k])]

    def _draw_stroke_cls(self, bitmap, stroke, tpl, center, rand, sig):
        dx = self.core.gauss(rand, 0, sig["perturb_x_sigma"])
        dy = self.core.gauss(rand, 0, sig["perturb_y_sigma"])
        th = self.core.gauss(rand, 0, sig["perturb_theta_sigma"])
        width, height = tpl.get_size()
        for sx, sy in stroke:
            nx, ny = self.core._rotate(center, sx, sy, th)
            nx = round(nx + dx)
            ny = round(ny + dy)
            if 0 <= nx < width and 0 <= ny < height:
                bitmap[nx, ny] = tpl.get_fill()

    def _draw_strokes(self, bitmap, strokes, tpl, rand):
        stroke = []
        min_x = min_y = self.core._MAX_INT16_VALUE
        max_x = max_y = 0
        for xy in strokes:
            if xy == self.core._STROKE_END:
                center = ((min_x + max_x) / 2, (min_y + max_y) / 2)
                self._draw_stroke_cls(bitmap, stroke, tpl, center, rand,
                                      self.sigmap[self._vote(stroke)])
                min_x = min_y = self.core._MAX_INT16_VALUE
                max_x = max_y = 0
                stroke.clear()
                continue
            sx, sy = self.core._x_y(xy)
            min_x = min(sx, min_x)
            max_x = max(sx, max_x)
            min_y = min(sy, min_y)
            max_y = max(sy, max_y)
            stroke.append((sx, sy))

    def _draw_char(self, draw, char, xy, fnt):
        if char == formula.PLACEHOLDER and self.state["i"] < len(self.slots):
            slot = self.slots[self.state["i"]]
            self.state["i"] += 1
            slot["page"] = self.state["page"]
            slot["x"] = float(xy[0])
            slot["baseline_y"] = float(xy[1]) + self.ascent
            return int(slot["w_px"])
        return self._originals["_draw_char"](draw, char, xy, fnt)


def _template_sigmas(cfg, layout, base_sig):
    jit = cfg["jitter"]
    canvas_dpi = layout["canvas_dpi"]
    sig = {}
    for name in ("line_spacing", "font_size", "word_spacing", "perturb_x", "perturb_y"):
        v = jit.get(name + "_sigma_mm")
        sig[name + "_sigma"] = (_sigma(v, canvas_dpi) if v is not None else base_sig[name + "_sigma"])
    theta = jit.get("perturb_theta_sigma")
    sig["perturb_theta_sigma"] = (float(theta) if theta is not None else base_sig["perturb_theta_sigma"])
    return sig


def _build_report(cfg, layout, in_stats, verify, png_files, final_px, n_rows, seed, page_count,
                  f_report, rnd, base_sig, sigmap, clamped, state, missing, substituted,
                  unhandled, pen, vendor, render_seconds, t0):
    return {
        "ok": True,
        "vendor": vendor,
        "input": {"path": cfg["input_path"], **in_stats},
        "output": {"pdf": cfg["output_pdf"], "png": png_files, **verify},
        "pages": page_count,
        "page_px": list(final_px),
        "canvas_px": list(layout["canvas_px"]),
        "canvas_dpi": layout["canvas_dpi"],
        "supersample": layout["ss"],
        "font_px": layout["font_px"],
        "line_spacing_px": layout["line_px"],
        "rows_per_page": int(n_rows),
        "seed": cfg["seed"],
        "seed_int": seed,
        "formula": f_report,
        "randomness": {
            "level": rnd["level"],
            "levels": dict(rnd["levels"]),
            "body_sigma_px": {k: round(v, 3) for k, v in base_sig.items()},
            "body_sigma_px_by_class": {c: {k: round(v, 3) for k, v in sigmap[c].items()}
                                       for c in randomness.CLASSES},
            "formula_knobs": {k: round(v, 5) for k, v in randomness.formula_knobs(rnd, "symbol").items()},
            "formula_knobs_by_class": {c: {k: round(v, 5) for k, v in randomness.formula_knobs(rnd, c).items()}
                                       for c in randomness.CLASSES},
            "clamped": clamped,
            "body_class_counts": dict(state["cls_counts"]),
        },
        "glyphs": {"missing_in_font": missing, "substituted": substituted, "unhandled": unhandled},
        "body_pen": {
            "enabled": pen.enabled,
            "classes": list(pen.classes),
            "counts": dict(pen.counts),
            "font_fallback": dict(sorted(pen.misses.items(), key=lambda kv: -kv[1])[:12]),
            "styles": ({c: s.as_dict() for c, s in pen.styles.items()} if pen.enabled else {}),
        },
        "render_seconds": round(render_seconds, 3),
        "total_seconds": round(time.time() - t0, 3),
    }


def render(cfg, log=None):
    """按 normalize() 后的 cfg 渲染，返回报告 dict。"""
    def say(msg):
        if log:
            log(msg)

    t0 = time.time()
    vendor = ensure_vendor()
    from handright import Template, handwrite

    lines, in_stats = docx_in.read_text(cfg["input_path"])
    text = "\n".join(lines).strip("\n")
    pv_cfg = cfg.get("preview") or {}
    if pv_cfg.get("chars") and len(text) > pv_cfg["chars"]:
        text = text[:pv_cfg["chars"]]
        pv_cfg = dict(pv_cfg)
    say("输入 %s：%d 行 / %d 字（%s）" % (os.path.basename(cfg["input_path"]),
                                        in_stats["lines"], in_stats["chars"], in_stats["kind"]))

    layout = _prepare_layout(cfg)
    rnd, sigmap, clamped, base_sig = _prepare_sigmas(cfg, layout["font_px"], layout["line_px"])

    seed = stable_seed(cfg["seed"])
    import handright._core as core
    state = {"page": -1, "i": 0, "cls_counts": {c: 0 for c in randomness.CLASSES},
             "pen_rng": random.Random("pen-%s" % (cfg["seed"],))}
    pen = _PenWriter(cfg, rnd, state, core)
    formula_pen_styles = penpath.styles_for(rnd, seed=cfg["seed"], formula=True,
                                            weight=float(cfg.get("ink_weight", 1.0)))
    sig = _template_sigmas(cfg, layout, base_sig)
    template = Template(
        background=layout["background"],
        font=layout["font"],
        line_spacing=layout["line_px"],
        fill=tuple(cfg["ink_rgb"]),
        left_margin=layout["margins"]["left"],
        top_margin=layout["margins"]["top"],
        right_margin=layout["margins"]["right"],
        bottom_margin=layout["margins"]["bottom"],
        word_spacing=layout["word_px"],
        start_chars=cfg["layout"]["start_chars"],
        **sig,
    )

    rng = np.random.default_rng(seed if seed is not None else None)

    missing = glyphs.scan_missing(text, layout["font"])
    substituted = [c for c in missing if c in glyphs.TEXT_SUBS]
    unhandled = [c for c in missing if c not in glyphs.TEXT_SUBS]
    if substituted:
        text = glyphs.apply_subs(text)
        say("正文字体缺字 %d 个，已替换：%s" % (len(substituted), " ".join(substituted)))
    if unhandled:
        say("正文字体缺字且无替换方案（会留空白）：%s" % " ".join(unhandled))

    fcfg = cfg.get("formula") or {}
    f_report = {"enabled": bool(fcfg.get("enabled", True)), "count": 0, "formulas": [],
                "degraded": [], "dropped": [], "overflow_right": [], "packages": None,
                "mode": None, "hand_font": None, "error": None}
    slots = []
    if f_report["enabled"]:
        try:
            text, slots, plan_report = formula.plan(
                text, font=layout["font"], font_px=layout["font_px"], line_px=layout["line_px"],
                word_px=layout["word_px"], canvas_px=layout["canvas_px"],
                margins_px=layout["margins"], canvas_dpi=layout["canvas_dpi"], rng=rng,
                node=fcfg.get("node") or None, log=say,
                mode=fcfg.get("mode") or "hybrid",
                hand_font=fcfg.get("hand_font") or formula.pick_hand_font(),
                use_restroke=bool(fcfg.get("restroke", True)),
                use_pen=bool(fcfg.get("pen", True)),
                rnd=rnd,
                use_penpath=bool(fcfg.get("penpath", False)),
                pen_style=formula_pen_styles,
                penpath_classes=None,
            )
            f_report.update({k: v for k, v in plan_report.items() if k in f_report})
        except formula.FormulaUnavailable as e:
            f_report["error"] = str(e)
            say("公式不可用，整篇按纯文本渲染：%s" % e)

    t_render = time.time()
    hooks = _Hooks(core, slots, sigmap, layout["canvas_px"], layout["ascent"], pen, state)
    with hooks:
        if text.strip():
            pages = list(handwrite(text, template, seed=seed))
        else:
            pages = [layout["background"].copy()]
        if pv_cfg.get("max_pages"):
            pages = pages[:int(pv_cfg["max_pages"])]
    render_seconds = time.time() - t_render

    ink_weight = float(cfg.get("ink_weight", 1.0))
    finals = []
    for idx, page in enumerate(pages):
        if page.mode != "RGB":
            page = page.convert("RGB")
        if slots:
            _composite(page, slots, idx, cfg["ink_rgb"], layout["margins"]["right"], f_report)
        if abs(ink_weight - 1.0) > 1e-6:
            page = _apply_ink_weight(page, layout["background"], cfg["ink_rgb"], ink_weight)
        finals.append(page.resize(layout["final_px"], Image.LANCZOS) if layout["ss"] > 1 else page)

    for slot in slots:
        if not slot.get("placed"):
            f_report["dropped"].append({"tex": slot["tex"], "reason": "占位符未被绘制（文本溢出）"})
    f_report["placements"] = [
        {"tex": s["tex"], "page": s["page"], "display": s["display"],
         "x": s["x"], "x_final": s.get("x_final"), "top": s.get("top"),
         "baseline_y": s["baseline_y"], "w_px": s["w_px"],
         "h_px": s["h_px"], "placed": bool(s.get("placed")),
         "text_ink_covered": s.get("text_ink_covered"),
         "text_ink_visible": s.get("text_ink_visible")}
        for s in slots
    ]

    pdf_out.save_pdf(finals, cfg["output_pdf"], dpi=layout["dpi"],
                     title=cfg["meta"].get("title"), author=cfg["meta"].get("author"))

    png_files = []
    if cfg["png_dir"]:
        os.makedirs(cfg["png_dir"], exist_ok=True)
        for i, img in enumerate(finals, 1):
            p = os.path.join(cfg["png_dir"], "%s-%02d.png" % (cfg["png_prefix"], i))
            img.save(p)
            png_files.append(p)

    verify = pdf_out.verify_pdf(cfg["output_pdf"])
    say("渲染 %d 页，%.2fs（%.2fs/页），输出 %s" % (len(finals), render_seconds,
                                                render_seconds / max(1, len(finals)), cfg["output_pdf"]))

    return _build_report(cfg, layout, in_stats, verify, png_files, layout["final_px"],
                         layout["n_rows"], seed, len(finals), f_report, rnd, base_sig, sigmap,
                         clamped, state, missing, substituted, unhandled, pen, vendor,
                         render_seconds, t0)
