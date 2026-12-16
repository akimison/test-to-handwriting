# coding: utf-8
"""渲染规格（spec）读取、默认值、校验与路径白名单。

spec 是纯 JSON 数据：引擎只读取数值与路径，绝不执行 spec 里的任何代码。
所有路径必须落在白名单根目录内（默认 = spec 所在目录 + 项目根目录），
可用环境变量 HANDNOTE_ALLOWED_ROOTS 追加（os.pathsep 分隔）。
"""
import copy
import os

from handnote.paper import parse_color
from handnote.paths import PROJECT_ROOT, font_path
from handnote.units import PAGE_SIZES_MM, mm_to_px, page_size_mm

LAB_ROOT = str(PROJECT_ROOT)
DEFAULT_FONT = font_path("BoLeHuaiShuti.ttf")

MAX_CANVAS_PX = 65000  # Handright 内部坐标上限 65534，留一点余量

DEFAULT_SPEC = {
    "input": {"path": None, "kind": "auto"},
    "output": {"pdf": None, "png_dir": None, "png_prefix": "page"},
    "paper": {
        "size": "A4",
        "style": "ruled",
        "paper_color": "#FBF8F1",
        "line_color": "#B9C6D6",
        "line_width_mm": 0.25,
        "margin_line": True,
        "margin_line_color": "#D68A8A",
        "grid_mm": None,
        # 自定义背景图（可选）：path 相对 spec 目录；mode = cover/contain/tile/stretch；
        # opacity 0..1 把背景与 paper_color 混合，避免盖住笔迹。
        "background": None,
    },
    "layout": {
        "dpi": 200,
        "supersample": 2,
        "font": DEFAULT_FONT,
        "font_size_mm": 7.5,
        "line_spacing_mm": 10.0,
        "margins_mm": {"left": 24.0, "top": 20.0, "right": 18.0, "bottom": 18.0},
        "word_spacing_mm": 0.6,
        "start_chars": "（《「『【〔〈“‘([{",
    },
    "ink": {"color": "#1B2A4A", "weight": 1.0},
    "jitter": {
        "line_spacing_sigma_mm": None,
        "font_size_sigma_mm": None,
        "word_spacing_sigma_mm": None,
        "perturb_x_sigma_mm": None,
        "perturb_y_sigma_mm": None,
        "perturb_theta_sigma": None,
    },
    "formula": {"enabled": True, "node": None, "penpath": False},
    # 正文笔迹：数字/字母/符号改走单线笔画序列（Hershey），不再贴字体轮廓。
    "body_pen": {"enabled": False, "classes": ["letter", "symbol"]},
    "randomness": {"level": 1.0},
    "seed": None,
    "meta": {"title": None, "author": None},
}

_PAPER_STYLES = ("blank", "ruled", "grid", "dotted")


class SpecError(Exception):
    pass


def default_roots(spec_dir: str):
    roots = [os.path.realpath(spec_dir), os.path.realpath(LAB_ROOT)]
    extra = os.environ.get("HANDNOTE_ALLOWED_ROOTS", "")
    for item in extra.split(os.pathsep):
        item = item.strip()
        if item:
            roots.append(os.path.realpath(os.path.expanduser(item)))
    seen, out = set(), []
    for r in roots:
        key = os.path.normcase(r)
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:
        return False


def resolve_path(value, spec_dir, roots, label, must_exist=False, expect_dir=False):
    if value is None or str(value).strip() == "":
        raise SpecError("%s 未填写" % label)
    p = os.path.expanduser(str(value))
    if not os.path.isabs(p):
        p = os.path.join(spec_dir, p)
    rp = os.path.realpath(p)
    if not any(_inside(rp, r) for r in roots):
        raise SpecError("%s 不在允许目录内: %s（白名单: %s）" % (label, rp, os.pathsep.join(roots)))
    if must_exist and not os.path.exists(rp):
        raise SpecError("%s 不存在: %s" % (label, rp))
    if expect_dir and os.path.exists(rp) and not os.path.isdir(rp):
        raise SpecError("%s 应为目录: %s" % (label, rp))
    return rp


def _merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _num(value, label, minimum=None, maximum=None, integer=False):
    try:
        n = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise SpecError("%s 必须是数字: %r" % (label, value))
    if minimum is not None and n < minimum:
        raise SpecError("%s 不能小于 %s: %s" % (label, minimum, n))
    if maximum is not None and n > maximum:
        raise SpecError("%s 不能大于 %s: %s" % (label, maximum, n))
    return n


def _randomness(raw):
    from handnote.randomness import RandomnessError, resolve
    try:
        return resolve(raw)
    except RandomnessError as e:
        raise SpecError(str(e))


