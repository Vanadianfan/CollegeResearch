"""無監督車站類型化分群命令列介面（python -m analysis.clustering）。"""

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
from shared.db import create_sqlite_engine

from .core import (
    ClusteringResult,
    align_clustering_to_reference,
    match_clusters_across_regions,
    run_clustering_analysis,
    write_station_types,
)


def print_clustering_report(result: ClusteringResult) -> None:
    label = REGION_LABELS.get(result.region, result.region)
    space_label = (
        f"四支柱等權 PCA 前 {result.n_components} 主軸"
        if result.pillar_balanced
        else f"全 10 指標 PCA 前 {result.n_components} 主軸"
    )
    print_section(
        f"{label} ({result.region})｜{result.method.upper()} (K={result.chosen_k})｜"
        f"{space_label}｜n={result.n_complete:,}"
    )

    print("  [1] 群數 K 客觀評選掃描（Silhouette 越高越佳｜DB 越低越佳｜ARI 越近 1 越穩定）：")
    print(
        "    K |  SSE(Inertia) | Sil(KM) | Sil(Ward) |    CH   |   DB  |"
        " ARI(KM-Ward) | ARI(PCA-Full) | 最小/最大群"
    )
    for ev in result.evaluations:
        mark = "*" if ev.k == result.chosen_k else " "
        print(
            f"   {mark}{ev.k} | {ev.inertia:13.1f} |  {ev.silhouette_kmeans:6.3f} |"
            f"    {ev.silhouette_ward:6.3f} | {ev.calinski_harabasz:7.1f} |"
            f" {ev.davies_bouldin:5.3f} |       {ev.ari_kmeans_vs_ward:6.3f} |"
            f"        {ev.ari_pca_vs_full:6.3f} | {ev.min_cluster_size:4d} / {ev.max_cluster_size:<4d}"
        )

    print(f"\n  [2] K={result.chosen_k} 各車站類型群畫像（百分位平均 0–100｜中位數原值）：")
    for p in result.profiles:
        r = p.mean_ranks
        m = p.median_raw
        pc_str = " ".join(f"{k}={v:+.2f}" for k, v in p.mean_pcs.items())
        print(
            f"    ● Cluster {p.cluster_id}：{p.size:4d} 站 ({p.share_pct:5.1f}%)｜{pc_str}"
        )
        print(
            f"      平均百分位：乗降{r['passengers']:4.1f}｜居住{r['residents']:4.1f}｜"
            f"就業{r['employees']:4.1f}｜媒介{r['betweenness']:4.1f}｜調和{r['harmonic']:4.1f}｜"
            f"ΔE {r['efficiency_loss']:4.1f}｜迂回倍率{r['detour_ratio']:4.1f}｜"
            f"分断{r['disconnect_ratio']:4.1f}"
        )
        print_dim(
            f"      中位數原值：乗降 {m['passengers']:,.0f}人｜居住 {m['residents']:,.0f}｜"
            f"就業 {m['employees']:,.0f}｜C_B {m['betweenness']:.5f}｜"
            f"ΔE {m['efficiency_loss']:.5f}｜迂回倍率 +{m['detour_ratio'] * 100:.1f}%｜"
            f"分断 {m['disconnect_ratio'] * 100:.2f}%"
        )
        print_dim(
            f"      質心典型站：{' / '.join(p.centroid_stations[:5])}  ｜  "
            f"最高利用例：{' / '.join(p.top_passenger_stations[:4])}"
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="於 PCA 主軸空間上執行都市圈車站無監督分群與類型畫像分析。"
    )
    parser.add_argument("--database", type=Path, default=RAIL_DB_PATH)
    parser.add_argument(
        "--region",
        choices=("both", "tokyo", "kinki"),
        default="both",
    )
    parser.add_argument(
        "--method",
        choices=("kmeans", "ward"),
        default="kmeans",
    )
    parser.add_argument("-k", "--clusters", type=int, default=5)
    parser.add_argument("--n-components", type=int, default=3)
    parser.add_argument(
        "--unweighted-pca",
        action="store_true",
        help="改用全指標等權 PCA（預設為四支柱等權 PCA）",
    )
    parser.add_argument(
        "--write-db",
        action="store_true",
        help="將各車站組分類結果寫回 SQLite 之 station_group.station_type",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="若指定目錄，將各車站分群歸屬與群畫像輸出為 CSV",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    print_task_header("車站無監督類型化分群分析 (analysis.clustering)")
    regions = DEFAULT_REGIONS if args.region == "both" else (args.region,)

    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, ClusteringResult] = {}
    for region in regions:
        dataset = load_region_dataset(region, db_path=args.database)
        res = run_clustering_analysis(
            dataset,
            n_components=args.n_components,
            pillar_balanced=not args.unweighted_pca,
            k=args.clusters,
            method=args.method,
        )
        results[region] = res

    if "tokyo" in results and "kinki" in results:
        results["kinki"] = align_clustering_to_reference(
            results["tokyo"], results["kinki"]
        )

    for region in regions:
        res = results[region]
        print_clustering_report(res)
        if args.output_dir is not None:
            res.assignments.to_csv(
                args.output_dir / f"{region}_{args.method}_k{args.clusters}_clusters.csv",
                index=False,
            )

    if "tokyo" in results and "kinki" in results:
        print_section("跨都市圈車站類型一對一對應（餘弦相似度 ∈ [0, 1]）")
        for match in match_clusters_across_regions(results["tokyo"], results["kinki"]):
            print(
                f"  東京 C{match.tokyo_cluster} ({match.tokyo_share_pct:5.1f}%) ↔ "
                f"近畿 C{match.kinki_cluster} ({match.kinki_share_pct:5.1f}%)｜"
                f"畫像相似度 = {match.cosine_similarity:.4f}"
            )

    if args.write_db:
        engine = create_sqlite_engine(args.database)
        try:
            with engine.connect() as connection:
                written = write_station_types(
                    connection,
                    list(results.values()),
                    reset_all=(args.region == "both"),
                )
        finally:
            engine.dispose()
        print_done(
            f"已寫入 station_group.station_type：共 {written:,} 個車站組（{args.database}）"
        )
    else:
        print_done("車站類型化分群分析完成")
