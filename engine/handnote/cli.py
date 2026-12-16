# coding: utf-8
"""命令行入口：python -m handnote <command>。

  render --spec spec.json          按 JSON 规格渲染
  quick  --input in.docx --out out.pdf [--paper-style ruled] [--dpi 200] ...
  probe                             打印环境与能力
"""
import argparse
import json
import os
import sys

from handnote import __version__
from handnote.spec import DEFAULT_FONT, SpecError, default_roots, load_spec_file, normalize

EXIT_OK = 0
EXIT_SPEC = 2
EXIT_RENDER = 3


def _emit(report, as_json):
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def cmd_render(args):
    cfg = load_spec_file(args.spec)
    from handnote.render import render
    report = render(cfg, log=None if args.json else (lambda m: print("[handnote] " + m, file=sys.stderr)))
    if not args.json:
        print("PDF: %s（%d 页，%d 字节）" % (report["output"]["pdf"], report["output"]["pages"], report["output"]["bytes"]))
    _emit(report, args.json)
    return EXIT_OK


def cmd_quick(args):
    raw = {
        "input": {"path": args.input},
        "output": {"pdf": args.out, "png_dir": args.png_dir},
        "layout": {"dpi": args.dpi, "supersample": args.supersample,
                   "font": args.font or DEFAULT_FONT,
                   "font_size_mm": args.font_size_mm, "line_spacing_mm": args.line_spacing_mm,
                   **({"word_spacing_mm": args.word_spacing_mm}
                      if args.word_spacing_mm is not None else {})},
        "seed": args.seed,
        "meta": {"title": args.title},
        "ink": {"color": args.ink_color, "weight": args.ink_weight},
        "paper": {"size": args.page, "style": args.paper_style,
                  **({"background": {"path": args.background,
                                     "mode": args.background_mode,
                                     "opacity": args.background_opacity}}
                     if args.background else {})},
        "preview": {"chars": args.preview_chars, "max_pages": args.preview_pages},
        "formula": {"enabled": not args.no_formula, "mode": args.formula_mode,
                    "hand_font": args.formula_font,
                    "penpath": bool(args.formula_penpath)},
        "body_pen": {"enabled": bool(args.body_pen),
                     "classes": (args.body_pen_classes or "letter,symbol").split(",")},
        "randomness": {"level": args.randomness,
                      "classes": {k: v for k, v in (
                          ("hanzi", args.randomness_hanzi),
                          ("letter", args.randomness_letter),
                          ("symbol", args.randomness_symbol),
                          ("formula", args.randomness_formula)) if v is not None}},
    }
    cwd = os.getcwd()
    cfg = normalize(raw, cwd, roots=default_roots(cwd))
    from handnote.render import render
    report = render(cfg, log=None if args.json else (lambda m: print("[handnote] " + m, file=sys.stderr)))
    if not args.json:
        print("PDF: %s（%d 页，%d 字节）" % (report["output"]["pdf"], report["output"]["pages"], report["output"]["bytes"]))
    _emit(report, args.json)
    return EXIT_OK


def cmd_probe(args):
    info = {"handnote": __version__, "python": sys.version.split()[0]}
    try:
        import PIL
        info["pillow"] = PIL.__version__
    except Exception as e:
        info["pillow"] = "缺失: %s" % e
    for mod, label in (("docx", "python-docx"), ("pymupdf", "pymupdf"), ("fitz", "fitz")):
        try:
            __import__(mod)
            info[label] = "OK"
        except Exception as e:
            info[label] = "缺失: %s" % e
    from handnote.render import ensure_vendor, lab_root
    try:
        info["vendor"] = ensure_vendor()
        import handright
        info["handright"] = getattr(handright, "__version__", "?")
    except Exception as e:
        info["vendor"] = "缺失: %s" % e
    info["lab_root"] = lab_root()
    info["default_font"] = DEFAULT_FONT
    info["default_font_exists"] = os.path.exists(DEFAULT_FONT)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return EXIT_OK


