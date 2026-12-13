"""雙模式人口網格視覺化器命令列進入點。"""

from __future__ import annotations

import argparse
import webbrowser
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from population_data.economic_schema import (
    EconomicSchemaMismatchError,
    connect_economic_database,
)
from population_data.schema import (
    PopulationSchemaMismatchError,
    connect_database,
)
from rail_data.paths import ECONOMIC_DB_PATH, RAIL_DB_PATH, RESIDENTS_DB_PATH
from shared.console import print_error, print_section, print_task_header
from shared.preflight import check_population_visualizer_inputs

from .data import DEFAULT_BUFFER_M, DEFAULT_OUTPUT_HTML, create_visualizer
from .validation import (
    print_results,
    validate_economic_database,
    validate_residents_database,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "驗證 250 公尺居住人口網格與 500 公尺從業人數網格資料庫，"
            "並輸出涵蓋東京圈車站組座標外推 5 公里範圍之雙模式視覺化 HTML。"
        )
    )
    parser.add_argument(
        "residents_db",
        nargs="?",
        type=Path,
        default=RESIDENTS_DB_PATH,
        help="250 公尺居住人口網格資料庫路徑（預設：residents_mesh.sqlite）",
    )
    parser.add_argument(
        "--economic-db",
        type=Path,
        default=ECONOMIC_DB_PATH,
        help="500 公尺經濟普查網格資料庫路徑（預設：economic_mesh.sqlite）",
    )
    parser.add_argument(
        "--rail-db",
        type=Path,
        default=RAIL_DB_PATH,
        help="鐵路網路資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--buffer-m",
        type=float,
        default=DEFAULT_BUFFER_M,
        help="東京圈車站組座標外推距離（公尺，預設：5000 公尺）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_HTML,
        help="輸出 HTML 檔案路徑（預設：population_visualizer.html）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="僅驗證資料庫內容，不產生 HTML",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="將警告也視為失敗",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="產生完成後自動以預設瀏覽器開啟 HTML",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    # 靜默前置資料檢查哨
    check_population_visualizer_inputs(
        residents_db=args.residents_db,
        economic_db=args.economic_db,
        rail_db=args.rail_db,
        check_only=args.check_only,
    )

    print_task_header(
        "人口網格資料庫驗證與雙模式視覺化 (visualizers.population)",
        f"居住人口：{args.residents_db.name}｜從業人數：{args.economic_db.name}",
    )

    try:
        residents_con = connect_database(args.residents_db)
        economic_con = connect_economic_database(args.economic_db)
    except (
        OSError,
        PopulationSchemaMismatchError,
        EconomicSchemaMismatchError,
        SQLAlchemyError,
    ) as exc:
        print_error(str(exc))
        return 1

    try:
        print_section("居住人口網格資料庫驗證（250 公尺）")
        res_results = validate_residents_database(residents_con)
        print_results(res_results)

        print_section("經濟普查從業人數網格資料庫驗證（500 公尺）")
        econ_results = validate_economic_database(economic_con)
        print_results(econ_results)

        all_results = res_results + econ_results
        failed = any(r.level == "ERROR" for r in all_results)
        if args.strict:
            failed = failed or any(r.level == "WARN" for r in all_results)
        if failed:
            return 1
        if args.check_only:
            return 0

        print_section(
            f"產生東京圈＋外推 {args.buffer_m / 1000.0:.0f} 公里雙模式視覺化 HTML"
        )
        create_visualizer(
            residents_con,
            economic_con,
            args.rail_db,
            args.output,
            buffer_m=args.buffer_m,
        )
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print_error(str(exc))
        return 1
    finally:
        residents_con.close()
        economic_con.close()

    if args.open:
        webbrowser.open(args.output.expanduser().resolve().as_uri())
    return 0
