"""擷取東京圈外推範圍之居住／從業網格與鐵路疊加資料並輸出視覺化 HTML。"""

from __future__ import annotations

from pathlib import Path

from pyproj import Geod
from sqlalchemy import Connection, func, inspect, select
from sqlalchemy.orm import aliased

from population_data.economic_schema import EconomicMesh
from population_data.schema import PopulationMesh
from rail_data.paths import PROJECT_ROOT
from rail_data.schema import AtomicSegment, NetworkNode, StationGroup
from shared.console import print_done
from shared.db import create_sqlite_engine
from visualizers.scales import compute_nationwide_log_scale

from .render import html_document

DEFAULT_OUTPUT_HTML = PROJECT_ROOT / "population_visualizer.html"
DEFAULT_BUFFER_M = 5000.0
GEOD = Geod(ellps="GRS80")


def compute_tokyo_buffered_bounds(
    rail_database: Path,
    buffer_m: float = DEFAULT_BUFFER_M,
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float], int]:
    """計算現行全東京圈車站組座標包圍盒，並以 GRS80 測地線向四周外推 buffer_m 公尺。"""
    path = rail_database.expanduser().resolve()
    engine = create_sqlite_engine(path, readonly=True)
    try:
        with engine.connect() as con:
            min_lon, max_lon, min_lat, max_lat, cnt = con.execute(
                select(
                    func.min(StationGroup.midpoint_lon),
                    func.max(StationGroup.midpoint_lon),
                    func.min(StationGroup.midpoint_lat),
                    func.max(StationGroup.midpoint_lat),
                    func.count(),
                ).where(
                    StationGroup.region == "tokyo",
                    StationGroup.midpoint_lon.is_not(None),
                    StationGroup.midpoint_lat.is_not(None),
                )
            ).one()
            if (
                not cnt
                or min_lon is None
                or max_lon is None
                or min_lat is None
                or max_lat is None
            ):
                raise ValueError("無法自鐵路網路資料庫取得東京圈車站組座標。")
            raw_bounds = (
                float(min_lon),
                float(min_lat),
                float(max_lon),
                float(max_lat),
            )
            mid_lon = (raw_bounds[0] + raw_bounds[2]) * 0.5
            mid_lat = (raw_bounds[1] + raw_bounds[3]) * 0.5
            west, _, _ = GEOD.fwd(raw_bounds[0], mid_lat, 270.0, buffer_m)
            east, _, _ = GEOD.fwd(raw_bounds[2], mid_lat, 90.0, buffer_m)
            _, south, _ = GEOD.fwd(mid_lon, raw_bounds[1], 180.0, buffer_m)
            _, north, _ = GEOD.fwd(mid_lon, raw_bounds[3], 0.0, buffer_m)
            return (
                (float(west), float(south), float(east), float(north)),
                raw_bounds,
                int(cnt),
            )
    finally:
        engine.dispose()


def load_rail_overlay(
    rail_database: Path,
    bounds: tuple[float, float, float, float],
) -> tuple[list[list[object]], list[list[object]]]:
    path = rail_database.expanduser().resolve()
    if not path.is_file():
        return [], []
    west, south, east, north = bounds
    engine = create_sqlite_engine(path, readonly=True)
    try:
        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            required = {
                "atomic_segment",
                "network_node",
                "rail_line",
                "station_anchor",
                "station_component",
                "station",
                "station_group",
            }
            if not required <= tables:
                return [], []
            n1 = aliased(NetworkNode, name="n1")
            n2 = aliased(NetworkNode, name="n2")
            rail_segments = [
                [
                    round(float(r[0]), 6),
                    round(float(r[1]), 6),
                    round(float(r[2]), 6),
                    round(float(r[3]), 6),
                ]
                for r in connection.execute(
                    select(n1.lon, n1.lat, n2.lon, n2.lat)
                    .select_from(AtomicSegment)
                    .join(n1, n1.id == AtomicSegment.from_node_id)
                    .join(n2, n2.id == AtomicSegment.to_node_id)
                    .where(
                        func.min(n1.lon, n2.lon) <= east,
                        func.max(n1.lon, n2.lon) >= west,
                        func.min(n1.lat, n2.lat) <= north,
                        func.max(n1.lat, n2.lat) >= south,
                    )
                )
            ]
            stations = [
                [
                    round(float(r[0]), 6),
                    round(float(r[1]), 6),
                    str(r[2]),
                    1 if r[3] == "tokyo" else 0,
                ]
                for r in connection.execute(
                    select(
                        StationGroup.midpoint_lon,
                        StationGroup.midpoint_lat,
                        StationGroup.display_name,
                        StationGroup.region,
                    ).where(
                        StationGroup.midpoint_lon.between(west, east),
                        StationGroup.midpoint_lat.between(south, north),
                    )
                )
            ]
            return rail_segments, stations
    finally:
        engine.dispose()


