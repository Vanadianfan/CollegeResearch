"""跨 HTML 視覺化器共用之前端元件資源載入介面。"""

from __future__ import annotations

from pathlib import Path

WEB_COMMON_DIR = Path(__file__).resolve().parent


def load_scale_bar_css() -> str:
    """讀取共用比例尺樣式表。"""
    return (WEB_COMMON_DIR / "scale_bar.css").read_text(encoding="utf-8").strip()


def load_scale_bar_js() -> str:
    """讀取共用比例尺模組（含 GRS80 測地換算與動態縮尺列繪製）。"""
    return (WEB_COMMON_DIR / "scale_bar.js").read_text(encoding="utf-8").strip()
