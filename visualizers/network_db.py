from __future__ import annotations

import argparse
import json
import webbrowser
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Connection,
    and_,
    bindparam,
    case,
    cast,
    exists,
    func,
    inspect,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.dialects.sqlite import TEXT
from sqlalchemy.orm import aliased

from rail_data.paths import PROJECT_ROOT
from rail_data.schema import (
    REQUIRED_TABLES,
    SCHEMA_VERSION,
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
from shared.console import (
    print_dim,
    print_done,
    print_error,
    print_ok,
    print_section,
    print_task_header,
    print_warn,
)
from shared.db import (
    check_foreign_keys,
    create_sqlite_engine,
    get_user_version,
)
from shared.params import classify_pref_region
from shared.preflight import check_network_visualizer_inputs


@dataclass
class CheckResult:
    level: str
    message: str
    details: list[str] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="驗證 rail_network.sqlite 並輸出可縮放互動的鐵路網路視覺化 HTML。"
    )
    parser.add_argument(
        "database",
        nargs="?",
        type=Path,
        default=PROJECT_ROOT / "rail_network.sqlite",
        help="由 rail_data.build.main 建置之鐵路網路資料庫（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="HTML 輸出路徑（預設：<database>_visualizer.html）",
    )
    parser.add_argument(
        "--line-id",
        action="append",
        type=int,
        help="僅輸出指定的 rail_line.id（可重複指定）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="僅驗證資料庫完整性，不產生 HTML",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="將警告也視為錯誤",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="輸出完成後自動以預設瀏覽器開啟",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="逐項顯示所有驗證結果與警告明細",
    )
    return parser.parse_args()


def table_names(connection: Connection) -> set[str]:
    inspector = inspect(connection)
    return set(inspector.get_table_names()) | set(inspector.get_view_names())


def validate_database(connection: Connection) -> list[CheckResult]:
    results: list[CheckResult] = []
    schema_version = get_user_version(connection)
    if schema_version != SCHEMA_VERSION:
        return [
            CheckResult(
                "ERROR",
                f"資料庫結構版本={schema_version}（最新版本為 {SCHEMA_VERSION}），"
                "請執行 rail_data.build.main 重新建置。",
            )
        ]
    missing = sorted(REQUIRED_TABLES - table_names(connection))
    if missing:
        return [
            CheckResult(
                "ERROR", f"缺少必要資料表：{', '.join(missing)}"
            )
        ]
    inspector = inspect(connection)
    station_columns = {col["name"] for col in inspector.get_columns("station")}
    if "source_id" not in station_columns:
        return [
            CheckResult(
                "ERROR",
                "station 資料表缺少 source_id 欄位，請以最新版建置程式重建。",
            )
        ]
    group_columns = {
        col["name"] for col in inspector.get_columns("station_group")
    }
    if "passengers" not in group_columns:
        return [
            CheckResult(
                "ERROR",
                "station_group 資料表缺少 passengers 欄位，請以最新版建置程式重建。",
            )
        ]

    foreign_keys = check_foreign_keys(connection)
    if foreign_keys:
        results.append(
            CheckResult(
                "ERROR",
                f"外鍵參照完整性錯誤共 {len(foreign_keys)} 筆（首筆：{foreign_keys[0]}）",
            )
        )
    else:
        results.append(CheckResult("OK", "外鍵參照完整性驗證通過"))

    blank_source_ids = int(
        connection.scalar(
            select(func.count())
            .select_from(Station)
            .where(func.trim(Station.source_id) == "")
        )
        or 0
    )
    results.append(
        CheckResult(
            "ERROR" if blank_source_ids else "OK",
            f"station.source_id 空值共 {blank_source_ids} 筆"
            if blank_source_ids
            else "車站原始 source_id 驗證通過",
        )
    )

    invalid_coords = int(
        connection.scalar(
            select(func.count())
            .select_from(NetworkNode)
            .where(
                or_(
                    ~NetworkNode.lon.between(-180.0, 180.0),
                    ~NetworkNode.lat.between(-90.0, 90.0),
                )
            )
        )
        or 0
    )
    results.append(
        CheckResult(
            "ERROR" if invalid_coords else "OK",
            f"節點座標超出合理範圍共 {invalid_coords} 筆"
            if invalid_coords
            else "節點座標範圍驗證通過",
        )
    )

    segment_sum = func.coalesce(func.sum(AtomicSegment.length_m), 0.0)
    edge_dist_subq = (
        select(GraphEdge.id)
        .outerjoin(
            GraphEdgeHasAtomicSegment,
            GraphEdgeHasAtomicSegment.graph_edge_id == GraphEdge.id,
        )
        .outerjoin(
            AtomicSegment,
            AtomicSegment.id == GraphEdgeHasAtomicSegment.atomic_segment_id,
        )
        .where(GraphEdge.edge_kind == "rail")
        .group_by(GraphEdge.id)
        .having(func.abs(GraphEdge.distance_m - segment_sum) > 0.001)
        .subquery()
    )
    edge_distance_errors = int(
        connection.scalar(select(func.count()).select_from(edge_dist_subq)) or 0
    )
    results.append(
        CheckResult(
            "ERROR" if edge_distance_errors else "OK",
            f"graph_edge 距離加總不符共 {edge_distance_errors} 筆"
            if edge_distance_errors
            else "graph_edge 距離加總驗證通過",
        )
    )

    chain_errors = count_chain_errors(connection)
    results.append(
        CheckResult(
            "ERROR" if chain_errors else "OK",
            f"graph_edge 原子線段順序或方向不符共 {chain_errors} 筆"
            if chain_errors
            else "graph_edge 原子線段順序與方向一致",
        )
    )

    expected_conn_distance = (
        StationConnection.from_station_offset_m
        + StationConnection.gap_length_m
        + StationConnection.to_station_offset_m
    )
    connection_distance_errors = int(
        connection.scalar(
            select(func.count())
            .select_from(StationConnection)
            .where(
                func.abs(
                    StationConnection.distance_m - expected_conn_distance
                )
                > 0.001
            )
        )
        or 0
    )
    results.append(
        CheckResult(
            "ERROR" if connection_distance_errors else "OK",
            f"station_connection 距離公式不符共 {connection_distance_errors} 筆"
            if connection_distance_errors
            else "station_connection 距離公式一致",
        )
    )

    connection_path_errors = count_connection_path_errors(connection)
    results.append(
        CheckResult(
            "ERROR" if connection_path_errors else "OK",
            f"station_connection_has_graph_edge 路徑不連續共 {connection_path_errors} 筆"
            if connection_path_errors
            else "station_connection_has_graph_edge 路徑連續性正常",
        )
    )

    if schema_version >= 5:
        forbidden_directions = int(
            connection.scalar(
                select(func.count())
                .select_from(StationConnectionHasGraphEdge)
                .join(
                    GraphEdge,
                    GraphEdge.id == StationConnectionHasGraphEdge.graph_edge_id,
                )
                .where(
                    or_(
                        and_(
                            GraphEdge.direction == "forward",
                            StationConnectionHasGraphEdge.forward == 0,
                        ),
                        and_(
                            GraphEdge.direction == "backward",
                            StationConnectionHasGraphEdge.forward == 1,
                        ),
                    )
                )
            )
            or 0
        )
        results.append(
            CheckResult(
                "ERROR" if forbidden_directions else "OK",
                f"station_connection 違反單向限制共 {forbidden_directions} 筆"
                if forbidden_directions
                else "station_connection 單向限制正常",
            )
        )

        invalid_connection_directions = int(
            connection.scalar(
                select(func.count())
                .select_from(StationConnection)
                .where(StationConnection.direction != "forward")
            )
            or 0
        )
        reverse_conn = aliased(StationConnection, name="reverse")
        missing_reverse_connections = int(
            connection.scalar(
                select(func.count())
                .select_from(StationConnection)
                .where(
                    ~exists(
                        select(literal(1)).where(
                            reverse_conn.from_anchor_id
                            == StationConnection.to_anchor_id,
                            reverse_conn.to_anchor_id
                            == StationConnection.from_anchor_id,
                        )
                    )
                )
            )
            or 0
        )
        directional_errors = invalid_connection_directions + missing_reverse_connections
        results.append(
            CheckResult(
                "ERROR" if directional_errors else "OK",
                "有向 station_connection 不完整："
                f"direction 異常={invalid_connection_directions}、"
                f"缺少反向={missing_reverse_connections}"
                if directional_errors
                else "station_connection 雙向走訪完整",
            )
        )

    reached_nodes = (
        select(
            StationConnection.id.label("connection_id"),
            StationConnectionHasGraphEdge.sequence_no,
            func.max(StationConnectionHasGraphEdge.sequence_no)
            .over(
                partition_by=StationConnectionHasGraphEdge.station_connection_id
            )
            .label("final_sequence_no"),
            case(
                (
                    StationConnectionHasGraphEdge.forward == 1,
                    GraphEdge.to_node_id,
                ),
                else_=GraphEdge.from_node_id,
            ).label("reached_node_id"),
            StationConnection.from_anchor_id,
            StationConnection.to_anchor_id,
        )
        .join(
            StationConnectionHasGraphEdge,
            StationConnectionHasGraphEdge.station_connection_id
            == StationConnection.id,
        )
        .join(
            GraphEdge,
            GraphEdge.id == StationConnectionHasGraphEdge.graph_edge_id,
        )
        .cte("reached_nodes")
    )
    internal_station_rows = connection.execute(
        select(
            reached_nodes.c.connection_id,
            reached_nodes.c.reached_node_id,
            StationAnchor.id,
        )
        .join(
            StationAnchor,
            StationAnchor.node_id == reached_nodes.c.reached_node_id,
        )
        .where(
            reached_nodes.c.sequence_no < reached_nodes.c.final_sequence_no,
            StationAnchor.id.not_in(
                (reached_nodes.c.from_anchor_id, reached_nodes.c.to_anchor_id)
            ),
        )
        .order_by(reached_nodes.c.connection_id, reached_nodes.c.sequence_no)
    ).all()
    results.append(
        CheckResult(
            "ERROR" if internal_station_rows else "OK",
            f"station_connection 異常穿越中途車站共 {len(internal_station_rows)} 筆"
            if internal_station_rows
            else "station_connection 未穿越中途車站檢查正常",
            [
                f"connection_id={row[0]}, node_id={row[1]}, anchor_id={row[2]}"
                for row in internal_station_rows[:20]
            ],
        )
    )

    anchor_component = aliased(StationComponent, name="anchor_component")
    component_summary = func.group_concat(
        cast(StationComponent.id, TEXT)
        .concat(":")
        .concat(StationComponent.anchor_status),
        ", ",
    )
    missing_anchor_rows = connection.execute(
        select(
            Station.id,
            Station.source_id,
            Station.station_code,
            Station.name,
            StationGroup.group_code,
            StationGroup.display_name,
            RailLine.id,
            RailLine.name,
            RailLine.operator_name,
            Station.geometry_status,
            component_summary,
        )
        .join(StationGroup, StationGroup.id == Station.group_id)
        .join(RailLine, RailLine.id == Station.line_id)
        .outerjoin(StationComponent, StationComponent.station_id == Station.id)
        .where(
            ~exists(
                select(literal(1))
                .select_from(anchor_component)
                .join(
                    StationAnchor,
                    StationAnchor.station_component_id == anchor_component.id,
                )
                .where(anchor_component.station_id == Station.id)
            )
        )
        .group_by(Station.id)
        .order_by(Station.id)
    ).all()
    missing_anchor_details = [
        (
            f"station_id={row[0]}, source_id={row[1]}, station_code={row[2]}, "
            f"station={row[3]}, group={row[5]} ({row[4]}), "
            f"line_id={row[6]}, line={row[7]}, operator={row[8]}, "
            f"geometry_status={row[9]}, components={row[10] or '-'}"
        )
        for row in missing_anchor_rows
    ]
    missing_anchors = len(missing_anchor_rows)
    results.append(
        CheckResult(
            "WARN" if missing_anchors else "OK",
            f"尚未配對車站錨點之車站共 {missing_anchors} 筆"
            if missing_anchors
            else "全車站錨點配對驗證通過",
            missing_anchor_details,
        )
    )

    segment_endpoints = union_all(
        select(AtomicSegment.from_node_id.label("node_id")),
        select(AtomicSegment.to_node_id.label("node_id")),
    ).subquery()
    degree = (
        select(
            segment_endpoints.c.node_id,
            func.count().label("degree"),
        )
        .group_by(segment_endpoints.c.node_id)
        .cte("degree")
    )
    topology_errors = int(
        connection.scalar(
            select(func.count())
            .select_from(NetworkNode)
            .join(degree, degree.c.node_id == NetworkNode.id)
            .where(
                or_(
                    and_(
                        NetworkNode.topology_type == "junction",
                        degree.c.degree < 3,
                    ),
                    and_(
                        NetworkNode.topology_type != "junction",
                        degree.c.degree >= 3,
                    ),
                )
            )
        )
        or 0
    )
    results.append(
        CheckResult(
            "WARN" if topology_errors else "OK",
            f"分支節點分類與度數不符共 {topology_errors} 筆"
            if topology_errors
            else "分支節點分類與度數驗證通過",
        )
    )

    blank_group_names = int(
        connection.scalar(
            select(func.count())
            .select_from(StationGroup)
            .where(func.trim(StationGroup.display_name) == "")
        )
        or 0
    )
    results.append(
        CheckResult(
            "WARN" if blank_group_names else "OK",
            f"顯示名稱為空之車站組共 {blank_group_names} 筆"
            if blank_group_names
            else "車站組顯示名稱驗證通過",
        )
    )

    invalid_passenger_groups = int(
        connection.scalar(
            select(func.count())
            .select_from(StationGroup)
            .where(StationGroup.passengers < 0)
        )
        or 0
    )
    available_passenger_groups, missing_passenger_groups = connection.execute(
        select(
            func.count(StationGroup.passengers),
            func.count() - func.count(StationGroup.passengers),
        ).select_from(StationGroup)
    ).one()
    results.append(
        CheckResult(
            "ERROR" if invalid_passenger_groups else "OK",
            f"station_group.passengers 出現負數共 {invalid_passenger_groups} 筆"
            if invalid_passenger_groups
            else (
                "2024 年進出站人次："
                f"可用 {available_passenger_groups:,} 組｜"
                f"缺值 {missing_passenger_groups:,} 組"
            ),
        )
    )

    op_line_count = int(
        connection.scalar(select(func.count()).select_from(OperationalLine))
        or 0
    )
    op_stop_count = int(
        connection.scalar(select(func.count()).select_from(OperationalLineStop))
        or 0
    )
    op_edge_count = int(
        connection.scalar(select(func.count()).select_from(OperationalEdge))
        or 0
    )
    region_group_counts = {
        reg: int(cnt)
        for reg, cnt in connection.execute(
            select(StationGroup.region, func.count())
            .where(StationGroup.region.is_not(None))
            .group_by(StationGroup.region)
        ).all()
    }
    region_line_stop_counts: dict[str, dict[int, int]] = {"tokyo": {}, "kinki": {}}
    for op_line_id, pref_code in connection.execute(
        select(
            OperationalLineStop.operational_line_id,
            OperationalLineStop.pref_code,
        )
    ):
        reg = classify_pref_region(pref_code)
        if reg in region_line_stop_counts:
            olid = int(op_line_id)
            region_line_stop_counts[reg][olid] = (
                region_line_stop_counts[reg].get(olid, 0) + 1
            )
    region_line_counts: dict[str, set[int]] = {
        reg: {olid for olid, cnt in counts.items() if cnt >= 2}
        for reg, counts in region_line_stop_counts.items()
    }
    results.append(
        CheckResult(
            "ERROR"
            if (op_line_count == 0 or op_stop_count == 0 or op_edge_count == 0)
            else "OK",
            (
                f"運行系統網路驗證通過：{op_line_count:,} 條運行系統｜"
                f"{op_stop_count:,} 個停靠站｜{op_edge_count:,} 條運行邊"
                f"（區域車站組：東京圈={region_group_counts.get('tokyo', 0):,}組/{len(region_line_counts['tokyo'])}系統，"
                f"近畿圈={region_group_counts.get('kinki', 0):,}組/{len(region_line_counts['kinki'])}系統）"
            ),
        )
    )

    return results


