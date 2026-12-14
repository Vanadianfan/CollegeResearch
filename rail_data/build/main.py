"""Command-line orchestration for an atomic full or line-subset build."""

from __future__ import annotations

import argparse
import os
import tempfile
from collections import Counter
from pathlib import Path

from sqlalchemy import Connection, func, select

from rail_data.paths import PROJECT_ROOT
from rail_data.schema import (
    AtomicSegment,
    GraphEdge,
    NetworkNode,
    OperationalEdge,
    OperationalLine,
    OperationalLineStop,
    RailBase,
    RailLine,
    Station,
    StationAnchor,
    StationConnection,
    StationGroup,
)
from shared.console import (
    print_dim,
    print_done,
    print_section,
    print_task_header,
    print_warn,
)
from shared.db import create_sqlite_engine
from shared.preflight import check_rail_build_inputs

from .builder import build_database_model
from .corrections import load_corrections
from .geometry import DEFAULT_POINT_ON_SEGMENT_TOLERANCE
from .models import (
    AppliedCorrection,
    AppliedCorrectionResult,
    AppliedMergeGroupCorrection,
    AppliedSplitMergeCorrection,
    Correction,
    ImportIssue,
    ParallelDirectionAssignment,
    ParallelDirectionSkip,
    PassengerAggregationSummary,
)
from .passenger_validation import (
    print_validation_summary,
    validate_station_group_passengers,
)
from .passengers import apply_group_passengers, locate_s12_input, parse_s12_2024
from .persistence import create_schema, validate_database, write_model
from .source import locate_input, parse_n02

DEFAULT_CORRECTIONS = Path(__file__).with_name("correction.txt")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "將 N02-24 鐵路資料與 S12-25 2024 年進出站人次資料轉換為"
            "保留拓撲結構的鐵路網路 SQLite 資料庫。"
        )
    )
    parser.add_argument(
        "--input",
        type=Path,
        help="N02-24 XML、ZIP 或 N02-24_GML 資料夾路徑",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "rail_network.sqlite",
        help="輸出 SQLite 資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--s12-input",
        type=Path,
        help="S12-25 XML、ZIP 或 S12-25_GML 資料夾路徑",
    )
    parser.add_argument(
        "--line-name",
        action="append",
        help="僅處理名稱完全相符的路線，可重複指定。",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--point-tolerance",
        type=float,
        default=DEFAULT_POINT_ON_SEGMENT_TOLERANCE,
        help="判斷端點是否落於線段內部的經緯度容許誤差",
    )
    parser.add_argument(
        "--corrections",
        type=Path,
        default=DEFAULT_CORRECTIONS,
        help="原始拓撲處理後套用的手動修正檔案（預設：rail_data/build/correction.txt）",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="顯示手動修正與建置警告之完整明細",
    )
    return parser.parse_args()


def print_summary(
    connection: Connection,
    output_path: Path,
    issues: list[ImportIssue],
    applied_corrections: list[AppliedCorrectionResult],
    skipped_corrections: list[Correction],
    parallel_direction_assignments: list[ParallelDirectionAssignment],
    parallel_direction_skips: list[ParallelDirectionSkip],
    passenger_summary: PassengerAggregationSummary,
    *,
    verbose: bool = False,
) -> None:
    def _cnt(model: type[RailBase]) -> int:
        return int(
            connection.scalar(select(func.count()).select_from(model)) or 0
        )

    print_done(f"鐵路網路資料庫建置完成：{output_path}")
    print(
        f"  物理層：鐵道路線 {_cnt(RailLine):,}｜車站組 {_cnt(StationGroup):,}｜"
        f"車站 {_cnt(Station):,}（車站錨點 {_cnt(StationAnchor):,}）｜"
        f"節點 {_cnt(NetworkNode):,}｜原子線段 {_cnt(AtomicSegment):,}"
    )
    print(
        f"  拓撲連接層：graph_edge {_cnt(GraphEdge):,}｜station_connection {_cnt(StationConnection):,}｜"
        f"左側通行單向區間 {len(parallel_direction_assignments):,}（略過 {len(parallel_direction_skips):,}）"
    )
    print(
        f"  運行系統層：運行系統 {_cnt(OperationalLine):,}｜"
        f"停靠站 {_cnt(OperationalLineStop):,}｜運行邊 {_cnt(OperationalEdge):,}"
    )
    print(
        "  2024 年進出站人次 (S12-25)："
        f"可用 {passenger_summary.available_group_count:,} / {passenger_summary.selected_group_count:,} 組"
        f"（缺值：未公開或無資料={passenger_summary.incomplete_group_count:,}、"
        f"無主紀錄={passenger_summary.missing_primary_group_count:,}、"
        f"該年度無車站={passenger_summary.no_station_group_count:,}）"
    )
    um_cnt = sum(1 for c in applied_corrections if isinstance(c, AppliedCorrection))
    sm_cnt = sum(1 for c in applied_corrections if isinstance(c, AppliedSplitMergeCorrection))
    mg_cnt = sum(1 for c in applied_corrections if isinstance(c, AppliedMergeGroupCorrection))
    skip_suffix = f"｜略過 {len(skipped_corrections):,} 筆" if skipped_corrections else ""
    print(
        f"  手動修正：已套用 {len(applied_corrections):,} 筆"
        f"（UM={um_cnt}, SM={sm_cnt}, MG={mg_cnt}）{skip_suffix}"
    )

    if verbose:
        for correction in applied_corrections:
            if isinstance(correction, AppliedSplitMergeCorrection):
                source_pairs = " ".join(f"{a}+{b}" for a, b in correction.source_edge_pairs)
                print_dim(f"    第 {correction.line_no} 行：SM node={correction.junction_node_id} pairs={source_pairs}")
            elif isinstance(correction, AppliedMergeGroupCorrection):
                sources = " ".join(correction.source_group_codes)
                print_dim(
                    f"    第 {correction.line_no} 行：MG target={correction.target_group_code} "
                    f"sources={sources} (reassigned={correction.reassigned_station_count})"
                )
            else:
                source_path = " ".join(
                    f"{edge_id}{'+' if forward else '-'}" for edge_id, forward in correction.source_edge_refs
                )
                print_dim(f"    第 {correction.line_no} 行：UM node={correction.junction_node_id} path={source_path}")

    if issues:
        code_summary = "、".join(
            f"{code}={count}" for code, count in Counter(issue.issue_code for issue in issues).most_common()
        )
        print_warn(f"建置警告共 {len(issues):,} 筆（不寫入 SQLite）：{code_summary}")
        if verbose:
            for index, issue in enumerate(issues, start=1):
                details = ", ".join(f"{k}={v}" for k, v in (issue.details or {}).items())
                print_dim(f"    [{index}] {issue.issue_code}: {issue.message} ({details})")
        else:
            print_dim("    若要檢視詳細內容，請加上 --verbose 參數執行。")


