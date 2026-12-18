"""SQLAlchemy Declarative ORM models for ``rail_network.sqlite`` (schema v8)."""

from __future__ import annotations

from sqlalchemy import (
    CTE,
    CheckConstraint,
    ForeignKey,
    Index,
    UniqueConstraint,
    func,
    select,
)
from sqlalchemy.dialects.sqlite import INTEGER, REAL, TEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class RailBase(DeclarativeBase):
    """Declarative base for the 16 research-core railway network tables."""


class RailLine(RailBase):
    __tablename__ = "rail_line"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    railway_type_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    provider_type_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    name: Mapped[str] = mapped_column(TEXT, nullable=False)
    operator_name: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "railway_type_code",
            "provider_type_code",
            "name",
            "operator_name",
        ),
    )


class RailLineComponent(RailBase):
    __tablename__ = "rail_line_component"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line.id"), nullable=False
    )
    component_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    node_count: Mapped[int] = mapped_column(INTEGER, nullable=False)
    segment_count: Mapped[int] = mapped_column(INTEGER, nullable=False)
    build_status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (UniqueConstraint("line_id", "component_no"),)


class StationGroup(RailBase):
    __tablename__ = "station_group"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    group_code: Mapped[str] = mapped_column(TEXT, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    station_count: Mapped[int] = mapped_column(INTEGER, nullable=False)
    region: Mapped[str | None] = mapped_column(TEXT)
    midpoint_lon: Mapped[float | None] = mapped_column(REAL)
    midpoint_lat: Mapped[float | None] = mapped_column(REAL)
    station_type: Mapped[int | None] = mapped_column(INTEGER)
    passengers: Mapped[int | None] = mapped_column(INTEGER)
    residents: Mapped[float | None] = mapped_column(REAL)
    employees: Mapped[float | None] = mapped_column(REAL)
    regional_betweenness_centrality: Mapped[float | None] = mapped_column(REAL)
    regional_harmonic_centrality: Mapped[float | None] = mapped_column(REAL)
    regional_efficiency_loss: Mapped[float | None] = mapped_column(REAL)
    regional_detour_ratio: Mapped[float | None] = mapped_column(REAL)
    regional_cutoff_loss_ratio: Mapped[float | None] = mapped_column(REAL)
    regional_disconnect_ratio: Mapped[float | None] = mapped_column(REAL)

    __table_args__ = (
        CheckConstraint(region.in_(("tokyo", "kinki"))),
        CheckConstraint(station_type.is_(None) | (station_type >= 1)),
        CheckConstraint(passengers.is_(None) | (passengers >= 0)),
        CheckConstraint(residents.is_(None) | (residents >= 0)),
        CheckConstraint(employees.is_(None) | (employees >= 0)),
        Index("idx_station_group_region", region),
    )


class Station(RailBase):
    __tablename__ = "station"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    source_id: Mapped[str] = mapped_column(TEXT, nullable=False, unique=True)
    station_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    group_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_group.id"), nullable=False
    )
    line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(TEXT, nullable=False)
    geometry_length_m: Mapped[float] = mapped_column(REAL, nullable=False)
    geometry_status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        Index("idx_station_group", group_id),
        Index("idx_station_line", line_id),
    )


class StationComponent(RailBase):
    __tablename__ = "station_component"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    station_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station.id"), nullable=False
    )
    component_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    length_m: Mapped[float] = mapped_column(REAL, nullable=False)
    geometry_class: Mapped[str] = mapped_column(TEXT, nullable=False)
    midpoint_lon: Mapped[float | None] = mapped_column(REAL)
    midpoint_lat: Mapped[float | None] = mapped_column(REAL)
    anchor_status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (UniqueConstraint("station_id", "component_no"),)


class NetworkNode(RailBase):
    __tablename__ = "network_node"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line.id"), nullable=False
    )
    lon: Mapped[float] = mapped_column(REAL, nullable=False)
    lat: Mapped[float] = mapped_column(REAL, nullable=False)
    topology_type: Mapped[str] = mapped_column(TEXT, nullable=False)
    creation_method: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (Index("idx_node_topology_type", topology_type),)


class AtomicSegment(RailBase):
    __tablename__ = "atomic_segment"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line.id"), nullable=False
    )
    from_node_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("network_node.id"), nullable=False
    )
    to_node_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("network_node.id"), nullable=False
    )
    length_m: Mapped[float] = mapped_column(REAL, nullable=False)
    build_status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        CheckConstraint(length_m > 0),
        CheckConstraint(from_node_id != to_node_id),
        UniqueConstraint("line_id", "from_node_id", "to_node_id"),
    )


