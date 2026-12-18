"""指標間相關與乖離分析命令列介面（python -m analysis.divergence）。"""

from __future__ import annotations

import argparse
from pathlib import Path

from analysis.common import (
    DEFAULT_REGIONS,
    REGION_LABELS,
    load_region_dataset,
)
from rail_data.paths import RAIL_DB_PATH
from shared.console import print_dim, print_done, print_section, print_task_header

from .core import DivergenceResult, run_divergence_analysis


def _fmt_val(metric: str, val: float) -> str:
    if metric in {"passengers", "residents", "employees"}:
        return f"{val:,.0f}"
    if metric in {"betweenness", "efficiency_loss", "cutoff_loss_ratio", "disconnect_ratio"}:
        return f"{val:.5f}"
    return f"{val:.4f}"


def print_divergence_report(result: DivergenceResult) -> None:
    label = REGION_LABELS.get(result.region, result.region)
    print_section(
        f"{label} ({result.region})｜母體 {result.n_complete:,} / {result.n_total:,} 組"
        f"（排除缺值/0人：{result.n_excluded:,} 組）"
    )
    print("  [1] Spearman 等級相關矩陣 (ρ_s)：")
    corr_text = result.spearman_corr.round(3).to_string()
    for line in corr_text.splitlines():
        print(f"    {line}")

    print("\n  [2] 關鍵指標配對乖離摘要（ΔR = 百分位A − 百分位B ∈ [-100, +100]）：")
    for ps in result.pair_summaries:
        s = ps.spec
        print(
            f"    ● {s.label_ja}｜ρ_s = {ps.spearman_rho:+.3f}｜"
            f"平均絕對排名差 MAD = {ps.mad_rank_diff:.1f} pt｜P90 = {ps.p90_abs_rank_diff:.1f} pt"
        )
        pos_str = " / ".join(
            f"{row['display_name']}({row['rank_diff']:+.1f}: "
            f"{_fmt_val(s.metric_a, row['val_a'])} vs {_fmt_val(s.metric_b, row['val_b'])})"
            for _, row in ps.top_positive.head(5).iterrows()
        )
        neg_str = " / ".join(
            f"{row['display_name']}({row['rank_diff']:+.1f}: "
            f"{_fmt_val(s.metric_a, row['val_a'])} vs {_fmt_val(s.metric_b, row['val_b'])})"
            for _, row in ps.top_negative.head(5).iterrows()
        )
        print_dim(f"      + 正乖離（{s.positive_meaning}）：{pos_str}")
        print_dim(f"      - 負乖離（{s.negative_meaning}）：{neg_str}")

    spread = result.pillar_ranks["pillar_spread"]
    print(
        f"\n  [3] 四支柱總體乖離度（Pillar Rank Spread ∈ [0, 100]）："
        f"中位數 = {spread.median():.1f} pt｜平均 = {spread.mean():.1f} pt｜"
        f"P90 = {spread.quantile(0.90):.1f} pt"
    )
    spread_str = " / ".join(
        f"{r['display_name']}(跨距{r['pillar_spread']:.1f}: "
        f"乗{r['pillar_passengers']:.0f}/人{r['pillar_population']:.0f}/"
        f"中{r['pillar_centrality']:.0f}/迂{r['pillar_detour']:.0f})"
        for _, r in result.top_spread_stations.head(6).iterrows()
    )
    print_dim(f"      最極端偏科乖離站：{spread_str}")
    cons_str = " / ".join(
        f"{r['display_name']}(均{r['pillar_mean']:.1f}, 跨距{r['pillar_spread']:.1f})"
        for _, r in result.top_consistent_high.head(6).iterrows()
    )
    print_dim(f"      四支柱一致全高樞紐：{cons_str}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="執行都市圈車站組四支柱之 Spearman 相關與百分位排名乖離分析。"
    )
    parser.add_argument("--database", type=Path, default=RAIL_DB_PATH)
    parser.add_argument(
        "--region",
        choices=("both", "tokyo", "kinki"),
        default="both",
    )
    parser.add_argument("--top-k", type=int, default=8)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="若指定目錄，將相關矩陣與乖離明細輸出為 CSV",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print_task_header("指標間相關與乖離分析 (analysis.divergence)")
    regions = DEFAULT_REGIONS if args.region == "both" else (args.region,)

    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)

    for region in regions:
        dataset = load_region_dataset(region, db_path=args.database)
        result = run_divergence_analysis(dataset, top_k=args.top_k)
        print_divergence_report(result)
        if args.output_dir is not None:
            result.spearman_corr.to_csv(
                args.output_dir / f"{region}_spearman_corr.csv"
            )
            result.pillar_ranks.to_csv(
                args.output_dir / f"{region}_pillar_ranks.csv", index=False
            )

    print_done("指標間相關與乖離分析完成")
