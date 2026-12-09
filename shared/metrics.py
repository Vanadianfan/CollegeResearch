"""shared/metrics.py - 解耦式拓撲指標統一執行管線。

標準流程：
1. 基礎資料庫建置完成後維持不動，以唯讀方式針對指定範圍抽取 Python 記憶體拓撲圖（``TopologyGraph``）
2. 在同一份記憶體拓撲圖上連續計算各項拓撲指標（結構中心性、迂迴成本）
3. 統一將計算結果寫回 ``station_group``
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from centrality.calculate import (
    compute_group_centralities,
    write_regional_centralities,
)
from detour.calculate import (
    DetourMetrics,
    compute_detour_metrics,
    write_regional_detour_metrics,
)
from rail_data.paths import RAIL_DB_PATH
from shared.console import print_done, print_section, print_task_header
from shared.db import create_sqlite_engine
from shared.params import DEFAULT_TIME_CUTOFF_S, NetworkParams
from shared.preflight import check_detour_calc_inputs
from shared.topology import TopologyGraph

TARGET_REGIONS: tuple[str, ...] = ("tokyo", "kinki")
REGION_LABELS: dict[str, str] = {
    "tokyo": "東京圈 (tokyo)",
    "kinki": "近畿圈 (kinki)",
}


@dataclass(frozen=True)
class ScopeMetricBundle:
    """單一範圍記憶體拓撲圖之全部拓撲指標計算結果。"""

    scope: str
    betweenness: dict[int, float]
    harmonic: dict[int, float]
    detour: dict[int, DetourMetrics]


def compute_all_topology_metrics(
    topology: TopologyGraph,
    *,
    time_cutoff_s: float = DEFAULT_TIME_CUTOFF_S,
    workers: int | None = None,
    show_progress: bool = True,
) -> ScopeMetricBundle:
    """對已建立好的純記憶體 ``TopologyGraph`` 一次計算所有拓撲指標（零資料庫依賴）。"""
    bc, hc = compute_group_centralities(
        topology,
        time_cutoff_s=time_cutoff_s,
        show_progress=show_progress,
    )
    detour = compute_detour_metrics(
        topology,
        time_cutoff_s=time_cutoff_s,
        workers=workers,
        show_progress=show_progress,
    )
    return ScopeMetricBundle(
        scope=topology.scope,
        betweenness=bc,
        harmonic=hc,
        detour=detour,
    )


def run_regional_metrics_pipeline(
    db_path: Path | str = RAIL_DB_PATH,
    *,
    time_cutoff_s: float = DEFAULT_TIME_CUTOFF_S,
    region: str | None = None,
    workers: int | None = None,
) -> None:
    """唯讀抽取區域拓撲圖 → 計算結構中心性與迂迴成本 → 統一寫入 station_group。"""
    db_file = Path(db_path).expanduser().resolve()
    target_regions = (region,) if region in TARGET_REGIONS else TARGET_REGIONS

    check_detour_calc_inputs(db_file, regions=target_regions)

    print_task_header(
        "區域拓撲指標統一計算管線 (shared.metrics)",
        f"{db_file.name}｜時間上限 {time_cutoff_s / 60.0:.0f} 分鐘｜區域：{' / '.join(target_regions)}",
    )
    params = NetworkParams(time_cutoff_s=time_cutoff_s)

    # 1. 唯讀抽取各區域 Python 記憶體拓撲圖（每區僅建立一次）
    topologies: dict[str, TopologyGraph] = {}
    read_engine = create_sqlite_engine(db_file, readonly=True)
    try:
        with read_engine.connect() as read_con:
            for reg in target_regions:
                topologies[reg] = TopologyGraph.from_sqlite(
                    read_con,
                    region=reg,
                    params=params,
                    include_passthrough=True,
                )
    finally:
        read_engine.dispose()

    # 2. 在記憶體拓撲圖上依序計算全部指標
    all_bc: dict[int, float] = {}
    all_hc: dict[int, float] = {}
    all_detour: dict[int, DetourMetrics] = {}
    for reg in target_regions:
        print_section(f"計算區域拓撲指標：{REGION_LABELS[reg]}")
        bundle = compute_all_topology_metrics(
            topologies[reg],
            time_cutoff_s=time_cutoff_s,
            workers=workers,
            show_progress=True,
        )
        all_bc.update(bundle.betweenness)
        all_hc.update(bundle.harmonic)
        all_detour.update(bundle.detour)

    # 3. 統一寫回 station_group
    write_engine = create_sqlite_engine(db_file, foreign_keys=True)
    try:
        with write_engine.connect() as write_con:
            reset = region is None
            write_regional_centralities(write_con, all_bc, all_hc, reset_all=reset)
            write_regional_detour_metrics(write_con, all_detour, reset_all=reset)
            write_con.commit()
    finally:
        write_engine.dispose()

    print_done(f"所有區域拓撲指標（結構中心性與迂迴成本）已寫入：{db_file}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "自唯讀鐵路網路資料庫建立東京圈／近畿圈記憶體拓撲圖，一次計算"
            "結構中心性與迂迴成本，並寫回 station_group。"
        )
    )
    parser.add_argument(
        "--database",
        type=Path,
        default=RAIL_DB_PATH,
        help="目標鐵路網路資料庫路徑（預設：rail_network.sqlite）",
    )
    parser.add_argument(
        "--time-cutoff",
        type=float,
        default=DEFAULT_TIME_CUTOFF_S,
        help="所要時間上限（秒，預設：7200 秒／120 分鐘）",
    )
    parser.add_argument(
        "--region",
        choices=["both", "tokyo", "kinki"],
        default="both",
        help="計算區域（both / tokyo / kinki，預設：both）",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        help="並行處理程序數量（預設自動依 CPU 核心數設定）",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    run_regional_metrics_pipeline(
        db_path=args.database,
        time_cutoff_s=args.time_cutoff,
        region=None if args.region == "both" else args.region,
        workers=args.workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