def build_parser():
    p = argparse.ArgumentParser(prog="python -m handnote", description="手写笔记引擎（实验阶段 0-1）")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("render", help="按 JSON 规格渲染")
    r.add_argument("--spec", required=True)
    r.add_argument("--json", action="store_true", help="只输出 JSON 报告")
    r.set_defaults(func=cmd_render)

    q = sub.add_parser("quick", help="免 spec 的快速渲染")
    q.add_argument("--input", required=True)
    q.add_argument("--out", required=True)
    q.add_argument("--png-dir", default=None)
    q.add_argument("--page", default="A4")
    q.add_argument("--paper-style", default="ruled", choices=["blank", "ruled", "grid", "dotted"])
    q.add_argument("--dpi", type=int, default=200)
    q.add_argument("--supersample", type=int, default=2)
    q.add_argument("--font", default=None)
    q.add_argument("--font-size-mm", type=float, default=7.5)
    q.add_argument("--line-spacing-mm", type=float, default=10.0)
    q.add_argument("--seed", default=None)
    q.add_argument("--randomness", type=float, default=1.0,
                   help="随机性强度（全局默认）：0=印刷对齐，1=默认，2=更潦草（上限 3）")
    q.add_argument("--randomness-hanzi", type=float, default=None,
                   help="汉字潦草度（不传则用 --randomness）")
    q.add_argument("--randomness-letter", type=float, default=None,
                   help="字母/数字潦草度（不传则用 --randomness）")
    q.add_argument("--randomness-symbol", type=float, default=None,
                   help="符号/标点潦草度（不传则用 --randomness）")
    q.add_argument("--randomness-formula", type=float, default=None,
                   help="公式潦草度（与 hanzi/letter/symbol 相乘；不传则用 --randomness）")
    q.add_argument("--ink-weight", type=float, default=1.0,
                   help="墨迹粗细倍率 0.5~3.0（1=默认）")
    q.add_argument("--ink-color", default="#1B2A4A", help="墨色，#RRGGBB")
    q.add_argument("--word-spacing-mm", type=float, default=None, help="字距（毫米，可负）")
    q.add_argument("--background", default=None, help="自定义背景图片路径")
    q.add_argument("--background-mode", default="cover",
                   choices=["cover", "contain", "tile", "stretch"])
    q.add_argument("--background-opacity", type=float, default=1.0)
    q.add_argument("--preview-chars", type=int, default=0, help="预览：只渲染前 N 个字符")
    q.add_argument("--preview-pages", type=int, default=0, help="预览：最多渲染 N 页")
    q.add_argument("--formula-mode", default="hybrid", choices=["hybrid", "jitter"])
    q.add_argument("--formula-font", default=None, help="公式手写字体（留空自动挑选）")
    q.add_argument("--no-formula", action="store_true", help="把公式标记当普通文本")
    q.add_argument("--formula-penpath", action="store_true",
                   help="公式里的数字/字母也改走单线笔画（Hershey）")
    q.add_argument("--body-pen", action="store_true",
                   help="正文里的数字/字母/符号改走单线笔画（需 --body-pen-classes）")
    q.add_argument("--body-pen-classes", default=None,
                   help="走单线笔画的正文类别，逗号分隔：hanzi,letter,symbol（默认 letter,symbol）")
    q.add_argument("--title", default=None)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_quick)

    pr = sub.add_parser("probe", help="打印环境与能力")
    pr.set_defaults(func=cmd_probe)
    return p


def _force_utf8_console():
    """Windows 控制台默认 GBK，中文日志会变成乱码；这里统一切到 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main(argv=None):
    _force_utf8_console()
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except SpecError as e:
        print("spec 错误: %s" % e, file=sys.stderr)
        return EXIT_SPEC
    except Exception as e:
        print("渲染失败: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return EXIT_RENDER
