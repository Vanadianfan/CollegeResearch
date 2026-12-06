"""Calculate distance-decayed surrounding residents and employees for every station_group.

Uses:
- 2020 JGD2011 250 m census population meshes (T001142001) -> ``station_group.residents``
- 2021 JGD2011 500 m economic-census meshes (T001162022) -> ``station_group.employees``

Both indicators aggregate mesh counts using GRS80 geodesic distances between each
station_group centroid and each mesh centroid.

Default parameters are anchored to Ministry of Land, Infrastructure, Transport
and Tourism (国土交通省) standards:
- ``max_radius_m = 3000.0``: covers walking + bicycle access catchment
  (大都市交通センサス 端末交通手段 徒歩＋自転車圏, ~2–3 km; configurable via
  ``--max-radius``).
- ``decay_scale_m = 800.0``: characteristic exponential decay distance aligned
  with the standard railway walking catchment (都市構造の評価に関するハンドブック
  / 立地適正化計画作成の手引き 鉄道駅徒歩圏 800 m).
"""

from __future__ import annotations

import argparse
import math
import time
from collections import defaultdict
from pathlib import Path

from pyproj import Geod
from sqlalchemy import Connection, bindparam, func, inspect, select, update

from population_data.economic_schema import EconomicMesh
from population_data.schema import PopulationMesh
from rail_data.paths import ECONOMIC_DB_PATH, POPULATION_DB_PATH, PROJECT_ROOT
from rail_data.schema import (
    NetworkNode,
    Station,
    StationComponent,
    StationGroup,
    ranked_station_anchors_cte,
)
from shared.console import print_dim, print_done, print_section, print_task_header
from shared.db import AddColumn, RenameColumn, create_sqlite_engine

DEFAULT_RAIL_DB = PROJECT_ROOT / "rail_network.sqlite"
DEFAULT_MAX_RADIUS_M = 3000.0
DEFAULT_DECAY_SCALE_M = 800.0
DEFAULT_DECAY_MODEL = "exponential"
SPATIAL_CELL_DEG = 0.02
GEOD = Geod(ellps="GRS80")


def ensure_population_columns(connection: Connection) -> None:
    """Ensure midpoint_lon, midpoint_lat, residents, and employees columns exist."""
    columns = {
        col["name"] for col in inspect(connection).get_columns("station_group")
    }
    sg_table = StationGroup.__table__
    if "midpoint_lon" not in columns:
        connection.execute(AddColumn(sg_table.c.midpoint_lon))
    if "midpoint_lat" not in columns:
        connection.execute(AddColumn(sg_table.c.midpoint_lat))
    if "residents" not in columns:
        if "surrounding_population" in columns:
            connection.execute(
                RenameColumn(sg_table, "surrounding_population", "residents")
            )
        else:
            connection.execute(
                AddColumn(
                    sg_table.c.residents,
                    check=StationGroup.residents.is_(None)
                    | (StationGroup.residents >= 0),
                )
            )
    if "employees" not in columns:
        connection.execute(
            AddColumn(
                sg_table.c.employees,
                check=StationGroup.employees.is_(None)
                | (StationGroup.employees >= 0),
            )
        )
    connection.commit()


