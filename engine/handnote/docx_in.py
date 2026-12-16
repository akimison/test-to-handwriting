# coding: utf-8
"""输入读取：docx / txt / md -> 带公式标记（$...$ / $$...$$）的文本行。

阶段 1 的取舍（如实记录）：
- docx 段落按文档顺序输出，空段落保留为空行；
- 表格按行输出，单元格用 " | " 连接（不做表格线框）；
- OMML 公式转成 LaTeX 标记（见 omml.py），覆盖度有限，转换告警计入 stats；
- 图片、文本框、页眉页脚、编号前缀不处理。
"""
import os

_CTRL_KEEP = {"\n"}


def _clean(text: str) -> str:
    out = []
    for ch in text:
        if ch in _CTRL_KEEP:
            out.append(ch)
        elif ch == "\t":
            out.append("  ")
        elif ord(ch) < 32 or ord(ch) == 127:
            continue
        else:
            out.append(ch)
    return "".join(out)


def _read_plain(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _docx_lines(path: str):
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table

    from handnote.omml import omml_to_tex

    doc = Document(path)
    lines = []
    stats = {"paragraphs": 0, "tables": 0, "table_cells": 0, "math": 0,
             "math_warnings": [], "drawings": 0}

    def para_text(p_el) -> str:
        parts = []

        def walk(el):
            for child in el:
                tag = child.tag
                if tag == qn("m:oMath"):
                    stats["math"] += 1
                    tex, warns = omml_to_tex(child)
                    for w in warns:
                        if w not in stats["math_warnings"]:
                            stats["math_warnings"].append(w)
                    if tex:
                        parts.append("$" + tex + "$")
                    continue
                if tag == qn("m:oMathPara"):
                    walk(child)
                    continue
                if tag in (qn("w:t"), qn("m:t")):
                    if child.text:
                        parts.append(child.text)
                    continue
                if tag == qn("w:tab"):
                    parts.append("\t")
                    continue
                if tag == qn("w:br"):
                    parts.append("\n")
                    continue
                walk(child)

        walk(p_el)
        return "".join(parts)

    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            stats["paragraphs"] += 1
            stats["drawings"] += len(child.findall(".//" + qn("w:drawing")))
            lines.append(para_text(child))
        elif child.tag == qn("w:tbl"):
            stats["tables"] += 1
            table = Table(child, doc)
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    stats["table_cells"] += 1
                    cells.append(_clean(cell.text).replace("\n", " ").strip())
                lines.append(" | ".join(cells))
    return lines, stats


def read_text(path: str):
    """返回 (lines, stats)。lines 为按文档顺序的文本行列表。"""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".docx":
        lines, stats = _docx_lines(path)
        kind = "docx"
    elif ext in (".txt", ".md", ".markdown", ""):
        text = _read_plain(path)
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        stats = {"paragraphs": len(lines), "tables": 0, "table_cells": 0, "math": 0,
                 "math_warnings": [], "drawings": 0}
        kind = "text"
    else:
        raise ValueError("不支持的输入格式: %s（阶段 1 支持 .docx/.txt/.md）" % ext)

    lines = [_clean(line) for line in lines]
    joined = "\n".join(lines).strip("\n")
    stats = dict(stats)
    stats.update({
        "kind": kind,
        "lines": len(lines),
        "chars": len(joined),
        "nonblank_lines": sum(1 for line in lines if line.strip()),
    })
    return lines, stats
