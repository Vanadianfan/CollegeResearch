"""視覺化器統一 12 階配色定義（以周邊人口・從業人數 12 色帶為全專案基準）。"""

from __future__ import annotations

from typing import Any

# 統一 12 階主色帶（源自經濟普查從業人數配色）：深靛藍 → 青藍 → 翡翠綠 → 嫩綠 → 明黃 → 橘紅 → 緋紅
PALETTE_12_RGB: tuple[tuple[int, int, int], ...] = (
    (19, 32, 66),
    (24, 54, 108),
    (26, 84, 148),
    (22, 120, 168),
    (18, 158, 172),
    (34, 194, 152),
    (96, 220, 122),
    (174, 236, 86),
    (244, 232, 68),
    (255, 178, 52),
    (255, 114, 56),
    (255, 64, 118),
)

MESH_LAYER_ALPHAS: tuple[float, ...] = (
    0.80,
    0.84,
    0.87,
    0.89,
    0.91,
    0.92,
    0.93,
    0.95,
    0.96,
    0.97,
    0.98,
    0.99,
)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"


def export_palette_12() -> dict[str, Any]:
    """匯出統一 12 階配色（含 rgb / hex / rgba）供各視覺化器共用。"""
    return {
        "rgb": [list(c) for c in PALETTE_12_RGB],
        "hex": [rgb_to_hex(c) for c in PALETTE_12_RGB],
        "rgba": [
            f"rgba({c[0]}, {c[1]}, {c[2]}, {a:.2f})"
            for c, a in zip(PALETTE_12_RGB, MESH_LAYER_ALPHAS, strict=True)
        ],
    }
