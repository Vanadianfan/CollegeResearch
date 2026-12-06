"""Create, populate, and validate the generated SQLite database via SQLAlchemy."""

from __future__ import annotations

from sqlalchemy import (
    Connection,
    and_,
    bindparam,
    case,
    exists,
    func,
    insert,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.orm import aliased

from rail_data.schema import (
    SCHEMA_VERSION,
    AtomicSegment,
    GraphEdge,
    GraphEdgeHasAtomicSegment,
    NetworkNode,
    RailBase,
    RailLine,
    RailLineComponent,
    Station,
    StationAnchor,
    StationComponent,
    StationConnection,
    StationConnectionHasGraphEdge,
    StationGroup,
    ranked_station_anchors_cte,
)
from shared.db import check_foreign_keys, set_user_version

from .models import (
    AnchorRow,
    ComponentDraft,
    ConnectionRow,
    GraphEdgeRow,
    LineComponentRow,
    NodeRow,
    RouteKey,
    SegmentRow,
    StationGroupRow,
    StationRow,
)


def create_schema(connection: Connection) -> None:
    set_user_version(connection, SCHEMA_VERSION)
    RailBase.metadata.create_all(connection)


def write_model(connection: Connection, model: dict[str, object]) -> None:
    from .operational import build_and_write_operational_network

    route_keys: list[RouteKey] = model["route_keys"]  # type: ignore[assignment]
    line_rows: list[tuple[int, RouteKey]] = model.get(  # type: ignore[assignment]
        "line_rows",
        [
            (line_id, key)
            for line_id, key in enumerate(route_keys, start=1)
            if key.provider_type_code != "1"
        ],
    )
    station_rows: list[StationRow] = model["station_rows"]  # type: ignore[assignment]
    components: list[ComponentDraft] = model["components"]  # type: ignore[assignment]
    nodes: list[NodeRow] = model["nodes"]  # type: ignore[assignment]
    segments: list[SegmentRow] = model["segments"]  # type: ignore[assignment]
    anchors: list[AnchorRow] = model["anchors"]  # type: ignore[assignment]
    line_components: list[LineComponentRow] = model["line_components"]  # type: ignore[assignment]
    graph_edges: list[GraphEdgeRow] = model["graph_edges"]  # type: ignore[assignment]
    connections: list[ConnectionRow] = model["connections"]  # type: ignore[assignment]
    group_rows: list[StationGroupRow] = model["group_rows"]  # type: ignore[assignment]

    if line_rows:
        connection.execute(
            insert(RailLine),
            [
                {
                    "id": line_id,
                    "railway_type_code": key.railway_type_code,
                    "provider_type_code": key.provider_type_code,
                    "name": key.name,
                    "operator_name": key.operator_name,
                }
                for line_id, key in line_rows
            ],
        )

    if group_rows:
        connection.execute(
            insert(StationGroup),
            [
                {
                    "id": row.id,
                    "group_code": row.group_code,
                    "display_name": row.display_name,
                    "station_count": row.station_count,
                    "passengers": row.passengers,
                }
                for row in group_rows
            ],
        )

    if station_rows:
        connection.execute(
            insert(Station),
            [
                {
                    "id": row.id,
                    "source_id": row.source_id,
                    "station_code": row.station_code,
                    "group_id": row.group_id,
                    "line_id": row.line_id,
                    "name": row.name,
                    "geometry_length_m": row.geometry_length_m,
                    "geometry_status": row.geometry_status,
                }
                for row in station_rows
            ],
        )

    if components:
        connection.execute(
            insert(StationComponent),
            [
                {
                    "id": row.id,
                    "station_id": row.station_id,
                    "component_no": row.component_no,
                    "length_m": row.length_m,
                    "geometry_class": row.geometry_class,
                    "midpoint_lon": row.midpoint[0],
                    "midpoint_lat": row.midpoint[1],
                    "anchor_status": row.anchor_status,
                }
                for row in components
            ],
        )

    if line_components:
        connection.execute(
            insert(RailLineComponent),
            [
                {
                    "id": row.id,
                    "line_id": row.line_id,
                    "component_no": row.component_no,
                    "node_count": row.node_count,
                    "segment_count": row.segment_count,
                    "build_status": row.build_status,
                }
                for row in line_components
            ],
        )

    if nodes:
        connection.execute(
            insert(NetworkNode),
            [
                {
                    "id": row.id,
                    "line_id": row.line_id,
                    "lon": row.lon,
                    "lat": row.lat,
                    "topology_type": row.topology_type,
                    "creation_method": row.creation_method,
                }
                for row in nodes
            ],
        )

    if segments:
        connection.execute(
            insert(AtomicSegment),
            [
                {
                    "id": row.id,
                    "line_id": row.line_id,
                    "from_node_id": row.from_node_id,
                    "to_node_id": row.to_node_id,
                    "length_m": row.length_m,
                    "build_status": row.build_status,
                }
                for row in segments
            ],
        )

    if anchors:
        connection.execute(
            insert(StationAnchor),
            [
                {
                    "id": row.id,
                    "station_component_id": row.station_component_id,
                    "node_id": row.node_id,
                    "anchor_no": row.anchor_no,
                    "method": row.method,
                    "position_m": row.position_m,
                    "is_primary": row.is_primary,
                    "status": row.status,
                }
                for row in anchors
            ],
        )

    ranked_anchor = ranked_station_anchors_cte("ranked_anchor")
    anchor_coords = (
        select(
            Station.group_id,
            func.round(func.avg(NetworkNode.lon), 8).label("lon"),
            func.round(func.avg(NetworkNode.lat), 8).label("lat"),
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
            func.round(func.avg(StationComponent.midpoint_lon), 8).label("lon"),
            func.round(func.avg(StationComponent.midpoint_lat), 8).label("lat"),
        )
        .join(StationComponent, StationComponent.station_id == Station.id)
        .where(
            StationComponent.midpoint_lon.is_not(None),
            StationComponent.midpoint_lat.is_not(None),
        )
        .group_by(Station.group_id)
        .cte("fallback_coords")
    )
    connection.execute(
        update(StationGroup).values(
            midpoint_lon=func.coalesce(
                select(anchor_coords.c.lon)
                .where(anchor_coords.c.group_id == StationGroup.id)
                .correlate(StationGroup)
                .scalar_subquery(),
                select(fallback_coords.c.lon)
                .where(fallback_coords.c.group_id == StationGroup.id)
                .correlate(StationGroup)
                .scalar_subquery(),
            ),
            midpoint_lat=func.coalesce(
                select(anchor_coords.c.lat)
                .where(anchor_coords.c.group_id == StationGroup.id)
                .correlate(StationGroup)
                .scalar_subquery(),
                select(fallback_coords.c.lat)
                .where(fallback_coords.c.group_id == StationGroup.id)
                .correlate(StationGroup)
                .scalar_subquery(),
            ),
        )
    )

    graph_edge_has_atomic_segment_rows: list[dict[str, object]] = []
    next_graph_edge_has_atomic_segment_id = 1
    for edge in graph_edges:
        for sequence_no, (segment_id, forward) in enumerate(edge.segment_refs):
            graph_edge_has_atomic_segment_rows.append(
                {
                    "id": next_graph_edge_has_atomic_segment_id,
                    "graph_edge_id": edge.id,
                    "atomic_segment_id": segment_id,
                    "sequence_no": sequence_no,
                    "forward": forward,
                }
            )
            next_graph_edge_has_atomic_segment_id += 1

    if graph_edges:
        connection.execute(
            insert(GraphEdge),
            [
                {
                    "id": row.id,
                    "line_component_id": row.line_component_id,
                    "edge_kind": "rail",
                    "from_node_id": row.from_node_id,
                    "to_node_id": row.to_node_id,
                    "direction": row.direction,
                    "distance_m": row.distance_m,
                    "cost_s": None,
                    "status": "confirmed",
                    "source_method": "N02_topology",
                }
                for row in graph_edges
            ],
        )

    if graph_edge_has_atomic_segment_rows:
        connection.execute(
            insert(GraphEdgeHasAtomicSegment),
            graph_edge_has_atomic_segment_rows,
        )

    station_connection_has_graph_edge_rows: list[dict[str, object]] = []
    next_station_connection_has_graph_edge_id = 1
    for conn_row in connections:
        for sequence_no, (edge_id, forward) in enumerate(conn_row.edge_refs):
            station_connection_has_graph_edge_rows.append(
                {
                    "id": next_station_connection_has_graph_edge_id,
                    "station_connection_id": conn_row.id,
                    "graph_edge_id": edge_id,
                    "sequence_no": sequence_no,
                    "forward": forward,
                }
            )
            next_station_connection_has_graph_edge_id += 1

    if connections:
        connection.execute(
            insert(StationConnection),
            [
                {
                    "id": row.id,
                    "line_component_id": row.line_component_id,
                    "from_anchor_id": row.from_anchor_id,
                    "to_anchor_id": row.to_anchor_id,
                    "direction": row.direction,
                    "from_station_offset_m": row.from_station_offset_m,
                    "to_station_offset_m": row.to_station_offset_m,
                    "gap_length_m": row.gap_length_m,
                    "distance_m": row.distance_m,
                    "path_status": "confirmed",
                }
                for row in connections
            ],
        )

    if station_connection_has_graph_edge_rows:
        connection.execute(
            insert(StationConnectionHasGraphEdge),
            station_connection_has_graph_edge_rows,
        )

    build_and_write_operational_network(connection)


def validate_database(connection: Connection) -> None:
    foreign_key_errors = check_foreign_keys(connection)
    if foreign_key_errors:
        raise RuntimeError(f"外部キー検査に失敗しました: {foreign_key_errors[:5]}")

    shinkansen_rows = connection.execute(
        select(RailLine.id, RailLine.name).where(
            RailLine.provider_type_code == "1"
        )
    ).all()
    if shinkansen_rows:
        raise RuntimeError(f"新幹線データが除去されていません: {shinkansen_rows[:5]}")

    station_source_errors = connection.execute(
        select(Station.id).where(func.trim(Station.source_id) == "")
    ).all()
    if station_source_errors:
        raise RuntimeError(
            f"station.source_id が空です: {station_source_errors[:5]}"
        )

    invalid_passenger_rows = connection.execute(
        select(StationGroup.id, StationGroup.passengers).where(
            StationGroup.passengers < 0
        )
    ).all()
    if invalid_passenger_rows:
        raise RuntimeError(
            "station_group.passengers が負数です: "
            f"{invalid_passenger_rows[:5]}"
        )

    segment_sum = func.coalesce(func.sum(AtomicSegment.length_m), 0)
    edge_errors = connection.execute(
        select(GraphEdge.id, GraphEdge.distance_m, segment_sum)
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
    ).all()
    if edge_errors:
        raise RuntimeError(f"graph_edge 距離検査に失敗しました: {edge_errors[:5]}")

    expected_conn_distance = (
        StationConnection.from_station_offset_m
        + StationConnection.gap_length_m
        + StationConnection.to_station_offset_m
    )
    connection_errors = connection.execute(
        select(
            StationConnection.id,
            StationConnection.distance_m,
            expected_conn_distance,
        ).where(
            func.abs(StationConnection.distance_m - expected_conn_distance) > 0.001
        )
    ).all()
    if connection_errors:
        raise RuntimeError(
            f"station_connection 距離検査に失敗しました: {connection_errors[:5]}"
        )

    connection_path_errors: list[int] = []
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
    edge_path_stmt = (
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
        edge_rows = connection.execute(
            edge_path_stmt, {"connection_id": connection_id}
        ).all()
        current = expected_start
        valid = bool(edge_rows)
        for expected_sequence, (sequence_no, forward, from_node, to_node) in enumerate(
            edge_rows
        ):
            start, end = (from_node, to_node) if forward else (to_node, from_node)
            if sequence_no != expected_sequence or start != current:
                valid = False
                break
            current = end
        if not valid or current != expected_end:
            connection_path_errors.append(connection_id)
    if connection_path_errors:
        raise RuntimeError(
            "station_connection_has_graph_edge 連続性検査に失敗しました: "
            f"{connection_path_errors[:5]}"
        )

    forbidden_direction_errors = connection.execute(
        select(
            StationConnection.id,
            StationConnectionHasGraphEdge.sequence_no,
            GraphEdge.id,
            GraphEdge.direction,
            StationConnectionHasGraphEdge.forward,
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
    ).all()
    if forbidden_direction_errors:
        raise RuntimeError(
            "station_connection が graph_edge の単向制約に違反しています: "
            f"{forbidden_direction_errors[:5]}"
        )

    non_forward_connections = connection.execute(
        select(StationConnection.id, StationConnection.direction).where(
            StationConnection.direction != "forward"
        )
    ).all()
    if non_forward_connections:
        raise RuntimeError(
            "station_connection は from->to の有向レコードで保存してください: "
            f"{non_forward_connections[:5]}"
        )

    reverse_conn = aliased(StationConnection, name="reverse")
    missing_reverse_connections = connection.execute(
        select(
            StationConnection.id,
            StationConnection.from_anchor_id,
            StationConnection.to_anchor_id,
        ).where(
            ~exists(
                select(literal(1)).where(
                    reverse_conn.from_anchor_id == StationConnection.to_anchor_id,
                    reverse_conn.to_anchor_id == StationConnection.from_anchor_id,
                )
            )
        )
    ).all()
    if missing_reverse_connections:
        raise RuntimeError(
            "station_connection の逆方向レコードがありません: "
            f"{missing_reverse_connections[:5]}"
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
    internal_station_errors = connection.execute(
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
    ).all()
    if internal_station_errors:
        raise RuntimeError(
            "station_connection が途中の駅を通過しています: "
            f"{internal_station_errors[:5]}"
        )
