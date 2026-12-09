"""驗證並以雙模式視覺化 2020 年 250 公尺居住人口網格與 2021 年 500 公尺經濟普查從業人數網格。"""

from __future__ import annotations

import argparse
import json
import math
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path

from pyproj import Geod
from sqlalchemy import Connection, func, inspect, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from population_data.economic_schema import (
    ECONOMIC_SCHEMA_VERSION,
    EconomicMesh,
    EconomicMetadata,
    EconomicSchemaMismatchError,
    connect_economic_database,
)
from population_data.mesh import fifth_mesh_bounds, fourth_mesh_bounds
from population_data.schema import (
    POPULATION_SCHEMA_VERSION,
    PopulationMesh,
    PopulationMetadata,
    PopulationSchemaMismatchError,
    connect_database,
)
from rail_data.paths import (
    ECONOMIC_DB_PATH,
    PROJECT_ROOT,
    RAIL_DB_PATH,
    RESIDENTS_DB_PATH,
)
from rail_data.schema import (
    AtomicSegment,
    NetworkNode,
    StationGroup,
)
from shared.console import (
    print_done,
    print_error,
    print_ok,
    print_section,
    print_task_header,
    print_warn,
)
from shared.db import create_sqlite_engine, get_user_version
from shared.preflight import check_population_visualizer_inputs

DEFAULT_OUTPUT_HTML = PROJECT_ROOT / "population_visualizer.html"
DEFAULT_BUFFER_M = 5000.0
GEOD = Geod(ellps="GRS80")


@dataclass(slots=True)
class CheckResult:
    level: str
    message: str
    details: list[str] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "驗證 250 公尺居住人口網格與 500 公尺從業人數網格資料庫，"
            "並輸出涵蓋東京圈車站組座標外推 5 公里範圍之雙模式視覺化 HTML。"
        )
    )
    parser.add_argument(
        "residents_db",
        nargs="?",
        type=Path,
        default=RESIDENTS_DB_PATH,
        help="250 公尺居住人口網格資料庫路徑（預設：residents_mesh.sqlite）",
    )
    parser.add_argument(
        "--economic-db",
        type=Path,
        default=ECONOMIC_DB_PATH,
        help="500 公尺經濟普查網格資料庫路徑（預設：economic_mesh.sqlite）",
    )
    parser.add_argument(
        "--rail-db",
        type=Path,
        default=RAIL_DB_PATH,
        help="鐵路網路資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--buffer-m",
        type=float,
        default=DEFAULT_BUFFER_M,
        help="東京圈車站組座標外推距離（公尺，預設：5000 公尺）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_HTML,
        help="輸出 HTML 檔案路徑（預設：population_visualizer.html）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="僅驗證資料庫內容，不產生 HTML",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="將警告也視為失敗",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="產生完成後自動以預設瀏覽器開啟 HTML",
    )
    return parser.parse_args()


def validate_residents_database(connection: Connection) -> list[CheckResult]:
    results: list[CheckResult] = []
    version = get_user_version(connection)
    results.append(
        CheckResult(
            "OK" if version == POPULATION_SCHEMA_VERSION else "ERROR",
            f"居住人口資料庫結構版本={version}"
            if version == POPULATION_SCHEMA_VERSION
            else f"居住人口資料庫結構版本={version}（預期 {POPULATION_SCHEMA_VERSION}）",
        )
    )
    metadata = dict(
        connection.execute(
            select(PopulationMetadata.key, PopulationMetadata.value)
        ).all()
    )
    expected_metadata = {
        "census_year": "2020",
        "datum": "JGD2011",
        "mesh_size_m": "250",
        "stats_id": "T001142",
        "population_field": "T001142001",
    }
    mismatches = [
        f"{key}={metadata.get(key)!r}（預期 {value!r}）"
        for key, value in expected_metadata.items()
        if metadata.get(key) != value
    ]
    results.append(
        CheckResult(
            "ERROR" if mismatches else "OK",
            "居住人口中繼資料不一致"
            if mismatches
            else "居住人口資料定義：2020 / JGD2011 / 250m / T001142001",
            mismatches,
        )
    )
    row_count, population_sum, primary_count = connection.execute(
        select(
            func.count(),
            func.coalesce(func.sum(PopulationMesh.population), 0),
            func.count(func.distinct(PopulationMesh.primary_mesh_code)),
        ).select_from(PopulationMesh)
    ).one()
    results.append(
        CheckResult(
            "ERROR" if row_count == 0 else "OK",
            f"居住人口網格 {row_count:,} 筆｜一次網格 {primary_count:,} 個｜"
            f"總人口 {population_sum:,} 人",
        )
    )
    invalid = list(
        connection.scalars(
            select(PopulationMesh.mesh_code)
            .where(
                or_(
                    func.length(PopulationMesh.mesh_code) != 10,
                    PopulationMesh.mesh_code.op("GLOB")("*[^0-9]*"),
                    PopulationMesh.primary_mesh_code
                    != func.substr(PopulationMesh.mesh_code, 1, 4),
                    PopulationMesh.population < 0,
                )
            )
            .limit(10)
        ).all()
    )
    results.append(
        CheckResult(
            "ERROR" if invalid else "OK",
            "居住人口網格代碼或數值異常"
            if invalid
            else "居住人口網格代碼與數值格式正常",
            invalid,
        )
    )

    geometry_errors: list[str] = []
    for row in connection.execute(
        select(
            PopulationMesh.mesh_code,
            PopulationMesh.west_lon,
            PopulationMesh.south_lat,
            PopulationMesh.east_lon,
            PopulationMesh.north_lat,
        )
    ):
        bounds = fifth_mesh_bounds(row[0])
        expected = (
            bounds.west_lon,
            bounds.south_lat,
            bounds.east_lon,
            bounds.north_lat,
        )
        if any(
            not math.isclose(value, target, abs_tol=1e-12)
            for value, target in zip(row[1:], expected)
        ):
            geometry_errors.append(row[0])
            if len(geometry_errors) >= 10:
                break
    results.append(
        CheckResult(
            "ERROR" if geometry_errors else "OK",
            "250 公尺網格邊界計算異常"
            if geometry_errors
            else "250 公尺網格邊界與 KEY_CODE 完全一致",
            geometry_errors,
        )
    )
    return results


