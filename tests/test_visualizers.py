"""Unit tests for dual-mode population visualizer and network DB validator."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path

from population_data.build import build_database
from population_data.build_economic import build_economic_database
from population_data.economic_schema import connect_economic_database
from population_data.schema import connect_database as connect_residents_database
from visualizers.network_db import render_html as render_network_html
from visualizers.palettes import export_palette_12, export_station_type_palette
from visualizers.population import (
    html_document,
    validate_economic_database,
    validate_residents_database,
)
from visualizers.scales import (
    compute_clipped_voronoi_mercator,
    compute_linear_scale,
    compute_nationwide_log_scale,
    mercator_project,
)


def test_population_visualizer_validators_and_dual_mode_html(tmp_path: Path) -> None:
    res_raw = tmp_path / "res_raw"
    res_raw.mkdir()
    with zipfile.ZipFile(res_raw / "tblT001142Q5339.zip", "w") as zf:
        zf.writestr(
            "tblT001142Q5339.txt",
            (
                "KEY_CODE,HTKSYORI,HTKSAKI,GASSAN,T001142001\n"
                ",,,,人口（総数）\n"
                "5339461111,0,,,420\n"
            ).encode("cp932"),
        )
    res_db = tmp_path / "residents_mesh.sqlite"
    build_database(res_raw, res_db)

    econ_raw = tmp_path / "econ_raw"
    econ_raw.mkdir()
    with zipfile.ZipFile(econ_raw / "tblT001162H5339.zip", "w") as zf:
        zf.writestr(
            "tblT001162H5339.txt",
            "KEY_CODE,T001162022\n,従業者数\n533946111,880\n".encode("cp932"),
        )
    econ_db = tmp_path / "economic_mesh.sqlite"
    build_economic_database(econ_raw, econ_db)

    with connect_residents_database(res_db) as rcon:
        res_checks = validate_residents_database(rcon)
        assert all(c.level == "OK" for c in res_checks)

    with connect_economic_database(econ_db) as econ:
        econ_checks = validate_economic_database(econ)
        assert all(c.level == "OK" for c in econ_checks)

    html = html_document(
        {
            "bounds": [139.0, 35.0, 140.0, 36.0],
            "rawBounds": [139.05, 35.05, 139.95, 35.95],
            "bufferM": 5000.0,
            "tokyoGroupCount": 1,
            "residents": [["5339461111", 420]],
            "employees": [["533946111", 880]],
            "rails": [],
            "stations": [[139.5, 35.5, "テスト駅", 1]],
        }
    )
    assert 'id="modeBar"' in html
    assert 'data-mode="residents"' in html
    assert 'data-mode="employees"' in html
    assert "12段階カラー区分" in html
    assert "ctx.strokeStyle = '#000000';" in html
    assert 'id="scaleBar" class="map-scale-bar"' in html
    assert ".map-scale-bar {" in html
    assert "function createMapScaleBar(" in html
    assert "equirectangularMetersPerPixel(" in html


def test_nationwide_log_scale_clamps_tails_and_is_geometric() -> None:
    # Include extreme bottom/top outliers plus a 0 that must be ignored
    values = [0.0, 0.01] + [float(i) for i in range(10, 1010)] + [999999.0]
    scale = compute_nationwide_log_scale(values, num_tiers=12, integer_breaks=False)
    assert scale["sampleCount"] == 1002
    assert 15.0 <= scale["min"] <= 25.0
    assert 1000.0 <= scale["max"] <= 1010.0
    assert len(scale["breaks"]) == 12
    assert len(scale["ticks"]) == 5
    # Consecutive ratios must match the computed geometric ratio
    for a, b in zip(scale["breaks"], scale["breaks"][1:]):
        assert math.isclose(b / a, scale["ratio"], rel_tol=1e-3)

    int_scale = compute_nationwide_log_scale(
        [1, 1, 2, 5, 20, 100, 500, 2000], num_tiers=12, integer_breaks=True
    )
    assert int_scale["kind"] == "log"
    assert len(int_scale["breaks"]) == 12
    assert all(isinstance(v, int) for v in int_scale["breaks"])
    assert all(a < b for a, b in zip(int_scale["breaks"], int_scale["breaks"][1:]))

    lin_scale = compute_linear_scale(
        [1e-5 * i for i in range(1, 101)], num_tiers=12
    )
    assert lin_scale["kind"] == "linear"
    assert len(lin_scale["breaks"]) == 12
    assert len(lin_scale["ticks"]) == 5
    assert "e-" in lin_scale["ticks"][0]
    diffs = [b - a for a, b in zip(lin_scale["breaks"], lin_scale["breaks"][1:])]
    for d in diffs:
        assert math.isclose(d, lin_scale["step"], rel_tol=1e-2)


def test_clipped_voronoi_mercator_non_overlapping_and_capped() -> None:
    # Two adjacent Tokyo stations (~500 m apart) + one isolated station (~20 km away)
    sites = {
        1: (139.7670, 35.6812),
        2: (139.7725, 35.6812),
        3: (139.9500, 35.6812),
    }
    polys = compute_clipped_voronoi_mercator(sites, radius_m=2000.0, circle_segments=20)
    assert set(polys.keys()) == {1, 2, 3}
    # Isolated station keeps full 20-gon
    assert len(polys[3]) == 40

    p1 = mercator_project(*sites[1])
    p2 = mercator_project(*sites[2])
    mid_x = 0.5 * (p1[0] + p2[0])

    # Every vertex of cell 1 must stay on site 1's side of the perpendicular bisector
    xs1 = polys[1][0::2]
    xs2 = polys[2][0::2]
    assert max(xs1) <= mid_x + 1e-7
    assert min(xs2) >= mid_x - 1e-7


def test_network_visualizer_html_includes_population_mode_and_popover() -> None:
    html = render_network_html(
        {
            "bounds": [139.7, 35.6, 139.8, 35.7],
            "counts": {"lines": 1, "op_lines": 1, "edges": 0, "stations": 0, "junctions": 0},
            "lines": [],
            "op_lines": [],
            "edges": [],
            "stations": [],
            "junctions": [],
            "connections": [],
            "legacy_connections": [],
            "voronoi": {
                "radius_m": 2000.0,
                "scales": {
                    "residents": compute_nationwide_log_scale([100.0, 50000.0]),
                    "employees": compute_nationwide_log_scale([50.0, 100000.0]),
                    "betweenness": compute_nationwide_log_scale([1e-4, 1e-1]),
                    "harmonic": compute_linear_scale([2e-5, 5e-4]),
                },
                "scales_by_region": {
                    "all": {
                        "residents": compute_nationwide_log_scale([100.0, 50000.0]),
                        "employees": compute_nationwide_log_scale([50.0, 100000.0]),
                        "betweenness": compute_nationwide_log_scale([1e-4, 1e-1]),
                        "harmonic": compute_linear_scale([2e-5, 5e-4]),
                    },
                    "tokyo": {
                        "residents": compute_nationwide_log_scale([500.0, 80000.0]),
                        "employees": compute_nationwide_log_scale([200.0, 400000.0]),
                        "betweenness": compute_nationwide_log_scale([2e-4, 1e-1]),
                        "harmonic": compute_linear_scale([2e-5, 5.2e-4]),
                    },
                    "kinki": {
                        "residents": compute_nationwide_log_scale([200.0, 65000.0]),
                        "employees": compute_nationwide_log_scale([80.0, 250000.0]),
                        "betweenness": compute_nationwide_log_scale([9e-5, 7e-2]),
                        "harmonic": compute_linear_scale([1.5e-5, 4.2e-4]),
                    },
                },
                "groups": [],
            },
        }
    )
    assert 'data-mode="passengers"' in html
    assert 'data-mode="centrality"' in html
    assert 'data-mode="population"' in html
    assert 'data-mode="detour"' in html
    assert 'data-mode="typology"' in html
    assert ">駅・接続</button>" in html
    assert ">路線</button>" in html
    assert ">乗降客数</button>" in html
    assert "構造中心性<span" in html
    assert "迂回コスト<span" in html
    assert ">駅類型</button>" in html
    slider_html = html[html.index('id="mode-slider"') :]
    order_positions = [
        slider_html.index('data-mode="station"'),
        slider_html.index('data-mode="route"'),
        slider_html.index('data-mode="passengers"'),
        slider_html.index('data-mode="centrality"'),
        slider_html.index('data-mode="population"'),
        slider_html.index('data-mode="detour"'),
        slider_html.index('data-mode="typology"'),
    ]
    assert order_positions == sorted(order_positions)
    assert 'id="mode-cent-btn"' in html
    assert 'id="mode-detour-btn"' in html
    assert 'id="mode-type-btn"' in html
    assert "const STATION_TYPES =" in html
    assert "駅・接続モード" not in html
    assert "路線モード" not in html
    assert 'id="pop-popover"' in html
    assert 'id="cent-popover"' in html
    assert 'id="detour-popover"' in html
    for metric in (
        "residents",
        "employees",
        "betweenness",
        "harmonic",
        "efficiency_loss",
        "detour_ratio",
        "cutoff_loss",
        "disconnect",
    ):
        assert f'data-metric="{metric}"' in html
    assert 'id="legend-voronoi"' in html
    assert ".mode-sub-tag {\n  display: none;" in html
    assert ".mode-option.active .mode-sub-tag {\n  display: inline-block;" in html
    assert ".mode-slider {\n  position: relative;\n  display: inline-flex;" in html
    assert "function updateModeSliderThumb" in html
    assert 'id="scale-bar"' in html
    assert ".map-scale-bar {" in html
    assert "function createMapScaleBar(" in html
    assert "mercatorMetersPerPixel(" in html
    assert "const PALETTE_12 =" in html
    assert "scales_by_region" in html

    palette = export_palette_12()
    assert len(palette["rgb"]) == 12
    assert len(palette["hex"]) == 12
    assert len(palette["rgba"]) == 12
    assert palette["hex"][0] == "#132042"
    assert palette["hex"][-1] == "#ff4076"

    type_palette = export_station_type_palette()
    assert len(type_palette) == 5
    assert [item["id"] for item in type_palette] == [1, 2, 3, 4, 5]
