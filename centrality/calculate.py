"""centrality/calculate.py - 駅グループ単位ネットワーク構造中心性（Betweenness & Harmonic）計算・更新モジュール"""

from __future__ import annotations

import argparse
import heapq
import time
from pathlib import Path

from sqlalchemy import Connection, bindparam, inspect, select, update

from rail_data.schema import (
    OperationalLineStop,
    Station,
    StationAnchor,
    StationComponent,
    StationGroup,
)
from shared.console import (
    clear_progress,
    print_dim,
    print_done,
    print_section,
    print_task_header,
    render_progress,
)
from shared.db import AddColumn, create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.pathfinding import RailwayGraph

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "rail_network.sqlite"

_UNSET = object()


def ensure_centrality_columns(connection: Connection) -> None:
    """station_group の構造中心性カラムが存在することを確認する。"""
    inspector = inspect(connection)
    if not inspector.has_table("operational_line_stop"):
        raise RuntimeError(
            "operational_line_stop table is missing; centrality calculation requires the operational topology."
        )

    sg_columns = {col["name"] for col in inspector.get_columns("station_group")}
    sg_table = StationGroup.__table__
    if "region" not in sg_columns:
        connection.execute(
            AddColumn(
                sg_table.c.region,
                check=StationGroup.region.in_(("tokyo", "kinki")),
            )
        )
    if "betweenness_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.betweenness_centrality))
    if "harmonic_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.harmonic_centrality))
    if "regional_betweenness_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.regional_betweenness_centrality))
    if "regional_harmonic_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.regional_harmonic_centrality))
    connection.commit()


def load_stop_to_group(
    connection: Connection,
    region: str | None = None,
) -> dict[int, int]:
    """operational_line_stop.id -> station_group.id の対応辞書を読み込む。"""
    stmt = (
        select(OperationalLineStop.id, Station.group_id)
        .join(
            StationAnchor,
            StationAnchor.id == OperationalLineStop.station_anchor_id,
        )
        .join(
            StationComponent,
            StationComponent.id == StationAnchor.station_component_id,
        )
        .join(Station, Station.id == StationComponent.station_id)
        .join(StationGroup, StationGroup.id == Station.group_id)
    )
    if region in ("tokyo", "kinki"):
        stmt = stmt.where(StationGroup.region == region)
    return {
        int(stop_id): int(group_id)
        for stop_id, group_id in connection.execute(stmt)
    }


