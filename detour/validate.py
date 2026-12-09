"""detour/validate.py - 以全圖重算抽樣驗證區域迂迴成本指標。

功能：
- 隨機挑選 10 個車站組（預設東京圈 5 組、近畿圈 5 組，可指定 --seed / --region / --samples）。
- 針對每個抽樣車站組，實際移除其下所有 station_anchor 對應節點與相連物理拓撲邊後，
  對所屬區域內所有起點從頭執行完整 Dijkstra，獨立算出 5 項迂迴指標。
- 與 rail_network.sqlite 中由高效演算法寫入之數值逐欄比對，並輸出驗證結果。
"""

from __future__ import annotations

import argparse
import heapq
import os
import random
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from sqlalchemy import select

from rail_data.paths import RAIL_DB_PATH
from rail_data.schema import StationGroup
from shared.console import (
    print_dim,
    print_done,
    print_error,
    print_ok,
    print_report_header,
    print_section,
    print_task_header,
)
from shared.db import create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.preflight import check_detour_validate_inputs
from shared.topology import TopologyGraph

from .calculate import (
    EPS,
    REGION_LABELS,
    TARGET_REGIONS,
    DetourMetrics,
)


def _naive_single_source_group_dists(
    topology: TopologyGraph,
    source_gidx: int,
    *,
    cutoff_s: float,
    removed_gidx: int = -1,
) -> dict[int, float]:
    """傳統單源 Multi-Source Dijkstra：必要時直接跳過 removed_gidx 的所有節點與阻斷邊。"""
    s_stops = topology.group_stops[source_gidx]
    if not s_stops:
        return {}

    num_nodes = topology.num_nodes
    stop_group = topology.stop_group
    adj = topology.adj
    blocked_edges = (
        topology.group_passthrough_edges[removed_gidx]
        if removed_gidx >= 0
        else frozenset()
    )
    inf = float("inf")
    cutoff_lim = cutoff_s + EPS

    dist = [inf] * num_nodes
    heap: list[tuple[float, int]] = []
    for u in s_stops:
        if stop_group[u] != removed_gidx:
            dist[u] = 0.0
            heap.append((0.0, u))

    min_group_dist: dict[int, float] = {}
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist[u]:
            continue
        gu = stop_group[u]
        if gu >= 0 and gu != source_gidx and gu != removed_gidx:
            prev = min_group_dist.get(gu)
            if prev is None or d < prev:
                min_group_dist[gu] = d
        for v, cost, eid in adj[u]:
            if stop_group[v] == removed_gidx:
                continue
            if eid >= 0 and eid in blocked_edges:
                continue
            alt = d + cost
            if alt <= cutoff_lim and alt < dist[v]:
                dist[v] = alt
                heapq.heappush(heap, (alt, v))

    return min_group_dist


def _naive_reachable_groups_bfs(
    topology: TopologyGraph,
    source_gidx: int,
    removed_gidx: int,
) -> set[int]:
    """在移除 removed_gidx 的圖上執行完整有向 BFS，回傳所有拓撲可達之目標車站組。"""
    stop_group = topology.stop_group
    adj = topology.adj
    blocked_edges = topology.group_passthrough_edges[removed_gidx]
    visited = [False] * topology.num_nodes
    q: deque[int] = deque()
    for u in topology.group_stops[source_gidx]:
        if stop_group[u] != removed_gidx:
            visited[u] = True
            q.append(u)

    reached: set[int] = set()
    while q:
        u = q.popleft()
        gu = stop_group[u]
        if gu >= 0 and gu != source_gidx and gu != removed_gidx:
            reached.add(gu)
        for v, _, eid in adj[u]:
            if visited[v] or stop_group[v] == removed_gidx:
                continue
            if eid >= 0 and eid in blocked_edges:
                continue
            visited[v] = True
            q.append(v)
    return reached


