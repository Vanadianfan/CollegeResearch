"""shared/preflight.py - 各任務與子任務執行前之靜默資料檢查哨。

原則：
- 所需檔案、資料表、欄位與必要資料列齊全時，完全不輸出任何訊息。
- 缺少任一前置條件時，以正體中文輸出明確提示並結束程式（exit code = 1）。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from rail_data.paths import (
    ECONOMIC_DB_PATH,
    ECONOMIC_RAW_ROOT,
    EKIDATA_RAW_ROOT,
    N02_DATASET_ID,
    N02_UTF8_ROOT,
    N02_XML_PATH,
    POPULATION_RAW_ROOT,
    PROJECT_ROOT,
    RAIL_DB_PATH,
    RESIDENTS_DB_PATH,
    S12_XML_PATH,
)
from shared.console import print_error
from shared.db import create_sqlite_engine

CORRECTION_FILE_PATH = PROJECT_ROOT / "rail_data" / "build" / "correction.txt"
EKIDATA_REQUIRED_PATTERNS = ("line*free.csv", "station*free.csv", "join*.csv")


def _fail(missing_items: Sequence[str], hint: str | None = None) -> None:
    print_error("前置資料檢查未通過，無法執行此任務：")
    for item in missing_items:
        print_error(f"  - {item}")
    if hint:
        print_error(f"建議先執行：{hint}")
    raise SystemExit(1)


def _check_sqlite(
    db_path: Path,
    label: str,
    *,
    required_tables: Iterable[str] = (),
    non_empty_tables: Iterable[str] = (),
    required_columns: dict[str, Iterable[str]] | None = None,
    non_null_conditions: Sequence[tuple[str, str, str]] = (),
) -> list[str]:
    """檢查 SQLite 資料庫是否存在且具備指定資料表、欄位與資料列。"""
    resolved = db_path.expanduser().resolve()
    if not resolved.is_file():
        return [f"找不到{label}（{resolved}）"]

    issues: list[str] = []
    engine = create_sqlite_engine(resolved, readonly=True)
    try:
        with engine.connect() as con:
            inspector = inspect(con)
            tables = set(inspector.get_table_names())
            needed_tables = set(required_tables) | set(non_empty_tables)
            if required_columns:
                needed_tables |= set(required_columns.keys())
            missing_tables = sorted(needed_tables - tables)
            if missing_tables:
                issues.append(
                    f"{label}缺少必要資料表：{', '.join(missing_tables)}"
                )
                return issues

            if required_columns:
                for table_name, cols in required_columns.items():
                    existing = {
                        c["name"] for c in inspector.get_columns(table_name)
                    }
                    missing_cols = [c for c in cols if c not in existing]
                    if missing_cols:
                        issues.append(
                            f"{label}的 {table_name} 缺少欄位：{', '.join(missing_cols)}"
                        )
                if issues:
                    return issues

            for table_name in non_empty_tables:
                cnt = con.execute(
                    text(f'SELECT COUNT(*) FROM "{table_name}"')
                ).scalar_one()
                if not cnt or int(cnt) == 0:
                    issues.append(f"{label}的 {table_name} 資料表沒有任何資料")

            for table_name, where_sql, desc in non_null_conditions:
                cnt = con.execute(
                    text(
                        f'SELECT COUNT(*) FROM "{table_name}" WHERE {where_sql}'
                    )
                ).scalar_one()
                if not cnt or int(cnt) == 0:
                    issues.append(f"{label}缺少必要資料：{desc}")
    except (OSError, SQLAlchemyError) as exc:
        issues.append(f"無法讀取{label}（{resolved}）：{exc}")
    finally:
        engine.dispose()
    return issues


def check_rail_build_inputs(
    *,
    n02_xml: Path = N02_XML_PATH,
    s12_xml: Path = S12_XML_PATH,
    ekidata_dir: Path = EKIDATA_RAW_ROOT,
    correction_file: Path = CORRECTION_FILE_PATH,
) -> None:
    """檢查建置鐵路網路資料庫所需的全部原始資料。"""
    issues: list[str] = []
    if not n02_xml.expanduser().resolve().is_file():
        issues.append(f"找不到 N02 鐵路資料檔案（{n02_xml}）")
    if not s12_xml.expanduser().resolve().is_file():
        issues.append(f"找不到 S12 進出站人次資料檔案（{s12_xml}）")
    eki_root = ekidata_dir.expanduser().resolve()
    if not eki_root.is_dir():
        issues.append(f"找不到駅データ.jp 資料目錄（{eki_root}）")
    else:
        for pattern in EKIDATA_REQUIRED_PATTERNS:
            if not list(eki_root.glob(pattern)):
                issues.append(f"找不到駅データ.jp 檔案（{eki_root / pattern}）")
    if not correction_file.expanduser().resolve().is_file():
        issues.append(f"找不到拓撲修正定義檔（{correction_file}）")
    if issues:
        _fail(issues, "python3 setup.py（確認 raw_data/ 原始資料齊全）")


def check_residents_build_inputs(raw_root: Path = POPULATION_RAW_ROOT) -> None:
    """檢查建置 250 公尺居住人口網格資料庫所需的原始 ZIP 檔。"""
    root = raw_root.expanduser().resolve()
    if not root.is_dir():
        _fail(
            [f"找不到居住人口原始資料目錄（{root}）"],
            "python -m shared.scripts.download_population_data",
        )
    if not list(root.glob("tblT001142Q*.zip")):
        _fail(
            [f"居住人口原始資料目錄內沒有任何 tblT001142Q*.zip 檔案（{root}）"],
            "python -m shared.scripts.download_population_data",
        )


def check_economic_build_inputs(raw_root: Path = ECONOMIC_RAW_ROOT) -> None:
    """檢查建置 500 公尺經濟普查網格資料庫所需的原始 ZIP 檔。"""
    root = raw_root.expanduser().resolve()
    if not root.is_dir():
        _fail(
            [f"找不到經濟普查原始資料目錄（{root}）"],
            "python -m shared.scripts.download_economic_data",
        )
    if not list(root.glob("tblT001162H*.zip")):
        _fail(
            [f"經濟普查原始資料目錄內沒有任何 tblT001162H*.zip 檔案（{root}）"],
            "python -m shared.scripts.download_economic_data",
        )


def check_population_calc_inputs(
    rail_db: Path = RAIL_DB_PATH,
    residents_db: Path = RESIDENTS_DB_PATH,
    economic_db: Path = ECONOMIC_DB_PATH,
) -> None:
    """檢查計算車站組周邊人口（居住人口與從業人數）所需的三個資料庫。"""
    issues: list[str] = []
    issues.extend(
        _check_sqlite(
            rail_db,
            "鐵路網路資料庫",
            non_empty_tables=(
                "station_group",
                "station",
                "station_component",
                "station_anchor",
                "network_node",
            ),
        )
    )
    issues.extend(
        _check_sqlite(
            residents_db,
            "居住人口網格資料庫",
            non_empty_tables=("population_mesh",),
        )
    )
    issues.extend(
        _check_sqlite(
            economic_db,
            "經濟普查網格資料庫",
            non_empty_tables=("economic_mesh",),
        )
    )
    if issues:
        _fail(
            issues,
            "依序建置 rail_data.build.main、population_data.build、population_data.build_economic",
        )


def check_centrality_calc_inputs(
    rail_db: Path = RAIL_DB_PATH,
    region: str | None = None,
) -> None:
    """檢查計算結構中心性所需的鐵路網路資料庫與運行系統拓撲。"""
    conditions: list[tuple[str, str, str]] = []
    if region in ("tokyo", "kinki"):
        conditions.append(
            ("station_group", f"region = '{region}'", f"區域 {region} 的車站組資料")
        )
    issues = _check_sqlite(
        rail_db,
        "鐵路網路資料庫",
        non_empty_tables=(
            "station_group",
            "station",
            "station_component",
            "station_anchor",
            "network_node",
            "operational_line_stop",
            "operational_edge",
        ),
        non_null_conditions=conditions,
    )
    if issues:
        _fail(issues, "python -m rail_data.build.main")


def check_detour_calc_inputs(
    rail_db: Path = RAIL_DB_PATH,
    regions: Sequence[str] = ("tokyo", "kinki"),
) -> None:
    """檢查計算區域迂迴成本所需的完整拓撲與錨點對應表。"""
    conditions = [
        ("station_group", f"region = '{reg}'", f"區域 {reg} 的車站組資料")
        for reg in regions
    ]
    issues = _check_sqlite(
        rail_db,
        "鐵路網路資料庫",
        non_empty_tables=(
            "station_group",
            "station",
            "station_component",
            "station_anchor",
            "network_node",
            "graph_edge",
            "operational_line_stop",
            "operational_edge",
            "operational_edge_has_graph_edge",
        ),
        non_null_conditions=conditions,
    )
    if issues:
        _fail(issues, "python -m rail_data.build.main")


def check_detour_validate_inputs(
    rail_db: Path = RAIL_DB_PATH,
    regions: Sequence[str] = ("tokyo", "kinki"),
) -> None:
    """檢查驗證區域迂迴成本所需的拓撲與已算出的迂迴指標欄位。"""
    detour_cols = (
        "regional_efficiency_loss",
        "regional_detour_time_s",
        "regional_detour_ratio",
        "regional_cutoff_loss_ratio",
        "regional_disconnect_ratio",
    )
    conditions = [
        (
            "station_group",
            f"region = '{reg}' AND regional_efficiency_loss IS NOT NULL",
            f"區域 {reg} 已計算完成之迂迴成本指標",
        )
        for reg in regions
    ]
    issues = _check_sqlite(
        rail_db,
        "鐵路網路資料庫",
        non_empty_tables=(
            "station_group",
            "station",
            "station_component",
            "station_anchor",
            "network_node",
            "graph_edge",
            "operational_line_stop",
            "operational_edge",
            "operational_edge_has_graph_edge",
        ),
        required_columns={"station_group": detour_cols},
        non_null_conditions=conditions,
    )
    if issues:
        _fail(issues, "python -m detour.calculate")


def check_network_visualizer_inputs(rail_db: Path = RAIL_DB_PATH) -> None:
    """檢查鐵路網路視覺化所需的鐵路網路資料庫。"""
    issues = _check_sqlite(
        rail_db,
        "鐵路網路資料庫",
        non_empty_tables=(
            "rail_line",
            "station_group",
            "station",
            "network_node",
            "graph_edge",
        ),
    )
    if issues:
        _fail(issues, "python -m rail_data.build.main")


def check_population_visualizer_inputs(
    residents_db: Path = RESIDENTS_DB_PATH,
    economic_db: Path = ECONOMIC_DB_PATH,
    rail_db: Path = RAIL_DB_PATH,
    *,
    check_only: bool = False,
) -> None:
    """檢查雙模式人口網格視覺化所需的居住人口、經濟普查與鐵路網路資料庫。"""
    issues: list[str] = []
    issues.extend(
        _check_sqlite(
            residents_db,
            "居住人口網格資料庫",
            non_empty_tables=("population_mesh", "metadata"),
        )
    )
    issues.extend(
        _check_sqlite(
            economic_db,
            "經濟普查網格資料庫",
            non_empty_tables=("economic_mesh", "metadata"),
        )
    )
    if not check_only:
        issues.extend(
            _check_sqlite(
                rail_db,
                "鐵路網路資料庫",
                non_empty_tables=("station_group", "station_anchor", "network_node"),
                non_null_conditions=[
                    (
                        "station_group",
                        "region = 'tokyo' AND midpoint_lon IS NOT NULL AND midpoint_lat IS NOT NULL",
                        "東京圈車站組座標（midpoint_lon / midpoint_lat）",
                    )
                ],
            )
        )
    if issues:
        _fail(
            issues,
            "依序執行 rail_data.build.main、population_data.build、population_data.build_economic",
        )


def check_raw_n02_inputs(n02_utf8_root: Path = N02_UTF8_ROOT) -> None:
    """檢查原始 N02 視覺化所需的 GeoJSON 檔案。"""
    root = n02_utf8_root.expanduser().resolve()
    required = (
        root / f"{N02_DATASET_ID}_RailroadSection.geojson",
        root / f"{N02_DATASET_ID}_Station.geojson",
    )
    issues = [f"找不到 N02 GeoJSON 檔案（{p}）" for p in required if not p.is_file()]
    if issues:
        _fail(issues, "python -m shared.scripts.download_n02_data")


def check_raw_ekidata_inputs(ekidata_dir: Path | None = None) -> None:
    """檢查原始駅データ.jp 視覺化所需的 CSV 檔案。"""
    root = (ekidata_dir or EKIDATA_RAW_ROOT).expanduser().resolve()
    if not root.is_dir():
        _fail(
            [f"找不到駅データ.jp 資料目錄（{root}）"],
            "確認 raw_data/駅データ.jp/ 目錄資料是否齊全",
        )
    issues = [
        f"找不到駅データ.jp 檔案（{root / pattern}）"
        for pattern in EKIDATA_REQUIRED_PATTERNS
        if not list(root.glob(pattern))
    ]
    if issues:
        _fail(issues, "確認 raw_data/駅データ.jp/ 目錄資料是否齊全")
