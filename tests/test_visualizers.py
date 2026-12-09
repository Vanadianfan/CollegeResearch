"""Unit tests for dual-mode population visualizer and network DB validator."""

from __future__ import annotations

import zipfile
from pathlib import Path

from population_data.build import build_database
from population_data.build_economic import build_economic_database
from population_data.economic_schema import connect_economic_database
from population_data.schema import connect_database as connect_residents_database
from visualizers.population import (
    html_document,
    validate_economic_database,
    validate_residents_database,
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