class StationAnchor(RailBase):
    __tablename__ = "station_anchor"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    station_component_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_component.id"), nullable=False
    )
    node_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("network_node.id"), nullable=False
    )
    anchor_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    method: Mapped[str] = mapped_column(TEXT, nullable=False)
    position_m: Mapped[float | None] = mapped_column(REAL)
    is_primary: Mapped[int] = mapped_column(INTEGER, nullable=False)
    status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        CheckConstraint(is_primary.in_((0, 1))),
        UniqueConstraint("station_component_id", "anchor_no"),
        Index("idx_anchor_node", node_id),
    )


class GraphEdge(RailBase):
    __tablename__ = "graph_edge"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_component_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line_component.id"), nullable=False
    )
    edge_kind: Mapped[str] = mapped_column(TEXT, nullable=False)
    from_node_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("network_node.id"), nullable=False
    )
    to_node_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("network_node.id"), nullable=False
    )
    direction: Mapped[str] = mapped_column(TEXT, nullable=False)
    distance_m: Mapped[float] = mapped_column(REAL, nullable=False)
    cost_s: Mapped[float | None] = mapped_column(REAL)
    status: Mapped[str] = mapped_column(TEXT, nullable=False)
    source_method: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        CheckConstraint(edge_kind.in_(("rail", "transfer"))),
        CheckConstraint(direction.in_(("both", "forward", "backward"))),
        CheckConstraint(distance_m >= 0),
        Index("idx_graph_edge_component", line_component_id),
    )


class GraphEdgeHasAtomicSegment(RailBase):
    __tablename__ = "graph_edge_has_atomic_segment"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    graph_edge_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("graph_edge.id"), nullable=False
    )
    atomic_segment_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("atomic_segment.id"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    forward: Mapped[int] = mapped_column(INTEGER, nullable=False)

    __table_args__ = (
        CheckConstraint(forward.in_((0, 1))),
        UniqueConstraint("graph_edge_id", "sequence_no"),
        Index("idx_graph_edge_has_atomic_segment_atomic", atomic_segment_id),
    )


class StationConnection(RailBase):
    __tablename__ = "station_connection"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_component_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("rail_line_component.id"), nullable=False
    )
    from_anchor_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_anchor.id"), nullable=False
    )
    to_anchor_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_anchor.id"), nullable=False
    )
    direction: Mapped[str] = mapped_column(TEXT, nullable=False)
    from_station_offset_m: Mapped[float] = mapped_column(REAL, nullable=False)
    to_station_offset_m: Mapped[float] = mapped_column(REAL, nullable=False)
    gap_length_m: Mapped[float] = mapped_column(REAL, nullable=False)
    distance_m: Mapped[float] = mapped_column(REAL, nullable=False)
    path_status: Mapped[str] = mapped_column(TEXT, nullable=False)

    __table_args__ = (
        CheckConstraint(direction == "forward"),
        CheckConstraint(from_station_offset_m >= 0),
        CheckConstraint(to_station_offset_m >= 0),
        CheckConstraint(gap_length_m >= 0),
        CheckConstraint(distance_m >= 0),
        CheckConstraint(from_anchor_id != to_anchor_id),
        UniqueConstraint("from_anchor_id", "to_anchor_id"),
        Index("idx_connection_component", line_component_id),
    )


