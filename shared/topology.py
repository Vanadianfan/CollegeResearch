"""shared/topology.py - 與資料庫完全解耦之 Python 記憶體拓撲圖模型。

設計架構：
1. 基礎資料庫建置完成後維持唯讀不動。
2. 透過 ``TopologyGraph.from_sqlite(...)``（依區域、都道府縣、經緯度範圍或指定車站組抽取）
   或 ``TopologyGraph.from_edges(...)``（純 Python 邊點資料）在記憶體中建立不可變拓撲圖。
3. 各指標演算法（結構中心性、迂迴成本、敏感度分析等）只接收 ``TopologyGraph``，
   完全不直接依賴 SQLite。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import Connection, select
from sqlalchemy.orm import aliased

from rail_data.schema.models import (
    GraphEdge,
    NetworkNode,
    OperationalEdge,
    OperationalEdgeHasGraphEdge,
    OperationalLineStop,
    Station,
    StationAnchor,
    StationComponent,
    StationGroup,
)

from .params import DEFAULT_PARAMS, REGION_PREF_CODES, NetworkParams
from .transfer import calculate_transfer_cost, fast_distance_m


@dataclass(frozen=True)
class TopologyGraph:
    """壓縮為連續整數索引之純記憶體鐵路拓撲圖（零資料庫依賴）。

    節點索引 ``0 .. num_nodes - 1`` 對應營運系統停靠節點（或任意自訂節點），
    車站組索引 ``0 .. num_groups - 1`` 對應評估聚合單元（``station_group``）。
    邊元組格式為 ``(target_node_idx, cost_s, rail_edge_id)``，其中轉乘邊之
    ``rail_edge_id`` 固定為 ``-1``。
    """

    scope: str
    params: NetworkParams
    num_nodes: int
    num_groups: int
    node_ids: tuple[int, ...]
    node_id_to_idx: dict[int, int]
    group_ids: tuple[int, ...]
    group_id_to_idx: dict[int, int]
    stop_group: tuple[int, ...]
    group_stops: tuple[tuple[int, ...], ...]
    adj: tuple[tuple[tuple[int, float, int], ...], ...]
    rev_adj: tuple[tuple[tuple[int, float, int], ...], ...]
    group_passthrough_edges: tuple[frozenset[int], ...]
    passthrough_edge_to_groups: dict[int, tuple[int, ...]]

    @property
    def edge_count(self) -> int:
        return sum(len(edges) for edges in self.adj)

    @classmethod
    def from_edges(
        cls,
        *,
        node_to_group: Mapping[int, int],
        rail_edges: Iterable[tuple[int, int, float, int]],
        transfer_edges: Iterable[tuple[int, int, float]] = (),
        node_coords: Mapping[int, tuple[float, float]] | None = None,
        group_passthrough_edges: Mapping[int, Iterable[int]] | None = None,
        group_ids: Iterable[int] | None = None,
        params: NetworkParams = DEFAULT_PARAMS,
        scope: str = "custom",
    ) -> TopologyGraph:
        """從純 Python 節點、邊與選填座標建立記憶體拓撲圖（不觸碰任何資料庫）。

        :param node_to_group: 節點 ID -> 車站組 ID 對應字典
        :param rail_edges: 有向軌道邊清單 ``(from_node_id, to_node_id, cost_s, edge_id)``
        :param transfer_edges: 顯式指定之有向轉乘邊 ``(from_node_id, to_node_id, cost_s)``
        :param node_coords: 若提供 ``node_id -> (lon, lat)``，將依 ``params`` 自動補建轉乘邊
        :param group_passthrough_edges: 選填，車站組 ID -> 物理通過阻斷之軌道邊 ID 集合
        :param group_ids: 選填，明確指定納入評估之全部車站組 ID（包含無停靠邊者）
        :param params: 路網阻抗參數設定
        :param scope: 範圍名稱標籤（例如 ``tokyo`` / ``kinki`` / ``custom``）
        """
        rail_list = list(rail_edges)
        transfer_list = list(transfer_edges)

        all_node_ids_set: set[int] = set(node_to_group.keys())
        for u, v, _, _ in rail_list:
            all_node_ids_set.add(u)
            all_node_ids_set.add(v)
        for u, v, _ in transfer_list:
            all_node_ids_set.add(u)
            all_node_ids_set.add(v)
        if node_coords is not None:
            all_node_ids_set.update(node_coords.keys())

        sorted_node_ids = tuple(sorted(all_node_ids_set))
        node_id_to_idx = {nid: idx for idx, nid in enumerate(sorted_node_ids)}
        num_nodes = len(sorted_node_ids)

        if group_ids is not None:
            sorted_group_ids = tuple(sorted({int(g) for g in group_ids}))
        else:
            sorted_group_ids = tuple(sorted({int(g) for g in node_to_group.values()}))
        group_id_to_idx = {gid: idx for idx, gid in enumerate(sorted_group_ids)}
        num_groups = len(sorted_group_ids)

        stop_group_list = [-1] * num_nodes
        group_stops_lists: list[list[int]] = [[] for _ in range(num_groups)]
        for nid, nidx in node_id_to_idx.items():
            gid = node_to_group.get(nid)
            if gid is not None:
                gidx = group_id_to_idx.get(gid)
                if gidx is not None:
                    stop_group_list[nidx] = gidx
                    group_stops_lists[gidx].append(nidx)

        adj_lists: list[list[tuple[int, float, int]]] = [[] for _ in range(num_nodes)]
        rev_lists: list[list[tuple[int, float, int]]] = [[] for _ in range(num_nodes)]
        rail_edge_endpoints: dict[int, tuple[int, int]] = {}

        for u_raw, v_raw, cost_s, eid in rail_list:
            if u_raw == v_raw:
                continue
            u = node_id_to_idx[u_raw]
            v = node_id_to_idx[v_raw]
            c = float(cost_s)
            edge_int = int(eid)
            adj_lists[u].append((v, c, edge_int))
            rev_lists[v].append((u, c, edge_int))
            if edge_int >= 0:
                rail_edge_endpoints[edge_int] = (u, v)

        for u_raw, v_raw, cost_s in transfer_list:
            if u_raw == v_raw:
                continue
            u = node_id_to_idx[u_raw]
            v = node_id_to_idx[v_raw]
            c = float(cost_s)
            adj_lists[u].append((v, c, -1))
            rev_lists[v].append((u, c, -1))

        # 若提供座標，依 params.max_transfer_distance_m 自動建立雙向轉乘邊
        if node_coords:
            coord_items = [
                (node_id_to_idx[nid], lon, lat)
                for nid, (lon, lat) in node_coords.items()
                if nid in node_id_to_idx
            ]
            dist_limit = params.max_transfer_distance_m
            delta_deg = (dist_limit / 111000.0) * 1.5
            n_coords = len(coord_items)
            for i in range(n_coords):
                u, lon1, lat1 = coord_items[i]
                for j in range(i + 1, n_coords):
                    v, lon2, lat2 = coord_items[j]
                    if abs(lat1 - lat2) > delta_deg or abs(lon1 - lon2) > delta_deg:
                        continue
                    dist_m = fast_distance_m(lon1, lat1, lon2, lat2)
                    if dist_m <= dist_limit:
                        _, t_cost = calculate_transfer_cost(dist_m, params=params)
                        adj_lists[u].append((v, t_cost, -1))
                        rev_lists[v].append((u, t_cost, -1))
                        adj_lists[v].append((u, t_cost, -1))
                        rev_lists[u].append((v, t_cost, -1))

        # 建立物理通過邊阻斷索引（僅紀錄端點不在該車站組內的通過邊）
        passthrough_sets: list[set[int]] = [set() for _ in range(num_groups)]
        edge_to_groups_sets: dict[int, set[int]] = {}
        if group_passthrough_edges:
            for gid_raw, edge_ids in group_passthrough_edges.items():
                gidx = group_id_to_idx.get(int(gid_raw))
                if gidx is None:
                    continue
                for oe_id_raw in edge_ids:
                    oe_id = int(oe_id_raw)
                    endpoints = rail_edge_endpoints.get(oe_id)
                    if endpoints is None:
                        continue
                    u, v = endpoints
                    if stop_group_list[u] != gidx and stop_group_list[v] != gidx:
                        passthrough_sets[gidx].add(oe_id)
                        edge_to_groups_sets.setdefault(oe_id, set()).add(gidx)

        return cls(
            scope=scope,
            params=params,
            num_nodes=num_nodes,
            num_groups=num_groups,
            node_ids=sorted_node_ids,
            node_id_to_idx=node_id_to_idx,
            group_ids=sorted_group_ids,
            group_id_to_idx=group_id_to_idx,
            stop_group=tuple(stop_group_list),
            group_stops=tuple(tuple(s) for s in group_stops_lists),
            adj=tuple(tuple(edges) for edges in adj_lists),
            rev_adj=tuple(tuple(edges) for edges in rev_lists),
            group_passthrough_edges=tuple(frozenset(s) for s in passthrough_sets),
            passthrough_edge_to_groups={
                eid: tuple(sorted(gset)) for eid, gset in edge_to_groups_sets.items()
            },
        )

    @classmethod
    def from_sqlite(
        cls,
        connection: Connection,
        *,
        region: str | None = None,
        pref_codes: Sequence[str] | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        group_ids: Iterable[int] | None = None,
        params: NetworkParams = DEFAULT_PARAMS,
        scope: str | None = None,
        include_passthrough: bool = True,
    ) -> TopologyGraph:
        """從已建置完成的唯讀 SQLite 資料庫抽取指定範圍，建立記憶體拓撲圖。

        支援多種範圍篩選（可單獨或組合使用）：
        - ``region``：預設區域代碼（``"tokyo"`` / ``"kinki"``）
        - ``pref_codes``：自訂都道府縣代碼清單（2 碼字串，例如 ``("21", "23", "24")``）
        - ``bbox``：經緯度包圍盒 ``(west_lon, south_lat, east_lon, north_lat)``
        - ``group_ids``：明確指定之 ``station_group.id`` 集合
        - 全不指定：抽取全國完整運行系統拓撲
        """
        resolved_pref_codes: tuple[str, ...] | None = None
        if pref_codes is not None:
            resolved_pref_codes = tuple(str(c).strip().zfill(2) for c in pref_codes)
        elif region is not None:
            if region not in REGION_PREF_CODES:
                raise ValueError(f"不支援的區域代碼：{region!r}")
            resolved_pref_codes = REGION_PREF_CODES[region]

        explicit_group_set = (
            {int(g) for g in group_ids} if group_ids is not None else None
        )

        scope_name = scope or (
            region
            if region is not None
            else (
                "pref:" + ",".join(resolved_pref_codes)
                if resolved_pref_codes is not None
                else ("bbox" if bbox is not None else ("subset" if explicit_group_set is not None else "all"))
            )
        )

        # 1. 讀取範圍內的停靠節點（operational_line_stop）、座標與車站組對應
        stop_stmt = (
            select(
                OperationalLineStop.id,
                Station.group_id,
                NetworkNode.lon,
                NetworkNode.lat,
            )
            .join(
                StationAnchor,
                StationAnchor.id == OperationalLineStop.station_anchor_id,
            )
            .join(
                StationComponent,
                StationComponent.id == StationAnchor.station_component_id,
            )
            .join(Station, Station.id == StationComponent.station_id)
            .join(NetworkNode, NetworkNode.id == StationAnchor.node_id)
        )
        if resolved_pref_codes is not None:
            stop_stmt = stop_stmt.where(
                OperationalLineStop.pref_code.in_(resolved_pref_codes)
            )
        if bbox is not None:
            west, south, east, north = bbox
            stop_stmt = stop_stmt.where(
                NetworkNode.lon.between(west, east),
                NetworkNode.lat.between(south, north),
            )
        if explicit_group_set is not None:
            stop_stmt = stop_stmt.where(Station.group_id.in_(explicit_group_set))

        node_to_group: dict[int, int] = {}
        node_coords: dict[int, tuple[float, float]] = {}
        for stop_id, gid, lon, lat in connection.execute(stop_stmt):
            sid = int(stop_id)
            node_to_group[sid] = int(gid)
            node_coords[sid] = (float(lon), float(lat))

        selected_stop_ids = set(node_to_group.keys())

        # 決定納入評估的車站組清單（當指定 region 時以 station_group.region 為準）
        if explicit_group_set is not None:
            scope_group_ids = explicit_group_set
        elif region is not None and pref_codes is None and bbox is None:
            scope_group_ids = {
                int(gid)
                for gid in connection.scalars(
                    select(StationGroup.id).where(StationGroup.region == region)
                ).all()
            }
        else:
            scope_group_ids = set(node_to_group.values())

        # 2. 讀取兩端點皆落於範圍內的正向運行軌道邊
        s_from = aliased(OperationalLineStop, name="s_from")
        s_to = aliased(OperationalLineStop, name="s_to")
        edge_stmt = (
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
        if resolved_pref_codes is not None:
            edge_stmt = edge_stmt.where(
                s_from.pref_code.in_(resolved_pref_codes),
                s_to.pref_code.in_(resolved_pref_codes),
            )

        rail_edges: list[tuple[int, int, float, int]] = []
        selected_edge_ids: set[int] = set()
        speed_mps = params.train_speed_mps
        stop_pen = params.train_stop_penalty_s
        for edge_id, u_raw, v_raw, dist_m in connection.execute(edge_stmt):
            u = int(u_raw)
            v = int(v_raw)
            if u == v or u not in selected_stop_ids or v not in selected_stop_ids:
                continue
            eid = int(edge_id)
            cost_s = (float(dist_m) / speed_mps) + stop_pen
            rail_edges.append((u, v, cost_s, eid))
            selected_edge_ids.add(eid)

        # 3. 讀取車站組錨點所連接物理 graph_edge 對應的跳站通過邊（供刪站迂迴分析）
        #    避免大型範圍下 IN (...) 超過 SQLite 綁定變數上限，於 Python 層做集合過濾
        group_passthrough: dict[int, set[int]] = {}
        if include_passthrough and selected_edge_ids and scope_group_ids:
            pt_stmt = (
                select(Station.group_id, OperationalEdgeHasGraphEdge.operational_edge_id)
                .distinct()
                .select_from(Station)
                .join(StationComponent, StationComponent.station_id == Station.id)
                .join(
                    StationAnchor,
                    StationAnchor.station_component_id == StationComponent.id,
                )
                .join(
                    GraphEdge,
                    (GraphEdge.from_node_id == StationAnchor.node_id)
                    | (GraphEdge.to_node_id == StationAnchor.node_id),
                )
                .join(
                    OperationalEdgeHasGraphEdge,
                    OperationalEdgeHasGraphEdge.graph_edge_id == GraphEdge.id,
                )
            )
            for gid_raw, oe_id_raw in connection.execute(pt_stmt):
                gid = int(gid_raw)
                oe_id = int(oe_id_raw)
                if gid in scope_group_ids and oe_id in selected_edge_ids:
                    group_passthrough.setdefault(gid, set()).add(oe_id)

        return cls.from_edges(
            node_to_group=node_to_group,
            rail_edges=rail_edges,
            node_coords=node_coords,
            group_passthrough_edges=group_passthrough,
            group_ids=scope_group_ids,
            params=params,
            scope=scope_name,
        )