def count_chain_errors(connection: Connection) -> int:
    errors = 0
    edge_rows = connection.execute(
        select(
            GraphEdge.id,
            GraphEdge.from_node_id,
            GraphEdge.to_node_id,
        ).where(GraphEdge.edge_kind == "rail")
    ).all()
    seg_stmt = (
        select(
            GraphEdgeHasAtomicSegment.sequence_no,
            GraphEdgeHasAtomicSegment.forward,
            AtomicSegment.from_node_id,
            AtomicSegment.to_node_id,
        )
        .join(
            AtomicSegment,
            AtomicSegment.id == GraphEdgeHasAtomicSegment.atomic_segment_id,
        )
        .where(GraphEdgeHasAtomicSegment.graph_edge_id == bindparam("edge_id"))
        .order_by(GraphEdgeHasAtomicSegment.sequence_no)
    )
    for edge_id, expected_start, expected_end in edge_rows:
        rows = connection.execute(seg_stmt, {"edge_id": edge_id}).all()
        if not rows:
            errors += 1
            continue
        current = expected_start
        valid = True
        for expected_sequence, (sequence_no, forward, from_node, to_node) in enumerate(
            rows
        ):
            if sequence_no != expected_sequence:
                valid = False
                break
            start, end = (from_node, to_node) if forward else (to_node, from_node)
            if start != current:
                valid = False
                break
            current = end
        if not valid or current != expected_end:
            errors += 1
    return errors


def count_connection_path_errors(connection: Connection) -> int:
    errors = 0
    from_anchor = aliased(StationAnchor, name="from_anchor")
    to_anchor = aliased(StationAnchor, name="to_anchor")
    connection_rows = connection.execute(
        select(
            StationConnection.id,
            from_anchor.node_id,
            to_anchor.node_id,
        )
        .join(from_anchor, from_anchor.id == StationConnection.from_anchor_id)
        .join(to_anchor, to_anchor.id == StationConnection.to_anchor_id)
    ).all()
    edge_stmt = (
        select(
            StationConnectionHasGraphEdge.sequence_no,
            StationConnectionHasGraphEdge.forward,
            GraphEdge.from_node_id,
            GraphEdge.to_node_id,
        )
        .join(
            GraphEdge,
            GraphEdge.id == StationConnectionHasGraphEdge.graph_edge_id,
        )
        .where(
            StationConnectionHasGraphEdge.station_connection_id
            == bindparam("connection_id")
        )
        .order_by(StationConnectionHasGraphEdge.sequence_no)
    )
    for connection_id, expected_start, expected_end in connection_rows:
        rows = connection.execute(
            edge_stmt, {"connection_id": connection_id}
        ).all()
        current = expected_start
        valid = bool(rows)
        for expected_sequence, (sequence_no, forward, from_node, to_node) in enumerate(
            rows
        ):
            start, end = (from_node, to_node) if forward else (to_node, from_node)
            if sequence_no != expected_sequence or start != current:
                valid = False
                break
            current = end
        if not valid or current != expected_end:
            errors += 1
    return errors


def load_visual_data(
    connection: Connection, line_ids: list[int] | None
) -> dict[str, Any]:
    from collections import defaultdict, deque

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
            "group_regional_disconnect_ratio": None
            if row[20] is None
            else round(float(row[20]), 6),
            "line": row[21],
            "line_name": row[22],
            "topology": row[23],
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
    }


HTML_TEMPLATE = r"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>鉄道ネットワーク検証</title>
<style>
:root {
  color-scheme: light dark;
  --background: #f7f5f0;
  --foreground: #17212b;
  --muted: rgba(23, 33, 43, .65);
  --surface: rgba(247, 245, 240, .90);
  --border: rgba(23, 33, 43, .22);
  --rail: #687784;
  --station: #d54838;
  --station-muted: #8a939e;
  --junction: #166e7a;
  --selected: #e69121;
  --grid: rgba(23, 33, 43, .08);
  --route-1: #d53f55;
  --route-2: #2673c7;
  --route-3: #16855a;
  --route-4: #8454bd;
  --route-5: #c56d0a;
  --route-6: #008591;
}
@media (prefers-color-scheme: dark) {
  :root {
    --background: #11171d;
    --foreground: #e8edf1;
    --muted: rgba(232, 237, 241, .68);
    --surface: rgba(17, 23, 29, .90);
    --border: rgba(232, 237, 241, .20);
    --rail: #8495a3;
    --station: #ff7666;
    --station-muted: #7c8591;
    --junction: #62c4d0;
    --selected: #ffc56b;
    --grid: rgba(232, 237, 241, .07);
    --route-1: #ff7184;
    --route-2: #69a9f4;
    --route-3: #4fd39a;
    --route-4: #bd8df1;
    --route-5: #ffae52;
    --route-6: #53c9d2;
  }
}
* { box-sizing: border-box; }
html, body { width: 100%; height: 100%; margin: 0; overflow: hidden; }
body {
  background: var(--background);
  color: var(--foreground);
  font: 14px/1.5 "Hiragino Sans", "Hiragino Kaku Gothic ProN",
    -apple-system, BlinkMacSystemFont, "Yu Gothic", YuGothic,
    "Noto Sans JP", "Noto Sans CJK JP", sans-serif;
}
canvas { display: block; width: 100%; height: 100%; touch-action: none; cursor: grab; }
canvas.dragging { cursor: grabbing; }
.hud {
  position: absolute;
  top: 12px;
  left: 12px;
  max-width: min(380px, calc(100% - 24px));
  padding: 9px 11px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  backdrop-filter: blur(8px);
  pointer-events: none;
}
.hud p { margin: 0; }
.hud p + p { margin-top: 4px; }
.muted { color: var(--muted); }
.legend { display: flex; flex-wrap: wrap; gap: 5px 13px; margin-top: 7px; }
.legend span { display: inline-flex; align-items: center; gap: 5px; }
.dot { width: 9px; height: 9px; border-radius: 50%; }
.station-dot { background: var(--station); }
.junction-dot { border: 2px solid var(--junction); background: var(--background); }
.line-dot { width: 14px; height: 2px; background: var(--rail); }
.detail {
  position: absolute;
  right: 12px;
  bottom: 12px;
  max-width: min(440px, calc(100% - 24px));
  min-height: 38px;
  padding: 9px 11px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  backdrop-filter: blur(8px);
  pointer-events: none;
  white-space: pre-wrap;
}
.detail.route-detail {
  width: min(440px, calc(100% - 24px));
  max-height: min(66vh, 620px);
  overflow-y: auto;
  white-space: normal;
}
.route-detail-heading { font-weight: 600; }
.route-detail-summary { margin-top: 2px; color: var(--muted); }
.route-entry {
  margin-top: 9px;
  padding: 8px 9px;
  border: 1px solid var(--border);
  border-left: 4px solid var(--route-color);
  border-radius: 6px;
  background: color-mix(in srgb, var(--surface) 92%, var(--route-color));
}
.route-entry-title { display: flex; align-items: center; gap: 7px; font-weight: 600; }
.route-swatch { width: 12px; height: 4px; border-radius: 3px; background: var(--route-color); }
.route-entry dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 8px; margin: 5px 0 0; }
.route-entry dt { color: var(--muted); }
.route-entry dd { margin: 0; overflow-wrap: anywhere; }
.route-color-1 { --route-color: var(--route-1); }
.route-color-2 { --route-color: var(--route-2); }
.route-color-3 { --route-color: var(--route-3); }
.route-color-4 { --route-color: var(--route-4); }
.route-color-5 { --route-color: var(--route-5); }
.route-color-6 { --route-color: var(--route-6); }
.top-controls {
  position: absolute;
  right: 12px;
  top: 12px;
  display: grid;
  justify-items: end;
  gap: 8px;
  z-index: 20;
}
.top-center-bars {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 10px;
  z-index: 20;
}
.region-bar {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  backdrop-filter: blur(8px);
}
.region-tab {
  border: none;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  padding: 6px 14px;
  font: inherit;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}