class StationConnectionHasGraphEdge(RailBase):
    __tablename__ = "station_connection_has_graph_edge"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    station_connection_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_connection.id"), nullable=False
    )
    graph_edge_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("graph_edge.id"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    forward: Mapped[int] = mapped_column(INTEGER, nullable=False)

    __table_args__ = (
        CheckConstraint(forward.in_((0, 1))),
        UniqueConstraint("station_connection_id", "sequence_no"),
        Index("idx_station_connection_has_graph_edge_graph", graph_edge_id),
    )


class OperationalLine(RailBase):
    __tablename__ = "operational_line"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    line_code: Mapped[str] = mapped_column(TEXT, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(TEXT, nullable=False)
    operator_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    line_color: Mapped[str | None] = mapped_column(TEXT)
    service_kind: Mapped[str] = mapped_column(TEXT, nullable=False)
    is_loop: Mapped[int] = mapped_column(INTEGER, nullable=False)
    station_count: Mapped[int] = mapped_column(INTEGER, nullable=False)
    total_distance_m: Mapped[float] = mapped_column(REAL, nullable=False)

    __table_args__ = (
        CheckConstraint(is_loop.in_((0, 1))),
        CheckConstraint(station_count >= 0),
        CheckConstraint(total_distance_m >= 0),
    )


class OperationalLineStop(RailBase):
    __tablename__ = "operational_line_stop"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    operational_line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("operational_line.id"), nullable=False
    )
    stop_sequence: Mapped[int] = mapped_column(INTEGER, nullable=False)
    station_anchor_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("station_anchor.id"), nullable=False
    )
    stop_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    pref_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    cumulative_distance_m: Mapped[float] = mapped_column(REAL, nullable=False)

    __table_args__ = (
        CheckConstraint(cumulative_distance_m >= 0),
        UniqueConstraint("operational_line_id", "stop_sequence"),
        Index("idx_operational_stop_line", operational_line_id),
        Index("idx_operational_stop_anchor", station_anchor_id),
        Index("idx_operational_stop_pref", pref_code),
    )


class OperationalEdge(RailBase):
    __tablename__ = "operational_edge"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    operational_line_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("operational_line.id"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    from_stop_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("operational_line_stop.id"), nullable=False
    )
    to_stop_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("operational_line_stop.id"), nullable=False
    )
    direction: Mapped[str] = mapped_column(TEXT, nullable=False)
    distance_m: Mapped[float] = mapped_column(REAL, nullable=False)
    cost_s: Mapped[float] = mapped_column(REAL, nullable=False)
    skipped_station_count: Mapped[int] = mapped_column(INTEGER, nullable=False)

    __table_args__ = (
        CheckConstraint(direction == "forward"),
        CheckConstraint(distance_m >= 0),
        CheckConstraint(cost_s >= 0),
        CheckConstraint(skipped_station_count >= 0),
        CheckConstraint(from_stop_id != to_stop_id),
        Index("idx_operational_edge_line", operational_line_id),
        Index("idx_operational_edge_stops", from_stop_id, to_stop_id),
    )


class OperationalEdgeHasGraphEdge(RailBase):
    __tablename__ = "operational_edge_has_graph_edge"

    id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    operational_edge_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("operational_edge.id"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(INTEGER, nullable=False)
    graph_edge_id: Mapped[int] = mapped_column(
        INTEGER, ForeignKey("graph_edge.id"), nullable=False
    )
    forward: Mapped[int] = mapped_column(INTEGER, nullable=False)

    __table_args__ = (
        CheckConstraint(forward.in_((0, 1))),
        UniqueConstraint("operational_edge_id", "sequence_no"),
        Index("idx_operational_edge_has_ge_edge", operational_edge_id),
        Index("idx_operational_edge_has_ge_graph", graph_edge_id),
    )


TABLE_MODELS: dict[str, type[RailBase]] = {
    "rail_line": RailLine,
    "rail_line_component": RailLineComponent,
    "station_group": StationGroup,
    "station": Station,
    "station_component": StationComponent,
    "network_node": NetworkNode,
    "atomic_segment": AtomicSegment,
    "station_anchor": StationAnchor,
    "graph_edge": GraphEdge,
    "graph_edge_has_atomic_segment": GraphEdgeHasAtomicSegment,
    "station_connection": StationConnection,
    "station_connection_has_graph_edge": StationConnectionHasGraphEdge,
    "operational_line": OperationalLine,
    "operational_line_stop": OperationalLineStop,
    "operational_edge": OperationalEdge,
    "operational_edge_has_graph_edge": OperationalEdgeHasGraphEdge,
}


def ranked_station_anchors_cte(name: str = "ranked_anchor") -> CTE:
    """Return CTE ranking each station's anchors by primary flag and sequence."""
    return (
        select(
            StationAnchor.id.label("anchor_id"),
            StationAnchor.node_id,
            StationComponent.station_id,
            func.row_number()
            .over(
                partition_by=StationComponent.station_id,
                order_by=(
                    StationAnchor.is_primary.desc(),
                    StationComponent.component_no,
                    StationAnchor.anchor_no,
                ),
            )
            .label("rank_no"),
        )
        .join(
            StationComponent,
            StationComponent.id == StationAnchor.station_component_id,
        )
        .cte(name)
    )
