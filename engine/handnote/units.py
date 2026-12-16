# coding: utf-8
"""单位换算与纸张尺寸（毫米 <-> 像素）。"""

MM_PER_INCH = 25.4

PAGE_SIZES_MM = {
    "A3": (297.0, 420.0),
    "A4": (210.0, 297.0),
    "A5": (148.0, 210.0),
    "B5": (176.0, 250.0),
    "LETTER": (215.9, 279.4),
    "LEGAL": (215.9, 355.6),
}


def mm_to_px(mm, dpi) -> int:
    return int(round(float(mm) / MM_PER_INCH * float(dpi)))


def page_size_mm(size):
    """size 可以是 'A4' 这类名字，也可以是 [宽mm, 高mm]。"""
    if isinstance(size, str):
        key = size.strip().upper()
        if key not in PAGE_SIZES_MM:
            raise ValueError("未知纸张尺寸: %s（可选 %s）" % (size, "/".join(PAGE_SIZES_MM)))
        return PAGE_SIZES_MM[key]
    if isinstance(size, (list, tuple)) and len(size) == 2:
        w, h = float(size[0]), float(size[1])
        if w <= 0 or h <= 0:
            raise ValueError("纸张尺寸必须为正数")
        return (w, h)
    raise ValueError("纸张尺寸格式错误: %r" % (size,))
