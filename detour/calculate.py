"""detour/calculate.py - 區域鐵路網車站組迂迴成本與網路調和效率損失純記憶體計算模組。

架構解耦：
- 核心演算法 ``compute_detour_metrics(topology, ...)`` 只接收純記憶體 ``TopologyGraph``，
  完全不依賴 SQLite。
- 外層 ``calculate_and_update_detour(...)`` 負責：
  1. 自唯讀資料庫針對指定範圍（東京圈／近畿圈）抽取 ``TopologyGraph``
  2. 執行純記憶體動態 SPT 迂迴成本計算
  3. 將結果寫回 ``station_group``。

演算法核心（100% 數學精確，與逐站刪除後重算全圖最短路徑完全等價）：
1. 迴圈反轉（Source-Outer）＋ 最短路徑樹（SPT）內部節點與通過邊剪枝
2. 動態最短路徑樹局部修復（Dynamic SPT / Affected-Subtree Incremental Dijkstra）
3. 雙側 O(1) 連通性憑證（強連通分量 SCC ＋ 弱連通分量 WCC，極少數有向邊界改採精確 BFS）
4. 多核心並行運算（ProcessPoolExecutor）
"""

from __future__ import annotations

import argparse
import heapq
import os
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, bindparam, inspect, select, update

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
from shared.db import AddColumn, create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.preflight import check_detour_calc_inputs
from shared.topology import TopologyGraph

TARGET_REGIONS: tuple[str, ...] = ("tokyo", "kinki")
REGION_LABELS: dict[str, str] = {
    "tokyo": "東京圈 (tokyo)",
    "kinki": "近畿圈 (kinki)",
}
EPS = 1e-9

DETOUR_COLUMNS: tuple[str, ...] = (
    "regional_efficiency_loss",
    "regional_detour_time_s",
    "regional_detour_ratio",
    "regional_cutoff_loss_ratio",
    "regional_disconnect_ratio",
)


@dataclass(frozen=True)
class DetourMetrics:
    """單一車站組於所屬範圍內之迂迴成本與網路效率損失指標。"""

    efficiency_loss: float
    detour_time_s: float
    detour_ratio: float
    cutoff_loss_ratio: float
    disconnect_ratio: float


def ensure_detour_columns(connection: Connection) -> None:
    """確認 station_group 具備區域迂迴成本相關欄位，若缺少則自動補齊。"""
    inspector = inspect(connection)
    existing = {col["name"] for col in inspector.get_columns("station_group")}
    sg_table = StationGroup.__table__
    added = False
    for col_name in DETOUR_COLUMNS:
        if col_name not in existing:
            connection.execute(AddColumn(sg_table.c[col_name]))
            added = True
    if added:
        connection.commit()