def validate_economic_database(connection: Connection) -> list[CheckResult]:
    results: list[CheckResult] = []
    version = get_user_version(connection)
    results.append(
        CheckResult(
            "OK" if version == ECONOMIC_SCHEMA_VERSION else "ERROR",
            f"經濟普查資料庫結構版本={version}"
            if version == ECONOMIC_SCHEMA_VERSION
            else f"經濟普查資料庫結構版本={version}（預期 {ECONOMIC_SCHEMA_VERSION}）",
        )
    )
    metadata = dict(
        connection.execute(
            select(EconomicMetadata.key, EconomicMetadata.value)
        ).all()
    )
    expected_metadata = {
        "census_year": "2021",
        "datum": "JGD2011",
        "mesh_size_m": "500",
        "stats_id": "T001162",
        "employees_field": "T001162022",
    }
    mismatches = [
        f"{key}={metadata.get(key)!r}（預期 {value!r}）"
        for key, value in expected_metadata.items()
        if metadata.get(key) != value
    ]
    results.append(
        CheckResult(
            "ERROR" if mismatches else "OK",
            "經濟普查中繼資料不一致"
            if mismatches
            else "經濟普查資料定義：2021 / JGD2011 / 500m / T001162022",
            mismatches,
        )
    )
    row_count, emp_sum, primary_count = connection.execute(
        select(
            func.count(),
            func.coalesce(func.sum(EconomicMesh.employees), 0),
            func.count(func.distinct(EconomicMesh.primary_mesh_code)),
        ).select_from(EconomicMesh)
    ).one()
    results.append(
        CheckResult(
            "ERROR" if row_count == 0 else "OK",
            f"從業人數網格 {row_count:,} 筆｜一次網格 {primary_count:,} 個｜"
            f"總從業人數 {emp_sum:,} 人",
        )
    )
    invalid = list(
        connection.scalars(
            select(EconomicMesh.mesh_code)
            .where(
                or_(
                    func.length(EconomicMesh.mesh_code) != 9,
                    EconomicMesh.mesh_code.op("GLOB")("*[^0-9]*"),
                    EconomicMesh.primary_mesh_code
                    != func.substr(EconomicMesh.mesh_code, 1, 4),
                    EconomicMesh.employees < 0,
                )
            )
            .limit(10)
        ).all()
    )
    results.append(
        CheckResult(
            "ERROR" if invalid else "OK",
            "經濟普查網格代碼或數值異常"
            if invalid
            else "經濟普查網格代碼與數值格式正常",
            invalid,
        )
    )

    geometry_errors: list[str] = []
    for row in connection.execute(
        select(
            EconomicMesh.mesh_code,
            EconomicMesh.west_lon,
            EconomicMesh.south_lat,
            EconomicMesh.east_lon,
            EconomicMesh.north_lat,
        )
    ):
        bounds = fourth_mesh_bounds(row[0])
        expected = (
            bounds.west_lon,
            bounds.south_lat,
            bounds.east_lon,
            bounds.north_lat,
        )
        if any(
            not math.isclose(value, target, abs_tol=1e-12)
            for value, target in zip(row[1:], expected)
        ):
            geometry_errors.append(row[0])
            if len(geometry_errors) >= 10:
                break
    results.append(
        CheckResult(
            "ERROR" if geometry_errors else "OK",
            "500 公尺網格邊界計算異常"
            if geometry_errors
            else "500 公尺網格邊界與 KEY_CODE 完全一致",
            geometry_errors,
        )
    )
    return results


