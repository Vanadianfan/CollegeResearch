"""Build a compact SQLite database from e-Stat 2021 500 m economic-census meshes."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

from sqlalchemy import Connection, insert
from sqlalchemy.exc import SQLAlchemyError

from rail_data.paths import ECONOMIC_DB_PATH, ECONOMIC_RAW_ROOT
from shared.console import print_done, print_error, print_task_header
from shared.db import create_sqlite_engine, set_user_version
from shared.preflight import check_economic_build_inputs

from .economic_schema import (
    ECONOMIC_SCHEMA_VERSION,
    EconomicBase,
    EconomicMesh,
    EconomicMetadata,
)
from .economic_source import (
    EMPLOYEES_FIELD,
    STATS_ID,
    economic_archives,
    iter_economic_rows,
)
from .economic_validation import validate_economic_database_against_raw
from .mesh import fourth_mesh_bounds


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "將 e-Stat 2021 年經濟普查活動調查 500 公尺網格資料建置為 SQLite 資料庫。"
        )
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=ECONOMIC_RAW_ROOT,
        help="存放 tblT001162H*.zip 的原始資料目錄",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ECONOMIC_DB_PATH,
        help="輸出 SQLite 資料庫路徑（預設：economic_mesh.sqlite，成功後以原子替換更新）",
    )
    return parser.parse_args()


def create_schema(connection: Connection) -> None:
    set_user_version(connection, ECONOMIC_SCHEMA_VERSION)
    EconomicBase.metadata.create_all(connection)


def populate(connection: Connection, raw_root: Path) -> tuple[int, int]:
    count = 0
    employees_sum = 0
    batch: list[dict[str, object]] = []
    for row in iter_economic_rows(raw_root):
        bounds = fourth_mesh_bounds(row.mesh_code)
        batch.append(
            {
                "mesh_code": row.mesh_code,
                "primary_mesh_code": row.mesh_code[:4],
                "employees": row.employees,
                "west_lon": bounds.west_lon,
                "south_lat": bounds.south_lat,
                "east_lon": bounds.east_lon,
                "north_lat": bounds.north_lat,
            }
        )
        count += 1
        employees_sum += row.employees
        if len(batch) >= 10_000:
            connection.execute(insert(EconomicMesh), batch)
            batch.clear()
    if batch:
        connection.execute(insert(EconomicMesh), batch)

    archive_count = len(economic_archives(raw_root))
    connection.execute(
        insert(EconomicMetadata),
        [
            {
                "key": "dataset",
                "value": (
                    "令和3年経済センサス-活動調査 500mメッシュ "
                    "産業（大分類）別事業所数及び従業者数"
                ),
            },
            {"key": "census_year", "value": "2021"},
            {"key": "datum", "value": "JGD2011"},
            {"key": "mesh_size_m", "value": "500"},
            {"key": "stats_id", "value": STATS_ID},
            {"key": "employees_field", "value": EMPLOYEES_FIELD},
            {"key": "source_archive_count", "value": str(archive_count)},
            {"key": "row_count", "value": str(count)},
            {"key": "employees_sum", "value": str(employees_sum)},
        ],
    )
    return count, employees_sum


def build_economic_database(raw_root: Path, output_path: Path) -> None:
    check_economic_build_inputs(raw_root)
    print_task_header("500 公尺經濟普查網格資料庫建置 (population_data.build_economic)")
    input_path = raw_root.expanduser().resolve()
    output = output_path.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    file_handle, temp_name = tempfile.mkstemp(
        prefix=f".{output.stem}-", suffix=".sqlite.tmp", dir=output.parent
    )
    os.close(file_handle)
    temp_path = Path(temp_name)
    try:
        engine = create_sqlite_engine(temp_path, foreign_keys=True, build_pragmas=True)
        try:
            with engine.begin() as connection:
                create_schema(connection)
                count, employees_sum = populate(connection, input_path)
        finally:
            engine.dispose()

        validate_economic_database_against_raw(temp_path, input_path)
        os.replace(temp_path, output)
        print_done(
            f"經濟普查網格資料庫建置完成：{output} "
            f"（{count:,} 網格｜總從業人數 {employees_sum:,} 人｜"
            f"原始 ZIP {len(economic_archives(input_path)):,} 件）"
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def main() -> int:
    args = parse_args()
    try:
        build_economic_database(args.input, args.output)
    except (OSError, ValueError, RuntimeError, SQLAlchemyError) as exc:
        print_error(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