def main() -> None:
    args = parse_args()
    # 靜默前置資料檢查哨（僅當未指定自訂輸入路徑時檢查預設完整原始資料）
    if args.input is None and args.s12_input is None:
        check_rail_build_inputs(correction_file=args.corrections)

    print_task_header("鐵路網路資料庫建置 (rail_data.build.main)")
    input_path = locate_input(args.input)
    s12_input_path = locate_s12_input(args.s12_input)
    corrections = load_corrections(args.corrections)
    output_path = args.output.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        print_dim(f"將以原子替換方式更新既有資料庫：{output_path}")

    print_section("1. 解析原始資料 (N02-24 / S12-25)")
    curves, sections, stations = parse_n02(input_path)
    print(
        f"  N02-24：{len(curves):,} 條曲線｜{len(sections):,} 條路線區段｜"
        f"{len(stations):,} 筆車站（手動修正 {len(corrections):,} 筆）"
    )
    s12_curves, s12_stations = parse_s12_2024(s12_input_path)
    print(f"  S12-25：{len(s12_stations):,} 筆 2024 年進出站人次紀錄")
    print_section("2. 拓撲建置、進出站人次整合與驗證")
    selected_line_names = None if not args.line_name else set(args.line_name)
    model = build_database_model(
        curves,
        sections,
        stations,
        selected_line_names,
        args.point_tolerance,
        corrections,
    )
    passenger_summary = apply_group_passengers(
        model,
        curves,
        stations,
        s12_curves,
        s12_stations,
    )

    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
    )
    os.close(temp_fd)
    temp_path = Path(temp_name)
    engine = create_sqlite_engine(temp_path, build_pragmas=True)
    try:
        with engine.connect() as connection:
            create_schema(connection)
            write_model(connection, model)
            validate_database(connection)
            connection.commit()
            passenger_validation_summary = validate_station_group_passengers(
                connection,
                curves,
                stations,
                s12_curves,
                s12_stations,
                group_code_map=model.get("group_code_map"),  # type: ignore[arg-type]
            )
            issues: list[ImportIssue] = model["issues"]  # type: ignore[assignment]
            applied_corrections: list[AppliedCorrectionResult] = model[
                "applied_corrections"
            ]  # type: ignore[assignment]
            skipped_corrections: list[Correction] = model[
                "skipped_corrections"
            ]  # type: ignore[assignment]
            parallel_direction_assignments: list[ParallelDirectionAssignment] = model[
                "parallel_direction_assignments"
            ]  # type: ignore[assignment]
            parallel_direction_skips: list[ParallelDirectionSkip] = model[
                "parallel_direction_skips"
            ]  # type: ignore[assignment]
            print_summary(
                connection,
                output_path,
                issues,
                applied_corrections,
                skipped_corrections,
                parallel_direction_assignments,
                parallel_direction_skips,
                passenger_summary,
                verbose=args.verbose,
            )
            print_validation_summary(passenger_validation_summary)
        os.replace(temp_path, output_path)
    finally:
        engine.dispose()
        if temp_path.exists():
            temp_path.unlink()


if __name__ == "__main__":
    main()
