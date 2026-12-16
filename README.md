# Handnote 手写体引擎

一个把 `docx / txt / md` 转成带纸张背景、手写笔画和数学公式的 PDF/PNG 的 Python 引擎。它是从 handnote-lab 抽取出的核心发布版本，包含完整的手写体生成管线，不依赖外部工作台或插件。此引擎参考多个开源项目：swechhasingh/Handwritong-synthesis,Gsllchb/Handright,因此部分许可不完善。旨在解决现有类似的其他项目不够全面的问题，文字、符号、字母以及复杂数学公式的手写转换都可以实现，或许可以实现生成手写高数笔记等。

此项目由ai辅助完成。

![手写正文与公式样张](docs/preview-math.png)

## 特性

- 输入：`.docx`（段落、表格、OMML 公式转 LaTeX）、`.txt`、`.md`
- 输出：多页 PDF、可选逐页 PNG，支持回读页数与页面尺寸
- 正文：Handright 8.2.0 排版；可选使用 Hershey 单线笔迹和汉字书写中轴逐笔绘制
- 数学公式：行内 `$...$` / 块级 `$$...$$`；MathJax 转 SVG 后做手写化（手写字体字形、笔画表、骨架重描、单线笔迹四级兜底）
- 随机性：全局潦草度 + `hanzi / letter / symbol / formula` 分类调节，固定种子可复现
- 版式：纸张尺寸、横线/方格/点阵/空白、纸张与横线/边线颜色、页边距、字号、行距、字距
- 墨色与笔画粗细：RGB 墨色，`ink.weight` 对墨迹层做膨胀/收缩
- 自定义底图：`cover / contain / tile / stretch` 四种铺法及透明度
- 缺字处理：常用符号替换、Unicode 上下标笔迹补画、公式字形兜底

## 目录

```text
github/
├─ engine/
│  └─ handnote/                  # 自包含的 Python 包
│     ├─ cli.py                 # 命令行
│     ├─ paths.py               # 包内资源路径
│     ├─ spec.py                # JSON 规格校验与路径白名单
│     ├─ render.py              # 主渲染流程、布局、笔迹写入器与 Handright 钩子
│     ├─ docx_in.py             # docx / txt 读取
│     ├─ omml.py                # Word OMML → LaTeX
│     ├─ formula.py             # 公式解析、MathJax 桥、槽位与折行
│     ├─ formula_svg.js         # LaTeX → SVG（Node + MathJax）
│     ├─ glyphmix.py            # 公式字形手写化
│     ├─ penpath.py             # 单线笔迹、汉字中轴笔迹
│     ├─ restroke.py            # 骨架重描
│     ├─ strokes.py             # 手工笔画表
│     ├─ glyphs.py              # 缺字、上下标、宽度辅助
│     ├─ randomness.py          # 随机性参数解析
│     ├─ paper.py               # 纸张背景
│     ├─ pdf_out.py             # PDF 输出与校验
│     ├─ units.py               # 单位与纸张尺寸
│     ├─ data/                  # Hershey、汉字中轴、映射表等数据
│     ├─ assets/fonts/          # BoLeHuaiShuti、Caveat、Kalam
│     └─ vendor/
│        ├─ handright/          # 上游 Handright 8.2.0 源码（未改）
│        ├─ mathjax/            # MathJax 3.2.2 本地运行文件
│        └─ LICENSE.txt
├─ examples/                    # 输入样例
└─ docs/                        # 样张与示例 PDF
```

## 环境与依赖

已在本机验证：Python 3.12、Pillow 12.3、python-docx、PyMuPDF、Handright 8.2.0、Node（用于公式）。

Python 依赖：

```bash
pip install pillow numpy python-docx pymupdf
```

公式转换需要 Node.js 可执行文件，可用 `HANDNOTE_NODE` 指定路径；否则从 `PATH` 查找。MathJax 已随包内 `vendor/mathjax` 打包，不联网。

## 快速开始

在 `github/` 目录下：

```bash
PYTHONPATH=engine python -m handnote probe
```

用纯文本快速生成：

```bash
PYTHONPATH=engine python -m handnote quick \
  --input examples/sample.txt \
  --out out/sample.pdf \
  --png-dir out/sample-png \
  --seed demo-001
```

数学公式与全笔迹模式：

```bash
PYTHONPATH=engine python -m handnote quick \
  --input examples/stepG-handnote.txt \
  --out out/math.pdf \
  --body-pen --body-pen-classes hanzi,letter,symbol \
  --formula-penpath \
  --seed handnote-stepG-001
```

