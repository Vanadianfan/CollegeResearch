"""自 rail_network.sqlite 抽取互動視覺化所需路網、營運系統、對數色階與 2 km Voronoi 資料。"""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Any

from sqlalchemy import Connection, func, inspect, null, select
from sqlalchemy.orm import aliased

from rail_data.schema import (
    AtomicSegment,
    GraphEdge,
    GraphEdgeHasAtomicSegment,
    NetworkNode,
    OperationalEdge,
    OperationalEdgeHasGraphEdge,
    OperationalLine,
    OperationalLineStop,
    RailLine,
    Station,
    StationAnchor,
    StationComponent,
    StationConnection,
    StationConnectionHasGraphEdge,
    StationGroup,
    ranked_station_anchors_cte,
)
from shared.params import classify_pref_region
from visualizers.scales import (
    compute_clipped_voronoi_mercator,
    compute_linear_scale,
    compute_nationwide_log_scale,
)

VORONOI_RADIUS_M = 2000.0


def load_visual_data(
    connection: Connection, line_ids: list[int] | None
) -> dict[str, Any]:
    line_stmt = select(
        RailLine.id,
        RailLine.railway_type_code,
        RailLine.provider_type_code,
        RailLine.name,
        RailLine.operator_name,
    )
    if line_ids:
        line_stmt = line_stmt.where(RailLine.id.in_(line_ids))
    line_stmt = line_stmt.order_by(RailLine.id)
    lines = [
        {
            "id": row[0],
            "railway_type_code": row[1],
            "provider_type_code": row[2],
            "name": row[3],
            "operator": row[4],
        }
        for row in connection.execute(line_stmt)
    ]

    stops_by_line: dict[int, dict[int, str | None]] = defaultdict(dict)
    stop_region: dict[int, str | None] = {}
    region_stop_counts_by_op_line: dict[int, dict[str, int]] = defaultdict(
        lambda: {"tokyo": 0, "kinki": 0}
    )
    for stop_id, op_line_id, pref_code in connection.execute(
        select(
            OperationalLineStop.id,
            OperationalLineStop.operational_line_id,
            OperationalLineStop.pref_code,
        )
    ):
        sid = int(stop_id)
        olid = int(op_line_id)
        reg = classify_pref_region(pref_code)
        stops_by_line[olid][sid] = reg
        stop_region[sid] = reg
        if reg in ("tokyo", "kinki"):
            region_stop_counts_by_op_line[olid][reg] += 1

    regions_by_op_line: dict[int, set[str]] = defaultdict(set)
    for olid, reg_counts in region_stop_counts_by_op_line.items():
        for reg, count in reg_counts.items():
            if count >= 2:
                regions_by_op_line[olid].add(reg)

    op_lines = [
        {
            "id": row[0],
            "code": row[1],
            "name": row[2],
            "operator": row[3],
            "regions": sorted(regions_by_op_line.get(row[0], set())),
            "color": row[4],
            "service_kind": row[5],
            "is_loop": bool(row[6]),
            "station_count": row[7],
            "total_distance_m": round(row[8], 1),
        }
        for row in connection.execute(
            select(
                OperationalLine.id,
                OperationalLine.line_code,
                OperationalLine.name,
                OperationalLine.operator_name,
                OperationalLine.line_color,
                OperationalLine.service_kind,
                OperationalLine.is_loop,
                OperationalLine.station_count,
                OperationalLine.total_distance_m,
            ).order_by(OperationalLine.id)
        )
    ]

    pair_ges_by_line: dict[int, dict[tuple[int, int], set[int]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for olid, u, v, ge_id in connection.execute(
        select(
            OperationalEdge.operational_line_id,
            OperationalEdge.from_stop_id,
            OperationalEdge.to_stop_id,
            OperationalEdgeHasGraphEdge.graph_edge_id,
        )
        .join(
            OperationalEdgeHasGraphEdge,
            OperationalEdgeHasGraphEdge.operational_edge_id == OperationalEdge.id,
        )
        .where(OperationalEdge.direction == "forward")
    ):
        pair = (u, v) if u < v else (v, u)
        pair_ges_by_line[int(olid)][pair].add(int(ge_id))

    solid_ges_by_reg: dict[str, set[int]] = {"tokyo": set(), "kinki": set()}
    dashed_ges_by_reg: dict[str, set[int]] = {"tokyo": set(), "kinki": set()}
    for reg in ("tokyo", "kinki"):
        for olid, smap in stops_by_line.items():
            if reg not in regions_by_op_line.get(olid, ()):
                continue
            adj: dict[int, set[int]] = defaultdict(set)
            for u, v in pair_ges_by_line.get(olid, ()):
                adj[u].add(v)
                adj[v].add(u)
            peeled_out_stops: set[int] = set()
            visited: set[int] = set()
            for s in smap:
                if smap[s] == reg or s in visited:
                    continue
                comp: set[int] = set()
                boundary_in: set[int] = set()
                q = deque([s])
                visited.add(s)
                while q:
                    u = q.popleft()
                    comp.add(u)
                    for v in adj.get(u, ()):
                        if smap.get(v) == reg:
                            boundary_in.add(v)
                        elif v not in visited:
                            visited.add(v)
                            q.append(v)
                if len(boundary_in) <= 1:
                    peeled_out_stops.update(comp)
            for (u, v), ge_ids in pair_ges_by_line.get(olid, {}).items():
                if u in peeled_out_stops or v in peeled_out_stops:
                    dashed_ges_by_reg[reg].update(ge_ids)
                else:
                    solid_ges_by_reg[reg].update(ge_ids)

    op_lines_by_edge: dict[int, list[int]] = {}
    for graph_edge_id, op_line_id in connection.execute(
        select(
            OperationalEdgeHasGraphEdge.graph_edge_id,
            OperationalEdge.operational_line_id,
        )
        .distinct()
        .join(
            OperationalEdge,
            OperationalEdge.id == OperationalEdgeHasGraphEdge.operational_edge_id,
        )
        .order_by(
            OperationalEdgeHasGraphEdge.graph_edge_id,
            OperationalEdge.operational_line_id,
        )
    ):
        op_lines_by_edge.setdefault(int(graph_edge_id), []).append(int(op_line_id))

    edge_active_regions: dict[int, list[str]] = {}
    edge_dashed_regions: dict[int, list[str]] = {}
    all_ge_ids = (
        solid_ges_by_reg["tokyo"]
        | dashed_ges_by_reg["tokyo"]
        | solid_ges_by_reg["kinki"]
        | dashed_ges_by_reg["kinki"]
    )
    for ge_id in all_ge_ids:
        act: list[str] = []
        dsh: list[str] = []
        for reg in ("kinki", "tokyo"):
            in_solid = ge_id in solid_ges_by_reg[reg]
            in_dashed = ge_id in dashed_ges_by_reg[reg]
            if in_solid or in_dashed:
                act.append(reg)
                if not in_solid:
                    dsh.append(reg)
        if act:
            edge_active_regions[ge_id] = act
        if dsh:
            edge_dashed_regions[ge_id] = dsh

    node_coords = {
        row[0]: (row[1], row[2])
        for row in connection.execute(
            select(NetworkNode.id, NetworkNode.lon, NetworkNode.lat)
        )
    }

    edge_stmt = (
        select(
            GraphEdge.id,
            GraphEdge.distance_m,
            GraphEdge.from_node_id,
            GraphEdge.to_node_id,
            AtomicSegment.line_id,
            GraphEdgeHasAtomicSegment.sequence_no,
            GraphEdgeHasAtomicSegment.forward,
            AtomicSegment.from_node_id,
            AtomicSegment.to_node_id,
        )
        .join(
            GraphEdgeHasAtomicSegment,
            GraphEdgeHasAtomicSegment.graph_edge_id == GraphEdge.id,
        )
        .join(
            AtomicSegment,
            AtomicSegment.id == GraphEdgeHasAtomicSegment.atomic_segment_id,
        )
        .where(GraphEdge.edge_kind == "rail")
    )
    if line_ids:
        edge_stmt = edge_stmt.where(AtomicSegment.line_id.in_(line_ids))
    edge_stmt = edge_stmt.order_by(
        GraphEdge.id, GraphEdgeHasAtomicSegment.sequence_no
    )
    edges_by_id: dict[int, dict[str, Any]] = {}
    edge_ids_by_node: dict[int, set[int]] = {}
    for row in connection.execute(edge_stmt):
        (
            edge_id,
            distance_m,
            from_node_id,
            to_node_id,
            line_id,
            _sequence_no,
            forward,
            segment_from,
            segment_to,
        ) = row
        item = edges_by_id.setdefault(
            edge_id,
            {
                "id": edge_id,
                "line": line_id,
                "op_lines": op_lines_by_edge.get(edge_id, []),
                "regions": edge_active_regions.get(edge_id, []),
                "dashed_regions": edge_dashed_regions.get(edge_id, []),
                "distance": round(distance_m, 3),
                "from": from_node_id,
                "to": to_node_id,
                "points": [],
            },
        )
        start, end = (
            (segment_from, segment_to) if forward else (segment_to, segment_from)
        )
        edge_ids_by_node.setdefault(start, set()).add(edge_id)
        edge_ids_by_node.setdefault(end, set()).add(edge_id)
        if not item["points"]:
            item["points"].append(node_coords[start])
        item["points"].append(node_coords[end])

    op_lines_by_station_id: dict[int, set[int]] = {}
    op_lines_by_group_id: dict[int, set[int]] = {}
    op_stops_by_station_id: dict[int, list[dict[str, object]]] = {}
    for (
        st_id,
        grp_id,
        op_line_id,
        stop_id,
        stop_name,
        pref_code,
    ) in connection.execute(
        select(
            StationComponent.station_id,
            Station.group_id,
            OperationalLineStop.operational_line_id,
            OperationalLineStop.id,
            OperationalLineStop.stop_name,
            OperationalLineStop.pref_code,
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
        .order_by(
            OperationalLineStop.operational_line_id, OperationalLineStop.id
        )
    ):
        station_int = int(st_id)
        group_int = int(grp_id)
        op_line_int = int(op_line_id)
        op_lines_by_station_id.setdefault(station_int, set()).add(op_line_int)
        op_lines_by_group_id.setdefault(group_int, set()).add(op_line_int)
        op_stops_by_station_id.setdefault(station_int, []).append(
            {
                "stop_id": int(stop_id),
                "op_line_id": op_line_int,
                "stop_name": stop_name,
                "region": classify_pref_region(pref_code),
            }
        )

    group_columns = {
        col["name"] for col in inspect(connection).get_columns("station_group")
    }

    def _group_col(attr_name: str) -> Any:
        return getattr(StationGroup, attr_name) if attr_name in group_columns else null()

    ranked_anchor = ranked_station_anchors_cte("ranked_anchor")
    station_stmt = (
        select(
            ranked_anchor.c.node_id,
            NetworkNode.lon,
            NetworkNode.lat,
            Station.id,
            Station.source_id,
            Station.station_code,
            Station.name,
            StationGroup.id,
            StationGroup.group_code,
            StationGroup.display_name,
            StationGroup.passengers,
            _group_col("region"),
            _group_col("midpoint_lon"),
            _group_col("midpoint_lat"),
            _group_col("residents"),
            _group_col("employees"),
            _group_col("regional_betweenness_centrality"),
            _group_col("regional_harmonic_centrality"),
            _group_col("regional_efficiency_loss"),
            _group_col("regional_detour_time_s"),
            _group_col("regional_detour_ratio"),
            _group_col("regional_cutoff_loss_ratio"),
            _group_col("regional_disconnect_ratio"),
            Station.line_id,
            RailLine.name,
            NetworkNode.topology_type,
        )
        .select_from(ranked_anchor)
        .join(Station, Station.id == ranked_anchor.c.station_id)
        .join(StationGroup, StationGroup.id == Station.group_id)
        .join(RailLine, RailLine.id == Station.line_id)
        .join(NetworkNode, NetworkNode.id == ranked_anchor.c.node_id)
        .where(ranked_anchor.c.rank_no == 1)
    )
    if line_ids:
        station_stmt = station_stmt.where(Station.line_id.in_(line_ids))
    station_stmt = station_stmt.order_by(Station.id)

    stations = [
        {
            "node": row[0],
            "lon": row[1],
            "lat": row[2],
            "station": row[3],
            "source_id": row[4],
            "station_code": row[5],
            "station_name": row[6],
            "group": row[7],
            "group_code": row[8],
            "group_name": row[9],
            "passengers": row[10],
            "region": row[11],
            "group_midpoint_lon": None if row[12] is None else round(float(row[12]), 8),
            "group_midpoint_lat": None if row[13] is None else round(float(row[13]), 8),
            "residents": None if row[14] is None else round(float(row[14]), 1),
            "employees": None if row[15] is None else round(float(row[15]), 1),
            "group_regional_betweenness": None
            if row[16] is None
            else round(float(row[16]), 6),
            "group_regional_harmonic": None
            if row[17] is None
            else round(float(row[17]), 6),
            "group_regional_efficiency_loss": None
            if row[18] is None
            else round(float(row[18]), 6),
            "group_regional_detour_time_s": None
            if row[19] is None
            else round(float(row[19]), 1),
            "group_regional_detour_ratio": None
            if row[20] is None
            else round(float(row[20]), 6),
            "group_regional_cutoff_loss_ratio": None
            if row[21] is None
            else round(float(row[21]), 6),
            "group_regional_disconnect_ratio": None
            if row[22] is None
            else round(float(row[22]), 6),
            "line": row[23],
            "line_name": row[24],
            "topology": row[25],
        }
        for row in connection.execute(station_stmt)
    ]
    for station in stations:
        sid = int(station["station"])
        gid = int(station["group"])
        inc_edges = sorted(edge_ids_by_node.get(station["node"], ()))
        station["graph_edges"] = inc_edges
        direct_stops = op_stops_by_station_id.get(sid, [])
        station["op_stops"] = direct_stops
        direct_op = set(op_lines_by_station_id.get(sid, set()))
        group_op = op_lines_by_group_id.get(gid, set())
        for eid in inc_edges:
            for olid in op_lines_by_edge.get(eid, ()):
                if olid in group_op:
                    direct_op.add(olid)
        if not direct_op:
            for eid in inc_edges:
                direct_op.update(op_lines_by_edge.get(eid, ()))
        station["op_lines"] = sorted(direct_op)
        st_regions: set[str] = set()
        if station["region"] in ("tokyo", "kinki"):
            st_regions.add(station["region"])
        for eid in inc_edges:
            st_regions.update(edges_by_id.get(eid, {}).get("regions", ()))
        station["regions"] = sorted(st_regions)

    junction_stmt = select(
        NetworkNode.id,
        NetworkNode.lon,
        NetworkNode.lat,
        NetworkNode.line_id,
    ).where(NetworkNode.topology_type == "junction")
    if line_ids:
        junction_stmt = junction_stmt.where(NetworkNode.line_id.in_(line_ids))
    junction_stmt = junction_stmt.order_by(NetworkNode.id)
    junctions = [
        {"node": row[0], "lon": row[1], "lat": row[2], "line": row[3]}
        for row in connection.execute(junction_stmt)
    ]
    for junction in junctions:
        j_regions: set[str] = set()
        j_solid_regions: set[str] = set()
        j_has_op_line = False
        for eid in edge_ids_by_node.get(junction["node"], ()):
            e_item = edges_by_id.get(eid, {})
            if e_item.get("op_lines"):
                j_has_op_line = True
            e_regs = set(e_item.get("regions", ()))
            e_dashed = set(e_item.get("dashed_regions", ()))
            j_regions.update(e_regs)
            j_solid_regions.update(e_regs - e_dashed)
        junction["has_op_line"] = j_has_op_line
        junction["regions"] = sorted(j_regions)
        junction["dashed_regions"] = sorted(j_regions - j_solid_regions)

    all_points = [point for edge in edges_by_id.values() for point in edge["points"]]
    if not all_points:
        raise RuntimeError("指定範圍沒有可視化的 graph_edge。")
    lons = [point[0] for point in all_points]
    lats = [point[1] for point in all_points]

    s_from_op = aliased(OperationalLineStop, name="s_from")
    a_from_op = aliased(StationAnchor, name="a_from")
    sc_from_op = aliased(StationComponent, name="sc_from")
    s_to_op = aliased(OperationalLineStop, name="s_to")
    a_to_op = aliased(StationAnchor, name="a_to")
    sc_to_op = aliased(StationComponent, name="sc_to")
    connections = [
        {
            "id": row[0],
            "from": row[1],
            "to": row[2],
            "distance": round(row[3], 2),
            "time_cost": round((row[3] / (50000.0 / 3600.0)) + 30.0, 1),
            "shinkansen": False,
            "op_line_id": row[5],
            "op_line_name": row[6],
            "graph_edges": [int(x) for x in (row[4] or "").split(",") if x],
        }
        for row in connection.execute(
            select(
                OperationalEdge.id,
                sc_from_op.station_id,
                sc_to_op.station_id,
                OperationalEdge.distance_m,
                func.group_concat(OperationalEdgeHasGraphEdge.graph_edge_id),
                OperationalLine.id,
                OperationalLine.name,
            )
            .join(
                OperationalLine,
                OperationalLine.id == OperationalEdge.operational_line_id,
            )
            .join(s_from_op, s_from_op.id == OperationalEdge.from_stop_id)
            .join(a_from_op, a_from_op.id == s_from_op.station_anchor_id)
            .join(sc_from_op, sc_from_op.id == a_from_op.station_component_id)
            .join(s_to_op, s_to_op.id == OperationalEdge.to_stop_id)
            .join(a_to_op, a_to_op.id == s_to_op.station_anchor_id)
            .join(sc_to_op, sc_to_op.id == a_to_op.station_component_id)
            .outerjoin(
                OperationalEdgeHasGraphEdge,
                OperationalEdgeHasGraphEdge.operational_edge_id
                == OperationalEdge.id,
            )
            .where(OperationalEdge.direction == "forward")
            .group_by(OperationalEdge.id)
        )
    ]

    a_from_leg = aliased(StationAnchor, name="a_from")
    sc_from_leg = aliased(StationComponent, name="sc_from")
    s_from_leg = aliased(Station, name="s_from")
    l_from_leg = aliased(RailLine, name="l_from")
    a_to_leg = aliased(StationAnchor, name="a_to")
    sc_to_leg = aliased(StationComponent, name="sc_to")
    s_to_leg = aliased(Station, name="s_to")
    legacy_connections = [
        {
            "id": row[0],
            "from": row[1],
            "to": row[2],
            "distance": round(row[3], 2),
            "time_cost": round(
                (row[3] / ((200000.0 if row[5] == "1" else 50000.0) / 3600.0)) + 30.0,
                1,
            ),
            "shinkansen": row[5] == "1",
            "graph_edges": [int(x) for x in (row[4] or "").split(",") if x],
        }
        for row in connection.execute(
            select(
                StationConnection.id,
                s_from_leg.id,
                s_to_leg.id,
                StationConnection.distance_m,
                func.group_concat(StationConnectionHasGraphEdge.graph_edge_id),
                l_from_leg.provider_type_code,
            )
            .join(a_from_leg, a_from_leg.id == StationConnection.from_anchor_id)
            .join(sc_from_leg, sc_from_leg.id == a_from_leg.station_component_id)
            .join(s_from_leg, s_from_leg.id == sc_from_leg.station_id)
            .join(l_from_leg, l_from_leg.id == s_from_leg.line_id)
            .join(a_to_leg, a_to_leg.id == StationConnection.to_anchor_id)
            .join(sc_to_leg, sc_to_leg.id == a_to_leg.station_component_id)
            .join(s_to_leg, s_to_leg.id == sc_to_leg.station_id)
            .outerjoin(
                StationConnectionHasGraphEdge,
                StationConnectionHasGraphEdge.station_connection_id
                == StationConnection.id,
            )
            .where(StationConnection.direction == "forward")
            .group_by(StationConnection.id)
        )
    ]

    def _load_group_metric_values(
        col_name: str, region_filter: str | None = None
    ) -> list[float]:
        if col_name not in group_columns:
            return []
        col = getattr(StationGroup, col_name)
        stmt = select(col).where(col > 0)
        if region_filter is not None and "region" in group_columns:
            stmt = stmt.where(StationGroup.region == region_filter)
        return [float(v) for v in connection.scalars(stmt).all()]

    voronoi_scales_by_region: dict[str, dict[str, Any]] = {
        "all": {
            "passengers": compute_nationwide_log_scale(
                _load_group_metric_values("passengers"),
                integer_breaks=False,
            ),
            "residents": compute_nationwide_log_scale(
                _load_group_metric_values("residents"),
                integer_breaks=False,
            ),
            "employees": compute_nationwide_log_scale(
                _load_group_metric_values("employees"),
                integer_breaks=False,
            ),
        },
        **{
            scope: {
                "passengers": compute_nationwide_log_scale(
                    _load_group_metric_values("passengers", scope),
                    integer_breaks=False,
                ),
                "residents": compute_nationwide_log_scale(
                    _load_group_metric_values("residents", scope),
                    integer_breaks=False,
                ),
                "employees": compute_nationwide_log_scale(
                    _load_group_metric_values("employees", scope),
                    integer_breaks=False,
                ),
                "betweenness": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_betweenness_centrality", scope
                    ),
                    integer_breaks=False,
                ),
                "harmonic": compute_linear_scale(
                    _load_group_metric_values(
                        "regional_harmonic_centrality", scope
                    ),
                ),
                "efficiency_loss": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_efficiency_loss", scope
                    ),
                    integer_breaks=False,
                ),
                "detour_time": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_detour_time_s", scope
                    ),
                    integer_breaks=False,
                ),
                "detour_ratio": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_detour_ratio", scope
                    ),
                    integer_breaks=False,
                ),
                "cutoff_loss": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_cutoff_loss_ratio", scope
                    ),
                    integer_breaks=False,
                ),
                "disconnect": compute_nationwide_log_scale(
                    _load_group_metric_values(
                        "regional_disconnect_ratio", scope
                    ),
                    integer_breaks=False,
                ),
            }
            for scope in ("tokyo", "kinki")
        },
    }
    voronoi_scales = voronoi_scales_by_region["all"]

    group_sites: dict[int, tuple[float, float]] = {}
    group_meta: dict[int, dict[str, Any]] = {}
    group_fallback_coords: dict[int, list[tuple[float, float]]] = {}
    for station in stations:
        gid = int(station["group"])
        group_fallback_coords.setdefault(gid, []).append(
            (float(station["lon"]), float(station["lat"]))
        )
        if gid not in group_meta:
            group_meta[gid] = {
                "group": gid,
                "region": station["region"],
                "passengers": station["passengers"],
                "residents": station["residents"],
                "employees": station["employees"],
                "betweenness": station["group_regional_betweenness"],
                "harmonic": station["group_regional_harmonic"],
                "efficiency_loss": station["group_regional_efficiency_loss"],
                "detour_time": station["group_regional_detour_time_s"],
                "detour_ratio": station["group_regional_detour_ratio"],
                "cutoff_loss": station["group_regional_cutoff_loss_ratio"],
                "disconnect": station["group_regional_disconnect_ratio"],
            }
        if (
            gid not in group_sites
            and station["group_midpoint_lon"] is not None
            and station["group_midpoint_lat"] is not None
        ):
            group_sites[gid] = (
                float(station["group_midpoint_lon"]),
                float(station["group_midpoint_lat"]),
            )
    for gid, coords in group_fallback_coords.items():
        if gid not in group_sites and coords:
            avg_lon = sum(c[0] for c in coords) / len(coords)
            avg_lat = sum(c[1] for c in coords) / len(coords)
            group_sites[gid] = (avg_lon, avg_lat)

    voronoi_by_group = compute_clipped_voronoi_mercator(
        group_sites, radius_m=VORONOI_RADIUS_M, circle_segments=20
    )
    voronoi_groups = [
        {
            "group": gid,
            "region": group_meta[gid]["region"],
            "passengers": group_meta[gid]["passengers"],
            "residents": group_meta[gid]["residents"],
            "employees": group_meta[gid]["employees"],
            "betweenness": group_meta[gid]["betweenness"],
            "harmonic": group_meta[gid]["harmonic"],
            "efficiency_loss": group_meta[gid]["efficiency_loss"],
            "detour_time": group_meta[gid]["detour_time"],
            "detour_ratio": group_meta[gid]["detour_ratio"],
            "cutoff_loss": group_meta[gid]["cutoff_loss"],
            "disconnect": group_meta[gid]["disconnect"],
            "poly": voronoi_by_group[gid],
        }
        for gid in sorted(voronoi_by_group)
    ]

    counts = {
        "lines": len(lines),
        "op_lines": len(op_lines),
        "edges": len(edges_by_id),
        "stations": len(stations),
        "junctions": len(junctions),
    }
    return {
        "bounds": [min(lons), min(lats), max(lons), max(lats)],
        "counts": counts,
        "lines": lines,
        "op_lines": op_lines,
        "edges": list(edges_by_id.values()),
        "stations": stations,
        "junctions": junctions,
        "connections": connections,
        "legacy_connections": legacy_connections,
        "voronoi": {
            "radius_m": VORONOI_RADIUS_M,
            "scales": voronoi_scales,
            "scales_by_region": voronoi_scales_by_region,
            "groups": voronoi_groups,
        },
    }
