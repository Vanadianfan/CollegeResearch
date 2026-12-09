"""shared/transfer.py - 車站轉乘判斷與轉乘成本模組"""

from __future__ import annotations

import math
from typing import Any

from sqlalchemy import Connection, select

from rail_data.schema.models import (
    NetworkNode,
    OperationalLine,
    OperationalLineStop,
    RailLine,
    Station,
    StationAnchor,
    ranked_station_anchors_cte,
)

from .params import DEFAULT_PARAMS, REGION_PREF_CODES, NetworkParams

# 參數設定（維持模組層級常數以確保舊代碼完全相容）
WALK_SPEED_MPS = DEFAULT_PARAMS.walk_speed_mps
CIRCUITY_FACTOR = DEFAULT_PARAMS.circuity_factor
FIXED_TRANSFER_PENALTY_S = DEFAULT_PARAMS.fixed_transfer_penalty_s
MAX_TRANSFER_DISTANCE_M = DEFAULT_PARAMS.max_transfer_distance_m


def fast_distance_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """
    以局部等角投影計算精確地面距離 (公尺)，消除高緯度經度壓縮。
    東京約北緯35度，1度經度約91km，此函數可精確反映地面距離。
    """
    lat_rad = math.radians((lat1 + lat2) / 2.0)
    dx = math.radians(lon2 - lon1) * 6378137.0 * math.cos(lat_rad)
    dy = math.radians(lat2 - lat1) * 6378137.0
    return math.hypot(dx, dy)


def calculate_transfer_cost(
    distance_m: float,
    params: NetworkParams | None = None,
) -> tuple[float, float]:
    """
    計算轉乘時間成本。
    若兩線路交會於完全同一個點 (distance_m ~ 0)，純步行時間為 0，其餘固定轉乘成本照常計入。
    回傳: (walk_time_s, total_transfer_cost_s)
    """
    p = params or DEFAULT_PARAMS
    if distance_m < 1e-4:
        walk_time_s = 0.0
    else:
        walk_time_s = (distance_m * p.circuity_factor) / p.walk_speed_mps
    total_cost_s = walk_time_s + p.fixed_transfer_penalty_s
    return walk_time_s, total_cost_s


def get_all_operational_stop_coordinates(
    connection: Connection,
    region: str | None = None,
) -> dict[int, tuple[float, float, str, str]]:
    """
    載入運營網路所有停靠站 (operational_line_stop) 對應之 N02 物理座標。
    回傳: stop_id -> (lon, lat, stop_name, operational_line_name)
    """
    stmt = (
        select(
            OperationalLineStop.id,
            NetworkNode.lon,
            NetworkNode.lat,
            OperationalLineStop.stop_name,
            OperationalLine.name,
        )
        .join(
            OperationalLine,
            OperationalLine.id == OperationalLineStop.operational_line_id,
        )
        .join(
            StationAnchor,
            StationAnchor.id == OperationalLineStop.station_anchor_id,
        )
        .join(NetworkNode, NetworkNode.id == StationAnchor.node_id)
    )
    if region and region in REGION_PREF_CODES:
        stmt = stmt.where(
            OperationalLineStop.pref_code.in_(REGION_PREF_CODES[region])
        )

    coords: dict[int, tuple[float, float, str, str]] = {}
    for stop_id, lon, lat, stop_name, line_name in connection.execute(stmt):
        coords[stop_id] = (lon, lat, stop_name, line_name)
    return coords


def get_all_station_coordinates(
    connection: Connection,
) -> dict[int, tuple[float, float, str, str]]:
    """
    載入所有車站之代表坐標 (primary anchor)。
    回傳: station_id -> (lon, lat, station_name, line_name)
    """
    ranked_anchor = ranked_station_anchors_cte("ranked_anchor")
    stmt = (
        select(
            Station.id,
            NetworkNode.lon,
            NetworkNode.lat,
            Station.name,
            RailLine.name,
        )
        .select_from(ranked_anchor)
        .join(Station, Station.id == ranked_anchor.c.station_id)
        .join(RailLine, RailLine.id == Station.line_id)
        .join(NetworkNode, NetworkNode.id == ranked_anchor.c.node_id)
        .where(ranked_anchor.c.rank_no == 1)
    )
    coords: dict[int, tuple[float, float, str, str]] = {}
    for st_id, lon, lat, st_name, line_name in connection.execute(stmt):
        coords[st_id] = (lon, lat, st_name, line_name)
    return coords


def get_transferable_stations(
    connection: Connection,
    station_id: int,
    max_distance_m: float | None = None,
    station_coords: dict[int, tuple[float, float, str, str]] | None = None,
    params: NetworkParams | None = None,
) -> list[dict[str, Any]]:
    """
    給出一個車站 id，輸出所有距離在上限以內的可轉乘車站列表與詳細資訊。
    """
    p = params or DEFAULT_PARAMS
    dist_limit = max_distance_m if max_distance_m is not None else p.max_transfer_distance_m

    if station_coords is None:
        station_coords = get_all_station_coordinates(connection)

    if station_id not in station_coords:
        return []

    base_lon, base_lat, _base_name, _base_line = station_coords[station_id]
    results: list[dict[str, Any]] = []

    # 粗篩經緯度範圍 (0.008度約 700~900m)
    delta_deg = (dist_limit / 111000.0) * 1.5

    for other_id, (o_lon, o_lat, o_name, o_line) in station_coords.items():
        if other_id == station_id:
            continue
        if abs(base_lat - o_lat) > delta_deg or abs(base_lon - o_lon) > delta_deg:
            continue

        dist_m = fast_distance_m(base_lon, base_lat, o_lon, o_lat)
        if dist_m <= dist_limit:
            walk_s, total_s = calculate_transfer_cost(dist_m, params=p)
            results.append({
                "station_id": other_id,
                "station_name": o_name,
                "line_name": o_line,
                "distance_m": round(dist_m, 2),
                "walk_time_s": round(walk_s, 1),
                "total_time_s": round(total_s, 1),
                "edge_repr": f"{station_id}-{other_id}",
            })

    results.sort(key=lambda item: item["distance_m"])
    return results


def get_transferable_station_ids(
    connection: Connection,
    station_id: int,
    max_distance_m: float | None = None,
    station_coords: dict[int, tuple[float, float, str, str]] | None = None,
    params: NetworkParams | None = None,
) -> list[int]:
    """
    給出一個車站 id，僅輸出符合定義的可轉乘車站 id 清單。
    """
    stations = get_transferable_stations(
        connection,
        station_id,
        max_distance_m=max_distance_m,
        station_coords=station_coords,
        params=params,
    )
    return [item["station_id"] for item in stations]
