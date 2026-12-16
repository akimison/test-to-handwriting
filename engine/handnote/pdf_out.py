# coding: utf-8
"""PDF 输出与回读校验。"""
import os


def save_pdf(images, path, dpi, title=None, author=None):
    if not images:
        raise ValueError("没有可输出的页面")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    kwargs = {"resolution": float(dpi), "save_all": True}
    if len(images) > 1:
        kwargs["append_images"] = list(images[1:])
    if title:
        kwargs["title"] = str(title)
    if author:
        kwargs["author"] = str(author)
    images[0].save(path, "PDF", **kwargs)
    return path


def verify_pdf(path):
    """用 PyMuPDF 回读，确认页数、页面尺寸与文件大小。"""
    import importlib

    try:
        mod = importlib.import_module("pymupdf")
    except ImportError:
        mod = importlib.import_module("fitz")
    doc = mod.open(path)
    try:
        rect = doc[0].rect
        info = {
            "pages": doc.page_count,
            "page_pt": [round(rect.width, 2), round(rect.height, 2)],
            "bytes": os.path.getsize(path),
        }
    finally:
        doc.close()
    return info
