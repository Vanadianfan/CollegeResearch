"""Unit tests for rail_data build, geometry, passengers, and schema contracts."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from sqlalchemy import inspect

from rail_data.build.builder import build_database_model
from rail_data.build.corrections import build_group_merge_map, load_corrections
from rail_data.build.geometry import midpoint_along, polyline_length, segment_length
from rail_data.build.models import (
    AppliedMergeGroupCorrection,
    MergeGroupCorrection,
    RawPassengerStation,
    RawSection,
    RawStation,
    RouteKey,
)
from rail_data.build.passenger_validation import validate_station_group_passengers
from rail_data.build.passengers import apply_group_passengers
from rail_data.build.persistence import create_schema
from rail_data.build.source import parse_n02
from rail_data.schema import StationGroup, validate_database_schema
from shared.db import create_sqlite_engine


def test_parse_n02_repairs_known_corrupted_station_labels(tmp_path: Path) -> None:
    xml_path = tmp_path / "mini_n02.xml"
    xml_path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<ksj:Dataset xmlns:gml="http://www.opengis.net/gml/3.2"
             xmlns:ksj="http://nlftp.mlit.go.jp/ksj/schemas/ksj-app"
             xmlns:xlink="http://www.w3.org/1999/xlink">
  <gml:Curve gml:id="cv_1">
    <gml:segments>
      <gml:LineStringSegment>
        <gml:posList>35.7160 139.7360 35.7180 139.7380</gml:posList>
      </gml:LineStringSegment>
    </gml:segments>
  </gml:Curve>
  <ksj:RailroadSection gml:id="rs_1">
    <ksj:location xlink:href="#cv_1"/>
    <ksj:railwayType>12</ksj:railwayType>
    <ksj:serviceProviderType>4</ksj:serviceProviderType>
    <ksj:railwayLineName>丸ノ内線</ksj:railwayLineName>
    <ksj:operationCompany>東京地下鉄</ksj:operationCompany>
  </ksj:RailroadSection>
  <ksj:Station gml:id="st_1">
    <ksj:location xlink:href="#cv_1"/>
    <ksj:railwayType>12</ksj:railwayType>
    <ksj:serviceProviderType>4</ksj:serviceProviderType>
    <ksj:railwayLineName>丸ノ内線</ksj:railwayLineName>
    <ksj:operationCompany>東京地下鉄</ksj:operationCompany>
    <ksj:stationName>??J</ksj:stationName>
    <ksj:stationCode>003484</ksj:stationCode>
    <ksj:groupCode>003484</ksj:groupCode>
  </ksj:Station>
  <ksj:Station gml:id="st_2">
    <ksj:location xlink:href="#cv_1"/>
    <ksj:railwayType>12</ksj:railwayType>
    <ksj:serviceProviderType>4</ksj:serviceProviderType>
    <ksj:railwayLineName>小田原線</ksj:railwayLineName>
    <ksj:operationCompany>小田急電鉄</ksj:operationCompany>
    <ksj:stationName>壓c</ksj:stationName>
    <ksj:stationCode>005146</ksj:stationCode>
    <ksj:groupCode>005146</ksj:groupCode>
  </ksj:Station>
</ksj:Dataset>
""",
        encoding="utf-8",
    )
    curves, _sections, stations = parse_n02(xml_path)
    assert "cv_1" in curves
    by_code = {s.station_code: s.name for s in stations}
    assert by_code["003484"] == "茗荷谷"
    assert by_code["005146"] == "螢田"


def test_geometry_length_and_midpoint() -> None:
    pts = [(139.7000, 35.6800), (139.7100, 35.6800), (139.7200, 35.6800)]
    seg1 = segment_length(pts[0], pts[1])
    seg2 = segment_length(pts[1], pts[2])
    total = polyline_length(pts)
    assert math.isclose(total, seg1 + seg2, rel_tol=1e-9)
    mid, _idx, _ratio, half_length = midpoint_along(pts)
    assert math.isclose(half_length, total / 2, rel_tol=1e-9)
    assert math.isclose(mid[0], 139.7100, abs_tol=1e-5)
    assert math.isclose(mid[1], 35.6800, abs_tol=1e-5)


