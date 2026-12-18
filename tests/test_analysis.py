"""Unit tests for analysis.common, analysis.divergence, and analysis.pca."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from analysis.clustering import (
    match_clusters_across_regions,
    run_clustering_analysis,
)
from analysis.common import (
    METRIC_ORDER,
    RegionDataset,
    build_feature_matrix,
    compute_percentile_ranks,
    compute_pillar_weights,
    transform_series,
)
from analysis.divergence import run_divergence_analysis
from analysis.pca import compute_kmo, compute_tucker_congruence, run_pca_analysis


def _make_synthetic_dataset(n: int = 30) -> RegionDataset:
    rng = np.random.default_rng(42)
    urban = rng.normal(0.0, 1.0, size=n)
    bottleneck = rng.normal(0.0, 1.0, size=n)
    df = pd.DataFrame(
        {
            "group_id": np.arange(1, n + 1),
            "group_code": [f"{i:06d}" for i in range(1, n + 1)],
            "display_name": [f"駅{i}" for i in range(1, n + 1)],
            "station_count": 1,
            "region": "tokyo",
            "midpoint_lon": 139.7 + rng.uniform(-0.1, 0.1, size=n),
            "midpoint_lat": 35.6 + rng.uniform(-0.1, 0.1, size=n),
            "lines": "テスト線",
            "operators": "テスト鉄道",
            "passengers": np.exp(8.5 + 1.2 * urban + 0.3 * rng.normal(size=n)),
            "residents": np.exp(9.0 + 1.0 * urban + 0.4 * rng.normal(size=n)),
            "employees": np.exp(8.0 + 1.4 * urban + 0.3 * rng.normal(size=n)),
            "betweenness": np.maximum(0.0, 0.01 * np.exp(urban + bottleneck) - 0.002),
            "harmonic": 3e-4 + 1e-4 * urban + 2e-5 * rng.normal(size=n),
            "efficiency_loss": np.maximum(0.0, 0.002 * np.exp(1.2 * bottleneck) - 0.0005),
            "detour_ratio": np.maximum(0.0, 0.15 * np.exp(0.6 * bottleneck)),
            "cutoff_loss_ratio": np.maximum(0.0, 0.001 * np.exp(bottleneck) - 0.0005),
            "disconnect_ratio": np.where(bottleneck > 0.8, 0.02 * bottleneck, 0.0),
        }
    )
    return RegionDataset(
        region="tokyo",
        all_groups=df,
        complete_groups=df.copy(),
        excluded_groups=df.iloc[0:0].copy(),
    )


def test_transforms_and_pillar_weights() -> None:
    arr = np.array([0.0, 0.0, 1e-4, 5e-4, 2e-3, 1e-2, 5e-2])
    transformed, scale_c = transform_series(arr, "scaled_log1p")
    assert scale_c is not None and scale_c > 0.0
    assert transformed[0] == 0.0
    assert np.all(np.diff(transformed) >= 0.0)

    weights = compute_pillar_weights(METRIC_ORDER)
    # 4 pillars, each pillar's sum of squared weights must equal 1.0 -> total = 4.0
    assert math.isclose(float(np.sum(weights**2)), 4.0, rel_tol=1e-9)

    ds = _make_synthetic_dataset(25)
    x_bal, specs, _ = build_feature_matrix(ds.complete_groups, pillar_balanced=True)
    assert x_bal.shape == (25, len(METRIC_ORDER))
    assert len(specs) == len(METRIC_ORDER)
    # Sum of column variances (ddof=0) equals 4.0 under pillar_balanced
    assert math.isclose(float(np.sum(np.var(x_bal, axis=0, ddof=0))), 4.0, rel_tol=1e-9)

    ranks = compute_percentile_ranks(ds.complete_groups, ("passengers", "disconnect_ratio"))
    assert ranks["passengers"].min() == 0.0
    assert ranks["passengers"].max() == 100.0


def test_divergence_and_pca_pipelines() -> None:
    ds = _make_synthetic_dataset(40)
    div = run_divergence_analysis(ds, top_k=5)
    assert div.n_complete == 40
    assert div.spearman_corr.shape == (len(METRIC_ORDER), len(METRIC_ORDER))
    assert np.allclose(np.diag(div.spearman_corr.to_numpy()), 1.0)
    assert len(div.pair_summaries) == 5
    spread = div.pillar_ranks["pillar_spread"]
    assert float(spread.min()) >= 0.0
    assert float(spread.max()) <= 100.0

    pca_all = run_pca_analysis(ds, pillar_balanced=False, top_k=5)
    pca_bal = run_pca_analysis(ds, pillar_balanced=True, top_k=5)
    assert 0.0 <= pca_all.kmo_overall <= 1.0
    assert math.isclose(float(pca_all.cumulative_variance_ratio[-1]), 1.0, rel_tol=1e-6)
    assert math.isclose(float(pca_bal.cumulative_variance_ratio[-1]), 1.0, rel_tol=1e-6)
    assert pca_all.loadings.loc["passengers", "PC1"] > 0.0
    assert float(pca_all.loadings.to_numpy().min()) >= -1.0001
    assert float(pca_all.loadings.to_numpy().max()) <= 1.0001

    phi_self = compute_tucker_congruence(
        pca_all.loadings["PC1"].to_numpy(), pca_all.loadings["PC1"].to_numpy()
    )
    assert math.isclose(phi_self, 1.0, rel_tol=1e-9)
    assert 0.0 <= compute_kmo(np.eye(5) + 0.3) <= 1.0


def test_clustering_pipeline_and_cross_region_matching() -> None:
    ds_a = _make_synthetic_dataset(45)
    ds_b = _make_synthetic_dataset(45)
    res_km = run_clustering_analysis(ds_a, k=4, method="kmeans", k_range=(3, 4, 5))
    res_ward = run_clustering_analysis(ds_b, k=4, method="ward", k_range=(3, 4, 5))

    assert len(res_km.evaluations) == 3
    assert len(res_km.profiles) == 4
    assert sum(p.size for p in res_km.profiles) == 45
    assert math.isclose(sum(p.share_pct for p in res_km.profiles), 100.0, rel_tol=1e-6)
    # Ordered by PC1 descending
    pc1_means = [p.mean_pcs["PC1"] for p in res_km.profiles]
    assert pc1_means == sorted(pc1_means, reverse=True)

    matches = match_clusters_across_regions(res_km, res_ward)
    assert len(matches) == 4
    assert all(0.0 <= m.cosine_similarity <= 1.0001 for m in matches)
