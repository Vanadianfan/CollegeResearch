"""shared/pathfinding.py - 兩站間時間成本最短路徑演算法模組"""

from __future__ import annotations

import heapq
from typing import Any

from sqlalchemy import Connection, inspect, select
from sqlalchemy.orm import aliased

from rail_data.schema.models import (
    OperationalEdge,
    OperationalLineStop,
    RailLine,
    RailLineComponent,
    StationAnchor,
    StationComponent,
    StationConnection,
)

from .params import DEFAULT_PARAMS, REGION_PREF_CODES, NetworkParams
from .transfer import (
    calculate_transfer_cost,
    fast_distance_m,
    get_all_operational_stop_coordinates,
    get_all_station_coordinates,
)

# 列車運行參數（維持模組層級常數以確保舊代碼完全相容）
TRAIN_SPEED_MPS = DEFAULT_PARAMS.train_speed_mps
SHINKANSEN_SPEED_MPS = DEFAULT_PARAMS.shinkansen_speed_mps
TRAIN_STOP_PENALTY_S = DEFAULT_PARAMS.train_stop_penalty_s


class RailwayGraph:
    """
    整合鐵路線路與步行轉乘之時空拓撲圖（預設使用 ekidata 運營網路與 N02 物理距離）。
    節點: operational_line_stop.id (或傳統模式下之 station.id)
    邊:
      1. 既有軌道邊: 代表兩相鄰停靠站間列車運行，邊標識為 operational_edge.id (整數邊號)
      2. 擴展轉乘邊: 代表上限距離內車站轉乘，邊標識為 '車站id1-車站id2'
    """

    def __init__(
        self,
        connection: Connection,
        params: NetworkParams = DEFAULT_PARAMS,
        region: str | None = None,
        use_operational: bool = True,
    ):
        self.params = params
        self.region = region if region in ("tokyo", "kinki") else None
        self.use_operational = use_operational
        self.adj: dict[int, list[tuple[int, float, Any, str]]] = {}
        # u -> list of (v, time_cost_s, edge_repr, edge_kind)
        # edge_kind: 'rail' | 'transfer'
        self._build_graph(connection)

    def _add_edge(self, u: int, v: int, cost_s: float, edge_repr: Any, edge_kind: str):
        self.adj.setdefault(u, []).append((v, cost_s, edge_repr, edge_kind))

    def _build_graph(self, connection: Connection):
        has_operational = self.use_operational and inspect(connection).has_table(
            "operational_edge"
        )

        if has_operational:
            s_from = aliased(OperationalLineStop, name="s_from")
            s_to = aliased(OperationalLineStop, name="s_to")
            stmt = (
                select(
                    OperationalEdge.id,
                    OperationalEdge.from_stop_id,
                    OperationalEdge.to_stop_id,
                    OperationalEdge.distance_m,
                )
                .join(s_from, s_from.id == OperationalEdge.from_stop_id)
                .join(s_to, s_to.id == OperationalEdge.to_stop_id)
                .where(OperationalEdge.direction == "forward")
            )
            if self.region is not None:
                pref_codes = REGION_PREF_CODES[self.region]
                stmt = stmt.where(
                    s_from.pref_code.in_(pref_codes),
                    s_to.pref_code.in_(pref_codes),
                )

            for edge_id, stop_from, stop_to, dist_m in connection.execute(stmt):
                if stop_from != stop_to:
                    time_cost_s = (
                        dist_m / self.params.train_speed_mps
                    ) + self.params.train_stop_penalty_s
                    self._add_edge(stop_from, stop_to, time_cost_s, edge_id, "rail")

            station_coords = get_all_operational_stop_coordinates(
                connection, region=self.region
            )
        else:
            # 傳統 N02 station_connection 模式
            anchor_to_station: dict[int, int] = {
                a_id: s_id
                for a_id, s_id in connection.execute(
                    select(StationAnchor.id, StationComponent.station_id).join(
                        StationComponent,
                        StationComponent.id == StationAnchor.station_component_id,
                    )
                )
            }

            conn_stmt = (
                select(
                    StationConnection.id,
                    StationConnection.from_anchor_id,
                    StationConnection.to_anchor_id,
                    StationConnection.distance_m,
                    RailLine.provider_type_code,
                )
                .join(
                    RailLineComponent,
                    RailLineComponent.id == StationConnection.line_component_id,
                )
                .join(RailLine, RailLine.id == RailLineComponent.line_id)
                .where(StationConnection.direction == "forward")
            )
            for conn_id, from_a, to_a, dist_m, provider_type_code in connection.execute(
                conn_stmt
            ):
                s_from_id = anchor_to_station.get(from_a)
                s_to_id = anchor_to_station.get(to_a)
                if s_from_id is not None and s_to_id is not None and s_from_id != s_to_id:
                    speed_mps = (
                        self.params.shinkansen_speed_mps
                        if provider_type_code == "1"
                        else self.params.train_speed_mps
                    )
                    time_cost_s = (dist_m / speed_mps) + self.params.train_stop_penalty_s
                    self._add_edge(s_from_id, s_to_id, time_cost_s, conn_id, "rail")

            station_coords = get_all_station_coordinates(connection)

        # 2. 載入並構建擴展轉乘邊
        stations_list = list(station_coords.items())
        n = len(stations_list)
        dist_limit = self.params.max_transfer_distance_m
        delta_deg = (dist_limit / 111000.0) * 1.5

        for i in range(n):
            s1, (lon1, lat1, _, _) = stations_list[i]
            for j in range(i + 1, n):
                s2, (lon2, lat2, _, _) = stations_list[j]
                if abs(lat1 - lat2) > delta_deg or abs(lon1 - lon2) > delta_deg:
                    continue

                dist_m = fast_distance_m(lon1, lat1, lon2, lat2)
                if dist_m <= dist_limit:
                    _, total_transfer_cost_s = calculate_transfer_cost(dist_m, params=self.params)
                    self._add_edge(s1, s2, total_transfer_cost_s, f"{s1}-{s2}", "transfer")
                    self._add_edge(s2, s1, total_transfer_cost_s, f"{s2}-{s1}", "transfer")


