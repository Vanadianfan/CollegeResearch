"""主成分分析命令列介面（python -m analysis.pca）。"""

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

from .core import PCAResult, compute_tucker_congruence, run_pca_analysis


def print_pca_report(result: PCAResult, *, show_pcs: int = 4) -> None:
    label = REGION_LABELS.get(result.region, result.region)
    mode_label = (
        "四支柱等權（各支柱變異和=1）"
        if result.mode == "pillar_balanced"
        else f"全 {len(result.metrics)} 指標等權"
    )
    print_section(
        f"{label} ({result.region})｜{mode_label}｜n={result.n_complete:,}｜"
        f"KMO={result.kmo_overall:.3f}"
    )

    # 轉換前後偏度確認（僅於 all10 模式顯示一次）
    if result.mode == "all10":
        skew_parts = [
            f"{sp.metric}({sp.raw_skew:+.1f}→{sp.transformed_skew:+.1f})"
            for sp in result.transform_specs
        ]
        print_dim("  轉換前後偏度：" + " / ".join(skew_parts))

    k_show = min(show_pcs, len(result.eigenvalues))
    print("  [1] 主成分解釋變異率（EVR）與累計解釋率：")
    for k in range(k_show):
        print(
            f"    PC{k + 1}：固有值={result.eigenvalues[k]:.3f}｜"
            f"解釋變異={result.explained_variance_ratio[k] * 100:5.2f}%｜"
            f"累計={result.cumulative_variance_ratio[k] * 100:5.2f}%"
        )

    pc_cols = [f"PC{k + 1}" for k in range(k_show)]
    print("\n  [2] 指標 × 主成分相關負荷量（定義域 [-1, +1]）：")
    for line in result.loadings[pc_cols].round(3).to_string().splitlines():
        print(f"    {line}")

    print("\n  [3] 各主成分極端代表站：")
    for pc_name in pc_cols[:3]:
        pos_df, neg_df = result.extreme_stations[pc_name]
        pos_s = " / ".join(
            f"{r['display_name']}({r[pc_name]:+.2f})" for _, r in pos_df.iterrows()
        )
        neg_s = " / ".join(
            f"{r['display_name']}({r[pc_name]:+.2f})" for _, r in neg_df.iterrows()
        )
        print_dim(f"    {pc_name} 高分（+）：{pos_s}")
        print_dim(f"    {pc_name} 低分（-）：{neg_s}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="執行都市圈車站組四支柱之主成分分析（全指標等權與四支柱等權雙視角）。"
    )
    parser.add_argument("--database", type=Path, default=RAIL_DB_PATH)
    parser.add_argument(
        "--region",
        choices=("both", "tokyo", "kinki"),
        default="both",
    )
    parser.add_argument(
        "--mode",
        choices=("both", "all10", "pillar_balanced"),
        default="both",
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="若指定目錄，將負荷量與主成分得分輸出為 CSV",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print_task_header("主成分分析 (analysis.pca)")
    regions = DEFAULT_REGIONS if args.region == "both" else (args.region,)
    modes = (
        (False, True)
        if args.mode == "both"
        else (args.mode == "pillar_balanced",)
    )

    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)

    results_by_mode: dict[str, dict[str, PCAResult]] = {}
    for region in regions:
        dataset = load_region_dataset(region, db_path=args.database)
        for balanced in modes:
            res = run_pca_analysis(
                dataset,
                pillar_balanced=balanced,
                top_k=args.top_k,
            )
            results_by_mode.setdefault(res.mode, {})[region] = res
            print_pca_report(res)
            if args.output_dir is not None:
                res.loadings.to_csv(
                    args.output_dir / f"{region}_{res.mode}_loadings.csv"
                )
                res.scores.to_csv(
                    args.output_dir / f"{region}_{res.mode}_scores.csv",
                    index=False,
                )

    if len(regions) == 2:
        print_section("跨都市圈主軸結構一致性（東京圈 vs. 近畿圈 Tucker's φ ∈ [-1, 1]）")
        for mode_name, reg_map in results_by_mode.items():
            if "tokyo" in reg_map and "kinki" in reg_map:
                t_load = reg_map["tokyo"].loadings
                k_load = reg_map["kinki"].loadings
                phis = []
                for k in range(1, 5):
                    col = f"PC{k}"
                    phi = compute_tucker_congruence(
                        t_load[col].to_numpy(), k_load[col].to_numpy()
                    )
                    phis.append(f"{col}: |φ|={abs(phi):.3f} (φ={phi:+.3f})")
                print(f"  [{mode_name}] " + "｜".join(phis))

    print_done("主成分分析完成")
