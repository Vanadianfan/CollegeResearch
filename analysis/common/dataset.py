"""唯讀抽取都市圈車站組四支柱指標資料與共用指標規格定義。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from sqlalchemy import Connection, func, select

from rail_data.paths import RAIL_DB_PATH
from rail_data.schema import RailLine, Station, StationGroup
from shared.db import create_sqlite_engine

DEFAULT_REGIONS: tuple[str, ...] = ("tokyo", "kinki")

REGION_LABELS: dict[str, str] = {
    "tokyo": "東京圏",
    "kinki": "近畿圏",
}

PILLAR_ORDER: tuple[str, ...] = (
    "passengers",
    "population",
    "centrality",
    "detour",
)

PILLAR_LABELS: dict[str, str] = {
    "passengers": "乗降客数",
    "population": "周辺人口",
    "centrality": "構造中心性",
    "detour": "迂回コスト",
}


@dataclass(frozen=True)
class MetricSpec:
    """單一研究指標之欄位對應、日文標示、所屬支柱與建議轉換方式。"""

    key: str
    db_column: str
    pillar: str
    label_ja: str
    short_ja: str
    unit: str
    transform: str  # "log10" | "log1p" | "scaled_log1p" | "linear"


METRIC_SPECS: dict[str, MetricSpec] = {
    "passengers": MetricSpec(
        key="passengers",
        db_column="passengers",
        pillar="passengers",
        label_ja="乗降客数（2024年・人/日）",
        short_ja="乗降客数",
        unit="人/日",
        transform="log10",
    ),
    "residents": MetricSpec(
        key="residents",
        db_column="residents",
        pillar="population",
        label_ja="周辺居住人口（距離減衰）",
        short_ja="居住人口",
        unit="人",
        transform="log1p",
    ),
    "employees": MetricSpec(
        key="employees",
        db_column="employees",
        pillar="population",
        label_ja="周辺従業者数（距離減衰）",
        short_ja="従業者数",
        unit="人",
        transform="log1p",
    ),
    "betweenness": MetricSpec(
        key="betweenness",
        db_column="regional_betweenness_centrality",
        pillar="centrality",
        label_ja="媒介中心性 C_B",
        short_ja="媒介中心性",
        unit="",
        transform="scaled_log1p",
    ),
    "harmonic": MetricSpec(
        key="harmonic",
        db_column="regional_harmonic_centrality",
        pillar="centrality",
        label_ja="調和中心性 C_H",
        short_ja="調和中心性",
        unit="s⁻¹",
        transform="linear",
    ),
    "efficiency_loss": MetricSpec(
        key="efficiency_loss",
        db_column="regional_efficiency_loss",
        pillar="detour",
        label_ja="効率損失 ΔE",
        short_ja="効率損失ΔE",
        unit="",
        transform="scaled_log1p",
    ),
    "detour_ratio": MetricSpec(
        key="detour_ratio",
        db_column="regional_detour_ratio",
        pillar="detour",
        label_ja="平均迂回倍率",
        short_ja="迂回倍率",
        unit="",
        transform="scaled_log1p",
    ),
    "cutoff_loss_ratio": MetricSpec(
        key="cutoff_loss_ratio",
        db_column="regional_cutoff_loss_ratio",
        pillar="detour",
        label_ja="超過損失比率",
        short_ja="超過損失",
        unit="",
        transform="scaled_log1p",
    ),
    "disconnect_ratio": MetricSpec(
        key="disconnect_ratio",
        db_column="regional_disconnect_ratio",
        pillar="detour",
        label_ja="分断OD比率",
        short_ja="分断比率",
        unit="",
        transform="scaled_log1p",
    ),
}

METRIC_ORDER: tuple[str, ...] = tuple(METRIC_SPECS.keys())

# 四大支柱代表核心子集（每支柱精選核心指標，供比較或簡約建模使用）
CORE_PILLAR_METRICS: tuple[str, ...] = (
    "passengers",
    "residents",
    "employees",
    "betweenness",
    "harmonic",
    "efficiency_loss",
)


@dataclass(frozen=True)
class RegionDataset:
    """單一都市圈之完整分析資料集（區分全體母體與四支柱齊備母體）。"""

    region: str
    all_groups: pd.DataFrame
    complete_groups: pd.DataFrame
    excluded_groups: pd.DataFrame

    @property
    def n_total(self) -> int:
        return len(self.all_groups)

    @property
    def n_complete(self) -> int:
        return len(self.complete_groups)

    @property
    def n_excluded(self) -> int:
        return len(self.excluded_groups)


def _fetch_region_dataframe(connection: Connection, region: str) -> pd.DataFrame:
    if region not in REGION_LABELS:
        raise ValueError(f"不支援的都市圈代碼：{region!r}")

    line_summary = (
        select(
            Station.group_id.label("group_id"),
            func.group_concat(RailLine.name.distinct()).label("lines"),
            func.group_concat(RailLine.operator_name.distinct()).label("operators"),
        )
        .join(RailLine, RailLine.id == Station.line_id)
        .group_by(Station.group_id)
        .subquery("line_summary")
    )

    stmt = (
        select(
            StationGroup.id.label("group_id"),
            StationGroup.group_code,
            StationGroup.display_name,
            StationGroup.station_count,
            StationGroup.region,
            StationGroup.midpoint_lon,
            StationGroup.midpoint_lat,
            line_summary.c.lines,
            line_summary.c.operators,
            *(
                getattr(StationGroup, spec.db_column).label(spec.key)
                for spec in METRIC_SPECS.values()
            ),
        )
        .outerjoin(line_summary, line_summary.c.group_id == StationGroup.id)
        .where(StationGroup.region == region)
        .order_by(StationGroup.id)
    )
    rows = connection.execute(stmt).mappings().all()
    df = pd.DataFrame([dict(r) for r in rows])
    if df.empty:
        return df

    for spec in METRIC_SPECS.values():
        df[spec.key] = pd.to_numeric(df[spec.key], errors="coerce")
    return df


def load_region_dataset(
    region: str,
    *,
    db_path: Path = RAIL_DB_PATH,
    connection: Connection | None = None,
    require_positive_passengers: bool = True,
) -> RegionDataset:
    """自唯讀 SQLite 載入指定都市圈之車站組四支柱資料集。"""
    if connection is not None:
        all_df = _fetch_region_dataframe(connection, region)
    else:
        engine = create_sqlite_engine(db_path, readonly=True)
        try:
            with engine.connect() as conn:
                all_df = _fetch_region_dataframe(conn, region)
        finally:
            engine.dispose()

    if all_df.empty:
        return RegionDataset(
            region=region,
            all_groups=all_df,
            complete_groups=all_df.copy(),
            excluded_groups=all_df.copy(),
        )

    valid_mask = all_df[list(METRIC_ORDER)].notna().all(axis=1)
    if require_positive_passengers:
        valid_mask = valid_mask & (all_df["passengers"] > 0)

    complete_df = all_df.loc[valid_mask].reset_index(drop=True)
    excluded_df = all_df.loc[~valid_mask].reset_index(drop=True)
    return RegionDataset(
        region=region,
        all_groups=all_df.reset_index(drop=True),
        complete_groups=complete_df,
        excluded_groups=excluded_df,
    )