def _formula_mode(value):
    mode = str(value or "hybrid").lower()
    if mode not in ("hybrid", "jitter"):
        raise SpecError("formula.mode 必须是 hybrid 或 jitter: %s" % value)
    return mode


_BODY_PEN_CLASSES = ("hanzi", "letter", "symbol")


def _body_pen(raw):
    """正文笔迹开关：enabled + 哪些类别走单线笔画。"""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise SpecError("body_pen 必须是对象")
    classes = raw.get("classes")
    if classes is None:
        classes = ["letter", "symbol"]
    if not isinstance(classes, (list, tuple)):
        raise SpecError("body_pen.classes 必须是数组")
    out = []
    for c in classes:
        c = str(c).lower()
        if c not in _BODY_PEN_CLASSES:
            raise SpecError("body_pen.classes 未知类别: %s（可选 %s）"
                            % (c, "/".join(_BODY_PEN_CLASSES)))
        if c not in out:
            out.append(c)
    return {"enabled": bool(raw.get("enabled", False)), "classes": out}


def load_spec_file(path):
    import json
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise SpecError("spec 文件不存在: %s" % path)
    except json.JSONDecodeError as e:
        raise SpecError("spec 不是合法 JSON: %s" % e)
    if not isinstance(raw, dict):
        raise SpecError("spec 顶层必须是对象")
    return normalize(raw, os.path.dirname(os.path.abspath(path)))