.region-tab:hover {
  color: var(--foreground);
  background: color-mix(in srgb, var(--foreground) 8%, transparent);
}
.region-tab.active {
  background: var(--selected);
  color: #11171d;
}
.region-tab:focus-visible {
  outline: 2px solid var(--selected);
  outline-offset: 2px;
}
.mode-slider {
  position: relative;
  display: inline-grid;
  grid-template-columns: 1fr 1fr;
  align-items: center;
  padding: 4px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 999px;
  backdrop-filter: blur(8px);
}
.mode-slider-thumb {
  position: absolute;
  top: 4px;
  bottom: 4px;
  left: 4px;
  width: calc(50% - 4px);
  border-radius: 999px;
  background: var(--selected);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.16);
  transition: transform 0.22s cubic-bezier(0.22, 1, 0.36, 1);
  pointer-events: none;
}
.mode-slider[data-mode="route"] .mode-slider-thumb {
  transform: translateX(100%);
}
.mode-option {
  position: relative;
  z-index: 1;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  padding: 6px 14px;
  font: inherit;
  font-weight: 600;
  white-space: nowrap;
  text-align: center;
  cursor: pointer;
  transition: color 0.18s ease;
}
.mode-option:hover:not(.active) {
  color: var(--foreground);
}
.mode-option.active {
  color: #11171d;
}
.mode-option:focus-visible {
  outline: 2px solid var(--selected);
  outline-offset: 2px;
}
.reset {
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  color: var(--foreground);
  padding: 7px 10px;
  font: inherit;
  backdrop-filter: blur(8px);
  cursor: pointer;
}
.reset:focus-visible { outline: 2px solid var(--selected); outline-offset: 2px; }
@media (max-width: 780px) {
  .top-center-bars {
    top: auto;
    bottom: 58px;
    max-width: calc(100% - 24px);
    flex-wrap: wrap;
    justify-content: center;
    gap: 6px;
  }
}
@media (max-width: 520px) {
  .hud { right: 12px; top: 56px; max-width: none; }
  .top-controls { left: 12px; justify-items: end; }
  .detail { left: 12px; bottom: 12px; max-width: none; }
  .detail.route-detail { width: auto; max-height: 50vh; }
}
.locked-card {
  position: absolute;
  right: 12px;
  bottom: 12px;
  width: min(440px, calc(100% - 24px));
  max-height: min(68vh, 600px);
  overflow-y: auto;
  padding: 12px 14px;
  background: var(--surface);
  border: 2px solid #10b981;
  border-radius: 8px;
  backdrop-filter: blur(8px);
  box-shadow: 0 4px 16px rgba(0,0,0,0.18);
  font-size: 13px;
  line-height: 1.5;
  z-index: 50;
}
</style>
</head>
<body>
<canvas id="map" role="img" aria-label="N02鉄道ネットワーク。塗りつぶし点は駅、中抜き点は分岐、線は接続、ラベルは測地距離を示します。"></canvas>
<section class="hud" aria-live="polite">
  <p id="counts"></p>
  <p class="muted">ドラッグで移動、ホイールまたはトラックパッドの2本指操作で拡大・縮小。駅にカーソルを合わせると同じグループを強調表示します。</p>
  <div class="legend" aria-label="凡例">
    <span><i class="dot station-dot"></i>駅</span>
    <span><i class="dot junction-dot"></i>分岐</span>
    <span><i class="dot line-dot"></i>接続</span>
  </div>
</section>
<div class="top-center-bars">
  <nav class="region-bar" id="region-bar" role="tablist" aria-label="表示地域選択">
    <button type="button" class="region-tab" data-region="legacy" role="tab" aria-selected="false">旧版全体</button>
    <button type="button" class="region-tab active" data-region="all" role="tab" aria-selected="true">全体</button>
    <button type="button" class="region-tab" data-region="tokyo" role="tab" aria-selected="false">首都圏</button>
    <button type="button" class="region-tab" data-region="kinki" role="tab" aria-selected="false">近畿圏</button>
  </nav>
  <div class="mode-slider" id="mode-slider" role="radiogroup" aria-label="表示モード選択" data-mode="station">
    <span class="mode-slider-thumb" aria-hidden="true"></span>
    <button type="button" class="mode-option active" data-mode="station" role="radio" aria-checked="true">駅・接続モード</button>
    <button type="button" class="mode-option" data-mode="route" role="radio" aria-checked="false">路線モード</button>
  </div>
</div>
<div class="top-controls">
  <button class="reset" id="reset" type="button">全体を表示</button>
