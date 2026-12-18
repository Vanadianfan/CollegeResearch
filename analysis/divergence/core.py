"""指標間 Spearman 等級相關、兩兩百分位排名乖離與四支柱總體乖離度計算核心。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from analysis.common import (
    METRIC_ORDER,
    RegionDataset,
    compute_percentile_ranks,
)


@dataclass(frozen=True)
class DivergencePairSpec:
    """定義一組「A 排名 − B 排名」乖離診斷配對與雙側語意標籤。"""

    key: str
    metric_a: str
    metric_b: str
    label_ja: str
    positive_meaning: str  # A 遠高於 B
    negative_meaning: str  # B 遠高於 A


DEFAULT_DIVERGENCE_PAIRS: tuple[DivergencePairSpec, ...] = (
    DivergencePairSpec(
        key="detour_vs_passengers",
        metric_a="efficiency_loss",
        metric_b="passengers",
        label_ja="効率損失ΔE − 乗降客数",
        positive_meaning="潜在的脆弱型（人不多但停運效率損失極大）",
        negative_meaning="高利用冗餘型（人極多但替代路徑豐富）",
    ),
    DivergencePairSpec(
        key="betweenness_vs_passengers",
        metric_a="betweenness",
        metric_b="passengers",
        label_ja="媒介中心性 − 乗降客数",
        positive_meaning="低利用中継拠点（純過境／結節重要站）",
        negative_meaning="高利用非中継型（純集客・起終點型）",
    ),
    DivergencePairSpec(
        key="residents_vs_passengers",
        metric_a="residents",
        metric_b="passengers",
        label_ja="居住人口 − 乗降客数",
        positive_meaning="高居住潜在型（住宅密集但單站利用偏低／被鄰站分流）",
        negative_meaning="非居住高利用型（都心業務・轉乘・觀光集客）",
    ),
    DivergencePairSpec(
        key="employees_vs_residents",
        metric_a="employees",
        metric_b="residents",
        label_ja="従業者数 − 居住人口",
        positive_meaning="都心業務集積型（晝間就業壓倒夜間居住）",
        negative_meaning="郊外住宅臥城型（夜間居住壓倒晝間就業）",
    ),
    DivergencePairSpec(
        key="detour_vs_betweenness",
        metric_a="efficiency_loss",
        metric_b="betweenness",
        label_ja="効率損失ΔE − 媒介中心性",
        positive_meaning="不可替代瓶頸型（流量非最高但缺乏替代路線／易斷鏈）",
        negative_meaning="高冗餘中繼樞紐（通過流量高但替代網密、停運衝擊可控）",
    ),
)


@dataclass(frozen=True)
class PairDivergenceSummary:
    """單一乖離配對之統計摘要與雙側極端代表站。"""

    spec: DivergencePairSpec
    spearman_rho: float
    spearman_p: float
    mad_rank_diff: float
    p90_abs_rank_diff: float
    top_positive: pd.DataFrame
    top_negative: pd.DataFrame


@dataclass(frozen=True)
class DivergenceResult:
    """單一都市圈之完整相關與乖離分析結果。"""

    region: str
    n_total: int
    n_complete: int
    n_excluded: int
    metrics: tuple[str, ...]
    spearman_corr: pd.DataFrame
    spearman_pvalue: pd.DataFrame
    percentile_ranks: pd.DataFrame
    pillar_ranks: pd.DataFrame
    pair_summaries: tuple[PairDivergenceSummary, ...]
    top_spread_stations: pd.DataFrame
    top_consistent_high: pd.DataFrame


def _compute_spearman_matrices(
    df: pd.DataFrame,
    metrics: Sequence[str],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    metric_list = list(metrics)
    data = df[metric_list].to_numpy(dtype=float)
    res = spearmanr(data, axis=0)
    rho = np.asarray(res.statistic, dtype=float)
    pval = np.asarray(res.pvalue, dtype=float)
    if rho.ndim == 0:
        rho = np.array([[1.0, float(rho)], [float(rho), 1.0]])
        pval = np.array([[0.0, float(pval)], [float(pval), 0.0]])
    np.fill_diagonal(rho, 1.0)
    np.fill_diagonal(pval, 0.0)
    return (
        pd.DataFrame(rho, index=metric_list, columns=metric_list),
        pd.DataFrame(pval, index=metric_list, columns=metric_list),
    )


def run_divergence_analysis(
    dataset: RegionDataset,
    *,
    metrics: Sequence[str] = METRIC_ORDER,
    pairs: Sequence[DivergencePairSpec] = DEFAULT_DIVERGENCE_PAIRS,
    top_k: int = 8,
) -> DivergenceResult:
    """在指定都市圈之四支柱齊備母體上執行相關矩陣與排名乖離分析。"""
    df = dataset.complete_groups
    metric_tuple = tuple(metrics)
    corr_df, pval_df = _compute_spearman_matrices(df, metric_tuple)
    ranks = compute_percentile_ranks(df, metric_tuple)

    # 四大支柱代表百分位（0 ~ 100）與跨支柱全距（Pillar Rank Spread）
    pillar_ranks = pd.DataFrame(
        {
            "group_id": df["group_id"],
            "group_code": df["group_code"],
            "display_name": df["display_name"],
            "lines": df["lines"],
            "pillar_passengers": ranks["passengers"],
            "pillar_population": 0.5 * (ranks["residents"] + ranks["employees"]),
            "pillar_centrality": 0.5 * (ranks["betweenness"] + ranks["harmonic"]),
            "pillar_detour": ranks["efficiency_loss"],
        }
    )
    pillar_cols = [
        "pillar_passengers",
        "pillar_population",
        "pillar_centrality",
        "pillar_detour",
    ]
    pvals_arr = pillar_ranks[pillar_cols].to_numpy(dtype=float)
    pillar_ranks["pillar_spread"] = np.max(pvals_arr, axis=1) - np.min(pvals_arr, axis=1)
    pillar_ranks["pillar_mean"] = np.mean(pvals_arr, axis=1)

    pair_summaries: list[PairDivergenceSummary] = []
    for spec in pairs:
        diff = ranks[spec.metric_a] - ranks[spec.metric_b]
        table = pd.DataFrame(
            {
                "group_id": df["group_id"],
                "group_code": df["group_code"],
                "display_name": df["display_name"],
                "lines": df["lines"],
                "val_a": df[spec.metric_a],
                "val_b": df[spec.metric_b],
                "rank_a": ranks[spec.metric_a],
                "rank_b": ranks[spec.metric_b],
                "rank_diff": diff,
            }
        )
        top_pos = (
            table.sort_values(by=["rank_diff", "rank_a"], ascending=[False, False])
            .head(top_k)
            .reset_index(drop=True)
        )
        top_neg = (
            table.sort_values(by=["rank_diff", "rank_b"], ascending=[True, False])
            .head(top_k)
            .reset_index(drop=True)
        )
        abs_diff = np.abs(diff.to_numpy(dtype=float))
        pair_summaries.append(
            PairDivergenceSummary(
                spec=spec,
                spearman_rho=float(corr_df.loc[spec.metric_a, spec.metric_b]),
                spearman_p=float(pval_df.loc[spec.metric_a, spec.metric_b]),
                mad_rank_diff=float(np.mean(abs_diff)),
                p90_abs_rank_diff=float(np.quantile(abs_diff, 0.90)),
                top_positive=top_pos,
                top_negative=top_neg,
            )
        )

    top_spread = (
        pillar_ranks.sort_values(by=["pillar_spread", "pillar_mean"], ascending=[False, False])
        .head(top_k)
        .reset_index(drop=True)
    )
    top_consistent = (
        pillar_ranks.loc[pillar_ranks["pillar_mean"] >= 85.0]
        .sort_values(by=["pillar_mean", "pillar_spread"], ascending=[False, True])
        .head(top_k)
        .reset_index(drop=True)
    )

    return DivergenceResult(
        region=dataset.region,
        n_total=dataset.n_total,
        n_complete=dataset.n_complete,
        n_excluded=dataset.n_excluded,
        metrics=metric_tuple,
        spearman_corr=corr_df,
        spearman_pvalue=pval_df,
        percentile_ranks=ranks,
        pillar_ranks=pillar_ranks,
        pair_summaries=tuple(pair_summaries),
        top_spread_stations=top_spread,
        top_consistent_high=top_consistent,
    )