def create_visualizer(
    residents_con: Connection,
    economic_con: Connection,
    rail_database: Path,
    output_path: Path,
    *,
    buffer_m: float = DEFAULT_BUFFER_M,
) -> None:
    bounds, raw_bounds, tokyo_group_count = compute_tokyo_buffered_bounds(
        rail_database, buffer_m=buffer_m
    )
    west, south, east, north = bounds

    res_rows = residents_con.execute(
        select(
            PopulationMesh.mesh_code,
            PopulationMesh.population,
            PopulationMesh.disclosure_status,
            PopulationMesh.aggregation_target_mesh_code,
            PopulationMesh.aggregated_mesh_codes,
        )
        .where(
            PopulationMesh.east_lon >= west,
            PopulationMesh.west_lon <= east,
            PopulationMesh.north_lat >= south,
            PopulationMesh.south_lat <= north,
        )
        .order_by(PopulationMesh.mesh_code)
    ).all()

    econ_rows = economic_con.execute(
        select(
            EconomicMesh.mesh_code,
            EconomicMesh.employees,
        )
        .where(
            EconomicMesh.east_lon >= west,
            EconomicMesh.west_lon <= east,
            EconomicMesh.north_lat >= south,
            EconomicMesh.south_lat <= north,
        )
        .order_by(EconomicMesh.mesh_code)
    ).all()

    if not res_rows and not econ_rows:
        raise ValueError("東京圈外推範圍內沒有可顯示的人口或從業人數網格。")

    # 精簡 JSON 結構：若無保密處理，僅輸出 [mesh_code, population]
    compact_residents: list[list[object]] = []
    for code, pop, disc, target, agg in res_rows:
        if disc == 0 and target is None and agg is None:
            compact_residents.append([code, int(pop)])
        else:
            compact_residents.append([code, int(pop), int(disc), target, agg])

    compact_employees: list[list[object]] = [
        [code, int(emp)] for code, emp in econ_rows
    ]

    all_residents = residents_con.scalars(
        select(PopulationMesh.population).where(PopulationMesh.population > 0)
    ).all()
    all_employees = economic_con.scalars(
        select(EconomicMesh.employees).where(EconomicMesh.employees > 0)
    ).all()
    scales = {
        "residents": compute_nationwide_log_scale(all_residents, integer_breaks=True),
        "employees": compute_nationwide_log_scale(all_employees, integer_breaks=True),
    }

    rails, stations = load_rail_overlay(rail_database, bounds)
    payload = {
        "bounds": [round(v, 6) for v in bounds],
        "rawBounds": [round(v, 6) for v in raw_bounds],
        "bufferM": buffer_m,
        "tokyoGroupCount": tokyo_group_count,
        "scales": scales,
        "residents": compact_residents,
        "employees": compact_employees,
        "rails": rails,
        "stations": stations,
    }

    output = output_path.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(html_document(payload), encoding="utf-8")
    print_done(
        f"雙模式人口網格視覺化 HTML 輸出完成：{output} "
        f"（居住人口 {len(res_rows):,} 網格／從業人數 {len(econ_rows):,} 網格／"
        f"鐵路路段 {len(rails):,} 筆／車站組 {len(stations):,} 組）"
    )
