"""共用對數色階與截斷 Voronoi 幾何計算工具（供視覺化器使用）。"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any

MAX_MERCATOR_LAT = 85.05112878
EARTH_CIRCUMFERENCE_M = 2.0 * math.pi * 6378137.0


def format_scale_tick(
    value: float, *, suffix: str = "", scientific: bool = False
) -> str:
    """將色階刻度格式化為易讀字串（小數指標自動採精簡科學記號）。"""
    if scientific:
        if value == 0.0:
            return f"0{suffix}"
        text = f"{value:.1e}".replace("e-0", "e-").replace("e+0", "e+")
        return f"{text}{suffix}"
    if value >= 100.0:
        return f"{round(value):,}{suffix}"
    if value >= 10.0:
        rounded = round(value)
        return f"{rounded:,}{suffix}"
    if value >= 1.0:
        if abs(value - round(value)) < 0.05:
            return f"{round(value):,}{suffix}"
        return f"{value:.1f}{suffix}"
    return f"{value:.2g}{suffix}"


def _quantile_bounds(
    values: Iterable[float | int | None],
    *,
    low_q: float,
    high_q: float,
    positive_only: bool = True,
) -> tuple[float, float, int]:
    """抽取有效數值並回傳 (low_val, high_val, sample_count)。"""
    if positive_only:
        clean = sorted(float(v) for v in values if v is not None and float(v) > 0.0)
    else:
        clean = sorted(float(v) for v in values if v is not None)
    count = len(clean)
    if count == 0:
        return 0.0, 0.0, 0
    lo_idx = min(count - 1, max(0, int((count - 1) * low_q)))
    hi_idx = min(count - 1, max(0, int((count - 1) * high_q)))
    return clean[lo_idx], clean[hi_idx], count


def compute_nationwide_log_scale(
    values: Iterable[float | int | None],
    *,
    num_tiers: int = 12,
    low_q: float = 0.01,
    high_q: float = 0.999,
    integer_breaks: bool = False,
) -> dict[str, Any]:
    """針對正值資料以 [low_q, high_q] 截尾計算等比對數色階。

    傳回包含 ``kind``（``"log"``）、``min``、``max``、``ratio``、``breaks``
    （長度 ``num_tiers``）、``ticks``（5 個等距對數刻度標籤）與 ``sampleCount`` 之字典。
    """
    if num_tiers < 2:
        raise ValueError("num_tiers 必須至少為 2。")

    vmin, vmax, count = _quantile_bounds(
        values, low_q=low_q, high_q=high_q, positive_only=True
    )
    if count == 0:
        vmin = 1.0
        vmax = float(10**num_tiers if integer_breaks else 100.0)
    else:
        if integer_breaks:
            vmin = max(1.0, math.floor(vmin))
        if vmax <= vmin:
            vmax = max(vmin * (2.0**num_tiers), vmin + float(num_tiers))

    ratio = (vmax / vmin) ** (1.0 / num_tiers)
    raw_breaks = [vmin * (ratio**k) for k in range(num_tiers)]

    if integer_breaks:
        int_breaks: list[int] = []
        for idx, raw in enumerate(raw_breaks):
            val = max(1, math.floor(raw)) if idx == 0 else max(1, math.ceil(raw))
            if int_breaks and val <= int_breaks[-1]:
                val = int_breaks[-1] + 1
            int_breaks.append(val)
        breaks: list[int] | list[float] = int_breaks
        vmax_eff = max(vmax, float(int_breaks[-1] + 1))
    else:
        decimals = 8 if vmax < 1.0 else 4
        breaks = [round(v, decimals) for v in raw_breaks]
        vmax_eff = vmax

    use_sci = (not integer_breaks) and vmax_eff < 1.0
    tick_positions = (0.0, 0.25, 0.5, 0.75, 1.0)
    ticks: list[str] = []
    for idx, frac in enumerate(tick_positions):
        val = vmin * ((vmax_eff / vmin) ** frac)
        ticks.append(
            format_scale_tick(
                val,
                suffix="+" if idx == len(tick_positions) - 1 else "",
                scientific=use_sci,
            )
        )

    decimals_meta = 8 if vmax_eff < 1.0 else 4
    return {
        "kind": "log",
        "min": round(vmin, decimals_meta),
        "max": round(vmax_eff, decimals_meta),
        "ratio": round(ratio, 4),
        "breaks": breaks,
        "ticks": ticks,
        "sampleCount": count,
        "lowQ": low_q,
        "highQ": high_q,
    }


def compute_linear_scale(
    values: Iterable[float | int | None],
    *,
    num_tiers: int = 12,
    low_q: float = 0.01,
    high_q: float = 0.999,
) -> dict[str, Any]:
    """針對正值資料以 [low_q, high_q] 截尾計算線性等距色階（適用對稱分布如調和中心性）。"""
    if num_tiers < 2:
        raise ValueError("num_tiers 必須至少為 2。")

    vmin, vmax, count = _quantile_bounds(
        values, low_q=low_q, high_q=high_q, positive_only=True
    )
    if count == 0:
        vmin = 0.0
        vmax = 1.0
    elif vmax <= vmin:
        vmax = vmin + max(abs(vmin) * 0.1, 1e-6)

    step = (vmax - vmin) / num_tiers
    decimals = 8 if vmax < 1.0 else 4
    breaks = [round(vmin + step * k, decimals) for k in range(num_tiers)]
    use_sci = vmax < 1.0
    tick_positions = (0.0, 0.25, 0.5, 0.75, 1.0)
    ticks: list[str] = []
    for idx, frac in enumerate(tick_positions):
        val = vmin + (vmax - vmin) * frac
        ticks.append(
            format_scale_tick(
                val,
                suffix="+" if idx == len(tick_positions) - 1 else "",
                scientific=use_sci,
            )
        )

    return {
        "kind": "linear",
        "min": round(vmin, decimals),
        "max": round(vmax, decimals),
        "step": round(step, decimals),
        "breaks": breaks,
        "ticks": ticks,
        "sampleCount": count,
        "lowQ": low_q,
        "highQ": high_q,
    }


def mercator_project(lon: float, lat: float) -> tuple[float, float]:
    """與視覺化器前端完全一致之 Web Mercator 世界座標投影（範圍 [0, 1]）。"""
    safe_lat = max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat))
    x = (lon + 180.0) / 360.0
    rad = math.radians(safe_lat)
    y = (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0
    return (x, y)


def _clip_polygon_half_plane(
    poly: list[tuple[float, float]],
    mx: float,
    my: float,
    nx: float,
    ny: float,
) -> list[tuple[float, float]]:
    """以 Sutherland-Hodgman 演算法保留滿足 (p - m)·n >= 0 的半平面多邊形。"""
    if not poly:
        return []
    out: list[tuple[float, float]] = []
    n_pts = len(poly)
    prev_x, prev_y = poly[-1]
    prev_d = (prev_x - mx) * nx + (prev_y - my) * ny
    prev_in = prev_d >= 0.0

    for i in range(n_pts):
        curr_x, curr_y = poly[i]
        curr_d = (curr_x - mx) * nx + (curr_y - my) * ny
        curr_in = curr_d >= 0.0

        if curr_in:
            if not prev_in:
                denom = prev_d - curr_d
                if abs(denom) > 1e-24:
                    t = prev_d / denom
                    out.append((prev_x + t * (curr_x - prev_x), prev_y + t * (curr_y - prev_y)))
            out.append((curr_x, curr_y))
        elif prev_in:
            denom = prev_d - curr_d
            if abs(denom) > 1e-24:
                t = prev_d / denom
                out.append((prev_x + t * (curr_x - prev_x), prev_y + t * (curr_y - prev_y)))

        prev_x, prev_y, prev_d, prev_in = curr_x, curr_y, curr_d, curr_in

    return out


def compute_clipped_voronoi_mercator(
    sites: Mapping[int, tuple[float, float]],
    *,
    radius_m: float = 2000.0,
    circle_segments: int = 20,
) -> dict[int, list[float]]:
    """在 Web Mercator 平面上計算各站點之半徑截斷 Voronoi 凸多邊形。

    :param sites: ``group_id -> (lon, lat)`` 對應字典
    :param radius_m: 最大截斷半徑（公尺，預設 2,000 m）
    :param circle_segments: 近似圓形初始多邊形邊數（預設 20 邊形）
    :returns: ``group_id -> [x0, y0, x1, y1, ...]`` 扁平化 Mercator 頂點座標
    """
    if not sites or radius_m <= 0.0:
        return {}

    unit_circle = [
        (
            math.cos(2.0 * math.pi * k / circle_segments),
            math.sin(2.0 * math.pi * k / circle_segments),
        )
        for k in range(circle_segments)
    ]

    projected: dict[int, tuple[float, float, float]] = {}
    max_radius_w = 0.0
    for gid, (lon, lat) in sites.items():
        wx, wy = mercator_project(lon, lat)
        safe_lat = max(-MAX_MERCATOR_LAT, min(MAX_MERCATOR_LAT, lat))
        radius_w = radius_m / (EARTH_CIRCUMFERENCE_M * math.cos(math.radians(safe_lat)))
        projected[gid] = (wx, wy, radius_w)
        max_radius_w = max(max_radius_w, radius_w)

    cell_size = max(max_radius_w * 2.05, 1e-6)
    grid: dict[tuple[int, int], list[int]] = {}
    for gid, (wx, wy, _) in projected.items():
        gx = math.floor(wx / cell_size)
        gy = math.floor(wy / cell_size)
        grid.setdefault((gx, gy), []).append(gid)

    result: dict[int, list[float]] = {}
    for gid, (wx, wy, rw) in projected.items():
        gx = math.floor(wx / cell_size)
        gy = math.floor(wy / cell_size)
        cutoff_sq = (2.01 * rw) ** 2

        neighbors: list[tuple[float, float, float]] = []
        for dx_cell in (-1, 0, 1):
            for dy_cell in (-1, 0, 1):
                for other_id in grid.get((gx + dx_cell, gy + dy_cell), ()):
                    if other_id == gid:
                        continue
                    ox, oy, _ = projected[other_id]
                    dx = wx - ox
                    dy = wy - oy
                    d2 = dx * dx + dy * dy
                    if 1e-22 < d2 < cutoff_sq:
                        neighbors.append((d2, ox, oy))

        neighbors.sort(key=lambda item: item[0])
        poly = [(wx + rw * cx, wy + rw * cy) for cx, cy in unit_circle]

        for _, ox, oy in neighbors:
            if len(poly) < 3:
                break
            mx = 0.5 * (wx + ox)
            my = 0.5 * (wy + oy)
            nx = wx - ox
            ny = wy - oy
            # 快速外接圓檢查：若最遠頂點已落於保留半平面內，無需裁切
            poly = _clip_polygon_half_plane(poly, mx, my, nx, ny)

        if len(poly) < 3:
            continue

        # 去除極短退化頂點並壓縮為扁平化座標陣列（小數 8 位約 0.4 m 精度）
        cleaned: list[tuple[float, float]] = []
        for px, py in poly:
            if not cleaned or math.hypot(px - cleaned[-1][0], py - cleaned[-1][1]) > 1e-10:
                cleaned.append((px, py))
        if len(cleaned) >= 2 and math.hypot(
            cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]
        ) <= 1e-10:
            cleaned.pop()
        if len(cleaned) >= 3:
            flat: list[float] = []
            for px, py in cleaned:
                flat.append(round(px, 8))
                flat.append(round(py, 8))
            result[gid] = flat

    return result