def _compute_scc_wcc_without_group(
    topology: TopologyGraph,
    removed_gidx: int,
) -> tuple[list[int], list[int]]:
    """計算移除 removed_gidx 後之強連通分量（SCC）與弱連通分量（WCC）編號。"""
    n = topology.num_nodes
    stop_group = topology.stop_group
    adj = topology.adj
    rev_adj = topology.rev_adj
    blocked_edges = topology.group_passthrough_edges[removed_gidx]

    # 1. Iterative Tarjan SCC
    index_counter = 0
    indices = [-1] * n
    lowlink = [0] * n
    on_stack = [False] * n
    stack: list[int] = []
    scc_id = [-1] * n
    scc_count = 0

    for start in range(n):
        if stop_group[start] == removed_gidx or indices[start] != -1:
            continue
        call_stack: list[tuple[int, int]] = [(start, 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack[start] = True

        while call_stack:
            u, edge_pos = call_stack[-1]
            u_edges = adj[u]
            if edge_pos < len(u_edges):
                call_stack[-1] = (u, edge_pos + 1)
                v, _, eid = u_edges[edge_pos]
                if stop_group[v] == removed_gidx or (eid >= 0 and eid in blocked_edges):
                    continue
                if indices[v] == -1:
                    indices[v] = lowlink[v] = index_counter
                    index_counter += 1
                    stack.append(v)
                    on_stack[v] = True
                    call_stack.append((v, 0))
                elif on_stack[v]:
                    lowlink[u] = min(lowlink[u], indices[v])
            else:
                call_stack.pop()
                if lowlink[u] == indices[u]:
                    while True:
                        w = stack.pop()
                        on_stack[w] = False
                        scc_id[w] = scc_count
                        if w == u:
                            break
                    scc_count += 1
                if call_stack:
                    parent_u = call_stack[-1][0]
                    lowlink[parent_u] = min(lowlink[parent_u], lowlink[u])

    # 2. Undirected WCC (BFS over adj + rev_adj)
    wcc_id = [-1] * n
    wcc_count = 0
    for start in range(n):
        if stop_group[start] == removed_gidx or wcc_id[start] != -1:
            continue
        wcc_id[start] = wcc_count
        q = deque([start])
        while q:
            u = q.popleft()
            for v, _, eid in adj[u]:
                if wcc_id[v] == -1 and stop_group[v] != removed_gidx and not (eid >= 0 and eid in blocked_edges):
                    wcc_id[v] = wcc_count
                    q.append(v)
            for v, _, eid in rev_adj[u]:
                if wcc_id[v] == -1 and stop_group[v] != removed_gidx and not (eid >= 0 and eid in blocked_edges):
                    wcc_id[v] = wcc_count
                    q.append(v)
        wcc_count += 1

    return scc_id, wcc_id


def _directed_reachable_targets(
    topology: TopologyGraph,
    source_gidx: int,
    removed_gidx: int,
    target_gidxs: set[int],
) -> set[int]:
    """在移除 removed_gidx 之有向圖上執行 BFS，回傳可由 source_gidx 抵達之目標車站組。"""
    stop_group = topology.stop_group
    adj = topology.adj
    blocked_edges = topology.group_passthrough_edges[removed_gidx]
    visited = [False] * topology.num_nodes
    q: deque[int] = deque()
    for u in topology.group_stops[source_gidx]:
        if stop_group[u] != removed_gidx:
            visited[u] = True
            q.append(u)

    found: set[int] = set()
    remaining = len(target_gidxs)
    while q and remaining > 0:
        u = q.popleft()
        for v, _, eid in adj[u]:
            if visited[v] or stop_group[v] == removed_gidx:
                continue
            if eid >= 0 and eid in blocked_edges:
                continue
            visited[v] = True
            gv = stop_group[v]
            if gv in target_gidxs and gv not in found:
                found.add(gv)
                remaining -= 1
            q.append(v)
    return found


_WORKER_GRAPH: TopologyGraph | None = None
_WORKER_CUTOFF: float = DEFAULT_TIME_CUTOFF_S
_WORKER_SCC: list[list[int]] | None = None
_WORKER_WCC: list[list[int]] | None = None


def _init_worker(
    topology: TopologyGraph,
    cutoff_s: float,
    scc_all: list[list[int]],
    wcc_all: list[list[int]],
) -> None:
    global _WORKER_GRAPH, _WORKER_CUTOFF, _WORKER_SCC, _WORKER_WCC
    _WORKER_GRAPH = topology
    _WORKER_CUTOFF = cutoff_s
    _WORKER_SCC = scc_all
    _WORKER_WCC = wcc_all


def _init_scc_worker(topology: TopologyGraph) -> None:
    global _WORKER_GRAPH
    _WORKER_GRAPH = topology


def _compute_scc_wcc_chunk(
    group_indices: list[int],
) -> list[tuple[int, list[int], list[int]]]:
    assert _WORKER_GRAPH is not None
    topology = _WORKER_GRAPH
    out: list[tuple[int, list[int], list[int]]] = []
    for k in group_indices:
        scc_id, wcc_id = _compute_scc_wcc_without_group(topology, k)
        out.append((k, scc_id, wcc_id))
    return out


def _process_source_chunk(source_indices: list[int]) -> dict[str, Any]:
    """對一批出發車站組執行基準 SPT ＋ 動態子樹局部修復，回傳彙總統計。"""
    assert _WORKER_GRAPH is not None
    assert _WORKER_SCC is not None
    assert _WORKER_WCC is not None

    topology = _WORKER_GRAPH
    cutoff_s = _WORKER_CUTOFF
    cutoff_lim = cutoff_s + EPS
    scc_all = _WORKER_SCC
    wcc_all = _WORKER_WCC

    num_nodes = topology.num_nodes
    num_groups = topology.num_groups
    stop_group = topology.stop_group
    group_stops = topology.group_stops
    adj = topology.adj
    rev_adj = topology.rev_adj
    group_pt_edges = topology.group_passthrough_edges
    pt_edge_to_groups = topology.passthrough_edge_to_groups

    inf = float("inf")

    total_pairs = 0
    total_inv_d = 0.0
    out_cnt = [0] * num_groups
    in_cnt = [0] * num_groups
    out_inv = [0.0] * num_groups
    in_inv = [0.0] * num_groups

    eff_loss_sum = [0.0] * num_groups
    detour_time_sum = [0.0] * num_groups
    detour_ratio_sum = [0.0] * num_groups
    detoured_cnt = [0] * num_groups
    cutoff_loss_cnt = [0] * num_groups
    disconnect_cnt = [0] * num_groups

    for gs in source_indices:
        s_stops = group_stops[gs]
        if not s_stops:
            continue

        # 1. 基準 Multi-Source Dijkstra（限定 cutoff_s 內）
        dist0 = [inf] * num_nodes
        parent = [-1] * num_nodes
        parent_edge = [-1] * num_nodes
        heap: list[tuple[float, int]] = []
        for u in s_stops:
            dist0[u] = 0.0
            heap.append((0.0, u))

        settled_nodes: list[int] = []
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist0[u]:
                continue
            settled_nodes.append(u)
            for v, cost, eid in adj[u]:
                alt = d + cost
                if alt <= cutoff_lim and alt < dist0[v]:
                    dist0[v] = alt
                    parent[v] = u
                    parent_edge[v] = eid
                    heapq.heappush(heap, (alt, v))

        # 2. 計算基準群組最短時間 d_0(G_s, G_t) 並累加基準統計
        min_dist_group: dict[int, float] = {}
        for u in settled_nodes:
            gu = stop_group[u]
            if gu < 0 or gu == gs:
                continue
            du = dist0[u]
            prev = min_dist_group.get(gu)
            if prev is None or du < prev:
                min_dist_group[gu] = du

        s_out_cnt = 0
        s_out_inv = 0.0
        for gt, d0 in min_dist_group.items():
            if d0 <= 0.0:
                continue
            inv_d0 = 1.0 / d0
            s_out_cnt += 1
            s_out_inv += inv_d0
            in_cnt[gt] += 1
            in_inv[gt] += inv_d0
        total_pairs += s_out_cnt
        total_inv_d += s_out_inv
        out_cnt[gs] += s_out_cnt
        out_inv[gs] += s_out_inv

        # 3. 建立 SPT 子節點表並做 DFS Euler Tour
        children: dict[int, list[int]] = {}
        for u in settled_nodes:
            p = parent[u]
            if p != -1:
                children.setdefault(p, []).append(u)

        tin = [-1] * num_nodes
        tout = [-1] * num_nodes
        dfs_order: list[int] = []
        for root in s_stops:
            if dist0[root] != 0.0:
                continue
            dfs_stack: list[tuple[int, int]] = [(root, 0)]
            while dfs_stack:
                node, phase = dfs_stack.pop()
                if phase == 0:
                    tin[node] = len(dfs_order)
                    dfs_order.append(node)
                    dfs_stack.append((node, 1))
                    ch = children.get(node)
                    if ch:
                        for c in reversed(ch):
                            dfs_stack.append((c, 0))
                else:
                    tout[node] = len(dfs_order)

        # 4. 篩選候選被刪車站組 G_k (!= G_s)
        candidate_roots: dict[int, list[int]] = {}
        for u in settled_nodes:
            gu = stop_group[u]
            if gu >= 0 and gu != gs and u in children:
                candidate_roots.setdefault(gu, []).append(u)
            peid = parent_edge[u]
            if peid >= 0:
                pt_groups = pt_edge_to_groups.get(peid)
                if pt_groups:
                    for gk in pt_groups:
                        if gk != gs:
                            candidate_roots.setdefault(gk, []).append(u)

        # 5. 對每個候選 G_k 執行「動態最短路徑樹局部修復（Dynamic SPT）」
        for gk, roots in candidate_roots.items():
            affected_all: set[int] = set()
            for r in roots:
                tr0 = tin[r]
                tr1 = tout[r]
                if tr0 >= 0:
                    affected_all.update(dfs_order[tr0:tr1])
            for s_node in group_stops[gk]:
                if dist0[s_node] <= cutoff_lim:
                    affected_all.add(s_node)

            affected_non_k = [u for u in affected_all if stop_group[u] != gk]
            if not affected_non_k:
                continue

            affected_target_groups: set[int] = set()
            for u in affected_non_k:
                gu = stop_group[u]
                if gu >= 0 and gu != gs and gu in min_dist_group:
                    affected_target_groups.add(gu)
            if not affected_target_groups:
                continue

            blocked_pt = group_pt_edges[gk]

            new_dist: dict[int, float] = {}
            local_heap: list[tuple[float, int]] = []
            for v in affected_non_k:
                best = inf
                for u, cost, eid in rev_adj[v]:
                    if u in affected_all:
                        continue
                    du = dist0[u]
                    if du > cutoff_lim:
                        continue
                    if eid >= 0 and eid in blocked_pt:
                        continue
                    alt = du + cost
                    if alt <= cutoff_lim and alt < best:
                        best = alt
                if best <= cutoff_lim:
                    new_dist[v] = best
                    heapq.heappush(local_heap, (best, v))

            while local_heap:
                d, u = heapq.heappop(local_heap)
                if d > new_dist[u]:
                    continue
                for v, cost, eid in adj[u]:
                    if v not in affected_all or stop_group[v] == gk:
                        continue
                    if eid >= 0 and eid in blocked_pt:
                        continue
                    alt = d + cost
                    if alt <= cutoff_lim and alt < new_dist.get(v, inf):
                        new_dist[v] = alt
                        heapq.heappush(local_heap, (alt, v))

            # 6. 彙總各受影響目標車站組 G_t 的新最短時間
            exceeded_targets: list[int] = []
            for gt in affected_target_groups:
                d0 = min_dist_group[gt]
                if d0 <= 0.0:
                    continue
                d_new = inf
                for v in group_stops[gt]:
                    dv = new_dist.get(v, inf) if v in affected_all else dist0[v]
                    d_new = min(d_new, dv)

                if d_new <= cutoff_lim:
                    delta = d_new - d0
                    if delta > EPS:
                        detoured_cnt[gk] += 1
                        detour_time_sum[gk] += delta
                        detour_ratio_sum[gk] += delta / d0
                        eff_loss_sum[gk] += (1.0 / d0) - (1.0 / d_new)
                else:
                    eff_loss_sum[gk] += 1.0 / d0
                    exceeded_targets.append(gt)

            # 7. 精確區分「超時失聯」與「拓撲斷鏈」
            if exceeded_targets:
                scc_k = scc_all[gk]
                wcc_k = wcc_all[gk]
                s_sccs = {scc_k[u] for u in s_stops if scc_k[u] >= 0}
                s_wccs = {wcc_k[u] for u in s_stops if wcc_k[u] >= 0}
                ambiguous: set[int] = set()
                for gt in exceeded_targets:
                    t_stops = group_stops[gt]
                    if any(scc_k[v] in s_sccs for v in t_stops):
                        cutoff_loss_cnt[gk] += 1
                    elif not any(wcc_k[v] in s_wccs for v in t_stops):
                        disconnect_cnt[gk] += 1
                    else:
                        ambiguous.add(gt)
                if ambiguous:
                    reachable_amb = _directed_reachable_targets(
                        topology, gs, gk, ambiguous
                    )
                    cutoff_loss_cnt[gk] += len(reachable_amb)
                    disconnect_cnt[gk] += len(ambiguous) - len(reachable_amb)

    return {
        "total_pairs": total_pairs,
        "total_inv_d": total_inv_d,
        "out_cnt": out_cnt,
        "in_cnt": in_cnt,
        "out_inv": out_inv,
        "in_inv": in_inv,
        "eff_loss_sum": eff_loss_sum,
        "detour_time_sum": detour_time_sum,
        "detour_ratio_sum": detour_ratio_sum,
        "detoured_cnt": detoured_cnt,
        "cutoff_loss_cnt": cutoff_loss_cnt,
        "disconnect_cnt": disconnect_cnt,
    }


def compute_detour_metrics(
    topology: TopologyGraph,
    *,
    time_cutoff_s: float = DEFAULT_TIME_CUTOFF_S,
    workers: int | None = None,
    show_progress: bool = True,
) -> dict[int, DetourMetrics]:
    """在純記憶體拓撲圖 ``TopologyGraph`` 上精確計算各車站組迂迴成本指標。"""
    num_groups = topology.num_groups
    if num_groups <= 2:
        return {
            gid: DetourMetrics(0.0, 0.0, 0.0, 0.0, 0.0)
            for gid in topology.group_ids
        }

    cpu_count = os.cpu_count() or 1
    n_workers = max(1, min(workers or cpu_count, num_groups))

    t0 = time.time()
    if show_progress:
        print_dim(
            f"  對象：{num_groups:,} 個車站組（{topology.num_nodes:,} 個停靠節點）｜"
            f"時間上限：{time_cutoff_s:.0f} 秒（{time_cutoff_s / 60.0:.0f} 分鐘）｜"
            f"並行核心：{n_workers}"
        )

    # 階段 A：預先計算各站移除後之 SCC / WCC
    all_gidxs = list(range(num_groups))
    scc_all: list[list[int]] = [[] for _ in range(num_groups)]
    wcc_all: list[list[int]] = [[] for _ in range(num_groups)]

    if n_workers == 1:
        for k in all_gidxs:
            scc_all[k], wcc_all[k] = _compute_scc_wcc_without_group(topology, k)
    else:
        chunk_size = max(1, (num_groups + n_workers * 4 - 1) // (n_workers * 4))
        scc_chunks = [
            all_gidxs[i : i + chunk_size]
            for i in range(0, num_groups, chunk_size)
        ]
        with ProcessPoolExecutor(
            max_workers=n_workers,
            initializer=_init_scc_worker,
            initargs=(topology,),
        ) as pool:
            for chunk_res in pool.map(_compute_scc_wcc_chunk, scc_chunks):
                for k, scc_k, wcc_k in chunk_res:
                    scc_all[k] = scc_k
                    wcc_all[k] = wcc_k

    # 階段 B：Source-Outer ＋ Dynamic SPT 並行計算
    total_pairs = 0
    total_inv_d = 0.0
    out_cnt = [0] * num_groups
    in_cnt = [0] * num_groups
    out_inv = [0.0] * num_groups
    in_inv = [0.0] * num_groups

    eff_loss_sum = [0.0] * num_groups
    detour_time_sum = [0.0] * num_groups
    detour_ratio_sum = [0.0] * num_groups
    detoured_cnt = [0] * num_groups
    cutoff_loss_cnt = [0] * num_groups
    disconnect_cnt = [0] * num_groups

    def _merge(part: dict[str, Any]) -> None:
        nonlocal total_pairs, total_inv_d
        total_pairs += part["total_pairs"]
        total_inv_d += part["total_inv_d"]
        p_out_cnt = part["out_cnt"]
        p_in_cnt = part["in_cnt"]
        p_out_inv = part["out_inv"]
        p_in_inv = part["in_inv"]
        p_eff = part["eff_loss_sum"]
        p_dt = part["detour_time_sum"]
        p_dr = part["detour_ratio_sum"]
        p_dc = part["detoured_cnt"]
        p_cl = part["cutoff_loss_cnt"]
        p_ds = part["disconnect_cnt"]
        for k in range(num_groups):
            out_cnt[k] += p_out_cnt[k]
            in_cnt[k] += p_in_cnt[k]
            out_inv[k] += p_out_inv[k]
            in_inv[k] += p_in_inv[k]
            eff_loss_sum[k] += p_eff[k]
            detour_time_sum[k] += p_dt[k]
            detour_ratio_sum[k] += p_dr[k]
            detoured_cnt[k] += p_dc[k]
            cutoff_loss_cnt[k] += p_cl[k]
            disconnect_cnt[k] += p_ds[k]

    src_chunk_size = max(1, min(32, (num_groups + n_workers * 6 - 1) // (n_workers * 6)))
    src_chunks = [
        all_gidxs[i : i + src_chunk_size]
        for i in range(0, num_groups, src_chunk_size)
    ]

    done_sources = 0
    if n_workers == 1:
        _init_worker(topology, time_cutoff_s, scc_all, wcc_all)
        for chunk in src_chunks:
            _merge(_process_source_chunk(chunk))
            done_sources += len(chunk)
            if show_progress:
                elapsed = time.time() - t0
                if elapsed >= 1.5:
                    render_progress(done_sources, num_groups, elapsed)
    else:
        with ProcessPoolExecutor(
            max_workers=n_workers,
            initializer=_init_worker,
            initargs=(topology, time_cutoff_s, scc_all, wcc_all),
        ) as pool:
            for part in pool.map(_process_source_chunk, src_chunks):
                _merge(part)
                done_sources += src_chunk_size
                if show_progress:
                    elapsed = time.time() - t0
                    if elapsed >= 1.5:
                        render_progress(min(done_sources, num_groups), num_groups, elapsed)

    if show_progress:
        clear_progress()
        print_done(
            f"區域迂迴成本計算完成：{num_groups:,} 個車站組（耗時 {time.time() - t0:.2f} 秒）"
        )

    results: dict[int, DetourMetrics] = {}
    for k, gid in enumerate(topology.group_ids):
        p0_cnt = total_pairs - out_cnt[k] - in_cnt[k]
        e0 = total_inv_d - out_inv[k] - in_inv[k]
        eff_loss = (eff_loss_sum[k] / e0) if e0 > 0.0 else 0.0
        d_cnt = detoured_cnt[k]
        mean_dt = (detour_time_sum[k] / d_cnt) if d_cnt > 0 else 0.0
        mean_dr = (detour_ratio_sum[k] / d_cnt) if d_cnt > 0 else 0.0
        cl_ratio = (cutoff_loss_cnt[k] / p0_cnt) if p0_cnt > 0 else 0.0
        ds_ratio = (disconnect_cnt[k] / p0_cnt) if p0_cnt > 0 else 0.0
        results[gid] = DetourMetrics(
            efficiency_loss=round(eff_loss, 8),
            detour_time_s=round(mean_dt, 4),
            detour_ratio=round(mean_dr, 6),
            cutoff_loss_ratio=round(cl_ratio, 8),
            disconnect_ratio=round(ds_ratio, 8),
        )
    return results


def write_regional_detour_metrics(
    connection: Connection,
    metrics_by_group: dict[int, DetourMetrics],
    *,
    reset_all: bool = False,
) -> int:
    """將計算完成之區域迂迴成本指標批次寫入 station_group。"""
    ensure_detour_columns(connection)
    if reset_all:
        connection.execute(
            update(StationGroup).values(
                regional_efficiency_loss=None,
                regional_detour_time_s=None,
                regional_detour_ratio=None,
                regional_cutoff_loss_ratio=None,
                regional_disconnect_ratio=None,
            )
        )
    rows = [
        {
            "b_id": gid,
            "regional_efficiency_loss": m.efficiency_loss,
            "regional_detour_time_s": m.detour_time_s,
            "regional_detour_ratio": m.detour_ratio,
            "regional_cutoff_loss_ratio": m.cutoff_loss_ratio,
            "regional_disconnect_ratio": m.disconnect_ratio,
        }
        for gid, m in metrics_by_group.items()
    ]
    if rows:
        connection.execute(
            update(StationGroup)
            .where(StationGroup.id == bindparam("b_id"))
            .values(
                regional_efficiency_loss=bindparam("regional_efficiency_loss"),
                regional_detour_time_s=bindparam("regional_detour_time_s"),
                regional_detour_ratio=bindparam("regional_detour_ratio"),
                regional_cutoff_loss_ratio=bindparam("regional_cutoff_loss_ratio"),
                regional_disconnect_ratio=bindparam("regional_disconnect_ratio"),
            ),
            rows,
        )
    return len(rows)


def calculate_and_update_detour(
    db_path: Path | str = RAIL_DB_PATH,
    *,
    time_cutoff_s: float = DEFAULT_TIME_CUTOFF_S,
    region: str | None = None,
    workers: int | None = None,
) -> None:
    """自唯讀資料庫抽取東京圈／近畿圈拓撲圖，計算迂迴成本後寫入 station_group。"""
    db_file = Path(db_path).expanduser().resolve()
    target_regions = (region,) if region in TARGET_REGIONS else TARGET_REGIONS

    # 靜默前置資料檢查哨
    check_detour_calc_inputs(db_file, regions=target_regions)

    print_task_header(
        "區域迂迴成本計算 (detour.calculate)",
        f"{db_file.name}｜時間上限 {time_cutoff_s / 60.0:.0f} 分鐘｜區域：{' / '.join(target_regions)}",
    )

    params = NetworkParams(time_cutoff_s=time_cutoff_s)

    # 1. 唯讀抽取各區域記憶體拓撲圖
    topologies: dict[str, TopologyGraph] = {}
    read_engine = create_sqlite_engine(db_file, readonly=True)
    try:
        with read_engine.connect() as read_con:
            for reg in target_regions:
                topologies[reg] = TopologyGraph.from_sqlite(
                    read_con,
                    region=reg,
                    params=params,
                    include_passthrough=True,
                )
    finally:
        read_engine.dispose()

    # 2. 純記憶體計算各區域迂迴成本指標
    all_metrics: dict[int, DetourMetrics] = {}
    for reg in target_regions:
        print_section(f"區域迂迴成本：{REGION_LABELS[reg]}")
        reg_metrics = compute_detour_metrics(
            topologies[reg],
            time_cutoff_s=time_cutoff_s,
            workers=workers,
            show_progress=True,
        )
        all_metrics.update(reg_metrics)

    # 3. 寫回 station_group 並輸出前 5 名摘要
    write_engine = create_sqlite_engine(db_file, foreign_keys=True)
    try:
        with write_engine.connect() as write_con:
            write_regional_detour_metrics(
                write_con,
                all_metrics,
                reset_all=(region is None),
            )
            write_con.commit()

            for reg in target_regions:
                top5 = write_con.execute(
                    select(
                        StationGroup.display_name,
                        StationGroup.regional_efficiency_loss,
                        StationGroup.regional_detour_time_s,
                        StationGroup.regional_disconnect_ratio,
                    )
                    .where(StationGroup.region == reg)
                    .order_by(StationGroup.regional_efficiency_loss.desc())
                    .limit(5)
                ).all()
                reg_tag = reg.upper()
                print_dim(
                    f"  [{reg_tag}] 效率損失前 5 名車站組："
                    + " / ".join(
                        f"{name}(ΔE={el:.4f}, 迂迴+{dt/60.0:.1f}分, 斷鏈{dr*100:.2f}%)"
                        for name, el, dt, dr in top5
                        if el is not None
                    )
                )
    finally:
        write_engine.dispose()
    print_done(f"區域迂迴成本指標已寫入資料庫：{db_file}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "自唯讀鐵路網路資料庫抽取東京圈與近畿圈拓撲圖，計算各車站組之"
            "迂迴成本與網路調和效率損失，並寫入 station_group。"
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
        "--region",
        choices=["both", "tokyo", "kinki"],
        default="both",
        help="計算區域（both / tokyo / kinki，預設：both）",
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
    calculate_and_update_detour(
        db_path=args.database,
        time_cutoff_s=args.time_cutoff,
        region=None if args.region == "both" else args.region,
        workers=args.workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