> `quick` 的输入与输出路径必须在允许目录内：当前工作目录、`github/` 根目录，或通过 `HANDNOTE_ALLOWED_ROOTS` 以路径分隔符追加的目录。用相对路径时从当前工作目录解析。

其他常用参数：`--page A4`、`--paper-style ruled|grid|dotted|blank`、`--dpi 200`、`--supersample 2`、`--font-size-mm 7.5`、`--line-spacing-mm 10`、`--word-spacing-mm 0.6`、`--randomness 1.0`、`--ink-weight 1.0`、`--ink-color '#1B2A4A'`、`--background`、`--formula-mode hybrid|jitter`、`--no-formula`、`--preview-chars`、`--preview-pages`、`--json`。完整列表见 `python -m handnote quick --help`。

### 使用 JSON 规格渲染

```bash
PYTHONPATH=engine python -m handnote render --spec spec.json
```

规格中的路径相对于 `spec.json` 所在目录解析；输入、输出、字体和背景图都受允许目录约束。参考 `engine/handnote/spec.py` 的 `DEFAULT_SPEC`：

```json
{
  "input": { "path": "../examples/sample.docx" },
  "output": { "pdf": "../out/sample.pdf", "png_dir": "../out/png", "png_prefix": "page" },
  "paper": { "size": "A4", "style": "ruled", "paper_color": "#FBF8F1", "margin_line": true },
  "layout": { "dpi": 200, "supersample": 2, "font_size_mm": 7.5, "line_spacing_mm": 10.0, "word_spacing_mm": 0.6 },
  "ink": { "color": "#1B2A4A", "weight": 1.0 },
  "randomness": { "level": 1.0, "classes": { "hanzi": 1.0, "letter": 1.0, "symbol": 1.0, "formula": 1.0 } },
  "formula": { "enabled": true, "mode": "hybrid", "penpath": false },
  "body_pen": { "enabled": false, "classes": ["letter", "symbol"] },
  "seed": "demo-001"
}
```

## 渲染机制

1. `docx_in` 读取输入；`.docx` 中的 OMML 公式经 `omml` 转成 `$...$`。
2. `formula.plan` 解析公式，经 `formula_svg.js`（MathJax）生成 SVG，再在 `glyphmix` 中逐字形手写化并栅格成掩膜；正文里的公式被替换成占位符 U+E000。
3. `render` 通过 `_prepare_layout` 构造纸张底图和版式，通过 `render._Hooks` 临时替换 `handright._core` 的内部函数，以记录公式占位符位置、按字符类别施加扰动，并在退出时恢复。
4. 公式掩膜贴回对应位置，应用墨迹粗细处理；有自定义底图时先合成纸张线。
5. 页面缩放到目标 DPI，写出 PDF 与可选 PNG，并用 PyMuPDF 回读校验。

笔迹层级（公式与可选正文单线）：

- 手写字体字形（BoLeHuaiShuti / Caveat / Kalam 或系统字体）
- `strokes.py` 手工笔画
- `restroke.py` 从印刷轮廓提取骨架后重描
- `penpath.py` Hershey 单线或汉字中轴数据（`hanzi_medians.json`）

## 输出

`render` 返回 JSON 报告（`--json` 时输出到 stdout），包含：

- `pages`、`page_px`、`output.pdf`、`output.png`
- `output.pages` / `output.bytes` / `output.page_pt`（PDF 回读校验）
- `formula`：计数、降级列表、未放置列表、超右边界列表、位置明细
- `randomness`：各级别与 clamp 记录
- `glyphs`：字体缺字与替换列表
- `body_pen`：各笔迹类型计数与回退统计

## 已知限制

- OMML 只覆盖常见结构（分式、上下标、根式、大型运算符、定界符、矩阵、极限、函数名、重音、等式阵列等），复杂 Word 公式可能降级为文本，报告中的 `formula.degraded` 会列出原因。
- 暂不处理图片、文本框、页眉页脚、编号前缀；表格按行输出并用 ` | ` 连接单元格。
- Handright 内部函数钩子绑定 8.2.0 实现，升级上游前需先跑回归。
- 笔迹与公式算法里仍保留一些说明“为什么这样写”的中文注释；这些不是外部依赖。
- 暂无正式测试目录与 `pyproject.toml`。

## 样例

![符号样张](docs/preview-symbols.png)

- [示例 PDF](docs/demo.pdf)
- [数学与笔迹样例文本](examples/stepG-handnote.txt)
- [符号样例文本](examples/repro-symbols.txt)
- [Word 公式样例](examples/math.docx)