def test_topology_model_and_fail_closed_passengers(tmp_path: Path) -> None:
    rk = RouteKey("11", "2", "テスト線", "テスト鉄道")
    # Three-point line with two stations overlapping the two ends
    curves = {
        "sec_a_c": [[(139.7000, 35.6800), (139.7020, 35.6800)]],
        "sec_gap_c": [[(139.7020, 35.6800), (139.7180, 35.6800)]],
        "sec_b_c": [[(139.7180, 35.6800), (139.7200, 35.6800)]],
        "st_a_c": [[(139.7000, 35.6800), (139.7020, 35.6800)]],
        "st_b_c": [[(139.7180, 35.6800), (139.7200, 35.6800)]],
    }
    sections = [
        RawSection("sec_a", "sec_a_c", rk),
        RawSection("sec_gap", "sec_gap_c", rk),
        RawSection("sec_b", "sec_b_c", rk),
    ]
    stations = [
        RawStation("st_a", "st_a_c", rk, "駅A", "000001", "000001", ["sec_a"]),
        RawStation("st_b", "st_b_c", rk, "駅B", "000002", "000002", ["sec_b"]),
    ]

    model = build_database_model(
        curves, sections, stations, selected_line_names=None, point_tolerance=5e-8, corrections=[]
    )
    connections = model["connections"]
    assert len(connections) == 2  # A->B and B->A as forward rows
    for conn in connections:
        assert conn.direction == "forward"
        assert math.isclose(
            conn.distance_m,
            conn.from_station_offset_m + conn.gap_length_m + conn.to_station_offset_m,
            abs_tol=1e-6,
        )

    # S12 fail-closed rules:
    # - group 000001: primary (1,1)=1200 + duplicate2 (2,1)=9999 -> must sum ONLY primary = 1200
    # - group 000002: primary nonpublic (1,3)=None -> must store None (NULL)
    s12_stations = [
        RawPassengerStation("s12_1", "st_a_c", rk, "駅A", "000001", "000001", "1", "1", 1200),
        RawPassengerStation("s12_2", "st_a_c", rk, "駅A", "000001", "000001", "2", "1", 9999),
        RawPassengerStation("s12_3", "st_b_c", rk, "駅B", "000002", "000002", "1", "3", None),
    ]
    summary = apply_group_passengers(model, curves, stations, curves, s12_stations)
    assert summary.available_group_count == 1
    assert summary.incomplete_group_count == 1

    groups_by_code = {g.group_code: g for g in model["group_rows"]}
    assert groups_by_code["000001"].passengers == 1200
    assert groups_by_code["000002"].passengers is None

    # Verify schema creation & independent passenger reverse validation on SQLite
    db_path = tmp_path / "mini_rail.sqlite"
    engine = create_sqlite_engine(db_path, foreign_keys=True)
    try:
        with engine.begin() as con:
            create_schema(con)
            validate_database_schema(con)
            sg_cols = [c["name"] for c in inspect(con).get_columns("station_group")]
            assert sg_cols.index("station_type") == sg_cols.index("midpoint_lat") + 1
            assert sg_cols.index("passengers") == sg_cols.index("station_type") + 1
            con.execute(
                StationGroup.__table__.insert(),
                [
                    {
                        "id": g.id,
                        "group_code": g.group_code,
                        "display_name": g.display_name,
                        "station_count": g.station_count,
                        "passengers": g.passengers,
                    }
                    for g in model["group_rows"]
                ],
            )
            val_summary = validate_station_group_passengers(
                con, curves, stations, curves, s12_stations
            )
            assert val_summary.numeric_group_count == 1
            assert val_summary.null_group_count == 1
    finally:
        engine.dispose()


def test_merge_group_correction_parsing_build_and_passenger_validation(
    tmp_path: Path,
) -> None:
    corr_path = tmp_path / "correction.txt"
    corr_path.write_text(
        """
# Merge detached duplicate2024=2 platform back into main station group
MG 003390 003379  # 池袋
""",
        encoding="utf-8",
    )
    corrections = load_corrections(corr_path)
    assert len(corrections) == 1
    assert isinstance(corrections[0], MergeGroupCorrection)
    assert corrections[0].target_group_code == "003390"
    assert corrections[0].source_group_codes == ("003379",)
    assert build_group_merge_map(corrections) == {"003379": "003390"}

    # Reject chained/conflicting MG directives
    bad_corr = tmp_path / "bad_correction.txt"
    bad_corr.write_text("MG 003390 003379\nMG 003379 003380\n", encoding="utf-8")
    with pytest.raises(ValueError, match="既に別の MG"):
        load_corrections(bad_corr)

    rk_main = RouteKey("12", "4", "丸ノ内線", "東京地下鉄")
    rk_sub = RouteKey("12", "4", "副都心線", "東京地下鉄")
    curves = {
        "c_main": [[(139.7100, 35.7295), (139.7110, 35.7295)]],
        "c_sub": [[(139.7070, 35.7305), (139.7080, 35.7305)]],
    }
    sections = [
        RawSection("rs_1", "c_main", rk_main),
        RawSection("rs_2", "c_sub", rk_sub),
    ]
    stations = [
        RawStation("st_1", "c_main", rk_main, "池袋", "003390", "003390", ["rs_1"]),
        RawStation("st_2", "c_sub", rk_sub, "池袋", "003379", "003379", ["rs_2"]),
    ]

    model = build_database_model(
        curves,
        sections,
        stations,
        selected_line_names=None,
        point_tolerance=5e-8,
        corrections=corrections,
    )
    group_rows = model["group_rows"]
    assert len(group_rows) == 1
    assert group_rows[0].group_code == "003390"
    assert group_rows[0].station_count == 2
    assert len({s.group_id for s in model["station_rows"]}) == 1
    assert any(
        isinstance(c, AppliedMergeGroupCorrection) and c.reassigned_station_count == 1
        for c in model["applied_corrections"]
    )

    s12_stations = [
        RawPassengerStation("s12_main", "c_main", rk_main, "池袋", "003390", "003390", "1", "1", 500000),
        RawPassengerStation("s12_sub", "c_sub", rk_sub, "池袋", "003379", "003379", "2", "1", 0),
    ]
    agg = apply_group_passengers(model, curves, stations, curves, s12_stations)
    assert agg.available_group_count == 1
    assert group_rows[0].passengers == 500000

    db_path = tmp_path / "merged_rail.sqlite"
    engine = create_sqlite_engine(db_path, foreign_keys=True)
    try:
        with engine.begin() as con:
            create_schema(con)
            con.execute(
                StationGroup.__table__.insert(),
                [
                    {
                        "id": g.id,
                        "group_code": g.group_code,
                        "display_name": g.display_name,
                        "station_count": g.station_count,
                        "passengers": g.passengers,
                    }
                    for g in group_rows
                ],
            )
            val_summary = validate_station_group_passengers(
                con,
                curves,
                stations,
                curves,
                s12_stations,
                group_code_map=model["group_code_map"],
            )
            assert val_summary.database_group_count == 1
            assert val_summary.numeric_group_count == 1
            assert val_summary.null_group_count == 0
    finally:
        engine.dispose()