def load_station_group_centroids(
    connection: Connection,
) -> list[tuple[int, str, float, float]]:
    """Return (group_id, display_name, lon, lat) for every station_group.

    Uses the mean coordinate of each group's primary station_anchors, falling
    back to station_component midpoints when a group has no matched anchor.
    """
    ranked_anchor = ranked_station_anchors_cte("ranked_anchor")
    anchor_coords = (
        select(
            Station.group_id,
            func.avg(NetworkNode.lon).label("lon"),
            func.avg(NetworkNode.lat).label("lat"),
        )
        .select_from(ranked_anchor)
        .join(Station, Station.id == ranked_anchor.c.station_id)
        .join(NetworkNode, NetworkNode.id == ranked_anchor.c.node_id)
        .where(ranked_anchor.c.rank_no == 1)
        .group_by(Station.group_id)
        .cte("anchor_coords")
    )
    fallback_coords = (
        select(
            Station.group_id,
            func.avg(StationComponent.midpoint_lon).label("lon"),
            func.avg(StationComponent.midpoint_lat).label("lat"),
        )
        .join(StationComponent, StationComponent.station_id == Station.id)
        .where(
            StationComponent.midpoint_lon.is_not(None),
            StationComponent.midpoint_lat.is_not(None),
        )
        .group_by(Station.group_id)
        .cte("fallback_coords")
    )
    rows = connection.execute(
        select(
            StationGroup.id,
            StationGroup.display_name,
            func.coalesce(anchor_coords.c.lon, fallback_coords.c.lon).label("lon"),
            func.coalesce(anchor_coords.c.lat, fallback_coords.c.lat).label("lat"),
        )
        .outerjoin(anchor_coords, anchor_coords.c.group_id == StationGroup.id)
        .outerjoin(fallback_coords, fallback_coords.c.group_id == StationGroup.id)
        .order_by(StationGroup.id)
    ).all()

    centroids: list[tuple[int, str, float, float]] = []
    for group_id, display_name, lon, lat in rows:
        if lon is None or lat is None:
            raise RuntimeError(
                f"station_group#{group_id} ({display_name}) の代表座標を取得できません。"
            )
        centroids.append((int(group_id), str(display_name), float(lon), float(lat)))
    return centroids


def _load_mesh_grid(
    database_path: Path,
    model: type[PopulationMesh] | type[EconomicMesh],
    value_col: object,
) -> tuple[dict[tuple[int, int], list[tuple[float, float, int]]], int]:
    """Load positive-value mesh centroids into a uniform degree spatial grid."""
    grid: dict[tuple[int, int], list[tuple[float, float, int]]] = defaultdict(list)
    count = 0
    engine = create_sqlite_engine(database_path, readonly=True)
    try:
        with engine.connect() as con:
            stmt = select(
                model.west_lon,
                model.south_lat,
                model.east_lon,
                model.north_lat,
                value_col,  # type: ignore[arg-type]
            ).where(value_col > 0)  # type: ignore[operator]
            for west, south, east, north, value in con.execute(stmt):
                mlon = (west + east) * 0.5
                mlat = (south + north) * 0.5
                cell = (
                    math.floor(mlon / SPATIAL_CELL_DEG),
                    math.floor(mlat / SPATIAL_CELL_DEG),
                )
                grid[cell].append((mlon, mlat, int(value)))
                count += 1
    finally:
        engine.dispose()
    return grid, count


def load_population_grid(
    population_db: Path,
) -> tuple[dict[tuple[int, int], list[tuple[float, float, int]]], int]:
    """Load 250 m population mesh centroids into a uniform degree spatial grid."""
    return _load_mesh_grid(population_db, PopulationMesh, PopulationMesh.population)


def load_economic_grid(
    economic_db: Path,
) -> tuple[dict[tuple[int, int], list[tuple[float, float, int]]], int]:
    """Load 500 m economic-census mesh centroids into a uniform degree spatial grid."""
    return _load_mesh_grid(economic_db, EconomicMesh, EconomicMesh.employees)


def compute_weight(distance_m: float, decay_scale_m: float, decay_model: str) -> float:
    if decay_model == "exponential":
        return math.exp(-distance_m / decay_scale_m)
    if decay_model == "gaussian":
        ratio = distance_m / decay_scale_m
        return math.exp(-0.5 * ratio * ratio)
    if decay_model == "none":
        return 1.0
    raise ValueError(f"未対応の減衰モデルです: {decay_model!r}")


