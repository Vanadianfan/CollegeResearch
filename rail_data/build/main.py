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

from .builder import build_database_model
from .corrections import load_corrections
from .geometry import DEFAULT_POINT_ON_SEGMENT_TOLERANCE
from .models import (
    AppliedCorrectionResult,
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
            "N02-24 GML と S12-25 の2024年乗降客数を "
            "路線別の鉄道トポロジ SQLite に変換します。"
        )
    )
    parser.add_argument(
        "--input",
        type=Path,
        help="N02-24 XML、ZIP、または N02-24_GML ディレクトリ",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "rail_network.sqlite",
        help="出力 SQLite パス（既定: rail_network.sqlite）",
    )
    parser.add_argument(
        "--s12-input",
        type=Path,
        help="S12-25 XML、ZIP、または S12-25_GML ディレクトリ",
    )
    parser.add_argument(
        "--line-name",
        action="append",
        help="完全一致する路線名のみ処理。複数回指定可。",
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
        help="端点が線分内部にあるか判定する経緯度許容差",
    )
    parser.add_argument(
        "--corrections",
        type=Path,
        default=DEFAULT_CORRECTIONS,
        help="原始トポロジ処理後に適用する修正ファイル（既定: build/correction.txt）",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="手動補正や警告の詳細メタデータを全件表示する",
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

    print_done(f"SQLite 作成完了: {output_path}")
    print(
        f"  物理層: 路線 {_cnt(RailLine):,} / 駅グループ {_cnt(StationGroup):,} / "
        f"駅 {_cnt(Station):,} (アンカー {_cnt(StationAnchor):,}) / "
        f"ノード {_cnt(NetworkNode):,} / 線分 {_cnt(AtomicSegment):,}"
    )
    print(
        f"  接続層: graph_edge {_cnt(GraphEdge):,} / station_connection {_cnt(StationConnection):,} / "
        f"左側通行一方向区間 {len(parallel_direction_assignments):,} (スキップ {len(parallel_direction_skips):,})"
    )
    print(
        f"  運行系統層: operational_line {_cnt(OperationalLine):,} / "
        f"停車駅 {_cnt(OperationalLineStop):,} / 接続 {_cnt(OperationalEdge):,}"
    )
    print(
        "  2024年乗降客数 (S12-25): "
        f"利用可能 {passenger_summary.available_group_count:,} / {passenger_summary.selected_group_count:,} 組 "
        f"(欠測: 未公開/データなし={passenger_summary.incomplete_group_count:,}, "
        f"主記録なし={passenger_summary.missing_primary_group_count:,}, "
        f"駅なし={passenger_summary.no_station_group_count:,})"
    )
    um_cnt = sum(1 for c in applied_corrections if not isinstance(c, AppliedSplitMergeCorrection))
    sm_cnt = len(applied_corrections) - um_cnt
    skip_suffix = f" / スキップ {len(skipped_corrections):,} 件" if skipped_corrections else ""
    print(f"  手動補正: {len(applied_corrections):,} 件適用 (UM={um_cnt}, SM={sm_cnt}){skip_suffix}")

    if verbose:
        for correction in applied_corrections:
            if isinstance(correction, AppliedSplitMergeCorrection):
                source_pairs = " ".join(f"{a}+{b}" for a, b in correction.source_edge_pairs)
                print_dim(f"    line {correction.line_no}: SM node={correction.junction_node_id} pairs={source_pairs}")
            else:
                source_path = " ".join(
                    f"{edge_id}{'+' if forward else '-'}" for edge_id, forward in correction.source_edge_refs
                )
                print_dim(f"    line {correction.line_no}: UM node={correction.junction_node_id} path={source_path}")

    if issues:
        code_summary = ", ".join(
            f"{code}={count}" for code, count in Counter(issue.issue_code for issue in issues).most_common()
        )
        print_warn(f"構築時警告 {len(issues):,} 件（SQLite非保存）: {code_summary}")
        if verbose:
            for index, issue in enumerate(issues, start=1):
                details = ", ".join(f"{k}={v}" for k, v in (issue.details or {}).items())
                print_dim(f"    [{index}] {issue.issue_code}: {issue.message} ({details})")
        else:
            print_dim("    詳細を確認するには --verbose を付けて実行してください。")


def main() -> None:
    args = parse_args()
    print_task_header("鉄道ネットワークDB構築 (rail_data.build.main)")
    input_path = locate_input(args.input)
    s12_input_path = locate_s12_input(args.s12_input)
    corrections = load_corrections(args.corrections)
    output_path = args.output.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        print_dim(f"既存 SQLite を置き換えます: {output_path}")

    print_section("1. 原料データ解析 (N02-24 / S12-25)")
    curves, sections, stations = parse_n02(input_path)
    print(
        f"  N02-24: {len(curves):,} curves / {len(sections):,} sections / "
        f"{len(stations):,} stations (補正 {len(corrections):,} 件)"
    )
    s12_curves, s12_stations = parse_s12_2024(s12_input_path)
    print(f"  S12-25: {len(s12_stations):,} passenger features (2024)")
    print_section("2. トポロジ構築・乗降客数統合・検証")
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