</div>
<aside class="detail" id="detail" aria-live="polite">ノードまたは接続にカーソルを合わせるか、クリックすると詳細を表示します。</aside>
<div class="locked-card" id="locked-card" style="display:none;"></div>
<script id="network-data" type="application/json">__NETWORK_DATA__</script>
<script>
(() => {
  "use strict";
  const data = JSON.parse(document.getElementById("network-data").textContent);
  const canvas = document.getElementById("map");
  const ctx = canvas.getContext("2d");
  const detail = document.getElementById("detail");
  const counts = document.getElementById("counts");
  const resetButton = document.getElementById("reset");
  const modeSlider = document.getElementById("mode-slider");
  const modeOptions = Array.from(modeSlider.querySelectorAll(".mode-option"));
  const regionBar = document.getElementById("region-bar");
  const regionTabs = Array.from(regionBar.querySelectorAll(".region-tab"));
  const styles = () => getComputedStyle(document.documentElement);
  const tau = Math.PI * 2;
  const maxMercatorLat = 85.05112878;
  const edgeHitRadius = 12;
  const coincidentEdgeTolerance = 0.75;
  const parallelDirectionThreshold = Math.cos(15 * Math.PI / 180);
  const coordOverlapTolerance = 1e-7;
  const worldOverlapTolerance = 1e-10;
  const worldOverlapParallelThreshold = Math.cos(5 * Math.PI / 180);
  const pointers = new Map();
  let dpr = 1;
  let width = 1;
  let height = 1;
  let fitScale = 1;
  let view = { scale: 1, tx: 0, ty: 0 };
  let dragOrigin = null;
  let pinchOrigin = null;
  let hovered = null;
  let selected = null;
  let routeMode = false;
  let currentRegion = "all";
  let framePending = false;

  const lineById = new Map(data.lines.map(line => [line.id, line]));
  const opLineById = new Map((data.op_lines || []).map(op => [op.id, op]));
  const edgeById = new Map(data.edges.map(edge => [edge.id, edge]));
  const edgesByLine = new Map();
  const edgesByOpLine = new Map();
  const stationNodes = new Set(data.stations.map(station => station.node));
  const stationsByGroup = new Map();

  let activeEdges = [];
  let activeEdgeSet = new Set();
  let activeStations = [];
  let activeJunctions = [];
  let activeBounds = data.bounds.slice();

  data.edges.forEach(edge => {
    edge.world = edge.points.map(point => project(point[0], point[1]));
    const xs = edge.world.map(point => point[0]);
    const ys = edge.world.map(point => point[1]);
    edge.box = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    const lineEdges = edgesByLine.get(edge.line) || [];
    lineEdges.push(edge);
    edgesByLine.set(edge.line, lineEdges);
    for (const opLineId of edge.op_lines || []) {
      const opEdges = edgesByOpLine.get(opLineId) || [];
      opEdges.push(edge);
      edgesByOpLine.set(opLineId, opEdges);
    }
  });
  data.stations.forEach(station => {
    station.world = project(station.lon, station.lat);
    station.groupMidpointWorld = (
      station.group_midpoint_lon !== null && station.group_midpoint_lon !== undefined
      && station.group_midpoint_lat !== null && station.group_midpoint_lat !== undefined
    ) ? project(station.group_midpoint_lon, station.group_midpoint_lat) : null;
  });
  data.junctions = data.junctions.filter(junction => !stationNodes.has(junction.node));
  data.junctions.forEach(junction => { junction.world = project(junction.lon, junction.lat); });

  function isLegacyMode(region = currentRegion) {
    return region === "legacy";
  }

  function regionLabel(region) {
    if (region === "legacy") return "旧版全体（N02）";
    if (region === "tokyo") return "首都圈";
    if (region === "kinki") return "近畿圏";
    if (region === "all") return "全体";
    return "その他";
  }

  function isEdgeDashed(edge, region = currentRegion) {
    if (isLegacyMode(region)) return false;
    if (region === "all") return !(edge.op_lines && edge.op_lines.length);
    return (edge.dashed_regions || []).includes(region);
  }

  function applyRegionFilter(region) {
    currentRegion = region;
    for (const tab of regionTabs) {
      const isSelected = tab.dataset.region === region;
      tab.classList.toggle("active", isSelected);
      tab.setAttribute("aria-selected", isSelected ? "true" : "false");
    }

    const legacy = isLegacyMode(region);

    if (region === "all" || legacy) {
      activeEdges = data.edges;
      activeStations = data.stations;
      activeJunctions = data.junctions;
    } else {
      activeEdges = data.edges.filter(edge => (edge.regions || []).includes(region));
      activeStations = data.stations.filter(station => (station.regions || []).includes(region));
      activeJunctions = data.junctions.filter(junction => (junction.regions || []).includes(region));
    }
    activeEdgeSet = new Set(activeEdges.map(edge => edge.id));

    stationsByGroup.clear();
    for (const station of activeStations) {
      const members = stationsByGroup.get(station.group) || [];
      members.push(station);
      stationsByGroup.set(station.group, members);
    }

    const solidEdgesForBounds = (region === "all" || legacy)
      ? activeEdges
      : activeEdges.filter(edge => !isEdgeDashed(edge, region));
    const boundsEdges = solidEdgesForBounds.length ? solidEdgesForBounds : activeEdges;
    let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
    for (const edge of boundsEdges) {
      for (const pt of edge.points) {
        if (pt[0] < minLon) minLon = pt[0];
        if (pt[1] < minLat) minLat = pt[1];
        if (pt[0] > maxLon) maxLon = pt[0];
        if (pt[1] > maxLat) maxLat = pt[1];
      }
    }
    activeBounds = Number.isFinite(minLon) ? [minLon, minLat, maxLon, maxLat] : data.bounds.slice();

    if (legacy) {
      counts.textContent = `【${regionLabel(region)}】${data.counts.lines.toLocaleString()} 路線・` +
        `${activeStations.length.toLocaleString()} 駅・` +
        `${activeJunctions.length.toLocaleString()} 分岐・` +
        `${activeEdges.length.toLocaleString()} 接続`;
      return;
    }

    const opLineCount = region === "all"
      ? (data.op_lines || []).length
      : (data.op_lines || []).filter(op => (op.regions || []).includes(region)).length;
    const n02LineCount = region === "all"
      ? data.lines.length
      : new Set(activeEdges.map(edge => edge.line)).size;

    counts.textContent = `【${regionLabel(region)}】運営路線 ${opLineCount.toLocaleString()}（N02: ${n02LineCount.toLocaleString()}）・` +
      `${activeStations.length.toLocaleString()} 駅・` +
      `${activeJunctions.length.toLocaleString()} 分岐・` +
      `${activeEdges.length.toLocaleString()} 接続`;
  }

  function project(lon, lat) {
    const safeLat = Math.max(-maxMercatorLat, Math.min(maxMercatorLat, lat));
    const x = (lon + 180) / 360;
    const radians = safeLat * Math.PI / 180;
    const y = (1 - Math.log(Math.tan(radians) + 1 / Math.cos(radians)) / Math.PI) / 2;
    return [x, y];
  }

  function screen(point) {
    return [point[0] * view.scale + view.tx, point[1] * view.scale + view.ty];
  }

  function resetView() {
    const min = project(activeBounds[0], activeBounds[3]);
    const max = project(activeBounds[2], activeBounds[1]);
    const spanX = Math.max(1e-9, max[0] - min[0]);
    const spanY = Math.max(1e-9, max[1] - min[1]);
    const padding = Math.min(54, Math.max(18, Math.min(width, height) * 0.06));
    fitScale = Math.min((width - padding * 2) / spanX, (height - padding * 2) / spanY);
    view.scale = fitScale;
    view.tx = (width - (min[0] + max[0]) * fitScale) / 2;
    view.ty = (height - (min[1] + max[1]) * fitScale) / 2;
    hovered = null;
    selected = null;
    updateDetail();
    requestDraw();
  }

  function resize() {
    const rect = canvas.getBoundingClientRect();
    const oldWidth = width;
    const oldHeight = height;
    dpr = Math.min(2, window.devicePixelRatio || 1);
    width = Math.max(1, rect.width);
    height = Math.max(1, rect.height);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    if (oldWidth === 1 && oldHeight === 1) {
      resetView();
    } else {
      view.tx += (width - oldWidth) / 2;
      view.ty += (height - oldHeight) / 2;
      requestDraw();
    }
  }

  function requestDraw() {
    if (framePending) return;
    framePending = true;
    requestAnimationFrame(() => {
      framePending = false;
      draw();
    });
  }

  function draw() {
    const css = styles();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    drawGrid(css);
    drawEdges(css);
    drawJunctions(css);
    drawStations(css);
    drawLockedOverlay(css);
    drawLabels(css);
  }

  function drawGrid(css) {
    const zoom = view.scale / fitScale;
    if (zoom < 1.4) return;
    const step = zoom > 18 ? 0.1 : zoom > 5 ? 0.5 : 1;
    ctx.strokeStyle = css.getPropertyValue("--grid");
    ctx.lineWidth = 1;
    const west = unprojectX((0 - view.tx) / view.scale);
    const east = unprojectX((width - view.tx) / view.scale);
    const north = unprojectY((0 - view.ty) / view.scale);
    const south = unprojectY((height - view.ty) / view.scale);
    ctx.beginPath();
    for (let lon = Math.ceil(west / step) * step; lon <= east; lon += step) {
      const x = screen(project(lon, 0))[0];
      ctx.moveTo(x, 0); ctx.lineTo(x, height);
    }
    for (let lat = Math.ceil(south / step) * step; lat <= north; lat += step) {
      const y = screen(project(0, lat))[1];
      ctx.moveTo(0, y); ctx.lineTo(width, y);
    }
    ctx.stroke();
  }

  function unprojectX(x) { return x * 360 - 180; }
  function unprojectY(y) {
    return Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;
  }

  function visibleBox(box, margin = 8) {
    const a = screen([box[0], box[1]]);
    const b = screen([box[2], box[3]]);
    return Math.max(a[0], b[0]) >= -margin && Math.min(a[0], b[0]) <= width + margin &&
      Math.max(a[1], b[1]) >= -margin && Math.min(a[1], b[1]) <= height + margin;
  }

  function drawEdges(css) {
    const rail = css.getPropertyValue("--rail");
    const selectedColor = css.getPropertyValue("--selected");
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    function strokeEdge(edge, color, lineWidth, dashed = false) {
      if (!visibleBox(edge.box)) return;
      ctx.save();
      ctx.setLineDash(dashed ? [6, 5] : []);
      ctx.strokeStyle = color;
      ctx.lineWidth = lineWidth;
      ctx.beginPath();
      edge.world.forEach((point, index) => {
        const [x, y] = screen(point);
        if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    }

    const dashedEdges = [];
    const solidEdges = [];
    for (const edge of activeEdges) {
      if (isEdgeDashed(edge)) dashedEdges.push(edge);
      else solidEdges.push(edge);
    }
    for (const edge of dashedEdges) {
      const active = !routeMode && isActive("edge", edge.id);
      strokeEdge(edge, active ? selectedColor : rail, active ? 3.2 : 1.25, true);
    }
    for (const edge of solidEdges) {
      const active = !routeMode && isActive("edge", edge.id);
      strokeEdge(edge, active ? selectedColor : rail, active ? 3.2 : 1.25, false);
    }

    if (!routeMode) return;
    const match = routeMatch(hovered || selected);
    if (isLegacyMode()) {
      match.lineIds.forEach((lineId, index) => {
        const widthOffset = (match.lineIds.length - index - 1) * 1.45;
        const color = css.getPropertyValue(`--route-${index % 6 + 1}`);
        for (const edge of edgesByLine.get(lineId) || []) {
          if (activeEdgeSet.has(edge.id)) strokeEdge(edge, color, 3.4 + widthOffset, false);
        }
      });
      return;
    }
    match.opLineIds.forEach((opLineId, index) => {
      const widthOffset = (match.opLineIds.length - index - 1) * 1.45;
      const color = css.getPropertyValue(`--route-${index % 6 + 1}`);
      const lineActiveEdges = (edgesByOpLine.get(opLineId) || []).filter(edge => activeEdgeSet.has(edge.id));
      for (const edge of lineActiveEdges) {
        if (isEdgeDashed(edge)) strokeEdge(edge, color, 3.4 + widthOffset, true);
      }
      for (const edge of lineActiveEdges) {
        if (!isEdgeDashed(edge)) strokeEdge(edge, color, 3.4 + widthOffset, false);
      }
    });
  }

  function routeMatch(feature) {
    const edges = [];
    const stations = [];
    if (feature && feature.type === "edge") {
      edges.push(...(feature.items || [feature.item]));
    } else if (feature && feature.type === "station") {
      stations.push(...(feature.items || [feature.item]));
      for (const station of stations) {
        for (const edgeId of station.graph_edges || []) {
          const edge = edgeById.get(edgeId);
          if (edge && activeEdgeSet.has(edge.id)) edges.push(edge);
        }
      }
    }
    const uniqueEdges = [...new Map(edges.map(edge => [edge.id, edge])).values()];
    const opLineIds = [];
    const seenOpLineIds = new Set();
    const pushOpLine = (opLineId) => {
      if (seenOpLineIds.has(opLineId)) return;
      const opLine = opLineById.get(opLineId);
      if (!opLine) return;
      seenOpLineIds.add(opLineId);
      opLineIds.push(opLineId);
    };

    if (feature && feature.type === "station") {
      for (const station of stations) {
        for (const opLineId of station.op_lines || []) {
          pushOpLine(opLineId);
        }
      }
      if (opLineIds.length === 0) {
        for (const edge of uniqueEdges) {
          for (const opLineId of edge.op_lines || []) {
            pushOpLine(opLineId);
          }
        }
      }
    } else {
      for (const edge of uniqueEdges) {
        for (const opLineId of edge.op_lines || []) {
          pushOpLine(opLineId);
        }
      }
    }

    const lineIds = [];
    const seenLineIds = new Set();
    for (const edge of uniqueEdges) {
      if (!seenLineIds.has(edge.line)) {
        seenLineIds.add(edge.line);
        lineIds.push(edge.line);
      }
    }
    for (const station of stations) {
      if (!seenLineIds.has(station.line)) {
        seenLineIds.add(station.line);
        lineIds.push(station.line);
      }
    }
    return { edges: uniqueEdges, stations, opLineIds, lineIds };
  }

  function drawJunctions(css) {
    const nodeScale = routeNodeScale();
    const junctionColor = css.getPropertyValue("--junction");
    const mutedColor = css.getPropertyValue("--station-muted");
    ctx.fillStyle = css.getPropertyValue("--background");
    ctx.lineWidth = routeMode
      ? Math.max(0.15, Math.min(1.7, 0.45 * nodeScale))
      : 1.7;
    for (const junction of activeJunctions) {
      const [x, y] = screen(junction.world);
      if (x < -9 || x > width + 9 || y < -9 || y > height + 9) continue;
      const active = isActive("junction", junction.node);
      const isMuted = isLegacyMode()
        ? false
        : (currentRegion === "all"
            ? !junction.has_op_line
            : (junction.dashed_regions || []).includes(currentRegion));
      const radius = routeMode
        ? Math.min(active ? 5 : 3.4, (active ? 1.4 : 1) * nodeScale)
        : active ? 5 : 3.4;
      ctx.strokeStyle = isMuted ? mutedColor : junctionColor;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, tau);
      ctx.fill();
      ctx.stroke();
    }
  }

  function drawStations(css) {
    const stationColor = css.getPropertyValue("--station");
    const stationMutedColor = css.getPropertyValue("--station-muted");
    const junctionColor = css.getPropertyValue("--junction");
    const selectedColor = css.getPropertyValue("--selected");
    const activeGroup = activeStationGroup();
    const nodeScale = routeNodeScale();
    for (const station of activeStations) {
      const [x, y] = screen(station.world);
      if (x < -9 || x > width + 9 || y < -9 || y > height + 9) continue;
      const inRegion = isLegacyMode()
        ? true
        : (currentRegion === "all"
            ? Boolean(station.op_lines && station.op_lines.length)
            : station.region === currentRegion);
      const active = routeMode
        ? isActive("station", station.station)
        : activeGroup !== null && station.group === activeGroup;
      ctx.beginPath();
      ctx.arc(x, y, (routeMode ? Math.min(3.1, 0.8 * nodeScale) : 3.1), 0, tau);
      ctx.fillStyle = active ? selectedColor : (inRegion ? stationColor : stationMutedColor);
      ctx.fill();
      if (station.topology === "junction") {
        ctx.strokeStyle = inRegion ? junctionColor : stationMutedColor;
        ctx.lineWidth = routeMode
          ? Math.max(0.15, Math.min(1.5, 0.35 * nodeScale))
          : 1.5;
        ctx.stroke();
      }
    }
    syncMidpointBlink();
    const activeGroupStation = activeStationGroupStation();
    if (activeGroupStation && activeGroupStation.groupMidpointWorld) {
      const [mx, my] = screen(activeGroupStation.groupMidpointWorld);
      if (mx >= -9 && mx <= width + 9 && my >= -9 && my <= height + 9) {
        const blinkAlpha = 0.2 + 0.8 * (0.5 + 0.5 * Math.sin(performance.now() / 180));
        ctx.save();
        ctx.globalAlpha = blinkAlpha;
        ctx.beginPath();
        ctx.arc(mx, my, 3.1, 0, tau);
        ctx.fillStyle = "#f59e0b";
        ctx.fill();
        ctx.lineWidth = 1.2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
        ctx.restore();
      }
    }
  }

  function drawLabels(css) {
    const zoom = view.scale / fitScale;
    const activeGroup = activeStationGroup();
    const showAllStations = zoom >= 2.2;
    if (!showAllStations && activeGroup === null) return;
    const occupied = [];
    ctx.font = '12px "Hiragino Sans", "Hiragino Kaku Gothic ProN", -apple-system, BlinkMacSystemFont, "Yu Gothic", YuGothic, sans-serif';
    ctx.textBaseline = "middle";
    ctx.fillStyle = css.getPropertyValue("--foreground");
    ctx.strokeStyle = css.getPropertyValue("--background");
    ctx.lineWidth = 3.5;
    ctx.lineJoin = "round";

    function drawStationLabel(station) {
      const [x, y] = screen(station.world);
      if (x < 0 || x > width || y < 0 || y > height) return;
      const label = station.group_name;
      const textWidth = ctx.measureText(label).width;
      const box = [x + 6, y - 8, x + 10 + textWidth, y + 8];
      if (collides(box, occupied)) return;
      occupied.push(box);
      ctx.strokeText(label, x + 8, y);
      ctx.fillText(label, x + 8, y);
    }

    if (activeGroup !== null) {
      for (const station of stationsByGroup.get(activeGroup) || []) {
        drawStationLabel(station);
      }
    }
    if (showAllStations) {
      for (const station of activeStations) {
        if (station.group !== activeGroup) drawStationLabel(station);
      }
    }

    if (zoom < 4.2) return;
    ctx.font = '11px "Hiragino Sans", "Hiragino Kaku Gothic ProN", -apple-system, BlinkMacSystemFont, "Yu Gothic", YuGothic, sans-serif';
    for (const edge of activeEdges) {
      if (!visibleBox(edge.box)) continue;
      const screenPoints = edge.world.map(screen);
      const screenLength = polylineLength(screenPoints);
      if (screenLength < 100) continue;
      const mid = pointAtLength(screenPoints, screenLength / 2);
      const label = formatDistance(edge.distance);
      const textWidth = ctx.measureText(label).width;
      const box = [mid[0] - textWidth / 2 - 3, mid[1] - 8, mid[0] + textWidth / 2 + 3, mid[1] + 8];
      if (collides(box, occupied)) continue;
      occupied.push(box);
      ctx.textAlign = "center";
      ctx.strokeText(label, mid[0], mid[1]);
      ctx.fillText(label, mid[0], mid[1]);
      ctx.textAlign = "start";
    }
  }

  function collides(box, boxes) {
    return boxes.some(other => !(box[2] < other[0] || box[0] > other[2] || box[3] < other[1] || box[1] > other[3]));
  }

  function polylineLength(points) {
    let total = 0;
    for (let i = 1; i < points.length; i += 1) total += Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
    return total;
  }

  function pointAtLength(points, target) {
    let traversed = 0;
    for (let i = 1; i < points.length; i += 1) {
      const length = Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]);
      if (traversed + length >= target) {
        const ratio = length === 0 ? 0 : (target - traversed) / length;
        return [
          points[i - 1][0] + (points[i][0] - points[i - 1][0]) * ratio,
          points[i - 1][1] + (points[i][1] - points[i - 1][1]) * ratio,
        ];
      }
      traversed += length;
    }
    return points[points.length - 1];
  }

  function featureContains(feature, type, id) {
    if (!feature || feature.type !== type) return false;
    if (feature.ids) return feature.ids.includes(id);
    return feature.id === id;
  }

  function isActive(type, id) {
    return featureContains(selected, type, id) || featureContains(hovered, type, id);
  }

  function activeStationGroupStation() {
    if (routeMode) return null;
    if (hovered && hovered.type === "station") return hovered.item;
    if (selected && selected.type === "station") return selected.item;
    return null;
  }

  function activeStationGroup() {
    const st = activeStationGroupStation();
    return st ? st.group : null;
  }

  function routeNodeScale() {
    if (!routeMode) return 1;
    const zoom = view.scale / fitScale;
    return Math.max(0.015, Math.min(8, Math.pow(zoom / 8, 2)));
  }

  function nodeHitRadius() {
    if (!routeMode) return edgeHitRadius;
    return Math.max(1, Math.min(7, 1.8 * routeNodeScale()));
  }

  function formatDistance(metres) {
    return metres < 1000 ? `${Math.round(metres)} m` : `${(metres / 1000).toFixed(metres < 10000 ? 2 : 1)} km`;
  }

  function zoomAt(x, y, factor) {
    const oldScale = view.scale;
    const nextScale = Math.max(fitScale * 0.75, Math.min(fitScale * 1800, oldScale * factor));
    const worldX = (x - view.tx) / oldScale;
    const worldY = (y - view.ty) / oldScale;
    view.scale = nextScale;
    view.tx = x - worldX * nextScale;
    view.ty = y - worldY * nextScale;
    requestDraw();
  }

  function coordsOverlap(a, b) {
    return Math.abs(a.lon - b.lon) <= coordOverlapTolerance &&
      Math.abs(a.lat - b.lat) <= coordOverlapTolerance;
  }

  function edgeOverlapsAtWorldSegment(edge, hitWorld, refVec) {
    const [wx, wy] = hitWorld;
    const [minX, minY, maxX, maxY] = edge.box;
    if (
      wx < minX - worldOverlapTolerance ||
      wx > maxX + worldOverlapTolerance ||
      wy < minY - worldOverlapTolerance ||
      wy > maxY + worldOverlapTolerance
    ) {
      return false;
    }
    const pts = edge.world;
    for (let i = 1; i < pts.length; i += 1) {
      const seg = pointSegmentHit(wx, wy, pts[i - 1], pts[i], i);
      if (seg.distance <= worldOverlapTolerance && directionsAreParallel(seg, refVec, worldOverlapParallelThreshold)) {
        return true;
      }
    }
    return false;
  }

  function nearestFeature(x, y) {
    let best = null;
    const hitRadius = nodeHitRadius();
    let bestDistance = hitRadius;
    for (const station of activeStations) {
      const point = screen(station.world);
      const distance = Math.hypot(point[0] - x, point[1] - y);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = { type: "station", id: station.station, item: station };
      }
    }
    for (const junction of activeJunctions) {
      const point = screen(junction.world);
      const distance = Math.hypot(point[0] - x, point[1] - y);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = { type: "junction", id: junction.node, item: junction };
      }
    }
    if (best) {
      if (!routeMode) return best;
      if (best.type === "station") {
        const overlapping = [
          best.item,
          ...activeStations.filter(
            station => station.station !== best.item.station && coordsOverlap(station, best.item)
          ),
        ];
        return overlapping.length === 1
          ? best
          : {
              type: "station",
              id: overlapping[0].station,
              ids: overlapping.map(station => station.station),
              item: overlapping[0],
              items: overlapping,
            };
      }
      const overlapping = [
        best.item,
        ...activeJunctions.filter(
          junction => junction.node !== best.item.node && coordsOverlap(junction, best.item)
        ),
      ];
      return overlapping.length === 1
        ? best
        : {
            type: "junction",
            id: overlapping[0].node,
            ids: overlapping.map(junction => junction.node),
            item: overlapping[0],
            items: overlapping,
          };
    }

    const edgeCandidates = [];
    for (const edge of activeEdges) {
      if (!visibleBox(edge.box, edgeHitRadius)) continue;
      const hit = nearestPointOnEdge(edge, x, y);
      if (hit && hit.distance < edgeHitRadius) edgeCandidates.push({ edge, hit });
    }
    if (edgeCandidates.length === 0) return null;

    edgeCandidates.sort((a, b) => a.hit.distance - b.hit.distance || a.edge.id - b.edge.id);
    const nearest = edgeCandidates[0];
    if (routeMode) {
      const wA = nearest.edge.world[nearest.hit.segIndex - 1];
      const wB = nearest.edge.world[nearest.hit.segIndex];
      const hitWorld = [
        wA[0] + nearest.hit.ratio * (wB[0] - wA[0]),
        wA[1] + nearest.hit.ratio * (wB[1] - wA[1]),
      ];
      const refVec = { dx: wB[0] - wA[0], dy: wB[1] - wA[1] };
      const overlapping = [
        nearest.edge,
        ...activeEdges.filter(
          edge => edge.id !== nearest.edge.id && edgeOverlapsAtWorldSegment(edge, hitWorld, refVec)
        ),
      ];
      if (overlapping.length === 1) {
        return {
          type: "edge",
          id: nearest.edge.id,
          item: nearest.edge,
        };
      }
      return {
        type: "edge",
        id: overlapping[0].id,
        ids: overlapping.map(edge => edge.id),
        item: overlapping[0],
        items: overlapping,
      };
    }
    const coincident = edgeCandidates.filter(candidate =>
      candidate.hit.distance <= nearest.hit.distance + coincidentEdgeTolerance &&
      directionsAreParallel(candidate.hit, nearest.hit)
    );
    const edges = coincident.map(candidate => candidate.edge);
    return {
      type: "edge",
      id: edges[0].id,
      ids: edges.map(edge => edge.id),
      item: edges[0],
      items: edges,
    };
  }

  function nearestPointOnEdge(edge, x, y) {
    const points = edge.world.map(screen);
    let nearest = null;
    for (let i = 1; i < points.length; i += 1) {
      const hit = pointSegmentHit(x, y, points[i - 1], points[i], i);
      if (!nearest || hit.distance < nearest.distance) nearest = hit;
    }
    return nearest;
  }

  function pointSegmentHit(x, y, a, b, segIndex = 1) {
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const lengthSquared = dx * dx + dy * dy;
    const ratio = lengthSquared === 0 ? 0 : Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / lengthSquared));
    return {
      distance: Math.hypot(x - (a[0] + ratio * dx), y - (a[1] + ratio * dy)),
      dx,
      dy,
      ratio,
      segIndex,
    };
  }

  function directionsAreParallel(a, b, threshold = parallelDirectionThreshold) {
    const aLength = Math.hypot(a.dx, a.dy);
    const bLength = Math.hypot(b.dx, b.dy);
    if (aLength === 0 || bLength === 0) return false;
    const cosine = Math.abs((a.dx * b.dx + a.dy * b.dy) / (aLength * bLength));
    return cosine >= threshold;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, character => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[character]);
  }

  function graphEdgeNumbers(edges) {
    return edges.length ? edges.map(edge => `#${edge.id}`).join("、") : "なし";
  }

  function formatGroupCentralityLines(station) {
    const targetRegion = (currentRegion === "tokyo" || currentRegion === "kinki")
      ? currentRegion
      : station.region;
    if (targetRegion !== "tokyo" && targetRegion !== "kinki") {
      return [];
    }
    if (station.region !== targetRegion) {
      return [];
    }
    const label = regionLabel(targetRegion);
    const lines = [];
    if (
      station.group_regional_betweenness !== null
      && station.group_regional_betweenness !== undefined
    ) {
      lines.push(
        `駅グループ媒介中心性（${label}）：${Number(station.group_regional_betweenness).toExponential(4)}`,
        `駅グループ調和中心性（${label}）：${Number(station.group_regional_harmonic).toExponential(4)}`,
      );
    }
    if (
      station.group_regional_efficiency_loss !== null
      && station.group_regional_efficiency_loss !== undefined
    ) {
      lines.push(
        `迂回効率損失 ΔE（${label}）：${Number(station.group_regional_efficiency_loss).toFixed(6)}`,
        `平均迂回増分（${label}）：+${(Number(station.group_regional_detour_time_s || 0) / 60).toFixed(1)} 分`,
        `分断OD比率（${label}）：${(Number(station.group_regional_disconnect_ratio || 0) * 100).toFixed(2)}%`,
      );
    }
    return lines;
  }

  function formatGroupMidpointLine(station) {
    if (
      station.group_midpoint_lat !== null && station.group_midpoint_lat !== undefined
      && station.group_midpoint_lon !== null && station.group_midpoint_lon !== undefined
    ) {
      return `駅グループ中点（点滅表示）：北緯 ${station.group_midpoint_lat.toFixed(6)}°・東経 ${station.group_midpoint_lon.toFixed(6)}°`;
    }
    return null;
  }

  function formatOpLineListLines(station) {
    const stops = station.op_stops || [];
    if (!stops.length) {
      const members = stationsByGroup.get(station.group) || [station];
      const otherStopCount = members.reduce(
        (acc, member) => acc + (member.station === station.station ? 0 : (member.op_stops || []).length),
        0
      );
      if (otherStopCount > 0) {
        return [`運営路線：該当アンカーに直接対応なし（同グループ他駅に ${otherStopCount} 件）`];
      }
      return ["運営路線：なし（運営停車駅なし）"];
    }
    const opNames = stops.map(stop => {
      const op = opLineById.get(stop.op_line_id);
      return op ? op.name : `運営路線#${stop.op_line_id}`;
    });
    return [`運営路線：${[...new Set(opNames)].join("、")}`];
  }

  function updateRouteDetail(feature) {
    if (!feature || !["edge", "station"].includes(feature.type)) return false;
    const match = routeMatch(feature);
    const heading = feature.type === "edge"
      ? `命中 graph_edge：${graphEdgeNumbers(match.edges)}`
      : `駅：${[...new Set(match.stations.map(station => station.station_name))].map(escapeHtml).join("、")}`;

    if (isLegacyMode()) {
      const edgeSummary = feature.type === "station"
        ? `<div class="route-detail-summary">関連 graph_edge：${graphEdgeNumbers(match.edges)}</div>`
        : "";
      const entries = match.lineIds.map((lineId, index) => {
        const line = lineById.get(lineId);
        const hitEdges = match.edges.filter(edge => edge.line === lineId);
        const allEdges = (edgesByLine.get(lineId) || []).filter(edge => activeEdgeSet.has(edge.id));
        const name = line ? line.name : "不明な路線";
        const operator = line ? line.operator : "不明";
        const railwayType = line ? line.railway_type_code : "不明";
        const providerType = line ? line.provider_type_code : "不明";
        return `<section class="route-entry route-color-${index % 6 + 1}">
          <div class="route-entry-title"><i class="route-swatch"></i>rail_line #${lineId}</div>
          <dl>
            <dt>路線名</dt><dd>${escapeHtml(name)}</dd>
            <dt>事業者</dt><dd>${escapeHtml(operator)}</dd>
            <dt>鉄道区分コード</dt><dd>${escapeHtml(railwayType)}</dd>
            <dt>事業者区分コード</dt><dd>${escapeHtml(providerType)}</dd>
            <dt>命中 graph_edge</dt><dd>${graphEdgeNumbers(hitEdges)}</dd>
            <dt>路線全体</dt><dd>${allEdges.length.toLocaleString("ja-JP")} graph_edge</dd>
          </dl>
        </section>`;
      }).join("");
      detail.classList.add("route-detail");
      detail.innerHTML = `<div class="route-detail-heading">${heading}</div>${edgeSummary}
        <div class="route-detail-summary">命中 rail_line：${match.lineIds.length}件</div>${entries}`;
      return true;
    }

    let physicalSummary = "";
    if (feature.type === "station") {
      const groupEntries = [...new Map(match.stations.map(st => [st.group, st])).values()];
      const groupText = groupEntries.map(st => {
        const passengers = st.passengers === null
          ? "欠測"
          : `${st.passengers.toLocaleString("ja-JP")} 人/日`;
        return `#${st.group}（コード: ${escapeHtml(st.group_code)}｜2024乗降客数: ${escapeHtml(passengers)}）`;
      }).join("、");
      const stationText = match.stations.map(st =>
        `#${st.station}（出典ID: ${escapeHtml(st.source_id)}｜駅コード: ${escapeHtml(st.station_code)}）`
      ).join("、");
      const n02Lines = match.lineIds.map(lid => {
        const l = lineById.get(lid);
        return l ? `#${lid} ${l.name}（${l.operator}）` : `#${lid}`;
      }).join("、");
      const summaryLines = [
        `<div class="route-detail-summary">駅グループ：${groupText}</div>`,
        `<div class="route-detail-summary">N02 駅：${stationText}</div>`,
        `<div class="route-detail-summary">N02 rail_line：${escapeHtml(n02Lines)}</div>`,
        `<div class="route-detail-summary">関連 graph_edge：${graphEdgeNumbers(match.edges)}</div>`,
      ];
      physicalSummary = summaryLines.join("");
    } else {
      const n02Lines = match.lineIds.map(lid => {
        const l = lineById.get(lid);
        return l ? `#${lid} ${l.name}（${l.operator}・鉄道区分:${l.railway_type_code}/事業者区分:${l.provider_type_code}）` : `#${lid}`;
      }).join("、");
      const distStr = match.edges.map(e => `#${e.id}: ${formatDistance(e.distance)}`).join("、");
      physicalSummary = [
        `<div class="route-detail-summary">距離：${escapeHtml(distStr)}</div>`,
        `<div class="route-detail-summary">N02 rail_line：${escapeHtml(n02Lines)}</div>`
      ].join("");
    }

    const entries = match.opLineIds.map((opLineId, index) => {
      const opLine = opLineById.get(opLineId);
      const hitEdges = match.edges.filter(edge => (edge.op_lines || []).includes(opLineId));
      const allEdges = edgesByOpLine.get(opLineId) || [];
      const name = opLine ? opLine.name : "不明な運営路線";
      const operator = opLine ? opLine.operator : "不明";
      const code = opLine ? opLine.code : "-";
      const regionStr = opLine && opLine.regions && opLine.regions.length
        ? opLine.regions.map(regionLabel).join("・")
        : "圏外";
      const kindStr = opLine ? `${opLine.service_kind}${opLine.is_loop ? "（環状）" : ""}` : "不明";
      const stopStat = opLine ? `${opLine.station_count} 駅 / ${formatDistance(opLine.total_distance_m)}` : "-";
      const hitStops = feature.type === "station"
        ? match.stations.flatMap(st => (st.op_stops || []).filter(stop => stop.op_line_id === opLineId))
        : [];
      const stopRow = feature.type === "station"
        ? `<dt>対応停車駅</dt><dd>${
            hitStops.length
              ? hitStops.map(stop => `#${stop.stop_id} ${escapeHtml(stop.stop_name)}`).join("、")
              : "直接対応する運営停車駅なし"
          }</dd>`
        : "";
      return `<section class="route-entry route-color-${index % 6 + 1}">
        <div class="route-entry-title"><i class="route-swatch"></i>operational_line #${opLineId}（ekidata #${escapeHtml(code)}）</div>
        <dl>
          <dt>運営路線名</dt><dd>${escapeHtml(name)}</dd>
          <dt>事業者</dt><dd>${escapeHtml(operator)}</dd>
          <dt>経過地域・種別</dt><dd>${escapeHtml(regionStr)}・${escapeHtml(kindStr)}</dd>
          <dt>停車駅・総距離</dt><dd>${escapeHtml(stopStat)}</dd>
          ${stopRow}
          <dt>命中 graph_edge</dt><dd>${graphEdgeNumbers(hitEdges)}</dd>
          <dt>路線全体</dt><dd>${allEdges.length.toLocaleString("ja-JP")} graph_edge</dd>
        </dl>
      </section>`;
    }).join("");
    detail.classList.add("route-detail");
    detail.innerHTML = `<div class="route-detail-heading">${heading}</div>${physicalSummary}
      <div class="route-detail-summary">命中 運営路線 (operational_line)：${match.opLineIds.length}件</div>${entries}`;
    return true;
  }

  function updateDetail() {
    if (lockedStation1) {
      detail.style.display = "none";
      return;
    }
    const feature = hovered || selected;
    if (!feature) {
      detail.classList.remove("route-detail");
      detail.textContent = routeMode
        ? (isLegacyMode()
            ? "駅または接続にカーソルを合わせると、命中したN02路線（rail_line）全体を確認できます。"
            : "駅または接続にカーソルを合わせると、命中した運営路線（ekidata）全体と詳細属性を確認できます。")
        : "ノードまたは接続にカーソルを合わせるか、クリックすると詳細を表示します。";
      return;
    }
    if (routeMode && updateRouteDetail(feature)) return;
    detail.classList.remove("route-detail");
    const legacy = isLegacyMode();
    if (feature.type === "station") {
      const station = feature.item;
      const members = stationsByGroup.get(station.group) || [station];
      const routes = [...new Set(members.map(member => member.line_name))].join("、");
      const suffix = station.topology === "junction" ? "（分岐を兼ねる）" : "";
      const passengers = station.passengers === null
        ? "欠測（完全な組合計を確定できません）"
        : `${station.passengers.toLocaleString("ja-JP")} 人/日`;
      const residentsLine = (
        station.residents !== null
        && station.residents !== undefined
      )
        ? [`周辺居住人口（距離減衰）：${Math.round(station.residents).toLocaleString("ja-JP")} 人`]
        : [];
      const employeesLine = (
        station.employees !== null
        && station.employees !== undefined
      )
        ? [`周辺従業者数（距離減衰）：${Math.round(station.employees).toLocaleString("ja-JP")} 人`]
        : [];
      const midpointLine = formatGroupMidpointLine(station);
      const detailLines = [
        `${station.group_name}（グループ #${station.group}）`,
        `グループコード：${station.group_code}`,
        `2024年1日あたり乗降客数：${passengers}`,
        ...residentsLine,
        ...employeesLine,
        ...(midpointLine ? [midpointLine] : []),
        ...(legacy ? [] : formatGroupCentralityLines(station)),
        `同グループの表示駅：${members.length}件`,
        legacy ? `路線：${routes}` : `N02路線：${routes}`,
        ...(legacy ? [] : formatOpLineListLines(station)),
        `対象駅：${station.line_name}・${station.station_name}${suffix}`,
        `出典ID：${station.source_id}`,
      ];
      detail.textContent = detailLines.join("\n");
    } else if (feature.type === "junction") {
      const junctions = feature.items || [feature.item];
      if (junctions.length === 1) {
        const line = lineById.get(junctions[0].line);
        detail.textContent = [
          `分岐ノード #${junctions[0].node}`,
          `路線：${line ? line.name : "不明な路線"}`,
        ].join("\n");
      } else {
        const lineNames = [...new Set(junctions.map(j => {
          const line = lineById.get(j.line);
          return line ? `${line.name}（${line.operator}）` : `不明な路線（ID ${j.line}）`;
        }))];
        detail.textContent = [
          `同位置の分岐ノード：${junctions.length}件（${junctions.map(j => `#${j.node}`).join("、")}）`,
          "路線：",
          ...lineNames.map(name => `・${name}`),
        ].join("\n");
      }
    } else {
      const edges = feature.items || [feature.item];
      const lines = [];
      const seenLineIds = new Set();
      const opLines = [];
      const seenOpIds = new Set();
      for (const edge of edges) {
        if (!seenLineIds.has(edge.line)) {
          seenLineIds.add(edge.line);
          const line = lineById.get(edge.line);
          lines.push(line ? `${line.name}（${line.operator}）` : `不明な路線（ID ${edge.line}）`);
        }
        if (!legacy) {
          for (const opId of edge.op_lines || []) {
            if (!seenOpIds.has(opId)) {
              seenOpIds.add(opId);
              const op = opLineById.get(opId);
              if (op) opLines.push(`${op.name}（${op.operator}）`);
            }
          }
        }
      }
      if (legacy) {
        if (edges.length === 1) {
          detail.textContent = [
            `接続 #${edges[0].id}`,
            `路線：${lines[0]}`,
            `距離：${formatDistance(edges[0].distance)}`,
          ].join("\n");
        } else {
          detail.textContent = [
            `同位置の接続：${edges.length}件`,
            "路線：",
            ...lines.map(line => `・${line}`),
            "接続と距離：",
            ...edges.map(edge => `・#${edge.id}：${formatDistance(edge.distance)}`),
          ].join("\n");
        }
      } else if (edges.length === 1) {
        detail.textContent = [
          `接続 #${edges[0].id}`,
          `運営路線（ekidata）：${opLines.length ? opLines.join("、") : "なし"}`,
          `N02路線：${lines[0]}`,
          `距離：${formatDistance(edges[0].distance)}`,
        ].join("\n");
      } else {
        detail.textContent = [
          `同位置の接続：${edges.length}件`,
          `運営路線（ekidata）：${opLines.length ? opLines.join("、") : "なし"}`,
          "N02路線：",
          ...lines.map(line => `・${line}`),
          "接続と距離：",
          ...edges.map(edge => `・#${edge.id}：${formatDistance(edge.distance)}`),
        ].join("\n");
      }
    }
  }

  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const factor = Math.exp(-Math.max(-100, Math.min(100, event.deltaY)) * 0.008);
    zoomAt(event.clientX - rect.left, event.clientY - rect.top, factor);
  }, { passive: false });

  canvas.addEventListener("pointerdown", event => {
    canvas.setPointerCapture(event.pointerId);
    pointers.set(event.pointerId, [event.clientX, event.clientY]);
    canvas.classList.add("dragging");
    if (pointers.size === 1) {
      dragOrigin = { x: event.clientX, y: event.clientY, tx: view.tx, ty: view.ty };
    } else if (pointers.size === 2) {
      const points = [...pointers.values()];
      pinchOrigin = {
        distance: Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]),
        scale: view.scale,
        tx: view.tx,
        ty: view.ty,
        center: [(points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2],
      };
      dragOrigin = null;
    }
  });

  canvas.addEventListener("pointermove", event => {
    if (pointers.has(event.pointerId)) {
      pointers.set(event.pointerId, [event.clientX, event.clientY]);
      if (pointers.size === 1 && dragOrigin) {
        view.tx = dragOrigin.tx + event.clientX - dragOrigin.x;
        view.ty = dragOrigin.ty + event.clientY - dragOrigin.y;
        requestDraw();
      } else if (pointers.size === 2 && pinchOrigin) {
        const rect = canvas.getBoundingClientRect();
        const points = [...pointers.values()];
        const center = [(points[0][0] + points[1][0]) / 2, (points[0][1] + points[1][1]) / 2];
        const distance = Math.hypot(points[1][0] - points[0][0], points[1][1] - points[0][1]);
        view.scale = pinchOrigin.scale;
        view.tx = pinchOrigin.tx;
        view.ty = pinchOrigin.ty;
        zoomAt(
          center[0] - rect.left,
          center[1] - rect.top,
          distance / Math.max(1, pinchOrigin.distance)
        );
        view.tx += center[0] - pinchOrigin.center[0];
        view.ty += center[1] - pinchOrigin.center[1];
      }
      return;
    }
    const rect = canvas.getBoundingClientRect();
    hovered = nearestFeature(event.clientX - rect.left, event.clientY - rect.top);
    updateDetail();
    requestDraw();
  });

  function releasePointer(event) {
    pointers.delete(event.pointerId);
    if (pointers.size === 0) {
      canvas.classList.remove("dragging");
      dragOrigin = null;
      pinchOrigin = null;
    } else if (pointers.size === 1) {
      const remaining = [...pointers.values()][0];
      dragOrigin = { x: remaining[0], y: remaining[1], tx: view.tx, ty: view.ty };
      pinchOrigin = null;
    }
  }
  canvas.addEventListener("pointerup", event => {
    if (dragOrigin && Math.hypot(event.clientX - dragOrigin.x, event.clientY - dragOrigin.y) < 4) {
      if (lockedStation1) {
        releasePointer(event);
        return;
      }
      const rect = canvas.getBoundingClientRect();
      selected = nearestFeature(event.clientX - rect.left, event.clientY - rect.top);
      updateDetail();
      requestDraw();
    }
    releasePointer(event);
  });
  canvas.addEventListener("pointercancel", releasePointer);
  canvas.addEventListener("pointerleave", () => {
    if (pointers.size === 0) {
      hovered = null;
      updateDetail();
      requestDraw();
    }
  });
  function setRouteMode(nextRouteMode) {
    const enabled = Boolean(nextRouteMode);
    if (enabled === routeMode) return;
    routeMode = enabled;
    const mode = routeMode ? "route" : "station";
    modeSlider.dataset.mode = mode;
    for (const option of modeOptions) {
      const isSelected = option.dataset.mode === mode;
      option.classList.toggle("active", isSelected);
      option.setAttribute("aria-checked", isSelected ? "true" : "false");
    }
    hovered = null;
    selected = null;
    updateDetail();
    requestDraw();
  }
  modeSlider.addEventListener("click", event => {
    const btn = event.target.closest(".mode-option");
    if (!btn) return;
    setRouteMode(btn.dataset.mode === "route");
  });
  modeSlider.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const nextRoute = event.key === "ArrowRight";
      setRouteMode(nextRoute);
      const target = modeOptions.find(opt => opt.dataset.mode === (nextRoute ? "route" : "station"));
      if (target) target.focus();
    }
  });
  regionBar.addEventListener("click", event => {
    const btn = event.target.closest(".region-tab");
    if (!btn) return;
    const region = btn.dataset.region;
    if (!region || region === currentRegion) return;
    resetLockedMode();
    applyRegionFilter(region);
    resetView();
  });

  const lockedCard = document.getElementById("locked-card");
  let lockedStation1 = null;
  let lockedStation2 = null;
  let lockedTransferList = [];
  let lockedShortestPath = null;

  const stationMap = new Map(data.stations.map(s => [s.station, s]));
  const railAdj = new Map();
  (data.connections || []).forEach(c => {
    const list = railAdj.get(c.from) || [];
    list.push(c);
    railAdj.set(c.from, list);
  });
  const legacyRailAdj = new Map();
  (data.legacy_connections || []).forEach(c => {
    const list = legacyRailAdj.get(c.from) || [];
    list.push(c);
    legacyRailAdj.set(c.from, list);
  });

  function fastDist(lon1, lat1, lon2, lat2) {
    const rad = Math.PI / 180;
    const latMid = (lat1 + lat2) * 0.5 * rad;
    const dx = (lon2 - lon1) * rad * 6378137.0 * Math.cos(latMid);
    const dy = (lat2 - lat1) * rad * 6378137.0;
    return Math.hypot(dx, dy);
  }

  function getTransferStations(base) {
    const res = [];
    for (const s of activeStations) {
      if (s.station === base.station) continue;
      if (Math.abs(s.lat - base.lat) > 0.008 || Math.abs(s.lon - base.lon) > 0.008) continue;
      const d = fastDist(base.lon, base.lat, s.lon, s.lat);
      if (d <= 600.0) {
        const walkTime = d < 0.1 ? 0 : (d * 1.2) / (80.0 / 60.0);
        const totalTime = walkTime + 180.0;
        res.push({ station: s, distance: d, walkTime, totalTime, edgeRepr: `${base.station}-${s.station}` });
      }
    }
    res.sort((a, b) => a.distance - b.distance);
    return res;
  }

  function computeShortestPathDijkstra(fromId, toId) {
    if (fromId === toId) return { cost_s: 0, steps: [] };
    const activeStationIds = new Set(activeStations.map(s => s.station));
    const dist = new Map();
    const parent = new Map();
    dist.set(fromId, 0);

    const heap = [{ cost: 0, u: fromId }];
    function hPush(item) {
      heap.push(item);
      let i = heap.length - 1;
      while (i > 0) {
        const p = (i - 1) >> 1;
        if (heap[p].cost <= heap[i].cost) break;
        const tmp = heap[p]; heap[p] = heap[i]; heap[i] = tmp;
        i = p;
      }
    }
    function hPop() {
      if (heap.length === 1) return heap.pop();
      const top = heap[0];
      heap[0] = heap.pop();
      let i = 0;
      while (true) {
        let left = 2 * i + 1, right = 2 * i + 2, smallest = i;
        if (left < heap.length && heap[left].cost < heap[smallest].cost) smallest = left;
        if (right < heap.length && heap[right].cost < heap[smallest].cost) smallest = right;
        if (smallest === i) break;
        const tmp = heap[i]; heap[i] = heap[smallest]; heap[smallest] = tmp;
        i = smallest;
      }
      return top;
    }

    while (heap.length > 0) {
      const { cost, u } = hPop();
      if (u === toId) break;
      if (cost > dist.get(u)) continue;

      const adjSource = isLegacyMode() ? legacyRailAdj : railAdj;
      for (const c of (adjSource.get(u) || [])) {
        if (!activeStationIds.has(c.to)) continue;
        const alt = cost + c.time_cost;
        if (!dist.has(c.to) || alt < dist.get(c.to)) {
          dist.set(c.to, alt);
          parent.set(c.to, {
            prev: u, type: 'rail', repr: c.id, conn: c,
            opLineName: c.op_line_name || '',
            shinkansen: Boolean(c.shinkansen),
            time: c.time_cost, distance: c.distance,
            fromStation: stationMap.get(u), toStation: stationMap.get(c.to),
            graphEdges: c.graph_edges || []
          });
          hPush({ cost: alt, u: c.to });
        }
      }

      const uStation = stationMap.get(u);
      if (uStation) {
        const transfers = getTransferStations(uStation);
        for (const t of transfers) {
          const v = t.station.station;
          const alt = cost + t.totalTime;
          if (!dist.has(v) || alt < dist.get(v)) {
            dist.set(v, alt);
            parent.set(v, {
              prev: u, type: 'transfer', repr: `${u}-${v}`,
              time: t.totalTime, distance: t.distance,
              fromStation: uStation, toStation: t.station,
              graphEdges: []
            });
            hPush({ cost: alt, u: v });
          }
        }
      }
    }

    if (!dist.has(toId)) return null;

    const steps = [];
    let curr = toId;
    while (parent.has(curr)) {
      const step = parent.get(curr);
      steps.push(step);
      curr = step.prev;
    }
    steps.reverse();
    return { cost_s: dist.get(toId), steps };
  }

  let midpointBlinkTimer = null;

  function syncMidpointBlink() {
    const st = activeStationGroupStation();
    const shouldBlink = Boolean(st && st.groupMidpointWorld);
    if (shouldBlink) {
      if (!midpointBlinkTimer) {
        midpointBlinkTimer = setInterval(requestDraw, 120);
      }
    } else if (midpointBlinkTimer) {
      clearInterval(midpointBlinkTimer);
      midpointBlinkTimer = null;
    }
  }

  function resetLockedMode() {
    lockedStation1 = null;
    lockedStation2 = null;
    lockedTransferList = [];
    lockedShortestPath = null;
    if (lockedCard) lockedCard.style.display = 'none';
    detail.style.display = '';
    const topControls = document.querySelector('.top-controls');
    if (topControls) topControls.style.opacity = '1';
    requestDraw();
  }

  function updateLockedUI() {
    if (!lockedStation1) {
      resetLockedMode();
      return;
    }
    detail.style.display = 'none';
    const topControls = document.querySelector('.top-controls');
    if (topControls) topControls.style.opacity = '0.3';
    lockedCard.style.display = 'block';

    if (lockedStation1 && !lockedStation2) {
      const stopLinesHtml = isLegacyMode()
        ? ""
        : [...formatGroupCentralityLines(lockedStation1), ...formatOpLineListLines(lockedStation1)]
            .map(line => `<div class="muted" style="font-size:12px; margin-top:2px;">${escapeHtml(line)}</div>`)
            .join("");
      lockedCard.style.borderColor = '#10b981';
      lockedCard.innerHTML = `
        <div style="font-weight:700; font-size:15px; color:#10b981; margin-bottom:4px;">乗換可能駅（600m以内）</div>
        <div>基準駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）<span class="muted">[ID: ${lockedStation1.station}]</span></div>
        ${stopLinesHtml}
        <hr style="margin:8px 0; border:none; border-top:1px solid var(--border);">
        <div style="font-weight:600; margin-bottom:4px;">乗換可能駅：${lockedTransferList.length} 件</div>
        <ul style="max-height:220px; overflow-y:auto; padding-left:20px; margin:0 0 8px 0;">
          ${lockedTransferList.map(t => `
            <li style="margin-bottom:3px;">
              <strong>${t.station.station_name}</strong>（${t.station.line_name}）:
              ${Math.round(t.distance)}m ｜ 徒歩 ${Math.round(t.walkTime)}秒 ｜ 乗換所要 <strong>${Math.round(t.totalTime)}秒</strong>
              <small class="muted">[リンク: ${t.edgeRepr}]</small>
            </li>
          `).join('')}
        </ul>
        <div class="muted" style="font-size:12px; border-top:1px dashed var(--border); padding-top:6px;">
          💡 <strong>操作案内</strong>：別の駅をダブルクリックすると最短時間経路を計算します。余白をダブルクリックで解除。
        </div>
      `;
    } else if (lockedStation1 && lockedStation2) {
      lockedCard.style.borderColor = '#0284c7';
      if (!lockedShortestPath) {
        lockedCard.innerHTML = `
          <div style="font-weight:700; font-size:15px; color:#ef4444; margin-bottom:4px;">【最短経路】到達不能</div>
          <div>出発駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）</div>
          <div>到着駅：<strong>${lockedStation2.station_name}</strong>（${lockedStation2.line_name}）</div>
          <hr style="margin:8px 0; border:none; border-top:1px solid var(--border);">
          <div>指定された駅間に接続可能な経路（路線または600m以内の乗換）が見つかりません。</div>
          <div class="muted" style="font-size:12px; margin-top:8px;">💡 余白をダブルクリックすると解除します。</div>
        `;
      } else {
        const mins = Math.floor(lockedShortestPath.cost_s / 60);
        const secs = Math.round(lockedShortestPath.cost_s % 60);
        lockedCard.innerHTML = `
          <div style="font-weight:700; font-size:15px; color:#0284c7; margin-bottom:4px;">【最短経路】経路詳細</div>
          <div>出発駅：<strong>${lockedStation1.station_name}</strong>（${lockedStation1.line_name}）<span class="muted">[#${lockedStation1.station}]</span></div>
          <div>到着駅：<strong>${lockedStation2.station_name}</strong>（${lockedStation2.line_name}）<span class="muted">[#${lockedStation2.station}]</span></div>
          <div style="font-size:14px; margin: 4px 0;">所要時間：<strong style="color:#0284c7; font-size:16px;">${mins} 分 ${secs} 秒</strong> <small class="muted">(${lockedShortestPath.cost_s.toFixed(1)} 秒)</small></div>
          <div class="muted" style="font-size:12px; margin-bottom:6px;">経由区間：${lockedShortestPath.steps.length} 区間</div>
          <hr style="margin:6px 0; border:none; border-top:1px solid var(--border);">
          <div style="max-height:220px; overflow-y:auto; font-size:12.5px; padding-right:4px;">
            ${lockedShortestPath.steps.map((s, idx) => `
              <div style="margin-bottom:6px; padding:4px 6px; background:rgba(0,0,0,0.03); border-radius:4px; border-left:3px solid ${s.type === 'rail' ? '#0284c7' : '#10b981'};">
                <div><strong>#${idx+1}</strong> ${s.type === 'rail' ? (isLegacyMode() ? `<span style="color:#0284c7; font-weight:600;">[路線接続] 接続ID #${s.repr}${s.shinkansen ? '（新幹線）' : ''}</span>` : `<span style="color:#0284c7; font-weight:600;">[運営接続 #${s.repr}] ${escapeHtml(s.opLineName || '')}</span>`) : `<span style="color:#10b981; font-weight:600;">[乗換リンク] ${s.repr}</span>`}</div>
                <div style="font-size:12px;">${s.fromStation.station_name} → ${s.toStation.station_name} ｜ ${s.type === 'rail' ? `距離: ${Math.round(s.distance)}m ｜ 走行・停車: ${Math.round(s.time)}秒` : `徒歩: ${Math.round(s.distance)}m ｜ 乗換所要: ${Math.round(s.time)}秒`}</div>
              </div>
            `).join('')}
          </div>
          <div class="muted" style="font-size:12px; border-top:1px dashed var(--border); padding-top:6px; margin-top:6px;">
            💡 <strong>操作案内</strong>：青線は鉄道路線、緑破線は乗換区間を示します。余白をダブルクリックで解除。
          </div>
        `;
      }
    }
  }

  function drawLockedOverlay(css) {
    if (!lockedStation1) return;

    // 1. Highlight lockedStation1
    const [x1, y1] = screen(lockedStation1.world);
    ctx.beginPath();
    ctx.arc(x1, y1, 7, 0, tau);
    ctx.fillStyle = "#10b981";
    ctx.fill();
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();

    // 2. If single locked: draw dashed lines to all transfer stations
    if (lockedStation1 && !lockedStation2) {
      for (const t of lockedTransferList) {
        const [x2, y2] = screen(t.station.world);
        ctx.save();
        ctx.setLineDash([5, 5]);
        ctx.strokeStyle = "#10b981";
        ctx.lineWidth = 2.5;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        ctx.restore();

        ctx.beginPath();
        ctx.arc(x2, y2, 4.5, 0, tau);
        ctx.fillStyle = "#10b981";
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();
      }
    } else if (lockedStation1 && lockedStation2) {
      // 3. If two locked: highlight lockedStation2
      const [x2, y2] = screen(lockedStation2.world);
      ctx.beginPath();
      ctx.arc(x2, y2, 7, 0, tau);
      ctx.fillStyle = "#10b981";
      ctx.fill();
      ctx.lineWidth = 2.5;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();

      if (lockedShortestPath && lockedShortestPath.steps) {
        for (const step of lockedShortestPath.steps) {
          if (step.type === "rail") {
            for (const geId of (step.graphEdges || [])) {
              const edge = edgeById.get(geId);
              if (edge) {
                ctx.save();
                ctx.strokeStyle = "#0284c7";
                ctx.lineWidth = 4.5;
                ctx.lineCap = "round";
                ctx.beginPath();
                edge.world.forEach((pt, idx) => {
                  const [px, py] = screen(pt);
                  if (idx === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
                });
                ctx.stroke();
                ctx.restore();
              }
            }
          } else if (step.type === "transfer") {
            const p1 = screen(step.fromStation.world);
            const p2 = screen(step.toStation.world);
            ctx.save();
            ctx.setLineDash([5, 5]);
            ctx.strokeStyle = "#10b981";
            ctx.lineWidth = 3.0;
            ctx.beginPath();
            ctx.moveTo(p1[0], p1[1]);
            ctx.lineTo(p2[0], p2[1]);
            ctx.stroke();
            ctx.restore();

            ctx.beginPath();
            ctx.arc(p1[0], p1[1], 5, 0, tau);
            ctx.arc(p2[0], p2[1], 5, 0, tau);
            ctx.fillStyle = "#10b981";
            ctx.fill();
          }
        }
      }
    }
  }

  canvas.addEventListener("dblclick", (event) => {
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    const feature = nearestFeature(x, y);

    if (!lockedStation1) {
      if (feature && feature.type === "station") {
        lockedStation1 = feature.item;
        lockedStation2 = null;
        lockedShortestPath = null;
        lockedTransferList = getTransferStations(lockedStation1);
        updateLockedUI();
        requestDraw();
      }
    } else if (!lockedStation2) {
      if (feature && feature.type === "station" && feature.item.station !== lockedStation1.station) {
        lockedStation2 = feature.item;
        lockedTransferList = [];
        lockedShortestPath = computeShortestPathDijkstra(lockedStation1.station, lockedStation2.station);
        updateLockedUI();
        requestDraw();
      } else {
        resetLockedMode();
      }
    } else {
      resetLockedMode();
    }
  });

  resetButton.addEventListener("click", resetView);
  window.addEventListener("resize", resize);
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", requestDraw);
  applyRegionFilter("all");
  resize();
})();
</script>
</body>
</html>
"""


def render_html(data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace("\u2028", "\\u2028")
    return HTML_TEMPLATE.replace("__NETWORK_DATA__", payload)


def default_output_path(database: Path) -> Path:
    return database.with_name(f"{database.stem}_visualizer.html")


def main() -> None:
    args = parse_args()
    database = args.database.expanduser().resolve()
    check_network_visualizer_inputs(database)

    mode_label = "僅驗證" if args.check_only else "驗證並產生視覺化 HTML"
    print_task_header(
        "鐵路網路資料庫驗證與視覺化 (visualizers.network_db)",
        f"{database.name}｜{mode_label}",
    )

    engine = create_sqlite_engine(database, readonly=True)
    try:
        with engine.connect() as connection:
            print_section("1. 資料庫完整性驗證")
            checks = validate_database(connection)
            ok_checks = [r for r in checks if r.level == "OK"]
            warn_checks = [r for r in checks if r.level == "WARN"]
            error_checks = [r for r in checks if r.level == "ERROR"]
            if args.verbose:
                for result in checks:
                    if result.level == "OK":
                        print_ok(result.message)
                    elif result.level == "WARN":
                        print_warn(result.message)
                    else:
                        print_error(result.message)
                    for detail in result.details:
                        print_dim(f"       - {detail}")
            else:
                print_ok(f"完整性驗證共 {len(ok_checks)} 項通過")
                for result in ok_checks[-2:]:
                    print_dim(f"  {result.message}")
                for result in warn_checks:
                    print_warn(result.message)
                    for detail in result.details:
                        print_dim(f"  - {detail}")
                for result in error_checks:
                    print_error(result.message)
                    for detail in result.details:
                        print_dim(f"  - {detail}")
            has_error = bool(error_checks)
            has_warning = bool(warn_checks)
            if has_error or (args.strict and has_warning):
                raise SystemExit(1)
            if args.check_only:
                return
            print_section("2. 輸出視覺化 HTML 檔案")
            data = load_visual_data(connection, args.line_id)
    finally:
        engine.dispose()

    output = (args.output or default_output_path(database)).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(data), encoding="utf-8")
    print_done(
        f"鐵路網路視覺化 HTML 輸出完成：{output} "
        f"（{data['counts']['lines']:,} 條路線｜{data['counts']['stations']:,} 座車站｜"
        f"{data['counts']['junctions']:,} 個分支節點｜{data['counts']['edges']:,} 條拓撲邊）"
    )
    if args.open:
        webbrowser.open(output.as_uri())


if __name__ == "__main__":
    main()