def calculate_group_decayed_totals(
    centroids: list[tuple[int, str, float, float]],
    mesh_grid: dict[tuple[int, int], list[tuple[float, float, int]]],
    *,
    max_radius_m: float = DEFAULT_MAX_RADIUS_M,
    decay_scale_m: float = DEFAULT_DECAY_SCALE_M,
    decay_model: str = DEFAULT_DECAY_MODEL,
) -> dict[int, float]:
    """Compute distance-decayed mesh totals for every station_group."""
    if max_radius_m <= 0:
        raise ValueError(f"max_radius_m は正の数である必要があります: {max_radius_m}")
    if decay_model != "none" and decay_scale_m <= 0:
        raise ValueError(
            f"decay_scale_m は正の数である必要があります: {decay_scale_m}"
        )

    results: dict[int, float] = {}
    for group_id, _name, lon, lat in centroids:
        lat_rad = math.radians(lat)
        cos_lat = max(math.cos(lat_rad), 1e-6)
        # Small safety margin over exact geodesic radius for coarse grid lookup
        dlat = (max_radius_m / 110500.0) + 0.002
        dlon = (max_radius_m / (111320.0 * cos_lat)) + 0.002
        gx0 = math.floor((lon - dlon) / SPATIAL_CELL_DEG)
        gx1 = math.floor((lon + dlon) / SPATIAL_CELL_DEG)
        gy0 = math.floor((lat - dlat) / SPATIAL_CELL_DEG)
        gy1 = math.floor((lat + dlat) / SPATIAL_CELL_DEG)

        cand_lons: list[float] = []
        cand_lats: list[float] = []
        cand_vals: list[int] = []
        for gx in range(gx0, gx1 + 1):
            for gy in range(gy0, gy1 + 1):
                for mlon, mlat, val in mesh_grid.get((gx, gy), ()):
                    cand_lons.append(mlon)
                    cand_lats.append(mlat)
                    cand_vals.append(val)

        if not cand_vals:
            results[group_id] = 0.0
            continue

        _, _, distances = GEOD.inv(
            [lon] * len(cand_vals),
            [lat] * len(cand_vals),
            cand_lons,
            cand_lats,
        )
        total = 0.0
        for dist_m, val in zip(distances, cand_vals):
            if dist_m <= max_radius_m:
                total += val * compute_weight(float(dist_m), decay_scale_m, decay_model)
        results[group_id] = round(total, 2)

    return results


