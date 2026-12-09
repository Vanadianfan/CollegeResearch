"""Build a compact SQLite database from e-Stat 2020 250 m population meshes."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

from sqlalchemy import Connection, insert
from sqlalchemy.exc import SQLAlchemyError

from rail_data.paths import POPULATION_RAW_ROOT, RESIDENTS_DB_PATH
from shared.console import print_done, print_error, print_task_header
from shared.db import create_sqlite_engine, set_user_version
from shared.preflight import check_residents_build_inputs

from .mesh import fifth_mesh_bounds
from .schema import (
    POPULATION_SCHEMA_VERSION,
    PopulationBase,
    PopulationMesh,
    PopulationMetadata,
)
from .source import (
    POPULATION_FIELD,
    STATS_ID,
    iter_population_rows,
    population_archives,
)
from .validation import validate_database_against_raw


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="將 e-Stat 2020 年 250 公尺居住人口網格資料建置為 SQLite 資料庫。"
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=POPULATION_RAW_ROOT,
        help="存放 tblT001142Q*.zip 的原始資料目錄",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=RESIDENTS_DB_PATH,
        help="輸出 SQLite 資料庫路徑（預設：residents_mesh.sqlite，成功後以原子替換更新）",
    )
    return parser.parse_args()


def create_schema(connection: Connection) -> None:
    set_user_version(connection, POPULATION_SCHEMA_VERSION)
    PopulationBase.metadata.create_all(connection)


def populate(connection: Connection, raw_root: Path) -> tuple[int, int]:
    count = 0
    population_sum = 0
    batch: list[dict[str, object]] = []
    for row in iter_population_rows(raw_root):
        bounds = fifth_mesh_bounds(row.mesh_code)
        batch.append(
            {
                "mesh_code": row.mesh_code,
                "primary_mesh_code": row.mesh_code[:4],
                "population": row.population,
                "disclosure_status": row.disclosure_status,
                "aggregation_target_mesh_code": row.aggregation_target_mesh_code,
                "aggregated_mesh_codes": row.aggregated_mesh_codes,
                "west_lon": bounds.west_lon,
                "south_lat": bounds.south_lat,
                "east_lon": bounds.east_lon,
                "north_lat": bounds.north_lat,
            }
        )
        count += 1
        population_sum += row.population
        if len(batch) >= 10_000:
            connection.execute(insert(PopulationMesh), batch)
            batch.clear()
    if batch:
        connection.execute(insert(PopulationMesh), batch)

    archive_count = len(population_archives(raw_root))
    connection.execute(
        insert(PopulationMetadata),
        [
            {"key": "dataset", "value": "令和2年国勢調査 250mメッシュ 人口及び世帯"},
            {"key": "census_year", "value": "2020"},
            {"key": "datum", "value": "JGD2011"},
            {"key": "mesh_size_m", "value": "250"},
            {"key": "stats_id", "value": STATS_ID},
            {"key": "population_field", "value": POPULATION_FIELD},
            {"key": "source_archive_count", "value": str(archive_count)},
            {"key": "row_count", "value": str(count)},
            {"key": "population_sum", "value": str(population_sum)},
        ],
    )
    return count, population_sum


def build_database(raw_root: Path, output_path: Path) -> None:
    check_residents_build_inputs(raw_root)
    print_task_header("250 公尺居住人口網格資料庫建置 (population_data.build)")
    input_path = raw_root.expanduser().resolve()
    output = output_path.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    file_handle, temp_name = tempfile.mkstemp(
        prefix=f".{output.stem}-", suffix=".sqlite.tmp", dir=output.parent
    )
    os.close(file_handle)
    temp_path = Path(temp_name)
    try:
        engine = create_sqlite_engine(temp_path, foreign_keys=True)
        try:
            with engine.begin() as connection:
                create_schema(connection)
                count, population_sum = populate(connection, input_path)
        finally:
            engine.dispose()

        validate_database_against_raw(temp_path, input_path)
        os.replace(temp_path, output)
        print_done(
            f"居住人口網格資料庫建置完成：{output} "
            f"（{count:,} 網格｜總居住人口 {population_sum:,} 人｜"
            f"原始 ZIP {len(population_archives(input_path)):,} 件）"
        )
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def main() -> int:
    args = parse_args()
    try:
        build_database(args.input, args.output)
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print_error(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
