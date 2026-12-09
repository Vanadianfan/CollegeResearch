"""Unit tests for population_data mesh geometry, SQLite builders, and decayed totals."""

from __future__ import annotations

import math
import zipfile
from pathlib import Path

import pytest

from population_data.build import build_database
from population_data.build_economic import build_economic_database
from population_data.calculate import (
    calculate_group_decayed_totals,
    compute_weight,
    load_economic_grid,
    load_population_grid,
)
from population_data.mesh import fifth_mesh_bounds, fourth_mesh_bounds


def _write_cp932_zip(zip_path: Path, inner_name: str, text_content: str) -> None:
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(inner_name, text_content.encode("cp932"))


def test_mesh_bounds_nesting_250m_inside_500m() -> None:
    b500 = fourth_mesh_bounds("533946111")
    b250_sw = fifth_mesh_bounds("5339461111")
    b250_ne = fifth_mesh_bounds("5339461114")

    assert math.isclose(b250_sw.west_lon, b500.west_lon, abs_tol=1e-12)
    assert math.isclose(b250_sw.south_lat, b500.south_lat, abs_tol=1e-12)
    assert math.isclose(b250_ne.east_lon, b500.east_lon, abs_tol=1e-12)
    assert math.isclose(b250_ne.north_lat, b500.north_lat, abs_tol=1e-12)
    assert math.isclose(
        b250_sw.east_lon - b250_sw.west_lon,
        (b500.east_lon - b500.west_lon) / 2,
        abs_tol=1e-12,
    )

    with pytest.raises(ValueError):
        fifth_mesh_bounds("533946111")
    with pytest.raises(ValueError):
        fourth_mesh_bounds("5339461111")


def test_build_residents_and_economic_databases_and_decayed_totals(tmp_path: Path) -> None:
    res_raw = tmp_path / "res_raw"
    res_raw.mkdir()
    _write_cp932_zip(
        res_raw / "tblT001142Q5339.zip",
        "tblT001142Q5339.txt",
        "KEY_CODE,HTKSYORI,HTKSAKI,GASSAN,T001142001\n"
        ",,,,人口（総数）\n"
        "5339461111,0,,,500\n"
        "5339461114,0,,,300\n",
    )
    res_db = tmp_path / "residents_mesh.sqlite"
    build_database(res_raw, res_db)

    econ_raw = tmp_path / "econ_raw"
    econ_raw.mkdir()
    _write_cp932_zip(
        econ_raw / "tblT001162H5339.zip",
        "tblT001162H5339.txt",
        "KEY_CODE,T001162022\n"
        ",従業者数\n"
        "533946111,1000\n",
    )
    econ_db = tmp_path / "economic_mesh.sqlite"
    build_economic_database(econ_raw, econ_db)

    res_grid, res_cnt = load_population_grid(res_db)
    econ_grid, econ_cnt = load_economic_grid(econ_db)
    assert res_cnt == 2
    assert econ_cnt == 1

    # Station located exactly at centroid of 5339461111 (weight = 1.0)
    b_sw = fifth_mesh_bounds("5339461111")
    centroids = [
        (1, "近接駅", b_sw.center_lon, b_sw.center_lat),
        (2, "遠方駅", 130.0, 31.0),
    ]
    res_totals = calculate_group_decayed_totals(
        centroids, res_grid, max_radius_m=3000.0, decay_scale_m=800.0, decay_model="exponential"
    )
    econ_totals = calculate_group_decayed_totals(
        centroids, econ_grid, max_radius_m=3000.0, decay_scale_m=800.0, decay_model="exponential"
    )
    # Must exceed 500 (its own cell at d=0 has weight 1.0) and be < 800 (neighbor cell decayed)
    assert 500.0 < res_totals[1] < 800.0
    assert res_totals[2] == 0.0
    assert 0.0 < econ_totals[1] < 1000.0
    assert econ_totals[2] == 0.0

    # Verify decay models
    assert math.isclose(compute_weight(800.0, 800.0, "exponential"), math.exp(-1.0))
    assert math.isclose(compute_weight(800.0, 800.0, "gaussian"), math.exp(-0.5))
    assert compute_weight(500.0, 800.0, "none") == 1.0
