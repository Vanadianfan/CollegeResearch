"""鐵路網路資料庫驗證與互動視覺化器命令列進入點。"""

from __future__ import annotations

import argparse
import webbrowser
from pathlib import Path

from rail_data.paths import PROJECT_ROOT
from shared.console import (
    print_dim,
    print_done,
    print_error,
    print_ok,
    print_section,
    print_task_header,
    print_warn,
)
from shared.db import create_sqlite_engine
from shared.preflight import check_network_visualizer_inputs

from .data import load_visual_data
from .render import render_html
from .validation import validate_database


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="驗證 rail_network.sqlite 並輸出可縮放互動的鐵路網路視覺化 HTML。"
    )
    parser.add_argument(
        "database",
        nargs="?",
        type=Path,
        default=PROJECT_ROOT / "rail_network.sqlite",
        help="由 rail_data.build.main 建置之鐵路網路資料庫（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="HTML 輸出路徑（預設：<database>_visualizer.html）",
    )
    parser.add_argument(
        "--line-id",
        action="append",
        type=int,
        help="僅輸出指定的 rail_line.id（可重複指定）",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="僅驗證資料庫完整性，不產生 HTML",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="將警告也視為錯誤",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="輸出完成後自動以預設瀏覽器開啟",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="逐項顯示所有驗證結果與警告明細",
    )
    return parser.parse_args()


def default_output_path(database: Path) -> Path:
    return database.with_name(f"{database.stem}_visualizer.html")


def main() -> None:
    args = parse_args()
    database = args.database.expanduser().resolve()
    check_network_visualizer_inputs(database)

    mode_label = "僅驗證" if args.check_only else "驗證並產生視覺化 HTML"
    print_task_header(
        "鐵路網路資料庫驗證與視覺化 (visualizers.network_db)",
        f"{database.name}｜{mode_label}",
    )

    engine = create_sqlite_engine(database, readonly=True)
    try:
        with engine.connect() as connection:
            print_section("1. 資料庫完整性驗證")
            checks = validate_database(connection)
            ok_checks = [r for r in checks if r.level == "OK"]
            warn_checks = [r for r in checks if r.level == "WARN"]
            error_checks = [r for r in checks if r.level == "ERROR"]
            if args.verbose:
                for result in checks:
                    if result.level == "OK":
                        print_ok(result.message)
                    elif result.level == "WARN":
                        print_warn(result.message)
                    else:
                        print_error(result.message)
                    for detail in result.details:
                        print_dim(f"       - {detail}")
            else:
                print_ok(f"完整性驗證共 {len(ok_checks)} 項通過")
                for result in ok_checks[-2:]:
                    print_dim(f"  {result.message}")
                for result in warn_checks:
                    print_warn(result.message)
                    for detail in result.details:
                        print_dim(f"  - {detail}")
                for result in error_checks:
                    print_error(result.message)
                    for detail in result.details:
                        print_dim(f"  - {detail}")
            has_error = bool(error_checks)
            has_warning = bool(warn_checks)
            if has_error or (args.strict and has_warning):
                raise SystemExit(1)
            if args.check_only:
                return
            print_section("2. 輸出視覺化 HTML 檔案")
            data = load_visual_data(connection, args.line_id)
    finally:
        engine.dispose()

    output = (args.output or default_output_path(database)).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(render_html(data), encoding="utf-8")
    print_done(
        f"鐵路網路視覺化 HTML 輸出完成：{output} "
        f"（{data['counts']['lines']:,} 條路線｜{data['counts']['stations']:,} 座車站｜"
        f"{data['counts']['junctions']:,} 個分支節點｜{data['counts']['edges']:,} 條拓撲邊）"
    )
    if args.open:
        webbrowser.open(output.as_uri())