def find_shortest_path(
    graph: RailwayGraph,
    from_station_id: int,
    to_station_id: int,
    return_path: bool = True,
) -> dict[str, Any]:
    """
    計算任意兩個站之間的「時間成本最短路徑」。

    :param graph: 預先構建好的 RailwayGraph 物件
    :param from_station_id: 起點車站 ID
    :param to_station_id: 終點車站 ID
    :param return_path: 是否包含詳細路徑邊清單 (若為 False 僅計算數值，大幅節省記憶體與時間)
    :return: {
        "cost_s": 最短時間 (秒),
        "path": 詳細路徑邊表示列表 (既有邊為邊號數字，轉乘邊為 's1-s2' 字串),
        "stations": 經過的車站 ID 序列,
        "reachable": 是否可到達
    }
    """
    if from_station_id == to_station_id:
        return {
            "cost_s": 0.0,
            "path": [] if return_path else None,
            "stations": [from_station_id] if return_path else None,
            "reachable": True,
        }

    # Dijkstra 演算法
    dist: dict[int, float] = {from_station_id: 0.0}
    parent: dict[int, tuple[int, Any]] = {}  # v -> (u, edge_repr)
    heap: list[tuple[float, int]] = [(0.0, from_station_id)]

    while heap:
        cur_cost, u = heapq.heappop(heap)
        if u == to_station_id:
            break
        if cur_cost > dist.get(u, float("inf")):
            continue

        for v, edge_cost, edge_repr, _ in graph.adj.get(u, ()):
            new_cost = cur_cost + edge_cost
            if new_cost < dist.get(v, float("inf")):
                dist[v] = new_cost
                if return_path:
                    parent[v] = (u, edge_repr)
                heapq.heappush(heap, (new_cost, v))

    if to_station_id not in dist:
        return {
            "cost_s": float("inf"),
            "path": None,
            "stations": None,
            "reachable": False,
        }

    cost_result = round(dist[to_station_id], 2)
    if not return_path:
        return {
            "cost_s": cost_result,
            "path": None,
            "stations": None,
            "reachable": True,
        }

    # 重構路徑
    path_edges: list[Any] = []
    station_seq: list[int] = [to_station_id]
    curr = to_station_id
    while curr in parent:
        prev, edge_repr = parent[curr]
        path_edges.append(edge_repr)
        curr = prev
        station_seq.append(curr)

    path_edges.reverse()
    station_seq.reverse()

    return {
        "cost_s": cost_result,
        "path": path_edges,
        "stations": station_seq,
        "reachable": True,
    }