def calculate_and_update_population(
    rail_db: Path | str = DEFAULT_RAIL_DB,
    population_db: Path | str = POPULATION_DB_PATH,
    economic_db: Path | str = ECONOMIC_DB_PATH,
    *,
    max_radius_m: float = DEFAULT_MAX_RADIUS_M,
    decay_scale_m: float = DEFAULT_DECAY_SCALE_M,
    decay_model: str = DEFAULT_DECAY_MODEL,
) -> tuple[dict[int, float], dict[int, float]]:
    """Calculate surrounding residents & employees for all station_groups and write to SQLite."""
    rail_path = Path(rail_db).expanduser().resolve()
    pop_path = Path(population_db).expanduser().resolve()
    econ_path = Path(economic_db).expanduser().resolve()
    if not rail_path.is_file():
        raise FileNotFoundError(f"鉄道DBが見つかりません: {rail_path}")
    if not pop_path.is_file():
        raise FileNotFoundError(f"人口メッシュDBが見つかりません: {pop_path}")
    if not econ_path.is_file():
        raise FileNotFoundError(f"経済センサスメッシュDBが見つかりません: {econ_path}")

    t0 = time.time()
    print_task_header(
        "駅グループ周辺人口（居住人口・従業者数）算出 (population_data.calculate)",
        f"max_radius={max_radius_m:.0f}m / model={decay_model} / decay_scale={decay_scale_m:.0f}m",
    )
    residents_grid, residents_mesh_count = load_population_grid(pop_path)
    print(f"  250m 居住人口メッシュ読込: {residents_mesh_count:,} 件 ({time.time() - t0:.2f}s)")
    t_econ = time.time()
    employees_grid, employees_mesh_count = load_economic_grid(econ_path)
    print(
        f"  500m 従業者数メッシュ読込: {employees_mesh_count:,} 件 ({time.time() - t_econ:.2f}s)"
    )

    engine = create_sqlite_engine(rail_path, foreign_keys=True)
    try:
        with engine.connect() as con:
            ensure_population_columns(con)
            centroids = load_station_group_centroids(con)
            if centroids:
                con.execute(
                    update(StationGroup)
                    .where(StationGroup.id == bindparam("b_id"))
                    .values(
                        midpoint_lon=bindparam("midpoint_lon"),
                        midpoint_lat=bindparam("midpoint_lat"),
                    ),
                    [
                        {
                            "b_id": gid,
                            "midpoint_lon": round(lon, 8),
                            "midpoint_lat": round(lat, 8),
                        }
                        for gid, _name, lon, lat in centroids
                    ],
                )
            con.commit()

            print_section(
                f"駅グループ中点保存・居住人口/従業者数算出 ({len(centroids):,} 組)"
            )
            t1 = time.time()
            residents_by_group = calculate_group_decayed_totals(
                centroids,
                residents_grid,
                max_radius_m=max_radius_m,
                decay_scale_m=decay_scale_m,
                decay_model=decay_model,
            )
            employees_by_group = calculate_group_decayed_totals(
                centroids,
                employees_grid,
                max_radius_m=max_radius_m,
                decay_scale_m=decay_scale_m,
                decay_model=decay_model,
            )

            if centroids:
                con.execute(
                    update(StationGroup)
                    .where(StationGroup.id == bindparam("b_id"))
                    .values(
                        residents=bindparam("residents"),
                        employees=bindparam("employees"),
                    ),
                    [
                        {
                            "b_id": gid,
                            "residents": residents_by_group[gid],
                            "employees": employees_by_group[gid],
                        }
                        for gid, _name, _lon, _lat in centroids
                    ],
                )
            con.commit()

            top5_res = con.execute(
                select(
                    StationGroup.display_name,
                    StationGroup.group_code,
                    StationGroup.residents,
                )
                .order_by(StationGroup.residents.desc())
                .limit(5)
            ).all()
            print_dim(
                "  居住人口 (residents) 上位5駅グループ: "
                + " / ".join(f"{name}({val:,.0f})" for name, _gc, val in top5_res)
            )

            top5_emp = con.execute(
                select(
                    StationGroup.display_name,
                    StationGroup.group_code,
                    StationGroup.employees,
                )
                .order_by(StationGroup.employees.desc())
                .limit(5)
            ).all()
            print_dim(
                "  従業者数 (employees) 上位5駅グループ: "
                + " / ".join(f"{name}({val:,.0f})" for name, _gc, val in top5_emp)
            )
    finally:
        engine.dispose()

    print_done(
        f"周辺人口（residents / employees）更新完了: {len(centroids):,} 組 "
        f"({time.time() - t1:.2f}s / 合計 {time.time() - t0:.2f}s)"
    )
    return residents_by_group, employees_by_group


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "2020年250m居住人口メッシュと2021年500m経済センサスメッシュから各 station_group の"
            "距離減衰周辺人口を算出し、rail_network.sqlite の station_group.residents / "
            "station_group.employees を更新します。"
        )
    )
    parser.add_argument(
        "--rail-db",
        type=Path,
        default=DEFAULT_RAIL_DB,
        help="対象鉄道ネットワーク SQLite（既定: rail_network.sqlite）",
    )
    parser.add_argument(
        "--population-db",
        type=Path,
        default=POPULATION_DB_PATH,
        help="居住人口メッシュ SQLite（既定: population_mesh.sqlite）",
    )
    parser.add_argument(
        "--economic-db",
        type=Path,
        default=ECONOMIC_DB_PATH,
        help="経済センサスメッシュ SQLite（既定: economic_mesh.sqlite）",
    )
    parser.add_argument(
        "--max-radius",
        type=float,
        default=DEFAULT_MAX_RADIUS_M,
        help=(
            "網格重心の最大探索半径（メートル）。"
            f"既定: {DEFAULT_MAX_RADIUS_M:.0f}m（3km：徒歩＋自転車駅勢圏）"
        ),
    )
    parser.add_argument(
        "--decay-scale",
        type=float,
        default=DEFAULT_DECAY_SCALE_M,
        help=(
            "距離減衰の基準距離（メートル）。"
            f"既定: {DEFAULT_DECAY_SCALE_M:.0f}m（国土交通省 鉄道駅標準徒歩圏）"
        ),
    )
    parser.add_argument(
        "--decay-model",
        choices=["exponential", "gaussian", "none"],
        default=DEFAULT_DECAY_MODEL,
        help="距離減衰関数（既定: exponential）",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    calculate_and_update_population(
        rail_db=args.rail_db,
        population_db=args.population_db,
        economic_db=args.economic_db,
        max_radius_m=args.max_radius,
        decay_scale_m=args.decay_scale,
        decay_model=args.decay_model,
    )
