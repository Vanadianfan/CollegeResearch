"""centrality/calculate.py - 車站組結構中心性（中介中心性與調和中心性）純記憶體計算與寫入模組。

架構解耦：
- 核心演算法 ``compute_group_centralities(topology, ...)`` 只接收純記憶體 ``TopologyGraph``，
  完全不依賴 SQLite。
- 外層 ``calculate_and_update_centrality(...)`` 負責：
  1. 自唯讀資料庫針對指定範圍（東京圈／近畿圈）抽取 ``TopologyGraph``
  2. 執行純記憶體群組中心性計算
  3. 將結果寫回 ``station_group.regional_betweenness_centrality`` 與
     ``station_group.regional_harmonic_centrality``（不再保存全國版中心性欄位）。
"""

from __future__ import annotations

import argparse
import heapq
import time
from pathlib import Path

from sqlalchemy import Connection, bindparam, inspect, update

from rail_data.paths import RAIL_DB_PATH
from rail_data.schema import StationGroup
from shared.console import (
    clear_progress,
    print_dim,
    print_done,
    print_section,
    print_task_header,
    render_progress,
)
from shared.db import AddColumn, DropColumn, create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.preflight import check_centrality_calc_inputs
from shared.topology import TopologyGraph

TARGET_REGIONS: tuple[str, ...] = ("tokyo", "kinki")
REGION_LABELS: dict[str, str] = {
    "tokyo": "東京圈 (tokyo)",
    "kinki": "近畿圈 (kinki)",
}
LEGACY_NATIONAL_COLUMNS: tuple[str, ...] = (
    "betweenness_centrality",
    "harmonic_centrality",
)
_UNSET = object()


def ensure_centrality_columns(connection: Connection) -> None:
    """確認 station_group 具備區域結構中心性欄位，並移除舊版全國中心性欄位。"""
    inspector = inspect(connection)
    if not inspector.has_table("operational_line_stop"):
        raise RuntimeError(
            "找不到 operational_line_stop 資料表，結構中心性計算需要運行系統拓撲。"
        )

    sg_columns = {col["name"] for col in inspector.get_columns("station_group")}
    sg_table = StationGroup.__table__
    changed = False

    for legacy_col in LEGACY_NATIONAL_COLUMNS:
        if legacy_col in sg_columns:
            connection.execute(DropColumn(sg_table, legacy_col))
            changed = True

    if "region" not in sg_columns:
        connection.execute(
            AddColumn(
                sg_table.c.region,
                check=StationGroup.region.in_(("tokyo", "kinki")),
            )
        )
        changed = True
    if "regional_betweenness_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.regional_betweenness_centrality))
        changed = True
    if "regional_harmonic_centrality" not in sg_columns:
        connection.execute(AddColumn(sg_table.c.regional_harmonic_centrality))
        changed = True

    if changed:
        connection.commit()


