# coding: utf-8
"""包内资源路径的统一入口。"""
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_DIR.parents[1]
DATA_DIR = PACKAGE_DIR / "data"
FONTS_DIR = PACKAGE_DIR / "assets" / "fonts"
VENDOR_DIR = PACKAGE_DIR / "vendor"


def data_path(name: str) -> str:
    return str(DATA_DIR / name)


def font_path(*parts: str) -> str:
    return str(FONTS_DIR.joinpath(*parts))