def print_results(results: list[CheckResult]) -> None:
    for result in results:
        if result.level == "OK":
            print_ok(result.message)
        elif result.level == "WARN":
            print_warn(result.message)
        else:
            print_error(result.message)
        for detail in result.details:
            print(f"       - {detail}")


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
            if not cnt or min_lon is None or max_lon is None or min_lat is None or max_lat is None:
                raise ValueError("無法自鐵路網路資料庫取得東京圈車站組座標。")
            raw_bounds = (float(min_lon), float(min_lat), float(max_lon), float(max_lat))
            mid_lon = (raw_bounds[0] + raw_bounds[2]) * 0.5
            mid_lat = (raw_bounds[1] + raw_bounds[3]) * 0.5
            west, _, _ = GEOD.fwd(raw_bounds[0], mid_lat, 270.0, buffer_m)
            east, _, _ = GEOD.fwd(raw_bounds[2], mid_lat, 90.0, buffer_m)
            _, south, _ = GEOD.fwd(mid_lon, raw_bounds[1], 180.0, buffer_m)
            _, north, _ = GEOD.fwd(mid_lon, raw_bounds[3], 0.0, buffer_m)
            return (float(west), float(south), float(east), float(north)), raw_bounds, int(cnt)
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
                [round(float(r[0]), 6), round(float(r[1]), 6), round(float(r[2]), 6), round(float(r[3]), 6)]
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


