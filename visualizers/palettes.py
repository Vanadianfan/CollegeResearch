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


# 車站類型（C1–C5）高對比離散 5 色定義（兼顧淺／深色底圖與色覺辨識度）
STATION_TYPE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": 1,
        "code": "C1",
        "name": "幹線・結節拠点型",
        "short": "乗降客数・中心性・効率損失が高水準",
        "rgb": (230, 57, 86),
    },
    {
        "id": 2,
        "code": "C2",
        "name": "都心高密度・高冗長型",
        "short": "周辺人口が高く代替路線が密（迂回小）",
        "rgb": (245, 166, 35),
    },
    {
        "id": 3,
        "code": "C3",
        "name": "郊外幹線・迂回負荷型",
        "short": "利用は中〜低水準・運休時の迂回倍率が大",
        "rgb": (30, 185, 144),
    },
    {
        "id": 4,
        "code": "C4",
        "name": "支線・分断リスク型",
        "short": "分断OD比率が高く孤立リスクが大きい",
        "rgb": (155, 93, 229),
    },
    {
        "id": 5,
        "code": "C5",
        "name": "周縁ローカル型",
        "short": "利用・周辺人口・中心性とも低水準の地方駅",
        "rgb": (76, 126, 200),
    },
)


def export_station_type_palette() -> list[dict[str, Any]]:
    """匯出車站類型 5 色離散定義供視覺化器共用。"""
    return [
        {
            "id": spec["id"],
            "code": spec["code"],
            "name": spec["name"],
            "short": spec["short"],
            "rgb": list(spec["rgb"]),
            "hex": rgb_to_hex(spec["rgb"]),
        }
        for spec in STATION_TYPE_SPECS
    ]