def normalize(raw, spec_dir, roots=None):
    """校验并补全 spec，返回扁平化后的渲染参数（长度单位仍为 mm）。"""
    spec_dir = os.path.abspath(spec_dir)
    roots = roots or default_roots(spec_dir)
    cfg = _merge(DEFAULT_SPEC, raw)

    inp = resolve_path(cfg["input"].get("path"), spec_dir, roots, "input.path", must_exist=True)
    out_pdf = resolve_path(cfg["output"].get("pdf"), spec_dir, roots, "output.pdf")
    if os.path.splitext(out_pdf)[1].lower() != ".pdf":
        raise SpecError("output.pdf 必须以 .pdf 结尾: %s" % out_pdf)
    png_dir = cfg["output"].get("png_dir")
    if png_dir:
        png_dir = resolve_path(png_dir, spec_dir, roots, "output.png_dir", expect_dir=True)
    font = resolve_path(cfg["layout"].get("font"), spec_dir, roots, "layout.font", must_exist=True)

    paper = cfg["paper"]
    style = str(paper.get("style", "ruled")).lower()
    if style not in _PAPER_STYLES:
        raise SpecError("paper.style 必须是 %s 之一: %s" % ("/".join(_PAPER_STYLES), style))
    try:
        page_mm = page_size_mm(paper.get("size", "A4"))
    except ValueError as e:
        raise SpecError(str(e))

    layout = cfg["layout"]
    dpi = _num(layout.get("dpi", 200), "layout.dpi", 72, 600, integer=True)
    ss = _num(layout.get("supersample", 2), "layout.supersample", 1, 3, integer=True)
    font_mm = _num(layout.get("font_size_mm"), "layout.font_size_mm", 1.0, 60.0)
    line_mm = _num(layout.get("line_spacing_mm"), "layout.line_spacing_mm", 1.0, 80.0)
    if line_mm < font_mm:
        raise SpecError("layout.line_spacing_mm (%.2f) 不能小于 font_size_mm (%.2f)" % (line_mm, font_mm))
    word_mm = _num(layout.get("word_spacing_mm", 0.0), "layout.word_spacing_mm", -font_mm / 2 + 0.01, 30.0)

    margins = layout.get("margins_mm")
    if isinstance(margins, (list, tuple)) and len(margins) == 4:
        margins = {"left": margins[0], "top": margins[1], "right": margins[2], "bottom": margins[3]}
    if not isinstance(margins, dict):
        raise SpecError("layout.margins_mm 必须是对象或 [left, top, right, bottom]")
    m = {k: _num(margins.get(k, 0), "layout.margins_mm.%s" % k, 0.0, 200.0)
         for k in ("left", "top", "right", "bottom")}

    canvas_dpi = dpi * ss
    canvas_px = (mm_to_px(page_mm[0], canvas_dpi), mm_to_px(page_mm[1], canvas_dpi))
    if canvas_px[0] > MAX_CANVAS_PX or canvas_px[1] > MAX_CANVAS_PX:
        raise SpecError("画布像素 %s 超过上限 %d（降低 dpi 或 supersample）" % (canvas_px, MAX_CANVAS_PX))
    if mm_to_px(page_mm[0], canvas_dpi) < mm_to_px(m["left"] + font_mm + m["right"], canvas_dpi):
        raise SpecError("纸宽不足以容纳左右边距与一个字")

    grid_mm = paper.get("grid_mm")
    if grid_mm is not None:
        grid_mm = _num(grid_mm, "paper.grid_mm", 1.0, 80.0)

    # 自定义背景图（可导入任意图片作为纸张底图）
    bg = paper.get("background")
    bg_cfg = None
    if bg:
        if isinstance(bg, str):
            bg = {"path": bg}
        if isinstance(bg, dict) and bg.get("path"):
            bg_path = resolve_path(bg.get("path"), spec_dir, roots, "paper.background",
                                   must_exist=True)
            if os.path.splitext(bg_path)[1].lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
                raise SpecError("paper.background 仅支持 png/jpg/jpeg/webp/bmp/gif: %s" % bg_path)
            mode = str(bg.get("mode") or "cover").lower()
            if mode not in ("cover", "contain", "tile", "stretch"):
                raise SpecError("paper.background.mode 可选 cover/contain/tile/stretch: %s" % mode)
            bg_cfg = {
                "path": bg_path,
                "mode": mode,
                "opacity": _num(bg.get("opacity", 1.0), "paper.background.opacity", 0.0, 1.0),
            }
        else:
            raise SpecError("paper.background 需要图片路径（字符串或 {path, mode, opacity}）")
    ink = cfg.get("ink") or {}
    ink_weight = _num(ink.get("weight", 1.0), "ink.weight", 0.5, 3.0)

    # 预览限制（预览用，不影响正式渲染）：preview.chars 只取前 N 个字符；max_pages 限制页数
    pv = cfg.get("preview") or {}
    preview_cfg = {
        "chars": _num(pv.get("chars", 0), "preview.chars", 0, 100000, integer=True) or None,
        "max_pages": _num(pv.get("max_pages", 0), "preview.max_pages", 0, 100, integer=True) or None,
    }

    jitter = {}
    for k, v in (cfg.get("jitter") or {}).items():
        jitter[k] = None if v is None else _num(v, "jitter.%s" % k, 0.0, 100.0)

    return {
        "spec_dir": spec_dir,
        "roots": roots,
        "input_path": inp,
        "output_pdf": out_pdf,
        "png_dir": png_dir,
        "png_prefix": str(cfg["output"].get("png_prefix") or "page"),
        "paper": {
            "style": style,
            "size_mm": page_mm,
            "paper_color": parse_color(paper.get("paper_color"), (255, 255, 255)),
            "line_color": parse_color(paper.get("line_color"), (185, 198, 214)),
            "line_width_mm": _num(paper.get("line_width_mm", 0.25), "paper.line_width_mm", 0.05, 3.0),
            "margin_line": bool(paper.get("margin_line", False)),
            "margin_line_color": parse_color(paper.get("margin_line_color"), (214, 138, 138)),
            "grid_mm": grid_mm,
            "background": bg_cfg,
        },
        "layout": {
            "dpi": dpi,
            "supersample": ss,
            "font_path": font,
            "font_size_mm": font_mm,
            "line_spacing_mm": line_mm,
            "word_spacing_mm": word_mm,
            "margins_mm": m,
            "start_chars": str(layout.get("start_chars") or ""),
        },
        "ink_rgb": parse_color(ink.get("color"), (27, 42, 74)),
        "ink_weight": ink_weight,
        "preview": preview_cfg,
        "formula": {
            "enabled": bool((cfg.get("formula") or {}).get("enabled", True)),
            "node": (cfg.get("formula") or {}).get("node") or None,
            "mode": _formula_mode((cfg.get("formula") or {}).get("mode", "hybrid")),
            "hand_font": (resolve_path((cfg.get("formula") or {}).get("hand_font"), spec_dir,
                                       roots, "formula.hand_font", must_exist=True)
                          if (cfg.get("formula") or {}).get("hand_font") else None),
            "restroke": bool((cfg.get("formula") or {}).get("restroke", True)),
            "pen": bool((cfg.get("formula") or {}).get("pen", True)),
            "penpath": bool((cfg.get("formula") or {}).get("penpath", False)),
        },
        "body_pen": _body_pen(cfg.get("body_pen")),
        "jitter": jitter,
        "randomness": _randomness(cfg.get("randomness")),
        "seed": cfg.get("seed"),
        "meta": {
            "title": (cfg.get("meta") or {}).get("title"),
            "author": (cfg.get("meta") or {}).get("author"),
        },
        "page_sizes_mm": dict(PAGE_SIZES_MM),
    }