def html_document(payload: dict[str, object]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>東京圏 人口メッシュ可視化（居住人口・従業者数）</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; width: 100%; height: 100%; overflow: hidden; }}
  body {{
    background: #0d1117;
    color: #f0f4f8;
    font-family: "Hiragino Sans", "Hiragino Kaku Gothic ProN", "Yu Gothic", Meiryo, sans-serif;
    font-size: 13px;
  }}
  canvas {{ display: block; width: 100%; height: 100%; cursor: grab; touch-action: none; }}
  canvas.dragging {{ cursor: grabbing; }}
  .panel {{
    position: absolute;
    z-index: 2;
    background: rgba(13, 17, 23, .90);
    border: 1px solid #3c4654;
    border-radius: 10px;
    padding: 10px 14px;
    line-height: 1.55;
    backdrop-filter: blur(8px);
    box-shadow: 0 6px 24px rgba(0, 0, 0, .42);
  }}
  #modeBar {{
    top: 12px;
    left: 50%;
    transform: translateX(-50%);
    padding: 4px;
    display: flex;
    align-items: center;
    gap: 4px;
    border-radius: 999px;
    pointer-events: auto;
  }}
  .mode-btn {{
    appearance: none;
    border: none;
    background: transparent;
    color: #b4c0ce;
    font-family: inherit;
    font-size: 13px;
    font-weight: 600;
    padding: 7px 16px;
    border-radius: 999px;
    cursor: pointer;
    transition: background .16s ease, color .16s ease, box-shadow .16s ease;
    white-space: nowrap;
  }}
  .mode-btn:hover {{ color: #ffffff; background: rgba(255, 255, 255, .07); }}
  .mode-btn.active[data-mode="residents"] {{
    background: linear-gradient(90deg, #e24242, #f59e0b);
    color: #11151c;
    box-shadow: 0 2px 10px rgba(245, 158, 11, .35);
  }}
  .mode-btn.active[data-mode="employees"] {{
    background: linear-gradient(90deg, #06b6d4, #22c55e);
    color: #0b141a;
    box-shadow: 0 2px 10px rgba(6, 182, 212, .35);
  }}
  #summary {{
    top: 12px;
    left: 12px;
    max-width: 340px;
    pointer-events: auto;
  }}
  #detail {{
    right: 12px;
    bottom: 12px;
    min-width: 245px;
    pointer-events: none;
  }}
  .title {{ font-weight: 700; font-size: 14px; margin-bottom: 4px; }}
  .muted {{ color: #9aa7b6; font-size: 12px; }}
  .legend-wrap {{ margin-top: 8px; }}
  .legend-steps {{
    display: grid;
    grid-template-columns: repeat(12, 1fr);
    gap: 2px;
    height: 11px;
    margin-top: 4px;
  }}
  .legend-cell {{ border-radius: 2px; }}
  .legend-ticks {{
    display: flex;
    justify-content: space-between;
    font-size: 11px;
    color: #b8c4d1;
    margin-top: 3px;
  }}
  .controls {{
    display: flex;
    gap: 12px;
    margin-top: 7px;
    padding-top: 6px;
    border-top: 1px solid rgba(255, 255, 255, .10);
    font-size: 12px;
    color: #cbd5e1;
  }}
  .controls label {{ display: inline-flex; align-items: center; gap: 5px; cursor: pointer; }}
  .dot-tokyo {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #ff5c8a; margin-right: 4px; }}
  .dot-other {{ display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #94a3b8; margin-right: 4px; }}
  .line-rail {{ display: inline-block; width: 12px; height: 3px; background: #000000; border: 1px solid rgba(255, 255, 255, .45); border-radius: 1px; vertical-align: 2px; margin-right: 4px; }}
  .swatch {{ display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 6px; vertical-align: -1px; }}
</style>
</head>
<body>
<canvas id="map" aria-label="東京圏 居住人口・従業者数メッシュ可視化"></canvas>
<div id="modeBar" class="panel" role="tablist" aria-label="表示モード切替">
  <button class="mode-btn active" data-mode="residents" role="tab" aria-selected="true">居住人口（2020年・250m）</button>
  <button class="mode-btn" data-mode="employees" role="tab" aria-selected="false">従業者数（2021年・500m）</button>
</div>
<div id="summary" class="panel"></div>
<div id="detail" class="panel"><span class="muted">メッシュにカーソルを合わせてください</span></div>
<script>
const source = {data};
const canvas = document.getElementById('map');
const ctx = canvas.getContext('2d');
const summaryEl = document.getElementById('summary');
const detailEl = document.getElementById('detail');
const modeButtons = [...document.querySelectorAll('.mode-btn')];

const MODES = {{
  residents: {{
    label: '2020年 居住人口（250mメッシュ）',
    unit: '人',
    valueLabel: '居住人口',
    cellW: 1 / 320,
    cellH: 1 / 480,
    breaks: [1, 15, 40, 90, 180, 320, 520, 800, 1200, 1800, 2600, 4000],
    colors: [
      'rgba(30, 36, 78, 0.80)',
      'rgba(40, 58, 122, 0.84)',
      'rgba(38, 92, 152, 0.87)',
      'rgba(32, 134, 156, 0.89)',
      'rgba(48, 174, 134, 0.91)',
      'rgba(116, 206, 98, 0.92)',
      'rgba(196, 224, 72, 0.93)',
      'rgba(248, 200, 52, 0.95)',
      'rgba(250, 142, 42, 0.96)',
      'rgba(236, 78, 56, 0.97)',
      'rgba(204, 34, 108, 0.98)',
      'rgba(255, 128, 228, 0.99)'
    ],
    legendColors: [
      '#1e244e', '#283a7a', '#265c98', '#20869c',
      '#30ae86', '#74ce62', '#c4e048', '#f8c834',
      '#fa8e2a', '#ec4e38', '#cc226c', '#ff80e4'
    ],
    ticks: ['1', '90', '520', '1,800', '4,000+']
  }},
  employees: {{
    label: '2021年 経済センサス 従業者数（500mメッシュ）',
    unit: '人',
    valueLabel: '従業者数',
    cellW: 1 / 160,
    cellH: 1 / 240,
    breaks: [1, 25, 80, 200, 450, 900, 1800, 3500, 7000, 14000, 28000, 50000],
    colors: [
      'rgba(19, 32, 66, 0.80)',
      'rgba(24, 54, 108, 0.84)',
      'rgba(26, 84, 148, 0.87)',
      'rgba(22, 120, 168, 0.89)',
      'rgba(18, 158, 172, 0.91)',
      'rgba(34, 194, 152, 0.92)',
      'rgba(96, 220, 122, 0.93)',
      'rgba(174, 236, 86, 0.95)',
      'rgba(244, 232, 68, 0.96)',
      'rgba(255, 178, 52, 0.97)',
      'rgba(255, 114, 56, 0.98)',
      'rgba(255, 64, 118, 0.99)'
    ],
    legendColors: [
      '#132042', '#18366c', '#1a5494', '#1678a8',
      '#129eac', '#22c298', '#60dc7a', '#aeec56',
      '#f4e844', '#ffb234', '#ff7238', '#ff4076'
    ],
    ticks: ['1', '200', '1,800', '14,000', '50,000+']
  }}
}};

function fifthBounds(code) {{
  let south = Number(code.slice(0, 2)) * 2 / 3;
  let west = 100 + Number(code.slice(2, 4));
  south += Number(code[4]) * 5 / 60 + Number(code[6]) * 30 / 3600;
  west += Number(code[5]) * 7.5 / 60 + Number(code[7]) * 45 / 3600;
  let h = 30 / 3600, w = 45 / 3600;
  for (const ch of code.slice(8, 10)) {{
    const q = Number(ch) - 1;
    h /= 2; w /= 2;
    west += (q % 2) * w;
    south += Math.floor(q / 2) * h;
  }}
  return [west, south, west + w, south + h];
}}

function fourthBounds(code) {{
  let south = Number(code.slice(0, 2)) * 2 / 3;
  let west = 100 + Number(code.slice(2, 4));
  south += Number(code[4]) * 5 / 60 + Number(code[6]) * 30 / 3600;
  west += Number(code[5]) * 7.5 / 60 + Number(code[7]) * 45 / 3600;
  const q = Number(code[8]) - 1;
  const h = 15 / 3600, w = 22.5 / 3600;
  west += (q % 2) * w;
  south += Math.floor(q / 2) * h;
  return [west, south, west + w, south + h];
}}

function bucketIndex(val, breaks) {{
  for (let i = breaks.length - 1; i >= 0; i--) {{
    if (val >= breaks[i]) return i;
  }}
  return 0;
}}

function bucketRangeLabel(bi, breaks) {{
  const lo = breaks[bi].toLocaleString('ja-JP');
  if (bi === breaks.length - 1) return `${{lo}} 以上`;
  const hi = (breaks[bi + 1] - 1).toLocaleString('ja-JP');
  return `${{lo}} 〜 ${{hi}}`;
}}

function prepareLayer(rawRows, modeKey, boundsFn) {{
  const cfg = MODES[modeKey];
  const buckets = Array.from({{ length: cfg.colors.length }}, () => []);
  const index = new Map();
  const primarySet = new Set();
  let total = 0, maxVal = 0, count = 0;

  for (const r of rawRows) {{
    const code = r[0];
    const val = r[1];
    const b = boundsFn(code);
    const bi = bucketIndex(val, cfg.breaks);
    const item = {{
      code,
      val,
      bi,
      disclosure: r.length > 2 ? r[2] : 0,
      target: r.length > 3 ? r[3] : null,
      aggregated: r.length > 4 ? r[4] : null,
      b
    }};
    buckets[bi].push(item);
    const primary = code.slice(0, 4);
    primarySet.add(primary);
    const baseWest = 100 + Number(primary.slice(2, 4));
    const baseSouth = Number(primary.slice(0, 2)) * 2 / 3;
    const ix = Math.round((b[0] - baseWest) / cfg.cellW);
    const iy = Math.round((b[1] - baseSouth) / cfg.cellH);
    index.set(`${{primary}}:${{ix}}:${{iy}}`, item);
    total += val;
    if (val > maxVal) maxVal = val;
    count++;
  }}
  return {{
    buckets,
    index,
    primaries: [...primarySet].sort(),
    total,
    maxVal,
    count
  }};
}}

const layers = {{
  residents: prepareLayer(source.residents, 'residents', fifthBounds),
  employees: prepareLayer(source.employees, 'employees', fourthBounds)
}};

let activeMode = 'residents';
let showRail = true;
let showBox = true;
let dpr = 1, width = 0, height = 0;
let centerLon = (source.bounds[0] + source.bounds[2]) / 2;
let centerLat = (source.bounds[1] + source.bounds[3]) / 2;
let scale = 1;
let dragging = false, lastX = 0, lastY = 0;
let touches = new Map(), pinchDistance = 0;
let lastMouse = null;

// 經度依中心緯度補償 cos(lat)，使東京圈正方 5km 外推範圍維持正確長寬比
const cosLat = Math.cos(centerLat * Math.PI / 180);

function project(lon, lat) {{
  return [(lon - centerLon) * cosLat * scale + width / 2, (centerLat - lat) * scale + height / 2];
}}
function unproject(x, y) {{
  return [(x - width / 2) / (scale * cosLat) + centerLon, centerLat - (y - height / 2) / scale];
}}

function renderSummary() {{
  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  const cells = cfg.legendColors.map(c => `<span class="legend-cell" style="background:${{c}}"></span>`).join('');
  const ticks = cfg.ticks.map(t => `<span>${{t}}</span>`).join('');
  summaryEl.innerHTML = `
    <div class="title">${{cfg.label}}</div>
    <div>範囲：東京圏全駅グループ（${{source.tokyoGroupCount.toLocaleString('ja-JP')}}組）＋外周 ${{(source.bufferM / 1000).toFixed(0)}} km</div>
    <div>表示：${{layer.count.toLocaleString('ja-JP')}} メッシュ ／ 合計 ${{layer.total.toLocaleString('ja-JP')}} ${{cfg.unit}}</div>
    <div>最大値：${{layer.maxVal.toLocaleString('ja-JP')}} ${{cfg.unit}} ／ 一次メッシュ ${{layer.primaries.length}} 区分</div>
    <div class="legend-wrap">
      <div class="muted">12段階カラー区分（${{cfg.valueLabel}}）</div>
      <div class="legend-steps">${{cells}}</div>
      <div class="legend-ticks">${{ticks}}</div>
    </div>
    <div class="controls">
      <label><input type="checkbox" id="chkRail" ${{showRail ? 'checked' : ''}}> 鉄道路線・駅</label>
      <label><input type="checkbox" id="chkBox" ${{showBox ? 'checked' : ''}}> 範囲枠線</label>
    </div>
    <div class="muted" style="margin-top:4px;">
      <span class="dot-tokyo"></span>東京圏駅　<span class="dot-other"></span>圏外駅　<span class="line-rail"></span>鉄道
    </div>
    <div class="muted">ドラッグ：移動　ピンチ／スクロール：拡大縮小　1・2キー：モード切替</div>
  `;
  document.getElementById('chkRail').addEventListener('change', e => {{ showRail = e.target.checked; draw(); }});
  document.getElementById('chkBox').addEventListener('change', e => {{ showBox = e.target.checked; draw(); }});
}}

function resize(first = false) {{
  dpr = window.devicePixelRatio || 1;
  width = innerWidth;
  height = innerHeight;
  canvas.width = Math.round(width * dpr);
  canvas.height = Math.round(height * dpr);
  canvas.style.width = width + 'px';
  canvas.style.height = height + 'px';
  if (first) {{
    const lonSpan = Math.max(.001, (source.bounds[2] - source.bounds[0]) * cosLat);
    const latSpan = Math.max(.001, source.bounds[3] - source.bounds[1]);
    scale = .92 * Math.min(width / lonSpan, height / latSpan);
  }}
  draw();
}}

function draw() {{
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = '#0d1117';
  ctx.fillRect(0, 0, width, height);

  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  const showGrid = scale * cfg.cellH > 6;

  // 依色階分桶批次繪製，維持大範圍高密度縮放流暢度
  for (let bi = 0; bi < layer.buckets.length; bi++) {{
    const items = layer.buckets[bi];
    if (!items.length) continue;
    ctx.fillStyle = cfg.colors[bi];
    for (let i = 0; i < items.length; i++) {{
      const b = items[i].b;
      const p1 = project(b[0], b[3]);
      const p2 = project(b[2], b[1]);
      if (p2[0] < 0 || p1[0] > width || p2[1] < 0 || p1[1] > height) continue;
      ctx.fillRect(p1[0], p1[1], Math.max(1, p2[0] - p1[0]), Math.max(1, p2[1] - p1[1]));
    }}
  }}

  if (showGrid) {{
    ctx.strokeStyle = 'rgba(230, 238, 246, .16)';
    ctx.lineWidth = .5;
    ctx.beginPath();
    for (let bi = 0; bi < layer.buckets.length; bi++) {{
      const items = layer.buckets[bi];
      for (let i = 0; i < items.length; i++) {{
        const b = items[i].b;
        const p1 = project(b[0], b[3]);
        const p2 = project(b[2], b[1]);
        if (p2[0] < 0 || p1[0] > width || p2[1] < 0 || p1[1] > height) continue;
        ctx.rect(p1[0], p1[1], p2[0] - p1[0], p2[1] - p1[1]);
      }}
    }}
    ctx.stroke();
  }}

  if (showBox) {{
    // 東京圈外推 5km 方形範圍（實線）與原始東京圈車站組包圍盒（虛線）
    const b1 = project(source.bounds[0], source.bounds[3]);
    const b2 = project(source.bounds[2], source.bounds[1]);
    ctx.save();
    ctx.strokeStyle = 'rgba(255, 255, 255, .45)';
    ctx.lineWidth = 1.2;
    ctx.strokeRect(b1[0], b1[1], b2[0] - b1[0], b2[1] - b1[1]);
    const r1 = project(source.rawBounds[0], source.rawBounds[3]);
    const r2 = project(source.rawBounds[2], source.rawBounds[1]);
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = 'rgba(255, 160, 190, .55)';
    ctx.strokeRect(r1[0], r1[1], r2[0] - r1[0], r2[1] - r1[1]);
    ctx.restore();
  }}

  if (showRail) {{
    ctx.strokeStyle = '#000000';
    ctx.lineWidth = Math.max(0.8, Math.min(1.8, scale / 1400));
    ctx.beginPath();
    for (const r of source.rails) {{
      const a = project(r[0], r[1]);
      const b = project(r[2], r[3]);
      if ((a[0] < 0 && b[0] < 0) || (a[0] > width && b[0] > width) || (a[1] < 0 && b[1] < 0) || (a[1] > height && b[1] > height)) continue;
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
    }}
    ctx.stroke();

    const radius = Math.max(1.8, Math.min(3.5, scale / 900));
    ctx.fillStyle = '#94a3b8';
    for (const s of source.stations) {{
      if (s[3] === 1) continue;
      const p = project(s[0], s[1]);
      if (p[0] < -4 || p[0] > width + 4 || p[1] < -4 || p[1] > height + 4) continue;
      ctx.beginPath();
      ctx.arc(p[0], p[1], radius * 0.8, 0, Math.PI * 2);
      ctx.fill();
    }}
    ctx.fillStyle = '#ff5c8a';
    for (const s of source.stations) {{
      if (s[3] !== 1) continue;
      const p = project(s[0], s[1]);
      if (p[0] < -4 || p[0] > width + 4 || p[1] < -4 || p[1] > height + 4) continue;
      ctx.beginPath();
      ctx.arc(p[0], p[1], radius, 0, Math.PI * 2);
      ctx.fill();
    }}
  }}
}}

function meshAt(x, y) {{
  const [lon, lat] = unproject(x, y);
  const cfg = MODES[activeMode];
  const layer = layers[activeMode];
  for (const primary of layer.primaries) {{
    const west = 100 + Number(primary.slice(2, 4));
    const south = Number(primary.slice(0, 2)) * 2 / 3;
    if (lon < west || lon >= west + 1 || lat < south || lat >= south + 2 / 3) continue;
    const ix = Math.floor((lon - west) / cfg.cellW + 1e-9);
    const iy = Math.floor((lat - south) / cfg.cellH + 1e-9);
    return layer.index.get(`${{primary}}:${{ix}}:${{iy}}`) || null;
  }}
  return null;
}}

function updateDetail(clientX, clientY) {{
  const rect = canvas.getBoundingClientRect();
  const m = meshAt(clientX - rect.left, clientY - rect.top);
  const cfg = MODES[activeMode];
  if (!m) {{
    detailEl.innerHTML = `<span class="muted">該当メッシュに${{cfg.valueLabel}}データがありません</span>`;
    return;
  }}
  const color = cfg.legendColors[m.bi];
  const tier = `区分 ${{m.bi + 1}}/12（${{bucketRangeLabel(m.bi, cfg.breaks)}} ${{cfg.unit}}）`;
  if (activeMode === 'residents') {{
    detailEl.innerHTML = `
      <div class="title">250mメッシュ ${{m.code}}</div>
      <div>居住人口（総数）：${{m.val.toLocaleString('ja-JP')}} 人</div>
      <div><span class="swatch" style="background:${{color}}"></span>${{tier}}</div>
      <div>秘匿処理：${{m.disclosure}}</div>
      <div>合算先：${{m.target || 'なし'}}</div>
      <div>合算対象：${{m.aggregated || 'なし'}}</div>
    `;
  }} else {{
    detailEl.innerHTML = `
      <div class="title">500mメッシュ ${{m.code}}</div>
      <div>従業者数（全産業）：${{m.val.toLocaleString('ja-JP')}} 人</div>
      <div><span class="swatch" style="background:${{color}}"></span>${{tier}}</div>
    `;
  }}
}}

function setMode(mode) {{
  if (mode === activeMode || !MODES[mode]) return;
  activeMode = mode;
  for (const btn of modeButtons) {{
    const isActive = btn.dataset.mode === mode;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-selected', isActive ? 'true' : 'false');
  }}
  renderSummary();
  draw();
  if (lastMouse) updateDetail(lastMouse[0], lastMouse[1]);
}}

for (const btn of modeButtons) {{
  btn.addEventListener('click', () => setMode(btn.dataset.mode));
}}
addEventListener('keydown', e => {{
  if (e.key === '1') setMode('residents');
  if (e.key === '2') setMode('employees');
}});

canvas.addEventListener('mousedown', e => {{
  dragging = true;
  lastX = e.clientX;
  lastY = e.clientY;
  canvas.classList.add('dragging');
}});
addEventListener('mouseup', () => {{
  dragging = false;
  canvas.classList.remove('dragging');
}});
addEventListener('mousemove', e => {{
  lastMouse = [e.clientX, e.clientY];
  if (dragging) {{
    centerLon -= (e.clientX - lastX) / (scale * cosLat);
    centerLat += (e.clientY - lastY) / scale;
    lastX = e.clientX;
    lastY = e.clientY;
    draw();
  }} else {{
    updateDetail(e.clientX, e.clientY);
  }}
}});
canvas.addEventListener('wheel', e => {{
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const x = e.clientX - rect.left, y = e.clientY - rect.top;
  const before = unproject(x, y);
  const factor = Math.exp(-Math.max(-100, Math.min(100, e.deltaY)) * .0025);
  scale = Math.max(80, Math.min(2e7, scale * factor));
  const after = unproject(x, y);
  centerLon += before[0] - after[0];
  centerLat += before[1] - after[1];
  draw();
}}, {{ passive: false }});

canvas.addEventListener('touchstart', e => {{
  e.preventDefault();
  for (const t of e.changedTouches) touches.set(t.identifier, [t.clientX, t.clientY]);
  if (touches.size === 1) {{
    const p = [...touches.values()][0];
    lastX = p[0]; lastY = p[1];
  }}
  if (touches.size === 2) {{
    const p = [...touches.values()];
    pinchDistance = Math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]);
  }}
}}, {{ passive: false }});
canvas.addEventListener('touchmove', e => {{
  e.preventDefault();
  for (const t of e.changedTouches) touches.set(t.identifier, [t.clientX, t.clientY]);
  const p = [...touches.values()];
  if (p.length === 1) {{
    centerLon -= (p[0][0] - lastX) / (scale * cosLat);
    centerLat += (p[0][1] - lastY) / scale;
    lastX = p[0][0]; lastY = p[0][1];
  }} else if (p.length === 2) {{
    const dist = Math.hypot(p[0][0] - p[1][0], p[0][1] - p[1][1]);
    const mid = [(p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2];
    const before = unproject(mid[0], mid[1]);
    if (pinchDistance > 0) scale *= dist / pinchDistance;
    pinchDistance = dist;
    const after = unproject(mid[0], mid[1]);
    centerLon += before[0] - after[0];
    centerLat += before[1] - after[1];
  }}
  draw();
}}, {{ passive: false }});
function endTouch(e) {{
  for (const t of e.changedTouches) touches.delete(t.identifier);
  pinchDistance = 0;
}}
canvas.addEventListener('touchend', endTouch);
canvas.addEventListener('touchcancel', endTouch);

renderSummary();
addEventListener('resize', () => resize(false));
resize(true);
</script>
</body>
</html>
"""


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

    rails, stations = load_rail_overlay(rail_database, bounds)
    payload = {
        "bounds": [round(v, 6) for v in bounds],
        "rawBounds": [round(v, 6) for v in raw_bounds],
        "bufferM": buffer_m,
        "tokyoGroupCount": tokyo_group_count,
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


def main() -> int:
    args = parse_args()

    # 靜默前置資料檢查哨
    check_population_visualizer_inputs(
        residents_db=args.residents_db,
        economic_db=args.economic_db,
        rail_db=args.rail_db,
        check_only=args.check_only,
    )

    print_task_header(
        "人口網格資料庫驗證與雙模式視覺化 (visualizers.population)",
        f"居住人口：{args.residents_db.name}｜從業人數：{args.economic_db.name}",
    )

    try:
        residents_con = connect_database(args.residents_db)
        economic_con = connect_economic_database(args.economic_db)
    except (
        OSError,
        PopulationSchemaMismatchError,
        EconomicSchemaMismatchError,
        SQLAlchemyError,
    ) as exc:
        print_error(str(exc))
        return 1

    try:
        print_section("居住人口網格資料庫驗證（250 公尺）")
        res_results = validate_residents_database(residents_con)
        print_results(res_results)

        print_section("經濟普查從業人數網格資料庫驗證（500 公尺）")
        econ_results = validate_economic_database(economic_con)
        print_results(econ_results)

        all_results = res_results + econ_results
        failed = any(r.level == "ERROR" for r in all_results)
        if args.strict:
            failed = failed or any(r.level == "WARN" for r in all_results)
        if failed:
            return 1
        if args.check_only:
            return 0

        print_section(
            f"產生東京圈＋外推 {args.buffer_m / 1000.0:.0f} 公里雙模式視覺化 HTML"
        )
        create_visualizer(
            residents_con,
            economic_con,
            args.rail_db,
            args.output,
            buffer_m=args.buffer_m,
        )
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print_error(str(exc))
        return 1
    finally:
        residents_con.close()
        economic_con.close()

    if args.open:
        webbrowser.open(args.output.expanduser().resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