def compute_group_centralities(
    graph: RailwayGraph,
    stop_to_group: dict[int, int],
    time_cutoff_s: float | None | object = _UNSET,
) -> tuple[dict[int, float], dict[int, float]]:
    """
    運行系統グラフ（operational_line_stop）上の最短時間探索を維持しつつ、
    出発地・目的地・通過計上をすべて station_group 単位に統一した群組中心性
    （Group Betweenness / Group Harmonic Centrality）を厳密算出する。

    - 出発駅グループ G_s 内の全停車駅から同時に最短経路探索（Multi-Source Dijkstra）を実行
    - 目的駅グループ G_t への最短時間は d(G_s, G_t) = min_{u in G_s, v in G_t} d(u, v) とし、
      1 駅グループ対につき厳密に 1 ペアのみ計上
    - 途中通過駅グループ G_m についてはグループ外から初めて進入する境界辺でのみ加算し、
      同一駅グループ内の路線乗換による二重計上を完全に排除
    """
    cutoff: float | None = (
        graph.params.time_cutoff_s if time_cutoff_s is _UNSET else time_cutoff_s  # type: ignore[assignment]
    )

    group_to_stops: dict[int, list[int]] = {}
    for stop_id in graph.adj.keys():
        gid = stop_to_group.get(stop_id)
        if gid is not None:
            group_to_stops.setdefault(gid, []).append(stop_id)

    groups = sorted(group_to_stops.keys())
    num_groups = len(groups)
    if num_groups <= 2:
        return {g: 0.0 for g in groups}, {g: 0.0 for g in groups}

    group_betweenness: dict[int, float] = {g: 0.0 for g in groups}
    group_harmonic: dict[int, float] = {g: 0.0 for g in groups}
    scale = 1.0 / ((num_groups - 1) * (num_groups - 2))
    cutoff_label = (
        f"{cutoff:.0f}秒 ({cutoff / 60.0:.0f}分)"
        if cutoff is not None
        else "なし（全域）"
    )

    print_dim(f"  対象: {num_groups:,} 駅グループ / 時間制限: {cutoff_label}")
    start_time = time.time()
    report_interval = max(1, num_groups // 20)
    adj = graph.adj

    for idx, gs in enumerate(groups):
        if idx > 0 and idx % report_interval == 0:
            elapsed = time.time() - start_time
            if elapsed >= 2.0:
                render_progress(idx, num_groups, elapsed)

        # 1. Multi-source Dijkstra from all operational stops belonging to source group gs
        dist: dict[int, float] = {}
        sigma: dict[int, float] = {}
        pred: dict[int, list[int]] = {}
        order: list[int] = []
        heap: list[tuple[float, int]] = []
        for u in group_to_stops[gs]:
            dist[u] = 0.0
            sigma[u] = 1.0
            pred[u] = []
            heap.append((0.0, u))

        while heap:
            d, u = heapq.heappop(heap)
            if d > dist.get(u, float("inf")):
                continue
            order.append(u)
            for v, cost, _, _ in adj.get(u, ()):
                alt = d + cost
                if cutoff is not None and alt > cutoff + 1e-9:
                    continue
                cur_d = dist.get(v, float("inf"))
                if alt < cur_d - 1e-9:
                    dist[v] = alt
                    sigma[v] = sigma[u]
                    pred[v] = [u]
                    heapq.heappush(heap, (alt, v))
                elif abs(alt - cur_d) <= 1e-9:
                    sigma[v] = sigma.get(v, 0.0) + sigma[u]
                    pred[v].append(u)

        # 2. Minimum travel time to each reachable external group & harmonic centrality
        min_dist_group: dict[int, float] = {}
        for w, d_val in dist.items():
            gw = stop_to_group.get(w)
            if gw is None or gw == gs:
                continue
            prev_min = min_dist_group.get(gw)
            if prev_min is None or d_val < prev_min:
                min_dist_group[gw] = d_val

        inv_sum = sum(1.0 / d_val for d_val in min_dist_group.values() if d_val > 0.0)
        group_harmonic[gs] = inv_sum / (num_groups - 1)

        # 3. Assign total arrival weight 1.0 to each reachable target group's min-dist stops
        sum_sigma_group: dict[int, float] = {}
        arrival_nodes: list[tuple[int, int]] = []
        for w, d_val in dist.items():
            gw = stop_to_group.get(w)
            if gw is None or gw == gs:
                continue
            if abs(d_val - min_dist_group[gw]) <= 1e-9:
                sum_sigma_group[gw] = sum_sigma_group.get(gw, 0.0) + sigma[w]
                arrival_nodes.append((w, gw))

        init_weight: dict[int, float] = {}
        for w, gw in arrival_nodes:
            denom = sum_sigma_group[gw]
            if denom > 0.0:
                init_weight[w] = sigma[w] / denom

        # 4. Boundary-entry Brandes backward accumulation (zero double-counting on internal transfers)
        delta: dict[int, float] = {w: 0.0 for w in order}
        for w in reversed(order):
            gw = stop_to_group.get(w)
            if gw is None or gw == gs:
                continue
            sig_w = sigma[w]
            if sig_w <= 0.0:
                continue
            inv_sig_w = 1.0 / sig_w
            through_w = delta[w]
            total_w = init_weight.get(w, 0.0) + through_w
            for v in pred.get(w, ()):
                ratio = sigma[v] * inv_sig_w
                delta[v] += ratio * total_w
                if stop_to_group.get(v) != gw:
                    group_betweenness[gw] += ratio * through_w

    clear_progress()
    total_time = time.time() - start_time
    print_done(f"群組中心性計算完了: {num_groups:,} 駅グループ ({total_time:.2f}s)")

    for gid in group_betweenness:
        group_betweenness[gid] = round(group_betweenness[gid] * scale, 8)
        group_harmonic[gid] = round(group_harmonic[gid], 8)

    return group_betweenness, group_harmonic


def _compute_and_write_regional(
    connection: Connection,
    params: NetworkParams,
    time_cutoff_s: float | None,
    reg: str,
) -> int:
    """指定地域 (tokyo / kinki) のみのサブグラフで駅グループ群組中心性を算出し更新する。"""
    reg_label = "首都圏 (tokyo)" if reg == "tokyo" else "近畿圏 (kinki)"
    print_section(f"地域別群組中心性: {reg_label}")
    reg_graph = RailwayGraph(connection, params=params, region=reg)
    stop_to_group = load_stop_to_group(connection, region=reg)
    reg_gbc, reg_ghc = compute_group_centralities(
        reg_graph, stop_to_group, time_cutoff_s=time_cutoff_s
    )
    target_group_ids = sorted(set(stop_to_group.values()))
    group_rows = [
        {
            "b_id": gid,
            "regional_betweenness_centrality": reg_gbc.get(gid, 0.0),
            "regional_harmonic_centrality": reg_ghc.get(gid, 0.0),
        }
        for gid in target_group_ids
    ]
    if group_rows:
        connection.execute(
            update(StationGroup)
            .where(StationGroup.id == bindparam("b_id"))
            .values(
                regional_betweenness_centrality=bindparam(
                    "regional_betweenness_centrality"
                ),
                regional_harmonic_centrality=bindparam(
                    "regional_harmonic_centrality"
                ),
            ),
            group_rows,
        )
    return len(group_rows)


def calculate_and_update_centrality(
    db_path: Path | str = DEFAULT_DB,
    time_cutoff_s: float | None = DEFAULT_TIME_CUTOFF_S,
    region: str | None = None,
) -> None:
    """駅グループ (station_group) の構造中心性（全国および地域別）を算出し、SQLiteへ保存する。"""
    db_file = Path(db_path).resolve()
    cutoff_desc = (
        f"{time_cutoff_s / 60.0:.0f}分カットオフ"
        if time_cutoff_s is not None
        else "時間制限なし"
    )
    print_task_header(
        "構造中心性算出 (centrality.calculate)",
        f"{db_file.name} / {cutoff_desc} / region={region or 'all+tokyo+kinki'}",
    )

    params = NetworkParams(time_cutoff_s=time_cutoff_s)
    region_filter = region if region in ("tokyo", "kinki") else None
    engine = create_sqlite_engine(db_file, foreign_keys=True)
    try:
        with engine.connect() as con:
            ensure_centrality_columns(con)

            if region_filter is None:
                print_section("全国群組中心性 (all)")
                graph = RailwayGraph(con, params=params, region=None)
                all_stop_to_group = load_stop_to_group(con, region=None)
                gbc, ghc = compute_group_centralities(
                    graph, all_stop_to_group, time_cutoff_s=time_cutoff_s
                )
                all_group_ids = list(con.scalars(select(StationGroup.id)).all())
                if all_group_ids:
                    con.execute(
                        update(StationGroup)
                        .where(StationGroup.id == bindparam("b_id"))
                        .values(
                            betweenness_centrality=bindparam(
                                "betweenness_centrality"
                            ),
                            harmonic_centrality=bindparam("harmonic_centrality"),
                        ),
                        [
                            {
                                "b_id": gid,
                                "betweenness_centrality": gbc.get(gid, 0.0),
                                "harmonic_centrality": ghc.get(gid, 0.0),
                            }
                            for gid in all_group_ids
                        ],
                    )

                con.execute(
                    update(StationGroup).values(
                        regional_betweenness_centrality=None,
                        regional_harmonic_centrality=None,
                    )
                )

            target_regions = (
                ("tokyo", "kinki") if region_filter is None else (region_filter,)
            )
            for reg in target_regions:
                _compute_and_write_regional(con, params, time_cutoff_s, reg)

            con.commit()
    finally:
        engine.dispose()
    print_done(f"構造中心性を保存しました: {db_file}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="鉄道ネットワークの媒介中心性・調和中心性（駅グループ単位）を算出し、SQLiteを更新します。"
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_DB, help="対象SQLiteデータベースパス"
    )
    parser.add_argument(
        "--time-cutoff",
        type=float,
        default=DEFAULT_TIME_CUTOFF_S,
        help="所要時間上限（秒）。デフォルト: 7200（120分）",
    )
    parser.add_argument(
        "--unbounded",
        action="store_true",
        help="時間制限を適用せず全域で計算する",
    )
    parser.add_argument(
        "--region",
        choices=["all", "tokyo", "kinki"],
        default="all",
        help="計算対象地域（all / tokyo / kinki）",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    cutoff_val = None if args.unbounded else args.time_cutoff
    calculate_and_update_centrality(
        db_path=args.database,
        time_cutoff_s=cutoff_val,
        region=None if args.region == "all" else args.region,
    )
