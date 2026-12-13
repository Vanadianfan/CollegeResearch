"""250 公尺居住人口網格與 500 公尺經濟普查網格資料庫完整性驗證。"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from sqlalchemy import Connection, func, or_, select

from population_data.economic_schema import (
    ECONOMIC_SCHEMA_VERSION,
    EconomicMesh,
    EconomicMetadata,
)
from population_data.mesh import fifth_mesh_bounds, fourth_mesh_bounds
from population_data.schema import (
    POPULATION_SCHEMA_VERSION,
    PopulationMesh,
    PopulationMetadata,
)
from shared.console import print_error, print_ok, print_warn
from shared.db import get_user_version


@dataclass(slots=True)
class CheckResult:
    level: str
    message: str
    details: list[str] = field(default_factory=list)


def validate_residents_database(connection: Connection) -> list[CheckResult]:
    results: list[CheckResult] = []
    version = get_user_version(connection)
    results.append(
        CheckResult(
            "OK" if version == POPULATION_SCHEMA_VERSION else "ERROR",
            f"居住人口資料庫結構版本={version}"
            if version == POPULATION_SCHEMA_VERSION
            else f"居住人口資料庫結構版本={version}（預期 {POPULATION_SCHEMA_VERSION}）",
        )
    )
    metadata = dict(
        connection.execute(
            select(PopulationMetadata.key, PopulationMetadata.value)
        ).all()
    )
    expected_metadata = {
        "census_year": "2020",
        "datum": "JGD2011",
        "mesh_size_m": "250",
        "stats_id": "T001142",
        "population_field": "T001142001",
    }
    mismatches = [
        f"{key}={metadata.get(key)!r}（預期 {value!r}）"
        for key, value in expected_metadata.items()
        if metadata.get(key) != value
    ]
    results.append(
        CheckResult(
            "ERROR" if mismatches else "OK",
            "居住人口中繼資料不一致"
            if mismatches
            else "居住人口資料定義：2020 / JGD2011 / 250m / T001142001",
            mismatches,
        )
    )
    row_count, population_sum, primary_count = connection.execute(
        select(
            func.count(),
            func.coalesce(func.sum(PopulationMesh.population), 0),
            func.count(func.distinct(PopulationMesh.primary_mesh_code)),
        ).select_from(PopulationMesh)
    ).one()
    results.append(
        CheckResult(
            "ERROR" if row_count == 0 else "OK",
            f"居住人口網格 {row_count:,} 筆｜一次網格 {primary_count:,} 個｜"
            f"總人口 {population_sum:,} 人",
        )
    )
    invalid = list(
        connection.scalars(
            select(PopulationMesh.mesh_code)
            .where(
                or_(
                    func.length(PopulationMesh.mesh_code) != 10,
                    PopulationMesh.mesh_code.op("GLOB")("*[^0-9]*"),
                    PopulationMesh.primary_mesh_code
                    != func.substr(PopulationMesh.mesh_code, 1, 4),
                    PopulationMesh.population < 0,
                )
            )
            .limit(10)
        ).all()
    )
    results.append(
        CheckResult(
            "ERROR" if invalid else "OK",
            "居住人口網格代碼或數值異常"
            if invalid
            else "居住人口網格代碼與數值格式正常",
            invalid,
        )
    )

    geometry_errors: list[str] = []
    for row in connection.execute(
        select(
            PopulationMesh.mesh_code,
            PopulationMesh.west_lon,
            PopulationMesh.south_lat,
            PopulationMesh.east_lon,
            PopulationMesh.north_lat,
        )
    ):
        bounds = fifth_mesh_bounds(row[0])
        expected = (
            bounds.west_lon,
            bounds.south_lat,
            bounds.east_lon,
            bounds.north_lat,
        )
        if any(
            not math.isclose(value, target, abs_tol=1e-12)
            for value, target in zip(row[1:], expected)
        ):
            geometry_errors.append(row[0])
            if len(geometry_errors) >= 10:
                break
    results.append(
        CheckResult(
            "ERROR" if geometry_errors else "OK",
            "250 公尺網格邊界計算異常"
            if geometry_errors
            else "250 公尺網格邊界與 KEY_CODE 完全一致",
            geometry_errors,
        )
    )
    return results


def validate_economic_database(connection: Connection) -> list[CheckResult]:
    results: list[CheckResult] = []
    version = get_user_version(connection)
    results.append(
        CheckResult(
            "OK" if version == ECONOMIC_SCHEMA_VERSION else "ERROR",
            f"經濟普查資料庫結構版本={version}"
            if version == ECONOMIC_SCHEMA_VERSION
            else f"經濟普查資料庫結構版本={version}（預期 {ECONOMIC_SCHEMA_VERSION}）",
        )
    )
    metadata = dict(
        connection.execute(
            select(EconomicMetadata.key, EconomicMetadata.value)
        ).all()
    )
    expected_metadata = {
        "census_year": "2021",
        "datum": "JGD2011",
        "mesh_size_m": "500",
        "stats_id": "T001162",
        "employees_field": "T001162022",
    }
    mismatches = [
        f"{key}={metadata.get(key)!r}（預期 {value!r}）"
        for key, value in expected_metadata.items()
        if metadata.get(key) != value
    ]
    results.append(
        CheckResult(
            "ERROR" if mismatches else "OK",
            "經濟普查中繼資料不一致"
            if mismatches
            else "經濟普查資料定義：2021 / JGD2011 / 500m / T001162022",
            mismatches,
        )
    )
    row_count, emp_sum, primary_count = connection.execute(
        select(
            func.count(),
            func.coalesce(func.sum(EconomicMesh.employees), 0),
            func.count(func.distinct(EconomicMesh.primary_mesh_code)),
        ).select_from(EconomicMesh)
    ).one()
    results.append(
        CheckResult(
            "ERROR" if row_count == 0 else "OK",
            f"從業人數網格 {row_count:,} 筆｜一次網格 {primary_count:,} 個｜"
            f"總從業人數 {emp_sum:,} 人",
        )
    )
    invalid = list(
        connection.scalars(
            select(EconomicMesh.mesh_code)
            .where(
                or_(
                    func.length(EconomicMesh.mesh_code) != 9,
                    EconomicMesh.mesh_code.op("GLOB")("*[^0-9]*"),
                    EconomicMesh.primary_mesh_code
                    != func.substr(EconomicMesh.mesh_code, 1, 4),
                    EconomicMesh.employees < 0,
                )
            )
            .limit(10)
        ).all()
    )
    results.append(
        CheckResult(
            "ERROR" if invalid else "OK",
            "經濟普查網格代碼或數值異常"
            if invalid
            else "經濟普查網格代碼與數值格式正常",
            invalid,
        )
    )

    geometry_errors: list[str] = []
    for row in connection.execute(
        select(
            EconomicMesh.mesh_code,
            EconomicMesh.west_lon,
            EconomicMesh.south_lat,
            EconomicMesh.east_lon,
            EconomicMesh.north_lat,
        )
    ):
        bounds = fourth_mesh_bounds(row[0])
        expected = (
            bounds.west_lon,
            bounds.south_lat,
            bounds.east_lon,
            bounds.north_lat,
        )
        if any(
            not math.isclose(value, target, abs_tol=1e-12)
            for value, target in zip(row[1:], expected)
        ):
            geometry_errors.append(row[0])
            if len(geometry_errors) >= 10:
                break
    results.append(
        CheckResult(
            "ERROR" if geometry_errors else "OK",
            "500 公尺網格邊界計算異常"
            if geometry_errors
            else "500 公尺網格邊界與 KEY_CODE 完全一致",
            geometry_errors,
        )
    )
    return results


def print_results(results: list[CheckResult]) -> None:
    for result in results:
        if result.level == "OK":
            print_ok(result.message)
        elif result.level == "WARN":
            print_warn(result.message)
        else:
            print_error(result.message)
        for detail in result.details:
            print(f"       - {detail}")