def compute_group_centralities(
    topology: TopologyGraph,
    *,
    time_cutoff_s: float | None | object = _UNSET,
    show_progress: bool = True,
) -> tuple[dict[int, float], dict[int, float]]:
    """在純記憶體拓撲圖 ``TopologyGraph`` 上嚴密計算車站組中介中心性與調和中心性。

    - 出發車站組 G_s 內所有停靠節點同步啟動 Multi-Source Dijkstra
    - 目的車站組 G_t 之最短所要時間為 d(G_s, G_t) = min_{u in G_s, v in G_t} d(u, v)
    - 中途通過車站組 G_m 僅於由組外首次進入之邊界邊累加，完全避免站組內轉乘重複計數
    """
    cutoff: float | None = (
        topology.params.time_cutoff_s
        if time_cutoff_s is _UNSET
        else time_cutoff_s  # type: ignore[assignment]
    )

    active_gidxs = [
        gidx for gidx in range(topology.num_groups) if topology.group_stops[gidx]
    ]
    num_active = len(active_gidxs)
    if num_active <= 2:
        zeros = {gid: 0.0 for gid in topology.group_ids}
        return dict(zeros), dict(zeros)

    num_nodes = topology.num_nodes
    num_groups = topology.num_groups
    adj = topology.adj
    stop_group = topology.stop_group
    group_stops = topology.group_stops

    group_betweenness = [0.0] * num_groups
    group_harmonic = [0.0] * num_groups
    scale = 1.0 / ((num_active - 1) * (num_active - 2))
    inv_n_minus_1 = 1.0 / (num_active - 1)

    if show_progress:
        cutoff_label = (
            f"{cutoff:.0f} 秒（{cutoff / 60.0:.0f} 分鐘）"
            if cutoff is not None
            else "無上限（全域）"
        )
        print_dim(
            f"  對象：{num_active:,} 個車站組（{num_nodes:,} 個停靠節點）｜時間上限：{cutoff_label}"
        )

    start_time = time.time()
    report_interval = max(1, num_active // 20)
    inf = float("inf")
    cutoff_lim = (cutoff + 1e-9) if cutoff is not None else None

    for idx, gs in enumerate(active_gidxs):
        if show_progress and idx > 0 and idx % report_interval == 0:
            elapsed = time.time() - start_time
            if elapsed >= 2.0:
                render_progress(idx, num_active, elapsed)

        # 1. Multi-source Dijkstra from all stops in source group gs
        dist = [inf] * num_nodes
        sigma = [0.0] * num_nodes
        pred: list[list[int]] = [[] for _ in range(num_nodes)]
        order: list[int] = []
        heap: list[tuple[float, int]] = []
        for u in group_stops[gs]:
            dist[u] = 0.0
            sigma[u] = 1.0
            heap.append((0.0, u))

        while heap:
            d, u = heapq.heappop(heap)
            if d > dist[u]:
                continue
            order.append(u)
            sig_u = sigma[u]
            for v, cost, _ in adj[u]:
                alt = d + cost
                if cutoff_lim is not None and alt > cutoff_lim:
                    continue
                cur_d = dist[v]
                if alt < cur_d - 1e-9:
                    dist[v] = alt
                    sigma[v] = sig_u
                    pred[v] = [u]
                    heapq.heappush(heap, (alt, v))
                elif abs(alt - cur_d) <= 1e-9:
                    sigma[v] += sig_u
                    pred[v].append(u)

        # 2. 各可達外部車站組之最短所要時間與調和中心性
        min_dist_group: dict[int, float] = {}
        for w in order:
            gw = stop_group[w]
            if gw < 0 or gw == gs:
                continue
            dw = dist[w]
            prev_min = min_dist_group.get(gw)
            if prev_min is None or dw < prev_min:
                min_dist_group[gw] = dw

        inv_sum = sum(1.0 / d_val for d_val in min_dist_group.values() if d_val > 0.0)
        group_harmonic[gs] = inv_sum * inv_n_minus_1

        # 3. 依最短路徑數比例將權重 1.0 分配至各可達車站組之最短到達停靠點
        sum_sigma_group: dict[int, float] = {}
        arrival_nodes: list[tuple[int, int]] = []
        for w in order:
            gw = stop_group[w]
            if gw < 0 or gw == gs:
                continue
            if abs(dist[w] - min_dist_group[gw]) <= 1e-9:
                sum_sigma_group[gw] = sum_sigma_group.get(gw, 0.0) + sigma[w]
                arrival_nodes.append((w, gw))

        init_weight: dict[int, float] = {}
        for w, gw in arrival_nodes:
            denom = sum_sigma_group[gw]
            if denom > 0.0:
                init_weight[w] = sigma[w] / denom

        # 4. 邊界進入型 Brandes 反向回溯累加（站組內轉乘不重複計數）
        delta = [0.0] * num_nodes
        for w in reversed(order):
            gw = stop_group[w]
            if gw < 0 or gw == gs:
                continue
            sig_w = sigma[w]
            if sig_w <= 0.0:
                continue
            inv_sig_w = 1.0 / sig_w
            through_w = delta[w]
            total_w = init_weight.get(w, 0.0) + through_w
            for v in pred[w]:
                ratio = sigma[v] * inv_sig_w
                delta[v] += ratio * total_w
                if stop_group[v] != gw:
                    group_betweenness[gw] += ratio * through_w

    if show_progress:
        clear_progress()
        print_done(
            f"車站組結構中心性計算完成：{num_active:,} 個車站組（耗時 {time.time() - start_time:.2f} 秒）"
        )

    bc_out: dict[int, float] = {}
    hc_out: dict[int, float] = {}
    for gidx, gid in enumerate(topology.group_ids):
        bc_out[gid] = round(group_betweenness[gidx] * scale, 8)
        hc_out[gid] = round(group_harmonic[gidx], 8)
    return bc_out, hc_out


def write_regional_centralities(
    connection: Connection,
    bc_by_group: dict[int, float],
    hc_by_group: dict[int, float],
    *,
    reset_all: bool = False,
) -> int:
    """將計算完成之區域結構中心性批次寫入 station_group。"""
    ensure_centrality_columns(connection)
    if reset_all:
        connection.execute(
            update(StationGroup).values(
                regional_betweenness_centrality=None,
                regional_harmonic_centrality=None,
            )
        )
    group_rows = [
        {
            "b_id": gid,
            "regional_betweenness_centrality": bc_by_group.get(gid, 0.0),
            "regional_harmonic_centrality": hc_by_group.get(gid, 0.0),
        }
        for gid in sorted(set(bc_by_group.keys()) | set(hc_by_group.keys()))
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
    db_path: Path | str = RAIL_DB_PATH,
    time_cutoff_s: float | None = DEFAULT_TIME_CUTOFF_S,
    region: str | None = None,
) -> None:
    """自唯讀資料庫抽取東京圈／近畿圈拓撲圖，計算區域結構中心性後寫入 station_group。"""
    db_file = Path(db_path).expanduser().resolve()
    region_filter = region if region in TARGET_REGIONS else None
    target_regions = (region_filter,) if region_filter else TARGET_REGIONS

    # 靜默前置資料檢查哨
    check_centrality_calc_inputs(db_file, region=region_filter)

    cutoff_desc = (
        f"{time_cutoff_s / 60.0:.0f} 分鐘時間上限"
        if time_cutoff_s is not None
        else "無時間上限"
    )
    print_task_header(
        "區域結構中心性計算 (centrality.calculate)",
        f"{db_file.name}｜{cutoff_desc}｜區域：{' / '.join(target_regions)}",
    )

    params = NetworkParams(time_cutoff_s=time_cutoff_s)

    # 1. 唯讀抽取各區域記憶體拓撲圖（不動原資料庫）
    topologies: dict[str, TopologyGraph] = {}
    read_engine = create_sqlite_engine(db_file, readonly=True)
    try:
        with read_engine.connect() as read_con:
            for reg in target_regions:
                topologies[reg] = TopologyGraph.from_sqlite(
                    read_con,
                    region=reg,
                    params=params,
                    include_passthrough=False,
                )
    finally:
        read_engine.dispose()

    # 2. 純記憶體計算各區域結構中心性
    all_bc: dict[int, float] = {}
    all_hc: dict[int, float] = {}
    for reg in target_regions:
        print_section(f"區域結構中心性：{REGION_LABELS[reg]}")
        reg_bc, reg_hc = compute_group_centralities(
            topologies[reg], time_cutoff_s=time_cutoff_s
        )
        all_bc.update(reg_bc)
        all_hc.update(reg_hc)

    # 3. 寫回 station_group（同時清除舊版全國中心性欄位）
    write_engine = create_sqlite_engine(db_file, foreign_keys=True)
    try:
        with write_engine.connect() as write_con:
            write_regional_centralities(
                write_con,
                all_bc,
                all_hc,
                reset_all=(region_filter is None),
            )
            write_con.commit()
    finally:
        write_engine.dispose()

    print_done(f"區域結構中心性已寫入資料庫：{db_file}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "自唯讀鐵路網路資料庫抽取東京圈與近畿圈拓撲圖，計算各車站組之"
            "區域中介中心性與調和中心性，並寫入 station_group。"
        )
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=RAIL_DB_PATH,
        help="目標鐵路網路資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--time-cutoff",
        type=float,
        default=DEFAULT_TIME_CUTOFF_S,
        help="所要時間上限（秒，預設：7200 秒／120 分鐘）",
    )
    parser.add_argument(
        "--unbounded",
        action="store_true",
        help="不套用時間上限",
    )
    parser.add_argument(
        "--region",
        choices=["both", "tokyo", "kinki"],
        default="both",
        help="計算區域（both / tokyo / kinki，預設：both）",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    cutoff_val = None if args.unbounded else args.time_cutoff
    calculate_and_update_centrality(
        db_path=args.database,
        time_cutoff_s=cutoff_val,
        region=None if args.region == "both" else args.region,
    )
