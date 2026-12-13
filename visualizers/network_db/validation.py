"""rail_network.sqlite 資料庫結構與拓撲完整性驗證。"""

from __future__ import annotations

from dataclasses import dataclass, field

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
    or_,
    select,
    union_all,
)
from sqlalchemy.dialects.sqlite import TEXT
from sqlalchemy.orm import aliased

from rail_data.schema import (
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    AtomicSegment,
    GraphEdge,
    GraphEdgeHasAtomicSegment,
    NetworkNode,
    OperationalEdge,
    OperationalLine,
    OperationalLineStop,
    RailLine,
    Station,
    StationAnchor,
    StationComponent,
    StationConnection,
    StationConnectionHasGraphEdge,
    StationGroup,
)
from shared.db import check_foreign_keys, get_user_version
from shared.params import classify_pref_region


@dataclass
class CheckResult:
    level: str
    message: str
    details: list[str] = field(default_factory=list)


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