def _naive_baseline_all_pairs(
    topology: TopologyGraph,
    cutoff_s: float,
) -> list[dict[int, float]]:
    """以傳統全圖逐起點 Dijkstra 算出基準最短時間矩陣（僅供驗證比對）。"""
    return [
        _naive_single_source_group_dists(topology, gs, cutoff_s=cutoff_s)
        for gs in range(topology.num_groups)
    ]


_VAL_GRAPH: TopologyGraph | None = None
_VAL_BASELINE: list[dict[int, float]] | None = None
_VAL_CUTOFF: float = DEFAULT_TIME_CUTOFF_S


def _init_val_worker(
    topology: TopologyGraph,
    baseline: list[dict[int, float]],
    cutoff_s: float,
) -> None:
    global _VAL_GRAPH, _VAL_BASELINE, _VAL_CUTOFF
    _VAL_GRAPH = topology
    _VAL_BASELINE = baseline
    _VAL_CUTOFF = cutoff_s


def _naive_evaluate_one_group(removed_gidx: int) -> tuple[int, DetourMetrics]:
    """以全圖重算（刪站後重跑全區所有起點完整 Dijkstra）算出單一車站組指標。"""
    assert _VAL_GRAPH is not None
    assert _VAL_BASELINE is not None
    rgraph = _VAL_GRAPH
    baseline = _VAL_BASELINE
    cutoff_s = _VAL_CUTOFF
    cutoff_lim = cutoff_s + EPS

    p0_cnt = 0
    e0 = 0.0
    eff_loss_sum = 0.0
    detour_time_sum = 0.0
    detour_ratio_sum = 0.0
    detoured_cnt = 0
    cutoff_loss_cnt = 0
    disconnect_cnt = 0

    for gs in range(rgraph.num_groups):
        if gs == removed_gidx:
            continue
        base_map = baseline[gs]
        if not base_map:
            continue

        new_map = _naive_single_source_group_dists(
            rgraph,
            gs,
            cutoff_s=cutoff_s,
            removed_gidx=removed_gidx,
        )
        reached_topo: set[int] | None = None

        for gt, d0 in base_map.items():
            if gt == removed_gidx or d0 <= 0.0:
                continue
            p0_cnt += 1
            inv_d0 = 1.0 / d0
            e0 += inv_d0

            d_new = new_map.get(gt)
            if d_new is not None and d_new <= cutoff_lim:
                delta = d_new - d0
                if delta > EPS:
                    detoured_cnt += 1
                    detour_time_sum += delta
                    detour_ratio_sum += delta / d0
                    eff_loss_sum += inv_d0 - (1.0 / d_new)
            else:
                eff_loss_sum += inv_d0
                if reached_topo is None:
                    reached_topo = _naive_reachable_groups_bfs(
                        rgraph, gs, removed_gidx
                    )
                if gt in reached_topo:
                    cutoff_loss_cnt += 1
                else:
                    disconnect_cnt += 1

    eff_loss = (eff_loss_sum / e0) if e0 > 0.0 else 0.0
    mean_dt = (detour_time_sum / detoured_cnt) if detoured_cnt > 0 else 0.0
    mean_dr = (detour_ratio_sum / detoured_cnt) if detoured_cnt > 0 else 0.0
    cl_ratio = (cutoff_loss_cnt / p0_cnt) if p0_cnt > 0 else 0.0
    ds_ratio = (disconnect_cnt / p0_cnt) if p0_cnt > 0 else 0.0

    return (
        rgraph.group_ids[removed_gidx],
        DetourMetrics(
            efficiency_loss=round(eff_loss, 8),
            detour_time_s=round(mean_dt, 4),
            detour_ratio=round(mean_dr, 6),
            cutoff_loss_ratio=round(cl_ratio, 8),
            disconnect_ratio=round(ds_ratio, 8),
        ),
    )


