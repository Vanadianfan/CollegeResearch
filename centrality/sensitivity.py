"""centrality/sensitivity.py - 鐵路網參數敏感度分析核心模組（支援無時間截斷與有時間截斷模式）"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import pandas as pd
from sqlalchemy import (
    Connection,
    ForeignKey,
    Index,
    delete,
    distinct,
    func,
    insert,
    inspect,
    literal,
    select,
)
from sqlalchemy.dialects.sqlite import INTEGER, REAL, TEXT, TIMESTAMP
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from rail_data.schema import (
    OperationalLine,
    OperationalLineStop,
    Station,
    StationAnchor,
    StationComponent,
    StationGroup,
)
from shared.console import (
    print_dim,
    print_done,
    print_report_header,
    print_section,
    print_task_header,
)
from shared.db import create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.preflight import check_centrality_calc_inputs
from shared.topology import TopologyGraph

from .calculate import compute_group_centralities

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RAIL_DB = PROJECT_ROOT / "rail_network.sqlite"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "network_sensitivity"


class SensitivityBase(DeclarativeBase):
    """Declarative base for sensitivity analysis SQLite output databases."""


class Scenario(SensitivityBase):
    __tablename__ = "scenario"

    scenario_id: Mapped[str] = mapped_column(TEXT, primary_key=True)
    name: Mapped[str] = mapped_column(TEXT, nullable=False)
    description: Mapped[str] = mapped_column(TEXT, nullable=False)
    max_transfer_distance_m: Mapped[float] = mapped_column(REAL, nullable=False)
    fixed_transfer_penalty_s: Mapped[float] = mapped_column(REAL, nullable=False)
    train_stop_penalty_s: Mapped[float] = mapped_column(REAL, nullable=False)
    time_cutoff_s: Mapped[float | None] = mapped_column(REAL)
    created_at: Mapped[str | None] = mapped_column(
        TIMESTAMP, server_default=func.current_timestamp()
    )


class StationCentralityResult(SensitivityBase):
    __tablename__ = "station_centrality_result"

    scenario_id: Mapped[str] = mapped_column(
        TEXT, ForeignKey("scenario.scenario_id"), primary_key=True
    )
    station_id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    station_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    line_name: Mapped[str] = mapped_column(TEXT, nullable=False)
    betweenness_centrality: Mapped[float] = mapped_column(REAL, nullable=False)
    harmonic_centrality: Mapped[float] = mapped_column(REAL, nullable=False)
    rank_bc: Mapped[int] = mapped_column(INTEGER, nullable=False)
    rank_hc: Mapped[int] = mapped_column(INTEGER, nullable=False)

    __table_args__ = (
        Index("idx_station_centrality_scenario", scenario_id),
        Index("idx_station_centrality_station", station_id),
    )


class CorrelationMatrix(SensitivityBase):
    __tablename__ = "correlation_matrix"

    metric: Mapped[str] = mapped_column(TEXT, primary_key=True)
    scenario_a: Mapped[str] = mapped_column(TEXT, primary_key=True)
    scenario_b: Mapped[str] = mapped_column(TEXT, primary_key=True)
    rho: Mapped[float] = mapped_column(REAL, nullable=False)


def build_sensitivity_db_path(
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    *,
    region: str | None = None,
    mode: str = "cutoff",
) -> Path:
    """組合區域與截斷模式後的敏感度分析 SQLite 輸出路徑。"""
    region_part = f"_{region}" if region in ("tokyo", "kinki") else ""
    mode_part = "unbounded" if mode == "unbounded" else "cutoff"
    return output_dir / f"network_sensitivity{region_part}_{mode_part}.sqlite"


UNBOUNDED_OUTPUT_DB = build_sensitivity_db_path(
    DEFAULT_OUTPUT_DIR, region=None, mode="unbounded"
)
CUTOFF_OUTPUT_DB = build_sensitivity_db_path(
    DEFAULT_OUTPUT_DIR, region=None, mode="cutoff"
)


def build_scenarios(time_cutoff_s: float | None) -> list[NetworkParams]:
    """
    依指定之時間截斷條件（None 代表無截斷全域，或秒數代表時間截斷），
    產生 OAT 單變量攝動之 7 組測試劇本。
    """
    cutoff_desc = (
        f"時間上限 {int(time_cutoff_s // 60)} 分鐘"
        if time_cutoff_s is not None
        else "無時間上限"
    )
    return [
        NetworkParams(
            name="baseline",
            description=f"基準模型 (600m / 180s / 30s / {cutoff_desc})",
            max_transfer_distance_m=600.0,
            fixed_transfer_penalty_s=180.0,
            train_stop_penalty_s=30.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="trans_300m",
            description=f"保守轉乘距離 (300m / 180s / 30s / {cutoff_desc})",
            max_transfer_distance_m=300.0,
            fixed_transfer_penalty_s=180.0,
            train_stop_penalty_s=30.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="trans_800m",
            description=f"放寬轉乘距離 (800m / 180s / 30s / {cutoff_desc})",
            max_transfer_distance_m=800.0,
            fixed_transfer_penalty_s=180.0,
            train_stop_penalty_s=30.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="penalty_90s",
            description=f"縮短轉乘懲罰 (600m / 90s / 30s / {cutoff_desc})",
            max_transfer_distance_m=600.0,
            fixed_transfer_penalty_s=90.0,
            train_stop_penalty_s=30.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="penalty_300s",
            description=f"延長轉乘懲罰 (600m / 300s / 30s / {cutoff_desc})",
            max_transfer_distance_m=600.0,
            fixed_transfer_penalty_s=300.0,
            train_stop_penalty_s=30.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="stop_15s",
            description=f"縮短停站懲罰 (600m / 180s / 15s / {cutoff_desc})",
            max_transfer_distance_m=600.0,
            fixed_transfer_penalty_s=180.0,
            train_stop_penalty_s=15.0,
            time_cutoff_s=time_cutoff_s,
        ),
        NetworkParams(
            name="stop_60s",
            description=f"延長停站懲罰 (600m / 180s / 60s / {cutoff_desc})",
            max_transfer_distance_m=600.0,
            fixed_transfer_penalty_s=180.0,
            train_stop_penalty_s=60.0,
            time_cutoff_s=time_cutoff_s,
        ),
    ]


UNBOUNDED_SCENARIOS = build_scenarios(time_cutoff_s=None)
CUTOFF_SCENARIOS = build_scenarios(time_cutoff_s=DEFAULT_TIME_CUTOFF_S)
STANDARD_SCENARIOS = CUTOFF_SCENARIOS


def ensure_sensitivity_schema(out_con: Connection) -> None:
    """
    建立感度分析 SQLite 所需資料表結構。
    network_sensitivity_unbounded.sqlite 與 network_sensitivity_cutoff.sqlite 採用完全一致之內部結構。
    """
    inspector = inspect(out_con)
    expected_scen_cols = {col.name for col in Scenario.__table__.columns}
    if inspector.has_table("scenario"):
        scen_cols = {col["name"] for col in inspector.get_columns("scenario")}
        if scen_cols and scen_cols != expected_scen_cols:
            StationCentralityResult.__table__.drop(out_con, checkfirst=True)
            Scenario.__table__.drop(out_con, checkfirst=True)

    inspector = inspect(out_con)
    expected_res_cols = {
        col.name for col in StationCentralityResult.__table__.columns
    }
    if inspector.has_table("station_centrality_result"):
        res_cols = {
            col["name"]
            for col in inspector.get_columns("station_centrality_result")
        }
        if res_cols and res_cols != expected_res_cols:
            StationCentralityResult.__table__.drop(out_con, checkfirst=True)

    SensitivityBase.metadata.create_all(out_con)
    out_con.commit()


def get_station_info(
    rail_con: Connection,
    region: str | None = None,
) -> dict[int, tuple[str, str]]:
    """取得駅グループ名稱與所屬運行路線摘要字典: group_id -> (display_name, operational_lines)"""
    if not inspect(rail_con).has_table("operational_line_stop"):
        raise RuntimeError(
            "operational_line_stop table is missing; sensitivity analysis requires operational topology."
        )
    stmt = (
        select(
            StationGroup.id,
            StationGroup.display_name,
            func.group_concat(distinct(OperationalLine.name)),
        )
        .select_from(OperationalLineStop)
        .join(
            OperationalLine,
            OperationalLine.id == OperationalLineStop.operational_line_id,
        )
        .join(
            StationAnchor,
            StationAnchor.id == OperationalLineStop.station_anchor_id,
        )
        .join(
            StationComponent,
            StationComponent.id == StationAnchor.station_component_id,
        )
        .join(Station, Station.id == StationComponent.station_id)
        .join(StationGroup, StationGroup.id == Station.group_id)
        .group_by(StationGroup.id)
    )
    if region in ("tokyo", "kinki"):
        stmt = stmt.where(StationGroup.region == region)
    return {
        int(row[0]): (row[1], row[2] or "")
        for row in rail_con.execute(stmt).all()
    }


def upsert_scenario_metadata(out_con: Connection, scenario: NetworkParams) -> None:
    """寫入或更新 scenario 元資料（包含三項 OAT 變動參數與時間截斷設定 time_cutoff_s）"""
    values = {
        "scenario_id": scenario.name,
        "name": scenario.name,
        "description": scenario.description,
        "max_transfer_distance_m": scenario.max_transfer_distance_m,
        "fixed_transfer_penalty_s": scenario.fixed_transfer_penalty_s,
        "train_stop_penalty_s": scenario.train_stop_penalty_s,
        "time_cutoff_s": scenario.time_cutoff_s,
    }
    stmt = sqlite_insert(Scenario).values(values)
    stmt = stmt.on_conflict_do_update(
        index_elements=[Scenario.scenario_id],
        set_={
            "name": stmt.excluded.name,
            "description": stmt.excluded.description,
            "max_transfer_distance_m": stmt.excluded.max_transfer_distance_m,
            "fixed_transfer_penalty_s": stmt.excluded.fixed_transfer_penalty_s,
            "train_stop_penalty_s": stmt.excluded.train_stop_penalty_s,
            "time_cutoff_s": stmt.excluded.time_cutoff_s,
            "created_at": func.current_timestamp(),
        },
    )
    out_con.execute(stmt)
    out_con.commit()


def run_scenario(
    scenario: NetworkParams,
    rail_con: Connection,
    out_con: Connection,
    station_info: dict[int, tuple[str, str]],
    force: bool = False,
    region: str | None = None,
) -> None:
    """執行單一情境之路網建置與中心性計算（媒介中心性 & 調和中心性），並存入獨立輸出庫"""
    upsert_scenario_metadata(out_con, scenario)

    existing = out_con.scalar(
        select(literal(1))
        .select_from(StationCentralityResult)
        .where(StationCentralityResult.scenario_id == scenario.name)
        .limit(1)
    )
    if existing and not force:
        print_dim(f"  [{scenario.name}] 略過既有結果（加上 --force 可強制重算）")
        return

    cutoff_str = (
        f"{scenario.time_cutoff_s:.0f}s"
        if scenario.time_cutoff_s is not None
        else "無上限"
    )
    print_section(
        f"情境：{scenario.name} "
        f"(D={scenario.max_transfer_distance_m:.0f}m｜pen={scenario.fixed_transfer_penalty_s:.0f}s｜"
        f"stop={scenario.train_stop_penalty_s:.0f}s｜cutoff={cutoff_str})"
    )

    t0 = time.time()
    topology = TopologyGraph.from_sqlite(
        rail_con,
        region=region,
        params=scenario,
        include_passthrough=False,
    )
    print_dim(
        f"  路網建置（{time.time() - t0:.2f} 秒）：{topology.num_nodes:,} 個停靠節點｜{topology.edge_count:,} 條邊"
    )

    bc_dict, hc_dict = compute_group_centralities(
        topology, time_cutoff_s=scenario.time_cutoff_s
    )

    # 轉為 DataFrame 計算排名（以 station_group.id 為評估單位）
    records = []
    for gid in sorted(bc_dict.keys()):
        g_name, l_names = station_info.get(gid, ("不明", "不明"))
        records.append(
            {
                "station_id": gid,
                "station_name": g_name,
                "line_name": l_names,
                "betweenness_centrality": bc_dict.get(gid, 0.0),
                "harmonic_centrality": hc_dict.get(gid, 0.0),
            }
        )

    df = pd.DataFrame(records)
    df["rank_bc"] = (
        df["betweenness_centrality"].rank(ascending=False, method="min").astype(int)
    )
    df["rank_hc"] = (
        df["harmonic_centrality"].rank(ascending=False, method="min").astype(int)
    )

    # 批次寫入 station_centrality_result
    out_con.execute(
        delete(StationCentralityResult).where(
            StationCentralityResult.scenario_id == scenario.name
        )
    )
    insert_rows = [
        {
            "scenario_id": scenario.name,
            "station_id": int(row.station_id),
            "station_name": str(row.station_name),
            "line_name": str(row.line_name),
            "betweenness_centrality": float(row.betweenness_centrality),
            "harmonic_centrality": float(row.harmonic_centrality),
            "rank_bc": int(row.rank_bc),
            "rank_hc": int(row.rank_hc),
        }
        for row in df.itertuples(index=False)
    ]
    if insert_rows:
        res_stmt = sqlite_insert(StationCentralityResult)
        res_stmt = res_stmt.on_conflict_do_update(
            index_elements=[
                StationCentralityResult.scenario_id,
                StationCentralityResult.station_id,
            ],
            set_={
                "station_name": res_stmt.excluded.station_name,
                "line_name": res_stmt.excluded.line_name,
                "betweenness_centrality": res_stmt.excluded.betweenness_centrality,
                "harmonic_centrality": res_stmt.excluded.harmonic_centrality,
                "rank_bc": res_stmt.excluded.rank_bc,
                "rank_hc": res_stmt.excluded.rank_hc,
            },
        )
        out_con.execute(res_stmt, insert_rows)
    out_con.commit()
    print_dim(f"  [{scenario.name}] 已儲存 {len(insert_rows):,} 個車站組")


def evaluate_and_report(out_con: Connection) -> tuple[pd.DataFrame, list[dict]]:
    """計算各攝動情境與 baseline 之 Spearman 相關係數與 Top-K Jaccard 相似度並產出摘要報告"""
    df_all = pd.read_sql(
        select(
            StationCentralityResult.scenario_id,
            StationCentralityResult.station_id,
            StationCentralityResult.station_name,
            StationCentralityResult.line_name,
            StationCentralityResult.rank_bc,
            StationCentralityResult.rank_hc,
        ),
        out_con,
    )
    if df_all.empty:
        print("查無結果資料，無法產出報告。")
        return pd.DataFrame(), []

    std_order = [sc.name for sc in STANDARD_SCENARIOS]
    present_scenarios = df_all["scenario_id"].unique().tolist()
    scenarios = [s for s in std_order if s in present_scenarios] + [
        s for s in present_scenarios if s not in std_order
    ]

    metrics = [
        ("betweenness_centrality", "rank_bc", "中介中心性 (Betweenness Centrality)"),
        ("harmonic_centrality", "rank_hc", "調和中心性 (Harmonic Centrality)"),
    ]

    # 僅比較各攝動情境與 baseline 之相關係數（符合 OAT 單變量攝動設計）
    out_con.execute(delete(CorrelationMatrix))
    corr_rows: list[dict[str, object]] = []
    spearman_matrices: dict[str, pd.DataFrame] = {}

    for metric_name, rank_col, label in metrics:
        pivot_rank = df_all.pivot(
            index="station_id", columns="scenario_id", values=rank_col
        )[scenarios]
        spearman_mat = pivot_rank.corr(method="spearman")
        spearman_matrices[metric_name] = spearman_mat

        if "baseline" in scenarios:
            print_report_header(f"Spearman 排名相關係數 vs. baseline（{label}）")
            for s_b in scenarios:
                if s_b == "baseline":
                    continue
                rho = spearman_mat.loc["baseline", s_b]
                corr_rows.append(
                    {
                        "metric": metric_name,
                        "scenario_a": "baseline",
                        "scenario_b": s_b,
                        "rho": round(float(rho), 6),
                    }
                )
                print(f"  baseline vs. {s_b:14s}: rho = {rho:.4f}")

    if corr_rows:
        out_con.execute(insert(CorrelationMatrix), corr_rows)
    out_con.commit()

    # Jaccard 相似度 (Top 50)
    top_k = 50
    jaccard_results = []
    if "baseline" in scenarios:
        for metric_name, rank_col, label in metrics:
            baseline_top = set(
                df_all[
                    (df_all["scenario_id"] == "baseline") & (df_all[rank_col] <= top_k)
                ]["station_id"]
            )
            print_report_header(f"前 {top_k} 名 Jaccard 相似度 - {label}")
            for sc in scenarios:
                if sc == "baseline":
                    continue
                sc_top = set(
                    df_all[(df_all["scenario_id"] == sc) & (df_all[rank_col] <= top_k)][
                        "station_id"
                    ]
                )
                inter = len(baseline_top & sc_top)
                union = len(baseline_top | sc_top)
                j_score = inter / union if union > 0 else 1.0
                print(f"  {sc:14s}: Jaccard = {j_score:.4f} ({inter}/{top_k})")
                jaccard_results.append(
                    {
                        "metric": metric_name,
                        "scenario": sc,
                        "jaccard": round(j_score, 4),
                        "overlap_count": inter,
                    }
                )

    # 最大順位變動車站（baseline vs 關鍵攝動情境）
    for target_sc in [
        "trans_300m",
        "trans_800m",
        "penalty_90s",
        "penalty_300s",
        "stop_15s",
        "stop_60s",
    ]:
        if "baseline" in scenarios and target_sc in scenarios:
            sub_df = df_all[df_all["scenario_id"].isin(["baseline", target_sc])]
            p_base = sub_df[sub_df["scenario_id"] == "baseline"].set_index("station_id")
            p_targ = sub_df[sub_df["scenario_id"] == target_sc].set_index("station_id")
            common_ids = p_base.index.intersection(p_targ.index)

            for metric_name, rank_col, label in metrics:
                shift_df = pd.DataFrame(
                    {
                        "station_name": p_base.loc[common_ids, "station_name"],
                        "line_name": p_base.loc[common_ids, "line_name"],
                        "rank_base": p_base.loc[common_ids, rank_col],
                        "rank_targ": p_targ.loc[common_ids, rank_col],
                    }
                )
                shift_df["rank_diff"] = shift_df["rank_base"] - shift_df["rank_targ"]
                shift_df["abs_diff"] = shift_df["rank_diff"].abs()
                top_shifts = shift_df.sort_values(by="abs_diff", ascending=False).head(
                    3
                )

                print_dim(
                    f"  最大名次變動前 3 名（{metric_name.split('_')[0]}｜{target_sc}）："
                )
                for s_id, row in top_shifts.iterrows():
                    name = str(row["station_name"])
                    r_base = int(row["rank_base"])
                    r_targ = int(row["rank_targ"])
                    diff = int(row["rank_diff"])
                    print_dim(
                        f"    {name:10s} #{r_base:<5d} -> #{r_targ:<5d} ({diff:+d})"
                    )

    return spearman_matrices.get(
        "betweenness_centrality", pd.DataFrame()
    ), jaccard_results


def run_sensitivity_pipeline(
    *,
    rail_db_path: Path,
    out_db_path: Path,
    time_cutoff_s: float | None,
    scenario_names: list[str] | None = None,
    force: bool = False,
    region: str | None = None,
) -> int:
    """執行指定時間截斷條件下之完整 OAT 感度分析流程"""
    rail_db = rail_db_path.resolve()
    out_db = out_db_path.resolve()

    if not rail_db.exists():
        print(f"[ERROR] 找不到鐵路網路資料庫：{rail_db}")
        return 1

    out_db.parent.mkdir(parents=True, exist_ok=True)

    all_scenarios = build_scenarios(time_cutoff_s=time_cutoff_s)
    selected_scenarios = all_scenarios
    if scenario_names:
        name_set = set(scenario_names)
        selected_scenarios = [sc for sc in all_scenarios if sc.name in name_set]
        if not selected_scenarios:
            print(
                f"[ERROR] 指定的情境名稱無效，可用名稱：{[sc.name for sc in all_scenarios]}"
            )
            return 1

    cutoff_label = (
        f"{time_cutoff_s:.0f} 秒（{time_cutoff_s / 60.0:.0f} 分鐘）"
        if time_cutoff_s is not None
        else "無上限（全域）"
    )
    region_label = (
        "東京圈 (tokyo)" if region == "tokyo"
        else ("近畿圈 (kinki)" if region == "kinki" else "全國 (all)")
    )
    print_task_header(
        f"OAT 敏感度分析（{region_label}｜{cutoff_label}）",
        f"{rail_db.name} -> {out_db.name}",
    )

    rail_engine = create_sqlite_engine(rail_db, readonly=True)
    out_engine = create_sqlite_engine(out_db, foreign_keys=True)
    try:
        with rail_engine.connect() as rail_con, out_engine.connect() as out_con:
            ensure_sensitivity_schema(out_con)
            station_info = get_station_info(rail_con, region=region)

            for sc in selected_scenarios:
                run_scenario(
                    sc, rail_con, out_con, station_info, force=force, region=region
                )

            evaluate_and_report(out_con)
    finally:
        rail_engine.dispose()
        out_engine.dispose()

    print_done(f"敏感度分析完成：{out_db}")
    return 0


def _resolve_regions(region_arg: str | None) -> list[str | None]:
    """依 CLI 參數解析要執行的區域清單（未指定時執行全國與兩大都市圈全組合）。"""
    if region_arg is None:
        return [None, "tokyo", "kinki"]
    if region_arg == "all":
        return [None]
    return [region_arg]


def _resolve_modes(
    cutoff_flag: bool, unbounded_flag: bool, mode_arg: str | None
) -> list[str]:
    """依 CLI 參數解析要執行的截斷模式清單（未指定時同時執行 cutoff 與 unbounded）。"""
    flag_modes: list[str] = []
    if cutoff_flag:
        flag_modes.append("cutoff")
    if unbounded_flag:
        flag_modes.append("unbounded")

    if mode_arg in ("cutoff", "unbounded"):
        if flag_modes and flag_modes != [mode_arg]:
            raise ValueError("--mode 與 --cutoff/--unbounded 指定互相衝突")
        return [mode_arg]
    if flag_modes:
        return flag_modes
    return ["cutoff", "unbounded"]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="執行鐵路網參數敏感度分析並儲存至獨立 SQLite"
    )
    parser.add_argument(
        "--database", type=Path, default=DEFAULT_RAIL_DB, help="原始路網資料庫路徑"
    )
    parser.add_argument(
        "--cutoff",
        action="store_true",
        help="僅執行時間截斷版（cutoff）；可與 --unbounded 同時省略以執行全組合",
    )
    parser.add_argument(
        "--unbounded",
        action="store_true",
        help="僅執行無時間截斷版（unbounded）；可與 --cutoff 同時省略以執行全組合",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "cutoff", "unbounded"),
        default=None,
        help="分析模式（相容舊參數）：cutoff、unbounded 或 all（預設同時執行兩者）",
    )
    parser.add_argument(
        "--time-cutoff",
        type=float,
        default=DEFAULT_TIME_CUTOFF_S,
        help="cutoff 模式下之時間截斷閾值（秒），預設 7200（120分）",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"敏感度分析資料庫輸出子目錄（預設: {DEFAULT_OUTPUT_DIR.name}/）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="指定單一輸出資料庫路徑（僅限單一 region × mode 組合時使用）",
    )
    parser.add_argument(
        "--scenarios",
        nargs="+",
        default=None,
        help="指定執行的情境名稱（預設執行全部7種）",
    )
    parser.add_argument("--force", action="store_true", help="強制重新計算已存在的情境")
    parser.add_argument(
        "--region",
        choices=("all", "tokyo", "kinki"),
        default=None,
        help="限定計算區域：all（僅全國）、tokyo（首都圈）、kinki（近畿圈）；未指定時執行三者全組合",
    )
    args = parser.parse_args()

    try:
        modes = _resolve_modes(args.cutoff, args.unbounded, args.mode)
    except ValueError as exc:
        parser.error(str(exc))

    regions = _resolve_regions(args.region)
    targets = [(region, mode) for region in regions for mode in modes]

    if args.output is not None and len(targets) != 1:
        parser.error(
            "--output 僅能在單一區域與單一截斷模式時指定；多組合請改用 --output-dir"
        )

    # 靜默前置資料檢查哨
    check_centrality_calc_inputs(args.database, region=args.region if args.region in ("tokyo", "kinki") else None)

    output_dir = args.output_dir
    exit_code = 0
    for idx, (region, mode) in enumerate(targets, start=1):
        cutoff_val = None if mode == "unbounded" else args.time_cutoff
        out_db = args.output or build_sensitivity_db_path(
            output_dir, region=region, mode=mode
        )
        if len(targets) > 1:
            print_dim(f"\n[{idx}/{len(targets)}] region={region or 'all'}, mode={mode}")
        rc = run_sensitivity_pipeline(
            rail_db_path=args.database,
            out_db_path=out_db,
            time_cutoff_s=cutoff_val,
            scenario_names=args.scenarios,
            force=args.force,
            region=region,
        )
        if rc != 0:
            exit_code = rc

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