def validate_detour_metrics(
    db_path: Path | str = RAIL_DB_PATH,
    *,
    samples: int = 10,
    region: str | None = None,
    time_cutoff_s: float = DEFAULT_TIME_CUTOFF_S,
    seed: int | None = None,
    workers: int | None = None,
) -> bool:
    """隨機抽樣車站組，以傳統全圖重算法驗證資料庫中的迂迴成本指標。"""
    db_file = Path(db_path).expanduser().resolve()
    target_regions = (region,) if region in TARGET_REGIONS else TARGET_REGIONS

    # 靜默前置資料檢查哨
    check_detour_validate_inputs(db_file, regions=target_regions)

    rng = random.Random(seed)
    seed_label = str(seed) if seed is not None else "隨機"
    print_task_header(
        "區域迂迴成本抽樣驗證 (detour.validate)",
        f"{db_file.name}｜抽樣數：{samples} 組｜時間上限：{time_cutoff_s / 60.0:.0f} 分鐘｜隨機種子：{seed_label}",
    )

    params = NetworkParams(time_cutoff_s=time_cutoff_s)
    cpu_count = os.cpu_count() or 1
    n_workers = max(1, workers or cpu_count)

    # 決定各區域抽樣數量
    region_sample_counts: dict[str, int] = {}
    if len(target_regions) == 1:
        region_sample_counts[target_regions[0]] = samples
    else:
        base_n = samples // len(target_regions)
        rem = samples % len(target_regions)
        for i, reg in enumerate(target_regions):
            region_sample_counts[reg] = base_n + (1 if i < rem else 0)

    all_passed = True
    report_rows: list[dict[str, Any]] = []
    t_start = time.time()

    engine = create_sqlite_engine(db_file, readonly=True)
    try:
        with engine.connect() as con:
            for reg in target_regions:
                k_samples = region_sample_counts[reg]
                if k_samples <= 0:
                    continue
                print_section(
                    f"抽樣驗證：{REGION_LABELS[reg]}（隨機挑選 {k_samples} 個車站組）"
                )
                db_rows = con.execute(
                    select(
                        StationGroup.id,
                        StationGroup.display_name,
                        StationGroup.regional_efficiency_loss,
                        StationGroup.regional_detour_time_s,
                        StationGroup.regional_detour_ratio,
                        StationGroup.regional_cutoff_loss_ratio,
                        StationGroup.regional_disconnect_ratio,
                    )
                    .where(
                        StationGroup.region == reg,
                        StationGroup.regional_efficiency_loss.is_not(None),
                    )
                    .order_by(StationGroup.id)
                ).all()

                chosen = rng.sample(db_rows, min(k_samples, len(db_rows)))
                rgraph = TopologyGraph.from_sqlite(
                    con,
                    region=reg,
                    params=params,
                    include_passthrough=True,
                )
                t_reg = time.time()
                baseline = _naive_baseline_all_pairs(rgraph, time_cutoff_s)

                chosen_gidxs = [rgraph.group_id_to_idx[int(r[0])] for r in chosen]
                naive_by_gid: dict[int, DetourMetrics] = {}
                pool_workers = min(n_workers, len(chosen_gidxs))
                if pool_workers <= 1:
                    _init_val_worker(rgraph, baseline, time_cutoff_s)
                    for gidx in chosen_gidxs:
                        gid, metrics = _naive_evaluate_one_group(gidx)
                        naive_by_gid[gid] = metrics
                else:
                    with ProcessPoolExecutor(
                        max_workers=pool_workers,
                        initializer=_init_val_worker,
                        initargs=(rgraph, baseline, time_cutoff_s),
                    ) as pool:
                        for gid, metrics in pool.map(
                            _naive_evaluate_one_group, chosen_gidxs
                        ):
                            naive_by_gid[gid] = metrics

                print_dim(
                    f"  全圖重算完成（{len(chosen)} 組，耗時 {time.time() - t_reg:.2f} 秒）"
                )

                for row in chosen:
                    gid = int(row[0])
                    name = str(row[1])
                    stored = DetourMetrics(
                        efficiency_loss=float(row[2]),
                        detour_time_s=float(row[3]),
                        detour_ratio=float(row[4]),
                        cutoff_loss_ratio=float(row[5]),
                        disconnect_ratio=float(row[6]),
                    )
                    expected = naive_by_gid[gid]

                    diffs = {
                        "efficiency_loss": abs(
                            stored.efficiency_loss - expected.efficiency_loss
                        ),
                        "detour_time_s": abs(
                            stored.detour_time_s - expected.detour_time_s
                        ),
                        "detour_ratio": abs(
                            stored.detour_ratio - expected.detour_ratio
                        ),
                        "cutoff_loss_ratio": abs(
                            stored.cutoff_loss_ratio - expected.cutoff_loss_ratio
                        ),
                        "disconnect_ratio": abs(
                            stored.disconnect_ratio - expected.disconnect_ratio
                        ),
                    }
                    ok = (
                        diffs["efficiency_loss"] <= 1e-6
                        and diffs["detour_time_s"] <= 1e-3
                        and diffs["detour_ratio"] <= 1e-5
                        and diffs["cutoff_loss_ratio"] <= 1e-6
                        and diffs["disconnect_ratio"] <= 1e-6
                    )
                    if not ok:
                        all_passed = False

                    report_rows.append(
                        {
                            "region": reg,
                            "gid": gid,
                            "name": name,
                            "stored": stored,
                            "expected": expected,
                            "diffs": diffs,
                            "ok": ok,
                        }
                    )
    finally:
        engine.dispose()

    print_report_header("抽樣驗證比對結果（資料庫值 vs 全圖重算值）")
    for item in report_rows:
        st: DetourMetrics = item["stored"]
        ex: DetourMetrics = item["expected"]
        max_ratio_diff = max(
            item["diffs"]["efficiency_loss"],
            item["diffs"]["detour_ratio"],
            item["diffs"]["cutoff_loss_ratio"],
            item["diffs"]["disconnect_ratio"],
        )
        reg_tag = "東京圈" if item["region"] == "tokyo" else "近畿圈"
        summary = (
            f"[{reg_tag}] #{item['gid']:>4} {item['name']}｜"
            f"ΔE={st.efficiency_loss:.6f} (重算 {ex.efficiency_loss:.6f})｜"
            f"迂迴={st.detour_time_s:.2f}s (重算 {ex.detour_time_s:.2f}s)｜"
            f"超時={st.cutoff_loss_ratio:.6f}｜斷鏈={st.disconnect_ratio:.6f}｜"
            f"最大差={max_ratio_diff:.2e}"
        )
        if item["ok"]:
            print_ok(summary)
        else:
            print_error(summary)

    total_time = time.time() - t_start
    passed_cnt = sum(1 for item in report_rows if item["ok"])
    if all_passed:
        print_done(
            f"抽樣驗證全數通過：{passed_cnt}/{len(report_rows)} 個車站組與全圖重算結果完全一致（耗時 {total_time:.2f} 秒）"
        )
    else:
        print_error(
            f"抽樣驗證未通過：僅 {passed_cnt}/{len(report_rows)} 個車站組符合容許誤差（耗時 {total_time:.2f} 秒）"
        )
    return all_passed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "隨機挑選指定數量（預設 10 個）車站組，以全圖重算"
            "獨立驗證資料庫中的區域迂迴成本指標。"
        )
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=RAIL_DB_PATH,
        help="目標鐵路網路資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=10,
        help="隨機抽樣驗證之車站組總數（預設：10）",
    )
    parser.add_argument(
        "--region",
        choices=["both", "tokyo", "kinki"],
        default="both",
        help="驗證區域（both / tokyo / kinki，預設：both）",
    )
    parser.add_argument(
        "--time-cutoff",
        type=float,
        default=DEFAULT_TIME_CUTOFF_S,
        help="所要時間上限（秒，預設：7200 秒／120 分鐘）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="隨機種子（省略時每次隨機抽取不同車站組）",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="並行處理程序數量（預設自動依 CPU 核心數設定）",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    passed = validate_detour_metrics(
        db_path=args.database,
        samples=args.samples,
        region=None if args.region == "both" else args.region,
        time_cutoff_s=args.time_cutoff,
        seed=args.seed,
        workers=args.workers,
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
